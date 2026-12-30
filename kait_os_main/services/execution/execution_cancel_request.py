"""Execution cancellation request owner.

Extracted from ``routers/execution/execution.py`` so that tool surfaces (the
subagent worker handle, the delegation ticket cancel of ai_network and the
legacy fetch_delegation_result cancel) and the HTTP routers share exactly one
cancellation policy:

    pending  -> terminalized here through the scoped CRUD (no live stream to
                preserve), only while the row is still PENDING under the scope
                mutex; a row a worker claimed meanwhile is stopped as running.
    running  -> the stop is first recorded as a durable, user-scoped journal
                fact (``explicit_stop_requested``) under the execution row lock
                and committed; only then is ``cancel_requested`` published as a
                notification. The worker that owns the execution still persists
                its partial assistant prefix and commits INTERRUPTED; it reads
                the durable intent itself when the bus is lost, and recovery
                never continues an execution carrying it. The intent is not a
                terminal fact - pre-terminalizing a running execution here would
                close the durable owner before the save-stop flush lands.

Actor provenance: every accepted stop records WHO stopped the turn
(``stop_actor = {kind: owner|resident_ai, id, surface}``). Every accepted stop
is ``explicit_user_action=True`` (no automatic continuation of that turn); the
actor only decides whether an AI may later start the same work again
(``liveness_policy.is_owner_explicit_stop``). An Owner stop that arrives after
an AI stop of the same running execution is recorded as its own intent and
wins (human override). A stop without a known actor is the Owner's.

Ordering: a stop that finds the source no longer RUNNING (for example recovery
already committed a continuation) is ``not_cancellable`` for the source; the
successor is its own PENDING execution and is cancelled through the pending
branch. Direct ``cancel_requested`` bus publishers outside this owner
(admin runtime control, goal work admission, AI-manager smoke, history delete)
remain notification-only.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

from sqlalchemy import select

from kait_os_main.crud.execution import crud_execution_state
from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal
from kait_os_main.db_models.execution_state import ExecutionState, ExecutionStatus
from kait_os_main.services.events.event_bus import get_event_bus
from kait_os_main.services.execution.delegation_state_events import is_delegation_execution_input
from kait_os_main.services.execution.liveness_policy import (
    STOP_ACTOR_KIND_OWNER,
    STOP_ACTOR_KIND_RESIDENT_AI,
    STOP_ACTOR_KINDS,
)
from kait_os_main.services.execution.session_runtime_state_events import (
    publish_session_runtime_state_event_snapshot,
)

logger = logging.getLogger(__name__)

CANCEL_OUTCOME_NOT_FOUND: Final[str] = "not_found"
CANCEL_OUTCOME_NOT_CANCELLABLE: Final[str] = "not_cancellable"
CANCEL_OUTCOME_STATE_CHANGED: Final[str] = "state_changed"
CANCEL_OUTCOME_SIGNAL_FAILED: Final[str] = "signal_failed"
CANCEL_OUTCOME_PENDING_CANCELLED: Final[str] = "pending_cancelled"
CANCEL_OUTCOME_LOGIN_OFFER_CANCELLED: Final[str] = "login_offer_cancelled"
CANCEL_OUTCOME_RUNNING_CANCEL_REQUESTED: Final[str] = "running_cancel_requested"

EXPLICIT_STOP_JOURNAL_SOURCE: Final[str] = "execution_cancel_request"
EXPLICIT_STOP_NOTIFICATION_FAILED: Final[str] = "bus_notification_failed"
EXPLICIT_STOP_ERROR_SOURCE: Final[str] = "explicit_stop_requested"
# Upper bound of the free-text reason a stopping actor may attach. Recorded as
# provenance only; it is never sent to the worker.
STOP_REASON_TEXT_MAX_CHARS: Final[int] = 500

# Intents written before actor provenance existed are the Owner's (fail toward
# the human), except the parent-AI subagent cancel surface (decision D1).
_LEGACY_RESIDENT_AI_STOP_SOURCES: Final[frozenset[str]] = frozenset({"subagent_worker_cancel"})
_STOP_ACTOR_EXTRA_KEYS: Final[tuple[str, ...]] = ("parent_execution_id", "tool_call_id")


def _explicit_stop_idempotency_key(execution_id: UUID, *, owner_escalation: bool = False) -> str:
    base = f"explicit-stop-requested:{execution_id}"
    return f"{base}:{STOP_ACTOR_KIND_OWNER}" if owner_escalation else base


def normalize_stop_reason_text(value: Any) -> str | None:
    text = " ".join(str(value or "").split())
    if not text:
        return None
    return text[:STOP_REASON_TEXT_MAX_CHARS]


def normalize_stop_actor(actor: Mapping[str, Any] | None, *, source: str | None) -> dict[str, Any]:
    """Durable stop actor ``{kind, id, surface, ...}``.

    An absent or unrecognized actor is the Owner. A resident-AI actor without an
    id cannot be attributed to one AI, so it is recorded as the Owner as well.
    """

    raw = actor if isinstance(actor, Mapping) else {}
    kind = str(raw.get("kind") or "").strip().lower()
    actor_id = str(raw.get("id") or "").strip() or None
    if kind not in STOP_ACTOR_KINDS or (kind == STOP_ACTOR_KIND_RESIDENT_AI and actor_id is None):
        kind = STOP_ACTOR_KIND_OWNER
    normalized: dict[str, Any] = {
        "kind": kind,
        "id": actor_id,
        "surface": str(raw.get("surface") or source or "").strip() or None,
    }
    for key in _STOP_ACTOR_EXTRA_KEYS:
        value = str(raw.get(key) or "").strip()
        if value:
            normalized[key] = value
    return normalized


def stop_actor_from_intent(intent: Mapping[str, Any]) -> dict[str, Any]:
    """The actor of one ``explicit_stop_requested`` intent (legacy intents included)."""

    source = str(intent.get("requested_by") or "").strip() or None
    actor = intent.get("requested_by_actor")
    if isinstance(actor, Mapping) and str(actor.get("kind") or "").strip().lower() in STOP_ACTOR_KINDS:
        return normalize_stop_actor(actor, source=source)
    if source in _LEGACY_RESIDENT_AI_STOP_SOURCES:
        return {
            "kind": STOP_ACTOR_KIND_RESIDENT_AI,
            "id": None,
            "surface": source,
            "legacy_provenance": True,
        }
    return {
        "kind": STOP_ACTOR_KIND_OWNER,
        "id": str(intent.get("requested_by_user_id") or "").strip() or None,
        "surface": source,
        "legacy_provenance": True,
    }


def resolve_effective_stop_intent(intents: Iterable[Mapping[str, Any]]) -> dict[str, Any] | None:
    """The intent that decides a stop: an Owner intent outranks an earlier AI intent."""

    first: dict[str, Any] | None = None
    for intent in intents:
        if not isinstance(intent, Mapping):
            continue
        data = dict(intent)
        if first is None:
            first = data
        if stop_actor_from_intent(data)["kind"] == STOP_ACTOR_KIND_OWNER:
            return data
    return first


async def load_explicit_stop_intents(db: Any, *, execution_id: UUID) -> list[dict[str, Any]]:
    """Every accepted stop intent of exactly this execution, oldest first."""
    from kait_os_main.services.execution.restart_recovery_classification import (
        EXPLICIT_STOP_REQUESTED_EVENT_TYPE,
        event_data,
    )

    rows = (
        await db.execute(
            select(ExecutionEventJournal)
            .where(
                ExecutionEventJournal.execution_id == execution_id,
                ExecutionEventJournal.event_type == EXPLICIT_STOP_REQUESTED_EVENT_TYPE,
            )
            .order_by(ExecutionEventJournal.seq.asc())
        )
    ).scalars().all()
    return [event_data(row) for row in rows]


async def load_explicit_stop_intent(db: Any, *, execution_id: UUID) -> dict[str, Any] | None:
    """The effective accepted stop intent of exactly this execution, or None."""

    return resolve_effective_stop_intent(await load_explicit_stop_intents(db, execution_id=execution_id))


def _coerce_queue_fence_position(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        position = int(value)
    except (TypeError, ValueError):
        return None
    return position if position >= 0 else None


def explicit_stop_error_info(
    intent: Mapping[str, Any],
    *,
    superseded: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Terminal error_info of an accepted stop; a replaced reason stays as provenance."""
    reason = str(intent.get("reason") or "").strip().lower() or "user_cancelled"
    info = dict(superseded or {})
    previous = str(info.get("reason") or "").strip()
    info.pop("recoverable", None)
    info.update(
        {
            "reason": reason,
            "reason_category": str(intent.get("reason_category") or "cancel"),
            "message": str(intent.get("message") or "User cancelled"),
            "source": EXPLICIT_STOP_ERROR_SOURCE,
            # Every accepted stop ends the turn as non-resumable; who stopped it
            # is recorded separately and only gates an AI restart.
            "explicit_user_action": True,
            "stop_actor": stop_actor_from_intent(intent),
        }
    )
    info.pop("stop_reason_text", None)
    reason_text = normalize_stop_reason_text(intent.get("reason_text"))
    if reason_text:
        info["stop_reason_text"] = reason_text
    fence = _coerce_queue_fence_position(intent.get("queue_fence_position"))
    if fence is not None:
        info["queue_fence_position"] = fence
    if previous and previous != reason:
        info["superseded_reason"] = previous
    return info


async def accepted_stop_error_info(
    db: Any,
    *,
    execution_id: UUID,
    error_info: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Under the caller's execution-row lock: the stop that must end this turn, or None.

    The cancel owner appends the intent under the same row lock and only while
    the row is RUNNING, so a terminal owner that holds the lock either sees the
    committed intent here or wins and the stop is refused as not cancellable.
    A durable intent always decides the terminal error_info (it carries the
    actor); only an interruption already built from the intent is left as is.
    A stop without an intent (a bus-only emergency stop) keeps its own reason.
    """
    if isinstance(error_info, dict) and error_info.get("source") == EXPLICIT_STOP_ERROR_SOURCE:
        return None
    intent = await load_explicit_stop_intent(db, execution_id=execution_id)
    if not intent:
        return None
    return explicit_stop_error_info(intent, superseded=error_info if isinstance(error_info, dict) else None)


@dataclass(frozen=True)
class ExecutionCancelOutcome:
    kind: str
    execution_id: UUID
    status_before: str | None = None
    detail: str | None = None
    # True when this running execution already carried an accepted stop that
    # outranks (or equals) this request; nothing new was recorded.
    already_requested: bool = False
    # The effective stop actor after this request (running/pending accepted).
    stop_actor: dict[str, Any] | None = None

    @property
    def accepted(self) -> bool:
        return self.kind in {
            CANCEL_OUTCOME_PENDING_CANCELLED,
            CANCEL_OUTCOME_LOGIN_OFFER_CANCELLED,
            CANCEL_OUTCOME_RUNNING_CANCEL_REQUESTED,
        }


async def _capture_delegation_queue_fence(db: Any, state: Any) -> int | None:
    """Highest follow-up position queued behind this delegation ticket right now.

    Recorded with the stop so the delegation queue gate cancels exactly the
    follow-ups that existed when the stop was requested; a follow-up queued
    afterwards (for example an AI that cancels and deliberately re-queues) is
    kept. Non-delegation executions have no queue.
    """

    input_data = getattr(state, "input_data", None)
    if not is_delegation_execution_input(input_data):
        return None
    worker_session_id = getattr(state, "session_id", None)
    user_id = getattr(state, "user_id", None)
    if worker_session_id is None or user_id is None:
        return None
    from kait_os_main.services.execution.delegation_queue import current_delegation_queue_fence

    return await current_delegation_queue_fence(
        db,
        user_id=user_id,
        worker_session_id=worker_session_id,
    )


async def _settle_delegation_after_pending_cancel(*, execution_id: UUID, state: Any) -> None:
    """A delegation ticket cancelled before it ran still owes its terminal effects.

    The runner never saw it, so worker_fact publication (evidence cohort slot),
    the worker-session queue gate and the Studio worker status run here, through
    the same owners the runner uses. Best effort: the cancel is already durable
    and restart reconciliation keeps owning a missed effect.
    """

    if not is_delegation_execution_input(getattr(state, "input_data", None)):
        return
    try:
        from kait_os_main.services.execution.terminalization.interruption import (
            settle_delegation_after_direct_cancel,
        )

        await settle_delegation_after_direct_cancel(execution_id=str(execution_id))
    except Exception as exc:  # noqa: BLE001 - the durable cancel stands
        logger.warning(
            "[Execution] Pending delegation cancel settlement failed; reconciliation owns it: %s",
            exc,
        )


async def request_execution_cancel(
    db: Any,
    *,
    execution_id: UUID,
    user_id: UUID,
    reason: str = "user_cancelled",
    message: str = "User cancelled",
    source: str = "execution_router_cancel",
    actor: Mapping[str, Any] | None = None,
    reason_text: str | None = None,
) -> ExecutionCancelOutcome:
    """Cancel a pending execution or request cancellation of a running one.

    ``actor`` records who stops the turn (``{kind: owner|resident_ai, id,
    surface}``); None is the Owner. ``reason_text`` is optional free text of the
    stopping actor, recorded as provenance only.
    """

    stop_actor = normalize_stop_actor(actor, source=source)
    normalized_reason_text = normalize_stop_reason_text(reason_text)

    state = await crud_execution_state.get_execution_state_for_user(db, execution_id, user_id)
    if not state:
        return ExecutionCancelOutcome(kind=CANCEL_OUTCOME_NOT_FOUND, execution_id=execution_id)

    status_before = str(getattr(state, "status", "") or "")
    async def cancel_completed_login_offer() -> ExecutionCancelOutcome | None:
        if stop_actor["kind"] != STOP_ACTOR_KIND_OWNER:
            return None
        from kait_os_main.services.execution.owner_login_offer import cancel_offer

        card = await cancel_offer(db, user_id=user_id, execution_id=execution_id)
        if card is not None and card["status"] == "cancelled":
            return ExecutionCancelOutcome(kind=CANCEL_OUTCOME_LOGIN_OFFER_CANCELLED, execution_id=execution_id,
                                          status_before=status_before, stop_actor=stop_actor)
        return None

    if state.status not in (ExecutionStatus.PENDING, ExecutionStatus.RUNNING):
        if state.status == ExecutionStatus.COMPLETED and (login_stop := await cancel_completed_login_offer()):
            return login_stop
        return ExecutionCancelOutcome(
            kind=CANCEL_OUTCOME_NOT_CANCELLABLE,
            execution_id=execution_id,
            status_before=status_before,
        )

    if state.status == ExecutionStatus.PENDING:
        provenance: dict[str, Any] = {
            "source": EXPLICIT_STOP_ERROR_SOURCE,
            "stop_actor": stop_actor,
        }
        if normalized_reason_text:
            provenance["stop_reason_text"] = normalized_reason_text
        fence = await _capture_delegation_queue_fence(db, state)
        if fence is not None:
            provenance["queue_fence_position"] = fence
        # PENDING only: a worker may claim the row (PENDING -> RUNNING) while
        # this request waits for the scope mutex. A claimed row is never
        # pre-terminalized here; it is stopped through the running branch.
        cancelled = await crud_execution_state.cancel_execution(
            db=db,
            execution_id=execution_id,
            user_id=user_id,
            reason=reason,
            reason_category="cancel",
            message=message,
            provenance=provenance,
            allowed_statuses=(ExecutionStatus.PENDING,),
        )
        if cancelled:
            await db.commit()
            if state.session_id:
                await publish_session_runtime_state_event_snapshot(
                    db=db,
                    user_id=user_id,
                    session_id=state.session_id,
                    source=source,
                    execution_id=execution_id,
                    owner_profile_id=state.ai_instance_id,
                )
            await _settle_delegation_after_pending_cancel(execution_id=execution_id, state=state)
            return ExecutionCancelOutcome(
                kind=CANCEL_OUTCOME_PENDING_CANCELLED,
                execution_id=execution_id,
                status_before=status_before,
                stop_actor=stop_actor,
            )
        if str(getattr(state, "status", "") or "") != str(ExecutionStatus.RUNNING):
            return ExecutionCancelOutcome(
                kind=CANCEL_OUTCOME_STATE_CHANGED,
                execution_id=execution_id,
                status_before=status_before,
            )

    # Acceptance is a durable fact, not a bus delivery. Lock the exact row of
    # this user, re-check it is still RUNNING, record the intent once per actor
    # precedence, commit. A recovery claim of the same row serializes on this
    # lock, so either it reads the committed intent or the stop finds a
    # non-RUNNING row.
    from kait_os_main.services.execution.journal_writer import append_execution_event
    from kait_os_main.services.execution.restart_recovery_classification import (
        EXPLICIT_STOP_REQUESTED_EVENT_TYPE,
    )

    locked = (
        await db.execute(
            select(ExecutionState)
            .where(
                ExecutionState.execution_id == execution_id,
                ExecutionState.user_id == user_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if locked is None or locked.status != ExecutionStatus.RUNNING:
        if locked is not None and locked.status == ExecutionStatus.COMPLETED and stop_actor["kind"] == STOP_ACTOR_KIND_OWNER:
            # Relinquish the source row first: the offer owner acquires the
            # session continuation mutex BEFORE the source row.
            await db.rollback()
            if login_stop := await cancel_completed_login_offer():
                return login_stop
        return ExecutionCancelOutcome(
            kind=CANCEL_OUTCOME_STATE_CHANGED,
            execution_id=execution_id,
            status_before=status_before,
        )
    existing_intent = await load_explicit_stop_intent(db, execution_id=execution_id)
    existing_actor = stop_actor_from_intent(existing_intent) if existing_intent else None
    owner_escalation = bool(
        existing_actor is not None
        and existing_actor["kind"] != STOP_ACTOR_KIND_OWNER
        and stop_actor["kind"] == STOP_ACTOR_KIND_OWNER
    )
    already_requested = existing_intent is not None and not owner_escalation
    effective_actor = existing_actor if already_requested else stop_actor
    if not already_requested:
        intent_data: dict[str, Any] = {
            "reason": reason,
            "reason_category": "cancel",
            "message": message,
            "requested_by": source,
            "requested_by_user_id": str(user_id),
            "requested_by_actor": stop_actor,
        }
        if normalized_reason_text:
            intent_data["reason_text"] = normalized_reason_text
        fence = await _capture_delegation_queue_fence(db, locked)
        if fence is not None:
            intent_data["queue_fence_position"] = fence
        await append_execution_event(
            db,
            execution_id=execution_id,
            event_type=EXPLICIT_STOP_REQUESTED_EVENT_TYPE,
            data=intent_data,
            session_id=getattr(locked, "session_id", None),
            ai_instance_id=getattr(locked, "ai_instance_id", None),
            user_id=user_id,
            source=EXPLICIT_STOP_JOURNAL_SOURCE,
            idempotency_key=_explicit_stop_idempotency_key(
                execution_id,
                owner_escalation=owner_escalation,
            ),
        )
    # A commit failure propagates: an unrecorded stop is never "accepted".
    await db.commit()

    cancel_payload = {
        "event": "cancel_requested",
        "data": {
            "reason": message,
            "normalized_reason": reason,
        },
    }
    try:
        bus = get_event_bus()
        async with bus:
            await bus.publish(str(execution_id), cancel_payload)
    except Exception as exc:
        # The stop is already durable; the worker reads it without the bus.
        logger.warning("[Execution] Cancel notification failed; durable stop intent stands: %s", exc)
        return ExecutionCancelOutcome(
            kind=CANCEL_OUTCOME_RUNNING_CANCEL_REQUESTED,
            execution_id=execution_id,
            status_before=status_before,
            detail=EXPLICIT_STOP_NOTIFICATION_FAILED,
            already_requested=already_requested,
            stop_actor=effective_actor,
        )

    # Do not asyncio-cancel the local in-process task here. The worker owns
    # ordered save-stop: flush partial -> journal/history commit -> INTERRUPTED.
    return ExecutionCancelOutcome(
        kind=CANCEL_OUTCOME_RUNNING_CANCEL_REQUESTED,
        execution_id=execution_id,
        status_before=status_before,
        already_requested=already_requested,
        stop_actor=effective_actor,
    )


__all__ = [
    "CANCEL_OUTCOME_NOT_CANCELLABLE",
    "CANCEL_OUTCOME_NOT_FOUND",
    "CANCEL_OUTCOME_PENDING_CANCELLED",
    "CANCEL_OUTCOME_LOGIN_OFFER_CANCELLED",
    "CANCEL_OUTCOME_RUNNING_CANCEL_REQUESTED",
    "CANCEL_OUTCOME_SIGNAL_FAILED",
    "CANCEL_OUTCOME_STATE_CHANGED",
    "EXPLICIT_STOP_ERROR_SOURCE",
    "EXPLICIT_STOP_JOURNAL_SOURCE",
    "EXPLICIT_STOP_NOTIFICATION_FAILED",
    "STOP_REASON_TEXT_MAX_CHARS",
    "ExecutionCancelOutcome",
    "accepted_stop_error_info",
    "explicit_stop_error_info",
    "load_explicit_stop_intent",
    "load_explicit_stop_intents",
    "normalize_stop_actor",
    "normalize_stop_reason_text",
    "request_execution_cancel",
    "resolve_effective_stop_intent",
    "stop_actor_from_intent",
]
