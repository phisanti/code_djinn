"""Tests for project detection, file context persistence and XML building."""

import json
import os
import subprocess
import time

import pytest

from codedjinn.context import contextualiser
from codedjinn.context.contextualiser import (
    build_localproject_context_xml,
    build_session_context_xml,
    build_system_context_xml,
)
from codedjinn.context.sources.files import FileContextManager
from codedjinn.context.sources.project import LocalProjectContext, ProjectDetector
from codedjinn.context.sources.shell import SystemContext


def git(repo, *args):
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", "-c", "commit.gpgsign=false", *args],
        cwd=repo, check=True, capture_output=True,
    )


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q")
    (tmp_path / "a.txt").write_text("a")
    git(tmp_path, "add", "a.txt")
    git(tmp_path, "commit", "-q", "-m", "init")
    return tmp_path


@pytest.fixture
def manager(tmp_path):
    """FileContextManager storing into tmp_path (no home-dir side effects)."""
    mgr = FileContextManager.__new__(FileContextManager)
    mgr.session_name = "default"
    mgr.storage_file = tmp_path / "s.json"
    return mgr


def test_git_status_clean(repo):
    assert ProjectDetector()._detect_git_status(str(repo)) == "clean"


def test_git_status_staged_add_not_clean(repo):
    (repo / "b.txt").write_text("b")
    git(repo, "add", "b.txt")
    assert ProjectDetector()._detect_git_status(str(repo)) == "modified: 1 file"


def test_git_status_staged_delete_and_untracked(repo):
    git(repo, "rm", "-q", "a.txt")
    (repo / "u.txt").write_text("u")
    status = ProjectDetector()._detect_git_status(str(repo))
    assert status == "modified: 1 file, untracked: 1 file"


def test_git_detected_from_subdirectory(repo):
    sub = repo / "pkg" / "inner"
    sub.mkdir(parents=True)
    detector = ProjectDetector()
    assert detector._detect_git_status(str(sub)) == "clean"
    assert detector._detect_git_branch(str(sub))


def test_virtual_env_uses_directory_not_cwd(tmp_path, monkeypatch):
    (tmp_path / ".venv").mkdir()
    monkeypatch.chdir(os.path.dirname(str(tmp_path)))
    detector = ProjectDetector()
    assert detector._detect_virtual_env(str(tmp_path), env={}) == "inactive: .venv"
    assert detector._detect_virtual_env(str(tmp_path / ".venv"), env={}) is None


def test_virtual_env_from_passed_env(tmp_path):
    detector = ProjectDetector()
    assert detector._detect_virtual_env(str(tmp_path), env={"CONDA_DEFAULT_ENV": "x"}) == "active: x"
    assert detector._detect_virtual_env(str(tmp_path), env={"VIRTUAL_ENV": "/a/venv1"}) == "active: venv1"


def test_makefile_skips_assignments_and_special_targets(tmp_path):
    (tmp_path / "Makefile").write_text(
        "CC := gcc\n"
        "A ?= b:c\n"
        "B += x\n"
        "C ::= y\n"
        "D = z\n"
        ".PHONY: build test\n"
        "%.o: %.c\n"
        "\t$(CC) -c $<\n"
        "# Build everything\n"
        "build: deps\n"
        "\techo build\n"
        "test: build  # run tests\n"
    )
    assert ProjectDetector()._parse_makefile(str(tmp_path)) == [
        {"cmd": "build", "desc": "Build everything"},
        {"cmd": "test", "desc": "run tests"},
    ]


def test_expired_pruning_persists_only_when_changed(manager, tmp_path):
    now = time.time()
    entry = {"path": "/x", "display_path": "x", "added_at": now, "expires_at": now + 100, "size_bytes": 1}
    manager._save_metadata([entry])
    mtime = manager.storage_file.stat().st_mtime_ns
    manager.get_context()
    assert manager.storage_file.stat().st_mtime_ns == mtime

    manager._save_metadata([entry, {**entry, "expires_at": now - 1}])
    manager.get_context()
    assert len(json.loads(manager.storage_file.read_text())["files"]) == 1
    assert not list(tmp_path.glob("*.tmp"))


def test_direct_mode_loads_file_content(manager, tmp_path, monkeypatch):
    target = tmp_path / "note.txt"
    target.write_text("hello content")
    now = time.time()
    manager._save_metadata([{
        "path": str(target), "display_path": "note.txt", "added_at": now,
        "expires_at": now + 100, "size_bytes": 13,
    }])
    monkeypatch.setattr(contextualiser, "get_file_context_manager", lambda: manager)
    ctx = contextualiser.contextualise(
        "macOS", "zsh", str(tmp_path), include_shellhist=False, include_localproject=False
    )
    assert "hello content" in ctx.file_xml
    assert "Content not loaded" not in ctx.file_xml


def test_xml_escaping():
    sys_xml = build_system_context_xml(SystemContext(os_name="macOS", shell="zsh"), "/a/<b>&c")
    assert "/a/&lt;b&gt;&amp;c" in sys_xml

    session_xml = build_session_context_xml(
        {"command": "echo '</executed>' && x", "exit_code": 0, "output": "o"}
    )
    assert "</executed>'" not in session_xml
    assert "&lt;/executed&gt;" in session_xml

    proj_xml = build_localproject_context_xml(LocalProjectContext(
        virtual_env="active: <e>", git_branch="a<b", git_status="clean",
        makefile_commands=[{"cmd": "x&y", "desc": "<d>"}],
    ))
    assert "<e>" not in proj_xml
    assert "x&amp;y: &lt;d&gt;" in proj_xml
