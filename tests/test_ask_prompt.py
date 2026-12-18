from codedjinn.context import build_prompt


def test_build_ask_system_prompt_includes_missing_context_marker() -> None:
    prompt = build_prompt(
        mode="ask",
        os_name="macOS",
        shell="zsh",
        cwd="/tmp",
        session_context=None,
    )

    assert "<role>" in prompt
    assert "<system_context>" in prompt
    assert "No previous command context available" in prompt
    assert "rg -n --hidden --glob '!.git'" in prompt
    assert "Process investigation workflow" not in prompt


def test_build_ask_system_prompt_escapes_output_via_command_context() -> None:
    prompt = build_prompt(
        mode="ask",
        os_name="macOS",
        shell="zsh",
        cwd="/tmp",
        session_context={
            "command": "echo '<tag>'",
            "output": "line1\n<tag>\nline3",
            "exit_code": 0,
        },
    )

    assert "<session_context>" in prompt
    assert "&lt;tag&gt;" in prompt
