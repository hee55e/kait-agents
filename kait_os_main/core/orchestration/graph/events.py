"""
Execution Event System - 실행 로직과 전송 로직의 분리 (Proxy Module)

NOTE: Real implementation moved to kait_os_main.core.common.events to avoid circular dependency.
This file now acts as a proxy to maintain backward compatibility.
"""

from __future__ import annotations

from kait_os_main.core.common.events import (
    EventType,
    ExecutionEvent,
    ExecutionEventFactory,
    EventAdapter,
    event,
    event_to_sse,
    sse_to_event,
    TOOL_NAME_KEY,
    TOOL_ARGS_KEY,
    TOOL_CALL_ID_KEY,
    TOOL_RESULT_KEY,
)

__all__ = [
    "EventType",
    "ExecutionEvent",
    "ExecutionEventFactory",
    "EventAdapter",
    "event",
    "event_to_sse",
    "sse_to_event",
    "TOOL_NAME_KEY",
    "TOOL_ARGS_KEY",
    "TOOL_CALL_ID_KEY",
    "TOOL_RESULT_KEY",
]
