from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator

# Account-affinity persistence is the narrowest durable profile-id owner.
OAUTH_PROFILE_ID_MAX_LENGTH = 120
OAUTH_SELECTION_MODEL_MAX_LENGTH = 255
OAUTH_SELECTION_POLICY_KEY_MAX_LENGTH = 255
OAUTH_AFFINITY_SCOPE_ID_MAX_LENGTH = 512
_PROFILE_ID_RE = re.compile(r"[^A-Za-z0-9_-]+")


def normalize_oauth_profile_id(value: str | None) -> str:
    raw = str(value or "default").strip()
    if not raw or raw == "default":
        return "default"
    normalized = _PROFILE_ID_RE.sub("_", raw).strip("_")
    if not normalized:
        raise ValueError("profile_id is required")
    if len(normalized) > OAUTH_PROFILE_ID_MAX_LENGTH:
        raise ValueError(
            f"profile_id must be at most {OAUTH_PROFILE_ID_MAX_LENGTH} characters after normalization"
        )
    return normalized


def normalize_oauth_provider(value: str) -> str:
    normalized = str(value or "").strip().lower()
    if not normalized:
        raise ValueError("provider is required")
    return normalized


def normalize_oauth_auth_mode(value: str | None) -> str:
    normalized = str(value or "oauth").strip().lower()
    if not normalized:
        raise ValueError("auth_mode is required")
    if normalized == "device_code":
        return "oauth"
    return normalized


def validate_sticky_oauth_profile_ring(
    profile_ids: list[str] | tuple[str, ...],
    anchor_profile_id: str | None,
) -> str:
    """Validate and normalize the durable Sticky failover ring identity."""
    if anchor_profile_id is None or not str(anchor_profile_id).strip():
        raise ValueError("Sticky failover requires an explicit anchor_profile_id")
    normalized_anchor = normalize_oauth_profile_id(str(anchor_profile_id))
    normalized_profile_ids = [normalize_oauth_profile_id(profile_id) for profile_id in profile_ids]
    if not normalized_profile_ids:
        raise ValueError("Sticky failover requires at least one policy profile")
    if len(set(normalized_profile_ids)) != len(normalized_profile_ids):
        raise ValueError("Sticky failover policy profiles must be unique")
    if normalized_anchor not in normalized_profile_ids:
        raise ValueError("Sticky failover anchor_profile_id must be present in policy profiles")
    return normalized_anchor


class ProviderOAuthProfileUpdate(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=255)
    enabled: bool | None = None
    priority: int | None = Field(default=None, ge=-100000, le=100000)
    note: str | None = Field(default=None, max_length=4000)

    @field_validator("display_name")
    @classmethod
    def _normalize_display_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            raise ValueError("display_name cannot be empty")
        return normalized


class ProviderOAuthProfileRead(BaseModel):
    oauth_profile_id: UUID
    user_id: UUID
    provider: str
    auth_mode: str
    profile_id: str
    display_name: str
    provider_account_id: str | None = None
    provider_email: str | None = None
    enabled: bool = True
    priority: int = 100
    note: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict, validation_alias="profile_metadata")
    last_connected_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    @field_serializer("oauth_profile_id", "user_id", when_used="json")
    def _serialize_uuid(self, value: UUID) -> str:
        return str(value)
