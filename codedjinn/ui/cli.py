"""Main CLI entry point - clean subcommand architecture with daemon support."""

import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
import typer

from codedjinn.context.sources.files import get_file_context_manager, parse_duration
from codedjinn.core.configs import load_raw_config, get_model_config
from codedjinn.core.policy import check_and_confirm
from codedjinn.core.session import Session
from codedjinn.daemon.client import DaemonClient, is_daemon_enabled
from codedjinn.providers.mistral import MistralAgent
from codedjinn.tools.exec_shell import execute_command
from codedjinn.tools.output_trimmer import trim_output

# Multi-step by default: single-shot answers from one tool call were too often
# grounded in the wrong command (e.g. a bare `ls` for a depth-2 tree).
DEFAULT_ASK_STEPS = 3

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Code Djinn - Your AI shell command assistant.",
)

SESSION_NAME = "default"


# ============================================================================
# Daemon Mode Detection
# ============================================================================

def _daemon_client(no_daemon: bool) -> Optional[DaemonClient]:
    """
    Client for a running daemon (auto-started if needed), or None for direct
    mode: --no-daemon, CODEDJINN_NO_DAEMON, or the daemon would not start.
    """
    if no_daemon or not is_daemon_enabled():
        return None
    client = DaemonClient()
    return client if client.ensure_daemon_running() else None


def _report_daemon_fallback(result: Dict[str, Any], verbose: bool) -> None:
    if verbose:
        error = result.get("error", "no result")
        typer.echo(f"[Daemon request failed ({error}); using direct mode]", err=True)


# ============================================================================
# Shared Setup - Performance critical: called on every invocation
# ============================================================================

def _setup_agent_and_context() -> Tuple:
    """
    Load config and create agent. Exits on error.

    Returns: (agent, context_dict)

    Performance: Config loading is cached, agent creation is fast.
    Future agents: This is the single source of truth for agent setup.
    """
    try:
        raw_config = load_raw_config()
        model_config = get_model_config(raw_config)
    except Exception as e:
        typer.echo(f"Error loading configuration: {e}", err=True)
        typer.echo("Run 'code-djinn settings init' to set up configuration", err=True)
        raise typer.Exit(1)

    # Warn if not using mistralai (but continue - user may be testing)
    if model_config.provider != 'mistralai':
        typer.echo(
            f"WARNING: Currently only supports 'mistralai' provider (got: {model_config.provider})",
            err=True
        )

    try:
        agent = MistralAgent.from_config(model_config)
    except Exception as e:
        typer.echo(f"Error initializing agent: {e}", err=True)
        raise typer.Exit(1)

    # Build execution context - minimal dict for performance
    context = {
        'cwd': Path.cwd(),
        'os_name': raw_config.get('os', 'Linux'),
        'shell': raw_config.get('shell', 'bash')
    }

    return agent, context


def _get_session_context(no_context: bool, verbose: bool) -> Tuple:
    """
    Load session and previous context.

    Returns: (session, previous_context_dict_or_none)

    Performance: Session loading is I/O bound, unavoidable.
    Future agents: --no-context flag clears session, otherwise loads previous command.
    """
    session = Session(session_name=SESSION_NAME)

    if no_context:
        session.clear()
        return session, None

    previous_context = session.get_context_for_prompt()
    if previous_context and verbose:
        typer.echo(f"[Using context from: {previous_context['command']}]")

    return session, previous_context


def _direct_setup(no_context: bool, verbose: bool) -> Tuple[MistralAgent, Session, Dict[str, Any]]:
    """
    Everything direct mode needs for an agent call. Exits on config errors.

    Returns: (agent, session, inputs) where inputs are the keyword arguments
    generate_command() and analyze() share: context, previous_context and
    conversation_history (last N exchanges as chat memory).
    """
    agent, context = _setup_agent_and_context()
    session, previous_context = _get_session_context(no_context, verbose)

    conversation_history = None if no_context else session.get_conversation_history()
    if conversation_history and verbose:
        typer.echo(f"[Using conversation history: {len(conversation_history)} previous command(s)]")

    return agent, session, {
        "context": context,
        "previous_context": previous_context,
        "conversation_history": conversation_history,
    }


def _resolve_skill(query: str) -> Tuple[str, Any]:
    """Split leading /skill tokens off the query. Exits on a malformed skill file."""
    # Lazy: skills pull in yaml, which only ask needs
    from codedjinn.skills import resolve_skill, SKILLS_DIR
    try:
        return resolve_skill(query, SKILLS_DIR)
    except ValueError as e:
        typer.echo(f"Error loading skill: {e}", err=True)
        raise typer.Exit(1)


# ============================================================================
# Commands - Each command is linear: setup → execute → handle result
# ============================================================================

def _render_tool_calls(tool_calls: list) -> None:
    """Display tool calls used during ask mode for user accountability."""
    if not tool_calls:
        return
    typer.echo("\n[Tools used]")
    for tool_call in tool_calls:
        tool = tool_call.get("tool", "unknown")
        context_str = tool_call.get("context", "")
        if tool == "read_file":
            path = tool_call.get("path", "")
            output = tool_call.get("output", "")
            typer.echo(f"  read_file: {path}")
            if context_str:
                typer.echo(f"     Reason: {context_str}")
            typer.echo(f"     Output: {output}")
        elif tool == "execute_observe_command":
            command = tool_call.get("command", "")
            output = tool_call.get("output", "")
            typer.echo(f"  execute_observe_command: {command}")
            if context_str:
                typer.echo(f"     Reason: {context_str}")
            typer.echo(f"     Output: {output}")
    typer.echo()


def _answer(
    query: str,
    skill: Any,
    steps: int,
    no_context: bool,
    verbose: bool,
    no_daemon: bool,
) -> Dict[str, Any]:
    """
    Answer the question via the daemon when possible, else directly.

    Returns analyze()'s shape: {'answer': str, 'tool_calls': list}. The
    exchange is recorded where it was answered: the daemon keeps its own
    session, direct mode saves to disk.
    """
    client = _daemon_client(no_daemon)
    if client:
        ok, result = client.ask(
            query=query,
            cwd=str(Path.cwd()),
            session_name=SESSION_NAME,
            no_context=no_context,
            steps=steps,
            skill=skill,
        )
        if ok:
            return {"answer": result.get("response", ""), "tool_calls": result.get("tool_calls", [])}
        _report_daemon_fallback(result, verbose)

    agent, session, inputs = _direct_setup(no_context, verbose)
    try:
        result = agent.analyze(
            query,
            max_steps=steps if steps > 0 else 1,
            extra_commands=skill.extra_commands if skill else [],
            skill=skill,
            **inputs,
        )
    except Exception as e:
        typer.echo(f"Error: {e}", err=True)
        raise typer.Exit(1)

    if not no_context and result.get("answer", "").strip():
        trimmed_answer = trim_output(result.get("answer", ""), max_lines=30, max_chars=2000)
        session.save(f"ask: {query}", trimmed_answer, 0)
    return result


def _generate(
    query: str,
    no_context: bool,
    verbose: bool,
    no_daemon: bool,
) -> Tuple[str, Optional[DaemonClient]]:
    """
    Generate the shell command via the daemon when possible, else directly.

    Returns the command and the daemon client that produced it (None when
    generated directly), so the outcome is persisted where it was generated.
    """
    client = _daemon_client(no_daemon)
    if client:
        ok, result = client.run(
            query=query,
            cwd=str(Path.cwd()),
            session_name=SESSION_NAME,
            no_context=no_context,
        )
        if ok and result.get("command"):
            return result["command"], client
        _report_daemon_fallback(result, verbose)

    agent, _, inputs = _direct_setup(no_context, verbose)
    try:
        return agent.generate_command(query, **inputs), None
    except Exception as e:
        typer.echo(f"Error generating command: {e}", err=True)
        raise typer.Exit(1)


def _persist(command: str, output: str, exit_code: int, client: Optional[DaemonClient]) -> None:
    """
    Save the executed command as context for the next invocation: in the
    daemon that generated it, or on disk when it was generated directly or
    the daemon has gone away since.
    """
    trimmed_output = trim_output(output, max_lines=30, max_chars=2000)
    if client is None or not client.save_session(SESSION_NAME, command, trimmed_output, exit_code):
        Session(session_name=SESSION_NAME).save(command, trimmed_output, exit_code)


@app.command()
def ask(
    query: str = typer.Argument(..., help="Question about previous command output"),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Show detailed output"),
    no_context: bool = typer.Option(False, "--no-context", help="Ignore previous context"),
    steps: Optional[int] = typer.Option(None, "--steps", "--step", min=0, max=10, help=f"Reasoning steps (0-10, default {DEFAULT_ASK_STEPS}; 0 = fast single tool call)"),
    no_daemon: bool = typer.Option(False, "--no-daemon", help="Force direct mode (no daemon)"),
) -> None:
    """
    Ask a question about the previous command output (no execution).

    Multi-step reasoning (default, 3 steps):
        code-djinn ask "what files were modified?"

    Fast single tool call:
        code-djinn ask "what files were modified?" --steps 0

    More steps for harder questions:
        code-djinn ask "explain the error" --steps 6 -v

    Skill directives (leading /skill tokens):
        code-djinn ask "/search where is the auth middleware?"
    """
    query, skill = _resolve_skill(query)
    # An explicit --steps/--step wins (0 = fast single-shot); otherwise the
    # skill's budget, else DEFAULT_ASK_STEPS.
    if steps is not None:
        effective_steps = steps
    elif skill and skill.steps > 0:
        effective_steps = skill.steps
    else:
        effective_steps = DEFAULT_ASK_STEPS
    if verbose and skill:
        typer.echo(f"[skill: {skill.name} - steps={skill.steps}, extra_commands={skill.extra_commands}]", err=True)

    result = _answer(query, skill, effective_steps, no_context, verbose, no_daemon)

    if verbose:
        _render_tool_calls(result.get("tool_calls", []))
    _print_answer(result.get("answer", ""))


EMPTY_ANSWER_MESSAGE = (
    "No answer: the model returned no text (it may have spent its token budget "
    "thinking). Try rephrasing, or use more --steps."
)


def _print_answer(answer: str) -> None:
    """Print the answer; render markdown on a terminal, raw text when piped."""
    if not answer.strip():
        typer.echo(EMPTY_ANSWER_MESSAGE, err=True)
        raise typer.Exit(1)
    if not sys.stdout.isatty():
        typer.echo(answer)
        return
    # rich costs ~30ms to import; only interactive output pays for it.
    from rich.console import Console
    from rich.markdown import Markdown

    Console().print(Markdown(answer, code_theme="ansi_dark"))


@app.command()
def run(
    query: str = typer.Argument(..., help="Prompt to generate and execute command"),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Show detailed output"),
    silent: bool = typer.Option(False, "--silent", help="Suppress echoing the generated command"),
    no_confirm: bool = typer.Option(False, "--no-confirm", help="Skip safety confirmation"),
    no_context: bool = typer.Option(False, "--no-context", help="Ignore previous context"),
    no_daemon: bool = typer.Option(False, "--no-daemon", help="Force direct mode (no daemon)"),
    steps: int = typer.Option(0, "--steps", "--step", min=0, help="Tool call budget (currently only 0 supported)"),
    add_context: Optional[str] = typer.Option(None, "--add-context", help="Add files to context (comma-separated)"),
) -> None:
    """
    Generate and execute a shell command.

    Example: code-djinn run "find all python files modified today"

    Performance: Single-shot LLM call, command execution streams output in real-time.
    """
    # Validate steps parameter (Phase 1: single-shot only)
    if steps != 0:
        typer.echo("WARNING: Only --steps 0 supported. Using single-shot mode.", err=True)

    # Handle --add-context flag (add files before running)
    if add_context:
        files = [f.strip() for f in add_context.split(",")]
        added = get_file_context_manager().add_files(files, parse_duration("10m"))
        if added['added'] and verbose:
            typer.echo(f"[Added {len(added['added'])} file(s) to context]")
        for err in added['errors']:
            typer.echo(f"[Context error: {err}]", err=True)

    command, client = _generate(query, no_context, verbose, no_daemon)

    # Echo command unless configured to stay silent
    if not silent:
        typer.echo(f"→ {command}\n")

    # Safety check - user confirmation for dangerous commands
    if not no_confirm and not check_and_confirm(command):
        typer.echo("Cancelled by user.", err=True)
        raise typer.Exit(1)

    # Execute and capture output (performance: streams to terminal in real-time)
    exit_code, output = execute_command(command, cwd=Path.cwd())

    # Save to session for next command
    if not no_context:
        _persist(command, output, exit_code, client)

    # Exit with command's actual exit code (preserves shell semantics)
    raise typer.Exit(exit_code)


@app.command()
def settings(
    action: str = typer.Argument(..., help="Action: init, show, edit, list-skills, add-skill, show-skill, edit-skill, remove-skill"),
    name: str = typer.Argument(None, help="Skill name (for skill actions)"),
) -> None:
    """
    Manage Code Djinn configuration and skills.

    Config actions:
        init          - Interactive configuration wizard
        show          - Display current configuration
        edit          - Open config file in $EDITOR

    Skill actions:
        list-skills   - List all defined skills
        add-skill     - Create a new skill (interactive wizard)
        show-skill    - Display a skill's YAML
        edit-skill    - Open skill file in $EDITOR
        remove-skill  - Delete a skill

    Performance: Lazy imports to avoid startup overhead.
    """
    skill_actions = {"list-skills", "add-skill", "show-skill", "edit-skill", "remove-skill"}
    if action in skill_actions:
        from codedjinn.ui.skill_commands import handle_skill
        handle_skill(action, name)
    else:
        from codedjinn.ui.config_commands import handle_config
        handle_config(action)


@app.command()
def daemon(
    action: str = typer.Argument(..., help="Action: start, stop, status, restart"),
) -> None:
    """
    Manage the Code Djinn daemon.

    Actions:
        start   - Start daemon in background
        stop    - Stop running daemon
        status  - Show daemon status
        restart - Restart daemon
    """
    client = DaemonClient()
    
    if action == "start":
        if client.is_daemon_running():
            typer.echo("Daemon is already running")
        else:
            typer.echo("Starting daemon...")
            if client.ensure_daemon_running(auto_start=True):
                typer.echo("Daemon started")
            else:
                typer.echo("Failed to start daemon", err=True)
                raise typer.Exit(1)
    
    elif action == "stop":
        if not client.is_daemon_running():
            typer.echo("Daemon is not running")
        else:
            typer.echo("Stopping daemon...")
            if client.shutdown():
                typer.echo("Daemon stopped")
            else:
                typer.echo("Failed to stop daemon", err=True)
                raise typer.Exit(1)
    
    elif action == "status":
        stats = client.health()
        if stats:
            typer.echo("Daemon status: running")
            typer.echo(f"  Uptime: {stats.get('uptime_seconds', 0):.0f}s")
            typer.echo(f"  Cached contexts: {stats.get('cached_contexts', 0)}")
            typer.echo(f"  Active sessions: {stats.get('active_sessions', 0)}")
        else:
            typer.echo("Daemon status: not running")
    
    elif action == "restart":
        if client.is_daemon_running():
            typer.echo("Stopping daemon...")
            client.shutdown()
            time.sleep(0.5)
        typer.echo("Starting daemon...")
        if client.ensure_daemon_running(auto_start=True):
            typer.echo("Daemon restarted")
        else:
            typer.echo("Failed to restart daemon", err=True)
            raise typer.Exit(1)
    
    else:
        typer.echo(f"Unknown action: {action}", err=True)
        typer.echo("Valid actions: start, stop, status, restart", err=True)
        raise typer.Exit(1)


@app.command()
def context(
    action: str = typer.Argument(..., help="Action: add, list, drop, clear"),
    files: Optional[list[str]] = typer.Argument(None, help="Files for add/drop actions"),
    duration: str = typer.Option("10m", "--duration", "-d", help="Duration for add (e.g., 10m, 1h, 1d)"),
) -> None:
    """
    Manage file context for Code Djinn.

    Actions:
        add   - Add files to context
        list  - Show files in context
        drop  - Remove files from context
        clear - Clear all file context

    Examples:
        code-djinn context add src/main.py --duration 30m
        code-djinn context list
        code-djinn context drop src/main.py
        code-djinn context clear

    Performance: Lazy import context_commands to avoid startup overhead.
    """
    from codedjinn.ui.context_commands import handle_context
    handle_context(action, files=files, duration=duration)


def main() -> None:
    """Entry point for console script mapping."""
    app()


if __name__ == "__main__":
    main()
