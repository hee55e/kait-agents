"""Independent Doublezero GPT Image 2 generation/editing adapter.

This module intentionally owns the Doublezero HTTP dialect end to end.  It
must not import or delegate to the OpenAI image handler so the engine can be
removed as one isolated Generate dependency.
"""

from __future__ import annotations

import base64
import logging
from dataclasses import dataclass
from typing import Any

import httpx

from kait_os_main.config.loaders.env_integration import env_resolver
from kait_os_main.services.assets.contracts import AssetContractError
from kait_os_main.services.assets.service import AssetsService
from kait_os_main.services.assets.source_resolver import resolve_source
from kait_os_main.tools.handlers.common.handler_io import context_value, tool_error, tool_success
from kait_os_main.tools.handlers.common.image_provider_io import (
    asset_url,
    coerce_user_uuid,
    json_auth_headers,
    normalize_image_provider_params,
    public_asset_descriptor,
)
from kait_os_main.tools.tool_context import get_tool_execution_context

logger = logging.getLogger(__name__)

ACTION = "doublezero_gpt_image_2"
CONNECTOR_ID = "doublezero"
TOKEN_ENV = "DOUBLEZERO_API_KEY"
BASE_URL_ENV = "DOUBLEZERO_BASE_URL"
DEFAULT_BASE_URL = "https://billing-ai.doublezero.kr"
GENERATION_MODEL = "gpt-image-2"
EDIT_MODEL = "gpt-image-2-edit"
IMAGE_GENERATIONS_PATH = "/images/generations"
IMAGE_EDITS_PATH = "/images/edits"
DEFAULT_REQUEST_TIMEOUT_SECONDS = 180.0
MAX_INPUT_IMAGE_BYTES = 20 * 1024 * 1024

_GENERATION_SIZES = {"1024x1024", "1536x1024", "1024x1536"}
_GENERATION_QUALITIES = {"standard", "hd"}
_EDIT_SIZE = "1024x1024"
_EDIT_QUALITY = "low"
_RESPONSE_FORMATS = {"url", "b64_json"}
_VALID_ACTIONS = {"auto", "generate", "edit"}
_TRUE_STRINGS = {"1", "true", "yes", "on"}
_FALSE_STRINGS = {"0", "false", "no", "off"}


class DoublezeroRequestError(ValueError):
    def __init__(self, message: str, *, field: str, value: Any = None, allowed: list[Any] | None = None) -> None:
        super().__init__(message)
        self.detail: dict[str, Any] = {"field": field}
        if value is not None:
            self.detail["value"] = value
        if allowed is not None:
            self.detail["allowed"] = allowed


@dataclass(frozen=True, slots=True)
class DoublezeroCredentials:
    api_key: str
    base_url: str
    source: str


def _execution_context(context: dict[str, Any] | None) -> dict[str, Any]:
    merged = dict(get_tool_execution_context() or {})
    if isinstance(context, dict):
        merged.update(context)
    return merged


def _coerce_bool(value: Any, *, default: bool) -> bool:
    if value in (None, ""):
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if value == 1:
            return True
        if value == 0:
            return False
        return default
    normalized = str(value).strip().lower()
    if normalized in _TRUE_STRINGS:
        return True
    if normalized in _FALSE_STRINGS:
        return False
    return default


def _coerce_int(
    value: Any,
    *,
    default: int,
    field: str,
    minimum: int,
    maximum: int | None = None,
) -> int:
    if value in (None, ""):
        return default
    allowed = [minimum, maximum] if maximum is not None else [minimum]
    requirement = (
        f"between {minimum} and {maximum}"
        if maximum is not None
        else f"greater than or equal to {minimum}"
    )
    if isinstance(value, bool):
        raise DoublezeroRequestError(
            f"{field} must be an integer {requirement}",
            field=field,
            value=value,
            allowed=allowed,
        )
    try:
        normalized = int(value)
    except (TypeError, ValueError) as exc:
        raise DoublezeroRequestError(
            f"{field} must be an integer {requirement}",
            field=field,
            value=value,
            allowed=allowed,
        ) from exc
    if normalized < minimum or (maximum is not None and normalized > maximum):
        raise DoublezeroRequestError(
            f"{field} must be an integer {requirement}",
            field=field,
            value=value,
            allowed=allowed,
        )
    return normalized


def _valid_base_url(value: Any) -> str | None:
    raw = str(value or "").strip().rstrip("/")
    return raw if raw.startswith(("https://", "http://")) else None


def _provider_api_base_url(value: Any) -> str:
    normalized = _valid_base_url(value) or DEFAULT_BASE_URL
    head, sep, tail = normalized.partition("://")
    if not sep:
        return f"{DEFAULT_BASE_URL}/api/v1"
    host_and_path = tail.rstrip("/")
    if "/" not in host_and_path:
        return f"{head}://{host_and_path}/api/v1"
    host, path = host_and_path.split("/", 1)
    path = "/" + path.strip("/")
    if path.endswith("/api/v1") or path.endswith("/v1"):
        return f"{head}://{host}{path}"
    if path.endswith("/api"):
        return f"{head}://{host}{path}/v1"
    return f"{head}://{host}{path}"


def _cached_env_value(context: dict[str, Any] | None, key: str) -> str | None:
    """Read the ToolExecutor-prefetched UserEnv snapshot at the DB-less handler boundary."""
    resolved_key = key
    try:
        resolved_key = env_resolver._resolve_runtime_env_key(key)
    except Exception as exc:
        logger.debug("[DoublezeroGPTImage2] Runtime env alias resolution skipped for cached %s: %s", key, exc)
    cache = context_value(context, "_user_env_cache")
    if not isinstance(cache, dict):
        return None
    value = cache.get(resolved_key)
    if value in (None, ""):
        return None
    normalized = str(value).strip()
    return normalized or None


async def _resolve_credentials(params: dict[str, Any], context: dict[str, Any]) -> DoublezeroCredentials | None:
    db = context_value(context, "db")
    user = context_value(context, "user", "current_user")
    user_id = context_value(context, "user_id", "owner_user_id")
    if user_id in (None, "") and user is not None:
        user_id = getattr(user, "user_id", getattr(user, "id", None))
    user_uuid = coerce_user_uuid(user_id)

    cached_api_key = _cached_env_value(context, TOKEN_ENV)
    credential: dict[str, Any] = {}
    if cached_api_key is None:
        try:
            resolved = await env_resolver.get_credential(key=TOKEN_ENV, user_id=user_uuid, db=db)
            if isinstance(resolved, dict):
                credential = resolved
        except Exception as exc:  # pragma: no cover - defensive runtime fallback
            logger.warning("[DoublezeroGPTImage2] credential lookup failed: %s", exc)

    api_key = cached_api_key or credential.get("value")
    if not isinstance(api_key, str) or not api_key.strip():
        try:
            api_key = await env_resolver.get(key=TOKEN_ENV, user_id=user_uuid, db=db)
        except Exception:
            api_key = None
    if not isinstance(api_key, str) or not api_key.strip():
        return None

    explicit_base_url = _valid_base_url(params.get("base_url"))
    credential_base_url = _valid_base_url(credential.get("base_url"))
    cached_base_url = _valid_base_url(_cached_env_value(context, BASE_URL_ENV))
    env_base_url = None
    if explicit_base_url is None and credential_base_url is None and cached_base_url is None:
        try:
            env_base_url = _valid_base_url(await env_resolver.get(key=BASE_URL_ENV, user_id=user_uuid, db=db))
        except Exception:
            env_base_url = None
    base_url = explicit_base_url or credential_base_url or cached_base_url or env_base_url or DEFAULT_BASE_URL
    source = "prefetched_user_env" if cached_api_key is not None else "user_or_system_env"
    if explicit_base_url:
        source = f"{source}+explicit_base_url"
    elif credential_base_url:
        source = "credential_metadata"
    elif cached_base_url:
        source = f"{source}+cached_base_url"
    return DoublezeroCredentials(api_key=api_key.strip(), base_url=base_url, source=source)


def _source_value_and_kind(ref: Any) -> tuple[str | None, str | None]:
    if isinstance(ref, str):
        value = ref.strip()
        return (value, AssetsService.infer_source_kind(value)) if value else (None, None)
    if not isinstance(ref, dict):
        return None, None
    value = str(
        ref.get("value")
        or ref.get("url")
        or ref.get("image_url")
        or ref.get("canonical_url")
        or ref.get("file_url")
        or ref.get("source")
        or ref.get("content")
        or ref.get("b64_json")
        or ""
    ).strip()
    if not value:
        return None, None
    kind = str(ref.get("kind") or ref.get("source_kind") or "").strip() or AssetsService.infer_source_kind(value)
    return value, kind


def _raw_base64_to_data_uri(value: str, *, mime_type: str = "image/png") -> str | None:
    compact = "".join(str(value or "").split())
    if not compact or compact.startswith(("data:", "http://", "https://", "/", "file:")):
        return None
    try:
        base64.b64decode(compact + "=" * (-len(compact) % 4), validate=False)
    except Exception:
        return None
    return f"data:{mime_type};base64,{compact}"


async def _image_data_uri(ref: Any, *, context: dict[str, Any], field: str) -> str:
    value, kind = _source_value_and_kind(ref)
    if not value:
        raise DoublezeroRequestError(f"{field} must contain a non-empty image reference", field=field)
    if value.startswith("data:"):
        header, separator, payload = value.partition(",")
        mime_type = header[5:].split(";", 1)[0].strip().lower()
        if not separator or not payload.strip() or not mime_type.startswith("image/"):
            raise DoublezeroRequestError(f"{field} must be a valid image data URI", field=field)
        return value
    raw_data_uri = _raw_base64_to_data_uri(value)
    if raw_data_uri is not None:
        return raw_data_uri
    if not kind:
        raise DoublezeroRequestError(f"{field} source kind could not be inferred", field=field, value=value)
    try:
        resolved = await resolve_source(
            source_kind=kind,
            source_value=value,
            context=context,
            max_bytes=MAX_INPUT_IMAGE_BYTES,
            download_timeout_seconds=120,
        )
    except AssetContractError as exc:
        raise DoublezeroRequestError(str(exc), field=field, value=value) from exc
    except Exception as exc:
        raise DoublezeroRequestError(f"failed to resolve {field}: {exc}", field=field, value=value) from exc
    if resolved.asset_kind != "image" and not str(resolved.mime_type or "").startswith("image/"):
        raise DoublezeroRequestError(f"{field} must resolve to an image", field=field, value=value)
    mime_type = str(resolved.mime_type or "image/png").split(";", 1)[0].strip() or "image/png"
    encoded = base64.b64encode(resolved.payload_bytes).decode("utf-8")
    return f"data:{mime_type};base64,{encoded}"


def _normalize_request(params: dict[str, Any] | None) -> dict[str, Any]:
    normalized = normalize_image_provider_params(params)
    normalized["prompt"] = str(normalized.get("prompt") or "").strip()
    normalized["action"] = str(normalized.get("action") or "auto").strip().lower()
    normalized["register_asset"] = _coerce_bool(normalized.get("register_asset"), default=True)
    normalized["response_format"] = str(normalized.get("response_format") or "").strip().lower()
    normalized["request_timeout_seconds"] = float(
        normalized.get("request_timeout_seconds") or DEFAULT_REQUEST_TIMEOUT_SECONDS
    )

    raw_images = normalized.get("images")
    if raw_images in (None, ""):
        raw_images = normalized.get("image") or normalized.get("input_image") or normalized.get("reference_image")
    if raw_images in (None, ""):
        images: list[Any] = []
    elif isinstance(raw_images, (list, tuple)):
        images = list(raw_images)
    else:
        images = [raw_images]
    normalized["images"] = images
    return normalized


def _validate_and_resolve_action(params: dict[str, Any]) -> str:
    prompt = str(params.get("prompt") or "")
    if not prompt:
        raise DoublezeroRequestError("prompt is required", field="prompt")
    action = str(params.get("action") or "auto")
    if action not in _VALID_ACTIONS:
        raise DoublezeroRequestError(
            f"action must be one of {sorted(_VALID_ACTIONS)}",
            field="action",
            value=action,
            allowed=sorted(_VALID_ACTIONS),
        )
    images = list(params.get("images") or [])
    if len(images) > 1:
        raise DoublezeroRequestError(
            "Doublezero GPT Image 2 edit accepts exactly one source image",
            field="images",
            value=len(images),
            allowed=[0, 1],
        )
    resolved_action = "edit" if action == "edit" or (action == "auto" and images) else "generate"
    if resolved_action == "edit" and not images:
        raise DoublezeroRequestError("edit action requires one source image", field="images")
    if action == "generate" and images:
        raise DoublezeroRequestError("generate action does not accept source images", field="images", value=len(images))
    if params.get("mask") not in (None, "") and resolved_action != "edit":
        raise DoublezeroRequestError("mask is supported only for edit action", field="mask")
    response_format = str(params.get("response_format") or "")
    if resolved_action == "edit":
        # The documented edit contract always returns b64_json, regardless of a
        # caller-supplied response_format.
        params["response_format"] = "b64_json"
    else:
        response_format = response_format or "url"
        if response_format not in _RESPONSE_FORMATS:
            raise DoublezeroRequestError(
                f"response_format must be one of {sorted(_RESPONSE_FORMATS)}",
                field="response_format",
                value=response_format,
                allowed=sorted(_RESPONSE_FORMATS),
            )
        params["response_format"] = response_format
    timeout = params.get("request_timeout_seconds")
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout < 1 or timeout > 600:
        raise DoublezeroRequestError(
            "request_timeout_seconds must be between 1 and 600",
            field="request_timeout_seconds",
            value=timeout,
            allowed=[1, 600],
        )
    return resolved_action


def _build_generation_payload(params: dict[str, Any]) -> dict[str, Any]:
    model = str(params.get("model") or GENERATION_MODEL).strip()
    if model != GENERATION_MODEL:
        raise DoublezeroRequestError(
            f"text generation requires model={GENERATION_MODEL}",
            field="model",
            value=model,
            allowed=[GENERATION_MODEL],
        )
    size = str(params.get("size") or "1024x1024").strip().lower()
    if size not in _GENERATION_SIZES:
        raise DoublezeroRequestError(
            f"size must be one of {sorted(_GENERATION_SIZES)}",
            field="size",
            value=size,
            allowed=sorted(_GENERATION_SIZES),
        )
    quality = str(params.get("quality") or "standard").strip().lower()
    if quality not in _GENERATION_QUALITIES:
        raise DoublezeroRequestError(
            f"generation quality must be one of {sorted(_GENERATION_QUALITIES)}",
            field="quality",
            value=quality,
            allowed=sorted(_GENERATION_QUALITIES),
        )
    n = _coerce_int(params.get("n"), default=1, field="n", minimum=1)
    return {
        "model": GENERATION_MODEL,
        "prompt": params["prompt"],
        "size": size,
        "quality": quality,
        "n": n,
        "response_format": params["response_format"],
    }


async def _build_edit_payload(params: dict[str, Any], *, context: dict[str, Any]) -> dict[str, Any]:
    prompt = str(params.get("prompt") or "")
    model = str(params.get("model") or EDIT_MODEL).strip()
    if model != EDIT_MODEL:
        raise DoublezeroRequestError(
            f"image editing requires model={EDIT_MODEL}",
            field="model",
            value=model,
            allowed=[EDIT_MODEL],
        )
    # Doublezero documents edit size=1024x1024 and quality=low as server-fixed.
    # Caller-supplied size/quality values are therefore intentionally ignored.
    image = await _image_data_uri(params["images"][0], context=context, field="images[0]")
    payload: dict[str, Any] = {
        "model": EDIT_MODEL,
        "prompt": prompt,
        "image": image,
        "size": _EDIT_SIZE,
        "response_format": "b64_json",
    }
    if params.get("mask") not in (None, ""):
        payload["mask"] = await _image_data_uri(params["mask"], context=context, field="mask")
    return payload


async def _post_json(
    *,
    credentials: DoublezeroCredentials,
    path: str,
    payload: dict[str, Any],
    timeout_seconds: float,
) -> tuple[int, Any]:
    url = f"{_provider_api_base_url(credentials.base_url)}{path}"
    async with httpx.AsyncClient(timeout=httpx.Timeout(timeout_seconds)) as client:
        response = await client.post(url, headers=json_auth_headers(credentials.api_key), json=payload)
    try:
        response_payload = response.json()
    except Exception:
        response_payload = {"text": str(getattr(response, "text", ""))[:2000]}
    return int(getattr(response, "status_code", 500) or 500), response_payload


def _parse_data_url(value: str, *, default_mime_type: str = "image/png") -> tuple[str, str]:
    text = str(value or "").strip()
    if not text.startswith("data:") or "," not in text:
        return default_mime_type, text
    header, payload = text.split(",", 1)
    mime_type = header[5:].split(";", 1)[0].strip() or default_mime_type
    return mime_type, payload.strip()


def _extract_provider_images(response_payload: Any) -> list[dict[str, Any]]:
    if isinstance(response_payload, dict):
        raw_items = response_payload.get("data")
        if not isinstance(raw_items, list):
            raw_items = response_payload.get("images")
        if not isinstance(raw_items, list):
            raw_items = [response_payload]
    elif isinstance(response_payload, list):
        raw_items = response_payload
    else:
        raw_items = []

    images: list[dict[str, Any]] = []
    for raw_item in raw_items:
        if isinstance(raw_item, str) and raw_item.strip():
            if raw_item.strip().startswith(("http://", "https://")):
                images.append({"url": raw_item.strip(), "mime_type": "image/png"})
            else:
                mime_type, payload = _parse_data_url(raw_item)
                images.append({"b64_json": payload, "mime_type": mime_type})
            continue
        if not isinstance(raw_item, dict):
            continue
        url = raw_item.get("url") or raw_item.get("image_url")
        b64_value = raw_item.get("b64_json") or raw_item.get("base64") or raw_item.get("data")
        mime_type = str(raw_item.get("mime_type") or raw_item.get("content_type") or "image/png").split(";", 1)[0]
        item: dict[str, Any] = {"mime_type": mime_type or "image/png"}
        if isinstance(url, str) and url.strip():
            item["url"] = url.strip()
        elif isinstance(b64_value, str) and b64_value.strip():
            parsed_mime, payload = _parse_data_url(b64_value, default_mime_type=item["mime_type"])
            item["b64_json"] = payload
            item["mime_type"] = parsed_mime
        else:
            continue
        revised_prompt = raw_item.get("revised_prompt")
        if isinstance(revised_prompt, str) and revised_prompt.strip():
            item["revised_prompt"] = revised_prompt.strip()
        images.append(item)
    return images


def _context_asset_scope(context: dict[str, Any]) -> dict[str, str | None]:
    user = context_value(context, "user", "current_user")
    user_id = context_value(context, "user_id", "owner_user_id")
    if user_id in (None, "") and user is not None:
        user_id = getattr(user, "user_id", getattr(user, "id", None))
    owner_ai_instance_id = context_value(context, "ai_instance_id", "owner_ai_instance_id", "current_ai_instance_id")
    source_execution_id = context_value(context, "execution_id", "source_execution_id")
    session_id = context_value(context, "session_id")
    project_id = context_value(context, "project_id")
    return {
        "user_id": str(user_id) if user_id not in (None, "") else None,
        "owner_ai_instance_id": str(owner_ai_instance_id) if owner_ai_instance_id not in (None, "") else None,
        "created_by_ai_instance_id": str(owner_ai_instance_id) if owner_ai_instance_id not in (None, "") else None,
        "session_id": str(session_id) if session_id not in (None, "") else None,
        "project_id": str(project_id) if project_id not in (None, "") else None,
        "source_execution_id": str(source_execution_id) if source_execution_id not in (None, "") else None,
    }


def _remote_asset(url: str, *, model: str, prompt: str) -> dict[str, Any]:
    return {
        "asset_kind": "image",
        "url": url,
        "canonical_url": url,
        "source_url": url,
        "mime_type": "image/png",
        "source": "remote_url",
        "registered_by": CONNECTOR_ID,
        "registration_mode": "descriptor_only",
        "model": model,
        "prompt": prompt,
    }


def _data_asset(data_url: str, *, mime_type: str, model: str, prompt: str) -> dict[str, Any]:
    return {
        "asset_kind": "image",
        "url": data_url,
        "canonical_url": data_url,
        "mime_type": mime_type,
        "source": "base64_image",
        "registered_by": CONNECTOR_ID,
        "registration_mode": "descriptor_only",
        "model": model,
        "prompt": prompt,
    }


async def _materialize_image(
    image: dict[str, Any],
    *,
    register_asset: bool,
    context: dict[str, Any],
    prompt: str,
    model: str,
    index: int,
) -> tuple[dict[str, Any], list[str]]:
    warnings: list[str] = []
    remote_url = str(image.get("url") or "").strip()
    b64_payload = str(image.get("b64_json") or "").strip()
    mime_type = str(image.get("mime_type") or "image/png").strip() or "image/png"
    if not register_asset:
        if remote_url:
            return _remote_asset(remote_url, model=model, prompt=prompt), warnings
        data_url = f"data:{mime_type};base64,{b64_payload}"
        return _data_asset(data_url, mime_type=mime_type, model=model, prompt=prompt), warnings

    try:
        from kait_os_main.modules.image_manager.services.storage import StorageService

        storage = StorageService()
        scope = _context_asset_scope(context)
        if remote_url:
            stored = await storage.save_downloaded_image(
                image_url=remote_url,
                title=f"Doublezero GPT Image 2 {index}",
                description="Doublezero GPT Image 2 generated/edited image",
                source="doublezero_gpt_image_2",
                prompt=prompt,
                model=model,
                asset_role="generated_output",
                **scope,
            )
            registration_mode = "image_storage_download"
        else:
            stored = await storage.save_base64_image(
                b64_data=b64_payload,
                source="doublezero_gpt_image_2",
                title=f"Doublezero GPT Image 2 {index}",
                description="Doublezero GPT Image 2 generated/edited image",
                prompt=prompt,
                model=model,
                mime_type=mime_type,
                asset_role="generated_output",
                **scope,
            )
            registration_mode = "image_storage_base64"
        if isinstance(stored, dict) and stored.get("success") is True:
            image_id = stored.get("image_id") or stored.get("asset_id") or stored.get("id")
            url = stored.get("url") or (f"/api/v1/image-search/assets/{image_id}" if image_id else None)
            if isinstance(url, str) and url.strip():
                return {
                    "asset_kind": "image",
                    "asset_id": image_id,
                    "image_id": image_id,
                    "url": url,
                    "canonical_url": url,
                    "source_url": remote_url or None,
                    "mime_type": mime_type,
                    "source": "doublezero_gpt_image_2",
                    "registered_by": CONNECTOR_ID,
                    "registration_mode": registration_mode,
                    "model": model,
                    "prompt": prompt,
                }, warnings
        warnings.append(f"image storage returned no canonical URL for output {index}: {stored}")
    except Exception as exc:
        warnings.append(f"image storage failed for output {index}; using descriptor-only output: {exc}")

    if remote_url:
        return _remote_asset(remote_url, model=model, prompt=prompt), warnings
    data_url = f"data:{mime_type};base64,{b64_payload}"
    return _data_asset(data_url, mime_type=mime_type, model=model, prompt=prompt), warnings


async def doublezero_gpt_image_2(
    params: dict[str, Any] | None = None,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Generate or edit one or more images through Doublezero's JSON API."""

    normalized = _normalize_request(params)
    execution_context = _execution_context(context)
    try:
        resolved_action = _validate_and_resolve_action(normalized)
        if resolved_action == "edit":
            request_payload = await _build_edit_payload(normalized, context=execution_context)
            api_path = IMAGE_EDITS_PATH
        else:
            request_payload = _build_generation_payload(normalized)
            api_path = IMAGE_GENERATIONS_PATH
    except DoublezeroRequestError as exc:
        return tool_error(ACTION, "invalid_image_request", str(exc), detail=exc.detail, status_code=400)
    except Exception as exc:
        return tool_error(ACTION, "invalid_image_request", str(exc), status_code=400)

    credentials = await _resolve_credentials(normalized, execution_context)
    if credentials is None:
        return tool_error(
            ACTION,
            "authentication_missing",
            f"{TOKEN_ENV} is required for Doublezero GPT Image 2",
            detail={"env_keys": [TOKEN_ENV]},
            status_code=401,
        )

    try:
        status_code, response_payload = await _post_json(
            credentials=credentials,
            path=api_path,
            payload=request_payload,
            timeout_seconds=float(normalized["request_timeout_seconds"]),
        )
    except Exception as exc:
        is_timeout = isinstance(exc, httpx.TimeoutException)
        return tool_error(
            ACTION,
            "provider_request_failed",
            f"Doublezero GPT Image 2 request failed: {exc}",
            detail={
                "provider": CONNECTOR_ID,
                "resolved_action": resolved_action,
                "api_path": api_path,
                "timeout_type": type(exc).__name__ if is_timeout else None,
            },
            status_code=504 if is_timeout else 502,
        )

    if status_code >= 400:
        return tool_error(
            ACTION,
            "provider_http_error",
            f"Doublezero GPT Image 2 failed with HTTP {status_code}",
            detail={
                "provider": CONNECTOR_ID,
                "resolved_action": resolved_action,
                "api_path": api_path,
                "provider_response": response_payload,
            },
            status_code=status_code,
        )

    provider_images = _extract_provider_images(response_payload)
    if not provider_images:
        return tool_error(
            ACTION,
            "provider_output_missing",
            "Doublezero GPT Image 2 returned no image URL or base64 image",
            detail={"resolved_action": resolved_action, "api_path": api_path},
            status_code=502,
        )

    model = str(request_payload.get("model") or (EDIT_MODEL if resolved_action == "edit" else GENERATION_MODEL))
    assets: list[dict[str, Any]] = []
    image_urls: list[str] = []
    studio_segments: list[dict[str, Any]] = []
    warnings: list[str] = []
    revised_prompts: list[str] = []
    for index, provider_image in enumerate(provider_images, start=1):
        asset, asset_warnings = await _materialize_image(
            provider_image,
            register_asset=bool(normalized["register_asset"]),
            context=execution_context,
            prompt=normalized["prompt"],
            model=model,
            index=index,
        )
        warnings.extend(asset_warnings)
        url = asset_url(asset)
        if not url:
            return tool_error(
                ACTION,
                "asset_registration_failed",
                "Doublezero image was generated but no retrievable image URL could be produced",
                detail={"index": index, "warnings": warnings},
                status_code=500,
            )
        image_urls.append(url)
        public_asset = public_asset_descriptor(asset)
        public_asset["model"] = model
        assets.append(public_asset)
        studio_segments.append(
            {
                "type": "image_generation",
                "origin": CONNECTOR_ID,
                "image_url": url,
                "url": url,
                "mime_type": asset.get("mime_type") or provider_image.get("mime_type") or "image/png",
                "asset_id": asset.get("asset_id") or asset.get("image_id"),
                "model": model,
            }
        )
        revised_prompt = provider_image.get("revised_prompt")
        if isinstance(revised_prompt, str) and revised_prompt.strip():
            revised_prompts.append(revised_prompt.strip())

    data: dict[str, Any] = {
        "provider": CONNECTOR_ID,
        "model": model,
        "resolved_action": resolved_action,
        "api_path": api_path,
        "image_url": image_urls[0],
        "image_urls": image_urls,
        "images": provider_images if all("b64_json" not in item for item in provider_images) else [],
        "assets": assets,
        "studio_segments": studio_segments,
        "input_image_count": len(normalized["images"]),
        "has_mask": normalized.get("mask") not in (None, ""),
        "response_format": normalized["response_format"],
    }
    if revised_prompts:
        data["revised_prompts"] = revised_prompts
    if isinstance(response_payload, dict) and isinstance(response_payload.get("usage"), dict):
        data["usage"] = dict(response_payload["usage"])

    if isinstance(response_payload, dict):
        created = response_payload.get("created")
        if isinstance(created, (int, float)) and not isinstance(created, bool):
            data["created"] = created

    return tool_success(
        ACTION,
        data,
        summary=f"{resolved_action} completed via Doublezero {model}",
        warnings=warnings if warnings else None,
    )


__all__ = [
    "ACTION",
    "BASE_URL_ENV",
    "CONNECTOR_ID",
    "DEFAULT_BASE_URL",
    "EDIT_MODEL",
    "GENERATION_MODEL",
    "TOKEN_ENV",
    "DoublezeroCredentials",
    "DoublezeroRequestError",
    "doublezero_gpt_image_2",
]
