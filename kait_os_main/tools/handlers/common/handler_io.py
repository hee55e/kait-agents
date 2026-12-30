"""Shared handler input/output boundary helpers."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def tool_success(
    action: str,
    data: dict[str, Any],
    *,
    summary: str | None = None,
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"success": True, "ok": True, "action": action, "data": data}
    if summary:
        payload["summary"] = summary
    if warnings:
        payload["warnings"] = warnings
    return payload


def tool_error(
    action: str,
    error_code: str,
    message: str,
    *,
    detail: dict[str, Any] | None = None,
    status_code: int = 400,
) -> dict[str, Any]:
    return {
        "success": False,
        "ok": False,
        "action": action,
        "error_code": error_code,
        "error": message,
        "detail": detail or {},
        "status_code": status_code,
    }


def context_value(context: dict[str, Any] | None, *keys: str) -> Any:
    if not isinstance(context, dict):
        return None
    for key in keys:
        if key in context and context[key] not in (None, ""):
            return context[key]
    return None


__all__ = ["context_value", "tool_error", "tool_success"]


TRACE_ID_FIELDS: tuple[str, ...] = ("trace_id", "execution_id", "request_id")


def extract_trace_id(params: Mapping[str, object] | None, context: Mapping[str, object] | None) -> str | None:
    """Resolve the tool-call trace id, preferring execution context over caller params."""
    for source in (context, params):
        if not isinstance(source, dict):
            continue
        for key in TRACE_ID_FIELDS:
            value = source.get(key)
            if value:
                return str(value)
    return None


def merge_option_params(params: Mapping[str, object] | None) -> dict[str, object]:
    """Flatten a nested ``options`` mapping into the top-level params without overriding explicit keys."""
    normalized = dict(params or {})
    options = normalized.pop("options", None) or {}
    if isinstance(options, dict):
        for key, value in options.items():
            normalized.setdefault(str(key), value)
    return normalized
