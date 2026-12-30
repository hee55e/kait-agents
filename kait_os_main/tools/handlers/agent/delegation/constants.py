from __future__ import annotations

from kait_os_main.db_models.execution_state import ExecutionStatus

TERMINAL_STATUSES = {
    ExecutionStatus.COMPLETED,
    ExecutionStatus.FAILED,
    ExecutionStatus.INTERRUPTED,
    ExecutionStatus.TIMEOUT,
}

DEFAULT_SYNC_TIMEOUT_SECONDS = 900
# Active parent tool-loop observer caps are opt-in policy knobs only.
# The ai_network/delegation tool manuals own their long-wait timeout behavior
# with metadata.tool_timeout_seconds=0, so the default must respect the caller's
# sync_timeout_seconds / wait_timeout_seconds instead of silently truncating it.
DEFAULT_ACTIVE_TOOL_SYNC_WAIT_CAP_SECONDS = 0
DEFAULT_WAIT_TIMEOUT_SECONDS = 900
DEFAULT_ACTIVE_TOOL_FETCH_WAIT_CAP_SECONDS = 0
DEFAULT_POLL_INTERVAL_SECONDS = 1.0
DEFAULT_AUTO_CONTINUE_MAX_ATTEMPTS = 3
MAX_AUTO_CONTINUE_ATTEMPTS = 10
SYNC_TIMEOUT_FALLBACK_STATUS = "running_async_fallback"
SYNC_TIMEOUT_ABORT_STATUS = "cancel_requested_on_timeout"
# Public ai_network error code: route=steer cannot deliver attachments to the
# running worker model (live input admission is text-only), so it fails closed.
STEER_ATTACHMENTS_UNSUPPORTED_ERROR_CODE = "steer_attachments_unsupported"

MAX_SANITIZE_DEPTH = 32
MAX_TRACE_CURSOR = 10_000_000
DEFAULT_TRACE_LIMIT = 200
MAX_TRACE_LIMIT = 2000

FRESH_DB_RETRY_CONTEXT_KEY = "_delegate_task_fresh_db_retry"

AI_NETWORK_PARENT_DISPOSITION_CONTEXT_KEY = "_ai_network_effective_parent_disposition"
AI_NETWORK_CONTEXT_PROJECTION_CONTEXT_KEY = "_ai_network_context_projection"
AI_NETWORK_CONTEXT_PROJECTION_NONE = "none"
AI_NETWORK_CONTEXT_PROJECTION_CURRENT_OWNER_INPUT = "current_owner_input"
AI_NETWORK_CONTEXT_PROJECTION_PARENT_SESSION_SNAPSHOT = "parent_session_snapshot"
AI_NETWORK_CONTEXT_PROJECTION_VALUES = frozenset(
    {
        AI_NETWORK_CONTEXT_PROJECTION_NONE,
        AI_NETWORK_CONTEXT_PROJECTION_CURRENT_OWNER_INPUT,
        AI_NETWORK_CONTEXT_PROJECTION_PARENT_SESSION_SNAPSHOT,
    }
)

ASYNC_DELEGATION_LAUNCHED_MESSAGE = "Delegated task started. Use ticket_id to check the result."

THINKING_SEGMENT_TYPES = {"thinking"}
TRACE_SEGMENT_TYPES = {
    "tool_call",
    "tool_output",
    "tool_error",
    "native_tool_call",
    "native_tool_result",
    "processor_start",
    "perception_log",
    "merge_result",
}
LOW_SIGNAL_TRACE_TYPES = {
    "llm_token",
    "intermediate_token",
    "content_chunk",
}
HIGHLIGHT_TRACE_TYPES = {
    "tool_call",
    "tool_output",
    "tool_error",
    "native_tool_call",
    "native_tool_result",
    "processor_start",
    "processor_end",
    "execution_error",
    "execution_timeout",
    "pipeline_complete",
    "pipeline_end",
    "node_complete",
    "progress",
}
PROGRESS_TRACE_TYPES = {
    "tool_call",
    "tool_output",
    "tool_error",
    "native_tool_call",
    "native_tool_result",
    "processor_start",
    "progress",
    "node_complete",
    "pipeline_end",
}
PROGRESS_LABEL_BY_TYPE = {
    "tool_call": "Tool call",
    "tool_output": "Tool output",
    "tool_error": "Tool error",
    "native_tool_call": "Native tool call",
    "native_tool_result": "Native tool result",
    "processor_start": "Processor start",
    "progress": "Progress",
    "node_complete": "Node complete",
    "pipeline_end": "Pipeline end",
}
PROGRESS_DONE_TYPES = {"tool_output", "native_tool_result", "node_complete", "pipeline_end"}
PROGRESS_FAIL_TYPES = {"tool_error"}
PROGRESS_MAX_ITEMS = 20

STRIP_KEYS = {
    "thought_signature",
    "thoughtSignature",
    "thought_signatures",
    "reasoning",
    "reasoning_content",
    "thinking_content",
}

TRACE_EVENT_TYPE_MAP: dict[str, str] = {
    "processor_start": "processor_start",
    "processor_end": "processor_end",
    "processor_output": "processor_output",
    "tool_call": "tool_call",
    "tool_call_start": "tool_call",
    "tool_call_partial": "tool_call",
    "tool_result": "tool_output",
    "tool_error": "tool_error",
    "tool_end": "tool_output",
    "native_tool_call": "native_tool_call",
    "native_tool_result": "native_tool_result",
    "thinking": "thinking",
    "perception_log": "perception_log",
    "progress": "progress",
    "node_start": "node_start",
    "node_complete": "node_complete",
    "pipeline_start": "pipeline_start",
    "pipeline_end": "pipeline_end",
    "pipeline_complete": "pipeline_complete",
    "pipeline_interrupted": "pipeline_interrupted",
    "execution_timeout": "execution_timeout",
    "execution_error": "execution_error",
    "execution_complete": "execution_complete",
    "llm_token": "llm_token",
    "intermediate_token": "intermediate_token",
    "content_chunk": "content_chunk",
}

MAX_ITERATION_MARKERS = (
    "max iteration",
    "maximum iterations",
    "max_iterations",
    "iteration limit",
    "최대 반복",
    "반복 한도",
)
INCOMPLETE_MARKERS = (
    "incomplete output",
    "output incomplete",
    "incomplete result",
    "partial output",
    "partially complete",
    "needs continuation",
    "continuation needed",
    "continue required",
    "please continue",
    "미완성 출력",
    "결과 미완성",
    "부분 완료",
    "이어 작성 필요",
)
FAILURE_TEXT_MARKERS = (
    "error",
    "failed",
    "failure",
    "cannot",
    "unable",
    "오류",
    "실패",
    "불가",
    "unknown provider",
)
