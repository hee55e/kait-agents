from __future__ import annotations

import asyncio
import time
from typing import Any
from uuid import uuid4

from kait_os_main.core.common.tool_result_normalizer import project_tool_result_public_payload
from kait_os_main.core.execution.tool_background_task_contract import (
    TOOL_BACKGROUND_TASK_CANONICAL_EVENT_TYPE,
    TOOL_BACKGROUND_TASK_CONTRACT_VERSION,
    TOOL_BACKGROUND_TASK_TERMINAL_DELIVERY,
    build_tool_background_task_ack,
)
from kait_os_main.services.execution.tool_background_task_continuation_scheduler import (
    emit_tool_background_task_terminal_notification,
)
from kait_os_main.core.common.tool_result_presentation import prune_null_values
from kait_os_main.services.assets import (
    AssetContractError,
    AssetsBackgroundOperationCapacityError,

    AssetsBackgroundOperationScope,
    get_assets_background_operation_registry,
    get_assets_service,
)


_ASSETS_TASK_WAKE_CONTEXT_KEYS = (
    "execution_id",
    "current_execution_id",
    "tool_call_id",
    "tool_name",
    "processor_id",
    "session_id",
    "ai_instance_id",
    "user_id",
)
_ASSETS_LONG_PERCEIVE_SOURCE_THRESHOLD = 10
_ASSETS_LONG_MATERIALIZE_ITEM_THRESHOLD = 10
_ASSETS_LONG_DOWNLOAD_TIMEOUT_SECONDS = 120.0
_ASSETS_LONG_TOTAL_BYTES = 30 * 1024 * 1024
_ASSETS_ASYNC_OPERATIONS = get_assets_background_operation_registry()
_ASSETS_TERMINAL_STATUSES = frozenset({"completed", "failed"})

_ASSETS_INTERNAL_TRANSPORT_FIELDS = frozenset({"trace_id"})

_ASSETS_STATUS_FIELDS = frozenset({"action", "asset_or_operation_id"})


def _copy_assets_task_wake_context_values(wake_context: dict[str, Any], source: dict[str, Any] | None) -> None:
    if not isinstance(source, dict):
        return
    for key in _ASSETS_TASK_WAKE_CONTEXT_KEYS:
        value = source.get(key)
        if value not in (None, ""):
            wake_context[key] = value


def _build_assets_task_wake_context(context: dict[str, Any] | None) -> dict[str, Any]:
    from kait_os_main.tools.tool_context import get_tool_execution_context

    wake_context: dict[str, Any] = {}
    _copy_assets_task_wake_context_values(wake_context, context)
    runtime_tool_context = get_tool_execution_context() or {}
    _copy_assets_task_wake_context_values(wake_context, runtime_tool_context)
    return wake_context



def _assets_background_operation_scope(context: dict[str, Any] | None) -> AssetsBackgroundOperationScope:
    wake_context = _build_assets_task_wake_context(context)
    return AssetsBackgroundOperationScope.build(
        user_id=wake_context.get("user_id"),
        session_id=wake_context.get("session_id"),
        ai_instance_id=wake_context.get("ai_instance_id"),
    )


def _float_or_zero(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _int_or_zero(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _assets_source_count(params: dict[str, Any]) -> int:
    sources = params.get("sources")
    if isinstance(sources, list) and sources:
        return len(sources)
    return 1 if params.get("source") not in (None, "") else 0


def _is_assets_long_operation_requested(*, action: str, params: dict[str, Any]) -> bool:
    if action == "materialize":
        items = params.get("items")
        return isinstance(items, list) and len(items) >= _ASSETS_LONG_MATERIALIZE_ITEM_THRESHOLD
    if action == "perceive":
        if _assets_source_count(params) >= _ASSETS_LONG_PERCEIVE_SOURCE_THRESHOLD:
            return True
        if _float_or_zero(params.get("download_timeout_seconds")) >= _ASSETS_LONG_DOWNLOAD_TIMEOUT_SECONDS:
            return True
        return _int_or_zero(params.get("max_total_bytes")) >= _ASSETS_LONG_TOTAL_BYTES
    return False


def _format_assets_success_payload(*, action: str, result: Any) -> dict[str, Any]:
    payload = result if isinstance(result, dict) else {"result": result}
    return prune_null_values(project_tool_result_public_payload({
        "success": True,
        "action": action,
        **payload,
    }))


def _format_assets_contract_error_payload(*, action: str | None, exc: AssetContractError) -> dict[str, Any]:
    return prune_null_values(project_tool_result_public_payload({
        "success": False,
        "action": action or None,
        "error": str(exc),
        "error_code": exc.error_code,
        "detail": dict(exc.detail or {}),
        "status_code": exc.status_code,
    }))


def _format_assets_permission_error_payload(*, action: str | None, exc: PermissionError) -> dict[str, Any]:
    return prune_null_values(project_tool_result_public_payload({
        "success": False,
        "action": action or None,
        "error": "Permission denied",
        "error_code": "permission_denied",
        "detail": {"exception_type": type(exc).__name__},
        "status_code": 403,
    }))


def _summarize_assets_result(result: dict[str, Any]) -> dict[str, Any]:
    summary: dict[str, Any] = {"available": True}
    if result.get("success") is False:
        error = result.get("error") if isinstance(result.get("error"), dict) else {}
        summary["error"] = {
            key: error.get(key)
            for key in ("code", "message", "details")
            if error.get(key) not in (None, "", {}, [])
        }
        return summary
    action = str(result.get("action") or "")
    summary["action"] = action
    if action == "perceive":
        summary.update({
            "segment_count": len(result.get("segments") or []),
            "asset_count": len(result.get("assets") or []),
            "failure_count": len(result.get("failures") or []),
            "partial_success": bool(result.get("partial_success")),
        })
    elif action == "materialize":
        batch = result.get("batch") if isinstance(result.get("batch"), dict) else None
        if batch:
            summary["batch"] = {key: batch.get(key) for key in ("kind", "count", "succeeded", "failed") if key in batch}
        materialized = result.get("materialized") if isinstance(result.get("materialized"), dict) else None
        if materialized:
            summary["materialized"] = {
                key: materialized.get(key)
                for key in ("workspace_path", "file_ops_path", "bytes_copied", "overwritten")
                if materialized.get(key) not in (None, "")
            }
        summary["materialized_item_count"] = len(result.get("materialized_items") or [])
        summary["failure_count"] = len(result.get("failures") or [])
    return summary


def _build_assets_terminal_snapshot(operation: dict[str, Any]) -> dict[str, Any]:
    operation_id = str(operation.get("operation_id") or "")
    result = operation.get("result") if isinstance(operation.get("result"), dict) else {}
    return {
        "asset_or_operation_id": operation_id,
        "tool_task_id": operation_id,
        "tool_name": "assets",
        "status": str(operation.get("status") or "unknown"),
        "action": operation.get("action"),
        "contract_version": TOOL_BACKGROUND_TASK_CONTRACT_VERSION,
        "terminal_journal_event": TOOL_BACKGROUND_TASK_CANONICAL_EVENT_TYPE,
        "terminal_result_delivery": TOOL_BACKGROUND_TASK_TERMINAL_DELIVERY,
        "result_summary": _summarize_assets_result(result),
    }


def _normalize_assets_operation_id(value: Any) -> str:
    return str(value or "").strip()


def _build_assets_operation_status_response(
    operation_id: Any,
    *,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    normalized_operation_id = _normalize_assets_operation_id(operation_id)
    if not normalized_operation_id:
        raise AssetContractError(
            "asset_or_operation_id is required for status",
            error_code="missing_operation_id",
            detail={"field": "asset_or_operation_id"},
            status_code=400,
        )

    operation_scope = _assets_background_operation_scope(context)
    lookup = _ASSETS_ASYNC_OPERATIONS.lookup(normalized_operation_id, scope=operation_scope)
    operation = lookup.operation
    if operation is None:
        return prune_null_values(project_tool_result_public_payload({
            "success": False,
            "action": "status",
            "asset_or_operation_id": normalized_operation_id,
            "operation_status": "not_found",
            "error_code": "assets_operation_not_found",
            "error": f"Assets background operation not found: {normalized_operation_id}",
            "hint": "Use the asset_or_operation_id returned by the assets background-start acknowledgement; terminal recovery detail is retained for a bounded TTL in the owning backend process.",
            "status_code": 404,
        }))

    status = str(operation.get("status") or "unknown")
    result = operation.get("result") if isinstance(operation.get("result"), dict) else None
    payload: dict[str, Any] = {
        "success": True,
        "action": "status",
        "asset_or_operation_id": normalized_operation_id,
        "operation_status": status,
        "source_action": operation.get("action"),
        "result_pending": status == "running",
        "terminal_result_available": isinstance(result, dict) and status in {"completed", "failed"},
        "result_summary": _summarize_assets_result(result) if isinstance(result, dict) else {"available": False},
    }
    if isinstance(result, dict):
        payload["terminal_result"] = project_tool_result_public_payload(result)
    if isinstance(result, dict) and status in _ASSETS_TERMINAL_STATUSES:
        _ASSETS_ASYNC_OPERATIONS.consume_terminal(normalized_operation_id, scope=operation_scope)
    return prune_null_values(project_tool_result_public_payload(payload))


async def _execute_assets_action(service: Any, *, action: str, params: dict[str, Any], context: dict[str, Any] | None) -> dict[str, Any]:
    try:
        if action == "materialize":
            result = await service.materialize(params, context=context)
        elif action == "perceive":
            result = await service.perceive(params, context=context)
        else:  # pragma: no cover - guarded by caller
            raise AssetContractError(f"Unsupported background action: {action}", error_code="invalid_action", detail={"action": action})
        return _format_assets_success_payload(action=action, result=result)
    except AssetContractError as exc:
        return _format_assets_contract_error_payload(action=action, exc=exc)
    except PermissionError as exc:
        return _format_assets_permission_error_payload(action=action, exc=exc)


def _build_assets_background_start_ack(*, action: str, operation_id: str) -> dict[str, Any]:
    ack = build_tool_background_task_ack(
        tool_task_id=operation_id,
        tool_name="assets",
        handle_field="asset_or_operation_id",
        handle_id=operation_id,
        message=(
            f"Assets {action} operation is running in background; terminal compact result will auto-wake when available."
        ),
    )
    ack["action"] = action
    ack["background_reason"] = "long_assets_operation_detached"
    ack["manual_inspection"] = {
        "action": "status",
        "asset_or_operation_id": operation_id,
        "role": "manual_inspection_recovery_detail",
    }
    return ack


def _start_assets_background_operation(*, service: Any, action: str, params: dict[str, Any], context: dict[str, Any] | None) -> dict[str, Any]:
    operation_id = f"assets_{uuid4().hex}"
    wake_context = _build_assets_task_wake_context(context)
    operation = {
        "operation_id": operation_id,
        "tool_task_id": operation_id,
        "tool_name": "assets",
        "contract_version": TOOL_BACKGROUND_TASK_CONTRACT_VERSION,
        "terminal_journal_event": TOOL_BACKGROUND_TASK_CANONICAL_EVENT_TYPE,
        "terminal_result_delivery": TOOL_BACKGROUND_TASK_TERMINAL_DELIVERY,
        "status": "running",
        "action": action,
        "created_at": time.time(),
        "context": wake_context,
    }
    try:
        operation = _ASSETS_ASYNC_OPERATIONS.register(
            operation,
            scope=_assets_background_operation_scope(context),
        )
    except AssetsBackgroundOperationCapacityError as exc:
        raise AssetContractError(
            str(exc),
            error_code="assets_background_capacity_reached",
            detail={"max_entries": _ASSETS_ASYNC_OPERATIONS.max_entries},
            status_code=429,
        ) from exc

    async def _runner() -> None:
        try:
            result = await _execute_assets_action(service, action=action, params=dict(params), context=context)
        except Exception as exc:  # pragma: no cover - defensive background boundary
            result = {
                "success": False,
                "action": action,
                "error": {
                    "code": "assets_background_operation_failed",
                    "message": str(exc) or exc.__class__.__name__,
                    "details": {"exception_type": exc.__class__.__name__},
                },
                "status_code": 500,
            }
        terminal_operation = _ASSETS_ASYNC_OPERATIONS.mark_terminal(
            operation_id,
            status="completed" if result.get("success") is True else "failed",
            result=result,
            completed_at=time.time(),
        )
        operation.update(terminal_operation)
        try:
            notification = await emit_tool_background_task_terminal_notification(
                task_snapshot=_build_assets_terminal_snapshot(terminal_operation),
                tool_context=wake_context,
            )
        except Exception as exc:  # pragma: no cover - terminal wake is best-effort at tool boundary
            operation["terminal_notification_error"] = {
                "message": str(exc) or exc.__class__.__name__,
                "type": exc.__class__.__name__,
            }
        else:
            operation["terminal_notification"] = notification

    task = asyncio.create_task(_runner())
    operation["task"] = task
    return operation


def _normalize_assets_params(params: dict[str, Any] | None) -> dict[str, Any]:
    normalized = dict(params or {})

    for field in _ASSETS_INTERNAL_TRANSPORT_FIELDS:
        normalized.pop(field, None)
    adaptive_kwargs = normalized.pop("_adaptive_kwargs", None)
    if isinstance(adaptive_kwargs, dict):
        for key, value in adaptive_kwargs.items():
            normalized.setdefault(str(key), value)

    request_payload = normalized.get("request")
    if "action" not in normalized and isinstance(request_payload, dict):
        sibling_payload = {key: value for key, value in normalized.items() if key != "request"}
        normalized = {**request_payload, **sibling_payload}

    action = str(normalized.get("action") or "").strip().lower()
    if action:
        normalized["action"] = action
    return normalized


async def assets(params: dict[str, Any], context: dict[str, Any] | None = None) -> dict[str, Any]:
    normalized_params = _normalize_assets_params(params)
    action = str(normalized_params.get("action") or "").strip().lower()

    try:
        if not action:
            raise AssetContractError("action is required", error_code="invalid_action")

        if action == "status":
            unexpected = sorted(key for key in normalized_params if key not in _ASSETS_STATUS_FIELDS)
            if unexpected:
                raise AssetContractError(
                    f"Unexpected arguments for action 'status': {unexpected}",
                    error_code="invalid_arguments",
                    detail={
                        "action": "status",
                        "unexpected_fields": unexpected,
                        "allowed_fields": sorted(_ASSETS_STATUS_FIELDS),
                    },
                )
            return _build_assets_operation_status_response(
                normalized_params.get("asset_or_operation_id"),
                context=context,
            )

        if action == "deliver_result":
            from kait_os_main.services.conversation.result_delivery import stage_local_result
            from kait_os_main.tools.tool_context import get_tool_execution_context

            staged = await stage_local_result(normalized_params, get_tool_execution_context() or {})
            return {"success": True, "action": action, **staged}

        service = get_assets_service()

        if action in {"materialize", "perceive"} and _is_assets_long_operation_requested(action=action, params=normalized_params):
            operation = _start_assets_background_operation(
                service=service,
                action=action,
                params=normalized_params,
                context=context,
            )
            return _build_assets_background_start_ack(
                action=action,
                operation_id=str(operation["operation_id"]),
            )

        if action == "ingest":
            result = await service.ingest(normalized_params, context=context)
        elif action == "analyze":
            result = await service.analyze(normalized_params, context=context)
        elif action == "provision":
            result = await service.provision(normalized_params, context=context)
        elif action == "materialize":
            result = await service.materialize(normalized_params, context=context)
        elif action == "perceive":
            result = await service.perceive(normalized_params, context=context)
        else:
            raise AssetContractError(
                f"Unsupported action: {action}",
                error_code="invalid_action",
                detail={"action": action},
            )

        return _format_assets_success_payload(action=action, result=result)
    except AssetContractError as exc:
        return _format_assets_contract_error_payload(action=action or None, exc=exc)
    except PermissionError as exc:
        return _format_assets_permission_error_payload(action=action or None, exc=exc)


__all__ = ["assets"]
