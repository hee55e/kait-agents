"""Shared execution context keys for graph runtime."""

from typing import Any

from kait_os_main.core.common.run_cache_keys import RUN_CACHE_KEY
from kait_os_main.core.connector_profiles.runtime_contract import (
    CONNECTOR_PROFILE_EXECUTION_SNAPSHOT_KEY,
)
from kait_os_main.core.execution.final_synthesis_cursor import (
    FINAL_SYNTHESIS_INPUT_CURSOR_KEY,
    RUNTIME_WAKE_CATCHUP_CURSOR_KEY,
)
from kait_os_main.schemas.context_keys import (
    AWAIT_DEPENDENCIES,
    AWAIT_RECEIVED,
    LAST_ERROR,  # noqa: F401 - compatibility re-export
    NODE_OUTPUTS,
    PARALLEL_RESULTS,  # noqa: F401 - compatibility re-export
    PIPELINE_STATE_RUN_CACHE,  # noqa: F401 - compatibility re-export
    SELECTED_ROUTE_COMMAND,  # noqa: F401 - compatibility re-export
    SELECTED_ROUTES,  # noqa: F401 - compatibility re-export
    SUBGRAPH_DEPTH,
    VISIT_COUNT,
)

INTERRUPT_REQUESTED = "_interrupt_requested"

# Parallel execution coordination keys
PARALLEL_EXECUTION_EDGES = "_parallel_execution_edges"
PARALLEL_MERGE_TARGET = "_parallel_merge_target"
PARALLEL_EXECUTION = "_parallel_execution"
PARALLEL_WAIT_ALL = "_parallel_wait_all"
PARALLEL_FIRST_COMPLETED = "_parallel_first_completed"
PARALLEL_CANCEL_REMAINING = "_parallel_cancel_remaining"
PARALLEL_RACE = "_parallel_race"
PARALLEL_SELECT_FASTEST = "_parallel_select_fastest"
PARALLEL_MAJORITY = "_parallel_majority"
PARALLEL_MIN_AGREEMENT = "_parallel_min_agreement"
PARALLEL_MAJORITY_MERGE = "_parallel_majority_merge"
PARALLEL_MERGE = "_parallel_merge"
PARALLEL_MERGE_STRATEGY = "_parallel_merge_strategy"
PARALLEL_CUSTOM = "_parallel_custom"
PARALLEL_AGGREGATOR = "_parallel_aggregator"

# Routing/tracing
MERGE_NODE_FALLBACK = "_merge_node"
ROUTING_EDGE_TRAVERSED = "_routing_edge_traversed"
SELECTIVE_EDGE_TRAVERSED = "_selective_edge_traversed"
CYCLIC_EDGE_TRAVERSED = "_cyclic_edge_traversed"
PENDING_MERGE = "_pending_merge"
CYCLE_STATE = "_cycle_state"
LAST_PROCESSED_NODE = "_last_processed_node_id"

# Execution/runtime metadata
RUN_CACHE_PROCESSOR_ID = "processor_id"
HITL_RESUME_KEY_PREFIX = "_hitl_resume_"
RUN_CACHE_ENV_KEY = "_env"
AWAIT_INCLUDE_MAP = "_await_include_map"  # {node_id: {source: include_in_input}}
AWAIT_READY_QUEUE = "_await_ready_queue"  # [node_id1, node_id2, ...]
EXECUTED_NODES = "_executed_nodes"  # [node_id1, node_id2, ...]
METABOLIC_IDLE_TIMEOUT_SEC = "_metabolic_idle_timeout_sec"
METABOLIC_IDLE_JOURNAL_SEQ = "_metabolic_idle_journal_seq"
METABOLIC_IDLE_PENDING_INPUT_REVISION = "_metabolic_idle_pending_input_revision"

# Pipeline-local state snapshot keys
PIPELINE_EXECUTION_CONTEXT = "_execution_context"
PIPELINE_EDGE_INFO = "_edge_info"
PIPELINE_SELECTIVE_OPTIONS = "_selective_options"
PIPELINE_RUN_CACHE = RUN_CACHE_KEY
# External-input boundary marker written by the ToolExecutor. Mirrors
# ``core.execution.external_input_boundary.EXTERNAL_INPUT_SEEN_KEY``; kept as a
# literal here to avoid importing the execution package from graph runtime.
# ``test_external_input_boundary_contract`` asserts the two stay equal.
EXTERNAL_INPUT_SEEN = "_external_input_seen"
MESSENGER_DELIVERY_PIPELINE_KEY = "messenger_delivery"
REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY = "_server_owned_pipeline_state"
# Per-execution processor config overrides (trigger-selected preset). Server-owned:
# restored from execution input, never injectable through request filter_params.
EXECUTION_CONFIG_OVERRIDES_PIPELINE_KEY = "execution_config_overrides"
# Per-session execution override (model connection id, reasoning effort). Server-owned:
# restored from execution input, never injectable through request filter_params.
SESSION_EXECUTION_OVERRIDE_PIPELINE_KEY = "session_execution_override"

RUNTIME_OWNED_PIPELINE_STATE_KEYS = frozenset(
    {
        PIPELINE_EXECUTION_CONTEXT,
        PIPELINE_EDGE_INFO,
        PIPELINE_SELECTIVE_OPTIONS,
        PIPELINE_RUN_CACHE,
        FINAL_SYNTHESIS_INPUT_CURSOR_KEY,
        RUNTIME_WAKE_CATCHUP_CURSOR_KEY,
        MESSENGER_DELIVERY_PIPELINE_KEY,
        "owner_input_attestation",
        REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY,
        # Subagent worker contract and its tool narrowing are restored from
        # server-owned execution input; request filter_params may neither
        # inject nor replace them.
        "subagent_worker",
        "_server_owned_tool_narrowing",
        EXECUTION_CONFIG_OVERRIDES_PIPELINE_KEY,
        SESSION_EXECUTION_OVERRIDE_PIPELINE_KEY,

        CONNECTOR_PROFILE_EXECUTION_SNAPSHOT_KEY,
        "current_processor",
        "pipeline_graph",
        "processor_map",
        "node_id",
        "parallel_group_id",
        "processor_list",
        "attachments",
        "world_session_id",
        "session_id",
        "user_id",
        "ai_instance_id",
        "processor_id",
        "execution_id",
        "turn_id",
        "execution_input_data",
        "input_data",
        "current_turn_user_message_id",
        "input_type",
        "parsed_attachments",
        "conversation_timestamps",
        "current_input",
        "original_user_input",
        "previous_output",
        "execution_logs",
        "current_step",
        "total_steps",
    }
)


def merge_filter_params_preserving_runtime_authority(
    state: dict[str, Any],
    filter_params: dict[str, Any] | None,
) -> list[str]:
    """Merge request filter inputs without replacing server-owned runtime state."""

    if not isinstance(filter_params, dict):
        return []
    dropped_keys: list[str] = []
    for key, value in filter_params.items():
        if key in RUNTIME_OWNED_PIPELINE_STATE_KEYS:
            dropped_keys.append(str(key))
            continue
        state[key] = value
    return sorted(dropped_keys)

# Branch suspension keys
SUSPENDED_BRANCHES = "_suspended_branches"  # {node_id: SuspendedBranchInfo}
BRANCH_SUSPENSION_REASON = "_branch_suspension_reason"  # "await_dependencies" | "interrupt"
SUSPENDED_TARGET = "_suspended_target"
AWAITING_SOURCES = "_awaiting_sources"
SOURCE_NODE_ID = "_source_node_id"
NODE_QUALITY_SCORES = "_node_quality_scores"
NODE_PROCESSOR_MAP = "_node_processor_map"
CONTEXT_DB_SESSION = "_db_session"

# Cyclic context keys
CYCLIC_TARGET_OVERRIDE = "_cyclic_target_override"
CYCLE_DELAY = "_cycle_delay"

# Error context contract keys
ERROR = "_error"
PIPELINE_SHOULD_STOP = "_pipeline_should_stop"
ERROR_HANDLED = "_error_handled"
ERROR_STRATEGY = "_error_strategy"
ORIGINAL_ERROR = "_original_error"
FAILED_NODE_ID = "_failed_node_id"
RETRY_COUNT = "_retry_count"
RETRY_DELAY = "_retry_delay"
IS_RETRY = "_is_retry"
RETRIES_EXHAUSTED = "_retries_exhausted"
ERROR_IGNORED = "_error_ignored"
IGNORED_ERROR = "_ignored_error"
COMPENSATION_REQUIRED = "_compensation_required"
ERROR_RETRY_STATE_KEY_PREFIX = "_error_retry_"

# Keys needed for checkpoint persistence (Critical Execution State)
PERSISTABLE_INTERNAL_KEYS = {
    NODE_OUTPUTS,
    EXECUTED_NODES,
    AWAIT_DEPENDENCIES,
    AWAIT_RECEIVED,
    AWAIT_INCLUDE_MAP,
    AWAIT_READY_QUEUE,
    VISIT_COUNT,
    INTERRUPT_REQUESTED,
    PARALLEL_EXECUTION_EDGES,
    PARALLEL_MERGE_TARGET,
    PENDING_MERGE,
    CYCLE_STATE,
    LAST_PROCESSED_NODE,
    SUBGRAPH_DEPTH,
    # The external-input boundary is critical execution state: a resumed run
    # that forgets it would silently re-enable effects for a run that already
    # observed untrusted sources.
    EXTERNAL_INPUT_SEEN,
    # HITL resume keys are handled dynamically via prefix check
}
