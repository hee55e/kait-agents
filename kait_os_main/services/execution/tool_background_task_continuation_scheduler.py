from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import select

from kait_os_main.core.execution.identity_invariants import ensure_execution_identity_metadata
from kait_os_main.core.execution.tool_background_task_contract import (
    TOOL_BACKGROUND_TASK_CANONICAL_EVENT_TYPE,
    TOOL_BACKGROUND_TASK_RECEIPT_EVENT_TYPE,
    build_tool_background_result_ssot,
    build_tool_background_terminal_idempotency_key,
)
from kait_os_main.core.execution.tool_background_task_prompt import build_tool_background_task_continuation_user_message
from kait_os_main.crud.execution import crud_execution_event_journal, crud_execution_state
from kait_os_main.db_models import database as db_runtime
from kait_os_main.db_models.execution_state import ExecutionRecoveryDisposition, ExecutionState, ExecutionStatus
from kait_os_main.services.execution.execution_backend import enqueue_graph_execution
from kait_os_main.services.execution.liveness_policy import is_explicit_user_stop
from kait_os_main.services.execution.journal_writer import (
    ExecutionJournalWriter,
    append_execution_event_isolated,
    wait_for_pending_execution_journal_signal_flushes,
)
from kait_os_main.services.execution.pipeline_interrupted_contract import is_terminal_execution_status
from kait_os_main.services.execution.session_runtime_state_events import publish_session_runtime_state_event_snapshot
from kait_os_main.services.execution.subagent_worker_continuation import (
    WorkerContinuationRefused,
    admit_worker_continuation,
    lock_worker_lineage_root_scope,
)
from kait_os_main.services.execution.session_continuation_admission import (
    admit_session_continuation,
    get_session_continuation_admission,
    lock_session_continuation_scope,
    mark_session_continuation_candidate,
    mark_session_continuation_enqueue_result,
)
from kait_os_main.utils.text_coercion import coerce_optional_text

logger = logging.getLogger(__name__)

TOOL_BACKGROUND_TASK_CONTINUATION_SOURCE = "tool_background_task_terminal_continuation"
TOOL_BACKGROUND_TASK_CONTINUATION_METADATA_KEY = "tool_background_task_terminal_continuation"


def _coerce_uuid(value: Any) -> UUID | None:
    if value in (None, ""):
        return None
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (TypeError, ValueError):
        return None


def _extract_parent_execution_id(metadata: dict[str, Any]) -> str | None:
    for key in ("parent_execution_id", "execution_id", "current_execution_id"):
        value = coerce_optional_text(metadata.get(key))
        if value:
            return value
    return None


def _extract_parent_tool_call_id(metadata: dict[str, Any]) -> str | None:
    for key in ("parent_tool_call_id", "tool_call_id", "tool_use_id"):
        value = coerce_optional_text(metadata.get(key))
        if value:
            return value
    return None


def build_tool_background_task_continuation_execution_id(
    *,
    parent_execution_id: Any,
    tool_name: Any,
    tool_task_id: Any,
    status: Any,
) -> UUID:
    parent = coerce_optional_text(parent_execution_id) or "unknown-parent"
    tool = coerce_optional_text(tool_name) or "unknown-tool"
    task = coerce_optional_text(tool_task_id) or "unknown-task"
    terminal_status = coerce_optional_text(status) or "unknown-status"
    return uuid5(
        NAMESPACE_URL,
        f"kait:tool_background_task_terminal_continuation:{parent}:{tool}:{task}:{terminal_status}",
    )


def _build_task_fact_data(
    *,
    snapshot: dict[str, Any],
    parent_execution_id: str,
    parent_tool_call_id: str | None,
    parent_processor_id: str | None,
    idempotency_key: str,
    event_type: str = TOOL_BACKGROUND_TASK_CANONICAL_EVENT_TYPE,
) -> dict[str, Any]:
    tool_name = coerce_optional_text(snapshot.get("tool_name")) or "tool"
    tool_task_id = coerce_optional_text(snapshot.get("tool_task_id") or snapshot.get("job_id") or snapshot.get("task_id") or snapshot.get("ticket_id")) or ""
    status = coerce_optional_text(snapshot.get("status")) or "unknown"
    result_ssot = build_tool_background_result_ssot(
        event_type=event_type,
        parent_execution_id=parent_execution_id,
        tool_task_id=tool_task_id,
        tool_name=tool_name,
        tool_call_id=parent_tool_call_id,
        idempotency_key=idempotency_key,
    )
    if event_type == TOOL_BACKGROUND_TASK_RECEIPT_EVENT_TYPE:
        snapshot = {
            **snapshot, "terminal_journal_event": event_type,
            "terminal_result_delivery": result_ssot["terminal_result_delivery"],
        }
    return {
        "event_type": "tool_background_terminal",
        "parent_execution_id": parent_execution_id,
        "tool_call_id": parent_tool_call_id,
        "processor_id": parent_processor_id,
        "tool_name": tool_name,
        "tool_task_id": tool_task_id,
        "status": status,
        "action": snapshot.get("action"),
        "result_summary": snapshot.get("result_summary"),
        "snapshot": snapshot,
        "result_ssot": result_ssot,
    }


def _build_continuation_metadata(
    *,
    parent_state: Any,
    task_fact_data: dict[str, Any],
    continuation_execution_id: UUID,
) -> dict[str, Any]:
    tool_task_id = coerce_optional_text(task_fact_data.get("tool_task_id")) or ""
    tool_name = coerce_optional_text(task_fact_data.get("tool_name")) or "tool"
    parent_user_id = str(getattr(parent_state, "user_id", "") or "")
    return {
        "source": TOOL_BACKGROUND_TASK_CONTINUATION_SOURCE,
        "event_type": "tool_background_terminal",
        "actor": {
            "kind": "tool_result",
            "origin": TOOL_BACKGROUND_TASK_CONTINUATION_SOURCE,
            "id": tool_task_id,
            "account_id": parent_user_id,
            "name": f"{tool_name} background task",
        },
        TOOL_BACKGROUND_TASK_CONTINUATION_METADATA_KEY: {
            "event_type": "tool_background_terminal",
            "continuation_execution_id": str(continuation_execution_id),
            "parent_execution_id": str(getattr(parent_state, "execution_id", "") or ""),
            "parent_session_id": str(getattr(parent_state, "session_id", "") or ""),
            "parent_ai_instance_id": str(getattr(parent_state, "ai_instance_id", "") or ""),
            "tool_name": tool_name,
            "tool_task_id": tool_task_id,
            "status": task_fact_data.get("status"),
            "action": task_fact_data.get("action"),
            "tool_call_id": task_fact_data.get("tool_call_id"),
            "result_ssot": task_fact_data.get("result_ssot"),
            "idempotency_owner": "deterministic_execution_id",
        },
        "tool_background_task_continuation": True,
        "tool_background_task_result_ssot": task_fact_data.get("result_ssot"),
        "is_meta": True,
        "visibility": "model_context",
        "user_visible_projection": False,
    }


def build_tool_background_task_continuation_input(
    *,
    parent_state: Any,
    task_fact_data: dict[str, Any],
    continuation_execution_id: UUID,
) -> dict[str, Any]:
    input_data = {
        "source": TOOL_BACKGROUND_TASK_CONTINUATION_SOURCE,
        "ai_instance_id": str(getattr(parent_state, "ai_instance_id", "") or ""),
        "session_id": str(getattr(parent_state, "session_id", "") or ""),
        "user_message": build_tool_background_task_continuation_user_message(task_fact_data=task_fact_data),
        "input_type": "text",
        "attachments": [],
        "metadata": _build_continuation_metadata(
            parent_state=parent_state,
            task_fact_data=task_fact_data,
            continuation_execution_id=continuation_execution_id,
        ),
        "interrupt_mode": "save",
    }
    normalized_input = ensure_execution_identity_metadata(
        input_data,
        user_id=getattr(parent_state, "user_id", None),
        ai_instance_id=getattr(parent_state, "ai_instance_id", None),
        origin=TOOL_BACKGROUND_TASK_CONTINUATION_SOURCE,
    )
    # A terminal parent that is itself a subagent worker continues *as that
    # worker* (same server-owned contract, narrowing, lineage), never as the
    # full parent AI.
    from kait_os_main.core.agents.worker_contract import inherit_worker_contract_for_continuation

    return inherit_worker_contract_for_continuation(getattr(parent_state, "input_data", None), normalized_input)


def is_replaced_parent_cancellation(parent_state: object, task_fact_data: dict[str, Any]) -> bool:
    """A cancelled generation has no output to deliver to an already replaced turn.

    Keep the journal fact, but do not fork a second conversation from the
    pre-restart execution, either now or when recovering committed facts.
    """
    return (
        task_fact_data.get("tool_name") == "generate"
        and task_fact_data.get("status") == "cancelled"
        and getattr(parent_state, "status", None) == ExecutionStatus.INTERRUPTED
        and getattr(parent_state, "recovery_disposition", None) == ExecutionRecoveryDisposition.CONTINUATION_CREATED
    )


async def create_tool_background_task_continuation_candidate_from_committed_fact(
    *,
    db: Any,
    parent_state: Any,
    task_fact_data: dict[str, Any],
) -> dict[str, Any]:
    """Create only the deterministic candidate row for an already-committed fact."""

    if not isinstance(task_fact_data, dict):
        return {"candidate_ready": False, "created": False, "reason": "invalid_task_fact_data"}
    parent_execution_id = coerce_optional_text(task_fact_data.get("parent_execution_id"))
    tool_name = coerce_optional_text(task_fact_data.get("tool_name"))
    tool_task_id = coerce_optional_text(task_fact_data.get("tool_task_id"))
    status = coerce_optional_text(task_fact_data.get("status"))
    if not all((parent_execution_id, tool_name, tool_task_id, status)):
        return {
            "candidate_ready": False,
            "created": False,
            "reason": "missing_parent_execution_or_tool_task_identity",
        }
    if parent_execution_id != str(getattr(parent_state, "execution_id", "") or ""):
        return {"candidate_ready": False, "created": False, "reason": "parent_execution_mismatch"}
    if not is_terminal_execution_status(getattr(parent_state, "status", None)):
        return {"candidate_ready": False, "created": False, "reason": "parent_not_terminal"}
    if is_explicit_user_stop(getattr(parent_state, "error_info", None)):
        return {"candidate_ready": False, "created": False, "reason": "parent_stopped_by_user"}
    if is_replaced_parent_cancellation(parent_state, task_fact_data):
        return {"candidate_ready": False, "created": False, "reason": "cancelled_after_parent_handoff"}

    parent_session_id = _coerce_uuid(getattr(parent_state, "session_id", None))
    parent_ai_id = _coerce_uuid(getattr(parent_state, "ai_instance_id", None))
    parent_user_id = _coerce_uuid(getattr(parent_state, "user_id", None))
    if not all((parent_session_id, parent_ai_id, parent_user_id)):
        return {
            "candidate_ready": False,
            "created": False,
            "reason": "missing_parent_identity_for_continuation",
        }

    continuation_execution_id = build_tool_background_task_continuation_execution_id(
        parent_execution_id=parent_execution_id,
        tool_name=tool_name,
        tool_task_id=tool_task_id,
        status=status,
    )
    # Lineage root before the worker session (same order as spawn/resume) when
    # the terminal parent is itself a subagent worker.
    await lock_worker_lineage_root_scope(db, parent_state=parent_state)
    await lock_session_continuation_scope(
        db,
        user_id=parent_user_id,
        session_id=parent_session_id,
        ai_instance_id=parent_ai_id,
    )
    existing_state = await crud_execution_state.get_execution_state(db, continuation_execution_id)
    if existing_state is not None:
        existing_status = (coerce_optional_text(getattr(existing_state, "status", None)) or "").lower()
        if existing_status not in {"", "pending"}:
            return {
                "candidate_ready": False,
                "created": False,
                "reason": "already_exists",
                "execution_id": continuation_execution_id,
                "state": existing_state,
            }
        repaired = not bool(get_session_continuation_admission(existing_state))
        if repaired:
            existing_state.input_data = mark_session_continuation_candidate(
                existing_state.input_data
                if isinstance(getattr(existing_state, "input_data", None), dict)
                else {},
                source=TOOL_BACKGROUND_TASK_CONTINUATION_SOURCE,
            )
            flush = getattr(db, "flush", None)
            if callable(flush):
                await flush()
        return {
            "candidate_ready": True,
            "created": False,
            "repaired": repaired,
            "reason": "existing_candidate",
            "execution_id": continuation_execution_id,
            "state": existing_state,
        }

    input_data = mark_session_continuation_candidate(
        build_tool_background_task_continuation_input(
            parent_state=parent_state,
            task_fact_data=task_fact_data,
            continuation_execution_id=continuation_execution_id,
        ),
        source=TOOL_BACKGROUND_TASK_CONTINUATION_SOURCE,
    )
    worker_locator = None
    try:
        worker_admission = await admit_worker_continuation(db, parent_state=parent_state, input_data=input_data)
    except WorkerContinuationRefused as exc:
        # No candidate row is written and the committed fact is untouched. The
        # deferral is journaled on the parent so the lineage's next slot
        # release promotes it (promote_deferred_worker_continuations); the
        # startup recovery sweep remains a second, independent path.
        from kait_os_main.services.execution.subagent_worker_continuation import record_worker_continuation_deferral

        return await record_worker_continuation_deferral(
            db,
            parent_state=parent_state,
            refusal=exc,
            fact_kind="tool_background_task",
            task_snapshot=task_fact_data.get("snapshot") if isinstance(task_fact_data.get("snapshot"), dict) else task_fact_data,
            tool_context={
                "execution_id": parent_execution_id,
                "tool_call_id": task_fact_data.get("parent_tool_call_id"),
                "processor_id": task_fact_data.get("parent_processor_id"),
            },
            continuation_execution_id=continuation_execution_id,
        )
    if worker_admission is not None:
        input_data = worker_admission.input_data
        worker_locator = worker_admission.parent_snapshot_session_id
    continuation_state = await crud_execution_state.create_execution_state(
        db=db,
        execution_id=continuation_execution_id,
        session_id=parent_session_id,
        ai_instance_id=parent_ai_id,
        user_id=parent_user_id,
        input_data=input_data,
        parent_snapshot_session_id=worker_locator,
    )
    return {
        "candidate_ready": True,
        "created": True,
        "repaired": False,
        "reason": "candidate_created",
        "execution_id": continuation_execution_id,
        "state": continuation_state,
    }


def _get_existing_continuation_id(task_fact_data: dict[str, Any]) -> UUID | None:
    snapshot = task_fact_data.get("snapshot") if isinstance(task_fact_data, dict) else None
    snapshot_dict = snapshot if isinstance(snapshot, dict) else {}
    return _coerce_uuid(snapshot_dict.get("terminal_parent_tool_background_task_continuation_execution_id"))


async def _append_tool_background_task_fact(
    *,
    parent_state: Any,
    task_fact_data: dict[str, Any],
    idempotency_key: str,
) -> None:
    await append_execution_event_isolated(
        execution_id=str(getattr(parent_state, "execution_id", "") or ""),
        event_type=TOOL_BACKGROUND_TASK_CANONICAL_EVENT_TYPE,
        data=task_fact_data,
        session_id=getattr(parent_state, "session_id", None),
        ai_instance_id=getattr(parent_state, "ai_instance_id", None),
        user_id=getattr(parent_state, "user_id", None),
        source="tool_background_task",
        idempotency_key=idempotency_key,
        transition_reason="journal_append_reignition",
    )


async def _mark_continuation_enqueued(
    *,
    db: Any,
    task_snapshot: dict[str, Any],
    continuation_execution_id: UUID,
) -> None:
    task_snapshot["terminal_parent_tool_background_task_continuation_execution_id"] = str(continuation_execution_id)
    task_snapshot["terminal_parent_tool_background_task_continuation_enqueued_at"] = datetime.now(UTC).isoformat()
    flush = getattr(db, "flush", None)
    if callable(flush):
        await flush()


async def emit_tool_background_task_terminal_notification(
    *,
    task_snapshot: dict[str, Any],
    tool_context: dict[str, Any] | None,
    receipt_db: Any = None,
) -> dict[str, Any]:
    if receipt_db is not None:
        # Never publish, open another connection or commit a caller's transaction.
        return await schedule_tool_background_task_terminal_continuation(
            db=receipt_db, task_snapshot=task_snapshot, tool_context=tool_context, receipt_only=True,
        )
    async with db_runtime.AsyncSessionLocal() as db:
        result = await schedule_tool_background_task_terminal_continuation(
            db=db,
            task_snapshot=task_snapshot,
            tool_context=tool_context,
        )
        commit = getattr(db, "commit", None)
        if callable(commit):
            await commit()
    return result


async def schedule_tool_background_task_terminal_continuation(
    *,
    db: Any,
    task_snapshot: dict[str, Any],
    tool_context: dict[str, Any] | None,
    receipt_only: bool = False,
) -> dict[str, Any]:
    if not isinstance(task_snapshot, dict):
        return {"scheduled": False, "reason": "invalid_task_snapshot"}
    metadata = tool_context if isinstance(tool_context, dict) else {}
    parent_execution_id = _extract_parent_execution_id(metadata)
    parent_tool_call_id = _extract_parent_tool_call_id(metadata)
    tool_name = coerce_optional_text(task_snapshot.get("tool_name"))
    tool_task_id = coerce_optional_text(task_snapshot.get("tool_task_id") or task_snapshot.get("job_id") or task_snapshot.get("task_id") or task_snapshot.get("ticket_id"))
    if not parent_execution_id or not tool_name or not tool_task_id:
        return {"scheduled": False, "reason": "missing_parent_execution_or_tool_task_identity"}

    try:
        parent_uuid = UUID(parent_execution_id)
    except (TypeError, ValueError):
        return {"scheduled": False, "reason": "invalid_parent_execution_id"}

    parent_query = select(ExecutionState).where(ExecutionState.execution_id == parent_uuid)
    if receipt_only:
        parent_query = parent_query.with_for_update(key_share=True)
    result = await db.execute(parent_query.execution_options(populate_existing=True))
    parent_state = result.scalar_one_or_none()
    if parent_state is None:
        return {"scheduled": False, "reason": "parent_execution_not_found"}

    status = coerce_optional_text(task_snapshot.get("status")) or "unknown"
    idempotency_key = build_tool_background_terminal_idempotency_key(
        parent_execution_id=parent_execution_id,
        tool_name=tool_name,
        tool_task_id=tool_task_id,
        terminal_status=status,
    )
    handoff = is_replaced_parent_cancellation(parent_state, {"tool_name": tool_name, "status": status})
    if receipt_only and not handoff:
        return {"scheduled": False, "reason": "ordinary_notification_required"}
    event_type = TOOL_BACKGROUND_TASK_CANONICAL_EVENT_TYPE
    if handoff:
        # A canonical fact is itself a wake request to older periodic workers.
        # Reuse the same logical key across versions: on retry, validate a
        # previously committed canonical fact rather than replacing it.
        existing = await crud_execution_event_journal.get_execution_event_by_idempotency_key(
            db, execution_id=parent_uuid, idempotency_key=idempotency_key,
        )
        if existing is None or existing.event_type != TOOL_BACKGROUND_TASK_CANONICAL_EVENT_TYPE:
            event_type = TOOL_BACKGROUND_TASK_RECEIPT_EVENT_TYPE
    task_fact_data = _build_task_fact_data(
        snapshot=task_snapshot,
        parent_execution_id=parent_execution_id,
        parent_tool_call_id=parent_tool_call_id,
        parent_processor_id=coerce_optional_text(metadata.get("processor_id")),
        idempotency_key=idempotency_key,
        event_type=event_type,
    )
    if handoff:
        # Retry the whole transaction on conflict, never just the journal INSERT.
        await ExecutionJournalWriter(db).append_event(
            execution_id=parent_uuid, event_type=event_type, data=task_fact_data,
            session_id=parent_state.session_id, ai_instance_id=parent_state.ai_instance_id,
            user_id=parent_state.user_id, source="tool_background_task",
            idempotency_key=idempotency_key, retry_unique_conflicts=False,
        )
        return {"scheduled": False, "reason": "cancelled_after_parent_handoff", "fact_event_type": event_type}
    await _append_tool_background_task_fact(
        parent_state=parent_state,
        task_fact_data=task_fact_data,
        idempotency_key=idempotency_key,
    )

    await wait_for_pending_execution_journal_signal_flushes(timeout=1.0)


    refreshed_parent_result = await db.execute(
        select(ExecutionState)
        .where(ExecutionState.execution_id == parent_uuid)
        .execution_options(populate_existing=True)
    )
    refreshed_parent_state = refreshed_parent_result.scalar_one_or_none()
    if refreshed_parent_state is None:
        return {"scheduled": False, "reason": "parent_execution_not_found_after_fact_commit"}
    parent_state = refreshed_parent_state

    parent_status = coerce_optional_text(getattr(parent_state, "status", None))
    if not is_terminal_execution_status(parent_status):
        return {
            "scheduled": False,
            "reason": "parent_not_terminal_journal_wake_only",
            "fact_event_type": TOOL_BACKGROUND_TASK_CANONICAL_EVENT_TYPE,
        }
    # The fact above is still journaled, so the result is never lost. What must
    # not happen is starting a NEW parent turn for it after the user pressed
    # stop: a background task finishing minutes later would otherwise re-open a
    # conversation the user deliberately closed.
    if is_explicit_user_stop(getattr(parent_state, "error_info", None)):
        return {
            "scheduled": False,
            "reason": "parent_stopped_by_user",
            "fact_event_type": TOOL_BACKGROUND_TASK_CANONICAL_EVENT_TYPE,
        }

    if is_replaced_parent_cancellation(parent_state, task_fact_data):
        return {
            "scheduled": False,
            "reason": "cancelled_after_parent_handoff",
            "fact_event_type": TOOL_BACKGROUND_TASK_CANONICAL_EVENT_TYPE,
        }
    existing_marker = _get_existing_continuation_id(task_fact_data)
    if existing_marker is not None:
        return {"scheduled": False, "reason": "already_marked", "execution_id": str(existing_marker)}

    parent_session_id = _coerce_uuid(getattr(parent_state, "session_id", None))
    parent_ai_id = _coerce_uuid(getattr(parent_state, "ai_instance_id", None))
    parent_user_id = _coerce_uuid(getattr(parent_state, "user_id", None))
    if not all([parent_session_id, parent_ai_id, parent_user_id]):
        return {"scheduled": False, "reason": "missing_parent_identity_for_continuation"}

    # Lineage root before the worker session (same order as spawn/resume) when
    # the terminal parent is itself a subagent worker.
    await lock_worker_lineage_root_scope(db, parent_state=parent_state)
    await lock_session_continuation_scope(
        db,
        user_id=parent_user_id,
        session_id=parent_session_id,
        ai_instance_id=parent_ai_id,
    )
    continuation_execution_id = build_tool_background_task_continuation_execution_id(
        parent_execution_id=parent_execution_id,
        tool_name=tool_name,
        tool_task_id=tool_task_id,
        status=status,
    )
    existing_state = await crud_execution_state.get_execution_state(db, continuation_execution_id)
    if existing_state is not None:
        existing_status = (coerce_optional_text(getattr(existing_state, "status", None)) or "").lower()
        if existing_status in {"", "pending"}:
            existing_state.input_data = mark_session_continuation_candidate(
                existing_state.input_data
                if isinstance(getattr(existing_state, "input_data", None), dict)
                else {},
                source=TOOL_BACKGROUND_TASK_CONTINUATION_SOURCE,
            )
            decision = await admit_session_continuation(db, state=existing_state)
            commit = getattr(db, "commit", None)
            if callable(commit):
                await commit()
            if not decision.should_enqueue:
                return {
                    "scheduled": True,
                    "reason": "existing_terminal_parent_tool_background_task_continuation_deferred",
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
                raise RuntimeError("tool continuation queue publication is missing its durable claim")
            try:
                await enqueue_graph_execution(str(continuation_execution_id))
            except Exception as exc:
                await mark_session_continuation_enqueue_result(
                    db,
                    execution_id=continuation_execution_id,
                    claim_token=claim_token,
                    process_generation=claim_generation,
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
            await _mark_continuation_enqueued(
                db=db,
                task_snapshot=task_snapshot,
                continuation_execution_id=continuation_execution_id,
            )
            if callable(commit):
                await commit()
            return {
                "scheduled": True,
                "reason": "existing_terminal_parent_tool_background_task_continuation_enqueued",
                "execution_id": str(continuation_execution_id),
            }
        return {"scheduled": False, "reason": "already_exists", "execution_id": str(continuation_execution_id)}

    input_data = mark_session_continuation_candidate(
        build_tool_background_task_continuation_input(
            parent_state=parent_state,
            task_fact_data=task_fact_data,
            continuation_execution_id=continuation_execution_id,
        ),
        source=TOOL_BACKGROUND_TASK_CONTINUATION_SOURCE,
    )
    worker_locator = None
    try:
        worker_admission = await admit_worker_continuation(db, parent_state=parent_state, input_data=input_data)
    except WorkerContinuationRefused as exc:
        from kait_os_main.services.execution.subagent_worker_continuation import record_worker_continuation_deferral

        return await record_worker_continuation_deferral(
            db,
            parent_state=parent_state,
            refusal=exc,
            fact_kind="tool_background_task",
            task_snapshot=task_snapshot,
            tool_context=metadata,
            continuation_execution_id=continuation_execution_id,
        )
    if worker_admission is not None:
        input_data = worker_admission.input_data
        worker_locator = worker_admission.parent_snapshot_session_id
    continuation_state = await crud_execution_state.create_execution_state(
        db=db,
        execution_id=continuation_execution_id,
        session_id=parent_session_id,
        ai_instance_id=parent_ai_id,
        user_id=parent_user_id,
        input_data=input_data,
        parent_snapshot_session_id=worker_locator,
    )
    decision = await admit_session_continuation(db, state=continuation_state)
    commit = getattr(db, "commit", None)
    if callable(commit):
        await commit()
    if not decision.should_enqueue:
        return {
            "scheduled": True,
            "reason": "terminal_parent_tool_background_task_continuation_deferred",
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
        raise RuntimeError("tool continuation queue publication is missing its durable claim")

    try:
        await enqueue_graph_execution(str(continuation_execution_id))
    except Exception as exc:
        await mark_session_continuation_enqueue_result(
            db,
            execution_id=continuation_execution_id,
            claim_token=claim_token,
            process_generation=claim_generation,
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
    try:
        await publish_session_runtime_state_event_snapshot(
            db=db,
            user_id=parent_user_id,
            session_id=parent_session_id,
            source=TOOL_BACKGROUND_TASK_CONTINUATION_SOURCE,
            execution_id=continuation_execution_id,
            owner_profile_id=parent_ai_id,
        )
    except Exception as exc:
        logger.debug("[ToolBackgroundTaskContinuation] failed to publish state snapshot: %s", exc)

    await _mark_continuation_enqueued(
        db=db,
        task_snapshot=task_snapshot,
        continuation_execution_id=continuation_execution_id,
    )
    if callable(commit):
        await commit()
    return {
        "scheduled": True,
        "reason": "terminal_parent_tool_background_task_continuation_enqueued",
        "execution_id": str(continuation_execution_id),
        "events_url": f"/api/execution/events/{continuation_execution_id}",
        "status_url": f"/api/execution/status/{continuation_execution_id}",
    }


__all__ = [
    "TOOL_BACKGROUND_TASK_CONTINUATION_METADATA_KEY",
    "TOOL_BACKGROUND_TASK_CONTINUATION_SOURCE",
    "build_tool_background_task_continuation_execution_id",
    "build_tool_background_task_continuation_input",
    "create_tool_background_task_continuation_candidate_from_committed_fact",
    "emit_tool_background_task_terminal_notification",
    "schedule_tool_background_task_terminal_continuation",
]
