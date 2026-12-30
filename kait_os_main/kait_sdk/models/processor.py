"""
KAIT SDK Processor Models - ProcessorUnit, PerceptionConfig
"""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator

from kait_os_main.contracts.intelligence_taxonomy import (
    UNCATEGORIZED_CATEGORY,
    normalize_category_path,
)


class PerceptionConfig(BaseModel):
    """인식 설정"""

    include_full_documents: bool = True
    perception_pipeline_enabled: bool = True
    history_limit: int | None = None


class ProcessorUnitBase(BaseModel):
    name: str = Field(..., min_length=1)
    description: str | None = None
    processor_type: str = Field(..., min_length=1)
    config: dict[str, Any] = {}
    perception_config: PerceptionConfig | dict[str, Any] | None = Field(default_factory=PerceptionConfig)
    perception_pipeline: list[UUID] = []
    allowed_tools: list[str] = []
    exclude_from_final_context: bool = Field(
        default=False,
        description=("True일 경우, 이 프로세서의 출력은 UI에만 표시되고 최종 응답 컨텍스트에서 제외됨"),
    )
    category: str = Field(default=UNCATEGORIZED_CATEGORY, description="Intelligence Taxonomy 카테고리")


class ProcessorUnitCreate(ProcessorUnitBase):
    """ProcessorUnit 생성 요청"""

    @field_validator("category", mode="before")
    @classmethod
    def normalize_category_field(cls, value: Any) -> str:
        return normalize_category_path(value)


class ProcessorUnitUpdate(BaseModel):
    """ProcessorUnit 업데이트 요청"""

    name: str | None = None
    description: str | None = None
    processor_type: str | None = None
    config: dict[str, Any] | None = None
    perception_config: PerceptionConfig | dict[str, Any] | None = None
    perception_pipeline: list[UUID] | None = Field(default=None)
    allowed_tools: list[str] | None = None
    exclude_from_final_context: bool | None = None
    category: str | None = None

    @field_validator("category", mode="before")
    @classmethod
    def normalize_category_field(cls, value: Any) -> Any:
        if value is None:
            return None
        return normalize_category_path(value)


class ProcessorUnit(ProcessorUnitBase):
    """ProcessorUnit 응답"""

    processor_id: UUID
    user_id: UUID
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(
        from_attributes=True,
        populate_by_name=True,
    )

    @field_serializer("processor_id", "user_id", when_used="json")
    def serialize_uuid(self, value: UUID) -> str:
        """UUID를 문자열로 직렬화"""
        return str(value)


class ProcessorTypeMetadata(BaseModel):
    """프로세서 타입 메타데이터"""

    type_name: str
    display_name: str | None = None
    description: str | None = None
    icon: str | None = None
    category: str | None = None
