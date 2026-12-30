"""
User Executor Config Models

User-specific execution configuration models matching backend schemas.
"""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from kait_os_main.contracts.execution_limits import (
    TOOL_RECURSION_CONFIG_MAX_ITERATIONS,
    clamp_configured_tool_iteration_limit,
)


class UserExecutorConfigBase(BaseModel):
    """Base executor configuration schema.

    max_iterations: 도구 재귀 호출 최대 횟수 (0 = unlimited sentinel)
    """

    # Execution limits. Positive values remain authoritative at runtime.
    max_iterations: int | None = Field(0, ge=0, le=TOOL_RECURSION_CONFIG_MAX_ITERATIONS)
    max_recursive_iterations: int | None = Field(0, ge=0, le=10000)  # separate recursion depth; 0 = unlimited
    max_self_invokes: int | None = Field(100, ge=1, le=1000)
    max_message_preview_length: int | None = Field(200, ge=50, le=1000)

    # Message limits
    max_log_summary_length: int | None = Field(50000, ge=100, le=500000)
    max_tool_result_length: int | None = Field(1000000, ge=100, le=10000000)

    # Timeouts (0 = unlimited)
    tool_execution_timeout: int | None = Field(30, ge=0)
    llm_request_timeout: int | None = Field(600, ge=0)

    # Streaming
    streaming_chunk_size: int | None = Field(100, ge=10, le=1000)
    streaming_enabled: bool | None = True

    # Debugging
    debug_messages: bool | None = False
    debug_tool_calls: bool | None = False
    debug_execution_logs: bool | None = False

    # Attachment parsing
    persist_attachments: bool | None = True
    save_parsed_to_history: bool | None = False

    # Custom settings
    custom_settings: dict[str, Any] | None = Field(default_factory=dict)


class UserExecutorConfigCreate(UserExecutorConfigBase):
    """Create executor configuration."""

    pass


class UserExecutorConfigUpdate(BaseModel):
    """Update executor configuration (all fields optional).

    max_iterations: 0 = unlimited sentinel
    """

    max_iterations: int | None = Field(None, ge=0, le=TOOL_RECURSION_CONFIG_MAX_ITERATIONS)
    max_recursive_iterations: int | None = Field(None, ge=0, le=10000)  # separate recursion depth; 0 = unlimited
    max_self_invokes: int | None = Field(None, ge=1, le=1000)
    max_message_preview_length: int | None = Field(None, ge=50, le=1000)

    max_log_summary_length: int | None = Field(None, ge=100, le=500000)
    max_tool_result_length: int | None = Field(None, ge=100, le=10000000)

    tool_execution_timeout: int | None = Field(None, ge=0)
    llm_request_timeout: int | None = Field(None, ge=0)

    streaming_chunk_size: int | None = Field(None, ge=10, le=1000)
    streaming_enabled: bool | None = None

    debug_messages: bool | None = None
    debug_tool_calls: bool | None = None
    debug_execution_logs: bool | None = None

    persist_attachments: bool | None = None
    save_parsed_to_history: bool | None = None

    custom_settings: dict[str, Any] | None = None


class UserExecutorConfig(UserExecutorConfigBase):
    """User executor configuration response."""

    config_id: UUID
    user_id: UUID
    created_at: datetime
    updated_at: datetime | None = None

    @field_validator("max_iterations", mode="before")
    @classmethod
    def clamp_legacy_max_iterations(cls, value: Any) -> Any:
        """Project legacy stored values to the public config bound."""
        return clamp_configured_tool_iteration_limit(value)

    model_config = ConfigDict(from_attributes=True)


class AttachmentSchemaField(BaseModel):
    """Single attachment/link parsing target field for UI schema responses."""

    key: str
    type: str
    default: bool
    label: str
    description: str
    path: str
    field_group: str = Field(default="file_attachment")


class AttachmentSchema(BaseModel):
    """Attachment/link parsing schema payload returned to UI/SDK consumers."""

    version: int
    group: str
    fields: list[AttachmentSchemaField] = Field(default_factory=list)


class DefaultConfigValues(BaseModel):
    """Default configuration values from backend."""

    max_iterations: int
    max_recursive_iterations: int
    max_self_invokes: int
    max_message_preview_length: int
    max_log_summary_length: int
    max_tool_result_length: int
    tool_execution_timeout: int
    llm_request_timeout: int
    streaming_chunk_size: int
    streaming_enabled: bool
    debug_messages: bool
    debug_tool_calls: bool
    debug_execution_logs: bool
    limits: dict[str, dict[str, int | str | None]]
