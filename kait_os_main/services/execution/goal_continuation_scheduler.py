from __future__ import annotations

import asyncio
import json
import logging
import os
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import desc, or_, select, text

from kait_os_main.core.common.enums import RuntimeTransitionReason
from kait_os_main.core.common.events import EventType
from kait_os_main.core.runtime.goal_harness import stable_goal_wake_event_id
from kait_os_main.core.runtime.wake_facts import JOURNAL_EVENT_TYPE_GOAL_CONTINUE
from kait_os_main.crud.execution import crud_execution_state
from kait_os_main.db_models.chat_memory import ChatMessage
from kait_os_main.db_models.execution_state import ExecutionStatus
from kait_os_main.db_models.user import User
from kait_os_main.services.execution.execution_backend import enqueue_graph_execution
from kait_os_main.services.execution.goal_automatic_work_admission import (
    GOAL_AUTOMATION_METADATA_KEY,
    build_goal_automation_provenance,
)
from kait_os_main.services.execution.goal_finalization_gate import (
    DEPENDENT_WORKER_WAKE_HOLD_KEY,
    GOAL_CONTINUATION_WAITING_FOR_DEPENDENT_WAKE_REASON,
    GOAL_CONTINUATION_WAITING_FOR_EVIDENCE_REASON,
    GOAL_CONTINUATION_WAITING_FOR_OWNER_REASON,
    GOAL_FINALIZATION_GATE_SOURCE,
    NO_ACTIVE_GOAL_OPEN_COMMITMENT_REASON,
    GoalContinuationDecision,
    GoalFinalizationGate,
    load_session_active_goal,
    should_consider_goal_continuation,
)
from kait_os_main.services.execution.journal_writer import append_execution_event
from kait_os_main.services.execution.liveness_policy import is_explicit_user_stop
from kait_os_main.services.execution.session_continuation_admission import (
    ADMISSION_STATE_CANDIDATE,
    ADMISSION_STATE_DEFERRED,
    ADMISSION_STATE_RUNNABLE,
    QUEUE_STATE_ENQUEUE_FAILED,
    QUEUE_STATE_ENQUEUED,
    QUEUE_STATE_NOT_ENQUEUED,
    SessionContinuationAdmissionDecision,
    admit_session_continuation,
    get_session_continuation_admission,
    lock_session_continuation_scope,
    mark_session_continuation_candidate,
    mark_session_continuation_enqueue_result,
)
from kait_os_main.services.execution.session_runtime_state_events import publish_session_runtime_state_event_snapshot
from kait_os_main.services.governance.loop_guard import has_owner_input_after_reviewed_turn
from kait_os_main.tools.handlers.planning.goal_ops import (
    record_goal_continuation_resume,
    record_goal_dependent_worker_wait,
    suspend_goal_continuation_control,
)

logger = logging.getLogger(__name__)

SessionFactory = Callable[[], Any]
ServiceFactory = Callable[..., Any]
GoalGateFactory = Callable[[], GoalFinalizationGate]
_PENDING_GOAL_CONTINUATION_TASKS: set[asyncio.Task[Any]] = set()
_PENDING_GOAL_CONTINUATION_KEYS: set[str] = set()
_PENDING_GOAL_CONTINUATION_TASK_KEYS: dict[asyncio.Task[Any], str] = {}


@dataclass(frozen=True)
class ReviewedExecutionOwner:
    user_id: UUID | None
    session_id: UUID | None
    ai_instance_id: UUID | None
    error_info: Any = None


@dataclass(frozen=True)
class GoalContinuationExecutionDecision:
    execution_id: UUID
    admission_state: str
    queue_state: str | None
    should_enqueue: bool
    enqueued: bool
    blocking_execution_id: UUID | None = None
    terminal_status: str | None = None
    journal_fact_created: bool = True
    execution_created: bool = True
    publication_marker_persisted: bool = True
    enqueue_error: str | None = None
    publication_error: str | None = None
    publication_claim_token: str | None = None
    publication_process_generation: str | None = None


def _flag_enabled(name: str, *, default: bool = True) -> bool:
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return default
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


def _goal_continuation_turn_enabled() -> bool:
    # New name reflects the execution-backed owner. The legacy synthetic-turn
    # switch is retained as a backward-compatible operator kill-switch.
    raw = os.getenv("KAIT_ENABLE_GOAL_CONTINUATION_EXECUTION_TURN")
    if raw is not None and str(raw).strip():
        return _flag_enabled("KAIT_ENABLE_GOAL_CONTINUATION_EXECUTION_TURN")
    return _flag_enabled("KAIT_ENABLE_GOAL_CONTINUATION_SYNTHETIC_TURN")


def _default_session_factory() -> Any:
    from kait_os_main.db_models.database import AsyncSessionLocal

    return AsyncSessionLocal()


async def _load_user(db: Any, *, user_id: UUID) -> User | None:
    result = await db.execute(select(User).where(User.user_id == user_id))
    return result.scalar_one_or_none()


async def _load_reviewed_execution_owner(
    db: Any,
    *,
    reviewed_execution_id: UUID | str | None,
) -> ReviewedExecutionOwner | None:
    if reviewed_execution_id in (None, ""):
        return None
    result = await db.execute(
        text(
            "SELECT user_id, session_id, ai_instance_id, error_info "
            "FROM execution_states WHERE execution_id = :execution_id"
        ),
        {"execution_id": str(reviewed_execution_id)},
    )
    row = result.first()
    if row is None:
        return None

    if isinstance(row, tuple):
        raw_user_id = row[0] if len(row) > 0 else None
        raw_session_id = row[1] if len(row) > 1 else None
        raw_ai_instance_id = row[2] if len(row) > 2 else None
        raw_error_info = row[3] if len(row) > 3 else None
    else:
        raw_user_id = getattr(row, "user_id", None)
        raw_session_id = getattr(row, "session_id", None)
        raw_ai_instance_id = getattr(row, "ai_instance_id", None)
        raw_error_info = getattr(row, "error_info", None)
        if raw_user_id is None and hasattr(row, "_mapping"):
            mapping = getattr(row, "_mapping")
            raw_user_id = mapping.get("user_id")
            raw_session_id = mapping.get("session_id")
            raw_ai_instance_id = mapping.get("ai_instance_id")
            raw_error_info = mapping.get("error_info")

    return ReviewedExecutionOwner(
        user_id=_parse_uuid(raw_user_id),
        session_id=_parse_uuid(raw_session_id),
        ai_instance_id=_parse_uuid(raw_ai_instance_id),
        error_info=_parse_error_info(raw_error_info),
    )


async def _resolve_user_id_from_reviewed_execution(
    db: Any,
    *,
    reviewed_execution_id: UUID | str | None,
) -> UUID | None:
    owner = await _load_reviewed_execution_owner(db, reviewed_execution_id=reviewed_execution_id)
    return owner.user_id if owner is not None else None


async def _owner_input_supersedes_reviewed_goal_wake(
    db: Any,
    *,
    user_id: UUID,
    session_id: UUID,
    target_ai_instance_id: UUID,
    reviewed_turn_id: str | None,
    reviewed_execution_id: UUID | str | None,
) -> bool:
    """Return true when newer durable Owner input invalidates this automatic wake.

    Goal continuation is a reminder derived from one reviewed turn. It must yield
    when a later human Owner boundary exists. Runtime-authored user-shaped rows are
    excluded by the shared governance actor contract.
    """

    execute = getattr(db, "execute", None)
    if not callable(execute):
        return False

    reviewed_turn_text = str(reviewed_turn_id or "").strip()
    reviewed_execution_text = str(reviewed_execution_id or "").strip()
    boundary_conditions: list[Any] = []
    if reviewed_turn_text:
        boundary_conditions.append(
            ChatMessage.message_metadata["turn_id"].as_string() == reviewed_turn_text
        )
    if reviewed_execution_text:
        boundary_conditions.append(
            ChatMessage.message_metadata["execution_id"].as_string() == reviewed_execution_text
        )
    if not boundary_conditions:
        return False

    boundary_statement = (
        select(ChatMessage.message_order)
        .where(ChatMessage.user_id == user_id)
        .where(ChatMessage.session_id == session_id)
        .where(ChatMessage.ai_instance_id == target_ai_instance_id)
        .where(or_(*boundary_conditions))
        .order_by(desc(ChatMessage.message_order))
        .limit(1)
    )
    try:
        boundary_result = await execute(boundary_statement)
        scalar_one_or_none = getattr(boundary_result, "scalar_one_or_none", None)
        if callable(scalar_one_or_none):
            reviewed_message_order = scalar_one_or_none()
        else:
            first = boundary_result.first() if callable(getattr(boundary_result, "first", None)) else None
            if isinstance(first, tuple):
                reviewed_message_order = first[0] if first else None
            elif hasattr(first, "_mapping"):
                reviewed_message_order = first._mapping.get("message_order")
            else:
                reviewed_message_order = getattr(first, "message_order", None)
        reviewed_message_order = int(reviewed_message_order)
    except (TypeError, ValueError):
        return False
    except Exception:
        logger.warning(
            "[GoalContinuationScheduler] owner-input boundary lookup failed for session=%s",
            session_id,
            exc_info=True,
        )
        return False

    newer_owner_rows_statement = (
        select(
            ChatMessage.message_order,
            ChatMessage.sender_type,
            ChatMessage.message_metadata,
        )
        .where(ChatMessage.user_id == user_id)
        .where(ChatMessage.session_id == session_id)
        .where(ChatMessage.ai_instance_id == target_ai_instance_id)
        .where(ChatMessage.message_order > reviewed_message_order)
        .where(ChatMessage.sender_type == "user")
        .order_by(ChatMessage.message_order.asc())
    )
    try:
        newer_result = await execute(newer_owner_rows_statement)
        mappings = getattr(newer_result, "mappings", None)
        if callable(mappings):
            rows = [dict(row) for row in mappings().all()]
        else:
            values = newer_result.all() if callable(getattr(newer_result, "all", None)) else []
            rows = []
            for value in values or []:
                if hasattr(value, "_mapping"):
                    rows.append(dict(value._mapping))
                elif isinstance(value, tuple):
                    rows.append(
                        {
                            "message_order": value[0] if len(value) > 0 else None,
                            "sender_type": value[1] if len(value) > 1 else None,
                            "message_metadata": value[2] if len(value) > 2 else {},
                        }
                    )
        return has_owner_input_after_reviewed_turn(
            rows,
            reviewed_message_order=reviewed_message_order,
        )
    except Exception:
        logger.warning(
            "[GoalContinuationScheduler] newer owner-input lookup failed for session=%s",
            session_id,
            exc_info=True,
        )
        return False


def _parse_uuid(value: Any) -> UUID | None:
    if value in (None, ""):
        return None
    try:
        return UUID(str(value))
    except (TypeError, ValueError):
        return None


def _parse_error_info(value: Any) -> Any:
    # Raw-text SELECTs may hand JSONB back undecoded depending on the driver.
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return None
    return value


def _reviewed_execution_publication_was_held(error_info: Any) -> bool:
    return bool(
        isinstance(error_info, dict)
        and str(error_info.get("reason") or "").strip().lower()
        == "goal_publication_held"
    )


def build_goal_continuation_execution_id(*, wake_event_id: str) -> UUID:
    normalized_wake_event_id = str(wake_event_id or "").strip()
    if not normalized_wake_event_id:
        raise ValueError("goal continuation execution identity requires wake_event_id")
    return uuid5(
        NAMESPACE_URL,
        f"kait:goal_continuation_execution:{normalized_wake_event_id}",
    )


def _resolve_goal_wake_event_id(
    *,
    decision: GoalContinuationDecision,
    reviewed_execution_id: UUID | str | None,
) -> str:
    active_goal = decision.active_goal if isinstance(decision.active_goal, dict) else {}
    metadata = decision.metadata if isinstance(decision.metadata, dict) else {}
    goal_continue = metadata.get("goal_continue") if isinstance(metadata.get("goal_continue"), dict) else {}
    return str(
        goal_continue.get("wake_event_id")
        or stable_goal_wake_event_id(
            reviewed_execution_id=reviewed_execution_id,
            goal_id=active_goal.get("goal_id"),
            cycle_index=goal_continue.get("cycle_index") or 1,
        )
    )


def _validate_existing_goal_continuation_owner(
    state: Any,
    *,
    user_id: UUID,
    session_id: UUID,
    target_ai_instance_id: UUID,
    expected_input_data: dict[str, Any],
) -> None:
    actual_identity = (
        _parse_uuid(getattr(state, "user_id", None)),
        _parse_uuid(getattr(state, "session_id", None)),
        _parse_uuid(getattr(state, "ai_instance_id", None)),
    )
    expected_identity = (user_id, session_id, target_ai_instance_id)
    if actual_identity != expected_identity:
        raise RuntimeError(
            "deterministic goal continuation execution identity is already bound "
            "to a different user/session/AI owner"
        )

    input_data = getattr(state, "input_data", None)
    if not isinstance(input_data, dict):
        raise RuntimeError(
            "deterministic goal continuation execution provenance mismatch: input_data"
        )
    if str(input_data.get("source") or "").strip() != "goal_continuation":
        raise RuntimeError(
            "deterministic goal continuation execution provenance mismatch: source"
        )
    if _parse_uuid(input_data.get("session_id")) != session_id:
        raise RuntimeError(
            "deterministic goal continuation execution provenance mismatch: session_id"
        )

    metadata = input_data.get("metadata")
    expected_metadata = expected_input_data.get("metadata")
    if not isinstance(metadata, dict) or not isinstance(expected_metadata, dict):
        raise RuntimeError(
            "deterministic goal continuation execution provenance mismatch: metadata"
        )
    goal_continue = metadata.get("goal_continue")
    expected_goal_continue = expected_metadata.get("goal_continue")
    existing_wake_event_id = (
        str(goal_continue.get("wake_event_id") or "").strip()
        if isinstance(goal_continue, dict)
        else ""
    )
    expected_wake_event_id = (
        str(expected_goal_continue.get("wake_event_id") or "").strip()
        if isinstance(expected_goal_continue, dict)
        else ""
    )
    if not existing_wake_event_id or existing_wake_event_id != expected_wake_event_id:
        raise RuntimeError(
            "deterministic goal continuation execution provenance mismatch: wake_event_id"
        )

    goal_automation = metadata.get(GOAL_AUTOMATION_METADATA_KEY)
    expected_goal_automation = expected_metadata.get(GOAL_AUTOMATION_METADATA_KEY)
    required_goal_provenance = (
        "source",
        "goal_id",
        "session_id",
        "parent_execution_id",
    )
    if not isinstance(goal_automation, dict) or not isinstance(expected_goal_automation, dict):
        raise RuntimeError(
            "deterministic goal continuation execution provenance mismatch: goal_automation"
        )
    for key in required_goal_provenance:
        actual_value = str(goal_automation.get(key) or "").strip()
        expected_value = str(expected_goal_automation.get(key) or "").strip()
        if not actual_value or actual_value != expected_value:
            raise RuntimeError(
                "deterministic goal continuation execution provenance mismatch: "
                f"goal_automation.{key}"
            )

def _goal_continuation_schedule_key(
    *,
    user_id: UUID | str | None,
    session_id: UUID | str | None,
    target_ai_instance_id: UUID | str | None,
    reviewed_execution_id: UUID | str | None,
    reviewed_turn_id: str | None,
    request_metadata: dict[str, Any] | None,
) -> str:
    _ = user_id  # User may be missing and recoverable; terminal owner identity below is the dedupe SSOT.
    metadata = request_metadata if isinstance(request_metadata, dict) else {}
    goal_continue = metadata.get("goal_continue") if isinstance(metadata.get("goal_continue"), dict) else {}
    parent_wake_event_id = str(goal_continue.get("wake_event_id") or "").strip()
    cycle_index = str(goal_continue.get("cycle_index") or "").strip()
    return ":".join(
        [
            "goal_continuation",
            str(session_id or "missing_session"),
            str(target_ai_instance_id or "missing_ai"),
            str(reviewed_execution_id or "missing_execution"),
            str(reviewed_turn_id or "missing_turn"),
            parent_wake_event_id or "no_parent_wake",
            cycle_index or "cycle_unknown",
        ]
    )


def build_goal_continuation_state_event(
    *,
    user_id: UUID | str,
    session_id: UUID | str,
    target_ai_instance_id: UUID | str,
    status: str,
    execution_id: UUID | str | None = None,
    reviewed_execution_id: UUID | str | None = None,
    reviewed_turn_id: str | None = None,
    goal_id: str | None = None,
    cycle_index: int | None = None,
    reason: str | None = None,
    events_count: int | None = None,
    wake_event_id: str | None = None,
) -> dict[str, Any]:
    normalized_status = str(status or "").strip().lower() or "running"
    payload = {
        "target": "sessions",
        "action": "updated",
        "session_id": str(session_id),
        "runtime_kind": "goal_continuation",
        "runtime_source": "goal_continuation_scheduler",
        "status": normalized_status,
        "lifecycle_status": normalized_status,
        "active": normalized_status in {"scheduled", "running"},
        "execution_id": str(execution_id) if execution_id else None,
        "events_url": f"/api/execution/events/{execution_id}" if execution_id else None,
        "status_url": f"/api/execution/status/{execution_id}" if execution_id else None,
        "reviewed_execution_id": str(reviewed_execution_id) if reviewed_execution_id else None,
        "reviewed_turn_id": str(reviewed_turn_id) if reviewed_turn_id else None,
        "goal_id": goal_id,
        "cycle_index": cycle_index,
        "wake_event_id": wake_event_id,
        "reason": reason,
        "events_count": events_count,
        "owner_profile_id": str(target_ai_instance_id),
        "owner_id": str(target_ai_instance_id),
        "user_id": str(user_id),
        "timestamp": datetime.now(UTC).isoformat(),
    }
    return {
        "event": EventType.STATE_UPDATE.value,
        "data": {key: value for key, value in payload.items() if value not in (None, "")},
    }


async def publish_goal_continuation_state_event(
    *,
    user_id: UUID | str,
    session_id: UUID | str,
    target_ai_instance_id: UUID | str,
    status: str,
    execution_id: UUID | str | None = None,
    reviewed_execution_id: UUID | str | None = None,
    reviewed_turn_id: str | None = None,
    goal_id: str | None = None,
    cycle_index: int | None = None,
    reason: str | None = None,
    events_count: int | None = None,
    wake_event_id: str | None = None,
) -> None:
    try:
        from kait_os_main.services.events.state_event_channel import get_state_event_channel

        event = build_goal_continuation_state_event(
            user_id=user_id,
            session_id=session_id,
            target_ai_instance_id=target_ai_instance_id,
            status=status,
            execution_id=execution_id,
            reviewed_execution_id=reviewed_execution_id,
            reviewed_turn_id=reviewed_turn_id,
            goal_id=goal_id,
            cycle_index=cycle_index,
            reason=reason,
            events_count=events_count,
            wake_event_id=wake_event_id,
        )
        channel = get_state_event_channel()
        await channel.publish(str(user_id), event)
        publish_scoped = getattr(channel, "publish_scoped", None)
        if callable(publish_scoped):
            await publish_scoped(
                user_id=str(user_id),
                owner_profile_id=str(target_ai_instance_id),
                event=event,
            )
    except Exception as exc:
        logger.debug("[GoalContinuationScheduler] failed to publish live state: %s", exc)


async def _append_goal_continue_journal_fact(
    db: Any,
    *,
    decision: GoalContinuationDecision,
    user_id: UUID,
    session_id: UUID,
    target_ai_instance_id: UUID,
    reviewed_turn_id: str | None,
    reviewed_execution_id: UUID | str | None,
) -> bool:
    if reviewed_execution_id in (None, ""):
        return True
    active_goal = decision.active_goal if isinstance(decision.active_goal, dict) else {}
    metadata = decision.metadata if isinstance(decision.metadata, dict) else {}
    goal_continue = metadata.get("goal_continue") if isinstance(metadata.get("goal_continue"), dict) else {}
    cycle_index = goal_continue.get("cycle_index")
    wake_event_id = goal_continue.get("wake_event_id") or stable_goal_wake_event_id(
        reviewed_execution_id=reviewed_execution_id,
        goal_id=active_goal.get("goal_id"),
        cycle_index=cycle_index or 1,
    )
    data = {
        "wake_event_id": wake_event_id,
        "goal_id": active_goal.get("goal_id"),
        "status": active_goal.get("status") or "active",
        "session_id": str(session_id),
        "target_ai_instance_id": str(target_ai_instance_id),
        "reviewed_turn_id": reviewed_turn_id,
        "cycle_index": cycle_index,
    }
    idempotency_key = wake_event_id
    row = await append_execution_event(
        db,
        execution_id=reviewed_execution_id,
        event_type=JOURNAL_EVENT_TYPE_GOAL_CONTINUE,
        data={key: value for key, value in data.items() if value not in (None, "")},
        session_id=session_id,
        ai_instance_id=target_ai_instance_id,
        user_id=user_id,
        turn_id=reviewed_turn_id,
        source=GOAL_FINALIZATION_GATE_SOURCE,
        idempotency_key=idempotency_key,
        transition_reason=RuntimeTransitionReason.GOAL_CONTINUE_WAKE,
    )
    existing_key = getattr(row, "idempotency_key", None)
    if str(existing_key or "").strip() != str(idempotency_key or "").strip():
        return True
    payload = getattr(row, "payload", None)
    if isinstance(payload, dict):
        payload_data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        if str(payload_data.get("wake_event_id") or "").strip() != str(wake_event_id or "").strip():
            return True
    created = bool(getattr(row, "_kait_created", True))
    return created


def _build_goal_continuation_execution_input(
    *,
    decision: GoalContinuationDecision,
    request_metadata: dict[str, Any] | None,
    reviewed_turn_id: str | None,
    reviewed_execution_id: UUID | str | None,
) -> dict[str, Any]:
    request = decision.request
    if request is None:
        raise ValueError("goal continuation execution input requires a decision request")
    metadata = request.metadata if isinstance(request.metadata, dict) else {}
    goal_continue_meta = metadata.get("goal_continue") if isinstance(metadata.get("goal_continue"), dict) else {}
    parent_metadata = request_metadata if isinstance(request_metadata, dict) else {}
    execution_metadata = {
        **metadata,
        "source": metadata.get("source") or "goal_continuation",
        "goal_continuation": True,
        "goal_continue": goal_continue_meta,
        "exclude_from_compaction_original_user_prompt": True,
        "reviewed_turn_id": reviewed_turn_id,
        "reviewed_execution_id": str(reviewed_execution_id) if reviewed_execution_id else None,
        "parent_request_source": parent_metadata.get("source"),
    }

    active_goal = decision.active_goal if isinstance(decision.active_goal, dict) else {}
    goal_automation = build_goal_automation_provenance(
        source="goal_continuation",
        goal_id=active_goal.get("goal_id") or goal_continue_meta.get("goal_id"),
        session_id=request.session_id,
        parent_execution_id=reviewed_execution_id,
    )
    if goal_automation is not None:
        execution_metadata[GOAL_AUTOMATION_METADATA_KEY] = goal_automation
    return {
        "source": "goal_continuation",
        "ai_instance_id": str(request.ai_instance_id),
        "session_id": str(request.session_id) if request.session_id else None,
        "user_message": request.user_message,
        "input_type": request.input_type or "text",
        "attachments": request.attachments,
        "metadata": {key: value for key, value in execution_metadata.items() if value not in (None, "")},
        "interrupt_mode": "save",
    }


async def _consume_disposition_resume_event(
    db: Any,
    *,
    decision: GoalContinuationDecision,
    user_id: UUID,
    session_id: UUID,
    target_ai_instance_id: UUID,
) -> bool:
    """Record the event that authorized one waiting-disposition resume."""

    metadata = decision.metadata if isinstance(decision.metadata, dict) else {}
    goal_continue = metadata.get("goal_continue") if isinstance(metadata.get("goal_continue"), dict) else {}
    resume = goal_continue.get("disposition_resume") if isinstance(goal_continue.get("disposition_resume"), dict) else None
    if not resume:
        return False
    event_id = str(resume.get("event_id") or "").strip()
    active_goal = decision.active_goal if isinstance(decision.active_goal, dict) else {}
    goal_id = str(goal_continue.get("goal_id") or active_goal.get("goal_id") or "").strip()
    if not event_id or not goal_id:
        return False
    revision = resume.get("disposition_goal_revision")
    return await record_goal_continuation_resume(
        goal_id=goal_id,
        resume_event_id=event_id,
        goal_revision=revision if isinstance(revision, int) else None,
        session_id=str(session_id),
        ai_instance_id=str(target_ai_instance_id),
        _context={
            "db": db,
            "user_id": str(user_id),
            "session_id": str(session_id),
            "ai_instance_id": str(target_ai_instance_id),
        },
    )


async def _prepare_goal_continuation_execution(
    db: Any,
    *,
    decision: GoalContinuationDecision,
    user_id: UUID,
    session_id: UUID,
    target_ai_instance_id: UUID,
    reviewed_turn_id: str | None,
    reviewed_execution_id: UUID | str | None,
    request_metadata: dict[str, Any] | None,
) -> GoalContinuationExecutionDecision:
    """Commit the wake fact, deterministic candidate, and admission together."""

    wake_event_id = _resolve_goal_wake_event_id(
        decision=decision,
        reviewed_execution_id=reviewed_execution_id,
    )
    execution_id = build_goal_continuation_execution_id(wake_event_id=wake_event_id)
    commit = getattr(db, "commit", None)
    if not callable(commit):
        raise RuntimeError("goal continuation preparation requires a transactional commit owner")

    try:
        await lock_session_continuation_scope(
            db,
            user_id=user_id,
            session_id=session_id,
            ai_instance_id=target_ai_instance_id,
        )
        journal_fact_created = await _append_goal_continue_journal_fact(
            db,
            decision=decision,
            user_id=user_id,
            session_id=session_id,
            target_ai_instance_id=target_ai_instance_id,
            reviewed_turn_id=reviewed_turn_id,
            reviewed_execution_id=reviewed_execution_id,
        )
        # A wake that a recorded waiting disposition authorized consumes its
        # matching event in the same transaction as the wake fact, so the same
        # Owner input / evidence event cannot wake the same goal twice.
        await _consume_disposition_resume_event(
            db,
            decision=decision,
            user_id=user_id,
            session_id=session_id,
            target_ai_instance_id=target_ai_instance_id,
        )

        state = await crud_execution_state.get_execution_state(db, execution_id)
        execution_created = state is None
        input_data = mark_session_continuation_candidate(
            _build_goal_continuation_execution_input(
                decision=decision,
                request_metadata=request_metadata,
                reviewed_turn_id=reviewed_turn_id,
                reviewed_execution_id=reviewed_execution_id,
            ),
            source="goal_continuation",
        )
        if state is None:
            state = await crud_execution_state.create_execution_state(
                db=db,
                execution_id=execution_id,
                session_id=session_id,
                ai_instance_id=target_ai_instance_id,
                user_id=user_id,
                input_data=input_data,
            )
        else:
            _validate_existing_goal_continuation_owner(
                state,
                user_id=user_id,
                session_id=session_id,
                target_ai_instance_id=target_ai_instance_id,
                expected_input_data=input_data,
            )
            normalized_status = str(getattr(state, "status", "") or "").strip().lower()
            marker = get_session_continuation_admission(state)
            queue_state = str(marker.get("queue_state") or "").strip().lower() or None
            admission_state = str(marker.get("state") or "").strip().lower() or ADMISSION_STATE_CANDIDATE
            if normalized_status not in {"", ExecutionStatus.PENDING}:
                result = GoalContinuationExecutionDecision(
                    execution_id=execution_id,
                    admission_state=admission_state,
                    queue_state=queue_state,
                    should_enqueue=False,
                    enqueued=queue_state == QUEUE_STATE_ENQUEUED,
                    terminal_status=normalized_status,
                    journal_fact_created=journal_fact_created,
                    execution_created=False,
                )
                await commit()
                return result
            if admission_state == ADMISSION_STATE_RUNNABLE and queue_state == QUEUE_STATE_ENQUEUED:
                result = GoalContinuationExecutionDecision(
                    execution_id=execution_id,
                    admission_state=admission_state,
                    queue_state=queue_state,
                    should_enqueue=False,
                    enqueued=True,
                    journal_fact_created=journal_fact_created,
                    execution_created=False,
                )
                await commit()
                return result
            state.input_data = input_data

        admission: SessionContinuationAdmissionDecision = await admit_session_continuation(
            db,
            state=state,
        )
        if admission.should_enqueue:
            from kait_os_main.services.execution.session_continuation_admission import (
                commit_goal_continuation_admission,
            )

            await commit_goal_continuation_admission(
                db,
                continuation_state=state,
            )
        marker = get_session_continuation_admission(state)
        result = GoalContinuationExecutionDecision(
            execution_id=execution_id,
            admission_state=admission.state,
            queue_state=str(marker.get("queue_state") or QUEUE_STATE_NOT_ENQUEUED),
            should_enqueue=admission.should_enqueue,
            enqueued=False,
            blocking_execution_id=admission.blocking_execution_id,
            journal_fact_created=journal_fact_created,
            execution_created=execution_created,
            publication_claim_token=admission.publication_claim_token,
            publication_process_generation=admission.publication_process_generation,
        )
        if not admission.should_enqueue:
            await commit()
        return result
    except BaseException:
        rollback = getattr(db, "rollback", None)
        if callable(rollback):
            try:
                await rollback()
            except Exception:
                logger.exception("[GoalContinuationScheduler] preparation rollback failed")
        raise


async def _persist_goal_continuation_publication_result(
    db: Any,
    *,
    execution_id: UUID,
    claim_token: str,
    process_generation: str,
    error: BaseException | None,
) -> None:
    state = await mark_session_continuation_enqueue_result(
        db,
        execution_id=execution_id,
        claim_token=claim_token,
        process_generation=process_generation,
        error=error,
    )
    if state is None:
        raise RuntimeError("goal continuation publication marker owner row is missing")
    commit = getattr(db, "commit", None)
    if not callable(commit):
        raise RuntimeError("goal continuation publication marker requires a commit owner")
    await commit()


async def _enqueue_goal_continuation_execution(
    db: Any,
    *,
    decision: GoalContinuationDecision,
    user_id: UUID,
    session_id: UUID,
    target_ai_instance_id: UUID,
    reviewed_turn_id: str | None,
    reviewed_execution_id: UUID | str | None,
    request_metadata: dict[str, Any] | None,
) -> GoalContinuationExecutionDecision:
    prepared = await _prepare_goal_continuation_execution(
        db,
        decision=decision,
        user_id=user_id,
        session_id=session_id,
        target_ai_instance_id=target_ai_instance_id,
        reviewed_turn_id=reviewed_turn_id,
        reviewed_execution_id=reviewed_execution_id,
        request_metadata=request_metadata,
    )
    if not prepared.should_enqueue:
        return prepared

    claim_token = prepared.publication_claim_token
    claim_generation = prepared.publication_process_generation
    if claim_token is None or claim_generation is None:
        raise RuntimeError("goal continuation queue publication is missing its durable claim")

    try:
        await publish_session_runtime_state_event_snapshot(
            db=db,
            user_id=user_id,
            session_id=session_id,
            source="goal_continuation_enqueue",
            execution_id=prepared.execution_id,
            owner_profile_id=target_ai_instance_id,
        )
    except Exception as snapshot_exc:
        logger.debug(
            "[GoalContinuationScheduler] failed to publish prepared state snapshot: %s",
            snapshot_exc,
        )

    try:
        await enqueue_graph_execution(str(prepared.execution_id))
    except Exception as enqueue_exc:
        marker_persisted = True
        publication_error: str | None = None
        try:
            await _persist_goal_continuation_publication_result(
                db,
                execution_id=prepared.execution_id,
                claim_token=claim_token,
                process_generation=claim_generation,
                error=enqueue_exc,
            )
        except Exception as marker_exc:
            marker_persisted = False
            publication_error = str(marker_exc) or marker_exc.__class__.__name__
            rollback = getattr(db, "rollback", None)
            if callable(rollback):
                try:
                    await rollback()
                except Exception:
                    logger.exception(
                        "[GoalContinuationScheduler] publication failure marker rollback failed"
                    )
            logger.exception(
                "[GoalContinuationScheduler] failed to persist enqueue failure marker: %s",
                prepared.execution_id,
            )
        return replace(
            prepared,
            queue_state=(
                QUEUE_STATE_ENQUEUE_FAILED
                if marker_persisted
                else prepared.queue_state
            ),
            enqueued=False,
            publication_marker_persisted=marker_persisted,
            enqueue_error=str(enqueue_exc) or enqueue_exc.__class__.__name__,
            publication_error=publication_error,
        )

    try:
        await _persist_goal_continuation_publication_result(
            db,
            execution_id=prepared.execution_id,
            claim_token=claim_token,
            process_generation=claim_generation,
            error=None,
        )
    except Exception as marker_exc:
        rollback = getattr(db, "rollback", None)
        if callable(rollback):
            try:
                await rollback()
            except Exception:
                logger.exception(
                    "[GoalContinuationScheduler] publication success marker rollback failed"
                )
        logger.exception(
            "[GoalContinuationScheduler] queue accepted but success marker did not commit: %s",
            prepared.execution_id,
        )
        return replace(
            prepared,
            enqueued=True,
            publication_marker_persisted=False,
            publication_error=str(marker_exc) or marker_exc.__class__.__name__,
        )

    return replace(
        prepared,
        queue_state=QUEUE_STATE_ENQUEUED,
        enqueued=True,
        publication_marker_persisted=True,
    )


async def _persist_goal_continuation_suspension(
    db: Any,
    *,
    goal_id: str,
    reason: str,
    resume_condition: str,
    details: dict[str, Any],
    user_id: UUID,
    session_id: UUID,
    target_ai_instance_id: UUID,
) -> bool:
    """Commit suspension before any success projection leaves the transaction owner."""

    mutated = await suspend_goal_continuation_control(
        goal_id=goal_id,
        reason=reason,
        resume_condition=resume_condition,
        details=details,
        session_id=str(session_id),
        ai_instance_id=str(target_ai_instance_id),
        _context={
            "db": db,
            "user_id": str(user_id),
            "session_id": str(session_id),
            "ai_instance_id": str(target_ai_instance_id),
        },
    )
    if not mutated:
        return False

    commit = getattr(db, "commit", None)
    if not callable(commit):
        return False
    try:
        await commit()
    except Exception:
        rollback = getattr(db, "rollback", None)
        if callable(rollback):
            try:
                await rollback()
            except Exception:
                logger.exception("[GoalContinuationScheduler] rollback failed after suspension commit failure")
        logger.exception("[GoalContinuationScheduler] failed to commit goal continuation suspension")
        return False
    return True


async def _persist_goal_dependent_worker_wait(
    db: Any,
    *,
    goal_id: str,
    hold: dict[str, Any] | None,
    user_id: UUID,
    session_id: UUID,
    target_ai_instance_id: UUID,
) -> bool:
    """Commit the waiting disposition before reporting the refusal as its own state."""

    recorded = await record_goal_dependent_worker_wait(
        goal_id=goal_id,
        hold=hold,
        session_id=str(session_id),
        ai_instance_id=str(target_ai_instance_id),
        _context={
            "db": db,
            "user_id": str(user_id),
            "session_id": str(session_id),
            "ai_instance_id": str(target_ai_instance_id),
        },
    )
    if not recorded:
        return False
    commit = getattr(db, "commit", None)
    if not callable(commit):
        return False
    try:
        await commit()
    except Exception:
        rollback = getattr(db, "rollback", None)
        if callable(rollback):
            try:
                await rollback()
            except Exception:
                logger.exception("[GoalContinuationScheduler] rollback failed after dependent wait commit failure")
        logger.exception("[GoalContinuationScheduler] failed to commit goal dependent worker wait")
        return False
    return True


async def _run_goal_continuation_task(
    *,
    session_factory: SessionFactory,
    service_factory: ServiceFactory | None,
    gate_factory: GoalGateFactory,
    user_id: UUID | str,
    session_id: UUID | str,
    target_ai_instance_id: UUID | str,
    reviewed_turn_id: str | None,
    reviewed_execution_id: UUID | str | None,
    request_metadata: dict[str, Any] | None,
    source: str,
    is_interrupted: bool = False,
    terminal_status: str = "completed",
) -> dict[str, Any]:
    _ = source
    _ = service_factory  # Legacy injection seam retained; execution-backed continuation owns runtime now.
    parsed_session_id = UUID(str(session_id))
    parsed_target_ai_id = UUID(str(target_ai_instance_id))
    async with session_factory() as db:
        can_load_reviewed_owner = reviewed_execution_id not in (None, "") and callable(getattr(db, "execute", None))
        reviewed_owner = (
            await _load_reviewed_execution_owner(db, reviewed_execution_id=reviewed_execution_id)
            if can_load_reviewed_owner
            else None
        )
        try:
            parsed_user_id = UUID(str(user_id))
        except (TypeError, ValueError):
            if reviewed_owner is None or reviewed_owner.user_id is None:
                await publish_goal_continuation_state_event(
                    user_id=user_id or "unknown",
                    session_id=parsed_session_id,
                    target_ai_instance_id=parsed_target_ai_id,
                    status="skipped",
                    reviewed_execution_id=reviewed_execution_id,
                    reviewed_turn_id=reviewed_turn_id,
                    reason="missing_user_id",
                )
                return {"scheduled": False, "reason": "missing_user_id"}
            parsed_user_id = reviewed_owner.user_id

        owner_mismatch_reason: str | None = None
        if can_load_reviewed_owner and reviewed_owner is None:
            owner_mismatch_reason = "reviewed_execution_not_found"
        elif reviewed_owner is not None:
            if reviewed_owner.user_id is not None and reviewed_owner.user_id != parsed_user_id:
                owner_mismatch_reason = "reviewed_execution_user_mismatch"
            elif reviewed_owner.session_id is not None and reviewed_owner.session_id != parsed_session_id:
                owner_mismatch_reason = "reviewed_execution_session_mismatch"
            elif reviewed_owner.ai_instance_id is not None and reviewed_owner.ai_instance_id != parsed_target_ai_id:
                owner_mismatch_reason = "reviewed_execution_ai_mismatch"
        if owner_mismatch_reason is not None:
            await publish_goal_continuation_state_event(
                user_id=parsed_user_id,
                session_id=parsed_session_id,
                target_ai_instance_id=parsed_target_ai_id,
                status="skipped",
                reviewed_execution_id=reviewed_execution_id,
                reviewed_turn_id=reviewed_turn_id,
                reason=owner_mismatch_reason,
            )
            return {"scheduled": False, "reason": owner_mismatch_reason}

        # Scheduling-time flags can be stale by the time this deferred task runs;
        # the durable parent row is the stop-order SSOT. A reviewed execution the
        # user explicitly stopped must never seed an automatic goal continuation,
        # while backend-caused interruptions (restart/shutdown) stay continuable.
        reviewed_stop_accepted = False
        if reviewed_owner is not None and not is_explicit_user_stop(reviewed_owner.error_info):
            # A stop accepted while the reviewed turn was still RUNNING is already
            # durable (execution_cancel_request) before any terminal reflects it.
            from kait_os_main.services.execution.execution_cancel_request import (
                load_explicit_stop_intent,
            )

            reviewed_stop_accepted = bool(
                await load_explicit_stop_intent(db, execution_id=UUID(str(reviewed_execution_id)))
            )
        if reviewed_owner is not None and (
            reviewed_stop_accepted or is_explicit_user_stop(reviewed_owner.error_info)
        ):
            await publish_goal_continuation_state_event(
                user_id=parsed_user_id,
                session_id=parsed_session_id,
                target_ai_instance_id=parsed_target_ai_id,
                status="skipped",
                reviewed_execution_id=reviewed_execution_id,
                reviewed_turn_id=reviewed_turn_id,
                reason="reviewed_execution_stopped_by_user",
            )
            return {"scheduled": False, "reason": "reviewed_execution_stopped_by_user"}

        # A publication-held parent has no committed Owner response from which a
        # Goal wake may derive authority.  This also closes the late-task race in
        # which an already-created scheduler task runs after the parent terminalizes.
        if reviewed_owner is not None and _reviewed_execution_publication_was_held(
            reviewed_owner.error_info
        ):
            await publish_goal_continuation_state_event(
                user_id=parsed_user_id,
                session_id=parsed_session_id,
                target_ai_instance_id=parsed_target_ai_id,
                status="skipped",
                reviewed_execution_id=reviewed_execution_id,
                reviewed_turn_id=reviewed_turn_id,
                reason="reviewed_execution_publication_held",
            )
            return {
                "scheduled": False,
                "reason": "reviewed_execution_publication_held",
            }

        if await _owner_input_supersedes_reviewed_goal_wake(
            db,
            user_id=parsed_user_id,
            session_id=parsed_session_id,
            target_ai_instance_id=parsed_target_ai_id,
            reviewed_turn_id=reviewed_turn_id,
            reviewed_execution_id=reviewed_execution_id,
        ):
            await publish_goal_continuation_state_event(
                user_id=parsed_user_id,
                session_id=parsed_session_id,
                target_ai_instance_id=parsed_target_ai_id,
                status="skipped",
                reviewed_execution_id=reviewed_execution_id,
                reviewed_turn_id=reviewed_turn_id,
                reason="owner_input_after_reviewed_turn",
            )
            return {"scheduled": False, "reason": "owner_input_after_reviewed_turn"}

        gate = gate_factory()
        decision = await gate.evaluate(
            db,
            persistence_completed=True,
            is_interrupted=is_interrupted,
            world_session_id=None,
            user_id=parsed_user_id,
            session_id=parsed_session_id,
            target_ai_instance_id=parsed_target_ai_id,
            reviewed_turn_id=reviewed_turn_id,
            reviewed_execution_id=reviewed_execution_id,
            terminal_status=terminal_status,
            request_metadata=request_metadata,
        )
        goal_continue_meta = decision.metadata.get("goal_continue") if isinstance(decision.metadata, dict) and isinstance(decision.metadata.get("goal_continue"), dict) else {}
        goal_id = None
        cycle_index = None
        wake_event_id = None
        if isinstance(decision.active_goal, dict):
            goal_id = decision.active_goal.get("goal_id")
        if isinstance(goal_continue_meta, dict):
            cycle_index = goal_continue_meta.get("cycle_index")
            wake_event_id = goal_continue_meta.get("wake_event_id")
        if not decision.should_continue or decision.request is None:
            inactive_status_reason = str(decision.reason or "").strip().lower()
            suspension_reason: str | None = None
            suspension_details: dict[str, Any] = {}
            resume_condition: str | None = None
            active_goal_id = decision.active_goal.get("goal_id") if isinstance(decision.active_goal, dict) else None
            if inactive_status_reason == "goal_budget_exhausted":
                suspension_reason = "token_budget_exhausted"
                suspension_details = {
                    "token_budget": decision.active_goal.get("token_budget") if isinstance(decision.active_goal, dict) else None,
                    "observed_tokens_used": decision.active_goal.get("tokens_used") if isinstance(decision.active_goal, dict) else None,
                }
                resume_condition = "Increase the continuation budget and explicitly resume the same goal."
            elif inactive_status_reason == "goal_continue_cycle_limit":
                parent_goal_continue = request_metadata.get("goal_continue") if isinstance(request_metadata, dict) and isinstance(request_metadata.get("goal_continue"), dict) else {}
                suspension_reason = "max_cycles_reached"
                suspension_details = {
                    "last_cycle_index": parent_goal_continue.get("cycle_index"),
                    "max_cycles": parent_goal_continue.get("max_cycles"),
                }
                resume_condition = "Start a new bounded continuation lease after explicit resume, new evidence, or user input."
            suspension_persisted = False
            if suspension_reason and active_goal_id:
                suspension_persisted = await _persist_goal_continuation_suspension(
                    db,
                    goal_id=str(active_goal_id),
                    reason=suspension_reason,
                    resume_condition=resume_condition or "explicit resume",
                    details=suspension_details,
                    user_id=parsed_user_id,
                    session_id=parsed_session_id,
                    target_ai_instance_id=parsed_target_ai_id,
                )
            if suspension_reason and suspension_persisted:
                state_status = "continuation_suspended"
            elif suspension_reason:
                state_status = "continuation_suspend_persist_failed"
            elif inactive_status_reason == NO_ACTIVE_GOAL_OPEN_COMMITMENT_REASON:
                # The response announced follow-up work while no Goal carried it.
                # Record that as its own lifecycle state so the gap is visible
                # rather than collapsing into an ordinary skip.
                state_status = NO_ACTIVE_GOAL_OPEN_COMMITMENT_REASON
            elif inactive_status_reason == GOAL_CONTINUATION_WAITING_FOR_DEPENDENT_WAKE_REASON:
                # The only outstanding dependent work already holds a registered
                # terminal worker wake. Record that as the durable disposition so
                # the goal stays active and the worker_fact (or its failure/timeout
                # recovery) is what wakes it, instead of a generic continuation
                # that can only report the same wait again.
                dependent_hold = (
                    decision.metadata.get(DEPENDENT_WORKER_WAKE_HOLD_KEY)
                    if isinstance(decision.metadata, dict)
                    else None
                )
                dependent_wait_persisted = False
                if active_goal_id:
                    dependent_wait_persisted = await _persist_goal_dependent_worker_wait(
                        db,
                        goal_id=str(active_goal_id),
                        hold=dependent_hold if isinstance(dependent_hold, dict) else None,
                        user_id=parsed_user_id,
                        session_id=parsed_session_id,
                        target_ai_instance_id=parsed_target_ai_id,
                    )
                state_status = (
                    GOAL_CONTINUATION_WAITING_FOR_DEPENDENT_WAKE_REASON
                    if dependent_wait_persisted
                    else "continuation_disposition_persist_failed"
                )
            elif inactive_status_reason in {
                GOAL_CONTINUATION_WAITING_FOR_OWNER_REASON,
                GOAL_CONTINUATION_WAITING_FOR_EVIDENCE_REASON,
            }:
                # The objective stays open; only the matching new event may wake
                # it again. Report the waiting disposition as its own state so the
                # refusal is not indistinguishable from an ordinary skip.
                state_status = inactive_status_reason
            else:
                state_status = inactive_status_reason if inactive_status_reason in {"no_active_goal"} or inactive_status_reason.startswith("goal_status_") else "skipped"
            await publish_goal_continuation_state_event(
                user_id=parsed_user_id,
                session_id=parsed_session_id,
                target_ai_instance_id=parsed_target_ai_id,
                status=state_status,
                reviewed_execution_id=reviewed_execution_id,
                reviewed_turn_id=reviewed_turn_id,
                goal_id=goal_id,
                cycle_index=cycle_index,
                reason=decision.reason,
                wake_event_id=wake_event_id,
            )
            return {"scheduled": False, "reason": decision.reason}

        loaded_user = await _load_user(db, user_id=parsed_user_id)
        if loaded_user is None:
            await publish_goal_continuation_state_event(
                user_id=parsed_user_id,
                session_id=parsed_session_id,
                target_ai_instance_id=parsed_target_ai_id,
                status="skipped",
                reviewed_execution_id=reviewed_execution_id,
                reviewed_turn_id=reviewed_turn_id,
                goal_id=goal_id,
                cycle_index=cycle_index,
                reason="user_not_found",
                wake_event_id=wake_event_id,
            )
            return {"scheduled": False, "reason": "user_not_found", "decision": decision.reason}

        if not _goal_continuation_turn_enabled():
            await publish_goal_continuation_state_event(
                user_id=parsed_user_id,
                session_id=parsed_session_id,
                target_ai_instance_id=parsed_target_ai_id,
                status="skipped",
                reviewed_execution_id=reviewed_execution_id,
                reviewed_turn_id=reviewed_turn_id,
                goal_id=goal_id,
                cycle_index=cycle_index,
                reason="synthetic_turn_disabled",
                wake_event_id=wake_event_id,
            )
            return {"scheduled": False, "reason": "synthetic_turn_disabled", "decision": decision.reason}

        try:
            execution_decision = await _enqueue_goal_continuation_execution(
                db,
                decision=decision,
                user_id=parsed_user_id,
                session_id=parsed_session_id,
                target_ai_instance_id=parsed_target_ai_id,
                reviewed_turn_id=reviewed_turn_id,
                reviewed_execution_id=reviewed_execution_id,
                request_metadata=request_metadata,
            )
        except Exception as exc:
            await publish_goal_continuation_state_event(
                user_id=parsed_user_id,
                session_id=parsed_session_id,
                target_ai_instance_id=parsed_target_ai_id,
                status="failed",
                reviewed_execution_id=reviewed_execution_id,
                reviewed_turn_id=reviewed_turn_id,
                goal_id=goal_id,
                cycle_index=cycle_index,
                reason=type(exc).__name__,
                wake_event_id=wake_event_id,
            )
            raise

    continuation_execution_id = execution_decision.execution_id
    if execution_decision.terminal_status:
        lifecycle_status = "already_terminal"
        result_reason = f"continuation_execution_{execution_decision.terminal_status}"
        scheduled = False
    elif execution_decision.admission_state == ADMISSION_STATE_DEFERRED:
        lifecycle_status = "scheduled"
        result_reason = "active_execution_blocker_deferred"
        scheduled = True
    elif execution_decision.enqueue_error:
        lifecycle_status = "scheduled"
        result_reason = "enqueue_failed_recovery_pending"
        scheduled = True
    elif execution_decision.enqueued and not execution_decision.publication_marker_persisted:
        lifecycle_status = "scheduled"
        result_reason = "queue_accepted_marker_uncommitted"
        scheduled = True
    elif execution_decision.enqueued:
        lifecycle_status = "scheduled"
        result_reason = decision.reason
        scheduled = True
    else:
        lifecycle_status = "scheduled"
        result_reason = decision.reason
        scheduled = True

    await publish_goal_continuation_state_event(
        user_id=parsed_user_id,
        session_id=parsed_session_id,
        target_ai_instance_id=parsed_target_ai_id,
        status=lifecycle_status,
        execution_id=continuation_execution_id,
        reviewed_execution_id=reviewed_execution_id,
        reviewed_turn_id=reviewed_turn_id,
        goal_id=goal_id,
        cycle_index=cycle_index,
        reason=result_reason,
        wake_event_id=wake_event_id,
    )
    return {
        "scheduled": scheduled,
        "reason": result_reason,
        "execution_id": str(continuation_execution_id),
        "events_url": f"/api/execution/events/{continuation_execution_id}",
        "status_url": f"/api/execution/status/{continuation_execution_id}",
        "goal_id": decision.active_goal.get("goal_id") if isinstance(decision.active_goal, dict) else None,
        "wake_event_id": wake_event_id,
        "admission_state": execution_decision.admission_state,
        "queue_state": execution_decision.queue_state,
        "enqueued": execution_decision.enqueued,
        "blocking_execution_id": (
            str(execution_decision.blocking_execution_id)
            if execution_decision.blocking_execution_id is not None
            else None
        ),
        "journal_fact_created": execution_decision.journal_fact_created,
        "execution_created": execution_decision.execution_created,
        "publication_marker_persisted": execution_decision.publication_marker_persisted,
        "enqueue_error": execution_decision.enqueue_error,
        "publication_error": execution_decision.publication_error,
        "terminal_status": execution_decision.terminal_status,
    }


def _consume_task_result(task: asyncio.Task[Any]) -> None:
    _PENDING_GOAL_CONTINUATION_TASKS.discard(task)
    schedule_key = _PENDING_GOAL_CONTINUATION_TASK_KEYS.pop(task, None)
    if schedule_key:
        _PENDING_GOAL_CONTINUATION_KEYS.discard(schedule_key)
    try:
        task.result()
    except asyncio.CancelledError:
        logger.debug("[GoalContinuationScheduler] goal continuation task cancelled")
    except Exception:
        logger.exception("[GoalContinuationScheduler] goal continuation task failed")


async def _suspend_goal_after_cycle_limit(
    *,
    session_factory: SessionFactory,
    user_id: UUID | str,
    session_id: UUID | str,
    target_ai_instance_id: UUID | str,
    request_metadata: dict[str, Any] | None,
    reviewed_turn_id: str | None,
    reviewed_execution_id: UUID | str | None,
) -> dict[str, Any]:
    parsed_user_id = UUID(str(user_id))
    parsed_session_id = UUID(str(session_id))
    parsed_target_ai_id = UUID(str(target_ai_instance_id))
    metadata = request_metadata if isinstance(request_metadata, dict) else {}
    goal_continue = metadata.get("goal_continue") if isinstance(metadata.get("goal_continue"), dict) else {}
    async with session_factory() as db:
        active_goal = await load_session_active_goal(db, user_id=parsed_user_id, session_id=parsed_session_id)
        goal_id = active_goal.get("goal_id") if isinstance(active_goal, dict) else None
        if not goal_id:
            return {"scheduled": False, "reason": "goal_continue_cycle_limit_no_active_goal"}
        persisted = await _persist_goal_continuation_suspension(
            db,
            goal_id=str(goal_id),
            reason="max_cycles_reached",
            resume_condition="Start a new bounded continuation lease after explicit resume, new evidence, or user input.",
            details={
                "last_cycle_index": goal_continue.get("cycle_index"),
                "max_cycles": goal_continue.get("max_cycles"),
            },
            user_id=parsed_user_id,
            session_id=parsed_session_id,
            target_ai_instance_id=parsed_target_ai_id,
        )
    status = "continuation_suspended" if persisted else "continuation_suspend_persist_failed"
    await publish_goal_continuation_state_event(
        user_id=parsed_user_id,
        session_id=parsed_session_id,
        target_ai_instance_id=parsed_target_ai_id,
        status=status,
        reviewed_execution_id=reviewed_execution_id,
        reviewed_turn_id=reviewed_turn_id,
        goal_id=str(goal_id),
        cycle_index=goal_continue.get("cycle_index"),
        reason="goal_continue_cycle_limit",
        wake_event_id=goal_continue.get("wake_event_id"),
    )
    return {"scheduled": False, "reason": "goal_continue_cycle_limit", "suspension_persisted": persisted}


def schedule_goal_continuation_after_terminal_persistence(
    *,
    persistence_completed: bool,
    is_interrupted: bool,
    world_session_id: UUID | str | None,
    user_id: UUID | str | None,
    session_id: UUID | str | None,
    target_ai_instance_id: UUID | str | None,
    reviewed_turn_id: str | None = None,
    reviewed_execution_id: UUID | str | None = None,
    request_metadata: dict[str, Any] | None = None,
    terminal_status: str = "completed",
    source: str = "conversation_terminal_persistence",
    session_factory: SessionFactory | None = None,
    service_factory: ServiceFactory | None = None,
    gate_factory: GoalGateFactory = GoalFinalizationGate,
) -> asyncio.Task[Any] | None:
    if not _flag_enabled("KAIT_ENABLE_GOAL_CONTINUATION_GATE"):
        logger.debug("[GoalContinuationScheduler] skip goal continuation: gate_disabled")
        return None
    should_schedule, reason = should_consider_goal_continuation(
        persistence_completed=persistence_completed,
        is_interrupted=is_interrupted,
        world_session_id=world_session_id,
        user_id=user_id,
        session_id=session_id,
        target_ai_instance_id=target_ai_instance_id,
        terminal_status=terminal_status,
        request_metadata=request_metadata,
    )
    if not should_schedule and reason == "missing_user_id" and reviewed_execution_id not in (None, ""):
        should_schedule, recovery_reason = should_consider_goal_continuation(
            persistence_completed=persistence_completed,
            is_interrupted=is_interrupted,
            world_session_id=world_session_id,
            user_id="00000000-0000-0000-0000-000000000000",
            session_id=session_id,
            target_ai_instance_id=target_ai_instance_id,
            terminal_status=terminal_status,
            request_metadata=request_metadata,
        )
        if should_schedule:
            reason = f"{recovery_reason}_user_id_recoverable_from_reviewed_execution"
    if (
        not should_schedule
        and reason == "goal_continue_cycle_limit"
        and user_id not in (None, "")
        and session_id not in (None, "")
        and target_ai_instance_id not in (None, "")
    ):
        factory = session_factory or _default_session_factory
        try:
            task = asyncio.create_task(
                _suspend_goal_after_cycle_limit(
                    session_factory=factory,
                    user_id=user_id,
                    session_id=session_id,
                    target_ai_instance_id=target_ai_instance_id,
                    request_metadata=request_metadata,
                    reviewed_turn_id=reviewed_turn_id,
                    reviewed_execution_id=reviewed_execution_id,
                ),
                name="goal_continuation_cycle_limit_suspension",
            )
        except Exception:
            raise
        _PENDING_GOAL_CONTINUATION_TASKS.add(task)
        task.add_done_callback(_consume_task_result)
        return task
    if not should_schedule:
        logger.debug("[GoalContinuationScheduler] skip goal continuation: %s", reason)
        return None

    schedule_key = _goal_continuation_schedule_key(
        user_id=user_id,
        session_id=session_id,
        target_ai_instance_id=target_ai_instance_id,
        reviewed_execution_id=reviewed_execution_id,
        reviewed_turn_id=reviewed_turn_id,
        request_metadata=request_metadata,
    )
    if schedule_key in _PENDING_GOAL_CONTINUATION_KEYS:
        logger.debug("[GoalContinuationScheduler] skip goal continuation: duplicate_schedule_key")
        return None
    _PENDING_GOAL_CONTINUATION_KEYS.add(schedule_key)

    factory = session_factory or _default_session_factory
    if user_id not in (None, ""):
        try:
            asyncio.create_task(
                publish_goal_continuation_state_event(
                    user_id=user_id,
                    session_id=session_id,
                    target_ai_instance_id=target_ai_instance_id,
                    status="scheduled",
                    reviewed_execution_id=reviewed_execution_id,
                    reviewed_turn_id=reviewed_turn_id,
                    reason=reason,
                ),
                name="goal_continuation_state_scheduled",
            )
        except Exception as state_exc:
            logger.debug("[GoalContinuationScheduler] failed to schedule live state event: %s", state_exc)
    try:
        task = asyncio.create_task(
            _run_goal_continuation_task(
                session_factory=factory,
                service_factory=service_factory,
                gate_factory=gate_factory,
                user_id=user_id,
                session_id=session_id,
                target_ai_instance_id=target_ai_instance_id,
                reviewed_turn_id=reviewed_turn_id,
                reviewed_execution_id=reviewed_execution_id,
                request_metadata=request_metadata,
                source=source,
                is_interrupted=bool(is_interrupted),
                terminal_status=terminal_status,
            ),
            name="goal_continuation_after_terminal_persistence",
        )
    except Exception:
        _PENDING_GOAL_CONTINUATION_KEYS.discard(schedule_key)
        raise
    _PENDING_GOAL_CONTINUATION_TASKS.add(task)
    _PENDING_GOAL_CONTINUATION_TASK_KEYS[task] = schedule_key
    task.add_done_callback(_consume_task_result)
    return task


async def wait_for_pending_goal_continuation_tasks(timeout: float | None = None) -> None:
    if not _PENDING_GOAL_CONTINUATION_TASKS:
        return
    tasks = list(_PENDING_GOAL_CONTINUATION_TASKS)
    if timeout is None:
        await asyncio.gather(*tasks, return_exceptions=True)
        return
    await asyncio.wait(tasks, timeout=timeout)


__all__ = [
    "build_goal_continuation_state_event",
    "publish_goal_continuation_state_event",
    "schedule_goal_continuation_after_terminal_persistence",
    "wait_for_pending_goal_continuation_tasks",
]
