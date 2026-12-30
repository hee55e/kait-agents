"""Canonical edge field specification catalog."""

from __future__ import annotations

from kait_os_main.core.common.enums import EdgeType

from ..contracts.models import EdgeTypeSpec, FieldDef

# Linear Edge
LINEAR_SPEC = EdgeTypeSpec(
    edge_type=EdgeType.LINEAR.value,
    fields={
        "target": FieldDef(
            name="target",
            aliases=["target"],
            description="Target node ID",
        ),
        "metadata": FieldDef(
            name="metadata",
            aliases=["metadata"],
            from_top_level=False,
            description="Optional metadata",
        ),
    },
    required_fields=["target"],
)

# Selective Edge
SELECTIVE_SPEC = EdgeTypeSpec(
    edge_type=EdgeType.SELECTIVE.value,
    fields={
        "targets": FieldDef(
            name="targets",
            aliases=["routes", "targets", "options"],
            default={},
            python_type=dict,
            description="Route name to target node mapping",
        ),
        "fallback": FieldDef(
            name="fallback",
            aliases=["fallback_node_id", "fallback"],
            description="Fallback node when no route matches",
        ),
        "mode": FieldDef(
            name="mode",
            aliases=["selection_mode", "mode"],
            default="tool",
            description="Selection mode: tool, json, xml/message, auto, or quality_based",
        ),
        "metadata": FieldDef(
            name="metadata",
            aliases=["metadata"],
            from_top_level=False,
        ),
    },
)

# Conditional Edge
CONDITIONAL_SPEC = EdgeTypeSpec(
    edge_type=EdgeType.CONDITIONAL.value,
    fields={
        "conditions": FieldDef(
            name="conditions",
            aliases=["conditions", "branches"],
            default=[],
            python_type=list,
            description="List of condition objects with target",
        ),
        "default_node_id": FieldDef(
            name="default_node_id",
            aliases=["default_node_id", "default"],
            description="Default node when no condition matches",
        ),
        "evaluation_mode": FieldDef(
            name="evaluation_mode",
            aliases=["evaluation_mode"],
            default="first_match",
            description="first_match or all_matches",
        ),
        "metadata": FieldDef(
            name="metadata",
            aliases=["metadata"],
            from_top_level=False,
        ),
    },
    required_fields=["conditions"],
)

# Parallel Edge
PARALLEL_SPEC = EdgeTypeSpec(
    edge_type=EdgeType.PARALLEL.value,
    fields={
        "targets": FieldDef(
            name="targets",
            aliases=["targets", "target"],
            default=[],
            python_type=list,
            description="List of target node IDs to run in parallel",
        ),
        "aggregation_mode": FieldDef(
            name="aggregation_mode",
            aliases=["aggregation_mode"],
            default="wait_all",
            description="wait_all, merge, first_completed, or race",
        ),
        "merge_node": FieldDef(
            name="merge_node",
            aliases=["merge_node", "merge_node_id", "merge_target"],
            description="Node to merge results into",
        ),
        "timeout": FieldDef(
            name="timeout",
            aliases=["timeout", "timeout_seconds"],
            python_type=(int, float),
            description="Positive timeout in seconds",
        ),
        "continue_on_error": FieldDef(
            name="continue_on_error",
            aliases=["continue_on_error"],
            default=True,
            python_type=bool,
            description="Continue execution if one branch fails",
        ),
        "max_concurrent": FieldDef(
            name="max_concurrent",
            aliases=["max_concurrent"],
            python_type=int,
            description="Maximum concurrent executions (positive integer)",
        ),
        "metadata": FieldDef(
            name="metadata",
            aliases=["metadata"],
            from_top_level=False,
        ),
    },
    required_fields=["targets"],
)

# Cyclic Edge
CYCLIC_SPEC = EdgeTypeSpec(
    edge_type=EdgeType.CYCLIC.value,
    fields={
        "target": FieldDef(
            name="target",
            aliases=["target"],
            description="Target node for loop (defaults to source)",
        ),
        "exit_node": FieldDef(
            name="exit_node",
            aliases=["exit_node_id", "exit_node", "exit"],
            description="Node to exit loop to",
        ),
        "conditions": FieldDef(
            name="conditions",
            aliases=["conditions", "condition", "exit_condition", "break_condition"],
            default=[],
            python_type=list,
            description="List of conditions to exit loop",
        ),
        "strategy": FieldDef(
            name="strategy",
            aliases=["cycle_strategy", "strategy"],
            description="fixed_count or conditional (auto-detected from condition)",
        ),
        "max_iterations": FieldDef(
            name="max_iterations",
            aliases=["max_iterations"],
            default=5,
            python_type=int,
            description="Maximum loop iterations",
        ),
        "backoff_base": FieldDef(
            name="backoff_base",
            aliases=["backoff_base"],
            default=2.0,
            from_top_level=False,
            python_type=float,
            description="Exponential backoff base",
        ),
        "max_delay": FieldDef(
            name="max_delay",
            aliases=["max_delay"],
            default=60.0,
            from_top_level=False,
            python_type=float,
            description="Maximum delay between iterations",
        ),
        "timeout": FieldDef(
            name="timeout",
            aliases=["timeout", "timeout_seconds"],
            from_top_level=False,
            python_type=(int, float),
            description="Total timeout for all iterations",
        ),
        "metadata": FieldDef(
            name="metadata",
            aliases=["metadata"],
            from_top_level=False,
        ),
    },
)

# Error Edge
ERROR_SPEC = EdgeTypeSpec(
    edge_type=EdgeType.ERROR.value,
    fields={
        "error_node": FieldDef(
            name="error_node",
            aliases=["error_node_id", "error_node"],
            description="Node to handle errors (falls back to target)",
        ),
        "strategy": FieldDef(
            name="strategy",
            aliases=["strategy"],
            default="fallback",
            from_top_level=False,
            description="fallback, retry, skip, or escalate",
        ),
        "retry_count": FieldDef(
            name="retry_count",
            aliases=["retry_count"],
            default=0,
            from_top_level=False,
            python_type=int,
            description="Number of retries before error handling",
        ),
        "retry_delay": FieldDef(
            name="retry_delay",
            aliases=["retry_delay"],
            default=1.0,
            from_top_level=False,
            python_type=float,
            description="Delay between retries in seconds",
        ),
        "error_types": FieldDef(
            name="error_types",
            aliases=["error_types"],
            from_top_level=False,
            python_type=list,
            description="List of error types to catch",
        ),
        "continue_node": FieldDef(
            name="continue_node",
            aliases=["continue_node_id", "continue_node"],
            from_top_level=False,
            description="Node to continue after error handling",
        ),
        "metadata": FieldDef(
            name="metadata",
            aliases=["metadata"],
            from_top_level=False,
        ),
    },
    required_fields=["error_node"],
)

# Routing Edge
ROUTING_SPEC = EdgeTypeSpec(
    edge_type=EdgeType.ROUTING.value,
    fields={
        "routes": FieldDef(
            name="routes",
            aliases=["routes", "targets"],
            default={},
            from_top_level=False,
            python_type=dict,
            description="Route name to target node mapping",
        ),
        "routing_mode": FieldDef(
            name="routing_mode",
            aliases=["routing_mode", "mode"],
            default="output_parsing",
            from_top_level=False,
            description="output_parsing, tool_call, llm_router, or semantic",
        ),
        "fallback": FieldDef(
            name="fallback",
            aliases=["fallback_node_id", "fallback"],
            from_top_level=False,
            description="Fallback node when no route matches",
        ),
        "router_model": FieldDef(
            name="router_model",
            aliases=["router_model"],
            from_top_level=False,
            description="LLM model for routing decisions",
        ),
        "router_prompt": FieldDef(
            name="router_prompt",
            aliases=["router_prompt"],
            from_top_level=False,
            description="Prompt for LLM router",
        ),
        "route_descriptions": FieldDef(
            name="route_descriptions",
            aliases=["route_descriptions"],
            from_top_level=False,
            python_type=dict,
            description="Description for each route (for semantic matching)",
        ),
        "similarity_threshold": FieldDef(
            name="similarity_threshold",
            aliases=["similarity_threshold"],
            default=0.7,
            from_top_level=False,
            python_type=float,
            description="Threshold for semantic matching",
        ),
        "metadata": FieldDef(
            name="metadata",
            aliases=["metadata"],
            from_top_level=False,
        ),
    },
)

# Interrupt Edge
INTERRUPT_SPEC = EdgeTypeSpec(
    edge_type=EdgeType.INTERRUPT.value,
    fields={
        "continue_node": FieldDef(
            name="continue_node",
            aliases=["continue_node_id", "continue_node"],
            description="Node to continue after interrupt (falls back to target)",
        ),
        "interrupt_type": FieldDef(
            name="interrupt_type",
            aliases=["interrupt_type"],
            default="approval",
            from_top_level=False,
            description="approval, input, or confirmation",
        ),
        "interrupt_message": FieldDef(
            name="interrupt_message",
            aliases=["interrupt_message", "message"],
            from_top_level=False,
            description="Message to display during interrupt",
        ),
        "timeout_seconds": FieldDef(
            name="timeout_seconds",
            aliases=["timeout_seconds", "timeout"],
            from_top_level=False,
            python_type=(int, float),
            description="Timeout for user response",
        ),
        "reject_node": FieldDef(
            name="reject_node",
            aliases=["reject_node_id", "reject_node"],
            from_top_level=False,
            description="Node to go to on rejection",
        ),
        "metadata": FieldDef(
            name="metadata",
            aliases=["metadata"],
            from_top_level=False,
        ),
    },
    required_fields=["continue_node"],
)

# Await Edge
AWAIT_SPEC = EdgeTypeSpec(
    edge_type=EdgeType.AWAIT.value,
    fields={
        "target": FieldDef(
            name="target",
            aliases=["target", "target_node_id"],
            description="Target node ID",
        ),
        "targets": FieldDef(
            name="targets",
            aliases=["targets"],
            default=[],
            python_type=list,
            description="List of target node IDs to wait for (for merged await edges)",
        ),
        "include_in_input": FieldDef(
            name="include_in_input",
            aliases=["include_in_input", "include"],
            default=True,
            python_type=bool,
            description="Whether to include source output in target input",
        ),
        "metadata": FieldDef(
            name="metadata",
            aliases=["metadata"],
            from_top_level=False,
        ),
    },
)

EDGE_SPECS: dict[str, EdgeTypeSpec] = {
    EdgeType.LINEAR.value: LINEAR_SPEC,
    EdgeType.SELECTIVE.value: SELECTIVE_SPEC,
    EdgeType.CONDITIONAL.value: CONDITIONAL_SPEC,
    EdgeType.PARALLEL.value: PARALLEL_SPEC,
    EdgeType.CYCLIC.value: CYCLIC_SPEC,
    EdgeType.ERROR.value: ERROR_SPEC,
    EdgeType.ROUTING.value: ROUTING_SPEC,
    EdgeType.INTERRUPT.value: INTERRUPT_SPEC,
    EdgeType.AWAIT.value: AWAIT_SPEC,
}


__all__ = [
    "FieldDef",
    "EdgeTypeSpec",
    "LINEAR_SPEC",
    "SELECTIVE_SPEC",
    "CONDITIONAL_SPEC",
    "PARALLEL_SPEC",
    "CYCLIC_SPEC",
    "ERROR_SPEC",
    "ROUTING_SPEC",
    "INTERRUPT_SPEC",
    "AWAIT_SPEC",
    "EDGE_SPECS",
]
