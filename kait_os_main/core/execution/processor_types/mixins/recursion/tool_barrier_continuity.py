"""Project committed tool-barrier evidence into an opted-in continuity capsule."""

from __future__ import annotations

from typing import Protocol

from kait_os_main.core.common.tool_events import TOOL_EVENT_ERROR, TOOL_EVENT_RESULT
from kait_os_main.schemas.message import Message

from .continuity_capsule_runtime import apply_continuity_evidence_delta_to_messages


class ToolBarrierCommitRow(Protocol):
    """Marker protocol: only non-null isolated journal commit receipts are admitted."""


def project_committed_tool_barrier_continuity(
    *,
    committed_tool_barriers: list[
        tuple[str | None, dict[str, object], ToolBarrierCommitRow]
    ],
    pipeline_state: dict[str, object] | None,
    messages: list[Message],
    execution_id: str,
    step: int,
    iteration: int,
    group_id: str,
    apply_delta=apply_continuity_evidence_delta_to_messages,
) -> None:
    from .tool_execution import _tool_barrier_identity

    for event_type, event_data, _commit_row in committed_tool_barriers:
        if event_type not in {TOOL_EVENT_RESULT, TOOL_EVENT_ERROR}:
            continue
        tool_call_id, tool_name = _tool_barrier_identity(event_type, event_data)
        result_content = event_data.get("result")
        if result_content is None and "output" in event_data:
            result_content = event_data.get("output")
        if result_content is None:
            result_content = event_data.get("error") or event_data.get("message")
        apply_delta(
            pipeline_state=pipeline_state,
            messages=messages,
            explicit_execution_id=execution_id,
            kind=(
                "tool_error"
                if event_type == TOOL_EVENT_ERROR or event_data.get("is_error")
                else "tool_result"
            ),
            identity={
                "tool_call_id": tool_call_id,
                "tool_name": tool_name,
                "event_type": event_type,
            },
            content=result_content,
            metadata={
                "tool_barrier_committed": True,
                "step": step,
                "iteration": iteration,
                "group_id": group_id,
            },
        )


__all__ = ["ToolBarrierCommitRow", "project_committed_tool_barrier_continuity"]
