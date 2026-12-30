"""Shared visibility rules for pipeline-style context filters."""

from __future__ import annotations

from typing import Any


def filter_execution_logs_by_visibility(
    execution_logs: list[dict[str, Any]],
    current_step: int,
    mode: str,
    *,
    allowed_types: set[str] | None = None,
    normalize_mode: bool = False,
) -> list[dict[str, Any]]:
    """Filter execution logs by shared pipeline visibility modes."""
    if current_step <= 1:
        return []

    effective_mode = mode
    if normalize_mode:
        effective_mode = (mode or "").lower()

    all_outputs = []
    for log in execution_logs:
        if log.get("step", 0) >= current_step:
            continue
        if allowed_types is not None and log.get("type") not in allowed_types:
            continue
        all_outputs.append(log)

    if effective_mode == "none":
        return []

    if effective_mode == "previous_only":
        return all_outputs[-1:] if all_outputs else []

    if effective_mode == "true_only":
        filtered = []
        for log in all_outputs:
            step_num = log.get("step", 0)
            is_shared = log.get("share_context", False)
            is_previous = step_num == current_step - 1
            if is_shared or is_previous:
                filtered.append(log)
        return filtered

    # "all" 또는 알 수 없는 모드는 전체 반환
    return all_outputs

