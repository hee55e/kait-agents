from __future__ import annotations

import logging
from copy import deepcopy
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5


from kait_os_main.crud.execution import crud_execution_state
from kait_os_main.core.execution.worker_fact_prompt import build_terminal_parent_worker_fact_continuation_user_message
from kait_os_main.services.execution import execution_recovery_continuations
from kait_os_main.services.execution.execution_backend import enqueue_graph_execution

from kait_os_main.services.execution.liveness_policy import is_explicit_user_stop
from kait_os_main.services.execution.goal_automatic_work_admission import (
    GOAL_AUTOMATION_METADATA_KEY,
    inherit_goal_automation_provenance,
)
from kait_os_main.services.execution.pipeline_interrupted_contract import is_terminal_execution_status
from kait_os_main.services.execution.session_runtime_state_events import (
    publish_session_runtime_state_event_snapshot,
)
from kait_os_main.services.execution.session_continuation_admission import (
    admit_session_continuation,
    PENDING_WORKER_WAKE_DISPOSITION_PARENT_STOPPED_BY_USER,
    claim_pending_worker_wake_reservation,
    dispose_pending_worker_wake_reservation_for_explicit_stop,
    get_pending_worker_wake_reservation,
    load_delegation_result_consumption_authority,
    lock_session_continuation_scope,
    mark_session_continuation_candidate,
    mark_session_continuation_enqueue_result,
    recover_session_continuations_on_startup,
    settle_pending_worker_wake_reservation,
    settle_reserved_worker_wake_for_consumed_result,
    suppress_consumed_worker_fact_continuation,
)
from kait_os_main.utils.text_coercion import coerce_optional_text

logger = logging.getLogger(__name__)

TERMINAL_PARENT_WORKER_FACT_CONTINUATION_SOURCE = "worker_fact_terminal_parent_continuation"
TERMINAL_PARENT_WORKER_FACT_CONTINUATION_METADATA_KEY = "worker_fact_terminal_parent_continuation"



DEFAULT_RECOVERABLE_CONTINUATION_BATCH_LIMIT = 100
SessionFactory = Callable[[], Any]
EnqueueExecution = Callable[[str], Awaitable[None]]


def coerce_worker_fact_uuid(value: Any) -> UUID | None:
    if value in (None, ""):
        return None
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (TypeError, ValueError):
        return None
















async def mutate_worker_input_data_for_user(
    *,
    db: Any,
    worker_state: Any,
    mutate: Callable[[dict[str, Any]], tuple[dict[str, Any], bool]],
    parent_scope_locked_session_id: UUID | None = None,
) -> bool | None:
    """Route real ORM writers through the central snapshot lifecycle owner.

    Lightweight unit-test doubles have no SQLAlchemy identity map or durable JSON
    storage. Their in-memory branch exercises only the pure mutation contract; every
    real ``AsyncSession`` path uses the authoritative post-lock reload owner.
    """

    from sqlalchemy.ext.asyncio import AsyncSession

    if not isinstance(db, AsyncSession):
        source = deepcopy(
            getattr(worker_state, "input_data", None)
            if isinstance(getattr(worker_state, "input_data", None), dict)
            else {}
        )
        replacement, changed = mutate(deepcopy(source))
        if not isinstance(replacement, dict) or not isinstance(changed, bool):
            raise RuntimeError("worker input_data mutator returned a noncanonical result")
        if not changed:
            if replacement != source:
                raise RuntimeError("worker input_data mutator changed data while reporting no-op")
            return False
        worker_state.input_data = deepcopy(replacement)
        flush = getattr(db, "flush", None)
        if callable(flush):
            await flush()
        return True

    from kait_os_main.services.execution.parent_session_snapshot_lifecycle import (
        mutate_execution_input_data_for_user,
    )

    worker_execution_id = coerce_worker_fact_uuid(getattr(worker_state, "execution_id", None))
    user_id = coerce_worker_fact_uuid(getattr(worker_state, "user_id", None))
    if worker_execution_id is None or user_id is None:
        raise RuntimeError("worker input_data mutation owner identity is invalid")
    return await mutate_execution_input_data_for_user(
        db,
        execution_id=worker_execution_id,
        user_id=user_id,
        mutate=mutate,
        parent_scope_locked_session_id=parent_scope_locked_session_id,
    )






















async def _claim_pending_worker_wake_if_reserved(
    *,
    db: Any,
    parent_state: Any,
    continuation_state: Any,
    worker_state: Any,
    worker_fact_data: dict[str, Any],
) -> dict[str, Any] | None:
    reservation = get_pending_worker_wake_reservation(parent_state)
    if not reservation or reservation.get("state") == "settled":
        return None
    return await claim_pending_worker_wake_reservation(
        db,
        parent_state=parent_state,
        continuation_state=continuation_state,
        worker_state=worker_state,
        worker_fact_data=worker_fact_data,
    )


def build_terminal_parent_worker_fact_continuation_execution_id(
    *,
    parent_execution_id: Any,
    worker_execution_id: Any,
    worker_status: Any,
) -> UUID:
    parent = coerce_optional_text(parent_execution_id) or "unknown-parent"
    worker = coerce_optional_text(worker_execution_id) or "unknown-worker"
    status = coerce_optional_text(worker_status) or "unknown-status"
    return uuid5(
        NAMESPACE_URL,
        f"kait:worker_fact_terminal_parent_continuation:{parent}:{worker}:{status}",
    )


def _build_continuation_metadata(
    *,
    parent_state: Any,
    worker_state: Any,
    worker_fact_data: dict[str, Any],
    continuation_execution_id: UUID,
) -> dict[str, Any]:
    result_ssot = worker_fact_data.get("result_ssot") if isinstance(worker_fact_data, dict) else None
    result_digest = worker_fact_data.get("result_digest") if isinstance(worker_fact_data, dict) else None
    worker_execution_id = str(getattr(worker_state, "execution_id", worker_fact_data.get("worker_execution_id", "")) or "")
    worker_ai_instance_id = str(
        getattr(worker_state, "ai_instance_id", worker_fact_data.get("worker_ai_instance_id", ""))
        or ""
    )
    worker_status = str(getattr(worker_state, "status", worker_fact_data.get("worker_status", "")) or "")
    ticket_id = str(worker_fact_data.get("ticket_id") or worker_execution_id or "")
    tool_call_id = worker_fact_data.get("tool_call_id")
    parent_user_id = str(getattr(parent_state, "user_id", "") or "")
    worker_started_at = worker_fact_data.get("worker_started_at") if isinstance(worker_fact_data, dict) else None
    worker_completed_at = worker_fact_data.get("worker_completed_at") if isinstance(worker_fact_data, dict) else None
    worker_elapsed_ms = worker_fact_data.get("worker_elapsed_ms") if isinstance(worker_fact_data, dict) else None
    worker_identity = worker_fact_data.get("worker_identity") if isinstance(worker_fact_data.get("worker_identity"), dict) else None
    return {
        "source": TERMINAL_PARENT_WORKER_FACT_CONTINUATION_SOURCE,
        "event_type": "worker_terminal",
        "actor": {
            "kind": "worker_fact",
            "origin": TERMINAL_PARENT_WORKER_FACT_CONTINUATION_SOURCE,
            "id": ticket_id,
            "account_id": parent_user_id,
            "name": "ai_network worker_fact",
        },
        TERMINAL_PARENT_WORKER_FACT_CONTINUATION_METADATA_KEY: {
            "event_type": "worker_terminal",
            "continuation_execution_id": str(continuation_execution_id),
            "parent_execution_id": str(getattr(parent_state, "execution_id", "") or ""),
            "parent_session_id": str(getattr(parent_state, "session_id", "") or ""),
            "parent_ai_instance_id": str(getattr(parent_state, "ai_instance_id", "") or ""),
            "worker_execution_id": worker_execution_id,
            "worker_ai_instance_id": worker_ai_instance_id,
            "worker_status": worker_status,
            "ticket_id": ticket_id,
            "tool_call_id": tool_call_id,
            "result_digest": result_digest,
            "result_ssot": result_ssot,
            "worker_started_at": worker_started_at,
            "worker_completed_at": worker_completed_at,
            "worker_elapsed_ms": worker_elapsed_ms,
            "worker_identity": dict(worker_identity) if isinstance(worker_identity, dict) else None,
            "idempotency_owner": "deterministic_execution_id",
        },
        "worker_fact_continuation": True,
        "worker_fact_result_ssot": result_ssot,
        "worker_fact_result_digest": result_digest,
        "is_meta": True,
        "visibility": "model_context",
        "user_visible_projection": False,
    }


def build_terminal_parent_worker_fact_continuation_input(
    *,
    parent_state: Any,
    worker_state: Any,
    worker_fact_data: dict[str, Any],
    continuation_execution_id: UUID,
) -> dict[str, Any]:
    metadata = _build_continuation_metadata(
        parent_state=parent_state,
        worker_state=worker_state,
        worker_fact_data=worker_fact_data,
        continuation_execution_id=continuation_execution_id,
    )
    goal_automation = inherit_goal_automation_provenance(
        parent_input_data=getattr(parent_state, "input_data", None),
        source=TERMINAL_PARENT_WORKER_FACT_CONTINUATION_SOURCE,
        parent_execution_id=getattr(parent_state, "execution_id", None),
        session_id=getattr(parent_state, "session_id", None),
    )
    if goal_automation is not None:
        metadata[GOAL_AUTOMATION_METADATA_KEY] = goal_automation
    return {
        "source": TERMINAL_PARENT_WORKER_FACT_CONTINUATION_SOURCE,
        "ai_instance_id": str(getattr(parent_state, "ai_instance_id", "") or ""),
        "session_id": str(getattr(parent_state, "session_id", "") or ""),
        "user_message": build_terminal_parent_worker_fact_continuation_user_message(worker_fact_data=worker_fact_data),
        "input_type": "text",
        "attachments": [],
        "metadata": metadata,
        "interrupt_mode": "save",
    }


def _get_existing_terminal_parent_continuation_id(worker_state: Any) -> UUID | None:
    input_data = getattr(worker_state, "input_data", None)
    if not isinstance(input_data, dict):
        return None
    metadata = input_data.get("metadata")
    if not isinstance(metadata, dict):
        return None
    delegation = metadata.get("delegation")
    if not isinstance(delegation, dict):
        return None
    return coerce_worker_fact_uuid(delegation.get("terminal_parent_worker_fact_continuation_execution_id"))


async def _load_parent_for_continuation_state(*, db: Any, continuation_state: Any) -> Any | None:
    input_data = getattr(continuation_state, "input_data", None)
    metadata = input_data.get("metadata") if isinstance(input_data, dict) else None
    linkage = (
        metadata.get(TERMINAL_PARENT_WORKER_FACT_CONTINUATION_METADATA_KEY)
        if isinstance(metadata, dict)
        else None
    )
    parent_execution_id = coerce_worker_fact_uuid(linkage.get("parent_execution_id")) if isinstance(linkage, dict) else None
    if parent_execution_id is None:
        return None
    return await crud_execution_state.get_execution_state(db, parent_execution_id)


async def _delete_continuation_state_if_present(*, db: Any, continuation_execution_id: UUID) -> None:
    delete_fn = getattr(db, "delete", None)
    if not callable(delete_fn):
        return
    try:
        state = await crud_execution_state.get_execution_state(db, continuation_execution_id)
    except Exception:
        return
    if state is None:
        return
    maybe_awaitable = delete_fn(state)
    if hasattr(maybe_awaitable, "__await__"):
        await maybe_awaitable


async def _mark_terminal_parent_continuation_enqueue_failed(
    *,
    db: Any,
    continuation_execution_id: UUID,
    error: BaseException,
) -> None:
    try:
        state = await crud_execution_state.get_execution_state(db, continuation_execution_id)
    except Exception:
        state = None
    if state is None:
        return
    state.status = "failed"
    retry_count = int(getattr(state, "retry_count", 0) or 0)
    state.error_info = {
        "message": str(error) or error.__class__.__name__,
        "code": "WORKER_FACT_CONTINUATION_ENQUEUE_FAILED",
        "source": TERMINAL_PARENT_WORKER_FACT_CONTINUATION_SOURCE,
        "recoverable": True,
        "retry_count": retry_count,
        "failed_at": datetime.now(UTC).isoformat(),
    }
    flush = getattr(db, "flush", None)
    if callable(flush):
        await flush()


async def _mark_terminal_parent_continuation_enqueued(
    *,
    db: Any,
    worker_state: Any,
    continuation_execution_id: UUID,
    parent_scope_locked_session_id: UUID | None = None,
) -> None:
    enqueued_at = datetime.now(UTC).isoformat()

    def _mutate(input_data: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        metadata = input_data.get("metadata")
        if not isinstance(metadata, dict):
            return input_data, False
        metadata = dict(metadata)
        delegation = metadata.get("delegation")
        if not isinstance(delegation, dict):
            return input_data, False
        delegation = dict(delegation)
        delegation["terminal_parent_worker_fact_continuation_execution_id"] = str(
            continuation_execution_id
        )
        delegation["terminal_parent_worker_fact_continuation_enqueued_at"] = enqueued_at
        metadata["delegation"] = delegation
        input_data["metadata"] = metadata
        return input_data, True

    await mutate_worker_input_data_for_user(
        db=db,
        worker_state=worker_state,
        mutate=_mutate,
        parent_scope_locked_session_id=parent_scope_locked_session_id,
    )


async def _clear_terminal_parent_continuation_retry_error(
    *,
    db: Any,
    continuation_execution_id: UUID,
) -> Any | None:
    try:
        state = await crud_execution_state.get_execution_state(db, continuation_execution_id)
    except Exception:
        return None
    if state is None:
        return None
    state.error_info = None
    flush = getattr(db, "flush", None)
    if callable(flush):
        await flush()
    return state


def _worker_execution_id_from_continuation_state(state: Any) -> UUID | None:
    input_data = getattr(state, "input_data", None)
    metadata = input_data.get("metadata") if isinstance(input_data, dict) else None
    continuation = (
        metadata.get(TERMINAL_PARENT_WORKER_FACT_CONTINUATION_METADATA_KEY)
        if isinstance(metadata, dict)
        else None
    )
    if not isinstance(continuation, dict):
        return None
    return coerce_worker_fact_uuid(continuation.get("worker_execution_id"))


async def _publish_continuation_snapshot_best_effort(*, db: Any, state: Any) -> None:
    user_id = coerce_worker_fact_uuid(getattr(state, "user_id", None))
    session_id = coerce_worker_fact_uuid(getattr(state, "session_id", None))
    ai_instance_id = coerce_worker_fact_uuid(getattr(state, "ai_instance_id", None))
    execution_id = coerce_worker_fact_uuid(getattr(state, "execution_id", None))
    if not all([user_id, session_id, ai_instance_id, execution_id]):
        return
    try:
        await publish_session_runtime_state_event_snapshot(
            db=db,
            user_id=user_id,
            session_id=session_id,
            source=TERMINAL_PARENT_WORKER_FACT_CONTINUATION_SOURCE,
            execution_id=execution_id,
            owner_profile_id=ai_instance_id,
        )
    except Exception as exc:
        logger.debug("[WorkerFactContinuation] failed to publish retry state snapshot: %s", exc)


async def recover_recoverable_terminal_parent_worker_fact_continuations(
    *,
    session_factory: SessionFactory | None = None,
    enqueue_execution: EnqueueExecution | None = None,
    batch_limit: int = DEFAULT_RECOVERABLE_CONTINUATION_BATCH_LIMIT,
) -> dict[str, Any]:
    """Recover queue-stranded worker-fact continuations through the session owner.

    Legacy FAILED/PENDING retry rows are migrated to durable admission candidates.
    The shared startup owner then admits, defers, and conditionally enqueues them;
    this path no longer publishes directly around session single-flight admission.
    """

    if session_factory is None:
        from kait_os_main.db_models.database import AsyncSessionLocal

        session_factory = AsyncSessionLocal
    enqueue = enqueue_execution or enqueue_graph_execution
    normalized_limit = max(1, int(batch_limit))
    report: dict[str, Any] = {
        "candidate_count": 0,
        "claimed_count": 0,
        "deferred_count": 0,
        "enqueued_count": 0,
        "enqueue_failures": [],
        "admission_recovery": [],
        "suppressed_execution_ids": [],
    }

    async with session_factory() as db:
        candidates = await execution_recovery_continuations.list_recoverable_worker_fact_continuation_enqueue_failures(
            db,
            limit=normalized_limit,
        )
        candidate_snapshots = {
            UUID(str(state.execution_id)): (
                (coerce_optional_text(getattr(state, "status", None)) or "").lower(),
                coerce_optional_text((getattr(state, "error_info", None) or {}).get("code"))
                if isinstance(getattr(state, "error_info", None), dict)
                else None,
            )
            for state in candidates
        }
    candidate_ids = list(candidate_snapshots)
    report["candidate_count"] = len(candidate_ids)

    for continuation_execution_id in candidate_ids:
        candidate_status, candidate_error_code = candidate_snapshots[continuation_execution_id]
        async with session_factory() as db:
            continuation_state = await crud_execution_state.get_execution_state(
                db,
                continuation_execution_id,
            )
            if continuation_state is None:
                await db.rollback()
                continue
            continuation_user_id = coerce_worker_fact_uuid(getattr(continuation_state, "user_id", None))
            continuation_session_id = coerce_worker_fact_uuid(getattr(continuation_state, "session_id", None))
            continuation_ai_id = coerce_worker_fact_uuid(getattr(continuation_state, "ai_instance_id", None))
            if not all((continuation_user_id, continuation_session_id, continuation_ai_id)):
                await db.rollback()
                continue
            await lock_session_continuation_scope(
                db,
                user_id=continuation_user_id,
                session_id=continuation_session_id,
                ai_instance_id=continuation_ai_id,
            )
            await db.refresh(continuation_state)

            current_status = (coerce_optional_text(getattr(continuation_state, "status", None)) or "").lower()
            current_error_code = (
                coerce_optional_text((getattr(continuation_state, "error_info", None) or {}).get("code"))
                if isinstance(getattr(continuation_state, "error_info", None), dict)
                else None
            )
            if (
                candidate_status == "failed"
                and candidate_error_code == "WORKER_FACT_CONTINUATION_ENQUEUE_FAILED"
            ):
                if not (
                    current_status == "failed"
                    and current_error_code == "WORKER_FACT_CONTINUATION_ENQUEUE_FAILED"
                ):
                    await db.rollback()
                    continue
                claimed = await execution_recovery_continuations.claim_recoverable_worker_fact_continuation_retry(
                    db,
                    execution_id=continuation_execution_id,
                )
                if not claimed:
                    await db.rollback()
                    continue
                await db.refresh(continuation_state)
            elif (
                candidate_status == "pending"
                and candidate_error_code == "WORKER_FACT_CONTINUATION_ENQUEUE_RETRYING"
            ):
                if not (
                    current_status == "pending"
                    and current_error_code == "WORKER_FACT_CONTINUATION_ENQUEUE_RETRYING"
                ):
                    await db.rollback()
                    continue
            else:
                await db.rollback()
                continue

            worker_execution_id = _worker_execution_id_from_continuation_state(continuation_state)
            worker_state = (
                await crud_execution_state.get_execution_state(db, worker_execution_id)
                if worker_execution_id is not None
                else None
            )
            parent_state = await _load_parent_for_continuation_state(
                db=db,
                continuation_state=continuation_state,
            )
            if worker_state is not None and parent_state is not None:
                _parent, _worker, consumed = await load_delegation_result_consumption_authority(
                    db,
                    parent_state=parent_state,
                    worker_state=worker_state,
                )
                if consumed:
                    suppressed = await suppress_consumed_worker_fact_continuation(
                        db,
                        state=continuation_state,
                    )
                    if not suppressed:
                        raise RuntimeError(
                            "consumed worker-fact recovery candidate could not be suppressed"
                        )
                    await db.commit()
                    report["suppressed_execution_ids"].append(str(continuation_execution_id))
                    continue

            continuation_state.input_data = mark_session_continuation_candidate(
                continuation_state.input_data
                if isinstance(getattr(continuation_state, "input_data", None), dict)
                else {},
                source=TERMINAL_PARENT_WORKER_FACT_CONTINUATION_SOURCE,
            )
            await db.flush()
            await db.commit()
            report["claimed_count"] += 1

        admission_report = await recover_session_continuations_on_startup(
            session_factory=session_factory,
            enqueue_execution=enqueue,
            batch_limit=1,
            execution_ids=[continuation_execution_id],
        )
        report["admission_recovery"].append(admission_report)
        enqueue_failures = list(admission_report.get("enqueue_failures") or [])
        if enqueue_failures:
            async with session_factory() as db:
                error = RuntimeError(str(enqueue_failures[0].get("error") or "queue unavailable"))
                await _mark_terminal_parent_continuation_enqueue_failed(
                    db=db,
                    continuation_execution_id=continuation_execution_id,
                    error=error,
                )
                await db.commit()
            report["enqueue_failures"].extend(enqueue_failures)
            continue

        enqueued_ids = set(admission_report.get("enqueued_execution_ids") or [])
        was_enqueued = str(continuation_execution_id) in enqueued_ids
        async with session_factory() as db:
            continuation_state = await _clear_terminal_parent_continuation_retry_error(
                db=db,
                continuation_execution_id=continuation_execution_id,
            )
            if was_enqueued:
                worker_execution_id = _worker_execution_id_from_continuation_state(continuation_state)
                worker_state = None
                if worker_execution_id is not None:
                    try:
                        worker_state = await crud_execution_state.get_execution_state(db, worker_execution_id)
                    except Exception:
                        worker_state = None
                if worker_state is not None:
                    await _mark_terminal_parent_continuation_enqueued(
                        db=db,
                        worker_state=worker_state,
                        continuation_execution_id=continuation_execution_id,
                    )
            if continuation_state is not None:
                await _publish_continuation_snapshot_best_effort(db=db, state=continuation_state)
            await db.commit()

        if was_enqueued:
            report["enqueued_count"] += 1
        else:
            report["deferred_count"] += 1

    return report


async def schedule_terminal_parent_worker_fact_continuation(
    *,
    db: Any,
    parent_state: Any,
    worker_state: Any,
    worker_fact_data: dict[str, Any],
    disposition_session_factory: SessionFactory | None = None,
    enqueue_execution: EnqueueExecution | None = None,
) -> dict[str, Any]:
    """Create one same-session parent-AI continuation for a worker_fact that arrived after parent terminality.

    This is not worker re-delegation and not the old synthetic completion bubble.
    It starts a new parent execution whose prompt projection references the worker_fact result SSOT.
    """

    enqueue = enqueue_execution or enqueue_graph_execution

    parent_status = coerce_optional_text(getattr(parent_state, "status", None))
    if not is_terminal_execution_status(parent_status):
        return {"scheduled": False, "reason": "parent_not_terminal"}
    cohort_receipt = (
        worker_fact_data.get("evidence_cohort")
        if isinstance(worker_fact_data, dict)
        else None
    )
    if isinstance(cohort_receipt, dict):
        return {
            "scheduled": False,
            "reason": "evidence_cohort_barrier",
            "cohort_id": cohort_receipt.get("cohort_id"),
            "outstanding_required_count": cohort_receipt.get("outstanding_required_count"),
            "synthesis_status": cohort_receipt.get("synthesis_status"),
            "synthesis_execution_id": cohort_receipt.get("synthesis_execution_id"),
        }

    parent_execution_id = coerce_worker_fact_uuid(getattr(parent_state, "execution_id", None))
    parent_session_id = coerce_worker_fact_uuid(getattr(parent_state, "session_id", None))
    parent_ai_id = coerce_worker_fact_uuid(getattr(parent_state, "ai_instance_id", None))
    parent_user_id = coerce_worker_fact_uuid(getattr(parent_state, "user_id", None))
    worker_execution_id = coerce_worker_fact_uuid(getattr(worker_state, "execution_id", worker_fact_data.get("worker_execution_id")))
    if not all([parent_execution_id, parent_session_id, parent_ai_id, parent_user_id, worker_execution_id]):
        return {"scheduled": False, "reason": "missing_required_parent_or_worker_identity"}

    worker_user_id = coerce_worker_fact_uuid(getattr(worker_state, "user_id", None))
    if worker_user_id != parent_user_id:
        return {"scheduled": False, "reason": "worker_parent_owner_mismatch"}

    worker_input_data = getattr(worker_state, "input_data", None)
    worker_metadata = worker_input_data.get("metadata") if isinstance(worker_input_data, dict) else None
    delegation = worker_metadata.get("delegation") if isinstance(worker_metadata, dict) else None
    if not isinstance(delegation, dict):
        return {"scheduled": False, "reason": "worker_delegation_linkage_missing"}
    if coerce_optional_text(worker_input_data.get("source") if isinstance(worker_input_data, dict) else None) != "agent_delegate_tool":
        return {"scheduled": False, "reason": "worker_delegation_source_invalid"}
    if coerce_worker_fact_uuid(delegation.get("parent_execution_id")) != parent_execution_id:
        return {"scheduled": False, "reason": "worker_parent_execution_mismatch"}
    delegated_parent_session_id = coerce_worker_fact_uuid(delegation.get("parent_session_id"))
    if delegated_parent_session_id is not None and delegated_parent_session_id != parent_session_id:
        return {"scheduled": False, "reason": "worker_parent_session_mismatch"}
    delegated_parent_ai_id = coerce_worker_fact_uuid(delegation.get("caller_ai_id") or delegation.get("parent_ai_id"))
    if delegated_parent_ai_id is not None and delegated_parent_ai_id != parent_ai_id:
        return {"scheduled": False, "reason": "worker_parent_ai_mismatch"}
    delegated_target_ai_id = coerce_worker_fact_uuid(delegation.get("target_ai_id"))
    worker_ai_id = coerce_worker_fact_uuid(getattr(worker_state, "ai_instance_id", None))
    if delegated_target_ai_id is not None and delegated_target_ai_id != worker_ai_id:
        return {"scheduled": False, "reason": "worker_target_ai_mismatch"}
    if coerce_worker_fact_uuid(worker_fact_data.get("parent_execution_id")) != parent_execution_id:
        return {"scheduled": False, "reason": "worker_fact_parent_execution_mismatch"}
    if coerce_worker_fact_uuid(worker_fact_data.get("worker_execution_id")) != worker_execution_id:
        return {"scheduled": False, "reason": "worker_fact_execution_mismatch"}
    delegated_tool_call_id = coerce_optional_text(delegation.get("parent_tool_call_id"))
    worker_fact_tool_call_id = coerce_optional_text(worker_fact_data.get("tool_call_id"))
    if not delegated_tool_call_id or delegated_tool_call_id != worker_fact_tool_call_id:
        return {"scheduled": False, "reason": "worker_fact_tool_call_mismatch"}
    if is_explicit_user_stop(getattr(worker_state, "error_info", None)):
        # A direct per-worker stop from Studio is authoritative for this exact
        # delegated branch. It must not later auto-wake the Parent as if a normal
        # result arrived; keep the durable worker journal/status, but close the
        # matching reservation when one exists.
        disposition = None
        if get_pending_worker_wake_reservation(parent_state):
            if disposition_session_factory is None:
                return {"scheduled": False, "reason": "worker_explicit_stop_disposition_unavailable"}
            try:
                async with disposition_session_factory() as disposition_db:
                    disposition = (
                        await dispose_pending_worker_wake_reservation_for_explicit_stop(
                            disposition_db,
                            parent_execution_id=parent_execution_id,
                            worker_execution_id=worker_execution_id,
                            worker_fact_data=worker_fact_data,
                            reason=PENDING_WORKER_WAKE_DISPOSITION_PARENT_STOPPED_BY_USER,
                        )
                    )
                    await disposition_db.commit()
            except Exception as exc:
                logger.warning(
                    "Failed to disposition pending worker wake after explicit worker stop "
                    "(parent=%s worker=%s): %s",
                    parent_execution_id,
                    worker_execution_id,
                    exc,
                )
                return {"scheduled": False, "reason": "worker_explicit_stop_disposition_failed"}
        return {
            "scheduled": False,
            "reason": "worker_stopped_by_user",
            "reservation_disposition": disposition,
        }

    # Terminal is not the same as "ready for more work". Validate the exact
    # worker/parent/fact linkage before allowing an explicit stop to disposition
    # the signed reservation; an unrelated worker fact must not release it.
    if is_explicit_user_stop(getattr(parent_state, "error_info", None)):
        # Explicit-stop disposition remains a distinct durable owner from manual fetch.
        disposition = None
        if get_pending_worker_wake_reservation(parent_state):
            if disposition_session_factory is None:
                from kait_os_main.db_models.database import AsyncSessionLocal

                disposition_session_factory = AsyncSessionLocal
            try:
                async with disposition_session_factory() as disposition_db:
                    disposition = (
                        await dispose_pending_worker_wake_reservation_for_explicit_stop(
                            disposition_db,
                            parent_execution_id=parent_execution_id,
                            worker_execution_id=worker_execution_id,
                            worker_fact_data=worker_fact_data,
                            reason=PENDING_WORKER_WAKE_DISPOSITION_PARENT_STOPPED_BY_USER,
                        )
                    )
                    await disposition_db.commit()
            except Exception as exc:
                logger.warning(
                    "[WorkerFactContinuation] explicit-stop disposition failed closed: %s",
                    exc,
                )
                disposition = {
                    "disposed": False,
                    "reason": "explicit_stop_disposition_failed",
                    "error_type": type(exc).__name__,
                }
        return {
            "scheduled": False,
            "reason": PENDING_WORKER_WAKE_DISPOSITION_PARENT_STOPPED_BY_USER,
            "reservation_disposition": disposition,
        }

    parent_state, worker_state, result_consumed = (
        await load_delegation_result_consumption_authority(
            db,
            parent_state=parent_state,
            worker_state=worker_state,
        )
    )
    existing_marker = _get_existing_terminal_parent_continuation_id(worker_state)
    continuation_execution_id = existing_marker or build_terminal_parent_worker_fact_continuation_execution_id(
        parent_execution_id=parent_execution_id,
        worker_execution_id=worker_execution_id,
        worker_status=getattr(worker_state, "status", worker_fact_data.get("worker_status")),
    )
    if result_consumed:
        # Consumption correctness is fail-closed: an authority read failure must
        # not be reinterpreted as a missing row / creation-suppressed outcome.
        existing_state = await crud_execution_state.get_execution_state(
            db,
            continuation_execution_id,
        )
    else:
        existing_state = None
        try:
            existing_state = await crud_execution_state.get_execution_state(
                db,
                continuation_execution_id,
            )
        except Exception:
            existing_state = None

    if result_consumed:
        existing_status = coerce_optional_text(getattr(existing_state, "status", None))
        normalized_existing_status = (existing_status or "").lower()
        reservation_disposition: dict[str, Any] | None = None
        if existing_state is None:
            reservation_disposition = await settle_reserved_worker_wake_for_consumed_result(
                db,
                parent_state=parent_state,
                worker_state=worker_state,
            )
        elif normalized_existing_status in {"", "pending"}:
            suppressed = await suppress_consumed_worker_fact_continuation(
                db,
                state=existing_state,
            )
            if not suppressed:
                raise RuntimeError(
                    "consumed worker-fact continuation changed before scheduler suppression"
                )
        commit = getattr(db, "commit", None)
        if callable(commit):
            await commit()
        if existing_state is not None and normalized_existing_status in {"", "pending"}:
            await _publish_continuation_snapshot_best_effort(db=db, state=existing_state)
        return {
            "scheduled": False,
            "reason": "worker_result_manually_consumed",
            "consumption_state": "consumed",
            "continuation_state": (
                "suppressed_before_start"
                if existing_state is not None and normalized_existing_status in {"", "pending"}
                else "already_running"
                if normalized_existing_status == "running"
                else "already_terminal"
                if existing_state is not None
                else "suppressed_before_creation"
            ),
            "reservation_disposition": reservation_disposition,
        }

    if existing_marker is not None:
        return {
            "scheduled": False,
            "reason": "already_marked",
            "execution_id": str(existing_marker),
        }
    if existing_state is not None:
        existing_status = coerce_optional_text(getattr(existing_state, "status", None))
        normalized_existing_status = (existing_status or "").lower()
        if normalized_existing_status == "failed":
            claimed = await execution_recovery_continuations.claim_recoverable_worker_fact_continuation_retry(
                db,
                execution_id=continuation_execution_id,
            )
            if not claimed:
                return {
                    "scheduled": False,
                    "reason": "recoverable_continuation_retry_claim_not_acquired",
                    "execution_id": str(continuation_execution_id),
                }
            continuation_state = await crud_execution_state.get_execution_state(
                db,
                continuation_execution_id,
            )
            if continuation_state is None:
                return {
                    "scheduled": False,
                    "reason": "recoverable_continuation_retry_state_missing",
                    "execution_id": str(continuation_execution_id),
                }
            continuation_state.input_data = mark_session_continuation_candidate(
                continuation_state.input_data
                if isinstance(getattr(continuation_state, "input_data", None), dict)
                else {},
                source=TERMINAL_PARENT_WORKER_FACT_CONTINUATION_SOURCE,
            )
            await _claim_pending_worker_wake_if_reserved(
                db=db,
                parent_state=parent_state,
                continuation_state=continuation_state,
                worker_state=worker_state,
                worker_fact_data=worker_fact_data,
            )
            decision = await admit_session_continuation(
                db,
                state=continuation_state,
            )
            commit = getattr(db, "commit", None)
            if callable(commit):
                await commit()
            if not decision.should_enqueue:
                return {
                    "scheduled": True,
                    "reason": "recoverable_terminal_parent_worker_fact_continuation_deferred",
                    "execution_id": str(continuation_execution_id),
                    "admission_state": decision.state,
                    "blocking_execution_id": (
                        str(decision.blocking_execution_id)
                        if decision.blocking_execution_id is not None
                        else None
                    ),
                }
            claim_token = decision.publication_claim_token
            claim_generation = decision.publication_process_generation
            if claim_token is None or claim_generation is None:
                raise RuntimeError("worker continuation queue publication is missing its durable claim")
            try:
                await enqueue(str(continuation_execution_id))
            except Exception as exc:
                await mark_session_continuation_enqueue_result(
                    db,
                    execution_id=continuation_execution_id,
                    claim_token=claim_token,
                    process_generation=claim_generation,
                    error=exc,
                )
                await _mark_terminal_parent_continuation_enqueue_failed(
                    db=db,
                    continuation_execution_id=continuation_execution_id,
                    error=exc,
                )
                if callable(commit):
                    await commit()
                raise
            await mark_session_continuation_enqueue_result(
                db,
                execution_id=continuation_execution_id,
                claim_token=claim_token,
                process_generation=claim_generation,
                error=None,
            )
            continuation_state = await _clear_terminal_parent_continuation_retry_error(
                db=db,
                continuation_execution_id=continuation_execution_id,
            )
            await _mark_terminal_parent_continuation_enqueued(
                db=db,
                worker_state=worker_state,
                continuation_execution_id=continuation_execution_id,
            )
            if continuation_state is not None:
                await _publish_continuation_snapshot_best_effort(db=db, state=continuation_state)
            commit = getattr(db, "commit", None)
            if callable(commit):
                await commit()
            return {
                "scheduled": True,
                "reason": "recoverable_terminal_parent_worker_fact_continuation_retried",
                "execution_id": str(continuation_execution_id),
                "events_url": f"/api/execution/events/{continuation_execution_id}",
                "status_url": f"/api/execution/status/{continuation_execution_id}",
            }
        if normalized_existing_status in {"", "pending"}:
            existing_state.input_data = mark_session_continuation_candidate(
                existing_state.input_data
                if isinstance(getattr(existing_state, "input_data", None), dict)
                else {},
                source=TERMINAL_PARENT_WORKER_FACT_CONTINUATION_SOURCE,
            )
            await _claim_pending_worker_wake_if_reserved(
                db=db,
                parent_state=parent_state,
                continuation_state=existing_state,
                worker_state=worker_state,
                worker_fact_data=worker_fact_data,
            )
            decision = await admit_session_continuation(
                db,
                state=existing_state,
            )
            commit = getattr(db, "commit", None)
            if callable(commit):
                await commit()
            if not decision.should_enqueue:
                return {
                    "scheduled": True,
                    "reason": "existing_terminal_parent_worker_fact_continuation_deferred",
                    "execution_id": str(continuation_execution_id),
                    "admission_state": decision.state,
                    "blocking_execution_id": (
                        str(decision.blocking_execution_id)
                        if decision.blocking_execution_id is not None
                        else None
                    ),
                }
            claim_token = decision.publication_claim_token
            claim_generation = decision.publication_process_generation
            if claim_token is None or claim_generation is None:
                raise RuntimeError("worker continuation queue publication is missing its durable claim")
            try:
                await publish_session_runtime_state_event_snapshot(
                    db=db,
                    user_id=parent_user_id,
                    session_id=parent_session_id,
                    source=TERMINAL_PARENT_WORKER_FACT_CONTINUATION_SOURCE,
                    execution_id=continuation_execution_id,
                    owner_profile_id=parent_ai_id,
                )
            except Exception as exc:
                logger.debug("[WorkerFactContinuation] failed to publish existing state snapshot: %s", exc)
            try:
                await enqueue(str(continuation_execution_id))
            except Exception as exc:
                await mark_session_continuation_enqueue_result(
                    db,
                    execution_id=continuation_execution_id,
                    claim_token=claim_token,
                    process_generation=claim_generation,
                    error=exc,
                )
                await _mark_terminal_parent_continuation_enqueue_failed(
                    db=db,
                    continuation_execution_id=continuation_execution_id,
                    error=exc,
                )
                commit = getattr(db, "commit", None)
                if callable(commit):
                    await commit()
                raise
            await mark_session_continuation_enqueue_result(
                db,
                execution_id=continuation_execution_id,
                claim_token=claim_token,
                process_generation=claim_generation,
                error=None,
            )
            await _mark_terminal_parent_continuation_enqueued(
                db=db,
                worker_state=worker_state,
                continuation_execution_id=continuation_execution_id,
            )
            commit = getattr(db, "commit", None)
            if callable(commit):
                await commit()
            return {
                "scheduled": True,
                "reason": "existing_terminal_parent_worker_fact_continuation_enqueued",
                "execution_id": str(continuation_execution_id),
                "events_url": f"/api/execution/events/{continuation_execution_id}",
                "status_url": f"/api/execution/status/{continuation_execution_id}",
            }
        claim_result = await _claim_pending_worker_wake_if_reserved(
            db=db,
            parent_state=parent_state,
            continuation_state=existing_state,
            worker_state=worker_state,
            worker_fact_data=worker_fact_data,
        )
        if claim_result is not None and is_terminal_execution_status(
            getattr(existing_state, "status", None)
        ):
            await settle_pending_worker_wake_reservation(
                db,
                continuation_state=existing_state,
                terminal_status=getattr(existing_state, "status", None),
            )
        await _mark_terminal_parent_continuation_enqueued(
            db=db,
            worker_state=worker_state,
            continuation_execution_id=continuation_execution_id,
            parent_scope_locked_session_id=parent_session_id,
        )
        commit = getattr(db, "commit", None)
        if callable(commit):
            await commit()
        return {
            "scheduled": False,
            "reason": "already_exists",
            "execution_id": str(continuation_execution_id),
        }

    input_data = mark_session_continuation_candidate(
        build_terminal_parent_worker_fact_continuation_input(
            parent_state=parent_state,
            worker_state=worker_state,
            worker_fact_data=worker_fact_data,
            continuation_execution_id=continuation_execution_id,
        ),
        source=TERMINAL_PARENT_WORKER_FACT_CONTINUATION_SOURCE,
    )
    continuation_state = await crud_execution_state.create_execution_state(
        db=db,
        execution_id=continuation_execution_id,
        session_id=parent_session_id,
        ai_instance_id=parent_ai_id,
        user_id=parent_user_id,
        input_data=input_data,
    )
    await _claim_pending_worker_wake_if_reserved(
        db=db,
        parent_state=parent_state,
        continuation_state=continuation_state,
        worker_state=worker_state,
        worker_fact_data=worker_fact_data,
    )
    decision = await admit_session_continuation(
        db,
        state=continuation_state,
    )
    commit = getattr(db, "commit", None)
    if callable(commit):
        await commit()
    if not decision.should_enqueue:
        return {
            "scheduled": True,
            "reason": "terminal_parent_worker_fact_continuation_deferred",
            "execution_id": str(continuation_execution_id),
            "admission_state": decision.state,
            "blocking_execution_id": (
                str(decision.blocking_execution_id)
                if decision.blocking_execution_id is not None
                else None
            ),
        }

    claim_token = decision.publication_claim_token
    claim_generation = decision.publication_process_generation
    if claim_token is None or claim_generation is None:
        raise RuntimeError("worker continuation queue publication is missing its durable claim")

    try:
        await enqueue(str(continuation_execution_id))
    except Exception as exc:
        await mark_session_continuation_enqueue_result(
            db,
            execution_id=continuation_execution_id,
            claim_token=claim_token,
            process_generation=claim_generation,
            error=exc,
        )
        await _mark_terminal_parent_continuation_enqueue_failed(
            db=db,
            continuation_execution_id=continuation_execution_id,
            error=exc,
        )
        if callable(commit):
            await commit()
        raise

    try:
        await publish_session_runtime_state_event_snapshot(
            db=db,
            user_id=parent_user_id,
            session_id=parent_session_id,
            source=TERMINAL_PARENT_WORKER_FACT_CONTINUATION_SOURCE,
            execution_id=continuation_execution_id,
            owner_profile_id=parent_ai_id,
        )
    except Exception as exc:
        logger.debug("[WorkerFactContinuation] failed to publish state snapshot: %s", exc)

    await mark_session_continuation_enqueue_result(
        db,
        execution_id=continuation_execution_id,
        claim_token=claim_token,
        process_generation=claim_generation,
        error=None,
    )
    await _mark_terminal_parent_continuation_enqueued(
        db=db,
        worker_state=worker_state,
        continuation_execution_id=continuation_execution_id,
    )
    if callable(commit):
        await commit()
    return {
        "scheduled": True,
        "reason": "terminal_parent_worker_fact_continuation_enqueued",
        "execution_id": str(continuation_execution_id),
        "events_url": f"/api/execution/events/{continuation_execution_id}",
        "status_url": f"/api/execution/status/{continuation_execution_id}",
    }


__all__ = [
    "coerce_worker_fact_uuid",
    "mutate_worker_input_data_for_user",
    "DEFAULT_RECOVERABLE_CONTINUATION_BATCH_LIMIT",
    "TERMINAL_PARENT_WORKER_FACT_CONTINUATION_METADATA_KEY",
    "TERMINAL_PARENT_WORKER_FACT_CONTINUATION_SOURCE",
    "build_terminal_parent_worker_fact_continuation_execution_id",
    "build_terminal_parent_worker_fact_continuation_input",
    "build_terminal_parent_worker_fact_continuation_user_message",
    "is_terminal_execution_status",
    "recover_recoverable_terminal_parent_worker_fact_continuations",
    "schedule_terminal_parent_worker_fact_continuation",
]
