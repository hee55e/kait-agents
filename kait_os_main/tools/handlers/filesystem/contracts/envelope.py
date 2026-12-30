"""Filesystem contract envelope builders."""

from __future__ import annotations

import time
from typing import Any

from kait_os_main.utils.text_truncation import truncate_text_middle

from ..core.errors import build_standard_error_contract

FS_CONTRACT_META_KEY = "_fs_contract_meta"


def start_timer() -> float:
    return time.perf_counter()


def _build_failure_warning(error_code: str | None, error_message: str | None) -> str | None:
    msg = (error_message or "").strip()
    if not msg:
        return None
    first_line = msg.splitlines()[0].strip()
    if len(first_line) > 220:
        first_line = " ".join(truncate_text_middle(first_line, max_chars=220).split())
    if error_code:
        return f"{error_code}: {first_line}"
    return first_line


def merge_warnings(
    warnings: list[str] | None,
    *,
    error_code: str | None = None,
    error_message: str | None = None,
) -> list[str]:
    merged = list(warnings or [])
    failure_warning = _build_failure_warning(error_code, error_message)
    if failure_warning and failure_warning not in merged:
        merged.insert(0, failure_warning)
    return merged


def _compact_limits_payload(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _compact_limits_payload(item) for key, item in value.items() if item is not None}
    if isinstance(value, list):
        return [_compact_limits_payload(item) for item in value]
    return value


def build_meta(
    started_at: float,
    *,
    truncated: bool = False,
    limits: dict[str, Any] | None = None,
    warnings: list[str] | None = None,
    trace_id: str | None = None,
) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "duration_ms": max(0, int((time.perf_counter() - started_at) * 1000)),
        "truncated": bool(truncated),
        "warnings": list(warnings or []),
    }
    if limits is not None:
        meta["limits"] = _compact_limits_payload(limits)
    if trace_id is not None:
        meta["trace_id"] = trace_id
    return meta


def success_envelope(
    data: dict[str, Any] | None,
    *,
    started_at: float,
    truncated: bool = False,
    limits: dict[str, Any] | None = None,
    warnings: list[str] | None = None,
    trace_id: str | None = None,
) -> dict[str, Any]:
    return {
        "success": True,
        "error_code": None,
        "error_message": None,
        "error": None,
        "data": data,
        "meta": build_meta(
            started_at,
            truncated=truncated,
            limits=limits,
            warnings=warnings,
            trace_id=trace_id,
        ),
    }


def error_envelope(
    error_code: str,
    error_message: str,
    *,
    started_at: float,
    data: dict[str, Any] | None = None,
    detail: Any | None = None,
    hint: str | None = None,
    next_action: str | None = None,
    remediation: str | None = None,
    truncated: bool = False,
    limits: dict[str, Any] | None = None,
    warnings: list[str] | None = None,
    trace_id: str | None = None,
) -> dict[str, Any]:
    merged_warnings = merge_warnings(
        warnings,
        error_code=error_code,
        error_message=error_message,
    )
    error_contract = build_standard_error_contract(
        error_code=error_code,
        message=error_message,
        detail=detail,
        next_action=next_action,
    )
    if hint is not None:
        error_contract["hint"] = hint
    if remediation is not None:
        error_contract["remediation"] = remediation
    return {
        "success": False,
        "error_code": error_code,
        "error_message": error_message,
        "error": error_contract,
        "data": data,
        "meta": build_meta(
            started_at,
            truncated=truncated,
            limits=limits,
            warnings=merged_warnings,
            trace_id=trace_id,
        ),
    }


def attach_contract_meta(
    payload: dict[str, Any] | None,
    *,
    truncated: bool = False,
    limits: dict[str, Any] | None = None,
    warnings: list[str] | None = None,
    trace_id: str | None = None,
) -> dict[str, Any]:
    """Attach out-of-band contract metadata to a deprecated payload."""
    body = dict(payload or {})
    meta: dict[str, Any] = {
        "truncated": bool(truncated),
        "warnings": list(warnings or []),
    }
    if limits is not None:
        meta["limits"] = _compact_limits_payload(limits)
    if trace_id is not None:
        meta["trace_id"] = trace_id
    body[FS_CONTRACT_META_KEY] = meta
    return body


def attach_contract_meta_with_guard(
    payload: dict[str, Any] | None,
    *,
    guard: Any,
    warnings: list[str] | None = None,
    truncated: bool | None = None,
    limits: dict[str, Any] | None = None,
    max_results: int | None = None,
    trace_id: str | None = None,
    include_guard_warnings: bool = True,
) -> dict[str, Any]:
    """Attach contract metadata using LimitGuard as SSOT for limits/warnings."""
    body = dict(payload or {})
    effective_truncated = bool(body.get("truncated")) if truncated is None else bool(truncated)
    if truncated is None and bool(getattr(guard, "truncated", False)):
        effective_truncated = True

    if limits is None:
        limits_payload_getter = getattr(guard, "limits_payload", None)
        if callable(limits_payload_getter):
            limits = dict(limits_payload_getter())
    elif isinstance(limits, dict):
        limits = dict(limits)

    if max_results is not None:
        if not isinstance(limits, dict):
            limits = {}
        limits["max_results"] = max_results

    merged_warnings = list(warnings or [])
    if include_guard_warnings:
        guard_warnings = list(getattr(guard, "warnings", []) or [])
        merged_warnings.extend(guard_warnings)

    return attach_contract_meta(
        body,
        truncated=effective_truncated,
        limits=limits,
        warnings=merged_warnings,
        trace_id=trace_id,
    )


__all__ = [
    "FS_CONTRACT_META_KEY",
    "attach_contract_meta",
    "attach_contract_meta_with_guard",
    "build_meta",
    "error_envelope",
    "merge_warnings",
    "start_timer",
    "success_envelope",
]
