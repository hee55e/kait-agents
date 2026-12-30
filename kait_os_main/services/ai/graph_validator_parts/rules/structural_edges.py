"""Edge-centric structural validation helpers."""

from __future__ import annotations

from typing import Any

from kait_os_main.core.common.enums import EdgeType
from kait_os_main.core.orchestration.graph.edges.field_spec import resolve_field
from kait_os_main.core.orchestration.graph.edges.target_resolution import (
    coerce_target_values,
    extract_target_id,
    normalize_edge_type as normalize_edge_type_value,
    resolve_single_target,
)

from ..contracts.types import ValidationIssue, ValidationSeverity


class StructuralEdgeRules:
    """Edge, connectivity, cycle validation for structural graph checks."""

    VALID_EDGE_TYPES = {edge.value for edge in EdgeType}

    @staticmethod
    def normalize_edge_type(value: Any) -> str:
        return normalize_edge_type_value(value)

    @staticmethod
    def coerce_list(value: Any) -> list[Any]:
        return coerce_target_values(value, expand_dict_values=False)

    def collect_target_ids(self, values: list[Any]) -> list[str]:
        targets: list[str] = []
        for item in values:
            target_id = extract_target_id(item)
            if target_id:
                targets.append(target_id)
        return targets

    def iter_edge_targets(self, edge: dict[str, Any]) -> list[str]:
        edge_type = self.normalize_edge_type(edge.get("type"))
        data = edge.get("data") or {}

        if edge_type == EdgeType.PARALLEL.value:
            raw_targets = resolve_field(edge, data, EdgeType.PARALLEL.value, "targets")
            values = coerce_target_values(raw_targets)
            return self.collect_target_ids(values)

        if edge_type == EdgeType.CONDITIONAL.value:
            conditions = resolve_field(edge, data, EdgeType.CONDITIONAL.value, "conditions")
            return self.collect_target_ids(self.coerce_list(conditions))

        if edge_type == EdgeType.SELECTIVE.value:
            options = resolve_field(edge, data, EdgeType.SELECTIVE.value, "targets")
            values = list(options.values()) if isinstance(options, dict) else self.coerce_list(options)
            return self.collect_target_ids(values)

        target = resolve_single_target(edge, data, edge_type)
        return [target] if target else []

    def validate_edges(self, pipeline: dict[str, Any]) -> list[ValidationIssue]:
        """엣지 검증."""
        issues: list[ValidationIssue] = []
        edges = pipeline.get("edges", [])
        nodes = pipeline.get("nodes", {})

        for index, edge in enumerate(edges):
            if not isinstance(edge, dict):
                issues.append(
                    ValidationIssue(
                        severity=ValidationSeverity.ERROR,
                        code="INVALID_EDGE_DATA",
                        message=f"Edge at index {index} must be a dictionary",
                    )
                )
                continue

            source = edge.get("source")
            edge_type = self.normalize_edge_type(edge.get("type", EdgeType.LINEAR.value))
            data = edge.get("data") or {}

            issues.extend(self.validate_edge_source(index, source, nodes))
            issues.extend(self.validate_edge_type(source, edge_type))
            issues.extend(self.validate_edge_targets(index, edge, edge_type, source, nodes, data))

        return issues

    def validate_edge_source(
        self,
        index: int,
        source: Any,
        nodes: dict[str, Any],
    ) -> list[ValidationIssue]:
        issues: list[ValidationIssue] = []
        if not source:
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.ERROR,
                    code="MISSING_EDGE_SOURCE",
                    message=f"Edge at index {index} is missing 'source'",
                )
            )
        elif source not in nodes:
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.ERROR,
                    code="INVALID_EDGE_SOURCE",
                    message=f"Edge source '{source}' does not exist in nodes",
                )
            )
        return issues

    def validate_edge_type(self, source: Any, edge_type: str) -> list[ValidationIssue]:
        if edge_type in self.VALID_EDGE_TYPES:
            return []
        return [
            ValidationIssue(
                severity=ValidationSeverity.WARNING,
                code="UNKNOWN_EDGE_TYPE",
                message=f"Edge from '{source}' has unknown type '{edge_type}'",
                suggestion=f"Valid types: {self.VALID_EDGE_TYPES}",
            )
        ]

    def validate_edge_targets(
        self,
        index: int,
        edge: dict[str, Any],
        edge_type: str,
        source: Any,
        nodes: dict[str, Any],
        data: dict[str, Any],
    ) -> list[ValidationIssue]:
        if edge_type == EdgeType.PARALLEL.value:
            return self.validate_parallel_edge_targets(edge, source, nodes, data)
        if edge_type == EdgeType.CONDITIONAL.value:
            return self.validate_conditional_edge_targets(edge, source, nodes, data)
        if edge_type == EdgeType.SELECTIVE.value:
            return self.validate_selective_edge_targets(edge, source, nodes, data)
        return self.validate_single_target_edge(index, edge, edge_type, nodes, data)

    def validate_parallel_edge_targets(
        self,
        edge: dict[str, Any],
        source: Any,
        nodes: dict[str, Any],
        data: dict[str, Any],
    ) -> list[ValidationIssue]:
        issues: list[ValidationIssue] = []
        raw_targets = resolve_field(edge, data, EdgeType.PARALLEL.value, "targets")
        targets = coerce_target_values(raw_targets)
        if not targets:
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.ERROR,
                    code="MISSING_PARALLEL_TARGETS",
                    message=f"Parallel edge from '{source}' requires 'data.targets'",
                )
            )
            return issues

        for item in targets:
            target_id = extract_target_id(item)
            if target_id and target_id not in nodes:
                issues.append(
                    ValidationIssue(
                        severity=ValidationSeverity.ERROR,
                        code="INVALID_PARALLEL_TARGET",
                        message=f"Parallel target '{target_id}' does not exist in nodes",
                    )
                )
        return issues

    def validate_conditional_edge_targets(
        self,
        edge: dict[str, Any],
        source: Any,
        nodes: dict[str, Any],
        data: dict[str, Any],
    ) -> list[ValidationIssue]:
        issues: list[ValidationIssue] = []
        conditions = resolve_field(edge, data, EdgeType.CONDITIONAL.value, "conditions")
        if not conditions:
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.ERROR,
                    code="MISSING_CONDITIONAL_BRANCHES",
                    message=f"Conditional edge from '{source}' requires 'data.conditions'",
                )
            )
            return issues

        for condition in self.coerce_list(conditions):
            branch_target = extract_target_id(condition)
            if branch_target and branch_target not in nodes:
                issues.append(
                    ValidationIssue(
                        severity=ValidationSeverity.ERROR,
                        code="INVALID_BRANCH_TARGET",
                        message=f"Branch target '{branch_target}' does not exist in nodes",
                    )
                )
        return issues

    def validate_selective_edge_targets(
        self,
        edge: dict[str, Any],
        source: Any,
        nodes: dict[str, Any],
        data: dict[str, Any],
    ) -> list[ValidationIssue]:
        issues: list[ValidationIssue] = []
        options = resolve_field(edge, data, EdgeType.SELECTIVE.value, "targets")
        targets = list(options.values()) if isinstance(options, dict) else self.coerce_list(options)
        if not targets:
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.ERROR,
                    code="MISSING_SELECTIVE_TARGETS",
                    message=f"Selective edge from '{source}' requires 'data.targets'",
                )
            )
            return issues

        for item in targets:
            target_id = extract_target_id(item)
            if target_id and target_id not in nodes:
                issues.append(
                    ValidationIssue(
                        severity=ValidationSeverity.ERROR,
                        code="INVALID_SELECTIVE_TARGET",
                        message=f"Selective target '{target_id}' does not exist in nodes",
                    )
                )
        return issues

    def validate_single_target_edge(
        self,
        index: int,
        edge: dict[str, Any],
        edge_type: str,
        nodes: dict[str, Any],
        data: dict[str, Any],
    ) -> list[ValidationIssue]:
        target = resolve_single_target(edge, data, edge_type)

        if not target:
            return [
                ValidationIssue(
                    severity=ValidationSeverity.ERROR,
                    code="MISSING_EDGE_TARGET",
                    message=f"Edge at index {index} is missing 'target'",
                )
            ]
        if target not in nodes:
            return [
                ValidationIssue(
                    severity=ValidationSeverity.ERROR,
                    code="INVALID_EDGE_TARGET",
                    message=f"Edge target '{target}' does not exist in nodes",
                )
            ]
        return []

    def validate_connectivity(self, pipeline: dict[str, Any]) -> list[ValidationIssue]:
        """모든 노드가 entry_node에서 도달 가능한지 검증."""
        issues: list[ValidationIssue] = []
        nodes = pipeline.get("nodes", {})
        edges = pipeline.get("edges", [])
        entry_node = pipeline.get("entry_node_id")

        if not entry_node or not nodes:
            return issues

        adjacency: dict[str, set[str]] = {node_id: set() for node_id in nodes}
        for edge in edges:
            source = edge.get("source")
            if source not in adjacency:
                continue
            for target in self.iter_edge_targets(edge):
                if target in adjacency:
                    adjacency[source].add(target)

        reachable: set[str] = set()
        queue = [entry_node]
        while queue:
            current = queue.pop(0)
            if current in reachable:
                continue
            reachable.add(current)
            queue.extend(adjacency.get(current, set()) - reachable)

        unreachable = set(nodes.keys()) - reachable
        if unreachable:
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.WARNING,
                    code="UNREACHABLE_NODES",
                    message=f"Nodes not reachable from entry: {unreachable}",
                    suggestion="Remove these nodes or add edges to connect them",
                )
            )
        return issues

    def validate_cycles(self, pipeline: dict[str, Any]) -> list[ValidationIssue]:
        """의도하지 않은 순환 검출."""
        issues: list[ValidationIssue] = []
        nodes = pipeline.get("nodes", {})
        edges = pipeline.get("edges", [])

        intentional_cycles: set[tuple[Any, Any]] = set()
        for edge in edges:
            if edge.get("type") == EdgeType.CYCLIC.value:
                source = edge.get("source")
                data = edge.get("data") or {}
                target = resolve_single_target(edge, data, EdgeType.CYCLIC.value)
                if source and target:
                    intentional_cycles.add((source, target))

        adjacency: dict[str, list[str]] = {node_id: [] for node_id in nodes}
        for edge in edges:
            source = edge.get("source")
            if not source or source not in adjacency:
                continue
            edge_type = self.normalize_edge_type(edge.get("type", EdgeType.LINEAR.value))
            if edge_type == EdgeType.CYCLIC.value:
                continue
            for target in self.iter_edge_targets(edge):
                if target in adjacency and (source, target) not in intentional_cycles:
                    adjacency[source].append(target)

        visited: set[str] = set()
        rec_stack: set[str] = set()
        found_cycles: list[list[str]] = []

        def dfs(node: str, path: list[str]) -> None:
            if node in rec_stack:
                cycle_start = path.index(node)
                cycle = path[cycle_start:] + [node]
                found_cycles.append(cycle)
                return
            if node in visited:
                return

            visited.add(node)
            rec_stack.add(node)
            for neighbor in adjacency.get(node, []):
                dfs(neighbor, path + [node])
            rec_stack.remove(node)

        for node_id in nodes:
            if node_id not in visited:
                dfs(node_id, [])

        for cycle in found_cycles:
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.ERROR,
                    code="UNINTENTIONAL_CYCLE",
                    message=f"Unintentional cycle detected: {' -> '.join(cycle)}",
                    suggestion="Use 'cyclic' edge type for intentional loops, or remove the cycle",
                )
            )
        return issues

__all__ = ["StructuralEdgeRules"]
