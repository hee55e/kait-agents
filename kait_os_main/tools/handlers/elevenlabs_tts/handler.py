from __future__ import annotations

import logging
import time
from typing import Any

from kait_os_main.config.loaders.env_integration import env_resolver
from kait_os_main.core.tts_direct.providers.elevenlabs.provider import ElevenLabsTTSProvider
from kait_os_main.tools.handlers.common.elevenlabs_auth import resolve_elevenlabs_api_key
from kait_os_main.tools.handlers.common.handler_io import (
    context_value as _context_value,
    merge_option_params,
)
from kait_os_main.tools.handlers.common.handler_io import (
    tool_error as _error,
)
from kait_os_main.tools.handlers.common.handler_io import (
    tool_success as _success,
)

logger = logging.getLogger(__name__)

CONNECTOR_ID = "elevenlabs"
TOKEN_ENV = "ELEVENLABS_API_KEY"
DEFAULT_MODEL = "eleven_multilingual_v2"
DEFAULT_OUTPUT_FORMAT = "mp3_44100_128"


async def _resolve_api_key(context: dict[str, Any] | None) -> str | None:
    return await resolve_elevenlabs_api_key(
        context,
        env_resolver=env_resolver,
        logger=logger,
        log_prefix="ElevenLabsTTS",
    )


def _mime_type_for_output_format(output_format: str) -> str:
    if output_format.startswith("mp3_"):
        return "audio/mpeg"
    if output_format.startswith("opus_"):
        return "audio/opus"
    if output_format.startswith("ulaw_"):
        return "audio/basic"
    if output_format.startswith("alaw_"):
        return "audio/alaw"
    return "audio/pcm"


def _extension_for_output_format(output_format: str) -> str:
    if output_format.startswith("mp3_"):
        return "mp3"
    if output_format.startswith("opus_"):
        return "opus"
    if output_format.startswith("ulaw_"):
        return "ulaw"
    if output_format.startswith("alaw_"):
        return "alaw"
    return "pcm"


async def _register_audio_bytes(
    audio_bytes: bytes,
    *,
    context: dict[str, Any] | None,
    mime_type: str,
    filename: str,
    model: str,
) -> tuple[dict[str, Any], list[str]]:
    warnings: list[str] = []
    user = _context_value(context, "user", "user_id")
    user_id = getattr(user, "user_id", user) if user is not None else None
    session_id = _context_value(context, "session_id")
    ai_instance_id = _context_value(context, "ai_instance_id")

    try:
        from kait_os_main.modules.audio_manager.services.storage import StorageService as AudioStorageService

        saved = await AudioStorageService().save_audio_bytes(
            audio_bytes=audio_bytes,
            source="elevenlabs_tts",
            title=f"ElevenLabs TTS {int(time.time() * 1000)}",
            model=model,
            mime_type=mime_type,
            user_id=str(user_id) if user_id is not None else None,
            owner_ai_instance_id=str(ai_instance_id) if ai_instance_id is not None else None,
            created_by_ai_instance_id=str(ai_instance_id) if ai_instance_id is not None else None,
            session_id=str(session_id) if session_id is not None else None,
        )
        if isinstance(saved, dict) and saved.get("success") and saved.get("url"):
            audio_id = saved.get("audio_id")
            return {
                "asset_kind": "audio",
                "reference_kind": "runtime_asset",
                "mime_type": mime_type,
                "filename": filename,
                "url": saved["url"],
                "canonical_url": saved["url"],
                "asset_id": audio_id,
                "audio_id": audio_id,
                "source": "elevenlabs_tts",
                "registered_by": CONNECTOR_ID,
                "registration_mode": "audio_storage_service",
            }, warnings
        warnings.append(f"AudioStorageService returned no canonical audio URL: {saved}")
    except Exception as exc:
        warnings.append(f"AudioStorageService materialization failed: {exc}")

    # Do not synthesize a static URL here. Only directories mounted by startup
    # are retrievable, and ElevenLabs temp directories are intentionally not a
    # second asset-serving owner. The caller converts this descriptor into a
    # truthful asset_registration_failed result.
    return {
        "asset_kind": "audio",
        "reference_kind": "descriptor_only",
        "mime_type": mime_type,
        "filename": filename,
        "url": "",
        "canonical_url": "",
        "source": "elevenlabs_tts",
        "registered_by": CONNECTOR_ID,
        "registration_mode": "descriptor_only",
    }, warnings


async def list_elevenlabs_tts_voices(
    *,
    context: dict[str, Any] | None = None,
    search: str | None = None,
    page_size: int = 100,
    page_token: str | None = None,
) -> dict[str, Any]:
    """List ElevenLabs TTS voices without choosing an implicit default voice."""
    api_key = await _resolve_api_key(context)
    if not api_key:
        raise RuntimeError("ElevenLabs API key is required to list TTS voices")
    provider = ElevenLabsTTSProvider(api_key=api_key)
    return await provider.get_voice_page(
        search=search,
        page_size=page_size,
        page_token=page_token,
    )


async def elevenlabs_tts_generate(
    params: dict[str, Any] | None,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Generate a materialized spoken-audio asset through ElevenLabs TTS."""

    normalized = merge_option_params(params)
    prompt = str(normalized.get("prompt") or normalized.get("text") or "").strip()
    if not prompt:
        return _error("elevenlabs_tts_generate", "invalid_source_shape", "prompt is required", detail={"field": "prompt"})

    voice_id = str(normalized.get("voice_id") or normalized.get("voice_name") or "").strip()
    if not voice_id:
        return _error(
            "elevenlabs_tts_generate",
            "invalid_generation_config",
            "voice_id is required for ElevenLabs TTS",
            detail={"field": "voice_id", "hint": "Use the ElevenLabs connector search_voices tool to find a voice ID."},
        )

    register_asset = normalized.get("register_asset") if normalized.get("register_asset") is not None else True
    preflight_warnings: list[str] = []
    if register_asset is False:
        preflight_warnings.append(
            "generated ElevenLabs TTS bytes must be materialized to provide audio_url; register_asset=false is treated as descriptor preference only"
        )
    api_key = await _resolve_api_key(context)
    if not api_key:
        return _error(
            "elevenlabs_tts_generate",
            "auth_missing",
            "ElevenLabs API key is required for TTS generation",
            detail={"env_keys": [TOKEN_ENV], "connector_id": CONNECTOR_ID},
            status_code=401,
        )

    model = str(normalized.get("model") or DEFAULT_MODEL).strip()
    output_format = str(normalized.get("output_format") or DEFAULT_OUTPUT_FORMAT).strip()
    voice_settings = normalized.get("voice_settings") if isinstance(normalized.get("voice_settings"), dict) else {}
    provider = ElevenLabsTTSProvider(
        api_key=api_key,
        default_voice=voice_id,
        model=model,
        voice_settings=voice_settings,
    )

    try:
        chunks: list[bytes] = []
        async for chunk in provider.synthesize_stream(
            text=prompt,
            voice_name=voice_id,
            model=model,
            voice_settings=voice_settings,
            output_format=output_format,
            optimize_streaming_latency=normalized.get("optimize_streaming_latency"),
        ):
            chunks.append(chunk)
        audio_bytes = b"".join(chunks)
        if not audio_bytes:
            raise ValueError("synthesized audio bytes are empty")
    except Exception as exc:
        return _error(
            "elevenlabs_tts_generate",
            "runtime_unavailable",
            f"ElevenLabs TTS synthesis failed: {exc}",
            detail={"model": model, "voice_id": voice_id},
        )

    mime_type = _mime_type_for_output_format(output_format)
    extension = _extension_for_output_format(output_format)
    filename = f"elevenlabs-tts.{extension}"
    asset, warnings = await _register_audio_bytes(
        audio_bytes,
        context=context,
        mime_type=mime_type,
        filename=filename,
        model=model,
    )
    warnings = preflight_warnings + warnings
    audio_url = str(asset.get("url") or asset.get("canonical_url") or "").strip()
    if not audio_url:
        return _error(
            "elevenlabs_tts_generate",
            "asset_registration_failed",
            "ElevenLabs TTS completed but no retrievable audio_url could be materialized",
            detail={"model": model, "voice_id": voice_id, "warnings": warnings},
        )

    audio_id = asset.get("asset_id") or asset.get("audio_id")
    studio_segment = {
        "type": "audio_generation",
        "origin": CONNECTOR_ID,
        "mime_type": mime_type,
        "url": audio_url,
        "audio_url": audio_url,
        "asset_id": audio_id,
        "filename": asset.get("filename") or filename,
        "audio_kind": "tts",
    }
    data = {
        "model": model,
        "voice_id": voice_id,
        "audio_url": audio_url,
        "mime_type": mime_type,
        "output_format": output_format,
        "assets": [asset],
        "studio_segments": [studio_segment],
    }
    return _success(
        "elevenlabs_tts_generate",
        data,
        summary=f"generated spoken audio via ElevenLabs TTS ({model})",
        warnings=warnings if warnings else None,
    )
