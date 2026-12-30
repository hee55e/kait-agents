"""Edge Manager - multi-edge routing and evaluation facade."""

from __future__ import annotations

from typing import Any

from kait_os_main.core.common.enums import EdgeType

from .base import EdgeBase
from .manager_mixins import (
    EdgeAwaitDependenciesMixin,
    EdgeIndexingMixin,
    EdgeRoutingMixin,
    EdgeValidationMixin,
)
from .manager_types import (
    EdgeCompatibility,
    EdgeInfoDict,
    EdgePriority,
    NodeEdgeInfoDict,
    StandardEdgeDict,
    build_priority_map,
)


class EdgeManager(
    EdgeIndexingMixin,
    EdgeRoutingMixin,
    EdgeAwaitDependenciesMixin,
    EdgeValidationMixin,
):
    """Central edge controller with backward-compatible public API."""

    nodes: dict[str, Any]
    edges: list[dict[str, Any]]
    edge_index: dict[str, list[dict[str, Any]]]
    edge_cache: dict[str, EdgeBase]
    priority_map: dict[str, int]

    def __init__(self, graph_data: dict[str, Any]):
        self.nodes = graph_data.get("nodes", {}) or {}
        self.edges = graph_data.get("edges", []) or []
        self.edge_index = self._build_edge_index()
        self.edge_cache = {}
        self.priority_map = build_priority_map()
        self.priority_map.setdefault(EdgeType.AWAIT.value, self.priority_map[EdgeType.LINEAR.value] - 1)


__all__ = [
    "StandardEdgeDict",
    "EdgeInfoDict",
    "NodeEdgeInfoDict",
    "EdgePriority",
    "EdgeCompatibility",
    "EdgeManager",
]
