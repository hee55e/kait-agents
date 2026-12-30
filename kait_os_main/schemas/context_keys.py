"""
Shared context keys (Layer 0)
Standard constants used for state communication between L1 and L2.
"""

# Graph Orchestration Selection Keys
SELECTED_ROUTES = "_selected_routes"
SELECTED_ROUTE_COMMAND = "_selected_route_command"

# Node/Execution State Keys
NODE_OUTPUTS = "_node_outputs"
EXECUTED_NODES = "_executed_nodes"
VISIT_COUNT = "_visit_count"
LAST_ERROR = "_last_error"
PARALLEL_RESULTS = "_parallel_results"
SUBGRAPH_DEPTH = "_subgraph_depth"

# Await Dependencies
AWAIT_DEPENDENCIES = "_await_dependencies"
AWAIT_RECEIVED = "_await_received"

# Pipeline-local cache serialization key
PIPELINE_STATE_RUN_CACHE = "_run_cache"
ASSISTANT_DURABLE_BOUNDARY_RESET_REQUIRED = "_assistant_durable_boundary_reset_required"

# ContextBuilder incremental reuse keys stored inside run_cache
CONTEXT_FILTER_RESULT_CACHE = "_context_filter_result_cache"
CONTEXT_FILTER_RESULT_CACHE_KEYS = "_context_filter_result_cache_keys"
CONTEXT_BUILD_SIGNATURE = "_context_build_signature"
CONTEXT_DIRTY_FILTERS = "_context_dirty_filters"
CONTEXT_SENSOR_DIRTY_FILTERS = "_context_sensor_dirty_filters"
CONTEXT_SENSOR_DIRTY_EPOCH = "_context_sensor_dirty_epoch"
CONTEXT_SENSOR_PREWARM_TRACE = "_context_sensor_prewarm_trace"
CONTEXT_PREWARMED_AT = "_context_prewarmed_at"
CONTEXT_PREWARMED_FILTERS = "_context_prewarmed_filters"
CONTEXT_FILTER_LATENCY_TRACE = "_context_filter_latency_trace"

CONTEXT_FILTER_ACTIVATION_TRACE = "_context_filter_activation_trace"

CONTEXT_FILTER_DISPATCH_TRACE = "_context_filter_dispatch_trace"