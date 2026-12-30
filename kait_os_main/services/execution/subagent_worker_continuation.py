"""Admission of continuation executions that belong to a subagent worker.

A background fact landing after a worker turn ended schedules a NEW
ExecutionState on the worker's session (tool/shell continuation schedulers).
That row is a new admission of the worker lineage: the old turn no longer
counts as active, so the lineage quota, the root lock order and the Parent
snapshot lifecycle must all apply again. The schedulers call:

    lock_worker_lineage_root_scope   before they take their own session mutex
                                     (root -> child order, same as spawn/resume)
    admit_worker_continuation        right before create_execution_state; it
                                     re-reads the parent under the snapshot
                                     lifecycle lock (no stale resurrection),
                                     copies the *fresh* envelope, returns the
                                     relational locator, and enforces the frozen
                                     lineage quota.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any
from uuid import UUID

logger = logging.getLogger(__name__)

WORKER_CONTINUATION_QUOTA_REASON = "subagent_lineage_quota_exhausted"
# Durable deferral record (journal fact on the terminal parent execution) so
# a quota-held continuation is promoted when a lineage slot frees, without
# replaying consumed history and independent of the startup recovery sweep.
WORKER_CONTINUATION_DEFERRED_EVENT = "subagent_continuation_deferred"
WORKER_CONTINUATION_PROMOTED_EVENT = "subagent_continuation_promoted"
WORKER_CONTINUATION_DEFERRAL_SOURCE = "subagent_worker_continuation"


class WorkerContinuationRefused(RuntimeError):
    """A worker continuation was not admitted (structured reason in ``error_code``)."""

    def __init__(self, message: str, *, error_code: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.details = details


@dataclass(frozen=True)
class WorkerContinuationAdmission:
    input_data: dict[str, Any]
    parent_snapshot_session_id: UUID | None
    worker_id: str
    active_before: int


def _worker_contract(parent_state: Any):
    from kait_os_main.core.agents.worker_contract import extract_worker_contract_from_input_data

    return extract_worker_contract_from_input_data(getattr(parent_state, "input_data", None))


async def load_execution_state_fresh_under_lock(db: Any, execution_id: UUID):
    """Re-read one ExecutionState row from the database, bypassing the identity map.

    A plain ``select`` returns the already-loaded ORM entity unchanged when the
    same session holds it, so a scrub/tombstone committed by another
    transaction (or a raw UPDATE) between the first read and the lifecycle
    lock would be copied as its stale pre-lock value. ``populate_existing``
    refreshes the mapped attributes from the row; ``None`` means the row is
    gone and the caller must fail explicitly rather than reuse a stale copy.
    """
    from sqlalchemy import select

    from kait_os_main.db_models.execution_state import ExecutionState

    result = await db.execute(
        select(ExecutionState)
        .where(ExecutionState.execution_id == execution_id)
        .execution_options(populate_existing=True)
    )
    return result.scalar_one_or_none()


async def lock_worker_lineage_root_scope(db: Any, *, parent_state: Any) -> bool:
    """Take the lineage root mutex first when the terminal parent is a worker."""
    contract = _worker_contract(parent_state)
    if contract is None:
        return False
    from kait_os_main.services.execution.session_continuation_admission import lock_session_continuation_scope

    await lock_session_continuation_scope(
        db,
        user_id=UUID(str(parent_state.user_id)),
        session_id=UUID(contract.effective_root_session_id),
        ai_instance_id=UUID(str(parent_state.ai_instance_id)),
    )
    return True


async def admit_worker_continuation(
    db: Any,
    *,
    parent_state: Any,
    input_data: dict[str, Any],
) -> WorkerContinuationAdmission | None:
    """Return the admitted input + locator for a worker continuation, or None for a plain parent.

    Raises ``WorkerContinuationRefused`` (``subagent_lineage_quota_exhausted``) when
    the frozen lineage quota is full; the journal fact stays durable and the
    continuation is not created.
    """
    contract = _worker_contract(parent_state)
    if contract is None:
        return None

    from kait_os_main.core.agents.worker_contract import SUBAGENT_FORK_SNAPSHOT_INPUT_KEY
    from kait_os_main.crud.execution import crud_execution_state
    from kait_os_main.services.execution.subagent_worker_service import count_active_worker_executions

    admitted = dict(input_data)
    locator = getattr(parent_state, "parent_snapshot_session_id", None)
    locator_uuid = UUID(str(locator)) if locator not in (None, "") else None
    if locator_uuid is not None:
        from kait_os_main.services.execution.parent_session_snapshot_lifecycle import (
            lock_parent_session_snapshot_scope,
        )

        await lock_parent_session_snapshot_scope(
            db,
            user_id=UUID(str(parent_state.user_id)),
            parent_session_id=locator_uuid,
            parent_ai_instance_id=UUID(str(parent_state.ai_instance_id)),
        )
        # Fresh parent after the lock: a scrubbed envelope must be copied as
        # scrubbed, never resurrected from a pre-lock read. The same session
        # may already hold the parent entity, so the read bypasses the
        # identity map; a vanished row is an explicit refusal.
        fresh = await load_execution_state_fresh_under_lock(db, UUID(str(parent_state.execution_id)))
        if fresh is None:
            raise WorkerContinuationRefused(
                "worker parent execution vanished under the snapshot lifecycle lock",
                error_code="subagent_worker_parent_missing",
                details={"worker_id": contract.worker_id},
            )
        fresh_input = getattr(fresh, "input_data", None)
        if isinstance(fresh_input, dict) and SUBAGENT_FORK_SNAPSHOT_INPUT_KEY in fresh_input:
            admitted[SUBAGENT_FORK_SNAPSHOT_INPUT_KEY] = fresh_input[SUBAGENT_FORK_SNAPSHOT_INPUT_KEY]
        else:
            admitted.pop(SUBAGENT_FORK_SNAPSHOT_INPUT_KEY, None)
            locator_uuid = None

    user_id = UUID(str(parent_state.user_id))
    active = await count_active_worker_executions(
        db, user_id=user_id, root_session_id=UUID(contract.effective_root_session_id)
    )
    if active >= contract.max_concurrent_workers:
        raise WorkerContinuationRefused(
            f"{active} subagent workers are active in this lineage; limit is {contract.max_concurrent_workers}",
            error_code=WORKER_CONTINUATION_QUOTA_REASON,
            details={"worker_id": contract.worker_id, "root_session_id": contract.effective_root_session_id},
        )
    return WorkerContinuationAdmission(
        input_data=admitted,
        parent_snapshot_session_id=locator_uuid,
        worker_id=contract.worker_id,
        active_before=active,
    )


async def worker_continuation_still_admissible(db: Any, *, state: Any) -> tuple[bool, str | None]:
    """Re-validate a queued worker continuation at the moment it would become runnable.

    A candidate row was admitted when it was CREATED. Between then and the
    moment a slot frees, the Owner may have stopped the lineage and other turns
    of the same lineage may have taken the quota. This is the last point before
    the row is published, so the current facts decide - a frozen old admission
    is not authority.

    Only ever refuses (never widens), so it is safe to evaluate under the
    session scope lock the promotion owner already holds: a race can leave the
    row deferred for the next promotion, never let a revoked one through.
    Returns ``(True, None)`` for every non-worker row.
    """
    input_data = getattr(state, "input_data", None)
    # Plain-path guard: a non-worker continuation must not touch worker modules.
    if not isinstance(input_data, dict) or not input_data.get("subagent_root_session_id"):
        return True, None
    try:
        contract = _worker_contract(state)
    except Exception:  # noqa: BLE001 - an unreadable contract is not admissible
        return False, "subagent_worker_contract_invalid"
    if contract is None:
        return True, None

    from sqlalchemy import and_, func, or_, select

    from kait_os_main.db_models.execution_state import ExecutionState
    from kait_os_main.services.execution.liveness_policy import is_owner_explicit_stop
    from kait_os_main.services.execution.subagent_worker_service import count_active_worker_executions

    user_id = UUID(str(state.user_id))
    execution_id = UUID(str(state.execution_id))

    # Task identity: the row must be a turn OF the worker its contract names.
    # A contract that does not belong to this row is not authority for it.
    row_session_id = str(getattr(state, "session_id", "") or "")
    if row_session_id and row_session_id != contract.worker_id:
        return False, "subagent_worker_task_identity_mismatch"

    # Owner stop anywhere in the ADMITTED lineage - the root conversation, every
    # ancestor session and the worker's own session - keeps a queued turn from
    # reviving work a person deliberately closed. Bounded by the lineage, not by
    # an arbitrary "latest N rows" window, and by causality: a stop that ended
    # before this worker was spawned cannot have been meant for it (an old stop
    # in the root conversation must not block every later worker forever). A
    # stop the delegating AI itself requested is not an Owner stop.
    lineage_sessions: list[UUID] = []
    for candidate in (
        contract.effective_root_session_id,
        *contract.effective_ancestor_session_ids,
        contract.parent_session_id,
        contract.worker_id,
    ):
        try:
            session_uuid = UUID(str(candidate))
        except (TypeError, ValueError):
            continue
        if session_uuid not in lineage_sessions:
            lineage_sessions.append(session_uuid)
    worker_session_uuid: UUID | None
    try:
        worker_session_uuid = UUID(str(contract.worker_id))
    except (TypeError, ValueError):
        worker_session_uuid = None
    worker_spawned_at = None
    if worker_session_uuid is not None:
        # The worker's first turn is its spawn (created_at is the DB clock and
        # coarser than the app-clock completed_at, which only widens the bound).
        worker_spawned_at = (
            await db.execute(
                select(func.min(ExecutionState.created_at)).where(
                    ExecutionState.session_id == worker_session_uuid,
                    ExecutionState.user_id == user_id,
                )
            )
        ).scalar_one_or_none()
    causal_conditions = []
    if worker_spawned_at is not None:
        stopped_at = func.coalesce(ExecutionState.completed_at, ExecutionState.updated_at)
        causal_conditions.append(
            or_(
                ExecutionState.session_id == worker_session_uuid,
                stopped_at >= worker_spawned_at,
            )
        )
    stopped_rows = (
        await db.execute(
            select(ExecutionState).where(
                and_(
                    ExecutionState.session_id.in_(lineage_sessions),
                    ExecutionState.execution_id != execution_id,
                    ExecutionState.error_info.is_not(None),
                    *causal_conditions,
                )
            )
        )
    ).scalars().all()
    for row in stopped_rows:
        if is_owner_explicit_stop(getattr(row, "error_info", None)):
            same_session = str(getattr(row, "session_id", "")) == contract.worker_id
            return False, (
                "subagent_worker_stopped_by_owner" if same_session else "subagent_lineage_stopped_by_owner"
            )

    # A deferred candidate is not runnable, so the canonical count does not
    # include it: publishing it would ADD one turn to the lineage. Counted under
    # the ROOT lineage mutex the drain owner takes before the session scope, so
    # two sibling promotions cannot both read "free" and both publish.
    active = await count_active_worker_executions(
        db, user_id=user_id, root_session_id=UUID(contract.effective_root_session_id)
    )
    if active >= contract.max_concurrent_workers:
        return False, WORKER_CONTINUATION_QUOTA_REASON
    return True, None


async def record_worker_continuation_deferral(
    db: Any,
    *,
    parent_state: Any,
    refusal: WorkerContinuationRefused,
    fact_kind: str,
    task_snapshot: dict[str, Any] | None,
    tool_context: dict[str, Any] | None,
    continuation_execution_id: Any,
) -> dict[str, Any]:
    """Journal the deferral on the parent execution (idempotent per continuation id).

    The record carries exactly what re-invoking the terminal notification
    owner needs (``task_snapshot`` + ``tool_context``); the fact itself stays
    where it was appended, and the continuation id stays deterministic, so
    promotion is exactly-once through the same idempotency keys.
    """
    from kait_os_main.services.execution.journal_writer import append_execution_event

    contract = _worker_contract(parent_state)
    data = {
        "reason": refusal.error_code,
        "details": dict(refusal.details or {}),
        "fact_kind": fact_kind,
        "root_session_id": contract.effective_root_session_id if contract is not None else None,
        "worker_id": contract.worker_id if contract is not None else None,
        "parent_execution_id": str(getattr(parent_state, "execution_id", "") or ""),
        "continuation_execution_id": str(continuation_execution_id or ""),
        "task_snapshot": dict(task_snapshot or {}),
        "tool_context": dict(tool_context or {}),
    }
    await append_execution_event(
        db,
        execution_id=str(parent_state.execution_id),
        event_type=WORKER_CONTINUATION_DEFERRED_EVENT,
        data=data,
        session_id=getattr(parent_state, "session_id", None),
        ai_instance_id=getattr(parent_state, "ai_instance_id", None),
        user_id=getattr(parent_state, "user_id", None),
        source=WORKER_CONTINUATION_DEFERRAL_SOURCE,
        idempotency_key=f"{WORKER_CONTINUATION_DEFERRED_EVENT}:{continuation_execution_id}",
    )
    return {"candidate_ready": False, "scheduled": False, "created": False, "deferred": True, "retry": True,
            "reason": refusal.error_code, "details": dict(refusal.details or {}),
            "continuation_execution_id": str(continuation_execution_id or "")}


async def promote_deferred_worker_continuations(*, root_session_id: Any, limit: int = 50) -> dict[str, Any]:
    """Slot release: re-drive every quota-deferred continuation of this lineage.

    Called after a worker turn of the lineage reached terminal. Each deferral
    is promoted by re-invoking the terminal notification owner with its stored
    snapshot/context: the fact append is idempotent, the continuation id is
    deterministic, and an already-existing candidate reports ``already_exists``,
    so a promotion can never duplicate a turn. A deferral that promoted (or
    that now has its candidate row) is marked promoted; one still over quota
    stays deferred for the next release.
    """
    from sqlalchemy import select

    from kait_os_main.db_models import database as db_runtime
    from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal
    from kait_os_main.db_models.execution_state import ExecutionState
    from kait_os_main.services.execution.journal_writer import append_execution_event
    from kait_os_main.services.execution.liveness_policy import is_explicit_user_stop

    root_text = str(root_session_id or "")
    report: dict[str, Any] = {"root_session_id": root_text, "examined": 0, "promoted": [], "still_deferred": [], "skipped": []}
    if not root_text:
        return report
    async with db_runtime.AsyncSessionLocal() as db:
        # The lineage predicate is applied in SQL BEFORE the limit: a busy
        # lineage elsewhere must never starve this one out of its own page.
        rows = (
            await db.execute(
                select(ExecutionEventJournal)
                .where(
                    ExecutionEventJournal.event_type == WORKER_CONTINUATION_DEFERRED_EVENT,
                    ExecutionEventJournal.payload["data"]["root_session_id"].as_string() == root_text,
                )
                .order_by(ExecutionEventJournal.created_at.asc(), ExecutionEventJournal.seq.asc())
                .limit(max(1, int(limit)))
            )
        ).scalars().all()
        pending: list[tuple[Any, dict[str, Any]]] = []
        for row in rows:
            payload = getattr(row, "payload", None)
            data = payload.get("data") if isinstance(payload, dict) and isinstance(payload.get("data"), dict) else (payload if isinstance(payload, dict) else {})
            continuation_id = str(data.get("continuation_execution_id") or "")
            if not continuation_id:
                continue
            already = await db.execute(
                select(ExecutionEventJournal.journal_id).where(
                    ExecutionEventJournal.execution_id == row.execution_id,
                    ExecutionEventJournal.idempotency_key == f"{WORKER_CONTINUATION_PROMOTED_EVENT}:{continuation_id}",
                ).limit(1)
            )
            if already.first() is not None:
                continue
            pending.append((row, data))
        for row, data in pending:
            report["examined"] += 1
            continuation_id = str(data.get("continuation_execution_id") or "")
            # The deferral's own parent must still admit a continuation: an
            # Owner stop after the deferral is not re-opened by a slot release.
            deferral_parent = await db.get(ExecutionState, UUID(str(data.get("parent_execution_id") or row.execution_id)))
            if deferral_parent is not None and is_explicit_user_stop(getattr(deferral_parent, "error_info", None)):
                report["skipped"].append({"continuation_execution_id": continuation_id, "reason": "parent_stopped_by_user"})
                continue
            existing = await db.get(ExecutionState, UUID(continuation_id))
            if existing is not None and str(getattr(existing, "status", "") or "").lower() != "pending":
                outcome = {"reason": "already_exists", "scheduled": False}
            else:
                outcome = await _redrive_deferred(data)
            reason = str(outcome.get("reason") or "")
            if outcome.get("deferred") or reason == WORKER_CONTINUATION_QUOTA_REASON:
                report["still_deferred"].append(continuation_id)
                continue
            if outcome.get("scheduled") or reason in {"already_exists", "candidate_created"} or outcome.get("candidate_ready"):
                await append_execution_event(
                    db,
                    execution_id=str(row.execution_id),
                    event_type=WORKER_CONTINUATION_PROMOTED_EVENT,
                    data={"continuation_execution_id": continuation_id, "outcome": {k: v for k, v in outcome.items() if k != "state"}},
                    session_id=getattr(row, "session_id", None),
                    ai_instance_id=getattr(row, "ai_instance_id", None),
                    user_id=getattr(row, "user_id", None),
                    source=WORKER_CONTINUATION_DEFERRAL_SOURCE,
                    idempotency_key=f"{WORKER_CONTINUATION_PROMOTED_EVENT}:{continuation_id}",
                )
                await db.commit()
                report["promoted"].append(continuation_id)
            else:
                report["skipped"].append({"continuation_execution_id": continuation_id, "reason": reason})
    return report


async def _redrive_deferred(data: dict[str, Any]) -> dict[str, Any]:
    fact_kind = str(data.get("fact_kind") or "tool_background_task")
    if fact_kind == "shell_output_match":
        from kait_os_main.services.execution.shell_background_task_continuation_scheduler import (
            emit_shell_output_match_notification,
        )

        return await emit_shell_output_match_notification(
            match_snapshot=dict(data.get("task_snapshot") or {}), tool_context=dict(data.get("tool_context") or {})
        )
    if fact_kind == "shell_background_task":
        from kait_os_main.services.execution.shell_background_task_continuation_scheduler import (
            emit_shell_background_task_terminal_notification,
        )

        return await emit_shell_background_task_terminal_notification(
            command_snapshot=dict(data.get("task_snapshot") or {}), tool_context=dict(data.get("tool_context") or {})
        )
    from kait_os_main.services.execution.tool_background_task_continuation_scheduler import (
        emit_tool_background_task_terminal_notification,
    )

    return await emit_tool_background_task_terminal_notification(
        task_snapshot=dict(data.get("task_snapshot") or {}), tool_context=dict(data.get("tool_context") or {})
    )


__all__ = [
    "WORKER_CONTINUATION_DEFERRED_EVENT",
    "worker_continuation_still_admissible",
    "WORKER_CONTINUATION_PROMOTED_EVENT",
    "WORKER_CONTINUATION_QUOTA_REASON",
    "promote_deferred_worker_continuations",
    "record_worker_continuation_deferral",
    "load_execution_state_fresh_under_lock",
    "WorkerContinuationAdmission",
    "WorkerContinuationRefused",
    "admit_worker_continuation",
    "lock_worker_lineage_root_scope",
]
