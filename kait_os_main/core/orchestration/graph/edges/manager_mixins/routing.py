"""Routing evaluation and traversal for EdgeManager."""

from __future__ import annotations

import logging
from typing import Any, cast
from uuid import UUID

from kait_os_main.core.common.enums import EdgeType, NodeType
from kait_os_main.utils.logger import get_context_logger

from ...execution.context_keys import (
    ERROR,
    CYCLIC_EDGE_TRAVERSED,
    PARALLEL_EXECUTION_EDGES,
    ROUTING_EDGE_TRAVERSED,
    SELECTED_ROUTES,
    SELECTIVE_EDGE_TRAVERSED,
)
from ...execution.context_types import CyclicEdgeTraversed, RoutingEdgeTraversed
from ..base import EdgeBase
from ..factory import EdgeFactory
from ..manager_types import EdgeCompatibility, EdgePriority
from ..target_resolution import resolve_single_target

logger = logging.getLogger(__name__)


class EdgeRoutingMixin:
    """Evaluate outgoing edges and decide next nodes."""

    nodes: dict[str, Any]
    edge_index: dict[str, list[dict[str, Any]]]
    edge_cache: dict[str, EdgeBase]
    priority_map: dict[str, int]

    async def get_next_nodes(
        self,
        current_node_id: str,
        context: dict[str, Any],
        session_id: str | None = None,
        ai_instance_id: UUID | None = None,
        user_id: str | None = None,
    ) -> list[str]:
        scoped_logger = get_context_logger(__name__, session_id=session_id, ai_instance_id=ai_instance_id, user_id=user_id)
        outgoing_edges = self.edge_index.get(current_node_id, [])
        if not outgoing_edges:
            scoped_logger.debug("No outgoing edges from %s", current_node_id)
            return []

        grouped = self._group_edges_by_priority(outgoing_edges)
        self._log_priority_order(scoped_logger, current_node_id, grouped)

        for priority in sorted(grouped.keys()):
            result = await self._evaluate_priority_group(
                current_node_id=current_node_id,
                context=context,
                scoped_logger=scoped_logger,
                priority=priority,
                group_edges=grouped[priority],
            )
            if result["next_nodes"]:
                self._finalize_parallel_marker(context, result["selected_edges"], result["selected_types"])
                return result["next_nodes"]

        return []

    def _group_edges_by_priority(self, outgoing_edges: list[dict[str, Any]]) -> dict[int, list[dict[str, Any]]]:
        sorted_edges = sorted(
            outgoing_edges,
            key=lambda edge: self.priority_map.get(edge.get("type", EdgeType.LINEAR.value), int(EdgePriority.LINEAR)),
        )

        grouped: dict[int, list[dict[str, Any]]] = {}
        for edge_data in sorted_edges:
            edge_type = edge_data.get("type", EdgeType.LINEAR.value)
            priority = int(self.priority_map.get(edge_type, int(EdgePriority.LINEAR)))
            grouped.setdefault(priority, []).append(edge_data)
        return grouped

    def _log_priority_order(
        self,
        scoped_logger: logging.Logger,
        current_node_id: str,
        grouped: dict[int, list[dict[str, Any]]],
    ) -> None:
        ordered = sorted(grouped.keys())
        scoped_logger.info(
            "Evaluating %d edges from node '%s'. Priority order: %s",
            sum(len(edges) for edges in grouped.values()),
            current_node_id,
            [[edge.get("type") for edge in grouped[p]] for p in ordered],
        )

    async def _evaluate_priority_group(
        self,
        *,
        current_node_id: str,
        context: dict[str, Any],
        scoped_logger: logging.Logger,
        priority: int,
        group_edges: list[dict[str, Any]],
    ) -> dict[str, Any]:
        selected_edges: list[dict[str, Any]] = []
        selected_types: set[str] = set()
        next_nodes: list[str] = []

        for edge_data in group_edges:
            if self._should_skip_for_input_type(current_node_id, edge_data, context, scoped_logger):
                continue

            edge_type = edge_data.get("type", EdgeType.LINEAR.value)
            if not self._check_compatibility(edge_type, selected_types):
                scoped_logger.debug("Edge type '%s' incompatible with %s", edge_type, selected_types)
                continue

            edge_obj = self._get_or_create_edge(current_node_id, edge_data)
            if edge_obj is None:
                continue

            targets = await self._traverse_edge(edge_obj, edge_type, context, scoped_logger)
            if not targets:
                continue

            selected_edges.append(edge_data)
            selected_types.add(edge_type)
            next_nodes.extend(targets)

            if self._record_traversed_metadata(edge_obj, edge_data, edge_type, targets, context, scoped_logger):
                return {
                    "selected_edges": selected_edges,
                    "selected_types": selected_types,
                    "next_nodes": targets,
                }

        if len(selected_edges) > 1 and next_nodes:
            scoped_logger.info("[EdgeManager] Multiple edges matched at priority %s; targets=%s", priority, next_nodes)

        return {
            "selected_edges": selected_edges,
            "selected_types": selected_types,
            "next_nodes": next_nodes,
        }

    def _should_skip_for_input_type(
        self,
        current_node_id: str,
        edge_data: dict[str, Any],
        context: dict[str, Any],
        scoped_logger: logging.Logger,
    ) -> bool:
        node_type_label = (self.nodes.get(current_node_id, {}).get("type") or "").lower()
        if node_type_label not in {NodeType.INPUT.value, "inputgate"}:
            return False

        current_input_type = self._extract_current_input_type(context)
        edge_metadata = edge_data.get("data", {}) or {}
        edge_input_type = edge_metadata.get("input_type") or edge_metadata.get("inputType")
        if not edge_input_type:
            return False

        if isinstance(edge_input_type, list):
            allowed_types = set(edge_input_type)
        else:
            allowed_types = {edge_input_type}

        if "default" in allowed_types or current_input_type in allowed_types:
            return False

        scoped_logger.debug(
            "Skipping edge '%s' from '%s' due to input_type mismatch (current=%s, allowed=%s)",
            edge_data.get("id"),
            current_node_id,
            current_input_type,
            allowed_types,
        )
        return True

    def _extract_current_input_type(self, context: dict[str, Any]) -> str:
        current_input_type = context.get("input_type") or context.get("current_input_type")
        if current_input_type:
            return str(current_input_type)

        pipeline_state = context.get("pipeline_state")
        if isinstance(pipeline_state, dict) and pipeline_state.get("input_type"):
            return str(pipeline_state["input_type"])
        return "text"

    def _get_or_create_edge(self, current_node_id: str, edge_data: dict[str, Any]) -> EdgeBase | None:
        edge_id = edge_data.get("id")
        edge = self.edge_cache.get(edge_id)
        if edge is not None:
            return edge

        edge = self._create_edge_object(current_node_id, edge_data)
        if edge is not None and edge_id:
            self.edge_cache[edge_id] = edge
        return edge

    async def _traverse_edge(
        self,
        edge_obj: EdgeBase,
        edge_type: str,
        context: dict[str, Any],
        scoped_logger: logging.Logger,
    ) -> list[str]:
        try:
            targets = await edge_obj.traverse(context)
        except Exception as exc:
            scoped_logger.error("Error evaluating edge '%s': %s", edge_type, exc)
            return []

        return targets or []

    def _record_traversed_metadata(
        self,
        edge_obj: EdgeBase,
        edge_data: dict[str, Any],
        edge_type: str,
        targets: list[str],
        context: dict[str, Any],
        scoped_logger: logging.Logger,
    ) -> bool:
        scoped_logger.info("✅ Edge '%s' TRAVERSED. Targets: %s", edge_obj.get_type(), targets)

        edge_id = edge_data.get("id")
        if edge_type in {EdgeType.SELECTIVE.value, EdgeType.ROUTING.value}:
            payload: RoutingEdgeTraversed = {
                "edge_id": edge_id,
                "edge_type": edge_type,
                "routing_mode": getattr(edge_obj, "routing_mode", None),
                "selected_options": context.get(SELECTED_ROUTES, []),
                "targets": targets,
                "edge_data": edge_data,
            }
            context[ROUTING_EDGE_TRAVERSED] = payload
            context[SELECTIVE_EDGE_TRAVERSED] = payload

        if edge_type != EdgeType.CYCLIC.value:
            return False

        self._record_cyclic_metadata(edge_obj, edge_id, targets, context, scoped_logger)
        scoped_logger.info(
            "Exclusive execution for 'cyclic' edge (iteration %s)",
            context.get(CYCLIC_EDGE_TRAVERSED, {}).get("iteration", 0),
        )
        return True

    def _record_cyclic_metadata(
        self,
        edge_obj: EdgeBase,
        edge_id: str | None,
        targets: list[str],
        context: dict[str, Any],
        scoped_logger: logging.Logger,
    ) -> None:
        if CYCLIC_EDGE_TRAVERSED in context:
            cyclic_payload = cast(CyclicEdgeTraversed, context[CYCLIC_EDGE_TRAVERSED])
            scoped_logger.info(
                "[EdgeManager] Using cyclic info from edge.traverse(): iteration=%s",
                cyclic_payload.get("iteration"),
            )
            return

        payload: CyclicEdgeTraversed = {
            "edge_id": edge_id,
            "iteration": getattr(edge_obj, "iteration_count", 0),
            "max_iterations": getattr(edge_obj, "max_iterations", None),
            "targets": targets,
        }
        context[CYCLIC_EDGE_TRAVERSED] = payload
        scoped_logger.warning("[EdgeManager] Cyclic edge did not set traversed info, using fallback")

    def _finalize_parallel_marker(
        self,
        context: dict[str, Any],
        selected_edges: list[dict[str, Any]],
        selected_types: set[str],
    ) -> None:
        parallel_type = EdgeType.PARALLEL.value
        if parallel_type not in selected_types:
            return
        context[PARALLEL_EXECUTION_EDGES] = [edge for edge in selected_edges if edge.get("type") == parallel_type]

    def _check_compatibility(self, edge_type: str, selected_types: set[str]) -> bool:
        if not selected_types:
            return True
        return all(EdgeCompatibility.are_compatible(edge_type, selected) for selected in selected_types)

    def _create_edge_object(self, source_node_id: str, edge_data: dict) -> EdgeBase | None:
        edge_obj = EdgeFactory.create_from_standard(edge_data)
        if edge_obj is None:
            logger.warning("[EdgeManager] Failed to create edge object from data: %s", edge_data)
        return edge_obj

    def get_edge_info(self, node_id: str) -> dict[str, Any]:
        edges = self.edge_index.get(node_id, [])
        return {
            "node_id": node_id,
            "edge_count": len(edges),
            "edges": [
                {
                    "type": edge.get("type"),
                    "priority": self.priority_map.get(edge.get("type", EdgeType.LINEAR.value), int(EdgePriority.LINEAR)),
                    "target": resolve_single_target(
                        edge,
                        edge.get("data") if isinstance(edge.get("data"), dict) else {},
                        edge.get("type", EdgeType.LINEAR.value),
                    ),
                    "metadata": edge.get("data", {}),
                }
                for edge in edges
            ],
        }

    async def get_error_handler(
        self,
        node_id: str,
        error_info: dict[str, Any],
        context: dict[str, Any],
    ) -> list[str] | None:
        outgoing_edges = self.edge_index.get(node_id, [])
        error_edges = [edge for edge in outgoing_edges if edge.get("type") == EdgeType.ERROR.value]
        if not error_edges:
            return None

        context[ERROR] = error_info
        for edge_data in error_edges:
            edge = self._get_or_create_edge(node_id, edge_data)
            if edge is None:
                continue

            try:
                targets = await edge.traverse(context)
            except Exception as exc:
                logger.error("[EdgeManager] Error evaluating error edge: %s", exc)
                continue

            if targets:
                logger.info("[EdgeManager] Error edge matched: %s -> %s", edge_data.get("id"), targets)
                return targets

        return None
