"""Filesystem contract public handler decorator."""

from __future__ import annotations

from collections.abc import Callable
from functools import wraps
from pathlib import Path
from typing import Any

from kait_os_main.tools.handlers.common.handler_io import extract_trace_id
from kait_os_main.core.filesystem import FileService
from kait_os_main.services.system.config_provider import load_filesystem_config

from .envelope import error_envelope, start_timer
from .normalizer import (
    apply_output_chars_cap,
    apply_output_view,
    normalize_deprecated_result,
    resolve_include_normalized_size,
    resolve_max_output_chars,
    resolve_response_view,
    validate_max_output_chars_param,
)
from ..core.observability import record_filesystem_tool_metric
from ..management.common import get_path_not_found_hint
from ..core.errors import (
    FS_INTERNAL_ERROR,
    FS_VALIDATION_FAILED,
    build_allowed_roots_summary,
    coerce_filesystem_error,
    normalize_error_detail_map,
    promote_error_detail_fields,
    should_include_allowed_roots_summary,
)
from ..core.params import (
    normalize_common_params,
    repair_known_param_misbindings,
    resolve_declared_param_keys,
    resolve_handler_invocation,
    validate_declared_param_keys,
)

_DIAGNOSTIC_FAILURE_DATA_KEYS = frozenset({"path", "resolved_path", "hint", "next_action", "remediation", "message", "field", "expected"})


def _merge_meta_warnings(envelope: dict[str, Any], warnings: list[str]) -> dict[str, Any]:
    if not warnings:
        return envelope

    normalized = dict(envelope)
    meta = dict(normalized.get("meta") or {})
    merged = list(meta.get("warnings") or [])
    for warning in warnings:
        if warning and warning not in merged:
            merged.append(warning)
    meta["warnings"] = merged
    normalized["meta"] = meta
    return normalized


async def _load_default_max_output_chars(context: dict[str, Any] | None) -> int | None:
    try:
        config = await load_filesystem_config(context)
        value = getattr(config, "max_output_chars", None)
        return int(value) if isinstance(value, int) and not isinstance(value, bool) else None
    except Exception:
        return None


async def _load_allowed_roots_summary(context: dict[str, Any] | None) -> dict[str, Any] | None:
    try:
        config = await load_filesystem_config(context)
        return build_allowed_roots_summary(
            allowed_paths=list(getattr(config, "allowed_paths", []) or []),
            unrestricted=bool(getattr(config, "unrestricted", False)),
        )
    except Exception:
        try:
            file_service = FileService.from_context(context)
            allowed_paths = await file_service.allowed_directories()
            return build_allowed_roots_summary(
                allowed_paths=allowed_paths,
                unrestricted=False,
            )
        except Exception:
            return None


def _is_diagnostic_failure_data(value: Any) -> bool:
    if not isinstance(value, dict) or not value:
        return False
    return set(value).issubset(_DIAGNOSTIC_FAILURE_DATA_KEYS)


async def _enrich_error_envelope(envelope: dict[str, Any], context: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(envelope, dict) or envelope.get("success") is not False:
        return envelope

    normalized = dict(envelope)
    error_code = str(normalized.get("error_code") or FS_INTERNAL_ERROR)
    error_message = str(normalized.get("error_message") or "Filesystem error")
    allowed_roots_summary = (
        await _load_allowed_roots_summary(context)
        if should_include_allowed_roots_summary(error_code)
        else None
    )

    error_obj = normalized.get("error")
    if not isinstance(error_obj, dict):
        error_obj = {
            "code": error_code,
            "message": error_message,
        }
    else:
        error_obj = {key: value for key, value in dict(error_obj).items() if key != "error_code"}

    detail = normalize_error_detail_map(
        error_obj.get("detail") if error_obj.get("detail") is not None
        else normalized.get("data") if isinstance(normalized.get("data"), dict)
        else None,
        error_code=error_code,
        message=error_message,
        allowed_roots_summary=allowed_roots_summary,
    )
    error_obj["detail"] = detail
    promote_error_detail_fields(error_obj, detail)
    if error_obj.get("unexpected_fields") is None:
        message_text = str(error_message or "")
        marker = "Unexpected root-level field(s): "
        if marker in message_text:
            tail = message_text.split(marker, 1)[1].split(".", 1)[0]
            parsed = [item.strip() for item in tail.split(",") if item.strip()]
            if parsed:
                error_obj["unexpected_fields"] = parsed

    if error_code == "FS_NOT_FOUND" and not error_obj.get("hint") and detail.get("path") and not detail.get("resolved_path"):
        path_obj = Path(str(detail.get("path")))
        try:
            file_service = FileService.from_context(context)
            hint = await get_path_not_found_hint(file_service, path_obj)
            if hint:
                error_obj["hint"] = hint
        except Exception:
            pass

    normalized["error"] = error_obj
    data_payload = normalized.get("data")
    if isinstance(data_payload, dict):
        detail_like = data_payload.get("detail")
        if isinstance(detail_like, dict) and _is_diagnostic_failure_data(detail_like):
            normalized["data"] = None
        elif _is_diagnostic_failure_data(data_payload):
            normalized["data"] = None

    return normalized


def filesystem_public_handler(
    *,
    default_error_code: str = FS_INTERNAL_ERROR,
    normalize_params: bool = True,
    schema_aliases: tuple[str, ...] = (),
    allowed_params: tuple[str, ...] = (),
    default_view: str = "full",
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Decorator that enforces the filesystem envelope and invocation contract."""

    def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        @wraps(func)
        async def wrapper(*args: Any, **kwargs: Any) -> dict[str, Any]:
            started_at = start_timer()
            params, context = resolve_handler_invocation(*args, **kwargs)
            repair_warnings: list[str] = []
            try:
                if normalize_params:
                    params = normalize_common_params(params)
                allowed_keys = resolve_declared_param_keys(
                    func.__name__,
                    schema_aliases=schema_aliases,
                    explicit_allowed_params=allowed_params,
                )
                params, repair_warnings = repair_known_param_misbindings(
                    params,
                    tool_name=func.__name__,
                    allowed_keys=allowed_keys,
                )
                validate_declared_param_keys(
                    params,
                    tool_name=func.__name__,
                    allowed_keys=allowed_keys,
                )
                trace_id = extract_trace_id(params, context)
                response_view = resolve_response_view(params, default=default_view)
                include_normalized_size = resolve_include_normalized_size(params)
                max_output_chars_error = validate_max_output_chars_param(params)
                if max_output_chars_error is not None:
                    envelope = normalize_deprecated_result(
                        max_output_chars_error,
                        started_at=started_at,
                        default_error_code=FS_VALIDATION_FAILED,
                        trace_id=trace_id,
                    )
                    envelope = _merge_meta_warnings(envelope, repair_warnings)
                    viewed = apply_output_view(
                        envelope,
                        view=response_view,
                        include_normalized_size=include_normalized_size,
                    )
                    record_filesystem_tool_metric(
                        func.__name__,
                        success=False,
                        duration_ms=int(viewed.get("meta", {}).get("duration_ms", 0) or 0),
                    )
                    return viewed
                default_max_output_chars = None
                if params.get("max_output_chars") is None:
                    default_max_output_chars = await _load_default_max_output_chars(context)
                max_output_chars = resolve_max_output_chars(
                    params,
                    default_max_output_chars=default_max_output_chars,
                )
                raw_result = await func(params, context)
            except Exception as error:
                default_code = FS_VALIDATION_FAILED if isinstance(error, ValueError) else default_error_code
                fs_error = coerce_filesystem_error(error, default_code=default_code)
                failure = error_envelope(
                    fs_error.error_code,
                    fs_error.error_message,
                    started_at=started_at,
                    data=fs_error.data,
                    detail=fs_error.data,
                    hint=(fs_error.data or {}).get("hint") if isinstance(fs_error.data, dict) else None,
                    next_action=(fs_error.data or {}).get("next_action") if isinstance(fs_error.data, dict) else None,
                    remediation=(fs_error.data or {}).get("remediation") if isinstance(fs_error.data, dict) else None,
                    warnings=[*repair_warnings, f"handler_exception: {error.__class__.__name__}"],
                    trace_id=extract_trace_id(params, context),
                )
                record_filesystem_tool_metric(
                    func.__name__,
                    success=False,
                    duration_ms=int(failure.get("meta", {}).get("duration_ms", 0) or 0),
                )
                return failure

            envelope = normalize_deprecated_result(
                raw_result,
                started_at=started_at,
                default_error_code=default_error_code,
                trace_id=trace_id,
            )
            envelope = _merge_meta_warnings(envelope, repair_warnings)
            envelope = await _enrich_error_envelope(envelope, context)
            viewed = apply_output_view(
                envelope,
                view=response_view,
                include_normalized_size=include_normalized_size,
            )
            normalized = apply_output_chars_cap(
                viewed,
                max_output_chars=max_output_chars,
            )
            record_filesystem_tool_metric(
                func.__name__,
                success=bool(normalized.get("success")),
                duration_ms=int(normalized.get("meta", {}).get("duration_ms", 0) or 0),
            )
            return normalized

        return wrapper

    return decorator


__all__ = ["filesystem_public_handler"]
