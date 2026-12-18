"""CLI behaviour when the daemon fails: direct fallback, session routing, exit codes."""

from unittest.mock import MagicMock

import pytest
from typer.testing import CliRunner

import codedjinn.skills
from codedjinn.core.session import Session
from codedjinn.ui import cli


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    """Keep session files off the real ~/.local."""
    monkeypatch.setenv("HOME", str(tmp_path))


class FakeDaemonClient:
    def __init__(self, run_result, save_ok=True):
        self.run_result = run_result
        self.save_ok = save_ok
        self.saved = []

    def run(self, **kwargs):
        return self.run_result

    def save_session(self, *args):
        self.saved.append(args)
        return self.save_ok


def invoke_run(monkeypatch, client, direct_command="ls -1", exit_code=3):
    agent = MagicMock()
    agent.generate_command.return_value = direct_command
    monkeypatch.setattr(cli, "_daemon_client", lambda no_daemon: client)
    monkeypatch.setattr(cli, "_direct_setup", lambda no_context, verbose: (agent, None, {}))
    monkeypatch.setattr(cli, "execute_command", lambda command, cwd: (exit_code, "out"))
    return CliRunner().invoke(cli.app, ["run", "list files", "--no-confirm"])


def test_run_falls_back_to_direct_mode_and_saves_to_disk(monkeypatch):
    client = FakeDaemonClient(run_result=(False, {"error": "timed out"}))

    result = invoke_run(monkeypatch, client)

    assert result.exit_code == 3
    assert "ls -1" in result.output
    assert client.saved == []
    assert Session("default").load_previous().command == "ls -1"


def test_run_saves_daemon_generated_command_in_daemon(monkeypatch):
    client = FakeDaemonClient(run_result=(True, {"command": "ls -a"}))

    result = invoke_run(monkeypatch, client)

    assert result.exit_code == 3
    assert [saved[1] for saved in client.saved] == ["ls -a"]
    assert Session("default").load_previous() is None


def test_run_saves_to_disk_when_daemon_save_fails(monkeypatch):
    client = FakeDaemonClient(run_result=(True, {"command": "ls -a"}), save_ok=False)

    result = invoke_run(monkeypatch, client)

    assert result.exit_code == 3
    assert Session("default").load_previous().command == "ls -a"


def test_ask_reports_malformed_skill_instead_of_traceback(monkeypatch):
    def broken_skill(query, skills_dir):
        raise ValueError("Skill 'search': malformed YAML frontmatter")

    monkeypatch.setattr(codedjinn.skills, "resolve_skill", broken_skill)

    result = CliRunner().invoke(cli.app, ["ask", "/search where?"])

    assert result.exit_code == 1
    assert "malformed YAML frontmatter" in result.output
    assert result.exception is None or isinstance(result.exception, SystemExit)
