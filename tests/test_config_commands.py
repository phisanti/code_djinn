import stat

from codedjinn.ui import config_commands


def test_save_preserves_unprompted_keys_and_sets_mode(tmp_path, monkeypatch):
    path = tmp_path / "config.cfg"
    path.write_text(
        "[DEFAULT]\nos = Linux\nagent_timeout = 42\n\n"
        "[API_KEYS]\nmistral_api_key = old\ngemini_api_key = keep\n"
    )
    path.chmod(0o644)
    monkeypatch.setattr(config_commands, "CONFIG_PATH", path)

    config_commands.save_config_file({"os": "MacOS", "mistral_api_key": "new"})

    raw = config_commands.load_raw_config(path)
    assert raw["os"] == "MacOS"
    assert raw["agent_timeout"] == "42"
    assert raw["gemini_api_key"] == "keep"
    assert raw["mistral_api_key"] == "new"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_save_creates_file_with_private_mode(tmp_path, monkeypatch):
    path = tmp_path / "sub" / "config.cfg"
    monkeypatch.setattr(config_commands, "CONFIG_PATH", path)
    config_commands.save_config_file({"os": "Linux", "mistral_api_key": "k"})
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
