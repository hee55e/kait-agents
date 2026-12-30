from __future__ import annotations


import base64
import binascii
import json
import re
from collections.abc import Mapping
from datetime import datetime
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import Row, and_, func, or_, select

from kait_os_main.core.common.payload_sanitizer import sanitize_visible_payload
from kait_os_main.core.common.uuid_utils import extract_user_id_candidate
from kait_os_main.db_models.generate_task import GenerateTask
from kait_os_main.schemas.generate_task import GenerateTaskDetail, GenerateTaskListFilter, GenerateTaskSummary, GenerateTaskWaitOptions
from kait_os_main.utils.datetime_utils import get_utc_now

from .output import project_generate_output_payload, transcript_output
from .task_contracts import (
    GENERATE_TASK_TERMINAL_STATUSES,
    GenerateTaskStorageError,
    build_generate_task_scope_key,
    generate_task_error,
    is_generate_task_terminal,
    normalize_generate_task_scope,
    normalize_generate_task_status,
)


def _error(
    action: str,
    code: str,
    message: str,
    *,
    retryable: bool = False,
    detail: dict[str, object] | None = None,
) -> dict[str, object]:
    payload = generate_task_error(code, message, retryable=retryable, detail=detail)
    payload["action"] = action
    return payload


def _success(action: str, data: dict[str, object], summary: str | None = None) -> dict[str, object]:
    return {
        "success": True,
        "ok": True,
        "action": action,
        "data": data,
        "summary": summary or f"generate {action} succeeded",
    }


def _options(params: dict[str, object]) -> dict[str, object]:
    value = params.get("options")
    return dict(value) if isinstance(value, dict) else {}


def _context_id(context: dict[str, object], *keys: str) -> object:
    for key in keys:
        value = context.get(key)
        if value not in (None, ""):
            return value
    return None


def _extract_user_id(context: dict[str, object]) -> object:
    candidate = extract_user_id_candidate(context.get("user") or context.get("user_id"))
    if candidate is not None:
        return candidate
    return _context_id(context, "user_id")


def _require_storage_context(action: str, context: dict[str, object]) -> tuple[object | None, object | None, dict[str, object] | None]:
    db = context.get("db")
    user_id = _extract_user_id(context)
    if db is None or user_id in (None, ""):
        return (
            None,
            None,
            _error(
                action,
                "generate_task_storage_unavailable",
                "GenerateTask actions require durable database and authenticated user context",
                detail={"requires": ["db", "user_id"]},
            ),
        )
    return db, user_id, None


async def _get_task_for_user(db: object, *, task_id: object, user_id: object) -> GenerateTask | None:
    stmt = select(GenerateTask).where(and_(GenerateTask.task_id == task_id, GenerateTask.user_id == user_id))
    result = await db.execute(stmt.execution_options(populate_existing=True))
    return result.scalar_one_or_none()


def _encode_task_cursor(record: GenerateTask | Row) -> str:
    created_at = getattr(record, "created_at", None)
    task_id = getattr(record, "task_id", None)
    if not isinstance(created_at, datetime) or task_id is None:
        raise GenerateTaskStorageError(
            code="generate_task_cursor_unavailable",
            message="GenerateTask row is missing cursor ordering fields",
            detail={"requires": ["created_at", "task_id"]},
        )
    payload = json.dumps(
        {"v": 1, "created_at": created_at.isoformat(), "task_id": str(task_id)},
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def _decode_task_cursor(value: object) -> tuple[datetime, UUID]:
    raw_cursor = str(value or "").strip()
    if not raw_cursor:
        raise ValueError("list_tasks cursor must be a non-empty string")
    try:
        padded = raw_cursor + ("=" * (-len(raw_cursor) % 4))
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        if not isinstance(payload, dict) or payload.get("v") != 1:
            raise ValueError("unsupported cursor version")
        created_at = datetime.fromisoformat(str(payload["created_at"]).replace("Z", "+00:00"))
        task_id = UUID(str(payload["task_id"]))
    except (binascii.Error, KeyError, TypeError, ValueError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("invalid list_tasks cursor") from exc
    return created_at, task_id


async def _list_tasks_for_user(
    db: object,
    *,
    user_id: object,
    filters: dict[str, object],
    limit: int | None = None,
) -> tuple[list[GenerateTask | Row], bool]:
    bounded_limit = max(1, min(int(limit or filters.get("limit") or 20), 100))
    summary = filters.get("view") == "summary"
    if summary:
        # Use plain rows: ORM load_only options can stick to an existing task
        # and drop result_payload on the refresh after get/wait marks it seen.
        stmt = select(*(getattr(GenerateTask, name) for name in GenerateTaskSummary.model_fields))
    else:
        stmt = select(GenerateTask).execution_options(populate_existing=True)
    stmt = stmt.where(GenerateTask.user_id == user_id)
    get_bind = getattr(db, "get_bind", None)
    bind = get_bind() if callable(get_bind) else None
    dialect_name = str(getattr(getattr(bind, "dialect", None), "name", ""))
    created_order_value = (
        func.strftime("%Y-%m-%d %H:%M:%f", GenerateTask.created_at)
        if dialect_name == "sqlite"
        else GenerateTask.created_at
    )
    statuses = filters.get("status")
    if statuses:
        normalized = [normalize_generate_task_status(getattr(status, "value", status)) for status in statuses]
        stmt = stmt.where(GenerateTask.status.in_(normalized))
    scope = filters.get("scope")
    if scope:
        stmt = stmt.where(GenerateTask.scope == normalize_generate_task_scope(scope))
    if filters.get("scope_key"):
        stmt = stmt.where(GenerateTask.scope_key == str(filters["scope_key"]))
    for field in ("session_id", "ai_instance_id", "execution_id"):
        value = filters.get(field)
        if value not in (None, ""):
            stmt = stmt.where(getattr(GenerateTask, field) == value)
    if bool(filters.get("unseen_only")):
        stmt = stmt.where(and_(GenerateTask.status.in_(tuple(GENERATE_TASK_TERMINAL_STATUSES)), GenerateTask.result_seen_at.is_(None)))
    if filters.get("cursor"):
        cursor_created_at, cursor_task_id = _decode_task_cursor(filters["cursor"])
        if dialect_name == "sqlite":
            # SQLite CURRENT_TIMESTAMP rows and SQLAlchemy datetime bind values use
            # different fractional-second text forms. Normalize both sides before
            # keyset comparison so the boundary row is not re-selected.
            cursor_order_value: object = (
                cursor_created_at.strftime("%Y-%m-%d %H:%M:%S.")
                + f"{cursor_created_at.microsecond // 1000:03d}"
            )
        else:
            cursor_order_value = cursor_created_at
        stmt = stmt.where(
            or_(
                created_order_value < cursor_order_value,
                and_(created_order_value == cursor_order_value, GenerateTask.task_id < cursor_task_id),
            )
        )
    result = await db.execute(
        stmt.order_by(created_order_value.desc(), GenerateTask.task_id.desc())
        .limit(bounded_limit + 1)
    )
    records = list(result.all() if summary else result.scalars().all())
    has_more = len(records) > bounded_limit
    return records[:bounded_limit], has_more


def _mark_seen(record: GenerateTask) -> None:
    now = get_utc_now()
    record.last_checked_at = now
    if is_generate_task_terminal(record.status):
        record.result_seen_at = now


_PUBLIC_TASK_FAILURE_STATUSES = frozenset({"failed", "timeout", "cancelled", "expired"})
_PUBLIC_TASK_ERROR_URL_RE = re.compile(r"(?i)\b(?:https?|wss?|ftp)://[^\s\"'<>]+")
_PUBLIC_TASK_ERROR_TRACEBACK_RE = re.compile(
    r"(?is)(?:\r?\n)?traceback \(most recent call last\):.*$"
)
_PUBLIC_TASK_ERROR_TEXT_LIMIT = 1024


def _public_task_error_text(value: object, *, fallback: str) -> str:
    if value in (None, "") or isinstance(value, Mapping | list | tuple | set):
        text = fallback
    else:
        sanitized = sanitize_visible_payload(value, max_text_len=_PUBLIC_TASK_ERROR_TEXT_LIMIT)
        text = str(sanitized or fallback).strip() or fallback
    text = _PUBLIC_TASK_ERROR_TRACEBACK_RE.sub("", text).strip() or fallback
    text = _PUBLIC_TASK_ERROR_URL_RE.sub("[URL omitted]", text)
    return " ".join(text.split())[:_PUBLIC_TASK_ERROR_TEXT_LIMIT] or fallback


def project_generate_task_error(
    value: object,
    *,
    status: object = "failed",
    fallback_action: str | None = "run",
) -> dict[str, object] | None:
    """Project a stable, minimal, secret-free Generate task failure envelope."""

    normalized_status = str(status or "failed").strip().lower() or "failed"
    source = dict(value) if isinstance(value, Mapping) else {}
    if not source and normalized_status not in _PUBLIC_TASK_FAILURE_STATUSES:
        return None
    raw_detail = source.get("detail")
    if not isinstance(raw_detail, Mapping):
        raw_detail = source.get("details")
    detail = dict(raw_detail) if isinstance(raw_detail, Mapping) else {}

    fallback_code = (
        "generate_task_failed"
        if normalized_status == "failed"
        else f"generate_task_{normalized_status}"
    )
    fallback_message = f"Generate task ended with status={normalized_status}"
    payload: dict[str, object] = {
        "code": _public_task_error_text(source.get("code"), fallback=fallback_code),
        "message": _public_task_error_text(
            source.get("message") or source.get("cause") or source.get("reason"),
            fallback=fallback_message,
        ),
    }

    action = source.get("action") or detail.get("action")
    stage = source.get("stage") or detail.get("stage")
    if action not in (None, ""):
        payload["action"] = _public_task_error_text(action, fallback="run")
    elif stage not in (None, ""):
        payload["stage"] = _public_task_error_text(stage, fallback=normalized_status)
    elif fallback_action not in (None, ""):
        payload["action"] = _public_task_error_text(fallback_action, fallback="run")

    explicit_retryable = source.get("retryable")
    if not isinstance(explicit_retryable, bool):
        explicit_retryable = detail.get("retryable")
    if not isinstance(explicit_retryable, bool):
        explicit_retryable = source.get("recoverable")
    if not isinstance(explicit_retryable, bool):
        explicit_retryable = detail.get("recoverable")
    payload["retryable"] = (
        explicit_retryable
        if isinstance(explicit_retryable, bool)
        else normalized_status == "timeout"
    )
    return payload


_PUBLIC_TASK_PRIMARY_OUTPUT_FIELDS = (
    "modality",
    "image_url",
    "video_url",
    "audio_url",
    "url",
    "file_url",
    "canonical_url",
    "asset_id",
    "mime_type",
    "filename",
)
_PUBLIC_TASK_MATERIALIZED_FIELDS = ("workspace_path", "file_ops_path", "bytes_copied", "overwritten")
_PUBLIC_TASK_PROVIDER_RECEIPT_FIELDS = (
    "request_id",
    "status",
    "point_charged",
    "remote_cancelled",
    "remote_continues",
    "partial_success",
    "warning_count",
)
_PUBLIC_TASK_OUTPUT_FIELDS = (
    "id",
    "asset_id",
    "kind",
    "value",
    "target_type",
    "url",
    "canonical_url",
    "folderId",
    "mimeType",
    "modality",
)
_PUBLIC_TASK_FOLLOWUP_SOURCE_FIELDS = ("kind", "value", "role", "target_type", "asset_id")
_PUBLIC_TASK_SUGGESTED_GENERATE_CALL_FIELDS = ("action", "from", "to", "prompt")


def _public_task_scalar_mapping(value: object, *, fields: tuple[str, ...]) -> dict[str, object] | None:
    if not isinstance(value, dict):
        return None
    payload = {
        key: value.get(key)
        for key in fields
        if isinstance(value.get(key), str | int | float | bool) and value.get(key) not in (None, "")
    }
    return payload or None


def _public_task_provider_receipt(value: object) -> dict[str, object] | None:
    receipt = _public_task_scalar_mapping(value, fields=_PUBLIC_TASK_PROVIDER_RECEIPT_FIELDS)
    if receipt is None or not isinstance(value, dict):
        return receipt
    provider_error = _public_task_scalar_mapping(value.get("provider_error"), fields=("code", "message"))
    if provider_error is not None:
        receipt["provider_error"] = provider_error
    return receipt


def _public_task_provider_state(value: object) -> dict[str, object] | None:
    if not isinstance(value, dict):
        return None
    receipt = _public_task_provider_receipt(value.get("receipt")) or {}
    direct = _public_task_scalar_mapping(value, fields=("remote_cancelled", "remote_continues"))
    if direct is not None:
        receipt.update(direct)
    return receipt or None


def _public_task_outputs(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    outputs: list[dict[str, object]] = []
    for item in value[:100]:
        projected = _public_task_scalar_mapping(item, fields=_PUBLIC_TASK_OUTPUT_FIELDS)
        if projected is not None:
            outputs.append(projected)
    return outputs


def _public_task_followup_sources(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    sources: list[dict[str, object]] = []
    for item in value[:100]:
        projected = _public_task_scalar_mapping(item, fields=_PUBLIC_TASK_FOLLOWUP_SOURCE_FIELDS)
        if projected is not None:
            sources.append(projected)
    return sources


def _public_task_followup_affordance(value: object) -> dict[str, object] | None:
    if not isinstance(value, dict):
        return None
    sources = _public_task_followup_sources(value.get("sources"))
    if not sources:
        return None
    payload = _public_task_scalar_mapping(value, fields=("edit_transform", "selection_semantics")) or {}
    payload["sources"] = sources
    suggested = _public_task_scalar_mapping(
        value.get("suggested_generate_call"),
        fields=_PUBLIC_TASK_SUGGESTED_GENERATE_CALL_FIELDS,
    )
    if suggested is not None and isinstance(value.get("suggested_generate_call"), dict):
        suggested_sources = _public_task_followup_sources(value["suggested_generate_call"].get("sources"))
        if suggested_sources:
            suggested["sources"] = suggested_sources
        payload["suggested_generate_call"] = suggested
    return payload


def _public_task_result_payload(value: object, *, options: dict[str, object] | None = None) -> dict[str, object] | None:
    if not isinstance(value, dict):
        return None
    payload: dict[str, object] = {}
    primary_output = _public_task_scalar_mapping(
        value.get("primary_output"),
        fields=_PUBLIC_TASK_PRIMARY_OUTPUT_FIELDS,
    )
    if primary_output and primary_output.get("modality") == "TEXT":
        primary_output = transcript_output(value["primary_output"])
    if primary_output is not None:
        payload["primary_output"] = primary_output
    size_report = value.get('output_size')
    if isinstance(size_report, dict):
        public_size = _public_task_scalar_mapping(size_report, fields=('requested_size', 'requested_aspect_ratio')) or {}
        observed_outputs = size_report.get('outputs')
        if isinstance(observed_outputs, list):
            public_outputs = [item for raw in observed_outputs[:10]
                              if (item := _public_task_scalar_mapping(raw, fields=(
                                  'index', 'actual_size', 'size_source', 'matches_requested_size',
                                  'matches_requested_aspect_ratio'))) is not None]
            public_size['outputs'] = public_outputs
        if public_size:
            payload['output_size'] = public_size
    materialized = _public_task_scalar_mapping(
        value.get("materialized"),
        fields=_PUBLIC_TASK_MATERIALIZED_FIELDS,
    )
    if materialized is not None:
        payload["materialized"] = materialized
    provider_receipt = _public_task_provider_receipt(value.get("provider_receipt"))
    if provider_receipt is not None:
        payload["provider_receipt"] = provider_receipt
    raw_outputs = value.get("outputs")
    outputs = _public_task_outputs(raw_outputs)
    if outputs:
        payload["outputs"] = outputs
        payload["output_count"] = len(outputs)
        source_count = value.get("total_output_count")
        if not isinstance(source_count, int) or isinstance(source_count, bool):
            source_count = value.get("output_count")
        if not isinstance(source_count, int) or isinstance(source_count, bool) or source_count < len(outputs):
            source_count = len(raw_outputs) if isinstance(raw_outputs, list) else len(outputs)
        if source_count > len(outputs):
            payload["total_output_count"] = source_count
            payload["outputs_truncated"] = True
    followup_affordance = _public_task_followup_affordance(value.get("followup_affordance"))
    if followup_affordance is not None:
        payload["followup_affordance"] = followup_affordance
    warnings = value.get("warnings")
    if isinstance(warnings, list):
        public_warnings: list[object] = []
        for warning in warnings:
            if isinstance(warning, str) and warning.strip():
                public_warnings.append(warning.strip())
            elif isinstance(warning, dict):
                public_warning = _public_task_scalar_mapping(warning, fields=("code", "message"))
                if public_warning is not None:
                    public_warnings.append(public_warning)
        if public_warnings:
            payload["warnings"] = public_warnings
    return project_generate_output_payload(payload, options=options) if payload else None


def _public_task_result_digest(value: object) -> dict[str, object] | None:
    if not isinstance(value, dict):
        return None
    payload: dict[str, object] = {}
    if value.get("schema") == "generate_result_digest.v1":
        payload["schema"] = "generate_result_digest.v1"
    if isinstance(value.get("available"), bool):
        payload["available"] = value["available"]
    status = value.get("status")
    if isinstance(status, str) and status in GENERATE_TASK_TERMINAL_STATUSES:
        payload["status"] = status
    primary_output = _public_task_scalar_mapping(
        value.get("primary_output"),
        fields=_PUBLIC_TASK_PRIMARY_OUTPUT_FIELDS,
    )
    if primary_output is not None:
        payload["primary_output"] = primary_output
    warning_count = value.get("warning_count")
    for count_key in ("output_count", "provider_output_count"):
        count = value.get(count_key)
        if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
            payload[count_key] = count
    total_output_count = value.get("total_output_count")
    if isinstance(total_output_count, int) and not isinstance(total_output_count, bool) and total_output_count >= 0:
        payload["total_output_count"] = total_output_count
    if value.get("outputs_truncated") is True:
        payload["outputs_truncated"] = True
    provider_receipt = _public_task_provider_receipt(value.get("provider_receipt"))
    if provider_receipt is not None:
        payload["provider_receipt"] = provider_receipt
    if isinstance(warning_count, int) and not isinstance(warning_count, bool) and warning_count >= 0:
        payload["warning_count"] = warning_count
    recovery = value.get("recovery")
    if isinstance(recovery, dict) and recovery.get("action") == "get_task" and recovery.get("view") == "full":
        payload["recovery"] = {"action": "get_task", "view": "full"}
    return payload or None


def serialize_generate_task(record: object, *, view: str = "summary", options: dict[str, object] | None = None) -> dict[str, object]:
    normalized_view = "full" if str(view or "").strip().lower() == "full" else "summary"
    if normalized_view == "full":
        payload = GenerateTaskDetail(
            **GenerateTaskSummary.model_validate(record).model_dump(),
            result_payload=_public_task_result_payload(getattr(record, "result_payload", None), options=options),
            result_digest=_public_task_result_digest(getattr(record, "result_digest", None)),
            provider_receipt=_public_task_provider_state(getattr(record, "provider_task", None)),
            error=project_generate_task_error(
                getattr(record, "error_info", None),
                status=getattr(record, "status", None),
            ),
            retry_count=int(getattr(record, "retry_count", 0) or 0),
            retry_of_task_id=getattr(record, "retry_of_task_id", None),
        ).model_dump(mode="json")
        if payload.get("provider_receipt") is None:
            payload.pop("provider_receipt", None)
        return payload
    return GenerateTaskSummary.model_validate(record).model_dump(mode="json")


def _get_view(options: dict[str, object], *, default: str) -> str:
    value = str(options.get("view") or default).strip().lower()
    if value not in {"summary", "full"}:
        raise ValueError("view must be summary or full")
    return value


def _task_id(params: dict[str, object], action: str) -> tuple[UUID | None, dict[str, object] | None]:
    task_id = params.get("task_id")
    if task_id in (None, ""):
        return None, _error(action, "generate_task_not_found", "task_id is required", detail={"field": "task_id"})
    try:
        return UUID(str(task_id)), None
    except (AttributeError, TypeError, ValueError):
        return None, _error(
            action,
            "generate_task_invalid_request",
            "task_id must be a valid UUID",
            detail={"field": "task_id"},
        )


async def handle_get_task(params: dict[str, object], *, context: dict[str, object]) -> dict[str, object]:
    action = "get_task"
    db, user_id, context_error = _require_storage_context(action, context)
    if context_error is not None:
        return context_error
    task_id, task_error = _task_id(params, action)
    if task_error is not None:
        return task_error
    options = _options(params)
    if bool(options.get("refresh")):
        return _error(
            action,
            "generate_task_refresh_not_supported",
            "provider refresh is not implemented for GenerateTask read-only phase",
            detail={"phase": "read_only_task_actions"},
        )
    try:
        view = _get_view(options, default="summary")
        record = await _get_task_for_user(db, task_id=task_id, user_id=user_id)
        if record is not None and bool(options.get("mark_seen")):
            _mark_seen(record)
            await db.flush()
            await db.refresh(record)
    except (ValueError, GenerateTaskStorageError) as exc:
        if isinstance(exc, GenerateTaskStorageError):
            payload = exc.to_payload()
            payload["action"] = action
            return payload
        return _error(action, "generate_task_invalid_request", str(exc))
    if record is None:
        return _error(action, "generate_task_not_found", "GenerateTask not found")
    return _success(action, {"task": serialize_generate_task(record, view=view, options=options), "view": view})


def _list_bindings(context: dict[str, object], user_id: object) -> dict[str, object]:
    return {
        "user_id": user_id,
        "session_id": _context_id(context, "session_id"),
        "ai_instance_id": _context_id(context, "ai_instance_id", "current_ai_instance_id", "current_ai_id"),
        "execution_id": _context_id(context, "execution_id", "current_execution_id"),
    }


def _filters_for_list(options: dict[str, object], *, context: dict[str, object], user_id: object) -> tuple[dict[str, object] | None, str | None, dict[str, object] | None]:
    try:
        filter_model = GenerateTaskListFilter.model_validate(options)
    except ValidationError as exc:
        return None, None, _error("list_tasks", "generate_task_invalid_request", "invalid list_tasks options", detail={"errors": exc.errors()})

    scope = normalize_generate_task_scope(filter_model.scope, session_id=_context_id(context, "session_id"))
    bindings = _list_bindings(context, user_id)
    related = filter_model.scope_mode == "related"
    # A selector addresses an exact stored scope_key. Never silently widen
    # existing calls, including calls without a bound session.
    if related and (not filter_model.scope or filter_model.selector is not None):
        return None, None, _error(
            "list_tasks", "generate_task_invalid_request",
            "scope_mode=related requires explicit scope and cannot be combined with selector",
        )
    filters: dict[str, object] = {
        "scope": None if related else scope,
        "view": filter_model.view,
        "status": [status.value for status in filter_model.status] if filter_model.status else None,
        "unseen_only": filter_model.unseen_only,
        "limit": filter_model.limit,
        "cursor": filter_model.cursor,
    }
    if scope != "user":
        field = "ai_instance_id" if scope == "ai" else f"{scope}_id"
        required_value = bindings.get(field)
        if required_value in (None, ""):
            return (
                None,
                None,
                _error(
                    "list_tasks",
                    "generate_task_missing_scope_binding",
                    f"{field} is required for scope={scope}",
                    detail={"scope": scope},
                ),
            )
        filters[field] = required_value
    if filter_model.selector:
        try:
            filters["scope_key"] = build_generate_task_scope_key(scope, selector=filter_model.selector, **bindings)
        except GenerateTaskStorageError as exc:
            payload = exc.to_payload()
            payload["action"] = "list_tasks"
            return None, None, payload
    return filters, filter_model.view, None


async def handle_list_tasks(params: dict[str, object], *, context: dict[str, object]) -> dict[str, object]:
    action = "list_tasks"
    db, user_id, context_error = _require_storage_context(action, context)
    if context_error is not None:
        return context_error
    filters, view, filter_error = _filters_for_list(_options(params), context=context, user_id=user_id)
    if filter_error is not None:
        return filter_error
    assert filters is not None
    assert view is not None
    try:
        records, has_more = await _list_tasks_for_user(
            db,
            user_id=user_id,
            filters=filters,
            limit=filters.get("limit"),
        )
    except (ValueError, GenerateTaskStorageError) as exc:
        if isinstance(exc, GenerateTaskStorageError):
            payload = exc.to_payload()
            payload["action"] = action
            return payload
        return _error(action, "generate_task_invalid_request", str(exc))
    return _success(
        action,
        {
            "tasks": [serialize_generate_task(record, view=view, options=_options(params)) for record in records],
            "count": len(records),
            "view": view,
            "scope": filters.get("scope") or _options(params).get("scope"),
            "scope_mode": "stored" if filters.get("scope") else "related",
            "has_more": has_more,
            "next_cursor": _encode_task_cursor(records[-1]) if has_more and records else None,
        },
    )


async def handle_mark_task_seen(params: dict[str, object], *, context: dict[str, object]) -> dict[str, object]:
    action = "mark_task_seen"
    db, user_id, context_error = _require_storage_context(action, context)
    if context_error is not None:
        return context_error
    task_id, task_error = _task_id(params, action)
    if task_error is not None:
        return task_error
    try:
        record = await _get_task_for_user(db, task_id=task_id, user_id=user_id)
        if record is not None:
            _mark_seen(record)
            await db.flush()
            await db.refresh(record)
    except (ValueError, GenerateTaskStorageError) as exc:
        if isinstance(exc, GenerateTaskStorageError):
            payload = exc.to_payload()
            payload["action"] = action
            return payload
        return _error(action, "generate_task_invalid_request", str(exc))
    if record is None:
        return _error(action, "generate_task_not_found", "GenerateTask not found")
    return _success(action, {"task": serialize_generate_task(record, view="summary", options=_options(params)), "view": "summary"})


async def handle_wait_task(params: dict[str, object], *, context: dict[str, object]) -> dict[str, object]:
    action = "wait_task"
    db, user_id, context_error = _require_storage_context(action, context)
    if context_error is not None:
        return context_error
    task_id, task_error = _task_id(params, action)
    if task_error is not None:
        return task_error
    try:
        options = GenerateTaskWaitOptions.model_validate(_options(params))
        from kait_os_main.core.generate_direct.task_runner import wait_for_generate_task_state

        record = await wait_for_generate_task_state(
            db,
            task_id=str(task_id),
            user_id=user_id,
            timeout_seconds=options.timeout_seconds,
            poll_interval_seconds=options.poll_interval_seconds,
        )
        if record is not None and options.mark_seen:
            _mark_seen(record)
            await db.flush()
            await db.refresh(record)
    except ValidationError as exc:
        return _error(action, "generate_task_invalid_request", "invalid wait_task options", detail={"errors": exc.errors()})
    except (ValueError, GenerateTaskStorageError) as exc:
        if isinstance(exc, GenerateTaskStorageError):
            payload = exc.to_payload()
            payload["action"] = action
            return payload
        return _error(action, "generate_task_invalid_request", str(exc))
    if record is None:
        return _error(action, "generate_task_not_found", "GenerateTask not found")
    terminal = is_generate_task_terminal(record.status)
    return _success(
        action,
        {
            "task": serialize_generate_task(record, view="full" if terminal else "summary", options=_options(params)),
            "view": "full" if terminal else "summary",
            "wait_completed": terminal,
            "background_continues": not terminal,
        },
        summary="Generate task reached a terminal state" if terminal else "Generate task is still running",
    )


def _provider_cancel_wake_required(record: GenerateTask) -> bool:
    if str(getattr(record, "status", "") or "").strip() != "cancel_requested":
        return False
    route_snapshot = record.route_snapshot if isinstance(record.route_snapshot, dict) else {}
    task_runtime = route_snapshot.get("task_runtime")
    return isinstance(task_runtime, dict) and task_runtime.get("durability") == "provider_task_resumable"


async def handle_cancel_task(params: dict[str, object], *, context: dict[str, object]) -> dict[str, object]:
    action = "cancel_task"
    db, user_id, context_error = _require_storage_context(action, context)
    if context_error is not None:
        return context_error
    task_id, task_error = _task_id(params, action)
    if task_error is not None:
        return task_error
    options = _options(params)
    reason = str(options.get("reason") or "user_requested")
    try:
        existing = await _get_task_for_user(db, task_id=task_id, user_id=user_id)
        if existing is not None and is_generate_task_terminal(existing.status):
            return _error(
                action,
                "generate_task_invalid_transition",
                "Terminal GenerateTasks cannot be cancelled",
                detail={"current_status": existing.status},
            )
        from kait_os_main.crud.user.crud_generate_tasks import request_generate_task_cancel

        record = await request_generate_task_cancel(db, task_id=task_id, user_id=user_id, reason=reason)
        if record is not None:
            await db.commit()
            remote_cancel_scheduled = _provider_cancel_wake_required(record)
            if remote_cancel_scheduled:
                from kait_os_main.core.generate_direct.task_backend import enqueue_generate_task

                try:
                    await enqueue_generate_task(str(record.task_id))
                except Exception as exc:
                    return _error(
                        action,
                        "generate_task_cancel_wake_unavailable",
                        "Cancellation was recorded, but the provider cancellation worker could not be scheduled",
                        retryable=True,
                        detail={
                            "task_id": str(record.task_id),
                            "cancel_requested": True,
                            "remote_cancel_scheduled": False,
                            "reason": str(exc) or exc.__class__.__name__,
                        },
                    )
    except (ValueError, GenerateTaskStorageError) as exc:
        if isinstance(exc, GenerateTaskStorageError):
            payload = exc.to_payload()
            payload["action"] = action
            return payload
        return _error(action, "generate_task_invalid_request", str(exc))
    if record is None:
        return _error(action, "generate_task_not_found", "GenerateTask not found")
    data: dict[str, object] = {
        "task": serialize_generate_task(record, view="summary", options=_options(params)),
        "view": "summary",
    }
    if _provider_cancel_wake_required(record):
        route_snapshot = record.route_snapshot if isinstance(record.route_snapshot, dict) else {}
        task_runtime = route_snapshot.get("task_runtime") if isinstance(route_snapshot.get("task_runtime"), dict) else {}
        cancellation_policy = str(task_runtime.get("cancellation_policy") or "remote").strip().lower()
        data["remote_cancel_scheduled"] = cancellation_policy != "local_only"
        if cancellation_policy == "local_only":
            data["local_cancel_scheduled"] = True
            data["remote_cancelled"] = False
            data["remote_continues"] = True
    return _success(action, data)


def _retry_resolved_snapshot(record: GenerateTask) -> dict[str, object]:
    return {
        "session_id": record.session_id,
        "ai_instance_id": record.ai_instance_id,
        "execution_id": record.execution_id,
        "scope": record.scope,
        "selected_engine_id": record.selected_engine_id,
        "route_id": record.route_id,
        "target_type": record.target_type,
        "target_ref": record.target_ref,
        "dependency_manual_name": record.dependency_manual_name,
        "binding_snapshot": record.binding_snapshot or {},
        "route_snapshot": record.route_snapshot or {},
        "mapped_args_snapshot": record.mapped_args_snapshot or {},
    }


def _apply_retry_runtime_options(request_payload: dict[str, object], options: dict[str, object]) -> dict[str, object]:
    request_copy = dict(request_payload or {})
    request_options = dict(request_copy.get("options") or {})
    runtime = dict(request_options.get("runtime") or {})
    for key in ("execution_mode", "wait_timeout_seconds", "poll_interval_seconds", "idempotency_key"):
        if key in options and options[key] not in (None, ""):
            runtime[key] = options[key]
    if runtime:
        request_options["runtime"] = runtime
    request_copy["options"] = request_options
    return request_copy


def _retry_provider_task_state(record: GenerateTask) -> dict[str, object]:
    """Carry a provider key only for an explicitly ambiguous, identical XBRUSH submit retry."""

    route_snapshot = record.route_snapshot if isinstance(record.route_snapshot, dict) else {}
    runtime = route_snapshot.get("task_runtime") if isinstance(route_snapshot.get("task_runtime"), dict) else {}
    if str(runtime.get("argument_adapter") or "").strip().lower() != "xbrush":
        return {}
    error_info = record.error_info if isinstance(record.error_info, dict) else {}
    detail = error_info.get("detail") if isinstance(error_info.get("detail"), dict) else {}
    if detail.get("provider_submit_ambiguous") is not True or detail.get("provider_idempotency_reusable") is not True:
        return {}
    provider_task = record.provider_task if isinstance(record.provider_task, dict) else {}
    if any(str(provider_task.get(key) or "").strip() for key in ("provider_task_id", "task_id", "id")):
        return {}
    idempotency_key = str(provider_task.get("idempotency_key") or "").strip()
    submit_fingerprint = str(provider_task.get("submit_fingerprint") or "").strip()
    if not idempotency_key or not submit_fingerprint:
        raise GenerateTaskStorageError(
            code="generate_task_retry_reconciliation_required",
            message="XBRUSH retry is blocked because the ambiguous provider submit cannot be reconciled safely",
            retryable=False,
            detail={
                "task_id": str(record.task_id),
                "duplicate_charge_risk": True,
                "missing": [
                    key
                    for key, value in (
                        ("provider_task.idempotency_key", idempotency_key),
                        ("provider_task.submit_fingerprint", submit_fingerprint),
                    )
                    if not value
                ],
            },
        )
    inherited: dict[str, object] = {
        "provider": str(provider_task.get("provider") or runtime.get("provider") or "xbrush").strip() or "xbrush",
        "idempotency_key": idempotency_key,
        "submit_fingerprint": submit_fingerprint,
        "idempotency_inherited_from_task_id": str(record.task_id),
    }
    for key in (
        "create_dependency_manual_name",
        "get_dependency_manual_name",
        "cancel_dependency_manual_name",
        "cancellation_policy",
    ):
        value = provider_task.get(key)
        if value not in (None, ""):
            inherited[key] = value
    return inherited


async def handle_retry_task(params: dict[str, object], *, context: dict[str, object]) -> dict[str, object]:
    action = "retry_task"
    db, user_id, context_error = _require_storage_context(action, context)
    if context_error is not None:
        return context_error
    task_id, task_error = _task_id(params, action)
    if task_error is not None:
        return task_error
    try:
        old = await _get_task_for_user(db, task_id=task_id, user_id=user_id)
        if old is None:
            return _error(action, "generate_task_not_found", "GenerateTask not found")
        if not is_generate_task_terminal(old.status):
            return _error(
                action,
                "generate_task_invalid_transition",
                "Only terminal GenerateTasks can be retried",
                detail={"current_status": old.status},
            )
        if old.status == "completed":
            return _error(
                action,
                "generate_task_invalid_transition",
                "Completed GenerateTasks cannot be retried; start a new run explicitly",
                detail={"current_status": old.status, "cost_bearing_reexecution": True},
            )
        route_runtime = (old.route_snapshot or {}).get("task_runtime") if isinstance(old.route_snapshot, dict) else None
        if not isinstance(route_runtime, dict) or route_runtime.get("durability") in (None, "", "sync_only"):
            return _error(
                action,
                "generate_task_route_not_supported",
                "GenerateTask retry requires a route with task_runtime support",
                detail={"route_id": old.route_id},
            )

        from kait_os_main.core.generate_direct.task_backend import enqueue_generate_task
        from kait_os_main.crud.user.crud_generate_tasks import (
            create_generate_task,
            get_generate_task_by_idempotency_key,
            update_generate_task_status,
        )

        from .task_admission import verify_queued_generation

        verify_queued_generation(old, check_policy=False)
        inherited_provider_task = _retry_provider_task_state(old)
        retry_request = _apply_retry_runtime_options(dict(old.request_payload or {}), _options(params))
        retry_request_options = dict(retry_request.get("options") or {})
        retry_runtime = dict(retry_request_options.get("runtime") or {})
        retry_runtime.pop("idempotency_key", None)
        explicit_retry_key = str(_options(params).get("idempotency_key") or "").strip()
        if explicit_retry_key:
            existing_retry = await get_generate_task_by_idempotency_key(
                db,
                user_id=user_id,
                idempotency_key=explicit_retry_key,
            )
            if existing_retry is not None:
                if existing_retry.task_id == old.task_id or existing_retry.retry_of_task_id != old.task_id:
                    return _error(
                        action,
                        "generate_task_retry_idempotency_conflict",
                        "Retry idempotency key is already owned by another GenerateTask",
                        detail={"task_id": str(existing_retry.task_id)},
                    )
                return _success(
                    action,
                    {
                        "task": serialize_generate_task(existing_retry, view="summary"),
                        "view": "summary",
                        "idempotent_replay": True,
                    },
                    summary="generate retry_task idempotency replay",
                )
        if explicit_retry_key:
            retry_runtime["idempotency_key"] = explicit_retry_key
        if retry_runtime:
            retry_request_options["runtime"] = retry_runtime
        else:
            retry_request_options.pop("runtime", None)
        retry_request["options"] = retry_request_options
        retry_record = await create_generate_task(
            db,
            user_id=user_id,
            request=retry_request,
            resolved_snapshot=_retry_resolved_snapshot(old),
            source_snapshot=old.source_snapshot or [],
        )
        reused_retry_child = bool(
            explicit_retry_key
            and retry_record.idempotency_key == explicit_retry_key
            and retry_record.retry_of_task_id == old.task_id
        )

        if retry_record.task_id == old.task_id:
            return _error(
                action,
                "generate_task_retry_idempotency_conflict",
                "Retry resolved to the source GenerateTask instead of a distinct child",
                detail={"task_id": str(old.task_id)},
            )
        if not reused_retry_child:
            retry_record.retry_of_task_id = old.task_id
            retry_record.retry_count = int(old.retry_count or 0) + 1
            if inherited_provider_task:
                retry_record.provider_task = dict(inherited_provider_task)
            await db.flush()
        await db.commit()
        if reused_retry_child:
            return _success(
                action,
                {"task": serialize_generate_task(retry_record, view="summary"), "view": "summary", "idempotent_replay": True},
                summary="Generate retry child already exists.",
            )
        try:
            await enqueue_generate_task(str(retry_record.task_id))
            queued = await update_generate_task_status(
                db,
                task_id=retry_record.task_id,
                expected_statuses={"accepted"},
                status="queued",
            )
            if queued is not None:
                retry_record = queued
            await db.commit()
        except Exception as exc:
            await db.rollback()
            await update_generate_task_status(
                db,
                task_id=retry_record.task_id,
                status="failed",
                patch={"error_info": {"code": "generate_task_queue_unavailable", "message": str(exc)}},
            )
            await db.commit()
            if isinstance(exc, GenerateTaskStorageError):
                payload = exc.to_payload()
                payload["action"] = action
                payload.setdefault("detail", {})["task_id"] = str(retry_record.task_id)
                return payload
            return _error(action, "generate_task_queue_unavailable", str(exc), detail={"task_id": str(retry_record.task_id)})
    except (ValueError, GenerateTaskStorageError) as exc:
        if isinstance(exc, GenerateTaskStorageError):
            payload = exc.to_payload()
            payload["action"] = action
            return payload
        return _error(action, "generate_task_invalid_request", str(exc))
    return _success(action, {"task": serialize_generate_task(retry_record, view="summary"), "view": "summary"})
