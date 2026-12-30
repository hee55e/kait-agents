"""
Structured Output Schema Registry

KAIT에서 사용하는 응답 스키마 정의 및 관리
"""

import logging
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, ClassVar, Dict

from kait_os_main.core.common.registry_base import RegistryBase

logger = logging.getLogger(__name__)


# UVIP Segments Schema - 텍스트와 visual_block을 혼합한 응답 스키마
UVIP_SEGMENTS_SCHEMA = {
    "type": "object",
    "properties": {
        "segments": {
            "type": "array",
            "description": "응답 세그먼트 배열. 텍스트, visual_block 등을 순서대로 포함",
            "items": {
                "type": "object",
                "properties": {
                    "type": {"type": "string", "enum": ["text", "visual_block"], "description": "세그먼트 타입"},
                    "content": {"type": "string", "description": "텍스트 콘텐츠 (type=text일 때 필수)"},
                    "component": {
                        "type": "string",
                        "enum": ["image_carousel", "data_table", "code_artifact", "chart"],
                        "description": "visual_block 컴포넌트 타입 (type=visual_block일 때 필수)",
                    },
                    "title": {"type": "string", "description": "visual_block 제목 (선택)"},
                    "data": {
                        "type": "object",
                        "description": "visual_block 데이터 (type=visual_block일 때 필수)",
                        "additionalProperties": True,
                    },
                },
                "required": ["type"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["segments"],
    "additionalProperties": False,
}


# OpenAI Strict Mode용 스키마 (모든 object에 additionalProperties: false 필수)
UVIP_SEGMENTS_SCHEMA_STRICT = {
    "type": "object",
    "properties": {
        "segments": {
            "type": "array",
            "description": "응답 세그먼트 배열",
            "items": {
                "type": "object",
                "properties": {
                    "type": {"type": "string", "enum": ["text", "visual_block"], "description": "세그먼트 타입"},
                    "content": {"type": ["string", "null"], "description": "텍스트 콘텐츠 (type=text일 때 사용)"},
                    "component": {
                        "type": ["string", "null"],
                        "enum": ["image_carousel", "data_table", "code_artifact", "chart", None],
                        "description": "visual_block 컴포넌트 타입",
                    },
                    "title": {"type": ["string", "null"], "description": "visual_block 제목"},
                    "data": {
                        "type": ["object", "null"],
                        "description": "visual_block 데이터",
                        "additionalProperties": True,
                    },
                },
                "required": ["type", "content", "component", "title", "data"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["segments"],
    "additionalProperties": False,
}


class BaseSchema(ABC):
    """모든 구조화된 출력 스키마의 기반 클래스"""
    
    @property
    @abstractmethod
    def name(self) -> str:
        """스키마 이름 (레지스트리 키로 사용)"""
        pass

    @property
    @abstractmethod
    def description(self) -> str:
        """스키마 설명"""
        pass

    @property
    @abstractmethod
    def schema(self) -> Dict[str, Any]:
        """JSON 스키마"""
        pass

    @property
    def schema_strict(self) -> Dict[str, Any]:
        """OpenAI Strict Mode용 스키마 (기본값은 일반 스키마)"""
        return self.schema


class UVIPSegmentsSchema(BaseSchema):
    """UVIP Segments 스키마 구현체"""
    
    _manifest: ClassVar[Dict[str, Any]] = {
        "type_name": "uvip_segments",
        "class_name": "UVIPSegmentsSchema",
        "description": "텍스트와 visual_block을 혼합한 응답 스키마 (ChatGPT 스타일)", 
    }
    
    @property
    def name(self) -> str:
        return "uvip_segments"

    @property
    def description(self) -> str:
        return "텍스트와 visual_block을 혼합한 응답 스키마 (ChatGPT 스타일)"

    @property
    def schema(self) -> Dict[str, Any]:
        return UVIP_SEGMENTS_SCHEMA

    @property
    def schema_strict(self) -> Dict[str, Any]:
        return UVIP_SEGMENTS_SCHEMA_STRICT


class SchemaRegistry(RegistryBase[BaseSchema]):
    """
    구조화된 출력 스키마 레지스트리.
    RegistryBase를 상속받아 표준화된 인터페이스 제공.
    """
    _base_class = BaseSchema
    
    def _get_discovery_paths(self) -> list[Path]:
        # 현재는 별도 manifest 파일이 없으므로 빈 리스트 반환
        # 향후 schemas/ 디렉토리 내 manifest.json을 스캔하도록 확장 가능
        return []

    def _initialize(self) -> None:
        """초기화 시 기본 스키마 등록"""
        super()._initialize()
        
        # 기본 스키마 수동 등록
        # (Manifest 시스템이 도입되기 전까지는 여기서 등록)
        if not self.can_handle("uvip_segments"):
            self.register("uvip_segments", UVIPSegmentsSchema)

    def __init__(self) -> None:
        super().__init__()
        self._complete_init()


# Backward Compatibility Layer
# 기존 함수 기반 API를 유지하면서 내부적으로 RegistryBase를 사용하도록 연결

def get_schema(name: str, strict: bool = False) -> dict[str, Any]:
    """
    스키마 이름으로 JSON Schema 반환

    Args:
        name: 스키마 이름 (예: "uvip_segments")
        strict: OpenAI strict mode용 스키마 반환 여부

    Returns:
        JSON Schema dict

    Raises:
        ValueError: 알 수 없는 스키마 이름
    """
    registry = SchemaRegistry.get_instance()
    schema_instance = registry.get(name)

    if schema_instance is None:
        available = registry.list_types()
        raise ValueError(f"Unknown schema: {name}. Available: {available}")

    if strict:
        return schema_instance.schema_strict
    return schema_instance.schema


def get_schema_info(name: str) -> dict[str, Any] | None:
    """스키마 메타데이터 반환"""
    registry = SchemaRegistry.get_instance()
    schema_instance = registry.get(name)
    
    if schema_instance:
        return {
            "name": schema_instance.name,
            "description": schema_instance.description,
            # manifest가 있다면 추가 메타데이터가 있을 수 있음
        }
    return None


def list_schemas() -> dict[str, str]:
    """사용 가능한 스키마 목록 반환"""
    registry = SchemaRegistry.get_instance()
    # 인스턴스화해서 설명을 가져옴
    result = {}
    for name in registry.list_types():
        instance = registry.get(name)
        if instance:
            result[name] = instance.description
    return result

class RegistryProxy(Dict[str, Any]):
    """
    Compatible proxy for deprecated SCHEMA_REGISTRY dict access.
    Delegates to SchemaRegistry singleton.
    """
    def __getitem__(self, key: str) -> Dict[str, Any]:
        registry = SchemaRegistry.get_instance()
        instance = registry.get(key)
        if instance:
            return {
                "name": instance.name,
                "description": instance.description,
                "schema": instance.schema,
                "schema_strict": instance.schema_strict,
            }
        raise KeyError(key)

    def __contains__(self, key: object) -> bool:
        if not isinstance(key, str):
            return False
        return SchemaRegistry.get_instance().can_handle(key)
    
    def get(self, key: str, default: Any = None) -> Any:
        try:
            return self[key]
        except KeyError:
            return default
            
    def keys(self):
        return SchemaRegistry.get_instance().list_types()
        
    def items(self):
        for key in self.keys():
            yield key, self[key]
            
    def values(self):
        for key in self.keys():
            yield self[key]

# Deprecated in favor of SchemaRegistry class, but kept for compatibility
SCHEMA_REGISTRY = RegistryProxy()
