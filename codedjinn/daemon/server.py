"""Async Unix socket server for Code Djinn daemon.

This module implements the long-running daemon process that:
1. Imports Mistral SDK once at startup (eliminates ~900ms per request)
2. Caches context and sessions in memory
3. Handles requests via Unix socket IPC

Usage:
    python -m codedjinn.daemon.server [--socket-path PATH] [--idle-timeout SECONDS]

    Or use the CLI:
    code-djinn daemon start
"""

import asyncio
import fcntl
import json
import logging
import os
import signal
import socket
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

from codedjinn.core.configs import CONFIG_PATH, load_raw_config
from codedjinn.daemon.state import DaemonState
from codedjinn.daemon.protocol import (
    MAX_MESSAGE_BYTES,
    MESSAGE_DELIMITER,
    deserialize_request,
    serialize_response,
)
from codedjinn.providers.mistral import MistralAgent
from codedjinn.skills.loader import SkillConfig
from codedjinn.tools.output_trimmer import trim_output

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)


def get_default_paths() -> tuple[Path, Path, Path]:
    """Get default paths for socket, PID file, and log file."""
    config_dir = Path.home() / ".config/codedjinn"
    return (
        config_dir / "daemon.sock",
        config_dir / "daemon.pid",
        config_dir / "daemon.log",
    )


class DaemonServer:
    """
    Async Unix socket server for daemon.

    Handles concurrent client connections using asyncio. Agent calls run in
    worker threads so a long LLM call never stalls other clients (health
    checks in particular). Only one daemon serves a socket: the PID file is
    held under an exclusive flock for the daemon's lifetime.
    """

    def __init__(
        self,
        socket_path: Optional[Path] = None,
        pid_path: Optional[Path] = None,
        idle_timeout: float = 3600.0,  # 1 hour
        config_path: Path = CONFIG_PATH,
    ):
        """
        Initialize daemon server.

        Args:
            socket_path: Path to Unix socket
            pid_path: Path to PID file
            idle_timeout: Shutdown after this many seconds idle (0 = never)
            config_path: Config file, reloaded whenever its mtime changes
        """
        default_socket, default_pid, _ = get_default_paths()
        self.socket_path = socket_path or default_socket
        self.pid_path = pid_path or default_pid
        self.idle_timeout = idle_timeout
        self.config_path = config_path

        self.state: Optional[DaemonState] = None
        self.server: Optional[asyncio.Server] = None
        self.last_request_time: float = time.time()
        self._shutdown_event: asyncio.Event = asyncio.Event()
        self._pid_fd: Optional[int] = None
        self._config_mtime: Optional[int] = None

    async def start(self) -> None:
        """Start the daemon server, unless another daemon already serves."""
        logger.info("Starting Code Djinn daemon...")

        if not self._acquire_pid_lock():
            logger.info(f"Another daemon holds {self.pid_path}, exiting")
            return
        try:
            if self._socket_is_live():
                logger.info(f"Another daemon answers on {self.socket_path}, exiting")
                return
            await self._serve()
        finally:
            os.close(self._pid_fd)
            self._pid_fd = None

    async def _serve(self) -> None:
        """Initialize state, bind the socket and serve until shutdown."""
        # Initialize state (imports Mistral SDK - the expensive part!)
        logger.info("Initializing daemon state (importing Mistral SDK)...")
        start = time.time()
        self._config_mtime = self._read_config_mtime()
        try:
            config = load_raw_config(self.config_path)
        except Exception as e:
            logger.error(f"Failed to load config: {e}")
            sys.exit(1)
        self.state = DaemonState(config)
        self._update_process_title()
        logger.info(f"Daemon state initialized in {time.time() - start:.2f}s")

        # Nobody answers on a leftover socket (checked in start): replace it
        self.socket_path.unlink(missing_ok=True)

        # Start Unix socket server
        self.server = await asyncio.start_unix_server(
            self._handle_client,
            path=str(self.socket_path),
            limit=MAX_MESSAGE_BYTES,
        )

        # Set socket permissions (owner only)
        os.chmod(self.socket_path, 0o600)

        logger.info(f"Daemon listening on {self.socket_path}")

        # Setup signal handlers
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, self._signal_handler)

        # Start idle timeout watcher
        if self.idle_timeout > 0:
            asyncio.create_task(self._idle_watcher())

        # Serve until shutdown
        async with self.server:
            await self._shutdown_event.wait()

        # Cleanup
        await self._cleanup()

    def _acquire_pid_lock(self) -> bool:
        """
        Take an exclusive flock on the PID file and record our PID in it.

        The lock lives as long as the open descriptor, so it is released
        however the process ends; a leftover PID file never blocks a start.
        """
        self.pid_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.pid_path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        os.ftruncate(fd, 0)
        os.write(fd, str(os.getpid()).encode())
        self._pid_fd = fd
        return True

    def _socket_is_live(self) -> bool:
        """True if some process accepts connections on our socket path."""
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            try:
                probe.connect(str(self.socket_path))
            except OSError:
                return False
        return True

    def _owns_pid_file(self) -> bool:
        """True if the PID file on disk still names this process."""
        try:
            return self.pid_path.read_text().strip() == str(os.getpid())
        except OSError:
            return False

    def _read_config_mtime(self) -> Optional[int]:
        try:
            return self.config_path.stat().st_mtime_ns
        except OSError:
            return None

    def _reload_config_if_changed(self) -> None:
        """Pick up `settings init`/`settings edit` changes without a restart."""
        mtime = self._read_config_mtime()
        if mtime == self._config_mtime:
            return
        logger.info("Config file changed, reloading")
        self.state.apply_config(load_raw_config(self.config_path))
        self._config_mtime = mtime

    async def _handle_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        """Handle a single client connection: one request line, one response line."""
        try:
            try:
                data = await asyncio.wait_for(
                    reader.readuntil(MESSAGE_DELIMITER), timeout=30.0
                )
            except asyncio.IncompleteReadError:
                return  # Client hung up before sending a full request
            except asyncio.LimitOverrunError:
                await self._reply(writer, serialize_response(
                    "error", error=f"Request exceeds {MAX_MESSAGE_BYTES} bytes",
                ))
                return

            # Update activity timestamp
            self.last_request_time = time.time()

            try:
                request = deserialize_request(data)
            except json.JSONDecodeError as e:
                await self._reply(writer, serialize_response("error", error=f"Invalid JSON: {e}"))
                return

            self._reload_config_if_changed()

            handlers = {
                "run": self._handle_run,
                "ask": self._handle_ask,
                "save_session": self._handle_save_session,
                "health": self._handle_health,
                "shutdown": self._handle_shutdown,
            }
            command = request.get("command", "")
            handler = handlers.get(command)
            if handler is None:
                response = serialize_response("error", error=f"Unknown command: {command}")
            else:
                response = await handler(request)
            await self._reply(writer, response)
            self._update_process_title()

        except asyncio.TimeoutError:
            logger.warning("Client connection timed out")
        except Exception as e:
            logger.exception(f"Error handling client: {e}")
            try:
                await self._reply(writer, serialize_response("error", error=str(e)))
            except Exception:
                pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

    @staticmethod
    async def _reply(writer: asyncio.StreamWriter, response: bytes) -> None:
        writer.write(response)
        await writer.drain()

    def _create_agent(self) -> MistralAgent:
        """Agent on the pre-initialized client (api_key unused when client is given)."""
        model = self.state.config.get("llm_model", "mistral-small-latest")
        return MistralAgent(
            api_key=None,
            model=model,
            client=self.state.mistral_client,
        )

    def _agent_inputs(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Context, previous command and history for an agent call - the keyword
        arguments generate_command() and analyze() share.

        `no_context` clears the session, as direct mode does. Context comes
        from the daemon cache, and the rich ContextualiserResult is passed
        through so prompt building does not rescan the project.
        """
        cwd = request.get("cwd") or str(Path.cwd())
        session_name = request.get("session_name", "default")
        previous_context = None
        conversation_history = None
        if request.get("options", {}).get("no_context", False):
            self.state.clear_session(session_name)
        else:
            previous_context = self.state.get_session(session_name)
            conversation_history = self.state.get_conversation_history(session_name)

        os_name = self.state.config.get("os", "Linux")
        shell = self.state.config.get("shell", "bash")
        return {
            "context": {"cwd": Path(cwd), "os_name": os_name, "shell": shell},
            "previous_context": previous_context,
            "conversation_history": conversation_history,
            "context_result": self.state.get_context(
                cwd=cwd,
                os_name=os_name,
                shell=shell,
                session_context=previous_context,
                session_name=session_name,
            ),
        }

    async def _handle_run(self, request: Dict[str, Any]) -> bytes:
        """Handle 'run' command - generate shell command."""
        query = request.get("query", "")
        if not query:
            return serialize_response("error", error="Missing 'query' parameter")

        inputs = self._agent_inputs(request)
        command = await asyncio.to_thread(
            self._create_agent().generate_command, query, **inputs
        )
        return serialize_response("ok", result={"command": command})

    async def _handle_ask(self, request: Dict[str, Any]) -> bytes:
        """Handle 'ask' command - answer a question, then record it in the session."""
        query = request.get("query", "")
        if not query:
            return serialize_response("error", error="Missing 'query' parameter")

        steps = request.get("steps", 0)
        skill_data = request.get("skill_data")
        skill = SkillConfig(**skill_data) if skill_data else None
        inputs = self._agent_inputs(request)
        response_data = await asyncio.to_thread(
            self._create_agent().analyze,
            query,
            max_steps=steps if steps > 0 else 1,
            extra_commands=skill.extra_commands if skill else None,
            skill=skill,
            **inputs,
        )
        answer = response_data.get("answer", "")

        # Save ask result to session for continuity
        if not request.get("options", {}).get("no_context", False):
            self.state.save_session(
                session_name=request.get("session_name", "default"),
                command=f"ask: {query}",
                output=trim_output(answer, max_lines=30, max_chars=2000),
                exit_code=0,
            )

        return serialize_response("ok", result={
            "response": answer,
            "tool_calls": response_data.get("tool_calls", []),
        })

    async def _handle_save_session(self, request: Dict[str, Any]) -> bytes:
        """Handle session save request (after command execution)."""
        session_name = request.get("session_name", "default")
        options = request.get("options", {})

        command = options.get("command", "")
        output = options.get("output", "")
        exit_code = options.get("exit_code", 0)

        if not command:
            return serialize_response("error", error="Missing 'command' in options")

        self.state.save_session(
            session_name=session_name,
            command=command,
            output=output,
            exit_code=exit_code,
        )

        return serialize_response("ok", result={"saved": True})

    async def _handle_health(self, request: Dict[str, Any]) -> bytes:
        """Handle health check request."""
        stats = self.state.get_stats() if self.state else {}
        return serialize_response("ok", result=stats)

    async def _handle_shutdown(self, request: Dict[str, Any]) -> bytes:
        """Handle graceful shutdown request."""
        logger.info("Shutdown requested via socket")
        self._shutdown_event.set()
        return serialize_response("ok", result={"message": "Shutting down"})

    async def _idle_watcher(self) -> None:
        """Watch for idle timeout and shutdown if exceeded."""
        while not self._shutdown_event.is_set():
            await asyncio.sleep(60)  # Check every minute

            idle_time = time.time() - self.last_request_time
            if idle_time > self.idle_timeout:
                logger.info(
                    f"Idle timeout reached ({idle_time:.0f}s > {self.idle_timeout:.0f}s), "
                    "shutting down"
                )
                self._shutdown_event.set()
                break

    def _signal_handler(self) -> None:
        """Handle SIGTERM/SIGINT for graceful shutdown."""
        logger.info("Received shutdown signal")
        self._shutdown_event.set()

    async def _cleanup(self) -> None:
        """Cleanup on shutdown."""
        logger.info("Cleaning up...")

        # Persist sessions to disk
        if self.state:
            self.state.persist_sessions()

        # Close server
        if self.server:
            self.server.close()
            await self.server.wait_closed()

        # Remove socket and PID file - unless they now belong to another daemon
        if self._owns_pid_file():
            self.socket_path.unlink(missing_ok=True)
            self.pid_path.unlink(missing_ok=True)

        logger.info("Daemon stopped")

    def _update_process_title(self) -> None:
        """
        Show daemon stats in htop/Activity Monitor: "djinn-daemon [2s 5c]"
        (active sessions, cached contexts).

        Uses setproctitle when installed (pip install setproctitle); without
        it, Linux gets the static name via prctl (max 15 chars).
        """
        title = f"djinn-daemon [{len(self.state.sessions)}s {len(self.state.context_cache)}c]"
        try:
            import setproctitle
            setproctitle.setproctitle(title)
            return
        except ImportError:
            pass
        except Exception as e:
            logger.debug(f"setproctitle failed: {e}")

        if sys.platform == "linux":
            try:
                import ctypes
                libc = ctypes.CDLL('libc.so.6')
                libc.prctl(15, b"djinn-daemon", 0, 0, 0)  # PR_SET_NAME
            except Exception as e:
                logger.debug(f"prctl failed: {e}")


def run_daemon(
    socket_path: Optional[str] = None,
    idle_timeout: float = 3600.0,
    daemonize: bool = False,
) -> None:
    """
    Run the daemon server.

    Args:
        socket_path: Path to Unix socket (default: ~/.config/codedjinn/daemon.sock)
        idle_timeout: Shutdown after this many seconds idle (0 = never)
        daemonize: Fork to background (Unix only)
    """
    if daemonize:
        # Double-fork to daemonize
        pid = os.fork()
        if pid > 0:
            # Parent exits
            sys.exit(0)

        os.setsid()

        pid = os.fork()
        if pid > 0:
            sys.exit(0)

        # Redirect stdio to /dev/null
        sys.stdin.close()

        # Redirect stdout/stderr to log file
        _, _, log_path = get_default_paths()
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_file = open(log_path, "a")
        os.dup2(log_file.fileno(), sys.stdout.fileno())
        os.dup2(log_file.fileno(), sys.stderr.fileno())

    # Create and run server
    server = DaemonServer(
        socket_path=Path(socket_path) if socket_path else None,
        idle_timeout=idle_timeout,
    )
    asyncio.run(server.start())


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Code Djinn daemon server")
    parser.add_argument(
        "--socket-path",
        help="Path to Unix socket",
    )
    parser.add_argument(
        "--idle-timeout",
        type=float,
        default=3600.0,
        help="Shutdown after this many seconds idle (0 = never)",
    )
    parser.add_argument(
        "--daemonize",
        action="store_true",
        help="Fork to background",
    )

    args = parser.parse_args()

    run_daemon(
        socket_path=args.socket_path,
        idle_timeout=args.idle_timeout,
        daemonize=args.daemonize,
    )
