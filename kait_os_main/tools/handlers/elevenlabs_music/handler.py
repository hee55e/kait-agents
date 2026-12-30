from __future__ import annotations

import logging
import time
from typing import Any

import httpx

from kait_os_main.config.loaders.env_integration import env_resolver
from kait_os_main.tools.handlers.common.elevenlabs_auth import resolve_elevenlabs_api_key, record_elevenlabs_auth_failure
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
BASE_URL = "https://api.elevenlabs.io"
DEFAULT_MODEL = "music_v2"
DEFAULT_OUTPUT_FORMAT = "mp3_44100_128"
DEFAULT_TIMEOUT_SECONDS = 600
SUPPORTED_MODELS = {"music_v1", "music_v2"}
SUPPORTED_OUTPUT_FORMATS = {
    "auto",
    "mp3_48000_128",
    "mp3_48000_192",
    "mp3_48000_240",
    "mp3_48000_320",
    "mp3_22050_32",
    "mp3_24000_48",
    "mp3_44100_32",
    "mp3_44100_64",
    "mp3_44100_96",
    "mp3_44100_128",
    "mp3_44100_192",
    "pcm_8000",
    "pcm_16000",
    "pcm_22050",
    "pcm_24000",
    "pcm_32000",
    "pcm_44100",
    "pcm_48000",
    "ulaw_8000",
    "alaw_8000",
    "opus_48000_32",
    "opus_48000_64",
    "opus_48000_96",
    "opus_48000_128",
    "opus_48000_192",
}


async def _resolve_api_key(context: dict[str, Any] | None) -> str | None:
    return await resolve_elevenlabs_api_key(
        context,
        env_resolver=env_resolver,
        logger=logger,
        log_prefix="ElevenLabsMusic",
    )


def _as_int(value: Any, *, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _validate_request(normalized: dict[str, Any]) -> dict[str, Any] | None:
    prompt = str(normalized.get("prompt") or "").strip()
    composition_plan = normalized.get("composition_plan")
    has_composition_plan = composition_plan is not None
    if bool(prompt) == has_composition_plan:
        return _error(
            "elevenlabs_generate_music",
            "invalid_source_shape",
            "provide exactly one of prompt or composition_plan",
            detail={"fields": ["prompt", "composition_plan"]},
        )
    if len(prompt) > 4100:
        return _error(
            "elevenlabs_generate_music",
            "invalid_generation_config",
            "prompt must be at most 4100 characters",
            detail={"prompt_length": len(prompt), "maximum": 4100},
        )

    model = str(normalized.get("model") or normalized.get("model_id") or DEFAULT_MODEL).strip()
    if model not in SUPPORTED_MODELS:
        return _error(
            "elevenlabs_generate_music",
            "invalid_model",
            f"unsupported ElevenLabs Music model: {model}",
            detail={"model": model, "supported_models": sorted(SUPPORTED_MODELS)},
        )

    output_format = str(normalized.get("output_format") or DEFAULT_OUTPUT_FORMAT).strip()
    if output_format not in SUPPORTED_OUTPUT_FORMATS:
        return _error(
            "elevenlabs_generate_music",
            "invalid_generation_config",
            f"unsupported ElevenLabs Music output_format: {output_format}",
            detail={"output_format": output_format},
        )
    if bool(normalized.get("sign_with_c2pa")) and not output_format.startswith("mp3_") and output_format != "auto":
        return _error(
            "elevenlabs_generate_music",
            "invalid_generation_config",
            "sign_with_c2pa is supported only for MP3/auto output formats",
            detail={"output_format": output_format, "sign_with_c2pa": True},
        )

    duration_seconds = normalized.get("duration_seconds")
    music_length_ms = normalized.get("music_length_ms")
    if duration_seconds not in (None, "") and music_length_ms not in (None, ""):
        return _error(
            "elevenlabs_generate_music",
            "invalid_generation_config",
            "provide duration_seconds or music_length_ms, not both",
            detail={"fields": ["duration_seconds", "music_length_ms"]},
        )
    seed = normalized.get("seed")
    if seed not in (None, ""):
        try:
            normalized_seed = int(seed)
        except (TypeError, ValueError):
            normalized_seed = -1
        if normalized_seed < 0 or normalized_seed > 2147483647:
            return _error(
                "elevenlabs_generate_music",
                "invalid_generation_config",
                "seed must be between 0 and 2147483647",
                detail={"seed": seed},
            )
        if prompt:
            return _error(
                "elevenlabs_generate_music",
                "invalid_generation_config",
                "seed cannot be combined with prompt; use composition_plan for seeded generation",
                detail={"seed": normalized_seed},
            )
    if duration_seconds not in (None, ""):
        duration = _as_int(duration_seconds, default=0)
        if duration < 3 or duration > 300:
            return _error(
                "elevenlabs_generate_music",
                "invalid_generation_config",
                "duration_seconds must be between 3 and 300",
                detail={"duration_seconds": duration},
            )
    if music_length_ms not in (None, ""):
        duration_ms = _as_int(music_length_ms, default=0)
        if duration_ms < 3000 or duration_ms > 300000:
            return _error(
                "elevenlabs_generate_music",
                "invalid_generation_config",
                "music_length_ms must be between 3000 and 300000",
                detail={"music_length_ms": duration_ms},
            )
    if has_composition_plan and any(normalized.get(key) not in (None, "", False) for key in ("duration_seconds", "music_length_ms", "force_instrumental")):
        return _error(
            "elevenlabs_generate_music",
            "invalid_generation_config",
            "duration and force_instrumental controls are prompt-only; encode them in composition_plan instead",
            detail={"composition_plan": True},
        )
    return None


def _build_request_payload(normalized: dict[str, Any]) -> dict[str, Any]:
    prompt = str(normalized.get("prompt") or "").strip()
    model = str(normalized.get("model") or normalized.get("model_id") or DEFAULT_MODEL).strip()
    payload: dict[str, Any] = {
        "model_id": model,
        "force_instrumental": bool(normalized.get("force_instrumental", False)),
        "store_for_inpainting": bool(normalized.get("store_for_inpainting", False)),
        "sign_with_c2pa": bool(normalized.get("sign_with_c2pa", False)),
    }
    if prompt:
        payload["prompt"] = prompt
        duration_seconds = normalized.get("duration_seconds")
        music_length_ms = normalized.get("music_length_ms")
        if duration_seconds not in (None, ""):
            payload["music_length_ms"] = _as_int(duration_seconds, default=30) * 1000
        elif music_length_ms not in (None, ""):
            payload["music_length_ms"] = _as_int(music_length_ms, default=30000)
    else:
        payload["composition_plan"] = normalized.get("composition_plan")
        payload["respect_sections_durations"] = bool(normalized.get("respect_sections_durations", True))

    seed = normalized.get("seed")
    if seed not in (None, ""):
        payload["seed"] = _as_int(seed, default=0)
    return payload


def _mime_type_for_output_format(output_format: str, response_content_type: str | None = None) -> str:
    response_type = str(response_content_type or "").split(";", 1)[0].strip().lower()
    if response_type.startswith("audio/"):
        return response_type
    if output_format.startswith("mp3_") or output_format == "auto":
        return "audio/mpeg"
    if output_format.startswith("opus_"):
        return "audio/opus"
    if output_format.startswith("ulaw_"):
        return "audio/basic"
    if output_format.startswith("alaw_"):
        return "audio/alaw"
    return "audio/pcm"


def _extension_for_output_format(output_format: str, mime_type: str) -> str:
    if "mpeg" in mime_type or output_format.startswith("mp3_") or output_format == "auto":
        return "mp3"
    if "opus" in mime_type or output_format.startswith("opus_"):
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
            source="elevenlabs_music",
            title=f"ElevenLabs Music {int(time.time() * 1000)}",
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
                "source": "elevenlabs_music",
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
        "source": "elevenlabs_music",
        "registered_by": CONNECTOR_ID,
        "registration_mode": "descriptor_only",
    }, warnings


async def elevenlabs_generate_music(
    params: dict[str, Any] | None,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Generate a complete music asset through ElevenLabs Music."""

    normalized = merge_option_params(params)
    validation_error = _validate_request(normalized)
    if validation_error:
        return validation_error

    register_asset = normalized.get("register_asset") if normalized.get("register_asset") is not None else True
    preflight_warnings: list[str] = []
    if register_asset is False:
        preflight_warnings.append(
            "generated ElevenLabs Music bytes must be materialized to provide audio_url; register_asset=false is treated as descriptor preference only"
        )
    api_key = await _resolve_api_key(context)
    if not api_key:
        return _error(
            "elevenlabs_generate_music",
            "auth_missing",
            "ElevenLabs API key is required for music generation",
            detail={"env_keys": [TOKEN_ENV], "connector_id": CONNECTOR_ID},
            status_code=401,
        )

    model = str(normalized.get("model") or normalized.get("model_id") or DEFAULT_MODEL).strip()
    output_format = str(normalized.get("output_format") or DEFAULT_OUTPUT_FORMAT).strip()
    request_timeout = _as_int(normalized.get("request_timeout_seconds"), default=DEFAULT_TIMEOUT_SECONDS)
    payload = _build_request_payload(normalized)
    url = f"{BASE_URL}/v1/music"
    headers = {
        "xi-api-key": api_key,
        "Accept": "audio/*",
        "Content-Type": "application/json",
    }

    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(request_timeout)) as client:
            response = await client.post(url, params={"output_format": output_format}, headers=headers, json=payload)
    except httpx.TimeoutException as exc:
        return _error(
            "elevenlabs_generate_music",
            "provider_timeout",
            f"ElevenLabs Music request timed out: {exc}",
            detail={"model": model, "request_timeout_seconds": request_timeout},
            status_code=504,
        )
    except Exception as exc:
        return _error(
            "elevenlabs_generate_music",
            "runtime_unavailable",
            f"ElevenLabs Music request failed before completion: {exc}",
            detail={"model": model},
            status_code=500,
        )

    if response.status_code >= 400:
        try:
            provider_error: Any = response.json()
        except Exception:
            provider_error = response.text[:2000]
        if response.status_code == 401:
            try:
                await record_elevenlabs_auth_failure(context, rejected_key=api_key)
            except Exception:
                logger.warning('[ElevenLabsMusic] Could not record connector authentication rejection')
        error_code = "provider_http_error"
        message = f"ElevenLabs Music failed with HTTP {response.status_code}"
        provider_detail = provider_error.get("detail") if isinstance(provider_error, dict) else None
        if (
            response.status_code == 402
            and isinstance(provider_detail, dict)
            and provider_detail.get("code") == "paid_plan_required"
        ):
            # Publish a trusted diagnosis, not arbitrary provider text or metadata.
            error_code = "paid_plan_required"
            message = (
                "ElevenLabs Music API requires a paid plan; the current account is on the free plan "
                "(HTTP 402, paid_plan_required). Use an authorized paid-plan account or another music source. "
                "Retrying unchanged will not resolve this."
            )
        return _error(
            "elevenlabs_generate_music",
            error_code,
            message,
            detail={"model": model, "provider_response": provider_error},
            status_code=response.status_code,
        )

    audio_bytes = bytes(response.content or b"")
    if not audio_bytes:
        return _error(
            "elevenlabs_generate_music",
            "provider_output_missing",
            "ElevenLabs Music returned no audio bytes",
            detail={"model": model, "output_format": output_format},
            status_code=502,
        )

    mime_type = _mime_type_for_output_format(output_format, response.headers.get("content-type"))
    extension = _extension_for_output_format(output_format, mime_type)
    filename = f"elevenlabs-music.{extension}"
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
            "elevenlabs_generate_music",
            "asset_registration_failed",
            "ElevenLabs music was generated but no retrievable audio_url could be materialized",
            detail={"model": model, "mime_type": mime_type, "warnings": warnings},
            status_code=500,
        )

    song_id = str(response.headers.get("song-id") or "").strip() or None
    if song_id:
        asset["provider_song_id"] = song_id
    audio_id = asset.get("asset_id") or asset.get("audio_id")
    studio_segment = {
        "type": "audio_generation",
        "origin": CONNECTOR_ID,
        "mime_type": mime_type,
        "url": audio_url,
        "audio_url": audio_url,
        "asset_id": audio_id,
        "filename": asset.get("filename") or filename,
        "audio_kind": "music",
        "song_id": song_id,
    }
    data = {
        "model": model,
        "audio_url": audio_url,
        "mime_type": mime_type,
        "output_format": output_format,
        "song_id": song_id,
        "assets": [asset],
        "studio_segments": [studio_segment],
    }
    if payload.get("music_length_ms") is not None:
        data["duration_seconds"] = int(payload["music_length_ms"]) // 1000

    return _success(
        "elevenlabs_generate_music",
        data,
        summary=f"generated music via ElevenLabs Music ({model})",
        warnings=warnings if warnings else None,
    )
