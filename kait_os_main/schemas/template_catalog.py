from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator

TemplateScope = Literal["system", "custom"]
TemplateStatus = Literal["active", "archived", "deprecated"]
TemplateFamily = Literal[
    "ai_blueprint",
    "ai_profile",
    "context_filter_combo",
    "tool_combo",
    "llm_config",
    "corpus_bundle",
    "trigger",
]

ResolveTargetType = Literal[
    "processor_unit",
    "llm_node",
    "ai_instance",
    "trigger_definition",
    "corpus_selection",
]


class TemplateCatalogSource(BaseModel):
    kind: str
    ref: str


class TemplateCatalogMaterialization(BaseModel):
    applies_to: list[str] = Field(default_factory=list)
    mode: Literal["replace", "merge", "instantiate"]


class TemplateCatalogEntry(BaseModel):
    template_id: str
    scope: TemplateScope
    family: TemplateFamily
    name: str
    slug: str
    description: str | None = None
    category: str = "general"
    tags: list[str] = Field(default_factory=list)
    status: TemplateStatus = "active"
    payload_schema_version: int = 1
    payload: dict[str, Any] = Field(default_factory=dict)
    source: TemplateCatalogSource
    materialization: TemplateCatalogMaterialization
    created_at: datetime | None = None
    updated_at: datetime | None = None

    model_config = ConfigDict(extra="forbid")


class TemplateCatalogListResponse(BaseModel):
    templates: list[TemplateCatalogEntry]
    total: int


class TemplateResolveRequest(BaseModel):
    template_id: str
    target_type: ResolveTargetType


class TemplateResolveResponse(BaseModel):
    template_id: str
    family: TemplateFamily
    target_type: ResolveTargetType
    resolved: bool = True
    patch_preview: dict[str, Any] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)


def _normalize_template_category(value: str | None) -> str:
    raw = (value or "general").strip().replace("\\", "/")
    normalized = raw.strip("/")
    return normalized or "general"


def _normalize_template_tags(values: list[str] | None) -> list[str]:
    deduped: list[str] = []
    seen: set[str] = set()
    for item in values or []:
        tag = str(item or "").strip()
        if not tag or tag in seen:
            continue
        seen.add(tag)
        deduped.append(tag)
    return deduped


class CustomTemplateBase(BaseModel):
    family: TemplateFamily
    slug: str = Field(..., min_length=1, max_length=160)
    name: str = Field(..., min_length=1, max_length=255)
    description: str | None = None
    category: str = Field(default="general")
    tags: list[str] = Field(default_factory=list)
    status: TemplateStatus = "active"
    payload_schema_version: int = 1
    payload: dict[str, Any] = Field(default_factory=dict)
    source_kind: str | None = None
    source_ref: str | None = None

    @field_validator("category")
    @classmethod
    def validate_category(cls, value: str) -> str:
        normalized = _normalize_template_category(value)
        if len(normalized) > 160:
            raise ValueError("Category must be at most 160 characters")
        return normalized

    @field_validator("tags")
    @classmethod
    def validate_tags(cls, values: list[str]) -> list[str]:
        normalized = _normalize_template_tags(values)
        if len(normalized) > 100:
            raise ValueError("tags must contain at most 100 values")
        return normalized


class CustomTemplateCreate(CustomTemplateBase):
    pass


class CustomTemplateUpdate(BaseModel):
    slug: str | None = Field(default=None, min_length=1, max_length=160)
    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = None
    category: str | None = None
    tags: list[str] | None = None
    status: TemplateStatus | None = None
    payload_schema_version: int | None = None
    payload: dict[str, Any] | None = None

    @field_validator("category")
    @classmethod
    def validate_category(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = _normalize_template_category(value)
        if len(normalized) > 160:
            raise ValueError("Category must be at most 160 characters")
        return normalized

    @field_validator("tags")
    @classmethod
    def validate_tags(cls, values: list[str] | None) -> list[str] | None:
        if values is None:
            return None
        normalized = _normalize_template_tags(values)
        if len(normalized) > 100:
            raise ValueError("tags must contain at most 100 values")
        return normalized


class CustomTemplateRecord(CustomTemplateBase):
    template_id: UUID
    user_id: UUID
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    @field_serializer("template_id", "user_id", when_used="json")
    def _serialize_uuid(self, value: UUID) -> str:
        return str(value)


class TemplateForkRequest(BaseModel):
    slug: str = Field(..., min_length=1, max_length=160)
    name: str = Field(..., min_length=1, max_length=255)
    description: str | None = None
    category: str | None = None
    tags: list[str] | None = None


class TemplateCaptureAIStateRequest(BaseModel):
    slug: str | None = Field(default=None, min_length=1, max_length=160)
    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = None
    category: str | None = None
    tags: list[str] | None = None
    include_system_tools: bool = False
    include_profile_image: bool = True

    @field_validator("category")
    @classmethod
    def validate_category(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = _normalize_template_category(value)
        if len(normalized) > 160:
            raise ValueError("Category must be at most 160 characters")
        return normalized

    @field_validator("tags")
    @classmethod
    def validate_tags(cls, values: list[str] | None) -> list[str] | None:
        if values is None:
            return None
        normalized = _normalize_template_tags(values)
        if len(normalized) > 100:
            raise ValueError("tags must contain at most 100 values")
        return normalized


MaterializeTargetType = Literal["processor_unit", "ai_instance"]


class TemplateMaterializeRequest(BaseModel):
    template_id: str
    target_type: MaterializeTargetType
    target_id: UUID | None = None
    trigger_id: str | None = None
    new_name: str | None = Field(default=None, max_length=255)
    skip_existing: bool = True

    @field_serializer("target_id", when_used="json")
    def _serialize_target_uuid(self, value: UUID | None) -> str | None:
        return str(value) if value is not None else None


class TemplateMaterializeResponse(BaseModel):
    template_id: str
    family: TemplateFamily
    target_type: MaterializeTargetType
    target_id: str
    applied_fields: list[str] = Field(default_factory=list)
    patch_preview: dict[str, Any] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    persisted: bool = True


class TemplatePromoteSystemRequest(BaseModel):
    slug: str | None = Field(default=None, min_length=1, max_length=160)
    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = None
    category: str | None = None
    tags: list[str] | None = None
    overwrite: bool = False

    @field_validator("category")
    @classmethod
    def validate_category(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = _normalize_template_category(value)
        if len(normalized) > 160:
            raise ValueError("Category must be at most 160 characters")
        return normalized

    @field_validator("tags")
    @classmethod
    def validate_tags(cls, values: list[str] | None) -> list[str] | None:
        if values is None:
            return None
        normalized = _normalize_template_tags(values)
        if len(normalized) > 100:
            raise ValueError("tags must contain at most 100 values")
        return normalized


class TemplatePromoteSystemResponse(BaseModel):
    template_id: str
    family: TemplateFamily
    slug: str
    path: str
    promoted: bool = True
    entry: TemplateCatalogEntry
