# 파일명: schemas/user_tools.py
# 사용자 도구 API 스키마

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator

from kait_os_main.config.provider_contract import validate_provider_type
from kait_os_main.config.tool_output_type import (
    DEFAULT_TOOL_OUTPUT_TYPE,
    validate_tool_output_type,
)


class ToolSlotConfig(BaseModel):
    """도구 슬롯 렌더링 설정 (tool_call/skeleton/tool_output)"""

    mode: Literal["default", "template", "off"] = Field(default="default")
    template_id: str | None = Field(default=None, description="템플릿 이름 (mode=template)")
    style_preset_id: str | None = Field(default=None, description="스타일 프리셋 ID (확장용)")


class ToolSlotConfigMap(BaseModel):
    """도구별 슬롯 설정 묶음"""

    tool_call: ToolSlotConfig | None = None
    skeleton: ToolSlotConfig | None = None
    tool_output: ToolSlotConfig | None = None


class UserToolBase(BaseModel):
    """도구 기본 스키마"""

    name: str = Field(..., description="도구 이름 (영문, 언더스코어만)")
    display_name: str | None = Field(None, description="UI 표시용 이름")
    description: str | None = Field(None, description="도구 설명")
    category: str | None = Field("custom", description="도구 카테고리")
    icon_url: str | None = Field(None, description="도구 아이콘 URL")
    definition: dict[str, Any] = Field(..., description="UTCP 도구 정의")
    tags: list[str] | None = Field(default_factory=list, description="태그 리스트")
    output_type: str | None = Field(
        default=DEFAULT_TOOL_OUTPUT_TYPE,
        description="도구 출력 타입 (UTCP metadata.output_type과 동일 계약)",
    )
    slot_config: ToolSlotConfigMap | None = Field(
        default=None,
        description="도구 렌더링 슬롯 설정 (tool_call/skeleton/tool_output)",
    )

    @field_validator("name")
    @classmethod
    def validate_name(cls, v):
        """도구 이름 검증"""
        import re

        if not re.match(r"^[a-zA-Z][a-zA-Z0-9_\-]*$", v):
            raise ValueError(
                "Tool name must start with letter and contain only letters, numbers, underscores, and hyphens"
            )
        if len(v) > 100:
            raise ValueError("Tool name must be less than 100 characters")
        return v

    @field_validator("output_type")
    @classmethod
    def validate_output_type(cls, v):
        """출력 타입 검증 (SSOT 계약 + 레거시 alias 정규화)."""
        if v is None:
            return DEFAULT_TOOL_OUTPUT_TYPE
        return validate_tool_output_type(v, allow_unknown=False, fallback=DEFAULT_TOOL_OUTPUT_TYPE)

    @field_validator("definition")
    @classmethod
    def validate_definition(cls, v):
        """UTCP 정의 검증"""
        # 필수 필드 확인
        if "description" not in v:
            raise ValueError("Tool definition must have 'description'")
        if "tool_provider" not in v:
            raise ValueError("Tool definition must have 'tool_provider'")

        # provider 타입 확인
        provider = v["tool_provider"]
        if "provider_type" not in provider:
            raise ValueError("tool_provider must have 'provider_type'")

        provider_type = validate_provider_type(provider.get("provider_type"), include_dynamic=False)
        provider["provider_type"] = provider_type

        # HTTP provider 검증
        if provider_type == "http":
            if "url_template" not in provider:
                raise ValueError("HTTP provider must have 'url_template'")
            if "http_method" not in provider:
                provider["http_method"] = "POST"  # 기본값

        return v


class UserToolCreate(UserToolBase):
    """도구 생성 스키마"""

    pass


class UserToolUpdate(BaseModel):
    """도구 수정 스키마"""

    display_name: str | None = None
    description: str | None = None
    category: str | None = None
    icon_url: str | None = None
    definition: dict[str, Any] | None = None
    tags: list[str] | None = None
    is_active: bool | None = None
    output_type: str | None = None
    slot_config: ToolSlotConfigMap | None = None


class UserTool(UserToolBase):
    """도구 응답 스키마"""

    tool_id: UUID
    user_id: UUID
    is_active: bool = Field(default=True)
    usage_count: int = Field(default=0)
    created_at: datetime
    updated_at: datetime
    icon_url: str | None = None

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    @field_serializer("tool_id", "user_id", when_used="json")
    def _serialize_uuid(self, value: UUID) -> str:
        return str(value)


class UserToolList(BaseModel):
    """도구 목록 응답"""

    tools: list[UserTool]
    total: int


class UserToolValidation(BaseModel):
    """도구 검증 요청/응답"""

    definition: dict[str, Any]
    is_valid: bool | None = None
    errors: list[str] | None = None
    warnings: list[str] | None = None


class UserToolTest(BaseModel):
    """도구 테스트 요청"""

    tool_id: UUID | None = None
    definition: dict[str, Any] | None = None
    test_inputs: dict[str, Any]
    client_secrets: dict[str, str] | None = Field(None, description="테스트용 API 키/토큰")


class UserToolTestResult(BaseModel):
    """도구 테스트 결과"""

    success: bool
    result: Any | None = None
    error: str | None = None
    execution_time_ms: float | None = None
