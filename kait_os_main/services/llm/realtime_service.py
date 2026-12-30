"""Realtime provider factory wiring for backend voice services."""

from __future__ import annotations

import os
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.realtime_direct import (
    BaseRealtimeProvider,
    get_realtime_provider as _core_get_provider,
)
from kait_os_main.core.realtime_direct.registry import RealtimeProviderRegistry
from kait_os_main.services.llm.voice_provider_resolver import (
    get_voice_settings,
    maybe_apply_voice_setting,
    normalize_provider_name,
    resolve_api_key_with_fallback,
    sanitize_provider_kwargs,
)


def get_realtime_provider(engine_name: str, **kwargs) -> BaseRealtimeProvider:
    if not engine_name:
        engine_name = "mock"
    return _core_get_provider(engine_name, **kwargs)


async def _resolve_realtime_oauth_credential(
    db: AsyncSession,
    user_id: UUID,
    manifest: dict | None,
) -> str | None:
    """Read the provider's declared OAuth access token as a transport credential.

    A phone call has no client payload to carry an API key, so the server must
    resolve one for the AI owner. The provider manifest names its OAuth owner
    (`oauth_provider`); the key naming rule stays in ProviderOAuthService so a
    second copy cannot drift from the keys we actually write.
    """
    oauth_provider = str((manifest or {}).get("oauth_provider") or "").strip()
    if not oauth_provider:
        return None

    from kait_os_main.services.oauth.provider_oauth_service import ProviderOAuthService
    from kait_os_main.services.system.user_env_service import UserEnvService

    for env_key in ProviderOAuthService.resolve_access_token_env_keys(oauth_provider):
        value = await UserEnvService.get_env(db, user_id, env_key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


async def get_realtime_provider_for_user(
    db: AsyncSession,
    user_id: UUID,
    engine_name: str | None = None,
    **kwargs,
) -> BaseRealtimeProvider:
    from kait_os_main.crud.user.crud_user_executor_config import get_user_config

    config = await get_user_config(db, user_id)
    voice_settings = get_voice_settings(config.custom_settings if config else None)
    resolved_kwargs = sanitize_provider_kwargs(kwargs)

    resolved_engine = normalize_provider_name(
        engine_name or voice_settings.get("realtimeProvider"),
        default=os.getenv("KAIT_REALTIME_PROVIDER", "mock"),
        aliases={
            "openai-realtime": "openai_realtime",
            "openai_realtime": "openai_realtime",
            "test": "mock",
        },
    )

    maybe_apply_voice_setting(resolved_kwargs, kwarg_key="model", voice_settings=voice_settings, voice_key="realtimeModel")
    maybe_apply_voice_setting(resolved_kwargs, kwarg_key="voice", voice_settings=voice_settings, voice_key="realtimeVoice")
    maybe_apply_voice_setting(
        resolved_kwargs,
        kwarg_key="websocket_url",
        voice_settings=voice_settings,
        voice_key="realtimeWebSocketUrl",
    )

    manifest = RealtimeProviderRegistry.get_instance().get_manifest(resolved_engine)
    preset_id = str(voice_settings.get("realtimePreset") or "").strip() or None
    resolved_api_key = await resolve_api_key_with_fallback(
        db=db,
        user_id=user_id,
        explicit_api_key=resolved_kwargs.get("api_key"),
        provider_name=resolved_engine,
        manifest=manifest,
        preset_id=preset_id,
        base_url=resolved_kwargs.get("websocket_url") or resolved_kwargs.get("base_url"),
    )
    if not resolved_api_key:
        resolved_api_key = await _resolve_realtime_oauth_credential(db, user_id, manifest)
    if resolved_api_key:
        resolved_kwargs["api_key"] = resolved_api_key
    elif (manifest or {}).get("oauth_provider"):
        # Fail closed with an actionable message instead of letting the provider
        # constructor raise an opaque TypeError deep inside the call bridge.
        raise ValueError(
            f"Realtime provider '{resolved_engine}' requires credentials: "
            "set an API key or sign in with OAuth for this user"
        )

    return get_realtime_provider(resolved_engine, **resolved_kwargs)
