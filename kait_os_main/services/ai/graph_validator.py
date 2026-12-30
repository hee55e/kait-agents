# 파일명: services/graph_validator.py
"""
Graph Validator Service

Phase 4: AI-Based Graph Generation
그래프 구조적/의미적 유효성을 검증합니다.
"""

from __future__ import annotations

import logging

from .graph_validator_parts.contracts.types import ValidationIssue, ValidationResult, ValidationSeverity
from .graph_validator_parts.validators.semantic import SemanticValidator
from .graph_validator_parts.validators.structural import StructuralValidator

logger = logging.getLogger(__name__)


class GraphValidator:
    """구조적 + 의미적 검증 통합."""

    def __init__(self, db=None):
        self.structural = StructuralValidator()
        self.semantic = SemanticValidator(db)

    async def validate(self, pipeline: dict) -> ValidationResult:
        """전체 검증 수행."""
        structural_result = self.structural.validate(pipeline)
        semantic_result = await self.semantic.validate(pipeline)
        return structural_result.merge(semantic_result)

    def validate_sync(self, pipeline: dict) -> ValidationResult:
        """동기 버전 (구조적 검증만)."""
        return self.structural.validate(pipeline)

    def validate_edges(self, pipeline: dict) -> list[str]:
        """
        EdgeManager를 사용한 엣지 구조 검증.

        라우터 레이어에서 core.orchestration.graph.edges.manager를
        직접 import하지 않도록 서비스 레이어에서 래핑합니다.
        """
        from kait_os_main.core.orchestration.graph.edges.manager import EdgeManager

        try:
            edge_manager = EdgeManager(pipeline)
            return edge_manager.validate_graph()
        except Exception as exc:
            logger.warning("[GraphValidator] Edge validation error: %s", exc)
            return [f"Edge validation failed: {str(exc)}"]


def validate_graph_edges(pipeline: dict) -> list[str]:
    """
    그래프 엣지 검증 유틸리티 함수.

    EdgeManager를 직접 import하지 않고 엣지 검증을 수행할 수 있도록
    서비스 레이어에서 제공하는 헬퍼 함수입니다.
    """
    validator = GraphValidator()
    return validator.validate_edges(pipeline)


__all__ = [
    "ValidationSeverity",
    "ValidationIssue",
    "ValidationResult",
    "StructuralValidator",
    "SemanticValidator",
    "GraphValidator",
    "validate_graph_edges",
]
