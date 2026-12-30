"""
Graph Expression Resolver - n8n 스타일 표현식 해석

외부 계약(클래스/메서드/상수)은 이 파일에서 유지하고,
실제 구현은 책임별 내부 모듈로 분리합니다.
"""

from __future__ import annotations

from typing import Any

from .expression_resolver_parts import (
    BulkValidationResult,
    ExpressionValidationResult,
    EXPRESSION_PATTERN,
    MULTIMODAL_MODIFIER,
    evaluate_expression as _evaluate_expression_impl,
    extract_multimodal_expressions as _extract_multimodal_expressions_impl,
    has_expression as _has_expression_impl,
    is_multimodal_expression as _is_multimodal_expression_impl,
    normalize_expression_path,
    resolve as _resolve_impl,
    resolve_multimodal as _resolve_multimodal_impl,
    resolve_string as _resolve_string_impl,
    try_parse_json,
    create_context_schema_from_graph as _create_context_schema_from_graph_impl,
    validate_config as _validate_config_impl,
    validate_expression as _validate_expression_impl,
)


class ExpressionResolver:
    """표현식 해석기 (Public Facade)."""

    EXPRESSION_PATTERN = EXPRESSION_PATTERN
    MULTIMODAL_MODIFIER = MULTIMODAL_MODIFIER

    @staticmethod
    def is_multimodal_expression(expr: str) -> bool:
        return _is_multimodal_expression_impl(expr)

    @staticmethod
    def _normalize_expression_path(expr: str) -> str:
        return normalize_expression_path(expr)

    @staticmethod
    def extract_multimodal_expressions(text: str) -> list[str]:
        return _extract_multimodal_expressions_impl(text)

    @staticmethod
    def resolve_multimodal(expr: str, context: dict[str, Any]) -> Any:
        return _resolve_multimodal_impl(expr, context)

    @staticmethod
    def resolve(value: Any, context: dict[str, Any], seen: set[int] | None = None) -> Any:
        return _resolve_impl(value, context, seen)

    @staticmethod
    def _resolve_string(value: str, context: dict[str, Any]) -> Any:
        return _resolve_string_impl(value, context)

    @staticmethod
    def _try_parse_json(value: Any) -> Any:
        return try_parse_json(value)

    @staticmethod
    def _evaluate_expression(expr: str, context: dict[str, Any]) -> Any:
        return _evaluate_expression_impl(expr, context)

    @staticmethod
    def has_expression(value: Any) -> bool:
        return _has_expression_impl(value)

    @staticmethod
    def validate_expression(expr: str, context_schema: dict[str, Any] | None = None) -> ExpressionValidationResult:
        return _validate_expression_impl(expr, context_schema)

    @staticmethod
    def validate_config(config: Any, context_schema: dict[str, Any] | None = None) -> BulkValidationResult:
        return _validate_config_impl(config, context_schema)

    @staticmethod
    def create_context_schema_from_graph(pipeline_graph: dict[str, Any], current_node_id: str) -> dict[str, Any]:
        return _create_context_schema_from_graph_impl(pipeline_graph, current_node_id)


__all__ = [
    "ExpressionResolver",
    "ExpressionValidationResult",
    "BulkValidationResult",
]
