"""
Graph-related SSE event builders.
"""

from datetime import UTC, datetime
from typing import Any

from kait_os_main.utils.sse_event_types import SSEEventType


class SSEGraphEventsMixin:
    """Graph editing/visualization SSE event helpers."""

    @classmethod
    def graph_node_added(
        cls, node_id: str, node_type: str, position: dict[str, float], data: dict[str, Any] | None = None
    ) -> str:
        """Create a graph node added event."""
        event_data = {"node_id": node_id, "node_type": node_type, "position": position}
        if data:
            event_data["data"] = data
        return cls.create_event(SSEEventType.GRAPH_NODE_ADDED, event_data)

    @classmethod
    def graph_node_updated(cls, node_id: str, changes: dict[str, Any]) -> str:
        """Create a graph node updated event."""
        return cls.create_event(SSEEventType.GRAPH_NODE_UPDATED, {"node_id": node_id, "changes": changes})

    @classmethod
    def graph_node_removed(cls, node_id: str) -> str:
        """Create a graph node removed event."""
        return cls.create_event(SSEEventType.GRAPH_NODE_REMOVED, {"node_id": node_id})

    @classmethod
    def graph_edge_added(
        cls, edge_id: str, source: str, target: str, edge_type: str = "linear", data: dict[str, Any] | None = None
    ) -> str:
        """Create a graph edge added event."""
        event_data = {"edge_id": edge_id, "source": source, "target": target, "edge_type": edge_type}
        if data:
            event_data["data"] = data
        return cls.create_event(SSEEventType.GRAPH_EDGE_ADDED, event_data)

    @classmethod
    def graph_edge_removed(cls, edge_id: str) -> str:
        """Create a graph edge removed event."""
        return cls.create_event(SSEEventType.GRAPH_EDGE_REMOVED, {"edge_id": edge_id})

    @classmethod
    def graph_updated(
        cls,
        ai_instance_id: str,
        nodes: list[dict[str, Any]] | None = None,
        edges: list[dict[str, Any]] | None = None,
        full_sync: bool = False,
    ) -> str:
        """Create a graph updated event (bulk update or full sync)."""
        event_data = {"ai_instance_id": ai_instance_id, "full_sync": full_sync}
        if nodes is not None:
            event_data["nodes"] = nodes
        if edges is not None:
            event_data["edges"] = edges
        return cls.create_event(SSEEventType.GRAPH_UPDATED, event_data)

    @classmethod
    def graph_node_update(cls, node_id: str, status: str, timestamp: str | None = None) -> str:
        """Create a graph node status update event."""
        event_data = {
            "node_id": node_id,
            "status": status,
            "timestamp": timestamp or datetime.now(UTC).isoformat(),
        }
        return cls.create_event(SSEEventType.GRAPH_NODE_UPDATE, event_data)

    @classmethod
    def graph_edge_traversal(cls, source: str, target: str, timestamp: str | None = None) -> str:
        """Create a graph edge traversal event."""
        event_data = {
            "source": source,
            "target": target,
            "timestamp": timestamp or datetime.now(UTC).isoformat(),
        }
        return cls.create_event(SSEEventType.GRAPH_EDGE_TRAVERSAL, event_data)
