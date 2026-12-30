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
    tool_error as _error,
    tool_success as _success,
)

logger = logging.getLogger(__name__)

CONNECTOR_ID = "google"
TOKEN_ENV = "GOOGLE_API_KEY"
DEFAULT_IMAGE_MODEL = "imagen-4.0-generate-001"
BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_REQUEST_TIMEOUT_SECONDS = 180

SUPPORTED_IMAGEN_MODELS = {
    "imagen-4.0-generate-001",
    "imagen-4.0-ultra-generate-001",
    "imagen-4.0-fast-generate-001",
}
STANDARD_ULTRA_IMAGEN_MODELS = {
    "imagen-4.0-generate-001",
    "imagen-4.0-ultra-generate-001",
}
SUPPORTED_ASPECT_RATIOS = {"1:1", "3:4", "4:3", "9:16", "16:9"}
SUPPORTED_PERSON_GENERATION = {"dont_allow", "allow_adult", "allow_all"}
SUPPORTED_IMAGE_SIZES = {"1K", "2K"}


async def _resolve_api_key(context: dict[str, Any] | None) -> str | None:
    return await resolve_google_api_key(
        context,
        env_resolver=env_resolver,
        logger=logger,
        log_prefix="GoogleImages",
        connector_id=CONNECTOR_ID,
        token_env=TOKEN_ENV,
    )

def _as_bool(value: Any, *, default: bool) -> bool:
    if value in (None, ""):
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    normalized = str(value).strip().lower()
    if normalized in {"1", "true", "yes", "y", "on"}:
        return True
    if normalized in {"0", "false", "no", "n", "off"}:
        return False
    return default


def _as_int(value: Any, *, default: int) -> int:
    if value in (None, ""):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _normalize_request(params: dict[str, Any] | None) -> dict[str, Any]:
    normalized = dict(params or {})
    options = normalized.pop("options", None) or {}
    if isinstance(options, dict):
        for key, value in options.items():
            normalized.setdefault(str(key), value)

    normalized["prompt"] = str(normalized.get("prompt") or "").strip()
    normalized["model"] = str(normalized.get("model") or DEFAULT_IMAGE_MODEL).strip()
    normalized["number_of_images"] = _as_int(normalized.get("number_of_images"), default=1)
    normalized["aspect_ratio"] = str(normalized.get("aspect_ratio") or "1:1").strip()
    normalized["person_generation"] = str(normalized.get("person_generation") or "allow_adult").strip()
    image_size = normalized.get("image_size")
    normalized["image_size"] = str(image_size).strip().upper() if image_size not in (None, "") else None
    normalized["register_asset"] = _as_bool(normalized.get("register_asset"), default=True)
    return normalized


def _validate_request(normalized: dict[str, Any]) -> dict[str, Any] | None:
    prompt = str(normalized.get("prompt") or "").strip()
    if not prompt:
        return _error("google_generate_image", "invalid_source_shape", "prompt is required", detail={"field": "prompt"})

    model = str(normalized.get("model") or "").strip()
    if model not in SUPPORTED_IMAGEN_MODELS:
        return _error(
            "google_generate_image",
            "unsupported_model",
            "unsupported Imagen model",
            detail={"model": model, "supported_models": sorted(SUPPORTED_IMAGEN_MODELS)},
        )

    number_of_images = normalized.get("number_of_images")
    if not isinstance(number_of_images, int) or number_of_images < 1 or number_of_images > 4:
        return _error(
            "google_generate_image",
            "invalid_generation_config",
            "number_of_images must be between 1 and 4",
            detail={"number_of_images": number_of_images, "minimum": 1, "maximum": 4},
        )

    aspect_ratio = str(normalized.get("aspect_ratio") or "").strip()
    if aspect_ratio not in SUPPORTED_ASPECT_RATIOS:
        return _error(
            "google_generate_image",
            "invalid_generation_config",
            "unsupported Imagen aspect_ratio",
            detail={"aspect_ratio": aspect_ratio, "supported_aspect_ratios": sorted(SUPPORTED_ASPECT_RATIOS)},
        )

    person_generation = str(normalized.get("person_generation") or "").strip()
    if person_generation not in SUPPORTED_PERSON_GENERATION:
        return _error(
            "google_generate_image",
            "invalid_generation_config",
            "unsupported Imagen person_generation value",
            detail={"person_generation": person_generation, "supported_values": sorted(SUPPORTED_PERSON_GENERATION)},
        )

    image_size = normalized.get("image_size")
    if image_size not in (None, ""):
        if image_size not in SUPPORTED_IMAGE_SIZES:
            return _error(
                "google_generate_image",
                "invalid_generation_config",
                "unsupported Imagen image_size",
                detail={"image_size": image_size, "supported_image_sizes": sorted(SUPPORTED_IMAGE_SIZES)},
            )
        if model not in STANDARD_ULTRA_IMAGEN_MODELS:
            return _error(
                "google_generate_image",
                "invalid_generation_config",
                "image_size is supported only for Imagen 4 Standard and Ultra models",
                detail={"model": model, "image_size": image_size, "supported_models": sorted(STANDARD_ULTRA_IMAGEN_MODELS)},
            )

    return None


def _build_predict_payload(normalized: dict[str, Any]) -> dict[str, Any]:
    parameters: dict[str, Any] = {
        "sampleCount": int(normalized["number_of_images"]),
        "aspectRatio": normalized["aspect_ratio"],
        "personGeneration": normalized["person_generation"],
    }
    image_size = normalized.get("image_size")
    if image_size:
        parameters["imageSize"] = image_size
    return {
        "instances": [{"prompt": normalized["prompt"]}],
        "parameters": parameters,
    }


def _parse_data_url(value: str) -> tuple[str | None, str]:
    text = str(value or "").strip()
    if not text.startswith("data:") or "," not in text:
        return None, text
    header, payload = text.split(",", 1)
    mime_type = header.split(";", 1)[0].replace("data:", "").strip() or None
    return mime_type, payload.strip()


def _extract_b64_from_mapping(item: dict[str, Any], *, default_mime_type: str = "image/png") -> dict[str, str] | None:
    for container_key in ("image", "generatedImage", "generated_image"):
        nested = item.get(container_key)
        if isinstance(nested, dict):
            extracted = _extract_b64_from_mapping(nested, default_mime_type=default_mime_type)
            if extracted:
                return extracted

    for key in ("bytesBase64Encoded", "bytes_base64_encoded", "imageBytes", "image_bytes", "data", "b64", "base64"):
        value = item.get(key)
        if isinstance(value, (bytes, bytearray)):
            value = base64.b64encode(bytes(value)).decode("utf-8")
        if isinstance(value, str) and value.strip():
            mime_type = str(item.get("mimeType") or item.get("mime_type") or item.get("contentType") or default_mime_type or "image/png")
            data_url_mime, payload = _parse_data_url(value)
            return {"data": payload, "mime_type": data_url_mime or mime_type or "image/png"}
    return None


def _extract_image_payloads(response_payload: Any) -> list[dict[str, str]]:
    image_payloads: list[dict[str, str]] = []

    def append_item(item: Any) -> None:
        if isinstance(item, dict):
            extracted = _extract_b64_from_mapping(item)
            if extracted:
                image_payloads.append(extracted)
        elif isinstance(item, str) and item.strip():
            mime_type, payload = _parse_data_url(item)
            image_payloads.append({"data": payload, "mime_type": mime_type or "image/png"})

    if isinstance(response_payload, dict):
        for key in ("predictions", "generatedImages", "generated_images", "images"):
            items = response_payload.get(key)
            if isinstance(items, list):
                for item in items:
                    append_item(item)
        if not image_payloads:
            append_item(response_payload)
    elif isinstance(response_payload, list):
        for item in response_payload:
            append_item(item)

    return image_payloads


async def _request_json(client: httpx.AsyncClient, url: str, *, headers: dict[str, str], payload: dict[str, Any]) -> tuple[httpx.Response, Any]:
    response = await client.post(url, headers=headers, json=payload)
    try:
        parsed = response.json()
    except Exception:
        parsed = {"text": response.text[:1000]}
    return response, parsed


def _descriptor_image_asset(*, mime_type: str, filename: str, data_url: str | None = None, url: str | None = None, local_path: str | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "asset_kind": "image",
        "reference_kind": "data_url" if data_url else "local_path" if local_path else "descriptor",
        "mime_type": mime_type,
        "filename": filename,
        "registered_by": CONNECTOR_ID,
        "registration_mode": "descriptor_only",
    }
    if data_url:
        payload["url"] = data_url
        payload["canonical_url"] = data_url
    if url:
        payload["url"] = url
        payload["canonical_url"] = url
    if local_path:
        payload["local_path"] = local_path
    return payload


async def _register_image_bytes(
    image_bytes: bytes,
    filename: str,
    *,
    context: dict[str, Any] | None,
    prompt: str | None = None,
    model: str | None = None,
    mime_type: str = "image/png",
) -> tuple[dict[str, Any], list[str]]:
    warnings: list[str] = []
    user = _context_value(context, "user", "current_user")
    user_id = _context_value(context, "user_id", "owner_user_id")
    if user_id in (None, "") and user is not None:
        user_id = getattr(user, "user_id", getattr(user, "id", None))
    owner_ai_instance_id = _context_value(context, "ai_instance_id", "owner_ai_instance_id", "current_ai_instance_id")
    source_execution_id = _context_value(context, "execution_id", "source_execution_id")
    session_id = _context_value(context, "session_id")
    project_id = _context_value(context, "project_id")

    try:
        from kait_os_main.modules.image_manager.services.storage import StorageService as ImageStorageService

        stored = await ImageStorageService().save_base64_image(
            b64_data=base64.b64encode(image_bytes).decode("utf-8"),
            source="google_imagen",
            title=f"Google Imagen Image {int(time.time() * 1000)}",
            description="Google Imagen generated image",
            prompt=prompt,
            model=model,
            mime_type=mime_type,
            user_id=str(user_id) if user_id not in (None, "") else None,
            owner_ai_instance_id=str(owner_ai_instance_id) if owner_ai_instance_id not in (None, "") else None,
            created_by_ai_instance_id=str(owner_ai_instance_id) if owner_ai_instance_id not in (None, "") else None,
            session_id=str(session_id) if session_id not in (None, "") else None,
            project_id=str(project_id) if project_id not in (None, "") else None,
            source_execution_id=str(source_execution_id) if source_execution_id not in (None, "") else None,
            asset_role="generated_output",
        )
        if isinstance(stored, dict) and stored.get("success"):
            image_id = stored.get("image_id") or stored.get("asset_id") or stored.get("id")
            url = stored.get("url") or (f"/api/v1/image-search/assets/{image_id}" if image_id else None)
            if url:
                return {
                    "asset_kind": "image",
                    "asset_id": image_id,
                    "image_id": image_id,
                    "url": url,
                    "canonical_url": url,
                    "mime_type": mime_type,
                    "filename": filename,
                    "source": "google_imagen",
                    "registered_by": CONNECTOR_ID,
                    "registration_mode": "image_storage_base64",
                }, warnings
        warnings.append(f"ImageStorageService returned no canonical image URL: {stored}")
    except Exception as exc:
        warnings.append(f"ImageStorageService materialization failed; falling back to temp descriptor image: {exc}")

    try:
        temp_dir = Path(tempfile.gettempdir()) / "kait_gemini_images"
        temp_dir.mkdir(parents=True, exist_ok=True)
        suffix = ".jpg" if mime_type in {"image/jpeg", "image/jpg"} else ".png"
        filename = filename if filename.endswith(suffix) else f"{Path(filename).stem}{suffix}"
        path = temp_dir / f"{int(time.time() * 1000)}_{filename}"
        path.write_bytes(image_bytes)
        url = f"/api/v1/static/gemini_images/{path.name}"
        return _descriptor_image_asset(mime_type=mime_type, filename=path.name, local_path=str(path), url=url), warnings
    except Exception as exc:
        warnings.append(f"temp image materialization failed: {exc}")
        data_url = f"data:{mime_type};base64,{base64.b64encode(image_bytes).decode('utf-8')}"
        return _descriptor_image_asset(mime_type=mime_type, filename=filename, data_url=data_url), warnings


async def google_generate_image(params: dict[str, Any] | None, context: dict[str, Any] | None = None) -> dict[str, Any]:
    """UTCP tool handler for Google Imagen 4 image generation."""
    normalized = _normalize_request(params)
    validation_error = _validate_request(normalized)
    if validation_error is not None:
        return validation_error

    api_key = await _resolve_api_key(context)
    if not api_key:
        return _error(
            "google_generate_image",
            "authentication_missing",
            "GOOGLE_API_KEY or GEMINI_API_KEY is required for Google Imagen generation",
            detail={"env_keys": [TOKEN_ENV, "GEMINI_API_KEY"]},
            status_code=401,
        )

    model = str(normalized["model"])
    payload = _build_predict_payload(normalized)
    url = f"{BASE_URL}/models/{model}:predict"
    headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}

    try:
        async with httpx.AsyncClient(timeout=DEFAULT_REQUEST_TIMEOUT_SECONDS) as client:
            response, response_payload = await _request_json(client, url, headers=headers, payload=payload)
    except Exception as exc:
        return _error(
            "google_generate_image",
            "runtime_unavailable",
            f"Google Imagen predict request failed: {exc}",
            detail={"model": model, "api_surface": "gemini_imagen_predict"},
            status_code=503,
        )

    if response.status_code >= 400:
        return _error(
            "google_generate_image",
            "provider_http_error",
            f"Google Imagen predict failed with HTTP {response.status_code}",
            detail={"model": model, "provider_response": response_payload},
            status_code=response.status_code,
        )

    image_payloads = _extract_image_payloads(response_payload)
    if not image_payloads:
        return _error(
            "google_generate_image",
            "provider_output_missing",
            "no image bytes were returned by Google Imagen",
            detail={"model": model},
            status_code=502,
        )

    register_asset = bool(normalized.get("register_asset"))
    assets: list[dict[str, Any]] = []
    image_urls: list[str] = []
    studio_segments: list[dict[str, Any]] = []
    warnings: list[str] = []

    for index, image_payload in enumerate(image_payloads, start=1):
        mime_type = str(image_payload.get("mime_type") or "image/png").strip() or "image/png"
        extension = "jpg" if mime_type in {"image/jpeg", "image/jpg"} else "png"
        filename = f"google-imagen-{index}.{extension}"
        try:
            image_bytes = base64.b64decode(str(image_payload["data"]))
        except Exception as exc:
            return _error(
                "google_generate_image",
                "provider_output_invalid",
                f"Google Imagen returned invalid base64 image data: {exc}",
                detail={"model": model, "mime_type": mime_type, "index": index},
                status_code=502,
            )

        if register_asset:
            asset, ingest_warnings = await _register_image_bytes(
                image_bytes,
                filename,
                context=context,
                prompt=normalized["prompt"],
                model=model,
                mime_type=mime_type,
            )
            warnings.extend(ingest_warnings)
        else:
            data_url = f"data:{mime_type};base64,{base64.b64encode(image_bytes).decode('utf-8')}"
            asset = _descriptor_image_asset(mime_type=mime_type, filename=filename, data_url=data_url)

        asset.setdefault("model", model)
        image_url = str(asset.get("url") or asset.get("canonical_url") or "").strip()
        if not image_url:
            return _error(
                "google_generate_image",
                "asset_registration_failed",
                "Google Imagen image was generated but no retrievable image_url could be materialized",
                detail={"model": model, "mime_type": mime_type, "index": index, "warnings": warnings},
                status_code=500,
            )

        image_urls.append(image_url)
        assets.append(asset)
        studio_segments.append(
            {
                "type": "image_generation",
                "origin": CONNECTOR_ID,
                "mime_type": mime_type,
                "url": image_url,
                "image_url": image_url,
                "asset_id": asset.get("asset_id") or asset.get("image_id"),
                "filename": asset.get("filename") or filename,
                "model": model,
            }
        )

    parameters = {
        "number_of_images": normalized["number_of_images"],
        "aspect_ratio": normalized["aspect_ratio"],
        "person_generation": normalized["person_generation"],
    }
    if normalized.get("image_size"):
        parameters["image_size"] = normalized["image_size"]

    data = {
        "model": model,
        "image_url": image_urls[0],
        "image_urls": image_urls,
        "assets": assets,
        "studio_segments": studio_segments,
        "parameters": parameters,
    }

    return _success(
        "google_generate_image",
        data,
        summary=f"generated {len(image_urls)} images via Google Imagen ({model})",
        warnings=warnings if warnings else None,
    )
