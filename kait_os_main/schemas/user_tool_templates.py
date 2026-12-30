# 파일명: schemas/user_tool_templates.py
# 사용자 도구 세트 템플릿 API 스키마

from __future__ import annotations

import re
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator

_TEMPLATE_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _./\-]{0,119}$")
_TOOL_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_./:\-]{0,199}$")


def _normalize_category(value: str | None) -> str:
    raw = (value or "general").strip().replace("\\", "/")
    normalized = raw.strip("/")
    return normalized or "general"


def _normalize_tool_names(values: list[str]) -> list[str]:
    deduped: list[str] = []
    seen: set[str] = set()

    for item in values:
        name = str(item or "").strip()
        if not name:
            continue
        if name in seen:
            continue
        seen.add(name)
        deduped.append(name)

    return deduped


class UserToolTemplateBase(BaseModel):
    name: str = Field(..., description="템플릿 이름")
    category: str = Field(default="general", description="템플릿 카테고리")
    description: str | None = Field(default=None, description="템플릿 설명")
    tool_names: list[str] = Field(default_factory=list, description="도구 이름 목록 (순서 보존)")

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        normalized = value.strip()
        if not _TEMPLATE_NAME_PATTERN.match(normalized):
            raise ValueError("Template name must start with alphanumeric and use safe characters")
        return normalized

    @field_validator("category")
    @classmethod
    def validate_category(cls, value: str) -> str:
        normalized = _normalize_category(value)
        if len(normalized) > 120:
            raise ValueError("Category must be at most 120 characters")
        return normalized

    @field_validator("tool_names")
    @classmethod
    def validate_tool_names(cls, values: list[str]) -> list[str]:
        normalized = _normalize_tool_names(values)
        if not normalized:
            raise ValueError("tool_names must contain at least one tool")
        if len(normalized) > 300:
            raise ValueError("tool_names must contain at most 300 tools")

        invalid = [name for name in normalized if not _TOOL_NAME_PATTERN.match(name)]
        if invalid:
            raise ValueError(f"Invalid tool name: {invalid[0]}")

        return normalized


class UserToolTemplateCreate(UserToolTemplateBase):
    pass


class UserToolTemplateUpdate(BaseModel):
    name: str | None = None
    category: str | None = None
    description: str | None = None
    tool_names: list[str] | None = None
    is_active: bool | None = None

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not _TEMPLATE_NAME_PATTERN.match(normalized):
            raise ValueError("Template name must start with alphanumeric and use safe characters")
        return normalized

    @field_validator("category")
    @classmethod
    def validate_category(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = _normalize_category(value)
        if len(normalized) > 120:
            raise ValueError("Category must be at most 120 characters")
        return normalized

    @field_validator("tool_names")
    @classmethod
    def validate_tool_names(cls, values: list[str] | None) -> list[str] | None:
        if values is None:
            return None
        normalized = _normalize_tool_names(values)
        if not normalized:
            raise ValueError("tool_names must contain at least one tool")
        if len(normalized) > 300:
            raise ValueError("tool_names must contain at most 300 tools")

        invalid = [name for name in normalized if not _TOOL_NAME_PATTERN.match(name)]
        if invalid:
            raise ValueError(f"Invalid tool name: {invalid[0]}")

        return normalized


class UserToolTemplate(UserToolTemplateBase):
    template_id: UUID
    user_id: UUID
    is_active: bool = True
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    @field_serializer("template_id", "user_id", when_used="json")
    def _serialize_uuid(self, value: UUID) -> str:
        return str(value)


class UserToolTemplateList(BaseModel):
    templates: list[UserToolTemplate]
    total: int


class UserToolTemplateResolveResult(BaseModel):
    template_id: UUID
    resolved_tool_names: list[str]
    missing_tool_names: list[str]
    available_count: int
    missing_count: int
