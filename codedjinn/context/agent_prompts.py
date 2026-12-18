"""System prompts and step guidance for the run/ask agents.

Providers pass either a cached ContextualiserResult (daemon mode) or a plain
context dict; both resolve to the same base prompt so the agent never repeats
shell-history and project scans when the daemon already has them.
"""

from codedjinn.context.ask_prompt import build_ask_prompt
from codedjinn.context.contextualiser import contextualise
from codedjinn.context.parser import escape_xml_content
from codedjinn.context.run_prompt import build_run_prompt


def _resolve_context(context: dict, previous_context: dict = None, context_result=None):
    """Reuse a cached ContextualiserResult, or gather context from scratch."""
    if context_result is not None:
        return context_result
    return contextualise(
        os_name=context["os_name"],
        shell=context["shell"],
        cwd=str(context["cwd"]),
        session_context=previous_context,
    )


def build_run_system_prompt(
    context: dict,
    previous_context: dict = None,
    conversation_history: list = None,
    context_result=None,
) -> str:
    """Build the run-mode system prompt."""
    sections = [build_run_prompt(_resolve_context(context, previous_context, context_result))]
    if conversation_history:
        sections.append(format_conversation_history_xml(conversation_history))
    return "\n\n".join(sections)


def build_ask_system_prompt(
    context: dict,
    previous_context: dict = None,
    conversation_history: list = None,
    skill=None,
    context_result=None,
) -> str:
    """Build the single-shot ask-mode system prompt.

    The skill block is prepended so it precedes the base ask instructions;
    ordering matters for instruction following.
    """
    sections = [build_ask_prompt(_resolve_context(context, previous_context, context_result))]
    if conversation_history:
        sections.append(format_conversation_history_xml(conversation_history))
    if skill:
        sections.insert(0, build_skill_xml(skill))
    return "\n\n".join(sections)


def build_ask_step_prompt(
    question: str,
    max_steps: int,
    context: dict,
    previous_context: dict = None,
    conversation_history: list = None,
    skill=None,
    context_result=None,
) -> str:
    """Build the multi-step ask system prompt.

    The prompt is built once per request; per-step guidance is sent as user
    messages (see build_step_guidance) so the instruction hierarchy stays
    stable while tool results accumulate in the message chain.
    """
    sections = []
    if skill:
        sections.append(build_skill_xml(skill))
    sections.append(build_ask_prompt(_resolve_context(context, previous_context, context_result)))
    if conversation_history:
        sections.append(format_conversation_history_xml(conversation_history))

    sections.append(f"""<multi_step_reasoning>
Original question: {question}
Mode: Multi-step reasoning with up to {max_steps} steps
Progress tracking: Step context will be provided as the conversation progresses
</multi_step_reasoning>""")

    skill_note = " Follow the active_skill mandatory_protocol above." if skill else ""
    sections.append(f"""<multi_step_instructions>
- Answer directly when existing context is enough.
- For broad file/content searches, use execute_observe_command with `rg` before reading files.
- Use read_file only for specific files that need inspection.
- Use finish_reasoning as soon as you can answer; you do not need to spend every step.
- Stay focused on the original question and keep each command narrow.
- You can reference previous commands in conversation_history for additional context{skill_note}
</multi_step_instructions>""")

    return "\n".join(sections)


def build_step_guidance(step: int, max_steps: int) -> str:
    """Nudge the model toward finishing as the step budget shrinks."""
    remaining = max_steps - step
    if remaining <= 0:
        return (
            f"Final step ({step}/{max_steps}). "
            "Use finish_reasoning with the best answer from gathered evidence."
        )
    if remaining == 1:
        return (
            f"Step {step}/{max_steps}. One step remains after this. "
            "Gather only critical missing evidence, then finish."
        )
    if step == 1:
        return (
            f"Step {step}/{max_steps}. Search first for broad file questions, "
            "then read only specific files if needed."
        )
    return (
        f"Step {step}/{max_steps}. {remaining} steps remain after this. "
        "Continue with the smallest useful read-only check."
    )


def build_skill_xml(skill) -> str:
    """Render a SkillConfig as an <active_skill> block.

    The <override> element instructs the model to follow <mandatory_protocol>
    instead of its default heuristics. All dynamic fields are XML-escaped to
    prevent prompt injection.
    """
    name = escape_xml_content(skill.name)
    title = escape_xml_content(skill.title)
    description = escape_xml_content(skill.description)
    cmd_elements = "".join(
        f"    <command>{escape_xml_content(c)}</command>\n"
        for c in skill.extra_commands
    )
    return (
        f"<active_skill>\n"
        f"  <name>{name}</name>\n"
        f"  <title>{title}</title>\n"
        f"  <steps>{skill.steps}</steps>\n"
        f"  <extra_commands>\n{cmd_elements}  </extra_commands>\n"
        f"  <override>MANDATORY: Ignore default search/investigation behavior. "
        f"You MUST follow the protocol in mandatory_protocol exactly, step by step. "
        f"Batch all independent tool calls in the same turn.</override>\n"
        f"  <mandatory_protocol>{description}</mandatory_protocol>\n"
        f"</active_skill>"
    )


def format_conversation_history_xml(conversation_history: list) -> str:
    """Render previous exchanges (command, output, exit_code) as XML."""
    if not conversation_history:
        return ""

    lines = ["<conversation_history>", "  <!-- Previous commands from this session -->"]
    for i, exchange in enumerate(conversation_history, 1):
        lines.append(f"  <exchange number=\"{i}\">")
        lines.append(f"    <command>{escape_xml_content(exchange.get('command', ''))}</command>")
        lines.append(f"    <exit_code>{exchange.get('exit_code', 0)}</exit_code>")
        lines.append(f"    <output>{escape_xml_content(exchange.get('output', ''))}</output>")
        lines.append("  </exchange>")
    lines.append("</conversation_history>")
    return "\n".join(lines)
