from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping, Sequence
from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import JSON, and_, case, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from kait_os_main.core.generate_direct.task_contracts import (
    GENERATE_TASK_ACTIVE_STATUSES,
    GENERATE_TASK_STATUSES,
    GENERATE_TASK_TERMINAL_STATUSES,
    GenerateTaskStorageError,
    build_generate_task_scope_key,
    can_transition_generate_task_status,
    is_generate_task_terminal,
    normalize_generate_task_idempotency_key,
    normalize_generate_task_scope,
    normalize_generate_task_status,
    require_allowed_statuses,
    validate_generate_task_transition,
)
from kait_os_main.db_models.generate_task import GenerateTask
from kait_os_main.utils.datetime_utils import get_utc_now
from kait_os_main.utils.json_utils import clone_json_value, to_json_compatible

logger = logging.getLogger(__name__)

# Routing identity describes WHICH engine/route a call targets, not how the provider
# should behave. It is selected by the binding set, so it is never a request option.
ROUTING_IDENTITY_KEYS = frozenset({"engine_id", "route_id", "target_ref"})

_JSON_FIELDS = {
    "binding_snapshot",
    "route_snapshot",
    "request_payload",
    "source_snapshot",
    "mapped_args_snapshot",
    "provider_task",
    "last_provider_payload",
    "result_payload",
    "result_digest",
    "error_info",
}

_PATCHABLE_FIELDS = {
    "status_reason",
    "binding_snapshot",
    "route_snapshot",
    "provider_task",
    "provider_status",
    "provider_attempts",
    "last_provider_payload",
    "result_payload",
    "result_digest",
    "error_info",
    "lease_owner",
    "lease_expires_at",
    "cancel_requested_at",
    "retry_count",
    "retry_of_task_id",
    "queued_at",
    "started_at",
    "submitted_at",
    "materializing_at",
    "last_checked_at",
    "completed_at",
    "delivered_at",
    "result_seen_at",
    "expires_at",
}


def _as_mapping(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, Mapping):
        return dict(value)
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        dumped = model_dump(by_alias=True)
        return dict(dumped) if isinstance(dumped, Mapping) else {}
    return {}


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return clone_json_value(value)
    if isinstance(value, tuple):
        return [clone_json_value(item) for item in value]
    return [clone_json_value(value)]


def _json_dict(value: Any) -> dict[str, Any]:
    compatible = to_json_compatible(value)
    return dict(compatible) if isinstance(compatible, Mapping) else {}


def _json_list(value: Any) -> list[Any]:
    compatible = to_json_compatible(value)
    if isinstance(compatible, list):
        return compatible
    if compatible is None:
        return []
    return [compatible]


def _coerce_uuid(value: Any) -> UUID | None:
    if value is None or value == "":
        return None
    if isinstance(value, UUID):
        return value
    return UUID(str(value))


def _coerce_required_uuid(value: Any, *, field_name: str) -> UUID:
    parsed = _coerce_uuid(value)
    if parsed is None:
        raise ValueError(f"{field_name} is required")
    return parsed


def _extract_runtime_options(request_data: Mapping[str, Any]) -> dict[str, Any]:
    options = request_data.get("options")
    if not isinstance(options, Mapping):
        return {}
    runtime = options.get("runtime")
    if isinstance(runtime, Mapping):
        return dict(runtime)
    return {}


def _extract_idempotency_key(request_data: Mapping[str, Any], explicit_key: Any = None) -> str | None:
    runtime = _extract_runtime_options(request_data)
    return normalize_generate_task_idempotency_key(
        explicit_key
        if explicit_key is not None
        else runtime.get("idempotency_key") or request_data.get("idempotency_key")
    )


def _derive_transform(request_data: Mapping[str, Any], resolved_snapshot: Mapping[str, Any]) -> tuple[str, str, str]:
    from_modality = str(
        request_data.get("from")
        or request_data.get("from_modality")
        or resolved_snapshot.get("from")
        or resolved_snapshot.get("from_modality")
        or ""
    ).strip().upper()
    to_modality = str(
        request_data.get("to")
        or request_data.get("to_modality")
        or resolved_snapshot.get("to")
        or resolved_snapshot.get("to_modality")
        or ""
    ).strip().upper()
    if not from_modality or not to_modality:
        raise ValueError("GenerateTask request requires from/to modality")
    transform = str(request_data.get("transform") or resolved_snapshot.get("transform") or f"{from_modality}->{to_modality}").strip().upper()
    return from_modality, to_modality, transform


def _sanitize_request_payload(request_data: Mapping[str, Any]) -> dict[str, Any]:
    sanitized = _json_dict(request_data)
    sanitized.pop("user_id", None)
    sanitized.pop("owner_user_id", None)
    # Routing identity is never a request option. The engine is chosen by the
    # binding set, so a caller-supplied engine_id/route_id/target_ref is always a
    # stale routing hint, never a provider setting. Observed leaks (2026-11-24 ..
    # 2026-12-09, 5 tasks, 2 processors, values flux2_flex / nanobanana /
    # fal_nano_banana_2) were written by the model into options because the tool
    # schema described options only as "provider options". Drop them at the single
    # GenerateTask write path so no surface can persist or replay them.
    options = sanitized.get("options")
    if isinstance(options, Mapping):
        cleaned = {k: v for k, v in options.items() if k not in ROUTING_IDENTITY_KEYS}
        if cleaned:
            sanitized["options"] = cleaned
        else:
            sanitized.pop("options", None)
    return sanitized


def _build_scope_values(
    *,
    user_id: UUID,
    request_data: Mapping[str, Any],
    resolved_snapshot: Mapping[str, Any],
) -> tuple[str, str, UUID | None, UUID | None, UUID | None]:
    session_id = _coerce_uuid(resolved_snapshot.get("session_id") or request_data.get("session_id"))
    ai_instance_id = _coerce_uuid(
        resolved_snapshot.get("ai_instance_id") or request_data.get("ai_instance_id") or request_data.get("current_ai_id")
    )
    execution_id = _coerce_uuid(
        resolved_snapshot.get("execution_id") or request_data.get("execution_id") or request_data.get("current_execution_id")
    )
    scope = normalize_generate_task_scope(request_data.get("scope") or resolved_snapshot.get("scope"), session_id=session_id)
    selector = request_data.get("selector") or resolved_snapshot.get("selector")
    scope_key = build_generate_task_scope_key(
        scope,
        user_id=user_id,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        execution_id=execution_id,
        selector=selector,
    )
    return scope, scope_key, session_id, ai_instance_id, execution_id


def _get_snapshot_value(resolved_snapshot: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in resolved_snapshot:
            return resolved_snapshot[key]
    return None


async def create_generate_task(
    db: AsyncSession,
    *,
    user_id: UUID | str,
    request: Mapping[str, Any] | Any,
    resolved_snapshot: Mapping[str, Any] | Any | None,
    source_snapshot: Sequence[Any] | Any | None,
    idempotency_key: str | None = None,
) -> GenerateTask:
    user_uuid = _coerce_required_uuid(user_id, field_name="user_id")
    request_data = _as_mapping(request)
    resolved_data = _as_mapping(resolved_snapshot)
    normalized_idempotency_key = _extract_idempotency_key(request_data, idempotency_key)

    if normalized_idempotency_key:
        existing = await get_generate_task_by_idempotency_key(
            db,
            user_id=user_uuid,
            idempotency_key=normalized_idempotency_key,
        )
        if existing is not None:
            return existing

    from_modality, to_modality, transform = _derive_transform(request_data, resolved_data)
    scope, scope_key, session_id, ai_instance_id, execution_id = _build_scope_values(
        user_id=user_uuid,
        request_data=request_data,
        resolved_snapshot=resolved_data,
    )

    route_snapshot_value = _get_snapshot_value(resolved_data, "route_snapshot", "route")
    binding_snapshot_value = _get_snapshot_value(resolved_data, "binding_snapshot", "binding")
    mapped_args_value = _get_snapshot_value(resolved_data, "mapped_args_snapshot", "mapped_args", "dependency_args")
    route_snapshot_value = _json_dict(route_snapshot_value)
    env_alias_overrides = _json_dict(_get_snapshot_value(resolved_data, "env_key_alias_overrides", "_env_key_alias_overrides"))
    if env_alias_overrides:
        route_snapshot_value["env_key_alias_overrides"] = env_alias_overrides

    record = GenerateTask(
        user_id=user_uuid,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        execution_id=execution_id,
        scope=scope,
        scope_key=scope_key,
        idempotency_key=normalized_idempotency_key,
        status="accepted",
        from_modality=from_modality,
        to_modality=to_modality,
        transform=transform,
        binding_set_ref=request_data.get("binding_set") or resolved_data.get("binding_set_ref"),
        binding_snapshot=_json_dict(binding_snapshot_value),
        selected_engine_id=_get_snapshot_value(resolved_data, "selected_engine_id", "engine_id"),
        route_id=_get_snapshot_value(resolved_data, "route_id"),
        target_type=_get_snapshot_value(resolved_data, "target_type"),
        target_ref=_get_snapshot_value(resolved_data, "target_ref"),
        dependency_manual_name=_get_snapshot_value(resolved_data, "dependency_manual_name", "manual_name"),
        route_snapshot=route_snapshot_value,
        request_payload=_sanitize_request_payload(request_data),
        source_snapshot=_json_list(source_snapshot),
        mapped_args_snapshot=_json_dict(mapped_args_value),
        provider_task={},
        provider_attempts=0,
    )
    from kait_os_main.core.generate_direct.task_admission import bind_queued_generation

    bind_queued_generation(record)
    db.add(record)
    try:
        await db.flush()
        await db.refresh(record)
    except IntegrityError as exc:
        if normalized_idempotency_key:
            raise GenerateTaskStorageError(
                code="generate_task_write_conflict",
                message="GenerateTask idempotency key was claimed concurrently",
                retryable=True,
                retry_after_ms=250,
                detail={"idempotency_key": normalized_idempotency_key},
            ) from exc
        raise
    return record


async def get_generate_task_by_idempotency_key(
    db: AsyncSession,
    *,
    user_id: UUID | str,
    idempotency_key: str,
) -> GenerateTask | None:
    normalized_idempotency_key = normalize_generate_task_idempotency_key(idempotency_key)
    if not normalized_idempotency_key:
        return None
    user_uuid = _coerce_required_uuid(user_id, field_name="user_id")
    result = await db.execute(
        select(GenerateTask)
        .where(and_(GenerateTask.user_id == user_uuid, GenerateTask.idempotency_key == normalized_idempotency_key))
        .execution_options(populate_existing=True)
    )
    return result.scalar_one_or_none()


async def get_generate_task_for_user(
    db: AsyncSession,
    *,
    task_id: UUID | str,
    user_id: UUID | str,
) -> GenerateTask | None:
    task_uuid = _coerce_required_uuid(task_id, field_name="task_id")
    user_uuid = _coerce_required_uuid(user_id, field_name="user_id")
    result = await db.execute(
        select(GenerateTask)
        .where(and_(GenerateTask.task_id == task_uuid, GenerateTask.user_id == user_uuid))
        .execution_options(populate_existing=True)
    )
    return result.scalar_one_or_none()


async def get_session_generate_activity(
    db: AsyncSession, *, user_id: UUID, session_id: UUID, task_ids: Sequence[UUID],
) -> dict[str, str]:
    """Resolve only ACKs shown in this session. No payload, read marker or recovery side effects."""
    rows = await db.execute(
        select(GenerateTask.task_id, GenerateTask.status).where(
            GenerateTask.user_id == user_id, GenerateTask.session_id == session_id,
            GenerateTask.task_id.in_(task_ids),
        )
    )
    return {
        str(tid): "terminal" if status in GENERATE_TASK_TERMINAL_STATUSES else "active"
        for tid, status in rows
        if status in GENERATE_TASK_ACTIVE_STATUSES or status in GENERATE_TASK_TERMINAL_STATUSES
    }


async def list_generate_tasks_for_user(
    db: AsyncSession,
    *,
    user_id: UUID | str,
    filters: Mapping[str, Any] | Any | None = None,
    limit: int | None = None,
    cursor: Any = None,
) -> list[GenerateTask]:
    user_uuid = _coerce_required_uuid(user_id, field_name="user_id")
    filter_data = _as_mapping(filters)
    requested_limit = limit or int(filter_data.get("limit") or 20)
    bounded_limit = max(1, min(int(requested_limit), 100))

    stmt = select(GenerateTask).where(GenerateTask.user_id == user_uuid)
    statuses = filter_data.get("status")
    if statuses:
        if isinstance(statuses, str):
            normalized_statuses = [normalize_generate_task_status(statuses)]
        else:
            normalized_statuses = [normalize_generate_task_status(getattr(status, "value", status)) for status in statuses]
        stmt = stmt.where(GenerateTask.status.in_(normalized_statuses))

    scope = filter_data.get("scope")
    if scope:
        stmt = stmt.where(GenerateTask.scope == normalize_generate_task_scope(scope))

    scope_key = filter_data.get("scope_key")
    if scope_key:
        stmt = stmt.where(GenerateTask.scope_key == str(scope_key))

    session_id = _coerce_uuid(filter_data.get("session_id"))
    if session_id:
        stmt = stmt.where(GenerateTask.session_id == session_id)

    ai_instance_id = _coerce_uuid(filter_data.get("ai_instance_id"))
    if ai_instance_id:
        stmt = stmt.where(GenerateTask.ai_instance_id == ai_instance_id)

    execution_id = _coerce_uuid(filter_data.get("execution_id"))
    if execution_id:
        stmt = stmt.where(GenerateTask.execution_id == execution_id)

    if bool(filter_data.get("unseen_only")):
        stmt = stmt.where(and_(GenerateTask.status.in_(tuple(GENERATE_TASK_TERMINAL_STATUSES)), GenerateTask.result_seen_at.is_(None)))

    if cursor:
        # Cursor V1 is a created_at upper-bound ISO/datetime value; task actions can
        # later replace this with an opaque token without changing storage owner.
        stmt = stmt.where(GenerateTask.created_at < cursor)

    stmt = stmt.order_by(GenerateTask.created_at.desc(), GenerateTask.task_id.desc()).limit(bounded_limit)
    result = await db.execute(stmt.execution_options(populate_existing=True))
    return list(result.scalars().all())


def _apply_patch(record: GenerateTask, patch: Mapping[str, Any] | None) -> None:
    if not patch:
        return
    for key, value in patch.items():
        if key not in _PATCHABLE_FIELDS:
            continue
        if key in _JSON_FIELDS:
            value = to_json_compatible(value)
        setattr(record, key, value)
        if key in _JSON_FIELDS:
            flag_modified(record, key)


def _apply_status_timestamp(record: GenerateTask, status: str) -> None:
    now = get_utc_now()
    if status == "queued" and record.queued_at is None:
        record.queued_at = now
    elif status == "running" and record.started_at is None:
        record.started_at = now
    elif status == "submitted" and record.submitted_at is None:
        record.submitted_at = now
    elif status == "materializing" and record.materializing_at is None:
        record.materializing_at = now
    elif status in GENERATE_TASK_TERMINAL_STATUSES and record.completed_at is None:
        record.completed_at = now


def _status_update_values(normalized_status: str, patch: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Version, completion time and terminal delivery cursor are one write."""
    transition_at = get_utc_now()
    values: dict[str, Any] = {
        "status": normalized_status,
        "status_version": case(
            (GenerateTask.status != normalized_status, GenerateTask.status_version + 1),
            else_=GenerateTask.status_version,
        ),
    }
    if normalized_status in GENERATE_TASK_TERMINAL_STATUSES:
        notification_required = and_(
            ~GenerateTask.status.in_(tuple(GENERATE_TASK_TERMINAL_STATUSES)),
            GenerateTask.execution_id.is_not(None),
            GenerateTask.terminal_notification_state == "not_required",
        )
        values.update(
            terminal_notification_state=case(
                (notification_required, "pending"),
                else_=GenerateTask.terminal_notification_state,
            ),
            terminal_notification_next_attempt_at=case(
                (notification_required, transition_at),
                else_=GenerateTask.terminal_notification_next_attempt_at,
            ),
            terminal_notification_last_error=case(
                (notification_required, None),
                else_=GenerateTask.terminal_notification_last_error,
            ),
            terminal_notification_claim_token=case(
                (notification_required, None),
                else_=GenerateTask.terminal_notification_claim_token,
            ),
        )
    timestamp_field = {
        "queued": "queued_at",
        "running": "started_at",
        "submitted": "submitted_at",
        "materializing": "materializing_at",
        **{terminal_status: "completed_at" for terminal_status in GENERATE_TASK_TERMINAL_STATUSES},
    }.get(normalized_status)
    if timestamp_field is not None:
        timestamp_column = getattr(GenerateTask, timestamp_field)
        values[timestamp_field] = case(
            (timestamp_column.is_(None), transition_at),
            else_=timestamp_column,
        )
    for key, value in (patch or {}).items():
        if key not in _PATCHABLE_FIELDS:
            continue
        values[key] = to_json_compatible(value) if key in _JSON_FIELDS else value

    return values


async def update_generate_task_status(
    db: AsyncSession,
    *,
    task_id: UUID | str,
    expected_statuses: Iterable[str] | None = None,
    status: str,
    patch: Mapping[str, Any] | None = None,
) -> GenerateTask | None:
    task_uuid = _coerce_required_uuid(task_id, field_name="task_id")
    normalized_status = normalize_generate_task_status(status)
    expected = require_allowed_statuses(expected_statuses)
    candidate_statuses = tuple(
        current
        for current in (expected or GENERATE_TASK_STATUSES)
        if can_transition_generate_task_status(current, normalized_status)
    )
    if not candidate_statuses:
        current_result = await db.execute(select(GenerateTask.status).where(GenerateTask.task_id == task_uuid))
        current_status = current_result.scalar_one_or_none()
        if current_status is None:
            return None
        if expected is not None and current_status not in expected:
            return None
        validate_generate_task_transition(current_status, normalized_status)
        return None

    update_stmt = (
        update(GenerateTask)
        .where(GenerateTask.task_id == task_uuid, GenerateTask.status.in_(candidate_statuses))
        .values(**_status_update_values(normalized_status, patch))
        .returning(GenerateTask.task_id)
        .execution_options(synchronize_session=False)
    )
    updated_task_id = (await db.execute(update_stmt)).scalar_one_or_none()
    if updated_task_id is None:
        current_result = await db.execute(select(GenerateTask.status).where(GenerateTask.task_id == task_uuid))
        current_status = current_result.scalar_one_or_none()
        if current_status is None or (expected is not None and current_status not in expected):
            return None
        validate_generate_task_transition(current_status, normalized_status)
        return None

    result = await db.execute(
        select(GenerateTask)
        .where(GenerateTask.task_id == updated_task_id)
        .execution_options(populate_existing=True)
    )
    return result.scalar_one()


async def mark_generate_task_seen(
    db: AsyncSession,
    *,
    task_id: UUID | str,
    user_id: UUID | str,
    terminal_only: bool = True,
) -> GenerateTask | None:
    record = await get_generate_task_for_user(db, task_id=task_id, user_id=user_id)
    if record is None:
        return None
    now = get_utc_now()
    record.last_checked_at = now
    if is_generate_task_terminal(record.status):
        record.result_seen_at = now
    elif not terminal_only:
        record.result_seen_at = now
    await db.flush()
    await db.refresh(record)
    return record


async def request_generate_task_cancel(
    db: AsyncSession,
    *,
    task_id: UUID | str,
    user_id: UUID | str,
    reason: str | None = None,
) -> GenerateTask | None:
    record = await get_generate_task_for_user(db, task_id=task_id, user_id=user_id)
    if record is None:
        return None
    if is_generate_task_terminal(record.status):
        return record
    now = get_utc_now()
    next_status = "cancelled" if record.status in {"accepted", "queued"} else "cancel_requested"
    validate_generate_task_transition(record.status, next_status)
    record.status = next_status
    record.status_version = int(record.status_version or 0) + 1
    record.cancel_requested_at = now
    record.status_reason = str(reason or "user_requested")[:120]
    if next_status == "cancelled" and record.completed_at is None:
        record.completed_at = now
    await db.flush()
    await db.refresh(record)
    return record


async def settle_expired_generate_cancellations(
    db: AsyncSession, *, lease_ttl_seconds: int, limit: int = 25,
) -> list[UUID]:
    """Close abandoned local cancellations, never poll, cancel or resubmit a provider job."""
    task = GenerateTask
    now = get_utc_now()
    cutoff = now - timedelta(seconds=max(1, int(lease_ttl_seconds)))
    validate_generate_task_transition("cancel_requested", "cancelled")
    # A missing deadline on a named owner is ambiguous, not proof of expiry.
    # Without an owner or deadline allow a full lease window after the request.
    eligible = and_(
        task.status == "cancel_requested",
        task.cancel_requested_at.is_not(None),
        task.completed_at.is_(None),
        task.route_snapshot["task_runtime"]["durability"].as_string() == "background_only",
        task.submitted_at.is_(None), task.provider_status.is_(None), task.provider_attempts == 0,
        or_(task.provider_task.is_(None), task.provider_task == JSON.NULL, task.provider_task == {}),
        or_(task.result_payload.is_(None), task.result_payload == JSON.NULL),
        or_(task.result_digest.is_(None), task.result_digest == JSON.NULL),
        or_(
            task.lease_expires_at <= now,
            and_(task.lease_owner.is_(None), task.lease_expires_at.is_(None), task.cancel_requested_at <= cutoff),
        ),
    )
    # Filter before LIMIT and recheck at UPDATE: a renewed lease must win even
    # if another worker selected this row just before the renewal committed.
    candidates = (
        select(task.task_id).where(eligible)
        .order_by(task.cancel_requested_at, task.task_id)
        .limit(max(1, min(int(limit), 100)))
        .with_for_update(skip_locked=True)
    )
    stmt = (
        update(task).where(task.task_id.in_(candidates), eligible)
        .values(**_status_update_values("cancelled", {"lease_owner": None, "lease_expires_at": None}))
        .returning(task.task_id).execution_options(synchronize_session=False)
    )
    return list((await db.execute(stmt)).scalars())


async def claim_generate_task_lease(
    db: AsyncSession,
    *,
    task_id: UUID | str,
    lease_owner: str,
    lease_ttl_seconds: int,
) -> GenerateTask | None:
    task_uuid = _coerce_required_uuid(task_id, field_name="task_id")
    owner = str(lease_owner or "").strip()
    if not owner:
        raise ValueError("lease_owner is required")
    now = get_utc_now()
    # A stale ORM instance must not reacquire a terminal task or steal a lease
    # renewed since the read. Decide eligibility in the same write as the claim.
    result = await db.execute(
        update(GenerateTask)
        .where(
            GenerateTask.task_id == task_uuid,
            GenerateTask.status.in_(tuple(GENERATE_TASK_ACTIVE_STATUSES)),
            or_(
                GenerateTask.lease_owner.is_(None), GenerateTask.lease_owner == "",
                GenerateTask.lease_owner == owner, GenerateTask.lease_expires_at <= now,
            ),
        )
        .values(lease_owner=owner, lease_expires_at=now + timedelta(seconds=max(1, int(lease_ttl_seconds))))
        .returning(GenerateTask)
        .execution_options(synchronize_session=False, populate_existing=True)
    )
    return result.scalar_one_or_none()


async def renew_generate_task_lease(
    db: AsyncSession,
    *,
    task_id: UUID | str,
    lease_owner: str,
    lease_ttl_seconds: int,
) -> bool:
    task_uuid = _coerce_required_uuid(task_id, field_name="task_id")
    owner = str(lease_owner or "").strip()
    if not owner:
        raise ValueError("lease_owner is required")
    result = await db.execute(
        update(GenerateTask)
        .where(
            GenerateTask.task_id == task_uuid,
            GenerateTask.lease_owner == owner,
            ~GenerateTask.status.in_(tuple(GENERATE_TASK_TERMINAL_STATUSES)),
        )
        .values(lease_expires_at=get_utc_now() + timedelta(seconds=max(1, int(lease_ttl_seconds))))
        .execution_options(synchronize_session=False)
    )
    return int(result.rowcount or 0) == 1


async def claim_stale_provider_waiting_tasks(
    db: AsyncSession,
    *,
    lease_owner: str,
    stale_after_seconds: int,
    lease_ttl_seconds: int,
    limit: int = 25,
) -> list[GenerateTask]:
    """Atomically claim a bounded set of stale resumable provider tasks for re-enqueue."""

    owner = str(lease_owner or "").strip()
    if not owner:
        raise ValueError("lease_owner is required")
    now = get_utc_now()
    stale_before = now - timedelta(seconds=max(1, int(stale_after_seconds)))
    bounded_limit = max(1, min(int(limit), 100))
    candidate_stmt = (
        select(GenerateTask.task_id)
        .where(
            and_(
                GenerateTask.status == "provider_waiting",
                GenerateTask.provider_task.is_not(None),
                GenerateTask.updated_at <= stale_before,
                or_(GenerateTask.lease_owner.is_(None), GenerateTask.lease_expires_at.is_(None), GenerateTask.lease_expires_at <= now),
            )
        )
        .order_by(GenerateTask.updated_at.asc(), GenerateTask.task_id.asc())
        .limit(bounded_limit)
    )
    candidate_ids = list((await db.execute(candidate_stmt)).scalars().all())
    if not candidate_ids:
        return []

    claimed_ids: list[UUID] = []
    lease_expires_at = now + timedelta(seconds=max(1, int(lease_ttl_seconds)))
    for task_id in candidate_ids:
        claim_stmt = (
            update(GenerateTask)
            .where(
                and_(
                    GenerateTask.task_id == task_id,
                    GenerateTask.status == "provider_waiting",
                    GenerateTask.provider_task.is_not(None),
                    GenerateTask.updated_at <= stale_before,
                    or_(
                        GenerateTask.lease_owner.is_(None),
                        GenerateTask.lease_expires_at.is_(None),
                        GenerateTask.lease_expires_at <= now,
                    ),
                )
            )
            .values(lease_owner=owner, lease_expires_at=lease_expires_at)
        )
        result = await db.execute(claim_stmt)
        if int(result.rowcount or 0) == 1:
            claimed_ids.append(task_id)

    if not claimed_ids:
        return []
    claimed_result = await db.execute(
        select(GenerateTask)
        .where(GenerateTask.task_id.in_(claimed_ids))
        .order_by(GenerateTask.updated_at.asc(), GenerateTask.task_id.asc())
        .execution_options(populate_existing=True)
    )
    claimed = []
    for record in claimed_result.scalars().all():
        provider_task = record.provider_task if isinstance(record.provider_task, Mapping) else {}
        provider_task_id = str(provider_task.get("provider_task_id") or provider_task.get("task_id") or provider_task.get("request_id") or "").strip()
        if provider_task_id:
            claimed.append(record)
            continue
        await release_generate_task_lease(db, task_id=record.task_id, lease_owner=owner)
    return claimed


async def release_generate_task_lease(
    db: AsyncSession,
    *,
    task_id: UUID | str,
    lease_owner: str,
) -> None:
    task_uuid = _coerce_required_uuid(task_id, field_name="task_id")
    owner = str(lease_owner or "").strip()
    if not owner:
        return
    result = await db.execute(
        select(GenerateTask).where(and_(GenerateTask.task_id == task_uuid, or_(GenerateTask.lease_owner == owner, GenerateTask.lease_owner.is_(None))))
    )
    record = result.scalar_one_or_none()
    if record is None:
        return
    if record.lease_owner == owner:
        record.lease_owner = None
        record.lease_expires_at = None
        await db.flush()


async def prepare_generate_terminal_notification(
    db: AsyncSession,
    *,
    task_id: UUID | str,
) -> GenerateTask | None:
    """Create a durable retry cursor only for terminal tasks linked to an execution."""

    task_uuid = _coerce_required_uuid(task_id, field_name="task_id")
    now = get_utc_now()
    stmt = (
        update(GenerateTask)
        .where(
            GenerateTask.task_id == task_uuid,
            GenerateTask.status.in_(tuple(GENERATE_TASK_TERMINAL_STATUSES)),
            GenerateTask.execution_id.is_not(None),
            GenerateTask.terminal_notification_state == "not_required",
        )
        .values(
            terminal_notification_state="pending",
            terminal_notification_next_attempt_at=now,
            terminal_notification_last_error=None,
            terminal_notification_claim_token=None,
        )
        .returning(GenerateTask.task_id)
        .execution_options(synchronize_session=False)
    )
    updated_task_id = (await db.execute(stmt)).scalar_one_or_none()
    if updated_task_id is None:
        result = await db.execute(
            select(GenerateTask)
            .where(GenerateTask.task_id == task_uuid)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()
    result = await db.execute(
        select(GenerateTask)
        .where(GenerateTask.task_id == updated_task_id)
        .execution_options(populate_existing=True)
    )
    return result.scalar_one()


GENERATE_TASK_TERMINAL_NOTIFICATION_CLAIM_TOKEN_MAX_LENGTH = 64
# Room reserved for the per-candidate index suffix inside the same column bound.
_GENERATE_TERMINAL_CLAIM_OWNER_SUFFIX_RESERVE = 4


def normalize_generate_terminal_notification_claim_token(value: str) -> str:
    """Bound a claim token to the durable column contract.

    ``generate_tasks.terminal_notification_claim_token`` is ``VARCHAR(64)``. A
    producer that embeds a hostname plus a UUID exceeds it on ordinary hosts
    (``generate-terminal-recovery:<host>:<uuid4>:0`` is 68 characters), and an
    over-length token aborts the whole claim statement with
    ``StringDataRightTruncationError``. Because the claim is the first write of
    the recovery sweep, one such row permanently blocked every terminal
    notification behind it. The bound belongs here, at the single storage
    boundary, so no producer can reintroduce the failure.
    """

    token = str(value or "").strip()
    if not token:
        raise ValueError("claim_token is required")
    if len(token) > GENERATE_TASK_TERMINAL_NOTIFICATION_CLAIM_TOKEN_MAX_LENGTH:
        token = token[:GENERATE_TASK_TERMINAL_NOTIFICATION_CLAIM_TOKEN_MAX_LENGTH]
    return token


async def claim_generate_terminal_notification(
    db: AsyncSession,
    *,
    task_id: UUID | str,
    claim_token: str,
    claim_ttl_seconds: int,
    max_attempts: int,
) -> GenerateTask | None:
    """Atomically claim one due terminal notification and increment its attempt count."""

    task_uuid = _coerce_required_uuid(task_id, field_name="task_id")
    token = normalize_generate_terminal_notification_claim_token(claim_token)
    now = get_utc_now()
    expired_before = now - timedelta(seconds=max(1, int(claim_ttl_seconds)))
    stmt = (
        update(GenerateTask)
        .where(
            GenerateTask.task_id == task_uuid,
            GenerateTask.status.in_(tuple(GENERATE_TASK_TERMINAL_STATUSES)),
            GenerateTask.execution_id.is_not(None),
            GenerateTask.terminal_notification_attempts < max(1, int(max_attempts)),
            or_(
                and_(
                    GenerateTask.terminal_notification_state == "pending",
                    or_(
                        GenerateTask.terminal_notification_next_attempt_at.is_(None),
                        GenerateTask.terminal_notification_next_attempt_at <= now,
                    ),
                ),
                and_(
                    GenerateTask.terminal_notification_state == "delivering",
                    GenerateTask.terminal_notification_next_attempt_at.is_not(None),
                    GenerateTask.terminal_notification_next_attempt_at <= expired_before,
                ),
            ),
        )
        .values(
            terminal_notification_state="delivering",
            terminal_notification_attempts=GenerateTask.terminal_notification_attempts + 1,
            terminal_notification_last_error=None,
            terminal_notification_claim_token=token,
            terminal_notification_next_attempt_at=now,
        )
        .returning(GenerateTask.task_id)
        .execution_options(synchronize_session=False)
    )
    claimed_task_id = (await db.execute(stmt)).scalar_one_or_none()
    if claimed_task_id is None:
        return None
    result = await db.execute(
        select(GenerateTask)
        .where(GenerateTask.task_id == claimed_task_id)
        .execution_options(populate_existing=True)
    )
    return result.scalar_one()


async def claim_due_generate_terminal_notifications(
    db: AsyncSession,
    *,
    claim_owner: str,
    claim_ttl_seconds: int,
    max_attempts: int,
    limit: int = 25,
) -> list[GenerateTask]:
    """Claim a bounded due set for periodic terminal-notification recovery."""

    owner = str(claim_owner or "").strip()
    if not owner:
        raise ValueError("claim_owner is required")
    # Keep the per-candidate index suffix inside the durable column bound instead
    # of letting the token be truncated after it and collapsing every candidate
    # in one sweep onto the same stored claim token.
    owner = owner[: GENERATE_TASK_TERMINAL_NOTIFICATION_CLAIM_TOKEN_MAX_LENGTH - _GENERATE_TERMINAL_CLAIM_OWNER_SUFFIX_RESERVE]
    now = get_utc_now()
    expired_before = now - timedelta(seconds=max(1, int(claim_ttl_seconds)))
    bounded_limit = max(1, min(int(limit), 100))
    candidate_stmt = (
        select(GenerateTask.task_id)
        .where(
            GenerateTask.status.in_(tuple(GENERATE_TASK_TERMINAL_STATUSES)),
            GenerateTask.execution_id.is_not(None),
            GenerateTask.terminal_notification_attempts < max(1, int(max_attempts)),
            or_(
                and_(
                    GenerateTask.terminal_notification_state == "pending",
                    or_(
                        GenerateTask.terminal_notification_next_attempt_at.is_(None),
                        GenerateTask.terminal_notification_next_attempt_at <= now,
                    ),
                ),
                and_(
                    GenerateTask.terminal_notification_state == "delivering",
                    GenerateTask.terminal_notification_next_attempt_at.is_not(None),
                    GenerateTask.terminal_notification_next_attempt_at <= expired_before,
                ),
            ),
        )
        .order_by(GenerateTask.terminal_notification_next_attempt_at.asc(), GenerateTask.task_id.asc())
        .limit(bounded_limit)
    )
    candidate_ids = list((await db.execute(candidate_stmt)).scalars().all())
    claimed: list[GenerateTask] = []
    for index, candidate_id in enumerate(candidate_ids):
        token = f"{owner}:{index}"
        # One candidate must never abort the whole sweep. A single row that
        # violated a durable column contract used to raise out of this loop and
        # kill the recovery cron for every task queued behind it, which left
        # terminal notifications globally undelivered for as long as that row
        # stayed due. Each claim therefore runs inside its own savepoint so the
        # failure is contained to the row that caused it.
        try:
            async with db.begin_nested():
                record = await claim_generate_terminal_notification(
                    db,
                    task_id=candidate_id,
                    claim_token=token,
                    claim_ttl_seconds=claim_ttl_seconds,
                    max_attempts=max_attempts,
                )
        except Exception as exc:
            logger.warning(
                "[GenerateTerminalNotification] claim failed for task %s; continuing sweep: %s: %s",
                candidate_id,
                type(exc).__name__,
                exc,
            )
            continue
        if record is not None:
            claimed.append(record)
    return claimed


async def mark_generate_terminal_notification_delivered(
    db: AsyncSession,
    *,
    task_id: UUID | str,
    claim_token: str,
) -> bool:
    task_uuid = _coerce_required_uuid(task_id, field_name="task_id")
    result = await db.execute(
        update(GenerateTask)
        .where(
            GenerateTask.task_id == task_uuid,
            GenerateTask.terminal_notification_state == "delivering",
            GenerateTask.terminal_notification_claim_token == str(claim_token),
        )
        .values(
            terminal_notification_state="delivered",
            terminal_notification_last_error=None,
            terminal_notification_claim_token=None,
            terminal_notification_next_attempt_at=None,
            terminal_notified_at=get_utc_now(),
        )
        .execution_options(synchronize_session=False)
    )
    return int(result.rowcount or 0) == 1


async def mark_generate_terminal_notification_failed(
    db: AsyncSession,
    *,
    task_id: UUID | str,
    claim_token: str,
    error: str,
    retry_after_seconds: int,
    max_attempts: int,
) -> str | None:
    task_uuid = _coerce_required_uuid(task_id, field_name="task_id")
    attempts_result = await db.execute(
        select(GenerateTask.terminal_notification_attempts).where(
            GenerateTask.task_id == task_uuid,
            GenerateTask.terminal_notification_state == "delivering",
            GenerateTask.terminal_notification_claim_token == str(claim_token),
        )
    )
    attempts = attempts_result.scalar_one_or_none()
    if attempts is None:
        return None
    exhausted = int(attempts or 0) >= max(1, int(max_attempts))
    state = "exhausted" if exhausted else "pending"
    next_attempt_at = None if exhausted else get_utc_now() + timedelta(seconds=max(1, int(retry_after_seconds)))
    result = await db.execute(
        update(GenerateTask)
        .where(
            GenerateTask.task_id == task_uuid,
            GenerateTask.terminal_notification_state == "delivering",
            GenerateTask.terminal_notification_claim_token == str(claim_token),
        )
        .values(
            terminal_notification_state=state,
            terminal_notification_last_error=str(error or "terminal notification failed"),
            terminal_notification_claim_token=None,
            terminal_notification_next_attempt_at=next_attempt_at,
        )
        .execution_options(synchronize_session=False)
    )
    return state if int(result.rowcount or 0) == 1 else None
