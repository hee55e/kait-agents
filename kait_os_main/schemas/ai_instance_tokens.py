"""AI Instance token schemas."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class AIInstanceTokenBase(BaseModel):
    """AI 토큰 공통 필드."""

    name: str
    description: str | None = None


class AIInstanceTokenCreate(AIInstanceTokenBase):
    """AI 토큰 생성 요청."""


class AIInstanceTokenResponse(AIInstanceTokenBase):
    """AI 토큰 응답(원본 토큰 제외)."""

    token_id: UUID
    ai_instance_id: UUID
    token_prefix: str
    created_at: datetime
    last_used_at: datetime | None = None
    usage_count: int
    is_active: bool

    model_config = ConfigDict(from_attributes=True)


class AIInstanceTokenCreateResponse(AIInstanceTokenResponse):
    """AI 토큰 생성 직후 응답(원본 토큰 포함)."""

    token: str


class AIInstanceTokenListResponse(BaseModel):
    """AI 토큰 목록 응답."""

    tokens: list[AIInstanceTokenResponse]
