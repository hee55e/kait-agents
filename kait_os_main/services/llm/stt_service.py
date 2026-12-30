"""STT provider factory wiring for backend services."""

from __future__ import annotations

import os
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.stt_direct import BaseSTTProvider, get_stt_provider as _core_get_provider
from kait_os_main.core.stt_direct.registry import STTProviderRegistry
from kait_os_main.services.llm.voice_provider_resolver import (
    get_voice_settings,
    maybe_apply_voice_setting,
    normalize_provider_name,
    resolve_api_key_with_fallback,
    sanitize_provider_kwargs,
)


def get_stt_provider(engine_name: str, **kwargs) -> BaseSTTProvider:
    """Return an STT provider instance for the requested engine."""
    if not engine_name:
        engine_name = "generic"
    return _core_get_provider(engine_name, **kwargs)


async def get_stt_provider_for_user(
    db: AsyncSession, user_id: UUID, engine_name: str | None = None, **kwargs
) -> BaseSTTProvider:
    """
    사용자별 실행기 설정(UserExecutorConfig)을 고려하여 STT 프로바이더를 반환합니다.
    """
    from kait_os_main.crud.user.crud_user_executor_config import get_user_config

    config = await get_user_config(db, user_id)
    voice_settings = get_voice_settings(config.custom_settings if config else None)
    resolved_kwargs = sanitize_provider_kwargs(kwargs)

    resolved_engine = normalize_provider_name(
        engine_name or voice_settings.get("sttProvider"),
        default=os.getenv("KAIT_STT_ENGINE", "generic"),
        aliases={
            "openai": "generic",
            "groq": "generic",
        },
    )

    maybe_apply_voice_setting(resolved_kwargs, kwarg_key="model", voice_settings=voice_settings, voice_key="sttModel")
    maybe_apply_voice_setting(
        resolved_kwargs, kwarg_key="base_url", voice_settings=voice_settings, voice_key="sttBaseUrl"
    )
    maybe_apply_voice_setting(
        resolved_kwargs, kwarg_key="language", voice_settings=voice_settings, voice_key="sttLanguage"
    )
    maybe_apply_voice_setting(resolved_kwargs, kwarg_key="prompt", voice_settings=voice_settings, voice_key="sttPrompt")
    maybe_apply_voice_setting(resolved_kwargs, kwarg_key="task", voice_settings=voice_settings, voice_key="sttTask")

    manifest = STTProviderRegistry.get_instance().get_manifest(resolved_engine)
    preset_id = str(voice_settings.get("sttPreset") or "").strip() or None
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

    return get_stt_provider(resolved_engine, **resolved_kwargs)
