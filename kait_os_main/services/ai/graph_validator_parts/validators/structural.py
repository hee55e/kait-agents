"""Structural graph validator."""

from __future__ import annotations

import re
from typing import Any

from kait_os_main.core.common.enums import EdgeType, NodeType
from kait_os_main.core.common.node_types import canonical_graph_node_type

from ..contracts.types import ValidationIssue, ValidationResult, ValidationSeverity
from ..rules.structural_edges import StructuralEdgeRules


class StructuralValidator:
    """그래프 구조적 유효성 검증."""

    _CANONICAL_NODE_TYPES = {canonical_graph_node_type(node_type.value) for node_type in NodeType}
    VALID_NODE_TYPES = {t for t in _CANONICAL_NODE_TYPES if t}
    VALID_NODE_TYPES.update({"inputgate", "output_node"})

    VALID_EDGE_TYPES = {edge.value for edge in EdgeType}

    def __init__(self):
        self._edge_rules = StructuralEdgeRules()

    def validate(self, pipeline: dict) -> ValidationResult:
        """전체 구조적 검증."""
        issues: list[ValidationIssue] = []

        if not isinstance(pipeline, dict):
            return ValidationResult(
                is_valid=False,
                issues=[
                    ValidationIssue(
                        severity=ValidationSeverity.ERROR,
                        code="INVALID_TYPE",
                        message="cognitive_pipeline must be a dictionary",
                    )
                ],
            )

        issues.extend(self._validate_basic_structure(pipeline))
        if any(i.code in ("MISSING_NODES", "MISSING_EDGES") for i in issues):
            return ValidationResult(is_valid=False, issues=issues)

        issues.extend(self._validate_nodes(pipeline))
        issues.extend(self._validate_edges(pipeline))
        issues.extend(self._validate_connectivity(pipeline))
        issues.extend(self._validate_cycles(pipeline))

        is_valid = not any(i.severity == ValidationSeverity.ERROR for i in issues)
        return ValidationResult(is_valid=is_valid, issues=issues)

    def _validate_basic_structure(self, pipeline: dict) -> list[ValidationIssue]:
        """기본 구조 검증."""
        issues: list[ValidationIssue] = []

        if "nodes" not in pipeline:
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.ERROR,
                    code="MISSING_NODES",
                    message="'nodes' field is required",
                )
            )
        elif not isinstance(pipeline["nodes"], dict):
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.ERROR,
                    code="INVALID_NODES_TYPE",
                    message="'nodes' must be a dictionary",
                )
            )

        if "edges" not in pipeline:
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.ERROR,
                    code="MISSING_EDGES",
                    message="'edges' field is required",
                )
            )
        elif not isinstance(pipeline["edges"], list):
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.ERROR,
                    code="INVALID_EDGES_TYPE",
                    message="'edges' must be a list",
                )
            )

        nodes = pipeline.get("nodes", {})
        entry_node = pipeline.get("entry_node_id")

        if not entry_node:
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.ERROR,
                    code="MISSING_ENTRY_NODE",
                    message="'entry_node_id' is required",
                )
            )
        elif isinstance(nodes, dict) and entry_node not in nodes:
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.ERROR,
                    code="INVALID_ENTRY_NODE",
                    message=f"entry_node_id '{entry_node}' does not exist in nodes",
                    suggestion=f"Available nodes: {list(nodes.keys())[:5]}...",
                )
            )

        return issues

    def _validate_nodes(self, pipeline: dict) -> list[ValidationIssue]:
        """노드 검증."""
        issues: list[ValidationIssue] = []
        nodes = pipeline.get("nodes", {})

        for node_id, node_data in nodes.items():
            if not re.match(r"^[a-z][a-z0-9_]*$", node_id):
                issues.append(
                    ValidationIssue(
                        severity=ValidationSeverity.WARNING,
                        code="INVALID_NODE_ID_FORMAT",
                        message=f"Node ID '{node_id}' should use lowercase letters, numbers, and underscores",
                        location=node_id,
                    )
                )

            if not isinstance(node_data, dict):
                issues.append(
                    ValidationIssue(
                        severity=ValidationSeverity.ERROR,
                        code="INVALID_NODE_DATA",
                        message=f"Node '{node_id}' data must be a dictionary",
                        location=node_id,
                    )
                )
                continue

            node_type = node_data.get("type")
            if not node_type:
                issues.append(
                    ValidationIssue(
                        severity=ValidationSeverity.ERROR,
                        code="MISSING_NODE_TYPE",
                        message=f"Node '{node_id}' is missing 'type' field",
                        location=node_id,
                    )
                )
                continue

            canonical_type = canonical_graph_node_type(node_data) or node_type
            if canonical_type not in self.VALID_NODE_TYPES:
                issues.append(
                    ValidationIssue(
                        severity=ValidationSeverity.WARNING,
                        code="UNKNOWN_NODE_TYPE",
                        message=f"Node '{node_id}' has unknown type '{node_type}'",
                        location=node_id,
                        suggestion=f"Valid types: {self.VALID_NODE_TYPES}",
                    )
                )
                continue

            issues.extend(self._validate_node_type_fields(node_id, node_data, canonical_type))

        return issues

    def _validate_node_type_fields(
        self,
        node_id: str,
        node_data: dict[str, Any],
        node_type: str,
    ) -> list[ValidationIssue]:
        """노드 타입별 필수 필드 검증."""
        handlers = {
            "llm_node": self._validate_llm_node_fields,
            "tool_node": self._validate_tool_node_fields,
            "processor": self._validate_processor_node_fields,
            "script_node": self._validate_script_node_fields,
            "subgraph_node": self._validate_subgraph_node_fields,
            "merge_node": self._validate_merge_node_fields,
        }
        handler = handlers.get(node_type)
        if handler is None:
            return []
        return handler(node_id, node_data)

    def _validate_llm_node_fields(self, node_id: str, node_data: dict[str, Any]) -> list[ValidationIssue]:
        issues: list[ValidationIssue] = []
        if "llm_config" not in node_data:
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.ERROR,
                    code="MISSING_LLM_CONFIG",
                    message=f"llm_node '{node_id}' requires 'llm_config'",
                    location=node_id,
                )
            )
            return issues

        config = node_data["llm_config"]
        if not isinstance(config, dict):
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.ERROR,
                    code="INVALID_LLM_CONFIG",
                    message=f"llm_node '{node_id}' llm_config must be a dictionary",
                    location=node_id,
                )
            )
            return issues

        if "provider" not in config:
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.ERROR,
                    code="MISSING_PROVIDER",
                    message=f"llm_node '{node_id}' requires 'provider' in llm_config",
                    location=node_id,
                )
            )
        if "model" not in config:
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.ERROR,
                    code="MISSING_MODEL",
                    message=f"llm_node '{node_id}' requires 'model' in llm_config",
                    location=node_id,
                )
            )
        return issues

    def _validate_tool_node_fields(self, node_id: str, node_data: dict[str, Any]) -> list[ValidationIssue]:
        if "tool_name" in node_data:
            return []
        return [
            ValidationIssue(
                severity=ValidationSeverity.ERROR,
                code="MISSING_TOOL_NAME",
                message=f"tool_node '{node_id}' requires 'tool_name'",
                location=node_id,
            )
        ]

    def _validate_processor_node_fields(self, node_id: str, node_data: dict[str, Any]) -> list[ValidationIssue]:
        if "processor_id" in node_data:
            return []
        return [
            ValidationIssue(
                severity=ValidationSeverity.ERROR,
                code="MISSING_PROCESSOR_ID",
                message=f"processor node '{node_id}' requires 'processor_id'",
                location=node_id,
            )
        ]

    def _validate_script_node_fields(self, node_id: str, node_data: dict[str, Any]) -> list[ValidationIssue]:
        if "code" in node_data:
            return []
        return [
            ValidationIssue(
                severity=ValidationSeverity.ERROR,
                code="MISSING_SCRIPT_CODE",
                message=f"script_node '{node_id}' requires 'code'",
                location=node_id,
            )
        ]

    def _validate_subgraph_node_fields(self, node_id: str, node_data: dict[str, Any]) -> list[ValidationIssue]:
        if "ai_instance_id" in node_data:
            return []
        return [
            ValidationIssue(
                severity=ValidationSeverity.ERROR,
                code="MISSING_AI_INSTANCE_ID",
                message=f"subgraph_node '{node_id}' requires 'ai_instance_id'",
                location=node_id,
            )
        ]

    def _validate_merge_node_fields(self, node_id: str, node_data: dict[str, Any]) -> list[ValidationIssue]:
        strategy = node_data.get("merge_strategy", "dict")
        valid_strategies = {"dict", "list", "concat", "first", "custom"}
        if strategy in valid_strategies:
            return []
        return [
            ValidationIssue(
                severity=ValidationSeverity.WARNING,
                code="UNKNOWN_MERGE_STRATEGY",
                message=f"merge_node '{node_id}' has unknown strategy '{strategy}'",
                location=node_id,
                suggestion=f"Valid strategies: {valid_strategies}",
            )
        ]

    def _validate_edges(self, pipeline: dict) -> list[ValidationIssue]:
        return self._edge_rules.validate_edges(pipeline)

    def _validate_connectivity(self, pipeline: dict) -> list[ValidationIssue]:
        return self._edge_rules.validate_connectivity(pipeline)

    def _validate_cycles(self, pipeline: dict) -> list[ValidationIssue]:
        return self._edge_rules.validate_cycles(pipeline)


__all__ = ["StructuralValidator"]
