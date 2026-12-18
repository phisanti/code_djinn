"""Reasoning models can spend the whole token budget thinking; ask must cope."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import typer

from codedjinn.core.configs import ModelConfig
from codedjinn.providers.mistral import RETRY_BUDGET_FACTOR, MistralAgent
from codedjinn.ui import cli

CTX = {"cwd": Path.cwd(), "os_name": "macOS", "shell": "zsh"}


def _response(content, finish_reason="stop"):
    message = Mock(content=content, tool_calls=None)
    return Mock(choices=[Mock(message=message, finish_reason=finish_reason)])


def _thinking_only():
    return _response([SimpleNamespace(thinking="...")], finish_reason="length")


def _agent(*responses):
    client = Mock()
    client.chat.complete = Mock(side_effect=list(responses))
    config = ModelConfig(provider="mistralai", model="mistral-5-nano", api_key="k")
    return MistralAgent.from_config(config, client=client), client


def test_thinking_only_reply_is_retried_with_bigger_budget():
    agent, client = _agent(_thinking_only(), _response("the answer"))

    result = agent.analyze("q", context=CTX)

    assert result["answer"] == "the answer"
    first, second = (c.kwargs["max_tokens"] for c in client.chat.complete.call_args_list)
    assert second == first * RETRY_BUDGET_FACTOR


def test_truncated_reply_with_text_is_not_retried():
    agent, client = _agent(_response("partial", finish_reason="length"))

    assert agent.analyze("q", context=CTX)["answer"] == "partial"
    assert client.chat.complete.call_count == 1


def test_empty_answer_prints_message_and_fails(capsys):
    with pytest.raises(typer.Exit) as exc:
        cli._print_answer("   ")

    assert exc.value.exit_code == 1
    assert "No answer" in capsys.readouterr().err


def test_answer_is_raw_when_piped(capsys, monkeypatch):
    monkeypatch.setattr(cli.sys.stdout, "isatty", lambda: False, raising=False)

    cli._print_answer("```text\na\n```")

    assert capsys.readouterr().out == "```text\na\n```\n"


def test_empty_answer_is_not_saved_to_session(monkeypatch):
    agent = Mock()
    agent.analyze.return_value = {"answer": "", "tool_calls": []}
    session = Mock()
    monkeypatch.setattr(cli, "_daemon_client", lambda no_daemon: None)
    monkeypatch.setattr(cli, "_direct_setup", lambda no_context, verbose: (agent, session, {}))

    cli._answer("q", None, 0, no_context=False, verbose=False, no_daemon=True)

    session.save.assert_not_called()


@pytest.mark.parametrize(
    "steps, skill_steps, expected",
    [(None, None, cli.DEFAULT_ASK_STEPS), (0, None, 0), (5, None, 5), (None, 4, 4), (1, 4, 1)],
)
def test_ask_step_budget(monkeypatch, steps, skill_steps, expected):
    seen = {}
    skill = SimpleNamespace(name="s", steps=skill_steps, extra_commands=[]) if skill_steps else None
    monkeypatch.setattr(cli, "_resolve_skill", lambda q: (q, skill))
    def fake_answer(query, skill, steps, *rest):
        seen["steps"] = steps
        return {"answer": "ok"}

    monkeypatch.setattr(cli, "_answer", fake_answer)
    monkeypatch.setattr(cli, "_print_answer", lambda answer: None)

    cli.ask("q", verbose=False, no_context=False, steps=steps, no_daemon=False)

    assert seen["steps"] == expected
