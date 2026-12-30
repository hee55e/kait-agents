"""Session-scoped single-flight admission for automatic continuation executions.

Automatic continuations are durable facts, but they must not become concurrent
writers for the same user/session/AI tuple.  This owner stores admission state in
``ExecutionState.input_data.metadata`` so creation, crash recovery, queue retry,
and terminal draining share one durable contract without a schema migration.
"""

from __future__ import annotations

import asyncio

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from sqlalchemy import and_, or_, select, text, update
from sqlalchemy import inspect as sqlalchemy_inspect
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from kait_os_main.core.common.enums import ExecutionBackend
from kait_os_main.core.common.message_actor import get_actor_metadata
from kait_os_main.crud.execution import crud_execution_state
from kait_os_main.core.execution.backend_resolver import resolve_execution_backend
from kait_os_main.core.execution.delegation_events import (
    RESULT_DELIVERY_SURFACE_DIRECT_TOOL_RESULT,
    RESULT_DELIVERY_SURFACE_PARENT_WORKER_FACT,
    RESULT_DELIVERY_SURFACE_UNCHECKED_WORKER_PROJECTION,
    RESULT_DELIVERY_SYNC_TIMEOUT_PROMOTED_FROM,
    RESULT_DELIVERY_SYNC_TIMEOUT_PROMOTION_REASON,
    RESULT_DELIVERY_WAIT_TIMEOUT_AUTO_WAKE_KEY,
    apply_result_delivery_surface_transition,
    extract_result_delivery_metadata,
    normalize_result_delivery_surface,
)
from kait_os_main.core.execution.delegation_obligation import (
    apply_delegation_result_consumption_claim,
    apply_delegation_result_consumption_disposition,
    delegation_result_manually_consumed,
    delegation_tracking_enabled,
    extract_delegation_obligation_metadata,
    get_delegation_result_consumption_claim,
)
from kait_os_main.core.execution.session_continuation_contract import (
    ADMISSION_STATE_CANDIDATE,
    ADMISSION_STATE_DEFERRED,
    ADMISSION_STATE_RUNNABLE,
    ADMISSION_STATE_SUPPRESSED,
    QUEUE_STATE_ENQUEUE_CLAIMED,
    QUEUE_STATE_ENQUEUE_FAILED,
    QUEUE_STATE_ENQUEUED,
    QUEUE_STATE_NOT_ENQUEUED,
    SESSION_CONTINUATION_ADMISSION_METADATA_KEY,
    SESSION_CONTINUATION_ADMISSION_VERSION,
    deferred_execution_filter_expression,
    get_session_continuation_admission,
    runnable_execution_filter_expression,
    session_continuation_queue_state_expression,
    session_continuation_settled_enqueue_generation_expression,
    session_continuation_state_expression,
)
from kait_os_main.db_models.chat_session import ChatSession
from kait_os_main.db_models.cognitive_architecture import AIInstance
from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal
from kait_os_main.db_models.execution_state import ExecutionState, ExecutionStatus
from kait_os_main.services.execution.liveness_policy import (
    ACTIVE_EXECUTION_STATUSES,
    RUNNER_LEASE_TTL_SECONDS,
    explicit_stop_actor,
    is_explicit_user_stop,
)
from kait_os_main.services.execution.process_identity import get_process_generation
from kait_os_main.services.execution.shell_wake_settlement import obsolete_shell_wakes

logger = logging.getLogger(__name__)


# A committed publication claim protects the DB-to-queue I/O window for the
# same liveness margin used before another runner may be treated as lost.
SESSION_CONTINUATION_PUBLICATION_CLAIM_TTL_SECONDS = RUNNER_LEASE_TTL_SECONDS

PENDING_WORKER_WAKE_RESERVATION_METADATA_KEY = "pending_worker_wake_reservation"
PENDING_WORKER_WAKE_CLAIM_METADATA_KEY = "pending_worker_wake_claim"
PENDING_WORKER_WAKE_RESERVATION_VERSION = "kait.pending_worker_wake_reservation.v2"
PENDING_WORKER_WAKE_CLAIM_VERSION = "kait.pending_worker_wake_claim.v2"
PENDING_WORKER_WAKE_DISPOSITION_PARENT_STOPPED_BY_USER = "parent_stopped_by_user"
PENDING_WORKER_WAKE_DISPOSITION_RESULT_MANUALLY_CONSUMED = "result_manually_consumed"
WORKER_FACT_TERMINAL_PARENT_CONTINUATION_SOURCE = "worker_fact_terminal_parent_continuation"
WORKER_FACT_TERMINAL_PARENT_CONTINUATION_METADATA_KEY = "worker_fact_terminal_parent_continuation"
RESULT_CONSUMPTION_DISPOSITION_CREATION_SUPPRESSED = "creation_suppressed"
RESULT_CONSUMPTION_DISPOSITION_CONTINUATION_SUPPRESSED = "continuation_suppressed"
RESULT_CONSUMPTION_DISPOSITION_ALREADY_RUNNING = "already_running"
RESULT_CONSUMPTION_DISPOSITION_ALREADY_TERMINAL = "already_terminal"
RESULT_CONSUMPTION_DISPOSITION_NOT_APPLICABLE = "not_applicable"

PENDING_WORKER_WAKE_STATE_RESERVED = "reserved"
PENDING_WORKER_WAKE_STATE_CLAIMED = "claimed"
PENDING_WORKER_WAKE_STATE_SETTLED = "settled"

SYNC_WAIT_TIMEOUT_PROMOTION_PROMOTED = "promoted"
SYNC_WAIT_TIMEOUT_PROMOTION_ALREADY_TERMINAL = "already_terminal"
SYNC_WAIT_TIMEOUT_PROMOTION_INELIGIBLE = "ineligible"
SYNC_WAIT_TIMEOUT_PROMOTION_ERROR = "error"
# A Parent that is itself a delegated worker has no upward delegation link on
# its terminal-parent continuation, so promoting its child would strand the
# grandchild result (the Parent could end its own ticket on a partial answer).
_NESTED_PARENT_WORKER_SOURCES = frozenset({"agent_delegate_tool", "subagent_worker"})

SessionFactory = Callable[[], Any]
EnqueueExecution = Callable[[str], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class SessionContinuationAdmissionDecision:
    execution_id: UUID
    state: str
    should_enqueue: bool
    blocking_execution_id: UUID | None = None
    publication_claim_token: str | None = None
    publication_process_generation: str | None = None


@dataclass(frozen=True, slots=True)
class SessionContinuationPromotionDecision:
    promoted_execution_id: UUID | None
    suppressed_execution_ids: tuple[UUID, ...] = ()
    blocking_execution_id: UUID | None = None
    publication_claim_token: str | None = None
    publication_process_generation: str | None = None


class DelegationResultConsumptionClaimError(RuntimeError):
    """Fail-closed storage/arbitration error for terminal result consumption."""


@dataclass(frozen=True, slots=True)
class SyncWaitTimeoutPromotionDecision:
    """Outcome of promoting a timed-out sync (wait) ticket to worker_fact auto-wake.

    ``promoted``: the same ticket now delivers through parent ``worker_fact`` and
    wakes the Parent once. ``already_terminal``: the worker settled first; the
    caller must return the terminal result directly. ``ineligible``/``error``:
    nothing changed; the caller keeps the direct fetch-only contract.
    """

    outcome: str
    reason: str | None = None
    status: str | None = None
    idempotent: bool = False

    @property
    def wake_registered(self) -> bool:
        return self.outcome == SYNC_WAIT_TIMEOUT_PROMOTION_PROMOTED

    def as_metadata(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"outcome": self.outcome}
        if self.reason:
            payload["reason"] = self.reason
        if self.status:
            payload["status"] = self.status
        if self.idempotent:
            payload["idempotent"] = True
        return payload


def _coerce_uuid(value: Any) -> UUID | None:
    if value in (None, ""):
        return None
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (TypeError, ValueError):
        return None


def _coerce_text(value: Any) -> str | None:
    if value in (None, ""):
        return None
    normalized = str(value).strip()
    return normalized or None


def _utc_iso(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat()


def _coerce_utc_datetime(value: Any) -> datetime | None:
    normalized = _coerce_text(value)
    if normalized is None:
        return None
    try:
        parsed = datetime.fromisoformat(normalized.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _normalize_utc_now(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(UTC)
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _copy_input_data(input_data: Any) -> dict[str, Any]:
    copied = dict(input_data) if isinstance(input_data, dict) else {}
    metadata = copied.get("metadata")
    copied["metadata"] = dict(metadata) if isinstance(metadata, dict) else {}
    return copied


def mark_session_continuation_candidate(
    input_data: dict[str, Any],
    *,
    source: str,
) -> dict[str, Any]:
    """Return input data carrying the durable admission candidate marker."""

    copied = _copy_input_data(input_data)
    metadata = copied["metadata"]
    existing = metadata.get(SESSION_CONTINUATION_ADMISSION_METADATA_KEY)
    marker = dict(existing) if isinstance(existing, dict) else {}
    marker.setdefault("version", SESSION_CONTINUATION_ADMISSION_VERSION)
    marker.setdefault("state", ADMISSION_STATE_CANDIDATE)
    marker.setdefault(
        "source",
        _coerce_text(source) or _coerce_text(copied.get("source")) or "unknown",
    )
    marker.setdefault("queue_state", QUEUE_STATE_NOT_ENQUEUED)
    metadata[SESSION_CONTINUATION_ADMISSION_METADATA_KEY] = marker
    return copied


def get_pending_worker_wake_reservation(value: Any) -> dict[str, Any]:
    """Return the durable signed-worker wake reservation projection."""

    input_data = getattr(value, "input_data", value)
    if not isinstance(input_data, dict):
        return {}
    metadata = input_data.get("metadata")
    if not isinstance(metadata, dict):
        return {}
    marker = metadata.get(PENDING_WORKER_WAKE_RESERVATION_METADATA_KEY)
    return dict(marker) if isinstance(marker, dict) else {}


def _get_pending_worker_wake_claim(value: Any) -> dict[str, Any]:
    input_data = getattr(value, "input_data", value)
    if not isinstance(input_data, dict):
        return {}
    metadata = input_data.get("metadata")
    if not isinstance(metadata, dict):
        return {}
    marker = metadata.get(PENDING_WORKER_WAKE_CLAIM_METADATA_KEY)
    return dict(marker) if isinstance(marker, dict) else {}


def _set_pending_worker_wake_metadata(
    state: ExecutionState,
    *,
    key: str,
    marker: dict[str, Any],
    now: datetime,
) -> None:
    input_data = _copy_input_data(getattr(state, "input_data", None))
    input_data["metadata"][key] = dict(marker)
    state.input_data = input_data
    state.updated_at = now
    flag_modified(state, "input_data")


def _execution_turn_id(value: Any) -> str | None:
    input_data = getattr(value, "input_data", value)
    if not isinstance(input_data, dict):
        return None
    metadata = input_data.get("metadata")
    if not isinstance(metadata, dict):
        return None
    return _coerce_text(metadata.get("turn_id"))


def _is_goal_continuation(value: Any) -> bool:
    return _session_continuation_source(value) == "goal_continuation"


def _reservation_blocks_goal(marker: dict[str, Any]) -> bool:
    return marker.get("state") in {
        PENDING_WORKER_WAKE_STATE_RESERVED,
        PENDING_WORKER_WAKE_STATE_CLAIMED,
    }


async def _find_goal_blocking_pending_worker_wake(
    db: AsyncSession,
    *,
    user_id: UUID,
    session_id: UUID,
    ai_instance_id: UUID,
) -> ExecutionState | None:
    result = await db.execute(
        select(ExecutionState)
        .where(
            ExecutionState.user_id == user_id,
            ExecutionState.session_id == session_id,
            ExecutionState.ai_instance_id == ai_instance_id,
        )
        .order_by(ExecutionState.created_at.asc(), ExecutionState.execution_id.asc())
    )
    for row in result.scalars().all():
        if _reservation_blocks_goal(get_pending_worker_wake_reservation(row)):
            return row
    return None


async def install_pending_worker_wake_reservation(
    db: AsyncSession,
    *,
    state: ExecutionState,
    authority: dict[str, Any],
    verified_turn_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Install one signed wait using the completion receipt's verified turn."""

    from kait_os_main.core.common.terminal_finality import (
        validate_worker_wait_terminal_authority_receipt,
    )

    execution_id = _coerce_uuid(getattr(state, "execution_id", None))
    scope = _scope_identity(state)
    stored_turn_id = _execution_turn_id(state)
    turn_id = _coerce_text(verified_turn_id) or stored_turn_id
    if stored_turn_id is not None and stored_turn_id != turn_id:
        raise ValueError("pending worker wake reservation turn conflicts with verified completion")
    if execution_id is None or scope is None or turn_id is None:
        raise ValueError("pending worker wake reservation requires parent execution/scope/turn identity")
    validated = validate_worker_wait_terminal_authority_receipt(
        authority,
        execution_id=str(execution_id),
        turn_id=turn_id,
    )
    if validated is None:
        raise ValueError("pending worker wake reservation requires verified signed authority")
    user_id, session_id, ai_instance_id = scope
    now_ts = now or datetime.now(UTC)
    proposed_input_data = _copy_input_data(getattr(state, "input_data", None))
    await _lock_scope(
        db,
        user_id=user_id,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
    )
    state = await _reload_locked_state(
        db,
        state=state,
        execution_id=execution_id,
        proposed_input_data=proposed_input_data,
    )
    existing = get_pending_worker_wake_reservation(state)
    if existing:
        stable_fields = {
            "parent_execution_id": str(execution_id),
            "parent_turn_id": turn_id,
            "ticket_id": validated["ticket_id"],
            "tool_call_id": validated["tool_call_id"],
            "target_ai_id": validated["target_ai_id"],
            "authority_sha256": validated["authorization_sha256"],
        }
        if any(existing.get(key) != value for key, value in stable_fields.items()):
            raise RuntimeError("pending worker wake reservation conflicts with existing authority")
        return existing

    marker = {
        "version": PENDING_WORKER_WAKE_RESERVATION_VERSION,
        "state": PENDING_WORKER_WAKE_STATE_RESERVED,
        "parent_execution_id": str(execution_id),
        "parent_turn_id": turn_id,
        "user_id": str(user_id),
        "session_id": str(session_id),
        "ai_instance_id": str(ai_instance_id),
        "ticket_id": validated["ticket_id"],
        "tool_call_id": validated["tool_call_id"],
        "target_ai_id": validated["target_ai_id"],
        "continuation": validated["continuation"],
        "result_owner": validated["result_owner"],
        "authority_sha256": validated["authorization_sha256"],
        "reserved_at": _utc_iso(now_ts),
    }
    _set_pending_worker_wake_metadata(
        state,
        key=PENDING_WORKER_WAKE_RESERVATION_METADATA_KEY,
        marker=marker,
        now=now_ts,
    )
    await db.flush()
    return dict(marker)


async def claim_pending_worker_wake_reservation(
    db: AsyncSession,
    *,
    parent_state: ExecutionState,
    continuation_state: ExecutionState,
    worker_state: ExecutionState,
    worker_fact_data: dict[str, Any],
    now: datetime | None = None,
) -> dict[str, Any]:
    """Bind the exact worker-fact continuation to the signed parent reservation."""

    parent_execution_id = _coerce_uuid(getattr(parent_state, "execution_id", None))
    continuation_execution_id = _coerce_uuid(getattr(continuation_state, "execution_id", None))
    worker_execution_id = _coerce_uuid(getattr(worker_state, "execution_id", None))
    parent_scope = _scope_identity(parent_state)
    continuation_scope = _scope_identity(continuation_state)
    if (
        parent_execution_id is None
        or continuation_execution_id is None
        or worker_execution_id is None
        or parent_scope is None
        or continuation_scope != parent_scope
    ):
        raise ValueError("pending worker wake claim requires exact parent/continuation/worker identity")
    user_id, session_id, ai_instance_id = parent_scope
    now_ts = now or datetime.now(UTC)
    proposed_parent_input = _copy_input_data(getattr(parent_state, "input_data", None))
    await _lock_scope(
        db,
        user_id=user_id,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
    )
    parent_state = await _reload_locked_state(
        db,
        state=parent_state,
        execution_id=parent_execution_id,
        proposed_input_data=proposed_parent_input,
    )
    reservation = get_pending_worker_wake_reservation(parent_state)
    if not reservation:
        raise RuntimeError("matching pending worker wake reservation is missing")

    continuation_input = getattr(continuation_state, "input_data", None)
    continuation_metadata = (
        continuation_input.get("metadata") if isinstance(continuation_input, dict) else None
    )
    linkage = (
        continuation_metadata.get("worker_fact_terminal_parent_continuation")
        if isinstance(continuation_metadata, dict)
        else None
    )
    worker_input = getattr(worker_state, "input_data", None)
    worker_metadata = worker_input.get("metadata") if isinstance(worker_input, dict) else None
    delegation = worker_metadata.get("delegation") if isinstance(worker_metadata, dict) else None
    worker_ai_instance_id = _coerce_uuid(getattr(worker_state, "ai_instance_id", None))
    signed_target_ai_id = _coerce_uuid(reservation.get("target_ai_id"))
    expected_ticket = str(worker_execution_id)
    expected_tool_call = _coerce_text(reservation.get("tool_call_id"))
    exact_linkage = bool(
        isinstance(linkage, dict)
        and isinstance(delegation, dict)
        and _session_continuation_source(continuation_state)
        == "worker_fact_terminal_parent_continuation"
        and _coerce_text(worker_input.get("source") if isinstance(worker_input, dict) else None)
        == "agent_delegate_tool"
        and _coerce_uuid(getattr(worker_state, "user_id", None)) == user_id
        and worker_ai_instance_id is not None
        and signed_target_ai_id is not None
        and worker_ai_instance_id == signed_target_ai_id
        and reservation.get("state")
        in {PENDING_WORKER_WAKE_STATE_RESERVED, PENDING_WORKER_WAKE_STATE_CLAIMED}
        and reservation.get("parent_execution_id") == str(parent_execution_id)
        and reservation.get("ticket_id") == expected_ticket
        and _coerce_uuid(linkage.get("parent_execution_id")) == parent_execution_id
        and _coerce_uuid(linkage.get("worker_execution_id")) == worker_execution_id
        and _coerce_text(linkage.get("ticket_id")) == expected_ticket
        and _coerce_text(linkage.get("tool_call_id")) == expected_tool_call
        and _coerce_uuid(linkage.get("worker_ai_instance_id")) == signed_target_ai_id
        and _coerce_uuid(worker_fact_data.get("parent_execution_id")) == parent_execution_id
        and _coerce_uuid(worker_fact_data.get("worker_execution_id")) == worker_execution_id
        and _coerce_text(worker_fact_data.get("ticket_id")) == expected_ticket
        and _coerce_text(worker_fact_data.get("tool_call_id")) == expected_tool_call
        and _coerce_uuid(worker_fact_data.get("worker_ai_instance_id")) == signed_target_ai_id
        and _coerce_uuid(delegation.get("parent_execution_id")) == parent_execution_id
        and _coerce_uuid(delegation.get("parent_session_id")) == session_id
        and _coerce_uuid(delegation.get("caller_ai_id") or delegation.get("parent_ai_id"))
        == ai_instance_id
        and _coerce_uuid(delegation.get("target_ai_id")) == signed_target_ai_id
        and _coerce_text(delegation.get("parent_tool_call_id")) == expected_tool_call
    )
    if not exact_linkage:
        raise ValueError("pending worker wake claim linkage does not match signed authority")

    already_claimed_id = _coerce_uuid(reservation.get("claim_continuation_execution_id"))
    if reservation.get("state") == PENDING_WORKER_WAKE_STATE_CLAIMED:
        if already_claimed_id != continuation_execution_id:
            raise RuntimeError("pending worker wake reservation is claimed by another continuation")
        return {"claimed": True, "idempotent": True, "reservation": reservation}

    claim_marker = {
        "version": PENDING_WORKER_WAKE_CLAIM_VERSION,
        "parent_execution_id": str(parent_execution_id),
        "continuation_execution_id": str(continuation_execution_id),
        "worker_execution_id": str(worker_execution_id),
        "worker_ai_instance_id": str(signed_target_ai_id),
        "ticket_id": expected_ticket,
        "tool_call_id": expected_tool_call,
        "authority_sha256": reservation.get("authority_sha256"),
        "claimed_at": _utc_iso(now_ts),
    }
    reservation.update(
        {
            "state": PENDING_WORKER_WAKE_STATE_CLAIMED,
            "claim_continuation_execution_id": str(continuation_execution_id),
            "worker_execution_id": str(worker_execution_id),
            "worker_ai_instance_id": str(signed_target_ai_id),
            "claimed_at": _utc_iso(now_ts),
        }
    )
    _set_pending_worker_wake_metadata(
        parent_state,
        key=PENDING_WORKER_WAKE_RESERVATION_METADATA_KEY,
        marker=reservation,
        now=now_ts,
    )
    _set_pending_worker_wake_metadata(
        continuation_state,
        key=PENDING_WORKER_WAKE_CLAIM_METADATA_KEY,
        marker=claim_marker,
        now=now_ts,
    )
    await db.flush()
    return {"claimed": True, "idempotent": False, "reservation": dict(reservation)}


async def dispose_pending_worker_wake_reservation_for_explicit_stop(
    db: AsyncSession,
    *,
    parent_execution_id: Any,
    worker_execution_id: Any,
    worker_fact_data: dict[str, Any],
    reason: str = PENDING_WORKER_WAKE_DISPOSITION_PARENT_STOPPED_BY_USER,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Suppress one reserved wake only from exact durable explicit-stop evidence.

    The operation reloads the parent, worker, and worker_fact journal inside its
    own transaction boundary. A claimed continuation retains settlement
    ownership because queue cancellation is not atomic with this metadata row.
    """

    normalized_parent_id = _coerce_uuid(parent_execution_id)
    normalized_worker_id = _coerce_uuid(worker_execution_id)
    normalized_reason = _coerce_text(reason)
    if (
        normalized_parent_id is None
        or normalized_worker_id is None
        or normalized_reason != PENDING_WORKER_WAKE_DISPOSITION_PARENT_STOPPED_BY_USER
        or not isinstance(worker_fact_data, dict)
    ):
        raise ValueError("pending worker wake explicit-stop disposition requires exact identity and reason")

    parent_state = await db.get(ExecutionState, normalized_parent_id)
    if parent_state is None:
        raise RuntimeError("pending worker wake explicit-stop parent row is missing")
    scope = _scope_identity(parent_state)
    if scope is None:
        raise RuntimeError("pending worker wake explicit-stop parent scope is missing")
    user_id, session_id, ai_instance_id = scope
    await _lock_scope(
        db,
        user_id=user_id,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
    )
    with db.no_autoflush:
        parent_result = await db.execute(
            select(ExecutionState)
            .where(ExecutionState.execution_id == normalized_parent_id)
            .execution_options(populate_existing=True)
        )
        worker_result = await db.execute(
            select(ExecutionState)
            .where(ExecutionState.execution_id == normalized_worker_id)
            .execution_options(populate_existing=True)
        )
        journal_result = await db.execute(
            select(ExecutionEventJournal)
            .where(
                ExecutionEventJournal.execution_id == normalized_parent_id,
                ExecutionEventJournal.event_type == "worker_fact",
                ExecutionEventJournal.source == "delegation_worker_fact",
            )
            .order_by(ExecutionEventJournal.seq.asc())
        )
    parent_state = parent_result.scalar_one_or_none()
    worker_state = worker_result.scalar_one_or_none()
    if parent_state is None or worker_state is None:
        raise RuntimeError("pending worker wake explicit-stop authority row is missing")
    if not is_explicit_user_stop(getattr(parent_state, "error_info", None)):
        raise ValueError("pending worker wake disposition requires durable explicit user stop")

    reservation = get_pending_worker_wake_reservation(parent_state)
    if not reservation:
        return {"disposed": False, "reason": "pending_worker_wake_reservation_missing"}
    if reservation.get("state") == PENDING_WORKER_WAKE_STATE_CLAIMED:
        return {
            "disposed": False,
            "reason": "claimed_continuation_owns_pending_worker_wake_settlement",
            "reservation": reservation,
        }
    if reservation.get("state") == PENDING_WORKER_WAKE_STATE_SETTLED:
        if reservation.get("disposition_reason") != normalized_reason:
            raise RuntimeError("pending worker wake reservation already has another settlement owner")
        return {"disposed": True, "idempotent": True, "reservation": reservation}
    if reservation.get("state") != PENDING_WORKER_WAKE_STATE_RESERVED:
        raise RuntimeError("pending worker wake explicit-stop disposition requires reserved state")

    signed_target_ai_id = _coerce_uuid(reservation.get("target_ai_id"))
    worker_ai_instance_id = _coerce_uuid(getattr(worker_state, "ai_instance_id", None))
    worker_input = getattr(worker_state, "input_data", None)
    worker_metadata = worker_input.get("metadata") if isinstance(worker_input, dict) else None
    delegation = worker_metadata.get("delegation") if isinstance(worker_metadata, dict) else None
    expected_tool_call = _coerce_text(reservation.get("tool_call_id"))
    expected_ticket = str(normalized_worker_id)
    supplied_linkage = (
        _coerce_uuid(worker_fact_data.get("parent_execution_id")) == normalized_parent_id
        and _coerce_uuid(worker_fact_data.get("worker_execution_id")) == normalized_worker_id
        and _coerce_uuid(worker_fact_data.get("worker_ai_instance_id")) == signed_target_ai_id
        and _coerce_text(worker_fact_data.get("ticket_id")) == expected_ticket
        and _coerce_text(worker_fact_data.get("tool_call_id")) == expected_tool_call
    )
    exact_worker_linkage = bool(
        signed_target_ai_id is not None
        and worker_ai_instance_id == signed_target_ai_id
        and isinstance(delegation, dict)
        and _coerce_text(worker_input.get("source") if isinstance(worker_input, dict) else None)
        == "agent_delegate_tool"
        and _coerce_uuid(getattr(worker_state, "user_id", None)) == user_id
        and _coerce_uuid(delegation.get("parent_execution_id")) == normalized_parent_id
        and _coerce_uuid(delegation.get("parent_session_id")) == session_id
        and _coerce_uuid(delegation.get("caller_ai_id") or delegation.get("parent_ai_id"))
        == ai_instance_id
        and _coerce_uuid(delegation.get("target_ai_id")) == signed_target_ai_id
        and _coerce_text(delegation.get("parent_tool_call_id")) == expected_tool_call
        and reservation.get("ticket_id") == expected_ticket
        and supplied_linkage
    )
    if not exact_worker_linkage:
        raise ValueError("pending worker wake explicit-stop linkage does not match signed authority")

    durable_matches = []
    for journal_row in journal_result.scalars().all():
        payload = getattr(journal_row, "payload", None)
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            continue
        if (
            _coerce_uuid(data.get("parent_execution_id")) == normalized_parent_id
            and _coerce_uuid(data.get("worker_execution_id")) == normalized_worker_id
            and _coerce_uuid(data.get("worker_ai_instance_id")) == signed_target_ai_id
            and _coerce_text(data.get("ticket_id")) == expected_ticket
            and _coerce_text(data.get("tool_call_id")) == expected_tool_call
        ):
            durable_matches.append(data)
    if len(durable_matches) != 1:
        raise ValueError("pending worker wake explicit-stop requires one exact durable worker_fact")

    now_ts = now or datetime.now(UTC)
    reservation.update(
        {
            "state": PENDING_WORKER_WAKE_STATE_SETTLED,
            "terminal_status": "suppressed",
            "disposition_reason": normalized_reason,
            "disposition_worker_execution_id": str(normalized_worker_id),
            "disposition_worker_ai_instance_id": str(signed_target_ai_id),
            "settled_at": _utc_iso(now_ts),
        }
    )
    _set_pending_worker_wake_metadata(
        parent_state,
        key=PENDING_WORKER_WAKE_RESERVATION_METADATA_KEY,
        marker=reservation,
        now=now_ts,
    )
    await db.flush()
    return {"disposed": True, "idempotent": False, "reservation": dict(reservation)}


async def settle_pending_worker_wake_reservation(
    db: AsyncSession,
    *,
    continuation_state: ExecutionState,
    terminal_status: Any,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Release the Goal blocker only from the claimed continuation terminal UoW."""

    continuation_execution_id = _coerce_uuid(getattr(continuation_state, "execution_id", None))
    claim = _get_pending_worker_wake_claim(continuation_state)
    parent_execution_id = _coerce_uuid(claim.get("parent_execution_id"))
    if continuation_execution_id is None or parent_execution_id is None:
        return {"settled": False, "reason": "pending_worker_wake_claim_missing"}
    if _coerce_uuid(claim.get("continuation_execution_id")) != continuation_execution_id:
        raise ValueError("pending worker wake claim continuation identity mismatch")

    from kait_os_main.services.execution.pipeline_interrupted_contract import (
        is_terminal_execution_status,
    )

    normalized_terminal_status = _coerce_text(terminal_status)
    continuation_status = _coerce_text(getattr(continuation_state, "status", None))
    if (
        normalized_terminal_status is None
        or continuation_status is None
        or normalized_terminal_status != continuation_status
        or not is_terminal_execution_status(normalized_terminal_status)
    ):
        raise ValueError(
            "pending worker wake settlement requires exact canonical terminal continuation status"
        )
    error_info = getattr(continuation_state, "error_info", None)
    if (
        isinstance(error_info, dict)
        and error_info.get("code") == "WORKER_FACT_CONTINUATION_ENQUEUE_FAILED"
        and error_info.get("recoverable") is True
    ):
        return {"settled": False, "reason": "recoverable_enqueue_failure"}

    parent_state = await db.get(ExecutionState, parent_execution_id)
    if parent_state is None:
        raise RuntimeError("pending worker wake reservation parent row is missing")
    scope = _scope_identity(parent_state)
    if scope is None:
        raise RuntimeError("pending worker wake reservation parent scope is missing")
    user_id, session_id, ai_instance_id = scope
    now_ts = now or datetime.now(UTC)
    proposed_parent_input = _copy_input_data(getattr(parent_state, "input_data", None))
    await _lock_scope(
        db,
        user_id=user_id,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
    )
    parent_state = await _reload_locked_state(
        db,
        state=parent_state,
        execution_id=parent_execution_id,
        proposed_input_data=proposed_parent_input,
    )
    reservation = get_pending_worker_wake_reservation(parent_state)
    if reservation.get("state") == PENDING_WORKER_WAKE_STATE_SETTLED:
        if _coerce_uuid(reservation.get("terminal_continuation_execution_id")) != continuation_execution_id:
            raise RuntimeError("pending worker wake reservation settled by another continuation")
        return {"settled": True, "idempotent": True, "reservation": reservation}
    if (
        reservation.get("state") != PENDING_WORKER_WAKE_STATE_CLAIMED
        or _coerce_uuid(reservation.get("claim_continuation_execution_id"))
        != continuation_execution_id
        or reservation.get("authority_sha256") != claim.get("authority_sha256")
    ):
        raise RuntimeError("pending worker wake settlement rejected missing or stale claim")

    reservation.update(
        {
            "state": PENDING_WORKER_WAKE_STATE_SETTLED,
            "terminal_continuation_execution_id": str(continuation_execution_id),
            "terminal_status": normalized_terminal_status,
            "settled_at": _utc_iso(now_ts),
        }
    )
    _set_pending_worker_wake_metadata(
        parent_state,
        key=PENDING_WORKER_WAKE_RESERVATION_METADATA_KEY,
        marker=reservation,
        now=now_ts,
    )
    await db.flush()
    return {"settled": True, "idempotent": False, "reservation": dict(reservation)}


def _session_continuation_source(value: Any) -> str | None:
    marker_source = _coerce_text(get_session_continuation_admission(value).get("source"))
    if marker_source is not None:
        return marker_source.lower()
    input_data = getattr(value, "input_data", value)
    if not isinstance(input_data, dict):
        return None
    source = _coerce_text(input_data.get("source"))
    if source is not None:
        return source.lower()
    metadata = input_data.get("metadata")
    if not isinstance(metadata, dict):
        return None
    source = _coerce_text(metadata.get("source") or metadata.get("request_source"))
    return source.lower() if source is not None else None


def _is_owner_human_terminal(value: Any) -> bool:
    input_data = getattr(value, "input_data", None)
    if not isinstance(input_data, dict):
        return False
    metadata = input_data.get("metadata")
    actor = get_actor_metadata(metadata if isinstance(metadata, dict) else None)
    return bool(
        isinstance(actor, dict)
        and actor.get("kind") == "owner_user"
        and actor.get("origin") == "human_input"
    )


def _is_publication_held_terminal(value: Any) -> bool:
    error_info = getattr(value, "error_info", None)
    return bool(
        isinstance(error_info, dict)
        and _coerce_text(error_info.get("reason")) == "goal_publication_held"
    )


def _goal_continuation_parent_execution_id(value: Any) -> UUID | None:
    """Resolve the reviewed execution that directly produced a Goal continuation."""

    input_data = getattr(value, "input_data", value)
    if not isinstance(input_data, dict):
        return None
    metadata = input_data.get("metadata")
    if not isinstance(metadata, dict):
        return None
    goal_automation = metadata.get("goal_automation")
    if isinstance(goal_automation, dict):
        parent_execution_id = _coerce_uuid(goal_automation.get("parent_execution_id"))
        if parent_execution_id is not None:
            return parent_execution_id
    goal_continue = metadata.get("goal_continue")
    if isinstance(goal_continue, dict):
        parent_execution_id = _coerce_uuid(goal_continue.get("reviewed_execution_id"))
        if parent_execution_id is not None:
            return parent_execution_id
    return _coerce_uuid(metadata.get("reviewed_execution_id"))


def is_deferred_session_continuation(value: Any) -> bool:
    return get_session_continuation_admission(value).get("state") == ADMISSION_STATE_DEFERRED


def is_suppressed_session_continuation(value: Any) -> bool:
    return get_session_continuation_admission(value).get("state") == ADMISSION_STATE_SUPPRESSED


def _set_marker(
    state: ExecutionState,
    *,
    admission_state: str,
    now: datetime,
    updates: dict[str, Any] | None = None,
) -> dict[str, Any]:
    input_data = _copy_input_data(getattr(state, "input_data", None))
    metadata = input_data["metadata"]
    current = metadata.get(SESSION_CONTINUATION_ADMISSION_METADATA_KEY)
    marker = dict(current) if isinstance(current, dict) else {}
    marker.setdefault("version", SESSION_CONTINUATION_ADMISSION_VERSION)
    marker.setdefault("source", _coerce_text(input_data.get("source")) or "unknown")
    marker.setdefault("queue_state", QUEUE_STATE_NOT_ENQUEUED)
    marker["state"] = admission_state
    if updates:
        marker.update(updates)
    metadata[SESSION_CONTINUATION_ADMISSION_METADATA_KEY] = marker
    state.input_data = input_data
    state.updated_at = now
    flag_modified(state, "input_data")
    return marker


def _scope_identity(state: Any) -> tuple[UUID, UUID, UUID] | None:
    user_id = _coerce_uuid(getattr(state, "user_id", None))
    session_id = _coerce_uuid(getattr(state, "session_id", None))
    ai_instance_id = _coerce_uuid(getattr(state, "ai_instance_id", None))
    if not all((user_id, session_id, ai_instance_id)):
        return None
    return user_id, session_id, ai_instance_id


def _lock_key(*, user_id: UUID, session_id: UUID, ai_instance_id: UUID) -> str:
    return f"session-continuation:{user_id}:{session_id}:{ai_instance_id}"


_SQLITE_SCOPE_LOCK_RETRY_DELAYS_SECONDS = (0.01, 0.025, 0.05)


def _is_sqlite_lock_contention(exc: BaseException) -> bool:
    return "database is locked" in str(exc).lower()


async def _execute_sqlite_scope_lock_update(
    db: AsyncSession,
    statement: Any,
) -> Any:
    """Retry only the SQLite write-mutex acquisition statement.

    SQLite can time out one waiter while the winning continuation transaction is
    committing. Retrying the self-update on the same still-active transaction
    closes that transient gap without replaying admission decisions or masking
    other OperationalErrors.
    """

    for attempt in range(len(_SQLITE_SCOPE_LOCK_RETRY_DELAYS_SECONDS) + 1):
        try:
            return await db.execute(statement)
        except OperationalError as exc:
            if (
                not _is_sqlite_lock_contention(exc)
                or attempt >= len(_SQLITE_SCOPE_LOCK_RETRY_DELAYS_SECONDS)
            ):
                raise
            await asyncio.sleep(_SQLITE_SCOPE_LOCK_RETRY_DELAYS_SECONDS[attempt])


async def _lock_scope(
    db: AsyncSession,
    *,
    user_id: UUID,
    session_id: UUID,
    ai_instance_id: UUID,
    allow_missing_session: bool = False,
) -> None:
    bind = getattr(db, "bind", None)
    if bind is None:
        get_bind = getattr(db, "get_bind", None)
        if callable(get_bind):
            bind = get_bind()
    dialect_name = str(getattr(getattr(bind, "dialect", None), "name", "") or "").lower()
    if dialect_name in {"postgresql", "postgres"}:
        with db.no_autoflush:
            await db.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
                {
                    "lock_key": _lock_key(
                        user_id=user_id,
                        session_id=session_id,
                        ai_instance_id=ai_instance_id,
                    )
                },
            )
        return
    if dialect_name == "sqlite":
        # SQLite has no row-level/advisory lock. A self-update of the canonical
        # session owner row obtains the database write mutex before blocker
        # inspection. no_autoflush is essential: a caller may have loaded and
        # locally edited a stale JSON marker before waiting for this mutex.
        with db.no_autoflush:
            result = await _execute_sqlite_scope_lock_update(
                db,
                update(ChatSession)
                .where(
                    ChatSession.session_id == session_id,
                    ChatSession.user_id == user_id,
                    ChatSession.ai_instance_id == ai_instance_id,
                )
                .values(updated_at=ChatSession.updated_at)
                .execution_options(synchronize_session=False),
            )
        if result.rowcount == 1:
            return
        if allow_missing_session:
            # Trigger admission may be the transaction that creates a
            # deterministic named/explicit ChatSession.  Lock the already
            # authoritative AI owner row first so competing creators cannot
            # both pass the missing-session check.  SQLite's database-wide
            # writer mutex then protects the subsequent recheck and insert.
            with db.no_autoflush:
                owner_result = await _execute_sqlite_scope_lock_update(
                    db,
                    update(AIInstance)
                    .where(
                        AIInstance.ai_instance_id == ai_instance_id,
                        AIInstance.user_id == user_id,
                    )
                    .values(updated_at=AIInstance.updated_at)
                    .execution_options(synchronize_session=False),
                )
            if owner_result.rowcount == 1:
                return
        raise RuntimeError(
            "session continuation admission requires one canonical scope owner "
            "row for SQLite locking"
        )
    raise RuntimeError(
        "session continuation admission locking is unsupported for database "
        f"dialect {dialect_name or '<unknown>'!r}"
    )


async def lock_session_continuation_scope(
    db: AsyncSession,
    *,
    user_id: UUID,
    session_id: UUID,
    ai_instance_id: UUID,
    allow_missing_session: bool = False,
) -> None:
    """Acquire the cross-dialect session/AI continuation transaction mutex.

    ``allow_missing_session`` is reserved for admission paths that own creation
    of the canonical ChatSession row inside the same transaction.  Existing
    continuation/cancel callers stay fail-closed when the owner row is absent.
    """

    await _lock_scope(
        db,
        user_id=user_id,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        allow_missing_session=allow_missing_session,
    )



def _publication_process_generation(value: str | None = None) -> str:
    normalized = _coerce_text(value) or _coerce_text(get_process_generation())
    if normalized is None:
        raise RuntimeError("session continuation publication requires a process generation")
    return normalized


def _clear_publication_claim_updates() -> dict[str, Any]:
    return {
        "enqueue_claim_token": None,
        "enqueue_claim_process_generation": None,
    }


def _claim_publication(
    state: ExecutionState,
    *,
    now: datetime,
    process_generation: str,
) -> str:
    claim_token = str(uuid4())
    _set_marker(
        state,
        admission_state=ADMISSION_STATE_RUNNABLE,
        now=now,
        updates={
            "queue_state": QUEUE_STATE_ENQUEUE_CLAIMED,
            "enqueue_claim_token": claim_token,
            "enqueue_claim_process_generation": process_generation,
            "enqueue_claimed_at": _utc_iso(now),
            "blocked_by_execution_id": None,
        },
    )
    return claim_token


async def _reload_locked_state(
    db: AsyncSession,
    *,
    state: ExecutionState,
    execution_id: UUID,
    proposed_input_data: dict[str, Any],
) -> ExecutionState:
    """Reload a persistent row after the scope mutex without flushing stale JSON."""

    inspection = sqlalchemy_inspect(state)
    if not inspection.persistent:
        return state
    with db.no_autoflush:
        result = await db.execute(
            select(ExecutionState)
            .where(ExecutionState.execution_id == execution_id)
            .execution_options(populate_existing=True)
        )
    locked_state = result.scalar_one_or_none()
    if locked_state is None:
        raise RuntimeError("session continuation admission owner row disappeared after locking")

    authoritative_input_data = _copy_input_data(getattr(locked_state, "input_data", None))
    authoritative_marker = get_session_continuation_admission(authoritative_input_data)
    proposed_marker = get_session_continuation_admission(proposed_input_data)
    if not authoritative_marker and proposed_marker:
        # The only pre-lock intent admitted here is a missing candidate marker.
        # Every other JSON field remains the authoritative post-lock row so a
        # concurrent reservation, consumption claim, or unrelated metadata write
        # cannot be deleted by stale ORM state.
        authoritative_input_data["metadata"][SESSION_CONTINUATION_ADMISSION_METADATA_KEY] = dict(
            proposed_marker
        )
        locked_state.input_data = authoritative_input_data
        flag_modified(locked_state, "input_data")
    return locked_state


def _terminal_parent_worker_continuation_execution_id(
    *,
    parent_execution_id: Any,
    worker_execution_id: Any,
    worker_status: Any,
) -> UUID:
    return uuid5(
        NAMESPACE_URL,
        "kait:worker_fact_terminal_parent_continuation:"
        f"{_coerce_text(parent_execution_id) or 'unknown-parent'}:"
        f"{_coerce_text(worker_execution_id) or 'unknown-worker'}:"
        f"{_coerce_text(worker_status) or 'unknown-status'}",
    )


def _worker_execution_id_from_terminal_parent_continuation(value: Any) -> UUID | None:
    input_data = getattr(value, "input_data", value)
    metadata = input_data.get("metadata") if isinstance(input_data, dict) else None
    linkage = (
        metadata.get(WORKER_FACT_TERMINAL_PARENT_CONTINUATION_METADATA_KEY)
        if isinstance(metadata, dict)
        else None
    )
    if not isinstance(linkage, dict):
        return None
    return _coerce_uuid(linkage.get("worker_execution_id") or linkage.get("ticket_id"))


async def _load_authoritative_execution_state(
    db: AsyncSession,
    execution_id: UUID,
) -> ExecutionState | None:
    with db.no_autoflush:
        result = await db.execute(
            select(ExecutionState)
            .where(ExecutionState.execution_id == execution_id)
            .execution_options(populate_existing=True)
        )
    return result.scalar_one_or_none()


async def _consumed_worker_for_terminal_parent_continuation(
    db: AsyncSession,
    state: Any,
) -> ExecutionState | None:
    if _session_continuation_source(state) != WORKER_FACT_TERMINAL_PARENT_CONTINUATION_SOURCE:
        return None
    worker_execution_id = _worker_execution_id_from_terminal_parent_continuation(state)
    if worker_execution_id is None:
        return None
    worker_state = await _load_authoritative_execution_state(db, worker_execution_id)
    if worker_state is None or not delegation_result_manually_consumed(
        getattr(worker_state, "input_data", None)
    ):
        return None
    return worker_state


async def load_delegation_result_consumption_authority(
    db: AsyncSession,
    *,
    parent_state: ExecutionState,
    worker_state: ExecutionState,
) -> tuple[ExecutionState, ExecutionState, bool]:
    """Lock and reload the parent/worker authority used by create-time suppression."""

    parent_execution_id = _coerce_uuid(getattr(parent_state, "execution_id", None))
    worker_execution_id = _coerce_uuid(getattr(worker_state, "execution_id", None))
    scope = _scope_identity(parent_state)
    if parent_execution_id is None or worker_execution_id is None or scope is None:
        raise DelegationResultConsumptionClaimError(
            "delegated worker consumption authority requires parent and worker identity"
        )
    user_id, session_id, ai_instance_id = scope
    await _lock_scope(
        db,
        user_id=user_id,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
    )
    authoritative_parent = await _load_authoritative_execution_state(db, parent_execution_id)
    authoritative_worker = await _load_authoritative_execution_state(db, worker_execution_id)
    if authoritative_parent is None or authoritative_worker is None:
        raise DelegationResultConsumptionClaimError(
            "delegated worker consumption authority disappeared after locking"
        )
    if _scope_identity(authoritative_parent) != scope:
        raise DelegationResultConsumptionClaimError(
            "delegated worker consumption parent scope changed after locking"
        )
    delegation = extract_delegation_obligation_metadata(
        getattr(authoritative_worker, "input_data", None)
    )
    if (
        _coerce_uuid(getattr(authoritative_worker, "user_id", None)) != user_id
        or _coerce_uuid(delegation.get("parent_execution_id")) != parent_execution_id
        or (
            _coerce_uuid(delegation.get("parent_session_id")) not in {None, session_id}
        )
        or (
            _coerce_uuid(delegation.get("caller_ai_id") or delegation.get("parent_ai_id"))
            not in {None, ai_instance_id}
        )
    ):
        raise DelegationResultConsumptionClaimError(
            "delegated worker consumption linkage does not match the parent scope"
        )
    return (
        authoritative_parent,
        authoritative_worker,
        delegation_result_manually_consumed(
            getattr(authoritative_worker, "input_data", None)
        ),
    )


async def suppress_collected_batch_ready_continuation(
    db: AsyncSession,
    *,
    state: ExecutionState,
    now: datetime | None = None,
) -> bool:
    """Fence an exact, not-started batch wake under the collector's scope mutex.

    Read durable collection authority, not the historical ready receipt or the
    publication claim. Running continuations already own dispatch and are never
    cancelled here. The caller retains the lock through its transaction/claim.
    """
    from kait_os_main.db_models.delegation_evidence_cohort import DelegationEvidenceCohort
    from kait_os_main.services.execution.delegation_evidence_cohort import (
        COLLECTION_STATUS_COLLECTED,
        COHORT_COMPLETION_OWNER_MANUAL_COLLECTION,
        MANUAL_BATCH_READY_CONTINUATION_METADATA_KEY,
        MANUAL_BATCH_READY_CONTINUATION_SOURCE,
        build_manual_collection_batch_ready_execution_id,
    )

    if _session_continuation_source(state) != MANUAL_BATCH_READY_CONTINUATION_SOURCE:
        return False
    scope = _scope_identity(state)
    execution_id = _coerce_uuid(getattr(state, "execution_id", None))
    if scope is None or execution_id is None:
        return False
    user_id, session_id, ai_instance_id = scope
    await _lock_scope(db, user_id=user_id, session_id=session_id, ai_instance_id=ai_instance_id)
    state = await _load_authoritative_execution_state(db, execution_id)
    if state is None or _coerce_text(state.status) != str(ExecutionStatus.PENDING):
        return False
    metadata = _copy_input_data(state.input_data).get("metadata", {})
    linkage = metadata.get(MANUAL_BATCH_READY_CONTINUATION_METADATA_KEY)
    if not isinstance(linkage, dict):
        return False
    batch_id = _coerce_uuid(linkage.get("batch_id"))
    if batch_id is None or execution_id != build_manual_collection_batch_ready_execution_id(batch_id=batch_id):
        return False
    with db.no_autoflush:
        cohort = (await db.execute(
            select(DelegationEvidenceCohort).where(
                DelegationEvidenceCohort.cohort_id == batch_id,
                DelegationEvidenceCohort.user_id == user_id,
                DelegationEvidenceCohort.parent_session_id == session_id,
                DelegationEvidenceCohort.parent_ai_instance_id == ai_instance_id,
                DelegationEvidenceCohort.completion_owner == COHORT_COMPLETION_OWNER_MANUAL_COLLECTION,
                DelegationEvidenceCohort.collection_status == COLLECTION_STATUS_COLLECTED,
            ).execution_options(populate_existing=True)
        )).scalar_one_or_none()
    if cohort is None or _coerce_uuid(linkage.get("parent_execution_id")) != cohort.parent_execution_id:
        return False
    now_ts = now or datetime.now(UTC)
    reason = "manual_collection_batch_already_collected"
    await _terminalize_deferred_rows(
        db, rows=[state], terminal_execution_id=cohort.parent_execution_id,
        now=now_ts, reason=reason, reason_category="result_consumption",
        message="Batch-ready continuation suppressed because its batch was already collected",
        explicit_user_action=False,
    )
    _set_marker(state, admission_state=ADMISSION_STATE_SUPPRESSED, now=now_ts, updates={
        **_clear_publication_claim_updates(), "suppression_reason": reason,
    })
    await db.flush()
    return True


async def _suppress_obsolete_shell_wakes_locked(
    db: AsyncSession,
    *,
    rows: list[ExecutionState],
    now: datetime,
) -> tuple[UUID, ...]:
    suppressed: list[UUID] = []
    async for owner, reason, obsolete in obsolete_shell_wakes(db, rows):
        suppressed.extend(await _terminalize_deferred_rows(
            db, rows=obsolete, terminal_execution_id=owner, now=now,
            reason=reason, reason_category="superseded", explicit_user_action=False,
            message=(
                "Shell progress superseded by terminal fact" if reason == "shell_progress_superseded_by_terminal"
                else "Successful shell result already read by a completed turn" if reason == "shell_terminal_already_observed"
                else "Shell outcome already integrated by the parent" if reason == "shell_terminal_settled_integrated"
                else "Shell outcome superseded by later parent work" if reason == "shell_terminal_settled_superseded"
                else "Shell terminal wake retired"
            ),
        ))
    return tuple(suppressed)


async def _suppress_obsolete_wake_rows_locked(
    db: AsyncSession,
    *,
    rows: list[ExecutionState],
    now: datetime,
) -> tuple[tuple[UUID, ...], list[ExecutionState]]:
    stale_shell = await _suppress_obsolete_shell_wakes_locked(db, rows=rows, now=now)
    suppressed = list(stale_shell)
    retained: list[ExecutionState] = []
    for row in rows:
        if row.execution_id in stale_shell:
            continue
        if await suppress_collected_batch_ready_continuation(db, state=row, now=now):
            suppressed.append(UUID(str(row.execution_id)))
            continue
        worker_state = await _consumed_worker_for_terminal_parent_continuation(db, row)
        if worker_state is None:
            retained.append(row)
            continue
        changed = await _suppress_consumed_worker_fact_continuation_locked(
            db,
            continuation_state=row,
            worker_state=worker_state,
            now=now,
        )
        row_id = _coerce_uuid(getattr(row, "execution_id", None))
        if changed and row_id is not None:
            suppressed.append(row_id)
        else:
            retained.append(row)
    return tuple(suppressed), retained


async def _settle_reserved_worker_wake_for_consumed_result_locked(
    db: AsyncSession,
    *,
    parent_state: ExecutionState,
    worker_state: ExecutionState,
    now: datetime,
) -> dict[str, Any]:
    """Release an unclaimed signed wake whose result was consumed before creation."""

    reservation = get_pending_worker_wake_reservation(parent_state)
    if not reservation:
        return {"settled": False, "reason": "pending_worker_wake_reservation_missing"}
    worker_execution_id = _coerce_uuid(getattr(worker_state, "execution_id", None))
    if worker_execution_id is None or _coerce_uuid(reservation.get("ticket_id")) != worker_execution_id:
        raise DelegationResultConsumptionClaimError(
            "manual result-consumption reservation does not match the worker ticket"
        )
    state = _coerce_text(reservation.get("state"))
    if state == PENDING_WORKER_WAKE_STATE_SETTLED:
        if (
            reservation.get("disposition_reason")
            != PENDING_WORKER_WAKE_DISPOSITION_RESULT_MANUALLY_CONSUMED
            or _coerce_uuid(reservation.get("disposition_worker_execution_id"))
            != worker_execution_id
        ):
            return {"settled": False, "reason": "reservation_already_settled"}
        return {"settled": True, "idempotent": True, "reservation": reservation}
    if state == PENDING_WORKER_WAKE_STATE_CLAIMED:
        return {"settled": False, "reason": "claimed_continuation_owns_settlement"}
    if state != PENDING_WORKER_WAKE_STATE_RESERVED:
        raise DelegationResultConsumptionClaimError(
            "manual result-consumption reservation has an unsupported state"
        )
    reservation.update(
        {
            "state": PENDING_WORKER_WAKE_STATE_SETTLED,
            "terminal_status": "suppressed",
            "disposition_reason": PENDING_WORKER_WAKE_DISPOSITION_RESULT_MANUALLY_CONSUMED,
            "disposition_worker_execution_id": str(worker_execution_id),
            "settled_at": _utc_iso(now),
        }
    )
    _set_pending_worker_wake_metadata(
        parent_state,
        key=PENDING_WORKER_WAKE_RESERVATION_METADATA_KEY,
        marker=reservation,
        now=now,
    )
    await db.flush()
    return {"settled": True, "idempotent": False, "reservation": dict(reservation)}


async def settle_reserved_worker_wake_for_consumed_result(
    db: AsyncSession,
    *,
    parent_state: ExecutionState,
    worker_state: ExecutionState,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Lock, reload, and settle a not-yet-claimed wake after manual result consumption."""

    authoritative_parent, authoritative_worker, consumed = (
        await load_delegation_result_consumption_authority(
            db,
            parent_state=parent_state,
            worker_state=worker_state,
        )
    )
    if not consumed:
        return {"settled": False, "reason": "worker_result_not_consumed"}
    return await _settle_reserved_worker_wake_for_consumed_result_locked(
        db,
        parent_state=authoritative_parent,
        worker_state=authoritative_worker,
        now=now or datetime.now(UTC),
    )


async def _suppress_consumed_worker_fact_continuation_locked(
    db: AsyncSession,
    *,
    continuation_state: ExecutionState,
    worker_state: ExecutionState,
    now: datetime,
) -> bool:
    """Terminally fence one not-started continuation whose result was fetched manually."""

    if _coerce_text(getattr(continuation_state, "status", None)) != str(ExecutionStatus.PENDING):
        return False
    continuation_id = _coerce_uuid(getattr(continuation_state, "execution_id", None))
    worker_id = _coerce_uuid(getattr(worker_state, "execution_id", None))
    if continuation_id is None or worker_id is None:
        raise DelegationResultConsumptionClaimError(
            "manual result-consumption suppression requires continuation and worker identity"
        )
    continuation_state.status = ExecutionStatus.INTERRUPTED
    continuation_state.completed_at = now
    continuation_state.updated_at = now
    continuation_state.lease_owner = None
    continuation_state.process_generation = None
    continuation_state.lease_expires_at = None
    continuation_state.error_info = {
        "reason": "worker_result_manually_consumed",
        "reason_category": "result_consumption",
        "message": "Terminal-parent continuation suppressed because the worker result was fetched manually",
        "explicit_user_action": False,
        "worker_execution_id": str(worker_id),
    }
    _set_marker(
        continuation_state,
        admission_state=ADMISSION_STATE_SUPPRESSED,
        now=now,
        updates={
            "queue_state": QUEUE_STATE_NOT_ENQUEUED,
            **_clear_publication_claim_updates(),
            "suppressed_at": _utc_iso(now),
            "suppression_reason": "worker_result_manually_consumed",
        },
    )
    await db.flush()
    settlement = await settle_pending_worker_wake_reservation(
        db,
        continuation_state=continuation_state,
        terminal_status=ExecutionStatus.INTERRUPTED,
        now=now,
    )
    if _get_pending_worker_wake_claim(continuation_state) and not settlement.get("settled"):
        raise DelegationResultConsumptionClaimError(
            "manual result-consumption suppression could not settle the claimed worker wake"
        )
    return True


async def suppress_consumed_worker_fact_continuation(
    db: AsyncSession,
    *,
    state: ExecutionState,
    now: datetime | None = None,
) -> bool:
    """Shared admission/recovery gate for manually consumed worker continuations."""

    execution_id = _coerce_uuid(getattr(state, "execution_id", None))
    scope = _scope_identity(state)
    if execution_id is None or scope is None:
        return False
    user_id, session_id, ai_instance_id = scope
    now_ts = now or datetime.now(UTC)
    await _lock_scope(
        db,
        user_id=user_id,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
    )
    authoritative_state = await _load_authoritative_execution_state(db, execution_id)
    if authoritative_state is None:
        return False
    worker_state = await _consumed_worker_for_terminal_parent_continuation(
        db,
        authoritative_state,
    )
    if worker_state is None:
        return False
    return await _suppress_consumed_worker_fact_continuation_locked(
        db,
        continuation_state=authoritative_state,
        worker_state=worker_state,
        now=now_ts,
    )


def _is_parentless_delegation_result(input_data: Any) -> bool:
    """Recognize a bridge/direct ticket, never a damaged parent-linked ticket."""

    delegation = extract_delegation_obligation_metadata(input_data)
    if (
        delegation.get("track_in_parent_session") is not True
        or delegation.get("await_notification") is not False
        or _coerce_uuid(delegation.get("caller_ai_id")) is None
        or any(
            delegation.get(key) not in (None, "")
            for key in (
                "parent_execution_id", "parent_session_id", "parent_tool_call_id",
                "parent_processor_id", "parent_ai_id",
                "terminal_parent_worker_fact_continuation_execution_id", "evidence_cohort",
            )
        )
    ):
        return False
    delivery = extract_result_delivery_metadata(input_data)
    raw_delivery = input_data.get("metadata", {}).get("result_delivery")
    surface = (
        raw_delivery.get("expected_primary_surface")
        if isinstance(raw_delivery, dict)
        else delivery.get("expected_primary_surface")
    )
    return surface in {
        RESULT_DELIVERY_SURFACE_DIRECT_TOOL_RESULT,
        RESULT_DELIVERY_SURFACE_UNCHECKED_WORKER_PROJECTION,
    }


def delegation_result_consumption_claim_applicable(input_data: Any) -> bool:
    """I/O-free preconditions of :func:`claim_delegation_result_consumption_for_user`.

    True only for a ticket the claim can accept at all: a tracked delegation
    ticket (``track_in_parent_session=true``) that is either a parentless
    bridge/direct ticket or carries the full parent scope linkage. An untracked
    (``background``) ticket has no parent-side obligation, so the claim always
    refuses it; best-effort callers that only want to close an obligation check
    this first instead of paying for (and recovering from) a refused claim.
    """

    if not delegation_tracking_enabled(input_data):
        return False
    if _is_parentless_delegation_result(input_data):
        return True
    delegation = extract_delegation_obligation_metadata(input_data)
    return all(
        (
            _coerce_uuid(delegation.get("parent_execution_id")),
            _coerce_uuid(delegation.get("parent_session_id")),
            _coerce_uuid(delegation.get("caller_ai_id") or delegation.get("parent_ai_id")),
        )
    )


async def claim_delegation_result_consumption_for_user(
    *,
    db: AsyncSession,
    ticket_id: UUID,
    user_id: UUID,
    commit: bool = True,
    now: datetime | None = None,
    savepoint: bool = False,
) -> dict[str, Any]:
    """Claim one terminal worker result and arbitrate its linked parent continuation.

    The worker ticket, parent scope, linked deterministic continuation, and claimed
    pending-worker-wake reservation are decided under the shared session continuation
    mutex. A successful response is therefore a durable consumption claim, never a
    best-effort marker write. Parentless bridge tickets use their worker-session
    mutex and the same durable claim, without inventing a parent continuation.

    ``savepoint=True`` runs the claim inside a SAVEPOINT of ``db``: a refused or
    failed claim rolls back only its own writes and raises, and never rolls back
    the caller's transaction (post-commit terminal hooks share the runner session
    and keep reading its mapped rows). Rows the claim had already flushed are
    expired by the savepoint rollback; the caller ends its transaction and
    refreshes what it reads next.
    """

    if savepoint:
        async with db.begin_nested():
            claimed, snapshot = await _claim_delegation_result_consumption_in_transaction(
                db=db,
                ticket_id=ticket_id,
                user_id=user_id,
                now=now,
            )
    else:
        claimed, snapshot = await _claim_delegation_result_consumption_in_transaction(
            db=db,
            ticket_id=ticket_id,
            user_id=user_id,
            now=now,
        )
    if commit:
        await db.commit()
        if snapshot is not None:
            from kait_os_main.services.execution.session_runtime_state_events import (
                publish_session_runtime_state_event_snapshot,
            )

            await publish_session_runtime_state_event_snapshot(
                db=db,
                source="ai_network_fetch_result_consumption",
                **snapshot,
            )
    return claimed


async def _claim_delegation_result_consumption_in_transaction(
    *,
    db: AsyncSession,
    ticket_id: UUID,
    user_id: UUID,
    now: datetime | None,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """The claim decision and its writes, without commit.

    Returns the public claim receipt and, when a pending continuation was
    suppressed, the parent-session runtime snapshot to publish after commit.
    """

    worker_state = await crud_execution_state.get_execution_state_for_user(
        db,
        ticket_id,
        user_id,
    )
    if worker_state is None:
        raise DelegationResultConsumptionClaimError("delegated worker ticket is missing")
    worker_status = _coerce_text(getattr(worker_state, "status", None))
    if worker_status is None or worker_status not in {
        str(ExecutionStatus.COMPLETED),
        str(ExecutionStatus.FAILED),
        str(ExecutionStatus.INTERRUPTED),
        str(ExecutionStatus.TIMEOUT),
    }:
        raise DelegationResultConsumptionClaimError(
            "delegated worker result consumption requires a terminal ticket"
        )
    delegation = extract_delegation_obligation_metadata(
        getattr(worker_state, "input_data", None)
    )
    parent_execution_id = _coerce_uuid(delegation.get("parent_execution_id"))
    parent_session_id = _coerce_uuid(delegation.get("parent_session_id"))
    parent_ai_instance_id = _coerce_uuid(
        delegation.get("caller_ai_id") or delegation.get("parent_ai_id")
    )
    parentless = _is_parentless_delegation_result(worker_state.input_data)
    if parentless:
        lock_scope = _scope_identity(worker_state)
        if lock_scope is None or getattr(worker_state, "parent_snapshot_session_id", None) is not None:
            raise DelegationResultConsumptionClaimError(
                "parentless worker consumption claim requires an independent worker scope"
            )
    else:
        if not all((parent_execution_id, parent_session_id, parent_ai_instance_id)):
            raise DelegationResultConsumptionClaimError(
                "delegated worker consumption claim requires parent scope linkage"
            )
        parent_state = await db.get(ExecutionState, parent_execution_id)
        if parent_state is None:
            raise DelegationResultConsumptionClaimError(
                "delegated worker consumption claim parent row is missing"
            )
        if _scope_identity(parent_state) != (user_id, parent_session_id, parent_ai_instance_id):
            raise DelegationResultConsumptionClaimError(
                "delegated worker consumption claim parent scope mismatch"
            )
        lock_scope = (user_id, parent_session_id, parent_ai_instance_id)

    await _lock_scope(
        db,
        user_id=lock_scope[0],
        session_id=lock_scope[1],
        ai_instance_id=lock_scope[2],
    )
    worker_state = await _load_authoritative_execution_state(db, ticket_id)
    parent_state = (
        await _load_authoritative_execution_state(db, parent_execution_id)
        if not parentless else None
    )
    if worker_state is None or (not parentless and parent_state is None):
        raise DelegationResultConsumptionClaimError(
            "delegated worker consumption authority disappeared after locking"
        )
    if parentless and (
        not _is_parentless_delegation_result(worker_state.input_data)
        or _scope_identity(worker_state) != lock_scope
        or getattr(worker_state, "parent_snapshot_session_id", None) is not None
    ):
        raise DelegationResultConsumptionClaimError(
            "parentless worker consumption scope changed after locking"
        )
    worker_status = _coerce_text(getattr(worker_state, "status", None))
    if worker_status not in {
        str(ExecutionStatus.COMPLETED),
        str(ExecutionStatus.FAILED),
        str(ExecutionStatus.INTERRUPTED),
        str(ExecutionStatus.TIMEOUT),
    }:
        raise DelegationResultConsumptionClaimError(
            "delegated worker left terminal state before consumption claim"
        )
    delegation = extract_delegation_obligation_metadata(
        getattr(worker_state, "input_data", None)
    )

    existing_claim = get_delegation_result_consumption_claim(
        getattr(worker_state, "input_data", None)
    )
    was_consumed = delegation_result_manually_consumed(
        getattr(worker_state, "input_data", None)
    )
    claimed_at = _utc_iso(now or datetime.now(UTC))
    _preview_worker_input, preview_claim, _changed = apply_delegation_result_consumption_claim(
        getattr(worker_state, "input_data", None),
        claimed_at=claimed_at,
    )
    if not preview_claim:
        raise DelegationResultConsumptionClaimError(
            "delegated worker ticket does not allow tracked result consumption"
        )

    continuation_execution_id = None if parentless else (
        _coerce_uuid(delegation.get("terminal_parent_worker_fact_continuation_execution_id"))
        or _terminal_parent_worker_continuation_execution_id(
            parent_execution_id=parent_execution_id,
            worker_execution_id=ticket_id,
            worker_status=worker_status,
        )
    )
    continuation_state = (
        await _load_authoritative_execution_state(db, continuation_execution_id)
        if continuation_execution_id is not None else None
    )
    continuation_status = (
        _coerce_text(getattr(continuation_state, "status", None))
        if continuation_state is not None
        else None
    )
    existing_disposition = _coerce_text(existing_claim.get("disposition"))
    snapshot_required = False
    if parentless:
        if (
            existing_disposition not in (None, RESULT_CONSUMPTION_DISPOSITION_NOT_APPLICABLE)
            or existing_claim.get("continuation_execution_id")
        ):
            raise DelegationResultConsumptionClaimError(
                "parentless worker has a conflicting continuation consumption claim"
            )
        disposition = RESULT_CONSUMPTION_DISPOSITION_NOT_APPLICABLE
    elif existing_disposition:
        disposition = existing_disposition
    elif continuation_state is None:
        disposition = RESULT_CONSUMPTION_DISPOSITION_CREATION_SUPPRESSED
    elif continuation_status == str(ExecutionStatus.PENDING):
        suppressed = await _suppress_consumed_worker_fact_continuation_locked(
            db,
            continuation_state=continuation_state,
            worker_state=worker_state,
            now=now or datetime.now(UTC),
        )
        if not suppressed:
            raise DelegationResultConsumptionClaimError(
                "delegated worker continuation changed before suppression"
            )
        disposition = RESULT_CONSUMPTION_DISPOSITION_CONTINUATION_SUPPRESSED
        continuation_status = str(ExecutionStatus.INTERRUPTED)
        snapshot_required = True
    elif continuation_status == str(ExecutionStatus.RUNNING):
        disposition = RESULT_CONSUMPTION_DISPOSITION_ALREADY_RUNNING
    else:
        disposition = RESULT_CONSUMPTION_DISPOSITION_ALREADY_TERMINAL

    from kait_os_main.services.execution.parent_session_snapshot_lifecycle import (
        mutate_execution_input_data_for_user,
    )

    persisted_claim: dict[str, Any] = {}

    def _apply_consumption(input_data: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        nonlocal persisted_claim
        updated_input, claim, claim_changed = apply_delegation_result_consumption_claim(
            input_data,
            claimed_at=claimed_at,
        )
        if not claim:
            raise DelegationResultConsumptionClaimError(
                "delegated worker ticket lost tracked result-consumption authority"
            )
        updated_input, claim, disposition_changed = (
            apply_delegation_result_consumption_disposition(
                updated_input,
                disposition=disposition,
                continuation_execution_id=continuation_execution_id,
                continuation_status=continuation_status,
            )
        )
        persisted_claim = dict(claim)
        return updated_input, bool(claim_changed or disposition_changed)

    mutation_result = await mutate_execution_input_data_for_user(
        db,
        execution_id=ticket_id,
        user_id=user_id,
        mutate=_apply_consumption,
        parent_scope_locked_session_id=parent_session_id,
    )
    if mutation_result is None:
        raise DelegationResultConsumptionClaimError(
            "delegated worker consumption authority disappeared during mutation"
        )
    if not persisted_claim:
        raise DelegationResultConsumptionClaimError(
            "delegated worker consumption claim was not persisted"
        )
    if disposition == RESULT_CONSUMPTION_DISPOSITION_CREATION_SUPPRESSED:
        await _settle_reserved_worker_wake_for_consumed_result_locked(
            db,
            parent_state=parent_state,
            worker_state=worker_state,
            now=now or datetime.now(UTC),
        )

    snapshot = (
        {
            "user_id": user_id,
            "session_id": parent_session_id,
            "execution_id": continuation_execution_id,
            "owner_profile_id": parent_ai_instance_id,
        }
        if snapshot_required
        else None
    )
    return {
        "claimed": True,
        "idempotent": bool(was_consumed),
        "consumption_state": "already_consumed" if was_consumed else "consumed",
        "continuation_disposition": disposition,
        "creation_suppressed": disposition == RESULT_CONSUMPTION_DISPOSITION_CREATION_SUPPRESSED,
        "continuation_suppressed": disposition
        == RESULT_CONSUMPTION_DISPOSITION_CONTINUATION_SUPPRESSED,
        "continuation_already_running": disposition
        == RESULT_CONSUMPTION_DISPOSITION_ALREADY_RUNNING,
        "continuation_already_terminal": disposition
        == RESULT_CONSUMPTION_DISPOSITION_ALREADY_TERMINAL,
    }, snapshot


_TERMINAL_EXECUTION_STATUS_TEXTS = frozenset(
    {
        str(ExecutionStatus.COMPLETED),
        str(ExecutionStatus.FAILED),
        str(ExecutionStatus.INTERRUPTED),
        str(ExecutionStatus.TIMEOUT),
    }
)
_ACTIVE_EXECUTION_STATUS_TEXTS = frozenset(
    {str(ExecutionStatus.PENDING), str(ExecutionStatus.RUNNING)}
)


def _execution_source_texts(input_data: Any) -> set[str]:
    sources: set[str] = set()
    if not isinstance(input_data, dict):
        return sources
    candidates = [input_data.get("source")]
    metadata = input_data.get("metadata")
    if isinstance(metadata, dict):
        candidates.append(metadata.get("source"))
    for candidate in candidates:
        text_value = _coerce_text(candidate)
        if text_value:
            sources.add(text_value.lower())
    return sources


def _sync_wait_timeout_promotion_ineligibility(
    *,
    ticket_id: UUID,
    input_data: Any,
) -> str | None:
    """Single eligibility rule for sync wait-timeout promotion (locked worker row).

    Eligible only when the ticket was launched as a foreground wait (sync) with
    exact parent execution/tool/caller linkage, is still on the direct result
    surface, is tracked by (or explicitly awaited by) the Parent, and the
    caller did not opt out at launch (``background`` intent normalized to a
    bounded wait records ``wait_timeout_auto_wake=false``).
    """

    metadata = input_data.get("metadata") if isinstance(input_data, dict) else None
    if not isinstance(metadata, dict):
        return "not_delegation_ticket"
    delegation = metadata.get("delegation")
    if not isinstance(delegation, dict):
        return "not_delegation_ticket"
    raw_delivery = metadata.get("result_delivery")
    if not isinstance(raw_delivery, dict):
        return "missing_result_delivery"
    if (_coerce_text(raw_delivery.get("execution_mode_at_launch")) or "").lower() != "sync":
        return "not_sync_launch"
    if raw_delivery.get(RESULT_DELIVERY_WAIT_TIMEOUT_AUTO_WAKE_KEY) is False:
        return "caller_opted_out"
    parent_execution_id = _coerce_uuid(delegation.get("parent_execution_id"))
    if (
        parent_execution_id is None
        or parent_execution_id == ticket_id
        or not _coerce_text(delegation.get("parent_tool_call_id"))
        or _coerce_uuid(delegation.get("caller_ai_id") or delegation.get("parent_ai_id")) is None
    ):
        return "missing_parent_linkage"
    if delegation.get("evidence_cohort") not in (None, "", {}):
        return "evidence_cohort_ticket"
    if delegation.get("await_notification") is not True and delegation.get(
        "track_in_parent_session"
    ) is not True:
        return "not_tracked_in_parent"
    surface = normalize_result_delivery_surface(
        raw_delivery.get("expected_primary_surface"),
        default="",
    )
    if surface != RESULT_DELIVERY_SURFACE_DIRECT_TOOL_RESULT:
        return "surface_not_direct"
    return None


def _is_already_promoted_sync_ticket(input_data: Any) -> bool:
    metadata = input_data.get("metadata") if isinstance(input_data, dict) else None
    if not isinstance(metadata, dict):
        return False
    delegation = metadata.get("delegation")
    raw_delivery = metadata.get("result_delivery")
    return bool(
        isinstance(delegation, dict)
        and isinstance(raw_delivery, dict)
        and delegation.get("await_notification") is True
        and raw_delivery.get("last_transition_reason") == RESULT_DELIVERY_SYNC_TIMEOUT_PROMOTION_REASON
        and normalize_result_delivery_surface(raw_delivery.get("expected_primary_surface"), default="")
        == RESULT_DELIVERY_SURFACE_PARENT_WORKER_FACT
    )


async def _promote_sync_wait_timeout_locked(
    db: AsyncSession,
    *,
    ticket_id: UUID,
    user_id: UUID,
    now: datetime,
) -> SyncWaitTimeoutPromotionDecision:
    from kait_os_main.services.execution.parent_session_snapshot_lifecycle import (
        lock_execution_mutation_scopes,
        mutate_execution_input_data_for_user,
    )

    # Same lock order as the runner's terminal mutation: a worker that is
    # terminalizing either finishes first (we observe a terminal row and return
    # already_terminal) or reloads after our commit and sees the promoted
    # delivery metadata. The result therefore reaches exactly one surface.
    scope_lock = await lock_execution_mutation_scopes(
        db,
        execution_id=ticket_id,
        purpose="sync wait-timeout promotion",
    )
    if scope_lock is None:
        return SyncWaitTimeoutPromotionDecision(
            outcome=SYNC_WAIT_TIMEOUT_PROMOTION_INELIGIBLE,
            reason="ticket_missing",
        )
    worker_state = await _load_authoritative_execution_state(db, ticket_id)
    if worker_state is None or _coerce_uuid(getattr(worker_state, "user_id", None)) != user_id:
        return SyncWaitTimeoutPromotionDecision(
            outcome=SYNC_WAIT_TIMEOUT_PROMOTION_INELIGIBLE,
            reason="ticket_missing",
        )
    if scope_lock.worker_scope is not None and _scope_identity(worker_state) != scope_lock.worker_scope:
        raise RuntimeError("sync wait-timeout promotion scope changed while locking")
    if _coerce_uuid(getattr(worker_state, "parent_snapshot_session_id", None)) != (
        scope_lock.parent_snapshot_session_id
    ):
        raise RuntimeError("sync wait-timeout promotion Parent snapshot locator changed while locking")

    worker_status = _coerce_text(getattr(worker_state, "status", None)) or ""
    if worker_status in _TERMINAL_EXECUTION_STATUS_TEXTS:
        return SyncWaitTimeoutPromotionDecision(
            outcome=SYNC_WAIT_TIMEOUT_PROMOTION_ALREADY_TERMINAL,
            status=worker_status,
        )
    if worker_status not in _ACTIVE_EXECUTION_STATUS_TEXTS:
        return SyncWaitTimeoutPromotionDecision(
            outcome=SYNC_WAIT_TIMEOUT_PROMOTION_INELIGIBLE,
            reason="status_not_active",
            status=worker_status or None,
        )
    input_data = getattr(worker_state, "input_data", None)
    if _is_already_promoted_sync_ticket(input_data):
        return SyncWaitTimeoutPromotionDecision(
            outcome=SYNC_WAIT_TIMEOUT_PROMOTION_PROMOTED,
            status=worker_status,
            idempotent=True,
        )
    ineligibility = _sync_wait_timeout_promotion_ineligibility(
        ticket_id=ticket_id,
        input_data=input_data,
    )
    if ineligibility is not None:
        return SyncWaitTimeoutPromotionDecision(
            outcome=SYNC_WAIT_TIMEOUT_PROMOTION_INELIGIBLE,
            reason=ineligibility,
            status=worker_status,
        )

    delegation = extract_delegation_obligation_metadata(input_data)
    parent_execution_id = _coerce_uuid(delegation.get("parent_execution_id"))
    parent_state = (
        await _load_authoritative_execution_state(db, parent_execution_id)
        if parent_execution_id is not None
        else None
    )
    if parent_state is None:
        return SyncWaitTimeoutPromotionDecision(
            outcome=SYNC_WAIT_TIMEOUT_PROMOTION_INELIGIBLE,
            reason="parent_missing",
            status=worker_status,
        )
    expected_parent_session_id = _coerce_uuid(delegation.get("parent_session_id"))
    expected_parent_ai_id = _coerce_uuid(delegation.get("caller_ai_id") or delegation.get("parent_ai_id"))
    if (
        _coerce_uuid(getattr(parent_state, "user_id", None)) != user_id
        or (
            expected_parent_session_id is not None
            and _coerce_uuid(getattr(parent_state, "session_id", None)) != expected_parent_session_id
        )
        or _coerce_uuid(getattr(parent_state, "ai_instance_id", None)) != expected_parent_ai_id
    ):
        return SyncWaitTimeoutPromotionDecision(
            outcome=SYNC_WAIT_TIMEOUT_PROMOTION_INELIGIBLE,
            reason="parent_scope_mismatch",
            status=worker_status,
        )
    if _execution_source_texts(getattr(parent_state, "input_data", None)) & _NESTED_PARENT_WORKER_SOURCES:
        return SyncWaitTimeoutPromotionDecision(
            outcome=SYNC_WAIT_TIMEOUT_PROMOTION_INELIGIBLE,
            reason="nested_parent_worker",
            status=worker_status,
        )

    promoted_at = _utc_iso(now)

    def _promote(candidate: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        # Authoritative post-lock reload: re-apply the rule to what is stored.
        if _sync_wait_timeout_promotion_ineligibility(
            ticket_id=ticket_id,
            input_data=candidate,
        ) is not None:
            raise RuntimeError("sync wait-timeout promotion eligibility changed under lock")
        updated = apply_result_delivery_surface_transition(
            candidate,
            primary_surface=RESULT_DELIVERY_SURFACE_PARENT_WORKER_FACT,
            reason=RESULT_DELIVERY_SYNC_TIMEOUT_PROMOTION_REASON,
            updates={
                "promoted_from": RESULT_DELIVERY_SYNC_TIMEOUT_PROMOTED_FROM,
                "promoted_at": promoted_at,
            },
        )
        metadata = updated["metadata"]
        delegation_metadata = dict(metadata.get("delegation") or {})
        delegation_metadata["await_notification"] = True
        metadata["delegation"] = delegation_metadata
        updated["metadata"] = metadata
        return updated, True

    changed = await mutate_execution_input_data_for_user(
        db,
        execution_id=ticket_id,
        user_id=user_id,
        mutate=_promote,
        parent_scope_locked_session_id=scope_lock.parent_snapshot_session_id,
    )
    if changed is None:
        raise RuntimeError("sync wait-timeout promotion ticket disappeared during mutation")
    return SyncWaitTimeoutPromotionDecision(
        outcome=SYNC_WAIT_TIMEOUT_PROMOTION_PROMOTED,
        status=worker_status,
    )


async def promote_sync_wait_timeout_to_parent_notification(
    *,
    ticket_id: UUID,
    user_id: UUID,
    session_factory: SessionFactory | None = None,
    now: datetime | None = None,
) -> SyncWaitTimeoutPromotionDecision:
    """Promote one timed-out foreground-wait ticket to parent worker_fact auto-wake.

    Owner of the ``wait`` observer-timeout delivery transition (Claude Code
    parity: a foreground task that outlives its wait becomes a background task
    whose completion notifies the caller once). It reuses the existing notify
    delivery path by switching the two fields it reads —
    ``result_delivery.expected_primary_surface=parent_worker_fact`` and
    ``delegation.await_notification=true`` — atomically under the runner's
    terminal-mutation lock order, in its own transaction. Every failure is
    contained: the decision is ``error`` and nothing is committed, so the caller
    keeps the direct fetch-only contract.
    """

    ticket_uuid = _coerce_uuid(ticket_id)
    user_uuid = _coerce_uuid(user_id)
    if ticket_uuid is None or user_uuid is None:
        return SyncWaitTimeoutPromotionDecision(
            outcome=SYNC_WAIT_TIMEOUT_PROMOTION_INELIGIBLE,
            reason="invalid_identity",
        )
    if session_factory is None:
        from kait_os_main.db_models.database import AsyncSessionLocal

        session_factory = AsyncSessionLocal
    try:
        async with session_factory() as db:
            try:
                decision = await _promote_sync_wait_timeout_locked(
                    db,
                    ticket_id=ticket_uuid,
                    user_id=user_uuid,
                    now=_normalize_utc_now(now),
                )
                if decision.outcome == SYNC_WAIT_TIMEOUT_PROMOTION_PROMOTED and not decision.idempotent:
                    await db.commit()
                else:
                    await db.rollback()
                return decision
            except BaseException:
                try:
                    await db.rollback()
                except Exception as rollback_exc:  # pragma: no cover - defensive
                    logger.debug(
                        "[SessionContinuationAdmission] sync wait-timeout promotion rollback failed: %s",
                        rollback_exc,
                    )
                raise
    except Exception as exc:
        logger.warning(
            "[SessionContinuationAdmission] sync wait-timeout promotion failed closed for ticket %s: %s",
            ticket_uuid,
            exc,
            exc_info=True,
        )
        return SyncWaitTimeoutPromotionDecision(
            outcome=SYNC_WAIT_TIMEOUT_PROMOTION_ERROR,
            reason=type(exc).__name__,
        )


async def _find_blocking_active_execution(
    db: AsyncSession,
    *,
    user_id: UUID,
    session_id: UUID,
    ai_instance_id: UUID,
    exclude_execution_ids: tuple[UUID, ...] = (),
) -> ExecutionState | None:
    conditions: list[Any] = [
        ExecutionState.user_id == user_id,
        ExecutionState.session_id == session_id,
        ExecutionState.ai_instance_id == ai_instance_id,
        ExecutionState.status.in_(list(ACTIVE_EXECUTION_STATUSES)),
        runnable_execution_filter_expression(),
    ]
    if exclude_execution_ids:
        conditions.append(ExecutionState.execution_id.notin_(exclude_execution_ids))
    result = await db.execute(
        select(ExecutionState)
        .where(and_(*conditions))
        .order_by(ExecutionState.created_at.asc(), ExecutionState.execution_id.asc())
        .limit(1)
    )
    return result.scalar_one_or_none()


async def admit_session_continuation(
    db: AsyncSession,
    *,
    state: ExecutionState,
    now: datetime | None = None,
    process_generation: str | None = None,
    _allow_local_process_loss_reclaim: bool = False,
) -> SessionContinuationAdmissionDecision:
    """Atomically admit and claim the one caller allowed to publish the queue job."""

    execution_id = _coerce_uuid(getattr(state, "execution_id", None))
    scope = _scope_identity(state)
    if execution_id is None or scope is None:
        raise ValueError("session continuation admission requires execution/user/session/AI identity")
    user_id, session_id, ai_instance_id = scope
    now_ts = _normalize_utc_now(now)
    publisher_generation = _publication_process_generation(process_generation)
    proposed_input_data = _copy_input_data(getattr(state, "input_data", None))
    await _lock_scope(
        db,
        user_id=user_id,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
    )
    state = await _reload_locked_state(
        db,
        state=state,
        execution_id=execution_id,
        proposed_input_data=proposed_input_data,
    )
    marker = get_session_continuation_admission(state)
    current_admission_state = _coerce_text(marker.get("state")) or ADMISSION_STATE_CANDIDATE
    current_queue_state = _coerce_text(marker.get("queue_state")) or QUEUE_STATE_NOT_ENQUEUED
    current_claim_generation = _coerce_text(marker.get("enqueue_claim_process_generation"))
    current_claim_token = _coerce_text(marker.get("enqueue_claim_token"))
    current_claimed_at = _coerce_utc_datetime(marker.get("enqueue_claimed_at"))
    settled_claim_generation = _coerce_text(
        marker.get("settled_enqueue_process_generation")
    )
    reclaim_committed_local_enqueue = (
        _allow_local_process_loss_reclaim
        and current_queue_state == QUEUE_STATE_ENQUEUED
        and settled_claim_generation is not None
        and settled_claim_generation != publisher_generation
    )

    if current_admission_state == ADMISSION_STATE_SUPPRESSED:
        return SessionContinuationAdmissionDecision(
            execution_id=execution_id,
            state=ADMISSION_STATE_SUPPRESSED,
            should_enqueue=False,
        )
    if await _suppress_obsolete_shell_wakes_locked(db, rows=[state], now=now_ts):
        return SessionContinuationAdmissionDecision(
            execution_id=execution_id, state=ADMISSION_STATE_SUPPRESSED, should_enqueue=False,
        )
    if await suppress_collected_batch_ready_continuation(db, state=state, now=now_ts):
        return SessionContinuationAdmissionDecision(
            execution_id=execution_id, state=ADMISSION_STATE_SUPPRESSED, should_enqueue=False,
        )
    consumed_worker = await _consumed_worker_for_terminal_parent_continuation(db, state)
    if consumed_worker is not None:
        suppressed = await _suppress_consumed_worker_fact_continuation_locked(
            db,
            continuation_state=state,
            worker_state=consumed_worker,
            now=now_ts,
        )
        return SessionContinuationAdmissionDecision(
            execution_id=execution_id,
            state=(
                ADMISSION_STATE_SUPPRESSED
                if suppressed
                else current_admission_state
            ),
            should_enqueue=False,
        )
    if current_queue_state == QUEUE_STATE_ENQUEUED and not reclaim_committed_local_enqueue:
        return SessionContinuationAdmissionDecision(
            execution_id=execution_id,
            state=ADMISSION_STATE_RUNNABLE,
            should_enqueue=False,
        )
    if (
        current_queue_state == QUEUE_STATE_ENQUEUE_CLAIMED
        and current_claim_generation == publisher_generation
        and current_claim_token is not None
    ):
        return SessionContinuationAdmissionDecision(
            execution_id=execution_id,
            state=ADMISSION_STATE_RUNNABLE,
            should_enqueue=False,
            publication_claim_token=current_claim_token,
            publication_process_generation=current_claim_generation,
        )
    if (
        current_queue_state == QUEUE_STATE_ENQUEUE_CLAIMED
        and current_claim_generation != publisher_generation
        and current_claim_token is not None
    ):
        claim_age_seconds = (
            (now_ts - current_claimed_at).total_seconds()
            if current_claimed_at is not None
            else None
        )
        if claim_age_seconds is None or claim_age_seconds <= SESSION_CONTINUATION_PUBLICATION_CLAIM_TTL_SECONDS:
            return SessionContinuationAdmissionDecision(
                execution_id=execution_id,
                state=ADMISSION_STATE_RUNNABLE,
                should_enqueue=False,
                publication_claim_token=current_claim_token,
                publication_process_generation=current_claim_generation,
            )

    blocker = await _find_blocking_active_execution(
        db,
        user_id=user_id,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        exclude_execution_ids=(execution_id,),
    )

    if blocker is None and _is_goal_continuation(state):
        blocker = await _find_goal_blocking_pending_worker_wake(
            db,
            user_id=user_id,
            session_id=session_id,
            ai_instance_id=ai_instance_id,
        )
    if blocker is not None:
        _set_marker(
            state,
            admission_state=ADMISSION_STATE_DEFERRED,
            now=now_ts,
            updates={
                "queue_state": QUEUE_STATE_NOT_ENQUEUED,
                **_clear_publication_claim_updates(),
                "deferred_at": _utc_iso(now_ts),
                "blocked_by_execution_id": str(blocker.execution_id),
            },
        )
        await db.flush()
        return SessionContinuationAdmissionDecision(
            execution_id=execution_id,
            state=ADMISSION_STATE_DEFERRED,
            should_enqueue=False,
            blocking_execution_id=_coerce_uuid(blocker.execution_id),
        )

    claim_token = _claim_publication(
        state,
        now=now_ts,
        process_generation=publisher_generation,
    )
    marker_updates: dict[str, Any] = {"admitted_at": _utc_iso(now_ts)}
    if (
        current_queue_state == QUEUE_STATE_ENQUEUE_CLAIMED
        and current_claim_generation != publisher_generation
    ):
        marker_updates["reclaimed_from_process_generation"] = current_claim_generation
        marker_updates["reclaimed_at"] = _utc_iso(now_ts)
    elif reclaim_committed_local_enqueue:
        marker_updates.update(
            {
                "reclaimed_from_process_generation": settled_claim_generation,
                "reclaimed_from_queue_state": QUEUE_STATE_ENQUEUED,
                "reclaimed_at": _utc_iso(now_ts),
            }
        )
    _set_marker(
        state,
        admission_state=ADMISSION_STATE_RUNNABLE,
        now=now_ts,
        updates=marker_updates,
    )
    await db.flush()
    return SessionContinuationAdmissionDecision(
        execution_id=execution_id,
        state=ADMISSION_STATE_RUNNABLE,
        should_enqueue=True,
        publication_claim_token=claim_token,
        publication_process_generation=publisher_generation,
    )


async def _list_deferred_scope_rows(
    db: AsyncSession,
    *,
    user_id: UUID,
    session_id: UUID,
    ai_instance_id: UUID,
) -> list[ExecutionState]:
    result = await db.execute(
        select(ExecutionState)
        .where(
            ExecutionState.user_id == user_id,
            ExecutionState.session_id == session_id,
            ExecutionState.ai_instance_id == ai_instance_id,
            ExecutionState.status == ExecutionStatus.PENDING,
            deferred_execution_filter_expression(),
        )
        .order_by(ExecutionState.created_at.asc(), ExecutionState.execution_id.asc())
    )
    return list(result.scalars().all())


async def _terminalize_deferred_rows(
    db: AsyncSession,
    *,
    rows: list[ExecutionState],
    terminal_execution_id: UUID,
    now: datetime,
    reason: str,
    reason_category: str,
    message: str,
    explicit_user_action: bool,
    stop_actor: dict[str, Any] | None = None,
) -> tuple[UUID, ...]:
    suppressed: list[UUID] = []
    for row in rows:
        row.status = ExecutionStatus.INTERRUPTED
        row.completed_at = now
        row.updated_at = now
        row.lease_owner = None
        row.process_generation = None
        row.lease_expires_at = None
        row.error_info = {
            "reason": reason,
            "reason_category": reason_category,
            "message": message,
            "explicit_user_action": explicit_user_action,
            "suppressed_by_execution_id": str(terminal_execution_id),
        }
        if stop_actor is not None:
            # A suppressed sibling can become the session's newest row; it must
            # carry the same actor, or an AI stop would read as an Owner stop.
            row.error_info["stop_actor"] = dict(stop_actor)
        from kait_os_main.services.execution.terminal_hitl_cleanup import (
            queue_terminal_hitl_cleanup,
        )

        queue_terminal_hitl_cleanup(db, [row.execution_id])
        from kait_os_main.services.execution.delegation_evidence_cohort import (
            is_evidence_cohort_synthesis_input,
            mark_evidence_cohort_synthesis_suppressed,
        )

        if is_evidence_cohort_synthesis_input(getattr(row, "input_data", None)):
            row_id = _coerce_uuid(row.execution_id)
            if row_id is None or not await mark_evidence_cohort_synthesis_suppressed(
                db=db,
                synthesis_execution_id=row_id,
                suppressed_by_execution_id=terminal_execution_id,
                suppressed_at=now,
            ):
                raise RuntimeError(
                    "suppressed evidence cohort synthesis could not settle its claimed cohort"
                )
        _set_marker(
            row,
            admission_state=ADMISSION_STATE_SUPPRESSED,
            now=now,
            updates={
                "queue_state": QUEUE_STATE_NOT_ENQUEUED,
                "suppressed_at": _utc_iso(now),
                "suppressed_by_execution_id": str(terminal_execution_id),
            },
        )
        row_id = _coerce_uuid(row.execution_id)
        if row_id is not None:
            suppressed.append(row_id)
    if suppressed:
        await db.flush()
    return tuple(suppressed)


async def suppress_deferred_session_continuations(
    db: AsyncSession,
    *,
    terminal_state: ExecutionState,
    now: datetime | None = None,
) -> tuple[UUID, ...]:
    """Terminalize every deferred sibling after an explicit human stop."""

    terminal_execution_id = _coerce_uuid(getattr(terminal_state, "execution_id", None))
    scope = _scope_identity(terminal_state)
    if terminal_execution_id is None or scope is None:
        return ()
    user_id, session_id, ai_instance_id = scope
    now_ts = now or datetime.now(UTC)
    await _lock_scope(
        db,
        user_id=user_id,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
    )
    deferred_rows = await _list_deferred_scope_rows(
        db,
        user_id=user_id,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
    )
    return await _terminalize_deferred_rows(
        db,
        rows=deferred_rows,
        terminal_execution_id=terminal_execution_id,
        now=now_ts,
        reason="session_continuation_suppressed_after_user_stop",
        reason_category="cancel",
        message="Deferred continuation suppressed because the user stopped the session",
        explicit_user_action=True,
        stop_actor=explicit_stop_actor(getattr(terminal_state, "error_info", None)),
    )


async def _lock_worker_lineage_root_scope_if_worker(db: AsyncSession, *, terminal_state: Any) -> bool:
    """Take the lineage root mutex when the terminal row belongs to a worker.

    Key-presence guard first (mixed-version hot reload safety); the lock itself
    is the canonical session continuation scope lock, taken on the ROOT session
    so the documented root -> child order is preserved.
    """
    input_data = getattr(terminal_state, "input_data", None)
    if not isinstance(input_data, dict) or not input_data.get("subagent_root_session_id"):
        return False
    from kait_os_main.services.execution.subagent_worker_continuation import (
        lock_worker_lineage_root_scope,
    )

    try:
        return bool(await lock_worker_lineage_root_scope(db, parent_state=terminal_state))
    except Exception as exc:  # noqa: BLE001 - never break the drain over the extra mutex
        logger.warning("[SessionContinuation] worker lineage root lock failed: %s", exc)
        return False


async def _worker_continuation_admissible_now(db: AsyncSession, *, state: Any) -> tuple[bool, str | None]:
    """Current-authority re-check for a subagent worker row; other rows pass through.

    Key-presence guard first so an ordinary continuation never imports a worker
    module (mixed-version hot reload safety).
    """
    input_data = getattr(state, "input_data", None)
    if not isinstance(input_data, dict) or not input_data.get("subagent_root_session_id"):
        return True, None
    from kait_os_main.services.execution.subagent_worker_continuation import (
        worker_continuation_still_admissible,
    )

    try:
        return await worker_continuation_still_admissible(db, state=state)
    except Exception as exc:  # noqa: BLE001 - unprovable authority is not authority
        logger.warning("[SessionContinuation] worker re-validation failed: %s", exc)
        return False, "subagent_worker_revalidation_failed"


async def promote_oldest_deferred_continuation(
    db: AsyncSession,
    *,
    terminal_state: ExecutionState,
    now: datetime | None = None,
    process_generation: str | None = None,
) -> SessionContinuationPromotionDecision:
    """Suppress superseded rows and promote at most one sibling after terminal commit."""

    terminal_execution_id = _coerce_uuid(getattr(terminal_state, "execution_id", None))
    scope = _scope_identity(terminal_state)
    if terminal_execution_id is None or scope is None:
        return SessionContinuationPromotionDecision(promoted_execution_id=None)
    user_id, session_id, ai_instance_id = scope
    now_ts = now or datetime.now(UTC)
    publisher_generation = _publication_process_generation(process_generation)
    await _lock_scope(
        db,
        user_id=user_id,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
    )

    if is_explicit_user_stop(getattr(terminal_state, "error_info", None)):
        suppressed = await suppress_deferred_session_continuations(
            db,
            terminal_state=terminal_state,
            now=now_ts,
        )
        return SessionContinuationPromotionDecision(
            promoted_execution_id=None,
            suppressed_execution_ids=suppressed,
        )

    suppressed: tuple[UUID, ...] = ()
    deferred_rows: list[ExecutionState] | None = None
    if _is_publication_held_terminal(terminal_state):
        deferred_rows = await _list_deferred_scope_rows(
            db,
            user_id=user_id,
            session_id=session_id,
            ai_instance_id=ai_instance_id,
        )
        unpublished_parent_goal_rows = [
            row
            for row in deferred_rows
            if _session_continuation_source(row) == "goal_continuation"
        ]
        if unpublished_parent_goal_rows:
            suppressed = await _terminalize_deferred_rows(
                db,
                rows=unpublished_parent_goal_rows,
                terminal_execution_id=terminal_execution_id,
                now=now_ts,
                reason="goal_continuation_suppressed_after_unpublished_parent",
                reason_category="publication_not_committed",
                message=(
                    "Deferred Goal continuation suppressed because the parent "
                    "Owner response was not published"
                ),
                explicit_user_action=False,
            )
            suppressed_ids = set(suppressed)
            deferred_rows = [
                row
                for row in deferred_rows
                if _coerce_uuid(row.execution_id) not in suppressed_ids
            ]
    if _is_owner_human_terminal(terminal_state):
        deferred_rows = await _list_deferred_scope_rows(
            db,
            user_id=user_id,
            session_id=session_id,
            ai_instance_id=ai_instance_id,
        )
        superseded_goal_rows = [
            row
            for row in deferred_rows
            if (
                _session_continuation_source(row) == "goal_continuation"
                and _goal_continuation_parent_execution_id(row)
                != terminal_execution_id
            )
        ]
        if superseded_goal_rows:
            newly_suppressed = await _terminalize_deferred_rows(
                db,
                rows=superseded_goal_rows,
                terminal_execution_id=terminal_execution_id,
                now=now_ts,
                reason="goal_continuation_suppressed_after_owner_input",
                reason_category="superseded",
                message=(
                    "Deferred Goal continuation suppressed because newer Owner input "
                    "completed the blocking turn"
                ),
                explicit_user_action=False,
            )
            suppressed = tuple((*suppressed, *newly_suppressed))
            suppressed_ids = set(suppressed)
            deferred_rows = [
                row
                for row in deferred_rows
                if _coerce_uuid(row.execution_id) not in suppressed_ids
            ]

    blocker = await _find_blocking_active_execution(
        db,
        user_id=user_id,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        exclude_execution_ids=(terminal_execution_id,),
    )
    if blocker is not None:
        return SessionContinuationPromotionDecision(
            promoted_execution_id=None,
            suppressed_execution_ids=suppressed,
            blocking_execution_id=_coerce_uuid(blocker.execution_id),
        )

    if deferred_rows is None:
        deferred_rows = await _list_deferred_scope_rows(
            db,
            user_id=user_id,
            session_id=session_id,
            ai_instance_id=ai_instance_id,
        )

    consumed_suppressed, deferred_rows = await _suppress_obsolete_wake_rows_locked(
        db,
        rows=deferred_rows,
        now=now_ts,
    )
    if consumed_suppressed:
        suppressed = tuple((*suppressed, *consumed_suppressed))

    pending_wake_blocker = await _find_goal_blocking_pending_worker_wake(
        db,
        user_id=user_id,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
    )
    if pending_wake_blocker is not None:
        non_goal_rows = [row for row in deferred_rows if not _is_goal_continuation(row)]
        if non_goal_rows:
            deferred_rows = non_goal_rows
        elif deferred_rows:
            return SessionContinuationPromotionDecision(
                promoted_execution_id=None,
                suppressed_execution_ids=suppressed,
                blocking_execution_id=_coerce_uuid(pending_wake_blocker.execution_id),
            )
    if not deferred_rows:
        return SessionContinuationPromotionDecision(
            promoted_execution_id=None,
            suppressed_execution_ids=suppressed,
        )

    promoted = None
    for candidate in deferred_rows:
        admissible, refusal = await _worker_continuation_admissible_now(db, state=candidate)
        if admissible:
            promoted = candidate
            break
        # Still deferred, not terminalized: the fact stays and the next slot
        # release re-evaluates it against the facts of that moment.
        _set_marker(
            candidate,
            admission_state=ADMISSION_STATE_DEFERRED,
            now=now_ts,
            updates={"revalidation_refused_reason": refusal, "revalidated_at": _utc_iso(now_ts)},
        )
        logger.info(
            "[SessionContinuation] deferred continuation not admissible at promotion: execution=%s reason=%s",
            candidate.execution_id,
            refusal,
        )
    if promoted is None:
        await db.flush()
        return SessionContinuationPromotionDecision(
            promoted_execution_id=None,
            suppressed_execution_ids=suppressed,
        )
    claim_token = _claim_publication(
        promoted,
        now=now_ts,
        process_generation=publisher_generation,
    )
    _set_marker(
        promoted,
        admission_state=ADMISSION_STATE_RUNNABLE,
        now=now_ts,
        updates={
            "promoted_at": _utc_iso(now_ts),
            "promoted_by_execution_id": str(terminal_execution_id),
            "blocked_by_execution_id": None,
        },
    )
    await db.flush()
    return SessionContinuationPromotionDecision(
        promoted_execution_id=_coerce_uuid(promoted.execution_id),
        suppressed_execution_ids=suppressed,
        publication_claim_token=claim_token,
        publication_process_generation=publisher_generation,
    )


async def mark_session_continuation_enqueue_result(
    db: AsyncSession,
    *,
    execution_id: UUID,
    claim_token: str,
    error: BaseException | None,
    process_generation: str | None = None,
    now: datetime | None = None,
) -> ExecutionState | None:
    """Settle only the durable claim that actually attempted queue publication."""

    normalized_claim_token = _coerce_text(claim_token)
    if normalized_claim_token is None:
        raise ValueError("session continuation enqueue settlement requires a claim token")
    publisher_generation = _publication_process_generation(process_generation)
    with db.no_autoflush:
        result = await db.execute(
            select(ExecutionState).where(ExecutionState.execution_id == execution_id)
        )
    state = result.scalar_one_or_none()
    if state is None:
        return None
    scope = _scope_identity(state)
    if scope is None:
        raise RuntimeError("session continuation enqueue settlement owner scope is missing")
    user_id, session_id, ai_instance_id = scope
    proposed_input_data = _copy_input_data(getattr(state, "input_data", None))
    await _lock_scope(
        db,
        user_id=user_id,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
    )
    state = await _reload_locked_state(
        db,
        state=state,
        execution_id=execution_id,
        proposed_input_data=proposed_input_data,
    )
    if await suppress_collected_batch_ready_continuation(db, state=state, now=now):
        return state
    marker = get_session_continuation_admission(state)
    current_queue_state = _coerce_text(marker.get("queue_state"))
    if (
        _coerce_text(marker.get("state")) == ADMISSION_STATE_SUPPRESSED
        and _coerce_text(marker.get("suppression_reason"))
        in {"worker_result_manually_consumed", "manual_collection_batch_already_collected"}
    ):
        return state
    current_claim_token = _coerce_text(marker.get("enqueue_claim_token"))
    current_claim_generation = _coerce_text(marker.get("enqueue_claim_process_generation"))
    settled_claim_token = _coerce_text(marker.get("settled_enqueue_claim_token"))
    settled_claim_generation = _coerce_text(
        marker.get("settled_enqueue_process_generation")
    )
    if (
        current_queue_state == QUEUE_STATE_ENQUEUED
        and settled_claim_token == normalized_claim_token
        and settled_claim_generation == publisher_generation
        and error is None
    ):
        return state
    if (
        current_queue_state != QUEUE_STATE_ENQUEUE_CLAIMED
        or current_claim_token != normalized_claim_token
        or current_claim_generation != publisher_generation
    ):
        raise RuntimeError(
            "session continuation enqueue settlement rejected stale or missing publication claim"
        )

    now_ts = now or datetime.now(UTC)
    updates = {
        **_clear_publication_claim_updates(),
        "settled_enqueue_claim_token": normalized_claim_token,
        "settled_enqueue_process_generation": publisher_generation,
    }
    if error is None:
        updates.update(
            {
                "queue_state": QUEUE_STATE_ENQUEUED,
                "enqueued_at": _utc_iso(now_ts),
                "last_enqueue_error": None,
            }
        )
    else:
        updates.update(
            {
                "queue_state": QUEUE_STATE_ENQUEUE_FAILED,
                "enqueue_failed_at": _utc_iso(now_ts),
                "last_enqueue_error": str(error) or error.__class__.__name__,
            }
        )
    current_state = marker.get("state")
    _set_marker(
        state,
        admission_state=(
            current_state
            if current_state in {
                ADMISSION_STATE_RUNNABLE,
                ADMISSION_STATE_DEFERRED,
                ADMISSION_STATE_SUPPRESSED,
            }
            else ADMISSION_STATE_RUNNABLE
        ),
        now=now_ts,
        updates=updates,
    )
    await db.flush()
    return state


async def publish_session_continuation_exact_claim(
    *,
    execution_id: UUID,
    claim_token: str,
    process_generation: str,
    session_factory: SessionFactory | None = None,
    enqueue_execution: EnqueueExecution | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Publish and settle only the exact fresh claim acquired by this caller.

    This is the owner path for admission flows that already claimed publication
    inside their own durable transaction. It never scans for another candidate or
    replaces a foreign claim; startup recovery owns expired-claim reconciliation.
    """

    normalized_execution_id = _coerce_uuid(execution_id)
    normalized_claim_token = _coerce_text(claim_token)
    normalized_generation = _coerce_text(process_generation)
    if (
        normalized_execution_id is None
        or normalized_claim_token is None
        or normalized_generation is None
    ):
        raise ValueError(
            "exact session continuation publication requires execution, claim token, and generation"
        )
    if session_factory is None:
        from kait_os_main.db_models.database import AsyncSessionLocal

        session_factory = AsyncSessionLocal
    if enqueue_execution is None:
        from kait_os_main.services.execution.execution_backend import enqueue_graph_execution

        enqueue_execution = enqueue_graph_execution

    now_ts = _normalize_utc_now(now)
    report: dict[str, Any] = {
        "selected_execution_ids": [str(normalized_execution_id)],
        "enqueued_execution_ids": [],
        "enqueued_count": 0,
        "enqueue_failures": [],
        "already_settled": False,
    }
    async with session_factory() as db:
        state = await _load_authoritative_execution_state(db, normalized_execution_id)
        if state is None:
            raise RuntimeError("exact session continuation publication owner row is missing")
        scope = _scope_identity(state)
        if scope is None:
            raise RuntimeError("exact session continuation publication owner scope is missing")
        user_id, session_id, ai_instance_id = scope
        proposed_input_data = _copy_input_data(getattr(state, "input_data", None))
        await _lock_scope(
            db,
            user_id=user_id,
            session_id=session_id,
            ai_instance_id=ai_instance_id,
        )
        state = await _reload_locked_state(
            db,
            state=state,
            execution_id=normalized_execution_id,
            proposed_input_data=proposed_input_data,
        )
        marker = get_session_continuation_admission(state)
        queue_state = _coerce_text(marker.get("queue_state"))
        settled_token = _coerce_text(marker.get("settled_enqueue_claim_token"))
        settled_generation = _coerce_text(
            marker.get("settled_enqueue_process_generation")
        )
        if (
            queue_state == QUEUE_STATE_ENQUEUED
            and settled_token == normalized_claim_token
            and settled_generation == normalized_generation
        ):
            await db.commit()
            report["already_settled"] = True
            return report

        claimed_at = _coerce_utc_datetime(marker.get("enqueue_claimed_at"))
        claim_age_seconds = (
            (now_ts - claimed_at).total_seconds() if claimed_at is not None else None
        )
        exact_fresh_claim = bool(
            _coerce_text(getattr(state, "status", None)) == str(ExecutionStatus.PENDING)
            and _coerce_text(marker.get("state")) == ADMISSION_STATE_RUNNABLE
            and queue_state == QUEUE_STATE_ENQUEUE_CLAIMED
            and _coerce_text(marker.get("enqueue_claim_token"))
            == normalized_claim_token
            and _coerce_text(marker.get("enqueue_claim_process_generation"))
            == normalized_generation
            and claim_age_seconds is not None
            and 0 <= claim_age_seconds
            <= SESSION_CONTINUATION_PUBLICATION_CLAIM_TTL_SECONDS
        )
        if not exact_fresh_claim:
            raise RuntimeError(
                "exact session continuation publication rejected stale, expired, or malformed claim"
            )
        await db.commit()

    try:
        await enqueue_execution(str(normalized_execution_id))
    except Exception as exc:
        async with session_factory() as db:
            await mark_session_continuation_enqueue_result(
                db,
                execution_id=normalized_execution_id,
                claim_token=normalized_claim_token,
                process_generation=normalized_generation,
                error=exc,
            )
            await db.commit()
        report["enqueue_failures"].append(
            {
                "execution_id": str(normalized_execution_id),
                "error": str(exc) or exc.__class__.__name__,
            }
        )
        return report

    async with session_factory() as db:
        await mark_session_continuation_enqueue_result(
            db,
            execution_id=normalized_execution_id,
            claim_token=normalized_claim_token,
            process_generation=normalized_generation,
            error=None,
        )
        await db.commit()
    report["enqueued_count"] = 1
    report["enqueued_execution_ids"].append(str(normalized_execution_id))
    return report


async def commit_goal_continuation_admission(
    db: AsyncSession,
    *,
    continuation_state: ExecutionState,
) -> Any:
    """Commit one Goal continuation claim only from a fresh validated parent T2 cut."""

    parent_execution_id = _goal_continuation_parent_execution_id(continuation_state)
    if parent_execution_id is None:
        raise RuntimeError("goal continuation admission parent execution is missing")
    parent_state = await db.get(ExecutionState, parent_execution_id)
    if parent_state is None:
        raise RuntimeError("goal continuation admission parent state is missing")

    from kait_os_main.services.execution.durable_transition_barrier import commit_transition
    from kait_os_main.services.execution.terminal_transition_barrier import (
        ExistingSessionCommitUnitOfWork,
        build_goal_continuation_admission_transition_spec,
        continuation_execution_participant_verifiers,
        execution_terminal_receipt_from_state,
        fresh_unit_of_work_from_session,
        goal_continuation_admission_receipt_from_state,
        persist_goal_continuation_admission_receipt_participant,
        validate_execution_terminal_receipt,
        validate_goal_continuation_admission_receipt,
    )

    terminal_receipt = execution_terminal_receipt_from_state(parent_state)
    if terminal_receipt is None:
        raise RuntimeError("goal continuation admission requires parent execution terminal receipt")
    if terminal_receipt.execution_id != str(parent_execution_id):
        raise RuntimeError("goal continuation admission parent receipt owner mismatch")
    fresh_uow = fresh_unit_of_work_from_session(db)
    terminal_validation = await validate_execution_terminal_receipt(
        terminal_receipt,
        unit_of_work=fresh_uow,
        expected_status=ExecutionStatus.COMPLETED,
    )
    if not terminal_validation.accepted or terminal_validation.receipt is None:
        raise RuntimeError(
            "goal continuation parent terminal receipt validation failed: "
            f"{terminal_validation.status.value}:{terminal_validation.reason}"
        )
    continuation_execution_id = _coerce_uuid(continuation_state.execution_id)
    if continuation_execution_id is None:
        raise RuntimeError("goal continuation admission execution identity is invalid")
    persisted_admission_receipt = goal_continuation_admission_receipt_from_state(
        continuation_state
    )
    if persisted_admission_receipt is not None:
        persisted_validation = await validate_goal_continuation_admission_receipt(
            persisted_admission_receipt,
            continuation_execution_id=continuation_execution_id,
            unit_of_work=fresh_unit_of_work_from_session(db),
        )
        if not persisted_validation.accepted or persisted_validation.receipt is None:
            raise RuntimeError(
                "persisted goal continuation admission receipt validation failed: "
                f"{persisted_validation.status.value}:{persisted_validation.reason}"
            )
        await db.commit()
        return persisted_validation.receipt
    tail_result = await db.execute(
        select(ExecutionEventJournal.seq)
        .where(ExecutionEventJournal.execution_id == parent_execution_id)
        .order_by(ExecutionEventJournal.seq.desc())
        .limit(1)
    )
    parent_tail_seq = tail_result.scalar_one_or_none()
    if parent_tail_seq is None or int(parent_tail_seq) < terminal_validation.receipt.committed_seq:
        raise RuntimeError("goal continuation admission parent journal tail is invalid")

    admission_receipt = await commit_transition(
        build_goal_continuation_admission_transition_spec(
            execution_terminal_receipt=terminal_validation.receipt,
            continuation_execution_id=continuation_execution_id,
            expected_predecessor_seq=int(parent_tail_seq),
        ),
        unit_of_work=ExistingSessionCommitUnitOfWork(
            db,
            fresh_unit_of_work=fresh_uow,
        ),
        participants=(
            persist_goal_continuation_admission_receipt_participant(
                continuation_execution_id=continuation_execution_id,
            ),
        ),
        participant_verifiers=continuation_execution_participant_verifiers(
            continuation_execution_id=continuation_execution_id,
            parent_execution_id=parent_execution_id,
        ),
    )
    admission_validation = await validate_goal_continuation_admission_receipt(
        admission_receipt,
        continuation_execution_id=continuation_execution_id,
        unit_of_work=fresh_unit_of_work_from_session(db),
    )
    if not admission_validation.accepted or admission_validation.receipt is None:
        raise RuntimeError(
            "goal continuation admission receipt validation failed: "
            f"{admission_validation.status.value}:{admission_validation.reason}"
        )
    return admission_validation.receipt


async def drain_session_continuations_after_terminal(
    *,
    terminal_execution_id: UUID,
    session_factory: SessionFactory | None = None,
    enqueue_execution: EnqueueExecution | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Promote under a transaction, commit, then enqueue outside that transaction."""

    if session_factory is None:
        from kait_os_main.db_models.database import AsyncSessionLocal

        session_factory = AsyncSessionLocal
    if enqueue_execution is None:
        from kait_os_main.services.execution.execution_backend import enqueue_graph_execution

        enqueue_execution = enqueue_graph_execution
    now_ts = now or datetime.now(UTC)
    publisher_generation = _publication_process_generation()
    async with session_factory() as db:
        result = await db.execute(
            select(ExecutionState).where(
                ExecutionState.execution_id == terminal_execution_id
            )
        )
        terminal_state = result.scalar_one_or_none()
        if terminal_state is None:
            return {
                "terminal_execution_id": str(terminal_execution_id),
                "promoted_execution_id": None,
                "suppressed_execution_ids": [],
                "enqueued": False,
                "reason": "terminal_execution_not_found",
            }
        # Subagent lineage: the root conversation mutex is taken FIRST (the same
        # order spawn/resume use), so the quota re-check inside the promotion
        # and the publication of the winning row are atomic with respect to
        # every other admission of this lineage.
        await _lock_worker_lineage_root_scope_if_worker(db, terminal_state=terminal_state)
        decision = await promote_oldest_deferred_continuation(
            db,
            terminal_state=terminal_state,
            now=now_ts,
            process_generation=publisher_generation,
        )
        promoted_state = (
            await db.get(ExecutionState, decision.promoted_execution_id)
            if decision.promoted_execution_id is not None
            else None
        )
        if promoted_state is not None and _is_goal_continuation(promoted_state):
            await commit_goal_continuation_admission(
                db,
                continuation_state=promoted_state,
            )
        else:
            await db.commit()

    promoted_id = decision.promoted_execution_id
    if promoted_id is None:
        return {
            "terminal_execution_id": str(terminal_execution_id),
            "promoted_execution_id": None,
            "suppressed_execution_ids": [str(value) for value in decision.suppressed_execution_ids],
            "blocking_execution_id": (
                str(decision.blocking_execution_id)
                if decision.blocking_execution_id is not None
                else None
            ),
            "enqueued": False,
        }

    claim_token = decision.publication_claim_token
    claim_generation = decision.publication_process_generation
    if claim_token is None or claim_generation is None:
        raise RuntimeError("promoted session continuation is missing its publication claim")

    try:
        await enqueue_execution(str(promoted_id))
    except Exception as exc:
        async with session_factory() as db:
            await mark_session_continuation_enqueue_result(
                db,
                execution_id=promoted_id,
                claim_token=claim_token,
                process_generation=claim_generation,
                error=exc,
            )
            await db.commit()
        logger.exception(
            "[SessionContinuationAdmission] enqueue failed after promotion: %s",
            promoted_id,
        )
        return {
            "terminal_execution_id": str(terminal_execution_id),
            "promoted_execution_id": str(promoted_id),
            "suppressed_execution_ids": [
                str(value) for value in decision.suppressed_execution_ids
            ],
            "enqueued": False,
            "enqueue_error": str(exc) or exc.__class__.__name__,
        }

    async with session_factory() as db:
        await mark_session_continuation_enqueue_result(
            db,
            execution_id=promoted_id,
            claim_token=claim_token,
            process_generation=claim_generation,
            error=None,
        )
        await db.commit()
    return {
        "terminal_execution_id": str(terminal_execution_id),
        "promoted_execution_id": str(promoted_id),
        "suppressed_execution_ids": [
            str(value) for value in decision.suppressed_execution_ids
        ],
        "enqueued": True,
    }


def _startup_queue_candidate_expression(
    *,
    backend: ExecutionBackend,
    process_generation: str,
):
    queue_expression = session_continuation_queue_state_expression()
    unpublished_expression = or_(
        queue_expression.is_(None),
        queue_expression.in_(
            (
                QUEUE_STATE_NOT_ENQUEUED,
                QUEUE_STATE_ENQUEUE_CLAIMED,
                QUEUE_STATE_ENQUEUE_FAILED,
            )
        ),
    )
    if backend != ExecutionBackend.LOCAL:
        return unpublished_expression
    settled_generation_expression = (
        session_continuation_settled_enqueue_generation_expression()
    )
    return or_(
        unpublished_expression,
        and_(
            queue_expression == QUEUE_STATE_ENQUEUED,
            settled_generation_expression.is_not(None),
            settled_generation_expression != process_generation,
        ),
    )


async def _startup_scope_candidates(
    db: AsyncSession,
    *,
    limit: int,
    backend: ExecutionBackend,
    process_generation: str,
    execution_ids: tuple[UUID, ...] = (),
) -> list[ExecutionState]:
    state_expression = session_continuation_state_expression()
    conditions: list[Any] = [
        ExecutionState.status == ExecutionStatus.PENDING,
        state_expression.in_((ADMISSION_STATE_CANDIDATE, ADMISSION_STATE_RUNNABLE, ADMISSION_STATE_DEFERRED)),
        _startup_queue_candidate_expression(
            backend=backend,
            process_generation=process_generation,
        ),
    ]
    if execution_ids:
        conditions.append(ExecutionState.execution_id.in_(execution_ids))
    result = await db.execute(
        select(ExecutionState)
        .where(*conditions)
        .order_by(ExecutionState.created_at.asc(), ExecutionState.execution_id.asc())
        .limit(max(1, int(limit)))
    )
    return list(result.scalars().all())


async def recover_session_continuations_on_startup(
    *,
    session_factory: SessionFactory | None = None,
    enqueue_execution: EnqueueExecution | None = None,
    batch_limit: int = 100,
    now: datetime | None = None,
    execution_ids: tuple[UUID, ...] | list[UUID] | None = None,
    process_generation: str | None = None,
    backend: ExecutionBackend | None = None,
) -> dict[str, Any]:
    """Recover one claimed publisher per idle scope without same-process replay."""

    if session_factory is None:
        from kait_os_main.db_models.database import AsyncSessionLocal

        session_factory = AsyncSessionLocal
    if enqueue_execution is None:
        from kait_os_main.services.execution.execution_backend import enqueue_graph_execution

        enqueue_execution = enqueue_graph_execution
    now_ts = now or datetime.now(UTC)
    publisher_generation = _publication_process_generation(process_generation)
    effective_backend = backend or resolve_execution_backend()
    bounded_execution_ids = tuple(
        normalized
        for value in (execution_ids or ())
        if (normalized := _coerce_uuid(value)) is not None
    )
    allowed_execution_ids = set(bounded_execution_ids)
    report: dict[str, Any] = {
        "candidate_count": 0,
        "admitted_count": 0,
        "promoted_count": 0,
        "reenqueue_count": 0,
        "process_loss_reenqueue_count": 0,
        "enqueued_count": 0,
        "selected_execution_ids": [],
        "enqueued_execution_ids": [],
        "enqueue_failures": [],
        "admission_verification_failures": [],
        "suppressed_execution_ids": [],
    }
    async with session_factory() as db:
        candidates = await _startup_scope_candidates(
            db,
            limit=batch_limit,
            backend=effective_backend,
            process_generation=publisher_generation,
            execution_ids=bounded_execution_ids,
        )
        scope_keys: list[tuple[UUID, UUID, UUID]] = []
        seen: set[tuple[UUID, UUID, UUID]] = set()
        for state in candidates:
            scope = _scope_identity(state)
            if scope is not None and scope not in seen:
                seen.add(scope)
                scope_keys.append(scope)
    report["candidate_count"] = len(candidates)

    for user_id, session_id, ai_instance_id in scope_keys:
        selected_id: UUID | None = None
        selected_claim_token: str | None = None
        selected_claim_generation: str | None = None
        was_promoted = False
        was_process_loss_reclaim = False
        selected_is_goal = False
        admission_verification_error: str | None = None
        async with session_factory() as db:
            await _lock_scope(
                db,
                user_id=user_id,
                session_id=session_id,
                ai_instance_id=ai_instance_id,
            )

            candidate_conditions: list[Any] = [
                ExecutionState.user_id == user_id,
                ExecutionState.session_id == session_id,
                ExecutionState.ai_instance_id == ai_instance_id,
                ExecutionState.status == ExecutionStatus.PENDING,
                session_continuation_state_expression() == ADMISSION_STATE_CANDIDATE,
            ]
            if bounded_execution_ids:
                candidate_conditions.append(ExecutionState.execution_id.in_(bounded_execution_ids))
            candidate_result = await db.execute(
                select(ExecutionState)
                .where(*candidate_conditions)
                .order_by(ExecutionState.created_at.asc(), ExecutionState.execution_id.asc())
            )
            for candidate in candidate_result.scalars().all():
                candidate_decision = await admit_session_continuation(
                    db,
                    state=candidate,
                    now=now_ts,
                    process_generation=publisher_generation,
                )
                report["admitted_count"] += 1
                if candidate_decision.state == ADMISSION_STATE_SUPPRESSED:
                    report["suppressed_execution_ids"].append(
                        str(candidate_decision.execution_id)
                    )
                if candidate_decision.should_enqueue and selected_id is None:
                    selected_id = candidate_decision.execution_id
                    selected_claim_token = candidate_decision.publication_claim_token
                    selected_claim_generation = (
                        candidate_decision.publication_process_generation
                    )

            if selected_id is None:
                runnable_conditions: list[Any] = [
                    ExecutionState.user_id == user_id,
                    ExecutionState.session_id == session_id,
                    ExecutionState.ai_instance_id == ai_instance_id,
                    ExecutionState.status == ExecutionStatus.PENDING,
                    session_continuation_state_expression() == ADMISSION_STATE_RUNNABLE,
                    _startup_queue_candidate_expression(
                        backend=effective_backend,
                        process_generation=publisher_generation,
                    ),
                ]
                if bounded_execution_ids:
                    runnable_conditions.append(
                        ExecutionState.execution_id.in_(bounded_execution_ids)
                    )
                runnable_result = await db.execute(
                    select(ExecutionState)
                    .where(*runnable_conditions)
                    .order_by(ExecutionState.created_at.asc(), ExecutionState.execution_id.asc())
                )
                runnable_rows = list(runnable_result.scalars().all())
                consumed_suppressed, runnable_rows = (
                    await _suppress_obsolete_wake_rows_locked(
                        db,
                        rows=runnable_rows,
                        now=now_ts,
                    )
                )
                report["suppressed_execution_ids"].extend(
                    str(value) for value in consumed_suppressed
                )
                pending_wake_blocker = (
                    await _find_goal_blocking_pending_worker_wake(
                        db,
                        user_id=user_id,
                        session_id=session_id,
                        ai_instance_id=ai_instance_id,
                    )
                    if any(_is_goal_continuation(row) for row in runnable_rows)
                    else None
                )
                if pending_wake_blocker is not None:
                    for row in runnable_rows:
                        if not _is_goal_continuation(row):
                            continue
                        _set_marker(
                            row,
                            admission_state=ADMISSION_STATE_DEFERRED,
                            now=now_ts,
                            updates={
                                "queue_state": QUEUE_STATE_NOT_ENQUEUED,
                                **_clear_publication_claim_updates(),
                                "deferred_at": _utc_iso(now_ts),
                                "blocked_by_execution_id": str(
                                    pending_wake_blocker.execution_id
                                ),
                            },
                        )
                    await db.flush()
                runnable = next(
                    (
                        row
                        for row in runnable_rows
                        if pending_wake_blocker is None or not _is_goal_continuation(row)
                    ),
                    None,
                )
                if runnable is not None:
                    runnable_marker = get_session_continuation_admission(runnable)
                    settled_generation = _coerce_text(
                        runnable_marker.get("settled_enqueue_process_generation")
                    )
                    process_loss_reclaim = (
                        effective_backend == ExecutionBackend.LOCAL
                        and _coerce_text(runnable_marker.get("queue_state"))
                        == QUEUE_STATE_ENQUEUED
                        and settled_generation is not None
                        and settled_generation != publisher_generation
                    )
                    runnable_decision = await admit_session_continuation(
                        db,
                        state=runnable,
                        now=now_ts,
                        process_generation=publisher_generation,
                        _allow_local_process_loss_reclaim=process_loss_reclaim,
                    )
                    if runnable_decision.should_enqueue:
                        selected_id = runnable_decision.execution_id
                        selected_claim_token = runnable_decision.publication_claim_token
                        selected_claim_generation = (
                            runnable_decision.publication_process_generation
                        )
                        was_process_loss_reclaim = process_loss_reclaim

            if selected_id is None:
                blocker = await _find_blocking_active_execution(
                    db,
                    user_id=user_id,
                    session_id=session_id,
                    ai_instance_id=ai_instance_id,
                )
                if blocker is None:
                    deferred_rows = await _list_deferred_scope_rows(
                        db,
                        user_id=user_id,
                        session_id=session_id,
                        ai_instance_id=ai_instance_id,
                    )
                    if deferred_rows:
                        consumed_suppressed, deferred_rows = (
                            await _suppress_obsolete_wake_rows_locked(
                                db,
                                rows=deferred_rows,
                                now=now_ts,
                            )
                        )
                        report["suppressed_execution_ids"].extend(
                            str(value) for value in consumed_suppressed
                        )
                        if not deferred_rows:
                            await db.flush()
                        pending_wake_blocker = await _find_goal_blocking_pending_worker_wake(
                            db,
                            user_id=user_id,
                            session_id=session_id,
                            ai_instance_id=ai_instance_id,
                        )
                        eligible_rows = (
                            [row for row in deferred_rows if not _is_goal_continuation(row)]
                            if pending_wake_blocker is not None
                            else deferred_rows
                        )
                        promoted = eligible_rows[0] if eligible_rows else None
                        promoted_id = (
                            _coerce_uuid(promoted.execution_id)
                            if promoted is not None
                            else None
                        )
                        if bounded_execution_ids and promoted_id not in allowed_execution_ids:
                            promoted = None
                        if promoted is not None:
                            selected_claim_token = _claim_publication(
                                promoted,
                                now=now_ts,
                                process_generation=publisher_generation,
                            )
                            _set_marker(
                                promoted,
                                admission_state=ADMISSION_STATE_RUNNABLE,
                                now=now_ts,
                                updates={
                                    "promoted_at": _utc_iso(now_ts),
                                    "promoted_by": "startup_idle_recovery",
                                    "blocked_by_execution_id": None,
                                },
                            )
                            selected_id = _coerce_uuid(promoted.execution_id)
                            selected_claim_generation = publisher_generation
                            was_promoted = selected_id is not None
                            await db.flush()
            if selected_id is not None:
                selected_state = await db.get(ExecutionState, selected_id)
                selected_is_goal = bool(
                    selected_state is not None and _is_goal_continuation(selected_state)
                )
                if selected_is_goal:
                    try:
                        await commit_goal_continuation_admission(
                            db,
                            continuation_state=selected_state,
                        )
                    except Exception as exc:
                        await db.rollback()
                        admission_verification_error = (
                            str(exc) or exc.__class__.__name__
                        )
                        selected_id = None
                        selected_claim_token = None
                        selected_claim_generation = None
                else:
                    await db.commit()
            else:
                await db.commit()

        if admission_verification_error is not None:
            report["admission_verification_failures"].append(
                {
                    "session_id": str(session_id),
                    "error": admission_verification_error,
                }
            )
        if selected_id is None:
            continue
        if selected_claim_token is None or selected_claim_generation is None:
            raise RuntimeError("selected startup continuation is missing its publication claim")
        report["selected_execution_ids"].append(str(selected_id))
        if was_promoted:
            report["promoted_count"] += 1
        else:
            report["reenqueue_count"] += 1
        if was_process_loss_reclaim:
            report["process_loss_reenqueue_count"] += 1
        try:
            await enqueue_execution(str(selected_id))
        except Exception as exc:
            async with session_factory() as db:
                await mark_session_continuation_enqueue_result(
                    db,
                    execution_id=selected_id,
                    claim_token=selected_claim_token,
                    process_generation=selected_claim_generation,
                    error=exc,
                )
                await db.commit()
            report["enqueue_failures"].append(
                {
                    "execution_id": str(selected_id),
                    "error": str(exc) or exc.__class__.__name__,
                }
            )
            continue
        async with session_factory() as db:
            await mark_session_continuation_enqueue_result(
                db,
                execution_id=selected_id,
                claim_token=selected_claim_token,
                process_generation=selected_claim_generation,
                error=None,
            )
            await db.commit()
        report["enqueued_count"] += 1
        report["enqueued_execution_ids"].append(str(selected_id))

    return report


__all__ = [
    "ADMISSION_STATE_CANDIDATE",
    "ADMISSION_STATE_DEFERRED",
    "ADMISSION_STATE_RUNNABLE",
    "ADMISSION_STATE_SUPPRESSED",
    "QUEUE_STATE_ENQUEUED",

    "QUEUE_STATE_ENQUEUE_CLAIMED",
    "QUEUE_STATE_ENQUEUE_FAILED",
    "QUEUE_STATE_NOT_ENQUEUED",
    "SESSION_CONTINUATION_ADMISSION_METADATA_KEY",
    "SESSION_CONTINUATION_PUBLICATION_CLAIM_TTL_SECONDS",

    "PENDING_WORKER_WAKE_CLAIM_METADATA_KEY",
    "PENDING_WORKER_WAKE_DISPOSITION_PARENT_STOPPED_BY_USER",
    "PENDING_WORKER_WAKE_RESERVATION_METADATA_KEY",
    "DelegationResultConsumptionClaimError",
    "SYNC_WAIT_TIMEOUT_PROMOTION_ALREADY_TERMINAL",
    "SYNC_WAIT_TIMEOUT_PROMOTION_ERROR",
    "SYNC_WAIT_TIMEOUT_PROMOTION_INELIGIBLE",
    "SYNC_WAIT_TIMEOUT_PROMOTION_PROMOTED",
    "SessionContinuationAdmissionDecision",
    "SessionContinuationPromotionDecision",
    "SyncWaitTimeoutPromotionDecision",
    "admit_session_continuation",

    "claim_pending_worker_wake_reservation",
    "claim_delegation_result_consumption_for_user",
    "delegation_result_consumption_claim_applicable",
    "commit_goal_continuation_admission",
    "drain_session_continuations_after_terminal",

    "dispose_pending_worker_wake_reservation_for_explicit_stop",
    "get_session_continuation_admission",

    "get_pending_worker_wake_reservation",
    "install_pending_worker_wake_reservation",
    "is_deferred_session_continuation",
    "load_delegation_result_consumption_authority",
    "lock_session_continuation_scope",
    "mark_session_continuation_candidate",
    "mark_session_continuation_enqueue_result",
    "publish_session_continuation_exact_claim",
    "promote_oldest_deferred_continuation",
    "promote_sync_wait_timeout_to_parent_notification",
    "recover_session_continuations_on_startup",
    "suppress_deferred_session_continuations",
    "suppress_consumed_worker_fact_continuation",
    "settle_reserved_worker_wake_for_consumed_result",

    "settle_pending_worker_wake_reservation",
]
