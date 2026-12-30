"""Restart-interrupted worker-fact reconciliation and durable receipt owner.

Dependency direction is reconciliation -> publication -> continuation scheduling.
No scheduler or publication consumer imports this recovery lifecycle in reverse.
"""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager, nullcontext
from datetime import UTC, datetime
from typing import NotRequired, TypedDict, cast
from uuid import UUID

from sqlalchemy import String, case, literal_column, or_, select, type_coerce
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.crud.execution import crud_execution_state
from kait_os_main.services.execution.worker_fact_continuation_scheduler import (
    coerce_worker_fact_uuid, mutate_worker_input_data_for_user,
)
from kait_os_main.services.execution.session_continuation_admission import lock_session_continuation_scope
from kait_os_main.utils.text_coercion import coerce_optional_text

logger = logging.getLogger("kait_os_main.services.execution.worker_fact_continuation_scheduler")
SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]
EnqueueExecution = Callable[[str], Awaitable[None]]
RESTART_WORKER_FACT_RECONCILIATION_SOURCE = "restart_interrupted_worker_fact_reconciliation"
RESTART_WORKER_FACT_RECONCILIATION_METADATA_KEY = "restart_interrupted_worker_fact_reconciliation"
RESTART_WORKER_FACT_ERROR_CODE = "EXECUTION_INTERRUPTED_BY_BACKEND_RESTART"
RESTART_WORKER_FACT_COMMITTED_NOT_RECONCILED = "committed_not_reconciled"
_TERMINAL_RESTART_RECONCILIATION_RECEIPT_STATES = {"reconciled", "rejected"}
DEFAULT_RESTART_WORKER_FACT_RECONCILIATION_BATCH_LIMIT = 100


class RestartWorkerFactReport(TypedDict):
    candidate_count: int
    reconciled_count: int
    skipped_count: int
    errors: list[dict[str, str]]
    reconciled_execution_ids: list[str]
    target_execution_id: NotRequired[str | None]
    target_disposition: NotRequired[str]
    producer: NotRequired[dict[str, object]]


def _restart_worker_fact_reconciliation_receipt(state: object) -> dict[str, object] | None:
    input_data = getattr(state, "input_data", None)
    metadata = input_data.get("metadata") if isinstance(input_data, dict) else None
    receipt = (
        metadata.get(RESTART_WORKER_FACT_RECONCILIATION_METADATA_KEY)
        if isinstance(metadata, dict)
        else None
    )
    return receipt if isinstance(receipt, dict) else None


def _restart_worker_fact_reconciliation_receipt_state(receipt: object) -> str | None:
    return coerce_optional_text(receipt.get("state")) if isinstance(receipt, dict) else None


def _is_restart_interrupted_worker_fact_core_candidate(state: object) -> bool:
    if (coerce_optional_text(getattr(state, "status", None)) or "").lower() != "interrupted":
        return False
    error_info = getattr(state, "error_info", None)
    if not isinstance(error_info, dict) or coerce_optional_text(error_info.get("code")) != RESTART_WORKER_FACT_ERROR_CODE:
        return False
    input_data = getattr(state, "input_data", None)
    if not isinstance(input_data, dict) or coerce_optional_text(input_data.get("source")) != "agent_delegate_tool":
        return False
    metadata = input_data.get("metadata")
    if not isinstance(metadata, dict):
        return False
    result_delivery = metadata.get("result_delivery")
    return bool(
        isinstance(result_delivery, dict)
        and coerce_optional_text(result_delivery.get("expected_primary_surface")) == "parent_worker_fact"
    )


def _restart_worker_fact_reconciliation_rejection_reason(state: object) -> str | None:
    input_data = getattr(state, "input_data", None)
    metadata = input_data.get("metadata") if isinstance(input_data, dict) else None
    delegation = metadata.get("delegation") if isinstance(metadata, dict) else None
    if not isinstance(delegation, dict):
        return "delegation_metadata_missing"
    parent_execution_id = coerce_worker_fact_uuid(delegation.get("parent_execution_id"))
    if parent_execution_id is None:
        return "parent_execution_id_invalid"
    worker_execution_id = coerce_worker_fact_uuid(getattr(state, "execution_id", None))
    if worker_execution_id is not None and parent_execution_id == worker_execution_id:
        return "parent_execution_self_linked"
    if not coerce_optional_text(delegation.get("parent_tool_call_id")):
        return "parent_tool_call_id_missing"
    return None


def _is_pending_restart_worker_fact_reconciliation(state: object) -> bool:
    return _is_restart_interrupted_worker_fact_core_candidate(state) and (
        _restart_worker_fact_reconciliation_receipt_state(
            _restart_worker_fact_reconciliation_receipt(state)
        )
        not in _TERMINAL_RESTART_RECONCILIATION_RECEIPT_STATES
    )


def is_restart_interrupted_delegated_worker_fact_candidate(state: object) -> bool:
    return _is_pending_restart_worker_fact_reconciliation(state) and (
        _restart_worker_fact_reconciliation_rejection_reason(state) is None
    )


def _json_text(column, *path: str):
    """Extract a JSON text value without a CAST wrapper.

    ``JSON.Comparator.as_string()`` compiles to ``CAST(col ->> 'k' AS VARCHAR)``
    on PostgreSQL. That CAST makes the expression opaque to the partial-index
    predicate ``(input_data ->> 'source') = 'agent_delegate_tool'``, so the
    planner falls back to a full status scan over every interrupted row.
    The ``->>`` operator itself is dialect-neutral (PostgreSQL JSONB, SQLite
    3.38+) and matches the index predicate exactly.
    """

    expr = column
    for key in path[:-1]:
        expr = expr.op("->")(literal_column("'" + key + "'"))
    return type_coerce(expr.op("->>")(literal_column("'" + path[-1] + "'")), String)


async def _list_restart_interrupted_delegated_worker_fact_candidates(
    db: AsyncSession,
    *,
    limit: int,
) -> list[object]:
    from kait_os_main.db_models.execution_state import ExecutionState, ExecutionStatus

    input_data = ExecutionState.input_data
    error_info = ExecutionState.error_info
    receipt_state = _json_text(
        input_data, "metadata", RESTART_WORKER_FACT_RECONCILIATION_METADATA_KEY, "state"
    )
    last_attempt_at = _json_text(
        input_data, "metadata", RESTART_WORKER_FACT_RECONCILIATION_METADATA_KEY, "last_attempt_at"
    )
    result = await db.execute(
        select(ExecutionState)
        .where(
            ExecutionState.status == ExecutionStatus.INTERRUPTED,
            _json_text(input_data, "source") == "agent_delegate_tool",
            _json_text(error_info, "code") == RESTART_WORKER_FACT_ERROR_CODE,
            _json_text(
                input_data, "metadata", "result_delivery", "expected_primary_surface"
            )
            == "parent_worker_fact",
            or_(
                receipt_state.is_(None),
                receipt_state.notin_(tuple(sorted(_TERMINAL_RESTART_RECONCILIATION_RECEIPT_STATES))),
            ),
        )
        .order_by(
            case((receipt_state.is_(None), 0), else_=1),
            last_attempt_at.asc(),
            ExecutionState.completed_at.asc(),
            ExecutionState.updated_at.asc(),
            ExecutionState.created_at.asc(),
            ExecutionState.execution_id.asc(),
        )
        .limit(max(1, int(limit)))
    )
    return list(result.scalars().all())


def _apply_restart_worker_fact_reconciliation_receipt(
    input_data: dict[str, object],
    *,
    state: str,
    producer: Mapping[str, object] | None = None,
    error: BaseException | None = None,
    reason: str | None = None,
    now_iso: str,
) -> tuple[dict[str, object], bool]:
    metadata = dict(cast(Mapping[str, object], input_data.get("metadata") or {}))
    previous = metadata.get(RESTART_WORKER_FACT_RECONCILIATION_METADATA_KEY)
    previous_attempts = int(previous.get("attempt_count") or 0) if isinstance(previous, dict) else 0
    continues_committed_attempt = (
        _restart_worker_fact_reconciliation_receipt_state(previous)
        == RESTART_WORKER_FACT_COMMITTED_NOT_RECONCILED
        and state in {RESTART_WORKER_FACT_COMMITTED_NOT_RECONCILED, "reconciled"}
    )
    receipt: dict[str, object] = {
        "state": state,
        "source": RESTART_WORKER_FACT_RECONCILIATION_SOURCE,
        "error_code": RESTART_WORKER_FACT_ERROR_CODE,
        "attempt_count": previous_attempts + int(not continues_committed_attempt),
        "last_attempt_at": now_iso,
    }
    if continues_committed_attempt and isinstance(previous, dict) and previous.get("committed_at"):
        receipt["committed_at"] = previous["committed_at"]
    if isinstance(producer, dict):
        receipt["producer"] = dict(producer)
    if state == RESTART_WORKER_FACT_COMMITTED_NOT_RECONCILED:
        receipt.setdefault("committed_at", now_iso)
    elif state in {"reconciled", "rejected"}:
        receipt[f"{state}_at"] = now_iso
    if state == "rejected" and reason:
        receipt["rejection_reason"] = reason
    if error is not None:
        receipt["last_error"] = {
            "type": type(error).__name__,
            "message": str(error),
        }
    metadata[RESTART_WORKER_FACT_RECONCILIATION_METADATA_KEY] = receipt
    input_data["metadata"] = metadata
    return input_data, True


async def _set_restart_worker_fact_reconciliation_receipt(
    *,
    db: AsyncSession,
    worker_state: object,
    state: str,
    producer: Mapping[str, object] | None = None,
    error: BaseException | None = None,
    reason: str | None = None,
    parent_scope_locked_session_id: UUID | None = None,
) -> None:
    now_iso = datetime.now(UTC).isoformat()

    def _mutate(input_data: dict[str, object]) -> tuple[dict[str, object], bool]:
        return _apply_restart_worker_fact_reconciliation_receipt(
            input_data,
            state=state,
            producer=producer,
            error=error,
            reason=reason,
            now_iso=now_iso,
        )

    mutation_result = await mutate_worker_input_data_for_user(
        db=db,
        worker_state=worker_state,
        mutate=_mutate,
        parent_scope_locked_session_id=parent_scope_locked_session_id,
    )
    if mutation_result is None:
        raise RuntimeError("restart worker_fact receipt owner execution disappeared")


async def _lock_restart_worker_fact_authoritative_row(
    *,
    db: AsyncSession,
    worker_state: object,
) -> object:
    """Reload and lock the worker execution before any permanent decision."""

    from kait_os_main.db_models.execution_state import ExecutionState

    worker_execution_id = coerce_worker_fact_uuid(getattr(worker_state, "execution_id", None))
    if worker_execution_id is None:
        raise RuntimeError("restart worker_fact reconciliation worker execution id is invalid")
    no_autoflush = getattr(db, "no_autoflush", None)
    context = no_autoflush if no_autoflush is not None else nullcontext()
    with context:
        result = await db.execute(
            select(ExecutionState)
            .where(ExecutionState.execution_id == worker_execution_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    locked_worker_state = result.scalar_one_or_none()
    if locked_worker_state is None:
        raise RuntimeError("restart worker_fact reconciliation worker execution disappeared")
    return locked_worker_state


def _database_dialect_name(db: AsyncSession) -> str:
    get_bind = getattr(db, "get_bind", None)
    bind = get_bind() if callable(get_bind) else None
    return str(getattr(getattr(bind, "dialect", None), "name", "") or "").lower()


async def _lock_restart_worker_fact_reconciliation_scope(
    *,
    db: AsyncSession,
    worker_state: object,
) -> object:
    """Validate/reload the ticket under one deterministic lifecycle ordering.

    Snapshot-bearing PostgreSQL rows acquire their relational Parent snapshot mutex
    before the worker row. Locatorless PostgreSQL rows retain the legacy Parent
    continuation mutex. SQLite still skips both pre-producer Parent self-update
    mutexes because its database-wide writer lock would overlap the canonical
    producer's isolated journal transaction and deadlock with ``database is locked``.
    """

    from sqlalchemy.ext.asyncio import AsyncSession

    worker_execution_id = coerce_worker_fact_uuid(getattr(worker_state, "execution_id", None))
    worker_user_id = coerce_worker_fact_uuid(getattr(worker_state, "user_id", None))
    if worker_execution_id is None or worker_user_id is None:
        raise RuntimeError("restart worker_fact reconciliation worker identity is invalid")

    dialect_name = _database_dialect_name(db)
    parent_snapshot_session_id: UUID | None = None
    if isinstance(db, AsyncSession):
        from kait_os_main.db_models.execution_state import ExecutionState

        with db.no_autoflush:
            locator_result = await db.execute(
                select(
                    ExecutionState.user_id,
                    ExecutionState.parent_snapshot_session_id,
                ).where(ExecutionState.execution_id == worker_execution_id)
            )
        locator_row = locator_result.one_or_none()
        if locator_row is None:
            raise RuntimeError("restart worker_fact reconciliation worker execution disappeared")
        authoritative_user_id, locator_value = locator_row
        if coerce_worker_fact_uuid(authoritative_user_id) != worker_user_id:
            raise RuntimeError("restart worker_fact reconciliation worker owner changed")
        parent_snapshot_session_id = coerce_worker_fact_uuid(locator_value)
        if parent_snapshot_session_id is not None and dialect_name != "sqlite":
            from kait_os_main.db_models.chat_session import ChatSession
            from kait_os_main.services.execution.parent_session_snapshot_lifecycle import (
                lock_parent_session_snapshot_scope,
            )

            with db.no_autoflush:
                parent_ai_result = await db.execute(
                    select(ChatSession.ai_instance_id).where(
                        ChatSession.session_id == parent_snapshot_session_id,
                        ChatSession.user_id == worker_user_id,
                    )
                )
            parent_ai_id = coerce_worker_fact_uuid(parent_ai_result.scalar_one_or_none())
            if parent_ai_id is None:
                raise RuntimeError(
                    "restart worker_fact reconciliation Parent snapshot scope is missing"
                )
            await lock_parent_session_snapshot_scope(
                db,
                user_id=worker_user_id,
                parent_session_id=parent_snapshot_session_id,
                parent_ai_instance_id=parent_ai_id,
            )

    locked_worker_state = await _lock_restart_worker_fact_authoritative_row(
        db=db,
        worker_state=worker_state,
    )
    locked_locator = coerce_worker_fact_uuid(
        getattr(locked_worker_state, "parent_snapshot_session_id", None)
    )
    if locked_locator != parent_snapshot_session_id:
        raise RuntimeError(
            "restart worker_fact reconciliation Parent snapshot locator changed"
        )
    setattr(
        locked_worker_state,
        "_restart_parent_snapshot_scope_locked_session_id",
        parent_snapshot_session_id if dialect_name != "sqlite" else None,
    )

    input_data = getattr(locked_worker_state, "input_data", None)
    metadata = input_data.get("metadata") if isinstance(input_data, dict) else None
    delegation = metadata.get("delegation") if isinstance(metadata, dict) else None
    parent_execution_id = (
        coerce_worker_fact_uuid(delegation.get("parent_execution_id"))
        if isinstance(delegation, dict)
        else None
    )
    local_rejection_reason = _restart_worker_fact_reconciliation_rejection_reason(
        locked_worker_state
    )
    if parent_execution_id is None or parent_execution_id == worker_execution_id:
        if local_rejection_reason is not None:
            return locked_worker_state
        raise RuntimeError("restart worker_fact reconciliation parent linkage is invalid")
    parent_state = await crud_execution_state.get_execution_state(db, parent_execution_id)
    if parent_state is None:
        if local_rejection_reason is not None:
            return locked_worker_state
        raise RuntimeError("restart worker_fact reconciliation parent execution is missing")
    parent_user_id = coerce_worker_fact_uuid(getattr(parent_state, "user_id", None))
    parent_session_id = coerce_worker_fact_uuid(getattr(parent_state, "session_id", None))
    parent_ai_id = coerce_worker_fact_uuid(getattr(parent_state, "ai_instance_id", None))
    if parent_user_id != worker_user_id:
        if local_rejection_reason is not None:
            return locked_worker_state
        raise RuntimeError("restart worker_fact reconciliation parent owner mismatch")
    if parent_session_id is None or parent_ai_id is None:
        if local_rejection_reason is not None:
            return locked_worker_state
        raise RuntimeError("restart worker_fact reconciliation parent scope is incomplete")
    if parent_snapshot_session_id is not None:
        if parent_session_id != parent_snapshot_session_id:
            raise RuntimeError(
                "restart worker_fact reconciliation Parent snapshot locator mismatch"
            )
    elif dialect_name != "sqlite":
        await lock_session_continuation_scope(
            db,
            user_id=parent_user_id,
            session_id=parent_session_id,
            ai_instance_id=parent_ai_id,
        )
        setattr(
            locked_worker_state,
            "_restart_parent_snapshot_scope_locked_session_id",
            parent_session_id,
        )
    return locked_worker_state


async def _persist_retryable_restart_worker_fact_reconciliation_receipt(
    *,
    session_factory: SessionFactory,
    worker_execution_id: UUID,
    error: BaseException,
) -> str:
    """Persist retry evidence in a fresh transaction after producer rollback."""

    async with session_factory() as db:
        worker_state = await crud_execution_state.get_execution_state(db, worker_execution_id)
        if worker_state is None:
            return "skipped"
        try:
            worker_state = await _lock_restart_worker_fact_reconciliation_scope(
                db=db,
                worker_state=worker_state,
            )
        except RuntimeError:
            # A locator-bearing scope failure cannot safely fall back to a
            # worker-row-first decision. Fail closed and let the caller retain
            # the original reconciliation error; locatorless legacy rows keep
            # their historical authoritative row-lock fallback.
            if coerce_worker_fact_uuid(
                getattr(worker_state, "parent_snapshot_session_id", None)
            ) is not None:
                raise
            worker_state = await _lock_restart_worker_fact_authoritative_row(
                db=db,
                worker_state=worker_state,
            )
        receipt = _restart_worker_fact_reconciliation_receipt(worker_state)
        receipt_state = _restart_worker_fact_reconciliation_receipt_state(receipt)
        if not _is_restart_interrupted_worker_fact_core_candidate(worker_state):
            await db.rollback()
            return "skipped"
        if receipt_state in _TERMINAL_RESTART_RECONCILIATION_RECEIPT_STATES:
            return receipt_state
        rejection_reason = _restart_worker_fact_reconciliation_rejection_reason(worker_state)
        if rejection_reason is not None:
            await _set_restart_worker_fact_reconciliation_receipt(
                db=db,
                worker_state=worker_state,
                state="rejected",
                reason=rejection_reason,
                parent_scope_locked_session_id=getattr(
                    worker_state,
                    "_restart_parent_snapshot_scope_locked_session_id",
                    None,
                ),
            )
            await db.commit()
            return "rejected"
        committed = receipt_state == RESTART_WORKER_FACT_COMMITTED_NOT_RECONCILED
        preserved_producer = receipt.get("producer") if committed and receipt else None
        await _set_restart_worker_fact_reconciliation_receipt(
            db=db,
            worker_state=worker_state,
            state=RESTART_WORKER_FACT_COMMITTED_NOT_RECONCILED if committed else "retryable",
            producer=preserved_producer if isinstance(preserved_producer, dict) else None,
            error=error,
            parent_scope_locked_session_id=getattr(
                worker_state,
                "_restart_parent_snapshot_scope_locked_session_id",
                None,
            ),
        )
        await db.commit()
        return "retryable"


def _new_restart_worker_fact_reconciliation_report(*, candidate_count: int) -> RestartWorkerFactReport:
    return {
        "candidate_count": candidate_count,
        "reconciled_count": 0,
        "skipped_count": 0,
        "errors": [],
        "reconciled_execution_ids": [],
    }


async def _reconcile_restart_interrupted_delegated_worker_fact_ids(
    *,
    worker_execution_ids: list[UUID],
    session_factory: SessionFactory,
    enqueue_execution: EnqueueExecution | None,
) -> RestartWorkerFactReport:
    report = _new_restart_worker_fact_reconciliation_report(
        candidate_count=len(worker_execution_ids),
    )
    from kait_os_main.services.execution.worker_fact_publication import (
        append_parent_worker_fact_if_needed,
    )

    for worker_execution_id in worker_execution_ids:
        async with session_factory() as db:
            worker_state = await crud_execution_state.get_execution_state(db, worker_execution_id)
            if not _is_pending_restart_worker_fact_reconciliation(worker_state):
                report["skipped_count"] += 1
                continue
            try:
                worker_state = await _lock_restart_worker_fact_reconciliation_scope(
                    db=db,
                    worker_state=worker_state,
                )
                if not _is_pending_restart_worker_fact_reconciliation(worker_state):
                    await db.rollback()
                    report["skipped_count"] += 1
                    continue
                rejection_reason = _restart_worker_fact_reconciliation_rejection_reason(worker_state)
                if rejection_reason is not None:
                    await _set_restart_worker_fact_reconciliation_receipt(
                        db=db,
                        worker_state=worker_state,
                        state="rejected",
                        reason=rejection_reason,
                        parent_scope_locked_session_id=getattr(
                            worker_state,
                            "_restart_parent_snapshot_scope_locked_session_id",
                            None,
                        ),
                    )
                    await db.commit()
                    report["skipped_count"] += 1
                    continue
                producer = await append_parent_worker_fact_if_needed(
                    db=db,
                    execution_id=str(worker_execution_id),
                    state=worker_state,
                    enqueue_execution=enqueue_execution,
                    # This transaction holds the Parent snapshot scope lock and
                    # the worker row lock until the receipt commit below.
                    transaction_owned_by_caller=True,
                )
                if not isinstance(producer, dict) or not producer.get("worker_fact_reconciled"):
                    reason = producer.get("reason") if isinstance(producer, dict) else "canonical_producer_no_receipt"
                    raise RuntimeError(str(reason or "canonical_producer_no_receipt"))
                if producer.get("retryable"):
                    notification = producer.get("notification")
                    retry_reason = (
                        notification.get("error") or notification.get("reason")
                        if isinstance(notification, dict)
                        else producer.get("notification_state")
                    )
                    raise RuntimeError(str(retry_reason or "worker_fact_notification_retry_required"))
                # The canonical producer owns an isolated journal commit. Persist
                # that fact before the local ticket receipt so process loss has an
                # explicit, retryable committed boundary rather than an unlabelled gap.
                await _set_restart_worker_fact_reconciliation_receipt(
                    db=db,
                    worker_state=worker_state,
                    state=RESTART_WORKER_FACT_COMMITTED_NOT_RECONCILED,
                    producer=producer,
                )
                await db.commit()
                async with session_factory() as receipt_db:
                    await _set_restart_worker_fact_reconciliation_receipt(
                        db=receipt_db,
                        worker_state=worker_state,
                        state="reconciled",
                        producer=producer,
                    )
                    await receipt_db.commit()
            except Exception as exc:
                rollback = getattr(db, "rollback", None)
                if callable(rollback):
                    try:
                        await rollback()
                    except Exception as rollback_exc:
                        logger.warning(
                            "[WorkerFactContinuation] failed to rollback restart reconciliation transaction for %s: %s",
                            worker_execution_id,
                            rollback_exc,
                        )
                try:
                    await _persist_retryable_restart_worker_fact_reconciliation_receipt(
                        session_factory=session_factory,
                        worker_execution_id=worker_execution_id,
                        error=exc,
                    )
                except Exception as receipt_exc:
                    logger.warning(
                        "[WorkerFactContinuation] failed to persist retry receipt for %s: %s",
                        worker_execution_id,
                        receipt_exc,
                    )
                report["errors"].append(
                    {
                        "execution_id": str(worker_execution_id),
                        "error": str(exc),
                        "error_type": type(exc).__name__,
                    }
                )
                logger.warning(
                    "[WorkerFactContinuation] restart worker_fact reconciliation remains retryable for %s: %s",
                    worker_execution_id,
                    exc,
                )
                continue
            report["reconciled_count"] += 1
            report["reconciled_execution_ids"].append(str(worker_execution_id))

    return report


async def reconcile_restart_interrupted_delegated_worker_fact(
    *,
    execution_id: UUID | str,
    session_factory: SessionFactory | None = None,
    enqueue_execution: EnqueueExecution | None = None,
) -> RestartWorkerFactReport:
    """Reconcile one restart-interrupted delegated worker without a global scan."""

    if session_factory is None:
        from kait_os_main.db_models.database import AsyncSessionLocal

        session_factory = AsyncSessionLocal
    target_execution_id = coerce_worker_fact_uuid(execution_id)
    if target_execution_id is None:
        report = _new_restart_worker_fact_reconciliation_report(candidate_count=0)
        report["target_execution_id"] = coerce_optional_text(execution_id)
        report["target_disposition"] = "invalid_id"
        return report

    async with session_factory() as db:
        worker_state = await crud_execution_state.get_execution_state(db, target_execution_id)
        if worker_state is None:
            report = _new_restart_worker_fact_reconciliation_report(candidate_count=0)
            report["target_execution_id"] = str(target_execution_id)
            report["target_disposition"] = "missing"
            return report
        if not _is_restart_interrupted_worker_fact_core_candidate(worker_state):
            report = _new_restart_worker_fact_reconciliation_report(candidate_count=0)
            report["target_execution_id"] = str(target_execution_id)
            report["target_disposition"] = "noncandidate"
            return report
        receipt = _restart_worker_fact_reconciliation_receipt(worker_state)
        receipt_state = _restart_worker_fact_reconciliation_receipt_state(receipt)
        if receipt_state in _TERMINAL_RESTART_RECONCILIATION_RECEIPT_STATES:
            report = _new_restart_worker_fact_reconciliation_report(candidate_count=0)
            report["target_execution_id"] = str(target_execution_id)
            report["target_disposition"] = (
                "already_reconciled" if receipt_state == "reconciled" else "rejected"
            )
            return report

    report = await _reconcile_restart_interrupted_delegated_worker_fact_ids(
        worker_execution_ids=[target_execution_id],
        session_factory=session_factory,
        enqueue_execution=enqueue_execution,
    )
    report["target_execution_id"] = str(target_execution_id)
    async with session_factory() as db:
        worker_state = await crud_execution_state.get_execution_state(db, target_execution_id)
    receipt = _restart_worker_fact_reconciliation_receipt(worker_state)
    receipt_state = _restart_worker_fact_reconciliation_receipt_state(receipt)
    if report["reconciled_count"]:
        disposition = "reconciled"
        producer = receipt.get("producer") if receipt else None
        if isinstance(producer, dict):
            report["producer"] = producer
    elif report["errors"]:
        disposition = (
            RESTART_WORKER_FACT_COMMITTED_NOT_RECONCILED
            if receipt_state == RESTART_WORKER_FACT_COMMITTED_NOT_RECONCILED
            else "retryable"
        )
    elif receipt_state in _TERMINAL_RESTART_RECONCILIATION_RECEIPT_STATES:
        disposition = "already_reconciled" if receipt_state == "reconciled" else "rejected"
    else:
        disposition = "missing" if worker_state is None else "race_lost"
    report["target_disposition"] = disposition
    return report


async def reconcile_restart_interrupted_delegated_worker_facts(
    *,
    session_factory: SessionFactory | None = None,
    enqueue_execution: EnqueueExecution | None = None,
    batch_limit: int = DEFAULT_RESTART_WORKER_FACT_RECONCILIATION_BATCH_LIMIT,
) -> RestartWorkerFactReport:
    """Repair worker_fact publication skipped by backend-restart terminalization.

    This never relaunches a worker. It reuses the canonical delegated terminal
    producer, then records a durable worker-ticket receipt only after the fact and
    any required terminal-parent continuation have reached an idempotent state.
    Retryable receipts are ordered behind never-attempted tickets so one damaged
    row cannot permanently starve the bounded scan.
    """

    if session_factory is None:
        from kait_os_main.db_models.database import AsyncSessionLocal

        session_factory = AsyncSessionLocal
    normalized_limit = max(1, int(batch_limit))
    async with session_factory() as db:
        candidates = await _list_restart_interrupted_delegated_worker_fact_candidates(
            db,
            limit=normalized_limit,
        )
        candidate_ids = [
            execution_id
            for execution_id in (
                coerce_worker_fact_uuid(getattr(state, "execution_id", None)) for state in candidates
            )
            if execution_id is not None
        ]
    return await _reconcile_restart_interrupted_delegated_worker_fact_ids(
        worker_execution_ids=candidate_ids,
        session_factory=session_factory,
        enqueue_execution=enqueue_execution,
    )
