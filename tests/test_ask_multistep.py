"""Tests for multi-step ask mode: prompt building and the early-finish/evidence loop."""

import json
from pathlib import Path
from unittest.mock import Mock, patch

from codedjinn.context.agent_prompts import build_ask_step_prompt
from codedjinn.providers.mistral import MistralAgent

CONTEXT = {"cwd": Path.cwd(), "os_name": "macOS", "shell": "zsh"}


def _tool_call(call_id: str, name: str, arguments: dict) -> Mock:
    tool_call = Mock(id=call_id)
    tool_call.function.name = name
    tool_call.function.arguments = json.dumps(arguments)
    return tool_call


def _tool_response(*tool_calls: Mock) -> Mock:
    message = Mock(content="", tool_calls=list(tool_calls))
    return Mock(choices=[Mock(message=message, finish_reason="tool_calls")])


def _agent(*responses: Mock) -> tuple[MistralAgent, Mock]:
    client = Mock()
    client.chat.complete = Mock(side_effect=list(responses))
    return MistralAgent(api_key="test-key", client=client), client


class TestBuildAskStepPrompt:
    def test_includes_question_budget_and_tool_guidance(self):
        prompt = build_ask_step_prompt("what's in the project?", 2, CONTEXT)

        assert "Original question: what's in the project?" in prompt
        assert "Mode: Multi-step reasoning with up to 2 steps" in prompt
        assert "rg" in prompt
        assert "read_file" in prompt
        assert "finish_reasoning" in prompt
        assert "Use finish_reasoning as soon as you can answer" in prompt

    def test_includes_base_ask_context(self):
        prompt = build_ask_step_prompt("test?", 2, CONTEXT)

        assert "Code Djinn" in prompt
        assert str(CONTEXT["cwd"]) in prompt or CONTEXT["cwd"].name in prompt

    def test_includes_conversation_history(self):
        history = [{"command": "ls", "output": "a.py", "exit_code": 0}]

        prompt = build_ask_step_prompt("q", 2, CONTEXT, conversation_history=history)

        assert "<conversation_history>" in prompt
        assert "a.py" in prompt


class TestMultiStepReasoning:
    def test_finish_reasoning_on_first_step_stops_early(self):
        agent, client = _agent(
            _tool_response(_tool_call("a", "finish_reasoning", {"answer": "clear from context"}))
        )

        result = agent.analyze("what's in the file?", context=CONTEXT, max_steps=3)

        assert client.chat.complete.call_count == 1
        assert result == {"answer": "clear from context", "tool_calls": []}

    @patch("codedjinn.tools.ask_executor.AskToolExecutor.execute_read_file")
    def test_evidence_is_recorded_then_finish_reasoning_answers(self, mock_read_file):
        mock_read_file.return_value = "def foo(): pass"
        agent, client = _agent(
            _tool_response(
                _tool_call("a", "read_file", {"path": "./file1.py", "context": "first part"})
            ),
            _tool_response(_tool_call("b", "finish_reasoning", {"answer": "both files say X"})),
        )

        result = agent.analyze("what does the code do?", context=CONTEXT, max_steps=3)

        assert client.chat.complete.call_count == 2
        assert result["answer"] == "both files say X"
        mock_read_file.assert_called_once_with("./file1.py")
        assert result["tool_calls"] == [
            {
                "tool": "read_file",
                "path": "./file1.py",
                "context": "first part",
                "output": "def foo(): pass",
            }
        ]
