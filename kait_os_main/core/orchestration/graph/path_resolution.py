from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from kait_os_main.core.config import Config
from kait_os_main.core.orchestration.graph.analyzer import GraphAnalyzer


PathTraversal = Literal["linear", "reachable"]


@dataclass(frozen=True)
class GraphPathResolution:
    node_ids: tuple[str, ...]
    fallback_applied: bool
    reason_code: str | None


def resolve_graph_path_node_ids(
    pipeline_graph: dict[str, Any],
    start_node_id: str | None,
    *,
    max_iterations: int | None = None,
    traversal: PathTraversal = "linear",
) -> GraphPathResolution:
    """Resolve execution-path node IDs with fail-closed policy in one place."""
    if max_iterations is None:
        max_iterations = Config.GRAPH_TRAVERSAL_MAX_NODES

    nodes = pipeline_graph.get("nodes") if isinstance(pipeline_graph, dict) else None
    if not isinstance(nodes, dict) or not nodes:
        return GraphPathResolution((), False, "NO_NODES_IN_GRAPH")

    graph_analyzer = GraphAnalyzer(pipeline_graph)

    if not start_node_id or start_node_id not in nodes:
        return GraphPathResolution((), False, f"START_NODE_INVALID: start_node_id={start_node_id}")

    try:
        node_ids = graph_analyzer.get_node_ids_in_path(
            start_node_id,
            max_iterations=max_iterations,
            traversal=traversal,
        )
    except Exception as exc:
        return GraphPathResolution((), False, f"PATH_ANALYSIS_FAILED: {type(exc).__name__}")

    if not node_ids:
        return GraphPathResolution((), False, "NO_REACHABLE_NODES")

    return GraphPathResolution(tuple(node_ids), False, None)
