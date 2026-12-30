from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import socket
import time
from uuid import uuid4
from collections.abc import Mapping
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.execution.tool_background_task_contract import (
    TOOL_BACKGROUND_TASK_CANONICAL_EVENT_TYPE,
    TOOL_BACKGROUND_TASK_CONTRACT_VERSION,
    TOOL_BACKGROUND_TASK_TERMINAL_DELIVERY,
)
from kait_os_main.core.generate_direct.credential_requirements import (
    dependency_key_scope, isolate_dependency_env, load_encrypted_dependency_key,
)
from kait_os_main.core.generate_direct.gallery import persist_xbrush_gallery_outputs
from kait_os_main.core.generate_direct.materialize import (
    GenerateOutputMaterializeError,
    materialize_generate_output_payload,
)
from kait_os_main.core.generate_direct.output import has_generate_output, normalize_generate_output
from kait_os_main.core.generate_direct.registry import get_generate_registry
from kait_os_main.core.generate_direct.task_contracts import (
    GENERATE_TASK_TERMINAL_STATUSES,
    GenerateTaskStorageError,
    is_generate_task_terminal,
)
from kait_os_main.core.orchestration.dependencies import get_orchestration_dependencies
from kait_os_main.core.runtime.env_alias_context import normalize_env_key_alias_overrides
from kait_os_main.core.runtime.service_ports import (
    emit_tool_background_task_terminal_notification,
)
from kait_os_main.crud.user.crud_generate_tasks import (
    claim_due_generate_terminal_notifications,
    claim_generate_task_lease,
    claim_generate_terminal_notification,
    claim_stale_provider_waiting_tasks,
    mark_generate_terminal_notification_delivered,
    mark_generate_terminal_notification_failed,
    prepare_generate_terminal_notification,
    release_generate_task_lease,
    renew_generate_task_lease,
    settle_expired_generate_cancellations,
    update_generate_task_status,
)
from kait_os_main.db_models.database import AsyncSessionLocal
from kait_os_main.db_models.generate_task import GenerateTask
from kait_os_main.tools.tool_context import get_tool_execution_context, set_tool_execution_context
from kait_os_main.tools.tool_executor import ToolExecutorService
from kait_os_main.tools.tool_registry import get_utcp_manual

logger = logging.getLogger(__name__)

GENERATE_TASK_LEASE_TTL_SECONDS = 30 * 60
GENERATE_TASK_PROVIDER_WAITING_STALE_SECONDS = 2 * 60
GENERATE_TASK_PROVIDER_RECOVERY_LEASE_TTL_SECONDS = 60
GENERATE_TASK_PROVIDER_RECOVERY_LIMIT = 25
GENERATE_TASK_PROVIDER_RECOVERY_DEFER_SECONDS = 1.0
GENERATE_TASK_TERMINAL_NOTIFICATION_RETRY_BASE_SECONDS = 60
GENERATE_TASK_TERMINAL_NOTIFICATION_RETRY_MAX_SECONDS = 60 * 60
GENERATE_TASK_TERMINAL_NOTIFICATION_CLAIM_TTL_SECONDS = 5 * 60
GENERATE_TASK_TERMINAL_NOTIFICATION_MAX_ATTEMPTS = 8
GENERATE_TASK_TERMINAL_NOTIFICATION_RECOVERY_LIMIT = 25


async def _schedule_provider_resume(task_id: str, *, defer_by_seconds: float) -> bool:
    """Best-effort re-enqueue that never converts a durable provider wait into failure."""

    try:
        from kait_os_main.core.generate_direct.task_backend import enqueue_generate_task

        await enqueue_generate_task(task_id, defer_by_seconds=defer_by_seconds)
    except Exception:
        logger.exception("[GenerateTaskRunner] Could not schedule provider resume for %s", task_id)
        return False
    return True



_PROVIDER_TERMINAL_SUCCESS_STATUSES = {"succeeded", "success", "completed", "done"}
_PROVIDER_TERMINAL_FAILURE_STATUSES = {"failed", "error", "expired", "cancelled", "canceled"}
_PROVIDER_TRANSIENT_ERROR_CODES = {
    "provider_temporarily_unavailable",
    "provider_timeout",
    "provider_get_timeout",
    "provider_connection_error",
    "provider_rate_limited",
    "rate_limited",
    "timeout",
    "temporarily_unavailable",
}


def _provider_get_failure_retryable(result: Any) -> bool:
    if not isinstance(result, Mapping):
        return True
    explicit = result.get("retryable")
    if isinstance(explicit, bool):
        return explicit
    status_code = result.get("status_code") or result.get("http_status")
    try:
        if int(status_code) in {408, 425, 429, 500, 502, 503, 504}:
            return True
    except (TypeError, ValueError):
        pass
    error_code = str(result.get("error_code") or "").strip().lower()
    return error_code in _PROVIDER_TRANSIENT_ERROR_CODES


def _generate_primary_output_url(primary_output: Any) -> str | None:
    if not isinstance(primary_output, dict):
        return None
    for key in ("image_url", "video_url", "audio_url", "url", "file_url", "canonical_url"):
        value = primary_output.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _has_generate_primary_output_url(primary_output: Any) -> bool:
    return _generate_primary_output_url(primary_output) is not None


def _runtime_attachments_from_sources(sources: Any) -> list[dict[str, Any]]:
    attachments: list[dict[str, Any]] = []
    if not isinstance(sources, list | tuple):
        return attachments
    for index, source in enumerate(sources):
        if not isinstance(source, dict):
            continue
        value = str(source.get("value") or source.get("url") or "").strip()
        if not value:
            continue
        target_type = str(source.get("target_type") or "auto").strip().lower()
        if target_type not in {"image", "video", "audio"}:
            continue
        mime = {"image": "image/png", "video": "video/mp4", "audio": "audio/mpeg"}.get(
            target_type,
            "application/octet-stream",
        )
        attachments.append(
            {
                "filename": f"generate-source-{index}.{target_type}",
                "url": value,
                "mime": mime,
                "mime_type": mime,
            }
        )
    return attachments


def _env_alias_overrides(record: GenerateTask) -> dict[str, str]:
    binding_snapshot = record.binding_snapshot if isinstance(record.binding_snapshot, Mapping) else {}
    route_snapshot = record.route_snapshot if isinstance(record.route_snapshot, Mapping) else {}
    request_payload = record.request_payload if isinstance(record.request_payload, Mapping) else {}
    for candidate in (
        route_snapshot.get("env_key_alias_overrides"),
        request_payload.get("env_key_alias_overrides"),
        binding_snapshot.get("env_key_alias_overrides"),
    ):
        normalized = normalize_env_key_alias_overrides(candidate)
        if normalized:
            return normalized
    engine_refs = binding_snapshot.get("engine_env_key_refs")
    if isinstance(engine_refs, Mapping):
        return normalize_env_key_alias_overrides(engine_refs.get(str(record.selected_engine_id or "")))
    return {}


def _task_context(record: GenerateTask, db: AsyncSession | None) -> dict[str, Any]:
    context = {
        "db": db,
        "user_id": record.user_id,
        "session_id": record.session_id,
        "ai_instance_id": record.ai_instance_id,
        "execution_id": record.execution_id,
        "generate_task_id": record.task_id,
    }
    env_alias_overrides = _env_alias_overrides(record)
    if env_alias_overrides:
        context["_env_key_alias_overrides"] = dict(env_alias_overrides)
        context["env_key_alias_overrides"] = dict(env_alias_overrides)
    return context


async def _prime_task_user_env_cache(
    executor: ToolExecutorService,
    *,
    db: AsyncSession,
    execution_context: dict[str, Any],
) -> None:
    """Resolve durable user credentials before provider execution releases DB ownership.

    GenerateTask dependencies intentionally execute with ``db=None`` so remote waits
    never retain a database checkout. Load encrypted user env through the fresh task
    session first, then preserve it in the task-scoped tool-context cache.
    """

    loader = getattr(executor, "_load_user_env_variables", None)
    if not callable(loader):
        return
    # A task may inherit an ambient context or a prior user's preflight cache.
    # Load under this record's owner only, then restore the caller even on error.
    previous = get_tool_execution_context()
    set_tool_execution_context(execution_context)
    try:
        user_env = await loader(None, db_override=db)
        execution_context["_private_env_keys"] = tuple(get_tool_execution_context().get("_private_env_keys") or ())
        execution_context["_user_env_cache"] = dict(user_env or {})
        execution_context["_user_env_cache_loaded"] = True
    finally:
        set_tool_execution_context(previous)


def _task_tool_context(
    record: GenerateTask,
    db: AsyncSession | None,
    *,
    attachments: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    context = _task_context(record, db)
    if attachments:
        context["attachments"] = attachments
    return context


def _mapped_args(record: GenerateTask) -> dict[str, Any]:
    if isinstance(record.mapped_args_snapshot, dict) and record.mapped_args_snapshot:
        return dict(record.mapped_args_snapshot)
    request_payload = record.request_payload if isinstance(record.request_payload, dict) else {}
    prompt = str(request_payload.get("prompt") or "").strip()
    fallback: dict[str, Any] = {"prompt": prompt}
    options = request_payload.get("options")
    if isinstance(options, dict):
        fallback["options"] = dict(options)
    return fallback


def _selected_engine_payload(record: GenerateTask) -> dict[str, Any] | None:
    if not record.selected_engine_id:
        return None
    return {"engine_id": record.selected_engine_id}


def _mapping_or_none(value: Any) -> dict[str, Any] | None:
    if isinstance(value, Mapping):
        return dict(value)
    return None


def _extract_exception_payload(exc: Exception) -> dict[str, Any] | None:
    for attr in ("payload", "result", "response", "data"):
        payload = _mapping_or_none(getattr(exc, attr, None))
        if payload:
            return payload
    context = _mapping_or_none(getattr(exc, "context", None))
    if context:
        for key in ("result", "payload", "response", "data"):
            payload = _mapping_or_none(context.get(key))
            if payload:
                return payload
    args = getattr(exc, "args", ())
    for arg in args:
        payload = _mapping_or_none(arg)
        if payload:
            return payload
    return None


def _extract_tool_result_error(payload: dict[str, Any]) -> dict[str, Any] | None:
    if not payload:
        return None
    nested_error = payload.get("error")
    if isinstance(nested_error, Mapping):
        code = str(nested_error.get("code") or payload.get("error_code") or "tool_execution_failed")
        message = str(nested_error.get("message") or payload.get("error") or payload.get("message") or "Tool execution failed")
        details = nested_error.get("details") or nested_error.get("detail") or payload.get("detail") or {}
    else:
        code = str(payload.get("error_code") or payload.get("code") or "tool_execution_failed")
        message = str(payload.get("error") or payload.get("message") or "Tool execution failed")
        details = payload.get("detail") or payload.get("details") or {}
    if not isinstance(details, Mapping):
        details = {"raw_details": details}
    status_code = payload.get("status_code") or payload.get("status")
    if status_code not in (None, ""):
        details = dict(details)
        details.setdefault("status_code", status_code)
    action = payload.get("action")
    if action not in (None, ""):
        details = dict(details)
        details.setdefault("action", action)
    return {"code": code, "message": message, "detail": dict(details)}


def _exception_error_info(exc: Exception) -> dict[str, Any]:
    if isinstance(exc, GenerateOutputMaterializeError):
        detail = dict(exc.detail)
        detail.setdefault("error_type", type(exc).__name__)
        return {
            "code": str(exc.code or "output_materialize_failed"),
            "message": str(exc),
            "detail": detail,
        }
    payload = _extract_exception_payload(exc)
    if payload:
        extracted = _extract_tool_result_error(payload)
        if extracted:
            extracted.setdefault("detail", {})["error_type"] = type(exc).__name__
            return extracted
    return {
        "code": "generate_task_runner_failed",
        "message": str(exc),
        "detail": {"error_type": type(exc).__name__},
    }


def _resolved_route_payload(record: GenerateTask, route: Any) -> dict[str, Any]:
    payload = {
        "route_id": record.route_id or getattr(route, "route_id", None),
        "target_type": record.target_type or getattr(route, "target_type", None),
        "target_ref": record.target_ref or getattr(route, "target_ref", None),
    }
    return {key: value for key, value in payload.items() if value not in (None, "")}


async def _load_task(db: AsyncSession, task_id: str) -> GenerateTask | None:
    result = await db.execute(
        select(GenerateTask).where(GenerateTask.task_id == task_id).execution_options(populate_existing=True)
    )
    return result.scalar_one_or_none()


async def _detach_task_and_release_read_transaction(
    db: AsyncSession,
    record: GenerateTask | None,
) -> GenerateTask | None:
    """Keep loaded scalar state while returning the pool checkout before remote waits."""
    if record is not None:
        db.expunge(record)
    await db.rollback()
    return record


async def _finalize_cancel_requested(
    db: AsyncSession,
    *,
    task_id: str,
    lease_owner: str,
) -> GenerateTask | None:
    current = await _load_task(db, task_id)
    if current is None or current.status != "cancel_requested":
        return None
    cancelled = await update_generate_task_status(
        db,
        task_id=task_id,
        expected_statuses={"cancel_requested"},
        status="cancelled",
    )
    await release_generate_task_lease(db, task_id=task_id, lease_owner=lease_owner)
    if cancelled is not None and not _is_provider_task_resumable(cancelled):
        await _record_handoff_cancellation(db, cancelled)
    await db.commit()
    return cancelled


def _compact_generate_result_summary(record: GenerateTask) -> dict[str, Any]:
    if isinstance(record.result_payload, dict):
        primary_output = record.result_payload.get("primary_output")
        summary: dict[str, Any] = {"available": True}
        if isinstance(primary_output, dict):
            summary["primary_output"] = {
                key: primary_output.get(key)
                for key in ("modality", "image_url", "video_url", "audio_url", "url", "file_url", "canonical_url", "asset_id")
                if primary_output.get(key) not in (None, "")
            }
        if record.result_payload.get("outputs_truncated") is True:
            summary["outputs_truncated"] = True
            for count_key in ("output_count", "total_output_count", "provider_output_count"):
                count = record.result_payload.get(count_key)
                if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
                    summary[count_key] = count
            provider_receipt = record.result_payload.get("provider_receipt")
            if isinstance(provider_receipt, dict):
                summary["provider_receipt"] = dict(provider_receipt)
            if isinstance(record.result_digest, dict):
                summary["result_digest"] = dict(record.result_digest)
        return summary
    if isinstance(record.error_info, dict):
        return {"available": True, "error": dict(record.error_info)}
    return {"available": False}


def _build_generate_result_digest(*, status: str, result_payload: Any) -> dict[str, Any]:
    payload = result_payload if isinstance(result_payload, dict) else {}
    primary_output = payload.get("primary_output")
    digest: dict[str, Any] = {
        "schema": "generate_result_digest.v1",
        "available": bool(payload),
        "status": str(status or "").strip() or "completed",
        "warning_count": len(payload.get("warnings")) if isinstance(payload.get("warnings"), list) else 0,
        "recovery": {"action": "get_task", "view": "full"},
    }
    if isinstance(primary_output, dict):
        public_primary_output = {
            key: primary_output.get(key)
            for key in ("modality", "image_url", "video_url", "audio_url", "url", "file_url", "canonical_url", "asset_id")
            if primary_output.get(key) not in (None, "")
        }
        if public_primary_output:
            digest["primary_output"] = public_primary_output
    if payload.get("outputs_truncated") is True:
        digest["outputs_truncated"] = True
        for count_key in ("output_count", "total_output_count", "provider_output_count"):
            count = payload.get(count_key)
            if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
                digest[count_key] = count
        provider_receipt = payload.get("provider_receipt")
        if isinstance(provider_receipt, dict):
            digest["provider_receipt"] = dict(provider_receipt)
    return digest


def _generate_terminal_tool_context(record: GenerateTask) -> dict[str, Any]:
    context: dict[str, Any] = {}
    if record.execution_id not in (None, ""):
        context["execution_id"] = str(record.execution_id)
    if record.ai_instance_id not in (None, ""):
        context["ai_instance_id"] = str(record.ai_instance_id)
    if record.session_id not in (None, ""):
        context["session_id"] = str(record.session_id)
    if record.user_id not in (None, ""):
        context["user_id"] = str(record.user_id)
    # This private route snapshot is written from the server's original tool
    # scope at admission. Legacy tasks have no recoverable call/processor;
    # never guess from AI identity, request options, or this worker's context.
    route_snapshot = getattr(record, "route_snapshot", None)
    route_snapshot = route_snapshot if isinstance(route_snapshot, dict) else {}
    origin = route_snapshot.get("origin_tool_context")
    if isinstance(origin, dict):
        for key in ("processor_id", "tool_call_id"):
            value = origin.get(key)
            if isinstance(value, str) and value.strip():
                context[key] = value.strip()
    return context


def _generate_terminal_snapshot(record: GenerateTask) -> dict[str, Any]:
    return {
        "task_id": str(record.task_id),
        "tool_task_id": str(record.task_id),
        "tool_name": "generate",
        "status": str(record.status),
        "action": "run",
        "contract_version": TOOL_BACKGROUND_TASK_CONTRACT_VERSION,
        "terminal_journal_event": TOOL_BACKGROUND_TASK_CANONICAL_EVENT_TYPE,
        "terminal_result_delivery": TOOL_BACKGROUND_TASK_TERMINAL_DELIVERY,
        "result_summary": _compact_generate_result_summary(record),
    }


async def _record_handoff_cancellation(db: AsyncSession, record: GenerateTask) -> bool:
    """Keep a replaced parent's cancellation out of older notification workers' due sets."""
    if record.execution_id is None or record.terminal_notification_state != "pending":
        return False
    notification = await emit_tool_background_task_terminal_notification(
        task_snapshot=_generate_terminal_snapshot(record),
        tool_context=_generate_terminal_tool_context(record),
        receipt_db=db,
    )
    if notification.get("reason") == "ordinary_notification_required":
        return False
    if notification.get("reason") != "cancelled_after_parent_handoff":
        raise RuntimeError(f"Could not classify cancellation receipt: {notification.get('reason')}")
    # The status write already owns the row. Claim and acknowledge in the same
    # transaction as the receipt: even a crash cannot expose a pending wake.
    token = f"generate-receipt:{uuid4()}"
    claimed = await claim_generate_terminal_notification(
        db, task_id=record.task_id, claim_token=token,
        claim_ttl_seconds=GENERATE_TASK_TERMINAL_NOTIFICATION_CLAIM_TTL_SECONDS,
        max_attempts=GENERATE_TASK_TERMINAL_NOTIFICATION_MAX_ATTEMPTS,
    )
    if claimed is None or not await mark_generate_terminal_notification_delivered(
        db, task_id=record.task_id, claim_token=token,
    ):
        raise RuntimeError("Cancellation receipt lost its delivery claim")
    return True


def _terminal_notification_retry_seconds(attempts: int) -> int:
    exponent = max(0, int(attempts or 1) - 1)
    return min(
        GENERATE_TASK_TERMINAL_NOTIFICATION_RETRY_MAX_SECONDS,
        GENERATE_TASK_TERMINAL_NOTIFICATION_RETRY_BASE_SECONDS * (2**exponent),
    )


async def _deliver_claimed_generate_terminal_notification(
    db: AsyncSession,
    *,
    record: GenerateTask,
) -> tuple[str, dict[str, Any] | None, str | None]:
    claim_token = str(record.terminal_notification_claim_token or "").strip()
    if not claim_token:
        return "skipped", None, "terminal notification claim token is missing"
    try:
        notification = await emit_tool_background_task_terminal_notification(
            task_snapshot=_generate_terminal_snapshot(record),
            tool_context=_generate_terminal_tool_context(record),
        )
    except Exception as exc:
        error = str(exc) or exc.__class__.__name__
        state = await mark_generate_terminal_notification_failed(
            db,
            task_id=record.task_id,
            claim_token=claim_token,
            error=error,
            retry_after_seconds=_terminal_notification_retry_seconds(record.terminal_notification_attempts),
            max_attempts=GENERATE_TASK_TERMINAL_NOTIFICATION_MAX_ATTEMPTS,
        )
        await db.commit()
        return str(state or "skipped"), None, error
    delivered = await mark_generate_terminal_notification_delivered(
        db,
        task_id=record.task_id,
        claim_token=claim_token,
    )
    await db.commit()
    return ("delivered" if delivered else "skipped"), notification, None


async def _attempt_generate_terminal_notification(
    db: AsyncSession,
    *,
    task_id: str,
) -> tuple[str, dict[str, Any] | None, str | None]:
    prepared = await prepare_generate_terminal_notification(db, task_id=task_id)
    await db.commit()
    if prepared is None or not is_generate_task_terminal(prepared.status):
        return "not_required", None, None
    if prepared.execution_id in (None, ""):
        return "not_required", None, None
    if prepared.terminal_notification_state == "delivered":
        return "delivered", None, None
    if prepared.terminal_notification_state == "exhausted":
        return "exhausted", None, prepared.terminal_notification_last_error
    claim_token = f"generate-terminal:{socket.gethostname()}:{uuid4()}"
    claimed = await claim_generate_terminal_notification(
        db,
        task_id=task_id,
        claim_token=claim_token,
        claim_ttl_seconds=GENERATE_TASK_TERMINAL_NOTIFICATION_CLAIM_TTL_SECONDS,
        max_attempts=GENERATE_TASK_TERMINAL_NOTIFICATION_MAX_ATTEMPTS,
    )
    await db.commit()
    if claimed is None:
        return "pending", None, None
    return await _deliver_claimed_generate_terminal_notification(db, record=claimed)


async def _set_failed(db: AsyncSession, *, task_id: str, code: str, message: str, detail: dict[str, Any] | None = None) -> GenerateTask | None:
    try:
        return await update_generate_task_status(
            db,
            task_id=task_id,
            status="failed",
            patch={"error_info": {"code": code, "message": message, "detail": detail or {}}},
        )
    except GenerateTaskStorageError:
        logger.exception("[GenerateTaskRunner] Failed to store task failure for %s", task_id)
        raise



def _task_runtime_metadata(record: GenerateTask) -> dict[str, Any]:
    route_snapshot = record.route_snapshot if isinstance(record.route_snapshot, dict) else {}
    task_runtime = route_snapshot.get("task_runtime")
    return dict(task_runtime) if isinstance(task_runtime, dict) else {}


def _is_provider_task_resumable(record: GenerateTask) -> bool:
    runtime = _task_runtime_metadata(record)
    return str(runtime.get("durability") or "").strip().lower() == "provider_task_resumable"


def _provider_task_id(provider_task: Any) -> str | None:
    if not isinstance(provider_task, dict):
        return None
    for key in ("provider_task_id", "task_id", "id"):
        value = provider_task.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _provider_result_data(result: Any) -> dict[str, Any]:
    if not isinstance(result, dict):
        return {}
    data = result.get("data")
    return dict(data) if isinstance(data, dict) else {}


def _provider_status(data: dict[str, Any]) -> str | None:
    status = data.get("status") or data.get("task_status") or data.get("state")
    if isinstance(status, str) and status.strip():
        return status.strip().lower()
    return None


def _manual_runtime_options(record: GenerateTask) -> dict[str, Any]:
    request_payload = record.request_payload if isinstance(record.request_payload, dict) else {}
    request_options = request_payload.get("options")
    runtime = request_options.get("runtime") if isinstance(request_options, dict) else None
    return dict(runtime) if isinstance(runtime, dict) else {}


def _mapped_runtime_value(record: GenerateTask, key: str) -> Any:
    mapped = record.mapped_args_snapshot if isinstance(record.mapped_args_snapshot, dict) else {}
    if key in mapped:
        return mapped.get(key)
    options = mapped.get("options")
    if isinstance(options, dict) and key in options:
        return options.get(key)
    runtime = _manual_runtime_options(record)
    return runtime.get(key)


def _number_option(record: GenerateTask, key: str, *, default: float, minimum: float, maximum: float) -> float:
    value = _mapped_runtime_value(record, key)
    if value in (None, ""):
        return default
    if isinstance(value, bool):
        return default
    try:
        normalized = float(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, normalized))


def _task_argument_adapter(record: GenerateTask) -> str:
    runtime = _task_runtime_metadata(record)
    return str(runtime.get("argument_adapter") or "byteplus_modelark").strip().lower()


def _task_cancellation_policy(record: GenerateTask) -> str:
    runtime = _task_runtime_metadata(record)
    return str(runtime.get("cancellation_policy") or "remote").strip().lower()


def _bounded_provider_idempotency_key(record: GenerateTask) -> str:
    return f"generate-{record.task_id}-{uuid4().hex}"[:128]


def _provider_create_args(
    record: GenerateTask,
    *,
    provider_task: dict[str, Any] | None = None,
) -> dict[str, Any]:
    adapter = _task_argument_adapter(record)
    mapped = _mapped_args(record)
    if adapter == "xbrush":
        raw_options = dict(mapped.get("options") or {}) if isinstance(mapped.get("options"), dict) else {}
        provider_params = mapped.get("provider_params")
        if not isinstance(provider_params, dict):
            provider_params = raw_options.pop("provider_params", None)
        args: dict[str, Any] = {}
        model = mapped.get("model") or raw_options.pop("model", None)
        if model not in (None, ""):
            args["model"] = model
        args["provider_params"] = dict(provider_params) if isinstance(provider_params, dict) else {}
        runtime_options: dict[str, Any] = {}
        for key in ("catalog_ttl_seconds", "max_transport_attempts", "request_timeout_seconds"):
            value = mapped.get(key)
            if value in (None, ""):
                value = raw_options.get(key)
            if value not in (None, ""):
                runtime_options[key] = value
        if runtime_options:
            args["options"] = runtime_options
        idempotency_key = str((provider_task or {}).get("idempotency_key") or "").strip()
        if idempotency_key:
            args["idempotency_key"] = idempotency_key
        return args

    root_fields = {"prompt", "first_frame_image_url", "image_url", "content", "options"}
    excluded = {"task_id", "id", "poll_interval_seconds", "max_wait_seconds", "runtime"}
    args: dict[str, Any] = {}
    options = dict(mapped.get("options") or {}) if isinstance(mapped.get("options"), dict) else {}
    for key, value in mapped.items():
        if value in (None, ""):
            continue
        if key in root_fields and key != "options":
            args[key] = value
        elif key not in excluded:
            options.setdefault(key, value)
    if options:
        args["options"] = options
    return args


def _provider_submit_fingerprint(record: GenerateTask) -> str:
    """Fingerprint the cost-bearing provider create contract, excluding its idempotency key."""

    payload = {
        "provider": str(_task_runtime_metadata(record).get("provider") or "").strip().lower(),
        "route_id": str(record.route_id or ""),
        "create_dependency_manual_name": str(
            _task_runtime_metadata(record).get("create_dependency_manual_name") or ""
        ).strip(),
        "args": _provider_create_args(record, provider_task={}),
    }
    encoded = json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return f"sha256:{hashlib.sha256(encoded).hexdigest()}"


def _provider_create_failure_info(record: GenerateTask, result: Any) -> dict[str, Any]:
    payload = result if isinstance(result, dict) else {}
    error = _extract_tool_result_error(payload) or {
        "code": "provider_create_failed",
        "message": "provider create failed",
        "detail": {},
    }
    detail = dict(error.get("detail") or {})
    code = str(error.get("code") or "provider_create_failed")
    provider_code = str(detail.get("provider_code") or code).strip().upper()
    ambiguous = (
        _task_argument_adapter(record) == "xbrush"
        and provider_code == "TRANSPORT_ERROR"
        and detail.get("retryable") is True
    )
    detail.update(
        {
            "route_id": record.route_id,
            "create_dependency_manual_name": str(
                _task_runtime_metadata(record).get("create_dependency_manual_name") or ""
            ).strip(),
            "provider_submit_ambiguous": ambiguous,
            "provider_idempotency_reusable": ambiguous,
        }
    )
    return {"code": code, "message": str(error.get("message") or "provider create failed"), "detail": detail}


def _provider_get_args(record: GenerateTask, *, provider_task_id: str) -> dict[str, Any]:
    adapter = _task_argument_adapter(record)
    mapped = _mapped_args(record)
    if adapter == "xbrush":
        options: dict[str, Any] = {}
        for key in ("request_timeout_seconds",):
            value = mapped.get(key)
            if value not in (None, ""):
                options[key] = value
        mapped_options = mapped.get("options")
        if isinstance(mapped_options, dict):
            for key in ("request_timeout_seconds",):
                value = mapped_options.get(key)
                if value not in (None, ""):
                    options.setdefault(key, value)
        args: dict[str, Any] = {"request_id": provider_task_id}
        if options:
            args["options"] = options
        return args

    options: dict[str, Any] = {}
    for key in ("base_url", "request_timeout_seconds", "model"):
        value = mapped.get(key)
        if value not in (None, ""):
            options[key] = value
    mapped_options = mapped.get("options")
    if isinstance(mapped_options, dict):
        for key in ("base_url", "request_timeout_seconds", "model"):
            value = mapped_options.get(key)
            if value not in (None, ""):
                options.setdefault(key, value)
    args = {"task_id": provider_task_id}
    if options:
        args["options"] = options
    return args


def _provider_cancel_args(record: GenerateTask, *, provider_task_id: str) -> dict[str, Any]:
    mapped = _mapped_args(record)
    options: dict[str, Any] = {}
    for key in ("base_url", "request_timeout_seconds"):
        value = mapped.get(key)
        if value not in (None, ""):
            options[key] = value
    mapped_options = mapped.get("options")
    if isinstance(mapped_options, dict):
        for key in ("base_url", "request_timeout_seconds"):
            value = mapped_options.get(key)
            if value not in (None, ""):
                options.setdefault(key, value)
    args: dict[str, Any] = {"task_id": provider_task_id}
    if options:
        args["options"] = options
    return args


def _safe_provider_receipt(data: Any, *, provider_task_id: str | None = None) -> dict[str, Any] | None:
    if not isinstance(data, Mapping):
        return None
    receipt: dict[str, Any] = {}
    request_id = provider_task_id or data.get("request_id") or data.get("requestId") or data.get("task_id") or data.get("id")
    if request_id not in (None, ""):
        receipt["request_id"] = str(request_id)
    status = _provider_status(dict(data))
    if status:
        receipt["status"] = status
    point_charged = data.get("point_charged", data.get("pointCharged"))
    if isinstance(point_charged, int | float) and not isinstance(point_charged, bool):
        receipt["point_charged"] = point_charged
    error = data.get("provider_error") or data.get("error")
    if isinstance(error, Mapping):
        safe_error = {
            key: error.get(key)
            for key in ("code", "message")
            if isinstance(error.get(key), str) and error.get(key).strip()
        }
        if safe_error:
            receipt["provider_error"] = safe_error
            if status == "completed":
                receipt["partial_success"] = True
                receipt["warning_count"] = 1
    return receipt or None


def _safe_provider_outputs(data: Any, *, maximum: int = 100) -> list[dict[str, Any]]:
    if not isinstance(data, Mapping) or not isinstance(data.get("outputs"), list):
        return []
    safe_outputs: list[dict[str, Any]] = []
    fields = ("id", "url", "folderId", "mimeType", "modality")
    for raw in data.get("outputs", [])[:maximum]:
        if not isinstance(raw, Mapping):
            continue
        output = {
            key: raw.get(key)
            for key in fields
            if key in raw and (raw.get(key) is None or isinstance(raw.get(key), str | int | float | bool))
        }
        if output:
            safe_outputs.append(output)
    return safe_outputs


async def _finalize_provider_cancel_requested(
    db: AsyncSession,
    *,
    record: GenerateTask,
    executor: ToolExecutorService,
    owner_manual: dict[str, Any],
    execution_context: dict[str, Any],
    lease_owner: str,
) -> dict[str, Any] | None:
    current = await _load_task(db, str(record.task_id))
    if current is None or current.status != "cancel_requested":
        return None

    provider_task = dict(current.provider_task or {}) if isinstance(current.provider_task, dict) else {}
    provider_task_id = _provider_task_id(provider_task)
    cancellation_policy = _task_cancellation_policy(current)
    if cancellation_policy == "local_only":
        provider_task.update({"remote_cancelled": False, "remote_continues": True})
        cancelled = await update_generate_task_status(
            db,
            task_id=current.task_id,
            expected_statuses={"cancel_requested"},
            status="cancelled",
            patch={
                "provider_task": provider_task,
                "error_info": {
                    "code": "provider_remote_cancel_unsupported",
                    "message": "Local observation stopped; provider work may continue",
                    "detail": {
                        "provider_task_id": provider_task_id,
                        "remote_cancelled": False,
                        "remote_continues": True,
                    },
                },
            },
        )
        await release_generate_task_lease(db, task_id=str(current.task_id), lease_owner=lease_owner)
        await db.commit()
        return {"task_id": str(current.task_id), "status": str(getattr(cancelled, "status", "cancelled"))}

    if not provider_task_id:
        await _set_failed(
            db,
            task_id=str(current.task_id),
            code="provider_cancel_task_id_missing",
            message="provider task cancellation cannot be confirmed because the provider task id is unavailable; provider work may continue",
            detail={"remote_cancelled": False, "remote_continues": True},
        )
        await release_generate_task_lease(db, task_id=str(current.task_id), lease_owner=lease_owner)
        await db.commit()
        return {"task_id": str(current.task_id), "status": "failed"}

    runtime = _task_runtime_metadata(current)
    cancel_manual_name = str(
        provider_task.get("cancel_dependency_manual_name")
        or runtime.get("cancel_dependency_manual_name")
        or ""
    ).strip()
    cancel_manual = get_utcp_manual(cancel_manual_name, enforce_policy=False) if cancel_manual_name else None
    if cancel_manual is None:
        await _set_failed(
            db,
            task_id=str(current.task_id),
            code="provider_cancel_dependency_missing",
            message="provider task cancellation dependency is unavailable; provider work may continue",
            detail={"provider_task_id": provider_task_id, "cancel_dependency_manual_name": cancel_manual_name},
        )
        await release_generate_task_lease(db, task_id=str(current.task_id), lease_owner=lease_owner)
        await db.commit()
        return {"task_id": str(current.task_id), "status": "failed"}

    cancel_result = await executor.execute_internal_dependency(
        permission_owner_manual=owner_manual,
        dependency_manual=cancel_manual,
        args=_provider_cancel_args(current, provider_task_id=provider_task_id),
        context=execution_context,
    )
    cancel_data = _provider_result_data(cancel_result)
    remote_cancelled = bool(cancel_data.get("remote_cancelled"))
    if not isinstance(cancel_result, dict) or cancel_result.get("success") is False or not remote_cancelled:
        error = _extract_tool_result_error(cancel_result if isinstance(cancel_result, dict) else {}) or {
            "code": "provider_cancel_unconfirmed",
            "message": "provider task cancellation was not confirmed; provider work may continue",
            "detail": {},
        }
        code = str(error.get("code") or "provider_cancel_unconfirmed")
        message = str(error.get("message") or "provider task cancellation was not confirmed; provider work may continue")
        detail = dict(error.get("detail") or {})
        detail.setdefault("provider_task_id", provider_task_id)
        detail.setdefault("remote_cancelled", False)
        detail.setdefault("remote_continues", True)
        observed_provider_status = str(
            detail.get("status")
            or detail.get("provider_status_before")
            or current.provider_status
            or ""
        ).strip() or None
        retryable_remote_cancel = code in {"cancel_status_failed", "cancel_failed"}
        next_status = "cancel_requested" if retryable_remote_cancel else "failed"
        updated = await update_generate_task_status(
            db,
            task_id=current.task_id,
            expected_statuses={"cancel_requested"},
            status=next_status,
            patch={
                "provider_task": provider_task,
                "provider_status": observed_provider_status,
                "last_provider_payload": cancel_result if isinstance(cancel_result, dict) else None,
                "error_info": {"code": code, "message": message, "detail": detail},
            },
        )
        await release_generate_task_lease(db, task_id=str(current.task_id), lease_owner=lease_owner)
        await db.commit()
        if updated is not None:
            return {"task_id": str(current.task_id), "status": next_status}
        latest = await _load_task(db, str(current.task_id))
        return {"task_id": str(current.task_id), "status": str(getattr(latest, "status", "not_updated"))}

    cancelled = await update_generate_task_status(
        db,
        task_id=current.task_id,
        expected_statuses={"cancel_requested"},
        status="cancelled",
        patch={
            "provider_task": provider_task,
            "provider_status": str(cancel_data.get("status") or "cancelled"),
            "last_provider_payload": cancel_result,
        },
    )
    await release_generate_task_lease(db, task_id=str(current.task_id), lease_owner=lease_owner)
    await db.commit()
    if cancelled is not None:
        return {"task_id": str(current.task_id), "status": "cancelled"}
    latest = await _load_task(db, str(current.task_id))
    return {"task_id": str(current.task_id), "status": str(getattr(latest, "status", "not_cancelled"))}


async def _provider_result_payload(
    record: GenerateTask,
    route: Any,
    result: dict[str, Any],
    *,
    execution_context: dict[str, Any],
) -> dict[str, Any]:
    normalized = normalize_generate_output(descriptor=route, result=result, include_multimodal=False)
    data = _provider_result_data(result)
    payload: dict[str, Any] = {
        "transform": record.transform,
        "status": "completed",
        "selected_engine": _selected_engine_payload(record),
        "resolved_route": _resolved_route_payload(record, route),
        **normalized,
    }
    request_payload = record.request_payload if isinstance(record.request_payload, dict) else {}
    request_options = request_payload.get("options") if isinstance(request_payload.get("options"), dict) else {}
    is_xbrush = _task_argument_adapter(record) == "xbrush"
    if is_xbrush:
        mapped_args = _mapped_args(record)
        provider_params = mapped_args.get("provider_params")
        provider_params = dict(provider_params) if isinstance(provider_params, Mapping) else {}
        requested_params = request_options.get("provider_params")
        requested_params = requested_params if isinstance(requested_params, Mapping) else {}
        # Original caller intent takes precedence over mapped args for validation;
        # a mismatch alone cannot identify mapping vs upstream provider behavior.
        requested_aspect = requested_params.get("aspectRatio", provider_params.get("aspectRatio"))
        prompt = request_payload.get("prompt") or mapped_args.get("prompt") or provider_params.get("prompt")
        model = mapped_args.get("model") or request_options.get("model")
        gallery_payload = await persist_xbrush_gallery_outputs(
            outputs=data.get("outputs"),
            fallback_url=_generate_primary_output_url(normalized.get("primary_output")),
            output_modality=str(getattr(route, "output_modality", "") or record.transform.split("->")[-1]),
            context=execution_context,
            prompt=str(prompt) if prompt not in (None, "") else None,
            model=str(model) if model not in (None, "") else None,
            task_id=str(record.task_id),
            requested_aspect_ratio=requested_aspect,
        )
        gallery_warnings = gallery_payload.pop("warnings", [])
        existing_warnings = list(payload.get("warnings") or [])
        payload.update(gallery_payload)
        payload["warnings"] = existing_warnings + [notice for notice in gallery_warnings if notice not in existing_warnings]

    payload = await materialize_generate_output_payload(
        payload,
        options=request_options,
        context=execution_context,
    )
    if not is_xbrush:
        for key in ("studio_segments", "asset", "assets"):
            value = data.get(key)
            if value not in (None, "", []):
                payload[key] = value
    provider_task_id = _provider_task_id(record.provider_task)
    persisted_receipt = record.provider_task.get("receipt") if isinstance(record.provider_task, dict) else None
    receipt = dict(persisted_receipt) if isinstance(persisted_receipt, dict) else {}
    latest_receipt = _safe_provider_receipt(data, provider_task_id=provider_task_id)
    if latest_receipt is not None:
        receipt.update(latest_receipt)
    if receipt:
        payload["provider_receipt"] = receipt
    if not is_xbrush:
        outputs = _safe_provider_outputs(data)
        if outputs:
            payload["outputs"] = outputs
            payload["output_count"] = len(outputs)
    provider_error = data.get("provider_error") or data.get("error")
    if isinstance(provider_error, Mapping):
        warnings = list(payload.get("warnings") or []) if isinstance(payload.get("warnings"), list) else []
        warnings.append(
            {
                "code": str(provider_error.get("code") or "provider_partial_failure"),
                "message": str(provider_error.get("message") or "Provider completed with a partial failure or refund warning"),
            }
        )
        payload["warnings"] = warnings
    return payload


async def _execute_provider_resumable_task(
    *,
    db: AsyncSession,
    record: GenerateTask,
    route: Any,
    executor: ToolExecutorService,
    owner_manual: dict[str, Any],
    execution_context: dict[str, Any],
    lease_owner: str,
) -> dict[str, Any]:
    """Run a provider-resumable GenerateTask adapter.

    The provider-local task id is persisted immediately after create and before
    any polling so a later runner can resume through the get/status primitive.
    """

    runtime = _task_runtime_metadata(record)
    create_manual_name = str(runtime.get("create_dependency_manual_name") or "").strip()
    get_manual_name = str(runtime.get("get_dependency_manual_name") or "").strip()
    if not create_manual_name or not get_manual_name:
        await _set_failed(
            db,
            task_id=str(record.task_id),
            code="generate_task_route_not_supported",
            message="provider-resumable GenerateTask route requires create/get dependency manuals",
            detail={"route_id": record.route_id, "task_runtime": runtime},
        )
        await release_generate_task_lease(db, task_id=str(record.task_id), lease_owner=lease_owner)
        await db.commit()
        return {"task_id": str(record.task_id), "status": "failed"}

    create_manual = get_utcp_manual(create_manual_name, enforce_policy=False)
    get_manual = get_utcp_manual(get_manual_name, enforce_policy=False)
    if create_manual is None or get_manual is None:
        await _set_failed(
            db,
            task_id=str(record.task_id),
            code="provider_dependency_missing",
            message="provider-resumable GenerateTask dependency manual not found",
            detail={"create_dependency_manual_name": create_manual_name, "get_dependency_manual_name": get_manual_name},
        )
        await release_generate_task_lease(db, task_id=str(record.task_id), lease_owner=lease_owner)
        await db.commit()
        return {"task_id": str(record.task_id), "status": "failed"}

    provider_task = dict(record.provider_task or {}) if isinstance(record.provider_task, dict) else {}
    provider_task_id = _provider_task_id(provider_task)
    if not provider_task_id and _task_argument_adapter(record) == "xbrush":
        submit_fingerprint = _provider_submit_fingerprint(record)
        persisted_fingerprint = str(provider_task.get("submit_fingerprint") or "").strip()
        inherited_from_task_id = str(provider_task.get("idempotency_inherited_from_task_id") or "").strip()
        if persisted_fingerprint and persisted_fingerprint != submit_fingerprint:
            await _set_failed(
                db,
                task_id=str(record.task_id),
                code="provider_retry_payload_mismatch",
                message="XBRUSH provider idempotency key cannot be reused because the submit payload changed",
                detail={
                    "route_id": record.route_id,
                    "idempotency_inherited_from_task_id": inherited_from_task_id or None,
                    "provider_submit_blocked": True,
                },
            )
            await release_generate_task_lease(db, task_id=str(record.task_id), lease_owner=lease_owner)
            await db.commit()
            return {"task_id": str(record.task_id), "status": "failed"}
        if inherited_from_task_id and not persisted_fingerprint:
            await _set_failed(
                db,
                task_id=str(record.task_id),
                code="provider_retry_reconciliation_required",
                message="XBRUSH retry is blocked because the original provider submit fingerprint is unavailable",
                detail={
                    "route_id": record.route_id,
                    "idempotency_inherited_from_task_id": inherited_from_task_id,
                    "provider_submit_blocked": True,
                    "duplicate_charge_risk": True,
                },
            )
            await release_generate_task_lease(db, task_id=str(record.task_id), lease_owner=lease_owner)
            await db.commit()
            return {"task_id": str(record.task_id), "status": "failed"}
        idempotency_key = str(provider_task.get("idempotency_key") or "").strip() or _bounded_provider_idempotency_key(record)
        provider_task.update(
            {
                "provider": str(runtime.get("provider") or "xbrush").strip() or "xbrush",
                "idempotency_key": idempotency_key,
                "submit_fingerprint": submit_fingerprint,
                "create_dependency_manual_name": create_manual_name,
                "get_dependency_manual_name": get_manual_name,
                "cancel_dependency_manual_name": None,
                "cancellation_policy": _task_cancellation_policy(record),
            }
        )
        prepared = await update_generate_task_status(
            db,
            task_id=record.task_id,
            expected_statuses={str(record.status)},
            status=str(record.status),
            patch={"provider_task": provider_task},
        )
        if prepared is None:
            await db.rollback()
            await release_generate_task_lease(db, task_id=str(record.task_id), lease_owner=lease_owner)
            await db.commit()
            return {"task_id": str(record.task_id), "status": "provider_attempt_not_persisted"}
        await db.commit()
        record = await _detach_task_and_release_read_transaction(db, prepared) or record

    cancel_result = await _finalize_provider_cancel_requested(
        db,
        record=record,
        executor=executor,
        owner_manual=owner_manual,
        execution_context=execution_context,
        lease_owner=lease_owner,
    )
    if cancel_result is not None:
        return cancel_result

    if not provider_task_id:
        from .task_admission import verify_queued_generation

        verify_queued_generation(record, dependency=create_manual)
        create_result = await executor.execute_internal_dependency(
            permission_owner_manual=owner_manual,
            dependency_manual=create_manual,
            args=_provider_create_args(record, provider_task=provider_task),
            context=execution_context,
        )

        if not isinstance(create_result, dict) or create_result.get("success") is False:
            cancelled = await _finalize_cancel_requested(
                db,
                task_id=str(record.task_id),
                lease_owner=lease_owner,
            )
            if cancelled is not None:
                return {"task_id": str(record.task_id), "status": "cancelled"}
            failure = _provider_create_failure_info(record, create_result)
            await _set_failed(
                db,
                task_id=str(record.task_id),
                code=str(failure["code"]),
                message=str(failure["message"]),
                detail=dict(failure["detail"]),
            )
            await release_generate_task_lease(db, task_id=str(record.task_id), lease_owner=lease_owner)
            await db.commit()
            return {"task_id": str(record.task_id), "status": "failed"}
        create_data = _provider_result_data(create_result)
        provider_task_id = str(create_data.get("task_id") or create_data.get("id") or "").strip()
        if not provider_task_id:
            cancel_result = await _finalize_provider_cancel_requested(
                db,
                record=record,
                executor=executor,
                owner_manual=owner_manual,
                execution_context=execution_context,
                lease_owner=lease_owner,
            )
            if cancel_result is not None:
                return cancel_result
            await _set_failed(
                db,
                task_id=str(record.task_id),
                code="provider_task_id_missing",
                message="provider create response did not include a provider task id",
                detail={"route_id": record.route_id, "create_dependency_manual_name": create_manual_name},
            )
            await release_generate_task_lease(db, task_id=str(record.task_id), lease_owner=lease_owner)
            await db.commit()
            return {"task_id": str(record.task_id), "status": "failed"}
        provider_status = _provider_status(create_data)
        provider_task = {
            **provider_task,
            "provider": str(runtime.get("provider") or (getattr(route, "metadata", {}) or {}).get("provider") or "").strip() or None,
            "provider_task_id": provider_task_id,
            "create_dependency_manual_name": create_manual_name,
            "get_dependency_manual_name": get_manual_name,
            "cancel_dependency_manual_name": str(runtime.get("cancel_dependency_manual_name") or "").strip() or None,
            "cancellation_policy": _task_cancellation_policy(record),
        }
        create_receipt = _safe_provider_receipt(create_data, provider_task_id=provider_task_id)
        if create_receipt is not None:
            provider_task["receipt"] = create_receipt
        current = await _load_task(db, str(record.task_id))
        if current is None:
            await db.rollback()
            return {"task_id": str(record.task_id), "status": "not_found"}
        current_status = str(current.status)
        persisted_status = "submitted" if current_status in {"running", "submitted", "provider_waiting"} else current_status
        persisted = await update_generate_task_status(
            db,
            task_id=record.task_id,
            expected_statuses={current_status},
            status=persisted_status,
            patch={
                "provider_task": provider_task,
                "provider_status": provider_status,
                "provider_attempts": int(record.provider_attempts or 0),
                "last_provider_payload": create_result,
            },
        )
        if persisted is None:
            await db.rollback()
            current = await _load_task(db, str(record.task_id))
            await release_generate_task_lease(db, task_id=str(record.task_id), lease_owner=lease_owner)
            await db.commit()
            return {"task_id": str(record.task_id), "status": str(getattr(current, "status", "not_persisted"))}
        await db.commit()
        if persisted.status == "cancel_requested":
            cancelled = await _finalize_provider_cancel_requested(
                db,
                record=persisted,
                executor=executor,
                owner_manual=owner_manual,
                execution_context=execution_context,
                lease_owner=lease_owner,
            )
            return cancelled or {"task_id": str(record.task_id), "status": "cancel_requested"}
        if is_generate_task_terminal(persisted.status):
            await release_generate_task_lease(db, task_id=str(record.task_id), lease_owner=lease_owner)
            await db.commit()
            return {"task_id": str(record.task_id), "status": str(persisted.status)}
        loaded_record = await _load_task(db, str(record.task_id))
        record = await _detach_task_and_release_read_transaction(db, loaded_record) or record

    poll_interval = _number_option(record, "poll_interval_seconds", default=5.0, minimum=0.01, maximum=60.0)
    max_wait = _number_option(record, "max_wait_seconds", default=0.0, minimum=0.0, maximum=7200.0)
    deadline = time.monotonic() + max_wait
    attempts = int(record.provider_attempts or 0)

    while True:
        lease_renewed = await renew_generate_task_lease(
            db,
            task_id=record.task_id,
            lease_owner=lease_owner,
            lease_ttl_seconds=GENERATE_TASK_LEASE_TTL_SECONDS,
        )
        if not lease_renewed:
            await db.rollback()
            current = await _load_task(db, str(record.task_id))
            await db.rollback()
            return {
                "task_id": str(record.task_id),
                "status": str(getattr(current, "status", "lease_lost")),
                "skipped": True,
            }
        await db.commit()

        cancelled = await _finalize_provider_cancel_requested(
            db,
            record=record,
            executor=executor,
            owner_manual=owner_manual,
            execution_context=execution_context,
            lease_owner=lease_owner,
        )
        if cancelled is not None:
            return cancelled

        attempts += 1
        get_result = await executor.execute_internal_dependency(
            permission_owner_manual=owner_manual,
            dependency_manual=get_manual,
            args=_provider_get_args(record, provider_task_id=provider_task_id),
            context=execution_context,
        )

        cancelled = await _finalize_provider_cancel_requested(
            db,
            record=record,
            executor=executor,
            owner_manual=owner_manual,
            execution_context=execution_context,
            lease_owner=lease_owner,
        )
        if cancelled is not None:
            return cancelled
        if not isinstance(get_result, dict) or get_result.get("success") is False:
            error_code = str((get_result or {}).get("error_code") if isinstance(get_result, dict) else "provider_get_failed")
            error_message = str((get_result or {}).get("error") if isinstance(get_result, dict) else "provider get failed")
            if provider_task_id and _provider_get_failure_retryable(get_result):
                waiting = await update_generate_task_status(
                    db,
                    task_id=record.task_id,
                    expected_statuses={"running", "submitted", "provider_waiting"},
                    status="provider_waiting",
                    patch={
                        "provider_task": provider_task,
                        "provider_status": str(record.provider_status or "").strip().lower() or None,
                        "provider_attempts": attempts,
                        "last_provider_payload": get_result,
                    },
                )
                await release_generate_task_lease(db, task_id=str(record.task_id), lease_owner=lease_owner)
                await db.commit()
                waiting_status = str(getattr(waiting, "status", "provider_waiting"))
                if waiting_status == "provider_waiting":
                    await _schedule_provider_resume(str(record.task_id), defer_by_seconds=poll_interval)
                return {"task_id": str(record.task_id), "status": waiting_status}
            await _set_failed(
                db,
                task_id=str(record.task_id),
                code=error_code,
                message=error_message,
                detail={"route_id": record.route_id, "provider_task_id": provider_task_id, "attempts": attempts},
            )
            await release_generate_task_lease(db, task_id=str(record.task_id), lease_owner=lease_owner)
            await db.commit()
            return {"task_id": str(record.task_id), "status": "failed"}

        data = _provider_result_data(get_result)
        status = _provider_status(data) or str(record.provider_status or "").strip().lower() or None
        receipt = _safe_provider_receipt(data, provider_task_id=provider_task_id)
        if receipt is not None:
            prior_receipt = provider_task.get("receipt")
            provider_task["receipt"] = {
                **(dict(prior_receipt) if isinstance(prior_receipt, dict) else {}),
                **receipt,
            }
        await update_generate_task_status(
            db,
            task_id=record.task_id,
            expected_statuses={"running", "submitted", "provider_waiting"},
            status="submitted",
            patch={
                "provider_task": provider_task,
                "provider_status": status,
                "provider_attempts": attempts,
                "last_provider_payload": get_result,
            },
        )
        await db.commit()
        loaded_record = await _load_task(db, str(record.task_id))
        record = await _detach_task_and_release_read_transaction(db, loaded_record) or record

        if status in _PROVIDER_TERMINAL_SUCCESS_STATUSES:
            result_payload = await _provider_result_payload(
                record,
                route,
                get_result,
                execution_context=execution_context,
            )
            if not _has_generate_primary_output_url(result_payload.get("primary_output")):
                await _set_failed(
                    db,
                    task_id=str(record.task_id),
                    code="provider_output_missing",
                    message="provider task succeeded without a generated output URL",
                    detail={"route_id": record.route_id, "provider_task_id": provider_task_id, "attempts": attempts},
                )
                await release_generate_task_lease(db, task_id=str(record.task_id), lease_owner=lease_owner)
                await db.commit()
                return {"task_id": str(record.task_id), "status": "failed"}
            completed = await update_generate_task_status(
                db,
                task_id=record.task_id,
                expected_statuses={"submitted", "provider_waiting", "running"},
                status="completed",
                patch={
                    "result_payload": result_payload,
                    "result_digest": _build_generate_result_digest(status="completed", result_payload=result_payload),
                },
            )
            if completed is None:
                cancelled = await _finalize_provider_cancel_requested(
                    db,
                    record=record,
                    executor=executor,
                    owner_manual=owner_manual,
                    execution_context=execution_context,
                    lease_owner=lease_owner,
                )
                if cancelled is not None:
                    return cancelled
                await release_generate_task_lease(db, task_id=str(record.task_id), lease_owner=lease_owner)
                await db.commit()
                current = await _load_task(db, str(record.task_id))
                return {"task_id": str(record.task_id), "status": str(getattr(current, "status", "not_completed"))}
            await release_generate_task_lease(db, task_id=str(record.task_id), lease_owner=lease_owner)
            await db.commit()
            return {"task_id": str(record.task_id), "status": completed.status}

        if status in _PROVIDER_TERMINAL_FAILURE_STATUSES:
            await _set_failed(
                db,
                task_id=str(record.task_id),
                code="provider_task_failed",
                message=f"provider task ended with status={status}",
                detail={"route_id": record.route_id, "provider_task_id": provider_task_id, "attempts": attempts},
            )
            await release_generate_task_lease(db, task_id=str(record.task_id), lease_owner=lease_owner)
            await db.commit()
            return {"task_id": str(record.task_id), "status": "failed"}

        if max_wait <= 0 or time.monotonic() >= deadline:
            waiting = await update_generate_task_status(
                db,
                task_id=record.task_id,
                expected_statuses={"submitted", "provider_waiting", "running"},
                status="provider_waiting",
                patch={
                    "provider_task": provider_task,
                    "provider_status": status,
                    "provider_attempts": attempts,
                    "last_provider_payload": get_result,
                },
            )
            await release_generate_task_lease(db, task_id=str(record.task_id), lease_owner=lease_owner)
            await db.commit()
            waiting_status = str(getattr(waiting, "status", "provider_waiting"))
            if waiting_status == "provider_waiting":
                await _schedule_provider_resume(str(record.task_id), defer_by_seconds=poll_interval)
            return {"task_id": str(record.task_id), "status": waiting_status}

        await asyncio.sleep(min(poll_interval, max(0.0, deadline - time.monotonic())))


async def recover_stale_provider_waiting_tasks(
    *,
    stale_after_seconds: int = GENERATE_TASK_PROVIDER_WAITING_STALE_SECONDS,
    limit: int = GENERATE_TASK_PROVIDER_RECOVERY_LIMIT,
    defer_by_seconds: float = GENERATE_TASK_PROVIDER_RECOVERY_DEFER_SECONDS,
) -> dict[str, Any]:
    """Claim and re-enqueue stale provider waits without ever re-submitting provider work."""

    lease_owner = f"generate-provider-recovery:{socket.gethostname()}:{uuid4()}"
    task_ids: list[str] = []
    errors: list[dict[str, str]] = []
    async with AsyncSessionLocal() as db:
        claimed = await claim_stale_provider_waiting_tasks(
            db,
            lease_owner=lease_owner,
            stale_after_seconds=stale_after_seconds,
            lease_ttl_seconds=GENERATE_TASK_PROVIDER_RECOVERY_LEASE_TTL_SECONDS,
            limit=limit,
        )
        task_ids = [str(record.task_id) for record in claimed]
        await db.commit()

        for task_id in task_ids:
            scheduled = await _schedule_provider_resume(task_id, defer_by_seconds=defer_by_seconds)
            if not scheduled:
                errors.append({"task_id": task_id, "code": "generate_task_reenqueue_failed"})
            await release_generate_task_lease(db, task_id=task_id, lease_owner=lease_owner)
            await db.commit()

    return {
        "candidate_count": len(task_ids),
        "claimed_count": len(task_ids),
        "enqueued_count": len(task_ids) - len(errors),
        "errors": errors,
    }


async def recover_pending_generate_terminal_notifications(
    *,
    limit: int = GENERATE_TASK_TERMINAL_NOTIFICATION_RECOVERY_LIMIT,
) -> dict[str, Any]:
    """Finish abandoned local cancels and deliver due terminal facts without replaying work."""

    claim_owner = f"generate-terminal-recovery:{socket.gethostname()}:{uuid4()}"
    receipt_count = 0
    errors: list[dict[str, str]] = []
    async with AsyncSessionLocal() as db:
        # The worker that would normally finish a local cancellation may have
        # exited. Its lease can outlive startup, so reconcile on every sweep.
        try:
            settled = await settle_expired_generate_cancellations(
                db, lease_ttl_seconds=GENERATE_TASK_LEASE_TTL_SECONDS, limit=limit,
            )
            if settled:
                records = await db.scalars(
                    select(GenerateTask).where(GenerateTask.task_id.in_(settled), GenerateTask.execution_id.is_not(None))
                    .order_by(GenerateTask.execution_id, GenerateTask.task_id).execution_options(populate_existing=True)
                )
                for record in records:
                    if await _record_handoff_cancellation(db, record):
                        receipt_count += 1
            await db.commit()
            if settled:
                logger.info("[GenerateTaskRunner] Settled %d abandoned local cancellations", len(settled))
        except (SQLAlchemyError, RuntimeError, ValueError) as exc:
            await db.rollback()
            receipt_count = 0
            errors.append({"stage": "local_cancellation", "error": str(exc) or type(exc).__name__})
            logger.exception("[GenerateTaskRunner] Local cancellation sweep rolled back; continuing due notifications")
        claimed_records = await claim_due_generate_terminal_notifications(
            db,
            claim_owner=claim_owner,
            claim_ttl_seconds=GENERATE_TASK_TERMINAL_NOTIFICATION_CLAIM_TTL_SECONDS,
            max_attempts=GENERATE_TASK_TERMINAL_NOTIFICATION_MAX_ATTEMPTS,
            limit=limit,
        )
        await db.commit()

        delivered_count = receipt_count
        pending_count = 0
        exhausted_count = 0
        for record in claimed_records:
            state, _notification, error = await _deliver_claimed_generate_terminal_notification(db, record=record)
            if state == "delivered":
                delivered_count += 1
            elif state == "exhausted":
                exhausted_count += 1
            elif state == "pending":
                pending_count += 1
            if error:
                errors.append({"task_id": str(record.task_id), "error": error})

    return {
        "candidate_count": receipt_count + len(claimed_records),
        "claimed_count": receipt_count + len(claimed_records),
        "delivered_count": delivered_count,
        "pending_count": pending_count,
        "exhausted_count": exhausted_count,
        "errors": errors,
    }


async def execute_generate_task(task_id: str) -> dict[str, Any]:
    """Run one durable GenerateTask with a fresh DB session.

    This is Generate-owned business lifecycle logic. ARQ worker functions are thin
    launch adapters and must delegate here instead of owning task semantics.
    """

    normalized_task_id = str(task_id or "").strip()
    if not normalized_task_id:
        raise ValueError("task_id is required")

    lease_owner = f"generate-task-runner:{socket.gethostname()}:{id(asyncio.current_task())}"

    async def _finalize_terminal(db: AsyncSession, result: dict[str, Any]) -> dict[str, Any]:
        status = str(result.get("status") or "").strip()
        if not is_generate_task_terminal(status):
            return result
        notification_state, notification, error = await _attempt_generate_terminal_notification(
            db,
            task_id=normalized_task_id,
        )
        if error:
            logger.debug("[GenerateTaskRunner] terminal notification failed for %s: %s", normalized_task_id, error)
            result["terminal_notification_error"] = error
        if notification is not None:
            result["terminal_notification"] = notification
        if notification_state not in {"not_required", "delivered"}:
            result["terminal_notification_state"] = notification_state
        return result

    async with AsyncSessionLocal() as db:
        claimed = await claim_generate_task_lease(
            db,
            task_id=normalized_task_id,
            lease_owner=lease_owner,
            lease_ttl_seconds=GENERATE_TASK_LEASE_TTL_SECONDS,
        )
        if claimed is None:
            await db.rollback()
            existing = await _load_task(db, normalized_task_id)
            if existing is not None and is_generate_task_terminal(existing.status):
                return await _finalize_terminal(db, {"task_id": normalized_task_id, "status": existing.status, "skipped": True})
            return {"task_id": normalized_task_id, "status": "not_claimed", "skipped": True}
        await db.commit()

        record = await _load_task(db, normalized_task_id)
        if record is None:
            return {"task_id": normalized_task_id, "status": "not_found", "skipped": True}
        if is_generate_task_terminal(record.status):
            await release_generate_task_lease(db, task_id=normalized_task_id, lease_owner=lease_owner)
            await db.commit()
            return await _finalize_terminal(db, {"task_id": normalized_task_id, "status": record.status, "skipped": True})
        if record.status == "cancel_requested" and not _is_provider_task_resumable(record):
            record = await update_generate_task_status(
                db,
                task_id=normalized_task_id,
                expected_statuses={"cancel_requested"},
                status="cancelled",
                patch={"lease_owner": None, "lease_expires_at": None},
            )
            if record is not None:
                await _record_handoff_cancellation(db, record)
            await db.commit()
            return await _finalize_terminal(db, {"task_id": normalized_task_id, "status": getattr(record, "status", "cancelled"), "skipped": True})

        try:
            current_status = str(record.status)
            record = await update_generate_task_status(
                db,
                task_id=normalized_task_id,
                expected_statuses={"accepted", "queued", "running", "submitted", "provider_waiting", "cancel_requested"},
                status="cancel_requested" if current_status == "cancel_requested" else "running",
            )
            if record is None:
                await db.rollback()
                return {"task_id": normalized_task_id, "status": "not_runnable", "skipped": True}
            await db.commit()

            route = get_generate_registry().get_route(str(record.route_id or ""))
            if route is None:
                await _set_failed(
                    db,
                    task_id=normalized_task_id,
                    code="generate_task_route_not_found",
                    message="GenerateTask route_id is not registered",
                    detail={"route_id": record.route_id},
                )
                await db.commit()
                return await _finalize_terminal(db, {"task_id": normalized_task_id, "status": "failed"})

            owner_manual = get_utcp_manual("generate", enforce_policy=False) or {"name": "generate"}
            unit_of_work = get_orchestration_dependencies().unit_of_work
            if unit_of_work is None:
                raise RuntimeError("Generate task execution requires an orchestration unit of work")
            execution_context = _task_context(record, None)
            executor = ToolExecutorService(
                db=None,
                user=record.user_id,
                session_id=record.session_id,
                ai_instance_id=record.ai_instance_id,
            )
            # Preserve the long-standing constructor seam used by alternate and
            # test executors.  The capability is runtime context, not a required
            # constructor contract.
            executor.unit_of_work = unit_of_work

            key = None
            encrypted_only = bool((route.metadata or {}).get("user_env_only"))
            if encrypted_only:
                # Re-read after dequeue: never persist, borrow or silently reuse
                # a credential that was removed after the task was accepted.
                if (record.selected_engine_id == route.engine_id
                        and (record.dependency_manual_name or route.target_ref) == route.target_ref
                        and not _is_provider_task_resumable(record)):
                    key = await load_encrypted_dependency_key(route, db, record.user_id, _env_alias_overrides(record))
                if key is None:
                    await _set_failed(db, task_id=normalized_task_id, code="required_env_missing",
                                      message="The encrypted speech key is unavailable")
                    await db.commit()
                    return await _finalize_terminal(db, {"task_id": normalized_task_id, "status": "failed"})
                isolate_dependency_env(execution_context)
                # End the credential read transaction before remote I/O.
                await db.commit()
            else:
                await _prime_task_user_env_cache(executor, db=db, execution_context=execution_context)
                # The priming read above opens a transaction on the task session.
                # End it here so remote dependency I/O never retains a pool
                # checkout (same boundary as the encrypted_only branch above).
                await db.commit()

            if _is_provider_task_resumable(record):
                previous_context = dict(get_tool_execution_context() or {})
                task_tool_context = dict(previous_context)
                task_tool_context.update(execution_context)
                set_tool_execution_context(task_tool_context)
                try:
                    return await _finalize_terminal(
                        db,
                        await _execute_provider_resumable_task(
                            db=db,
                            record=record,
                            route=route,
                            executor=executor,
                            owner_manual=owner_manual,
                            execution_context=execution_context,
                            lease_owner=lease_owner,
                        ),
                    )
                finally:
                    set_tool_execution_context(previous_context)

            dependency_manual_name = record.dependency_manual_name or route.dependency_manual_name or route.target_ref
            dependency_manual = get_utcp_manual(str(dependency_manual_name), enforce_policy=False)
            if dependency_manual is None:
                await _set_failed(
                    db,
                    task_id=normalized_task_id,
                    code="provider_dependency_missing",
                    message=f"backend dependency manual not found: {dependency_manual_name}",
                    detail={"route_id": route.route_id, "target_ref": route.target_ref},
                )
                await db.commit()
                return await _finalize_terminal(db, {"task_id": normalized_task_id, "status": "failed"})
            from .task_admission import verify_queued_generation

            verify_queued_generation(record, dependency=dependency_manual)
            runtime_attachments = _runtime_attachments_from_sources(record.source_snapshot)
            previous_context = dict(get_tool_execution_context() or {})
            task_tool_context = {} if encrypted_only else dict(previous_context)
            task_tool_context.update(_task_tool_context(record, None, attachments=runtime_attachments))
            task_tool_context.update(execution_context)
            set_tool_execution_context(task_tool_context)
            try:
                with dependency_key_scope(key):
                    dependency_result = await executor.execute_internal_dependency(
                        permission_owner_manual=owner_manual,
                        dependency_manual=dependency_manual,
                        args=_mapped_args(record),
                        context=execution_context,
                    )

                cancelled = await _finalize_cancel_requested(
                    db,
                    task_id=normalized_task_id,
                    lease_owner=lease_owner,
                )
                if cancelled is not None:
                    return await _finalize_terminal(
                        db,
                        {"task_id": normalized_task_id, "status": "cancelled"},
                    )
            finally:
                set_tool_execution_context(previous_context)

            normalized = normalize_generate_output(descriptor=route, result=dependency_result, include_multimodal=False)
            primary_output = normalized.get("primary_output")
            if not has_generate_output(primary_output):
                await _set_failed(
                    db,
                    task_id=normalized_task_id,
                    code="provider_output_missing",
                    message="backend dependency completed without the expected generated output",
                    detail={"route_id": route.route_id, "target_ref": route.target_ref},
                )
                await db.commit()
                return await _finalize_terminal(db, {"task_id": normalized_task_id, "status": "failed"})

            result_payload = {
                "transform": record.transform,
                "status": "completed",
                "selected_engine": _selected_engine_payload(record),
                "resolved_route": _resolved_route_payload(record, route),
                **normalized,
            }
            request_options = record.request_payload.get("options") if isinstance(record.request_payload, dict) and isinstance(record.request_payload.get("options"), dict) else {}
            result_payload = await materialize_generate_output_payload(result_payload, options=request_options, context=execution_context)
            completed = await update_generate_task_status(
                db,
                task_id=normalized_task_id,
                expected_statuses={"running", "submitted", "provider_waiting", "materializing"},
                status="completed",
                patch={
                    "result_payload": result_payload,
                    "result_digest": _build_generate_result_digest(status="completed", result_payload=result_payload),
                },
            )
            if completed is None:
                cancelled = await _finalize_cancel_requested(
                    db,
                    task_id=normalized_task_id,
                    lease_owner=lease_owner,
                )
                if cancelled is not None:
                    return await _finalize_terminal(
                        db,
                        {"task_id": normalized_task_id, "status": "cancelled"},
                    )
                await release_generate_task_lease(db, task_id=normalized_task_id, lease_owner=lease_owner)
                await db.commit()
                current = await _load_task(db, normalized_task_id)
                return {"task_id": normalized_task_id, "status": str(getattr(current, "status", "not_completed"))}
            await release_generate_task_lease(db, task_id=normalized_task_id, lease_owner=lease_owner)
            await db.commit()
            return await _finalize_terminal(db, {"task_id": normalized_task_id, "status": completed.status})
        except asyncio.CancelledError:
            await db.rollback()
            raise
        except Exception as exc:
            logger.exception("[GenerateTaskRunner] Generate task failed: %s", normalized_task_id)
            await db.rollback()
            error_info = _exception_error_info(exc)
            try:
                await _set_failed(
                    db,
                    task_id=normalized_task_id,
                    code=str(error_info.get("code") or "generate_task_runner_failed"),
                    message=str(error_info.get("message") or str(exc)),
                    detail=dict(error_info.get("detail") or {}),
                )
                await release_generate_task_lease(db, task_id=normalized_task_id, lease_owner=lease_owner)
                await db.commit()
            except Exception:
                await db.rollback()
                logger.exception("[GenerateTaskRunner] Could not persist runner failure for %s", normalized_task_id)
            return await _finalize_terminal(db, {"task_id": normalized_task_id, "status": "failed", "error": str(error_info.get("message") or str(exc))})


async def wait_for_generate_task_state(
    db: AsyncSession,
    *,
    task_id: str,
    user_id: Any | None = None,
    timeout_seconds: float = 60,
    poll_interval_seconds: float = 1,
) -> GenerateTask | None:
    """Observer-side wait. Timeout never cancels or fails the task."""

    normalized_task_id = str(task_id or "").strip()
    if not normalized_task_id:
        raise ValueError("task_id is required")
    timeout = max(0.0, float(timeout_seconds))
    interval = max(0.01, min(float(poll_interval_seconds), 30.0))
    deadline = asyncio.get_running_loop().time() + timeout
    last_record: GenerateTask | None = None

    while True:
        stmt = select(GenerateTask).where(GenerateTask.task_id == normalized_task_id)
        if user_id not in (None, ""):
            stmt = stmt.where(GenerateTask.user_id == user_id)
        # GenerateTask state is advanced by a background worker in a different
        # session/process. The observer session often already has the task row
        # in its identity map from creation/enqueue, so a plain SELECT can keep
        # returning stale ORM attributes until the timeout expires. Force each
        # poll to refresh existing instances from the database so wait exits as
        # soon as the durable task reaches a terminal state.
        result = await db.execute(stmt.execution_options(populate_existing=True))
        last_record = result.scalar_one_or_none()
        if last_record is None or last_record.status in GENERATE_TASK_TERMINAL_STATUSES:
            return last_record
        if timeout == 0 or asyncio.get_running_loop().time() >= deadline:
            return last_record
        db.expunge(last_record)
        await db.rollback()
        await asyncio.sleep(min(interval, max(0.0, deadline - asyncio.get_running_loop().time())))
