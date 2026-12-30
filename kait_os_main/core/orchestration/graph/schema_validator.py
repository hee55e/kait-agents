# 파일명: core/orchestration/graph/schema_validator.py
"""
Node Data Schema Validator - 노드 간 데이터 계약(Contract) 검증

노드의 Input/Output 스키마를 정의하고 엣지 연결 시 호환성을 검증합니다.
n8n 스타일 유지: 기본적으로 경고만 표시, validate=True일 때만 차단.
"""

import logging
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional

logger = logging.getLogger(__name__)


class DataType(str, Enum):
    """지원하는 데이터 타입"""

    STRING = "string"
    NUMBER = "number"
    BOOLEAN = "boolean"
    OBJECT = "object"
    ARRAY = "array"
    ANY = "any"  # 모든 타입과 호환


@dataclass
class SchemaField:
    """객체 필드 스키마"""

    type: DataType
    required: bool = False
    description: str = ""
    fields: dict[str, "SchemaField"] = field(default_factory=dict)  # nested object
    items: Optional["SchemaField"] = None  # array items


@dataclass
class DataSchema:
    """노드 입출력 스키마"""

    type: DataType
    description: str = ""
    fields: dict[str, SchemaField] = field(default_factory=dict)  # object의 필드들
    items: SchemaField | None = None  # array의 요소 타입

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "DataSchema":
        """딕셔너리에서 스키마 생성"""
        if not data:
            return cls(type=DataType.ANY)

        type_str = data.get("type", "any")
        try:
            dtype = DataType(type_str)
        except ValueError:
            logger.warning(f"Unknown data type: {type_str}, defaulting to 'any'")
            dtype = DataType.ANY

        schema = cls(type=dtype, description=data.get("description", ""))

        # object 필드 파싱
        if dtype == DataType.OBJECT and "fields" in data:
            for fname, fdata in data["fields"].items():
                schema.fields[fname] = cls._parse_field(fdata)

        # array items 파싱
        if dtype == DataType.ARRAY and "items" in data:
            schema.items = cls._parse_field(data["items"])

        return schema

    @classmethod
    def _parse_field(cls, data: dict[str, Any]) -> SchemaField:
        """필드 스키마 파싱"""
        type_str = data.get("type", "any")
        try:
            dtype = DataType(type_str)
        except ValueError:
            dtype = DataType.ANY

        field_schema = SchemaField(
            type=dtype, required=data.get("required", False), description=data.get("description", "")
        )

        if dtype == DataType.OBJECT and "fields" in data:
            for fname, fdata in data["fields"].items():
                field_schema.fields[fname] = cls._parse_field(fdata)

        if dtype == DataType.ARRAY and "items" in data:
            field_schema.items = cls._parse_field(data["items"])

        return field_schema

    def to_dict(self) -> dict[str, Any]:
        """스키마를 딕셔너리로 변환"""
        result = {"type": self.type.value}

        if self.description:
            result["description"] = self.description

        if self.type == DataType.OBJECT and self.fields:
            result["fields"] = {name: self._field_to_dict(f) for name, f in self.fields.items()}

        if self.type == DataType.ARRAY and self.items:
            result["items"] = self._field_to_dict(self.items)

        return result

    def _field_to_dict(self, f: SchemaField) -> dict[str, Any]:
        """필드를 딕셔너리로 변환"""
        result = {"type": f.type.value}
        if f.required:
            result["required"] = True
        if f.description:
            result["description"] = f.description
        if f.type == DataType.OBJECT and f.fields:
            result["fields"] = {name: self._field_to_dict(sf) for name, sf in f.fields.items()}
        if f.type == DataType.ARRAY and f.items:
            result["items"] = self._field_to_dict(f.items)
        return result


@dataclass
class CompatibilityResult:
    """스키마 호환성 검증 결과"""

    is_compatible: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    suggestions: list[dict[str, Any]] = field(default_factory=list)  # 변환 노드 제안

    def to_dict(self) -> dict[str, Any]:
        result = {
            "is_compatible": self.is_compatible,
        }
        if self.errors:
            result["errors"] = self.errors
        if self.warnings:
            result["warnings"] = self.warnings
        if self.suggestions:
            result["suggestions"] = self.suggestions
        return result


class SchemaValidator:
    """노드 스키마 검증기"""

    def get_node_schema(self, node_type: str) -> tuple[DataSchema | None, DataSchema | None]:
        """
        노드 타입의 입출력 스키마 가져오기

        Returns:
            (input_schema, output_schema) 튜플
        """
        manifest = self._load_manifest(node_type)
        if not manifest:
            return DataSchema(type=DataType.ANY), DataSchema(type=DataType.ANY)

        data_schema = manifest.get("data_schema", {})

        input_schema = DataSchema.from_dict(data_schema.get("input"))
        output_schema = DataSchema.from_dict(data_schema.get("output"))

        return input_schema, output_schema

    def _load_manifest(self, node_type: str) -> dict[str, Any] | None:
        """매니페스트 파일 로드 (캐싱)"""
        from .node_manifest import load_node_manifest

        return load_node_manifest(node_type)

    def validate_edge_compatibility(
        self,
        source_node_type: str,
        target_node_type: str,
        source_config: dict[str, Any] | None = None,
        target_config: dict[str, Any] | None = None,
    ) -> CompatibilityResult:
        """
        엣지 연결 호환성 검증

        Args:
            source_node_type: 소스 노드 타입
            target_node_type: 타겟 노드 타입
            source_config: 소스 노드 설정 (동적 스키마용)
            target_config: 타겟 노드 설정 (동적 스키마용)

        Returns:
            CompatibilityResult 검증 결과
        """
        result = CompatibilityResult(is_compatible=True)

        # 스키마 가져오기
        _, source_output = self.get_node_schema(source_node_type)
        target_input, _ = self.get_node_schema(target_node_type)

        # Tool Node의 경우 동적 스키마 적용
        if source_node_type == "tool_node" and source_config:
            source_output = self._get_tool_output_schema(source_config)

        if target_node_type == "tool_node" and target_config:
            target_input = self._get_tool_input_schema(target_config)

        # 호환성 검증
        self._check_type_compatibility(source_output, target_input, result, path="")

        # 변환 제안 생성
        if not result.is_compatible:
            self._generate_conversion_suggestions(source_output, target_input, result)

        return result

    def _check_type_compatibility(self, source: DataSchema, target: DataSchema, result: CompatibilityResult, path: str):
        """
        타입 호환성 재귀 검증
        """
        prefix = f"{path}." if path else ""

        # any는 모든 것과 호환
        if source.type == DataType.ANY or target.type == DataType.ANY:
            return

        # 기본 타입 일치 확인
        if source.type != target.type:
            result.is_compatible = False
            result.errors.append(
                f"{prefix}Type mismatch: source outputs '{source.type.value}' but target expects '{target.type.value}'"
            )
            return

        # Object 필드 검증
        if source.type == DataType.OBJECT:
            self._check_object_compatibility(source, target, result, path)

        # Array 요소 검증
        if source.type == DataType.ARRAY:
            if source.items and target.items:
                self._check_field_compatibility(source.items, target.items, result, f"{prefix}items")

    def _check_object_compatibility(
        self, source: DataSchema, target: DataSchema, result: CompatibilityResult, path: str
    ):
        """Object 타입 호환성 검증"""
        prefix = f"{path}." if path else ""

        # 타겟이 요구하는 필수 필드가 소스에 있는지 확인
        for field_name, field_schema in target.fields.items():
            if field_name not in source.fields:
                if field_schema.required:
                    result.is_compatible = False
                    result.errors.append(f"{prefix}{field_name}: Required field missing in source output")
                else:
                    result.warnings.append(f"{prefix}{field_name}: Optional field not provided by source")
            else:
                # 필드 타입 검증
                self._check_field_compatibility(
                    source.fields[field_name], field_schema, result, f"{prefix}{field_name}"
                )

        # 소스에만 있는 필드는 경고 (정보 유실 가능)
        for field_name in source.fields:
            if field_name not in target.fields:
                result.warnings.append(f"{prefix}{field_name}: Extra field from source (may be ignored)")

    def _check_field_compatibility(
        self, source_field: SchemaField, target_field: SchemaField, result: CompatibilityResult, path: str
    ):
        """필드 호환성 검증"""
        # any는 모든 것과 호환
        if source_field.type == DataType.ANY or target_field.type == DataType.ANY:
            return

        if source_field.type != target_field.type:
            result.is_compatible = False
            result.errors.append(
                f"{path}: Type mismatch - source has '{source_field.type.value}' "
                f"but target expects '{target_field.type.value}'"
            )
            return

        # Nested object 검증
        if source_field.type == DataType.OBJECT:
            for fname, fschema in target_field.fields.items():
                if fname not in source_field.fields:
                    if fschema.required:
                        result.is_compatible = False
                        result.errors.append(f"{path}.{fname}: Required nested field missing")
                else:
                    self._check_field_compatibility(source_field.fields[fname], fschema, result, f"{path}.{fname}")

    def _generate_conversion_suggestions(self, source: DataSchema, target: DataSchema, result: CompatibilityResult):
        """호환되지 않을 때 변환 제안 생성"""

        # string → object: JSON 파싱 제안
        if source.type == DataType.STRING and target.type == DataType.OBJECT:
            result.suggestions.append(
                {
                    "type": "insert_node",
                    "node_type": "script_node",
                    "label": "JSON Parser",
                    "config": {
                        "code": "def execute(input_data, ctx):\n    import json\n    return json.loads(input_data)"
                    },
                    "reason": "Source outputs string but target expects object. Insert a JSON parser.",
                }
            )

        # object → string: JSON 직렬화 제안
        elif source.type == DataType.OBJECT and target.type == DataType.STRING:
            result.suggestions.append(
                {
                    "type": "insert_node",
                    "node_type": "script_node",
                    "label": "JSON Serializer",
                    "config": {
                        "code": "def execute(input_data, ctx):\n    import json\n    return json.dumps(input_data, ensure_ascii=False)"
                    },
                    "reason": "Source outputs object but target expects string. Insert a JSON serializer.",
                }
            )

        # array → object: 필드 추출 제안
        elif source.type == DataType.ARRAY and target.type == DataType.OBJECT:
            result.suggestions.append(
                {
                    "type": "insert_node",
                    "node_type": "script_node",
                    "label": "Array to Object",
                    "config": {
                        "code": "def execute(input_data, ctx):\n    return {'items': input_data, 'count': len(input_data)}"
                    },
                    "reason": "Source outputs array but target expects object. Insert a converter.",
                }
            )

        # object 필드 누락: 필드 추가 제안
        elif source.type == DataType.OBJECT and target.type == DataType.OBJECT:
            missing_fields = [f for f, s in target.fields.items() if f not in source.fields and s.required]
            if missing_fields:
                result.suggestions.append(
                    {
                        "type": "insert_node",
                        "node_type": "script_node",
                        "label": "Field Mapper",
                        "config": {
                            "code": f"def execute(input_data, ctx):\n    # Add missing fields: {missing_fields}\n    result = dict(input_data)\n    # TODO: Map or add missing fields\n    return result"
                        },
                        "reason": f"Missing required fields: {missing_fields}. Insert a field mapper.",
                    }
                )

    def _get_tool_output_schema(self, config: dict[str, Any]) -> DataSchema:
        """Tool Node의 동적 출력 스키마 추론"""
        tool_name = config.get("tool_name")
        if not tool_name:
            return DataSchema(type=DataType.ANY)

        # UTCP 도구의 output schema 조회
        # TODO: UTCP 정의에서 output schema 읽기
        # 현재는 기본값 반환
        return DataSchema(
            type=DataType.OBJECT,
            fields={"stdout": SchemaField(type=DataType.STRING), "output": SchemaField(type=DataType.ANY)},
        )

    def _get_tool_input_schema(self, config: dict[str, Any]) -> DataSchema:
        """Tool Node의 동적 입력 스키마 추론"""
        # Tool Node는 expression으로 입력을 받으므로 유연하게 처리
        return DataSchema(type=DataType.ANY)

    @classmethod
    def clear_cache(cls):
        """매니페스트 캐시 초기화"""
        cls._manifest_cache.clear()


# 편의 함수
def validate_edge_schema(
    source_node_type: str,
    target_node_type: str,
    source_config: dict[str, Any] | None = None,
    target_config: dict[str, Any] | None = None,
) -> CompatibilityResult:
    """엣지 스키마 호환성 검증 (편의 함수)"""
    validator = SchemaValidator()
    return validator.validate_edge_compatibility(source_node_type, target_node_type, source_config, target_config)


def get_node_data_schema(node_type: str) -> dict[str, Any]:
    """노드의 data_schema 반환 (API용)"""
    validator = SchemaValidator()
    input_schema, output_schema = validator.get_node_schema(node_type)
    return {"input": input_schema.to_dict(), "output": output_schema.to_dict()}
