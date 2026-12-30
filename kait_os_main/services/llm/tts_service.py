"""TTS provider factory wiring for backend services."""

from __future__ import annotations

import logging
import os
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.tts_direct import BaseTTSProvider, get_tts_provider as _core_get_provider
from kait_os_main.core.tts_direct.registry import TTSProviderRegistry
from kait_os_main.services.llm.voice_provider_resolver import (
    get_voice_settings,
    maybe_apply_voice_setting,
    normalize_provider_name,
    resolve_api_key_with_fallback,
    sanitize_provider_kwargs,
)

logger = logging.getLogger(__name__)


def _resolve_manifest_preset_config(manifest: dict[str, Any] | None, preset_id: str | None) -> dict[str, Any]:
    """Return provider preset config for defaults without becoming a second settings owner."""
    if not isinstance(manifest, dict):
        return {}
    presets = manifest.get("presets")
    if not isinstance(presets, list):
        return {}

    normalized_preset = str(preset_id or "").strip().lower()
    if normalized_preset:
        for retired in manifest.get("retired_presets", []):
            if isinstance(retired, dict) and str(retired.get("id") or "").strip().lower() == normalized_preset:
                raise ValueError(
                    f"TTS preset {normalized_preset} retired on {retired.get('retirement_date')}; "
                    "select a supported provider/model/voice/format explicitly."
                )
        for preset in presets:
            if not isinstance(preset, dict):
                continue
            if str(preset.get("id") or "").strip().lower() != normalized_preset:
                continue
            config = preset.get("config")
            return config if isinstance(config, dict) else {}

    # Compatibility: older Studio settings used a provider-local preset id like
    # "elevenlabs" while the backend manifest later named the only preset
    # "elevenlabs-multilingual". A single manifest preset is an unambiguous
    # provider default, so it can safely fill missing fields.
    if len(presets) == 1 and isinstance(presets[0], dict):
        config = presets[0].get("config")
        return config if isinstance(config, dict) else {}
    return {}


def _apply_manifest_preset_defaults(
    resolved_kwargs: dict[str, Any],
    *,
    manifest: dict[str, Any] | None,
    preset_id: str | None,
) -> None:
    """Fill absent TTS fields from the selected manifest preset.

    User/request settings remain authoritative. Manifest defaults are only used
    when a field is absent after sanitization, preventing provider selection from
    creating an invalid runtime such as ElevenLabs with no voice_id.
    """
    preset_config = _resolve_manifest_preset_config(manifest, preset_id)
    if not preset_config:
        return

    for kwarg_key, manifest_key in (
        ("model", "model"),
        ("base_url", "base_url"),
        ("voice", "voice"),
    ):
        if kwarg_key in resolved_kwargs:
            continue
        raw = preset_config.get(manifest_key)
        if isinstance(raw, str):
            raw = raw.strip()
        if raw:
            resolved_kwargs[kwarg_key] = raw


def get_tts_provider(engine_name: str, **kwargs) -> BaseTTSProvider:
    """Return a TTS provider instance for the requested engine."""
    if not engine_name:
        engine_name = "placeholder"

    return _core_get_provider(engine_name, **kwargs)


async def get_tts_provider_for_user(
    db: AsyncSession, user_id: UUID, engine_name: str | None = None, **kwargs
) -> BaseTTSProvider:
    """
    사용자별 실행기 설정(UserExecutorConfig)을 고려하여 TTS 프로바이더를 반환합니다.
    engine_name이 명시적으로 주어지면 해당 엔진을 사용하고, 
    없으면 사용자 설정의 'voice' 섹션에서 읽어오며, 
    그마저 없으면 환경변수 KAIT_TTS_ENGINE 또는 placeholder를 사용합니다.
    """
    from kait_os_main.crud.user.crud_user_executor_config import get_user_config

    # 1. 사용자 설정 로드
    config = await get_user_config(db, user_id)
    voice_settings = get_voice_settings(config.custom_settings if config else None)
    resolved_kwargs = sanitize_provider_kwargs(kwargs)

    # 2. 엔진 결정
    resolved_engine = normalize_provider_name(
        engine_name or voice_settings.get("ttsProvider"),
        default=os.getenv("KAIT_TTS_ENGINE", "placeholder"),
        aliases={
            "openai": "generic",
            "groq": "generic",
            "google": "gemini",
        },
    )

    manifest = TTSProviderRegistry.get_instance().get_manifest(resolved_engine)
    preset_id = str(voice_settings.get("ttsPreset") or "").strip() or None

    # 3. 모델 및 보이스 결정 (kwargs가 우선, 그 다음 사용자 설정, 마지막으로 manifest preset 기본값)
    maybe_apply_voice_setting(resolved_kwargs, kwarg_key="model", voice_settings=voice_settings, voice_key="ttsModel")
    maybe_apply_voice_setting(
        resolved_kwargs, kwarg_key="base_url", voice_settings=voice_settings, voice_key="ttsBaseUrl"
    )
    maybe_apply_voice_setting(resolved_kwargs, kwarg_key="voice", voice_settings=voice_settings, voice_key="ttsVoice")
    _apply_manifest_preset_defaults(resolved_kwargs, manifest=manifest, preset_id=preset_id)

    # ElevenLabs는 default_voice를 사용하므로 voice와 동기화
    if "voice" in resolved_kwargs and "default_voice" not in resolved_kwargs:
        resolved_kwargs["default_voice"] = resolved_kwargs["voice"]

    if resolved_engine == "elevenlabs" and not (resolved_kwargs.get("voice") or resolved_kwargs.get("default_voice")):
        logger.error(
            "[TTSService] ElevenLabs selected without a resolved voice_id/default voice: user_id=%s preset=%s model=%s",
            user_id,
            preset_id,
            resolved_kwargs.get("model"),
        )

    # 4. API key 결정 (explicit -> user env -> process env)
    resolved_api_key = await resolve_api_key_with_fallback(
        db=db,
        user_id=user_id,
        explicit_api_key=resolved_kwargs.get("api_key"),
        provider_name=resolved_engine,
        manifest=manifest,
        preset_id=preset_id,
        base_url=resolved_kwargs.get("base_url"),
    )
    if resolved_api_key:
        resolved_kwargs["api_key"] = resolved_api_key

    return get_tts_provider(resolved_engine, **resolved_kwargs)
