"""
EdgeFieldSpec - Edge 필드 별칭 및 기본값 명세

DSL 준비: 이 모듈은 EdgeFactory의 암묵적 로직을 명시적 스펙으로 정의합니다.
향후 DSL 컴파일러가 직접 읽어서 Edge 구성을 검증할 수 있습니다.

Usage:
    from edges.field_spec import EdgeFieldSpec, resolve_field

    # 필드 값 해석 (별칭 및 폴백 적용)
    targets = resolve_field(edge_data, config, "parallel", "targets")

    # 스펙 조회
    spec = EdgeFieldSpec.get("parallel")
    print(spec.fields["targets"].aliases)
"""

from __future__ import annotations

from typing import Any

from .field_spec_parts import (
    AWAIT_SPEC,
    CONDITIONAL_SPEC,
    CYCLIC_SPEC,
    EDGE_SPECS,
    ERROR_SPEC,
    INTERRUPT_SPEC,
    LINEAR_SPEC,
    PARALLEL_SPEC,
    ROUTING_SPEC,
    SELECTIVE_SPEC,
    EdgeTypeSpec,
    FieldDef,
)


class EdgeFieldSpec:
    """Edge 필드 스펙 레지스트리."""

    @staticmethod
    def get(edge_type: str) -> EdgeTypeSpec | None:
        """Edge 타입의 필드 스펙을 반환합니다."""
        return EDGE_SPECS.get(edge_type)

    @staticmethod
    def list_types() -> list[str]:
        """등록된 모든 Edge 타입을 반환합니다."""
        return list(EDGE_SPECS.keys())

    @staticmethod
    def get_all() -> dict[str, EdgeTypeSpec]:
        """모든 Edge 스펙을 반환합니다."""
        return dict(EDGE_SPECS)

    @staticmethod
    def is_deprecated(edge_type: str) -> bool:
        """Edge 타입이 deprecated인지 확인합니다."""
        spec = EDGE_SPECS.get(edge_type)
        return spec.deprecated if spec else False

    @staticmethod
    def get_replacement(edge_type: str) -> str | None:
        """deprecated 타입의 대체 타입을 반환합니다."""
        spec = EDGE_SPECS.get(edge_type)
        return spec.deprecated_by if spec else None


def resolve_field(
    edge_data: dict[str, Any],
    config: dict[str, Any],
    edge_type: str,
    field_name: str,
    *,
    fallback: Any = None,
) -> Any:
    """
    Edge 필드 값을 해석합니다.

    Args:
        edge_data: 최상위 edge 데이터
        config: edge_data["data"] 또는 {}
        edge_type: Edge 타입
        field_name: 필드명
        fallback: 추가 폴백 값

    Returns:
        해석된 값

    Raises:
        KeyError: 알 수 없는 edge_type 또는 field_name
    """
    spec = EDGE_SPECS.get(edge_type)
    if not spec:
        raise KeyError(f"Unknown edge type: {edge_type}")

    field_def = spec.fields.get(field_name)
    if not field_def:
        raise KeyError(f"Unknown field '{field_name}' for edge type '{edge_type}'")

    return field_def.resolve(edge_data, config, fallback=fallback)


def validate_edge_data(edge_data: dict[str, Any]) -> list[str]:
    """
    Edge 데이터를 검증하고 문제점 목록을 반환합니다.

    Args:
        edge_data: 검증할 edge 데이터

    Returns:
        문제점 리스트 (비어있으면 정상)
    """
    issues = []

    if not edge_data.get("source"):
        issues.append("Missing 'source' field")

    edge_type = edge_data.get("type")
    if not edge_type:
        issues.append("Missing 'type' field")
        return issues

    spec = EDGE_SPECS.get(edge_type)
    if not spec:
        issues.append(f"Unknown edge type: {edge_type}")
        return issues

    issues.extend(spec.validate(edge_data))

    if spec.deprecated:
        issues.append(
            f"Edge type '{edge_type}' is deprecated"
            f"{f', use {spec.deprecated_by} instead' if spec.deprecated_by else ''}"
        )

    return issues


def _map_python_type_to_json_schema(python_type: type | tuple[type, ...] | None) -> str | list[str] | None:
    if not python_type:
        return None
    if python_type == str:
        return "string"
    if python_type == int:
        return "integer"
    if python_type == float:
        return "number"
    if python_type == bool:
        return "boolean"
    if python_type == list:
        return "array"
    if python_type == dict:
        return "object"
    if isinstance(python_type, tuple):
        return ["number", "integer"]
    return None


def export_to_json_schema() -> dict[str, Any]:
    """
    모든 Edge 스펙을 JSON Schema 형식으로 내보냅니다.
    DSL 컴파일러 또는 UI에서 사용할 수 있습니다.

    Returns:
        JSON Schema 호환 딕셔너리
    """
    definitions = {}

    for edge_type, spec in EDGE_SPECS.items():
        properties = {}
        required = list(spec.required_fields)

        for field_name, field_def in spec.fields.items():
            prop = {"description": field_def.description}

            schema_type = _map_python_type_to_json_schema(field_def.python_type)
            if schema_type is not None:
                prop["type"] = schema_type

            if field_def.default is not None:
                prop["default"] = field_def.default

            if len(field_def.aliases) > 1:
                prop["x-aliases"] = list(field_def.aliases)

            properties[field_name] = prop

        edge_definition: dict[str, Any] = {
            "type": "object",
            "properties": properties,
            "required": required,
        }
        if spec.deprecated:
            edge_definition["deprecated"] = True
            if spec.deprecated_by:
                edge_definition["x-deprecated-by"] = spec.deprecated_by

        definitions[edge_type] = edge_definition

    return {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "title": "KAIT Edge Field Specifications",
        "definitions": definitions,
    }


__all__ = [
    "FieldDef",
    "EdgeTypeSpec",
    "LINEAR_SPEC",
    "SELECTIVE_SPEC",
    "CONDITIONAL_SPEC",
    "PARALLEL_SPEC",
    "CYCLIC_SPEC",
    "ERROR_SPEC",
    "ROUTING_SPEC",
    "INTERRUPT_SPEC",
    "AWAIT_SPEC",
    "EDGE_SPECS",
    "EdgeFieldSpec",
    "resolve_field",
    "validate_edge_data",
    "export_to_json_schema",
]
