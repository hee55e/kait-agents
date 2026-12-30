"""Conservative production reconciliation for runnable-slot rollout quarantine.

The runnable-slot migration deliberately leaves the global control row in
``hold`` whenever it cannot prove legacy RUNNING ownership.  This module owns
the one-time, evidence-preserving path out of that state.  It does not guess:

* the singleton control row is locked before any decision;
* only ``legacy_single_owner_unverified`` conflicts are eligible for automatic
  reconciliation;
* the exact legacy lease must be expired and its process must be demonstrably
  gone or foreign to the reconciler;
* terminal journal facts are appended before the ExecutionState projection is
  changed; and
* ``enforcing`` is published only after a final in-transaction audit observes
  zero unresolved conflicts, zero quarantined slots, and zero structurally
  invalid session-bound RUNNING rows.

``reconcile_session_runnable_slot_rollout`` participates in the caller's
transaction.  ``run_session_runnable_slot_reconciliation`` is the safer
operator entry point: it owns commit/rollback and makes dry-run the default.
"""

from __future__ import annotations

import hashlib
import json
import socket
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.execution_state import (
    ExecutionRecoveryDisposition,
    ExecutionState,
    ExecutionStatus,
)
from kait_os_main.db_models.session_runnable_slot import (
    SessionRunnableSingleflightControl,
    SessionRunnableSlot,
    SessionRunnableSlotConflict,
)
from kait_os_main.services.execution.pipeline_interrupted_contract import TERMINAL_EXECUTION_STATUSES
from kait_os_main.services.execution.process_identity import ExecutionProcessIdentity
from kait_os_main.services.execution.session_runnable_slot import (
    SESSION_RUNNABLE_CONTROL_MODE_ENFORCING,
    SESSION_RUNNABLE_CONTROL_MODE_HOLD,
    SESSION_RUNNABLE_CONTROL_SINGLETON_ID,
    SESSION_RUNNABLE_SLOT_STATE_OWNED,
    SESSION_RUNNABLE_SLOT_STATE_QUARANTINED,
    SESSION_RUNNABLE_SLOT_STATE_VACANT,
    serialize_sqlite_session_runnable_claim,
)

ROLLOUT_RECONCILIATION_SOURCE = "session_runnable_rollout"
ROLLOUT_RECONCILIATION_REASON = "session_runnable_legacy_owner_retired"
ROLLOUT_RECONCILIATION_ERROR_CODE = (
    "SESSION_RUNNABLE_SLOT_LEGACY_OWNER_RECONCILED"
)
ROLLOUT_RECONCILIATION_SCHEMA_VERSION = 1

_SUPPORTED_DIALECTS = frozenset({"postgresql", "postgres", "sqlite"})
_SUPPORTED_ROLLOUT_SOURCE_REVISIONS = frozenset(
    {
        "20260820_add_session_runnable_slots",
        "sqlite_create_all_session_runnable_bootstrap_20260820",
    }
)

LocalProcessExists = Callable[[int], bool | None]
SessionFactory = Callable[[], Any]
ScopeKey = tuple[str, str, str]


@dataclass(frozen=True, slots=True)
class LegacyOwnerRetirementAssessment:
    """Fail-closed liveness decision for one legacy RUNNING lease."""

    eligible: bool
    blocker_code: str | None
    blocker_message: str | None
    evidence: dict[str, Any] | None


@dataclass(frozen=True, slots=True)
class _ResolutionCandidate:
    conflict: SessionRunnableSlotConflict
    slot: SessionRunnableSlot
    state: ExecutionState
    action: str
    retirement_evidence: dict[str, Any]


class _FinalAuditBlockedError(RuntimeError):
    def __init__(self, audit: dict[str, Any]) -> None:
        super().__init__("session runnable rollout final audit blocked enforcement")
        self.audit = audit


def _text(value: Any) -> str:
    return str(value or "").strip()


def _uuid_text(value: Any) -> str | None:
    try:
        return str(UUID(str(value)))
    except (AttributeError, TypeError, ValueError):
        return None


def _aware_utc(value: Any) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _iso(value: Any) -> str | None:
    normalized = _aware_utc(value)
    return normalized.isoformat() if normalized is not None else None


def _scope_key(value: Any) -> ScopeKey | None:
    user_id = _uuid_text(getattr(value, "user_id", None))
    session_id = _uuid_text(getattr(value, "session_id", None))
    ai_instance_id = _uuid_text(getattr(value, "ai_instance_id", None))
    if not user_id or not session_id or not ai_instance_id:
        return None
    return user_id, session_id, ai_instance_id


def _parse_lease_owner(value: Any) -> tuple[str, str, int] | None:
    """Parse the canonical ``component:host:pid`` identity from the right."""

    owner = _text(value)
    try:
        component, host, pid_text = owner.rsplit(":", 2)
        pid = int(pid_text)
    except (TypeError, ValueError):
        return None
    component = component.strip()
    host = host.strip()
    if not component or not host or pid <= 0:
        return None
    return component, host, pid


def _default_local_process_exists(pid: int) -> bool | None:
    """Return local PID presence, or ``None`` when it cannot be established."""

    try:
        import psutil  # type: ignore
    except Exception:
        return None
    try:
        return bool(psutil.pid_exists(int(pid)))
    except Exception:
        return None


def assess_legacy_owner_retirement(
    state: Any,
    *,
    process_identity: ExecutionProcessIdentity,
    now: datetime | None = None,
    local_process_exists: LocalProcessExists | None = None,
    confirmed_gone_local_pids: Mapping[int, str] | None = None,
) -> LegacyOwnerRetirementAssessment:
    """Decide whether one exact legacy lease can be terminalized safely.

    An expired timestamp alone is insufficient.  The previous process
    generation must differ from the current process and one of these facts must
    also hold:

    * the canonical owner host is foreign;
    * the owner PID is the current PID but carries the superseded generation
      (local PID reuse after restart); or
    * a local presence probe, or explicit operator evidence, confirms that the
      old PID is absent.
    """

    if not isinstance(process_identity, ExecutionProcessIdentity):
        raise TypeError("process_identity must be an ExecutionProcessIdentity")
    now_ts = _aware_utc(now or datetime.now(UTC))
    if now_ts is None:  # pragma: no cover - datetime.now is always valid
        raise ValueError("now must be a datetime")

    execution_id = _uuid_text(getattr(state, "execution_id", None))
    if not execution_id:
        return LegacyOwnerRetirementAssessment(
            False,
            "invalid_execution_id",
            "legacy execution_id is not a UUID",
            None,
        )
    if _text(getattr(state, "status", None)).lower() != ExecutionStatus.RUNNING:
        return LegacyOwnerRetirementAssessment(
            False,
            "legacy_execution_not_running",
            "legacy reconciliation only terminalizes a current RUNNING row",
            None,
        )

    lease_owner = _text(getattr(state, "lease_owner", None))
    observed_generation = _uuid_text(getattr(state, "process_generation", None))
    current_generation = _uuid_text(process_identity.process_generation)
    lease_expires_at = _aware_utc(getattr(state, "lease_expires_at", None))
    if not lease_owner or not observed_generation or lease_expires_at is None:
        return LegacyOwnerRetirementAssessment(
            False,
            "legacy_lease_identity_incomplete",
            "legacy RUNNING row lacks a complete lease triplet",
            None,
        )
    if not current_generation:
        raise ValueError("process_identity.process_generation must be a UUID")
    if lease_expires_at > now_ts:
        return LegacyOwnerRetirementAssessment(
            False,
            "legacy_lease_not_expired",
            "legacy lease has not expired",
            None,
        )
    if observed_generation == current_generation:
        return LegacyOwnerRetirementAssessment(
            False,
            "legacy_owner_generation_is_current",
            "the legacy lease belongs to the current process generation",
            None,
        )

    parsed_owner = _parse_lease_owner(lease_owner)
    if parsed_owner is None:
        return LegacyOwnerRetirementAssessment(
            False,
            "legacy_lease_owner_unparseable",
            "lease_owner does not carry canonical component:host:pid evidence",
            None,
        )
    component, owner_host, owner_pid = parsed_owner
    current_host = _text(process_identity.host) or (
        socket.gethostname().strip() or "unknown-host"
    )
    evidence_basis: str | None = None
    evidence_source: str | None = None
    process_present: bool | None = None

    if owner_host.casefold() != current_host.casefold():
        evidence_basis = "foreign_host_and_process_generation"
        evidence_source = "lease_owner_identity"
    elif owner_pid == int(process_identity.pid):
        # The current process owns this PID with a different boot generation,
        # which proves that the observed process instance has been replaced.
        evidence_basis = "local_pid_reused_by_current_generation"
        evidence_source = "current_process_identity"
        process_present = True
    else:
        confirmed = {
            int(pid): _text(source)
            for pid, source in (confirmed_gone_local_pids or {}).items()
            if _text(source)
        }
        if owner_pid in confirmed:
            evidence_basis = "confirmed_local_process_absence"
            evidence_source = confirmed[owner_pid]
            process_present = False
        else:
            probe = local_process_exists or _default_local_process_exists
            try:
                process_present = probe(owner_pid)
            except Exception:
                process_present = None
            if process_present is False:
                evidence_basis = "local_process_absent"
                evidence_source = getattr(probe, "__name__", probe.__class__.__name__)
            elif process_present is True:
                return LegacyOwnerRetirementAssessment(
                    False,
                    "legacy_owner_process_still_alive",
                    "the local legacy owner PID is still present",
                    None,
                )
            else:
                return LegacyOwnerRetirementAssessment(
                    False,
                    "legacy_owner_process_presence_unverified",
                    "the local legacy owner PID could not be verified absent",
                    None,
                )

    evidence = {
        "schema_version": ROLLOUT_RECONCILIATION_SCHEMA_VERSION,
        "basis": evidence_basis,
        "source": evidence_source,
        "checked_at": now_ts.isoformat(),
        "lease_expired": True,
        "lease_expires_at": lease_expires_at.isoformat(),
        "observed_execution_id": execution_id,
        "observed_lease_owner": lease_owner,
        "observed_process_generation": observed_generation,
        "owner_component": component,
        "owner_host": owner_host,
        "owner_pid": owner_pid,
        "owner_process_present": process_present,
        "reconciler": {
            "lease_owner": process_identity.lease_owner,
            "host": current_host,
            "pid": int(process_identity.pid),
            "process_generation": current_generation,
        },
    }
    return LegacyOwnerRetirementAssessment(True, None, None, evidence)


def _blocker(
    code: str,
    message: str,
    *,
    conflict: Any | None = None,
    execution_id: Any | None = None,
    scope: ScopeKey | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"code": code, "message": message}
    conflict_id = _uuid_text(getattr(conflict, "conflict_id", None))
    if conflict_id:
        payload["conflict_id"] = conflict_id
    normalized_execution_id = _uuid_text(execution_id)
    if normalized_execution_id:
        payload["execution_id"] = normalized_execution_id
    if scope is not None:
        payload["scope"] = {
            "user_id": scope[0],
            "session_id": scope[1],
            "ai_instance_id": scope[2],
        }
    return payload


def _observed_identity_comparison(
    conflict: SessionRunnableSlotConflict,
    state: ExecutionState,
) -> tuple[bool, bool, dict[str, Any] | None]:
    rows = getattr(conflict, "observed_rows", None)
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], Mapping):
        return False, False, None
    observed = dict(rows[0])
    if _uuid_text(observed.get("execution_id")) != _uuid_text(state.execution_id):
        return False, False, observed
    if _text(observed.get("status")).lower() != ExecutionStatus.RUNNING:
        return False, False, observed
    if _text(observed.get("lease_owner")) != _text(state.lease_owner):
        return False, False, observed
    if _uuid_text(observed.get("process_generation")) != _uuid_text(
        state.process_generation
    ):
        return False, False, observed
    observed_expiry = observed.get("lease_expires_at")
    try:
        observed_expiry_dt = datetime.fromisoformat(str(observed_expiry))
    except (TypeError, ValueError):
        return False, False, observed
    expiry_unchanged = _aware_utc(observed_expiry_dt) == _aware_utc(
        state.lease_expires_at
    )
    return True, expiry_unchanged, observed


def _owned_slot_matches_running(
    slot: SessionRunnableSlot | None,
    state: ExecutionState,
) -> bool:
    if slot is None or _text(slot.state).lower() != SESSION_RUNNABLE_SLOT_STATE_OWNED:
        return False
    return (
        _uuid_text(slot.owner_execution_id) == _uuid_text(state.execution_id)
        and _text(slot.owner_lease_owner) == _text(state.lease_owner)
        and _uuid_text(slot.owner_process_generation)
        == _uuid_text(state.process_generation)
        and int(getattr(slot, "owner_epoch", 0) or 0) > 0
    )


def _audit_rows(
    *,
    unresolved_conflicts: list[SessionRunnableSlotConflict],
    slots: list[SessionRunnableSlot],
    running_states: list[ExecutionState],
    planned_terminal_execution_ids: set[str] | None = None,
) -> dict[str, Any]:
    planned = planned_terminal_execution_ids or set()
    slots_by_scope = {
        scope: slot for slot in slots if (scope := _scope_key(slot)) is not None
    }
    running_by_id = {
        execution_id: state
        for state in running_states
        if _text(getattr(state, "status", None)).lower() == ExecutionStatus.RUNNING
        and (execution_id := _uuid_text(state.execution_id)) is not None
    }
    invalid_running_ids: list[str] = []
    for execution_id, state in running_by_id.items():
        if execution_id in planned:
            continue
        slot = slots_by_scope.get(_scope_key(state))
        if not _owned_slot_matches_running(slot, state):
            invalid_running_ids.append(execution_id)

    invalid_owned_slot_execution_ids: list[str] = []
    for slot in slots:
        if _text(slot.state).lower() != SESSION_RUNNABLE_SLOT_STATE_OWNED:
            continue
        owner_execution_id = _uuid_text(slot.owner_execution_id)
        owner = running_by_id.get(owner_execution_id or "")
        if owner is None or not _owned_slot_matches_running(slot, owner):
            invalid_owned_slot_execution_ids.append(owner_execution_id or "invalid")

    quarantined_scopes = [
        _scope_key(slot)
        for slot in slots
        if _text(slot.state).lower() == SESSION_RUNNABLE_SLOT_STATE_QUARANTINED
    ]
    return {
        "unresolved_conflict_count": len(unresolved_conflicts),
        "quarantined_slot_count": len(quarantined_scopes),
        "quarantined_scopes": [
            {"user_id": scope[0], "session_id": scope[1], "ai_instance_id": scope[2]}
            for scope in quarantined_scopes
            if scope is not None
        ],
        "invalid_running_anomaly_count": len(invalid_running_ids),
        "invalid_running_execution_ids": sorted(invalid_running_ids),
        "invalid_owned_slot_count": len(invalid_owned_slot_execution_ids),
        "invalid_owned_slot_execution_ids": sorted(
            invalid_owned_slot_execution_ids
        ),
    }


def _audit_is_clean(audit: Mapping[str, Any]) -> bool:
    return all(
        int(audit.get(field, 0) or 0) == 0
        for field in (
            "unresolved_conflict_count",
            "quarantined_slot_count",
            "invalid_running_anomaly_count",
            "invalid_owned_slot_count",
        )
    )


def _plan_fingerprint(
    *,
    control: SessionRunnableSingleflightControl,
    candidates: list[_ResolutionCandidate],
) -> str:
    material = {
        "schema_version": ROLLOUT_RECONCILIATION_SCHEMA_VERSION,
        "control": {
            "mode": _text(control.mode),
            "migration_run_id": _uuid_text(control.migration_run_id),
            "source_revision": _text(control.source_revision) or None,
        },
        "candidates": [
            {
                "conflict_id": _uuid_text(candidate.conflict.conflict_id),
                "execution_id": _uuid_text(candidate.state.execution_id),
                "scope": _scope_key(candidate.state),
                "action": candidate.action,
                "status": _text(candidate.state.status).lower(),
                "lease_owner": _text(candidate.state.lease_owner),
                "process_generation": _uuid_text(candidate.state.process_generation),
                "lease_expires_at": _iso(candidate.state.lease_expires_at),
                "updated_at": _iso(candidate.state.updated_at),
                "evidence_basis": candidate.retirement_evidence.get("basis"),
            }
            for candidate in sorted(
                candidates,
                key=lambda value: _uuid_text(value.state.execution_id) or "",
            )
        ],
    }
    encoded = json.dumps(material, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    return hashlib.sha256(encoded).hexdigest()


async def _load_locked_rollout_rows(
    db: AsyncSession,
) -> tuple[
    list[SessionRunnableSlotConflict],
    list[SessionRunnableSlot],
    list[ExecutionState],
]:
    conflict_result = await db.execute(
        select(SessionRunnableSlotConflict)
        .where(SessionRunnableSlotConflict.resolution_state == "unresolved")
        .order_by(
            SessionRunnableSlotConflict.detected_at.asc(),
            SessionRunnableSlotConflict.conflict_id.asc(),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    slot_result = await db.execute(
        select(SessionRunnableSlot)
        .order_by(
            SessionRunnableSlot.user_id.asc(),
            SessionRunnableSlot.session_id.asc(),
            SessionRunnableSlot.ai_instance_id.asc(),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    unresolved_conflicts = list(conflict_result.scalars().all())
    observed_execution_ids = {
        execution_id
        for conflict in unresolved_conflicts
        for value in (
            conflict.observed_execution_ids
            if isinstance(conflict.observed_execution_ids, list)
            else []
        )
        if (execution_id := _uuid_text(value)) is not None
    }
    execution_predicates = [
        (
            (ExecutionState.status == ExecutionStatus.RUNNING)
            & ExecutionState.session_id.is_not(None)
        )
    ]
    if observed_execution_ids:
        execution_predicates.append(
            ExecutionState.execution_id.in_(
                [UUID(execution_id) for execution_id in observed_execution_ids]
            )
        )
    execution_result = await db.execute(
        select(ExecutionState)
        .where(or_(*execution_predicates))
        .order_by(
            ExecutionState.user_id.asc(),
            ExecutionState.session_id.asc(),
            ExecutionState.ai_instance_id.asc(),
            ExecutionState.execution_id.asc(),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return (
        unresolved_conflicts,
        list(slot_result.scalars().all()),
        list(execution_result.scalars().all()),
    )


def _build_candidates(
    *,
    control_migration_run_id: str,
    unresolved_conflicts: list[SessionRunnableSlotConflict],
    slots: list[SessionRunnableSlot],
    running_states: list[ExecutionState],
    process_identity: ExecutionProcessIdentity,
    now: datetime,
    local_process_exists: LocalProcessExists | None,
    confirmed_gone_local_pids: Mapping[int, str] | None,
) -> tuple[list[_ResolutionCandidate], list[dict[str, Any]]]:
    slots_by_scope = {
        scope: slot for slot in slots if (scope := _scope_key(slot)) is not None
    }
    states_by_id = {
        execution_id: state
        for state in running_states
        if (execution_id := _uuid_text(state.execution_id)) is not None
    }
    running_by_scope: dict[ScopeKey, list[ExecutionState]] = {}
    for state in running_states:
        if _text(state.status).lower() != ExecutionStatus.RUNNING:
            continue
        scope = _scope_key(state)
        if scope is not None:
            running_by_scope.setdefault(scope, []).append(state)

    candidates: list[_ResolutionCandidate] = []
    blockers: list[dict[str, Any]] = []
    seen_scopes: set[ScopeKey] = set()
    for conflict in unresolved_conflicts:
        scope = _scope_key(conflict)
        if scope is None:
            blockers.append(
                _blocker(
                    "conflict_scope_invalid",
                    "unresolved conflict has an invalid scope",
                    conflict=conflict,
                )
            )
            continue
        if scope in seen_scopes:
            blockers.append(
                _blocker(
                    "multiple_unresolved_conflicts_for_scope",
                    "scope has more than one unresolved evidence row",
                    conflict=conflict,
                    scope=scope,
                )
            )
            continue
        seen_scopes.add(scope)
        if _uuid_text(conflict.migration_run_id) != control_migration_run_id:
            blockers.append(
                _blocker(
                    "conflict_control_migration_run_mismatch",
                    "conflict evidence does not belong to the locked rollout control run",
                    conflict=conflict,
                    scope=scope,
                )
            )
            continue
        if _text(conflict.reason) != "legacy_single_owner_unverified":
            blockers.append(
                _blocker(
                    "unsupported_conflict_reason",
                    "automatic reconciliation refuses non-single-owner conflicts",
                    conflict=conflict,
                    scope=scope,
                )
            )
            continue
        if getattr(conflict, "resolution_evidence", None) is not None:
            blockers.append(
                _blocker(
                    "unresolved_conflict_already_has_resolution_evidence",
                    "existing resolution evidence is append-only and will not be overwritten",
                    conflict=conflict,
                    scope=scope,
                )
            )
            continue
        observed_ids = getattr(conflict, "observed_execution_ids", None)
        if not isinstance(observed_ids, list) or len(observed_ids) != 1:
            blockers.append(
                _blocker(
                    "single_owner_evidence_cardinality_invalid",
                    "single-owner conflict must preserve exactly one execution id",
                    conflict=conflict,
                    scope=scope,
                )
            )
            continue
        execution_id = _uuid_text(observed_ids[0])
        if not execution_id:
            blockers.append(
                _blocker(
                    "observed_execution_id_invalid",
                    "observed execution id is not a UUID",
                    conflict=conflict,
                    scope=scope,
                )
            )
            continue
        state = states_by_id.get(execution_id)
        if state is None or _scope_key(state) != scope:
            blockers.append(
                _blocker(
                    "observed_execution_missing_or_scope_changed",
                    "the exact observed execution is missing or no longer belongs to the scope",
                    conflict=conflict,
                    execution_id=execution_id,
                    scope=scope,
                )
            )
            continue
        slot = slots_by_scope.get(scope)
        if slot is None or _text(slot.state).lower() != SESSION_RUNNABLE_SLOT_STATE_QUARANTINED:
            blockers.append(
                _blocker(
                    "quarantined_slot_missing",
                    "unresolved conflict lacks its exact quarantined slot",
                    conflict=conflict,
                    execution_id=execution_id,
                    scope=scope,
                )
            )
            continue
        observed_rows = getattr(conflict, "observed_rows", None)
        if (
            not isinstance(observed_rows, list)
            or len(observed_rows) != 1
            or not isinstance(observed_rows[0], Mapping)
            or _uuid_text(observed_rows[0].get("execution_id")) != execution_id
            or _text(observed_rows[0].get("status")).lower()
            != ExecutionStatus.RUNNING
        ):
            blockers.append(
                _blocker(
                    "migration_observation_invalid",
                    "append-only migration observation is missing the exact RUNNING execution",
                    conflict=conflict,
                    execution_id=execution_id,
                    scope=scope,
                )
            )
            continue
        observed_before = dict(observed_rows[0])
        current_status = _text(state.status).lower()
        scope_running = running_by_scope.get(scope, [])

        if current_status in TERMINAL_EXECUTION_STATUSES:
            if scope_running:
                blockers.append(
                    _blocker(
                        "terminal_observation_has_new_running_owner",
                        "observed execution is terminal but the scope has a current RUNNING row",
                        conflict=conflict,
                        execution_id=execution_id,
                        scope=scope,
                    )
                )
                continue
            if (
                getattr(state, "completed_at", None) is None
                or any(
                    getattr(state, field, None) is not None
                    for field in (
                        "lease_owner",
                        "process_generation",
                        "lease_expires_at",
                    )
                )
            ):
                blockers.append(
                    _blocker(
                        "terminal_execution_projection_incomplete",
                        "terminal execution must have completed_at and a cleared lease triplet",
                        conflict=conflict,
                        execution_id=execution_id,
                        scope=scope,
                    )
                )
                continue
            candidates.append(
                _ResolutionCandidate(
                    conflict=conflict,
                    slot=slot,
                    state=state,
                    action="release_already_terminal",
                    retirement_evidence={
                        "schema_version": ROLLOUT_RECONCILIATION_SCHEMA_VERSION,
                        "basis": "already_terminal_no_running_owner",
                        "source": "durable_execution_state",
                        "checked_at": now.isoformat(),
                        "observed_before": observed_before,
                        "current_after": {
                            "execution_id": execution_id,
                            "status": current_status,
                            "completed_at": _iso(state.completed_at),
                            "updated_at": _iso(state.updated_at),
                            "lease_owner": None,
                            "process_generation": None,
                            "lease_expires_at": None,
                        },
                    },
                )
            )
            continue

        if current_status != ExecutionStatus.RUNNING or len(scope_running) != 1:
            blockers.append(
                _blocker(
                    "scope_running_cardinality_invalid",
                    "single-owner reconciliation requires its exact sole RUNNING row or a terminal row",
                    conflict=conflict,
                    execution_id=execution_id,
                    scope=scope,
                )
            )
            continue
        identity_matches, expiry_unchanged, _ = _observed_identity_comparison(
            conflict,
            state,
        )
        if not identity_matches:
            blockers.append(
                _blocker(
                    "migration_owner_identity_drifted",
                    "current lease owner/generation differs from the migration observation",
                    conflict=conflict,
                    execution_id=execution_id,
                    scope=scope,
                )
            )
            continue
        assessment = assess_legacy_owner_retirement(
            state,
            process_identity=process_identity,
            now=now,
            local_process_exists=local_process_exists,
            confirmed_gone_local_pids=confirmed_gone_local_pids,
        )
        if not assessment.eligible or assessment.evidence is None:
            blockers.append(
                _blocker(
                    assessment.blocker_code or "legacy_owner_retirement_unverified",
                    assessment.blocker_message
                    or "legacy owner retirement could not be verified",
                    conflict=conflict,
                    execution_id=execution_id,
                    scope=scope,
                )
            )
            continue
        if not expiry_unchanged and assessment.evidence.get("basis") not in {
            "local_process_absent",
            "confirmed_local_process_absence",
            "local_pid_reused_by_current_generation",
            "foreign_host_and_process_generation",
        }:
            blockers.append(
                _blocker(
                    "post_migration_renewal_requires_confirmed_process_absence",
                    "renewed legacy lease needs affirmative local process-retirement evidence",
                    conflict=conflict,
                    execution_id=execution_id,
                    scope=scope,
                )
            )
            continue
        retirement_evidence = dict(assessment.evidence)
        retirement_evidence.update(
            {
                "lease_expiry_drifted_after_migration": not expiry_unchanged,
                "observed_before": observed_before,
                "current_after": {
                    "execution_id": execution_id,
                    "status": current_status,
                    "lease_owner": _text(state.lease_owner),
                    "process_generation": _uuid_text(state.process_generation),
                    "lease_expires_at": _iso(state.lease_expires_at),
                    "updated_at": _iso(state.updated_at),
                },
            }
        )
        candidates.append(
            _ResolutionCandidate(
                conflict=conflict,
                slot=slot,
                state=state,
                action="terminalize_running",
                retirement_evidence=retirement_evidence,
            )
        )
    return candidates, blockers


async def _apply_candidate(
    db: AsyncSession,
    *,
    candidate: _ResolutionCandidate,
    process_identity: ExecutionProcessIdentity,
    resolution_owner: str,
    now: datetime,
) -> None:
    """Append durable facts, then mutate projection/conflict/slot in order."""

    from kait_os_main.services.execution.journal_writer import append_execution_event
    from kait_os_main.services.execution.state_transition_mutator import (
        mark_pipeline_interrupted_state,
    )
    from kait_os_main.services.execution.status_transition_service import (
        append_pipeline_interrupted_transition_journal_events,
        build_terminalized_lease_identity,
    )
    from kait_os_main.services.execution.terminal_hitl_cleanup import (
        queue_terminal_hitl_cleanup_for_state,
    )

    state = candidate.state
    conflict = candidate.conflict
    slot = candidate.slot
    execution_id = _uuid_text(state.execution_id)
    if execution_id is None:  # already validated in the plan
        raise RuntimeError("planned reconciliation execution id became invalid")

    conflict_id = _uuid_text(conflict.conflict_id)
    evidence_summary = {
        "conflict_id": conflict_id,
        "migration_run_id": _uuid_text(conflict.migration_run_id),
        "retirement_evidence": candidate.retirement_evidence,
    }
    journal_receipts: list[dict[str, Any]] = []

    async def _append_event(**kwargs: Any) -> Any:
        row = await append_execution_event(db, created_at=now, **kwargs)
        journal_receipts.append(
            {
                "journal_id": _uuid_text(getattr(row, "journal_id", None)),
                "seq": int(getattr(row, "seq", 0) or 0),
                "event_type": _text(getattr(row, "event_type", None)),
                "idempotency_key": _text(
                    getattr(row, "idempotency_key", None)
                )
                or None,
            }
        )
        return row

    previous_status = _text(state.status).lower()
    next_status = previous_status
    recovery_disposition = _text(state.recovery_disposition) or None
    if candidate.action == "terminalize_running":
        error_info = {
            "message": "Legacy RUNNING owner was terminalized during runnable-slot rollout reconciliation",
            "code": ROLLOUT_RECONCILIATION_ERROR_CODE,
            "reason": ROLLOUT_RECONCILIATION_REASON,
            "reason_category": "restart_recovery",
            "recoverable": False,
            "recovery_disposition": ExecutionRecoveryDisposition.VERIFICATION_REQUIRED,
            "session_runnable_slot_reconciliation": evidence_summary,
        }
        terminalized_lease = build_terminalized_lease_identity(
            execution_id=execution_id,
            lease_owner=state.lease_owner,
            process_generation=state.process_generation,
        )
        if terminalized_lease is None:
            raise RuntimeError("planned reconciliation lost its exact lease identity")

        # This helper is the existing journal-before-state owner.  Do not move
        # the state mutation above this await.
        await append_pipeline_interrupted_transition_journal_events(
            append_event=_append_event,
            execution_id=execution_id,
            source=ROLLOUT_RECONCILIATION_SOURCE,
            session_id=state.session_id,
            ai_instance_id=state.ai_instance_id,
            user_id=state.user_id,
            turn_id=None,
            previous_status=ExecutionStatus.RUNNING,
            desired_status=ExecutionStatus.INTERRUPTED,
            reason=ROLLOUT_RECONCILIATION_REASON,
            reason_category="restart_recovery",
            error_info=error_info,
            final_response=state.final_output,
            event_payload={"session_runnable_slot_reconciliation": evidence_summary},
            terminalized_lease=terminalized_lease,
        )

        mark_pipeline_interrupted_state(
            state,
            status=ExecutionStatus.INTERRUPTED,
            timestamp=now,
            error_info=error_info,
            final_response=state.final_output,
        )
        state.recovery_disposition = (
            ExecutionRecoveryDisposition.VERIFICATION_REQUIRED
        )
        state.lease_owner = None
        state.process_generation = None
        state.lease_expires_at = None
        queue_terminal_hitl_cleanup_for_state(db, state)
        next_status = ExecutionStatus.INTERRUPTED
        recovery_disposition = ExecutionRecoveryDisposition.VERIFICATION_REQUIRED
    elif candidate.action == "release_already_terminal":
        # No ExecutionState projection mutation is needed.  Append a durable
        # reconciliation fact before releasing the quarantine evidence row.
        await _append_event(
            execution_id=execution_id,
            event_type="session_runnable_slot_conflict_resolved",
            source=ROLLOUT_RECONCILIATION_SOURCE,
            session_id=state.session_id,
            ai_instance_id=state.ai_instance_id,
            user_id=state.user_id,
            turn_id=None,
            data={
                "status": previous_status,
                "reason": ROLLOUT_RECONCILIATION_REASON,
                "terminalized_before_reconciliation": True,
                "session_runnable_slot_reconciliation": evidence_summary,
            },
            idempotency_key=f"session_runnable_slot_conflict_resolved:{conflict_id}",
        )
    else:  # pragma: no cover - plan construction owns the action vocabulary
        raise RuntimeError(f"unsupported reconciliation action {candidate.action!r}")

    slot.state = SESSION_RUNNABLE_SLOT_STATE_VACANT
    slot.owner_execution_id = None
    slot.owner_lease_owner = None
    slot.owner_process_generation = None
    slot.claimed_at = None
    slot.released_at = now
    slot.updated_at = now

    # Preserve observed_execution_ids/observed_rows verbatim.  Resolution is a
    # fill-only addition to that append-only migration evidence.
    conflict.resolution_state = "resolved"
    conflict.resolved_at = now
    conflict.resolution_owner = resolution_owner
    conflict.resolution_evidence = {
        "schema_version": ROLLOUT_RECONCILIATION_SCHEMA_VERSION,
        "decision": candidate.action,
        "execution_id": execution_id,
        "previous_status": previous_status,
        "status": next_status,
        "recovery_disposition": recovery_disposition,
        "retirement_evidence": candidate.retirement_evidence,
        "reconciler": {
            "resolution_owner": resolution_owner,
            "lease_owner": process_identity.lease_owner,
            "process_generation": process_identity.process_generation,
        },
        "journal_receipts": journal_receipts,
        "observed_conflict_evidence_preserved": True,
        "resolved_at": now.isoformat(),
    }


async def reconcile_session_runnable_slot_rollout(
    db: AsyncSession,
    *,
    process_identity: ExecutionProcessIdentity,
    resolution_owner: str | None = None,
    dry_run: bool = True,
    now: datetime | None = None,
    local_process_exists: LocalProcessExists | None = None,
    confirmed_gone_local_pids: Mapping[int, str] | None = None,
    expected_plan_fingerprint: str | None = None,
) -> dict[str, Any]:
    """Audit or reconcile rollout quarantine inside the caller transaction.

    The function never commits.  On an apply success the report explicitly says
    ``commit_required=True``; on dry-run or any blocker it performs no semantic
    writes.  PostgreSQL decisions lock the singleton control row with
    ``FOR UPDATE``.  SQLite uses its existing writer-lane serializer first and
    is supported only so local/create-all databases can obey the same contract.
    """

    if not isinstance(process_identity, ExecutionProcessIdentity):
        raise TypeError("process_identity must be an ExecutionProcessIdentity")
    owner = _text(resolution_owner) or process_identity.lease_owner
    if not owner:
        raise ValueError("resolution_owner is required")
    if len(owner) > 255:
        raise ValueError("resolution_owner exceeds 255 characters")
    now_ts = _aware_utc(now or datetime.now(UTC))
    if now_ts is None:
        raise ValueError("now must be a datetime")

    dialect_name = _text(db.get_bind().dialect.name).lower()
    if dialect_name not in _SUPPORTED_DIALECTS:
        raise RuntimeError(
            f"session runnable rollout reconciliation unsupported for dialect {dialect_name!r}"
        )
    if dialect_name == "sqlite":
        await serialize_sqlite_session_runnable_claim(db)

    control_result = await db.execute(
        select(SessionRunnableSingleflightControl)
        .where(
            SessionRunnableSingleflightControl.singleton_id
            == SESSION_RUNNABLE_CONTROL_SINGLETON_ID
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    control = control_result.scalar_one_or_none()
    if control is None:
        return {
            "status": "blocked",
            "dry_run": bool(dry_run),
            "committed": False,
            "commit_required": False,
            "control_mode_before": None,
            "control_mode_after": None,
            "blockers": [
                _blocker(
                    "control_row_missing",
                    "singleton rollout control row is missing",
                )
            ],
            "planned_resolution_execution_ids": [],
            "resolved_execution_ids": [],
        }

    control_mode = _text(control.mode).lower()
    control_migration_run_id = _uuid_text(control.migration_run_id)
    source_revision = _text(control.source_revision) or None

    # Hot periodic recovery calls must not lock the entire ownership surface
    # once rollout has completed. The singleton row is the serialized SSOT; an
    # already-enforcing observation is therefore an immediate idempotent no-op.
    if control_mode == SESSION_RUNNABLE_CONTROL_MODE_ENFORCING:
        return {
            "status": "already_enforcing",
            "dry_run": bool(dry_run),
            "committed": False,
            "commit_required": False,
            "control_mode_before": control_mode,
            "control_mode_after": control_mode,
            "migration_run_id": control_migration_run_id,
            "source_revision": source_revision,
            "checked_at": now_ts.isoformat(),
            "resolution_owner": owner,
            "blockers": [],
            "planned_resolution_execution_ids": [],
            "resolved_execution_ids": [],
            "audit_before": {"status": "skipped_enforcing_fast_path"},
            "audit_after": {"status": "skipped_enforcing_fast_path"},
            "would_enable_enforcing": False,
            "enabled_enforcing": False,
            "plan_fingerprint": None,
            "retirement_evidence": {},
        }
    if control_mode != SESSION_RUNNABLE_CONTROL_MODE_HOLD:
        return {
            "status": "blocked",
            "dry_run": bool(dry_run),
            "committed": False,
            "commit_required": False,
            "control_mode_before": control_mode,
            "control_mode_after": control_mode,
            "migration_run_id": control_migration_run_id,
            "source_revision": source_revision,
            "checked_at": now_ts.isoformat(),
            "resolution_owner": owner,
            "blockers": [
                _blocker(
                    "unsupported_control_mode",
                    f"unsupported rollout control mode {control_mode!r}",
                )
            ],
            "planned_resolution_execution_ids": [],
            "resolved_execution_ids": [],
        }
    if (
        control_migration_run_id is None
        or source_revision not in _SUPPORTED_ROLLOUT_SOURCE_REVISIONS
    ):
        return {
            "status": "blocked",
            "dry_run": bool(dry_run),
            "committed": False,
            "commit_required": False,
            "control_mode_before": control_mode,
            "control_mode_after": control_mode,
            "migration_run_id": control_migration_run_id,
            "source_revision": source_revision,
            "checked_at": now_ts.isoformat(),
            "resolution_owner": owner,
            "blockers": [
                _blocker(
                    "unsupported_rollout_control_provenance",
                    "hold control lacks a supported migration run and source revision",
                )
            ],
            "planned_resolution_execution_ids": [],
            "resolved_execution_ids": [],
        }

    unresolved_conflicts, slots, running_states = await _load_locked_rollout_rows(db)
    base_audit = _audit_rows(
        unresolved_conflicts=unresolved_conflicts,
        slots=slots,
        running_states=running_states,
    )
    report: dict[str, Any] = {
        "status": "blocked",
        "dry_run": bool(dry_run),
        "committed": False,
        "commit_required": False,
        "control_mode_before": _text(control.mode).lower(),
        "control_mode_after": _text(control.mode).lower(),
        "migration_run_id": control_migration_run_id,
        "source_revision": source_revision,
        "checked_at": now_ts.isoformat(),
        "resolution_owner": owner,
        "blockers": [],
        "planned_resolution_execution_ids": [],
        "resolved_execution_ids": [],
        "audit_before": base_audit,
        "audit_after": dict(base_audit),
        "would_enable_enforcing": False,
        "enabled_enforcing": False,
        "plan_fingerprint": None,
        "retirement_evidence": {},
    }

    candidates, blockers = _build_candidates(
        control_migration_run_id=control_migration_run_id,
        unresolved_conflicts=unresolved_conflicts,
        slots=slots,
        running_states=running_states,
        process_identity=process_identity,
        now=now_ts,
        local_process_exists=local_process_exists,
        confirmed_gone_local_pids=confirmed_gone_local_pids,
    )
    planned_ids = {
        execution_id
        for candidate in candidates
        if (execution_id := _uuid_text(candidate.state.execution_id)) is not None
    }
    report["planned_resolution_execution_ids"] = sorted(planned_ids)
    report["retirement_evidence"] = {
        _uuid_text(candidate.state.execution_id): candidate.retirement_evidence
        for candidate in candidates
        if _uuid_text(candidate.state.execution_id) is not None
    }

    # Every quarantine must be owned by exactly one planned candidate.
    candidate_scopes = {_scope_key(candidate.slot) for candidate in candidates}
    for slot in slots:
        scope = _scope_key(slot)
        if (
            _text(slot.state).lower() == SESSION_RUNNABLE_SLOT_STATE_QUARANTINED
            and scope not in candidate_scopes
        ):
            blockers.append(
                _blocker(
                    "unplanned_quarantined_slot",
                    "quarantined slot has no safely resolvable single-owner conflict",
                    scope=scope,
                )
            )

    projected_audit = _audit_rows(
        unresolved_conflicts=[
            conflict
            for conflict in unresolved_conflicts
            if conflict not in {candidate.conflict for candidate in candidates}
        ],
        slots=[
            slot
            for slot in slots
            if not (
                _text(slot.state).lower() == SESSION_RUNNABLE_SLOT_STATE_QUARANTINED
                and _scope_key(slot) in candidate_scopes
            )
        ],
        running_states=running_states,
        planned_terminal_execution_ids=planned_ids,
    )
    # Structural anomalies not accounted for by this exact plan block global
    # enforcement even when every conflict itself looked resolvable.
    if int(projected_audit["invalid_running_anomaly_count"]) > 0:
        blockers.append(
            _blocker(
                "invalid_running_anomalies_remain",
                "session-bound RUNNING rows remain without an exact owned slot",
            )
        )
    if int(projected_audit["invalid_owned_slot_count"]) > 0:
        blockers.append(
            _blocker(
                "invalid_owned_slots_remain",
                "owned slots remain without an exact matching RUNNING lease",
            )
        )
    if int(projected_audit["unresolved_conflict_count"]) > 0:
        blockers.append(
            _blocker(
                "unresolved_conflicts_remain",
                "not every unresolved conflict has a conservative resolution plan",
            )
        )
    if int(projected_audit["quarantined_slot_count"]) > 0:
        blockers.append(
            _blocker(
                "quarantined_slots_remain",
                "not every quarantined slot has a conservative resolution plan",
            )
        )

    # Deduplicate repeated global blocker shapes while preserving detailed rows.
    seen_blockers: set[str] = set()
    report["blockers"] = []
    for blocker in blockers:
        fingerprint = json.dumps(blocker, sort_keys=True, separators=(",", ":"))
        if fingerprint in seen_blockers:
            continue
        seen_blockers.add(fingerprint)
        report["blockers"].append(blocker)

    plan_fingerprint = _plan_fingerprint(control=control, candidates=candidates)
    report["plan_fingerprint"] = plan_fingerprint
    report["projected_audit_after"] = projected_audit
    if expected_plan_fingerprint is not None and _text(expected_plan_fingerprint) != plan_fingerprint:
        report["blockers"].append(
            _blocker(
                "plan_fingerprint_mismatch",
                "live reconciliation plan differs from the acknowledged dry-run",
            )
        )
    if report["blockers"]:
        return report

    report["would_enable_enforcing"] = True
    if dry_run:
        report["status"] = "ready"
        return report

    try:
        async with db.begin_nested():
            for candidate in candidates:
                await _apply_candidate(
                    db,
                    candidate=candidate,
                    process_identity=process_identity,
                    resolution_owner=owner,
                    now=now_ts,
                )
            await db.flush()

            final_conflicts, final_slots, final_running = (
                await _load_locked_rollout_rows(db)
            )
            final_audit = _audit_rows(
                unresolved_conflicts=final_conflicts,
                slots=final_slots,
                running_states=final_running,
            )
            if not _audit_is_clean(final_audit):
                raise _FinalAuditBlockedError(final_audit)

            control.mode = SESSION_RUNNABLE_CONTROL_MODE_ENFORCING
            control.reconciled_at = now_ts
            control.updated_at = now_ts
            await db.flush()
    except _FinalAuditBlockedError as exc:
        report["audit_after"] = exc.audit
        report["blockers"].append(
            _blocker(
                "final_in_transaction_audit_failed",
                "post-resolution audit refused the enforcing transition",
            )
        )
        return report

    report.update(
        {
            "status": "applied_pending_commit",
            "commit_required": True,
            "control_mode_after": SESSION_RUNNABLE_CONTROL_MODE_ENFORCING,
            "audit_after": {
                "unresolved_conflict_count": 0,
                "quarantined_slot_count": 0,
                "quarantined_scopes": [],
                "invalid_running_anomaly_count": 0,
                "invalid_running_execution_ids": [],
                "invalid_owned_slot_count": 0,
                "invalid_owned_slot_execution_ids": [],
            },
            "resolved_execution_ids": sorted(planned_ids),
            "enabled_enforcing": True,
        }
    )
    return report


async def run_session_runnable_slot_reconciliation(
    session_factory: SessionFactory,
    *,
    process_identity: ExecutionProcessIdentity,
    resolution_owner: str | None = None,
    dry_run: bool = True,
    now: datetime | None = None,
    local_process_exists: LocalProcessExists | None = None,
    confirmed_gone_local_pids: Mapping[int, str] | None = None,
    expected_plan_fingerprint: str | None = None,
) -> dict[str, Any]:
    """Own transaction finality for one operator dry-run or apply pass."""

    async with session_factory() as db:
        report = await reconcile_session_runnable_slot_rollout(
            db,
            process_identity=process_identity,
            resolution_owner=resolution_owner,
            dry_run=dry_run,
            now=now,
            local_process_exists=local_process_exists,
            confirmed_gone_local_pids=confirmed_gone_local_pids,
            expected_plan_fingerprint=expected_plan_fingerprint,
        )
        if dry_run or report.get("status") != "applied_pending_commit":
            await db.rollback()
            report["committed"] = False
            report["commit_required"] = False
            return report
        await db.commit()
        report["status"] = "applied"
        report["committed"] = True
        report["commit_required"] = False
        return report


__all__ = [
    "LegacyOwnerRetirementAssessment",
    "ROLLOUT_RECONCILIATION_ERROR_CODE",
    "ROLLOUT_RECONCILIATION_REASON",
    "ROLLOUT_RECONCILIATION_SOURCE",
    "assess_legacy_owner_retirement",
    "reconcile_session_runnable_slot_rollout",
    "run_session_runnable_slot_reconciliation",
]
