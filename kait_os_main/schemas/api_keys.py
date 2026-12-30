"""Pydantic models for API key management endpoints."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class APIKeyBase(BaseModel):
    """Shared fields for API key payloads."""

    name: str
    description: str | None = None
    scopes: list[str] | None = None


class APIKeyCreate(APIKeyBase):
    """API key creation request payload."""

    name: str


class APIKeyUpdate(BaseModel):
    """API key update payload."""

    name: str | None = None
    description: str | None = None
    scopes: list[str] | None = None
    is_active: bool | None = None


class APIKeyResponse(APIKeyBase):
    """API key response payload (without raw secret)."""

    key_id: UUID
    key_prefix: str
    created_at: datetime
    last_used_at: datetime | None = None
    usage_count: int
    is_active: bool

    model_config = ConfigDict(from_attributes=True)


class APIKeyCreateResponse(APIKeyResponse):
    """API key response returned immediately after creation, including the raw secret."""

    key: str


class APIKeyListResponse(BaseModel):
    """Wrapper for listing API keys."""

    keys: list[APIKeyResponse]
