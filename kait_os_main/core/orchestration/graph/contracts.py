"""Graph contract validation helpers used across loader/executor/validator."""

from __future__ import annotations

from typing import Any

_DISALLOWED_NODE_ROUTING_FIELDS = ("next_node_id", "edge", "paths")
_REMOVED_PROCESSOR_TYPE_ALIASES = {"tool", "api"}


def find_disallowed_graph_contract_issues(pipeline_graph: dict[str, Any]) -> list[str]:
    """Return contract violations that must be rejected at runtime."""
    if not isinstance(pipeline_graph, dict):
        return []

    nodes = pipeline_graph.get("nodes")
    if not isinstance(nodes, dict):
        return []

    issues: list[str] = []

    for node_id, node_data in nodes.items():
        if not isinstance(node_data, dict):
            continue

        for disallowed_key in _DISALLOWED_NODE_ROUTING_FIELDS:
            if disallowed_key in node_data:
                issues.append(
                    f"Node '{node_id}' uses removed node-local routing field '{disallowed_key}' (use edges[] only)."
                )

        raw_processor_type = str(node_data.get("processor_type") or "").strip().lower()
        if raw_processor_type in _REMOVED_PROCESSOR_TYPE_ALIASES:
            issues.append(
                f"Node '{node_id}' uses removed processor_type alias '{raw_processor_type}' (use 'utcp')."
            )

    return issues


__all__ = ["find_disallowed_graph_contract_issues"]
