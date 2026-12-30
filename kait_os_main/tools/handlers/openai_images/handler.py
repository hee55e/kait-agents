from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import os
import re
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
from kait_os_main.core.common.image_media_type import parse_base64_data_url
from kait_os_main.core.common.utils import get_attachment_content, get_attachment_mime_type
from kait_os_main.services.assets import get_assets_service
from kait_os_main.services.assets.contracts import (
    INTERNAL_SOURCE_KIND_LOCAL_PATH,
    SOURCE_KIND_ATTACHMENT_URL,
    SOURCE_KIND_DATA_URL,
    SOURCE_KIND_FILES_URL,
    SOURCE_KIND_HTTP_URL,
    SOURCE_KIND_RUNTIME_ASSET_URL,
    SOURCE_KIND_WORKSPACE_PATH,
    parse_runtime_asset_url,
    parse_asset_uri,
)
from kait_os_main.services.assets.source_resolver import resolve_source
from kait_os_main.tools.tool_context import get_tool_execution_context
from kait_os_main.tools.utcp_locator import get_utcp_input_default

logger = logging.getLogger(__name__)

CONNECTOR_ID = "openai"
TOKEN_ENV = "OPENAI_API_KEY"
DEFAULT_BASE_URL = "https://api.openai.com/v1"
BASE_URL_ENV = "OPENAI_BASE_URL"
IMAGE_GENERATIONS_PATH = "/images/generations"
IMAGE_EDITS_PATH = "/images/edits"
DEFAULT_IMAGE_MODEL = get_utcp_input_default("openai_generate_image", "model")
OAUTH_DEFAULT_IMAGE_MODEL = get_utcp_input_default("openai_generate_image", "model", auth_mode="oauth")
LEGACY_GPT_IMAGE_2_MODEL = "gpt-image-2"
DEFAULT_OUTPUT_FORMAT = "png"
DEFAULT_REQUEST_TIMEOUT_SECONDS_BY_QUALITY: dict[str, float] = {
    "low": 120.0,
    "medium": 180.0,
    "auto": 180.0,
    "high": 360.0,
    "xhigh": 360.0,
    "max": 360.0,
}

VALID_ACTIONS = {"auto", "generate", "edit"}
VALID_QUALITIES = {"low", "medium", "high", "auto"}
VALID_OUTPUT_FORMATS = {"png", "jpeg", "webp"}
IMAGE_26_MODELS = {"gpt-image-2.6-flare", "gpt-image-2.6-sunburst"}
IMAGE_25_MODELS = {"gpt-image-2.5-flare", "gpt-image-2.5-sunburst", "gpt-image-2.5-flare-2026-09-08", "gpt-image-2.5-sunburst-2026-09-08"}
EXTENDED_QUALITIES = VALID_QUALITIES | {"xhigh", "max"}
EXTENDED_OUTPUT_FORMATS = VALID_OUTPUT_FORMATS | {"gif", "svg"}
OAUTH_UNSERIALIZED_FIELDS = {"markup", "svg", "safety_identifier", "user"}
VALID_BACKGROUNDS = {"auto", "opaque", "transparent"}
VALID_MODERATION = {"auto", "low"}
ASPECT_RATIO_SIZE_ALIASES: dict[str, str] = {
    "1:1": "1024x1024",
    "3:2": "1536x1024",
    "2:3": "1024x1536",
    "4:3": "1536x1152",
    "3:4": "1152x1536",
    "16:9": "2048x1152",
    "9:16": "1152x2048",
    "1:3": "1024x3072",
    "3:1": "3072x1024",
}
MASK_ROLES = {"mask", "image_mask", "input_image_mask"}
IMAGE_MIME_PREFIX = "image/"
OPENAI_OAUTH_ACCESS_TOKEN_ENV = "OPENAI_OAUTH_ACCESS_TOKEN"
OAUTH_AUTH_MODES = {"oauth", "device_code"}
API_KEY_AUTH_MODE = "api_key"
AUTO_AUTH_MODE = "auto"
# OAuth invocation models are account-dependent; never guess a public API default.
VALID_AUTH_MODES = {AUTO_AUTH_MODE, API_KEY_AUTH_MODE, *OAUTH_AUTH_MODES}


class ImageRequestValidationError(ValueError):
    def __init__(self, message: str, *, field: str, value: Any, allowed: list[Any] | None = None) -> None:
        super().__init__(message)
        self.detail: dict[str, Any] = {"field": field, "value": value}
        if allowed is not None:
            self.detail["allowed"] = allowed


async def _resolve_user_env_value(key: str, *, db: Any, user_id: Any, label: str) -> str | None:
    """Resolve a user-scoped env value without falling through to process env.

    ``EnvIntegration.get()`` intentionally falls back to process env for generic
    call sites. The OpenAI image connector must fail closed when a user-scoped
    execution has no connector/UserEnv token, while still honoring runtime env
    key aliases configured by Generate binding sets.
    """
    if db is None or user_id is None:
        return None
    resolved_key = key
    try:
        resolved_key = env_resolver._resolve_runtime_env_key(key)
    except Exception as exc:
        logger.debug("[OpenAIImages] Runtime env alias resolution skipped for %s: %s", key, exc)
    try:
        from kait_os_main.services.system.user_env_service import UserEnvService

        value = await UserEnvService.get_env(db, user_id, resolved_key)
        if value:
            return str(value)
    except Exception as exc:
        logger.warning("[OpenAIImages] User-scoped OpenAI %s lookup failed: %s", label, exc)
    return None


def _cached_env_value(context: dict[str, Any] | None, key: str) -> str | None:
    resolved_key = key
    try:
        resolved_key = env_resolver._resolve_runtime_env_key(key)
    except Exception as exc:
        logger.debug("[OpenAIImages] Runtime env alias resolution skipped for cached %s: %s", key, exc)
    cache = _context_value(context, "_user_env_cache")
    if not isinstance(cache, dict):
        return None
    value = cache.get(resolved_key)
    if value in (None, ""):
        return None
    normalized = str(value).strip()
    return normalized or None


async def _resolve_api_key(context: dict[str, Any] | None) -> str | None:
    cached_token = _cached_env_value(context, TOKEN_ENV)
    if cached_token:
        return cached_token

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
        except Exception as exc:
            logger.warning("[OpenAIImages] User-scoped OpenAI connector token lookup failed: %s", exc)

        token = await _resolve_user_env_value(TOKEN_ENV, db=db, user_id=user_id, label="env token")
        if token:
            return token
        return None

    token = await env_resolver.get(key=TOKEN_ENV, user_id=user_id, db=db)
    if token:
        return str(token)

    token = os.environ.get(TOKEN_ENV)
    return token.strip() if token else None


def _normalize_auth_mode(value: Any) -> str:
    normalized = str(value or "").strip().lower()
    aliases = {
        "": AUTO_AUTH_MODE,
        "default": AUTO_AUTH_MODE,
        "automatic": AUTO_AUTH_MODE,
        "apikey": API_KEY_AUTH_MODE,
        "api-key": API_KEY_AUTH_MODE,
        "key": API_KEY_AUTH_MODE,
    }
    normalized = aliases.get(normalized, normalized)
    if normalized not in VALID_AUTH_MODES:
        raise ImageRequestValidationError(
            f"auth_mode must be one of {sorted(VALID_AUTH_MODES)}",
            field="auth_mode",
            value=value,
            allowed=sorted(VALID_AUTH_MODES),
        )
    return normalized


def _oauth_profile_id(params: dict[str, Any]) -> str | None:
    value = params.get("oauth_profile_id") or params.get("oauth_profile")
    normalized = str(value or "").strip()
    return normalized or None


def _explicit_api_key(params: dict[str, Any]) -> str | None:
    value = params.get("api_key")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _execution_user_id(context: dict[str, Any] | None) -> Any | None:
    raw = _context_value(context, "user", "current_user", "user_id", "owner_user_id", "current_user_id")
    if isinstance(raw, dict):
        raw = raw.get("user_id") or raw.get("id")
    elif raw is not None and not isinstance(raw, (str, int)):
        raw = getattr(raw, "user_id", getattr(raw, "id", raw))
    if raw in (None, ""):
        return None
    return _coerce_user_uuid(raw) or str(raw)


class OAuthCredentialLookupError(RuntimeError):
    """Secret-free failure distinct from an account with no stored token."""


async def _resolve_oauth_token(
    *,
    auth_mode: str,
    oauth_profile_id: str | None,
    context: dict[str, Any] | None,
) -> Any | None:
    user_id = _execution_user_id(context)
    if user_id is not None:
        try:
            from kait_os_main.services.oauth.provider_oauth_service import ProviderOAuthService

            return await asyncio.to_thread(
                ProviderOAuthService.get_access_token_sync,
                CONNECTOR_ID,
                user_id,
                profile_id=oauth_profile_id,
                auth_mode=auth_mode,
            )
        except Exception as exc:
            logger.warning("[OpenAIImages] OpenAI OAuth token lookup failed (%s)", type(exc).__name__)
            # Account-scoped failure must not select another account's token.
            raise OAuthCredentialLookupError("OpenAI OAuth profile lookup failed; retry or reconnect the selected profile") from None

    if oauth_profile_id:
        return None

    cached_token = _cached_env_value(context, OPENAI_OAUTH_ACCESS_TOKEN_ENV)
    env_token = cached_token or os.environ.get(OPENAI_OAUTH_ACCESS_TOKEN_ENV)
    if isinstance(env_token, str) and env_token.strip():
        from types import SimpleNamespace

        return SimpleNamespace(
            access_token=env_token.strip(),
            account_id=_cached_env_value(context, "OPENAI_OAUTH_ACCOUNT_ID") or os.environ.get("OPENAI_OAUTH_ACCOUNT_ID"),
            base_url=None,
            resource_url=None,
        )
    return None


def _oauth_runtime_scope(context: dict[str, Any] | None) -> dict[str, Any]:
    scope: dict[str, Any] = {}
    for target_key, source_keys in (
        ("runtime_user_id", ("user_id", "owner_user_id", "current_user_id")),
        ("runtime_ai_instance_id", ("ai_instance_id", "owner_ai_instance_id", "current_ai_instance_id")),
        ("runtime_session_id", ("session_id",)),
    ):
        value = _context_value(context, *source_keys)
        if value not in (None, ""):
            scope[target_key] = str(value)
    if "runtime_user_id" not in scope:
        user_id = _execution_user_id(context)
        if user_id is not None:
            scope["runtime_user_id"] = str(user_id)
    return scope


def _upload_data_url(upload: tuple[str, bytes, str]) -> str:
    _filename, image_bytes, mime_type = upload
    encoded = base64.b64encode(image_bytes).decode("ascii")
    return f"data:{mime_type or 'image/png'};base64,{encoded}"


def _oauth_public_asset(image: dict[str, Any]) -> dict[str, Any] | None:
    asset = image.get("asset") if isinstance(image.get("asset"), dict) else image
    if not isinstance(asset, dict):
        return None
    public = _public_asset_descriptor(asset)
    if public:
        return public
    url = _asset_url(asset)
    return {"asset_kind": "image", "url": url} if url else None


def image_api_option_constraints(options: dict[str, Any], *, edit: bool = False) -> dict[str, dict[str, Any]]:
    """Credential-free model/format admission; catalog presence is not entitlement."""
    if str(options.get("auth_mode") or options.get("auth_method") or "").strip().lower() in OAUTH_AUTH_MODES:
        return oauth_image_option_constraints(options)
    model = options.get("model", DEFAULT_IMAGE_MODEL)
    model = model if isinstance(model, str) else ""
    modern = model in IMAGE_26_MODELS
    fmt = options.get("output_format", DEFAULT_OUTPUT_FORMAT)
    fmt = fmt if isinstance(fmt, str) else ""
    constraints: dict[str, dict[str, Any]] = {
        "size": {"type": "string", "pattern": r"^(auto|[1-9][0-9]*x[1-9][0-9]*)$"},
        "quality": {"enum": sorted(EXTENDED_QUALITIES if model in IMAGE_26_MODELS | IMAGE_25_MODELS else VALID_QUALITIES)},
        "output_format": {"enum": sorted((EXTENDED_OUTPUT_FORMATS - ({"svg"} if edit else set())) if modern else VALID_OUTPUT_FORMATS)},
    }
    if not modern:
        for key in ("frame_count", "frame_duration_ms", "svg"):
            constraints[key] = {"not": {}}
    if model not in IMAGE_26_MODELS | IMAGE_25_MODELS:
        constraints["markup"] = {"not": {}}
    # Responses documents complexity without a model allowlist. Preserve explicit
    # intent and let the selected upstream model/account determine support.
    constraints["complexity"] = {"type": "string", "enum": ["low", "medium", "high"]}
    constraints["frame_count"] = {**constraints.get("frame_count", {}), "type": "integer", "minimum": 2, "maximum": 16}
    constraints["frame_duration_ms"] = {**constraints.get("frame_duration_ms", {}), "type": "integer", "minimum": 20, "maximum": 2000}
    if fmt != "gif":
        constraints.update({"frame_count": {"not": {}}, "frame_duration_ms": {"not": {}}})
    if fmt != "svg":
        constraints["svg"] = {"not": {}}
    if fmt in {"svg", "gif"} or (modern and fmt not in {"jpeg", "webp"}):
        constraints["output_compression"] = {"not": {}}
    if fmt == "svg":
        constraints["n"] = {"enum": [1]}
    if fmt == "gif" or "markup" in options:
        constraints["mask"] = {"not": {}}
        constraints["input_image_mask"] = {"not": {}}
    if edit is False and options.get("action") == "generate":
        constraints["markup"] = {"not": {}}
    return constraints


def oauth_image_option_constraints(options: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    """Serializer limits, not model entitlement: selected model IDs pass upstream."""
    options = options or {}
    raw_format = options.get("output_format", DEFAULT_OUTPUT_FORMAT)
    fmt = raw_format if isinstance(raw_format, str) else ""
    constraints = {
        "n": {"type": "integer", "minimum": 1, "maximum": 1, "enum": [1]},
        "mask": {"not": {}},
        "input_image_mask": {"not": {}},
        "size": {"type": "string", "pattern": r"^(auto|[1-9][0-9]*x[1-9][0-9]*)$"},
        "output_format": {"enum": sorted(VALID_OUTPUT_FORMATS | {"gif"})},
        "quality": {"enum": sorted(EXTENDED_QUALITIES)},
        "complexity": {"type": "string", "enum": ["low", "medium", "high"]},
        "frame_count": {"type": "integer", "minimum": 2, "maximum": 16},
        "frame_duration_ms": {"type": "integer", "minimum": 20, "maximum": 2000},
        **{key: {"not": {}} for key in OAUTH_UNSERIALIZED_FIELDS | {"stream", "partial_images"}},
    }
    if fmt != "gif":
        constraints.update({"frame_count": {"not": {}}, "frame_duration_ms": {"not": {}}})
    if fmt not in {"jpeg", "webp"}:
        constraints["output_compression"] = {"not": {}}
    return constraints


def oauth_image_option_error(payload_params: dict[str, Any], *, has_mask: bool = False) -> dict[str, str] | None:
    """Pure transport constraint shared with Generate's pre-dispatch resolver."""
    constraints = oauth_image_option_constraints(payload_params)
    unsupported = [key for key, schema in constraints.items() if schema.get("not") == {}]
    if has_mask:
        return {"field": "mask", "message": "mask is not yet supported by the OpenAI Codex OAuth image-generation transport"}
    for key in unsupported:
        if key in payload_params:
            if key == "output_compression":
                return {"field": key, "message": "output_compression requires output_format=jpeg or webp, not PNG/GIF/SVG"}
            if key in {"frame_count", "frame_duration_ms"}:
                return {"field": key, "message": f"{key} requires output_format=gif"}
            return {"field": key, "message": f"{key} is not implemented by KAIT's current Codex OAuth image serializer; use the API-key Image API branch for its supported features"}
    from jsonschema import Draft202012Validator
    for key, schema in constraints.items():
        if key in payload_params and not Draft202012Validator(schema).is_valid(payload_params[key]):
            if key == "n":
                return {"field": key, "message": "n must be the integer 1 when using KAIT's Codex OAuth image-generation transport"}
            allowed = schema.get("enum")
            guidance = "Choose one of: " + ", ".join(str(value) for value in allowed) if allowed else "Use a value within the documented type and range"
            return {"field": key, "message": f"Invalid {key} for KAIT's current Codex OAuth image serializer. {guidance}; this is local validation, not an upstream model/account rejection"}
    raw_size = payload_params.get("size")
    if raw_size not in (None, ""):
        from kait_os_main.core.llm_direct.providers.openai.modules.tools import OpenAIProviderToolsMixin
        model = _resolve_image_model(payload_params)
        wire_size = OpenAIProviderToolsMixin._normalize_image_generation_size(raw_size, image_model=model, output_format=payload_params.get("output_format"))
        if wire_size is None:
            return {"field": "size", "message": f"Requested size {raw_size} cannot be serialized by KAIT's current Responses image transport (requested model {model}). This is local validation, not an upstream model/account rejection. Choose a serializable size or omit size; no resizing/upscaling is performed."}
    return None


def _image_output_size_report(requested_size: Any, images: list[dict[str, Any]]) -> tuple[dict[str, Any], list[str]]:
    """Report observed bytes separately from requested/provider-declared dimensions."""
    requested = str(requested_size or "auto").strip().lower()
    outputs: list[dict[str, Any]] = []
    warnings: list[str] = []
    for index, image in enumerate(images or [{}], start=1):
        width, height = image.get("width"), image.get("height")
        actual = f"{width}x{height}" if isinstance(width, int) and isinstance(height, int) and width > 0 and height > 0 else None
        matches = actual == requested if actual and requested != "auto" else None
        outputs.append({"index": index, "actual_size": actual, "size_source": image.get("size_source"), "matches_requested_size": matches})
        if matches is False:
            warnings.append(f"Image {index}: requested {requested}, actual {actual}; the provider did not deliver the requested dimensions. Output was not resized or upscaled; quality does not guarantee pixel dimensions.")
        elif actual is None:
            warnings.append(f"Image {index}: actual pixel dimensions are unverified (requested {requested}); do not assume print-size compliance. Output was not resized or upscaled.")
    return {"requested_size": requested, "outputs": outputs}, warnings


def _image_byte_dimensions(payload: bytes) -> dict[str, Any]:
    try:
        from kait_os_main.modules.image_manager.services.storage_image_ops import extract_image_info
        info = extract_image_info(payload)
        return {"width": info["width"], "height": info["height"], "size_source": "provider_response_bytes"}
    except Exception:
        return {}


async def _run_oauth_image_generation(
    *,
    payload_params: dict[str, Any],
    execution_context: dict[str, Any],
    image_uploads: list[tuple[str, bytes, str]],
    mask_upload: tuple[str, bytes, str] | None,
    resolved_action: str,
    selected_context_attachment_count: int,
    upload_warnings: list[str],
    auth_mode: str,
    oauth_profile_id: str | None,
    oauth_token_result: Any,
) -> dict[str, Any]:
    action = "generate_image"
    option_error = oauth_image_option_error(payload_params, has_mask=mask_upload is not None)
    if option_error:
        return _error(
            action,
            "unsupported_oauth_image_option",
            option_error["message"],
            detail={"field": option_error["field"], "auth_mode": auth_mode},
            status_code=400,
        )
    if payload_params.get("register_asset") is False:
        upload_warnings.append(
            "register_asset=false is ignored for OpenAI Codex OAuth because provider-native image results are persisted before they are emitted"
        )

    access_token = getattr(oauth_token_result, "access_token", None)
    if not isinstance(access_token, str) or not access_token.strip():
        return _error(
            action,
            "missing_oauth_credential",
            f"{OPENAI_OAUTH_ACCESS_TOKEN_ENV} or a stored OpenAI OAuth profile is required",
            detail={"provider": CONNECTOR_ID, "auth_mode": auth_mode, "oauth_profile_id": oauth_profile_id},
            status_code=401,
        )

    expires_at = getattr(oauth_token_result, "expires_at", None)
    if isinstance(expires_at, (int, float)) and expires_at > 0 and expires_at <= time.time() * 1000:
        return _error(
            action,
            "expired_oauth_credential",
            "OpenAI OAuth credential is expired after refresh; reconnect the selected profile",
            detail={"provider": CONNECTOR_ID, "auth_mode": auth_mode, "oauth_profile_id": oauth_profile_id},
            status_code=401,
        )

    from kait_os_main.core.llm_direct import DirectLLM
    from kait_os_main.schemas.message import Message

    image_model = _resolve_image_model(payload_params, auth_mode=auth_mode)
    responses_model = str(
        payload_params.get("oauth_responses_model")
        or payload_params.get("responses_model")
        or ""
    ).strip()
    if not responses_model:
        return _error(
            action, "missing_oauth_responses_model",
            "Select a ChatGPT/Codex-supported invocation model in oauth_responses_model (separate from the image model)",
            detail={"provider": CONNECTOR_ID, "auth_mode": auth_mode, "oauth_profile_id": oauth_profile_id, "field": "oauth_responses_model"},
            status_code=400,
        )
    tool_config: dict[str, Any] = {
        "enabled": True,
        "model": image_model,
        "action": resolved_action,
    }
    for source_key, target_key in (
        ("complexity", "complexity"),
        ("quality", "quality"),
        ("size", "size"),
        ("background", "background"),
        ("moderation", "moderation"),
        ("output_format", "output_format"),
        ("frame_count", "frame_count"),
        ("frame_duration_ms", "frame_duration_ms"),
        ("output_compression", "output_compression"),
    ):
        value = payload_params.get(source_key)
        if value not in (None, ""):
            tool_config[target_key] = value

    provider_config: dict[str, Any] = {
        "auth_mode": auth_mode,
        "oauth_token": access_token.strip(),
        "oauth_account_id": getattr(oauth_token_result, "account_id", None),
        "streaming_enabled": True,
        "tool_choice": "required",
        # This is an image job, not an agent turn. Do not synthesize outer
        # reasoning: Codex inherits it as image complexity (including 'none').
        "codex_image_generation_only": True,
        "image_generation": tool_config,
        **_oauth_runtime_scope(execution_context),
    }
    oauth_base_url = getattr(oauth_token_result, "base_url", None) or getattr(oauth_token_result, "resource_url", None)
    if isinstance(oauth_base_url, str) and oauth_base_url.strip():
        provider_config["base_url"] = oauth_base_url.strip()

    content: list[dict[str, Any]] = [{"type": "text", "text": str(payload_params.get("prompt") or "").strip()}]
    for upload in image_uploads:
        content.append(
            {
                "type": "image_url",
                "image_url": {"url": _upload_data_url(upload), "detail": "auto"},
            }
        )

    images: list[dict[str, Any]] = []
    revised_prompts: list[str] = []
    public_assets: list[dict[str, Any]] = []
    image_urls: list[str] = []
    response_metadata: dict[str, Any] = {}
    seen_images: set[str] = set()
    try:
        llm = DirectLLM(
            CONNECTOR_ID,
            responses_model,
            api_key=access_token.strip(),
            **provider_config,
        )
        async for event in llm.astream([Message.user(content)]):
            if not isinstance(event, dict):
                continue
            event_type = str(event.get("type") or "")
            if event_type == "stream_error":
                raise RuntimeError(str(event.get("error") or "OpenAI OAuth image stream failed"))
            if event_type == "response_metadata":
                response_metadata.update({key: value for key, value in event.items() if key != "type"})
                continue
            if event_type == "native_tool_result" and event.get("tool_name") == "image_generation":
                native_data = event.get("data") if isinstance(event.get("data"), dict) else {}
                revised_prompt = native_data.get("revised_prompt")
                if isinstance(revised_prompt, str) and revised_prompt.strip():
                    revised_prompts.append(revised_prompt.strip())
                raw_images = native_data.get("images")
                candidates = raw_images if isinstance(raw_images, list) else [native_data.get("image") or native_data.get("result")]
            elif event_type == "image_generation":
                candidates = [event.get("image")]
            else:
                continue

            for candidate in candidates:
                if isinstance(candidate, str) and candidate.strip():
                    candidate = {"url": candidate.strip()}
                if not isinstance(candidate, dict):
                    continue
                url = _asset_url(candidate)
                identity = url or str(candidate.get("asset_id") or candidate.get("image_id") or candidate)
                if not identity or identity in seen_images:
                    continue
                seen_images.add(identity)
                image_entry = {
                    key: candidate[key]
                    for key in ("url", "mime_type", "source", "asset_id", "image_id", "width", "height", "size_source", "frame_count", "frame_durations_ms", "loop")
                    if candidate.get(key) not in (None, "")
                }
                images.append(image_entry or dict(candidate))
                if url:
                    image_urls.append(url)
                public_asset = _oauth_public_asset(candidate)
                if public_asset:
                    public_assets.append(public_asset)
    except Exception as exc:
        return _error(
            action,
            "image_generation_failed",
            str(exc).replace(access_token.strip(), "[redacted]"),
            detail={
                "provider": CONNECTOR_ID,
                "auth_mode": auth_mode,
                "oauth_profile_id": oauth_profile_id,
                "resolved_action": resolved_action,
                "upload_warnings": upload_warnings,
            },
            status_code=502,
        )

    output_urls = _dedupe_strings(image_urls + [_asset_url(asset) or "" for asset in public_assets])
    if not output_urls:
        return _error(
            action,
            "image_output_missing",
            "OpenAI Codex OAuth returned no public image URL",
            detail={"provider": CONNECTOR_ID, "auth_mode": auth_mode, "resolved_action": resolved_action},
            status_code=502,
        )

    if payload_params.get("output_format") == "gif" and any(
        image.get("mime_type") != "image/gif" or not isinstance(image.get("frame_count"), int) or image["frame_count"] <= 1
        for image in images
    ):
        return _error(
            action, "animated_gif_output_missing",
            "The provider did not return a decoded multi-frame GIF; no conversion or synthetic frames were added",
            detail={"provider": CONNECTOR_ID, "api_path": "responses:image_generation", "openai_response_id": response_metadata.get("openai_response_id"),
                    "observed_outputs": [{key: image.get(key) for key in ("url", "mime_type", "frame_count")} for image in images]},
            status_code=502,
        )

    size_report, size_warnings = _image_output_size_report(payload_params.get("size"), images)
    upload_warnings.extend(size_warnings)
    studio_segments = [{"type": "image_generation", "image_url": image_url} for image_url in output_urls]
    upload_warnings.append(
        "Codex does not identify the served image model in its response. "
        "model/requested_model describe the requested configuration, not verified model selection."
    )
    data: dict[str, Any] = {
        "model": image_model,
        "requested_model": image_model,
        "model_source": "request" if "model" in payload_params else "auth_default",
        "model_selection_mode": "service_managed",
        "served_image_model": None,
        "model_selection_verified": False,
        "responses_model": responses_model,
        "output_size": size_report,
        "provider": CONNECTOR_ID,
        "auth_mode": auth_mode,
        "resolved_action": resolved_action,
        "api_path": "responses:image_generation",
        "output_format": str(payload_params.get("output_format") or DEFAULT_OUTPUT_FORMAT),
        "mime_type": images[0].get("mime_type") if images else None,
        **({"oauth_profile_id": oauth_profile_id} if oauth_profile_id is not None else {}),
        "image_url": output_urls[0],
        "image_urls": output_urls,
        "images": images,
        "revised_prompts": _dedupe_strings(revised_prompts),
        "input_image_count": len(image_uploads),
        "selected_context_attachment_count": selected_context_attachment_count,
        "has_mask": False,
        "assets": public_assets,
        "studio_segments": studio_segments,
    }
    if isinstance(response_metadata.get("usage"), dict):
        data["usage"] = response_metadata["usage"]
    if response_metadata.get("openai_response_id"):
        data["openai_response_id"] = response_metadata["openai_response_id"]
    return _success(
        action,
        data,
        summary=f"{'edited' if resolved_action == 'edit' else 'generated'} {len(output_urls)} OpenAI image(s) with Codex OAuth",
        warnings=upload_warnings,
    )


def _valid_base_url(value: Any) -> str | None:
    raw = str(value or "").strip().rstrip("/")
    if raw.startswith(("https://", "http://")):
        return raw
    return None


def _provider_api_base_url(base_url: str | None) -> str:
    normalized = _valid_base_url(base_url) or DEFAULT_BASE_URL
    head, sep, tail = normalized.partition("://")
    if not sep:
        return DEFAULT_BASE_URL
    host_and_path = tail.rstrip("/")
    if "/" not in host_and_path:
        return f"{head}://{host_and_path}/api/v1"
    host, path = host_and_path.split("/", 1)
    path = "/" + path.strip("/")
    if path in {"", "/"}:
        return f"{head}://{host}/api/v1"
    if path.endswith("/api/v1") or path.endswith("/v1"):
        return f"{head}://{host}{path}"
    if path.endswith("/api"):
        return f"{head}://{host}{path}/v1"
    return f"{head}://{host}{path}"


async def _resolve_base_url(params: dict[str, Any], context: dict[str, Any] | None) -> str:
    explicit_base_url = _valid_base_url(params.get("base_url"))
    if explicit_base_url:
        return explicit_base_url

    db = _context_value(context, "db")
    user_id = _coerce_user_uuid(_context_value(context, "user", "user_id"))
    try:
        credential = await env_resolver.get_credential(key=TOKEN_ENV, user_id=user_id, db=db)
        normalized = _valid_base_url(credential.get("base_url") if isinstance(credential, dict) else None)
        if normalized:
            return normalized
    except Exception as exc:
        if db is not None and user_id is not None:
            logger.warning("[OpenAIImages] Alias-aware OpenAI credential base_url lookup failed: %s", exc)

    try:
        env_base_url = await env_resolver.get(key=BASE_URL_ENV, user_id=user_id, db=db)
        normalized = _valid_base_url(env_base_url)
        if normalized:
            return normalized
    except Exception:
        pass

    normalized = _valid_base_url(_cached_env_value(context, BASE_URL_ENV))
    if normalized:
        return normalized

    normalized = _valid_base_url(os.environ.get(BASE_URL_ENV))
    return normalized or DEFAULT_BASE_URL


def _base_url(params: dict[str, Any]) -> str:
    return _provider_api_base_url(_valid_base_url(params.get("base_url")) or DEFAULT_BASE_URL)


def _image_generation_url(params: dict[str, Any], *, base_url: str | None = None) -> str:
    return f"{_provider_api_base_url(base_url or _base_url(params))}{IMAGE_GENERATIONS_PATH}"


def _image_edit_url(params: dict[str, Any], *, base_url: str | None = None) -> str:
    return f"{_provider_api_base_url(base_url or _base_url(params))}{IMAGE_EDITS_PATH}"


def _multipart_headers(api_key: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {api_key}",
        "Accept": "application/json",
    }


def _copy_enum_string(
    target: dict[str, Any],
    params: dict[str, Any],
    field: str,
    *,
    allowed: set[str],
    target_field: str | None = None,
) -> None:
    if field not in params:
        return
    raw = params.get(field)
    if not isinstance(raw, str):
        raise ImageRequestValidationError(
            f"{field} must be one of {sorted(allowed)}",
            field=field,
            value=raw,
            allowed=sorted(allowed),
        )
    value = str(raw).strip()
    if not value:
        raise ImageRequestValidationError(
            f"{field} must be one of {sorted(allowed)}",
            field=field,
            value=raw,
            allowed=sorted(allowed),
        )
    if value not in allowed:
        raise ImageRequestValidationError(
            f"{field} must be one of {sorted(allowed)}",
            field=field,
            value=raw,
            allowed=sorted(allowed),
        )
    target[target_field or field] = value


def _copy_schema_int(
    target: dict[str, Any],
    params: dict[str, Any],
    field: str,
    *,
    minimum: int,
    maximum: int,
    target_field: str | None = None,
) -> None:
    if field not in params:
        return
    raw = params.get(field)
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ImageRequestValidationError(
            f"{field} must be an integer between {minimum} and {maximum}",
            field=field,
            value=raw,
            allowed=[minimum, maximum],
        )
    if not minimum <= raw <= maximum:
        raise ImageRequestValidationError(
            f"{field} must be an integer between {minimum} and {maximum}",
            field=field,
            value=raw,
            allowed=[minimum, maximum],
        )
    target[target_field or field] = raw


def _size_matches_aspect_ratio(size: str, aspect_ratio: str) -> bool:
    try:
        width_text, height_text = size.lower().split("x", 1)
        ratio_width_text, ratio_height_text = aspect_ratio.split(":", 1)
        width = int(width_text)
        height = int(height_text)
        ratio_width = int(ratio_width_text)
        ratio_height = int(ratio_height_text)
    except Exception:
        return False
    return width > 0 and height > 0 and ratio_width > 0 and ratio_height > 0 and width * ratio_height == height * ratio_width


def _normalize_aspect_ratio_alias(params: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(params)
    if "aspect_ratio" not in normalized:
        return normalized

    raw_ratio = normalized.get("aspect_ratio")
    if not isinstance(raw_ratio, str) or not raw_ratio.strip():
        raise ImageRequestValidationError(
            f"aspect_ratio must be one of {sorted(ASPECT_RATIO_SIZE_ALIASES)}",
            field="aspect_ratio",
            value=raw_ratio,
            allowed=sorted(ASPECT_RATIO_SIZE_ALIASES),
        )
    aspect_ratio = raw_ratio.strip()
    if aspect_ratio not in ASPECT_RATIO_SIZE_ALIASES:
        raise ImageRequestValidationError(
            f"aspect_ratio must be one of {sorted(ASPECT_RATIO_SIZE_ALIASES)}",
            field="aspect_ratio",
            value=raw_ratio,
            allowed=sorted(ASPECT_RATIO_SIZE_ALIASES),
        )

    # This is a KAIT size alias, not a model/account entitlement gate.
    existing_size = normalized.get("size")
    mapped_size = ASPECT_RATIO_SIZE_ALIASES[aspect_ratio]
    if existing_size in (None, "", "auto"):
        normalized["size"] = mapped_size
    elif not isinstance(existing_size, str) or not _size_matches_aspect_ratio(existing_size.strip(), aspect_ratio):
        raise ImageRequestValidationError(
            "size and aspect_ratio must describe the same dimensions",
            field="aspect_ratio",
            value=raw_ratio,
            allowed=[f"{aspect_ratio} -> {mapped_size}", f"omit aspect_ratio and use size={existing_size}"],
        )

    normalized.pop("aspect_ratio", None)
    return normalized


def _gpt_image_2_size_is_valid(size: str) -> bool:
    if size == "auto":
        return True
    try:
        width_text, height_text = size.lower().split("x", 1)
        width = int(width_text)
        height = int(height_text)
    except Exception:
        return False
    if width <= 0 or height <= 0:
        return False
    if width % 16 != 0 or height % 16 != 0:
        return False
    if max(width, height) > 3840:
        return False
    if max(width, height) / min(width, height) > 3:
        return False
    pixels = width * height
    return 655_360 <= pixels <= 8_294_400


def _normalize_mime_type(output_format: str) -> str:
    fmt = str(output_format or DEFAULT_OUTPUT_FORMAT).strip().lower()
    if fmt == "jpg":
        fmt = "jpeg"
    if fmt not in EXTENDED_OUTPUT_FORMATS:
        fmt = DEFAULT_OUTPUT_FORMAT
    return {"jpeg": "image/jpeg", "svg": "image/svg+xml"}.get(fmt, f"image/{fmt}")


def _resolve_image_model(params: dict[str, Any], *, auth_mode: str | None = None) -> str:
    if "model" not in params:
        auth = str(auth_mode or params.get("auth_mode") or params.get("auth_method") or "auto").strip().lower()
        return OAUTH_DEFAULT_IMAGE_MODEL if auth in OAUTH_AUTH_MODES else DEFAULT_IMAGE_MODEL
    model = params["model"]
    if not isinstance(model, str) or not model.strip():
        raise ImageRequestValidationError("model must be a non-empty string", field="model", value=model)
    return model.strip()


def _validate_image_api_options(params: dict[str, Any], *, edit: bool = False) -> None:
    from jsonschema import Draft202012Validator
    if str(params.get("auth_mode") or params.get("auth_method") or "").strip().lower() in OAUTH_AUTH_MODES:
        error = oauth_image_option_error(params)
        if error:
            raise ImageRequestValidationError(error["message"], field=error["field"], value=params.get(error["field"]))
    fields = image_api_option_constraints(params, edit=edit)
    for field, schema in fields.items():
        if field in params and not Draft202012Validator(schema).is_valid(params[field]):
            raise ImageRequestValidationError(f"{field} is unsupported for this model, format or action", field=field, value=params[field])
    for field in ("stream", "partial_images", "prompt_rewriter"):
        if field in params:
            raise ImageRequestValidationError(f"{field} is not exposed by this non-streaming Image API tool", field=field, value=params[field])
    if "markup" in params:
        markup = params["markup"]
        if isinstance(markup, dict) and ({"image_url", "file_id"} & markup.keys()):
            if len(markup) != 1 or not isinstance(next(iter(markup.values())), str) or not next(iter(markup.values())).strip():
                raise ImageRequestValidationError("JSON markup requires exactly one non-empty image_url or file_id", field="markup", value=markup)
    if params.get("output_format") == "gif" and "size" in params:
        size = params["size"]
        try:
            width, height = (int(v) for v in size.split("x")) if size != "auto" else (16, 16)
            valid = width > 0 and height > 0 and width % 16 == 0 and height % 16 == 0
        except (ValueError, TypeError, AttributeError):
            valid = False
        if not valid:
            raise ImageRequestValidationError("GIF size must be auto or positive 16px-multiple WIDTHxHEIGHT; provider enforces model/total pixel budget", field="size", value=size)


def _validate_markup_upload(markup: tuple[str, bytes, str], primary: tuple[str, bytes, str]) -> None:
    from io import BytesIO
    from PIL import Image, ImageOps
    try:
        if len(markup[1]) > 50 * 1024 * 1024:
            raise ValueError("markup exceeds 50MB")
        with Image.open(BytesIO(markup[1])) as overlay, Image.open(BytesIO(primary[1])) as original:
            if overlay.format != "PNG":
                raise ValueError("markup must be PNG")
            overlay = ImageOps.exif_transpose(overlay)
            original = ImageOps.exif_transpose(original)
            if overlay.size != original.size:
                raise ValueError("markup and first image must have the same oriented dimensions")
            if any(im.width * im.height > 16_777_216 for im in (overlay, original)):
                raise ValueError("markup and first image must each be <=16777216 pixels")
            if overlay.convert("RGBA").getchannel("A").getextrema()[0] == 255:
                raise ValueError("markup must contain transparent pixels")
    except Exception as exc:
        raise ImageRequestValidationError(str(exc), field="markup", value="[image input]") from exc


def _build_shared_image_payload(params: dict[str, Any]) -> dict[str, Any]:
    raw_prompt = params.get("prompt")
    if not isinstance(raw_prompt, str) or not raw_prompt.strip():
        raise ImageRequestValidationError("prompt is required", field="prompt", value=raw_prompt)
    prompt = raw_prompt.strip()
    if len(raw_prompt) > 32000:
        raise ImageRequestValidationError("prompt must be at most 32000 characters", field="prompt", value="[too long]")
    model = _resolve_image_model(params)
    _validate_image_api_options(params)
    payload: dict[str, Any] = {
        "model": model,
        "prompt": prompt,
    }

    if "size" in params:
        raw_size_value = params.get("size")
        if not isinstance(raw_size_value, str) or not raw_size_value.strip():
            raise ImageRequestValidationError("size must be a non-empty string", field="size", value=raw_size_value)
        raw_size = raw_size_value.strip()
        if raw_size != "auto" and re.fullmatch(r"[1-9][0-9]*x[1-9][0-9]*", raw_size) is None:
            raise ImageRequestValidationError("size must be auto or positive WIDTHxHEIGHT", field="size", value=raw_size_value)
        if model == LEGACY_GPT_IMAGE_2_MODEL and params.get("output_format") != "gif":
            if not _gpt_image_2_size_is_valid(raw_size):
                raise ImageRequestValidationError(
                    "size is not valid for gpt-image-2",
                    field="size",
                    value=raw_size_value,
                    allowed=["auto", "16px-multiple widthxheight, 655360..8294400 pixels, max aspect ratio 3:1"],
                )
            payload["size"] = raw_size
        else:
            payload["size"] = raw_size

    oauth = str(params.get("auth_mode") or params.get("auth_method") or "").strip().lower() in OAUTH_AUTH_MODES
    _copy_enum_string(payload, params, "quality", allowed=EXTENDED_QUALITIES if oauth or model in IMAGE_26_MODELS | IMAGE_25_MODELS else VALID_QUALITIES)
    _copy_enum_string(payload, params, "output_format", allowed=(VALID_OUTPUT_FORMATS | {"gif"}) if oauth else EXTENDED_OUTPUT_FORMATS if model in IMAGE_26_MODELS else VALID_OUTPUT_FORMATS)
    _copy_enum_string(payload, params, "complexity", allowed={"low", "medium", "high"})
    _copy_schema_int(payload, params, "frame_count", minimum=2, maximum=16)
    _copy_schema_int(payload, params, "frame_duration_ms", minimum=20, maximum=2000)
    for field in ("safety_identifier", "user"):
        if field in params:
            value = params[field]
            if not isinstance(value, str) or (field == "safety_identifier" and len(value) > 128):
                raise ImageRequestValidationError(f"invalid {field}", field=field, value="[redacted]")
            payload[field] = value
    if "svg" in params:
        from jsonschema import Draft202012Validator
        schema = {"type": "object", "required": ["model"], "additionalProperties": False, "properties": {"model": {"type": "string", "minLength": 1, "pattern": "\\S"}, "reasoning": {"type": "object", "additionalProperties": False, "properties": {"effort": {"enum": ["none", "minimal", "low", "medium", "high", "xhigh", "max", None]}}}}}
        if not Draft202012Validator(schema).is_valid(params["svg"]):
            raise ImageRequestValidationError("invalid SVG author selection", field="svg", value=params["svg"])
        payload["svg"] = params["svg"]
    _copy_schema_int(payload, params, "output_compression", minimum=0, maximum=100)
    _copy_enum_string(payload, params, "moderation", allowed=VALID_MODERATION)
    _copy_schema_int(payload, params, "n", minimum=1, maximum=10)

    if "background" in params:
        raw_background = params.get("background")
        if not isinstance(raw_background, str) or not raw_background.strip():
            raise ImageRequestValidationError(
                f"background must be one of {sorted(VALID_BACKGROUNDS)}",
                field="background",
                value=raw_background,
                allowed=sorted(VALID_BACKGROUNDS),
            )
        background = raw_background.strip()
        if background not in VALID_BACKGROUNDS:
            raise ImageRequestValidationError(
                f"background must be one of {sorted(VALID_BACKGROUNDS)}",
                field="background",
                value=raw_background,
                allowed=sorted(VALID_BACKGROUNDS),
            )
        if model == LEGACY_GPT_IMAGE_2_MODEL and background == "transparent":
            raise ImageRequestValidationError(
                "background=transparent is not supported for gpt-image-2",
                field="background",
                value=raw_background,
                allowed=sorted(VALID_BACKGROUNDS - {"transparent"}),
            )
        payload["background"] = background

    return payload


def _build_generate_payload(params: dict[str, Any]) -> dict[str, Any]:
    if "markup" in params:
        raise ImageRequestValidationError("markup requires an image edit", field="markup", value="[image input]")
    return _build_shared_image_payload(params)


def _build_edit_form_fields(params: dict[str, Any]) -> dict[str, str]:
    _validate_image_api_options(params, edit=True)
    payload = _build_shared_image_payload(params)
    # gpt-image-2 processes image inputs at high fidelity automatically, so do not forward input_fidelity.
    payload.pop("input_fidelity", None)
    return {key: str(value) for key, value in payload.items() if value not in (None, "")}


def _default_request_timeout_seconds(params: dict[str, Any]) -> float:
    raw_quality = str(params.get("quality") or "auto").strip().lower() or "auto"
    quality = raw_quality if raw_quality in EXTENDED_QUALITIES else "auto"
    return DEFAULT_REQUEST_TIMEOUT_SECONDS_BY_QUALITY[quality]


def _request_timeout_seconds(params: dict[str, Any]) -> float:
    explicit_timeout = params.get("request_timeout_seconds")
    if explicit_timeout not in (None, ""):
        return float(explicit_timeout)
    return _default_request_timeout_seconds(params)


async def _http_json(
    *,
    method: str,
    url: str,
    api_key: str,
    json_payload: dict[str, Any] | None = None,
    timeout_seconds: float = 120.0,
) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=httpx.Timeout(timeout_seconds)) as client:
        response = await client.request(method=method, url=url, headers=_json_headers(api_key), json=json_payload)
    return _coerce_openai_json_response(response)


async def _http_multipart(
    *,
    url: str,
    api_key: str,
    data: dict[str, str],
    files: list[tuple[str, tuple[str, bytes, str]]],
    timeout_seconds: float = 120.0,
) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=httpx.Timeout(timeout_seconds)) as client:
        response = await client.request("POST", url=url, headers=_multipart_headers(api_key), data=data, files=files)
    return _coerce_openai_json_response(response)


def _coerce_openai_json_response(response: Any) -> dict[str, Any]:
    try:
        data = response.json()
    except Exception:
        data = {"raw": getattr(response, "text", "")}
    status_code = int(getattr(response, "status_code", 200) or 200)
    if status_code >= 400:
        raise RuntimeError(f"OpenAI Images HTTP {status_code}: {data}")
    if isinstance(data, dict) and data.get("error"):
        raise RuntimeError(f"OpenAI Images API error: {data.get('error')}")
    return data if isinstance(data, dict) else {"result": data}


def _is_mask_ref(ref: Any) -> bool:
    if not isinstance(ref, dict):
        return False
    role = str(
        ref.get("role")
        or ref.get("attachment_role")
        or ref.get("image_role")
        or ref.get("kind")
        or ref.get("type")
        or ""
    ).strip().lower()
    return role in MASK_ROLES


def _as_ref_list(value: Any) -> list[Any]:
    if value in (None, ""):
        return []
    if isinstance(value, (list, tuple)):
        return [item for item in value if item not in (None, "")]
    return [value]


def _collect_context_attachments(context: dict[str, Any] | None) -> list[Any]:
    collected: list[Any] = []
    for source in (context, get_tool_execution_context() or {}):
        if not isinstance(source, dict):
            continue
        for key in ("attachments", "input_attachments", "runtime_attachments"):
            value = source.get(key)
            if isinstance(value, list):
                collected.extend(value)
    return collected


def _truthy_param(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def _collect_image_and_mask_refs(params: dict[str, Any], context: dict[str, Any] | None) -> tuple[list[Any], Any | None, list[Any]]:
    image_refs: list[Any] = []
    for key in ("images", "image", "input_images", "input_image", "reference_images", "references"):
        image_refs.extend(_as_ref_list(params.get(key)))

    mask_ref = params.get("mask") or params.get("input_image_mask")
    context_attachments = _collect_context_attachments(context)
    include_context_attachments = _truthy_param(params.get("use_context_attachments")) or str(params.get("attachment_selection") or "").strip().lower() in {"all", "auto_all"}
    selected_attachment_ids = {str(item).strip() for item in _as_ref_list(params.get("selected_attachment_ids")) if str(item).strip()}
    selected_context_refs: list[Any] = []

    for index, attachment in enumerate(context_attachments):
        if _is_mask_ref(attachment):
            if mask_ref is None and (include_context_attachments or _truthy_param(params.get("use_context_mask"))):
                mask_ref = attachment
            continue
        if not include_context_attachments and selected_attachment_ids:
            attachment_id = ""
            if isinstance(attachment, dict):
                attachment_id = str(attachment.get("id") or attachment.get("attachment_id") or attachment.get("filename") or index).strip()
            else:
                attachment_id = str(index)
            if attachment_id not in selected_attachment_ids:
                continue
        elif not include_context_attachments:
            continue
        selected_context_refs.append(attachment)
        image_refs.append(attachment)

    return image_refs, mask_ref, selected_context_refs


def _has_explicit_image_edit_intent(params: dict[str, Any]) -> bool:
    for key in ("images", "image", "input_images", "input_image", "reference_images", "references"):
        if _as_ref_list(params.get(key)):
            return True
    if _as_ref_list(params.get("selected_attachment_ids")):
        return True
    if _truthy_param(params.get("use_context_attachments")):
        return True
    return str(params.get("attachment_selection") or "").strip().lower() in {"all", "auto_all"}


def _ref_filename(ref: Any, *, default_name: str) -> str:
    if isinstance(ref, dict):
        value = ref.get("filename") or ref.get("name") or ref.get("file_name") or ref.get("asset_name")
        if isinstance(value, str) and value.strip():
            return value.strip()
        ref_value = ref.get("value") or ref.get("url") or ref.get("image_url") or ref.get("canonical_url")
        if isinstance(ref_value, str) and ref_value.strip():
            candidate = ref_value.split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1]
            if candidate and not candidate.startswith("data:") and len(candidate) <= 180:
                return candidate
    if isinstance(ref, str):
        candidate = ref.split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1]
        if candidate and not candidate.startswith("data:") and len(candidate) <= 180:
            return candidate
    return default_name


def _ref_mime(ref: Any, *, default: str = "image/png") -> str:
    if isinstance(ref, dict):
        mime = get_attachment_mime_type(ref, default="")
        if isinstance(mime, str) and mime.strip():
            return mime.strip()
    return default


def _ref_content(ref: Any) -> str | None:
    if isinstance(ref, dict):
        content = get_attachment_content(ref)
        return str(content).strip() if isinstance(content, str) and content.strip() else None
    if isinstance(ref, str):
        text = ref.strip()
        if text.startswith("data:"):
            return text
        if _infer_asset_source_kind(text) is not None:
            return None
        if text.startswith(("http://", "https://")):
            return None
        path = Path(text)
        if path.exists() and path.is_file():
            return None
        return text
    return None


def _ref_url(ref: Any) -> str | None:
    if isinstance(ref, dict):
        for key in ("url", "image_url", "canonical_url", "source_url", "file_url", "reference", "value"):
            value = ref.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return None
    if isinstance(ref, str):
        text = ref.strip()
        if text.startswith(("http://", "https://")):
            return text
    return None


def _ref_path(ref: Any) -> str | None:
    if isinstance(ref, dict):
        for key in ("path", "local_path", "file_path"):
            value = ref.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return None
    if isinstance(ref, str):
        text = ref.strip()
        if text.startswith(("data:", "http://", "https://")) or _infer_asset_source_kind(text) is not None:
            return None
        return text
    return None


def _decode_base64_image_content(content: str, *, fallback_mime: str) -> tuple[bytes, str]:
    mime, payload = parse_base64_data_url(content)
    normalized_payload = payload if isinstance(payload, str) and payload.strip() else content
    if normalized_payload.startswith("data:"):
        _mime, normalized_payload = parse_base64_data_url(normalized_payload)
        mime = _mime or mime
    image_bytes = base64.b64decode(str(normalized_payload).strip())
    return image_bytes, str(mime or fallback_mime or "image/png")


def _infer_asset_source_kind(value: str) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    if text.startswith("data:"):
        return SOURCE_KIND_DATA_URL
    if text.startswith("/files/attachments/"):
        return SOURCE_KIND_ATTACHMENT_URL
    if text.startswith("/files/"):
        return SOURCE_KIND_FILES_URL
    if parse_runtime_asset_url(text) is not None:
        return SOURCE_KIND_RUNTIME_ASSET_URL
    if text.startswith(("http://", "https://")):
        return SOURCE_KIND_HTTP_URL
    return None


def _extract_asset_source_ref(ref: Any) -> tuple[str, str] | None:
    if isinstance(ref, dict):
        raw_kind = str(ref.get("kind") or ref.get("source_kind") or "").strip().lower()
        value = ref.get("value") or ref.get("url") or ref.get("image_url") or ref.get("canonical_url") or ref.get("file_url")
        path_value = str(ref.get("path") or ref.get("local_path") or ref.get("file_path") or "").strip()
        if not isinstance(value, str) or not value.strip():
            if path_value:
                path_kind = raw_kind if raw_kind in {SOURCE_KIND_WORKSPACE_PATH, INTERNAL_SOURCE_KIND_LOCAL_PATH} else INTERNAL_SOURCE_KIND_LOCAL_PATH
                return path_kind, path_value
            return None
        normalized_value = value.strip()
        # Assets emits URI locators; preserve its canonical grammar on re-entry.
        asset_uri = parse_asset_uri(normalized_value)
        if asset_uri is not None:
            return asset_uri
        if normalized_value.startswith('/api/v1/') and parse_runtime_asset_url(normalized_value) is not None:
            return SOURCE_KIND_RUNTIME_ASSET_URL, normalized_value
        if raw_kind in {
            SOURCE_KIND_ATTACHMENT_URL,
            SOURCE_KIND_RUNTIME_ASSET_URL,
            SOURCE_KIND_FILES_URL,
            SOURCE_KIND_WORKSPACE_PATH,
            SOURCE_KIND_HTTP_URL,
            SOURCE_KIND_DATA_URL,
            INTERNAL_SOURCE_KIND_LOCAL_PATH,
        }:
            return raw_kind, normalized_value
        inferred = _infer_asset_source_kind(normalized_value)
        if inferred is not None:
            return inferred, normalized_value
        if path_value:
            path_kind = raw_kind if raw_kind in {SOURCE_KIND_WORKSPACE_PATH, INTERNAL_SOURCE_KIND_LOCAL_PATH} else INTERNAL_SOURCE_KIND_LOCAL_PATH
            return path_kind, path_value
        return None
    if isinstance(ref, str):
        text = ref.strip()
        asset_uri = parse_asset_uri(text)
        if asset_uri is not None:
            return asset_uri
        inferred = _infer_asset_source_kind(text)
        if inferred is not None:
            return inferred, text
    return None


async def _resolve_asset_source_upload(
    ref: Any,
    *,
    context: dict[str, Any] | None,
    max_bytes: int | None,
    timeout_seconds: float,
) -> tuple[str, bytes, str] | None:
    source_ref = _extract_asset_source_ref(ref)
    if source_ref is None:
        return None
    source_kind, source_value = source_ref
    resolved = await resolve_source(
        source_kind=source_kind,
        source_value=source_value,
        context=context,
        max_bytes=max_bytes,
        download_timeout_seconds=timeout_seconds,
    )
    if resolved.asset_kind != "image":
        raise ValueError(f"resolved source is not an image: {resolved.asset_kind}")
    return resolved.filename, resolved.payload_bytes, resolved.mime_type


async def _download_ref_url(url: str, *, timeout_seconds: float) -> tuple[bytes, str]:
    if url.startswith("data:"):
        return _decode_base64_image_content(url, fallback_mime="image/png")
    if not url.startswith(("http://", "https://")):
        raise ValueError(f"unsupported image URL for Image API upload: {url}")
    async with httpx.AsyncClient(timeout=httpx.Timeout(timeout_seconds)) as client:
        response = await client.get(url)
    if int(getattr(response, "status_code", 200) or 200) >= 400:
        raise RuntimeError(f"failed to download image reference {url}: HTTP {response.status_code}")
    content_type = str(getattr(response, "headers", {}).get("content-type", "") or "").split(";", 1)[0].strip()
    return bytes(response.content), content_type or "image/png"


async def _resolve_upload_ref(
    ref: Any,
    *,
    default_name: str,
    timeout_seconds: float,
    context: dict[str, Any] | None = None,
    max_bytes: int | None = None,
) -> tuple[str, bytes, str]:
    filename = _ref_filename(ref, default_name=default_name)
    mime = _ref_mime(ref, default="image/png")

    asset_upload = await _resolve_asset_source_upload(
        ref,
        context=context,
        max_bytes=max_bytes,
        timeout_seconds=timeout_seconds,
    )
    if asset_upload is not None:
        return asset_upload

    content = _ref_content(ref)
    if content:
        image_bytes, detected_mime = _decode_base64_image_content(content, fallback_mime=mime)
        return filename, image_bytes, detected_mime or mime

    path = _ref_path(ref)
    if path:
        candidate = Path(path)
        if candidate.exists() and candidate.is_file():
            return filename or candidate.name, candidate.read_bytes(), mime

    url = _ref_url(ref)
    if url:
        image_bytes, detected_mime = await _download_ref_url(url, timeout_seconds=timeout_seconds)
        return filename, image_bytes, detected_mime or mime

    raise ValueError(f"unresolvable image reference: {default_name}")


async def _resolve_uploads(
    refs: list[Any],
    *,
    timeout_seconds: float,
    default_prefix: str = "image",
    context: dict[str, Any] | None = None,
    max_bytes: int | None = None,
) -> tuple[list[tuple[str, bytes, str]], list[str]]:
    uploads: list[tuple[str, bytes, str]] = []
    warnings: list[str] = []
    seen_keys: set[tuple[str, str]] = set()
    for index, ref in enumerate(refs, start=1):
        try:
            filename, image_bytes, mime = await _resolve_upload_ref(
                ref,
                default_name=f"{default_prefix}-{index}.png",
                # Asset downloads have a separate (0, 180] contract; generation may take longer.
                timeout_seconds=min(timeout_seconds, 180.0),
                context=context,
                max_bytes=max_bytes,
            )
            if not str(mime or "").startswith(IMAGE_MIME_PREFIX):
                warnings.append(f"skipped non-image reference {filename}: {mime}")
                if isinstance(ref, dict) and ref.get('role') == 'primary':
                    return [], warnings
                continue
            key = (filename, hashlib.sha256(image_bytes).hexdigest())
            if key in seen_keys:
                continue
            seen_keys.add(key)
            uploads.append((filename, image_bytes, mime or "image/png"))
        except Exception as exc:
            error_code = getattr(exc, "error_code", None) or type(exc).__name__
            warnings.append(f"skipped {default_prefix} reference {index} [{error_code}]: {exc}")
            if isinstance(ref, dict) and ref.get('role') == 'primary':
                # Never charge for a reference-only edit after losing its subject.
                return [], warnings
    return uploads, warnings


def _multipart_files(
    *,
    image_uploads: list[tuple[str, bytes, str]],
    mask_upload: tuple[str, bytes, str] | None,
    markup_upload: tuple[str, bytes, str] | None = None,
) -> list[tuple[str, tuple[str, bytes, str]]]:
    files: list[tuple[str, tuple[str, bytes, str]]] = []
    for filename, image_bytes, mime in image_uploads:
        files.append(("image[]", (filename, image_bytes, mime)))
    if mask_upload is not None:
        filename, mask_bytes, mime = mask_upload
        files.append(("mask", (filename, mask_bytes, mime)))
    if markup_upload is not None:
        files.append(("markup", markup_upload))
    return files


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
                for key in ("revised_prompt", "size", "quality", "background", "output_format", "error"):
                    if key in item and item[key] not in (None, ""):
                        entry[key] = item[key]
                raw_b64 = item.get("b64_json")
                if isinstance(raw_b64, str) and raw_b64.strip():
                    try:
                        entry.update(_image_byte_dimensions(base64.b64decode(raw_b64.split(",", 1)[-1] if raw_b64.startswith("data:") else raw_b64)))
                    except Exception:
                        pass
                images.append(entry)
                url = item.get("url")
                if isinstance(url, str) and url.strip():
                    urls.append(url.strip())
                b64_json = item.get("b64_json")
                if isinstance(b64_json, str) and b64_json.strip():
                    b64_items.append(b64_json.strip())
    return images, urls, b64_items


def _remote_image_descriptor(image_url: str) -> dict[str, Any]:
    filename = image_url.split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1] or "openai-image.png"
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


async def _materialize_b64_image_items(
    *,
    b64_items: list[str],
    register_asset: bool,
    context: dict[str, Any] | None = None,
    prompt: str | None = None,
    model: str | None = None,
    mime_type: str = "image/png",
) -> list[dict[str, Any]]:
    if not register_asset or not b64_items:
        return []
    try:
        from kait_os_main.modules.image_manager.services.storage import StorageService
    except Exception as exc:
        raise RuntimeError(f"OpenAI b64 image materialization unavailable: {exc}") from exc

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
            encoded = str(b64_payload)
            item_mime_type = mime_type
            if encoded.startswith("data:"):
                header, encoded = encoded.split(",", 1)
                item_mime_type = header.split(";", 1)[0].replace("data:", "") or mime_type
            stored = await storage.save_base64_image(
                b64_data=encoded,
                source="openai_images",
                title=f"OpenAI Image {index + 1}",
                description="OpenAI generated/edited base64 image",
                prompt=prompt,
                model=model,
                mime_type=item_mime_type,
                user_id=str(user_id_value) if user_id_value not in (None, "") else None,
                owner_ai_instance_id=str(owner_ai_instance_id) if owner_ai_instance_id not in (None, "") else None,
                created_by_ai_instance_id=str(owner_ai_instance_id) if owner_ai_instance_id not in (None, "") else None,
                session_id=str(session_id) if session_id not in (None, "") else None,
                project_id=str(project_id) if project_id not in (None, "") else None,
                source_execution_id=str(source_execution_id) if source_execution_id not in (None, "") else None,
                asset_role="generated_output",
            )
            if not isinstance(stored, dict) or stored.get("success") is not True:
                raise RuntimeError(f"OpenAI b64 image storage returned unsuccessful response for item {index + 1}")
            image_id = stored.get("image_id") or stored.get("asset_id") or stored.get("id")
            url = stored.get("url") or (f"/api/v1/image-search/assets/{image_id}" if image_id else None)
            assets.append(
                {
                    "asset_kind": "image",
                    "asset_id": image_id,
                    "image_id": image_id,
                    "url": url,
                    "canonical_url": url,
                    "mime_type": item_mime_type,
                    "source": "base64_image",
                    "registered_by": CONNECTOR_ID,
                    "registration_mode": "image_storage_base64",
                }
            )
        except Exception as exc:
            raise RuntimeError(f"OpenAI b64 image materialization failed for item {index + 1}: {exc}") from exc
    if len(assets) != len([item for item in b64_items if item]):
        raise RuntimeError("OpenAI b64 image materialization produced fewer assets than b64 outputs")
    return assets


def _resolve_requested_action(params: dict[str, Any]) -> str:
    raw_action = params.get("action", params.get("mode", "auto"))
    if not isinstance(raw_action, str) or not raw_action.strip():
        raise ImageRequestValidationError(
            f"action must be one of {sorted(VALID_ACTIONS)}",
            field="action",
            value=raw_action,
            allowed=sorted(VALID_ACTIONS),
        )
    action = raw_action.strip().lower()
    if action not in VALID_ACTIONS:
        raise ImageRequestValidationError(
            f"action must be one of {sorted(VALID_ACTIONS)}",
            field="action",
            value=raw_action,
            allowed=sorted(VALID_ACTIONS),
        )
    return action


async def openai_generate_image(params: dict[str, Any] | None = None, context: dict[str, Any] | None = None) -> dict[str, Any]:
    action = "generate_image"
    payload_params = _normalize_params(params)
    execution_context = dict(get_tool_execution_context() or {})
    if isinstance(context, dict):
        execution_context.update(context)
    try:
        payload_params = _normalize_aspect_ratio_alias(payload_params)
        requested_action = _resolve_requested_action(payload_params)
        _build_shared_image_payload(payload_params)
        timeout_seconds = _request_timeout_seconds(payload_params)
    except ImageRequestValidationError as exc:
        return _error(action, "invalid_image_request", str(exc), detail=exc.detail, status_code=400)
    except Exception as exc:
        return _error(
            action,
            "invalid_image_request",
            str(exc),
            detail={"field": "request_timeout_seconds"},
            status_code=400,
        )
    image_refs, mask_ref, selected_context_refs = _collect_image_and_mask_refs(payload_params, execution_context)
    max_upload_bytes = int(payload_params.get("max_input_image_bytes") or 50 * 1024 * 1024)
    image_uploads, upload_warnings = await _resolve_uploads(
        image_refs,
        timeout_seconds=timeout_seconds,
        context=execution_context,
        max_bytes=max_upload_bytes,
    )
    mask_upload: tuple[str, bytes, str] | None = None
    if mask_ref is not None:
        resolved_masks, mask_warnings = await _resolve_uploads(
            [mask_ref],
            timeout_seconds=timeout_seconds,
            default_prefix="mask",
            context=execution_context,
            max_bytes=max_upload_bytes,
        )
        upload_warnings.extend(mask_warnings)
        mask_upload = resolved_masks[0] if resolved_masks else None

    # Explicit sources must never silently degrade to text-only generation, even in generate mode.
    if image_refs and not image_uploads:
        return _error(
            action,
            "missing_input_image",
            "image references were provided but none could be resolved; text-only fallback is disabled",
            detail={
                "upload_warnings": upload_warnings,
                "selected_context_attachment_count": len(selected_context_refs),
                "image_reference_count": len(image_refs),
            },
            status_code=400,
        )

    if requested_action == "edit":
        resolved_action = "edit"
    elif requested_action == "generate":
        resolved_action = "generate"
    else:
        # Important: ambient/JIT attachments are a selectable pool, not a forced edit trigger.
        # The model/tool caller must explicitly pass images/input_image/reference_images or opt into
        # context attachments with use_context_attachments / selected_attachment_ids.
        if image_uploads:
            resolved_action = "edit"
        elif _has_explicit_image_edit_intent(payload_params):
            return _error(
                action,
                "missing_input_image",
                "image edit intent was explicit but no resolvable input image was provided",
                detail={
                    "upload_warnings": upload_warnings,
                    "selected_context_attachment_count": len(selected_context_refs),
                    "image_reference_count": len(image_refs),
                },
                status_code=400,
            )
        else:
            resolved_action = "generate"

    # Action-specific rules must close before either OAuth or a paid Images call.
    markup_upload = None
    markup_json = None
    try:
        _validate_image_api_options(payload_params, edit=resolved_action == "edit")
        if resolved_action == "edit" and any("svg" in upload[2].lower() or upload[1].lstrip(b"\xef\xbb\xbf \r\n\t").startswith(b"<") for upload in image_uploads):
            raise ImageRequestValidationError("SVG is not a supported raster image-edit input", field="images", value="[image input]")
        if resolved_action == "generate":
            _build_generate_payload(payload_params)
        if mask_ref is not None and (payload_params.get("output_format") == "gif" or "markup" in payload_params):
            raise ImageRequestValidationError("GIF/markup cannot be combined with a mask", field="mask", value="[image input]")
        if "markup" in payload_params:
            if resolved_action != "edit" or not image_uploads:
                raise ImageRequestValidationError("markup requires a first input image", field="markup", value="[image input]")
            markup_ref = payload_params["markup"]
            if isinstance(markup_ref, dict) and "file_id" in markup_ref:
                # Provider-owned file bytes are not locally inspectable. The API validates PNG/size/alpha.
                markup_json = dict(markup_ref)
            else:
                is_json_markup = isinstance(markup_ref, dict) and "image_url" in markup_ref
                reference = markup_ref["image_url"] if is_json_markup else markup_ref
                uploads, markup_warnings = await _resolve_uploads([reference], timeout_seconds=timeout_seconds, context=execution_context, default_prefix="markup", max_bytes=50 * 1024 * 1024)
                upload_warnings.extend(markup_warnings)
                if len(uploads) != 1:
                    raise ImageRequestValidationError("markup could not be resolved", field="markup", value="[image input]")
                _validate_markup_upload(uploads[0], image_uploads[0])
                if is_json_markup:
                    markup_json = {"image_url": _upload_data_url(uploads[0])}
                else:
                    markup_upload = uploads[0]
    except ImageRequestValidationError as exc:
        return _error(action, "invalid_image_request", str(exc), detail=exc.detail, status_code=400)

    explicit_api_key = _explicit_api_key(payload_params)
    try:
        requested_auth_mode = _normalize_auth_mode(payload_params.get("auth_mode") or payload_params.get("auth_method"))
    except ImageRequestValidationError as exc:
        return _error(action, "invalid_image_request", str(exc), detail=exc.detail, status_code=400)
    oauth_profile_id = _oauth_profile_id(payload_params)

    if resolved_action == "edit" and not image_uploads:
        return _error(
            action,
            "missing_input_image",
            "image edit requested but no resolvable input image was provided",
            detail={"upload_warnings": upload_warnings},
            status_code=400,
        )

    oauth_token_result = None
    oauth_auth_mode = requested_auth_mode if requested_auth_mode in OAUTH_AUTH_MODES else "device_code"
    if explicit_api_key is None and requested_auth_mode != API_KEY_AUTH_MODE:
        try:
            oauth_token_result = await _resolve_oauth_token(
                auth_mode=oauth_auth_mode,
                oauth_profile_id=oauth_profile_id,
                context=execution_context,
            )
        except OAuthCredentialLookupError as exc:
            if requested_auth_mode in OAUTH_AUTH_MODES or oauth_profile_id:
                return _error(
                    action, "oauth_profile_lookup_failed", str(exc),
                    detail={"provider": CONNECTOR_ID, "auth_mode": oauth_auth_mode, "oauth_profile_id": oauth_profile_id},
                    status_code=503,
                )
            # Keep legacy auto/API behavior; report the failure rather than
            # silently treating it as an absent account. Explicit OAuth closes above.
            upload_warnings.append("OpenAI OAuth profile lookup failed; auto authentication is using API-key fallback")
    if oauth_token_result is not None:
        return await _run_oauth_image_generation(
            payload_params=payload_params,
            execution_context=execution_context,
            image_uploads=image_uploads,
            mask_upload=mask_upload,
            resolved_action=resolved_action,
            selected_context_attachment_count=len(selected_context_refs),
            upload_warnings=list(upload_warnings),
            auth_mode=oauth_auth_mode,
            oauth_profile_id=oauth_profile_id,
            oauth_token_result=oauth_token_result,
        )
    if requested_auth_mode in OAUTH_AUTH_MODES:
        return _error(
            action,
            "missing_oauth_credential",
            f"{OPENAI_OAUTH_ACCESS_TOKEN_ENV} or a stored OpenAI OAuth profile is required",
            detail={
                "provider": CONNECTOR_ID,
                "auth_mode": requested_auth_mode,
                "oauth_profile_id": oauth_profile_id,
            },
            status_code=401,
        )

    try:
        api_key = explicit_api_key or await _resolve_api_key(execution_context)
    except Exception as exc:
        return _error(action, "credential_lookup_failed", str(exc), detail={"provider": CONNECTOR_ID, "error_type": type(exc).__name__}, status_code=502)
    if not api_key:
        return _error(action, "missing_api_key", f"{TOKEN_ENV} is not configured for OpenAI", status_code=401)

    base_url = await _resolve_base_url(payload_params, execution_context)
    try:
        if resolved_action == "edit":
            form_fields = _build_edit_form_fields(payload_params)
            if markup_json is not None:
                json_payload = {**_build_shared_image_payload(payload_params), "images": [{"image_url": _upload_data_url(upload)} for upload in image_uploads], "markup": markup_json}
                response = await _http_json(method="POST", url=_image_edit_url(payload_params, base_url=base_url), api_key=api_key, json_payload=json_payload, timeout_seconds=timeout_seconds)
            else:
                files = _multipart_files(image_uploads=image_uploads, mask_upload=mask_upload, markup_upload=markup_upload)
                response = await _http_multipart(
                    url=_image_edit_url(payload_params, base_url=base_url),
                    api_key=api_key,
                    data=form_fields,
                    files=files,
                    timeout_seconds=timeout_seconds,
                )
            request_summary: dict[str, Any] = {
                **form_fields,
                "image_count": len(image_uploads),
                "has_mask": mask_upload is not None,
            }
        else:
            request_payload = _build_generate_payload(payload_params)
            response = await _http_json(
                method="POST",
                url=_image_generation_url(payload_params, base_url=base_url),
                api_key=api_key,
                json_payload=request_payload,
                timeout_seconds=timeout_seconds,
            )
            request_summary = request_payload
    except Exception as exc:
        is_timeout = isinstance(exc, httpx.TimeoutException)
        detail = {
            "provider": CONNECTOR_ID,
            "resolved_action": resolved_action,
            "upload_warnings": upload_warnings,
            "request_timeout_seconds": timeout_seconds,
        }
        if is_timeout:
            detail["timeout_type"] = type(exc).__name__
        return _error(
            action,
            "image_generation_failed",
            str(exc),
            detail=detail,
            status_code=504 if is_timeout else 502,
        )

    images, image_urls, b64_items = _extract_image_results(response)
    assets: list[dict[str, Any]] = []
    warnings: list[str] = list(upload_warnings)
    register_asset = bool(payload_params.get("register_asset", True))
    if image_urls and register_asset:
        for image_url in image_urls:
            asset, asset_warnings = await _register_image_url(
                image_url,
                context=execution_context,
            )
            assets.append(asset)
            warnings.extend(asset_warnings)

    output_format = str((response.get("output_format") if isinstance(response, dict) else None) or request_summary.get("output_format") or DEFAULT_OUTPUT_FORMAT)
    mime_type = _normalize_mime_type(output_format)
    for image in images:
        image["mime_type"] = mime_type
        image["output_format"] = output_format
    try:
        b64_assets = await _materialize_b64_image_items(
            b64_items=b64_items,
            register_asset=register_asset,
            context=execution_context,
            prompt=str(request_summary.get("prompt") or ""),
            model=str(request_summary.get("model") or ""),
            mime_type=mime_type,
        )
    except Exception as exc:
        return _error(
            action,
            "image_asset_materialization_failed",
            str(exc),
            detail={
                "provider": CONNECTOR_ID,
                "resolved_action": resolved_action,
                "base64_image_count": len(b64_items),
                "register_asset": register_asset,
            },
            status_code=500,
        )
    assets.extend(b64_assets)
    for asset in assets:
        asset["mime_type"] = mime_type
    public_assets = [_public_asset_descriptor(asset) for asset in assets if isinstance(asset, dict)]

    image_urls = _dedupe_strings(image_urls)
    asset_urls = _dedupe_strings([_asset_url(asset) or "" for asset in public_assets if isinstance(asset, dict)])
    output_urls = asset_urls or image_urls
    studio_segments = [{"type": "image_generation", "image_url": image_url} for image_url in output_urls]

    revised_prompts = [item.get("revised_prompt") for item in images if isinstance(item, dict) and item.get("revised_prompt")]
    if b64_items and register_asset and not output_urls:
        return _error(
            action,
            "image_asset_materialization_failed",
            "OpenAI returned b64_json image data but no materialized asset URL was produced",
            detail={
                "provider": CONNECTOR_ID,
                "resolved_action": resolved_action,
                "base64_image_count": len(b64_items),
                "register_asset": register_asset,
            },
            status_code=500,
        )
    if not output_urls:
        return _error(
            action,
            "image_output_missing",
            "OpenAI returned no public image URL or materialized image asset URL",
            detail={
                "provider": CONNECTOR_ID,
                "resolved_action": resolved_action,
                "base64_image_count": len(b64_items),
                "register_asset": register_asset,
            },
            status_code=502,
        )

    size_report, size_warnings = _image_output_size_report(request_summary.get("size"), images)
    warnings.extend(size_warnings)
    image_count = len(output_urls) or len(images) or len(b64_items)
    data: dict[str, Any] = {
        "model": (response.get("model") or request_summary.get("model")) if isinstance(response, dict) else request_summary.get("model"),
        "resolved_action": resolved_action,
        "api_path": IMAGE_EDITS_PATH if resolved_action == "edit" else IMAGE_GENERATIONS_PATH,
        "output_size": size_report,
        "output_format": output_format,
        "mime_type": mime_type,
        "image_url": output_urls[0],
        "image_urls": output_urls,
        "images": images,
        "revised_prompts": revised_prompts,
        "input_image_count": len(image_uploads),
        "selected_context_attachment_count": len(selected_context_refs),
        "has_mask": mask_upload is not None,
        "assets": public_assets,
        "studio_segments": studio_segments,
    }
    usage = response.get("usage") if isinstance(response, dict) else None
    if isinstance(usage, dict) and usage:
        data["usage"] = usage
    if isinstance(response, dict) and isinstance(response.get("svg_usage"), dict):
        data["svg_usage"] = response["svg_usage"]
    return _success(
        action,
        data,
        summary=f"{resolved_action}d {image_count} OpenAI image(s)",
        warnings=warnings,
    )
