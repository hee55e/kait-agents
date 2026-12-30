from __future__ import annotations

import base64
import logging
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx

from kait_os_main.config.loaders.env_integration import env_resolver
from kait_os_main.tools.handlers.common.google_auth import resolve_google_api_key
from kait_os_main.tools.handlers.common.handler_io import (
    context_value as _context_value,
    merge_option_params,
    tool_error as _error,
    tool_success as _success,
)
from kait_os_main.services.assets.service import AssetsService
from kait_os_main.services.assets.source_resolver import resolve_source

logger = logging.getLogger(__name__)

CONNECTOR_ID = "google"
TOKEN_ENV = "GOOGLE_API_KEY"
DEFAULT_LYRIA_MODEL = "lyria-3-clip-preview"
BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
SUPPORTED_LYRIA_MODELS = {"lyria-3-clip-preview", "lyria-3-pro-preview"}
DEFAULT_REQUEST_TIMEOUT_SECONDS = 360
MAX_IMAGE_INPUTS = 10


async def _resolve_api_key(context: dict[str, Any] | None) -> str | None:
    return await resolve_google_api_key(
        context,
        env_resolver=env_resolver,
        logger=logger,
        log_prefix="GoogleLyria",
        connector_id=CONNECTOR_ID,
        token_env=TOKEN_ENV,
    )


def _ensure_list(value: Any) -> list[Any]:
    if value in (None, ""):
        return []
    if isinstance(value, list):
        return [item for item in value if item not in (None, "")]
    if isinstance(value, tuple):
        return [item for item in value if item not in (None, "")]
    return [value]


def _as_int(value: Any, *, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _source_value_and_kind(source: Any) -> tuple[str | None, str | None]:
    if isinstance(source, str):
        value = source.strip()
        if not value:
            return None, None
        return value, AssetsService.infer_source_kind(value)
    if isinstance(source, dict):
        value = str(source.get("value") or source.get("url") or source.get("source") or "").strip()
        if not value:
            return None, None
        kind = str(source.get("kind") or "").strip() or AssetsService.infer_source_kind(value)
        return value, kind
    return None, None


def _collect_image_sources(normalized: dict[str, Any]) -> list[Any]:
    images: list[Any] = []
    for key in ("images", "reference_images"):
        images.extend(_ensure_list(normalized.get(key)))
    for key in ("image", "input_image"):
        value = normalized.get(key)
        if value not in (None, ""):
            images.append(value)
    return images


def _validate_request(normalized: dict[str, Any]) -> dict[str, Any] | None:
    prompt = str(normalized.get("prompt") or "").strip()
    image_sources = _collect_image_sources(normalized)
    if not prompt:
        return _error("google_lyria_generate_music", "invalid_source_shape", "prompt is required", detail={"field": "prompt"})

    model = str(normalized.get("model") or DEFAULT_LYRIA_MODEL).strip()
    if model not in SUPPORTED_LYRIA_MODELS:
        return _error(
            "google_lyria_generate_music",
            "invalid_model",
            f"unsupported Lyria model: {model}",
            detail={"model": model, "supported_models": sorted(SUPPORTED_LYRIA_MODELS)},
        )

    response_mime_type = str(normalized.get("response_mime_type") or "audio/mpeg").strip().lower()
    if response_mime_type not in {"audio/mpeg", "audio/mp3", "audio/wav"}:
        return _error(
            "google_lyria_generate_music",
            "invalid_generation_config",
            "response_mime_type must be audio/mpeg or audio/wav",
            detail={"response_mime_type": response_mime_type},
        )
    if response_mime_type == "audio/mp3":
        normalized["response_mime_type"] = "audio/mpeg"
        response_mime_type = "audio/mpeg"
    if response_mime_type == "audio/wav" and model != "lyria-3-pro-preview":
        return _error(
            "google_lyria_generate_music",
            "invalid_generation_config",
            "WAV output is available only with lyria-3-pro-preview",
            detail={"model": model, "response_mime_type": response_mime_type},
        )

    duration_seconds_raw = normalized.get("duration_seconds")
    if model == "lyria-3-clip-preview" and duration_seconds_raw not in (None, ""):
        duration_seconds = _as_int(duration_seconds_raw, default=30)
        if duration_seconds != 30:
            return _error(
                "google_lyria_generate_music",
                "invalid_generation_config",
                "lyria-3-clip-preview always generates a 30-second clip; use lyria-3-pro-preview for longer songs",
                detail={"model": model, "duration_seconds": duration_seconds},
            )

    if len(image_sources) > MAX_IMAGE_INPUTS:
        return _error(
            "google_lyria_generate_music",
            "invalid_generation_config",
            "Lyria 3 accepts at most 10 image inputs",
            detail={"image_count": len(image_sources), "max_image_count": MAX_IMAGE_INPUTS},
        )

    return None


def _compose_prompt(normalized: dict[str, Any]) -> str:
    prompt = str(normalized.get("prompt") or "").strip()
    additions: list[str] = []
    model = str(normalized.get("model") or DEFAULT_LYRIA_MODEL).strip()

    duration = normalized.get("duration_seconds")
    if duration not in (None, "") and model == "lyria-3-pro-preview":
        additions.append(f"Target duration: about {duration} seconds.")

    instruments = _ensure_list(normalized.get("instruments"))
    if instruments:
        additions.append("Prioritize these instruments: " + ", ".join(str(item).strip() for item in instruments if str(item).strip()) + ".")

    lyrics = str(normalized.get("lyrics") or "").strip()
    if lyrics:
        additions.append("Lyrics:\n" + lyrics)

    if not additions:
        return prompt
    return prompt + "\n\n" + "\n\n".join(additions)


async def _inline_image_part(source: Any, *, context: dict[str, Any] | None) -> dict[str, Any]:
    value, kind = _source_value_and_kind(source)
    if not value or not kind:
        raise ValueError("image source must be a non-empty string or source descriptor")
    resolved = await resolve_source(source_kind=kind, source_value=value, context=context)
    mime_type = str(resolved.mime_type or "").lower()
    if not mime_type.startswith("image/"):
        raise ValueError(f"image source must resolve to image/*, got {mime_type or '<unknown>'}")
    return {
        "inline_data": {
            "mime_type": mime_type or "image/png",
            "data": base64.b64encode(resolved.payload_bytes).decode("utf-8"),
        }
    }


async def _build_request_payload(normalized: dict[str, Any], *, context: dict[str, Any] | None) -> dict[str, Any]:
    parts: list[dict[str, Any]] = [{"text": _compose_prompt(normalized)}]
    for image_source in _collect_image_sources(normalized):
        parts.append(await _inline_image_part(image_source, context=context))

    payload: dict[str, Any] = {"contents": [{"parts": parts}]}
    model = str(normalized.get("model") or DEFAULT_LYRIA_MODEL).strip()
    response_mime_type = str(normalized.get("response_mime_type") or "audio/mpeg").strip().lower()
    if model == "lyria-3-pro-preview" and response_mime_type == "audio/wav":
        payload["generationConfig"] = {
            "responseModalities": ["AUDIO", "TEXT"],
            "responseFormat": {"audio": {"mimeType": "audio/wav"}},
        }
    return payload


async def _request_json(client: httpx.AsyncClient, url: str, *, headers: dict[str, str], payload: dict[str, Any]) -> tuple[httpx.Response, Any]:
    response = await client.post(url, headers=headers, json=payload)
    try:
        parsed = response.json()
    except Exception:
        parsed = {"text": response.text[:1000]}
    return response, parsed


def _extract_response_parts(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, dict):
        return []
    parts: list[dict[str, Any]] = []
    candidates = payload.get("candidates")
    if isinstance(candidates, list):
        for candidate in candidates:
            if not isinstance(candidate, dict):
                continue
            content = candidate.get("content")
            if isinstance(content, dict) and isinstance(content.get("parts"), list):
                parts.extend(part for part in content["parts"] if isinstance(part, dict))
    if isinstance(payload.get("parts"), list):
        parts.extend(part for part in payload["parts"] if isinstance(part, dict))
    return parts


def _extract_text_and_audio(payload: Any) -> tuple[list[str], list[dict[str, Any]]]:
    text_parts: list[str] = []
    audio_parts: list[dict[str, Any]] = []
    for part in _extract_response_parts(payload):
        text = part.get("text")
        if isinstance(text, str) and text.strip():
            text_parts.append(text.strip())
        inline_data = part.get("inlineData") or part.get("inline_data")
        if isinstance(inline_data, dict):
            mime_type = str(inline_data.get("mimeType") or inline_data.get("mime_type") or "").strip().lower()
            data = inline_data.get("data")
            if mime_type.startswith("audio/") and isinstance(data, str) and data.strip():
                audio_parts.append({"mime_type": mime_type, "data": data.strip()})
    return text_parts, audio_parts


def _descriptor_audio_asset(*, mime_type: str, filename: str, local_path: str | None = None, url: str | None = None) -> dict[str, Any]:
    return {
        "asset_kind": "audio",
        "reference_kind": "local_file" if local_path else "descriptor_only",
        "mime_type": mime_type,
        "filename": filename,
        "local_path": local_path or "",
        "url": url or "",
        "canonical_url": url or "",
        "source": "gemini_lyria",
        "registered_by": CONNECTOR_ID,
        "registration_mode": "descriptor_only",
    }


async def _register_audio_bytes(
    audio_bytes: bytes,
    *,
    context: dict[str, Any] | None,
    mime_type: str,
    filename: str,
) -> tuple[dict[str, Any], list[str]]:
    warnings: list[str] = []
    user = _context_value(context, "user", "user_id")
    user_id = getattr(user, "user_id", user) if user is not None else None
    session_id = _context_value(context, "session_id")
    ai_instance_id = _context_value(context, "ai_instance_id")

    try:
        from kait_os_main.modules.audio_manager.services.storage import StorageService as AudioStorageService

        storage = AudioStorageService()
        saved = await storage.save_audio_bytes(
            audio_bytes=audio_bytes,
            source="gemini_lyria",
            title=f"Google Lyria Audio {int(time.time() * 1000)}",
            model="lyria-3",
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
                "source": "gemini_lyria",
                "registered_by": CONNECTOR_ID,
                "registration_mode": "audio_storage_service",
            }, warnings
        warnings.append(f"AudioStorageService returned no canonical audio URL: {saved}")
    except Exception as exc:
        warnings.append(f"AudioStorageService materialization failed; saved temp descriptor-only audio: {exc}")

    try:
        temp_dir = Path(tempfile.gettempdir()) / "kait_gemini_audios"
        temp_dir.mkdir(parents=True, exist_ok=True)
        suffix = ".wav" if "wav" in mime_type else ".mp3"
        filename = filename if filename.endswith(suffix) else f"{Path(filename).stem}{suffix}"
        path = temp_dir / f"{int(time.time() * 1000)}_{filename}"
        path.write_bytes(audio_bytes)
        url = f"/api/v1/static/gemini_audios/{path.name}"
        return _descriptor_audio_asset(mime_type=mime_type, filename=path.name, local_path=str(path), url=url), warnings
    except Exception as exc:
        warnings.append(f"temp audio materialization failed: {exc}")
        return _descriptor_audio_asset(mime_type=mime_type, filename=filename), warnings


async def google_lyria_generate_music(params: dict[str, Any] | None, context: dict[str, Any] | None = None) -> dict[str, Any]:
    """Generate music with Google Lyria 3 through Gemini API generateContent."""
    normalized = merge_option_params(params)
    validation_error = _validate_request(normalized)
    if validation_error:
        return validation_error

    model = str(normalized.get("model") or DEFAULT_LYRIA_MODEL).strip()
    response_mime_type = str(normalized.get("response_mime_type") or "audio/mpeg").strip().lower()
    request_timeout_seconds = _as_int(normalized.get("request_timeout_seconds"), default=DEFAULT_REQUEST_TIMEOUT_SECONDS)
    register_asset = normalized.get("register_asset") if normalized.get("register_asset") is not None else True
    warnings: list[str] = []
    if register_asset is False:
        warnings.append("generated Lyria audio bytes must be materialized to provide audio_url; register_asset=false is treated as descriptor preference only")

    api_key = await _resolve_api_key(context)
    if not api_key:
        return _error(
            "google_lyria_generate_music",
            "auth_missing",
            "Google API key is required for Lyria generation",
            detail={"env_keys": ["GOOGLE_API_KEY", "GEMINI_API_KEY"]},
            status_code=401,
        )

    try:
        payload = await _build_request_payload(normalized, context=context)
    except Exception as exc:
        return _error(
            "google_lyria_generate_music",
            "invalid_source_shape",
            f"failed to resolve Lyria input media: {exc}",
            detail={"model": model},
        )

    url = f"{BASE_URL}/models/{model}:generateContent"
    headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(request_timeout_seconds)) as client:
            response, response_payload = await _request_json(client, url, headers=headers, payload=payload)
    except httpx.TimeoutException as exc:
        return _error(
            "google_lyria_generate_music",
            "provider_timeout",
            f"Google Lyria generateContent request timed out: {exc}",
            detail={"model": model, "request_timeout_seconds": request_timeout_seconds},
            status_code=504,
        )
    except Exception as exc:
        return _error(
            "google_lyria_generate_music",
            "runtime_unavailable",
            f"google Lyria generateContent failed before completion: {exc}",
            detail={"model": model},
            status_code=500,
        )

    if response.status_code >= 400:
        return _error(
            "google_lyria_generate_music",
            "provider_http_error",
            f"Google Lyria generateContent failed with HTTP {response.status_code}",
            detail={"model": model, "provider_response": response_payload},
            status_code=response.status_code,
        )

    text_parts, audio_parts = _extract_text_and_audio(response_payload)
    if not audio_parts:
        return _error(
            "google_lyria_generate_music",
            "provider_output_missing",
            "no audio part was returned by Google Lyria. Please check prompt safety or model availability.",
            detail={"model": model, "text_parts": text_parts[:3]},
            status_code=502,
        )

    first_audio = audio_parts[0]
    mime_type = first_audio.get("mime_type") or response_mime_type or "audio/mpeg"
    extension = "wav" if "wav" in mime_type else "mp3"
    filename = f"google-lyria-audio.{extension}"
    try:
        audio_bytes = base64.b64decode(first_audio["data"])
    except Exception as exc:
        return _error(
            "google_lyria_generate_music",
            "provider_output_invalid",
            f"Google Lyria returned invalid base64 audio data: {exc}",
            detail={"model": model, "mime_type": mime_type},
            status_code=502,
        )

    asset, ingest_warnings = await _register_audio_bytes(audio_bytes, context=context, mime_type=mime_type, filename=filename)
    asset.setdefault("model", model)
    warnings.extend(ingest_warnings)
    audio_url = str(asset.get("url") or asset.get("canonical_url") or "").strip()
    if not audio_url:
        return _error(
            "google_lyria_generate_music",
            "asset_registration_failed",
            "Google Lyria audio was generated but no retrievable audio_url could be materialized",
            detail={"model": model, "mime_type": mime_type, "warnings": warnings},
            status_code=500,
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
        "text_parts": text_parts,
    }

    data = {
        "model": model,
        "audio_url": audio_url,
        "mime_type": mime_type,
        "text_parts": text_parts,
        "lyrics": "\n".join(text_parts).strip() or None,
        "assets": [asset],
        "studio_segments": [studio_segment],
        "image_count": len(_collect_image_sources(normalized)),
    }
    if normalized.get("duration_seconds") not in (None, ""):
        data["duration_seconds"] = _as_int(normalized.get("duration_seconds"), default=30)

    return _success(
        "google_lyria_generate_music",
        data,
        summary=f"generated high-fidelity stereo audio via Google Lyria ({model})",
        warnings=warnings if warnings else None,
    )
