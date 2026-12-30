from __future__ import annotations

import asyncio
import base64
import logging
import time
from pathlib import Path
from typing import Any

import httpx

from kait_os_main.config.loaders.env_integration import env_resolver
from kait_os_main.tools.handlers.common.google_auth import resolve_google_api_key
from kait_os_main.tools.handlers.common.handler_io import (
    merge_option_params,
    tool_error as _error,
    tool_success as _success,
)

from kait_os_main.services.assets import get_assets_service
from kait_os_main.services.assets.service import AssetsService
from kait_os_main.services.assets.source_resolver import resolve_source

logger = logging.getLogger(__name__)

CONNECTOR_ID = "google"
TOKEN_ENV = "GOOGLE_API_KEY"
DEFAULT_MODEL = "veo-3.1-fast-generate-preview"
BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_POLL_INTERVAL_SECONDS = 10
DEFAULT_MAX_WAIT_SECONDS = 360
DEFAULT_VEO_3_DURATION_SECONDS = 4
DEFAULT_VEO_2_DURATION_SECONDS = 5

VEO_31_MODELS = {
    "veo-3.1-generate-preview",
    "veo-3.1-fast-generate-preview",
    "veo-3.1-lite-generate-preview",
}
VEO_30_MODELS = {
    "veo-3.0-generate-001",
    "veo-3.0-fast-generate-001",
}
VEO_2_MODELS = {"veo-2.0-generate-001"}
SUPPORTED_MODELS = VEO_31_MODELS | VEO_30_MODELS | VEO_2_MODELS


def _coerce_bool(value: Any, *, default: bool = False) -> bool:
    if value in (None, ""):
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def _as_int(value: Any, *, default: int) -> int:
    if value in (None, ""):
        return default
    try:
        return int(value)
    except Exception:
        return default


async def _resolve_api_key(context: dict[str, Any] | None) -> str | None:
    return await resolve_google_api_key(
        context,
        env_resolver=env_resolver,
        logger=logger,
        log_prefix="GoogleVeo",
        connector_id=CONNECTOR_ID,
        token_env=TOKEN_ENV,
    )


def _ensure_list(value: Any) -> list[Any]:
    if value in (None, ""):
        return []
    if isinstance(value, list):
        return [item for item in value if item not in (None, "")]
    return [value]


def _has_media_input(normalized: dict[str, Any], *, key: str) -> bool:
    return bool(_ensure_list(normalized.get(key)))


def _default_duration_seconds_for_model(model: str) -> int:
    return DEFAULT_VEO_2_DURATION_SECONDS if model in VEO_2_MODELS else DEFAULT_VEO_3_DURATION_SECONDS


def _validate_request(normalized: dict[str, Any]) -> dict[str, Any] | None:
    prompt = str(normalized.get("prompt") or "").strip()
    if not prompt:
        return _error("veo_generate_video", "invalid_source_shape", "prompt is required", detail={"field": "prompt"})

    model = str(normalized.get("model") or DEFAULT_MODEL).strip()
    if model not in SUPPORTED_MODELS:
        return _error(
            "veo_generate_video",
            "invalid_model",
            f"unsupported Veo model: {model}",
            detail={"model": model, "supported_models": sorted(SUPPORTED_MODELS)},
        )

    aspect_ratio = str(normalized.get("aspect_ratio") or "16:9").strip()
    if aspect_ratio not in {"16:9", "9:16"}:
        return _error("veo_generate_video", "invalid_generation_config", "aspect_ratio must be 16:9 or 9:16", detail={"aspect_ratio": aspect_ratio})

    resolution = str(normalized.get("resolution") or "720p").strip().lower()
    if resolution not in {"720p", "1080p", "4k"}:
        return _error("veo_generate_video", "invalid_generation_config", "resolution must be 720p, 1080p, or 4k", detail={"resolution": resolution})

    duration = _as_int(normalized.get("duration_seconds"), default=_default_duration_seconds_for_model(model))
    if model in VEO_2_MODELS:
        allowed_durations = {5, 6, 8}
    else:
        allowed_durations = {4, 6, 8}
    if duration not in allowed_durations:
        return _error(
            "veo_generate_video",
            "invalid_generation_config",
            f"duration_seconds must be one of {sorted(allowed_durations)} for {model}",
            detail={"model": model, "duration_seconds": duration},
        )

    has_image_input = _has_media_input(normalized, key="image") or _has_media_input(normalized, key="input_image")
    has_reference_images = _has_media_input(normalized, key="reference_images") or _has_media_input(normalized, key="reference_filenames")
    has_last_frame = _has_media_input(normalized, key="last_frame") or _has_media_input(normalized, key="last_frame_image")
    has_video_extension = _has_media_input(normalized, key="video") or _has_media_input(normalized, key="video_url")
    has_visual_media = has_image_input or has_last_frame or has_reference_images

    if resolution in {"1080p", "4k"} and duration != 8:
        return _error(
            "veo_generate_video",
            "invalid_generation_config",
            "1080p and 4k generation require duration_seconds=8",
            detail={"resolution": resolution, "duration_seconds": duration},
        )
    if resolution == "4k" and model == "veo-3.1-lite-generate-preview":
        return _error(
            "veo_generate_video",
            "invalid_generation_config",
            "4k resolution is not available for Veo 3.1 Lite",
            detail={"model": model, "resolution": resolution},
        )
    if resolution == "4k" and model in VEO_2_MODELS:
        return _error(
            "veo_generate_video",
            "invalid_generation_config",
            "Veo 2 supports 720p only",
            detail={"model": model, "resolution": resolution},
        )
    if model in VEO_2_MODELS and resolution != "720p":
        return _error(
            "veo_generate_video",
            "invalid_generation_config",
            "Veo 2 supports 720p only",
            detail={"model": model, "resolution": resolution},
        )
    if has_reference_images:
        if model not in {"veo-3.1-generate-preview", "veo-3.1-fast-generate-preview"}:
            return _error(
                "veo_generate_video",
                "invalid_generation_config",
                "reference images are supported only for Veo 3.1 and Veo 3.1 Fast models",
                detail={"model": model},
            )
        reference_count = len(_ensure_list(normalized.get("reference_images")) or _ensure_list(normalized.get("reference_filenames")))
        if reference_count > 3:
            return _error(
                "veo_generate_video",
                "invalid_generation_config",
                "reference_images accepts at most 3 images",
                detail={"reference_image_count": reference_count},
            )
        if duration != 8:
            return _error(
                "veo_generate_video",
                "invalid_generation_config",
                "reference image generation requires duration_seconds=8",
                detail={"duration_seconds": duration},
            )
    if has_video_extension:
        if model == "veo-3.1-lite-generate-preview" or model in VEO_2_MODELS or model in VEO_30_MODELS:
            return _error(
                "veo_generate_video",
                "invalid_generation_config",
                "video extension is supported only for Veo 3.1 and Veo 3.1 Fast models",
                detail={"model": model},
            )
        if resolution != "720p":
            return _error(
                "veo_generate_video",
                "invalid_generation_config",
                "video extension is limited to 720p",
                detail={"resolution": resolution},
            )
        if duration != 8:
            return _error(
                "veo_generate_video",
                "invalid_generation_config",
                "video extension requires duration_seconds=8",
                detail={"duration_seconds": duration},
            )

    number_of_videos = _as_int(normalized.get("number_of_videos"), default=1)
    max_videos = 2 if model in VEO_2_MODELS else 1
    if number_of_videos < 1 or number_of_videos > max_videos:
        return _error(
            "veo_generate_video",
            "invalid_generation_config",
            f"number_of_videos must be between 1 and {max_videos} for {model}",
            detail={"model": model, "number_of_videos": number_of_videos},
        )

    if has_last_frame and not has_image_input:
        return _error(
            "veo_generate_video",
            "invalid_generation_config",
            "last_frame requires a first image/input_image",
            detail={"field": "last_frame"},
        )

    person_generation = str(
        normalized.get("person_generation")
        or ("allow_adult" if has_visual_media else "allow_all")
    ).strip()
    if model in (VEO_31_MODELS | VEO_30_MODELS):
        allowed_person_values = {"allow_adult"} if has_visual_media else {"allow_all"}
    else:
        allowed_person_values = {"allow_adult", "dont_allow"} if has_visual_media else {"allow_all", "allow_adult", "dont_allow"}
    if person_generation not in allowed_person_values:
        return _error(
            "veo_generate_video",
            "invalid_generation_config",
            f"person_generation must be one of {sorted(allowed_person_values)} for this model/input mode",
            detail={
                "model": model,
                "person_generation": person_generation,
                "allowed_values": sorted(allowed_person_values),
                "input_mode": "visual_media" if has_visual_media else ("extension" if has_video_extension else "text"),
            },
        )

    return None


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


async def _inline_media(source: Any, *, context: dict[str, Any] | None, expected_prefix: str) -> dict[str, Any]:
    value, kind = _source_value_and_kind(source)
    if not value or not kind:
        raise ValueError("media source must be a non-empty string or source descriptor")
    resolved = await resolve_source(source_kind=kind, source_value=value, context=context)
    mime_type = str(resolved.mime_type or "").lower()
    if expected_prefix and not mime_type.startswith(expected_prefix):
        raise ValueError(f"media source must resolve to {expected_prefix}*, got {mime_type or '<unknown>'}")
    return {
        "inlineData": {
            "mimeType": mime_type or ("image/png" if expected_prefix == "image/" else "video/mp4"),
            "data": base64.b64encode(resolved.payload_bytes).decode("utf-8"),
        }
    }


async def _build_request_payload(normalized: dict[str, Any], *, context: dict[str, Any] | None) -> dict[str, Any]:
    prompt = str(normalized.get("prompt") or "").strip()
    model = str(normalized.get("model") or DEFAULT_MODEL).strip()
    resolution = str(normalized.get("resolution") or "720p").strip().lower()
    duration = _as_int(normalized.get("duration_seconds"), default=_default_duration_seconds_for_model(model))
    number_of_videos = _as_int(normalized.get("number_of_videos"), default=1)
    has_visual_media = any(
        _has_media_input(normalized, key=key)
        for key in ("image", "input_image", "last_frame", "last_frame_image", "reference_images", "reference_filenames")
    )

    instance: dict[str, Any] = {"prompt": prompt}
    image_sources = _ensure_list(normalized.get("image")) or _ensure_list(normalized.get("input_image"))
    if image_sources:
        instance["image"] = await _inline_media(image_sources[0], context=context, expected_prefix="image/")

    last_frame_sources = _ensure_list(normalized.get("last_frame")) or _ensure_list(normalized.get("last_frame_image"))
    if last_frame_sources:
        instance["lastFrame"] = await _inline_media(last_frame_sources[0], context=context, expected_prefix="image/")

    reference_sources = _ensure_list(normalized.get("reference_images")) or _ensure_list(normalized.get("reference_filenames"))
    if reference_sources:
        instance["referenceImages"] = [
            {"image": await _inline_media(source, context=context, expected_prefix="image/"), "referenceType": "asset"}
            for source in reference_sources[:3]
        ]

    video_sources = _ensure_list(normalized.get("video")) or _ensure_list(normalized.get("video_url"))
    if video_sources:
        instance["video"] = await _inline_media(video_sources[0], context=context, expected_prefix="video/")

    parameters: dict[str, Any] = {
        "aspectRatio": str(normalized.get("aspect_ratio") or "16:9").strip(),
        "durationSeconds": duration,
        "personGeneration": str(normalized.get("person_generation") or ("allow_adult" if has_visual_media else "allow_all")).strip(),
    }
    if model not in VEO_2_MODELS:
        parameters["resolution"] = resolution
    if normalized.get("negative_prompt") not in (None, ""):
        parameters["negativePrompt"] = str(normalized.get("negative_prompt"))
    if normalized.get("seed") not in (None, "") and model not in VEO_2_MODELS:
        parameters["seed"] = _as_int(normalized.get("seed"), default=0)
    if model in VEO_2_MODELS and number_of_videos > 1:
        parameters["numberOfVideos"] = number_of_videos

    return {"instances": [instance], "parameters": parameters}


def _provider_error_code(status_code: int, payload: Any) -> str:
    message = ""
    status = ""
    if isinstance(payload, dict):
        error = payload.get("error") if isinstance(payload.get("error"), dict) else payload
        message = str(error.get("message") or "") if isinstance(error, dict) else ""
        status = str(error.get("status") or "") if isinstance(error, dict) else ""
    lowered = f"{status} {message}".lower()
    if status_code in {401, 403} or "api key" in lowered or "permission" in lowered:
        return "provider_auth_or_permission_failed"
    if "quota" in lowered or "resource_exhausted" in lowered:
        return "quota_exhausted"
    if "paid" in lowered or "billing" in lowered or "plan" in lowered:
        return "provider_entitlement_required"
    if status_code == 429:
        return "quota_exhausted"
    if status_code == 400:
        return "invalid_generation_config"
    return "provider_request_failed"


def _safe_error_detail(payload: Any, *, model: str, status_code: int) -> dict[str, Any]:
    detail: dict[str, Any] = {"provider": "google", "model": model, "status_code": status_code}
    if isinstance(payload, dict):
        error = payload.get("error") if isinstance(payload.get("error"), dict) else payload
        if isinstance(error, dict):
            for key in ("code", "status", "message"):
                if key in error:
                    detail[key] = error[key]
            details = error.get("details")
            if isinstance(details, list):
                detail["details"] = details[:3]
    return detail


async def _request_json(client: httpx.AsyncClient, method: str, url: str, *, headers: dict[str, str], json_body: dict[str, Any] | None = None) -> tuple[httpx.Response, Any]:
    response = await client.request(method, url, headers=headers, json=json_body)
    try:
        payload = response.json()
    except Exception:
        payload = {"text": response.text[:1000]}
    return response, payload


def _extract_video_uri(operation_payload: Any) -> str | None:
    if not isinstance(operation_payload, dict):
        return None
    response = operation_payload.get("response")
    if not isinstance(response, dict):
        return None
    generate_response = response.get("generateVideoResponse")
    if not isinstance(generate_response, dict):
        return None
    samples = generate_response.get("generatedSamples")
    if not isinstance(samples, list) or not samples:
        return None
    first = samples[0]
    if not isinstance(first, dict):
        return None
    video = first.get("video")
    if isinstance(video, dict):
        uri = video.get("uri") or video.get("url")
        if isinstance(uri, str) and uri.strip():
            return uri.strip()
    return None


async def _poll_operation(
    client: httpx.AsyncClient,
    *,
    operation_name: str,
    headers: dict[str, str],
    poll_interval_seconds: int,
    max_wait_seconds: int,
) -> dict[str, Any]:
    deadline = time.monotonic() + max_wait_seconds
    poll_url = f"{BASE_URL}/{operation_name}"
    last_payload: Any = None
    attempts = 0
    while time.monotonic() < deadline:
        attempts += 1
        response, payload = await _request_json(client, "GET", poll_url, headers=headers)
        last_payload = payload
        if response.status_code >= 400:
            raise _ProviderHttpError(response.status_code, payload)
        if isinstance(payload, dict) and payload.get("done") is True:
            if isinstance(payload.get("error"), dict):
                raise _ProviderOperationError(payload["error"], attempts=attempts)
            payload["_poll_attempts"] = attempts
            return payload
        await asyncio.sleep(poll_interval_seconds)
    raise _ProviderTimeoutError(max_wait_seconds=max_wait_seconds, last_payload=last_payload)


class _ProviderHttpError(Exception):
    def __init__(self, status_code: int, payload: Any) -> None:
        super().__init__(f"Google Veo request failed with HTTP {status_code}")
        self.status_code = status_code
        self.payload = payload


class _ProviderOperationError(Exception):
    def __init__(self, payload: Any, *, attempts: int) -> None:
        super().__init__("Google Veo operation failed")
        self.payload = payload
        self.attempts = attempts


class _ProviderTimeoutError(Exception):
    def __init__(self, *, max_wait_seconds: int, last_payload: Any) -> None:
        super().__init__(f"Google Veo operation did not complete within {max_wait_seconds}s")
        self.max_wait_seconds = max_wait_seconds
        self.last_payload = last_payload


def _remote_video_asset(video_url: str, *, filename: str = "google-veo-video.mp4") -> dict[str, Any]:
    return {
        "asset_kind": "video",
        "reference_kind": "remote_url",
        "mime_type": "video/mp4",
        "filename": filename,
        "canonical_url": video_url,
        "source_url": video_url,
        "registered_by": CONNECTOR_ID,
        "registration_mode": "descriptor_only",
    }


async def _register_video_bytes(
    video_bytes: bytes,
    *,
    context: dict[str, Any] | None,
    filename: str,
    fallback_url: str,
) -> tuple[dict[str, Any], list[str]]:
    warnings: list[str] = []
    try:
        data_url = f"data:video/mp4;base64,{base64.b64encode(video_bytes).decode('utf-8')}"
        ingested = await get_assets_service().ingest(
            {"action": "ingest", "source": {"kind": "data_url", "value": data_url}},
            context=context,
        )
        asset = ingested.get("asset") if isinstance(ingested, dict) else None
        if isinstance(asset, dict):
            asset.setdefault("filename", filename)
            asset.setdefault("mime_type", "video/mp4")
            asset.setdefault("registered_by", CONNECTOR_ID)
            asset.setdefault("registration_mode", "assets_service")
            return asset, warnings
        warnings.append(f"assets service returned no canonical video asset: {ingested}")
    except Exception as exc:
        warnings.append(f"asset registration via AssetsService failed; returned descriptor-only asset: {exc}")
    return _remote_video_asset(fallback_url, filename=filename), warnings


async def _download_video(client: httpx.AsyncClient, video_uri: str, *, headers: dict[str, str]) -> bytes:
    response = await client.get(video_uri, headers=headers, follow_redirects=True)
    if response.status_code >= 400:
        try:
            payload = response.json()
        except Exception:
            payload = {"text": response.text[:1000]}
        raise _ProviderHttpError(response.status_code, payload)
    return response.content


async def veo_generate_video(params: dict[str, Any] | None, context: dict[str, Any] | None = None) -> dict[str, Any]:
    """Generate a video with Google Veo through Gemini API predictLongRunning."""
    normalized = merge_option_params(params)
    validation_error = _validate_request(normalized)
    if validation_error:
        return validation_error

    model = str(normalized.get("model") or DEFAULT_MODEL).strip()
    prompt = str(normalized.get("prompt") or "").strip()
    register_asset = _coerce_bool(normalized.get("register_asset"), default=True)
    poll_interval_seconds = _as_int(normalized.get("poll_interval_seconds"), default=DEFAULT_POLL_INTERVAL_SECONDS)
    max_wait_seconds = _as_int(normalized.get("max_wait_seconds"), default=DEFAULT_MAX_WAIT_SECONDS)
    poll_interval_seconds = max(1, min(poll_interval_seconds, 60))
    max_wait_seconds = max(1, min(max_wait_seconds, 1800))

    api_key = await _resolve_api_key(context)
    if not api_key:
        return _error(
            "veo_generate_video",
            "provider_auth_missing",
            "GOOGLE_API_KEY or GEMINI_API_KEY is required for Veo generation",
            detail={"provider": "google", "model": model, "env_keys": ["GOOGLE_API_KEY", "GEMINI_API_KEY"]},
            status_code=401,
        )

    headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
    try:
        request_payload = await _build_request_payload(normalized, context=context)
    except Exception as exc:
        return _error(
            "veo_generate_video",
            "invalid_source_shape",
            f"failed to resolve Veo media input: {exc}",
            detail={"provider": "google", "model": model},
            status_code=400,
        )
    request_url = f"{BASE_URL}/models/{model}:predictLongRunning"

    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=20.0)) as client:
            start_response, start_payload = await _request_json(client, "POST", request_url, headers=headers, json_body=request_payload)
            if start_response.status_code >= 400:
                code = _provider_error_code(start_response.status_code, start_payload)
                return _error(
                    "veo_generate_video",
                    code,
                    f"google Veo predictLongRunning failed: {_safe_error_detail(start_payload, model=model, status_code=start_response.status_code).get('message') or start_response.text[:500]}",
                    detail=_safe_error_detail(start_payload, model=model, status_code=start_response.status_code),
                    status_code=start_response.status_code,
                )
            operation_name = str((start_payload or {}).get("name") or "").strip() if isinstance(start_payload, dict) else ""
            if not operation_name:
                return _error(
                    "veo_generate_video",
                    "operation_missing",
                    "Google Veo did not return an operation name",
                    detail={"model": model, "response_keys": sorted(start_payload.keys()) if isinstance(start_payload, dict) else []},
                    status_code=502,
                )
            operation_payload = await _poll_operation(
                client,
                operation_name=operation_name,
                headers=headers,
                poll_interval_seconds=poll_interval_seconds,
                max_wait_seconds=max_wait_seconds,
            )
            video_uri = _extract_video_uri(operation_payload)
            if not video_uri:
                return _error(
                    "veo_generate_video",
                    "provider_output_missing",
                    "Google Veo operation completed without a generated video URI",
                    detail={"model": model, "operation_name": operation_name, "response_keys": sorted(operation_payload.keys())},
                    status_code=502,
                )
            warnings: list[str] = []
            asset = _remote_video_asset(video_uri)
            video_url = video_uri
            if register_asset:
                try:
                    video_bytes = await _download_video(client, video_uri, headers={"x-goog-api-key": api_key})
                    asset, ingest_warnings = await _register_video_bytes(
                        video_bytes,
                        context=context,
                        filename="google-veo-video.mp4",
                        fallback_url=video_uri,
                    )
                    warnings.extend(ingest_warnings)
                    video_url = str(asset.get("url") or asset.get("canonical_url") or video_uri)
                    if not video_url:
                        video_url = video_uri
                except Exception as exc:
                    warnings.append(f"video download/materialization failed; returned temporary provider URI: {exc}")
                    asset = _remote_video_asset(video_uri)
                    video_url = video_uri
    except _ProviderHttpError as exc:
        code = _provider_error_code(exc.status_code, exc.payload)
        return _error(
            "veo_generate_video",
            code,
            f"google Veo request failed: {_safe_error_detail(exc.payload, model=model, status_code=exc.status_code).get('message') or exc}",
            detail=_safe_error_detail(exc.payload, model=model, status_code=exc.status_code),
            status_code=exc.status_code,
        )
    except _ProviderOperationError as exc:
        detail = {"provider": "google", "model": model, "attempts": exc.attempts}
        if isinstance(exc.payload, dict):
            detail.update({key: exc.payload.get(key) for key in ("code", "status", "message") if key in exc.payload})
        return _error(
            "veo_generate_video",
            "operation_failed",
            f"Google Veo operation failed: {detail.get('message') or 'operation returned error'}",
            detail=detail,
            status_code=502,
        )
    except _ProviderTimeoutError as exc:
        return _error(
            "veo_generate_video",
            "operation_timeout",
            str(exc),
            detail={"provider": "google", "model": model, "max_wait_seconds": exc.max_wait_seconds},
            status_code=504,
        )
    except httpx.TimeoutException as exc:
        return _error(
            "veo_generate_video",
            "provider_timeout",
            f"Google Veo HTTP request timed out: {exc}",
            detail={"provider": "google", "model": model},
            status_code=504,
        )
    except Exception as exc:
        return _error(
            "veo_generate_video",
            "runtime_unavailable",
            f"Google Veo generation failed before completion: {exc}",
            detail={"provider": "google", "model": model},
            status_code=500,
        )

    studio_segment = {
        "type": "video_generation",
        "origin": CONNECTOR_ID,
        "mime_type": asset.get("mime_type") or "video/mp4",
        "url": video_url,
        "video_url": video_url,
        "asset_id": asset.get("asset_id"),
        "filename": asset.get("filename") or "google-veo-video.mp4",
    }
    data = {
        "model": model,
        "prompt": prompt,
        "video_url": video_url,
        "provider_video_uri": video_uri,
        "assets": [asset],
        "studio_segments": [studio_segment],
        "duration_seconds": _as_int(normalized.get("duration_seconds"), default=_default_duration_seconds_for_model(model)),
        "resolution": str(normalized.get("resolution") or "720p").strip().lower(),
        "aspect_ratio": str(normalized.get("aspect_ratio") or "16:9").strip(),
    }
    return _success(
        "veo_generate_video",
        data,
        summary=f"generated video via Google Veo ({model})",
        warnings=warnings if warnings else None,
    )
