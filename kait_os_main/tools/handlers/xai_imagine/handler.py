"""Native UTCP handlers for xAI Grok Imagine image/video generation."""

from __future__ import annotations

import base64
import io
import logging
from pathlib import Path
from typing import Any

import httpx

from kait_os_main.tools.handlers.common.handler_io import context_value, tool_error, tool_success
from kait_os_main.tools.tool_context import get_tool_execution_context
from kait_os_main.services.assets import get_assets_service
from kait_os_main.services.assets.contracts import AssetContractError
from kait_os_main.services.assets.service import AssetsService
from kait_os_main.services.assets.source_resolver import resolve_source
from .auth import TOKEN_ENV, resolve_xai_media_credentials
from .client import (
    XAIProviderHTTPError,
    XAIVideoOperationError,
    XAIVideoTimeoutError,
    extract_video_url,
    generate_video,
    post_image_edit,
    post_image_generation,
)
from .media_inputs import XAIInputValidationError, collect_image_inputs
from .payloads import (
    IMAGE_EDITS_PATH,
    IMAGE_GENERATIONS_PATH,
    VIDEO_GENERATIONS_PATH,
    XAIRequestValidationError,
    build_image_edit_payload,
    build_image_generation_payload,
    build_video_generation_payload,
    max_wait_seconds,
    normalize_xai_params,
    poll_interval_seconds,
    request_timeout_seconds,
    resolved_image_action,
    should_wait_for_completion,
)
from .results import extract_images, image_success_data, remote_image_descriptor, remote_video_descriptor, video_success_data

logger = logging.getLogger(__name__)

_FALSE_STRINGS = {"0", "false", "no", "off"}
_TRUE_STRINGS = {"1", "true", "yes", "on"}


def _coerce_bool(value: Any, *, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if value == 0:
            return False
        if value == 1:
            return True
        return default
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in _FALSE_STRINGS:
            return False
        if normalized in _TRUE_STRINGS:
            return True
    return default


def _asset_url(asset: dict[str, Any]) -> str | None:
    for key in ("url", "canonical_url", "source_url"):
        value = asset.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _infer_image_dimensions(image_bytes: bytes) -> tuple[int, int] | None:
    try:
        from PIL import Image

        with Image.open(io.BytesIO(image_bytes)) as img:
            return img.size
    except Exception:
        return None


def _closest_supported_aspect_ratio(width: int, height: int) -> str | None:
    if width <= 0 or height <= 0:
        return None
    supported = {
        "1:1": 1.0,
        "16:9": 16 / 9,
        "9:16": 9 / 16,
        "4:3": 4 / 3,
        "3:4": 3 / 4,
        "3:2": 3 / 2,
        "2:3": 2 / 3,
    }
    ratio = width / height
    return min(supported, key=lambda key: abs(supported[key] - ratio))


def _resolution_for_image_dimensions(width: int, height: int) -> str:
    return "720p" if max(width, height) >= 720 else "480p"

def _source_ref_value_and_kind(ref: Any) -> tuple[str | None, str | None]:
    if isinstance(ref, str):
        value = ref.strip()
        return (value, AssetsService.infer_source_kind(value)) if value else (None, None)
    if isinstance(ref, dict):
        value = str(
            ref.get("value")
            or ref.get("url")
            or ref.get("image_url")
            or ref.get("canonical_url")
            or ref.get("file_url")
            or ref.get("source")
            or ""
        ).strip()
        if not value:
            return None, None
        kind = str(ref.get("kind") or ref.get("source_kind") or "").strip() or AssetsService.infer_source_kind(value)
        return value, kind
    return None, None


async def _prepare_xai_image_input(ref: Any, *, context: dict[str, Any] | None) -> tuple[dict[str, str], tuple[int, int] | None] | None:
    value, kind = _source_ref_value_and_kind(ref)
    if not value or not kind:
        return None
    if value.startswith(("http://", "https://", "data:")):
        return None
    # xAI Files API id는 로컬 asset 해석 대상이 아니다 — media_inputs가
    # {"file_id": ...} 입력으로 변환하도록 원본 ref를 그대로 둔다.
    if value.startswith("file_") and not Path(value).exists():
        return None
    try:
        resolved = await resolve_source(source_kind=kind, source_value=value, context=context)
    except AssetContractError:
        raise
    except Exception as exc:
        raise XAIInputValidationError(f"failed to resolve image source for xAI Imagine: {exc}", field="image", value=value) from exc
    mime_type = str(resolved.mime_type or "image/png").split(";", 1)[0].strip() or "image/png"
    if not mime_type.startswith("image/"):
        raise XAIInputValidationError(f"xAI Imagine video image source must resolve to image/*, got {mime_type}", field="image", value=value)
    dimensions = _infer_image_dimensions(resolved.payload_bytes)
    data = base64.b64encode(resolved.payload_bytes).decode("utf-8")
    return {"url": f"data:{mime_type};base64,{data}", "type": "image_url"}, dimensions


async def _prepare_xai_image_inputs(
    params: dict[str, Any],
    *,
    context: dict[str, Any] | None,
    infer_video_defaults: bool = False,
) -> dict[str, Any]:
    prepared = dict(params)
    inferred_dimensions: tuple[int, int] | None = None

    def remember_dimensions(dimensions: tuple[int, int] | None) -> None:
        nonlocal inferred_dimensions
        if inferred_dimensions is None and dimensions is not None:
            inferred_dimensions = dimensions

    for key in ("image", "input_image"):
        raw = prepared.get(key)
        converted = await _prepare_xai_image_input(raw, context=context)
        if converted is not None:
            prepared[key], dimensions = converted
            remember_dimensions(dimensions)
    for key in ("images", "input_images", "reference_images", "references", "source_images"):
        raw_items = prepared.get(key)
        if raw_items in (None, ""):
            continue
        items = raw_items if isinstance(raw_items, list | tuple) else [raw_items]
        converted_items: list[Any] = []
        changed = False
        for item in items:
            converted = await _prepare_xai_image_input(item, context=context)
            if converted is not None:
                converted_item, dimensions = converted
                converted_items.append(converted_item)
                remember_dimensions(dimensions)
                changed = True
            else:
                converted_items.append(item)
        if changed:
            prepared[key] = converted_items
    has_reference_inputs = bool(prepared.get("reference_images") or prepared.get("references") or prepared.get("source_images") or prepared.get("reference_audios"))
    if infer_video_defaults and inferred_dimensions is not None:
        width, height = inferred_dimensions
        prepared.setdefault("aspect_ratio", _closest_supported_aspect_ratio(width, height))
        if not has_reference_inputs:
            prepared.setdefault("resolution", _resolution_for_image_dimensions(width, height))
        prepared.setdefault("_inferred_image_dimensions", {"width": width, "height": height})
    return prepared


async def _register_remote_asset(
    media_url: str,
    *,
    context: dict[str, Any] | None,
    media_type: str,
    prompt: str | None = None,
    model: str | None = None,
) -> tuple[dict[str, Any], list[str]]:
    warnings: list[str] = []
    if media_type == "image":
        try:
            from kait_os_main.modules.image_manager.services.storage import StorageService

            user = context_value(context, "user", "current_user")
            user_id_value = context_value(context, "user_id", "owner_user_id")
            if user_id_value in (None, "") and user is not None:
                user_id_value = getattr(user, "user_id", getattr(user, "id", None))
            owner_ai_instance_id = context_value(context, "ai_instance_id", "owner_ai_instance_id", "current_ai_instance_id")
            source_execution_id = context_value(context, "execution_id", "source_execution_id")
            session_id = context_value(context, "session_id")
            project_id = context_value(context, "project_id")

            stored = await StorageService().save_downloaded_image(
                media_url,
                title="xAI Imagine Image",
                description=prompt or "xAI Imagine generated/edited image",
                source="xai_imagine",
                prompt=prompt,
                model=model,
                user_id=str(user_id_value) if user_id_value not in (None, "") else None,
                owner_ai_instance_id=str(owner_ai_instance_id) if owner_ai_instance_id not in (None, "") else None,
                created_by_ai_instance_id=str(owner_ai_instance_id) if owner_ai_instance_id not in (None, "") else None,
                session_id=str(session_id) if session_id not in (None, "") else None,
                project_id=str(project_id) if project_id not in (None, "") else None,
                source_execution_id=str(source_execution_id) if source_execution_id not in (None, "") else None,
                asset_role="generated_output",
            )
            if isinstance(stored, dict) and stored.get("success") is True:
                image_id = stored.get("image_id") or stored.get("asset_id") or stored.get("id")
                url = stored.get("url") or (f"/api/v1/image-search/assets/{image_id}" if image_id else None)
                if url:
                    return {
                        "asset_kind": "image",
                        "asset_id": image_id,
                        "image_id": image_id,
                        "url": url,
                        "canonical_url": url,
                        "source_url": media_url,
                        "mime_type": "image/png",
                        "source": "downloaded_image",
                        "registered_by": "xai",
                        "registration_mode": "image_storage_download",
                        "prompt": prompt,
                        "model": model,
                    }, warnings
                warnings.append(f"image storage returned no retrievable URL: {stored}")
            else:
                warnings.append(f"image storage returned unsuccessful response: {stored}")
        except Exception as exc:
            warnings.append(f"image storage download failed; falling back to descriptor-only asset: {exc}")

    if media_type == "video":
        try:
            from kait_os_main.modules.video_manager.services.storage import StorageService as VideoStorageService

            user = context_value(context, "user", "current_user")
            user_id_value = context_value(context, "user_id", "owner_user_id")
            if user_id_value in (None, "") and user is not None:
                user_id_value = getattr(user, "user_id", getattr(user, "id", None))
            owner_ai_instance_id = context_value(context, "ai_instance_id", "owner_ai_instance_id", "current_ai_instance_id")
            source_execution_id = context_value(context, "execution_id", "source_execution_id")
            session_id = context_value(context, "session_id")
            project_id = context_value(context, "project_id")

            stored = await VideoStorageService().save_downloaded_video(
                media_url,
                title="xAI Imagine Video",
                description="xAI Imagine generated video",
                source="xai_imagine",
                prompt=prompt,
                model=model,
                user_id=str(user_id_value) if user_id_value not in (None, "") else None,
                owner_ai_instance_id=str(owner_ai_instance_id) if owner_ai_instance_id not in (None, "") else None,
                created_by_ai_instance_id=str(owner_ai_instance_id) if owner_ai_instance_id not in (None, "") else None,
                session_id=str(session_id) if session_id not in (None, "") else None,
                project_id=str(project_id) if project_id not in (None, "") else None,
                source_execution_id=str(source_execution_id) if source_execution_id not in (None, "") else None,
                asset_role="generated_output",
            )
            if isinstance(stored, dict) and stored.get("success") is True:
                video_id = stored.get("video_id") or stored.get("asset_id") or stored.get("id")
                url = stored.get("url") or (f"/api/v1/video-search/assets/{video_id}" if video_id else None)
                if url:
                    return {
                        "asset_kind": "video",
                        "asset_id": video_id,
                        "video_id": video_id,
                        "url": url,
                        "canonical_url": url,
                        "source_url": media_url,
                        "mime_type": "video/mp4",
                        "source": "downloaded_video",
                        "registered_by": "xai",
                        "registration_mode": "video_storage_download",
                        "prompt": prompt,
                        "model": model,
                    }, warnings
                warnings.append(f"video storage returned no retrievable URL: {stored}")
            else:
                warnings.append(f"video storage returned unsuccessful response: {stored}")
        except Exception as exc:
            warnings.append(f"video storage download failed; falling back to descriptor-only asset: {exc}")

    try:
        ingested = await get_assets_service().ingest(
            {"action": "ingest", "source": {"kind": "http_url", "value": media_url}},
            context=context,
        )
        asset = ingested.get("asset") if isinstance(ingested, dict) else None
        if isinstance(asset, dict):
            asset.setdefault("canonical_url", media_url)
            asset.setdefault("source_url", media_url)
            asset.setdefault("registered_by", "xai")
            asset.setdefault("registration_mode", "assets_service")
            return asset, warnings
        warnings.append(f"assets service returned no canonical {media_type} asset: {ingested}")
    except Exception as exc:
        warnings.append(f"asset registration via AssetsService failed; returned descriptor-only asset: {exc}")
    fallback = remote_video_descriptor(media_url) if media_type == "video" else remote_image_descriptor(media_url)
    return fallback, warnings


def _execution_context(context: dict[str, Any] | None) -> dict[str, Any]:
    execution_context = dict(get_tool_execution_context() or {})
    if isinstance(context, dict):
        execution_context.update(context)
    return execution_context


def _compact_provider_validation_errors(value: Any) -> list[dict[str, Any] | str] | dict[str, Any] | str | None:
    def compact_item(item: Any) -> dict[str, Any] | str | None:
        if isinstance(item, dict):
            projected = {
                key: item[key]
                for key in ("loc", "field", "code", "type", "msg", "message")
                if item.get(key) not in (None, "", [], {})
            }
            return projected or None
        if isinstance(item, str) and item.strip():
            return item.strip()[:1000]
        return None

    if isinstance(value, list):
        compacted = [compact_item(item) for item in value[:10]]
        return [item for item in compacted if item is not None] or None
    return compact_item(value)


def _http_error_detail(exc: XAIProviderHTTPError, *, model: str | None = None) -> dict[str, Any]:
    detail: dict[str, Any] = {
        "provider": "xai",
        "endpoint": exc.endpoint,
        "status_code": exc.status_code,
    }
    if model:
        detail["model"] = model
    payload = exc.payload
    if isinstance(payload, dict):
        error = payload.get("error") if isinstance(payload.get("error"), dict) else payload
        if isinstance(error, dict):
            for key in ("code", "type", "status", "message"):
                if key in error:
                    detail[key] = error[key]
        provider_validation = _compact_provider_validation_errors(payload.get("detail"))
        if provider_validation is not None:
            detail["provider_validation_errors"] = provider_validation
    return detail


def _provider_error_code(status_code: int, payload: Any) -> str:
    text = ""
    if isinstance(payload, dict):
        error = payload.get("error") if isinstance(payload.get("error"), dict) else payload
        if isinstance(error, dict):
            text = f"{error.get('status', '')} {error.get('message', '')} {error.get('type', '')}".lower()
    if status_code in {401, 403} or "permission" in text or "api key" in text or "unauthorized" in text:
        return "provider_auth_or_permission_failed"
    if status_code == 429 or "quota" in text or "rate" in text:
        return "quota_exhausted"
    if status_code in {400, 422}:
        return "invalid_generation_config"
    return "provider_request_failed"


async def xai_imagine_image(
    params: dict[str, Any] | None = None,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Generate or edit images via xAI Imagine."""
    action_name = "xai_imagine_image"
    normalized = normalize_xai_params(params)
    execution_context = _execution_context(context)
    try:
        normalized_for_payload = await _prepare_xai_image_inputs(normalized, context=execution_context)
        input_images = collect_image_inputs(normalized_for_payload)
        resolved_action = resolved_image_action(normalized_for_payload, has_input_images=bool(input_images))
        request_payload = (
            build_image_edit_payload(normalized_for_payload)
            if resolved_action == "edit"
            else build_image_generation_payload(normalized_for_payload)
        )
        timeout_seconds = request_timeout_seconds(normalized_for_payload)
    except (XAIRequestValidationError, XAIInputValidationError) as exc:
        detail = getattr(exc, "detail", {"provider": "xai"})
        detail.setdefault("provider", "xai")
        return tool_error(action_name, "invalid_image_request", str(exc), detail=detail, status_code=400)
    except Exception as exc:
        return tool_error(
            action_name,
            "invalid_image_request",
            str(exc),
            detail={"provider": "xai"},
            status_code=400,
        )

    credentials = await resolve_xai_media_credentials(execution_context, params=normalized)
    if credentials is None:
        return tool_error(
            action_name,
            "provider_auth_missing",
            "xAI OAuth bearer or XAI_API_KEY is required for Grok Imagine image generation",
            detail={"provider": "xai", "env_keys": [TOKEN_ENV], "auth_modes": ["oauth", "api_key"]},
            status_code=401,
        )

    try:
        if resolved_action == "edit":
            response = await post_image_edit(credentials, request_payload, timeout_seconds=timeout_seconds)
            endpoint = IMAGE_EDITS_PATH
        else:
            response = await post_image_generation(credentials, request_payload, timeout_seconds=timeout_seconds)
            endpoint = IMAGE_GENERATIONS_PATH
    except XAIProviderHTTPError as exc:
        return tool_error(
            action_name,
            _provider_error_code(exc.status_code, exc.payload),
            str(exc),
            detail=_http_error_detail(exc, model=str(request_payload.get("model") or "")),
            status_code=exc.status_code,
        )
    except httpx.TimeoutException as exc:
        return tool_error(
            action_name,
            "provider_timeout",
            f"xAI Imagine image request timed out: {exc}",
            detail={"provider": "xai", "model": request_payload.get("model"), "request_timeout_seconds": timeout_seconds},
            status_code=504,
        )
    except Exception as exc:
        logger.exception("[xAIImagine] image request failed")
        return tool_error(
            action_name,
            "image_generation_failed",
            str(exc),
            detail={"provider": "xai", "model": request_payload.get("model")},
            status_code=502,
        )

    register_asset = _coerce_bool(normalized.get("register_asset"), default=False)
    assets: list[dict[str, Any]] = []
    warnings: list[str] = []
    if register_asset:
        _images, image_urls, _b64_items = extract_images(response)
        for image_url in image_urls:
            asset, ingest_warnings = await _register_remote_asset(
                image_url,
                context=execution_context,
                media_type="image",
                prompt=str(request_payload.get("prompt") or ""),
                model=str(request_payload.get("model") or ""),
            )
            assets.append(asset)
            warnings.extend(ingest_warnings)

    data = image_success_data(
        response=response,
        request_payload=request_payload,
        resolved_action=resolved_action,
        auth_mode=credentials.auth_mode,
        input_image_count=len(input_images),
        assets=assets,
    )
    if data is None:
        return tool_error(
            action_name,
            "image_output_missing",
            "xAI Imagine returned no image URL or base64 image output",
            detail={"provider": "xai", "endpoint": endpoint, "model": request_payload.get("model")},
            status_code=502,
        )
    data["api_path"] = endpoint
    return tool_success(
        action_name,
        data,
        summary=f"{resolved_action}d xAI Imagine image(s) with {request_payload.get('model')}",
        warnings=warnings if warnings else None,
    )


async def xai_imagine_video(
    params: dict[str, Any] | None = None,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Generate text-, image-, or reference-guided video via xAI Imagine async video API."""
    action_name = "xai_imagine_video"
    normalized = normalize_xai_params(params)
    execution_context = _execution_context(context)
    try:
        normalized_for_payload = await _prepare_xai_image_inputs(normalized, context=execution_context, infer_video_defaults=True)
        request_payload = build_video_generation_payload(normalized_for_payload)
        timeout_seconds = request_timeout_seconds(normalized_for_payload)
        wait = should_wait_for_completion(normalized_for_payload)
        poll_interval = poll_interval_seconds(normalized_for_payload)
        max_wait = max_wait_seconds(normalized_for_payload)
    except (XAIRequestValidationError, XAIInputValidationError) as exc:
        detail = getattr(exc, "detail", {"provider": "xai"})
        detail.setdefault("provider", "xai")
        return tool_error(action_name, "invalid_video_request", str(exc), detail=detail, status_code=400)
    except Exception as exc:
        return tool_error(
            action_name,
            "invalid_video_request",
            str(exc),
            detail={"provider": "xai"},
            status_code=400,
        )

    credentials = await resolve_xai_media_credentials(execution_context, params=normalized)
    if credentials is None:
        return tool_error(
            action_name,
            "provider_auth_missing",
            "xAI OAuth bearer or XAI_API_KEY is required for Grok Imagine video generation",
            detail={"provider": "xai", "env_keys": [TOKEN_ENV], "auth_modes": ["oauth", "api_key"]},
            status_code=401,
        )

    try:
        start_response, completed_response, request_id = await generate_video(
            credentials,
            request_payload,
            timeout_seconds=timeout_seconds,
            wait_for_completion=wait,
            poll_interval_seconds=poll_interval,
            max_wait_seconds=max_wait,
        )
        video_url = extract_video_url(completed_response or start_response)
    except XAIProviderHTTPError as exc:
        return tool_error(
            action_name,
            _provider_error_code(exc.status_code, exc.payload),
            str(exc),
            detail=_http_error_detail(exc, model=str(request_payload.get("model") or "")),
            status_code=exc.status_code,
        )
    except XAIVideoOperationError as exc:
        return tool_error(
            action_name,
            "operation_failed",
            f"xAI Imagine video request {exc.request_id} failed",
            detail={"provider": "xai", "request_id": exc.request_id, "attempts": exc.attempts, "payload": exc.payload},
            status_code=502,
        )
    except XAIVideoTimeoutError as exc:
        return tool_error(
            action_name,
            "operation_timeout",
            str(exc),
            detail={"provider": "xai", "request_id": exc.request_id, "max_wait_seconds": exc.max_wait_seconds},
            status_code=504,
        )
    except httpx.TimeoutException as exc:
        return tool_error(
            action_name,
            "provider_timeout",
            f"xAI Imagine video HTTP request timed out: {exc}",
            detail={"provider": "xai", "model": request_payload.get("model"), "request_timeout_seconds": timeout_seconds},
            status_code=504,
        )
    except Exception as exc:
        logger.exception("[xAIImagine] video request failed")
        return tool_error(
            action_name,
            "video_generation_failed",
            str(exc),
            detail={"provider": "xai", "model": request_payload.get("model")},
            status_code=502,
        )

    if wait and not video_url:
        return tool_error(
            action_name,
            "video_output_missing",
            "xAI Imagine video operation completed without a video URL",
            detail={"provider": "xai", "request_id": request_id, "model": request_payload.get("model")},
            status_code=502,
        )
    register_asset = _coerce_bool(normalized.get("register_asset"), default=False)
    asset: dict[str, Any] | None = None
    warnings: list[str] = []
    if video_url and register_asset:
        asset, warnings = await _register_remote_asset(
            video_url,
            context=execution_context,
            media_type="video",
            prompt=str(request_payload.get("prompt") or ""),
            model=str(request_payload.get("model") or ""),
        )

    data = video_success_data(
        start_response=start_response,
        completed_response=completed_response,
        request_payload=request_payload,
        request_id=request_id,
        video_url=video_url,
        auth_mode=credentials.auth_mode,
        asset=asset,
    )
    data["api_path"] = VIDEO_GENERATIONS_PATH
    data["wait_for_completion"] = wait
    return tool_success(
        action_name,
        data,
        summary=f"started xAI Imagine video request {request_id} with {request_payload.get('model')}",
        warnings=warnings if warnings else None,
    )


__all__ = ["xai_imagine_image", "xai_imagine_video"]
