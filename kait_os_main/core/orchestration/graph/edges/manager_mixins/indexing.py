"""Index build, edge normalization, and merge logic for EdgeManager."""

from __future__ import annotations

import logging
from typing import Any

from kait_os_main.core.common.enums import EdgeType

from ..field_spec import resolve_field
from ..target_resolution import (
    coerce_target_values,
    extract_target_id,
    resolve_single_target,
)

logger = logging.getLogger(__name__)

_MULTI_TARGET_TYPES = {
    EdgeType.PARALLEL.value,
    EdgeType.CONDITIONAL.value,
    EdgeType.SELECTIVE.value,
    EdgeType.AWAIT.value,
}


class EdgeIndexingMixin:
    """Build and normalize source->edges index."""

    nodes: dict[str, Any]
    edges: list[dict[str, Any]]

    def _get_await_inputs(self, node_data: dict[str, Any]) -> list[Any]:
        await_inputs = node_data.get("await_inputs") or node_data.get("await")
        if await_inputs:
            return await_inputs

        config = node_data.get("config")
        if isinstance(config, dict):
            return config.get("await_inputs") or config.get("await") or []
        return []

    def _build_edge_index(self) -> dict[str, list[dict]]:
        index: dict[str, list[dict]] = {}
        self._index_edges_array(index)

        self._merge_multi_target_groups(index)
        await_edge_count = self._auto_generate_await_edges(index)
        if await_edge_count > 0:
            logger.info("[EdgeManager] Auto-generated %d await edges from await_inputs", await_edge_count)

        total_edges = sum(len(edges) for edges in index.values())
        logger.info("[EdgeManager] Built index: %d nodes, %d total edges", len(index), total_edges)
        return index

    def _index_edges_array(self, index: dict[str, list[dict]]) -> None:
        logger.info("[EdgeManager] Using canonical edges array with %d edges", len(self.edges))
        for edge in self.edges:
            source = edge.get("source")
            if not source:
                logger.warning("[EdgeManager] Edge without source: %s", edge)
                continue
            index.setdefault(source, []).append(self._standardize_edge(edge))

    def _merge_multi_target_groups(self, index: dict[str, list[dict]]) -> None:
        for source_node, edges_list in index.items():
            grouped: dict[str, list[dict]] = {}
            other_edges: list[dict] = []

            for edge in edges_list:
                edge_type = edge.get("type", EdgeType.LINEAR.value)
                if edge_type in _MULTI_TARGET_TYPES:
                    grouped.setdefault(edge_type, []).append(edge)
                else:
                    other_edges.append(edge)

            merged_edges = [
                self._merge_multi_target_edges(edge_type, grouped_edges)
                for edge_type, grouped_edges in grouped.items()
            ]
            merged_edges = [edge for edge in merged_edges if edge is not None]

            if merged_edges:
                logger.info(
                    "[EdgeManager] Merged multi-target edges from '%s': %s",
                    source_node,
                    [edge.get("type") for edge in merged_edges],
                )

            index[source_node] = merged_edges + other_edges

    def _merge_multi_target_edges(self, edge_type: str, edges: list[dict]) -> dict | None:
        if not edges:
            return None
        if len(edges) == 1:
            return edges[0]

        base = edges[0].copy()
        base_data = dict(base.get("data", {})) if isinstance(base.get("data"), dict) else {}

        if edge_type == EdgeType.PARALLEL.value:
            self._merge_parallel_edges(base, base_data, edges)
        elif edge_type == EdgeType.CONDITIONAL.value:
            self._merge_conditional_edges(base_data, edges)
        elif edge_type == EdgeType.SELECTIVE.value:
            self._merge_selective_edges(base_data, edges)
        elif edge_type == EdgeType.AWAIT.value:
            self._merge_await_edges(base, base_data, edges)

        base["data"] = base_data
        base["id"] = f"{base.get('source')}_{edge_type}_merged"
        return base

    def _merge_parallel_edges(self, base: dict[str, Any], base_data: dict[str, Any], edges: list[dict]) -> None:
        all_targets: list[Any] = []
        for edge in edges:
            edge_config = self._edge_config(edge)
            target = resolve_single_target(edge, edge_config, EdgeType.PARALLEL.value)
            if target and target not in all_targets:
                all_targets.append(target)

            resolved_targets = resolve_field(edge, edge_config, EdgeType.PARALLEL.value, "targets")
            for resolved in coerce_target_values(resolved_targets):
                resolved_target = extract_target_id(resolved)
                if resolved_target and resolved_target not in all_targets:
                    all_targets.append(resolved_target)

        base_data["targets"] = all_targets
        base["target"] = all_targets[0] if all_targets else None
        base["targets"] = all_targets

    def _merge_conditional_edges(self, base_data: dict[str, Any], edges: list[dict]) -> None:
        all_conditions: list[dict[str, Any]] = []
        seen_targets: set[str] = set()

        for edge in edges:
            edge_config = self._edge_config(edge)
            target = resolve_single_target(edge, edge_config, EdgeType.CONDITIONAL.value)
            existing_conditions = coerce_target_values(
                resolve_field(edge, edge_config, EdgeType.CONDITIONAL.value, "conditions"),
                expand_dict_values=False,
            )
            self._add_conditional_items(all_conditions, seen_targets, existing_conditions, target)

        base_data["conditions"] = all_conditions

    def _add_conditional_items(
        self,
        all_conditions: list[dict[str, Any]],
        seen_targets: set[str],
        existing_conditions: list[Any],
        fallback_target: Any,
    ) -> None:
        if existing_conditions:
            for condition in existing_conditions:
                if not isinstance(condition, dict):
                    continue
                cond_target = extract_target_id(condition)
                if cond_target and cond_target not in seen_targets:
                    all_conditions.append(condition)
                    seen_targets.add(cond_target)
            return

        if fallback_target and fallback_target not in seen_targets:
            expression = f"condition_{len(all_conditions) + 1}"
            all_conditions.append({"expression": expression, "target": fallback_target})
            seen_targets.add(fallback_target)

    def _merge_selective_edges(self, base_data: dict[str, Any], edges: list[dict]) -> None:
        all_routes: dict[str, dict[str, Any]] = {}
        seen_targets: set[str] = set()
        route_idx = 1

        for edge in edges:
            edge_config = self._edge_config(edge)
            target = resolve_single_target(edge, edge_config, EdgeType.SELECTIVE.value)
            resolved_routes = resolve_field(edge, edge_config, EdgeType.SELECTIVE.value, "targets")
            existing_routes = resolved_routes if isinstance(resolved_routes, dict) else {}

            route_idx = self._add_selective_routes(
                all_routes,
                seen_targets,
                route_idx,
                existing_routes,
                target,
            )

        base_data["routes"] = all_routes

    def _add_selective_routes(
        self,
        all_routes: dict[str, dict[str, Any]],
        seen_targets: set[str],
        route_idx: int,
        existing_routes: dict[str, Any],
        fallback_target: Any,
    ) -> int:
        if existing_routes:
            for route_value in existing_routes.values():
                route_target = extract_target_id(route_value, allow_next=False)
                if route_target and route_target not in seen_targets:
                    all_routes[f"route_{route_idx}"] = {"node_id": route_target}
                    seen_targets.add(route_target)
                    route_idx += 1
            return route_idx

        if fallback_target and fallback_target not in seen_targets:
            all_routes[f"route_{route_idx}"] = {"node_id": fallback_target}
            seen_targets.add(fallback_target)
            route_idx += 1
        return route_idx

    def _merge_await_edges(self, base: dict[str, Any], base_data: dict[str, Any], edges: list[dict]) -> None:
        all_targets: list[Any] = []
        for edge in edges:
            edge_config = self._edge_config(edge)
            target = resolve_single_target(edge, edge_config, EdgeType.AWAIT.value, allow_next=False)
            if target and target not in all_targets:
                all_targets.append(target)

            raw_targets = resolve_field(edge, edge_config, EdgeType.AWAIT.value, "targets")
            for existing_target in coerce_target_values(raw_targets):
                target_id = extract_target_id(existing_target, allow_next=False)
                if target_id and target_id not in all_targets:
                    all_targets.append(target_id)

        base_data["targets"] = all_targets
        base["target"] = all_targets[0] if all_targets else None
        logger.debug("[EdgeManager] Merged await edge targets: %s", all_targets)

    def _auto_generate_await_edges(self, index: dict[str, list[dict]]) -> int:
        await_edge_count = 0
        for node_id, node_data in self.nodes.items():
            await_inputs = self._get_await_inputs(node_data)
            if not await_inputs:
                continue

            for item in await_inputs:
                source_node, include_in_input = self._parse_await_input_item(node_id, item)
                if not source_node:
                    continue
                if self._has_existing_edge(index, source_node, node_id):
                    continue

                index.setdefault(source_node, []).append(
                    self._build_auto_await_edge(source_node, node_id, include_in_input)
                )
                await_edge_count += 1
                logger.debug(
                    "[EdgeManager] Auto-generated await edge: %s -> %s (include_in_input=%s)",
                    source_node,
                    node_id,
                    include_in_input,
                )
        return await_edge_count

    def _parse_await_input_item(self, node_id: str, item: Any) -> tuple[str | None, bool]:
        if isinstance(item, str):
            return item, True
        if isinstance(item, dict):
            source_node = item.get("source") or item.get("node")
            return source_node, bool(item.get("include", True))

        logger.warning("[EdgeManager] Invalid await_inputs item in '%s': %s", node_id, item)
        return None, True

    def _has_existing_edge(self, index: dict[str, list[dict]], source_node: str, target_node: str) -> bool:
        existing_edges = index.get(source_node, [])
        already_exists = False
        for edge in existing_edges:
            edge_config = self._edge_config(edge)
            resolved = resolve_single_target(edge, edge_config, edge.get("type", EdgeType.LINEAR.value))
            if resolved == target_node:
                already_exists = True
                break
        if already_exists:
            logger.debug("[EdgeManager] Skipping await edge %s -> %s (already exists)", source_node, target_node)
        return already_exists

    def _build_auto_await_edge(self, source_node: str, node_id: str, include_in_input: bool) -> dict[str, Any]:
        return {
            "id": f"{source_node}_await_{node_id}",
            "source": source_node,
            "target": node_id,
            "type": EdgeType.AWAIT.value,
            "data": {
                "type": EdgeType.AWAIT.value,
                "target": node_id,
                "include_in_input": include_in_input,
            },
            "_auto_generated": True,
        }

    def _standardize_edge(self, edge: dict[str, Any]) -> dict[str, Any]:
        data = edge.get("data", {})
        data_type = None
        if isinstance(data, dict):
            data_type = data.get("type") or data.get("edgeType") or data.get("edge_type")
        edge_type = edge.get("type") or data_type or EdgeType.LINEAR.value

        default_id = f"{edge.get('source')}_{edge_type}_{edge.get('target', 'none')}"
        standardized = {
            "id": edge.get("id", default_id),
            "source": edge.get("source"),
            "type": edge_type,
            "data": data if isinstance(data, dict) else {},
        }
        if "target" in edge:
            standardized["target"] = edge["target"]
        if not standardized["data"]:
            standardized["data"] = {
                key: value for key, value in edge.items() if key not in ["id", "source", "target", "type", "data"]
            }
        if "type" not in standardized["data"]:
            standardized["data"]["type"] = standardized["type"]
        return standardized

    def _edge_config(self, edge: dict[str, Any]) -> dict[str, Any]:
        config = edge.get("data", {})
        return config if isinstance(config, dict) else {}
