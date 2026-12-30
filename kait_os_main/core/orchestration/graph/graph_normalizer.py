"""Graph normalization and contract-violation detection helpers.

주의:
- 이 모듈의 ``normalize_cognitive_graph()`` 는 마이그레이션/오프라인 변환용입니다.
- 런타임 실행 경로에서는 제거된 입력을 자동 보정하지 말고 즉시 거부해야 합니다.
"""

from __future__ import annotations

from typing import Any

from kait_os_main.core.common.enums import EdgeType
from kait_os_main.core.execution.processor_type_normalizer import (
    ProcessorTypeNormalizationError,
    normalize_processor_type,
)

from .edges.target_resolution import coerce_target_values, extract_target_id, resolve_single_target
from .contracts import find_disallowed_graph_contract_issues

_PATH_FALLBACK_KEYS = {"default", "fallback"}


def normalize_cognitive_graph(pipeline_graph: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Normalize cognitive graph to canonical structure.

    Returns:
        (normalized_graph, migration_messages)
    """
    if not isinstance(pipeline_graph, dict):
        return pipeline_graph, []

    normalized = dict(pipeline_graph)
    migration_messages: list[str] = []

    raw_nodes = normalized.get("nodes") or {}
    if not isinstance(raw_nodes, dict):
        return normalized, migration_messages

    nodes: dict[str, Any] = {
        node_id: dict(node_data) if isinstance(node_data, dict) else node_data for node_id, node_data in raw_nodes.items()
    }
    normalized["nodes"] = nodes

    raw_edges = normalized.get("edges")
    edges: list[dict[str, Any]] = [dict(edge) for edge in raw_edges if isinstance(edge, dict)] if isinstance(raw_edges, list) else []
    existing_edge_ids = {str(edge.get("id")) for edge in edges if edge.get("id")}
    outgoing_sources = {
        str(edge.get("source")).strip() for edge in edges if isinstance(edge.get("source"), str) and str(edge.get("source")).strip()
    }
    migrated_edges: list[dict[str, Any]] = []

    def _next_migrated_edge_id(node_id: str, *, suffix: str) -> str:
        idx = 1
        while True:
            candidate = f"{node_id}_{suffix}_{idx}"
            if candidate not in existing_edge_ids:
                existing_edge_ids.add(candidate)
                return candidate
            idx += 1

    def _has_outgoing_edge(node_id: str) -> bool:
        return node_id in outgoing_sources

    def _append_migrated_edge(node_id: str, edge_payload: dict[str, Any]) -> None:
        migrated_edges.append(edge_payload)
        outgoing_sources.add(node_id)

    for node_id, node_data in nodes.items():
        if not isinstance(node_data, dict):
            continue

        processor_type = node_data.get("processor_type")
        try:
            normalized_processor_type = normalize_processor_type(processor_type)
        except ProcessorTypeNormalizationError:
            normalized_processor_type = None
        if normalized_processor_type and processor_type != normalized_processor_type:
            node_data["processor_type"] = normalized_processor_type
            migration_messages.append(
                f"Node '{node_id}' processor_type '{processor_type}' -> '{normalized_processor_type}'"
            )

        deprecated_edge_config = node_data.pop("edge", None)
        deprecated_next_node_id = node_data.pop("next_node_id", None)
        deprecated_paths = node_data.pop("paths", None)

        if isinstance(deprecated_edge_config, dict):
            if _has_outgoing_edge(node_id):
                migration_messages.append(
                    f"Node '{node_id}' deprecated 'edge' removed (ignored because canonical edges[] exists)"
                )
            else:
                migrated = _build_edge_from_deprecated_config(
                    node_id=node_id,
                    edge_config=deprecated_edge_config,
                    edge_id=_next_migrated_edge_id(node_id, suffix="migrated_edge"),
                )
                if migrated:
                    _append_migrated_edge(node_id, migrated)
                    migration_messages.append(f"Node '{node_id}' deprecated 'edge' migrated to edges[]")
                else:
                    migration_messages.append(f"Node '{node_id}' deprecated 'edge' removed (no valid target)")

        next_target = extract_target_id(deprecated_next_node_id, allow_next=False)
        if next_target:
            if _has_outgoing_edge(node_id):
                migration_messages.append(
                    f"Node '{node_id}' deprecated 'next_node_id' removed (ignored because canonical edges[] exists)"
                )
            else:
                _append_migrated_edge(
                    node_id,
                    {
                        "id": _next_migrated_edge_id(node_id, suffix="migrated_linear"),
                        "source": node_id,
                        "target": next_target,
                        "type": EdgeType.LINEAR.value,
                        "data": {"type": EdgeType.LINEAR.value, "target": next_target},
                    },
                )
                migration_messages.append(
                    f"Node '{node_id}' deprecated 'next_node_id' migrated to linear edge -> '{next_target}'"
                )

        if deprecated_paths is not None:
            if not isinstance(deprecated_paths, dict):
                migration_messages.append(f"Node '{node_id}' deprecated 'paths' removed (invalid type)")
            elif not deprecated_paths:
                migration_messages.append(f"Node '{node_id}' deprecated 'paths' removed (empty)")
            elif _has_outgoing_edge(node_id):
                migration_messages.append(
                    f"Node '{node_id}' deprecated 'paths' removed (ignored because canonical edges[] exists)"
                )
            else:
                migrated_paths_edge = _build_edge_from_deprecated_paths(
                    node_id=node_id,
                    paths_config=deprecated_paths,
                    edge_id=_next_migrated_edge_id(node_id, suffix="migrated_paths"),
                )
                if migrated_paths_edge:
                    _append_migrated_edge(node_id, migrated_paths_edge)
                    migration_messages.append(f"Node '{node_id}' deprecated 'paths' migrated to edges[]")
                else:
                    migration_messages.append(f"Node '{node_id}' deprecated 'paths' removed (no valid targets)")

    if isinstance(raw_edges, list):
        normalized["edges"] = edges + migrated_edges
    else:
        normalized["edges"] = migrated_edges

    return normalized, migration_messages


def _build_edge_from_deprecated_config(
    *,
    node_id: str,
    edge_config: dict[str, Any],
    edge_id: str,
) -> dict[str, Any] | None:
    edge_type = str(edge_config.get("type") or EdgeType.LINEAR.value).strip().lower() or EdgeType.LINEAR.value
    target = resolve_single_target(edge_config, edge_config, edge_type, allow_next=False)
    if target is None:
        targets_list = coerce_target_values(edge_config.get("targets"), expand_dict_values=True)
        target = extract_target_id(targets_list[0], allow_next=False) if targets_list else None

    if target is None and edge_type == EdgeType.LINEAR.value:
        return None

    return {
        "id": edge_id,
        "source": node_id,
        "target": target,
        "type": edge_type,
        "data": dict(edge_config),
    }


def _build_edge_from_deprecated_paths(
    *,
    node_id: str,
    paths_config: dict[str, Any],
    edge_id: str,
) -> dict[str, Any] | None:
    routes: dict[str, str] = {}
    fallback_target: str | None = None

    for raw_key, raw_value in paths_config.items():
        target = extract_target_id(raw_value, allow_next=False)
        if not target:
            continue

        route_key = str(raw_key).strip()
        if route_key.lower() in _PATH_FALLBACK_KEYS:
            if fallback_target is None:
                fallback_target = target
            continue

        normalized_route_key = route_key or f"route_{len(routes) + 1}"
        routes[normalized_route_key] = target

    if not routes and not fallback_target:
        return None

    if not routes and fallback_target:
        return {
            "id": edge_id,
            "source": node_id,
            "target": fallback_target,
            "type": EdgeType.LINEAR.value,
            "data": {"type": EdgeType.LINEAR.value, "target": fallback_target},
        }

    if fallback_target is None:
        fallback_target = next(iter(routes.values()), None)

    data: dict[str, Any] = {
        "type": EdgeType.ROUTING.value,
        "routes": routes,
        "routing_mode": "output_parsing",
    }
    if fallback_target:
        data["fallback"] = fallback_target

    return {
        "id": edge_id,
        "source": node_id,
        "target": fallback_target,
        "type": EdgeType.ROUTING.value,
        "data": data,
    }


__all__ = [
    "find_disallowed_graph_contract_issues",
    "normalize_cognitive_graph",
]
