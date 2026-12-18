"""Step-budget helpers."""


def normalize_max_steps(max_steps: int | None) -> int | None:
    if max_steps is None:
        return None
    try:
        value = int(max_steps)
    except (TypeError, ValueError):
        return None
    # Allow 0 as a sentinel for "fast" execution mode.
    return max(0, value)
