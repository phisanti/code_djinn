"""Daemon server robustness: framing, concurrency, single instance, config reload."""

import asyncio
import os
import socket
import tempfile
import time
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from codedjinn.core.configs import load_raw_config
from codedjinn.daemon.client import DaemonClient
from codedjinn.daemon.server import DaemonServer
from codedjinn.daemon.state import DaemonState

pytest_plugins = ('pytest_asyncio',)


@pytest.fixture
def socket_dir():
    """Short temp dir: Unix socket paths are limited to ~104 bytes on macOS."""
    with tempfile.TemporaryDirectory() as tmpdir:
        yield Path(tmpdir)


def make_server(socket_dir: Path, **overrides) -> DaemonServer:
    options = {
        "socket_path": socket_dir / "d.sock",
        "pid_path": socket_dir / "d.pid",
        "idle_timeout": 0,
        "config_path": socket_dir / "config.cfg",
    }
    options.update(overrides)
    return DaemonServer(**options)


@asynccontextmanager
async def running_server(socket_dir: Path):
    with patch("mistralai.Mistral"):
        server = make_server(socket_dir)
        task = asyncio.create_task(server.start())
        for _ in range(250):
            if server.server is not None or task.done():
                break
            await asyncio.sleep(0.02)
        assert server.server is not None, "daemon did not start"
        try:
            yield server
        finally:
            server._shutdown_event.set()
            await asyncio.wait_for(task, timeout=5.0)


def bind_dead_socket(path: Path) -> None:
    """Leave a socket file behind that nobody listens on."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as dead:
        dead.bind(str(path))


@pytest.mark.asyncio
async def test_request_larger_than_64kb_roundtrips(socket_dir):
    async with running_server(socket_dir) as server:
        client = DaemonClient(socket_path=server.socket_path)
        output = "x" * 100_000

        saved = await asyncio.to_thread(client.save_session, "big", "cat big", output, 0)

        assert saved
        assert server.state.get_session("big")["output"] == output


@pytest.mark.asyncio
async def test_slow_agent_call_does_not_block_health_check(socket_dir):
    async with running_server(socket_dir) as server:
        slow_agent = MagicMock()
        slow_agent.generate_command.side_effect = lambda *args, **kwargs: time.sleep(1.0) or "ls"
        client = DaemonClient(socket_path=server.socket_path)

        with patch.object(server, "_create_agent", return_value=slow_agent), \
                patch.object(server.state, "get_context", return_value=MagicMock()):
            pending_run = asyncio.create_task(asyncio.to_thread(client.run, "list files", "/tmp"))
            await asyncio.sleep(0.2)

            started = time.monotonic()
            assert await asyncio.to_thread(client.health) is not None
            assert time.monotonic() - started < 0.5

            assert await pending_run == (True, {"command": "ls"})


@pytest.mark.asyncio
async def test_second_daemon_leaves_running_one_alone(socket_dir):
    async with running_server(socket_dir) as server:
        same_pid_file = make_server(socket_dir, socket_path=socket_dir / "other.sock")
        await asyncio.wait_for(same_pid_file.start(), timeout=5.0)

        same_socket = make_server(socket_dir, pid_path=socket_dir / "other.pid")
        await asyncio.wait_for(same_socket.start(), timeout=5.0)

        assert same_pid_file.state is None and same_socket.state is None
        assert server.pid_path.read_text() == str(os.getpid())
        client = DaemonClient(socket_path=server.socket_path)
        assert await asyncio.to_thread(client.health) is not None


@pytest.mark.asyncio
async def test_stale_socket_file_is_replaced(socket_dir):
    bind_dead_socket(socket_dir / "d.sock")

    async with running_server(socket_dir) as server:
        client = DaemonClient(socket_path=server.socket_path)
        assert await asyncio.to_thread(client.health) is not None


@pytest.mark.asyncio
async def test_cleanup_keeps_files_another_daemon_owns(socket_dir):
    async with running_server(socket_dir) as server:
        server.pid_path.write_text("999999")

    assert server.pid_path.read_text() == "999999"
    assert server.socket_path.exists()


def test_no_context_clears_daemon_session(socket_dir):
    server = make_server(socket_dir)
    with patch("mistralai.Mistral"):
        server.state = DaemonState({})
    server.state.save_session("default", "ls", "a", 0)

    with patch.object(server.state, "get_context", return_value=MagicMock()):
        inputs = server._agent_inputs({"cwd": "/tmp", "options": {"no_context": True}})

    assert inputs["previous_context"] is None
    assert server.state.get_session("default") is None
    assert server.state.get_conversation_history("default") is None


def test_config_change_is_picked_up_without_restart(socket_dir):
    config_path = socket_dir / "config.cfg"
    config_path.write_text("[DEFAULT]\nllm_model = old-model\n")
    server = make_server(socket_dir)
    with patch("mistralai.Mistral"):
        server.state = DaemonState(load_raw_config(config_path))
    server._config_mtime = server._read_config_mtime()

    config_path.write_text("[DEFAULT]\nllm_model = new-model\n")
    later = server._config_mtime + 1_000_000_000
    os.utime(config_path, ns=(later, later))
    with patch("mistralai.Mistral"):
        server._reload_config_if_changed()

    assert server.state.config["llm_model"] == "new-model"


def test_client_reports_dead_daemon_instead_of_raising(socket_dir):
    path = socket_dir / "dead.sock"
    bind_dead_socket(path)
    client = DaemonClient(socket_path=path)

    ok, result = client.run("list files", cwd="/tmp")
    assert not ok and result["error"]
    assert client.ask("why?", cwd="/tmp")[0] is False
    assert client.save_session("default", "ls", "", 0) is False
    assert client.health() is None
