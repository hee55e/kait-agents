from __future__ import annotations

from enum import Enum
from typing import TYPE_CHECKING, TypeAlias, TypeGuard, TypedDict

from kait_os_main.core.common.interrupts import InterruptInfo

if TYPE_CHECKING:
    from kait_os_main.core.common.content import UniversalContent as InternalEventOutput
else:
    InternalEventOutput: TypeAlias = str | list[dict[str, object]]

InternalEventJSONScalar: TypeAlias = str | int | float | bool | None
InternalEventJSONValue: TypeAlias = (
    InternalEventJSONScalar | list["InternalEventJSONValue"] | dict[str, "InternalEventJSONValue"]
)
InternalEventMetadata: TypeAlias = dict[str, InternalEventJSONValue]
InternalEventPayload: TypeAlias = dict[str, InternalEventJSONValue]


class InternalEventType(str, Enum):
    """Internal control events shared by graph executors and node executors."""

    OUTPUT_UPDATE = "output_update"
    INTERRUPT_REQUEST = "interrupt_request"
    INPUT_INJECTION_REQUEST = "input_injection_request"
    RESULT = "_internal_result"
    REDIRECT = "_internal_redirect"
    INTERRUPT = "_internal_interrupt"
    SELECT_ROUTE = "_internal_select_route"
    FAILED_ATTEMPT_STATE = "_internal_failed_attempt_state"
    LOOP_BREAK = "_BREAK_"
    LOOP_CONTINUE = "_CONTINUE_"
    LOOP_RETURN = "_RETURN_"


COMPACTION_BOUNDARY_RESTART_EVENT = "_internal_compaction_reignite"
COMPACTION_BOUNDARY_RESTART_MARKER_CONFIG_KEY = "_runtime_compaction_boundary_restart"


class InternalEvent(TypedDict, total=False):
    """Structure of an internal control event."""

    _internal: bool
    type: str
    output: InternalEventOutput
    metadata: InternalEventMetadata
    interrupt_info: InterruptInfo
    payload: InternalEventPayload


def is_internal_event(event: object) -> TypeGuard[InternalEvent]:
    """Check if a dictionary is an internal event."""
    return isinstance(event, dict) and event.get("_internal") is True


def build_output_update(
    output: InternalEventOutput,
    *,
    metadata: InternalEventMetadata | None = None,
) -> InternalEvent:
    """Helper to build an OUTPUT_UPDATE event."""
    event: InternalEvent = {
        "_internal": True,
        "type": InternalEventType.OUTPUT_UPDATE.value,
        "output": output,
    }
    if metadata:
        event["metadata"] = metadata
    return event


def build_failed_attempt_state(
    *,
    output: InternalEventOutput | None = None,
    metadata: InternalEventMetadata | None = None,
    executed_processor: InternalEventPayload | None = None,
    visible_events: list[InternalEventPayload] | None = None,
) -> InternalEvent:
    """Helper to build a deferred failed-attempt snapshot event.

    This event exists so node-level recovery can decide whether to replay the
    failed attempt before mutating ExecutionContext state with partial output or
    bookkeeping.
    """
    payload: InternalEventPayload = {}
    if output is not None:
        payload["output"] = output
    if metadata:
        payload["metadata"] = metadata
    if executed_processor:
        payload["executed_processor"] = executed_processor
    if visible_events:
        payload["visible_events"] = visible_events
    return {
        "_internal": True,
        "type": InternalEventType.FAILED_ATTEMPT_STATE.value,
        "payload": payload,
    }


def build_interrupt_request(interrupt_info: InterruptInfo) -> InternalEvent:
    """Helper to build an INTERRUPT_REQUEST event."""
    return {
        "_internal": True,
        "type": InternalEventType.INTERRUPT_REQUEST.value,
        "interrupt_info": interrupt_info,
    }


class EventType(str, Enum):
    """Standard execution event types emitted during pipeline execution."""

    EXECUTION_JOURNAL_APPEND = "execution_journal_append"
    EXECUTION_PENDING_INPUT_APPENDED = "execution_pending_input_appended"
    EXECUTION_START = "execution_start"
    EXECUTION_COMPLETE = "execution_complete"
    EXECUTION_ERROR = "execution_error"
    EXECUTION_TIMEOUT = "execution_timeout"
    EXECUTION_PAUSED = "execution_paused"
    PIPELINE_START = "pipeline_start"
    PIPELINE_END = "pipeline_end"
    PIPELINE_COMPLETE = "pipeline_complete"
    PIPELINE_STATUS_UPDATE = "pipeline_status_update"
    PIPELINE_INTERRUPTED = "pipeline_interrupted"
    PIPELINE_ERROR = "pipeline_error"
    PIPELINE_WARNING = "pipeline_warning"
    NODE_START = "node_start"
    NODE_COMPLETE = "node_complete"
    PROGRESS = "progress"
    PROCESSOR_START = "processor_start"
    PROCESSOR_END = "processor_end"
    PROCESSOR_OUTPUT = "processor_output"
    PROCESSOR_COMPLETE = "processor_complete"
    PROCESSOR_ERROR = "processor_error"
    CONTENT = "content"
    CONTENT_BLOCK_DELTA = "content_block_delta"
    LLM_TOKEN = "llm_token"
    LLM_CONTENT = "llm_content"
    INTERMEDIATE_TOKEN = "intermediate_token"
    CONTENT_CHUNK = "content_chunk"
    THINKING = "thinking"
    REASONING_START = "reasoning_start"
    REASONING_END = "reasoning_end"
    FINAL_CHUNK = "final_chunk"
    DONE = "done"
    TOOL_CALL = "tool_call"
    TOOL_CALL_START = "tool_call_start"
    TOOL_CALL_PARTIAL = "tool_call_partial"
    TOOL_RESULT = "tool_result"
    TOOL_END = "tool_end"
    TOOL_DELEGATION = "tool_delegation"
    NATIVE_TOOL_CALL = "native_tool_call"
    NATIVE_TOOL_RESULT = "native_tool_result"
    NATIVE_TOOL_UPDATE = "native_tool_update"
    CONDITIONAL_BRANCH = "conditional_branch"
    SELECTIVE_ROUTE_CHOSEN = "selective_route_chosen"
    LOOP_ITERATION = "loop_iteration"
    PARALLEL_GROUP_START = "parallel_group_start"
    PARALLEL_EXECUTION_COMPLETE = "parallel_execution_complete"
    NODE_ERROR = "node_error"
    GRAPH_NODE_UPDATE = "graph_node_update"
    GRAPH_EDGE_TRAVERSAL = "graph_edge_traversal"
    SESSION_CREATED = "session_created"
    SESSION_UPDATED = "session_updated"
    SESSION_DELETED = "session_deleted"
    SESSION_INITIALIZED = "session_initialized"
    HITL_REQUEST = "hitl_request"
    HITL_RESPONSE = "hitl_response"
    AWAITING_INPUT = "awaiting_input"
    HITL_REQUIRED = "hitl_required"
    HITL_APPROVED = "hitl_approved"
    HITL_REJECTED = "hitl_rejected"
    HITL_TIMEOUT = "hitl_timeout"
    HITL_RESUMED = "hitl_resumed"
    INTERRUPT_REQUESTED = "interrupt_requested"
    EXECUTION_RESUMED = "execution_resumed"
    EXECUTION_REJECTED = "execution_rejected"
    TRIGGER_EXHAUSTED = "trigger_exhausted"
    INPUT_INJECTION = "input_injection"
    INPUT_CONSUMED = "input_consumed"
    INPUT_INJECTION_TURN_START = "input_injection_turn_start"
    SCRIPT_SYNTAX_ERROR = "script_syntax_error"
    SCRIPT_EXECUTION_ERROR = "script_execution_error"
    AWAIT_SOURCE_RECEIVED = "await_source_received"
    AWAIT_ALL_READY = "await_all_ready"
    BRANCHES_RECEIVED = "branches_received"
    SUBGRAPH_START = "subgraph_start"
    SUBGRAPH_COMPLETE = "subgraph_complete"
    SUBGRAPH_ERROR = "subgraph_error"
    GRAPH_NODE_ADDED = "graph_node_added"
    GRAPH_NODE_UPDATED = "graph_node_updated"
    GRAPH_NODE_REMOVED = "graph_node_removed"
    GRAPH_EDGE_ADDED = "graph_edge_added"
    GRAPH_EDGE_REMOVED = "graph_edge_removed"
    GRAPH_UPDATED = "graph_updated"
    AI_ATTACHMENT = "ai_attachment"
    VISUAL_BLOCK = "visual_block"
    FILE_CHANGED = "file_changed"
    FILE_WATCH_STARTED = "file_watch_started"
    FILE_CREATED = "file_created"
    FILE_UPDATED = "file_updated"
    FILE_DELETED = "file_deleted"
    DIRECTORY_CREATED = "directory_created"
    DIRECTORY_DELETED = "directory_deleted"
    ASSET_CREATED = "asset_created"
    ASSET_UPDATED = "asset_updated"
    ASSET_DELETED = "asset_deleted"
    IMAGE_SAVED = "image_saved"
    VIDEO_SAVED = "video_saved"
    IMAGE_GENERATION = "image_generation"
    AUDIO_GENERATION = "audio_generation"
    VIDEO_GENERATION = "video_generation"
    MEDIA_GENERATED = "media_generated"
    PERCEPTION_LOG = "perception_log"
    GROUNDING_METADATA = "grounding_metadata"
    RESPONSE_METADATA = "response_metadata"
    TOKEN_USAGE = "token_usage"
    TOKEN_GRID_UPDATE = "token_grid_update"
    COGNITIVE_SEGMENTS_UPDATE = "cognitive_segments_update"
    TOOL_CREATED = "tool_created"
    TOOL_UPDATED = "tool_updated"
    TOOL_DELETED = "tool_deleted"
    USER_TOOL_CREATED = "user_tool_created"
    USER_TOOL_DELETED = "user_tool_deleted"
    TOOL_TEMPLATE_CREATED = "tool_template_created"
    TOOL_TEMPLATE_UPDATED = "tool_template_updated"
    TOOL_TEMPLATE_DELETED = "tool_template_deleted"
    PROCESSOR_CREATED = "processor_created"
    PROCESSOR_UPDATED = "processor_updated"
    PROCESSOR_DELETED = "processor_deleted"
    AI_INSTANCE_CREATED = "ai_instance_created"
    AI_INSTANCE_UPDATED = "ai_instance_updated"
    AI_INSTANCE_DELETED = "ai_instance_deleted"
    CONNECTOR_CONNECTED = "connector_connected"
    CONNECTOR_DISCONNECTED = "connector_disconnected"
    CONNECTOR_UPDATED = "connector_updated"
    CORPUS_NODE_CREATED = "corpus_node_created"
    CORPUS_NODE_UPDATED = "corpus_node_updated"
    CORPUS_NODE_DELETED = "corpus_node_deleted"
    CORPUS_EDGE_CREATED = "corpus_edge_created"
    CORPUS_EDGE_DELETED = "corpus_edge_deleted"
    NEURAL_IMPRINT_CREATED = "neural_imprint_created"
    NEURAL_IMPRINT_UPDATED = "neural_imprint_updated"
    NEURAL_IMPRINT_DELETED = "neural_imprint_deleted"
    TERMINAL_OUTPUT = "terminal_output"
    TERMINAL_ERROR = "terminal_error"
    TERMINAL_EXIT = "terminal_exit"
    TERMINAL_RECONNECT = "terminal_reconnect"
    TERMINAL_KEEPALIVE = "terminal_keepalive"
    TERMINAL_RESIZE = "terminal_resize"
    VIEWPORT_SESSION_CREATED = "viewport_session_created"
    VIEWPORT_SESSION_CLOSED = "viewport_session_closed"
    VIEWPORT_STATE_UPDATE = "viewport_state_update"
    VIEWPORT_ACTION_RESULT = "viewport_action_result"
    VIEWPORT_ARTIFACT = "viewport_artifact"
    VIEWPORT_ARTIFACT_UPDATE = "viewport_artifact_update"
    VIEWPORT_ERROR = "viewport_error"
    STATE_UPDATE = "state_update"
    HEARTBEAT = "heartbeat"
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"
    DEBUG = "debug"
    INTERNAL_RESULT = "_internal_result"
    INTERNAL_SELECT_ROUTE = "_internal_select_route"


ROUTED_SYNC_EVENT_TYPES: frozenset[EventType] = frozenset(
    {
        EventType.GRAPH_NODE_ADDED,
        EventType.GRAPH_NODE_UPDATED,
        EventType.GRAPH_NODE_REMOVED,
        EventType.GRAPH_EDGE_ADDED,
        EventType.GRAPH_EDGE_REMOVED,
        EventType.GRAPH_UPDATED,
        EventType.GRAPH_NODE_UPDATE,
        EventType.GRAPH_EDGE_TRAVERSAL,
        EventType.FILE_CREATED,
        EventType.FILE_UPDATED,
        EventType.FILE_DELETED,
        EventType.FILE_CHANGED,
        EventType.DIRECTORY_CREATED,
        EventType.DIRECTORY_DELETED,
        EventType.ASSET_CREATED,
        EventType.ASSET_UPDATED,
        EventType.ASSET_DELETED,
        EventType.IMAGE_SAVED,
        EventType.VIDEO_SAVED,
        EventType.MEDIA_GENERATED,
        EventType.IMAGE_GENERATION,
        EventType.VIDEO_GENERATION,
        EventType.TOOL_CREATED,
        EventType.TOOL_UPDATED,
        EventType.TOOL_DELETED,
        EventType.USER_TOOL_CREATED,
        EventType.USER_TOOL_DELETED,
        EventType.TOOL_TEMPLATE_CREATED,
        EventType.TOOL_TEMPLATE_UPDATED,
        EventType.TOOL_TEMPLATE_DELETED,
        EventType.PROCESSOR_CREATED,
        EventType.PROCESSOR_UPDATED,
        EventType.PROCESSOR_DELETED,
        EventType.AI_INSTANCE_CREATED,
        EventType.AI_INSTANCE_UPDATED,
        EventType.AI_INSTANCE_DELETED,
        EventType.SESSION_CREATED,
        EventType.SESSION_UPDATED,
        EventType.SESSION_DELETED,
        EventType.SESSION_INITIALIZED,
        EventType.AWAITING_INPUT,
        EventType.HITL_REQUIRED,
        EventType.INTERRUPT_REQUESTED,
        EventType.EXECUTION_REJECTED,
        EventType.EXECUTION_RESUMED,
        EventType.CORPUS_NODE_CREATED,
        EventType.CORPUS_NODE_UPDATED,
        EventType.CORPUS_NODE_DELETED,
        EventType.CORPUS_EDGE_CREATED,
        EventType.CORPUS_EDGE_DELETED,
        EventType.NEURAL_IMPRINT_CREATED,
        EventType.NEURAL_IMPRINT_UPDATED,
        EventType.NEURAL_IMPRINT_DELETED,
        EventType.CONNECTOR_CONNECTED,
        EventType.CONNECTOR_DISCONNECTED,
        EventType.CONNECTOR_UPDATED,
        EventType.VIEWPORT_SESSION_CREATED,
        EventType.VIEWPORT_SESSION_CLOSED,
        EventType.VIEWPORT_STATE_UPDATE,
        EventType.VIEWPORT_ACTION_RESULT,
        EventType.TERMINAL_OUTPUT,
        EventType.TERMINAL_ERROR,
        EventType.TERMINAL_EXIT,
    }
)


TOOL_NAME_KEY = "tool_name"
TOOL_ARGS_KEY = "tool_args"
TOOL_CALL_ID_KEY = "tool_call_id"
TOOL_RESULT_KEY = "result"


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
]
