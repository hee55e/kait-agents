"""Codex-style tool wrappers implemented on top of existing UTCP primitives."""

from __future__ import annotations

import asyncio
import builtins
import json
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, TypedDict
from urllib.parse import urlparse
from uuid import UUID

from kait_os_main.core.common.env_flags import coerce_bool_value
from kait_os_main.core.common.error_payload import normalize_error_payload
from kait_os_main.core.common.run_cache_keys import APPROVED_ACTIONS, APPROVED_TOOL_NAMES, RUN_CACHE_KEY
from kait_os_main.core.common.tool_result_normalizer import project_tool_result_for_summary
from kait_os_main.core.common.tool_result_presentation import prune_null_values
from kait_os_main.core.execution.runtime_dependencies import get_tool_executor_factory
from kait_os_main.core.filesystem import FileService
from kait_os_main.tools.tool_registry import get_utcp_manual

_DEFAULT_EXEC_YIELD_TIME_MS = 15000
_CODEX_SEARCH_MAX_RESULTS = 1000

_CODEX_NON_SHELL_INNER_BY_OUTER = {
    "list": "list_directory",
    "read": "read_file",
    "search": "search_files",
}
_CODEX_NON_SHELL_INNER_TOOL_NAMES = frozenset(_CODEX_NON_SHELL_INNER_BY_OUTER.values())


def _as_context(context: dict[str, Any] | None) -> dict[str, Any]:
    if isinstance(context, dict):
        return context
    return {}


def _context_user_id(context: dict[str, Any]) -> str | None:
    user_id = context.get("user_id")
    if user_id:
        return str(user_id)
    user = context.get("user")
    if user is None:
        return None
    user_from_obj = getattr(user, "user_id", None) or getattr(user, "id", None)
    if user_from_obj:
        return str(user_from_obj)
    return None


def _issue_non_shell_inner_approval(
    *,
    tool_name: str,
    tool_args: dict[str, Any],
    context: dict[str, Any],
) -> object | None:
    """Attenuate one approved outer alias replay to one raw inner invocation."""

    if tool_name not in _CODEX_NON_SHELL_INNER_TOOL_NAMES:
        return None
    if context.get("skip_hitl") is not True:
        return None

    outer_tool_name = str(context.get("tool_name") or "").strip().lower()
    if _CODEX_NON_SHELL_INNER_BY_OUTER.get(outer_tool_name) != tool_name:
        return None

    tool_call_id = str(context.get("tool_call_id") or "").strip()
    user_id = str(_context_user_id(context) or "").strip()
    ai_instance_id = str(context.get("ai_instance_id") or context.get("current_ai_id") or "").strip()
    if not tool_call_id or not user_id or not ai_instance_id:
        return None

    from kait_os_main.tools.tool_executor import (
        issue_codex_inner_approval_grant,
    )

    return issue_codex_inner_approval_grant(
        outer_tool_name=outer_tool_name,
        inner_tool_name=tool_name,
        tool_call_id=tool_call_id,
        user_id=user_id,
        ai_instance_id=ai_instance_id,
        raw_tool_args=tool_args,
    )


def _consume_request_global_non_shell_approval() -> None:
    """Consume only broad request-global replay state after sealed grant issuance."""

    from kait_os_main.tools.tool_context import (
        get_tool_execution_context,
        set_tool_execution_context,
    )

    request_context = get_tool_execution_context()
    if not isinstance(request_context, dict):
        return

    sanitized_context = dict(request_context)
    sanitized_context.pop("skip_hitl", None)
    sanitized_context.pop("approved_actions", None)
    sanitized_context.pop("approved_tool_names", None)

    run_cache = sanitized_context.get(RUN_CACHE_KEY)
    if isinstance(run_cache, dict):
        sanitized_context[RUN_CACHE_KEY] = {
            key: value
            for key, value in run_cache.items()
            if key not in {APPROVED_ACTIONS, APPROVED_TOOL_NAMES}
        }

    set_tool_execution_context(sanitized_context)


def _build_inner_run_context(
    *,
    tool_name: str,
    tool_args: dict[str, Any],
    context: dict[str, Any],
) -> dict[str, Any]:
    if tool_name not in _CODEX_NON_SHELL_INNER_TOOL_NAMES:
        # Shell compatibility retains its existing replay/fingerprint owner.
        return {"skip_hitl": True, **context}

    run_context = dict(context)
    run_context.pop("skip_hitl", None)
    run_context.pop("approved_actions", None)
    run_context.pop("approved_tool_names", None)

    run_cache = run_context.get(RUN_CACHE_KEY)
    if isinstance(run_cache, dict):
        run_context[RUN_CACHE_KEY] = {
            key: value
            for key, value in run_cache.items()
            if key not in {APPROVED_ACTIONS, APPROVED_TOOL_NAMES}
        }

    grant = _issue_non_shell_inner_approval(
        tool_name=tool_name,
        tool_args=tool_args,
        context=context,
    )
    if grant is not None:
        # The outer Tool Gate replay signal authorizes issuance once. Mutate
        # the caller-owned request context only after a sealed grant exists so
        # a duplicate wrapper invocation cannot mint another inner approval.
        context.pop("skip_hitl", None)
        _consume_request_global_non_shell_approval()
        from kait_os_main.tools.tool_executor import (
            CODEX_INNER_APPROVAL_GRANT_CONTEXT_KEY,
        )

        run_context[CODEX_INNER_APPROVAL_GRANT_CONTEXT_KEY] = grant
    return run_context


def _update_inner_executor_context(executor: Any, run_context: dict[str, Any]) -> None:
    """Replace request-scoped approval state without discarding server authorization."""

    scoped_context = dict(run_context)
    for key in ("skip_hitl", "approved_actions", "approved_tool_names", RUN_CACHE_KEY):
        scoped_context.setdefault(key, None)
    from kait_os_main.tools.tool_executor import (
        CODEX_INNER_APPROVAL_GRANT_CONTEXT_KEY,
    )

    scoped_context.setdefault(CODEX_INNER_APPROVAL_GRANT_CONTEXT_KEY, None)
    preserving_update = getattr(
        executor,
        "_update_context_preserving_trusted_authorization",
        None,
    )
    if callable(preserving_update):
        preserving_update(**scoped_context)
        return
    executor.update_context(**scoped_context)


def _is_verified_direct_codex_context(context: dict[str, Any]) -> bool:
    evidence = context.get("utcp_direct_admission")
    user = context.get("user")
    outer_tool_name = str(context.get("tool_name") or "").strip().lower()
    if evidence is None or user is None or not outer_tool_name:
        return False

    from kait_os_main.tools.tool_executor import (
        validate_utcp_direct_admission,
    )

    return validate_utcp_direct_admission(
        evidence,
        tool_name=outer_tool_name,
        user=user,
    )


def _direct_approval_required_result(approval: Any) -> dict[str, Any]:
    message = (
        "This direct UTCP request requires approval through a session-bound Tool Gate; "
        "the direct endpoint does not issue reusable approval tokens."
    )
    return _build_error_result(
        code="utcp_direct_approval_required",
        message=message,
        status="pending_approval",
        approval={
            "tool_name": str(getattr(approval, "tool_name", "") or ""),
            "skeleton_args": dict(getattr(approval, "skeleton_args", {}) or {}),
            "reason": str(getattr(approval, "reason", "") or ""),
            "risk_level": str(getattr(approval, "risk_level", "") or ""),
        },
    )


def _invalid_integer_result(*, field: str, provided: Any, minimum: int, maximum: int | None = None) -> dict[str, Any]:
    if maximum is None:
        message = f"{field} must be an integer >= {minimum}"
    else:
        message = f"{field} must be an integer between {minimum} and {maximum}"
    detail: dict[str, Any] = {
        "code": "CODEX_VALIDATION_FAILED",
        "message": message,
        "field": field,
        "provided": provided,
        "minimum": minimum,
    }
    if maximum is not None:
        detail["maximum"] = maximum

    result = _build_error_result(code="CODEX_VALIDATION_FAILED", message=message)
    result["field"] = field
    result["error_detail"] = detail
    error_obj = result.get("error")
    if isinstance(error_obj, dict):
        error_obj["field"] = field
        error_obj["detail"] = detail
    return result


def _optional_int_argument(
    value: Any,
    *,
    field: str,
    minimum: int,
    maximum: int | None = None,
) -> tuple[int | None, dict[str, Any] | None]:
    if value is None:
        return None, None
    if isinstance(value, bool) or not isinstance(value, int):
        return None, _invalid_integer_result(field=field, provided=value, minimum=minimum, maximum=maximum)
    if value < minimum or (maximum is not None and value > maximum):
        return None, _invalid_integer_result(field=field, provided=value, minimum=minimum, maximum=maximum)
    return value, None


def _set_optional_int_argument(
    tool_args: dict[str, Any],
    key: str,
    value: Any,
    *,
    minimum: int,
    maximum: int | None = None,
) -> dict[str, Any] | None:
    parsed, error = _optional_int_argument(value, field=key, minimum=minimum, maximum=maximum)
    if error is not None:
        return error
    if parsed is not None:
        tool_args[key] = parsed
    return None


def _coerce_str_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        cleaned = value.strip()
        return [cleaned] if cleaned else []
    if isinstance(value, builtins.list):
        values: list[str] = []
        for item in value:
            text = str(item).strip()
            if text:
                values.append(text)
        return values
    text = str(value).strip()
    return [text] if text else []


def _coerce_optional_bool(value: Any) -> bool | None:
    return coerce_bool_value(value, default=None)


def _apply_filesystem_runtime_options(
    tool_args: dict[str, Any],
    *,
    profile: Any = None,
    view: Any = None,
    include_normalized_size: Any = None,
    max_output_chars: Any = None,
) -> dict[str, Any] | None:
    if isinstance(profile, str) and profile.strip():
        tool_args["profile"] = profile.strip().lower()
    if isinstance(view, str) and view.strip():
        tool_args["view"] = view.strip().lower()

    normalized_size = _coerce_optional_bool(include_normalized_size)
    if normalized_size is not None:
        tool_args["include_normalized_size"] = normalized_size

    return _set_optional_int_argument(
        tool_args,
        "max_output_chars",
        max_output_chars,
        minimum=1_024,
        maximum=2_000_000,
    )


def _apply_filesystem_guardrail_options(
    tool_args: dict[str, Any],
    *,
    max_nodes: Any = None,
    max_total_bytes: Any = None,
    time_budget_ms: Any = None,
    max_results: Any = None,
) -> dict[str, Any] | None:
    for key, value in (
        ("max_nodes", max_nodes),
        ("max_total_bytes", max_total_bytes),
        ("time_budget_ms", time_budget_ms),
        ("max_results", max_results),
    ):
        validation_error = _set_optional_int_argument(tool_args, key, value, minimum=1)
        if validation_error is not None:
            return validation_error
    return None


def _project_codex_public_result(result: dict[str, Any] | Any) -> dict[str, Any] | Any:
    projected = project_tool_result_for_summary(result)
    if isinstance(projected, dict):
        return prune_null_values(projected)
    return projected


def _project_codex_filesystem_result(result: dict[str, Any] | Any) -> dict[str, Any] | Any:
    return _project_codex_public_result(result)


def _extract_error_message(result: dict[str, Any]) -> str:
    raw_error = result.get("error")
    if isinstance(raw_error, dict):
        message = raw_error.get("message")
        if message:
            return str(message)
    elif raw_error:
        return str(raw_error)

    tool_error = result.get("tool_error")
    if tool_error:
        return str(tool_error)
    process_error = result.get("process_error")
    if isinstance(process_error, dict) and process_error.get("message"):
        return str(process_error.get("message"))
    error_message = result.get("error_message")
    if error_message:
        return str(error_message)
    return "Tool execution failed."


def _build_error_result(
    *,
    code: str,
    message: str,
    hint: str | None = None,
    status: str = "error",
    **extras: Any,
) -> dict[str, Any]:
    detail: dict[str, Any] = {"code": str(code), "message": str(message)}
    if hint:
        detail["hint"] = str(hint)
    error_obj: dict[str, Any] = {
        "code": str(code),
        "error_code": str(code),
        "message": str(message),
        "detail": detail,
    }
    if hint:
        error_obj["hint"] = str(hint)
    payload: dict[str, Any] = {
        "success": False,
        "ok": False,
        "status": status,
        "error": error_obj,
        "error_message": str(message),
        "error_code": str(code),
        "error_detail": detail,
    }
    if hint:
        payload["hint"] = str(hint)
    payload.update(extras)
    return payload


def _attach_result_contract(
    result: dict[str, Any] | Any,
    *,
    default_error_code: str,
    hint: str | None = None,
) -> dict[str, Any]:
    if not isinstance(result, dict):
        return _build_error_result(
            code=default_error_code,
            message=f"Unexpected result type: {type(result).__name__}",
            hint=hint,
        )

    if "success" not in result:
        result["success"] = not _result_is_error(result)
    result["ok"] = bool(result.get("success"))

    if result["ok"]:
        return result

    message = _extract_error_message(result)
    code = str(result.get("error_code") or default_error_code)
    normalized = normalize_error_payload(
        result.get("error") if result.get("error") not in (None, "") else {"error_message": message, "error_code": code},
        default_code=code,
        default_message=message,
    )
    error_obj: dict[str, Any] = {
        "code": str(normalized.get("code") or code),
        "error_code": str(normalized.get("code") or code),
        "message": str(normalized.get("message") or message),
    }
    if normalized.get("details") is not None:
        error_obj["detail"] = normalized.get("details")

    detail = result.get("error_detail")
    if not isinstance(detail, dict):
        detail = {}
    detail.setdefault("code", error_obj["code"])
    detail.setdefault("message", error_obj["message"])
    if hint and "hint" not in detail:
        detail["hint"] = hint
    if "detail" not in error_obj:
        error_obj["detail"] = detail
    if hint and "hint" not in error_obj:
        error_obj["hint"] = hint
    result["error_detail"] = detail

    if hint and "hint" not in result:
        result["hint"] = hint
    result["error"] = error_obj
    result["error_message"] = error_obj["message"]
    result["error_code"] = error_obj["error_code"]
    result["ok"] = False
    result["success"] = False
    return result


def _extract_size_bytes(payload: dict[str, Any]) -> Any:
    for key in ("size_bytes", "size_bytes_on_disk", "size"):
        value = payload.get(key)
        if value is not None:
            return value
    return None


def _compact_search_row(row: dict[str, Any]) -> dict[str, Any]:
    compact: dict[str, Any] = {}
    for key in ("path", "name", "matches"):
        if row.get(key) is not None:
            compact[key] = row.get(key)
    size_bytes = _extract_size_bytes(row)
    if size_bytes is not None:
        compact["size_bytes"] = size_bytes
    return compact


def _infer_search_stop_reason(data: dict[str, Any], meta: dict[str, Any]) -> str | None:
    explicit = data.get("stop_reason") or data.get("scan_stop_reason")
    if explicit:
        return str(explicit)

    limits = meta.get("limits")
    if isinstance(limits, dict):
        try:
            max_nodes = int(limits.get("max_nodes"))
            used_nodes = int(limits.get("used_nodes"))
            if max_nodes > 0 and used_nodes >= max_nodes:
                return "max_scan_nodes_exceeded"
        except (TypeError, ValueError):
            pass

        try:
            max_total_bytes = int(limits.get("max_total_bytes"))
            used_total_bytes = int(limits.get("used_total_bytes"))
            if max_total_bytes > 0 and used_total_bytes >= max_total_bytes:
                return "max_total_bytes_exceeded"
        except (TypeError, ValueError):
            pass

    warnings = meta.get("warnings")
    if isinstance(warnings, builtins.list):
        for warning in warnings:
            lowered = str(warning).strip().lower()
            if "time_budget" in lowered:
                return "time_budget_ms_exceeded"
            if "max_nodes" in lowered:
                return "max_scan_nodes_exceeded"
            if "max_total_bytes" in lowered:
                return "max_total_bytes_exceeded"
    return None


def _normalize_search_result(result: dict[str, Any] | Any) -> dict[str, Any]:
    if not isinstance(result, dict):
        return _build_error_result(
            code="CODEX_SEARCH_FAILED",
            message=f"search_files returned unexpected type: {type(result).__name__}",
        )

    result = _attach_result_contract(result, default_error_code="CODEX_SEARCH_FAILED")
    if not result.get("success"):
        result.setdefault("partial", False)
        result.setdefault("result_count", 0)
        result.pop("stop_reason", None)
        result.pop("next_cursor", None)
        return result

    if "data" in result and not isinstance(result.get("data"), dict):
        return _build_error_result(
            code="CODEX_SEARCH_FAILED",
            message=f"search_files returned non-object data: {type(result.get('data')).__name__}",
        )

    data = _result_data_payload(result)
    if not isinstance(data, dict):
        result["data"] = {
            "results": [],
            "partial": False,
            "truncated": False,
        }
        result["partial"] = False
        result["result_count"] = 0
        result.pop("stop_reason", None)
        result.pop("next_cursor", None)
        return result

    meta = _result_meta_payload(result)
    rows = data.get("results")
    compact_rows: list[dict[str, Any]] = []
    if isinstance(rows, builtins.list):
        for row in rows:
            if isinstance(row, dict):
                compact_rows.append(_compact_search_row(row))
            else:
                compact_rows.append({"value": row})

    partial = bool(data.get("partial") or data.get("truncated") or meta.get("truncated"))
    stop_reason = _infer_search_stop_reason(data, meta) if partial else None

    compact_data: dict[str, Any] = {}
    for key in ("path", "scan_scope", "pattern", "content_pattern", "total_found", "files_scanned", "scanned_nodes"):
        if key in data:
            compact_data[key] = data.get(key)
    compact_data["results"] = compact_rows
    compact_data["result_count"] = len(compact_rows)
    compact_data["partial"] = partial
    if stop_reason:
        compact_data["stop_reason"] = stop_reason
    next_cursor = data.get("next_cursor")
    if next_cursor is not None:
        compact_data["next_cursor"] = next_cursor
    # Backward compatibility for existing callers.
    compact_data["truncated"] = partial
    if stop_reason:
        compact_data["scan_stop_reason"] = stop_reason

    result["data"] = compact_data
    result["partial"] = partial
    if stop_reason:
        result["stop_reason"] = stop_reason
    else:
        result.pop("stop_reason", None)
    if next_cursor is not None:
        result["next_cursor"] = next_cursor
    else:
        result.pop("next_cursor", None)
    result["result_count"] = compact_data.get("result_count", 0)
    return result


def _result_data_payload(result: dict[str, Any]) -> dict[str, Any]:
    data = result.get("data")
    if isinstance(data, dict):
        return data
    return result


def _result_meta_payload(result: dict[str, Any]) -> dict[str, Any]:
    meta = result.get("meta")
    if isinstance(meta, dict):
        return meta
    return {}


def _result_is_error(result: dict[str, Any]) -> bool:
    if result.get("success") is False:
        return True
    status = str(result.get("status") or "").strip().lower()
    if status in {"error", "failed", "not_found", "cancelled", "timeout"}:
        return True
    if result.get("error") or result.get("tool_error"):
        return True
    process_error = result.get("process_error")
    if isinstance(process_error, dict) and process_error:
        return True
    return False


def _result_is_truncated(result: dict[str, Any]) -> bool:
    data = _result_data_payload(result)
    meta = _result_meta_payload(result)
    if bool(data.get("truncated")) or bool(meta.get("truncated")):
        return True
    return False


def _append_warning(result: dict[str, Any], warning: str) -> None:
    if not warning:
        return
    meta = _result_meta_payload(result)
    if meta:
        raw = meta.get("warnings")
        warnings = raw if isinstance(raw, builtins.list) else []
        if warning not in warnings:
            warnings.append(warning)
        meta["warnings"] = warnings
        return

    raw = result.get("warnings")
    warnings = raw if isinstance(raw, builtins.list) else []
    if warning not in warnings:
        warnings.append(warning)
    result["warnings"] = warnings


async def _execute_utcp_tool(
    *,
    tool_name: str,
    tool_args: dict[str, Any],
    context: dict[str, Any],
) -> dict[str, Any]:
    manual = get_utcp_manual(tool_name, enforce_policy=False)
    if not manual:
        return {
            "success": False,
            "status": "error",
            "error": f"UTCP manual not found: {tool_name}",
            "_codex_transport_error": True,
        }

    user_id = _context_user_id(context)
    user_ref = context.get("user")
    if user_ref is None and user_id:
        user_ref = SimpleNamespace(id=user_id)

    from kait_os_main.core.execution.executor_config_access import (
        resolve_executor_authorization_document,
    )

    executor = get_tool_executor_factory().create(
        db=context.get("db"),
        user=user_ref,
        session_id=context.get("session_id"),
        ai_instance_id=context.get("ai_instance_id"),
        unit_of_work=context.get("unit_of_work"),
        trusted_authorization_document=resolve_executor_authorization_document(
            context.get("executor_config")
        ),
    )
    run_context = _build_inner_run_context(
        tool_name=tool_name,
        tool_args=tool_args,
        context=context,
    )
    _update_inner_executor_context(executor, run_context)
    trace_id = context.get("trace_id") or context.get("execution_id") or context.get("request_id")
    if trace_id:
        run_context["trace_id"] = str(trace_id)

    try:
        result = await executor.execute(manual, tool_args, context=run_context)
    except Exception as execution_error:
        from kait_os_main.core.permissions.approval_policy import HITLInterrupt

        if isinstance(execution_error, HITLInterrupt):
            if _is_verified_direct_codex_context(context):
                return _direct_approval_required_result(execution_error)
            raise
        return {
            "success": False,
            "status": "error",
            "error": str(execution_error),
            "error_code": "CODEX_TOOL_EXECUTION_ERROR",
            "_codex_transport_error": True,
        }
    if isinstance(result, dict):
        return result
    return {
        "success": False,
        "status": "error",
        "error": f"Unexpected tool result type: {type(result).__name__}",
        "_codex_transport_error": True,
    }


def _resolve_command_ok(result: dict[str, Any]) -> bool:
    command_success = result.get("command_success")
    if isinstance(command_success, bool):
        return command_success

    exit_code = result.get("exit_code")
    if isinstance(exit_code, int) and not isinstance(exit_code, bool):
        return exit_code == 0

    status = str(result.get("status") or "").strip().lower()
    if status in {"error", "failed", "not_found", "timeout"}:
        return False
    if status in {"running", "pending"}:
        return False
    if status in {"done", "ok", "success", "completed"}:
        return bool(result.get("success", True))

    return bool(result.get("success", False))


def _infer_exec_error_code(result: dict[str, Any], *, transport_ok: bool) -> str:
    if not transport_ok:
        return "CODEX_TRANSPORT_ERROR"

    status = str(result.get("status") or "").strip().lower()
    if status == "not_found":
        return "COMMAND_NOT_FOUND"

    message_candidates: list[str] = []
    for field in ("error", "tool_error", "stderr", "stdout"):
        value = result.get(field)
        if isinstance(value, str) and value.strip():
            message_candidates.append(value.strip().lower())
    message_candidates.append(_extract_error_message(result).strip().lower())
    message = " | ".join(message_candidates)
    command_not_found_markers = (
        "command not found",
        "not recognized",
        "is not recognized",
        "not recognized as an internal or external command",
        "no such file or directory",
        "cannot find the file",
        "executable file not found",
    )
    if any(marker in message for marker in command_not_found_markers):
        return "COMMAND_NOT_FOUND"

    exit_code = result.get("exit_code")
    if isinstance(exit_code, int) and exit_code == 127:
        return "COMMAND_NOT_FOUND"
    return "COMMAND_EXECUTION_FAILED"


def _normalize_exec_command_result(result: dict[str, Any] | Any) -> dict[str, Any]:
    if not isinstance(result, dict):
        return _build_error_result(
            code="CODEX_EXEC_COMMAND_FAILED",
            message=f"Unexpected exec_command result type: {type(result).__name__}",
        )

    transport_ok = not bool(result.pop("_codex_transport_error", False))
    command_ok = _resolve_command_ok(result)
    status = str(result.get("status") or "").strip().lower()
    is_running = status in {"running", "pending"}
    result["transport_ok"] = transport_ok
    result["command_ok"] = command_ok
    result["success"] = transport_ok if is_running else command_ok
    result["ok"] = result["success"]

    if command_ok or (is_running and transport_ok):
        if is_running:
            result.setdefault("requires_followup", True)
        return _attach_result_contract(result, default_error_code="CODEX_EXEC_COMMAND_FAILED")

    if not result.get("error"):
        result["error"] = "Command execution failed."
    default_code = _infer_exec_error_code(result, transport_ok=transport_ok)
    return _attach_result_contract(result, default_error_code=default_code)


async def exec_command(
    cmd: str | None = None,
    workdir: str | None = None,
    env: dict[str, Any] | None = None,
    timeout_seconds: int | None = None,
    yield_time_ms: int | None = None,
    return_logs_tail: int | None = None,
    background: bool = False,
    profile: str | None = None,
    view: str | None = None,
    _context: dict[str, Any] | None = None,
    **kwargs,
) -> dict[str, Any]:
    """Codex-compatible command execution wrapper -> UTCP run_command."""
    _ = kwargs
    context = _as_context(_context)

    if not isinstance(cmd, str) or not cmd.strip():
        return _build_error_result(
            code="MISSING_CMD",
            message="cmd is required",
            hint="Pass a non-empty command string.",
        )

    parsed_yield_time_ms, validation_error = _optional_int_argument(
        yield_time_ms,
        field="yield_time_ms",
        minimum=0,
        maximum=300000,
    )
    if validation_error is not None:
        return validation_error
    effective_wait_ms_before_async = (
        parsed_yield_time_ms if parsed_yield_time_ms is not None else _DEFAULT_EXEC_YIELD_TIME_MS
    )
    if not bool(background) and effective_wait_ms_before_async <= 0:
        effective_wait_ms_before_async = _DEFAULT_EXEC_YIELD_TIME_MS

    tool_args: dict[str, Any] = {
        "command": cmd,
        "background": bool(background),
        "wait_ms_before_async": effective_wait_ms_before_async,
    }

    if isinstance(workdir, str) and workdir.strip():
        tool_args["cwd"] = workdir

    validation_error = _set_optional_int_argument(
        tool_args,
        "timeout",
        timeout_seconds,
        minimum=1,
        maximum=86400,
    )
    if validation_error is not None:
        return validation_error
    validation_error = _set_optional_int_argument(
        tool_args,
        "return_logs_tail",
        return_logs_tail,
        minimum=0,
        maximum=200000,
    )
    if validation_error is not None:
        return validation_error

    if isinstance(env, dict):
        tool_args["env"] = {str(k): str(v) for k, v in env.items()}
    if isinstance(profile, str) and profile.strip():
        tool_args["profile"] = profile.strip().lower()
    if isinstance(view, str) and view.strip():
        tool_args["view"] = view.strip().lower()

    from kait_os_main.tools.handlers.terminal.shell_filesystem_scope import prepare_project_shell_args

    tool_args, scope_error = prepare_project_shell_args(tool_args, action="run", context=context)
    if scope_error:
        return _project_codex_public_result(scope_error)
    result = await _execute_utcp_tool(tool_name="run_command", tool_args=tool_args, context=context)
    if "command_id" in result and "session_id" not in result:
        result["session_id"] = result.get("command_id")
    return _project_codex_public_result(_normalize_exec_command_result(result))


async def write_stdin(
    session_id: str | None = None,
    chars: str | None = None,
    yield_time_ms: int | None = None,
    terminate: bool = False,
    add_newline: bool = False,
    view: str | None = None,
    log_compaction: dict[str, Any] | None = None,
    _context: dict[str, Any] | None = None,
    **kwargs,
) -> dict[str, Any]:
    """Codex-compatible stdin writer -> UTCP send_command_input."""
    _ = kwargs
    context = _as_context(_context)

    if not isinstance(session_id, str) or not session_id.strip():
        return _build_error_result(
            code="MISSING_SESSION_ID",
            message="session_id is required",
            hint="Use the session_id returned by exec_command.",
        )

    parsed_yield_time_ms, validation_error = _optional_int_argument(
        yield_time_ms,
        field="yield_time_ms",
        minimum=0,
        maximum=300000,
    )
    if validation_error is not None:
        return validation_error

    tool_args: dict[str, Any] = {
        "command_id": session_id,
        "terminate": bool(terminate),
        "add_newline": bool(add_newline),
        "wait_ms": parsed_yield_time_ms if parsed_yield_time_ms is not None else 0,
    }

    if chars is not None:
        if not isinstance(chars, str):
            return _build_error_result(
                code="INVALID_CHARS",
                message="chars must be a string",
            )
        tool_args["input"] = chars
    if isinstance(view, str) and view.strip():
        tool_args["view"] = view.strip().lower()
    if log_compaction is not None:
        tool_args["log_compaction"] = log_compaction

    result = await _execute_utcp_tool(tool_name="send_command_input", tool_args=tool_args, context=context)
    result.setdefault("session_id", session_id)
    if "success" not in result:
        result["success"] = not _result_is_error(result)
    return _project_codex_public_result(_attach_result_contract(
        result,
        default_error_code="WRITE_STDIN_FAILED",
        hint="Check session_id from exec_command(auto_background).",
    ))


async def command_status(
    session_id: str | None = None,
    command_id: str | None = None,
    wait: bool = False,
    wait_ms: int | None = None,
    yield_time_ms: int | None = None,
    cursor: int | None = None,
    limit: int | None = None,
    output_character_count: int | None = None,
    view: str | None = None,
    log_compaction: dict[str, Any] | None = None,
    _context: dict[str, Any] | None = None,
    **kwargs,
) -> dict[str, Any]:
    """Codex-compatible status reader -> UTCP command_status."""
    _ = kwargs
    context = _as_context(_context)

    effective_session_id = session_id
    if not isinstance(effective_session_id, str) or not effective_session_id.strip():
        effective_session_id = command_id

    if not isinstance(effective_session_id, str) or not effective_session_id.strip():
        return _build_error_result(
            code="MISSING_SESSION_ID",
            message="session_id is required",
            hint="Provide session_id from exec_command.",
        )

    effective_wait_ms = wait_ms
    if effective_wait_ms is None:
        effective_wait_ms = yield_time_ms
    parsed_wait_ms, validation_error = _optional_int_argument(
        effective_wait_ms,
        field="wait_ms",
        minimum=0,
        maximum=300000,
    )
    if validation_error is not None:
        return validation_error

    tool_args: dict[str, Any] = {
        "command_id": effective_session_id,
        "wait": bool(wait),
        "wait_ms": parsed_wait_ms if parsed_wait_ms is not None else 0,
    }

    for field, value, minimum, maximum in (
        ("cursor", cursor, 0, None),
        ("limit", limit, 1, 2000),
        ("output_character_count", output_character_count, 1, 200000),
    ):
        validation_error = _set_optional_int_argument(
            tool_args,
            field,
            value,
            minimum=minimum,
            maximum=maximum,
        )
        if validation_error is not None:
            return validation_error
    if isinstance(view, str) and view.strip():
        tool_args["view"] = view.strip().lower()
    if log_compaction is not None:
        tool_args["log_compaction"] = log_compaction

    result = await _execute_utcp_tool(tool_name="command_status", tool_args=tool_args, context=context)
    result.setdefault("session_id", effective_session_id)
    if "success" not in result:
        result["success"] = not _result_is_error(result)
    default_error_code = "INVALID_SESSION" if str(result.get("status") or "").strip().lower() == "not_found" else "COMMAND_STATUS_FAILED"
    return _project_codex_public_result(_attach_result_contract(
        result,
        default_error_code=default_error_code,
        hint="Use a valid session_id from exec_command or poll until completion.",
    ))


async def session_status(
    session_id: str | None = None,
    command_id: str | None = None,
    wait: bool = False,
    wait_ms: int | None = None,
    yield_time_ms: int | None = None,
    cursor: int | None = None,
    limit: int | None = None,
    output_character_count: int | None = None,
    view: str | None = None,
    log_compaction: dict[str, Any] | None = None,
    _context: dict[str, Any] | None = None,
    **kwargs,
) -> dict[str, Any]:
    """Canonical status API for codex_compat session lifecycle."""
    return await command_status(
        session_id=session_id,
        command_id=command_id,
        wait=wait,
        wait_ms=wait_ms,
        yield_time_ms=yield_time_ms,
        cursor=cursor,
        limit=limit,
        output_character_count=output_character_count,
        view=view,
        log_compaction=log_compaction,
        _context=_context,
        **kwargs,
    )


async def list(
    path: str = ".",
    recursive: bool = False,
    pattern: str | None = None,
    include_hidden: bool = False,
    limit: int | None = None,
    offset: int | None = None,
    options: dict[str, Any] | None = None,
    profile: str | None = None,
    view: str | None = None,
    include_normalized_size: bool | None = None,
    max_output_chars: int | None = None,
    _context: dict[str, Any] | None = None,
    **kwargs,
) -> dict[str, Any]:
    """Codex-style list wrapper -> UTCP list_directory."""
    _ = kwargs
    context = _as_context(_context)
    tool_args: dict[str, Any] = {
        "path": path,
        "recursive": bool(recursive),
        "include_hidden": bool(include_hidden),
    }
    if isinstance(pattern, str) and pattern:
        tool_args["pattern"] = pattern
    validation_error = _set_optional_int_argument(tool_args, "limit", limit, minimum=1)
    if validation_error is not None:
        return validation_error
    validation_error = _set_optional_int_argument(tool_args, "offset", offset, minimum=0)
    if validation_error is not None:
        return validation_error
    if options is not None and not isinstance(options, dict):
        return _build_error_result(
            code="CODEX_VALIDATION_FAILED",
            message="options must be an object when provided.",
        )
    guardrails = options.get("guardrails") if isinstance(options, dict) else None
    if guardrails is not None and not isinstance(guardrails, dict):
        return _build_error_result(
            code="CODEX_VALIDATION_FAILED",
            message="options.guardrails must be an object when provided.",
        )
    validation_error = _apply_filesystem_guardrail_options(
        tool_args,
        max_nodes=guardrails.get("max_nodes") if isinstance(guardrails, dict) else None,
        max_total_bytes=guardrails.get("max_total_bytes") if isinstance(guardrails, dict) else None,
        time_budget_ms=guardrails.get("time_budget_ms") if isinstance(guardrails, dict) else None,
        max_results=guardrails.get("max_results") if isinstance(guardrails, dict) else None,
    )
    if validation_error is not None:
        return validation_error
    validation_error = _apply_filesystem_runtime_options(
        tool_args,
        profile=profile,
        view=view,
        include_normalized_size=include_normalized_size,
        max_output_chars=max_output_chars,
    )
    if validation_error is not None:
        return validation_error
    result = await _execute_utcp_tool(tool_name="list_directory", tool_args=tool_args, context=context)
    return _project_codex_filesystem_result(_attach_result_contract(result, default_error_code="CODEX_LIST_FAILED"))


async def read(
    path: str | None = None,
    mode: str = "auto",
    offset: int | None = None,
    limit: int | None = None,
    max_lines: int | None = None,
    options: dict[str, Any] | None = None,
    profile: str | None = None,
    view: str | None = None,
    include_normalized_size: bool | None = None,
    max_output_chars: int | None = None,
    max_total_bytes: int | None = None,
    _context: dict[str, Any] | None = None,
    **kwargs,
) -> dict[str, Any]:
    """Codex-style read wrapper -> UTCP read_file."""
    _ = kwargs
    context = _as_context(_context)
    if not isinstance(path, str) or not path.strip():
        return _build_error_result(
            code="MISSING_PATH",
            message="path is required",
            hint="Provide a readable file path.",
        )

    tool_args: dict[str, Any] = {"path": path, "mode": mode}
    for field, value, minimum in (
        ("offset", offset, 0),
        ("limit", limit, 1),
        ("max_lines", max_lines, 1),
        ("max_total_bytes", max_total_bytes, 1),
    ):
        validation_error = _set_optional_int_argument(tool_args, field, value, minimum=minimum)
        if validation_error is not None:
            return validation_error
    if options is not None and not isinstance(options, dict):
        return _build_error_result(
            code="CODEX_VALIDATION_FAILED",
            message="options must be an object when provided.",
        )
    guardrails = options.get("guardrails") if isinstance(options, dict) else None
    if guardrails is not None and not isinstance(guardrails, dict):
        return _build_error_result(
            code="CODEX_VALIDATION_FAILED",
            message="options.guardrails must be an object when provided.",
        )
    validation_error = _apply_filesystem_guardrail_options(
        tool_args,
        max_nodes=guardrails.get("max_nodes") if isinstance(guardrails, dict) else None,
        time_budget_ms=guardrails.get("time_budget_ms") if isinstance(guardrails, dict) else None,
        max_results=guardrails.get("max_results") if isinstance(guardrails, dict) else None,
    )
    if validation_error is not None:
        return validation_error
    validation_error = _apply_filesystem_runtime_options(
        tool_args,
        profile=profile,
        view=view,
        include_normalized_size=include_normalized_size,
        max_output_chars=max_output_chars,
    )
    if validation_error is not None:
        return validation_error
    result = await _execute_utcp_tool(tool_name="read_file", tool_args=tool_args, context=context)
    return _project_codex_filesystem_result(_attach_result_contract(result, default_error_code="CODEX_READ_FAILED"))


async def search(
    path: str = ".",
    pattern: str | None = None,
    content_pattern: str | None = None,
    case_sensitive: bool = True,
    max_results: int | None = None,
    search_preset: str | None = None,
    search_mode: str | None = None,
    max_nodes: int | None = None,
    max_total_bytes: int | None = None,
    time_budget_ms: int | None = None,
    heartbeat_interval_ms: int | None = None,
    max_file_size_bytes: int | None = None,
    allow_root_search: bool | None = None,
    include_all: bool | None = None,
    exclude_patterns: list[str] | str | None = None,
    profile: str | None = None,
    view: str | None = None,
    include_normalized_size: bool | None = None,
    max_output_chars: int | None = None,
    _context: dict[str, Any] | None = None,
    **kwargs,
) -> dict[str, Any]:
    """Codex-style search wrapper -> UTCP search_files."""
    _ = kwargs
    context = _as_context(_context)
    tool_args: dict[str, Any] = {
        "path": path,
        "case_sensitive": bool(case_sensitive),
    }
    if isinstance(pattern, str) and pattern:
        tool_args["pattern"] = pattern
    if isinstance(content_pattern, str) and content_pattern:
        tool_args["content_pattern"] = content_pattern
    validation_error = _set_optional_int_argument(
        tool_args,
        "max_results",
        max_results,
        minimum=1,
        maximum=_CODEX_SEARCH_MAX_RESULTS,
    )
    if validation_error is not None:
        return validation_error
    normalized_preset = ""
    if isinstance(search_preset, str) and search_preset.strip():
        normalized_preset = search_preset.strip().lower()
    elif isinstance(search_mode, str) and search_mode.strip():
        normalized_preset = search_mode.strip().lower()
    if normalized_preset:
        tool_args["search_preset"] = normalized_preset

    for field, value, minimum, maximum in (
        ("max_nodes", max_nodes, 1, None),
        ("max_total_bytes", max_total_bytes, 1, None),
        ("time_budget_ms", time_budget_ms, 1, None),
        ("heartbeat_interval_ms", heartbeat_interval_ms, 2000, 3000),
        ("max_file_size_bytes", max_file_size_bytes, 1, None),
    ):
        validation_error = _set_optional_int_argument(
            tool_args,
            field,
            value,
            minimum=minimum,
            maximum=maximum,
        )
        if validation_error is not None:
            return validation_error
    if allow_root_search is not None:
        tool_args["allow_root_search"] = bool(allow_root_search)
    if include_all is not None:
        tool_args["include_all"] = bool(include_all)

    normalized_excludes = _coerce_str_list(exclude_patterns)
    if normalized_excludes:
        tool_args["exclude_patterns"] = normalized_excludes
    validation_error = _apply_filesystem_runtime_options(
        tool_args,
        profile=profile,
        view=view,
        include_normalized_size=include_normalized_size,
        max_output_chars=max_output_chars,
    )
    if validation_error is not None:
        return validation_error

    result = await _execute_utcp_tool(tool_name="search_files", tool_args=tool_args, context=context)
    if not isinstance(result, dict):
        return _build_error_result(
            code="CODEX_SEARCH_FAILED",
            message="search_files returned non-dict result",
        )

    if _result_is_truncated(result):
        _append_warning(
            result,
            "Search remains truncated. Narrow path first (list -> search -> read) for complete coverage.",
        )
    return _project_codex_filesystem_result(_normalize_search_result(result))


@dataclass(slots=True)
class _PatchOperation:
    op: str
    path: str
    lines: list[str]
    move_to: str | None = None
    end_of_file: bool = False


def _parse_patch_text(patch_text: str) -> list[_PatchOperation]:
    lines = patch_text.splitlines()
    if not lines or lines[0].strip() != "*** Begin Patch":
        raise ValueError("patch must start with '*** Begin Patch'")

    operations: list[_PatchOperation] = []
    i = 1
    while i < len(lines):
        line = lines[i]
        if line.strip() == "*** End Patch":
            return operations

        if line.startswith("*** Add File: "):
            path = line[len("*** Add File: ") :].strip()
            i += 1
            add_lines: list[str] = []
            while i < len(lines) and not lines[i].startswith("*** "):
                raw = lines[i]
                if not raw.startswith("+"):
                    raise ValueError(f"Add File accepts only '+' lines: {raw}")
                add_lines.append(raw[1:])
                i += 1
            operations.append(_PatchOperation(op="add", path=path, lines=add_lines))
            continue

        if line.startswith("*** Delete File: "):
            path = line[len("*** Delete File: ") :].strip()
            operations.append(_PatchOperation(op="delete", path=path, lines=[]))
            i += 1
            continue

        if line.startswith("*** Update File: "):
            path = line[len("*** Update File: ") :].strip()
            i += 1
            move_to: str | None = None
            if i < len(lines) and lines[i].startswith("*** Move to: "):
                move_to = lines[i][len("*** Move to: ") :].strip()
                i += 1

            change_lines: list[str] = []
            saw_end_of_file = False
            while i < len(lines) and not lines[i].startswith("*** "):
                raw = lines[i]
                if raw == "*** End of File":
                    saw_end_of_file = True
                else:
                    change_lines.append(raw)
                i += 1

            operations.append(
                _PatchOperation(
                    op="update",
                    path=path,
                    move_to=move_to,
                    lines=change_lines,
                    end_of_file=saw_end_of_file,
                )
            )
            continue

        if not line.strip():
            i += 1
            continue

        raise ValueError(f"Unsupported patch line: {line}")

    raise ValueError("patch must end with '*** End Patch'")


def _find_subsequence(source: list[str], target: list[str], start: int) -> int:
    if not target:
        return start
    upper = len(source) - len(target)
    for idx in range(max(0, start), upper + 1):
        if source[idx : idx + len(target)] == target:
            return idx
    return -1


def _apply_update_lines(original_text: str, op: _PatchOperation) -> str:
    original_lines = original_text.splitlines()
    had_trailing_newline = original_text.endswith("\n")

    hunks: list[list[tuple[str, str]]] = []
    current_hunk: list[tuple[str, str]] = []
    saw_marker = False

    for raw in op.lines:
        if raw.startswith("@@"):
            saw_marker = True
            if current_hunk:
                hunks.append(current_hunk)
                current_hunk = []
            continue
        if not raw:
            raise ValueError("update hunk line must start with ' ', '+', or '-'")
        prefix = raw[0]
        if prefix not in {" ", "+", "-"}:
            raise ValueError(f"invalid update hunk prefix: {prefix}")
        current_hunk.append((prefix, raw[1:]))

    if current_hunk:
        hunks.append(current_hunk)
    if not hunks and saw_marker:
        return original_text
    if not hunks and not saw_marker:
        raise ValueError("update file has no hunk body")

    cursor = 0
    lines = original_lines
    for hunk in hunks:
        old_seq = [text for prefix, text in hunk if prefix in {" ", "-"}]
        new_seq = [text for prefix, text in hunk if prefix in {" ", "+"}]
        idx = _find_subsequence(lines, old_seq, cursor)
        if idx < 0 and old_seq:
            idx = _find_subsequence(lines, old_seq, 0)
        if idx < 0:
            raise ValueError(f"failed to locate hunk context for '{op.path}'")
        lines = lines[:idx] + new_seq + lines[idx + len(old_seq) :]
        cursor = idx + len(new_seq)

    rebuilt = "\n".join(lines)
    if lines and had_trailing_newline and not op.end_of_file:
        rebuilt += "\n"
    return rebuilt


async def apply_patch(
    patch: str | None = None,
    dry_run: bool = False,
    _context: dict[str, Any] | None = None,
    **kwargs,
) -> dict[str, Any]:
    """Codex-like apply_patch for UTCP runtime."""
    _ = kwargs
    if not isinstance(patch, str) or not patch.strip():
        return _build_error_result(
            code="MISSING_PATCH",
            message="patch is required",
            hint="Provide a patch payload that starts with '*** Begin Patch'.",
        )

    try:
        operations = _parse_patch_text(patch)
    except ValueError as parse_error:
        return _build_error_result(
            code="INVALID_PATCH",
            message=str(parse_error),
            hint="Verify patch grammar: Begin Patch / End Patch and valid hunks.",
        )

    context = _as_context(_context)
    file_service = FileService.from_context(context)
    results: list[dict[str, Any]] = []

    planned_updates: list[tuple[_PatchOperation, Path, str]] = []
    planned_adds: list[tuple[_PatchOperation, Path, str]] = []
    planned_deletes: list[tuple[_PatchOperation, Path]] = []

    try:
        for op in operations:
            if op.op == "add":
                target = await file_service.resolve_path(op.path)
                if await file_service.exists(target):
                    raise ValueError(f"add target already exists: {op.path}")
                content = "\n".join(op.lines)
                if op.lines:
                    content += "\n"
                planned_adds.append((op, target, content))
                results.append({"op": "add", "path": str(target), "success": True})
                continue

            if op.op == "delete":
                target = await file_service.resolve_path(op.path)
                if not await file_service.exists(target):
                    raise FileNotFoundError(f"delete target not found: {op.path}")
                if await file_service.is_dir(target):
                    raise ValueError(f"delete directory is not supported by apply_patch: {op.path}")
                planned_deletes.append((op, target))
                results.append({"op": "delete", "path": str(target), "success": True})
                continue

            if op.op == "update":
                source = await file_service.resolve_path(op.path)
                if not await file_service.exists(source):
                    raise FileNotFoundError(f"update target not found: {op.path}")
                if not await file_service.is_file(source):
                    raise ValueError(f"update target is not a file: {op.path}")

                original = await file_service.read_text(source, encoding="utf-8", errors="replace")
                updated = _apply_update_lines(original, op)
                destination = source
                if op.move_to:
                    destination = await file_service.resolve_path(op.move_to)

                planned_updates.append((op, destination, updated))
                results.append(
                    {
                        "op": "update",
                        "path": str(source),
                        "move_to": str(destination) if op.move_to else None,
                        "success": True,
                    }
                )
                continue

            raise ValueError(f"unsupported patch operation: {op.op}")

        if not dry_run:
            for _, target, content in planned_adds:
                await file_service.mkdir(target.parent, parents=True, exist_ok=True)
                await file_service.write_text(target, content, encoding="utf-8")

            for op, destination, updated in planned_updates:
                await file_service.mkdir(destination.parent, parents=True, exist_ok=True)
                await file_service.write_text(destination, updated, encoding="utf-8")
                if op.move_to:
                    source = await file_service.resolve_path(op.path)
                    if source != destination and await file_service.exists(source):
                        await file_service.unlink(source)

            for _, target in planned_deletes:
                await file_service.unlink(target)

        return _attach_result_contract(
            {
                "success": True,
                "status": "ok",
                "dry_run": bool(dry_run),
                "operations": results,
                "operation_count": len(results),
            },
            default_error_code="APPLY_PATCH_FAILED",
        )
    except Exception as apply_error:
        return _build_error_result(
            code="APPLY_PATCH_FAILED",
            message=str(apply_error),
            operations=results,
        )


class _MCPResource(TypedDict):
    uri: str
    name: str
    description: str
    mimeType: str


def _project_mcp_resource_definition(
    *,
    server: str,
    name: str,
    description: str,
    uri: str,
    definition: dict[str, Any],
) -> _MCPResource:
    _ = server, definition

    return prune_null_values({
        "uri": uri,
        "name": name,
        "description": description,
        "mimeType": "application/json",
    })


async def _list_user_mcp_tools(context: dict[str, Any], server: str | None = None) -> tuple[list[_MCPResource], str | None]:
    db = context.get("db")
    user_id = _context_user_id(context)
    if db is None or user_id is None:
        return [], "db/user_id not available in current execution context"

    try:
        parsed_user_id = UUID(user_id)
    except ValueError:
        return [], "user_id must be a UUID to query mcp resources"

    from kait_os_main.crud.user import crud_user_tools

    rows = await crud_user_tools.get_user_tools(db=db, user_id=parsed_user_id, is_active=True)
    resources: list[_MCPResource] = []
    normalized_server = server.strip() if isinstance(server, str) and server.strip() else None

    for row in rows:
        raw_definition = row.definition
        definition: dict[str, Any] = raw_definition if isinstance(raw_definition, dict) else {}
        raw_provider = definition.get("tool_provider")
        if not isinstance(raw_provider, dict):
            continue
        provider: dict[str, Any] = raw_provider
        if str(provider.get("provider_type", "")).strip().lower() != "mcp":
            continue

        raw_metadata = definition.get("metadata")
        metadata: dict[str, Any] = raw_metadata if isinstance(raw_metadata, dict) else {}
        connector_id = metadata.get("connector_id")
        if not connector_id:
            raw_provider_config = provider.get("config")
            provider_config: dict[str, Any] = raw_provider_config if isinstance(raw_provider_config, dict) else {}
            mcp_servers = provider_config.get("mcpServers") or {}
            if isinstance(mcp_servers, dict) and mcp_servers:
                connector_id = next(iter(mcp_servers))
        if not connector_id:
            connector_id = "default"
        connector_id = str(connector_id).strip()
        if not connector_id:
            continue

        if normalized_server and connector_id != normalized_server:
            continue

        tool_name = str(row.name)
        resources.append(
            _project_mcp_resource_definition(
                server=connector_id,
                name=tool_name,
                description=row.description or "",
                uri=f"mcp://{connector_id}/{tool_name}",
                definition=definition,
            )
        )

    return resources, None


async def list_mcp_resources(
    server: str | None = None,
    _context: dict[str, Any] | None = None,
    **kwargs,
) -> dict[str, Any]:
    """List pseudo-resources derived from user's MCP tool inventory."""
    _ = kwargs
    resources, warning = await _list_user_mcp_tools(_as_context(_context), server=server)
    payload: dict[str, Any] = {"resources": resources}
    if warning:
        payload["warning"] = warning
    return payload


async def list_mcp_resource_templates(
    server: str | None = None,
    _context: dict[str, Any] | None = None,
    **kwargs,
) -> dict[str, Any]:
    """List pseudo resource templates from MCP connectors."""
    _ = kwargs
    resources, warning = await _list_user_mcp_tools(_as_context(_context), server=server)

    seen_servers: set[str] = set()
    templates: list[dict[str, str]] = []
    for item in resources:
        connector_id = urlparse(str(item.get("uri") or "")).netloc
        if connector_id in seen_servers:
            continue
        seen_servers.add(connector_id)
        templates.append(
            {
                "uriTemplate": f"mcp://{connector_id}" + "/{tool_name}",
                "name": f"{connector_id} MCP tools",
                "description": f"MCP tools exposed by connector '{connector_id}'",
                "mimeType": "application/json",
            }
        )

    payload: dict[str, Any] = {"resourceTemplates": templates}
    if warning:
        payload["warning"] = warning
    return payload


async def read_mcp_resource(
    server: str | None = None,
    uri: str | None = None,
    _context: dict[str, Any] | None = None,
    **kwargs,
) -> dict[str, Any]:
    """Read pseudo-resource payload from user MCP tool definitions."""
    _ = kwargs
    if not isinstance(uri, str) or not uri.strip():
        return {"success": False, "error": "uri is required"}

    parsed = urlparse(uri)
    if parsed.scheme != "mcp":
        return {"success": False, "error": "uri must use mcp:// scheme"}

    uri_server = parsed.netloc
    uri_tool = parsed.path.lstrip("/")
    if not uri_server or not uri_tool:
        return {"success": False, "error": "uri must be in form mcp://{server}/{tool_name}"}

    target_server = server.strip() if isinstance(server, str) and server.strip() else uri_server
    if target_server != uri_server:
        return {"success": False, "error": "server and uri server do not match"}

    resources, warning = await _list_user_mcp_tools(_as_context(_context), server=target_server)
    for item in resources:
        if item.get("name") != uri_tool:
            continue
        payload: dict[str, Any] = {
            "contents": [
                {
                    "uri": item["uri"],
                    "mimeType": "application/json",
                    "text": json.dumps(item, ensure_ascii=False, separators=(",", ":")),
                }
            ]
        }
        if warning:
            payload["warning"] = warning
        return payload

    payload = {"success": False, "error": f"resource not found: {uri}"}
    if warning:
        payload["warning"] = warning
    return payload


_PARALLEL_DISPATCH = {
    "exec_command": exec_command,
    "write_stdin": write_stdin,
    "session_status": session_status,
    "command_status": command_status,
    "apply_patch": apply_patch,
    "list": list,
    "read": read,
    "search": search,
    "list_mcp_resources": list_mcp_resources,
    "list_mcp_resource_templates": list_mcp_resource_templates,
    "read_mcp_resource": read_mcp_resource,
}


async def parallel(
    tool_uses: list[dict[str, Any]] | None = None,
    _context: dict[str, Any] | None = None,
    **kwargs,
) -> dict[str, Any]:
    """Run multiple codex_compat tools in parallel."""
    _ = kwargs
    if not isinstance(tool_uses, builtins.list) or not tool_uses:
        return {"success": False, "error": "tool_uses must be a non-empty list"}

    context = _as_context(_context)

    async def _run_single(item: dict[str, Any]) -> dict[str, Any]:
        recipient = str(item.get("recipient_name", "")).strip()
        tool_name = recipient.split(".")[-1] if recipient else ""
        fn = _PARALLEL_DISPATCH.get(tool_name)
        if fn is None:
            return {
                "success": False,
                "tool": tool_name or recipient,
                "error": f"unsupported tool in parallel call: {recipient}",
            }

        params = item.get("parameters")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            return {"success": False, "tool": tool_name, "error": "parameters must be an object"}

        try:
            call_context = dict(context)
            call_context["db"] = None
            result = await fn(_context=call_context, **params)
            if isinstance(result, dict):
                return {"tool": tool_name, **result}
            return {"tool": tool_name, "success": False, "error": "non-dict result"}
        except Exception as exc:  # pragma: no cover
            return {"tool": tool_name, "success": False, "error": str(exc)}

    results = await asyncio.gather(*[_run_single(item) for item in tool_uses])
    success = all(bool(item.get("success", False)) for item in results)
    return {"success": success, "results": results, "count": len(results)}


__all__ = [
    "exec_command",
    "write_stdin",
    "session_status",
    "apply_patch",
    "list",
    "read",
    "search",
    "parallel",
    "list_mcp_resources",
    "list_mcp_resource_templates",
    "read_mcp_resource",
]
