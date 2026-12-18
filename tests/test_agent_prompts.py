from codedjinn.context.agent_prompts import build_step_guidance


def test_step_guidance_counts_steps_remaining_after_current() -> None:
    assert build_step_guidance(3, 3).startswith("Final step (3/3)")
    assert "One step remains after this" in build_step_guidance(2, 3)
    assert "One step remains after this" in build_step_guidance(1, 2)
    assert "Search first" in build_step_guidance(1, 5)
    assert "3 steps remain after this" in build_step_guidance(2, 5)
