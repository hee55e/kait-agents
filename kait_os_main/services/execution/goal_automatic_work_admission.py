"""Authorization and cancellation boundary for Goal-bound automatic executions.

A Goal lifecycle row is the current authority. Automatic executions may outlive
producer admission, so provenance must travel with the execution and the runner
must re-check the latest Goal state after lease claim but before start facts or
provider/tool effects.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import event, select
from sqlalchemy.orm import Session

from kait_os_main.db_models.execution_state import ExecutionState, ExecutionStatus
from kait_os_main.services.execution.goal_finalization_gate import load_session_active_goal
from kait_os_main.services.execution.journal_writer import append_execution_event
from kait_os_main.services.execution.status_transition_service import append_status_transition_journal_events
from kait_os_main.utils.text_coercion import coerce_optional_text

logger = logging.getLogger(__name__)

GOAL_AUTOMATION_METADATA_KEY = "goal_automation"
GOAL_AUTOMATIC_WORK_ADMISSION_SOURCE = "goal_automatic_work_admission"
GOAL_AUTOMATIC_CANCEL_REASON = "goal_status_paused"
_GOAL_AUTOMATIC_CANCEL_REASON_BY_STATUS = {
    "paused": GOAL_AUTOMATIC_CANCEL_REASON,
    "blocked": "goal_status_blocked",
    "budget_limited": "goal_status_budget_limited",
    "complete": "goal_status_complete",
    "cleared": "goal_cleared",
}
GOAL_AUTOMATIC_WORK_SOURCES = frozenset(
    {
        "goal_continuation",
        "worker_fact_terminal_parent_continuation",
    }
)
_PENDING_GOAL_AUTOMATIC_CANCEL_NOTIFICATIONS_KEY = "_pending_goal_automatic_cancel_notifications"
_PENDING_GOAL_AUTOMATIC_CANCEL_TASKS: set[asyncio.Task[Any]] = set()


@dataclass(frozen=True, slots=True)
class GoalAutomationBinding:
    source: str
    goal_id: str
    session_id: str | None = None
    parent_execution_id: str | None = None
    provenance_mode: str = "explicit"


@dataclass(frozen=True, slots=True)
class GoalAutomaticWorkAuthorization:
    allowed: bool
    reason: str
    binding: GoalAutomationBinding | None = None
    active_goal: dict[str, Any] | None = None


def _coerce_uuid(value: Any) -> UUID | None:
    text = coerce_optional_text(value)
    if text is None:
        return None
    try:
        return UUID(text)
    except (TypeError, ValueError):
        return None


def _goal_automatic_cancel_reason(goal_status: Any) -> str:
    normalized_status = (coerce_optional_text(goal_status) or "").lower()
    return _GOAL_AUTOMATIC_CANCEL_REASON_BY_STATUS.get(
        normalized_status,
        f"goal_status_{normalized_status}" if normalized_status else "goal_not_found",
    )


def build_goal_automation_provenance(
    *,
    source: str,
    goal_id: Any,
    session_id: Any = None,
    parent_execution_id: Any = None,
) -> dict[str, Any] | None:
    normalized_source = (coerce_optional_text(source) or "").lower()
    normalized_goal_id = coerce_optional_text(goal_id)
    if normalized_source not in GOAL_AUTOMATIC_WORK_SOURCES or not normalized_goal_id:
        return None
    payload = {
        "version": 1,
        "source": normalized_source,
        "goal_id": normalized_goal_id,
        "session_id": coerce_optional_text(session_id),
        "parent_execution_id": coerce_optional_text(parent_execution_id),
    }
    return {key: value for key, value in payload.items() if value not in (None, "")}


def extract_goal_automation_binding(input_data: Any) -> GoalAutomationBinding | None:
    if not isinstance(input_data, dict):
        return None
    metadata = input_data.get("metadata") if isinstance(input_data.get("metadata"), dict) else {}
    input_source = (coerce_optional_text(input_data.get("source")) or "").lower()

    explicit = metadata.get(GOAL_AUTOMATION_METADATA_KEY)
    if isinstance(explicit, dict):
        source = (coerce_optional_text(explicit.get("source")) or input_source).lower()
        goal_id = coerce_optional_text(explicit.get("goal_id"))
        if source in GOAL_AUTOMATIC_WORK_SOURCES and goal_id:
            return GoalAutomationBinding(
                source=source,
                goal_id=goal_id,
                session_id=coerce_optional_text(explicit.get("session_id")) or coerce_optional_text(input_data.get("session_id")),
                parent_execution_id=coerce_optional_text(explicit.get("parent_execution_id")),
                provenance_mode="explicit",
            )

    # Bounded compatibility for Goal continuation rows created before explicit
    # goal_automation provenance existed. The structured goal_continue fact owns
    # the Goal id; source text alone is never enough to bind worker continuations.
    if input_source == "goal_continuation":
        goal_continue = metadata.get("goal_continue")
        if isinstance(goal_continue, dict):
            goal_id = coerce_optional_text(goal_continue.get("goal_id"))
            if goal_id:
                return GoalAutomationBinding(
                    source="goal_continuation",
                    goal_id=goal_id,
                    session_id=coerce_optional_text(goal_continue.get("session_id"))
                    or coerce_optional_text(input_data.get("session_id")),
                    parent_execution_id=coerce_optional_text(goal_continue.get("reviewed_execution_id")),
                    provenance_mode="legacy_goal_continue_fact",
                )
    return None


def inherit_goal_automation_provenance(
    *,
    parent_input_data: Any,
    source: str,
    parent_execution_id: Any = None,
    session_id: Any = None,
) -> dict[str, Any] | None:
    parent_binding = extract_goal_automation_binding(parent_input_data)
    if parent_binding is None:
        return None
    return build_goal_automation_provenance(
        source=source,
        goal_id=parent_binding.goal_id,
        session_id=session_id or parent_binding.session_id,
        parent_execution_id=parent_execution_id,
    )


async def authorize_goal_automation_binding(
    db: Any,
    *,
    binding: GoalAutomationBinding | None,
    user_id: Any,
    session_id: Any,
) -> GoalAutomaticWorkAuthorization:
    if binding is None:
        return GoalAutomaticWorkAuthorization(True, "not_goal_automatic")

    user_uuid = _coerce_uuid(user_id)
    session_uuid = _coerce_uuid(session_id)
    if user_uuid is None or session_uuid is None:
        return GoalAutomaticWorkAuthorization(False, "goal_automation_identity_missing", binding=binding)
    if binding.session_id and str(session_uuid) != binding.session_id:
        return GoalAutomaticWorkAuthorization(False, "goal_automation_session_mismatch", binding=binding)

    try:
        active_goal = await load_session_active_goal(
            db,
            user_id=user_uuid,
            session_id=session_uuid,
            strict_selector_lookup=True,
        )
    except Exception:
        logger.warning(
            "[GoalAutomaticWorkAdmission] Goal lookup failed; automatic work denied session=%s goal=%s",
            session_uuid,
            binding.goal_id,
            exc_info=True,
        )
        return GoalAutomaticWorkAuthorization(False, "goal_lookup_failed", binding=binding)

    if not isinstance(active_goal, dict):
        return GoalAutomaticWorkAuthorization(False, "goal_not_found", binding=binding)
    active_goal_id = coerce_optional_text(active_goal.get("goal_id"))
    if active_goal_id != binding.goal_id:
        return GoalAutomaticWorkAuthorization(
            False,
            "goal_id_mismatch",
            binding=binding,
            active_goal=active_goal,
        )
    status = (coerce_optional_text(active_goal.get("status")) or "active").lower()
    if status != "active":
        return GoalAutomaticWorkAuthorization(
            False,
            f"goal_status_{status}",
            binding=binding,
            active_goal=active_goal,
        )
    return GoalAutomaticWorkAuthorization(True, "goal_active", binding=binding, active_goal=active_goal)


async def authorize_goal_automatic_execution(db: Any, *, state: Any) -> GoalAutomaticWorkAuthorization:
    input_data = getattr(state, "input_data", None)
    binding = extract_goal_automation_binding(input_data)
    return await authorize_goal_automation_binding(
        db,
        binding=binding,
        user_id=getattr(state, "user_id", None),
        session_id=getattr(state, "session_id", None),
    )


async def _append_goal_automatic_interrupt_journal(
    db: Any,
    *,
    state: Any,
    previous_status: str,
    reason: str,
    binding: GoalAutomationBinding,
) -> None:
    input_data = getattr(state, "input_data", None)
    metadata = input_data.get("metadata") if isinstance(input_data, dict) and isinstance(input_data.get("metadata"), dict) else {}
    error_info = getattr(state, "error_info", None)

    async def _append(**kwargs: Any) -> None:
        await append_execution_event(db, **kwargs)

    await append_status_transition_journal_events(
        append_event=_append,
        execution_id=str(getattr(state, "execution_id", "") or ""),
        source=GOAL_AUTOMATIC_WORK_ADMISSION_SOURCE,
        session_id=getattr(state, "session_id", None),
        ai_instance_id=getattr(state, "ai_instance_id", None),
        user_id=getattr(state, "user_id", None),
        turn_id=coerce_optional_text(metadata.get("turn_id")),
        previous_status=previous_status,
        status=ExecutionStatus.INTERRUPTED,
        error_info=error_info,
        error_traceback=None,
        final_output=getattr(state, "final_output", None),
        reason=reason,
        reason_category="cancel",
    )


def _mark_goal_automatic_execution_interrupted(
    state: Any,
    *,
    previous_status: str,
    reason: str,
    binding: GoalAutomationBinding,
) -> None:
    timestamp = datetime.now(UTC)
    existing_error_info = getattr(state, "error_info", None)
    merged_error_info = dict(existing_error_info) if isinstance(existing_error_info, dict) else {}
    merged_error_info.update(
        {
            "reason": reason,
            "normalized_reason": reason,
            "reason_category": "cancel",
            "message": "Goal automatic work authorization was withdrawn by Goal lifecycle state.",
            "source": GOAL_AUTOMATIC_WORK_ADMISSION_SOURCE,
            "goal_id": binding.goal_id,
            "automatic_source": binding.source,
            "previous_status": previous_status,
            "resumable": False,
        }
    )
    state.status = ExecutionStatus.INTERRUPTED
    state.error_info = merged_error_info
    state.updated_at = timestamp
    state.completed_at = timestamp


def _clear_execution_lease(state: Any) -> None:
    state.lease_owner = None
    state.process_generation = None
    state.lease_expires_at = None


def _session_info_for_db(db: Any) -> dict[str, Any] | None:
    sync_session = getattr(db, "sync_session", None)
    info = getattr(sync_session, "info", None) if sync_session is not None else getattr(db, "info", None)
    return info if isinstance(info, dict) else None


def queue_goal_automatic_cancel_notifications(
    db: Any,
    *,
    execution_ids: list[str],
    goal_id: str,
    reason: str = GOAL_AUTOMATIC_CANCEL_REASON,
    goal_status: str | None = None,
) -> None:
    if not execution_ids:
        return
    session_info = _session_info_for_db(db)
    if session_info is None:
        return
    pending = session_info.setdefault(_PENDING_GOAL_AUTOMATIC_CANCEL_NOTIFICATIONS_KEY, {})
    if not isinstance(pending, dict):
        pending = {}
        session_info[_PENDING_GOAL_AUTOMATIC_CANCEL_NOTIFICATIONS_KEY] = pending
    for execution_id in execution_ids:
        normalized_execution_id = coerce_optional_text(execution_id)
        if not normalized_execution_id:
            continue
        pending[normalized_execution_id] = {
            "execution_id": normalized_execution_id,
            "goal_id": goal_id,
            "reason": reason,
            "goal_status": goal_status,
        }


async def _flush_goal_automatic_cancel_notifications(payloads: list[dict[str, Any]]) -> None:
    if not payloads:
        return
    from kait_os_main.services.events.event_bus import get_event_bus

    try:
        bus = get_event_bus()
        async with bus:
            for payload in payloads:
                execution_id = coerce_optional_text(payload.get("execution_id"))
                if not execution_id:
                    continue
                reason = coerce_optional_text(payload.get("reason")) or GOAL_AUTOMATIC_CANCEL_REASON
                goal_status = coerce_optional_text(payload.get("goal_status"))
                await bus.publish(
                    execution_id,
                    {
                        "event": "cancel_requested",
                        "data": {
                            "reason": reason,
                            "normalized_reason": reason,
                            "reason_category": "cancel",
                            "message": "Goal lifecycle is no longer active; stop Goal-bound automatic work.",
                            "source": GOAL_AUTOMATIC_WORK_ADMISSION_SOURCE,
                            "goal_id": coerce_optional_text(payload.get("goal_id")),
                            "goal_status": goal_status,
                        },
                    },
                )
    except Exception:
        logger.warning("[GoalAutomaticWorkAdmission] Failed to publish post-commit cancel notifications", exc_info=True)


def _consume_goal_automatic_cancel_task(task: asyncio.Task[Any]) -> None:
    _PENDING_GOAL_AUTOMATIC_CANCEL_TASKS.discard(task)
    try:
        task.result()
    except asyncio.CancelledError:
        logger.debug("[GoalAutomaticWorkAdmission] post-commit cancel task cancelled")
    except Exception:
        logger.exception("[GoalAutomaticWorkAdmission] post-commit cancel task failed")


@event.listens_for(Session, "after_commit")
def _publish_goal_automatic_cancel_notifications_after_commit(session: Session) -> None:
    pending = session.info.pop(_PENDING_GOAL_AUTOMATIC_CANCEL_NOTIFICATIONS_KEY, None)
    if not pending:
        return
    payloads = list(pending.values()) if isinstance(pending, dict) else list(pending)
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        logger.warning("[GoalAutomaticWorkAdmission] No running loop for post-commit cancel notifications")
        return
    if loop.is_closed():
        logger.warning("[GoalAutomaticWorkAdmission] Running loop closed before post-commit cancel notifications")
        return
    task = loop.create_task(
        _flush_goal_automatic_cancel_notifications(payloads),
        name="goal_automatic_cancel_after_commit",
    )
    _PENDING_GOAL_AUTOMATIC_CANCEL_TASKS.add(task)
    task.add_done_callback(_consume_goal_automatic_cancel_task)


@event.listens_for(Session, "after_rollback")
def _clear_goal_automatic_cancel_notifications_after_rollback(session: Session) -> None:
    session.info.pop(_PENDING_GOAL_AUTOMATIC_CANCEL_NOTIFICATIONS_KEY, None)


async def wait_for_pending_goal_automatic_cancel_notifications(timeout: float | None = None) -> None:
    if not _PENDING_GOAL_AUTOMATIC_CANCEL_TASKS:
        return
    tasks = list(_PENDING_GOAL_AUTOMATIC_CANCEL_TASKS)
    if timeout is None:
        await asyncio.gather(*tasks, return_exceptions=True)
        return
    await asyncio.wait(tasks, timeout=max(0.0, float(timeout)))


async def cancel_goal_bound_automatic_work(
    db: Any,
    *,
    user_id: Any,
    session_id: Any,
    goal_id: Any,
    goal_status: Any,
    acting_execution_id: Any = None,
) -> dict[str, Any]:
    """Withdraw automatic-work authorization for a Goal that left `active`.

    ``acting_execution_id`` is the execution performing the status transition and
    is never cancelled. Withdrawing authorization means "do not start or continue
    automatic work for this Goal", not "kill the turn that is currently speaking".
    A Goal reaches `blocked`/`complete` because the AI said so from inside its own
    turn; cancelling that turn destroys the very response explaining the decision
    and leaves the user with a dead stream instead of an answer.
    """

    user_uuid = _coerce_uuid(user_id)
    session_uuid = _coerce_uuid(session_id)
    normalized_goal_id = coerce_optional_text(goal_id)
    normalized_goal_status = (coerce_optional_text(goal_status) or "").lower()
    if (
        user_uuid is None
        or session_uuid is None
        or not normalized_goal_id
        or not normalized_goal_status
        or normalized_goal_status == "active"
    ):
        return {"matched": 0, "interrupted": 0, "running_cancel_notifications": 0}
    cancel_reason = _goal_automatic_cancel_reason(normalized_goal_status)

    result = await db.execute(
        select(ExecutionState)
        .where(
            ExecutionState.user_id == user_uuid,
            ExecutionState.session_id == session_uuid,
            ExecutionState.status.in_(
                (
                    ExecutionStatus.PENDING,
                    ExecutionStatus.RUNNING,
                )
            ),
        )
        .with_for_update()
    )
    states = list(result.scalars().all())
    normalized_acting_execution_id = coerce_optional_text(acting_execution_id)
    matched = 0
    interrupted = 0
    skipped_acting = 0
    matched_execution_ids: list[str] = []
    running_execution_ids: list[str] = []
    for state in states:
        binding = extract_goal_automation_binding(getattr(state, "input_data", None))
        if binding is None or binding.goal_id != normalized_goal_id:
            continue
        if binding.session_id and binding.session_id != str(session_uuid):
            continue
        if (
            normalized_acting_execution_id
            and str(getattr(state, "execution_id", "")) == normalized_acting_execution_id
        ):
            # The turn that declared this status must be allowed to finish its
            # response. Cancelling it here is self-cancellation: the AI loses the
            # ability to say why the Goal stopped.
            skipped_acting += 1
            logger.info(
                "[GoalAutomaticWorkAdmission] acting execution preserved during goal transition: "
                "execution_id=%s goal_id=%s goal_status=%s",
                normalized_acting_execution_id,
                normalized_goal_id,
                normalized_goal_status,
            )
            continue
        matched += 1
        matched_execution_ids.append(str(state.execution_id))
        previous_status = str(getattr(state, "status", "") or "")
        if previous_status == ExecutionStatus.RUNNING:
            running_execution_ids.append(str(state.execution_id))
        if previous_status != ExecutionStatus.INTERRUPTED:
            await _append_goal_automatic_interrupt_journal(
                db,
                state=state,
                previous_status=previous_status,
                reason=cancel_reason,
                binding=binding,
            )
            interrupted += 1
        _mark_goal_automatic_execution_interrupted(
            state,
            previous_status=previous_status,
            reason=cancel_reason,
            binding=binding,
        )
        from kait_os_main.services.execution.terminal_hitl_cleanup import (
            queue_terminal_hitl_cleanup,
        )

        queue_terminal_hitl_cleanup(db, [state.execution_id])

        # A live runner keeps its exact lease until the post-commit cooperative
        # cancel path saves/stops and terminal cleanup releases it. Rows that
        # were not running must not retain a stale claim that could authorize a
        # later retry after the Goal pause.
        if previous_status != ExecutionStatus.RUNNING:
            _clear_execution_lease(state)

    queue_goal_automatic_cancel_notifications(
        db,
        execution_ids=running_execution_ids,
        goal_id=normalized_goal_id,
        reason=cancel_reason,
        goal_status=normalized_goal_status,
    )
    flush = getattr(db, "flush", None)
    if matched and callable(flush):
        await flush()
    return {
        "matched": matched,
        "interrupted": interrupted,
        "running_cancel_notifications": len(running_execution_ids),
        "execution_ids": matched_execution_ids,
        "reason": cancel_reason,
        "goal_status": normalized_goal_status,
    }


async def cancel_goal_bound_automatic_work_for_pause(
    db: Any,
    *,
    user_id: Any,
    session_id: Any,
    goal_id: Any,
) -> dict[str, Any]:
    """Compatibility wrapper for the original pause-only cancellation seam."""

    return await cancel_goal_bound_automatic_work(
        db,
        user_id=user_id,
        session_id=session_id,
        goal_id=goal_id,
        goal_status="paused",
    )


async def reject_claimed_goal_automatic_work_if_unauthorized(
    db: Any,
    *,
    state: Any,
    previous_status: str,
) -> GoalAutomaticWorkAuthorization:
    authorization = await authorize_goal_automatic_execution(db, state=state)
    if authorization.allowed or authorization.binding is None:
        return authorization

    binding = authorization.binding
    await _append_goal_automatic_interrupt_journal(
        db,
        state=state,
        previous_status=previous_status,
        reason=authorization.reason,
        binding=binding,
    )
    _mark_goal_automatic_execution_interrupted(
        state,
        previous_status=previous_status,
        reason=authorization.reason,
        binding=binding,
    )
    _clear_execution_lease(state)
    flush = getattr(db, "flush", None)
    if callable(flush):
        await flush()
    return authorization


__all__ = [
    "GOAL_AUTOMATION_METADATA_KEY",
    "GOAL_AUTOMATIC_CANCEL_REASON",
    "GOAL_AUTOMATIC_WORK_ADMISSION_SOURCE",
    "GOAL_AUTOMATIC_WORK_SOURCES",
    "GoalAutomationBinding",
    "GoalAutomaticWorkAuthorization",
    "authorize_goal_automatic_execution",
    "authorize_goal_automation_binding",
    "build_goal_automation_provenance",
    "cancel_goal_bound_automatic_work",
    "cancel_goal_bound_automatic_work_for_pause",
    "extract_goal_automation_binding",
    "inherit_goal_automation_provenance",
    "queue_goal_automatic_cancel_notifications",
    "reject_claimed_goal_automatic_work_if_unauthorized",
    "wait_for_pending_goal_automatic_cancel_notifications",
]
