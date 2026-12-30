"""Toolsmith handler response contract (SSOT envelope + error codes)."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable
from functools import wraps
from typing import Any

from kait_os_main.core.common.tool_result_presentation import prune_null_values
from kait_os_main.tools.handlers.common.handler_io import extract_trace_id
from kait_os_main.tools.handlers.filesystem.contracts.envelope import (
    FS_CONTRACT_META_KEY,
    error_envelope,
    merge_warnings,
    start_timer,
    success_envelope,
)
from kait_os_main.tools.handlers.filesystem.core.params import resolve_handler_invocation

TS_VALIDATION_FAILED = "TS_VALIDATION_FAILED"
TS_TOOL_NOT_FOUND = "TS_TOOL_NOT_FOUND"
TS_TOOL_ALREADY_EXISTS = "TS_TOOL_ALREADY_EXISTS"
TS_ENV_MISSING = "TS_ENV_MISSING"
TS_BIND_FAILED = "TS_BIND_FAILED"
TS_DB_UNAVAILABLE = "TS_DB_UNAVAILABLE"
TS_INTERNAL_ERROR = "TS_INTERNAL_ERROR"
TS_NO_OP = "TS_NO_OP"

_INTERNAL_WORKFLOW_ERROR_HINT = (
    "dry_run=true + strict_required=true로 build_spec를 재검증하고, "
    "provider_type/inputs_schema/outputs_schema를 명시하세요."
)
_RETRYABLE_TRANSIENT_ERROR_MARKERS: tuple[str, ...] = (
    "generator didn't stop after athrow()",
    "athrow()",
)
_READ_ONLY_TOOL_MANAGER_ACTIONS: set[str] = {
    "list",
    "categories",
    "tree",
    "info",
    "check_env",
    "env_keys",
    "processor_tools",
}
_TRANSIENT_RETRY_DELAY_SEC = 0.02

logger = logging.getLogger(__name__)


class ToolsmithValidationError(ValueError):
    """Validation failure that should be returned as a Toolsmith contract error."""

    def __init__(
        self,
        message: str,
        *,
        field: str,
        expected: str,
        received: Any = None,
        hint: str | None = None,
        minimum: int | float | None = None,
        maximum: int | float | None = None,
    ) -> None:
        super().__init__(message)
        detail: dict[str, Any] = {
            "field": field,
            "expected": expected,
            "received": received,
        }
        if minimum is not None:
            detail["minimum"] = minimum
        if maximum is not None:
            detail["maximum"] = maximum
        if hint:
            detail["hint"] = hint
        self.detail = detail


def _sanitize_toolsmith_error_payload(error_message: str, error_code: str) -> tuple[str, str, dict[str, Any] | None]:
    lowered = str(error_message or "").strip().lower()
    if "generator didn't stop after athrow()" in lowered or "athrow()" in lowered:
        return (
            "toolsmith 실행 중 내부 워크플로우 오류가 발생했습니다.",
            TS_INTERNAL_ERROR,
            {
                "hint": _INTERNAL_WORKFLOW_ERROR_HINT,
                "internal_error_kind": "async_generator_finalize",
                "retryable": True,
            },
        )
    return error_message, error_code, None


def _is_retryable_transient_toolsmith_error(value: Any) -> bool:
    text = str(value or "").strip().lower()
    if not text:
        return False
    return any(marker in text for marker in _RETRYABLE_TRANSIENT_ERROR_MARKERS)


def _result_contains_retryable_transient_error(result: Any) -> bool:
    if not isinstance(result, dict):
        return False

    candidates: list[Any] = [
        result.get("error_message"),
        result.get("error"),
        result.get("message"),
    ]
    data = result.get("data")
    if isinstance(data, dict):
        candidates.extend(
            [
                data.get("error_message"),
                data.get("error"),
                data.get("message"),
                data.get("detail"),
            ]
        )
    return any(_is_retryable_transient_toolsmith_error(item) for item in candidates)


def _is_retry_safe_toolsmith_call(params: dict[str, Any] | None, *, function_name: str) -> bool:
    payload = params if isinstance(params, dict) else {}
    if bool(payload.get("dry_run")):
        return True

    action = str(payload.get("action") or "").strip().lower()
    if function_name == "tool_manager":
        return action in _READ_ONLY_TOOL_MANAGER_ACTIONS
    if function_name == "toolsmith_plan_tool":
        return True
    if function_name == "toolsmith":
        mode = str(payload.get("mode") or "").strip().lower()
        if mode in {"", "auto_mint"}:
            # auto_mint 기본 auto_apply는 dry_run=true이므로 재시도 안전
            return True
        if mode == "manual_apply":
            return bool(payload.get("dry_run"))
    return False


def infer_toolsmith_error_code(
    message: str | None,
    default_code: str = TS_INTERNAL_ERROR,
) -> str:
    text = (message or "").strip().lower()
    if not text:
        return default_code

    if "database" in text or "db" in text:
        return TS_DB_UNAVAILABLE
    if any(token in text for token in ("already bound", "was not bound", "no changes")):
        return TS_NO_OP
    if "already exists" in text or "already bound" in text:
        return TS_TOOL_ALREADY_EXISTS
    if "not found" in text:
        return TS_TOOL_NOT_FOUND
    if "missing" in text and "env" in text:
        return TS_ENV_MISSING
    if "bind" in text and ("failed" in text or "not available" in text):
        return TS_BIND_FAILED
    if any(
        token in text
        for token in (
            "required",
            "invalid",
            "validation",
            "unsupported",
            "unknown",
            "must",
            "parse",
            "schema",
        )
    ):
        return TS_VALIDATION_FAILED
    return default_code


def toolsmith_noop_envelope(
    *,
    message: str,
    data: dict[str, Any] | None = None,
    warnings: list[str] | None = None,
    trace_id: str | None = None,
) -> dict[str, Any]:
    envelope = success_envelope(
        data or {},
        started_at=start_timer(),
        warnings=warnings,
        trace_id=trace_id,
    )
    envelope["error_code"] = TS_NO_OP
    envelope["error_message"] = str(message or "No-op")
    envelope["meta"] = dict(envelope.get("meta") or {})
    envelope["meta"]["warnings"] = merge_warnings(
        envelope["meta"].get("warnings"),
        error_code=TS_NO_OP,
        error_message=envelope["error_message"],
    )
    return _finalize_toolsmith_envelope(envelope)


def _coerce_dict_payload(value: Any) -> Any:
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("{") and text.endswith("}"):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                return value
    return value


def _is_contract_envelope(result: Any) -> bool:
    if not isinstance(result, dict):
        return False
    if "success" not in result:
        return False
    if not isinstance(result.get("meta"), dict):
        return False
    if result.get("success") is True:
        return True
    if result.get("success") is False:
        return {"error_code", "error_message"}.issubset(result.keys())
    return False


def _pop_contract_meta(payload: dict[str, Any]) -> dict[str, Any]:
    meta = payload.pop(FS_CONTRACT_META_KEY, None)
    if isinstance(meta, dict):
        return meta
    return {}


def _sync_actual_payload_bytes(envelope: dict[str, Any]) -> dict[str, Any]:
    meta = envelope.get("meta")
    if not isinstance(meta, dict):
        return envelope
    limits = meta.get("limits")
    if not isinstance(limits, dict) or "max_payload_bytes" not in limits:
        return envelope
    for _ in range(3):
        try:
            limits["actual_payload_bytes"] = len(json.dumps(envelope, ensure_ascii=False).encode("utf-8"))
        except Exception:
            return envelope
    return envelope


def _finalize_toolsmith_envelope(envelope: dict[str, Any]) -> dict[str, Any]:
    finalized = prune_null_values(envelope)
    if not isinstance(finalized, dict):
        return envelope
    return _sync_actual_payload_bytes(finalized)


def normalize_deprecated_result(
    result: Any,
    *,
    started_at: float,
    default_error_code: str,
    trace_id: str | None = None,
) -> dict[str, Any]:
    result = _coerce_dict_payload(result)

    if _is_contract_envelope(result):
        envelope = dict(result)
        if envelope.get("success") is False:
            error_message = str(envelope.get("error_message") or envelope.get("error") or "")
            error_code = str(envelope.get("error_code") or infer_toolsmith_error_code(error_message, default_error_code))
            sanitized_message, sanitized_code, sanitized_data = _sanitize_toolsmith_error_payload(error_message, error_code)
            envelope["error_code"] = sanitized_code
            envelope["error_message"] = sanitized_message or "Toolsmith handler returned success=false"
            if isinstance(sanitized_data, dict):
                next_data = envelope.get("data")
                if next_data is None:
                    next_data = {}
                elif not isinstance(next_data, dict):
                    next_data = {"value": next_data}
                for key, value in sanitized_data.items():
                    next_data.setdefault(key, value)
                envelope["data"] = next_data
            envelope["meta"] = dict(envelope.get("meta") or {})
            envelope["meta"]["warnings"] = merge_warnings(
                envelope["meta"].get("warnings"),
                error_code=envelope["error_code"],
                error_message=envelope["error_message"],
            )
        elif envelope.get("error_code"):
            envelope["error_message"] = str(envelope.get("error_message") or envelope.get("message") or "")
            envelope["meta"] = dict(envelope.get("meta") or {})
            envelope["meta"]["warnings"] = merge_warnings(
                envelope["meta"].get("warnings"),
                error_code=str(envelope.get("error_code")),
                error_message=envelope["error_message"] or None,
            )
        meta = dict(envelope.get("meta") or {})
        meta.setdefault("duration_ms", max(0, int((time.perf_counter() - started_at) * 1000)))
        meta.setdefault("truncated", False)
        meta.setdefault("warnings", [])
        if trace_id is not None:
            meta.setdefault("trace_id", trace_id)
        if meta.get("limits") is None:
            meta.pop("limits", None)
        if meta.get("trace_id") is None:
            meta.pop("trace_id", None)
        envelope["meta"] = meta
        return _finalize_toolsmith_envelope(envelope)

    if isinstance(result, dict):
        payload = dict(result)
        contract_meta = _pop_contract_meta(payload)

        truncated = bool(contract_meta.get("truncated", payload.get("truncated", False)))
        limits = contract_meta.get("limits")
        warnings = contract_meta.get("warnings")
        trace_id = contract_meta.get("trace_id") or trace_id

        deprecated_error_message = None
        if payload.get("success") is False:
            deprecated_error_message = (
                payload.get("error_message")
                or payload.get("error")
                or payload.get("message")
                or "Toolsmith handler returned success=false"
            )
        elif payload.get("error"):
            deprecated_error_message = str(payload.get("error"))
        elif payload.get("error_code") and (payload.get("error_message") or payload.get("error") or payload.get("success") is False):
            deprecated_error_message = str(payload.get("error_message") or payload.get("message") or "Toolsmith error")

        if deprecated_error_message:
            error_code = str(
                payload.get("error_code") or infer_toolsmith_error_code(deprecated_error_message, default_error_code)
            )
            sanitized_message, sanitized_code, sanitized_data = _sanitize_toolsmith_error_payload(
                deprecated_error_message,
                error_code,
            )
            data = {
                key: value
                for key, value in payload.items()
                if key not in {"success", "error", "error_code", "error_message", "meta"}
            }
            if isinstance(sanitized_data, dict):
                for key, value in sanitized_data.items():
                    data.setdefault(key, value)
            envelope = error_envelope(
                error_code=sanitized_code,
                error_message=sanitized_message,
                started_at=started_at,
                data=data or None,
                truncated=truncated,
                limits=limits,
                warnings=warnings,
                trace_id=trace_id,
            )
            return _finalize_toolsmith_envelope(envelope)

        envelope = success_envelope(
            payload,
            started_at=started_at,
            truncated=truncated,
            limits=limits,
            warnings=warnings,
            trace_id=trace_id,
        )
        return _finalize_toolsmith_envelope(envelope)

    if result is None:
        envelope = success_envelope(None, started_at=started_at, trace_id=trace_id)
        return _finalize_toolsmith_envelope(envelope)

    envelope = success_envelope({"value": result}, started_at=started_at, trace_id=trace_id)
    return _finalize_toolsmith_envelope(envelope)


def ensure_toolsmith_envelope(
    result: Any,
    *,
    started_at: float | None = None,
    default_error_code: str = TS_INTERNAL_ERROR,
    trace_id: str | None = None,
) -> dict[str, Any]:
    return normalize_deprecated_result(
        result,
        started_at=started_at if started_at is not None else start_timer(),
        default_error_code=default_error_code,
        trace_id=trace_id,
    )


def unwrap_toolsmith_data(result: dict[str, Any]) -> tuple[bool, dict[str, Any] | None, str | None, str | None]:
    if not isinstance(result, dict):
        return False, None, TS_INTERNAL_ERROR, "Invalid handler response"
    if "success" not in result:
        normalized = ensure_toolsmith_envelope(result)
        return (
            bool(normalized.get("success")),
            normalized.get("data"),
            normalized.get("error_code"),
            normalized.get("error_message"),
        )
    return (
        bool(result.get("success")),
        result.get("data"),
        result.get("error_code"),
        result.get("error_message"),
    )


def toolsmith_public_handler(
    *,
    default_error_code: str = TS_INTERNAL_ERROR,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Decorator that enforces Toolsmith SSOT envelope."""

    def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        @wraps(func)
        async def wrapper(*args: Any, **kwargs: Any) -> dict[str, Any]:
            started_at = start_timer()
            trace_id: str | None = None
            params: dict[str, Any] | None = None
            context: dict[str, Any] | None = None

            try:
                params, context = resolve_handler_invocation(*args, **kwargs)
                trace_id = extract_trace_id(params, context)
                retry_safe = _is_retry_safe_toolsmith_call(params, function_name=func.__name__)
                max_attempts = 2 if retry_safe else 1

                for attempt in range(1, max_attempts + 1):
                    try:
                        raw_result = await func(params, context)
                    except Exception as error:
                        if (
                            attempt < max_attempts
                            and _is_retryable_transient_toolsmith_error(error)
                        ):
                            logger.warning(
                                "[Toolsmith] transient workflow error detected; retrying once "
                                "(handler=%s, attempt=%s/%s): %s",
                                func.__name__,
                                attempt,
                                max_attempts,
                                error,
                            )
                            await asyncio.sleep(_TRANSIENT_RETRY_DELAY_SEC)
                            continue
                        raise

                    if (
                        attempt < max_attempts
                        and _result_contains_retryable_transient_error(raw_result)
                    ):
                        logger.warning(
                            "[Toolsmith] transient workflow result error detected; retrying once "
                            "(handler=%s, attempt=%s/%s)",
                            func.__name__,
                            attempt,
                            max_attempts,
                        )
                        await asyncio.sleep(_TRANSIENT_RETRY_DELAY_SEC)
                        continue

                    return normalize_deprecated_result(
                        raw_result,
                        started_at=started_at,
                        default_error_code=default_error_code,
                        trace_id=trace_id,
                    )

                return _finalize_toolsmith_envelope(
                    error_envelope(
                        TS_INTERNAL_ERROR,
                        "toolsmith transient retry loop exhausted",
                        started_at=started_at,
                        trace_id=trace_id,
                    )
                )
            except Exception as error:
                if isinstance(error, ToolsmithValidationError):
                    return _finalize_toolsmith_envelope(
                        error_envelope(
                            TS_VALIDATION_FAILED,
                            str(error),
                            started_at=started_at,
                            data={"error_detail": error.detail},
                            trace_id=trace_id,
                        )
                    )
                try:
                    from kait_os_main.core.permissions.approval_policy import HITLInterrupt

                    if isinstance(error, HITLInterrupt):
                        raise
                except ImportError:
                    pass
                message = str(error) or f"{error.__class__.__name__} occurred"
                public_message, public_error_code, public_data = _sanitize_toolsmith_error_payload(
                    message,
                    infer_toolsmith_error_code(message, default_error_code),
                )
                return _finalize_toolsmith_envelope(
                    error_envelope(
                        public_error_code,
                        public_message,
                        started_at=started_at,
                        data=public_data,
                        warnings=[f"handler_exception: {error.__class__.__name__}"],
                        trace_id=trace_id,
                    )
                )

        return wrapper

    return decorator


__all__ = [
    "TS_BIND_FAILED",
    "TS_DB_UNAVAILABLE",
    "TS_ENV_MISSING",
    "TS_INTERNAL_ERROR",
    "TS_NO_OP",
    "TS_TOOL_ALREADY_EXISTS",
    "TS_TOOL_NOT_FOUND",
    "TS_VALIDATION_FAILED",
    "ToolsmithValidationError",
    "ensure_toolsmith_envelope",
    "infer_toolsmith_error_code",
    "normalize_deprecated_result",
    "toolsmith_noop_envelope",
    "toolsmith_public_handler",
    "unwrap_toolsmith_data",
]


def with_action(envelope: Any, action: str) -> Any:
    if not isinstance(envelope, dict):
        return envelope

    data = envelope.get("data")
    if isinstance(data, dict):
        merged_data = dict(data)
        merged_data.setdefault("action", action)
    elif data is None:
        merged_data = {"action": action}
    else:
        merged_data = {"action": action, "result": data}

    wrapped = dict(envelope)
    wrapped["data"] = merged_data
    return wrapped
