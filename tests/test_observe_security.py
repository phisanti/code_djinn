"""Ask mode must stay read-only and must not leak secrets to the model."""

import subprocess
import sys

import pytest

from codedjinn.tools.ask_executor import AskToolExecutor
from codedjinn.tools.observe_executor import ObserveExecutor


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A fake $HOME holding the usual secrets."""
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh" / "id_rsa").write_text("PRIVATE KEY")
    (home / ".config" / "codedjinn").mkdir(parents=True)
    (home / ".config" / "codedjinn" / "config.cfg").write_text("api_key = secret")
    monkeypatch.setenv("HOME", str(home))
    return home


@pytest.fixture
def project(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "README.md").write_text("hello\nworld\n")
    (project / ".env").write_text("TOKEN=secret")
    (project / "server.pem").write_text("CERT")
    return project


@pytest.mark.parametrize("command", [
    # Shell operators and substitution.
    "cat a; touch x",
    "ls && rm -rf x",
    "ls || touch x",
    "ls & touch x",
    "ls $(touch y)",
    "ls `touch y`",
    "ls\ntouch x",
    "echo hi > ~/.bashrc",
    "echo hi >> notes",
    "cat < README.md",
    "ls 2>&1",
    # Pipes into non-allowlisted programs.
    "cat a | sh",
    "ls | xargs rm",
    # Wrappers and interpreters.
    "env touch x",
    "awk 'BEGIN{system(\"touch x\")}'",
    "printenv",
    "/bin/rm x",
    # Writing or executing flags on allowed commands.
    "find . -delete",
    "find . -exec rm {} ;",
    "find . -execdir rm {} +",
    "find . -fprint out",
    "sed -i s/a/b/ README.md",
    "sed -n 1e README.md",
    "sed 's/a/b/w out' README.md",
    "sort -o out README.md",
    "sort -uo out README.md",
    "sort --output=out README.md",
    "tree -o out",
    "uniq README.md out",
    "rg --pre sh foo .",
    "rg --pre=sh foo .",
    "file -C",
    # Git writes and code-running globals.
    "git branch -D main",
    "git branch -d main",
    "git branch -m new",
    "git branch feature",
    "git tag v1",
    "git tag -d v1",
    "git remote add evil https://example.com",
    "git remote set-url origin x",
    "git remote remove origin",
    "git config user.name x",
    "git config --get user.name",
    "git stash",
    "git checkout .",
    "git reset --hard",
    "git clean -fd",
    "git -c core.pager=sh log",
    "git diff --output=out",
    "git log --output out",
    "semquery index .",
])
def test_rejects_commands_that_write_or_execute(command, tmp_path):
    executor = ObserveExecutor(cwd=str(tmp_path))

    assert not executor.is_command_safe(command)
    assert "not allowed" in executor.execute_observe_command(command)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("command", [
    "cat ~/.ssh/id_rsa",
    "head -5 ~/.ssh/id_rsa",
    "ls ~/.ssh",
    "cat ~/.config/codedjinn/config.cfg",
    "grep -f ~/.ssh/id_rsa README.md",
    "grep --file=~/.ssh/id_rsa README.md",
    "cat .env",
    "cat server.pem",
    "git diff --no-index ~/.ssh/id_rsa README.md",
])
def test_rejects_sensitive_path_arguments(command, home, project):
    executor = ObserveExecutor(cwd=str(project))

    result = executor.execute_observe_command(command)

    assert "protected path" in result
    assert "PRIVATE KEY" not in result


@pytest.mark.parametrize("command", [
    "grep -r KEY ~/.config",
    "rg foo ~",
    "find ~ -name id_rsa",
    "ls -R ~",
    "ls ..",
    "cat /etc/hosts",
    "rg --ignore-file=/etc/hosts foo",
    "cat README.md | grep -f /etc/hosts",
])
def test_rejects_paths_outside_cwd(command, home, project):
    executor = ObserveExecutor(cwd=str(project))

    result = executor.execute_observe_command(command)

    assert "outside the working directory" in result
    assert "PRIVATE KEY" not in result


def test_rejects_symlink_escaping_cwd_in_observe_command(home, project):
    (project / "link").symlink_to(home)

    result = ObserveExecutor(cwd=str(project)).execute_observe_command("ls -R link")

    assert "outside the working directory" in result


def test_allows_paths_inside_cwd(project):
    (project / "sub").mkdir()
    (project / "sub" / "a.txt").write_text("needle")
    executor = ObserveExecutor(cwd=str(project))

    assert "needle" in executor.execute_observe_command("grep -r needle sub")
    assert "needle" in executor.execute_observe_command(f"cat {project}/sub/a.txt")


def test_rejects_symlink_to_secret_in_observe_command(home, project):
    (project / "notes.txt").symlink_to(home / ".ssh" / "id_rsa")

    result = ObserveExecutor(cwd=str(project)).execute_observe_command("cat notes.txt")

    assert "protected path" in result


@pytest.mark.parametrize("command", [
    "git status",
    "git log --oneline -5",
    "git branch",
    "git branch -a",
    "git branch --list",
    "git tag",
    "git tag -l",
    "git remote -v",
    "ps aux | grep python",
    "rg --files | rg config",
    "rg -n --hidden --glob '!.git' foo .",
    "top -l 1 | head -20",
    "sed -n '10,20p' README.md",
    "sort README.md | uniq -c",
    "find . -name '*.py' -type f",
])
def test_allows_read_only_commands(command):
    assert ObserveExecutor().is_command_safe(command)


def test_runs_pipeline_without_shell(project):
    executor = ObserveExecutor(cwd=str(project))

    assert executor.execute_observe_command("cat README.md | grep wor").strip() == "world"
    # Quoted operators are plain arguments: nothing is redirected or chained.
    assert executor.execute_observe_command("echo 'a > b; touch c'").strip() == "a > b; touch c"
    assert sorted(p.name for p in project.iterdir()) == [".env", "README.md", "server.pem"]


def test_reports_missing_program(tmp_path, monkeypatch):
    monkeypatch.setitem(ObserveExecutor.SAFE_COMMANDS, "definitely-not-installed", frozenset())

    result = ObserveExecutor(cwd=str(tmp_path)).execute_observe_command("definitely-not-installed")

    assert result.startswith("Error: Command not found")


def test_skill_extra_commands_keep_their_write_flags_blocked():
    plain = ObserveExecutor()
    with_fd = ObserveExecutor(extra_commands=["fd", "unknown"])

    assert not plain.is_command_safe("fd foo")
    assert with_fd.is_command_safe("fd foo")
    assert not with_fd.is_command_safe("fd foo -x rm")
    assert not with_fd.is_command_safe("fd foo --exec-batch rm")
    assert not with_fd.is_command_safe("unknown")


def test_tools_do_not_import_skills():
    code = (
        "import sys, codedjinn.tools.observe_executor; "
        "sys.exit('codedjinn.skills' in sys.modules)"
    )
    assert subprocess.run([sys.executable, "-c", code]).returncode == 0


@pytest.mark.parametrize("path", [
    "~/.ssh/id_rsa",
    "~/.config/codedjinn/config.cfg",
    "../home/.ssh/id_rsa",
    "/etc/passwd",
    ".env",
    "server.pem",
])
def test_read_file_rejects_paths_outside_cwd_or_sensitive(path, home, project):
    result = AskToolExecutor(cwd=str(project)).execute_read_file(path)

    assert result.startswith("Error: Cannot read file")
    assert "PRIVATE KEY" not in result


def test_read_file_rejects_symlink_escaping_cwd(home, project, tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("outside")
    (project / "link.txt").symlink_to(outside)
    (project / "key-link").symlink_to(home / ".ssh" / "id_rsa")
    executor = AskToolExecutor(cwd=str(project))

    assert "Cannot read file" in executor.execute_read_file("link.txt")
    assert "Cannot read file" in executor.execute_read_file("key-link")


def test_read_file_allows_cwd_tree(project):
    (project / "src").mkdir()
    (project / "src" / "main.py").write_text("print('hi')")
    executor = AskToolExecutor(cwd=str(project))

    assert executor.execute_read_file("README.md") == "hello\nworld\n"
    assert executor.execute_read_file(str(project / "src" / "main.py")) == "print('hi')"
