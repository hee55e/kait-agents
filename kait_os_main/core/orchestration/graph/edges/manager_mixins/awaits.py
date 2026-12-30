"""Await dependency collection for EdgeManager."""

from __future__ import annotations

import logging
from typing import Any

from kait_os_main.core.common.enums import EdgeType
from kait_os_main.core.orchestration.graph.edges.field_spec import resolve_field
from kait_os_main.core.orchestration.graph.edges.target_resolution import (
    coerce_target_values,
    extract_target_id,
    resolve_single_target,
)

logger = logging.getLogger(__name__)


class EdgeAwaitDependenciesMixin:
    """Collect explicit await dependencies and augment declared joins."""

    nodes: dict[str, Any]
    edge_index: dict[str, list[dict[str, Any]]]

    def _get_await_inputs(self, node_data: dict[str, Any]) -> list[Any]:  # pragma: no cover - mixed in from index
        raise NotImplementedError

    def get_await_dependencies(self) -> dict[str, dict[str, Any]]:
        await_info: dict[str, dict[str, Any]] = {}

        logger.info("🔄 [EdgeManager] Collecting await dependencies...")
        self._collect_await_inputs(await_info)
        self._collect_await_edges(await_info)
        self._augment_explicit_multi_input(await_info)
        return await_info

    def _collect_await_inputs(self, await_info: dict[str, dict[str, Any]]) -> None:
        for node_id, node_data in self.nodes.items():
            await_inputs = self._get_await_inputs(node_data)
            if not await_inputs:
                continue

            sources: list[str] = []
            include_map: dict[str, bool] = {}
            for item in await_inputs:
                source_node, include_in_input = self._parse_await_item(item)
                if not source_node:
                    continue
                sources.append(source_node)
                include_map[source_node] = include_in_input

            if not sources:
                continue
            await_info[node_id] = {"sources": sources, "include_map": include_map}
            logger.info("   📥 [await_inputs] Node '%s' awaits %d sources: %s", node_id, len(sources), sources)

    def _parse_await_item(self, item: Any) -> tuple[str | None, bool]:
        if isinstance(item, str):
            return item, True
        if isinstance(item, dict):
            source_node = item.get("source") or item.get("node")
            include_in_input = bool(item.get("include", True))
            return source_node, include_in_input
        return None, True

    def _collect_await_edges(self, await_info: dict[str, dict[str, Any]]) -> None:
        total_edges = 0
        await_edges = 0

        for source_node, edges in self.edge_index.items():
            for edge in edges:
                total_edges += 1
                if edge.get("type", EdgeType.LINEAR.value) != EdgeType.AWAIT.value:
                    logger.debug(
                        "   [EdgeManager] Edge %s -> %s (type=%s) - NOT await",
                        source_node,
                        edge.get("target"),
                        edge.get("type"),
                    )
                    continue

                await_edges += 1
                self._register_await_edge_targets(source_node, edge, await_info)

        logger.info("🔄 [EdgeManager] Found %d await edges out of %d total edges", await_edges, total_edges)

    def _register_await_edge_targets(
        self,
        source_node: str,
        edge: dict[str, Any],
        await_info: dict[str, dict[str, Any]],
    ) -> None:
        edge_data = edge.get("data", {}) or {}
        if not isinstance(edge_data, dict):
            edge_data = {}
        include_value = resolve_field(edge, edge_data, EdgeType.AWAIT.value, "include_in_input")
        include_in_input = True if include_value is None else bool(include_value)

        targets: list[str] = []
        primary_target = resolve_single_target(edge, edge_data, EdgeType.AWAIT.value, allow_next=False)
        if primary_target:
            targets.append(primary_target)

        raw_targets = resolve_field(edge, edge_data, EdgeType.AWAIT.value, "targets")
        for target in coerce_target_values(raw_targets):
            target_id = extract_target_id(target, allow_next=False)
            if target_id and target_id not in targets:
                targets.append(target_id)

        for target_node in targets:
            await_info.setdefault(target_node, {"sources": [], "include_map": {}})
            if source_node in await_info[target_node]["sources"]:
                continue

            await_info[target_node]["sources"].append(source_node)
            await_info[target_node]["include_map"][source_node] = include_in_input
            logger.info("   📥 [await edge] %s -> %s (include=%s)", source_node, target_node, include_in_input)

    def _augment_explicit_multi_input(self, await_info: dict[str, dict[str, Any]]) -> None:
        incoming_edges = self._build_incoming_non_parallel_sources()
        augmented_source_count = 0

        for target_node, await_entry in await_info.items():
            sources = incoming_edges.get(target_node, [])
            if len(sources) <= 1:
                continue

            added = self._merge_explicit_join_sources(await_entry, sources)
            if not added:
                continue

            augmented_source_count += added
            logger.info(
                "   🔀 [explicit await] Node '%s' includes %d incoming sources: %s",
                target_node,
                len(sources),
                sources,
            )

        if augmented_source_count > 0:
            logger.info(
                "🔄 [EdgeManager] Added %d incoming dependencies to explicit await targets",
                augmented_source_count,
            )

    def _build_incoming_non_parallel_sources(self) -> dict[str, list[str]]:
        incoming_edges: dict[str, list[str]] = {}
        for source_node, edges in self.edge_index.items():
            for edge in edges:
                target = edge.get("target")
                edge_type = edge.get("type", EdgeType.LINEAR.value)
                if not target or edge_type in {EdgeType.AWAIT.value, EdgeType.PARALLEL.value}:
                    continue
                incoming_edges.setdefault(target, [])
                if source_node not in incoming_edges[target]:
                    incoming_edges[target].append(source_node)
        return incoming_edges

    def _merge_explicit_join_sources(self, await_entry: dict[str, Any], sources: list[str]) -> int:
        added = 0
        existing_sources = set(await_entry.get("sources", []))

        for source in sources:
            if source in existing_sources:
                continue
            await_entry["sources"].append(source)
            await_entry["include_map"][source] = True
            added += 1
        return added
