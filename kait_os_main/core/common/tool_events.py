"""Shared tool event contracts.

DSL 준비: 도구 이벤트 상수를 중앙 집중화하여 magic string 제거
"""

from typing import Any, Literal

from typing_extensions import TypedDict

# DSL 준비: 도구 이벤트 상수 정의
TOOL_EVENT_CALL = "tool_call"
TOOL_EVENT_RESULT = "tool_result"
TOOL_EVENT_ERROR = "tool_error"
OWNER_AUTHORIZATION_SNAPSHOT_DENIED = "owner_authorization_snapshot_unavailable_before_dispatch"
TOOL_EVENT_HITL_INTERRUPT = "hitl_interrupt"
TOOL_EVENT_EXECUTE_ON_CLIENT = "tool_execute_on_client"

ToolEventName = Literal[
    "tool_call",
    "tool_result",
    "tool_error",
    "hitl_interrupt",
    "tool_execute_on_client",
]


class ToolEvent(TypedDict):
    event: ToolEventName
    data: dict[str, Any]


def compact_tool_event_data(data: dict[str, Any]) -> dict[str, Any]:
    """Remove absent optional control fields from a top-level tool event envelope."""

    return {key: value for key, value in data.items() if value is not None}
