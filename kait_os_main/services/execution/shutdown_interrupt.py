from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any

from kait_os_main.core.common.interrupted_policy import (
    build_resume_intent,
    classify_interrupted_reason,
)
from kait_os_main.crud.execution import crud_execution_state
from kait_os_main.db_models.execution_state import ExecutionStatus
from kait_os_main.services.execution.execution_backend import get_inprocess_task
from kait_os_main.services.execution.journal_writer import append_execution_event
from kait_os_main.services.execution.session_runtime_state_events import (
    publish_session_runtime_state_event_snapshot,
)
from kait_os_main.services.execution.state_transition_mutator import mark_status_update_state
from kait_os_main.services.execution.status_transition_service import (
    append_status_transition_journal_events,
    build_terminalized_lease_identity,
)

logger = logging.getLogger(__name__)

BACKEND_SHUTDOWN_INTERRUPT_REASON = "backend_shutdown"
BACKEND_SHUTDOWN_INTERRUPT_CATEGORY = "cancel"
BACKEND_SHUTDOWN_INTERRUPT_MESSAGE = (
    "Backend shutdown interrupted this active execution before runtime teardown."
)
_CANCEL_REQUEST_EVENT = "cancel_requested"


def _normalize_trace_text(value: Any) -> str | None:
    if value is None:
        return None
    raw_value = getattr(value, "value", value)
    normalized = str(raw_value).strip()
    return normalized or None


def _extract_execution_turn_id(input_data: Any) -> str | None:
    if not isinstance(input_data, dict):
        return None
    metadata = input_data.get("metadata")
    if not isinstance(metadata, dict):
        return None
    return _normalize_trace_text(metadata.get("turn_id"))


def build_backend_shutdown_error_info() -> dict[str, Any]:
    """Build the canonical ExecutionState.error_info payload for shutdown interrupts."""
    return {
        "reason": BACKEND_SHUTDOWN_INTERRUPT_REASON,
        "reason_category": BACKEND_SHUTDOWN_INTERRUPT_CATEGORY,
        "message": BACKEND_SHUTDOWN_INTERRUPT_MESSAGE,
        "source": "backend_shutdown_interrupt",
        # Declare resumability at interruption time so a successor generation
        # admits this row by intent, not by how recently it changed.
        **build_resume_intent(BACKEND_SHUTDOWN_INTERRUPT_REASON),
    }


def build_backend_shutdown_cancel_event() -> dict[str, Any]:
    """Build the runtime cancellation signal consumed by active in-process runners."""
    return {
        "event": _CANCEL_REQUEST_EVENT,
        "data": {
            "reason": BACKEND_SHUTDOWN_INTERRUPT_REASON,
            "normalized_reason": BACKEND_SHUTDOWN_INTERRUPT_REASON,
            "reason_category": BACKEND_SHUTDOWN_INTERRUPT_CATEGORY,
            "message": BACKEND_SHUTDOWN_INTERRUPT_MESSAGE,
            "source": "backend_shutdown_interrupt",
        },
    }


def _is_active_status(status: Any) -> bool:
    normalized = str(status or "").strip().lower()
    return normalized in {ExecutionStatus.PENDING, ExecutionStatus.RUNNING}


async def _append_transition_event(
    *,
    db,
    execution_id: str,
    event_type: str,
    source: str,
    session_id: Any = None,
    ai_instance_id: Any = None,
    user_id: Any = None,
    turn_id: str | None = None,
    data: dict[str, Any] | None = None,
    idempotency_key: str | None = None,
) -> None:
    await append_execution_event(
        db,
        execution_id=execution_id,
        event_type=event_type,
        source=source,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        user_id=user_id,
        turn_id=turn_id,
        data=data,
        idempotency_key=idempotency_key,
    )


async def _mark_state_backend_shutdown_interrupted(
    *,
    db,
    state: Any,
    source: str,
) -> bool:
    if state is None or not _is_active_status(getattr(state, "status", None)):
        return False

    execution_id = _normalize_trace_text(getattr(state, "execution_id", None))
    if not execution_id:
        return False

    previous_status = str(getattr(state, "status", "") or "")
    error_info = build_backend_shutdown_error_info()
    reason = str(error_info["reason"])
    reason_category = str(error_info["reason_category"])
    if classify_interrupted_reason(reason) != reason_category:
        # Keep the state payload explicit even if the global policy changes later.
        error_info["reason_category"] = reason_category

    terminalized_lease = build_terminalized_lease_identity(
        execution_id=execution_id,
        lease_owner=getattr(state, "lease_owner", None),
        process_generation=getattr(state, "process_generation", None),
    )
    await append_status_transition_journal_events(
        append_event=_append_transition_event,
        execution_id=execution_id,
        source=source,
        session_id=getattr(state, "session_id", None),
        ai_instance_id=getattr(state, "ai_instance_id", None),
        user_id=getattr(state, "user_id", None),
        turn_id=_extract_execution_turn_id(getattr(state, "input_data", None)),
        previous_status=previous_status,
        status=ExecutionStatus.INTERRUPTED,
        error_info=error_info,
        error_traceback=None,
        final_output=getattr(state, "final_output", None),
        reason=reason,
        reason_category=reason_category,
        terminalized_lease=terminalized_lease,
    )
    mark_status_update_state(
        state,
        status=ExecutionStatus.INTERRUPTED,
        timestamp=datetime.now(UTC),
        error_info=error_info,
        error_traceback=None,
    )
    # Release the lease triplet with terminalization. A dying process cannot
    # release later, and a terminal row that keeps its lease is permanently
    # unclaimable by any successor generation (blocks the shutdown-resume pass).
    state.lease_owner = None
    state.process_generation = None
    state.lease_expires_at = None
    from kait_os_main.services.execution.terminal_hitl_cleanup import (
        queue_terminal_hitl_cleanup,
    )

    queue_terminal_hitl_cleanup(db, [execution_id])
    return True


async def _publish_cancel_requested_events(*, execution_ids: list[str], log: logging.Logger) -> int:
    if not execution_ids:
        return 0

    from kait_os_main.services.events.event_bus import get_event_bus

    failures = 0
    event = build_backend_shutdown_cancel_event()
    try:
        bus = get_event_bus()
        async with bus:
            for execution_id in execution_ids:
                try:
                    await bus.publish(execution_id, event)
                except Exception as exc:  # pragma: no cover - defensive bus failure path
                    failures += 1
                    log.warning(
                        "[BackendShutdownInterrupt] Failed to publish cancel_requested for %s: %s",
                        execution_id,
                        exc,
                    )
    except Exception as exc:  # pragma: no cover - defensive bus failure path
        failures = len(execution_ids)
        log.warning("[BackendShutdownInterrupt] Failed to open event bus: %s", exc)
    return failures


async def _wait_for_inprocess_tasks_to_finish(
    *,
    execution_ids: list[str],
    timeout: float,
) -> tuple[int, list[str]]:
    task_pairs: list[tuple[str, asyncio.Task[Any]]] = []
    for execution_id in execution_ids:
        task = get_inprocess_task(execution_id)
        if task is not None and not task.done():
            task_pairs.append((execution_id, task))

    if not task_pairs:
        return 0, []

    tasks = [task for _execution_id, task in task_pairs]
    timeout_seconds = max(0.0, float(timeout or 0.0))
    if timeout_seconds > 0:
        await asyncio.wait(tasks, timeout=timeout_seconds)

    finished_ids: list[str] = []
    pending_ids: list[str] = []
    for execution_id, task in task_pairs:
        if task.done():
            finished_ids.append(execution_id)
        else:
            pending_ids.append(execution_id)
    return len(finished_ids), pending_ids


async def _publish_session_runtime_snapshots(
    *,
    db,
    states: list[Any],
    source: str,
    log: logging.Logger,
) -> None:
    seen: set[tuple[str, str]] = set()
    for state in states:
        session_id = getattr(state, "session_id", None)
        user_id = getattr(state, "user_id", None)
        if not session_id or not user_id:
            continue
        key = (str(user_id), str(session_id))
        if key in seen:
            continue
        seen.add(key)
        try:
            await publish_session_runtime_state_event_snapshot(
                db=db,
                user_id=user_id,
                session_id=session_id,
                source=source,
                execution_id=getattr(state, "execution_id", None),
                owner_profile_id=getattr(state, "ai_instance_id", None),
            )
        except Exception as exc:  # pragma: no cover - best-effort UI snapshot only
            log.debug(
                "[BackendShutdownInterrupt] Runtime snapshot publish skipped for session=%s: %s",
                session_id,
                exc,
            )


async def census_backend_shutdown_execution_blockers(
    *,
    db: Any,
    excluded_execution_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Return active fleet blockers without mutating execution ownership or state."""

    excluded_execution_id_set = {
        str(execution_id).strip()
        for execution_id in (excluded_execution_ids or set())
        if str(execution_id).strip()
    }
    active_states = list(await crud_execution_state.get_active_executions(db) or [])
    blocker_ids = sorted(
        execution_id
        for state in active_states
        if (execution_id := _normalize_trace_text(getattr(state, "execution_id", None)))
        and execution_id not in excluded_execution_id_set
    )
    return {
        "status": "blocked" if blocker_ids else "ok",
        "blocked_reason": "remote_or_unknown_active_execution" if blocker_ids else None,
        "scanned_count": len(active_states),
        "remote_or_unknown_execution_count": len(blocker_ids),
        "remote_or_unknown_execution_ids": blocker_ids,
        "excluded_execution_count": len(excluded_execution_id_set),
    }


async def interrupt_active_executions_for_backend_shutdown(
    *,
    timeout: float,
    log: logging.Logger | None = None,
    excluded_active_stream_ids: set[str] | None = None,
    excluded_execution_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Cooperatively interrupt active executions before process teardown.

    Running in-process executions receive a cancel signal first so their live
    ConversationService can flush current stream progress with reason
    ``backend_shutdown``. Executions without a live in-process task, and any
    task that fails to finish during the grace window, are marked interrupted by
    this shutdown owner so no active execution is left as running/pending when
    teardown proceeds.
    """

    active_log = log or logger
    from kait_os_main.core.common.enums import ExecutionBackend
    from kait_os_main.core.execution.backend_resolver import resolve_execution_backend
    from kait_os_main.db_models.database import AsyncSessionLocal
    from kait_os_main.services.conversation.interaction import interrupt_active_conversation_streams_for_backend_shutdown

    active_stream_result = await interrupt_active_conversation_streams_for_backend_shutdown(
        reason=BACKEND_SHUTDOWN_INTERRUPT_REASON,
        message=BACKEND_SHUTDOWN_INTERRUPT_MESSAGE,
        timeout=timeout,
        log=active_log,
        excluded_stream_ids=excluded_active_stream_ids,
    )
    excluded_execution_id_set = {
        str(execution_id).strip()
        for execution_id in (excluded_execution_ids or set())
        if str(execution_id).strip()
    }

    execution_backend = resolve_execution_backend()
    if execution_backend != ExecutionBackend.LOCAL:
        scanned_count = 0
        remote_or_unknown_execution_ids: list[str] = []
        async with AsyncSessionLocal() as db:
            active_states = list(await crud_execution_state.get_active_executions(db) or [])
            scanned_count = len(active_states)
            for state in active_states:
                execution_id = _normalize_trace_text(getattr(state, "execution_id", None))
                if not execution_id or execution_id in excluded_execution_id_set:
                    continue
                remote_or_unknown_execution_ids.append(execution_id)
        remote_or_unknown_execution_ids.sort()
        if remote_or_unknown_execution_ids:
            active_log.warning(
                "[BackendShutdownInterrupt] blocked for non-local backend with unpreserved active executions: backend=%s executions=%s",
                execution_backend,
                remote_or_unknown_execution_ids,
            )
            return {
                "status": "blocked",
                "reason": BACKEND_SHUTDOWN_INTERRUPT_REASON,
                "blocked_reason": "remote_or_unknown_active_execution",
                "execution_backend": str(getattr(execution_backend, "value", execution_backend)),
                "scanned_count": scanned_count,
                "remote_or_unknown_execution_count": len(remote_or_unknown_execution_ids),
                "remote_or_unknown_execution_ids": remote_or_unknown_execution_ids,
                "signalled_count": 0,
                "gracefully_finished_count": 0,
                "pending_after_grace_count": 0,
                "marked_without_task_count": 0,
                "marked_after_timeout_count": 0,
                "event_publish_failures": 0,
                "timeout_seconds": float(timeout or 0.0),
                "active_stream_interrupt": active_stream_result,
                "excluded_execution_count": len(excluded_execution_id_set),
            }
        return {
            "status": "ok",
            "reason": BACKEND_SHUTDOWN_INTERRUPT_REASON,
            "execution_backend": str(getattr(execution_backend, "value", execution_backend)),
            "scanned_count": scanned_count,
            "remote_or_unknown_execution_count": 0,
            "remote_or_unknown_execution_ids": [],
            "signalled_count": 0,
            "signalled_execution_ids": [],
            "gracefully_finished_count": 0,
            "pending_after_grace_count": 0,
            "pending_after_grace_execution_ids": [],
            "marked_without_task_count": 0,
            "marked_without_task_execution_ids": [],
            "marked_after_timeout_count": 0,
            "marked_after_timeout_execution_ids": [],
            "event_publish_failures": 0,
            "timeout_seconds": float(timeout or 0.0),
            "active_stream_interrupt": active_stream_result,
            "excluded_execution_count": len(excluded_execution_id_set),
        }

    scanned_count = 0
    signalled_execution_ids: list[str] = []
    marked_without_task_ids: list[str] = []
    marked_after_timeout_ids: list[str] = []
    snapshot_states: list[Any] = []

    async with AsyncSessionLocal() as db:
        active_states = list(await crud_execution_state.get_active_executions(db) or [])
        scanned_count = len(active_states)
        for state in active_states:
            execution_id = _normalize_trace_text(getattr(state, "execution_id", None))
            if not execution_id or execution_id in excluded_execution_id_set:
                continue
            task = get_inprocess_task(execution_id)
            if task is not None and not task.done():
                signalled_execution_ids.append(execution_id)
                continue
            marked = await _mark_state_backend_shutdown_interrupted(
                db=db,
                state=state,
                source="backend_shutdown_interrupt_unbound",
            )
            if marked:
                marked_without_task_ids.append(execution_id)
                snapshot_states.append(state)
        if marked_without_task_ids:
            await db.commit()
            await _publish_session_runtime_snapshots(
                db=db,
                states=snapshot_states,
                source="backend_shutdown_interrupt_unbound",
                log=active_log,
            )

    publish_failures = await _publish_cancel_requested_events(
        execution_ids=signalled_execution_ids,
        log=active_log,
    )
    gracefully_finished_count, pending_after_grace_ids = await _wait_for_inprocess_tasks_to_finish(
        execution_ids=signalled_execution_ids,
        timeout=timeout,
    )

    if pending_after_grace_ids:
        async with AsyncSessionLocal() as db:
            snapshot_states = []
            from uuid import UUID

            for execution_id in pending_after_grace_ids:
                try:
                    execution_uuid = UUID(execution_id)
                except Exception:
                    continue
                state = await crud_execution_state.get_execution_state(db, execution_uuid)
                marked = await _mark_state_backend_shutdown_interrupted(
                    db=db,
                    state=state,
                    source="backend_shutdown_interrupt_timeout",
                )
                if marked:
                    marked_after_timeout_ids.append(execution_id)
                    snapshot_states.append(state)
            if marked_after_timeout_ids:
                await db.commit()
                await _publish_session_runtime_snapshots(
                    db=db,
                    states=snapshot_states,
                    source="backend_shutdown_interrupt_timeout",
                    log=active_log,
                )

    if scanned_count:
        active_log.info(
            "[BackendShutdownInterrupt] scanned=%s signalled=%s graceful_finished=%s pending_after_grace=%s marked_without_task=%s marked_after_timeout=%s publish_failures=%s",
            scanned_count,
            len(signalled_execution_ids),
            gracefully_finished_count,
            len(pending_after_grace_ids),
            len(marked_without_task_ids),
            len(marked_after_timeout_ids),
            publish_failures,
        )

    return {
        "status": "ok",
        "reason": BACKEND_SHUTDOWN_INTERRUPT_REASON,
        "scanned_count": scanned_count,
        "signalled_count": len(signalled_execution_ids),
        "signalled_execution_ids": signalled_execution_ids,
        "gracefully_finished_count": gracefully_finished_count,
        "pending_after_grace_count": len(pending_after_grace_ids),
        "pending_after_grace_execution_ids": pending_after_grace_ids,
        "marked_without_task_count": len(marked_without_task_ids),
        "marked_without_task_execution_ids": marked_without_task_ids,
        "marked_after_timeout_count": len(marked_after_timeout_ids),
        "marked_after_timeout_execution_ids": marked_after_timeout_ids,
        "event_publish_failures": publish_failures,
        "timeout_seconds": float(timeout or 0.0),
        "active_stream_interrupt": active_stream_result,
        "excluded_execution_count": len(excluded_execution_id_set),
    }


__all__ = [
    "BACKEND_SHUTDOWN_INTERRUPT_CATEGORY",
    "BACKEND_SHUTDOWN_INTERRUPT_MESSAGE",
    "BACKEND_SHUTDOWN_INTERRUPT_REASON",
    "build_backend_shutdown_cancel_event",
    "build_backend_shutdown_error_info",
    "interrupt_active_executions_for_backend_shutdown",
]
