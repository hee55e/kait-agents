"""Helper utilities for provider OAuth flows."""

from __future__ import annotations

import base64
import hashlib
import os
import secrets
import time
from typing import Any
from uuid import UUID

from kait_os_main.schemas.provider_oauth_profile import normalize_oauth_profile_id
from kait_os_main.services.oauth.provider_oauth_service import ProviderOAuthService
from sqlalchemy.ext.asyncio import AsyncSession

from .state import _oauth_last_errors, _oauth_last_errors_lock


def _generate_pkce_pair() -> tuple[str, str]:
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip("=")
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


def _sanitize_profile_id(profile_id: str | None) -> str | None:
    if not profile_id:
        return None
    return normalize_oauth_profile_id(profile_id)


def _generate_profile_id() -> str:
    return f"p_{secrets.token_hex(4)}"


def _as_env_keys(env_key_or_keys: str | list[str] | None) -> list[str]:
    if isinstance(env_key_or_keys, str):
        return [env_key_or_keys] if env_key_or_keys else []
    if isinstance(env_key_or_keys, list):
        return [key for key in env_key_or_keys if isinstance(key, str) and key]
    return []


async def _resolve_user_or_system_env_value(
    db: AsyncSession,
    user_id: UUID,
    env_key_or_keys: str | list[str] | None,
) -> str | None:
    for key in _as_env_keys(env_key_or_keys):
        user_value = await ProviderOAuthService.get_env_async(db, user_id, key)
        if user_value:
            return user_value

    for key in _as_env_keys(env_key_or_keys):
        system_value = os.getenv(key)
        if system_value:
            return system_value

    return None


async def _resolve_redirect_uri(
    db: AsyncSession,
    user_id: UUID,
    config: dict[str, Any],
    default_callback_uri: str,
) -> str:
    redirect_uri = await _resolve_user_or_system_env_value(db, user_id, config.get("redirect_uri_env"))
    if redirect_uri:
        return redirect_uri

    manifest_redirect_uri = config.get("redirect_uri")
    if isinstance(manifest_redirect_uri, str) and manifest_redirect_uri.strip():
        return manifest_redirect_uri.strip()

    return default_callback_uri


async def _record_oauth_error(
    *,
    user_id: str | None,
    provider: str,
    stage: str,
    message: str,
    detail: dict[str, Any] | None = None,
) -> None:
    if not user_id:
        return

    async with _oauth_last_errors_lock:
        _oauth_last_errors[(user_id, provider)] = {
            "timestamp_ms": int(time.time() * 1000),
            "stage": stage,
            "message": message,
            "detail": detail or {},
        }


__all__ = [
    "_generate_pkce_pair",
    "_sanitize_profile_id",
    "_generate_profile_id",
    "_as_env_keys",
    "_resolve_user_or_system_env_value",
    "_resolve_redirect_uri",
    "_record_oauth_error",
]
