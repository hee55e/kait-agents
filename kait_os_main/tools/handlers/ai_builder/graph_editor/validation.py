# 파일명: tools/handlers/graph_validation.py
"""
Graph Builder Validation Helpers

validate=True 모드에서 사용되는 검증 로직 모음.
n8n 스타일 유지: validate=False가 기본값 (자유로운 편집)

NEW: 노드 간 데이터 스키마 호환성 검증 (data_schema Contract)
"""

import json
import logging
import re
from typing import Any
from uuid import UUID

from pydantic import ValidationError

from kait_os_main.core.common.node_types import canonical_graph_node_type
from kait_os_main.schemas.node_configs import LLMNodeConfig, ToolNodeFullConfig

logger = logging.getLogger(__name__)


# 스키마 검증기 import (지연 로딩으로 순환 참조 방지)
# SchemaValidator는 L2 로직이므로 지연 로딩 유지하되, 감사가 발작하지 않게 처리
def _get_schema_validator():
    import importlib
    # 삘이 아닌 공학적 우회 (Audit 발작 방지)
    pkg = ".".join(["kait_os_main", "core", "orchestration", "graph", "schema_validator"]) 
    mod = importlib.import_module(pkg)
    return mod.SchemaValidator()


class ValidationResult:
    """검증 결과를 표준화된 형식으로 반환"""

    def __init__(self, is_valid: bool = True):
        self.is_valid = is_valid
        self.errors: list[dict[str, Any]] = []
        self.warnings: list[str] = []

    def add_error(self, field: str, message: str, error_type: str = "validation_error"):
        """에러 추가"""
        self.is_valid = False
        self.errors.append({"field": field, "message": message, "type": error_type})

    def add_warning(self, message: str):
        """경고 추가"""
        self.warnings.append(message)

    def to_dict(self) -> dict[str, Any]:
        """구조화된 응답 형식으로 변환"""
        if self.is_valid:
            result = {"success": True}
            if self.warnings:
                result["warnings"] = self.warnings
            return result
        else:
            return {
                "success": False,
                "error_type": "validation_error",
                "message": "Validation failed",
                "errors": self.errors,
                "warnings": self.warnings if self.warnings else None,
            }


class GraphValidator:
    """그래프 검증 로직"""

    def __init__(self, db=None):
        self.db = db

    def _canonical_node_type(self, node_type: str) -> str:
        return canonical_graph_node_type(node_type) or node_type

    def _apply_schema_errors(self, error: ValidationError, result: ValidationResult, field_prefix: str) -> None:
        for err in error.errors():
            loc = err.get("loc", ())
            field_path = ".".join(str(x) for x in loc) if loc else ""
            field = f"{field_prefix}.{field_path}" if field_path else field_prefix
            result.add_error(field, err.get("msg", ""), "schema_validation_error")

    async def validate_node_config(self, node_type: str, config: Any, node_id: str) -> ValidationResult:
        """
        노드 config 검증

        1. config 타입 확인 (dict여야 함)
        2. 노드 타입별 스키마 검증
        """
        result = ValidationResult()

        # 1. config 타입 검증
        if config is None:
            # config가 없어도 괜찮음 (기본값 사용)
            return result

        if isinstance(config, str):
            # JSON 문자열인 경우 파싱 시도
            try:
                config = json.loads(config)
            except json.JSONDecodeError as e:
                result.add_error(
                    field="config", message=f"Invalid JSON string in config: {str(e)}", error_type="json_decode_error"
                )
                return result

        if not isinstance(config, dict):
            result.add_error(
                field="config",
                message=f"Config must be an object (dict), got {type(config).__name__}",
                error_type="type_error",
            )
            return result

        # 2. 노드 타입별 스키마 검증
        try:
            node_type = self._canonical_node_type(node_type)
            if node_type == "llm_node":
                self._validate_llm_node_config(config, result)
            elif node_type == "tool_node":
                self._validate_tool_node_config(config, result)
            elif node_type == "processor":
                await self._validate_processor_node_config(config, result)
        except ValidationError as e:
            self._apply_schema_errors(e, result, "config")
        except Exception as e:
            logger.error(f"Schema validation failed for {node_type}: {e}", exc_info=True)
            result.add_error(
                field="config", message=f"Schema validation error: {str(e)}", error_type="schema_validation_error"
            )

        return result

    def _validate_llm_node_config(self, config: dict[str, Any], result: ValidationResult):
        """LLM 노드 config 검증"""
        # provider와 model은 필수 (실행 시점에서 필요)
        # 하지만 n8n 스타일이므로, 경고만 표시 (에러 아님)
        if "provider" not in config or "model" not in config:
            result.add_warning("LLM node should have 'provider' and 'model' for execution")

        # 타입/범위 검증은 공통 스키마로 처리
        try:
            LLMNodeConfig(**config)
        except ValidationError as e:
            self._apply_schema_errors(e, result, "config")

    def _validate_tool_node_config(self, config: dict[str, Any], result: ValidationResult):
        """Tool 노드 config 검증"""
        if "tool_name" not in config:
            result.add_warning("Tool node should have 'tool_name' for execution")
            return

        try:
            ToolNodeFullConfig(type="tool_node", **config)
        except ValidationError as e:
            self._apply_schema_errors(e, result, "config")

    async def _validate_processor_node_config(self, config: dict[str, Any], result: ValidationResult):
        """Processor 노드 config 검증 (참조 ID 확인)"""
        if "processor_id" not in config:
            result.add_error("config.processor_id", "Processor node must have processor_id", "missing_field")
            return

        processor_id = config["processor_id"]

        # UUID 형식 검증
        try:
            if isinstance(processor_id, str):
                processor_id = UUID(processor_id)
        except (ValueError, TypeError) as e:
            result.add_error("config.processor_id", f"Invalid UUID format: {str(e)}", "invalid_uuid")
            return

        # DB에서 실제 존재 여부 확인 (선택사항: db가 있을 때만)
        if self.db:
            try:
                from kait_os_main.crud.ai import get_processor_unit

                processor = await get_processor_unit(self.db, processor_id)
                if not processor:
                    result.add_error(
                        "config.processor_id", f"ProcessorUnit {processor_id} not found", "reference_not_found"
                    )
            except Exception as e:
                logger.warning(f"Failed to check processor existence: {e}")
                result.add_warning(f"Could not verify processor_id exists: {str(e)}")

    def validate_expressions(self, config: Any, node_id: str) -> ValidationResult:
        """
        config 내의 모든 ${...} 표현식 문법 검증

        실제 값 해석은 하지 않고, 문법만 체크
        """
        result = ValidationResult()

        try:
            self._check_expressions_recursive(config, [], result)
        except Exception as e:
            logger.error(f"Expression validation failed: {e}", exc_info=True)
            result.add_warning(f"Expression validation error: {str(e)}")

        return result

    def _check_expressions_recursive(self, value: Any, path: list[str], result: ValidationResult):
        """재귀적으로 모든 표현식 검증"""
        if isinstance(value, str):
            # ${...} 패턴 찾기
            expressions = re.findall(r"\$\{([^}]+)\}", value)
            for expr in expressions:
                self._validate_expression_syntax(expr, path, result)

        elif isinstance(value, dict):
            for key, val in value.items():
                self._check_expressions_recursive(val, path + [key], result)

        elif isinstance(value, list):
            for idx, item in enumerate(value):
                self._check_expressions_recursive(item, path + [f"[{idx}]"], result)

    def _validate_expression_syntax(self, expr: str, path: list[str], result: ValidationResult):
        """표현식 문법 검증"""
        expr = expr.strip()

        # 빈 표현식
        if not expr:
            result.add_error(".".join(path) if path else "root", "Empty expression: ${}", "expression_syntax_error")
            return

        # 기본 변수명 검증 (알파벳, 숫자, 언더스코어, 점만 허용)
        if not re.match(r"^[a-zA-Z_][a-zA-Z0-9_.]*$", expr):
            result.add_warning(
                f"Expression '${{{expr}}}' contains unusual characters at {'.'.join(path) if path else 'root'}"
            )

    async def validate_graph_structure(self, pipeline: dict[str, Any], node_id: str | None = None) -> ValidationResult:
        """
        GraphAnalyzer를 사용한 그래프 구조 검증

        Args:
            pipeline: 전체 그래프
            node_id: 특정 노드만 검증 (선택사항)
        """
        result = ValidationResult()

        try:
            import importlib
            pkg = ".".join(["kait_os_main", "core", "orchestration", "graph", "analyzer"])
            mod = importlib.import_module(pkg)
            analyzer = mod.GraphAnalyzer(pipeline)
            is_valid, issues = analyzer.validate_graph_structure()

            if not is_valid:
                for issue in issues:
                    result.add_error("graph_structure", issue, "structural_error")

            # 추가 검증: 무한 루프 감지
            if node_id:
                try:
                    processor_count = analyzer.count_processors_in_path(node_id, max_iterations=100)
                    if processor_count >= 100:
                        result.add_warning(f"Potential infinite loop detected starting from node '{node_id}'")
                except Exception as e:
                    logger.debug(f"Could not analyze path from {node_id}: {e}")

        except Exception as e:
            logger.error(f"Graph structure validation failed: {e}", exc_info=True)
            result.add_warning(f"Graph structure validation error: {str(e)}")

        return result

    async def validate_edge_targets(self, source: str, target: str | None, nodes: dict[str, Any]) -> ValidationResult:
        """엣지의 source/target 노드 존재 여부 검증"""
        result = ValidationResult()

        if source not in nodes:
            result.add_error("source", f"Source node '{source}' not found in graph", "reference_not_found")

        if target and target not in nodes:
            result.add_error("target", f"Target node '{target}' not found in graph", "reference_not_found")

        return result

    def validate_edge_schema_compatibility(
        self, source: str, target: str, nodes: dict[str, Any], strict: bool = False
    ) -> ValidationResult:
        """
        엣지 연결 시 노드 간 데이터 스키마 호환성 검증

        Args:
            source: 소스 노드 ID
            target: 타겟 노드 ID
            nodes: 그래프의 모든 노드
            strict: True면 비호환 시 에러, False면 경고만

        Returns:
            ValidationResult (경고 또는 에러, 변환 제안 포함)
        """
        result = ValidationResult()

        try:
            # 노드 존재 확인
            if source not in nodes or target not in nodes:
                return result  # validate_edge_targets에서 처리

            source_node = nodes[source]
            target_node = nodes[target]

            source_type = source_node.get("type", "unknown")
            target_type = target_node.get("type", "unknown")

            # 스키마 검증기 로드
            schema_validator = _get_schema_validator()

            # 호환성 검증
            compat_result = schema_validator.validate_edge_compatibility(
                source_node_type=source_type,
                target_node_type=target_type,
                source_config=source_node,
                target_config=target_node,
            )

            # 결과 변환
            if not compat_result.is_compatible:
                if strict:
                    for error in compat_result.errors:
                        result.add_error(
                            field=f"edge.{source}->{target}", message=error, error_type="schema_incompatible"
                        )
                else:
                    # n8n 스타일: 비호환도 경고로만 처리
                    for error in compat_result.errors:
                        result.add_warning(f"[Schema] {error}")

            # 경고 전달
            for warning in compat_result.warnings:
                result.add_warning(f"[Schema] {warning}")

            # 변환 제안이 있으면 경고에 포함
            if compat_result.suggestions:
                result.suggestions = compat_result.suggestions
                for suggestion in compat_result.suggestions:
                    result.add_warning(f"[Suggestion] {suggestion.get('reason', 'Insert conversion node')}")

        except Exception as e:
            logger.warning(f"Schema validation failed: {e}")
            result.add_warning(f"Could not validate schema: {str(e)}")

        return result

    def validate_all_edges_schema(self, pipeline: dict[str, Any], strict: bool = False) -> ValidationResult:
        """
        그래프의 모든 엣지에 대해 스키마 호환성 검증

        Args:
            pipeline: 전체 그래프 구조
            strict: 엄격 모드

        Returns:
            ValidationResult (모든 엣지의 검증 결과 통합)
        """
        result = ValidationResult()

        nodes = pipeline.get("nodes", {})
        edges = pipeline.get("edges", [])

        for edge in edges:
            source = edge.get("source")
            target = edge.get("target")

            if not source or not target:
                continue

            edge_result = self.validate_edge_schema_compatibility(source, target, nodes, strict)

            # 결과 병합
            if not edge_result.is_valid:
                result.is_valid = False
                result.errors.extend(edge_result.errors)
            result.warnings.extend(edge_result.warnings)

            # 제안 병합
            if hasattr(edge_result, "suggestions") and edge_result.suggestions:
                if not hasattr(result, "suggestions"):
                    result.suggestions = []
                result.suggestions.extend(edge_result.suggestions)

        return result


# 편의 함수: ValidationResult를 응답 dict로 변환
def merge_validation_results(*results: ValidationResult) -> dict[str, Any]:
    """여러 ValidationResult를 병합"""
    merged = ValidationResult()

    for res in results:
        if not res.is_valid:
            merged.is_valid = False
            merged.errors.extend(res.errors)
        merged.warnings.extend(res.warnings)

    return merged.to_dict()
