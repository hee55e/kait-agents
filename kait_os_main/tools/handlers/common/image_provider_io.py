"""Shared image-provider handler parameter and asset helpers."""

from __future__ import annotations

from typing import Any
from uuid import UUID


def normalize_image_provider_params(params: dict[str, Any] | None) -> dict[str, Any]:
    normalized = dict(params or {})
    options = normalized.pop("options", None)
    if isinstance(options, dict):
        for key, value in options.items():
            normalized.setdefault(str(key), value)
    return normalized


def coerce_user_uuid(value: Any) -> UUID | None:
    if value is None:
        return None
    candidate = getattr(value, "user_id", value)
    try:
        return UUID(str(candidate))
    except Exception:
        return None


def json_auth_headers(api_key: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def asset_url(asset: dict[str, Any]) -> str | None:
    for key in ("url", "canonical_url", "source_url"):
        value = asset.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def public_asset_descriptor(asset: dict[str, Any]) -> dict[str, Any]:
    public: dict[str, Any] = {}
    for key in ("asset_kind", "asset_id", "image_id", "url", "mime_type", "source", "registered_by", "registration_mode"):
        value = asset.get(key)
        if value not in (None, "", []):
            public[key] = value
    return public


def dedupe_strings(values: list[str]) -> list[str]:
    seen: set[str] = set()
    deduped: list[str] = []
    for value in values:
        normalized = str(value or "").strip()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        deduped.append(normalized)
    return deduped


__all__ = [
    "asset_url",
    "coerce_user_uuid",
    "dedupe_strings",
    "json_auth_headers",
    "normalize_image_provider_params",
    "public_asset_descriptor",
]
