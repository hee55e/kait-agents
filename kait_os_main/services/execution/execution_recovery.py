"""Execution recovery claims: expired-lease, restart-hold, shutdown-interrupted and managed-restart caller recovery plus finalization."""

# quality-gate: allow-any because=pure relocation from crud/execution/crud_execution_state.py (2026-09-03); the Any-typed lease/recovery payload boundary is unchanged

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import and_, exists, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.interrupted_policy import (
    RESUME_INTENT_BACKEND_LIFECYCLE,
    RESUME_INTENT_KEY,
)
from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal
from kait_os_main.db_models.execution_state import ExecutionRecoveryDisposition, ExecutionState, ExecutionStatus
from kait_os_main.services.execution import terminal_hitl_cleanup
from kait_os_main.services.execution.execution_lease import (
    get_execution_state_after_atomic_mutation,
    normalize_lease_identity,
)
from kait_os_main.services.execution.liveness_policy import SHUTDOWN_RESUME_WINDOW_SECONDS
from kait_os_main.services.execution.session_runnable_slot import (
    SessionRunnableSlotReceipt,
    acquire_session_runnable_slot,
    release_session_runnable_slot,
    serialize_sqlite_session_runnable_claim,
    transfer_owned_session_runnable_slot,
)
from kait_os_main.services.execution.tool_occurrence_settlement import TOOL_SETTLEMENT_POLICY


def _normalize_process_generation(process_generation: str) -> str:
    generation_raw = str(process_generation or "").strip()
    if not generation_raw:
        raise ValueError("process_generation is required")
    try:
        return str(UUID(generation_raw))
    except (AttributeError, ValueError):
        raise ValueError("process_generation must be a UUID") from None


async def list_expired_execution_recovery_candidates(
    db: AsyncSession,
    *,
    process_generation: str,
    now: datetime | None = None,
    limit: int = 100,
) -> list[ExecutionState]:
    """List only expired foreign-generation RUNNING rows eligible for atomic claim."""

    generation = _normalize_process_generation(process_generation)

    now_ts = now or datetime.now(UTC)
    result = await db.execute(
        select(ExecutionState)
        .where(
            ExecutionState.status == ExecutionStatus.RUNNING,
            ExecutionState.lease_owner.is_not(None),
            ExecutionState.process_generation.is_not(None),
            ExecutionState.process_generation != generation,
            ExecutionState.lease_expires_at.is_not(None),
            ExecutionState.lease_expires_at <= now_ts,
            ExecutionState.recovery_disposition.is_(None),
        )
        .order_by(ExecutionState.lease_expires_at.asc(), ExecutionState.created_at.asc())
        .limit(max(1, int(limit)))
    )
    return list(result.scalars().all())


async def list_foreign_running_lease_candidates(
    db: AsyncSession,
    *,
    process_generation: str,
    limit: int = 100,
) -> list[ExecutionState]:
    """List foreign-generation RUNNING rows that still hold a lease record.

    This is the pre-expiry view of ``list_expired_execution_recovery_candidates``:
    the same ownership boundary without the ``lease_expires_at <= now`` cut. The
    post-ready startup recovery runs once; when the predecessor process died
    shortly before this process booted, its lease can still be live at that
    instant, so the expired scan correctly returns nothing. A bounded in-process
    tail pass uses this view to learn whether a lease that will expire shortly
    is still outstanding and how long it has left. It is read-only candidate
    discovery, never admission: the atomic claim keeps the expiry predicate.
    """

    generation = _normalize_process_generation(process_generation)
    result = await db.execute(
        select(ExecutionState)
        .where(
            ExecutionState.status == ExecutionStatus.RUNNING,
            ExecutionState.lease_owner.is_not(None),
            ExecutionState.process_generation.is_not(None),
            ExecutionState.process_generation != generation,
            ExecutionState.lease_expires_at.is_not(None),
            ExecutionState.recovery_disposition.is_(None),
        )
        .order_by(ExecutionState.lease_expires_at.asc(), ExecutionState.created_at.asc())
        .limit(max(1, int(limit)))
    )
    return list(result.scalars().all())


async def list_restart_recovery_holds(
    db: AsyncSession,
    *,
    recovery_error_code: str,
    limit: int = 1000,
) -> list[ExecutionState]:
    """Return a bounded oldest-first inventory of restart-owned fail-closed HOLDs."""

    error_code = str(recovery_error_code or "").strip()
    if not error_code:
        raise ValueError("recovery_error_code is required")
    result = await db.execute(
        select(ExecutionState)
        .where(
            ExecutionState.status == ExecutionStatus.INTERRUPTED,
            ExecutionState.recovery_disposition
            == ExecutionRecoveryDisposition.HOLD_UNRESOLVED_TOOL,
            ExecutionState.error_info["code"].as_string() == error_code,
        )
        .order_by(ExecutionState.updated_at.asc(), ExecutionState.created_at.asc())
        .limit(max(1, int(limit)))
    )
    return list(result.scalars().all())


def _restart_journal_tail_projection_refusal(capsule: dict[str, Any]) -> bool:
    """True when the stored refusal is the projection one this fix resolves.

    A projection refusal means the journal tail could not be folded into a
    canonical turn at all - typically an open tool call whose result can never
    arrive because the process died inside it. The tail builder now closes such
    a call from the terminal interruption event, so the refusal is recheckable.
    The other restart_journal_tail_* refusals describe a different defect
    (durable coverage, session boundary) that this fix does not touch, and they
    must keep their existing permanent-HOLD behaviour.
    """

    decision = capsule.get("recovery_decision")
    if not isinstance(decision, dict):
        return False
    return str(decision.get("reason") or "").strip() == (
        "restart_journal_tail_projection_incomplete"
    )


def _restart_recovery_recheck_disposition_predicate():
    return or_(
        ExecutionState.recovery_disposition
        == ExecutionRecoveryDisposition.HOLD_UNRESOLVED_TOOL,
        and_(
            ExecutionState.recovery_disposition
            == ExecutionRecoveryDisposition.VERIFICATION_REQUIRED,
            or_(
                ExecutionState.error_info["runtime_resume_capsule"]["recovery_decision"][
                    "reason"
                ].as_string()
                == "journal_scan_page_pending",
                # A journal-tail refusal is the same fail-closed class as a HOLD:
                # the tail barrier rejected the occurrence, so the turn never
                # resumed. Without this branch the refusal is permanent - the row
                # is neither an unjudged resume candidate (its disposition is
                # already set) nor a recheck candidate - so a session stays
                # stranded even after the barrier itself is fixed.
                ExecutionState.error_info["runtime_resume_capsule"]["recovery_decision"][
                    "reason"
                ].as_string().startswith("restart_journal_tail_", autoescape=True),
            ),
        ),
    )


def _resume_intent_declared():
    """SQL predicate: this interruption declared durable resume intent.

    Mirrors ``interrupted_policy.has_resume_intent`` for the candidate query so
    listing and admission cannot drift.
    """

    return (
        ExecutionState.error_info[RESUME_INTENT_KEY].as_string()
        == RESUME_INTENT_BACKEND_LIFECYCLE
    )


def _restart_recovery_ownership_predicate(error_code: str):
    """Restart provenance, as written by *every* restart producer.

    Closing the backend is one event, so admission must not depend on which
    producer closed it. The shutdown owner stamps ``error_info.code``; a
    managed-restart precommit interruption stamps only
    ``error_info.recovery_source``. Keying admission on the code alone made a
    member of one path invisible to the other's scan, so it stayed held forever
    while the hard-kill members of the same restart resumed. Candidate listing
    and atomic claim share this predicate so the two can never drift again.
    """

    return or_(
        ExecutionState.error_info["code"].as_string() == error_code,
        ExecutionState.error_info["recovery_source"].as_string()
        == "shutdown_interrupted_resume",
        _resume_intent_declared(),
    )


async def list_restart_recovery_hold_recheck_candidates(
    db: AsyncSession,
    *,
    recovery_error_code: str,
    eligible_before: datetime,
    limit: int = 100,
    window_seconds: int | None = None,
) -> list[ExecutionState]:
    """List restart-owned HOLD rows only after their durable evidence cut advances."""

    error_code = str(recovery_error_code or "").strip()
    if not error_code:
        raise ValueError("recovery_error_code is required")

    if window_seconds is None:
        # One source of truth with the shutdown-resume pass. A HOLD recheck is
        # a short reconciliation window, not a resurrection lease: without a
        # recency bound any ancient journal append counts as "evidence
        # advanced" and resurrects a long-dead session.
        window_seconds = SHUTDOWN_RESUME_WINDOW_SECONDS
    window_start = eligible_before - timedelta(seconds=max(1, int(window_seconds)))

    def _as_aware(value: datetime | None) -> datetime | None:
        """Compare timestamps across SQLite (naive) and PostgreSQL (aware).

        The suite runs on SQLite, where a DATETIME column comes back naive, while
        the caller's ``eligible_before`` is timezone-aware. Comparing the two
        raises TypeError, so the boundary must be normalized on both sides
        instead of assuming the storage backend preserves tzinfo.
        """

        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    aware_window_start = _as_aware(window_start)

    normalized_limit = max(1, int(limit))
    # A HOLD is a durable fail-closed decision, not a polling lease. Reclaim it
    # only after some downstream owner appends evidence beyond the exact journal
    # cut classified into the stored recovery capsule. First bound the HOLD
    # inventory, then issue one indexed EXISTS probe per captured boundary in a
    # single query. This avoids wide journal materialization while preserving
    # malformed legacy capsules for one fail-closed verification pass.
    scan_limit = max(normalized_limit, min(1000, normalized_limit * 5))
    state_result = await db.execute(
        select(ExecutionState)
        .where(
            ExecutionState.status == ExecutionStatus.INTERRUPTED,
            _restart_recovery_recheck_disposition_predicate(),
            # Restart ownership reaches this row two ways. The shutdown owner
            # stamps the restart code; a managed-restart precommit interruption
            # does not, so a HOLD written from it was invisible to a code-only
            # scan and could never be re-evaluated under a new settlement
            # policy - it stayed held forever while the caller resumed. The
            # resume source already records restart provenance, so admit it.
            _restart_recovery_ownership_predicate(error_code),
            ExecutionState.updated_at < eligible_before,
        )
        .order_by(ExecutionState.updated_at.asc(), ExecutionState.created_at.asc())
        .limit(scan_limit)
    )
    states = list(state_result.scalars().all())
    if not states:
        return []

    ignored_sources = (
        "startup_execution_recovery",
        "conversation_stream_cancel_flush",
        "conversation_runtime_continuity",
        "managed_restart_precommit",
    )
    malformed_ids: set[UUID] = set()
    advanced_predicates = []
    for state in states:
        error_info = state.error_info if isinstance(state.error_info, dict) else {}
        capsule = (
            error_info.get("runtime_resume_capsule")
            if isinstance(error_info.get("runtime_resume_capsule"), dict)
            else {}
        )
        boundary = (
            capsule.get("durable_boundary")
            if isinstance(capsule.get("durable_boundary"), dict)
            else {}
        )
        state_id = UUID(str(state.execution_id))
        # Candidate discovery only, never admission: a legacy managed-caller
        # HOLD may already contain all completion evidence before its cut. Give
        # the new bounded policy one pass even without a later journal append.
        # Recovery writes the policy version even on refusal, preventing polling.
        # Restart ownership is established by the operation binding OR by the
        # resume source, because a precommit-interrupted member carries no
        # operation id in its capsule yet is still restart-owned. Do NOT widen
        # this to the bare restart error code: the sealed contract
        # test_hold_recheck_candidate_query_requires_advanced_nonignored_evidence
        # holds a row that carries the restart code but only ignored-source
        # journal appends, and it must stay out of the candidate set. The SQL
        # ownership predicate admits a code-only row for scanning, but the
        # Python admission below is what decides a recheck, and that decision
        # stays fail-closed.
        restart_owned = bool(
            capsule.get("managed_restart_operation_id")
            or str(error_info.get("recovery_source") or "").strip()
            == "shutdown_interrupted_resume"
            # A projection refusal is written by restart recovery itself, so the
            # row is restart-owned even when the interruption carried no managed
            # operation - a hard crash, for example the backend killed mid-call by
            # its own shell command. Without this the refusal never reaches a
            # policy-migration pass and the session is stranded for good.
            #
            # Bound to this one reason on purpose. Measured over the 13 stored
            # restart_journal_tail_* refusals, only a projection refusal is
            # resolved by fixing projection: the foreign-session-boundary and
            # incomplete-durable-occurrence refusals still raise on persist, so
            # admitting them here would only reclassify them forever. Widening to
            # the whole reason family also broke the sealed contract
            # test_restart_refuses_foreign_durable_suffix_without_reordering.
            or _restart_journal_tail_projection_refusal(capsule)
        )
        # A policy bump is a migration pass, not a resurrection lease. The
        # journal-append path below is bounded by window_start; this path was
        # not, so a new settlement policy re-evaluated every ancient HOLD whose
        # session simply died. The session staleness guard cannot catch those:
        # a dead session has no newer execution to compare against, so it looks
        # live. Bound the migration pass to the same window, which still gives
        # every actionable HOLD its one pass under the new policy.
        #
        # Age MUST come from created_at, never updated_at. The restart recovery
        # pass itself rewrites updated_at on every candidate it reclassifies, so
        # a 119-day-old capsule looks 29 minutes old right after a restart. A
        # measured 55 ancient capsules passed an updated_at bound for exactly
        # that reason; created_at is the only field the recovery pass does not
        # move, and it yields 0 ancient candidates.
        if (
            restart_owned
            and _as_aware(state.created_at) is not None
            and _as_aware(state.created_at) >= aware_window_start
            and capsule.get("tool_settlement_policy") != TOOL_SETTLEMENT_POLICY
        ):
            malformed_ids.add(state_id)
        try:
            classified_seq = int(boundary.get("latest_event_seq") or 0)
        except (TypeError, ValueError):
            malformed_ids.add(state_id)
            continue
        advanced_predicates.append(
            and_(
                ExecutionState.execution_id == state_id,
                exists(
                    select(1).where(
                        ExecutionEventJournal.execution_id == state_id,
                        ExecutionEventJournal.seq > classified_seq,
                        ExecutionEventJournal.source.notin_(ignored_sources),
                        ExecutionEventJournal.created_at >= window_start,
                    )
                ),
            )
        )

    advanced_ids: set[UUID] = set()
    if advanced_predicates:
        advanced_result = await db.execute(
            select(ExecutionState.execution_id).where(or_(*advanced_predicates))
        )
        advanced_ids = {UUID(str(execution_id)) for execution_id in advanced_result.scalars().all()}

    # A HOLD capsule is only actionable while its own session has not moved on.
    # The policy-mismatch path above deliberately skips the recency window so a
    # new settlement policy gets exactly one pass; without this guard that pass
    # also revives every ancient capsule whose session already finished under a
    # later execution, resurrecting a dead turn. Staleness is decided by the
    # session's own history, not by the capsule's age.
    stale_state_ids: set[UUID] = set()
    newest_by_session: dict[object, datetime] = {}
    scoped_sessions = {
        state.session_id for state in states if state.session_id is not None
    }
    if scoped_sessions:
        session_result = await db.execute(
            select(ExecutionState.session_id, ExecutionState.created_at).where(
                ExecutionState.session_id.in_(scoped_sessions)
            )
        )
        for session_id, created_at in session_result.all():
            current = newest_by_session.get(session_id)
            if current is None or created_at > current:
                newest_by_session[session_id] = created_at
        for state in states:
            if state.session_id is None:
                continue
            newest = newest_by_session.get(state.session_id)
            if newest is not None and newest > state.created_at:
                stale_state_ids.add(UUID(str(state.execution_id)))

    candidates: list[ExecutionState] = []
    eligible_ids = malformed_ids | advanced_ids
    for state in states:
        state_id = UUID(str(state.execution_id))
        if state_id not in eligible_ids:
            continue
        if state_id in stale_state_ids:
            continue
        candidates.append(state)
        if len(candidates) >= normalized_limit:
            break
    return candidates


async def describe_exact_restart_resume_eligibility(
    db: AsyncSession,
    *,
    execution_id: UUID,
    recovery_error_code: str,
    eligible_before: datetime,
) -> dict[str, Any]:
    """Report whether one named execution can be claimed for restart resume.

    Read-only. This describes the *claim* gate only, which is what an explicit
    Owner-requested resume actually passes through. The automatic scan above is
    deliberately stricter: it also demands durable evidence beyond the stored
    cut, and a refusal that restart recovery wrote itself can never produce that
    because its own decision is the last journal row. Those sessions therefore
    stay stranded even after the barrier that refused them is fixed, and this
    probe is how that state is explained instead of guessed at.
    """

    error_code = str(recovery_error_code or "").strip()
    if not error_code:
        raise ValueError("recovery_error_code is required")

    state = await db.get(ExecutionState, execution_id)
    if state is None:
        return {"claimable": False, "blockers": ["execution_not_found"]}

    error_info = state.error_info if isinstance(state.error_info, dict) else {}
    capsule = (
        error_info.get("runtime_resume_capsule")
        if isinstance(error_info.get("runtime_resume_capsule"), dict)
        else {}
    )
    decision = (
        capsule.get("recovery_decision")
        if isinstance(capsule.get("recovery_decision"), dict)
        else {}
    )

    blockers: list[str] = []
    if state.status != ExecutionStatus.INTERRUPTED:
        blockers.append("not_interrupted")
    if not _restart_recovery_recheck_disposition_predicate_value(state):
        blockers.append("disposition_not_recheckable")
    if not _restart_recovery_ownership_predicate_value(state, error_code):
        blockers.append("not_restart_owned")
    if state.updated_at is not None and state.updated_at >= eligible_before:
        blockers.append("updated_after_cutoff")
    lease_owner = getattr(state, "lease_owner", None)
    lease_expires_at = getattr(state, "lease_expires_at", None)
    if lease_owner and lease_expires_at is not None and lease_expires_at > eligible_before:
        blockers.append("lease_held")

    return {
        "claimable": not blockers,
        "blockers": blockers,
        "status": str(getattr(state.status, "value", state.status)),
        "recovery_disposition": str(
            getattr(state.recovery_disposition, "value", state.recovery_disposition)
        ),
        "recovery_reason": str(decision.get("reason") or "") or None,
        "recovery_source": error_info.get("recovery_source"),
        "created_at": state.created_at.isoformat() if state.created_at else None,
        "updated_at": state.updated_at.isoformat() if state.updated_at else None,
        "session_id": str(state.session_id) if state.session_id else None,
    }


def _restart_recovery_recheck_disposition_predicate_value(state: ExecutionState) -> bool:
    """Python mirror of the recheck disposition predicate for one loaded row."""

    disposition = state.recovery_disposition
    if disposition == ExecutionRecoveryDisposition.HOLD_UNRESOLVED_TOOL:
        return True
    if disposition != ExecutionRecoveryDisposition.VERIFICATION_REQUIRED:
        return False
    error_info = state.error_info if isinstance(state.error_info, dict) else {}
    capsule = (
        error_info.get("runtime_resume_capsule")
        if isinstance(error_info.get("runtime_resume_capsule"), dict)
        else {}
    )
    decision = (
        capsule.get("recovery_decision")
        if isinstance(capsule.get("recovery_decision"), dict)
        else {}
    )
    reason = str(decision.get("reason") or "").strip()
    return reason == "journal_scan_page_pending" or reason.startswith(
        "restart_journal_tail_"
    )


def _restart_recovery_ownership_predicate_value(
    state: ExecutionState, error_code: str
) -> bool:
    """Python mirror of the restart ownership predicate for one loaded row."""

    error_info = state.error_info if isinstance(state.error_info, dict) else {}
    if str(error_info.get("code") or "") == error_code:
        return True
    if str(error_info.get("recovery_source") or "") == "shutdown_interrupted_resume":
        return True
    return str(error_info.get(RESUME_INTENT_KEY) or "") == RESUME_INTENT_BACKEND_LIFECYCLE


async def _release_recovery_session_slot(
    db: AsyncSession,
    *,
    execution_id: UUID,
    lease_owner: str,
    process_generation: str,
    slot_receipt: Any | None,
    now: datetime,
) -> bool:
    scope_result = await db.execute(
        select(
            ExecutionState.user_id,
            ExecutionState.session_id,
            ExecutionState.ai_instance_id,
        ).where(ExecutionState.execution_id == execution_id)
    )
    scope_row = scope_result.one_or_none()
    if scope_row is None:
        return False
    user_id, session_id, ai_instance_id = scope_row
    if session_id is None:
        return slot_receipt is None


    if not isinstance(slot_receipt, SessionRunnableSlotReceipt):
        return False
    expected_identity = (
        UUID(str(user_id)),
        UUID(str(session_id)),
        UUID(str(ai_instance_id)),
        UUID(str(execution_id)),
        str(lease_owner),
        str(process_generation),
    )
    observed_identity = (
        slot_receipt.user_id,
        slot_receipt.session_id,
        slot_receipt.ai_instance_id,
        slot_receipt.execution_id,
        slot_receipt.lease_owner,
        slot_receipt.process_generation,
    )
    if observed_identity != expected_identity:
        return False
    return await release_session_runnable_slot(
        db,
        user_id=slot_receipt.user_id,
        session_id=slot_receipt.session_id,
        ai_instance_id=slot_receipt.ai_instance_id,
        execution_id=slot_receipt.execution_id,
        lease_owner=slot_receipt.lease_owner,
        process_generation=slot_receipt.process_generation,
        owner_epoch=slot_receipt.owner_epoch,
        now=now,
    )


async def claim_expired_execution_for_recovery(
    db: AsyncSession,
    *,
    execution_id: UUID,
    lease_owner: str,
    process_generation: str,
    lease_ttl_seconds: int,
    now: datetime | None = None,
) -> ExecutionState | None:
    """Atomically transfer an expired execution and its session epoch to recovery."""

    owner, generation = normalize_lease_identity(
        lease_owner=lease_owner,
        process_generation=process_generation,
    )
    now_ts = now or datetime.now(UTC)

    class _RecoveryClaimDenied(Exception):
        pass

    try:

        await serialize_sqlite_session_runnable_claim(db)
        async with db.begin_nested():
            scope_result = await db.execute(
                select(
                    ExecutionState.user_id,
                    ExecutionState.session_id,
                    ExecutionState.ai_instance_id,
                    ExecutionState.lease_owner,
                    ExecutionState.process_generation,
                ).where(
                    ExecutionState.execution_id == execution_id,
                    ExecutionState.status == ExecutionStatus.RUNNING,
                    ExecutionState.lease_owner.is_not(None),
                    ExecutionState.process_generation.is_not(None),
                    ExecutionState.process_generation != generation,
                    ExecutionState.lease_expires_at.is_not(None),
                    ExecutionState.lease_expires_at <= now_ts,
                    ExecutionState.recovery_disposition.is_(None),
                )
            )
            scope_row = scope_result.one_or_none()
            if scope_row is None:
                return None
            (
                user_id,
                session_id,
                ai_instance_id,
                expected_owner,
                expected_generation,
            ) = scope_row

            slot_receipt = None
            if session_id is not None:
                slot_receipt = await transfer_owned_session_runnable_slot(
                    db,
                    user_id=UUID(str(user_id)),
                    session_id=UUID(str(session_id)),
                    ai_instance_id=UUID(str(ai_instance_id)),
                    execution_id=execution_id,
                    expected_lease_owner=str(expected_owner),
                    expected_process_generation=str(expected_generation),
                    next_lease_owner=owner,
                    next_process_generation=generation,
                    now=now_ts,
                    # Recovery is a periodic reconciliation pass. A live owner
                    # may briefly hold its slot while renewing; waiting here
                    # serializes the whole fleet-wide scan behind that row.
                    # Skip and retry on the next pass instead.
                    skip_locked=True,
                )
                if slot_receipt is None:
                    return None

            result = await db.execute(
                update(ExecutionState)
                .where(
                    ExecutionState.execution_id == execution_id,
                    ExecutionState.user_id == user_id,
                    ExecutionState.session_id == session_id,
                    ExecutionState.ai_instance_id == ai_instance_id,
                    ExecutionState.status == ExecutionStatus.RUNNING,
                    ExecutionState.lease_owner == expected_owner,
                    ExecutionState.process_generation == expected_generation,
                    ExecutionState.process_generation != generation,
                    ExecutionState.lease_expires_at.is_not(None),
                    ExecutionState.lease_expires_at <= now_ts,
                    ExecutionState.recovery_disposition.is_(None),
                )
                .values(
                    lease_owner=owner,
                    process_generation=generation,
                    lease_expires_at=now_ts
                    + timedelta(seconds=max(1, int(lease_ttl_seconds))),
                    recovery_disposition=ExecutionRecoveryDisposition.CLAIMED,
                    updated_at=now_ts,
                )
                .execution_options(synchronize_session=False)
            )
            if result.rowcount != 1:
                raise _RecoveryClaimDenied
            state = await get_execution_state_after_atomic_mutation(
                db,
                execution_id=execution_id,
            )
            if state is None:
                raise _RecoveryClaimDenied
            if slot_receipt is not None:
                setattr(state, "_session_runnable_slot_receipt", slot_receipt)
            return state
    except _RecoveryClaimDenied:
        return None


async def claim_restart_recovery_hold_for_recheck(
    db: AsyncSession,
    *,
    execution_id: UUID,
    lease_owner: str,
    process_generation: str,
    lease_ttl_seconds: int,
    recovery_error_code: str,
    eligible_before: datetime,
    now: datetime | None = None,
) -> ExecutionState | None:
    """Claim a restart-owned HOLD and its vacant session slot atomically."""

    owner, generation = normalize_lease_identity(
        lease_owner=lease_owner,
        process_generation=process_generation,
    )
    error_code = str(recovery_error_code or "").strip()
    if not error_code:
        raise ValueError("recovery_error_code is required")
    now_ts = now or datetime.now(UTC)

    class _RecoveryClaimDenied(Exception):
        pass

    try:

        await serialize_sqlite_session_runnable_claim(db)
        async with db.begin_nested():
            scope_result = await db.execute(
                select(
                    ExecutionState.user_id,
                    ExecutionState.session_id,
                    ExecutionState.ai_instance_id,
                ).where(
                    ExecutionState.execution_id == execution_id,
                    ExecutionState.status == ExecutionStatus.INTERRUPTED,
                    _restart_recovery_recheck_disposition_predicate(),
                    _restart_recovery_ownership_predicate(error_code),
                    ExecutionState.updated_at < eligible_before,
                    or_(
                        ExecutionState.lease_owner.is_(None),
                        ExecutionState.lease_expires_at.is_(None),
                        ExecutionState.lease_expires_at <= now_ts,
                    ),
                )
            )
            scope_row = scope_result.one_or_none()
            if scope_row is None:
                return None
            user_id, session_id, ai_instance_id = scope_row

            slot_receipt = None
            if session_id is not None:
                slot_receipt = await acquire_session_runnable_slot(
                    db,
                    user_id=UUID(str(user_id)),
                    session_id=UUID(str(session_id)),
                    ai_instance_id=UUID(str(ai_instance_id)),
                    execution_id=execution_id,
                    lease_owner=owner,
                    process_generation=generation,
                    now=now_ts,
                )
                if slot_receipt is None:
                    return None

            result = await db.execute(
                update(ExecutionState)
                .where(
                    ExecutionState.execution_id == execution_id,
                    ExecutionState.user_id == user_id,
                    ExecutionState.session_id == session_id,
                    ExecutionState.ai_instance_id == ai_instance_id,
                    ExecutionState.status == ExecutionStatus.INTERRUPTED,
                    _restart_recovery_recheck_disposition_predicate(),
                    _restart_recovery_ownership_predicate(error_code),
                    ExecutionState.updated_at < eligible_before,
                    or_(
                        ExecutionState.lease_owner.is_(None),
                        ExecutionState.lease_expires_at.is_(None),
                        ExecutionState.lease_expires_at <= now_ts,
                    ),
                )
                .values(
                    lease_owner=owner,
                    process_generation=generation,
                    lease_expires_at=now_ts
                    + timedelta(seconds=max(1, int(lease_ttl_seconds))),
                    recovery_disposition=ExecutionRecoveryDisposition.CLAIMED,
                    updated_at=now_ts,
                )
                .execution_options(synchronize_session=False)
            )
            if result.rowcount != 1:
                raise _RecoveryClaimDenied
            state = await get_execution_state_after_atomic_mutation(
                db,
                execution_id=execution_id,
            )
            if state is None:
                raise _RecoveryClaimDenied
            if slot_receipt is not None:
                setattr(state, "_session_runnable_slot_receipt", slot_receipt)
            return state
    except _RecoveryClaimDenied:
        return None


async def list_shutdown_interrupted_resume_candidates(
    db: AsyncSession,
    *,
    now: datetime | None = None,
    window_seconds: int,
    limit: int = 100,
) -> list[ExecutionState]:
    """Recently interrupted executions that no recovery pass has judged yet.

    Reason-level admission (backend-shutdown vs user cancel vs HITL) lives in
    ``startup_recovery`` — JSON reason filtering is not portable SQL, so this
    query only bounds by status, unclaimed disposition, and recency.
    """

    now_ts = now or datetime.now(UTC)
    window_start = now_ts - timedelta(seconds=max(1, int(window_seconds)))
    # Recency is a heuristic for rows that never declared intent, not the
    # contract. A backend closure stamps durable resume intent at interruption
    # time; that declaration is what admits the row, so a restart that takes
    # longer than the window (or a successor that comes up late) no longer
    # strands a correctly-interrupted streaming turn forever.
    result = await db.execute(
        select(ExecutionState)
        .where(
            ExecutionState.status == ExecutionStatus.INTERRUPTED,
            ExecutionState.recovery_disposition.is_(None),
            or_(
                ExecutionState.updated_at >= window_start,
                _resume_intent_declared(),
            ),
        )
        .order_by(ExecutionState.updated_at.desc())
        .limit(max(1, int(limit)))
    )
    return list(result.scalars().all())


async def claim_shutdown_interrupted_execution_for_resume(
    db: AsyncSession,
    *,
    execution_id: UUID,
    lease_owner: str,
    process_generation: str,
    lease_ttl_seconds: int,
    now: datetime | None = None,
) -> ExecutionState | None:
    """Claim a shutdown-interrupted source and its vacant session slot atomically."""

    owner, generation = normalize_lease_identity(
        lease_owner=lease_owner,
        process_generation=process_generation,
    )
    now_ts = now or datetime.now(UTC)

    class _RecoveryClaimDenied(Exception):
        pass

    try:

        await serialize_sqlite_session_runnable_claim(db)
        async with db.begin_nested():
            scope_result = await db.execute(
                select(
                    ExecutionState.user_id,
                    ExecutionState.session_id,
                    ExecutionState.ai_instance_id,
                ).where(
                    ExecutionState.execution_id == execution_id,
                    ExecutionState.status == ExecutionStatus.INTERRUPTED,
                    ExecutionState.recovery_disposition.is_(None),
                    or_(
                        ExecutionState.lease_owner.is_(None),
                        ExecutionState.lease_expires_at.is_(None),
                        ExecutionState.lease_expires_at <= now_ts,
                    ),
                )
            )
            scope_row = scope_result.one_or_none()
            if scope_row is None:
                return None
            user_id, session_id, ai_instance_id = scope_row

            slot_receipt = None
            if session_id is not None:
                slot_receipt = await acquire_session_runnable_slot(
                    db,
                    user_id=UUID(str(user_id)),
                    session_id=UUID(str(session_id)),
                    ai_instance_id=UUID(str(ai_instance_id)),
                    execution_id=execution_id,
                    lease_owner=owner,
                    process_generation=generation,
                    now=now_ts,
                )
                if slot_receipt is None:
                    return None

            result = await db.execute(
                update(ExecutionState)
                .where(
                    ExecutionState.execution_id == execution_id,
                    ExecutionState.user_id == user_id,
                    ExecutionState.session_id == session_id,
                    ExecutionState.ai_instance_id == ai_instance_id,
                    ExecutionState.status == ExecutionStatus.INTERRUPTED,
                    ExecutionState.recovery_disposition.is_(None),
                    or_(
                        ExecutionState.lease_owner.is_(None),
                        ExecutionState.lease_expires_at.is_(None),
                        ExecutionState.lease_expires_at <= now_ts,
                    ),
                )
                .values(
                    lease_owner=owner,
                    process_generation=generation,
                    lease_expires_at=now_ts
                    + timedelta(seconds=max(1, int(lease_ttl_seconds))),
                    recovery_disposition=ExecutionRecoveryDisposition.CLAIMED,
                    updated_at=now_ts,
                )
                .execution_options(synchronize_session=False)
            )
            if result.rowcount != 1:
                raise _RecoveryClaimDenied
            state = await get_execution_state_after_atomic_mutation(
                db,
                execution_id=execution_id,
            )
            if state is None:
                raise _RecoveryClaimDenied
            if slot_receipt is not None:
                setattr(state, "_session_runnable_slot_receipt", slot_receipt)
            return state
    except _RecoveryClaimDenied:
        return None


async def claim_managed_restart_caller_execution_for_resume(
    db: AsyncSession,
    *,
    execution_id: UUID,
    lease_owner: str,
    process_generation: str,
    lease_ttl_seconds: int,
    now: datetime | None = None,
) -> ExecutionState | None:
    """Claim the exact operation caller after successor completion.

    The durable managed-restart operation is the authority that the predecessor
    generation has ended, so the exact excluded caller may be fenced even before
    its ordinary lease TTL expires. Interrupted callers reuse the normal vacant-slot
    path; still-RUNNING callers transfer their exact predecessor slot epoch.
    """

    interrupted = await claim_shutdown_interrupted_execution_for_resume(
        db,
        execution_id=execution_id,
        lease_owner=lease_owner,
        process_generation=process_generation,
        lease_ttl_seconds=lease_ttl_seconds,
        now=now,
    )
    if interrupted is not None:
        return interrupted

    owner, generation = normalize_lease_identity(
        lease_owner=lease_owner,
        process_generation=process_generation,
    )
    now_ts = now or datetime.now(UTC)

    class _RecoveryClaimDenied(Exception):
        pass

    try:

        await serialize_sqlite_session_runnable_claim(db)
        async with db.begin_nested():
            scope_result = await db.execute(
                select(
                    ExecutionState.user_id,
                    ExecutionState.session_id,
                    ExecutionState.ai_instance_id,
                    ExecutionState.lease_owner,
                    ExecutionState.process_generation,
                ).where(
                    ExecutionState.execution_id == execution_id,
                    ExecutionState.status == ExecutionStatus.RUNNING,
                    ExecutionState.lease_owner.is_not(None),
                    ExecutionState.process_generation.is_not(None),
                    ExecutionState.process_generation != generation,
                    ExecutionState.recovery_disposition.is_(None),
                )
            )
            scope_row = scope_result.one_or_none()
            if scope_row is None:
                return None
            (
                user_id,
                session_id,
                ai_instance_id,
                expected_owner,
                expected_generation,
            ) = scope_row

            slot_receipt = None
            if session_id is not None:
                slot_receipt = await transfer_owned_session_runnable_slot(
                    db,
                    user_id=UUID(str(user_id)),
                    session_id=UUID(str(session_id)),
                    ai_instance_id=UUID(str(ai_instance_id)),
                    execution_id=execution_id,
                    expected_lease_owner=str(expected_owner),
                    expected_process_generation=str(expected_generation),
                    next_lease_owner=owner,
                    next_process_generation=generation,
                    now=now_ts,
                )
                if slot_receipt is None:
                    return None

            result = await db.execute(
                update(ExecutionState)
                .where(
                    ExecutionState.execution_id == execution_id,
                    ExecutionState.user_id == user_id,
                    ExecutionState.session_id == session_id,
                    ExecutionState.ai_instance_id == ai_instance_id,
                    ExecutionState.status == ExecutionStatus.RUNNING,
                    ExecutionState.lease_owner == expected_owner,
                    ExecutionState.process_generation == expected_generation,
                    ExecutionState.process_generation != generation,
                    ExecutionState.recovery_disposition.is_(None),
                )
                .values(
                    lease_owner=owner,
                    process_generation=generation,
                    lease_expires_at=now_ts
                    + timedelta(seconds=max(1, int(lease_ttl_seconds))),
                    recovery_disposition=ExecutionRecoveryDisposition.CLAIMED,
                    updated_at=now_ts,
                )
                .execution_options(synchronize_session=False)
            )
            if result.rowcount != 1:
                raise _RecoveryClaimDenied
            state = await get_execution_state_after_atomic_mutation(
                db,
                execution_id=execution_id,
            )
            if state is None:
                raise _RecoveryClaimDenied
            if slot_receipt is not None:
                setattr(state, "_session_runnable_slot_receipt", slot_receipt)
            return state
    except _RecoveryClaimDenied:
        return None


async def finalize_interrupted_execution_recovery(
    db: AsyncSession,
    *,
    execution_id: UUID,
    lease_owner: str,
    process_generation: str,
    recovery_disposition: str,
    error_info: dict[str, Any],
    slot_receipt: Any | None = None,
    now: datetime | None = None,
) -> bool:
    """Record an interrupted-source judgement and release the exact recovery epoch."""

    owner, generation = normalize_lease_identity(
        lease_owner=lease_owner,
        process_generation=process_generation,
    )
    disposition = str(recovery_disposition or "").strip()
    if not disposition or disposition == ExecutionRecoveryDisposition.CLAIMED:
        raise ValueError("terminal recovery_disposition is required")
    now_ts = now or datetime.now(UTC)

    class _RecoveryFinalizeDenied(Exception):
        pass

    try:
        async with db.begin_nested():
            if not await _release_recovery_session_slot(
                db,
                execution_id=execution_id,
                lease_owner=owner,
                process_generation=generation,
                slot_receipt=slot_receipt,
                now=now_ts,
            ):
                return False
            result = await db.execute(
                update(ExecutionState)
                .where(
                    ExecutionState.execution_id == execution_id,
                    ExecutionState.status == ExecutionStatus.INTERRUPTED,
                    ExecutionState.lease_owner == owner,
                    ExecutionState.process_generation == generation,
                    ExecutionState.recovery_disposition
                    == ExecutionRecoveryDisposition.CLAIMED,
                )
                .values(
                    updated_at=now_ts,
                    error_info=dict(error_info or {}),
                    recovery_disposition=disposition,
                    lease_owner=None,
                    process_generation=None,
                    lease_expires_at=None,
                )
                .execution_options(synchronize_session=False)
            )
            if result.rowcount != 1:
                raise _RecoveryFinalizeDenied
            return True
    except _RecoveryFinalizeDenied:
        return False


async def park_claimed_execution_for_recursion_hitl(
    db: AsyncSession,
    *,
    execution_id: UUID,
    lease_owner: str,
    process_generation: str,
    error_info: dict[str, Any],
    slot_receipt: Any | None = None,
    now: datetime | None = None,
) -> bool:
    """Park a claimed RUNNING source and release the exact recovery epoch."""

    owner, generation = normalize_lease_identity(
        lease_owner=lease_owner,
        process_generation=process_generation,
    )
    now_ts = now or datetime.now(UTC)

    class _RecoveryParkDenied(Exception):
        pass

    try:
        async with db.begin_nested():
            if not await _release_recovery_session_slot(
                db,
                execution_id=execution_id,
                lease_owner=owner,
                process_generation=generation,
                slot_receipt=slot_receipt,
                now=now_ts,
            ):
                return False
            result = await db.execute(
                update(ExecutionState)
                .where(
                    ExecutionState.execution_id == execution_id,
                    ExecutionState.status == ExecutionStatus.RUNNING,
                    ExecutionState.lease_owner == owner,
                    ExecutionState.process_generation == generation,
                    ExecutionState.recovery_disposition
                    == ExecutionRecoveryDisposition.CLAIMED,
                )
                .values(
                    status=ExecutionStatus.INTERRUPTED,
                    completed_at=now_ts,
                    updated_at=now_ts,
                    error_info=dict(error_info or {}),
                    recovery_disposition=(
                        ExecutionRecoveryDisposition.RECURSION_HITL_PARKED
                    ),
                    lease_owner=None,
                    process_generation=None,
                    lease_expires_at=None,
                )
                .execution_options(synchronize_session=False)
            )
            if result.rowcount != 1:
                raise _RecoveryParkDenied
            return True
    except _RecoveryParkDenied:
        return False


async def terminalize_claimed_execution_for_recovery(
    db: AsyncSession,
    *,
    execution_id: UUID,
    lease_owner: str,
    process_generation: str,
    recovery_disposition: str,
    error_info: dict[str, Any],
    slot_receipt: Any | None = None,
    now: datetime | None = None,
) -> bool:
    """Persist interrupted truth and release only the exact recovery epoch."""

    owner, generation = normalize_lease_identity(
        lease_owner=lease_owner,
        process_generation=process_generation,
    )
    disposition = str(recovery_disposition or "").strip()
    if not disposition or disposition == ExecutionRecoveryDisposition.CLAIMED:
        raise ValueError("terminal recovery_disposition is required")
    now_ts = now or datetime.now(UTC)

    class _RecoveryTerminalDenied(Exception):
        pass

    try:
        async with db.begin_nested():
            if not await _release_recovery_session_slot(
                db,
                execution_id=execution_id,
                lease_owner=owner,
                process_generation=generation,
                slot_receipt=slot_receipt,
                now=now_ts,
            ):
                return False
            result = await db.execute(
                update(ExecutionState)
                .where(
                    ExecutionState.execution_id == execution_id,
                    ExecutionState.status == ExecutionStatus.RUNNING,
                    ExecutionState.lease_owner == owner,
                    ExecutionState.process_generation == generation,
                    ExecutionState.recovery_disposition
                    == ExecutionRecoveryDisposition.CLAIMED,
                )
                .values(
                    status=ExecutionStatus.INTERRUPTED,
                    completed_at=now_ts,
                    updated_at=now_ts,
                    error_info=dict(error_info or {}),
                    recovery_disposition=disposition,
                    lease_owner=None,
                    process_generation=None,
                    lease_expires_at=None,
                )
                .execution_options(synchronize_session=False)
            )
            if result.rowcount != 1:
                raise _RecoveryTerminalDenied

            terminal_hitl_cleanup.queue_terminal_hitl_cleanup(db, [execution_id])
            return True
    except _RecoveryTerminalDenied:
        return False
