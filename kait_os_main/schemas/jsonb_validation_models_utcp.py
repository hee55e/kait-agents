"""JSONB validation models: UTCP tool + context filter schemas."""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from kait_os_main.config.provider_contract import validate_provider_type
from kait_os_main.config.tool_output_type import (
    DEFAULT_TOOL_OUTPUT_TYPE,
    validate_tool_output_type,
)


class UTCPInputSchema(BaseModel):
    """UTCP 도구 입력 스키마"""

    model_config = ConfigDict(extra="allow")


class UTCPProviderConfig(BaseModel):
    """UTCP 도구 제공자 설정"""

    provider_type: str

    url_template: str | None = None
    method: Literal["GET", "POST", "PUT", "DELETE", "PATCH"] | None = "POST"
    headers: dict[str, str] | None = None
    body_template: dict[str, Any] | None = None

    handler: str | None = None
    implementation: dict[str, Any] | None = None
    module: str | None = None
    function: str | None = None

    model: str | None = None
    provider: str | None = None

    server_name: str | None = None
    config: dict[str, Any] | None = None

    timeout_seconds: float | None = Field(None, gt=0)
    retry_count: int | None = Field(None, ge=0, le=10)

    model_config = ConfigDict(extra="allow")

    @field_validator("provider_type")
    @classmethod
    def validate_provider_type_field(cls, value):
        return validate_provider_type(value, include_dynamic=True, include_internal=True)


class UTCPToolDefinitionSchema(BaseModel):
    """UserTool.definition 스키마 (UTCP)"""

    schema_version: str = "1.0"
    name: str
    description: str
    inputs: UTCPInputSchema = Field(default_factory=UTCPInputSchema)
    outputs: dict[str, Any] | None = None
    tool_provider: UTCPProviderConfig
    tags: list[str] | None = None
    output_type: str | None = DEFAULT_TOOL_OUTPUT_TYPE
    examples: list[dict[str, Any]] | None = None
    metadata: dict[str, Any] | None = Field(
        default=None,
        description="도구 메타데이터 (connector_id, source, auto_generated 등)",
    )

    model_config = ConfigDict(extra="allow")

    @field_validator("name")
    @classmethod
    def validate_name(cls, value):
        if not value or not isinstance(value, str):
            raise ValueError("name must be a non-empty string")
        if not re.match(r"^[a-zA-Z][a-zA-Z0-9_\-]*$", value):
            raise ValueError(
                "name must start with letter and contain only letters, numbers, underscores, and hyphens"
            )
        return value

    @field_validator("output_type", mode="before")
    @classmethod
    def validate_output_type(cls, value):
        return validate_tool_output_type(value, allow_unknown=False, fallback=DEFAULT_TOOL_OUTPUT_TYPE)


class ContextFilterConfigSchema(BaseModel):
    """ContextFilter.config 스키마"""

    schema_version: str = "1.0"
    filter_settings: dict[str, Any] = Field(default_factory=dict)
    implementation: dict[str, Any] | None = None
    timeout_seconds: float | None = Field(None, gt=0, le=30)
    allowed_modules: list[str] | None = None
    max_memory_mb: int | None = Field(None, gt=0, le=512)

    model_config = ConfigDict(extra="allow")


__all__ = [
    "UTCPInputSchema",
    "UTCPProviderConfig",
    "UTCPToolDefinitionSchema",
    "ContextFilterConfigSchema",
]
