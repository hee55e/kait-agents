from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class TokenLedgerEntryResponse(BaseModel):
    ledger_id: UUID | None = None
    session_id: UUID | None = None
    user_id: UUID | None = None
    ai_instance_id: UUID | None = None
    message_id: UUID | None = None

    sender_type: str = Field(default="ai")
    message_order: int | None = None
    turn_index: int | None = None
    iteration: int | None = None

    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    cached_tokens: int = 0
    reasoning_tokens: int = 0

    cumulative_input_tokens: int = 0
    cumulative_output_tokens: int = 0
    cumulative_total_tokens: int = 0

    token_usage: dict[str, Any] | None = None
    token_grid: dict[str, Any] | None = None
    billing: dict[str, Any] | None = None
    created_at: datetime | None = None
    source: str | None = None

    model_config = ConfigDict(extra="allow")


class TokenLedgerHistoryResponse(BaseModel):
    session_id: UUID
    summary: dict[str, Any]
    entries: list[TokenLedgerEntryResponse]
