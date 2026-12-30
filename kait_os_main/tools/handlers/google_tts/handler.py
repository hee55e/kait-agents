from __future__ import annotations

import logging
import time
from typing import Any

from kait_os_main.config.loaders.env_integration import env_resolver
from kait_os_main.core.tts_direct.providers.gemini.provider import GeminiTTSProvider
from kait_os_main.tools.handlers.common.google_auth import resolve_google_api_key
from kait_os_main.tools.handlers.common.handler_io import (
    context_value as _context_value,
)
from kait_os_main.tools.handlers.common.handler_io import (
    tool_error as _error,
)
from kait_os_main.tools.handlers.common.handler_io import (
    tool_success as _success,
)

logger = logging.getLogger(__name__)

CONNECTOR_ID = "google"
TOKEN_ENV = "GOOGLE_API_KEY"
# gemini-3.1-flash-tts-preview shuts down 2026-12-18 (Google deprecations page;
# replacement named there: gemini-3.8-flash-tts or gemini-3.8-flash-lite-tts).
DEFAULT_TTS_MODEL = "gemini-3.8-flash-tts"
DEFAULT_VOICE = "Kore"


async def _resolve_api_key(context: dict[str, Any] | None) -> str | None:
    return await resolve_google_api_key(
        context,
        env_resolver=env_resolver,
        logger=logger,
        log_prefix="GoogleTTS",
        connector_id=CONNECTOR_ID,
        token_env=TOKEN_ENV,
    )

async def google_tts_generate(params: dict[str, Any] | None, context: dict[str, Any] | None = None) -> dict[str, Any]:
    """UTCP tool handler for google_tts_generate."""
    normalized = dict(params or {})
    options = normalized.pop("options", None) or {}
    if isinstance(options, dict):
        for key, value in options.items():
            normalized.setdefault(str(key), value)

    prompt = str(normalized.get("prompt") or "").strip()
    if not prompt:
        return _error("google_tts_generate", "invalid_source_shape", "prompt is required", detail={"field": "prompt"})

    model = str(normalized.get("model") or DEFAULT_TTS_MODEL).strip()
    voice_name = str(normalized.get("voice_name") or DEFAULT_VOICE).strip()
    register_asset = normalized.get("register_asset") if normalized.get("register_asset") is not None else True

    # 1. Resolve API key
    api_key = await _resolve_api_key(context)

    # 2. Initialize GeminiTTSProvider
    try:
        provider = GeminiTTSProvider(api_key=api_key, model=model, default_voice=voice_name)
    except Exception as exc:
        return _error(
            "google_tts_generate",
            "provider_init_failed",
            f"failed to initialize gemini tts provider for {model}: {exc}",
            detail={"model": model}
        )

    # 3. Call synthesize_stream via provider and assemble WAV bytes
    try:
        chunks = []
        async for chunk in provider.synthesize_stream(text=prompt, voice_name=voice_name):
            chunks.append(chunk)
        wav_bytes = b"".join(chunks)
        if not wav_bytes:
            raise ValueError("synthesized wave bytes are empty")
    except Exception as exc:
        return _error(
            "google_tts_generate",
            "runtime_unavailable",
            f"google controllable tts synthesis failed: {exc}",
            detail={"model": model}
        )

    # 4. Save WAV bytes to gallery via AudioStorageService
    audio_id = None
    file_url = None
    mime_type = "audio/wav"

    user_id = _context_value(context, "user", "user_id")
    user_id = getattr(user_id, "user_id", user_id) if user_id is not None else None
    session_id = _context_value(context, "session_id")
    ai_instance_id = _context_value(context, "ai_instance_id")

    try:
        from kait_os_main.modules.audio_manager.services.storage import StorageService as AudioStorageService
        storage = AudioStorageService()
        result = await storage.save_audio_bytes(
            audio_bytes=wav_bytes,
            source="gemini_tts",
            title=f"Gemini TTS Audio {int(time.time() * 1000)}",
            model=model,
            mime_type=mime_type,
            user_id=user_id,
            owner_ai_instance_id=ai_instance_id,
            created_by_ai_instance_id=ai_instance_id,
            session_id=session_id,
        )
        if result.get("success"):
            audio_id = result["audio_id"]
            file_url = result["url"]
    except Exception as storage_exc:
        logger.warning(f"[GoogleTTS] AudioStorageService failed: {storage_exc}")

    if not file_url:
        return _error(
            "google_tts_generate",
            "asset_registration_failed",
            "Google TTS completed but no retrievable audio_url could be materialized",
            detail={"model": model, "mime_type": mime_type},
            status_code=500,
        )

    # 5. Ingest via AssetsService if registered
    if register_asset and audio_id:
        try:
            from kait_os_main.services.assets import AssetsService
            assets_service = AssetsService()
            ingest_ctx = {
                "db": _context_value(context, "db"),
                "user": user_id,
                "session_id": session_id,
            }
            asset_uri = f"assets://audio/{audio_id}"
            await assets_service.ingest({
                "source": {
                    "kind": "runtime_asset",
                    "value": asset_uri
                }
            }, context=ingest_ctx)
            logger.info(f"[GoogleTTS] Registered audio asset via AssetsService: {audio_id}")
        except Exception as assets_exc:
            logger.warning(f"[GoogleTTS] AssetsService ingestion failed: {assets_exc}")

    filename = file_url.split("/")[-1]

    asset = {
        "asset_kind": "audio",
        "asset_id": audio_id,
        "audio_id": audio_id,
        "url": file_url,
        "canonical_url": file_url,
        "mime_type": mime_type,
        "source": "gemini_tts",
        "registered_by": CONNECTOR_ID,
        "registration_mode": "assets_service" if (register_asset and audio_id) else "descriptor_only",
    }

    studio_segment = {
        "type": "audio_generation",
        "origin": CONNECTOR_ID,
        "mime_type": mime_type,
        "url": file_url,
        "asset_id": audio_id,
        "filename": filename,
    }

    data = {
        "model": model,
        "audio_url": file_url,
        "mime_type": mime_type,
        "assets": [asset],
        "studio_segments": [studio_segment]
    }

    return _success(
        "google_tts_generate",
        data,
        summary=f"generated controllable spoken audio via Gemini TTS ({model})",
    )
