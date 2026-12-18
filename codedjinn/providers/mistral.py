"""Mistral-based agent using native tool calling API."""

import json
import re
from typing import Callable, Optional, TYPE_CHECKING

from codedjinn.context.agent_prompts import (
    build_ask_step_prompt,
    build_ask_system_prompt,
    build_run_system_prompt,
    build_step_guidance,
)
from codedjinn.core.client_cache import get_cached_client
from codedjinn.core.configs import ModelConfig
from codedjinn.providers.ask_helpers import maybe_answer_file_content_question
from codedjinn.tools.ask_executor import AskToolExecutor
from codedjinn.tools.observe_executor import ObserveExecutor
from codedjinn.tools.registry import build_ask_tool_schema, build_mistral_tool_schema

if TYPE_CHECKING:
    from mistralai import Mistral


# Tool name -> (argument holding the target, executor callable).
ToolRunners = dict[str, tuple[str, Callable[[str], str]]]

PREVIEW_CHARS = 200
ANSWER_NOW_INSTRUCTION = (
    "Answer the question using the tool output above. "
    "Keep it concise and do not make more tool calls."
)
# Reasoning tokens count against max_tokens, so the final answer needs room
# for thinking plus text; a reply that is all thinking gets one bigger retry.
ANSWER_MAX_TOKENS = 4096
RETRY_BUDGET_FACTOR = 2
TRUNCATED_NOTE = "\n\n[answer truncated at the token limit]"
# Captures a JSON string value up to its closing quote or the end of a
# truncated argument payload.
PARTIAL_ANSWER_PATTERN = re.compile(r'"answer"\s*:\s*"((?:[^"\\]|\\.)*)', re.DOTALL)
DANGLING_UNICODE_ESCAPE = re.compile(r"\\u[0-9a-fA-F]{0,3}$")


class MistralAgent:
    """
    Adapter between Code Djinn workflows and Mistral chat/tool calls.

    The class owns provider-specific message construction, tool-call execution,
    and response normalization. Prompts, context collection, shell execution,
    and tool schema definitions live in neighboring modules so this file stays
    focused on the Mistral protocol.

    Performance-focused design with three initialization paths:
    1. Daemon mode: Use pre-initialized client (fastest, ~0ms overhead)
    2. Direct with cache: Reuse HTTP connections (~50-100ms overhead)
    3. Testing mode: Fresh client each time (slowest, for tests only)
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: str = "mistral-small-latest",
        use_cache: bool = True,
        client: Optional["Mistral"] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        timeout: Optional[float] = None,
    ):
        """
        Initialize Mistral agent.

        Args:
            api_key: Mistral API key (required if client not provided)
            model: Model identifier (default: mistral-small-latest)
            use_cache: Use client caching for performance (default: True)
            client: Pre-initialized Mistral client (for daemon mode)
            temperature: Sampling temperature; None omits it from requests
                (reasoning models reject explicit values)
            max_tokens: Token cap overriding each call's default; None keeps
                the per-call defaults
            timeout: Per-request timeout in seconds; None uses the SDK default
        """
        self.model = model
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.timeout = timeout

        if client:
            # Daemon mode: use pre-initialized client (fastest)
            self.client = client
        elif use_cache:
            # Direct mode with caching (medium speed)
            self.client = get_cached_client(api_key, model)
        else:
            # Testing mode: fresh client (slowest)
            from mistralai import Mistral
            self.client = Mistral(api_key=api_key)

    @classmethod
    def from_config(
        cls, config: ModelConfig, client: Optional["Mistral"] = None
    ) -> "MistralAgent":
        """Create an agent honouring the configured model, sampling and timeout."""
        return cls(
            api_key=config.api_key,
            model=config.model,
            client=client,
            temperature=config.temperature,
            max_tokens=config.max_tokens,
            timeout=config.timeout,
        )

    def _complete(self, messages: list, max_tokens: int, **kwargs):
        """Send one chat completion with the agent's request options.

        Temperature is only sent when configured, and the configured
        max_tokens overrides the call-site default.
        """
        if self.temperature is not None:
            kwargs["temperature"] = self.temperature
        if self.timeout:
            kwargs["timeout_ms"] = int(self.timeout * 1000)
        budget = self.max_tokens or max_tokens
        response = self.client.chat.complete(
            model=self.model, messages=messages, max_tokens=budget, **kwargs
        )
        if _spent_on_thinking(response):
            # Reasoning models count thinking against max_tokens; a reply cut
            # off before any text or tool call is retried once with more room.
            response = self.client.chat.complete(
                model=self.model,
                messages=messages,
                max_tokens=budget * RETRY_BUDGET_FACTOR,
                **kwargs,
            )
        return response

    def generate_command(
        self,
        query: str,
        context: dict,
        previous_context: dict = None,
        conversation_history: list = None,
        context_result=None,
    ) -> str:
        """
        Generate shell command for user query (run mode).

        Single-shot mode: query → command in one LLM call.
        Uses forced tool calling to ensure structured output.

        Args:
            query: Natural language request for command
            context: Execution context {cwd, os_name, shell}
            previous_context: Optional previous command context
            conversation_history: Optional list of previous exchanges

        Returns:
            Shell command string

        Raises:
            ValueError: if the model replies without a command tool call
        """
        system_prompt = build_run_system_prompt(
            context, previous_context, conversation_history, context_result=context_result
        )
        response = self._complete(
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": query}
            ],
            max_tokens=500,
            tools=build_mistral_tool_schema(os_name=context['os_name'], shell=context['shell']),
            tool_choice="any",  # Force tool call
        )

        message = response.choices[0].message
        # tool_choice="any" should force a tool call, but models can still
        # answer in plain text (e.g. a refusal); surface that text instead of
        # failing on a missing attribute.
        if not message.tool_calls:
            reply = _message_text(message) or "empty reply"
            raise ValueError(f"Model did not return a command: {reply}")

        command = _parse_arguments(message.tool_calls[0]).get("command", "").strip()
        if not command:
            raise ValueError("Model returned an empty command.")
        return command

    def analyze(
        self,
        question: str,
        context: dict,
        previous_context: dict = None,
        max_steps: int = 1,
        conversation_history: list = None,
        extra_commands: list = None,
        skill=None,
        context_result=None,
    ) -> dict:
        """
        Analyze previous output and answer a question (ask mode).

        Unified method supporting single-shot and multi-step reasoning:
        - max_steps=1: Single tool call with immediate follow-up
        - max_steps>1: Multi-step with conversation history preservation

        The model can:
        1. Read files for context (read_file)
        2. Execute safe observation commands (execute_observe_command)
        3. Synthesize answers using finish_reasoning (multi-step only)
        4. Use plain text generation without tools

        Args:
            question: User's question to answer
            context: Execution context (cwd, os_name, shell)
            previous_context: Optional dict with previous command/output
            max_steps: Maximum reasoning steps (1=single-shot, >1=multi-step)
            conversation_history: Optional list of previous exchanges

        Returns:
            Dict with 'answer' and 'tool_calls' for accountability.
        """
        file_executor = AskToolExecutor(cwd=str(context['cwd']))
        # Exact file-content reads are deterministic and common in ask mode.
        # Handling them before model dispatch avoids latency and prevents the
        # model from hallucinating that a present file is missing.
        direct_file_answer = maybe_answer_file_content_question(question, file_executor)
        if direct_file_answer is not None:
            return direct_file_answer

        runners: ToolRunners = {
            "read_file": ("path", file_executor.execute_read_file),
            "execute_observe_command": (
                "command",
                ObserveExecutor(
                    cwd=str(context['cwd']), extra_commands=extra_commands
                ).execute_observe_command,
            ),
        }

        if max_steps == 1:
            system_prompt = build_ask_system_prompt(
                context, previous_context, conversation_history,
                skill=skill, context_result=context_result,
            )
            return self._analyze_single_shot(question, system_prompt, runners)

        system_prompt = build_ask_step_prompt(
            question=question,
            max_steps=max_steps,
            context=context,
            previous_context=previous_context,
            conversation_history=conversation_history,
            skill=skill,
            context_result=context_result,
        )
        return self._analyze_multi_step(question, system_prompt, max_steps, runners)

    def _analyze_single_shot(self, question: str, system_prompt: str, runners: ToolRunners) -> dict:
        """
        Answer an ask request with at most one model-selected tool round.

        This is the default path for short questions. The model can answer from
        context directly or request one read-only tool call; if it does use a
        tool, we immediately follow up with the tool result and ask for a final
        text answer.
        """
        tool_calls_executed: list[dict] = []
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": question},
        ]
        response = self._complete(
            messages=messages,
            max_tokens=1200,
            tools=build_ask_tool_schema(),
            tool_choice="auto",
        )
        message = response.choices[0].message

        # Single-shot mode intentionally executes only the first evidence tool.
        # That keeps latency predictable for the default `ask` path; users can
        # opt into multi-step mode when a question needs iterative search.
        for tool_call in message.tool_calls or []:
            name = tool_call.function.name
            if name == "finish_reasoning":
                answer = _parse_arguments(tool_call).get("answer", "")
                return {"answer": answer.strip(), "tool_calls": tool_calls_executed}
            if name in runners:
                output = self._run_tool(tool_call, runners, tool_calls_executed)
                messages.append(_assistant_entry(message, [tool_call]))
                messages.append(_tool_reply(tool_call, output))
                return {
                    "answer": self._answer_from_messages(messages),
                    "tool_calls": tool_calls_executed,
                }

        return {"answer": _message_text(message), "tool_calls": tool_calls_executed}

    def _analyze_multi_step(
        self, question: str, system_prompt: str, max_steps: int, runners: ToolRunners
    ) -> dict:
        """
        Multi-step ask mode: maintain full conversation history across steps.

        The system prompt is built once; step guidance is added as user
        messages and every tool result is appended as a tool message, so later
        steps (and the exhaustion fallback) are grounded in the full evidence.
        """
        tool_calls_executed: list[dict] = []
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": question},
        ]

        for step in range(1, max_steps + 1):
            messages.append({"role": "user", "content": build_step_guidance(step, max_steps)})
            choice = self._complete(
                messages=messages,
                max_tokens=2048,
                tools=build_ask_tool_schema(),
                tool_choice="auto",
            ).choices[0]

            answer = self._take_step(choice, messages, runners, tool_calls_executed)
            if answer is not None:
                return {"answer": answer, "tool_calls": tool_calls_executed}

        # Steps exhausted without finish_reasoning or a text reply.
        answer = self._answer_from_messages(messages)
        return {"answer": answer, "tool_calls": tool_calls_executed}

    def _take_step(
        self, choice, messages: list, runners: ToolRunners, tool_calls_executed: list
    ) -> Optional[str]:
        """
        Apply one model turn to the conversation.

        Returns the final answer when the turn ends the investigation, or None
        when the model gathered evidence and another step should follow.
        """
        message = choice.message

        # Mistral can truncate either normal text or JSON tool arguments at the
        # token limit. Keep whatever answer text survived; otherwise answer
        # from the evidence gathered so far rather than returning nothing.
        if choice.finish_reason == "length":
            partial = _truncated_answer(message)
            if partial:
                return partial + TRUNCATED_NOTE
            return self._answer_from_messages(messages)

        if not message.tool_calls:
            return _message_text(message)

        # Every tool_call id needs a matching tool reply, or the next request
        # is rejected. Evidence tools run even when finish_reasoning arrives in
        # the same turn so the accountability record is complete.
        messages.append(_assistant_entry(message, message.tool_calls))
        answer = None
        for tool_call in message.tool_calls:
            if tool_call.function.name == "finish_reasoning":
                answer = _parse_arguments(tool_call).get("answer", "").strip()
                reply = "Answer recorded." if answer else (
                    "Error: finish_reasoning needs a non-empty answer."
                )
            else:
                reply = self._run_tool(tool_call, runners, tool_calls_executed)
            messages.append(_tool_reply(tool_call, reply))

        return answer or None

    def _run_tool(self, tool_call, runners: ToolRunners, tool_calls_executed: list) -> str:
        """
        Execute one evidence tool call and record a preview for the UI.

        Returns the full tool output for the model; only the accountability
        record is shortened. Unknown tools get an error reply the model can see.
        """
        name = tool_call.function.name
        if name not in runners:
            return f"Error: unknown tool '{name}'."

        target_arg, run = runners[name]
        arguments = _parse_arguments(tool_call)
        target = arguments.get(target_arg, "")
        output = run(target)
        tool_calls_executed.append({
            "tool": name,
            target_arg: target,
            "context": arguments.get("context", ""),
            "output": _preview(output),
        })
        return output

    def _answer_from_messages(self, messages: list) -> str:
        """Ask for a plain-text answer grounded in the tool results so far."""
        response = self._complete(
            messages=messages + [{"role": "user", "content": ANSWER_NOW_INSTRUCTION}],
            max_tokens=ANSWER_MAX_TOKENS,
        )
        return _message_text(response.choices[0].message)


def _spent_on_thinking(response) -> bool:
    """True when the reply hit the token limit with no text and no tool call."""
    choice = response.choices[0]
    return (
        choice.finish_reason == "length"
        and not choice.message.tool_calls
        and not _message_text(choice.message)
    )


def _message_text(message) -> str:
    """Normalize assistant content (str, list of chunks, or None) to text.

    Reasoning models return a chunk list mixing thinking and text chunks;
    only the text chunks are the answer.
    """
    content = getattr(message, "content", None)
    if isinstance(content, list):
        texts = (getattr(part, "text", None) for part in content)
        return "\n".join(text for text in texts if isinstance(text, str)).strip()
    return ("" if content is None else str(content)).strip()


def _parse_arguments(tool_call) -> dict:
    """Decode tool-call arguments, treating malformed JSON as no arguments."""
    try:
        arguments = json.loads(tool_call.function.arguments)
    except (json.JSONDecodeError, TypeError):
        return {}
    return arguments if isinstance(arguments, dict) else {}


def _preview(output: str) -> str:
    """Shorten tool output for the user-facing accountability list."""
    if len(output) > PREVIEW_CHARS:
        return output[:PREVIEW_CHARS] + "..."
    return output


def _assistant_entry(message, tool_calls) -> dict:
    """Serialize an assistant turn and its tool calls for the next request."""
    return {
        "role": "assistant",
        "content": _message_text(message),
        "tool_calls": [
            {
                "id": tool_call.id,
                "type": "function",
                "function": {
                    "name": tool_call.function.name,
                    "arguments": tool_call.function.arguments,
                },
            }
            for tool_call in tool_calls
        ],
    }


def _tool_reply(tool_call, content: str) -> dict:
    return {"role": "tool", "content": content, "tool_call_id": tool_call.id}


def _truncated_answer(message) -> str:
    """Recover the longest answer text from a reply cut off at the token limit.

    The answer is either plain content or the "answer" string inside a
    truncated finish_reasoning payload; the latter is JSON-unescaped.
    """
    candidates = [_message_text(message)]
    for tool_call in message.tool_calls or []:
        if tool_call.function.name == "finish_reasoning":
            candidates.append(_partial_json_answer(tool_call.function.arguments or ""))
    return max(candidates, key=len).strip()


def _partial_json_answer(arguments: str) -> str:
    """Decode the "answer" value of possibly truncated JSON arguments."""
    match = PARTIAL_ANSWER_PATTERN.search(arguments)
    if not match:
        return ""
    body = DANGLING_UNICODE_ESCAPE.sub("", match.group(1))
    try:
        return json.loads(f'"{body}"')
    except json.JSONDecodeError:
        return body
