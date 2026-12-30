"""
KAIT SDK AI Instance Models - AIInstance configuration and management
"""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator, model_validator

from kait_os_main.contracts.ai_profile_limits import (
    AI_PROFILE_DESCRIPTION_MAX_LENGTH,
    AI_PROFILE_PURPOSE_MAX_LENGTH,
)
from kait_os_main.contracts.intelligence_taxonomy import (
    UNCATEGORIZED_CATEGORY,
    normalize_category_path,
)
from kait_os_main.schemas.profile_image import (
    reconcile_profile_image_output,
    sanitize_profile_image_url_output,
    sanitize_profile_image_urls_output,
    validate_profile_image_url_input,
    validate_profile_image_urls_input,
)


class AIInstanceBase(BaseModel):
    """AI Instance 기본 스키마"""

    name: str = Field(..., min_length=1)
    description: str | None = Field(None, max_length=AI_PROFILE_DESCRIPTION_MAX_LENGTH)
    purpose: str | None = Field(None, max_length=AI_PROFILE_PURPOSE_MAX_LENGTH, description="AI 조직 내 존재 목적 및 협업/라우팅 힌트")
    profile_image_url: str | None = Field(None, description="AI Instance 프로필 이미지 (URL 또는 base64 data URL)")

    profile_image_urls: list[str] = Field(default_factory=list, description="AI Instance ordered profile image gallery (max 5)")
    motion_avatar: dict[str, Any] | None = Field(None, description="AI Instance resident sprite atlas display payload")
    category: str = Field(default=UNCATEGORIZED_CATEGORY, description="Intelligence Taxonomy 카테고리")


class AIInstanceCreate(AIInstanceBase):
    """AI Instance 생성 요청"""

    cognitive_pipeline: dict[str, Any] | None = None

    @field_validator("purpose")
    @classmethod
    def normalize_purpose(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        return text or None

    @field_validator("profile_image_url")
    @classmethod
    def validate_profile_image_url(cls, value: str | None) -> str | None:
        return validate_profile_image_url_input(value)

    @field_validator("profile_image_urls", mode="before")
    @classmethod
    def validate_profile_image_urls(cls, value: Any) -> list[str]:
        return validate_profile_image_urls_input(value)

    @field_validator("category", mode="before")
    @classmethod
    def normalize_category_field(cls, value: Any) -> str:
        return normalize_category_path(value)


class AIInstanceUpdate(BaseModel):
    """AI Instance 부분 업데이트용 스키마 - 모든 필드 Optional"""

    name: str | None = Field(None, min_length=1)
    description: str | None = Field(None, max_length=AI_PROFILE_DESCRIPTION_MAX_LENGTH)
    purpose: str | None = Field(None, max_length=AI_PROFILE_PURPOSE_MAX_LENGTH, description="AI 조직 내 존재 목적 및 협업/라우팅 힌트")
    profile_image_url: str | None = Field(None, description="AI Instance 프로필 이미지 (URL 또는 base64 data URL)")

    profile_image_urls: list[str] | None = Field(None, description="AI Instance ordered profile image gallery (max 5)")
    motion_avatar: dict[str, Any] | None = Field(None, description="AI Instance resident sprite atlas display payload")
    category: str | None = Field(None, description="Intelligence Taxonomy 카테고리")
    cognitive_pipeline: dict[str, Any] | None = None

    @field_validator("purpose")
    @classmethod
    def normalize_purpose(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        return text or None

    @field_validator("profile_image_url")
    @classmethod
    def validate_profile_image_url(cls, value: str | None) -> str | None:
        return validate_profile_image_url_input(value)

    @field_validator("profile_image_urls", mode="before")
    @classmethod
    def validate_profile_image_urls(cls, value: Any) -> list[str]:
        return validate_profile_image_urls_input(value)

    @field_validator("category", mode="before")
    @classmethod
    def normalize_category_field(cls, value: Any) -> Any:
        if value is None:
            return None
        return normalize_category_path(value)


class AIInstance(AIInstanceBase):
    """AI Instance 응답 스키마"""

    ai_instance_id: UUID
    user_id: UUID
    cognitive_pipeline: dict[str, Any] | None = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(
        from_attributes=True,
        populate_by_name=True,
    )


    @model_validator(mode="after")
    def reconcile_profile_image_gallery(self) -> "AIInstance":
        self.profile_image_url, self.profile_image_urls = reconcile_profile_image_output(
            self.profile_image_url,
            self.profile_image_urls,
        )
        return self

    @field_serializer("ai_instance_id", "user_id", when_used="json")
    def serialize_uuid(self, value: UUID) -> str:
        """UUID를 문자열로 직렬화"""
        return str(value)


    @field_serializer("profile_image_url", when_used="json")
    def serialize_profile_image_url(self, value: str | None) -> str | None:
        return sanitize_profile_image_url_output(value)

    @field_serializer("profile_image_urls", when_used="json")
    def serialize_profile_image_urls(self, value: list[str] | None) -> list[str]:
        return sanitize_profile_image_urls_output(value)