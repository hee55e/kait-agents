"""Typed interrupt metadata shared across HITL flows."""

from __future__ import annotations

from typing import Any

from typing_extensions import TypedDict


class InterruptInfo(TypedDict, total=False):
    """Normalized interrupt metadata payload."""

    interrupt_type: str
    message: str
    reason: str
    source_node_id: str
    node_id: str
    continue_node_id: str
    reject_node_id: str
    timeout_seconds: int | None
    pending_output: Any
    tool_name: str
    tool_call_id: str
    tool_args: dict[str, Any]
    skeleton_args: dict[str, Any]
    processor_name: str
    risk_level: str
    resume_token: str
    choices: list[Any]
    input_type: str
    step: int
    session_id: str
    recursion_id: str


def apply_interrupt_defaults(
    interrupt_info: InterruptInfo,
    *,
    continue_node_id: str | None = None,
    source_node_id: str | None = None,
) -> InterruptInfo:
    """Fill missing interrupt identifiers without overriding existing values."""
    if continue_node_id and not interrupt_info.get("continue_node_id"):
        interrupt_info["continue_node_id"] = continue_node_id
    if source_node_id and not interrupt_info.get("source_node_id"):
        interrupt_info["source_node_id"] = source_node_id
    return interrupt_info
