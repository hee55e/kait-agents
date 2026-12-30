"""Graph edge validation rules for EdgeManager."""

from __future__ import annotations

from typing import Any

from kait_os_main.core.common.enums import EdgeType, NodeType

from ..manager_types import EdgeCompatibility


class EdgeValidationMixin:
    """Validate duplicate/incompatible edge configurations."""

    nodes: dict[str, Any]
    edge_index: dict[str, list[dict[str, Any]]]

    def validate_graph(self) -> list[str]:
        issues: list[str] = []
        for node_id, edges in self.edge_index.items():
            node_type_label = (self.nodes.get(node_id, {}).get("type") or "").lower()
            edge_types = [edge.get("type", EdgeType.LINEAR.value) for edge in edges]

            issues.extend(self._validate_duplicate_types(node_id, node_type_label, edge_types))
            issues.extend(self._validate_compatibility(node_id, node_type_label, edge_types))

        return issues

    def _validate_duplicate_types(self, node_id: str, node_type_label: str, edge_types: list[str]) -> list[str]:
        issues: list[str] = []
        duplicates = {edge_type for edge_type in edge_types if edge_types.count(edge_type) > 1}
        if not duplicates:
            return issues

        multi_target_types = {
            EdgeType.PARALLEL.value,
            EdgeType.CONDITIONAL.value,
            EdgeType.SELECTIVE.value,
            EdgeType.AWAIT.value,
        }
        non_multi_duplicates = duplicates - multi_target_types
        if node_type_label in {NodeType.INPUT.value, "inputgate"}:
            non_multi_duplicates -= {EdgeType.LINEAR.value}

        if non_multi_duplicates:
            issues.append(f"Node '{node_id}' has duplicate edge types: {non_multi_duplicates}")
        return issues

    def _validate_compatibility(self, node_id: str, node_type_label: str, edge_types: list[str]) -> list[str]:
        issues: list[str] = []

        for index, type1 in enumerate(edge_types):
            for type2 in edge_types[index + 1 :]:
                if type1 == type2:
                    continue

                if node_type_label in {NodeType.INPUT.value, "inputgate"} and {type1, type2} == {
                    EdgeType.LINEAR.value
                }:
                    continue

                if not EdgeCompatibility.are_compatible(type1, type2):
                    issues.append(f"Node '{node_id}' has incompatible edges: '{type1}' and '{type2}'")

        return issues
