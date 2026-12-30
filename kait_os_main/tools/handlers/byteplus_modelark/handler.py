from __future__ import annotations

import asyncio
import logging
import os
import time
from pathlib import Path
from typing import Any

import httpx

from kait_os_main.config.loaders.env_integration import env_resolver
from kait_os_main.tools.handlers.common.image_provider_io import (
    asset_url as _asset_url,
    coerce_user_uuid as _coerce_user_uuid,
    dedupe_strings as _dedupe_strings,
    json_auth_headers as _json_headers,
    normalize_image_provider_params as _normalize_params,
    public_asset_descriptor as _public_asset_descriptor,
)
from kait_os_main.tools.handlers.common.handler_io import (
    context_value as _context_value,
    tool_error as _error,
    tool_success as _success,
)
from kait_os_main.services.assets import get_assets_service

CONNECTOR_ID = "byteplus_modelark"
DEFAULT_BASE_URL = "https://ark.ap-southeast.bytepluses.com"
DEFAULT_MODEL = "dreamina-seedance-2-0-260128"
TASKS_PATH = "/api/v3/contents/generations/tasks"
IMAGE_GENERATIONS_PATH = "/api/v3/images/generations"
DEFAULT_IMAGE_MODEL = "seedream-5-0-260128"
TOKEN_ENV = "BYTEPLUS_MODELARK_API_KEY"

TERMINAL_SUCCESS_STATUSES = {"succeeded", "success", "completed", "done"}
TERMINAL_FAILURE_STATUSES = {"failed", "error", "expired", "cancelled", "canceled"}
POLL_INTERVAL_SECONDS_MIN = 1.0
POLL_INTERVAL_SECONDS_MAX = 60.0
MAX_WAIT_SECONDS_MIN = 1.0
MAX_WAIT_SECONDS_MAX = 7200.0
logger = logging.getLogger(__name__)


def _coerce_bool(value: Any, *, default: bool | None = None) -> bool | None:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"1", "true", "yes", "on"}:
            return True
        if lowered in {"0", "false", "no", "off"}:
            return False
    return bool(value)


def _number_in_range(
    params: dict[str, Any],
    field: str,
    *,
    default: float,
    minimum: float,
    maximum: float,
) -> float:
    if field not in params:
        return default
    value = params.get(field)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be a number between {minimum:g} and {maximum:g}")
    normalized = float(value)
    if not minimum <= normalized <= maximum:
        raise ValueError(f"{field} must be a number between {minimum:g} and {maximum:g}")
    return normalized


async def _resolve_api_key(context: dict[str, Any] | None) -> str | None:
    db = _context_value(context, "db")
    user_id = _coerce_user_uuid(_context_value(context, "user", "user_id"))
    if db is not None and user_id is not None:
        try:
            from kait_os_main.services.connector_handlers import connector_registry

            token = await connector_registry.get_runtime_access_token(
                db=db,
                user_id=user_id,
                connector_id=CONNECTOR_ID,
                requested_env_key=TOKEN_ENV,
            )
            if token:
                return str(token)
        except Exception:
            pass

    try:
        token = await env_resolver.get(key=TOKEN_ENV, user_id=user_id, db=db)
        if token:
            return str(token)
    except Exception:
        pass

    token = os.environ.get(TOKEN_ENV)
    return token.strip() if token else None


def _base_url(params: dict[str, Any]) -> str:
    raw = str(params.get("base_url") or DEFAULT_BASE_URL).strip().rstrip("/")
    if not raw.startswith(("https://", "http://")):
        return DEFAULT_BASE_URL
    return raw


def _task_url(params: dict[str, Any], task_id: str | None = None) -> str:
    base = _base_url(params)
    if task_id:
        return f"{base}{TASKS_PATH}/{task_id}"
    return f"{base}{TASKS_PATH}"


def _image_generation_url(params: dict[str, Any]) -> str:
    return f"{_base_url(params)}{IMAGE_GENERATIONS_PATH}"


def _validate_media_url(value: Any, *, field: str) -> str:
    url = str(value or "").strip()
    if not url:
        raise ValueError(f"{field} is required")
    if url.startswith(("http://", "https://", "data:", "/files/", "/api/v1/", "assets://")):
        return url
    raise ValueError(f"{field} must be an http(s), data URL, assets:// URI, or KAIT asset/file URL")


def _copy_if_present(target: dict[str, Any], params: dict[str, Any], *fields: str) -> None:
    for field in fields:
        if field in params and params[field] not in (None, ""):
            target[field] = params[field]


async def _provision_if_kait_reference(url: str, *, context: dict[str, Any] | None, target_type: str) -> str:
    if not url.startswith(("/files/", "/api/v1/", "assets://")):
        return url
    try:
        provisioned = await get_assets_service().provision(
            {
                "action": "provision",
                "source": url,
                "delivery": "signed_url",
                "consumer": CONNECTOR_ID,
                "expires_in_seconds": 3600,
            },
            context=context,
        )
    except Exception as exc:
        raise ValueError(f"Unable to provision {target_type} for BytePlus ModelArk: {exc}") from exc
    candidate = _find_first_url(provisioned)
    if not candidate:
        raise ValueError(f"Asset provision did not return a URL for {target_type}")
    return candidate


def _ensure_list(value: Any) -> list[Any]:
    if value in (None, ""):
        return []
    if isinstance(value, list):
        return value
    return [value]


async def _append_image_content(
    content: list[dict[str, Any]],
    value: Any,
    *,
    role: str,
    field: str,
    context: dict[str, Any] | None,
) -> None:
    image_url = _validate_media_url(value, field=field)
    image_url = await _provision_if_kait_reference(image_url, context=context, target_type=field)
    item: dict[str, Any] = {"type": "image_url", "image_url": {"url": image_url}}
    if role:
        item["role"] = role
    content.append(item)


async def _append_video_content(
    content: list[dict[str, Any]],
    value: Any,
    *,
    context: dict[str, Any] | None,
) -> None:
    video_url = _validate_media_url(value, field="reference_video_urls")
    video_url = await _provision_if_kait_reference(video_url, context=context, target_type="reference_video_urls")
    content.append({"type": "video_url", "video_url": {"url": video_url}, "role": "reference_video"})


async def _append_audio_content(
    content: list[dict[str, Any]],
    value: Any,
    *,
    context: dict[str, Any] | None,
) -> None:
    audio_url = _validate_media_url(value, field="reference_audio_urls")
    audio_url = await _provision_if_kait_reference(audio_url, context=context, target_type="reference_audio_urls")
    content.append({"type": "audio_url", "audio_url": {"url": audio_url}, "role": "reference_audio"})


async def _build_content(params: dict[str, Any], *, context: dict[str, Any] | None) -> list[dict[str, Any]]:
    explicit_content = params.get("content")
    if isinstance(explicit_content, list) and explicit_content:
        return explicit_content

    prompt = str(params.get("prompt") or "").strip()
    content: list[dict[str, Any]] = []
    if prompt:
        content.append({"type": "text", "text": prompt})

    first_frame = params.get("first_frame_image_url") or params.get("image_url")
    if first_frame:
        await _append_image_content(
            content,
            first_frame,
            role="first_frame",
            field="first_frame_image_url",
            context=context,
        )

    last_frame = params.get("last_frame_image_url")
    if last_frame:
        await _append_image_content(
            content,
            last_frame,
            role="last_frame",
            field="last_frame_image_url",
            context=context,
        )

    for index, image_url in enumerate(_ensure_list(params.get("reference_image_urls")), start=1):
        await _append_image_content(
            content,
            image_url,
            role="reference_image",
            field=f"reference_image_urls[{index}]",
            context=context,
        )

    reference_videos = _ensure_list(params.get("reference_video_urls"))
    for video_url in reference_videos:
        await _append_video_content(content, video_url, context=context)

    reference_audios = _ensure_list(params.get("reference_audio_urls"))
    for audio_url in reference_audios:
        await _append_audio_content(content, audio_url, context=context)

    if reference_audios and not (first_frame or last_frame or params.get("reference_image_urls") or reference_videos):
        raise ValueError("reference_audio_urls cannot be used alone; include at least one image or reference video")

    if not content:
        raise ValueError("Either prompt or first_frame_image_url/image_url/reference media/content is required")
    return content


async def _build_create_payload(params: dict[str, Any], *, context: dict[str, Any] | None) -> dict[str, Any]:
    model = str(params.get("model") or DEFAULT_MODEL).strip()
    if not model:
        raise ValueError("model is required")
    payload: dict[str, Any] = {
        "model": model,
        "content": await _build_content(params, context=context),
    }
    _copy_if_present(
        payload,
        params,
        "callback_url",
        "return_last_frame",
        "service_tier",
        "execution_expires_after",
        "generate_audio",
        "draft",
        "safety_identifier",
        "resolution",
        "ratio",
        "duration",
        "frames",
        "seed",
        "camera_fixed",
        "watermark",
    )
    return payload


async def _http_json(
    *,
    method: str,
    url: str,
    api_key: str,
    json_payload: dict[str, Any] | None = None,
    timeout_seconds: float = 60.0,
) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=httpx.Timeout(timeout_seconds)) as client:
        response = await client.request(method=method, url=url, headers=_json_headers(api_key), json=json_payload)
    try:
        data = response.json()
    except Exception:
        data = {"raw": response.text}
    if response.status_code >= 400:
        raise RuntimeError(f"BytePlus ModelArk HTTP {response.status_code}: {data}")
    if isinstance(data, dict) and data.get("error"):
        raise RuntimeError(f"BytePlus ModelArk API error: {data.get('error')}")
    return data if isinstance(data, dict) else {"result": data}


def _find_task_id(payload: Any) -> str | None:
    if isinstance(payload, dict):
        for key in ("id", "task_id", "taskId"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        for key in ("data", "result", "task"):
            nested = _find_task_id(payload.get(key))
            if nested:
                return nested
        for value in payload.values():
            nested = _find_task_id(value)
            if nested:
                return nested
    if isinstance(payload, list):
        for item in payload:
            nested = _find_task_id(item)
            if nested:
                return nested
    return None


def _find_status(payload: Any) -> str | None:
    if isinstance(payload, dict):
        for key in ("status", "task_status", "state"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip().lower()
        for key in ("data", "result", "task"):
            nested = _find_status(payload.get(key))
            if nested:
                return nested
        for value in payload.values():
            nested = _find_status(value)
            if nested:
                return nested
    if isinstance(payload, list):
        for item in payload:
            nested = _find_status(item)
            if nested:
                return nested
    return None


def _find_first_url(payload: Any) -> str | None:
    if isinstance(payload, str) and payload.strip().startswith(("http://", "https://", "/files/", "/api/v1/")):
        return payload.strip()
    if isinstance(payload, dict):
        for key in ("video_url", "url", "file_url", "canonical_url", "download_url"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
            if isinstance(value, dict):
                nested = _find_first_url(value)
                if nested:
                    return nested
        for key in ("video", "videos", "output", "outputs", "result", "data", "content", "task_result"):
            nested = _find_first_url(payload.get(key))
            if nested:
                return nested
        for value in payload.values():
            nested = _find_first_url(value)
            if nested:
                return nested
    if isinstance(payload, list):
        for item in payload:
            nested = _find_first_url(item)
            if nested:
                return nested
    return None


def _remote_asset_descriptor(video_url: str) -> dict[str, Any]:
    filename = Path(video_url.split("?", 1)[0]).name or "byteplus-modelark-video.mp4"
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


async def _register_video_url(video_url: str, *, context: dict[str, Any] | None, persist_mode: str = "reference_only") -> tuple[dict[str, Any], list[str]]:
    del persist_mode
    warnings: list[str] = []
    try:
        ingested = await get_assets_service().ingest(
            {
                "action": "ingest",
                "source": {"kind": "http_url", "value": video_url},
            },
            context=context,
        )
        asset = ingested.get("asset") if isinstance(ingested, dict) else None
        if isinstance(asset, dict):
            asset.setdefault("canonical_url", video_url)
            asset.setdefault("source_url", video_url)
            asset.setdefault("registered_by", CONNECTOR_ID)
            asset.setdefault("registration_mode", "assets_service")
            return asset, warnings
    except Exception as exc:
        warnings.append(f"asset registration via AssetsService failed; returned descriptor-only asset: {exc}")
    return _remote_asset_descriptor(video_url), warnings


def _remote_image_descriptor(image_url: str) -> dict[str, Any]:
    filename = Path(image_url.split("?", 1)[0]).name or "byteplus-modelark-image.png"
    return {
        "asset_kind": "image",
        "reference_kind": "remote_url",
        "mime_type": "image/png",
        "filename": filename,
        "canonical_url": image_url,
        "source_url": image_url,
        "registered_by": CONNECTOR_ID,
        "registration_mode": "descriptor_only",
    }


async def _register_image_url(image_url: str, *, context: dict[str, Any] | None, persist_mode: str = "reference_only") -> tuple[dict[str, Any], list[str]]:
    del persist_mode
    warnings: list[str] = []
    try:
        ingested = await get_assets_service().ingest(
            {
                "action": "ingest",
                "source": {"kind": "http_url", "value": image_url},
            },
            context=context,
        )
        asset = ingested.get("asset") if isinstance(ingested, dict) else None
        if isinstance(asset, dict):
            asset.setdefault("canonical_url", image_url)
            asset.setdefault("source_url", image_url)
            asset.setdefault("registered_by", CONNECTOR_ID)
            asset.setdefault("registration_mode", "assets_service")
            return asset, warnings
    except Exception as exc:
        warnings.append(f"asset registration via AssetsService failed; returned descriptor-only asset: {exc}")
    return _remote_image_descriptor(image_url), warnings


def _image_input_values(params: dict[str, Any]) -> list[Any]:
    for key in ("image", "images", "image_urls", "reference_image_urls"):
        value = params.get(key)
        if value not in (None, ""):
            return _ensure_list(value)
    value = params.get("input_image") or params.get("first_image_url")
    return _ensure_list(value)


async def _build_image_payload(params: dict[str, Any], *, context: dict[str, Any] | None) -> dict[str, Any]:
    model = str(params.get("model") or DEFAULT_IMAGE_MODEL).strip()
    prompt = str(params.get("prompt") or "").strip()
    if not model:
        raise ValueError("model is required")
    if not prompt:
        raise ValueError("prompt is required")

    payload: dict[str, Any] = {"model": model, "prompt": prompt}
    images: list[str] = []
    for index, value in enumerate(_image_input_values(params), start=1):
        image_url = _validate_media_url(value, field=f"image[{index}]")
        image_url = await _provision_if_kait_reference(image_url, context=context, target_type=f"image[{index}]")
        images.append(image_url)
    if images:
        payload["image"] = images[0] if len(images) == 1 else images

    if params.get("size") not in (None, ""):
        payload["size"] = params["size"]
    elif params.get("size_bytes") not in (None, ""):
        payload["size"] = params["size_bytes"]

    _copy_if_present(
        payload,
        params,
        "sequential_image_generation",
        "stream",
        "guidance_scale",
        "output_format",
        "response_format",
        "watermark",
    )
    if params.get("seed") not in (None, ""):
        payload["seed"] = params["seed"]
    max_images = params.get("max_images")
    sequential_options = params.get("sequential_image_generation_options")
    if isinstance(sequential_options, dict) and sequential_options:
        payload["sequential_image_generation_options"] = sequential_options
    elif max_images not in (None, ""):
        payload["sequential_image_generation_options"] = {"max_images": max_images}
    optimize_options = params.get("optimize_prompt_options")
    if isinstance(optimize_options, dict) and optimize_options:
        payload["optimize_prompt_options"] = optimize_options
    return payload


def _extract_image_results(response: Any) -> tuple[list[dict[str, Any]], list[str], list[str]]:
    images: list[dict[str, Any]] = []
    urls: list[str] = []
    b64_items: list[str] = []
    if isinstance(response, dict):
        data = response.get("data")
        if isinstance(data, list):
            for item in data:
                if not isinstance(item, dict):
                    continue
                entry: dict[str, Any] = {}
                for key in ("size", "error"):
                    if key in item and item[key] not in (None, ""):
                        entry[key] = item[key]
                if entry:
                    images.append(entry)
                url = item.get("url")
                if isinstance(url, str) and url.strip():
                    urls.append(url.strip())
                b64_json = item.get("b64_json")
                if isinstance(b64_json, str) and b64_json.strip():
                    b64_items.append(b64_json.strip())
    if not urls:
        candidate = _find_first_url(response)
        if candidate:
            urls.append(candidate)
    return images, urls, b64_items


async def byteplus_modelark_generate_image(params: dict[str, Any] | None = None, context: dict[str, Any] | None = None) -> dict[str, Any]:
    action = "generate_image"
    payload_params = _normalize_params(params)
    api_key = await _resolve_api_key(context)
    if not api_key:
        return _error(action, "missing_api_key", f"{TOKEN_ENV} is not configured for BytePlus ModelArk", status_code=401)
    try:
        request_payload = await _build_image_payload(payload_params, context=context)
        response = await _http_json(
            method="POST",
            url=_image_generation_url(payload_params),
            api_key=api_key,
            json_payload=request_payload,
            timeout_seconds=float(payload_params.get("request_timeout_seconds") or 120),
        )
    except Exception as exc:
        return _error(action, "image_generation_failed", str(exc), detail={"provider": CONNECTOR_ID}, status_code=502)

    images, image_urls, b64_items = _extract_image_results(response)
    assets: list[dict[str, Any]] = []
    warnings: list[str] = []
    register_asset = bool(_coerce_bool(payload_params.get("register_asset"), default=True))
    if image_urls and register_asset:
        for image_url in image_urls:
            asset, asset_warnings = await _register_image_url(
                image_url,
                context=context,
            )
            assets.append(asset)
            warnings.extend(asset_warnings)

    try:
        b64_assets = await _materialize_b64_image_items(
            b64_items=b64_items,
            register_asset=register_asset,
            source_tool=action,
            context=context,
            prompt=str(request_payload.get("prompt") or ""),
            model=str(request_payload.get("model") or ""),
        )
    except Exception as exc:
        return _error(
            action,
            "image_asset_materialization_failed",
            str(exc),
            detail={"provider": CONNECTOR_ID, "base64_image_count": len(b64_items), "register_asset": register_asset},
            status_code=500,
        )
    assets.extend(b64_assets)
    public_assets = [_public_asset_descriptor(asset) for asset in assets if isinstance(asset, dict)]
    image_urls = _dedupe_strings(image_urls)
    asset_urls = _dedupe_strings([_asset_url(asset) or "" for asset in public_assets if isinstance(asset, dict)])
    output_urls = asset_urls or image_urls

    if b64_items and not output_urls:
        return _error(
            action,
            "image_asset_materialization_failed",
            "BytePlus ModelArk returned b64_json image data but no materialized asset URL was produced",
            detail={"provider": CONNECTOR_ID, "base64_image_count": len(b64_items), "register_asset": register_asset},
            status_code=500,
        )
    if not output_urls:
        return _error(
            action,
            "image_generation_empty",
            "BytePlus ModelArk image generation returned no image URL or materialized asset",
            detail={"provider": CONNECTOR_ID},
            status_code=502,
        )
    data: dict[str, Any] = {
        "model": response.get("model") if isinstance(response, dict) else request_payload.get("model"),
        "image_url": output_urls[0],
        "image_urls": output_urls,
        "images": images,
        "assets": public_assets,
    }
    usage = response.get("usage") if isinstance(response, dict) else None
    if isinstance(usage, dict) and usage:
        data["usage"] = usage
    return _success(
        action,
        data,
        summary=f"generated {len(output_urls) or len(images)} BytePlus ModelArk image(s)",
        warnings=warnings,
    )


async def byteplus_modelark_create_video_task(params: dict[str, Any] | None = None, context: dict[str, Any] | None = None) -> dict[str, Any]:
    action = "create_video_task"
    payload_params = _normalize_params(params)
    api_key = await _resolve_api_key(context)
    if not api_key:
        return _error(action, "missing_api_key", f"{TOKEN_ENV} is not configured for BytePlus ModelArk", status_code=401)
    try:
        request_payload = await _build_create_payload(payload_params, context=context)
        response = await _http_json(
            method="POST",
            url=_task_url(payload_params),
            api_key=api_key,
            json_payload=request_payload,
            timeout_seconds=float(payload_params.get("request_timeout_seconds") or 60),
        )
    except Exception as exc:
        return _error(action, "create_failed", str(exc), detail={"provider": CONNECTOR_ID}, status_code=502)
    task_id = _find_task_id(response)
    if not task_id:
        return _error(action, "missing_task_id", "BytePlus ModelArk create response did not include a task id", status_code=502)
    data: dict[str, Any] = {"task_id": task_id}
    status = _find_status(response)
    if status:
        data["status"] = status
    return _success(
        action,
        data,
        summary=f"created BytePlus ModelArk video generation task {task_id}",
    )


async def byteplus_modelark_get_video_task(params: dict[str, Any] | None = None, context: dict[str, Any] | None = None) -> dict[str, Any]:
    action = "get_video_task"
    payload_params = _normalize_params(params)
    task_id = str(payload_params.get("task_id") or payload_params.get("id") or "").strip()
    if not task_id:
        return _error(action, "missing_task_id", "task_id is required")
    api_key = await _resolve_api_key(context)
    if not api_key:
        return _error(action, "missing_api_key", f"{TOKEN_ENV} is not configured for BytePlus ModelArk", status_code=401)
    try:
        response = await _http_json(
            method="GET",
            url=_task_url(payload_params, task_id),
            api_key=api_key,
            timeout_seconds=float(payload_params.get("request_timeout_seconds") or 60),
        )
    except Exception as exc:
        return _error(action, "get_failed", str(exc), detail={"task_id": task_id}, status_code=502)
    status = _find_status(response)
    video_url = _find_first_url(response)
    data: dict[str, Any] = {"task_id": task_id}
    if status:
        data["status"] = status
    if video_url:
        data["video_url"] = video_url
    return _success(action, data, summary=f"fetched BytePlus ModelArk task {task_id}")


async def byteplus_modelark_cancel_video_task(
    params: dict[str, Any] | None = None,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Cancel a queued task without deleting running or terminal provider records."""

    action = "cancel_video_task"
    payload_params = _normalize_params(params)
    task_id = str(payload_params.get("task_id") or payload_params.get("id") or "").strip()
    if not task_id:
        return _error(action, "missing_task_id", "task_id is required")
    api_key = await _resolve_api_key(context)
    if not api_key:
        return _error(action, "missing_api_key", f"{TOKEN_ENV} is not configured for BytePlus ModelArk", status_code=401)
    timeout_seconds = float(payload_params.get("request_timeout_seconds") or 60)
    try:
        current = await _http_json(
            method="GET",
            url=_task_url(payload_params, task_id),
            api_key=api_key,
            timeout_seconds=timeout_seconds,
        )
    except Exception as exc:
        return _error(
            action,
            "cancel_status_failed",
            str(exc),
            detail={"task_id": task_id, "remote_cancelled": False, "remote_continues": True},
            status_code=502,
        )

    status = _find_status(current)
    if status != "queued":
        return _error(
            action,
            "task_not_cancellable",
            f"BytePlus ModelArk task {task_id} is {status or 'unknown'} and cannot be remotely cancelled; provider work may continue",
            detail={
                "task_id": task_id,
                "status": status,
                "remote_cancelled": False,
                "remote_continues": True,
            },
            status_code=409,
        )
    try:
        await _http_json(
            method="DELETE",
            url=_task_url(payload_params, task_id),
            api_key=api_key,
            timeout_seconds=timeout_seconds,
        )
    except Exception as exc:
        return _error(
            action,
            "cancel_failed",
            str(exc),
            detail={
                "task_id": task_id,
                "provider_status_before": status,
                "remote_cancelled": False,
                "remote_continues": True,
            },
            status_code=502,
        )
    return _success(
        action,
        {
            "task_id": task_id,
            "status": "cancelled",
            "provider_status_before": status,
            "remote_cancelled": True,
        },
        summary=f"cancelled queued BytePlus ModelArk task {task_id}",
    )


async def byteplus_modelark_wait_video_task(params: dict[str, Any] | None = None, context: dict[str, Any] | None = None) -> dict[str, Any]:
    action = "wait_video_task"
    payload_params = _normalize_params(params)
    task_id = str(payload_params.get("task_id") or payload_params.get("id") or "").strip()
    created: dict[str, Any] | None = None
    if not task_id:
        created = await byteplus_modelark_create_video_task(payload_params, context=context)
        if not created.get("success"):
            return created
        task_id = str((created.get("data") or {}).get("task_id") or "").strip()
        if not task_id:
            return _error(action, "missing_task_id", "create response did not include a task id", detail={"create_result": created})

    try:
        poll_interval = _number_in_range(
            payload_params,
            "poll_interval_seconds",
            default=5.0,
            minimum=POLL_INTERVAL_SECONDS_MIN,
            maximum=POLL_INTERVAL_SECONDS_MAX,
        )
        max_wait = _number_in_range(
            payload_params,
            "max_wait_seconds",
            default=900.0,
            minimum=MAX_WAIT_SECONDS_MIN,
            maximum=MAX_WAIT_SECONDS_MAX,
        )
    except ValueError as exc:
        return _error(action, "invalid_wait_request", str(exc), status_code=400)
    deadline = time.monotonic() + max_wait
    last_result: dict[str, Any] | None = None
    attempts = 0

    while True:
        attempts += 1
        current = await byteplus_modelark_get_video_task({**payload_params, "task_id": task_id}, context=context)
        last_result = current
        if not current.get("success"):
            return current
        data = current.get("data") or {}
        status = str(data.get("status") or "").strip().lower()
        if status in TERMINAL_SUCCESS_STATUSES:
            video_url = str(data.get("video_url") or "").strip()
            if not video_url:
                return _error(
                    action,
                    "video_output_missing",
                    f"BytePlus ModelArk task {task_id} succeeded without a public video URL",
                    detail={"task_id": task_id, "status": status, "attempts": attempts},
                    status_code=502,
                )
            asset = None
            warnings: list[str] = []
            if _coerce_bool(payload_params.get("register_asset"), default=True):
                asset, warnings = await _register_video_url(
                    video_url,
                    context=context,
                )
            studio_segments = [{"type": "video_generation", "video_url": video_url}]
            data = {
                "task_id": task_id,
                "status": status,
                "video_url": video_url,
                "studio_segments": studio_segments,
                "attempts": attempts,
            }
            if asset is not None:
                data["asset"] = asset
            return _success(
                action,
                data,
                summary=f"BytePlus ModelArk task {task_id} succeeded",
                warnings=warnings,
            )
        if status in TERMINAL_FAILURE_STATUSES:
            return _error(action, "task_failed", f"BytePlus ModelArk task {task_id} ended with status={status}", detail={"task_id": task_id, "status": status, "result": data}, status_code=502)
        if time.monotonic() >= deadline:
            return _error(action, "wait_timeout", f"Timed out waiting for BytePlus ModelArk task {task_id}", detail={"task_id": task_id, "attempts": attempts, "last_result": last_result}, status_code=504)
        await asyncio.sleep(poll_interval)


async def _materialize_b64_image_items(
    *,
    b64_items: list[str],
    register_asset: bool,
    source_tool: str,
    context: dict[str, Any] | None = None,
    prompt: str | None = None,
    model: str | None = None,
) -> list[dict[str, Any]]:
    """Materialize BytePlus b64_json image payloads into KAIT gallery assets.

    BytePlus can return generated images as base64 JSON rather than URLs. URL-only
    registration loses these outputs from durable Gallery visibility when
    register_asset=true. This helper keeps the b64 path symmetric with URL
    registration while staying opt-in behind register_asset.
    """
    if not register_asset or not b64_items:
        return []
    try:
        from kait_os_main.modules.image_manager.services.storage import StorageService
    except Exception as exc:
        raise RuntimeError(f"BytePlus b64 image materialization unavailable: {exc}") from exc

    user = _context_value(context, "user", "current_user")
    user_id_value = _context_value(context, "user_id", "owner_user_id")
    if user_id_value in (None, "") and user is not None:
        user_id_value = getattr(user, "user_id", getattr(user, "id", None))
    owner_ai_instance_id = _context_value(context, "ai_instance_id", "owner_ai_instance_id", "current_ai_instance_id")
    source_execution_id = _context_value(context, "execution_id", "source_execution_id")
    session_id = _context_value(context, "session_id")
    project_id = _context_value(context, "project_id")

    assets: list[dict[str, Any]] = []
    storage = StorageService()
    for index, b64_payload in enumerate(b64_items):
        if not b64_payload:
            continue
        try:
            if isinstance(b64_payload, str) and b64_payload.startswith("data:"):
                header, encoded = b64_payload.split(",", 1)
                mime_type = header.split(";", 1)[0].replace("data:", "") or "image/png"
            else:
                encoded = str(b64_payload)
                mime_type = "image/png"
            stored = await storage.save_base64_image(
                b64_data=encoded,
                source="byteplus_modelark",
                title=f"BytePlus ModelArk {source_tool} {index + 1}",
                description="BytePlus ModelArk b64_json generated image",
                prompt=prompt,
                model=model,
                mime_type=mime_type,
                user_id=str(user_id_value) if user_id_value not in (None, "") else None,
                owner_ai_instance_id=str(owner_ai_instance_id) if owner_ai_instance_id not in (None, "") else None,
                created_by_ai_instance_id=str(owner_ai_instance_id) if owner_ai_instance_id not in (None, "") else None,
                session_id=str(session_id) if session_id not in (None, "") else None,
                project_id=str(project_id) if project_id not in (None, "") else None,
                source_execution_id=str(source_execution_id) if source_execution_id not in (None, "") else None,
                asset_role="generated_output",
            )
            if not isinstance(stored, dict) or stored.get("success") is not True:
                raise RuntimeError(f"BytePlus b64 image storage returned unsuccessful response for item {index + 1}")
            image_id = stored.get("image_id") or stored.get("asset_id") or stored.get("id")
            url = stored.get("url") or (f"/api/v1/image-search/assets/{image_id}" if image_id else None)
            assets.append({
                "asset_kind": "image",
                "asset_id": image_id,
                "image_id": image_id,
                "url": url,
                "canonical_url": url,
                "mime_type": mime_type,
                "source": "base64_image",
                "registered_by": CONNECTOR_ID,
                "registration_mode": "image_storage_base64",
            })
        except Exception as exc:
            raise RuntimeError(f"BytePlus b64 image materialization failed for item {index + 1}: {exc}") from exc
    if len(assets) != len([item for item in b64_items if item]):
        raise RuntimeError("BytePlus b64 image materialization produced fewer assets than b64 outputs")
    return assets
