"""Node type normalization compatibility proxy.

Single source of truth is `kait_os_main.core.common.node_types`.
This module remains as a stable import path for graph-layer callers.
"""

from __future__ import annotations

from kait_os_main.core.common.node_types import (
    _CANONICAL_GRAPH_TYPES,
    _META_NODE_TYPES,
    _NODE_TYPE_ALIASES,
    _resolve_alias,
    canonical_graph_node_type,
    canonical_node_type,
    resolve_node_type,
)

__all__ = [
    "resolve_node_type",
    "canonical_node_type",
    "canonical_graph_node_type",
    "_resolve_alias",
    "_NODE_TYPE_ALIASES",
    "_CANONICAL_GRAPH_TYPES",
    "_META_NODE_TYPES",
]
