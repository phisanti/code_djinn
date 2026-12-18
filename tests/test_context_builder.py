"""Tests for smart context detection."""

import os
import tempfile
from pathlib import Path
from unittest.mock import Mock, MagicMock
from codedjinn.context.sources.project import (
    ProjectDetector,
    LocalProjectContext,
)
from codedjinn.context.contextualiser import build_localproject_context_xml


def test_detect_python_project():
    """Test detection of Python project."""
    with tempfile.TemporaryDirectory() as tmpdir:
        # Create a requirements.txt file
        Path(tmpdir, "requirements.txt").touch()

        detector = ProjectDetector(cache_ttl=0)  # Disable cache for testing
        context = detector.get_context(tmpdir)

        assert context.project_type == "python"


def test_detect_python_project_pyproject():
    """Test detection of Python project with pyproject.toml."""
    with tempfile.TemporaryDirectory() as tmpdir:
        # Create a pyproject.toml file
        Path(tmpdir, "pyproject.toml").touch()

        detector = ProjectDetector(cache_ttl=0)
        context = detector.get_context(tmpdir)

        assert context.project_type == "python"


def test_detect_node_project():
    """Test detection of Node.js project."""
    with tempfile.TemporaryDirectory() as tmpdir:
        # Create a package.json file
        Path(tmpdir, "package.json").touch()

        detector = ProjectDetector(cache_ttl=0)
        context = detector.get_context(tmpdir)

        assert context.project_type == "node"


def test_detect_rust_project():
    """Test detection of Rust project."""
    with tempfile.TemporaryDirectory() as tmpdir:
        # Create a Cargo.toml file
        Path(tmpdir, "Cargo.toml").touch()

        detector = ProjectDetector(cache_ttl=0)
        context = detector.get_context(tmpdir)

        assert context.project_type == "rust"


def test_detect_r_project():
    """Test detection of R package."""
    with tempfile.TemporaryDirectory() as tmpdir:
        # Create a DESCRIPTION file (R package marker)
        Path(tmpdir, "DESCRIPTION").touch()

        detector = ProjectDetector(cache_ttl=0)
        context = detector.get_context(tmpdir)

        assert context.project_type == "r"


def test_detect_go_project():
    """Test detection of Go project."""
    with tempfile.TemporaryDirectory() as tmpdir:
        # Create a go.mod file
        Path(tmpdir, "go.mod").touch()

        detector = ProjectDetector(cache_ttl=0)
        context = detector.get_context(tmpdir)

        assert context.project_type == "go"


def test_detect_java_project():
    """Test detection of Java project."""
    with tempfile.TemporaryDirectory() as tmpdir:
        # Create a pom.xml file
        Path(tmpdir, "pom.xml").touch()

        detector = ProjectDetector(cache_ttl=0)
        context = detector.get_context(tmpdir)

        assert context.project_type == "java"


def test_detect_makefile_commands():
    """Test Makefile parsing with inline and above-line comments."""
    with tempfile.TemporaryDirectory() as tmpdir:
        makefile_content = """# Install all dependencies
install:
\tpip install -r requirements.txt

test:  # Run pytest suite
\tpytest

build: # Build the project
\tpython -m build

.PHONY: install test build
"""
        Path(tmpdir, "Makefile").write_text(makefile_content)

        detector = ProjectDetector(cache_ttl=0)
        context = detector.get_context(tmpdir)

        # Should find 3 commands (skip .PHONY)
        assert len(context.makefile_commands) == 3

        # Check install command (above-line comment)
        install_cmd = next(c for c in context.makefile_commands if c['cmd'] == 'install')
        assert 'dependencies' in install_cmd['desc'].lower()

        # Check test command (inline comment)
        test_cmd = next(c for c in context.makefile_commands if c['cmd'] == 'test')
        assert 'pytest' in test_cmd['desc'].lower()

        # Check build command (inline comment)
        build_cmd = next(c for c in context.makefile_commands if c['cmd'] == 'build')
        assert 'build' in build_cmd['desc'].lower()


def test_makefile_lowercase():
    """Test that lowercase 'makefile' is also detected."""
    with tempfile.TemporaryDirectory() as tmpdir:
        makefile_content = """all:
\techo "hello"
"""
        Path(tmpdir, "makefile").write_text(makefile_content)

        detector = ProjectDetector(cache_ttl=0)
        context = detector.get_context(tmpdir)

        assert len(context.makefile_commands) == 1
        assert context.makefile_commands[0]['cmd'] == 'all'


def test_makefile_no_description():
    """Test Makefile parsing with targets that have no description."""
    with tempfile.TemporaryDirectory() as tmpdir:
        makefile_content = """install:
\tpip install -r requirements.txt

test:
\tpytest
"""
        Path(tmpdir, "Makefile").write_text(makefile_content)

        detector = ProjectDetector(cache_ttl=0)
        context = detector.get_context(tmpdir)

        assert len(context.makefile_commands) == 2
        # Should have empty descriptions
        assert context.makefile_commands[0]['desc'] == ""
        assert context.makefile_commands[1]['desc'] == ""


def test_build_project_context_xml():
    """Test XML generation from LocalProjectContext."""
    context = LocalProjectContext(
        project_type="python",
        virtual_env="active: codedjinn_dev",
        git_branch="master",
        git_status="modified: 2 files",
        key_files=["Makefile", "pyproject.toml"],
        makefile_commands=[
            {"cmd": "install", "desc": "Install dependencies"},
            {"cmd": "test", "desc": "Run tests"}
        ]
    )

    xml = build_localproject_context_xml(context)

    # Check XML structure (simplified format)
    assert "<localproject_context>" in xml
    assert "<type>python</type>" in xml
    assert "<virtual_env>active: codedjinn_dev</virtual_env>" in xml
    assert "<git_branch>master</git_branch>" in xml
    assert "<cmd>install: Install dependencies</cmd>" in xml
    assert "</localproject_context>" in xml


def test_build_project_context_partial():
    """Test XML generation with only some fields populated."""
    context = LocalProjectContext(
        project_type="node",
        key_files=["package.json"]
    )

    xml = build_localproject_context_xml(context)

    # Should only include populated fields
    assert "<type>node</type>" in xml
    assert "<key_files>package.json</key_files>" in xml
    # Should not include empty sections
    assert "<virtual_env>" not in xml
    assert "<git_branch>" not in xml


def test_caching():
    """Test that context is cached and reused."""
    with tempfile.TemporaryDirectory() as tmpdir:
        Path(tmpdir, "package.json").touch()

        detector = ProjectDetector(cache_ttl=10)

        # First call
        context1 = detector.get_context(tmpdir)
        assert context1.project_type == "node"

        # Remove file (but cache should still return node)
        os.remove(Path(tmpdir, "package.json"))

        # Second call (should use cache)
        context2 = detector.get_context(tmpdir)
        assert context2.project_type == "node"  # From cache!

        # Check it's the same object
        assert context1 is context2


def test_cache_invalidation():
    """Test that cache expires after TTL."""
    with tempfile.TemporaryDirectory() as tmpdir:
        Path(tmpdir, "package.json").touch()

        detector = ProjectDetector(cache_ttl=0)  # Immediate expiration

        # First call
        context1 = detector.get_context(tmpdir)
        assert context1.project_type == "node"

        # Remove file
        os.remove(Path(tmpdir, "package.json"))

        # Second call (cache expired, should detect no project)
        context2 = detector.get_context(tmpdir)
        assert context2.project_type is None


def test_conda_env_detection(monkeypatch):
    """Test conda environment detection."""
    # Clear all env vars first
    monkeypatch.delenv("CONDA_DEFAULT_ENV", raising=False)
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)

    # Mock CONDA_DEFAULT_ENV environment variable
    monkeypatch.setenv("CONDA_DEFAULT_ENV", "codedjinn_dev")

    detector = ProjectDetector(cache_ttl=0)
    context = detector.get_context()

    assert context.virtual_env == "active: codedjinn_dev"


def test_virtualenv_detection(monkeypatch):
    """Test virtualenv detection."""
    # Clear conda env first
    monkeypatch.delenv("CONDA_DEFAULT_ENV", raising=False)
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)

    # Mock VIRTUAL_ENV environment variable
    monkeypatch.setenv("VIRTUAL_ENV", "/path/to/myenv")

    detector = ProjectDetector(cache_ttl=0)
    context = detector.get_context()

    assert context.virtual_env == "active: myenv"


def test_inactive_venv_detection(monkeypatch):
    """Test detection of inactive venv directory."""
    # Clear environment variables to avoid detecting active envs
    monkeypatch.delenv("CONDA_DEFAULT_ENV", raising=False)
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)

    with tempfile.TemporaryDirectory() as tmpdir:
        # Create a venv directory in current working directory
        # (not in tmpdir, but in the directory we're detecting from)
        orig_cwd = os.getcwd()
        try:
            os.chdir(tmpdir)
            venv_dir = Path("venv")
            venv_dir.mkdir()

            detector = ProjectDetector(cache_ttl=0)
            context = detector.get_context(".")

            assert context.virtual_env == "inactive: venv"
        finally:
            os.chdir(orig_cwd)


def test_key_files_detection():
    """Test detection of key files."""
    with tempfile.TemporaryDirectory() as tmpdir:
        # Create several key files
        Path(tmpdir, "Makefile").touch()
        Path(tmpdir, "docker-compose.yml").touch()
        Path(tmpdir, "Dockerfile").touch()

        detector = ProjectDetector(cache_ttl=0)
        context = detector.get_context(tmpdir)

        assert "Makefile" in context.key_files
        assert "docker-compose.yml" in context.key_files
        assert "Dockerfile" in context.key_files


def test_no_project_detected(monkeypatch):
    """Test behavior when no project type is detected."""
    # Clear environment variables
    monkeypatch.delenv("CONDA_DEFAULT_ENV", raising=False)
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)

    with tempfile.TemporaryDirectory() as tmpdir:
        # Empty directory
        detector = ProjectDetector(cache_ttl=0)
        context = detector.get_context(tmpdir)

        assert context.project_type is None
        assert context.virtual_env is None
        assert context.git_branch is None
        assert context.git_status is None
        assert len(context.key_files) == 0
        assert len(context.makefile_commands) == 0


def test_git_status_clean(monkeypatch):
    """Test git status detection for clean repo."""
    with tempfile.TemporaryDirectory() as tmpdir:
        # Create .git directory to simulate git repo
        git_dir = Path(tmpdir, ".git")
        git_dir.mkdir()

        # Mock subprocess.run to return clean status
        def mock_run(*args, **kwargs):
            result = Mock()
            result.returncode = 0
            result.stdout = ""  # Empty means clean
            return result

        monkeypatch.setattr("subprocess.run", mock_run)

        detector = ProjectDetector(cache_ttl=0)
        context = detector.get_context(tmpdir)

        assert context.git_status == "clean"


def test_git_status_modified(monkeypatch):
    """Test git status detection for modified files."""
    with tempfile.TemporaryDirectory() as tmpdir:
        # Create .git directory
        git_dir = Path(tmpdir, ".git")
        git_dir.mkdir()

        # Mock subprocess.run to return modified status
        def mock_run(cmd, *args, **kwargs):
            result = Mock()
            result.returncode = 0
            if "status" in cmd:
                result.stdout = " M test.txt\n"  # Modified file
            return result

        monkeypatch.setattr("subprocess.run", mock_run)

        detector = ProjectDetector(cache_ttl=0)
        context = detector.get_context(tmpdir)

        assert "modified" in context.git_status
        assert "1 file" in context.git_status


def test_git_status_untracked(monkeypatch):
    """Test git status detection for untracked files."""
    with tempfile.TemporaryDirectory() as tmpdir:
        # Create .git directory
        git_dir = Path(tmpdir, ".git")
        git_dir.mkdir()

        # Mock subprocess.run to return untracked status
        def mock_run(cmd, *args, **kwargs):
            result = Mock()
            result.returncode = 0
            if "status" in cmd:
                result.stdout = "?? untracked.txt\n"  # Untracked file
            return result

        monkeypatch.setattr("subprocess.run", mock_run)

        detector = ProjectDetector(cache_ttl=0)
        context = detector.get_context(tmpdir)

        assert "untracked" in context.git_status
        assert "1 file" in context.git_status


def test_git_branch_detection(monkeypatch):
    """Test git branch detection."""
    with tempfile.TemporaryDirectory() as tmpdir:
        # Create .git directory
        git_dir = Path(tmpdir, ".git")
        git_dir.mkdir()

        # Mock subprocess.run to return branch name
        def mock_run(cmd, *args, **kwargs):
            result = Mock()
            result.returncode = 0
            # Handle both branch and status commands
            if "branch" in cmd:
                result.stdout = "master\n"
            elif "status" in cmd:
                result.stdout = ""  # Clean status
            return result

        monkeypatch.setattr("subprocess.run", mock_run)

        detector = ProjectDetector(cache_ttl=0)
        context = detector.get_context(tmpdir)

        assert context.git_branch == "master"


def test_special_makefile_targets_skipped():
    """Test that special Makefile targets are skipped."""
    with tempfile.TemporaryDirectory() as tmpdir:
        makefile_content = """.PHONY: test
.SUFFIXES: .c .o
%.o: %.c
\tgcc -c $<

test:
\tpytest

$(VAR): dep
\techo "var"
"""
        Path(tmpdir, "Makefile").write_text(makefile_content)

        detector = ProjectDetector(cache_ttl=0)
        context = detector.get_context(tmpdir)

        # Should only find 'test' target (skip .PHONY, .SUFFIXES, %, $)
        assert len(context.makefile_commands) == 1
        assert context.makefile_commands[0]['cmd'] == 'test'


def test_multiple_key_files():
    """Test detection of multiple key files including R package markers."""
    with tempfile.TemporaryDirectory() as tmpdir:
        # Create a mix of project files
        Path(tmpdir, "DESCRIPTION").touch()  # R package
        Path(tmpdir, "Makefile").touch()
        Path(tmpdir, "requirements.txt").touch()  # Python
        Path(tmpdir, ".github").mkdir()
        Path(tmpdir, ".github/workflows").mkdir()

        detector = ProjectDetector(cache_ttl=0)
        context = detector.get_context(tmpdir)

        # Should detect one project type (python detected first due to requirements.txt order)
        # The detection logic uses first-match, so it depends on marker order
        assert context.project_type in ["python", "r"]

        # Should detect multiple key files
        assert "DESCRIPTION" in context.key_files
        assert "Makefile" in context.key_files
        assert "requirements.txt" in context.key_files
        assert ".github/workflows" in context.key_files


def test_r_package_exclusive():
    """Test detection of R package without Python markers."""
    with tempfile.TemporaryDirectory() as tmpdir:
        # Create only R package marker
        Path(tmpdir, "DESCRIPTION").touch()

        detector = ProjectDetector(cache_ttl=0)
        context = detector.get_context(tmpdir)

        assert context.project_type == "r"
