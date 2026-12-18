from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from codedjinn.core.configs import ModelConfig
from codedjinn.providers.mistral import MistralAgent


def _text_response(content: str) -> Mock:
    message = Mock(content=content, tool_calls=None)
    return Mock(choices=[Mock(message=message, finish_reason="stop")])


def test_from_config_sends_configured_request_options() -> None:
    """Configured temperature, max_tokens and timeout reach every request."""
    fake_client = Mock()
    fake_client.chat.complete = Mock(return_value=_text_response("ok"))
    config = ModelConfig(
        provider="mistralai",
        model="mistral-5-nano",
        api_key="test",
        temperature=0.7,
        max_tokens=64,
        timeout=12,
    )

    agent = MistralAgent.from_config(config, client=fake_client)
    agent.analyze(
        "Summarize the previous output",
        context={"cwd": Path.cwd(), "os_name": "macOS", "shell": "zsh"},
    )

    _, kwargs = fake_client.chat.complete.call_args
    assert kwargs["model"] == "mistral-5-nano"
    assert kwargs["temperature"] == 0.7
    assert kwargs["max_tokens"] == 64
    assert kwargs["timeout_ms"] == 12000


def test_mistral_analyze_answers_directly_when_no_tool_needed() -> None:
    """Single-shot ask should let the model answer without forced tool use."""
    fake_response = Mock()
    fake_message = Mock()
    fake_message.content = "hello"
    fake_message.tool_calls = None  # No tool calls made
    fake_response.choices = [Mock(message=fake_message)]

    fake_client = Mock()
    fake_client.chat.complete = Mock(return_value=fake_response)

    with patch("codedjinn.providers.mistral.get_cached_client", return_value=fake_client):
        agent = MistralAgent(api_key="test", model="mistral-small-latest", use_cache=True)
        result = agent.analyze(
            "Summarize the previous output",
            context={"cwd": Path.cwd(), "os_name": "macOS", "shell": "zsh"},
            previous_context={"command": "ls", "output": "a\nb\nc\n", "exit_code": 0},
        )

    # analyze() now returns a dict with answer and tool_calls
    assert result["answer"] == "hello"
    assert result["tool_calls"] == []

    _, kwargs = fake_client.chat.complete.call_args
    assert "tools" in kwargs
    assert kwargs["tool_choice"] == "auto"
    assert "temperature" not in kwargs
    assert kwargs["max_tokens"] == 1200


def test_mistral_analyze_reads_explicit_file_content_without_llm(tmp_path: Path) -> None:
    """Explicit file-content questions are deterministic local reads."""
    target = tmp_path / "README-PYPI.md"
    target.write_text("hello from pypi readme", encoding="utf-8")

    fake_client = Mock()
    with patch("codedjinn.providers.mistral.get_cached_client", return_value=fake_client):
        agent = MistralAgent(api_key="test", model="mistral-small-latest", use_cache=True)
        result = agent.analyze(
            "can you /search what is the content of README-PYPI.md",
            context={"cwd": tmp_path, "os_name": "macOS", "shell": "zsh"},
            previous_context=None,
        )

    fake_client.chat.complete.assert_not_called()
    assert result["answer"] == "README-PYPI.md:\n\nhello from pypi readme"
    assert result["tool_calls"][0]["tool"] == "read_file"


def test_mistral_analyze_does_not_short_circuit_reference_questions(tmp_path: Path) -> None:
    """Reference/location questions must still go through search-capable ask."""
    target = tmp_path / "README-PYPI.md"
    target.write_text("hello from pypi readme", encoding="utf-8")

    fake_response = Mock()
    fake_message = Mock()
    fake_message.content = "README-PYPI.md is referenced in docs/index.md"
    fake_message.tool_calls = None
    fake_response.choices = [Mock(message=fake_message)]

    fake_client = Mock()
    fake_client.chat.complete = Mock(return_value=fake_response)
    with patch("codedjinn.providers.mistral.get_cached_client", return_value=fake_client):
        agent = MistralAgent(api_key="test", model="mistral-small-latest", use_cache=True)
        result = agent.analyze(
            "show me where README-PYPI.md is referenced",
            context={"cwd": tmp_path, "os_name": "macOS", "shell": "zsh"},
            previous_context=None,
        )

    fake_client.chat.complete.assert_called_once()
    assert result["answer"] == "README-PYPI.md is referenced in docs/index.md"
    assert result["tool_calls"] == []


CONTEXT = {"cwd": Path.cwd(), "os_name": "macOS", "shell": "zsh"}
OBSERVE = "codedjinn.tools.observe_executor.ObserveExecutor.execute_observe_command"


def _tool_call(call_id: str, name: str, arguments: str) -> Mock:
    tool_call = Mock(id=call_id)
    tool_call.function.name = name
    tool_call.function.arguments = arguments
    return tool_call


def _tool_response(*tool_calls: Mock, finish_reason: str = "tool_calls") -> Mock:
    message = Mock(content="", tool_calls=list(tool_calls))
    return Mock(choices=[Mock(message=message, finish_reason=finish_reason)])


def _agent_with_replies(*responses: Mock) -> tuple[MistralAgent, Mock]:
    fake_client = Mock()
    fake_client.chat.complete = Mock(side_effect=list(responses))
    return MistralAgent(model="mistral-small-latest", client=fake_client), fake_client


def _request_messages(client: Mock, call_index: int) -> list:
    return client.chat.complete.call_args_list[call_index].kwargs["messages"]


def _tool_replies(messages: list) -> dict:
    return {m["tool_call_id"]: m["content"] for m in messages if m["role"] == "tool"}


def test_multi_step_replies_to_every_tool_call() -> None:
    """Unknown tools and empty finish_reasoning still get a tool reply."""
    agent, client = _agent_with_replies(
        _tool_response(
            _tool_call("a", "no_such_tool", "{}"),
            _tool_call("b", "finish_reasoning", "{}"),
        ),
        _text_response("done"),
    )

    result = agent.analyze("question", context=CONTEXT, max_steps=3)

    assert result["answer"] == "done"
    replies = _tool_replies(_request_messages(client, 1))
    assert set(replies) == {"a", "b"}
    assert "unknown tool" in replies["a"]


def test_multi_step_exhaustion_answers_from_full_tool_output() -> None:
    """The fallback answer sees full evidence, not the 200-char UI preview."""
    long_output = "x" * 500 + "TAIL"
    agent, client = _agent_with_replies(
        _tool_response(_tool_call("a", "execute_observe_command", '{"command": "ls"}')),
        _tool_response(_tool_call("b", "execute_observe_command", '{"command": "pwd"}')),
        _text_response("synthesized"),
    )

    with patch(OBSERVE, return_value=long_output):
        result = agent.analyze("question", context=CONTEXT, max_steps=2)

    assert result["answer"] == "synthesized"
    assert [call["command"] for call in result["tool_calls"]] == ["ls", "pwd"]
    assert result["tool_calls"][0]["output"].endswith("...")
    synthesis = client.chat.complete.call_args_list[2].kwargs
    assert "tools" not in synthesis
    assert _tool_replies(synthesis["messages"]) == {"a": long_output, "b": long_output}


def test_multi_step_truncated_finish_returns_unescaped_text() -> None:
    truncated = '{"answer": "line one\\nsays \\"hi\\" and caf\\u00e9 then cut\\u00'
    agent, _ = _agent_with_replies(
        _tool_response(_tool_call("a", "finish_reasoning", truncated), finish_reason="length"),
    )

    result = agent.analyze("question", context=CONTEXT, max_steps=2)

    assert result["answer"].startswith('line one\nsays "hi" and café then cut\n')
    assert "truncated" in result["answer"]


def test_multi_step_truncation_without_text_answers_from_evidence() -> None:
    agent, client = _agent_with_replies(
        _tool_response(_tool_call("a", "execute_observe_command", '{"command": "ls"}')),
        _tool_response(_tool_call("b", "read_file", '{"pa'), finish_reason="length"),
        _text_response("from evidence"),
    )

    with patch(OBSERVE, return_value="evidence"):
        result = agent.analyze("question", context=CONTEXT, max_steps=3)

    assert result["answer"] == "from evidence"
    assert _tool_replies(_request_messages(client, 2)) == {"a": "evidence"}


def test_reasoning_model_answer_excludes_thinking_chunks() -> None:
    message = Mock(
        content=[SimpleNamespace(thinking="private reasoning"), SimpleNamespace(text="answer")],
        tool_calls=None,
    )
    agent, _ = _agent_with_replies(Mock(choices=[Mock(message=message, finish_reason="stop")]))

    result = agent.analyze("question", context=CONTEXT)

    assert result["answer"] == "answer"


def test_generate_command_rejects_text_only_reply() -> None:
    fake_client = Mock()
    fake_client.chat.complete = Mock(return_value=_text_response("I cannot do that"))
    agent = MistralAgent(model="mistral-small-latest", client=fake_client)

    with patch("codedjinn.providers.mistral.build_run_system_prompt", return_value="sys"):
        with pytest.raises(ValueError, match="I cannot do that"):
            agent.generate_command("delete everything", context=CONTEXT)
