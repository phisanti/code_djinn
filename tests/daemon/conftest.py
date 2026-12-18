import pytest


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    """Keep daemon tests off the real ~/.config and ~/.local session files."""
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path
