from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ChatSessionBase(BaseModel):
    name: str | None = None
    summary: str | None = None


class ChatSessionUpdate(ChatSessionBase):
    is_pinned: bool | None = None


class ChatSessionCreate(BaseModel):
    ai_instance_id: UUID


class ChatSession(ChatSessionBase):
    session_id: UUID
    user_id: UUID
    ai_instance_id: UUID
    is_pinned: bool = False
    pinned_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ChatSessionListRuntimeSummary(BaseModel):
    """Authoritative per-session runtime summary for session-list indicators."""

    execution_status: str | None = Field(
        default=None,
        description="Session-list execution status derived from authoritative runtime/HITL state.",
    )
    delivery_status: str | None = Field(
        default=None,
        description="Per-session delivery status only when the backend owns one authoritatively.",
    )
    runtime_execution_source: str | None = Field(
        default=None,
        description="Authoritative runtime execution source (chat/trigger/delegation).",
    )
    runtime_active_count: int = Field(default=0, ge=0)
    runtime_active_execution_ids: list[str] = Field(default_factory=list)
    runtime_active_execution_sources: dict[str, str] = Field(default_factory=dict)
    runtime_pending_input_count: int = Field(default=0, ge=0)
    runtime_pending_input_revision: int = Field(default=0, ge=0)
    runtime_pending_hitl_request: dict[str, Any] | None = None
    runtime_actionability: dict[str, Any] | None = None
    runtime_residue: dict[str, Any] | None = None


class ChatSessionListItem(ChatSessionBase, ChatSessionListRuntimeSummary):
    """Session-list row contract for `/conversation/sessions/{ai_instance_id}`."""

    session_id: UUID
    ai_instance_id: UUID
    message_count: int = Field(default=0, ge=0)
    display_message_count: int = Field(
        default=0,
        ge=0,
        description="User-visible message bubbles/turns after history-row merge semantics are applied.",
    )
    last_message_time: datetime | None = None
    updated_at: datetime | None = None
    duration_minutes: float = 0
    preview: str | None = None
    is_pinned: bool = False
    pinned_at: datetime | None = None


class ChatSessionListResponse(BaseModel):
    """Session-list response scoped to one AI instance."""

    ai_instance_id: UUID
    sessions: list[ChatSessionListItem] = Field(default_factory=list)
    total_count: int = Field(default=0, ge=0)
    filters_applied: dict[str, int | None] = Field(default_factory=dict)
    message: str = ""
