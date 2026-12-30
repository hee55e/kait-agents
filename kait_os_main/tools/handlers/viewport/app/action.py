from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Awaitable, Callable

from kait_os_main.utils.json_utils import clone_json_value

from .capture import CaptureSessionCloseError, screenshot_app
from .export import export_app
from .tools import (
    get_app_version,
    list_app_versions,
    list_artifacts,
    manage_app,
    restore_app_version,
)

UI_APP_ACTION_FIELDS: dict[str, set[str]] = {
    "list": {"action", "limit", "page_token", "filter_type"},
    "manage": {
        "action",
        "app_id",
        "operation",
        "code",
        "search",
        "replace",
        "type",
        "title",
        "styles",
        "language",
        "is_streaming",
        "return_content",
        "return_visual_content",
    },
    "list_versions": {"action", "app_id", "limit", "page_token"},
    "get_version": {"action", "app_id", "version", "include_code"},
    "restore_version": {"action", "app_id", "version"},
    "screenshot": {
        "action",
        "app_id",
        "version",
        "width",
        "height",
        "device_scale_factor",
        "full_page",
        "settle_time_ms",
        "timeout_ms",
    },
    "export": {"action", "app_id", "version"},
}

UI_APP_REQUIRED_FIELDS: dict[str, set[str]] = {
    "list": set(),
    "manage": {"app_id"},
    "list_versions": {"app_id"},
    "get_version": {"app_id", "version"},
    "restore_version": {"app_id", "version"},
    "screenshot": {"app_id"},
    "export": {"app_id"},
}


async def _call(
    handler: Callable[..., Awaitable[dict[str, Any]]], params: dict[str, Any], context: dict[str, Any] | None
) -> dict[str, Any]:
    payload = {key: value for key, value in params.items() if key != "action"}
    return await handler(_context=context, **payload)


def _error(action: str, code: str, message: str, *, details: dict[str, Any] | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "success": False,
        "status": "error",
        "action": action,
        "error": {"code": code, "message": message},
    }
    if details:
        payload["error"]["details"] = details
    return payload


def normalize_ui_app_params(params: Mapping[str, Any] | None) -> dict[str, Any]:
    normalized = dict(clone_json_value(dict(params or {})))
    adaptive = normalized.pop("_adaptive_kwargs", None)
    if isinstance(adaptive, dict):
        for key, value in adaptive.items():
            normalized.setdefault(str(key), value)
    normalized["action"] = str(normalized.get("action") or "").strip().lower()
    if "operation" in normalized and normalized.get("operation") is not None:
        normalized["operation"] = str(normalized["operation"]).strip().lower()
    if "type" in normalized and normalized.get("type") is not None:
        normalized["type"] = str(normalized["type"]).strip().lower()
    return normalized


def validate_ui_app_action_fields(params: Mapping[str, Any]) -> dict[str, Any] | None:
    action = str(params.get("action") or "").strip().lower()
    allowed = UI_APP_ACTION_FIELDS.get(action)
    if allowed is None:
        return _error(
            action,
            "invalid_action",
            f"Unsupported UI App action: {action or '<empty>'}.",
            details={"allowed_actions": sorted(UI_APP_ACTION_FIELDS)},
        )

    unexpected = sorted(key for key in params if key not in allowed)
    if unexpected:
        return _error(
            action,
            "unexpected_fields",
            f"Action '{action}' does not accept: {', '.join(unexpected)}.",
            details={
                "unexpected_fields": unexpected,
                "allowed_fields": sorted(field for field in allowed if field != "action"),
            },
        )

    missing = sorted(
        field for field in UI_APP_REQUIRED_FIELDS[action] if field not in params or params.get(field) in (None, "")
    )
    if missing:
        return _error(
            action,
            "missing_fields",
            f"Action '{action}' requires: {', '.join(missing)}.",
            details={"missing_fields": missing},
        )
    return None


def _canonicalize_handler_result(result: dict[str, Any]) -> dict[str, Any]:
    if result.get("success") is not False and result.get("status") != "error":
        return result

    nested = result.get("error")
    if isinstance(nested, dict):
        error = dict(nested)
    else:
        error = {
            "code": str(result.get("error_code") or "UI_APP_ACTION_FAILED"),
            "message": str(result.get("error_message") or result.get("message") or nested or "UI App action failed."),
        }

    if "retryable" not in error and ("retryable" in result or "retriable" in result):
        error["retryable"] = bool(result.get("retryable", result.get("retriable", False)))
    if result.get("retry_after_ms") is not None and "retry_after_ms" not in error:
        error["retry_after_ms"] = result["retry_after_ms"]
    if result.get("hint") not in (None, "") and "hint" not in error:
        error["hint"] = str(result["hint"])

    detail_keys = (
        "allowed_actions",
        "allowed_fields",
        "unexpected_fields",
        "missing_fields",
        "submitted_code_length",
        "unresolved_asset_count",
        "unresolved_assets",
        "validation_errors",
        "validation_error_count",
        "validation_errors_truncated",
    )
    details = error.get("details") if isinstance(error.get("details"), dict) else {}
    for key in detail_keys:
        if key in result:
            details[key] = result[key]
    if details:
        error["details"] = details

    payload: dict[str, Any] = {"success": False, "status": "error", "error": error}
    for key in ("action", "app_id"):
        if result.get(key) not in (None, ""):
            payload[key] = result[key]
    return payload


async def ui_app(
    params: Mapping[str, Any] | None = None,
    context: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Action-first facade over the existing viewport UI App registry and version history."""

    normalized = normalize_ui_app_params(params)

    if normalized.get("action") == "list_versions":
        normalized.setdefault("limit", 20)
    validation_error = validate_ui_app_action_fields(normalized)
    if validation_error is not None:
        return validation_error

    action = normalized["action"]
    runtime_context = dict(context or {})
    handlers: dict[str, Callable[..., Awaitable[dict[str, Any]]]] = {
        "list": list_artifacts,
        "manage": manage_app,
        "list_versions": list_app_versions,
        "get_version": get_app_version,
        "restore_version": restore_app_version,
        "screenshot": screenshot_app,
        "export": export_app,
    }
    try:
        result = await _call(handlers[action], normalized, runtime_context)
    except CaptureSessionCloseError as exc:
        error = exc.as_error()
        if action == "manage" and normalized.get("operation") == "delete":
            error["details"] = {**dict(error.get("details") or {}), "artifact_deleted": True}
        return {"success": False, "status": "error", "action": action, "app_id": normalized.get("app_id"), "error": error}
    return _canonicalize_handler_result(result)
