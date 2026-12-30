from __future__ import annotations

import hashlib
import re
from copy import deepcopy
from typing import Any

from kait_os_main.services.assets import get_assets_service
from kait_os_main.core.common.network_url_safety import validate_public_http_url
from kait_os_main.core.common.tool_result_presentation import prune_null_values
from kait_os_main.core.generate_direct import get_generate_service
from kait_os_main.core.generate_direct.output import project_generate_tool_result_public_payload
from kait_os_main.tools.handlers.common.handler_io import tool_error, tool_success
from kait_os_main.tools.handlers.common.image_provider_io import normalize_image_provider_params

from .catalog import (
    XBrushCatalogError,
    filter_models,
    get_model_catalog,
    is_url_parameter,
    normalize_model_params,
    validate_model_params,
)
from .client import (
    DEFAULT_BASE_URL,
    TOKEN_ENV,
    XBrushAPIError,
    XBrushPublicAPIClient,
    _context_value,
    resolve_api_key,
)

_SUBMIT_PATHS = {
    "image_generate": "/images/generate",
    "image_edit": "/images/edit",
    "image_upscale": "/images/upscale",
    "image_background_remove": "/images/background-remover",
    "video_generate": "/videos/generate",
    "video_upscale": "/videos/upscale",
}
_RUNTIME_KEYS = {
    "base_url",
    "request_timeout_seconds",
    "catalog_ttl_seconds",
    "force_catalog_refresh",
    "max_transport_attempts",
    "idempotency_key",
    "provider_params",
    "operation",
    "register_asset",
}

_SAFE_RESOURCE_PATH_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._~-]{0,127}$")


_XBRUSH_GENERATE_SESSION_NAME = "KAIT Generate"


def _params(value: dict[str, Any] | None) -> dict[str, Any]:
    return normalize_image_provider_params(value)



def _resource_path_segment(value: Any, *, field: str) -> str:
    candidate = str(value or "").strip()
    if not candidate:
        raise ValueError(f"{field} is required")
    if not _SAFE_RESOURCE_PATH_SEGMENT_RE.fullmatch(candidate) or candidate in {".", ".."}:
        raise ValueError(f"{field} must be a safe single URL path segment")
    return candidate


def _error(action: str, exc: Exception, *, fallback_code: str) -> dict[str, Any]:
    if isinstance(exc, XBrushAPIError):
        return tool_error(
            action,
            exc.provider_code or fallback_code,
            str(exc),
            detail=exc.public_detail(),
            status_code=exc.status_code,
        )
    if isinstance(exc, XBrushCatalogError):
        return tool_error(
            action,
            exc.code,
            str(exc),
            detail=exc.public_detail(),
            status_code=400,
        )
    if isinstance(exc, ValueError):
        return tool_error(action, fallback_code, str(exc), status_code=400)
    return tool_error(action, fallback_code, f"XBRUSH Public API operation failed: {type(exc).__name__}", status_code=502)


async def _client(params: dict[str, Any], context: dict[str, Any] | None, *, protected: bool) -> XBrushPublicAPIClient:
    api_key = await resolve_api_key(context)
    if protected and not api_key:
        raise XBrushAPIError(
            message=f"{TOKEN_ENV} is not configured for XBRUSH Public API",
            status_code=401,
            provider_code="MISSING_API_KEY",
        )
    return XBrushPublicAPIClient(
        api_key=api_key,
        base_url=str(params.get("base_url") or DEFAULT_BASE_URL),
        timeout_seconds=float(params.get("request_timeout_seconds") or 60.0),
    )


async def _catalog(params: dict[str, Any], context: dict[str, Any] | None) -> dict[str, Any]:
    client = await _client(params, context, protected=False)

    async def fetcher() -> Any:
        return await client.request("GET", "/models", auth_required=False, retry_safe=True, max_attempts=2)

    return await get_model_catalog(
        fetcher,
        ttl_seconds=float(params.get("catalog_ttl_seconds") or 300.0),
        force_refresh=bool(params.get("force_catalog_refresh", False)),
    )


def _workspace_folder_payload(params: dict[str, Any], *, required: bool = False) -> dict[str, Any]:
    """Build folder bodies only for explicit workspace move operations."""

    has_folder_id = "folderId" in params or "folder_id" in params
    has_folder = "folder" in params
    if has_folder_id and has_folder:
        raise ValueError("folderId and folder are mutually exclusive")
    if has_folder_id:
        return {"folderId": params.get("folderId", params.get("folder_id"))}
    if has_folder:
        folder = str(params.get("folder") or "").strip()
        if not folder:
            raise ValueError("folder must not be empty")
        return {"folder": folder}
    if required:
        raise ValueError("folderId or folder is required")
    return {}


async def _require_public_provider_url(value: str, *, field: str) -> str:
    candidate = str(value or "").strip()
    safety = await validate_public_http_url(candidate)
    if not safety.ok:
        code = safety.error_code or "blocked_private_url"
        message = safety.error or "URL is blocked by network safety policy"
        raise XBrushCatalogError(f"{field} is not a provider-safe public URL ({code}): {message}")
    return candidate


async def _provision_url(value: str, *, field: str, context: dict[str, Any] | None) -> str:
    candidate = str(value or "").strip()
    if candidate.startswith(("http://", "https://")):
        return await _require_public_provider_url(candidate, field=field)
    if not candidate.startswith(("/files/", "/api/v1/", "assets://")):
        return candidate
    provisioned = await get_assets_service().provision(
        {
            "action": "provision",
            "source": candidate,
            "delivery": "signed_url",
            "consumer": "xbrush",
            "expires_in_seconds": 3600,
        },
        context=context,
    )
    if isinstance(provisioned, dict):
        for key in ("url", "absolute_url", "signed_url"):
            url = provisioned.get(key)
            if isinstance(url, str) and url.strip():
                return await _require_public_provider_url(url.strip(), field=field)
        provision = provisioned.get("provision")
        if isinstance(provision, dict):
            url = provision.get("url")
            if isinstance(url, str) and url.strip():
                return await _require_public_provider_url(url.strip(), field=field)
        asset = provisioned.get("asset")
        if isinstance(asset, dict):
            for key in ("url", "canonical_url", "source_url"):
                url = asset.get(key)
                if isinstance(url, str) and url.strip():
                    return await _require_public_provider_url(url.strip(), field=field)
    raise ValueError(f"Unable to provision {field} as a provider-reachable URL")


async def _provision_model_urls(
    model: dict[str, Any],
    provider_params: dict[str, Any],
    *,
    context: dict[str, Any] | None,
) -> dict[str, Any]:
    result = deepcopy(provider_params)
    definitions = {str(item.get("name")): item for item in model.get("params", []) if isinstance(item, dict)}
    for name, value in list(result.items()):
        definition = definitions.get(name) or {}
        if not is_url_parameter(definition):
            continue
        if definition.get("type") == "string" and isinstance(value, str):
            result[name] = await _provision_url(value, field=name, context=context)
        elif definition.get("type") == "string[]" and isinstance(value, list):
            result[name] = [
                await _provision_url(item, field=f"{name}[{index}]", context=context)
                for index, item in enumerate(value)
            ]
    return result


def _provider_params(params: dict[str, Any]) -> dict[str, Any]:
    explicit = params.get("provider_params")
    if explicit is not None:
        if not isinstance(explicit, dict):
            raise ValueError("provider_params must be an object")
        return deepcopy(explicit)
    return {
        key: deepcopy(value)
        for key, value in params.items()
        if key not in _RUNTIME_KEYS
        and key not in {"model", "sessionId", "session_id", "folder", "folderId", "folder_id"}
    }


def _safe_output(output: Any) -> dict[str, Any] | None:
    if not isinstance(output, dict):
        return None
    result: dict[str, Any] = {}
    aliases = {
        "id": ("id", "outputId", "output_id"),
        "url": ("url", "outputUrl", "output_url", "fileUrl", "file_url"),
        "folderId": ("folderId", "folder_id"),
        "mimeType": ("mimeType", "mime_type"),
        "modality": ("modality", "domain", "type"),
    }
    for target, keys in aliases.items():
        for key in keys:
            value = output.get(key)
            if isinstance(value, (str, int, float, bool)) and value not in (None, ""):
                result[target] = value
                break
        if target == "folderId" and any(key in output for key in keys) and target not in result:
            result[target] = None
    return result or None


def _safe_request(payload: Any, *, request_id: str | None = None) -> dict[str, Any]:
    source = payload if isinstance(payload, dict) else {}
    result: dict[str, Any] = {}
    resolved_request_id = request_id or source.get("requestId") or source.get("request_id") or source.get("id")
    if resolved_request_id not in (None, ""):
        result["request_id"] = str(resolved_request_id)
        result["task_id"] = str(resolved_request_id)
    status = source.get("status")
    if isinstance(status, str) and status.strip():
        result["status"] = status.strip().lower()
    point_charged = source.get("pointCharged", source.get("point_charged"))
    if isinstance(point_charged, (int, float)) and not isinstance(point_charged, bool):
        result["point_charged"] = point_charged
    outputs = source.get("outputs")
    if isinstance(outputs, list):
        safe_outputs = [item for item in (_safe_output(output) for output in outputs[:100]) if item]
        result["outputs"] = safe_outputs
        result["output_count"] = len(safe_outputs)
        if safe_outputs and isinstance(safe_outputs[0].get("url"), str):
            result["url"] = safe_outputs[0]["url"]
    error = source.get("error")
    if isinstance(error, dict):
        safe_error = {
            key: error.get(key)
            for key in ("code", "message")
            if isinstance(error.get(key), str) and error.get(key).strip()
        }
        if safe_error:
            result["provider_error"] = safe_error
    return result


async def xbrush_list_models(params: dict[str, Any] | None = None, context: dict[str, Any] | None = None) -> dict[str, Any]:
    action = "list_models"
    normalized = _params(params)
    try:
        snapshot = await _catalog(normalized, context)
        models = filter_models(snapshot["models"], operation=normalized.get("operation"))
        return tool_success(
            action,
            {
                "models": models,
                "count": len(models),
                "fetched_at": snapshot.get("fetched_at"),
                "source": snapshot.get("source"),
                "cache": snapshot.get("cache"),
            },
            summary=f"listed {len(models)} validated XBRUSH models",
        )
    except Exception as exc:
        return _error(action, exc, fallback_code="MODEL_CATALOG_FAILED")


async def _protected_request(
    action: str,
    method: str,
    path: str,
    params: dict[str, Any],
    context: dict[str, Any] | None,
    *,
    body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    try:
        client = await _client(params, context, protected=True)
        data = await client.request(method, path, json_payload=body, auth_required=True)
        return tool_success(action, {"result": data}, summary=f"XBRUSH {action} completed")
    except Exception as exc:
        return _error(action, exc, fallback_code=f"{action.upper()}_FAILED")


async def xbrush_get_balance(params=None, context=None):
    return await _protected_request("get_balance", "GET", "/balance", _params(params), context)


async def xbrush_get_request(params=None, context=None):
    action = "get_request"
    normalized = _params(params)
    raw_request_id = normalized.get("request_id") or normalized.get("requestId") or normalized.get("task_id") or ""
    if not str(raw_request_id).strip():
        return tool_error(action, "MISSING_REQUEST_ID", "request_id is required", status_code=400)
    try:
        request_id = _resource_path_segment(raw_request_id, field="request_id")
        client = await _client(normalized, context, protected=True)
        payload = await client.request("GET", f"/requests/{request_id}", auth_required=True, retry_safe=True, max_attempts=2)
        data = _safe_request(payload, request_id=request_id)
        return tool_success(action, data, summary=f"fetched XBRUSH request {request_id}")
    except Exception as exc:
        return _error(action, exc, fallback_code="GET_REQUEST_FAILED")


async def xbrush_move_request(params=None, context=None):
    normalized = _params(params)
    raw_request_id = normalized.get("request_id") or normalized.get("requestId") or ""
    if not str(raw_request_id).strip():
        return tool_error("move_request", "MISSING_REQUEST_ID", "request_id is required")
    try:
        request_id = _resource_path_segment(raw_request_id, field="request_id")
        body = _workspace_folder_payload(normalized, required=True)
    except Exception as exc:
        return _error("move_request", exc, fallback_code="INVALID_REQUEST_OR_FOLDER")
    return await _protected_request("move_request", "POST", f"/requests/{request_id}/move", normalized, context, body=body)


async def xbrush_trash_request(params=None, context=None):
    normalized = _params(params)
    raw_request_id = normalized.get("request_id") or normalized.get("requestId") or ""
    if not str(raw_request_id).strip():
        return tool_error("trash_request", "MISSING_REQUEST_ID", "request_id is required")
    try:
        request_id = _resource_path_segment(raw_request_id, field="request_id")
    except Exception as exc:
        return _error("trash_request", exc, fallback_code="INVALID_REQUEST_ID")
    return await _protected_request("trash_request", "DELETE", f"/requests/{request_id}", normalized, context)


async def xbrush_list_folders(params=None, context=None):
    return await _protected_request("list_folders", "GET", "/folders", _params(params), context)


async def xbrush_create_folder(params=None, context=None):
    normalized = _params(params)
    name = str(normalized.get("name") or "").strip()
    if not name:
        return tool_error("create_folder", "MISSING_FOLDER_NAME", "name is required")
    body: dict[str, Any] = {"name": name}
    if "parentId" in normalized or "parent_id" in normalized:
        body["parentId"] = normalized.get("parentId", normalized.get("parent_id"))
    return await _protected_request("create_folder", "POST", "/folders", normalized, context, body=body)


async def xbrush_update_folder(params=None, context=None):
    normalized = _params(params)
    raw_folder_id = normalized.get("folder_id") or normalized.get("folderId") or ""
    if not str(raw_folder_id).strip():
        return tool_error("update_folder", "MISSING_FOLDER_ID", "folder_id is required")
    try:
        folder_id = _resource_path_segment(raw_folder_id, field="folder_id")
    except Exception as exc:
        return _error("update_folder", exc, fallback_code="INVALID_FOLDER_ID")
    body: dict[str, Any] = {}
    if "name" in normalized:
        name = str(normalized.get("name") or "").strip()
        if not name:
            return tool_error("update_folder", "INVALID_FOLDER_NAME", "name must not be empty")
        body["name"] = name
    if "parentId" in normalized or "parent_id" in normalized:
        body["parentId"] = normalized.get("parentId", normalized.get("parent_id"))
    if not body:
        return tool_error("update_folder", "EMPTY_FOLDER_UPDATE", "name or parentId is required")
    return await _protected_request("update_folder", "PATCH", f"/folders/{folder_id}", normalized, context, body=body)


async def xbrush_delete_folder(params=None, context=None):
    normalized = _params(params)
    raw_folder_id = normalized.get("folder_id") or normalized.get("folderId") or ""
    if not str(raw_folder_id).strip():
        return tool_error("delete_folder", "MISSING_FOLDER_ID", "folder_id is required")
    try:
        folder_id = _resource_path_segment(raw_folder_id, field="folder_id")
    except Exception as exc:
        return _error("delete_folder", exc, fallback_code="INVALID_FOLDER_ID")
    return await _protected_request("delete_folder", "DELETE", f"/folders/{folder_id}", normalized, context)


async def xbrush_move_output(params=None, context=None):
    normalized = _params(params)
    raw_output_id = normalized.get("output_id") or normalized.get("outputId") or ""
    if not str(raw_output_id).strip():
        return tool_error("move_output", "MISSING_OUTPUT_ID", "output_id is required")
    try:
        output_id = _resource_path_segment(raw_output_id, field="output_id")
        body = _workspace_folder_payload(normalized, required=True)
    except Exception as exc:
        return _error("move_output", exc, fallback_code="INVALID_OUTPUT_OR_FOLDER")
    return await _protected_request("move_output", "POST", f"/outputs/{output_id}/move", normalized, context, body=body)


async def xbrush_trash_output(params=None, context=None):
    normalized = _params(params)
    raw_output_id = normalized.get("output_id") or normalized.get("outputId") or ""
    if not str(raw_output_id).strip():
        return tool_error("trash_output", "MISSING_OUTPUT_ID", "output_id is required")
    try:
        output_id = _resource_path_segment(raw_output_id, field="output_id")
    except Exception as exc:
        return _error("trash_output", exc, fallback_code="INVALID_OUTPUT_ID")
    return await _protected_request("trash_output", "DELETE", f"/outputs/{output_id}", normalized, context)


_CONNECTOR_GENERATE_OPERATIONS = {
    "image_generate": {
        "engine_id": "xbrush",
        "slot": "IMAGE",
        "from": "TEXT",
        "to": "IMAGE",
    },
    "image_edit": {
        "engine_id": "xbrush",
        "slot": "IMAGE",
        "from": "IMAGE",
        "to": "IMAGE",
    },
    "image_upscale": {
        "engine_id": "xbrush",
        "slot": "IMAGE",
        "from": "IMAGE",
        "to": "IMAGE",
    },
    "image_background_remove": {
        "engine_id": "xbrush",
        "slot": "IMAGE",
        "from": "IMAGE",
        "to": "IMAGE",
    },
    "video_generate": {
        "engine_id": "xbrush",
        "slot": "VIDEO",
        "from": "TEXT",
        "to": "VIDEO",
    },
    "video_upscale": {
        "engine_id": "xbrush",
        "slot": "VIDEO",
        "from": "VIDEO",
        "to": "VIDEO",
    },
}


async def _connector_generate(
    operation: str,
    params: dict[str, Any] | None,
    context: dict[str, Any] | None,
) -> dict[str, Any]:
    """Run an XBRUSH connector action through durable GenerateTask ownership.

    The connector owns discovery and the provider-specific UX, while Generate
    continues to own task persistence, provider-submit idempotency, polling,
    retry, materialization, and terminal delivery. Raw xbrush_submit_* manuals
    remain internal dependencies and are never this public front door.
    """

    action = f"generate_{operation}"
    config = _CONNECTOR_GENERATE_OPERATIONS[operation]
    normalized = _params(params)
    model = str(normalized.get("model") or "").strip()
    if not model:
        return tool_error(action, "MISSING_MODEL", "model is required", status_code=400)
    unsupported_folder_fields = [
        key for key in ("folder", "folderId", "folder_id") if key in normalized
    ]
    if unsupported_folder_fields:
        return tool_error(
            action,
            "UNSUPPORTED_GENERATION_FOLDER",
            "XBRUSH generation does not accept folder or folderId; move completed requests or outputs explicitly instead",
            detail={"unsupported_fields": unsupported_folder_fields},
            status_code=400,
        )

    raw_sources = normalized.get("sources") or []
    if not isinstance(raw_sources, list):
        return tool_error(action, "INVALID_SOURCES", "sources must be an array", status_code=400)
    sources = [dict(item) if isinstance(item, dict) else item for item in raw_sources]

    provider_params = normalized.get("provider_params") or {}
    if not isinstance(provider_params, dict):
        return tool_error(action, "INVALID_PROVIDER_PARAMS", "provider_params must be an object", status_code=400)

    generate_options: dict[str, Any] = {
        "model": model,
        "provider_params": dict(provider_params),
        "runtime": {"execution_mode": "async"},
    }
    generate_options["operation"] = operation
    idempotency_key = str(normalized.get("idempotency_key") or "").strip()
    if idempotency_key:
        generate_options["runtime"]["idempotency_key"] = idempotency_key

    output = normalized.get("output")
    if isinstance(output, dict):
        generate_options["output"] = dict(output)

    for key in (
        "catalog_ttl_seconds",
        "max_transport_attempts",
        "request_timeout_seconds",
        "provider_request_id",
    ):
        value = normalized.get(key)
        if value not in (None, ""):
            generate_options[key] = value

    from_modality = str(config["from"])
    if operation == "video_generate" and sources:
        from_modality = "IMAGE"

    dispatch_payload = {
        "action": "run",
        "from": from_modality,
        "to": str(config["to"]),
        "prompt": str(normalized.get("prompt") or ""),
        "sources": sources,
        "options": generate_options,
        "slot_selections": {str(config["slot"]): str(config["engine_id"])},
        "engine_options": {str(config["engine_id"]): {"models": {operation: model}}},
    }
    result = await get_generate_service().dispatch(dispatch_payload, context=dict(context or {}))
    return prune_null_values(
        project_generate_tool_result_public_payload(result, options=generate_options)
    )


async def xbrush_generate_image(params=None, context=None):
    return await _connector_generate("image_generate", params, context)


async def xbrush_edit_image(params=None, context=None):
    return await _connector_generate("image_edit", params, context)


async def xbrush_upscale_image(params=None, context=None):
    return await _connector_generate("image_upscale", params, context)


async def xbrush_remove_image_background(params=None, context=None):
    return await _connector_generate("image_background_remove", params, context)


async def xbrush_generate_video(params=None, context=None):
    return await _connector_generate("video_generate", params, context)


async def xbrush_upscale_video(params=None, context=None):
    return await _connector_generate("video_upscale", params, context)


async def _resolve_generate_session_id(
    client: XBrushPublicAPIClient,
    *,
    context: dict[str, Any] | None,
) -> str:
    async def find_existing() -> str | None:
        payload = await client.request(
            "GET",
            "/sessions",
            auth_required=True,
            retry_safe=True,
            max_attempts=2,
        )
        sessions = payload.get("sessions") if isinstance(payload, dict) else None
        if not isinstance(sessions, list):
            return None
        for item in sessions:
            if not isinstance(item, dict):
                continue
            if str(item.get("name") or "").strip() != _XBRUSH_GENERATE_SESSION_NAME:
                continue
            session_id = str(item.get("sessionId") or "").strip()
            if session_id:
                return session_id
        return None

    existing_session_id = await find_existing()
    if existing_session_id:
        return existing_session_id

    api_key = str(client.api_key or "").strip()
    if not api_key:
        raise XBrushAPIError(
            message=f"{TOKEN_ENV} is not configured for XBRUSH Public API",
            status_code=401,
            provider_code="MISSING_API_KEY",
        )
    api_key_fingerprint = hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:32]
    lock_key = f"xbrush:generate-session:v1:{api_key_fingerprint}"
    db = _context_value(context, "db")

    from kait_os_main.services.runtime.distributed_lock import acquire_distributed_lock

    lock_kwargs: dict[str, Any] = {
        "key": lock_key,
        "timeout_ms": 15000,
    }
    if db is not None:
        lock_kwargs["db_session"] = db
    else:
        from kait_os_main.db_models import database as database_module

        lock_kwargs["engine"] = database_module.engine

    async with acquire_distributed_lock(**lock_kwargs):
        existing_session_id = await find_existing()
        if existing_session_id:
            return existing_session_id

        created = await client.request(
            "POST",
            "/sessions",
            json_payload={"name": _XBRUSH_GENERATE_SESSION_NAME},
            auth_required=True,
            retry_safe=False,
        )
        session_id = str(created.get("sessionId") or "").strip() if isinstance(created, dict) else ""
        if not session_id:
            raise XBrushAPIError(
                message="XBRUSH session creation response did not contain sessionId",
                status_code=502,
                provider_code="MISSING_SESSION_ID",
            )
        return session_id


async def _submit(operation: str, params: dict[str, Any] | None, context: dict[str, Any] | None) -> dict[str, Any]:
    action = f"submit_{operation}"
    normalized = _params(params)
    model_id = str(normalized.get("model") or "").strip()
    idempotency_key = str(normalized.get("idempotency_key") or "").strip()
    if not model_id:
        return tool_error(action, "MISSING_MODEL", "model is required", status_code=400)
    if not idempotency_key or len(idempotency_key) > 128:
        return tool_error(action, "INVALID_IDEMPOTENCY_KEY", "idempotency_key must contain 1..128 characters", status_code=400)
    unsupported_folder_fields = [
        key for key in ("folder", "folderId", "folder_id") if key in normalized
    ]
    if unsupported_folder_fields:
        return tool_error(
            action,
            "UNSUPPORTED_GENERATION_FOLDER",
            "XBRUSH generation submit endpoints do not accept folder or folderId",
            detail={"unsupported_fields": unsupported_folder_fields},
            status_code=400,
        )
    unsupported_session_fields = [
        key for key in ("sessionId", "session_id") if key in normalized
    ]
    if unsupported_session_fields:
        return tool_error(
            action,
            "PROVIDER_MANAGED_SESSION",
            "XBRUSH generation session ownership is internal and does not accept caller sessionId",
            detail={"unsupported_fields": unsupported_session_fields},
            status_code=400,
        )
    explicit_provider_params = normalized.get("provider_params")
    if isinstance(explicit_provider_params, dict):
        nested_folder_fields = [
            f"provider_params.{key}"
            for key in ("folder", "folderId", "folder_id")
            if key in explicit_provider_params
        ]
        if nested_folder_fields:
            return tool_error(
                action,
                "UNSUPPORTED_GENERATION_FOLDER",
                "XBRUSH generation submit endpoints do not accept folder or folderId",
                detail={"unsupported_fields": nested_folder_fields},
                status_code=400,
            )
        nested_session_fields = [
            f"provider_params.{key}"
            for key in ("sessionId", "session_id")
            if key in explicit_provider_params
        ]
        if nested_session_fields:
            return tool_error(
                action,
                "PROVIDER_MANAGED_SESSION",
                "XBRUSH generation session ownership is internal and does not accept caller sessionId",
                detail={"unsupported_fields": nested_session_fields},
                status_code=400,
            )
    try:
        raw_provider_params = _provider_params(normalized)
        snapshot = await _catalog(normalized, context)

        def prepare(current_snapshot: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
            normalized_params, current_model = normalize_model_params(
                current_snapshot["models"],
                operation=operation,
                model_id=model_id,
                params=raw_provider_params,
            )
            prepared_params, current_model = validate_model_params(
                current_snapshot["models"],
                operation=operation,
                model_id=model_id,
                params=normalized_params,
                validate_urls=False,
            )
            return prepared_params, current_model

        try:
            prepared_params, model = prepare(snapshot)
        except XBrushCatalogError as exc:
            if not exc.schema_mismatch:
                raise
            refresh_params = dict(normalized)
            refresh_params["force_catalog_refresh"] = True
            snapshot = await _catalog(refresh_params, context)
            prepared_params, model = prepare(snapshot)

        provisioned_params = await _provision_model_urls(
            model,
            prepared_params,
            context=context,
        )
        validated_params, model = validate_model_params(
            snapshot["models"],
            operation=operation,
            model_id=model_id,
            params=provisioned_params,
        )
        client = await _client(normalized, context, protected=True)
        session_id = await _resolve_generate_session_id(client, context=context)
        payload = {"model": model_id, **validated_params, "sessionId": session_id}
        response = await client.request(
            "POST",
            _SUBMIT_PATHS[operation],
            json_payload=payload,
            auth_required=True,
            idempotency_key=idempotency_key,
            retry_safe=True,
            max_attempts=int(normalized.get("max_transport_attempts") or 2),
        )
        data = _safe_request(response)
        request_id = str(data.get("request_id") or "").strip()
        if not request_id:
            raise XBrushAPIError(
                message="XBRUSH submission response did not contain requestId",
                status_code=502,
                provider_code="MISSING_REQUEST_ID",
            )
        data.update(
            {
                "operation": operation,
                "model": model_id,
                "feature_type": model.get("featureType"),
                "domain": model.get("domain"),
            }
        )
        return tool_success(action, data, summary=f"submitted XBRUSH {operation} request {request_id}")
    except Exception as exc:
        return _error(action, exc, fallback_code="SUBMIT_FAILED")


async def xbrush_submit_image_generate(params=None, context=None):
    return await _submit("image_generate", params, context)


async def xbrush_submit_image_edit(params=None, context=None):
    return await _submit("image_edit", params, context)


async def xbrush_submit_image_upscale(params=None, context=None):
    return await _submit("image_upscale", params, context)


async def xbrush_submit_image_background_remove(params=None, context=None):
    return await _submit("image_background_remove", params, context)


async def xbrush_submit_video_generate(params=None, context=None):
    return await _submit("video_generate", params, context)


async def xbrush_submit_video_upscale(params=None, context=None):
    return await _submit("video_upscale", params, context)


__all__ = [name for name in globals() if name.startswith("xbrush_")]
