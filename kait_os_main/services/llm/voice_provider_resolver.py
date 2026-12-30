"""Shared resolver utilities for voice providers (STT/TTS)."""

from __future__ import annotations

import os
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.services.system.user_env_service import UserEnvService

_API_ENV_BY_SLOT: dict[str, str] = {
    "openai": "OPENAI_API_KEY",
    "groq": "GROQ_API_KEY",
    "elevenlabs": "ELEVENLABS_API_KEY",
    "google": "GOOGLE_API_KEY",
    "cohere": "COHERE_API_KEY",
}


def sanitize_provider_kwargs(kwargs: dict[str, Any]) -> dict[str, Any]:
    """Drop null/blank values so fallback settings can be applied safely."""
    sanitized: dict[str, Any] = {}
    for key, value in kwargs.items():
        if value is None:
            continue
        if isinstance(value, str):
            trimmed = value.strip()
            if not trimmed:
                continue
            sanitized[key] = trimmed
            continue
        sanitized[key] = value
    return sanitized


def normalize_provider_name(
    provider_name: str | None,
    *,
    default: str,
    aliases: dict[str, str] | None = None,
) -> str:
    """Normalize provider name and apply alias mapping."""
    normalized = str(provider_name or "").strip().lower()
    if not normalized:
        normalized = str(default or "").strip().lower()
    if aliases:
        normalized = aliases.get(normalized, normalized)
    return normalized


def get_voice_settings(custom_settings: dict[str, Any] | None) -> dict[str, Any]:
    """Extract `custom_settings.voice` safely."""
    if not isinstance(custom_settings, dict):
        return {}
    voice = custom_settings.get("voice")
    if isinstance(voice, dict):
        return voice
    return {}


def maybe_apply_voice_setting(
    kwargs: dict[str, Any],
    *,
    kwarg_key: str,
    voice_settings: dict[str, Any],
    voice_key: str,
) -> None:
    """Apply value from voice settings only when kwarg is not explicitly set."""
    if kwarg_key in kwargs:
        return
    raw = voice_settings.get(voice_key)
    if raw is None:
        return
    if isinstance(raw, str):
        trimmed = raw.strip()
        if not trimmed:
            return
        kwargs[kwarg_key] = trimmed
        return
    kwargs[kwarg_key] = raw


def resolve_manifest_api_key_env(manifest: dict[str, Any] | None, preset_id: str | None) -> str | None:
    """Resolve `api_key_env` from provider manifest preset config."""
    if not isinstance(manifest, dict):
        return None

    presets = manifest.get("presets")
    if not isinstance(presets, list):
        return None

    normalized_preset = str(preset_id or "").strip().lower()

    if normalized_preset:
        for preset in presets:
            if not isinstance(preset, dict):
                continue
            preset_key = str(preset.get("id") or "").strip().lower()
            if preset_key != normalized_preset:
                continue
            config = preset.get("config")
            if not isinstance(config, dict):
                break
            env_key = str(config.get("api_key_env") or "").strip()
            if env_key:
                return env_key
            break

    if len(presets) == 1 and isinstance(presets[0], dict):
        config = presets[0].get("config")
        if isinstance(config, dict):
            env_key = str(config.get("api_key_env") or "").strip()
            if env_key:
                return env_key

    return None


def infer_api_env_key(
    *,
    provider_name: str,
    base_url: str | None = None,
    preset_id: str | None = None,
) -> str | None:
    """Infer API env key from provider/base_url/preset naming conventions."""
    provider = str(provider_name or "").strip().lower()
    preset = str(preset_id or "").strip().lower()
    base = str(base_url or "").strip().lower()

    if provider == "generic":
        if "groq" in base or "groq" in preset:
            return _API_ENV_BY_SLOT["groq"]
        return _API_ENV_BY_SLOT["openai"]

    if provider in {"openai", "openai_realtime"}:
        return _API_ENV_BY_SLOT["openai"]
    if provider == "groq":
        return _API_ENV_BY_SLOT["groq"]
    if provider == "whisper":
        return _API_ENV_BY_SLOT["openai"]
    if provider in {"gemini", "google"}:
        return _API_ENV_BY_SLOT["google"]
    if provider == "elevenlabs":
        return _API_ENV_BY_SLOT["elevenlabs"]
    if provider == "cohere":
        return _API_ENV_BY_SLOT["cohere"]

    if "elevenlabs" in preset:
        return _API_ENV_BY_SLOT["elevenlabs"]
    if "cohere" in preset or "cohere" in base:
        return _API_ENV_BY_SLOT["cohere"]
    if "groq" in preset:
        return _API_ENV_BY_SLOT["groq"]
    if "gemini" in preset or "google" in preset:
        return _API_ENV_BY_SLOT["google"]
    if "openai" in preset:
        return _API_ENV_BY_SLOT["openai"]

    return None


async def resolve_api_key_with_fallback(
    *,
    db: AsyncSession,
    user_id: UUID,
    explicit_api_key: str | None,
    provider_name: str,
    manifest: dict[str, Any] | None = None,
    preset_id: str | None = None,
    base_url: str | None = None,
) -> str | None:
    """
    Resolve API key with precedence:
    1. explicit request api_key
    2. user env by manifest preset api_key_env
    3. user env by inferred provider slot
    4. process env by candidate keys
    """
    explicit = str(explicit_api_key or "").strip()
    if explicit:
        return explicit

    candidates: list[str] = []
    manifest_env = resolve_manifest_api_key_env(manifest, preset_id)
    if manifest_env:
        candidates.append(manifest_env)

    inferred_env = infer_api_env_key(
        provider_name=provider_name,
        base_url=base_url,
        preset_id=preset_id,
    )
    if inferred_env:
        candidates.append(inferred_env)

    seen: set[str] = set()
    ordered_candidates: list[str] = []
    for key in candidates:
        normalized = str(key or "").strip()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        ordered_candidates.append(normalized)

    for env_key in ordered_candidates:
        value = await UserEnvService.get_env(db, user_id, env_key)
        if value:
            stripped = str(value).strip()
            if stripped:
                return stripped

    for env_key in ordered_candidates:
        value = os.getenv(env_key)
        if value:
            stripped = str(value).strip()
            if stripped:
                return stripped

    return None
