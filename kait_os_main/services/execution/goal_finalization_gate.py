from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID
from xml.sax.saxutils import escape

from sqlalchemy import desc, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.enums import RuntimeTransitionReason
from kait_os_main.core.common.events import EventType
from kait_os_main.core.runtime.goal_harness import (
    GOAL_WAITING_DISPOSITION_STATES,
    goal_closure_policy_from_goal,
    goal_contract_from_goal,
    goal_harness_from_goal,
    normalize_goal_metadata,
    stable_goal_wake_event_id,
)
from kait_os_main.core.runtime.wake_facts import JOURNAL_EVENT_TYPE_GOAL_CONTINUE
from kait_os_main.db_models.chat_memory import ChatMessage
from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal
from kait_os_main.db_models.planning_scope import PlanningScope
from kait_os_main.schemas.conversation import ConversationTurnRequest
from kait_os_main.services.governance.loop_guard import owner_input_event_after_reviewed_turn
from kait_os_main.utils.json_utils import clone_json_value
from kait_os_main.utils.logger import mask_identifier

logger = logging.getLogger(__name__)

GOAL_CONTINUE_SOURCE = "goal_continue"
GOAL_FINALIZATION_GATE_SOURCE = "goal_finalization_gate"
PRIOR_TURN_COMMITMENT_GATE_KEY = "prior_turn_commitment_gate"
# A session without an active Goal has no continuation authority, but a response
# that announces follow-up work must not be recorded as a clean completion.
NO_ACTIVE_GOAL_OPEN_COMMITMENT_REASON = "no_active_goal_open_commitment"
# A recorded scheduling disposition keeps the objective open while refusing a
# generic self-wake: continuation resumes only on the matching new event.
GOAL_CONTINUATION_WAITING_FOR_OWNER_REASON = "goal_continuation_waiting_for_owner"
GOAL_CONTINUATION_WAITING_FOR_EVIDENCE_REASON = "goal_continuation_waiting_for_evidence"
# A required delegated worker already holds a registered terminal wake, so the
# only outstanding dependent work resumes the goal on its own evidence. A generic
# same-session continuation here can only report the same wait again.
GOAL_CONTINUATION_WAITING_FOR_DEPENDENT_WAKE_REASON = "goal_continuation_waiting_for_dependent_worker_wake"
DEPENDENT_WORKER_WAKE_HOLD_KEY = "dependent_worker_wake_hold"
# The delegated-work ledger is the evidence source for that wait; a disposition
# recorded from it is re-derived from the ledger instead of journal event matching.
DEPENDENT_WORKER_WAKE_EVIDENCE_SOURCE = "delegated_work_ledger"
# Durable journal facts that count as new evidence for a waiting disposition.
EVIDENCE_JOURNAL_EVENT_TYPES = frozenset(
    {
        "worker_fact",
        "tool_result",
        "tool_error",
        "native_tool_result",
        "shell_background_task",
        "shell_output_match",
        "tool_background_task",
    }
)
_DEFAULT_GOAL_CONTINUATION_MAX_CYCLES = 25

_GOAL_PUBLICATION_TERMINAL_STATUSES = frozenset({"complete", "blocked", "budget_limited"})

GoalPayload = dict[str, object]
GoalCandidate = tuple[object, GoalPayload]


class GoalLookupFailed(RuntimeError):
    """Selector-scoped Goal state could not be read safely."""

@dataclass(frozen=True)
class GoalPublicationDecision:
    """Pre-publication authorization derived from current session Goal state."""

    may_publish: bool
    reason: str
    goal: dict[str, Any] | None = None


@dataclass(frozen=True)
class GoalContinuationDecision:
    """Layer 2 decision produced after terminal turn persistence.

    The decision is a runtime-control envelope. It does not make the planning
    tool, recursion loop, or terminal stream own continuation. Callers may use
    the request to open a new same-session turn only after terminal persistence
    has completed.
    """

    should_continue: bool
    reason: str
    active_goal: dict[str, Any] | None = None
    request: ConversationTurnRequest | None = None
    wake_event: dict[str, Any] | None = None
    metadata: dict[str, Any] | None = None


class GoalFinalizationGate:
    """Layer 2 goal terminal gate.

    This gate intentionally reads Phase-1 planning goal state and produces a
    continuation decision only. It does not execute recursion/tool loops and it
    does not mutate goal state.
    """

    async def evaluate_publication(
        self,
        db: AsyncSession,
        *,
        world_session_id: UUID | str | None,
        user_id: UUID | str | None,
        session_id: UUID | str | None,
        execution_id: UUID | str | None = None,
    ) -> GoalPublicationDecision:
        """Authorize Owner publication unless an independent evidence barrier holds.

        Goal state is post-turn automatic-work input.  It is deliberately not a
        publication authority for the Owner-facing response that may have created,
        paused, or otherwise discussed that Goal.
        """
        if world_session_id:
            return GoalPublicationDecision(True, "world_session_not_supported")
        user_uuid = _parse_uuid(user_id)
        session_uuid = _parse_uuid(session_id)
        execution_uuid = _parse_uuid(execution_id)
        if user_uuid is None or session_uuid is None:
            return GoalPublicationDecision(False, "invalid_identity")
        if execution_id not in (None, "") and execution_uuid is None:
            return GoalPublicationDecision(False, "invalid_execution_identity")
        from kait_os_main.services.execution.delegation_evidence_cohort import (
            load_session_publication_hold,
        )

        cohort_hold = await load_session_publication_hold(
            db=db,
            user_id=user_uuid,
            session_id=session_uuid,
            publication_execution_id=execution_uuid,
        )
        if cohort_hold is not None:
            return GoalPublicationDecision(
                False,
                f"evidence_cohort_{cohort_hold.get('synthesis_status') or 'pending'}",
                goal={"delegation_evidence_cohort": cohort_hold},
            )
        try:
            goal = await load_session_active_goal(
                db,
                user_id=user_uuid,
                session_id=session_uuid,
                strict_selector_lookup=True,
            )
        except GoalLookupFailed:
            # Automatic Goal work must fail closed when Goal authority is
            # uncertain, but that uncertainty cannot suppress the current
            # Owner-facing response.  The independent evidence hold above has
            # already been evaluated with the exact execution identity.
            return GoalPublicationDecision(True, "goal_lookup_failed")
        if goal is None:
            return GoalPublicationDecision(True, "no_goal")
        status = _goal_status(goal) or "active"
        # Goal state controls post-turn automatic work; it is never authority to
        # suppress the Owner-facing response that established or updated that goal.
        # Publication holds remain reserved for independent durable evidence barriers
        # (for example, a delegation evidence cohort) evaluated above.
        return GoalPublicationDecision(True, f"goal_status_{status}", goal=goal)

    async def evaluate(
        self,
        db: AsyncSession,
        *,
        persistence_completed: bool,
        is_interrupted: bool,
        world_session_id: UUID | str | None,
        user_id: UUID | str | None,
        session_id: UUID | str | None,
        target_ai_instance_id: UUID | str | None,
        reviewed_turn_id: str | None = None,
        reviewed_execution_id: UUID | str | None = None,
        terminal_status: str = "completed",
        request_metadata: dict[str, Any] | None = None,
        max_cycles: int | None = None,
    ) -> GoalContinuationDecision:
        coarse_allowed, coarse_reason = should_consider_goal_continuation(
            persistence_completed=persistence_completed,
            is_interrupted=is_interrupted,
            world_session_id=world_session_id,
            user_id=user_id,
            session_id=session_id,
            target_ai_instance_id=target_ai_instance_id,
            terminal_status=terminal_status,
            request_metadata=request_metadata,
            max_cycles=max_cycles,
        )
        if not coarse_allowed:
            return GoalContinuationDecision(False, coarse_reason)

        user_uuid = _parse_uuid(user_id)
        session_uuid = _parse_uuid(session_id)
        target_ai_uuid = _parse_uuid(target_ai_instance_id)
        if user_uuid is None or session_uuid is None or target_ai_uuid is None:
            return GoalContinuationDecision(False, "invalid_identity")

        active_goal = await load_session_active_goal(
            db,
            user_id=user_uuid,
            session_id=session_uuid,
        )
        if active_goal is None:
            # No active Goal means no continuation authority, so this gate still
            # returns should_continue=False. It must not, however, report a clean
            # exit when the reviewed response itself announced follow-up work:
            # that is the unrecoverable case where the Owner is told work will
            # resume while no obligation exists to resume it. Surface it as its
            # own reason so callers record an unbacked commitment instead of a
            # generic skip.
            unbacked_commitment = await load_prior_turn_commitment_gate(
                db,
                session_id=session_uuid,
                target_ai_instance_id=target_ai_uuid,
                reviewed_turn_id=reviewed_turn_id,
                reviewed_execution_id=reviewed_execution_id,
            )
            if isinstance(unbacked_commitment, dict) and unbacked_commitment.get(
                "has_open_commitment"
            ):
                return GoalContinuationDecision(
                    False,
                    NO_ACTIVE_GOAL_OPEN_COMMITMENT_REASON,
                    metadata={PRIOR_TURN_COMMITMENT_GATE_KEY: unbacked_commitment},
                )
            return GoalContinuationDecision(False, "no_active_goal")

        goal_status = _normalize_text(active_goal.get("status")).lower() or "active"
        if goal_status != "active":
            return GoalContinuationDecision(False, f"goal_status_{goal_status}", active_goal=active_goal)

        continuation_control = goal_harness_from_goal(active_goal).get("continuation_control", {})
        if isinstance(continuation_control, dict) and continuation_control.get("state") == "suspended":
            reason = _normalize_text(continuation_control.get("reason")) or "unspecified"
            return GoalContinuationDecision(False, f"goal_continuation_suspended_{reason}", active_goal=active_goal)

        # A waiting disposition keeps the objective open but refuses a generic
        # self-wake. The gate only reads: it never clears or rewrites the
        # disposition, it just reports whether the matching new event exists.
        # Budget exhaustion is the no-progress backstop and outranks the wait: a
        # goal that spent its budget must not keep waiting for an event to wake
        # into a continuation it can no longer afford.
        if _is_budget_exhausted(active_goal):
            return GoalContinuationDecision(False, "goal_budget_exhausted", active_goal=active_goal)

        disposition_resume: dict[str, Any] | None = None
        ledger_sourced_wait = False
        if isinstance(continuation_control, dict) and continuation_control.get("state") in GOAL_WAITING_DISPOSITION_STATES:
            disposition_state = _normalize_text(continuation_control.get("state"))
            ledger_sourced_wait = (
                disposition_state == "waiting_for_evidence"
                and _normalize_text(continuation_control.get("disposition_evidence_source"))
                == DEPENDENT_WORKER_WAKE_EVIDENCE_SOURCE
            )
            if ledger_sourced_wait:
                # This wait was recorded from the delegated-work ledger, so the
                # ledger itself is the evidence: re-read it rather than matching
                # journal events, and resume as soon as it releases the hold.
                ledger_snapshot = await _load_delegated_work_snapshot(
                    db,
                    user_id=user_uuid,
                    session_id=session_uuid,
                )
                dependent_hold = _dependent_worker_wake_hold_from_snapshot(ledger_snapshot)
                if dependent_hold is not None:
                    return GoalContinuationDecision(
                        False,
                        GOAL_CONTINUATION_WAITING_FOR_DEPENDENT_WAKE_REASON,
                        active_goal=active_goal,
                        metadata={DEPENDENT_WORKER_WAKE_HOLD_KEY: dependent_hold},
                    )
                if ledger_snapshot is not None:
                    # The ledger released the hold, so the specific evidence this
                    # wait named has arrived. Name it as the resume event so the
                    # same ledger state cannot authorize a second wake.
                    ledger_version = _normalize_text(ledger_snapshot.get("version"))
                    if ledger_version:
                        disposition_resume = {
                            "kind": "delegated_work",
                            "event_id": f"delegated_work:{ledger_version}",
                            "disposition_goal_revision": _to_int(
                                continuation_control.get("disposition_goal_revision")
                            ),
                        }
            else:
                disposition_resume = await load_matching_disposition_event(
                    db,
                    continuation_control=continuation_control,
                    goal_revision=_to_int(active_goal.get("version")),
                    user_id=user_uuid,
                    session_id=session_uuid,
                    target_ai_instance_id=target_ai_uuid,
                )
                if disposition_resume is None:
                    waiting_reason = (
                        GOAL_CONTINUATION_WAITING_FOR_OWNER_REASON
                        if disposition_state == "waiting_for_owner"
                        else GOAL_CONTINUATION_WAITING_FOR_EVIDENCE_REASON
                    )
                    return GoalContinuationDecision(False, waiting_reason, active_goal=active_goal)

        # A required worker that already holds a registered terminal wake owns the
        # next wake, so a generic continuation here can only report the same wait
        # again. An authorized resume event outranks the hold: that evidence is
        # what the goal was waiting for, so the continuation must integrate it.
        if disposition_resume is None and not ledger_sourced_wait:
            dependent_hold = await load_dependent_worker_wake_hold(
                db,
                user_id=user_uuid,
                session_id=session_uuid,
            )
            if dependent_hold is not None:
                return GoalContinuationDecision(
                    False,
                    GOAL_CONTINUATION_WAITING_FOR_DEPENDENT_WAKE_REASON,
                    active_goal=active_goal,
                    metadata={DEPENDENT_WORKER_WAKE_HOLD_KEY: dependent_hold},
                )

        cycle_index = _goal_continue_cycle_index(request_metadata)
        max_cycle_count = resolve_goal_continuation_max_cycles(max_cycles)
        next_cycle_index = cycle_index + 1
        wake_event_id = stable_goal_wake_event_id(
            reviewed_execution_id=reviewed_execution_id,
            goal_id=active_goal.get("goal_id"),
            cycle_index=next_cycle_index,
        )
        prior_turn_commitment_gate = await load_prior_turn_commitment_gate(
            db,
            session_id=session_uuid,
            target_ai_instance_id=target_ai_uuid,
            reviewed_turn_id=reviewed_turn_id,
            reviewed_execution_id=reviewed_execution_id,
        )
        metadata = build_goal_continue_metadata(
            goal=active_goal,
            session_id=session_uuid,
            target_ai_instance_id=target_ai_uuid,
            reviewed_turn_id=reviewed_turn_id,
            reviewed_execution_id=reviewed_execution_id,
            cycle_index=next_cycle_index,
            max_cycles=max_cycle_count,
            wake_event_id=wake_event_id,
            prior_turn_commitment_gate=prior_turn_commitment_gate,
            disposition_resume=disposition_resume,
        )
        message = build_goal_continue_message(
            goal=active_goal,
            reviewed_turn_id=reviewed_turn_id,
            reviewed_execution_id=reviewed_execution_id,
            cycle_index=next_cycle_index,
            max_cycles=max_cycle_count,
            wake_event_id=wake_event_id,
            prior_turn_commitment_gate=prior_turn_commitment_gate,
            disposition_resume=disposition_resume,
        )
        request = ConversationTurnRequest(
            ai_instance_id=target_ai_uuid,
            session_id=session_uuid,
            user_message=message,
            metadata=metadata,
        )
        wake_event = build_goal_continue_wake_event(
            execution_id=reviewed_execution_id,
            goal=active_goal,
            session_id=session_uuid,
            target_ai_instance_id=target_ai_uuid,
            reviewed_turn_id=reviewed_turn_id,
            cycle_index=next_cycle_index,
            wake_event_id=wake_event_id,
        )
        return GoalContinuationDecision(
            True,
            "active_goal_continue",
            active_goal=active_goal,
            request=request,
            wake_event=wake_event,
            metadata=metadata,
        )


def resolve_goal_continuation_max_cycles(value: Any = None) -> int:
    raw = value
    if raw is None:
        raw = os.getenv("KAIT_GOAL_CONTINUATION_MAX_CYCLES")
    try:
        parsed = int(raw)
    except (TypeError, ValueError):
        parsed = _DEFAULT_GOAL_CONTINUATION_MAX_CYCLES
    return max(1, parsed)


def should_consider_goal_continuation(
    *,
    persistence_completed: bool,
    is_interrupted: bool,
    world_session_id: UUID | str | None,
    user_id: UUID | str | None,
    session_id: UUID | str | None,
    target_ai_instance_id: UUID | str | None,
    terminal_status: str = "completed",
    request_metadata: dict[str, Any] | None = None,
    max_cycles: int | None = None,
) -> tuple[bool, str]:
    if not persistence_completed:
        return False, "persistence_not_completed"
    if is_interrupted:
        return False, "interrupted_turn"
    if world_session_id:
        return False, "world_session_not_supported"
    if not _normalize_text(user_id):
        return False, "missing_user_id"
    if not _normalize_text(session_id):
        return False, "missing_session_id"
    if not _normalize_text(target_ai_instance_id):
        return False, "missing_target_ai_instance_id"
    normalized_status = _normalize_text(terminal_status).lower() or "completed"
    if normalized_status in {"interrupted", "failed", "timeout", "error"}:
        return False, "terminal_status_skipped"

    metadata = request_metadata if isinstance(request_metadata, dict) else {}
    source = _normalize_text(metadata.get("source")).lower()
    if source == "session_supervision" or isinstance(metadata.get("supervision"), dict):
        return False, "supervision_generated_turn_skipped"

    has_goal_continue_fact = isinstance(metadata.get(GOAL_CONTINUE_SOURCE), dict)
    if source == GOAL_CONTINUE_SOURCE and not has_goal_continue_fact:
        return False, "goal_continue_fact_missing"
    if has_goal_continue_fact:
        cycle_index = _goal_continue_cycle_index(metadata)
        if cycle_index >= resolve_goal_continuation_max_cycles(max_cycles):
            return False, "goal_continue_cycle_limit"
        return True, "goal_continue_cycle_allowed"

    actor = metadata.get("actor") if isinstance(metadata.get("actor"), dict) else {}
    if actor.get("kind") == "resident_ai":
        return False, "resident_ai_generated_turn_skipped"
    return True, "eligible"


async def load_session_active_goal(
    db: AsyncSession,
    *,
    user_id: UUID,
    session_id: UUID,
    strict_selector_lookup: bool = False,
) -> dict[str, Any] | None:
    """Load the session active goal across the base and selector-scoped plan rows.

    Plan tool callers can keep work in sibling ``plan_key`` scopes. Runtime
    finalization still owns continuation at the session level, so it must not look
    only at ``session:<id>`` and accidentally publish ``no_active_goal`` while the
    current selector-scoped plan row still has an active goal.
    """

    base_scope_key = f"session:{session_id}"
    get = getattr(db, "get", None)
    if not callable(get):
        if strict_selector_lookup:
            raise GoalLookupFailed("planning scope lookup is unavailable")
        return None
    try:
        base_row = await get(PlanningScope, base_scope_key)
    except Exception as exc:
        if strict_selector_lookup:
            raise GoalLookupFailed("base planning scope lookup failed") from exc
        logger.warning(
            "[GoalFinalizationGate] Base planning scope lookup failed for session=%s",
            mask_identifier(session_id),
            exc_info=True,
        )
        return None
    base_goal = _goal_from_planning_row(base_row, user_id=user_id)

    candidates: list[GoalCandidate] = []
    if base_goal is not None:
        candidates.append((base_row, base_goal))

    execute = getattr(db, "execute", None)
    if callable(execute):
        try:
            result = await execute(
                select(PlanningScope)
                .where(PlanningScope.user_id == user_id)
                .where(
                    or_(
                        PlanningScope.session_id == session_id,
                        PlanningScope.scope_key == base_scope_key,
                        PlanningScope.scope_key.like(f"{base_scope_key}::%"),
                    )
                )
            )
        except Exception as exc:
            logger.warning(
                "[GoalFinalizationGate] Selector-scoped planning rows query failed for session=%s; %s",
                mask_identifier(session_id),
                (
                    "Goal state is uncertain and publication must fail closed"
                    if strict_selector_lookup
                    else "falling back to the base scope row for this non-publication caller"
                ),
                exc_info=True,
            )
            if strict_selector_lookup:
                raise GoalLookupFailed("selector-scoped goal lookup failed") from exc
            result = None
        if result is not None:
            for row in _rows_from_execute_result(result):
                goal = _goal_from_planning_row(row, user_id=user_id)
                if goal is None:
                    continue
                row_scope_key = _normalize_text(getattr(row, "scope_key", None))
                if row_scope_key and row_scope_key == base_scope_key and base_goal is not None:
                    continue
                candidates.append((row, goal))

    if not candidates:
        return None

    active_candidates = [candidate for candidate in candidates if _goal_status(candidate[1]) == "active"]
    selected_row, selected_goal = max(active_candidates or candidates, key=lambda candidate: _goal_candidate_sort_key(candidate[0], candidate[1]))
    _ = selected_row
    return selected_goal


def _goal_from_planning_row(row: object, *, user_id: UUID) -> GoalPayload | None:
    if row is None:
        return None
    row_user_id = getattr(row, "user_id", None)
    if row_user_id is not None and str(row_user_id) != str(user_id):
        return None
    plan_data = getattr(row, "plan_data", None)
    if not isinstance(plan_data, dict):
        return None
    store = plan_data.get("_planning_store")
    if not isinstance(store, dict):
        return None
    active_goal = store.get("active_goal")
    if not isinstance(active_goal, dict):
        return None
    objective = _normalize_text(active_goal.get("objective"))
    if not objective:
        return None
    cloned_goal = clone_json_value(active_goal)
    if not isinstance(cloned_goal, dict):
        return None
    goal: GoalPayload = dict(cloned_goal)
    goal["objective"] = objective
    goal["status"] = _goal_status(goal) or "active"
    goal["metadata"] = normalize_goal_metadata(goal.get("metadata"))
    return goal


def _goal_status(goal: Mapping[str, object] | None) -> str:
    if not isinstance(goal, Mapping):
        return ""
    return _normalize_text(goal.get("status")).lower() or "active"


def _goal_candidate_sort_key(row: object, goal: Mapping[str, object]) -> tuple[float, str]:
    plan_data = getattr(row, "plan_data", None)
    plan_updated_at = plan_data.get("updated_at") if isinstance(plan_data, Mapping) else None
    timestamp = _parse_goal_timestamp(
        goal.get("updated_at")
        or goal.get("created_at")
        or plan_updated_at
        or getattr(row, "updated_at", None)
    )
    scope_key = _normalize_text(getattr(row, "scope_key", None))
    return (timestamp, scope_key)


def _parse_goal_timestamp(value: object) -> float:
    text = _normalize_text(value)
    if not text:
        return 0.0
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def build_prior_turn_commitment_gate(
    assistant_text: Any,
    *,
    reviewed_turn_id: str | None = None,
    reviewed_execution_id: UUID | str | None = None,
    source_message_id: UUID | str | None = None,
) -> dict[str, Any]:
    """Extract an explicit follow-up statement from the reviewed response.

    This is deterministic text matching, not an LLM summary or semantic proof.
    It intentionally ignores generic work vocabulary to avoid turning ordinary
    evidence reports into false open commitments.
    """

    text = _normalize_text(_content_to_text(assistant_text))
    matched_markers = _prior_turn_commitment_markers(text)
    has_open_commitment = bool(matched_markers)
    gate: dict[str, Any] = {
        "checked": True,
        "source": "reviewed_assistant_response",
        "has_open_commitment": has_open_commitment,
        "closure_blocking": has_open_commitment,
    }
    if reviewed_turn_id:
        gate["reviewed_turn_id"] = reviewed_turn_id
    reviewed_execution = _normalize_text(reviewed_execution_id)
    if reviewed_execution:
        gate["reviewed_execution_id"] = reviewed_execution
    message_id = _normalize_text(source_message_id)
    if message_id:
        gate["source_message_id"] = message_id
    if matched_markers:
        gate["matched_markers"] = matched_markers[:8]
        gate["commitment_excerpt"] = _compact_excerpt(text, matched_markers[0])
        gate["completion_rule"] = (
            "Do not complete the active goal solely from plan/checklist state. "
            "First reconcile this prior assistant next-action/remaining-work commitment "
            "with evidence, owner approval, or an explicit non-active handoff state."
        )
    return gate


async def load_prior_turn_commitment_gate(
    db: AsyncSession,
    *,
    session_id: UUID,
    target_ai_instance_id: UUID,
    reviewed_turn_id: str | None,
    reviewed_execution_id: UUID | str | None,
) -> dict[str, Any] | None:
    """Load and audit the reviewed assistant response when available.

    The finalization gate runs after terminal persistence, so the prior assistant
    output should already be in chat history. If storage/read support is absent
    in a unit-test fake or during bootstrap, fail open by omitting the gate; the
    continuation prompt still instructs the model to inspect current history.
    """

    execute = getattr(db, "execute", None)
    if not callable(execute):
        return None

    reviewed_turn_text = _normalize_text(reviewed_turn_id)
    reviewed_execution_text = _normalize_text(reviewed_execution_id)
    reviewed_trace_conditions: list[Any] = []
    if reviewed_turn_text:
        reviewed_trace_conditions.append(
            ChatMessage.message_metadata["turn_id"].as_string() == reviewed_turn_text
        )
    if reviewed_execution_text:
        reviewed_trace_conditions.append(
            ChatMessage.message_metadata["execution_id"].as_string() == reviewed_execution_text
        )

    statement = (
        select(ChatMessage)
        .where(ChatMessage.session_id == session_id)
        .where(ChatMessage.ai_instance_id == target_ai_instance_id)
        .where(ChatMessage.sender_type.in_(["ai", "assistant"]))
    )
    for trace_condition in reviewed_trace_conditions:
        statement = statement.where(trace_condition)
    statement = statement.order_by(desc(ChatMessage.message_order)).limit(1)

    try:
        result = await execute(statement)
    except Exception:
        logger.warning(
            "[GoalFinalizationGate] Reviewed assistant history query failed for session=%s; "
            "continuation proceeds without the prior-turn commitment gate",
            mask_identifier(session_id),
            exc_info=True,
        )
        return None

    rows = _rows_from_execute_result(result)
    if not rows:
        return None

    fallback_row = rows[0]
    for row in rows:
        metadata = getattr(row, "message_metadata", None)
        metadata = metadata if isinstance(metadata, dict) else {}
        if reviewed_turn_text and _normalize_text(metadata.get("turn_id")) == reviewed_turn_text:
            return build_prior_turn_commitment_gate(
                getattr(row, "content", None),
                reviewed_turn_id=reviewed_turn_text,
                reviewed_execution_id=reviewed_execution_text,
                source_message_id=getattr(row, "message_id", None),
            )
        if reviewed_execution_text and _normalize_text(metadata.get("execution_id")) == reviewed_execution_text:
            return build_prior_turn_commitment_gate(
                getattr(row, "content", None),
                reviewed_turn_id=reviewed_turn_text,
                reviewed_execution_id=reviewed_execution_text,
                source_message_id=getattr(row, "message_id", None),
            )

    if reviewed_turn_text or reviewed_execution_text:
        return None
    return build_prior_turn_commitment_gate(
        getattr(fallback_row, "content", None),
        reviewed_turn_id=reviewed_turn_text,
        reviewed_execution_id=reviewed_execution_text,
        source_message_id=getattr(fallback_row, "message_id", None),
    )


def _dependent_worker_wake_hold_from_snapshot(
    snapshot: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """Return the registered terminal worker wake that holds dependent finality.

    Pure predicate over the delegated-work ledger snapshot: no parallel registry
    is consulted, so the ledger stays the single evidence source for whether a
    required worker already owns the next wake.
    """

    if not isinstance(snapshot, Mapping):
        return None
    counts = snapshot.get("counts") if isinstance(snapshot.get("counts"), Mapping) else {}

    def _count(key: str) -> int:
        try:
            return int(counts.get(key) or 0)
        except (TypeError, ValueError):
            return 0

    auto_wake_processing = _count("auto_wake_processing")
    if auto_wake_processing <= 0:
        return None
    if not snapshot.get("must_hold_dependent_final_answer"):
        return None
    # Anything the parent itself can act on now keeps the generic continuation:
    # a ticket without a registered wake, an unread terminal result, an unknown
    # state, or a follow-up that still has to be launched.
    if (
        _count("manual_recovery_processing") > 0
        or _count("terminal_unread") > 0
        or _count("unknown") > 0
    ):
        return None
    queued_followups = (
        snapshot.get("queued_followups")
        if isinstance(snapshot.get("queued_followups"), Mapping)
        else {}
    )
    try:
        if int(queued_followups.get("count") or 0) > 0:
            return None
    except (TypeError, ValueError):
        return None

    tickets: list[dict[str, Any]] = []
    for item in snapshot.get("items") or ():
        if not isinstance(item, Mapping) or not item.get("auto_wake_expected"):
            continue
        tickets.append(
            {
                "ticket_id": _normalize_text(item.get("ticket_id")),
                "status": _normalize_text(item.get("status")),
                "wait_strategy": _normalize_text(item.get("wait_strategy")),
            }
        )
    return {
        "schema": "kait.goal_dependent_worker_wake_hold.v1",
        "evidence_source": DEPENDENT_WORKER_WAKE_EVIDENCE_SOURCE,
        "auto_wake_processing": auto_wake_processing,
        "must_hold_dependent_final_answer": True,
        "wait_strategy": "auto_wake_no_poll",
        "ticket_ids": [ticket["ticket_id"] for ticket in tickets if ticket["ticket_id"]],
        "tickets": tickets,
        "ledger_version": _normalize_text(snapshot.get("version")),
    }


async def _load_delegated_work_snapshot(
    db: AsyncSession,
    *,
    user_id: UUID,
    session_id: UUID,
) -> Mapping[str, Any] | None:
    """Read the delegated-work ledger, failing open on an unavailable ledger.

    An unreadable ledger must not stall an active Goal, so ``None`` means "no
    evidence either way" and callers proceed as if no hold were proven.
    """

    from kait_os_main.core.execution.delegation_obligation import read_delegated_work_snapshot

    try:
        snapshot = await read_delegated_work_snapshot(
            db=db,
            user_id=user_id,
            session_id=session_id,
        )
    except Exception:
        logger.warning(
            "[GoalFinalizationGate] delegated work ledger unavailable for session=%s; "
            "continuation proceeds without the dependent worker wake hold",
            mask_identifier(session_id),
            exc_info=True,
        )
        return None
    return snapshot if isinstance(snapshot, Mapping) else None


async def load_dependent_worker_wake_hold(
    db: AsyncSession,
    *,
    user_id: UUID,
    session_id: UUID,
) -> dict[str, Any] | None:
    """Return the registered terminal worker wake that holds dependent finality."""

    snapshot = await _load_delegated_work_snapshot(
        db,
        user_id=user_id,
        session_id=session_id,
    )
    return _dependent_worker_wake_hold_from_snapshot(snapshot)


def _mapping_rows(result: Any) -> list[dict[str, Any]]:
    mappings = getattr(result, "mappings", None)
    if callable(mappings):
        try:
            return [dict(row) for row in mappings().all()]
        except Exception:
            pass
    try:
        values = result.all() if callable(getattr(result, "all", None)) else []
    except Exception:
        values = []
    rows: list[dict[str, Any]] = []
    for value in values or []:
        if hasattr(value, "_mapping"):
            rows.append(dict(value._mapping))
        elif isinstance(value, dict):
            rows.append(value)
    return rows


def _scalar_or_none(result: Any) -> Any:
    scalar_one = getattr(result, "scalar_one_or_none", None)
    if callable(scalar_one):
        try:
            return scalar_one()
        except Exception:
            return None
    first = getattr(result, "first", None)
    if callable(first):
        try:
            row = first()
        except Exception:
            return None
        if isinstance(row, tuple):
            return row[0] if row else None
        if hasattr(row, "_mapping"):
            return next(iter(row._mapping.values()), None)
        return getattr(row, "message_order", None) if row is not None else None
    return None


def _owner_input_event_id(row: dict[str, Any]) -> str:
    message_id = _normalize_text(row.get("message_id"))
    if message_id:
        return f"owner_input:{message_id}"
    order = row.get("message_order")
    return f"owner_input:order:{order}" if order is not None else ""


async def load_matching_disposition_event(
    db: AsyncSession,
    *,
    continuation_control: Mapping[str, Any],
    goal_revision: int | None,
    user_id: UUID,
    session_id: UUID,
    target_ai_instance_id: UUID,
) -> dict[str, Any] | None:
    """Return the new event that satisfies a waiting disposition, else ``None``.

    Read-only: the gate never clears or rewrites the disposition. The scheduler
    records the consumed event id through the goal tool surface so the same
    input/evidence event cannot wake the same goal revision twice.
    """

    _ = goal_revision
    if not isinstance(continuation_control, Mapping):
        return None
    state = _normalize_text(continuation_control.get("state"))
    disposition_revision = _to_int(continuation_control.get("disposition_goal_revision"))
    consumed_event_id = _normalize_text(continuation_control.get("last_resume_event_id"))
    consumed_revision = _to_int(continuation_control.get("last_resume_goal_revision"))

    def _already_consumed(event_id: str) -> bool:
        if not event_id or consumed_event_id != event_id:
            return False
        if consumed_revision is None or disposition_revision is None:
            return True
        return consumed_revision == disposition_revision

    execute = getattr(db, "execute", None)
    if not callable(execute):
        return None

    if state == "waiting_for_owner":
        boundary_execution_id = _normalize_text(
            continuation_control.get("disposition_recorded_execution_id")
        )
        boundary_order: int | None = None
        if boundary_execution_id:
            boundary_statement = (
                select(ChatMessage.message_order)
                .where(ChatMessage.user_id == user_id)
                .where(ChatMessage.session_id == session_id)
                .where(ChatMessage.ai_instance_id == target_ai_instance_id)
                .where(
                    ChatMessage.message_metadata["execution_id"].as_string()
                    == boundary_execution_id
                )
                .order_by(desc(ChatMessage.message_order))
                .limit(1)
            )
            try:
                boundary_order = _to_int(_scalar_or_none(await execute(boundary_statement)))
            except Exception:
                logger.warning(
                    "[GoalFinalizationGate] disposition boundary lookup failed for session=%s",
                    mask_identifier(session_id),
                    exc_info=True,
                )
                return None
        if boundary_order is None:
            return None
        newer_statement = (
            select(
                ChatMessage.message_id,
                ChatMessage.message_order,
                ChatMessage.sender_type,
                ChatMessage.message_metadata,
            )
            .where(ChatMessage.user_id == user_id)
            .where(ChatMessage.session_id == session_id)
            .where(ChatMessage.ai_instance_id == target_ai_instance_id)
            .where(ChatMessage.message_order > boundary_order)
            .where(ChatMessage.sender_type == "user")
            .order_by(ChatMessage.message_order.asc())
        )
        try:
            rows = _mapping_rows(await execute(newer_statement))
        except Exception:
            logger.warning(
                "[GoalFinalizationGate] newer owner-input lookup failed for session=%s",
                mask_identifier(session_id),
                exc_info=True,
            )
            return None
        matching = owner_input_event_after_reviewed_turn(
            rows,
            reviewed_message_order=boundary_order,
        )
        if not isinstance(matching, dict):
            return None
        event_id = _owner_input_event_id(matching)
        if not event_id or _already_consumed(event_id):
            return None
        return {
            "kind": "owner_input",
            "event_id": event_id,
            "message_order": matching.get("message_order"),
            "disposition_goal_revision": disposition_revision,
        }

    if state == "waiting_for_evidence":
        recorded_at_text = _normalize_text(continuation_control.get("disposition_recorded_at"))
        recorded_at = _parse_goal_timestamp(recorded_at_text)
        if not recorded_at_text or recorded_at <= 0:
            return None
        evidence_statement = (
            select(
                ExecutionEventJournal.journal_id,
                ExecutionEventJournal.event_type,
                ExecutionEventJournal.idempotency_key,
                ExecutionEventJournal.created_at,
            )
            .where(ExecutionEventJournal.session_id == session_id)
            .where(ExecutionEventJournal.ai_instance_id == target_ai_instance_id)
            .where(ExecutionEventJournal.event_type.in_(sorted(EVIDENCE_JOURNAL_EVENT_TYPES)))
            .order_by(desc(ExecutionEventJournal.created_at))
            .limit(8)
        )
        try:
            rows = _mapping_rows(await execute(evidence_statement))
        except Exception:
            logger.warning(
                "[GoalFinalizationGate] disposition evidence lookup failed for session=%s",
                mask_identifier(session_id),
                exc_info=True,
            )
            return None
        for row in rows:
            created_at = row.get("created_at")
            if hasattr(created_at, "timestamp"):
                created_ts = float(created_at.timestamp())
            else:
                created_ts = _parse_goal_timestamp(created_at)
            if created_ts <= recorded_at:
                continue
            event_id = _normalize_text(row.get("idempotency_key")) or _normalize_text(row.get("journal_id"))
            if not event_id or _already_consumed(event_id):
                continue
            return {
                "kind": "evidence",
                "event_id": event_id,
                "event_type": _normalize_text(row.get("event_type")),
                "disposition_goal_revision": disposition_revision,
            }
        return None

    return None


def _rows_from_execute_result(result: Any) -> list[Any]:
    try:
        scalars = result.scalars()
        if hasattr(scalars, "all"):
            values = scalars.all()
            return list(values) if values is not None else []
    except Exception:
        pass
    try:
        if hasattr(result, "all"):
            values = result.all()
            rows: list[Any] = []
            for value in values or []:
                if isinstance(value, tuple):
                    rows.append(value[0] if value else None)
                else:
                    rows.append(value)
            return [row for row in rows if row is not None]
    except Exception:
        pass
    return []


def _content_to_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts: list[str] = []
        for item in value:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                for key in ("text", "content", "value"):
                    text = item.get(key)
                    if isinstance(text, str) and text.strip():
                        parts.append(text)
                        break
        return "\n".join(parts)
    if isinstance(value, dict):
        for key in ("text", "content", "value"):
            text = value.get(key)
            if isinstance(text, str):
                return text
    return str(value)


def _prior_turn_commitment_markers(text: str) -> list[str]:
    lowered = text.lower()
    # Keep this deliberately narrow. Generic work words such as "검증", "패치",
    # "테스트", "필요", or "해야" occur in ordinary completion reports and made
    # the continuation prompt mistake evidence summaries for open promises.
    markers = [
        "다음은",
        "다음 단계",
        "다음 액션",
        "다음으로",
        "다음에는",
        "이어서 진행",
        "계속 진행",
        "남은 작업",
        "남은 일",
        "추가로 진행",
        "후속 작업",
        "할 예정",
        "하겠습니다",
        "next step",
        "next action",
        "next,",
        "next:",
        "remaining work",
        "still need to",
        "will continue",
        "follow up",
        "follow-up",
    ]
    matched: list[str] = []
    for marker in markers:
        haystack = lowered if marker.isascii() else text
        needle = marker.lower() if marker.isascii() else marker
        if needle in haystack and marker not in matched:
            matched.append(marker)
    return matched


def _compact_excerpt(text: str, marker: str, *, radius: int = 180) -> str:
    if not text:
        return ""
    search_text = text.lower() if marker.isascii() else text
    search_marker = marker.lower() if marker.isascii() else marker
    index = search_text.find(search_marker)
    if index < 0:
        return text[: radius * 2].strip()
    start = max(0, index - radius)
    end = min(len(text), index + len(marker) + radius)
    excerpt = text[start:end].strip()
    if start > 0:
        excerpt = "…" + excerpt
    if end < len(text):
        excerpt = excerpt + "…"
    return excerpt


def build_goal_continue_metadata(
    *,
    goal: dict[str, Any],
    session_id: UUID,
    target_ai_instance_id: UUID,
    reviewed_turn_id: str | None,
    reviewed_execution_id: UUID | str | None,
    cycle_index: int,
    max_cycles: int,
    wake_event_id: str | None = None,
    prior_turn_commitment_gate: dict[str, Any] | None = None,
    disposition_resume: dict[str, Any] | None = None,
) -> dict[str, Any]:
    closure_policy = goal_closure_policy_from_goal(goal)
    stable_wake_event = wake_event_id or stable_goal_wake_event_id(
        reviewed_execution_id=reviewed_execution_id,
        goal_id=goal.get("goal_id"),
        cycle_index=cycle_index,
    )
    goal_continue = {
        "goal_id": _normalize_text(goal.get("goal_id")),
        "status": _normalize_text(goal.get("status")) or "active",
        "cycle_index": int(cycle_index),
        "max_cycles": int(max_cycles),
        "wake_event_id": stable_wake_event,
        "reviewed_turn_id": reviewed_turn_id,
        "reviewed_execution_id": _normalize_text(reviewed_execution_id),
        "session_id": str(session_id),
        "target_ai_instance_id": str(target_ai_instance_id),
        "closure_policy": closure_policy,
    }
    if isinstance(prior_turn_commitment_gate, dict) and prior_turn_commitment_gate.get("checked"):
        goal_continue[PRIOR_TURN_COMMITMENT_GATE_KEY] = clone_json_value(prior_turn_commitment_gate)
    if isinstance(disposition_resume, dict) and _normalize_text(disposition_resume.get("event_id")):
        goal_continue["disposition_resume"] = clone_json_value(disposition_resume)
    return {
        "source": GOAL_CONTINUE_SOURCE,
        GOAL_CONTINUE_SOURCE: {key: value for key, value in goal_continue.items() if value not in (None, "")},
        "actor": {
            "kind": "resident_ai",
            "origin": "trigger_input",
            "id": str(target_ai_instance_id),
            "name": "GoalFinalizationGate",
        },
    }


def build_goal_continue_message(
    *,
    goal: dict[str, Any],
    reviewed_turn_id: str | None,
    reviewed_execution_id: UUID | str | None,
    cycle_index: int,
    max_cycles: int,
    wake_event_id: str | None = None,
    prior_turn_commitment_gate: dict[str, Any] | None = None,
    disposition_resume: dict[str, Any] | None = None,
) -> str:
    """Build the minimal model-facing instruction for active-Goal continuation.

    Runtime facts stay in metadata/journal events. The prompt says why this wake exists,
    what unfinished work to resume, how newer Owner steering wins, and how to terminate.
    """

    _ = (reviewed_turn_id, reviewed_execution_id, cycle_index, max_cycles, wake_event_id)
    objective = _normalize_text(goal.get("objective"))
    closure_policy = goal_closure_policy_from_goal(goal)
    objective_contract = goal_contract_from_goal(goal)
    criteria = objective_contract.get("criteria") if isinstance(objective_contract.get("criteria"), list) else []

    lines = [
        "[Active Goal continuation]",
        "This turn was automatically delivered because the Goal below is active.",
        "Continue the remaining work from current same-session state.",
        "- Ask: What remains against the acceptance contract, and what can I do now?",
        "- Perform the highest-value available next action; do not merely restate the Goal or repeat completed work.",
        "- If newer Owner input explicitly changes, pauses, or stops this Goal, follow it instead.",
        "",
        "Goal objective:",
        "<goal_objective>",
        escape(objective or ""),
        "</goal_objective>",
        "",
        "Acceptance contract:",
    ]

    for item in criteria:
        if not isinstance(item, dict):
            continue
        criterion_id = _normalize_text(item.get("criterion_id"))
        criterion_text = _normalize_text(item.get("text"))
        if not criterion_id or not criterion_text:
            continue
        if bool(item.get("implicit")):
            lines.append(
                f"- [{escape(criterion_id)}, implicit] Satisfy the complete original objective without reducing it to a milestone, prototype, or internal plan."
            )
        else:
            lines.append(f"- [{escape(criterion_id)}] {escape(criterion_text)}")

    completion_conditions: list[str] = []
    if closure_policy["complete_requires_user_ack"]:
        completion_conditions.append("User confirmation is required before marking the goal complete.")
    if closure_policy["require_visible_receipt"]:
        completion_conditions.append("Provide a user-visible completion receipt before marking the goal complete.")
    if completion_conditions:
        lines.extend(["", "Completion conditions:"])
        lines.extend(f"- {condition}" for condition in completion_conditions)

    if isinstance(prior_turn_commitment_gate, dict) and prior_turn_commitment_gate.get("has_open_commitment"):
        excerpt = _normalize_text(prior_turn_commitment_gate.get("commitment_excerpt"))
        if excerpt:
            lines.extend(["", "Open follow-up from the previous response:", escape(excerpt)])

    if isinstance(disposition_resume, dict) and _normalize_text(disposition_resume.get("event_id")):
        lines.extend(
            [
                "",
                "The recorded waiting disposition was satisfied by a new event:",
                f"- {escape(_normalize_text(disposition_resume.get('kind')) or 'event')} event {escape(_normalize_text(disposition_resume.get('event_id')))}",
                "Continue the remaining work, or record a fresh disposition if the goal must wait again.",
            ]
        )

    lines.extend(
        [
            "",
            "Finish correctly:",
            "- Complete only when every acceptance criterion has current refs/evidence; take the terminal Goal action before the final response.",
            "- Block only for a genuine external dependency after available self-recovery; use budget_limited only for a proven configured limit.",
            "- Never shrink, replace, clear, or silently reinterpret the active Goal.",
            "- If the work was already completed and this is a stale wake, verify closure, close the Goal, and do not repeat the prior report.",
        ]
    )
    return "\n".join(lines)


def build_goal_continue_wake_event(
    *,
    execution_id: UUID | str | None,
    goal: dict[str, Any],
    session_id: UUID,
    target_ai_instance_id: UUID,
    reviewed_turn_id: str | None,
    cycle_index: int,
    seq: int = 0,
    wake_event_id: str | None = None,
) -> dict[str, Any]:
    stable_wake_event = wake_event_id or stable_goal_wake_event_id(
        reviewed_execution_id=execution_id,
        goal_id=goal.get("goal_id"),
        cycle_index=cycle_index,
    )
    payload_data = {
        "wake_event_id": stable_wake_event,
        "goal_id": _normalize_text(goal.get("goal_id")),
        "status": _normalize_text(goal.get("status")) or "active",
        "session_id": str(session_id),
        "target_ai_instance_id": str(target_ai_instance_id),
        "reviewed_turn_id": reviewed_turn_id,
        "cycle_index": int(cycle_index),
    }
    return {
        "event": EventType.EXECUTION_JOURNAL_APPEND.value,
        "data": {
            "execution_id": _normalize_text(execution_id),
            "seq": int(seq),
            "event_type": JOURNAL_EVENT_TYPE_GOAL_CONTINUE,
            "source": GOAL_FINALIZATION_GATE_SOURCE,
            "payload": {
                "data": {key: value for key, value in payload_data.items() if value not in (None, "")},
                "transition_reason": RuntimeTransitionReason.GOAL_CONTINUE_WAKE.value,
            },
            "transition_reason": RuntimeTransitionReason.GOAL_CONTINUE_WAKE.value,
        },
    }


def _goal_continue_cycle_index(metadata: dict[str, Any] | None) -> int:
    source = metadata if isinstance(metadata, dict) else {}
    goal_continue = source.get(GOAL_CONTINUE_SOURCE) if isinstance(source.get(GOAL_CONTINUE_SOURCE), dict) else {}
    try:
        return max(0, int(goal_continue.get("cycle_index", 0) or 0))
    except (TypeError, ValueError):
        return 0


def _is_budget_exhausted(goal: dict[str, Any]) -> bool:
    budget = _to_int(goal.get("token_budget"))
    if budget is None or budget <= 0:
        return False
    used = _to_int(goal.get("tokens_used")) or 0
    return used >= budget


def _to_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _parse_uuid(value: UUID | str | None) -> UUID | None:
    if isinstance(value, UUID):
        return value
    text = _normalize_text(value)
    if not text:
        return None
    try:
        return UUID(text)
    except ValueError:
        return None


def _normalize_text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


__all__ = [
    "GOAL_CONTINUE_SOURCE",
    "GOAL_FINALIZATION_GATE_SOURCE",
    "NO_ACTIVE_GOAL_OPEN_COMMITMENT_REASON",
    "PRIOR_TURN_COMMITMENT_GATE_KEY",

    "DEPENDENT_WORKER_WAKE_EVIDENCE_SOURCE",
    "DEPENDENT_WORKER_WAKE_HOLD_KEY",
    "GOAL_CONTINUATION_WAITING_FOR_DEPENDENT_WAKE_REASON",
    "GOAL_CONTINUATION_WAITING_FOR_EVIDENCE_REASON",
    "GOAL_CONTINUATION_WAITING_FOR_OWNER_REASON",
    "GoalPublicationDecision",
    "GoalContinuationDecision",
    "GoalFinalizationGate",
    "build_prior_turn_commitment_gate",
    "build_goal_continue_message",
    "build_goal_continue_metadata",
    "build_goal_continue_wake_event",
    "load_dependent_worker_wake_hold",
    "load_prior_turn_commitment_gate",
    "load_matching_disposition_event",
    "load_session_active_goal",
    "resolve_goal_continuation_max_cycles",
    "should_consider_goal_continuation",
]
