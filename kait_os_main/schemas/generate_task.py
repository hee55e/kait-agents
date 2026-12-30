from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator, model_validator

from kait_os_main.core.generate_direct.task_contracts import (
    GENERATE_TASK_ACTIVE_STATUSES,
    GENERATE_TASK_EXECUTION_MODES,
    GENERATE_TASK_SCOPE_VALUES,
    GENERATE_TASK_STATUSES,
    GENERATE_TASK_TERMINAL_STATUSES,
    normalize_generate_task_execution_mode,
    normalize_generate_task_idempotency_key,
    normalize_generate_task_scope,
    normalize_generate_task_status,
)


class GenerateTaskStatus(str, Enum):
    accepted = "accepted"
    queued = "queued"
    running = "running"
    submitted = "submitted"
    provider_waiting = "provider_waiting"
    materializing = "materializing"
    completed = "completed"
    failed = "failed"
    timeout = "timeout"
    cancel_requested = "cancel_requested"
    cancelled = "cancelled"
    expired = "expired"


class GenerateTaskSummary(BaseModel):
    task_id: UUID
    status: GenerateTaskStatus
    status_reason: str | None = None
    from_modality: str
    to_modality: str
    transform: str
    selected_engine_id: str | None = None
    scope: Literal["user", "session", "ai", "execution"]
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None = None
    delivered_at: datetime | None = None
    result_seen_at: datetime | None = None

    model_config = ConfigDict(from_attributes=True)

    @field_serializer("task_id", when_used="json")
    def _serialize_uuid(self, value: UUID) -> str:
        return str(value)


class GenerateTaskDetail(GenerateTaskSummary):
    result_payload: dict[str, Any] | None = None
    result_digest: dict[str, Any] | None = None
    provider_receipt: dict[str, Any] | None = None
    error: dict[str, Any] | None = None
    retry_count: int = 0
    retry_of_task_id: UUID | None = None

    @field_serializer("retry_of_task_id", when_used="json")
    def _serialize_optional_uuid(self, value: UUID | None) -> str | None:
        return str(value) if value is not None else None


class GenerateTaskListFilter(BaseModel):
    scope: Literal["user", "session", "ai", "execution"] | None = None
    scope_mode: Literal["stored", "related"] = "stored"
    selector: str | None = None
    status: list[GenerateTaskStatus] | None = None
    unseen_only: bool = False
    limit: int = Field(default=20, ge=1, le=100)
    cursor: str | None = Field(default=None, max_length=1024)
    view: Literal["summary", "full"] = "summary"

    @field_validator("status", mode="before")
    @classmethod
    def _normalize_status_list(cls, value: Any) -> list[Any] | None:
        if value in (None, ""):
            return None
        if isinstance(value, (list, tuple, set)):
            return list(value)
        return [value]

    @field_validator("scope")
    @classmethod
    def _validate_scope(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if value not in GENERATE_TASK_SCOPE_VALUES:
            raise ValueError(f"unsupported GenerateTask scope: {value}")
        return value


class GenerateTaskWaitOptions(BaseModel):
    timeout_seconds: float = Field(default=60, ge=0, le=600)
    poll_interval_seconds: float = Field(default=1, gt=0, le=30)
    mark_seen: bool = False

    @model_validator(mode="after")
    def _validate_poll_less_than_timeout(self) -> "GenerateTaskWaitOptions":
        if self.timeout_seconds > 0 and self.poll_interval_seconds > self.timeout_seconds:
            self.poll_interval_seconds = self.timeout_seconds
        return self


class GenerateRunRuntimeOptions(BaseModel):
    execution_mode: Literal["sync", "async", "sync_or_task"] = "sync_or_task"
    wait_timeout_seconds: float | None = Field(default=None, ge=0, le=600)
    poll_interval_seconds: float = Field(default=1, gt=0, le=30)
    idempotency_key: str | None = None

    @field_validator("execution_mode", mode="before")
    @classmethod
    def _normalize_execution_mode(cls, value: str | None) -> str:
        return normalize_generate_task_execution_mode(value)

    @field_validator("idempotency_key", mode="before")
    @classmethod
    def _normalize_idempotency_key(cls, value: Any) -> str | None:
        return normalize_generate_task_idempotency_key(value)


class GenerateTaskCreate(BaseModel):
    from_modality: str = Field(alias="from")
    to_modality: str = Field(alias="to")
    prompt: str | None = None
    transform: str | None = None
    binding_set: str | None = None
    sources: list[Any] = Field(default_factory=list)
    options: dict[str, Any] = Field(default_factory=dict)
    scope: Literal["user", "session", "ai", "execution"] | None = None
    selector: str | None = None

    model_config = ConfigDict(populate_by_name=True, extra="allow")

    @field_validator("from_modality", "to_modality")
    @classmethod
    def _normalize_modality(cls, value: str) -> str:
        text = str(value or "").strip().upper()
        if not text:
            raise ValueError("modality is required")
        return text

    @field_validator("scope")
    @classmethod
    def _normalize_scope(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return normalize_generate_task_scope(value)

    @model_validator(mode="after")
    def _fill_transform(self) -> "GenerateTaskCreate":
        if self.transform:
            self.transform = str(self.transform).strip().upper()
        else:
            self.transform = f"{self.from_modality}->{self.to_modality}"
        return self


class GenerateTaskListResult(BaseModel):
    tasks: list[GenerateTaskSummary | GenerateTaskDetail]
    count: int
    view: Literal["summary", "full"] = "summary"


class GenerateTaskRuntimeVocabulary(BaseModel):
    statuses: tuple[str, ...] = GENERATE_TASK_STATUSES
    active_statuses: tuple[str, ...] = tuple(sorted(GENERATE_TASK_ACTIVE_STATUSES))
    terminal_statuses: tuple[str, ...] = tuple(sorted(GENERATE_TASK_TERMINAL_STATUSES))
    execution_modes: tuple[str, ...] = GENERATE_TASK_EXECUTION_MODES
    scopes: tuple[str, ...] = GENERATE_TASK_SCOPE_VALUES
