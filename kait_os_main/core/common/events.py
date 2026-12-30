"""
Common events public facade.

Single public entrypoint:
- external modules must import from this facade
- internal implementation lives under events_parts
"""

from kait_os_main.core.common.events_parts.contracts.types import (
    COMPACTION_BOUNDARY_RESTART_EVENT,
    COMPACTION_BOUNDARY_RESTART_MARKER_CONFIG_KEY,
    ROUTED_SYNC_EVENT_TYPES,
    TOOL_ARGS_KEY,
    TOOL_CALL_ID_KEY,
    TOOL_NAME_KEY,
    TOOL_RESULT_KEY,
    EventType,
    InternalEvent,
    InternalEventType,
    build_failed_attempt_state,
    build_interrupt_request,
    build_output_update,
    is_internal_event,
)
from kait_os_main.core.common.events_parts.core.envelope import (
    ensure_event_trace_payload,
    extract_event_payload,
    get_event_trace_context,
    normalize_event_envelope,
    reset_event_trace_context,
    resolve_event_trace_ids,
    set_event_trace_context,
)
from kait_os_main.core.common.events_parts.core.stream_passthrough import (
    ensure_sse_event_string,
    normalize_stream_events_for_sse_passthrough,
    to_sse_transport_event,
)
from kait_os_main.core.common.events_parts.core.tool_lifecycle import (
    build_tool_lifecycle_state,
    ensure_stream_event_identity,
    normalize_stream_event_contract,
    normalize_tool_lifecycle_stream_events,
)
from kait_os_main.core.common.events_parts.execution.adapter import EventAdapter, event_to_sse, sse_to_event
from kait_os_main.core.common.events_parts.execution.model import ExecutionEvent
from kait_os_main.core.common.events_parts.flows.factory import ExecutionEventFactory, event

__all__ = [
    "InternalEventType",
    "COMPACTION_BOUNDARY_RESTART_EVENT",
    "COMPACTION_BOUNDARY_RESTART_MARKER_CONFIG_KEY",
    "InternalEvent",
    "is_internal_event",
    "build_output_update",
    "build_failed_attempt_state",
    "build_interrupt_request",
    "EventType",
    "ROUTED_SYNC_EVENT_TYPES",
    "TOOL_NAME_KEY",
    "TOOL_ARGS_KEY",
    "TOOL_CALL_ID_KEY",
    "TOOL_RESULT_KEY",
    "extract_event_payload",
    "normalize_event_envelope",
    "get_event_trace_context",
    "set_event_trace_context",
    "reset_event_trace_context",
    "resolve_event_trace_ids",
    "ensure_event_trace_payload",
    "ensure_sse_event_string",
    "normalize_stream_events_for_sse_passthrough",
    "to_sse_transport_event",
    "build_tool_lifecycle_state",
    "ensure_stream_event_identity",
    "normalize_stream_event_contract",
    "normalize_tool_lifecycle_stream_events",
    "ExecutionEvent",
    "ExecutionEventFactory",
    "event",
    "EventAdapter",
    "event_to_sse",
    "sse_to_event",
]
