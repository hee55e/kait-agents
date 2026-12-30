"""Pydantic models for provider OAuth endpoints."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from kait_os_main.schemas.provider_oauth_profile import (
    ProviderOAuthProfileUpdate,
    normalize_oauth_profile_id,
)
from pydantic import BaseModel, field_validator


class OAuthStartResponse(BaseModel):
    provider: str
    flow: str
    authorization_url: str | None = None
    verification_uri: str | None = None
    verification_uri_complete: str | None = None
    user_code: str | None = None
    interval: int | None = None
    expires_at: int | None = None
    state: str
    profile_id: str | None = None


class OAuthStatusResponse(BaseModel):
    provider: str
    connected: bool
    expires_at: int | None = None
    expired: bool = False
    status: str = "unknown"
    reauth_required: bool = False
    error_code: str | None = None


class OAuthProfileInfo(BaseModel):
    oauth_profile_id: UUID | None = None
    display_name: str | None = None
    enabled: bool = True
    priority: int = 100
    note: str | None = None
    provider_email: str | None = None
    last_connected_at: datetime | None = None
    id: str
    label: str
    account_id: str | None = None
    project_id: str | None = None
    expires_at: int | None = None
    expired: bool = False
    status: str = "unknown"
    reauth_required: bool = False
    error_code: str | None = None


class OAuthProfilesResponse(BaseModel):
    provider: str
    profiles: list[OAuthProfileInfo]


class DevicePollRequest(BaseModel):
    state: str


class OAuthCancelRequest(BaseModel):
    state: str


class DevicePollResponse(BaseModel):
    status: str
    message: str | None = None
    expires_at: int | None = None
    retry_after_seconds: int | None = None


class OAuthCompleteRequest(BaseModel):
    state: str
    redirect_url: str | None = None
    code: str | None = None


class OAuthStartRequest(BaseModel):
    profile_id: str | None = None
    auth_mode: str | None = None
    intent: Literal["connect", "add", "reauth"] | None = None

    @field_validator("profile_id")
    @classmethod
    def _normalize_profile_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return normalize_oauth_profile_id(value)


__all__ = [
    "OAuthStartResponse",
    "OAuthStatusResponse",
    "OAuthProfileInfo",
    "OAuthProfilesResponse",
    "ProviderOAuthProfileUpdate",
    "DevicePollRequest",
    "DevicePollResponse",
    "OAuthCancelRequest",
    "OAuthCompleteRequest",
    "OAuthStartRequest",
]
