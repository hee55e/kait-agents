"""Neutral bounded execution smoke lifecycle for future ``ai_manager.test`` wiring.

This service deliberately composes the existing execution owners instead of
introducing a smoke-only backend.  The durable order is:

owner-scoped target lookup -> fresh retained personal session + ExecutionState
commit -> canonical execution backend enqueue -> bounded owner-scoped
observation -> state-specific cancellation -> bounded grace observation.

The service is not a public tool/action registration surface.  In particular it
does not use delegation, ``ai_network``, AITester, or direct GraphExecutor calls.
"""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import and_, select

from kait_os_main.core.common.payload_sanitizer import sanitize_visible_payload
from kait_os_main.crud.ai import crud_cognitive_architecture
from kait_os_main.crud.chat import crud_chat_session
from kait_os_main.crud.execution import crud_execution_state
from kait_os_main.db_models.execution_state import ExecutionState, ExecutionStatus
from kait_os_main.services.events.event_bus import get_event_bus
from kait_os_main.services.execution.execution_backend import enqueue_graph_execution
from kait_os_main.services.execution.journal_writer import append_execution_event
from kait_os_main.services.execution.pipeline_interrupted_contract import TERMINAL_EXECUTION_STATUSES
from kait_os_main.services.execution.state_transition_mutator import mark_status_update_state
from kait_os_main.services.execution.status_transition_service import append_status_transition_journal_events

DEFAULT_SMOKE_MESSAGE = (
    "Run a bounded execution smoke test and reply with a concise confirmation "
    "that the AI execution path is operational."
)
RETAINED_SESSION_WARNING = (
    "This smoke execution uses a visible retained personal session because "
    "ChatSession has no canonical temporary, hidden, or expiry field. Cleanup "
    "requires an explicit lifecycle-owner action."
)
MAX_SMOKE_OBSERVATION_SECONDS = 300.0
MAX_SMOKE_CANCEL_GRACE_SECONDS = 60.0
MAX_SMOKE_POLL_INTERVAL_SECONDS = 5.0
MAX_SMOKE_STATE_READ_SECONDS = 5.0

MAX_SMOKE_ENQUEUE_ACK_SECONDS = 10.0
MAX_SMOKE_CANCEL_PUBLISH_ACK_SECONDS = 5.0
_CANCEL_PAYLOAD = {
    "event": "cancel_requested",
    "data": {
        "reason": "User cancelled",
        "normalized_reason": "user_cancelled",
    },
}
_SAFE_ERROR_KEYS = frozenset(
    {
        "message",
        "reason",
        "reason_category",
        "normalized_reason",
        "error_category",
        "error_type",
        "recoverable",
        "explicit_user_action",
        "code",
        "status",
    }
)

SessionScope = Callable[[], Any]
LookupTarget = Callable[[Any, UUID, UUID], Awaitable[Any | None]]
UpsertSession = Callable[..., Awaitable[Any]]
CreateExecutionState = Callable[..., Awaitable[Any]]
EnqueueExecution = Callable[[str], Awaitable[None]]
GetExecutionStateForUser = Callable[[Any, UUID, UUID], Awaitable[Any | None]]
GetSession = Callable[[Any, UUID], Awaitable[Any | None]]
CancelPendingExecution = Callable[[Any, UUID, UUID], Awaitable[bool]]
PublishRunningCancel = Callable[[UUID, Mapping[str, Any]], Awaitable[None]]
MarkEnqueueFailed = Callable[
    [Any, UUID, UUID, Exception, datetime],
    Awaitable["EnqueueFailureResolution"],
]
Sleep = Callable[[float], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class AIManagerSmokeRequest:
    owner_user_id: UUID
    target_ai_instance_id: UUID
    user_message: str = DEFAULT_SMOKE_MESSAGE
    observation_timeout_seconds: float = 30.0
    cancel_grace_seconds: float = 5.0
    poll_interval_seconds: float = 0.25
    stable_session_id: UUID | None = None
    stable_execution_id: UUID | None = None


@dataclass(slots=True)
class SmokeTargetReceipt:
    requested_ai_instance_id: UUID
    owner_scoped_admitted: bool = False


@dataclass(slots=True)
class SmokeSessionReceipt:
    session_id: UUID | None = None
    visibility: str = "visible"
    retained: bool = False
    retention_warning: str = RETAINED_SESSION_WARNING


@dataclass(slots=True)
class SmokeExecutionReceipt:
    execution_id: UUID | None = None
    status: str | None = None
    terminal: bool = False


@dataclass(slots=True)
class SmokeAdmissionReceipt:
    committed: bool = False
    enqueued: bool | None = False
    enqueue_acknowledged: bool | None = None
    enqueue_disposition: str = "not_attempted"

    enqueue_ack_timed_out: bool = False
    error: dict[str, Any] | None = None


@dataclass(slots=True)
class SmokeObservationReceipt:
    timeout_seconds: float = 0.0
    observer_timed_out: bool = False
    status_at_deadline: str | None = None
    last_observed_status: str | None = None
    terminal_observed: bool = False
    grace_seconds: float = 0.0
    grace_expired_nonterminal: bool = False

    state_read_timed_out: bool = False


@dataclass(slots=True)
class SmokeCancellationReceipt:
    requested: bool = False
    state_at_request: str | None = None
    mode: str | None = None
    delivered: bool | None = False
    delivery_acknowledged: bool | None = None
    delivery_disposition: str = "not_requested"
    delivery_ack_timed_out: bool = False
    terminal_confirmed: bool = False
    terminal_status: str | None = None
    error: dict[str, Any] | None = None


@dataclass(slots=True)
class SmokeOutcomeReceipt:
    kind: str = "not_started"
    success: bool = False
    safe_final_output: Any = None
    safe_error: dict[str, Any] | None = None


@dataclass(slots=True)
class SmokeTimestampReceipt:
    requested_at: datetime
    admission_committed_at: datetime | None = None
    enqueue_attempted_at: datetime | None = None
    enqueued_at: datetime | None = None
    observation_deadline_at: datetime | None = None
    cancellation_requested_at: datetime | None = None
    terminal_observed_at: datetime | None = None
    finished_at: datetime | None = None


@dataclass(slots=True)
class AIManagerSmokeReceipt:
    owner_user_id: UUID
    target: SmokeTargetReceipt
    session: SmokeSessionReceipt
    execution: SmokeExecutionReceipt
    admission: SmokeAdmissionReceipt
    observation: SmokeObservationReceipt
    cancellation: SmokeCancellationReceipt
    outcome: SmokeOutcomeReceipt
    timestamps: SmokeTimestampReceipt

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible receipt without exposing ORM/runtime objects."""

        return _json_compatible(asdict(self))


@dataclass(frozen=True, slots=True)
class ExecutionSnapshot:
    status: str
    final_output: Any = None
    error_info: Any = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None

    @property
    def terminal(self) -> bool:
        return self.status in TERMINAL_EXECUTION_STATUSES


@dataclass(frozen=True, slots=True)
class EnqueueFailureResolution:
    snapshot: ExecutionSnapshot | None
    terminalized_from_pending: bool


@dataclass(frozen=True, slots=True)
class ObservationResult:
    snapshot: ExecutionSnapshot | None
    deadline_reached: bool
    terminal_observed_on_time: bool
    status_at_deadline: str | None

    state_read_timed_out: bool = False


@dataclass(frozen=True, slots=True)
class SnapshotReadResult:
    snapshot: ExecutionSnapshot | None
    timed_out: bool = False


@dataclass(frozen=True, slots=True)
class AIManagerSmokeAdapters:
    session_scope: SessionScope
    lookup_target: LookupTarget
    upsert_session: UpsertSession
    create_execution_state: CreateExecutionState
    get_session: GetSession
    enqueue_execution: EnqueueExecution
    get_execution_state_for_user: GetExecutionStateForUser
    cancel_pending_execution: CancelPendingExecution
    publish_running_cancel: PublishRunningCancel
    mark_enqueue_failed: MarkEnqueueFailed
    uuid_factory: Callable[[], UUID] = uuid4
    now: Callable[[], datetime] = lambda: datetime.now(UTC)
    monotonic: Callable[[], float] = time.monotonic
    sleep: Sleep = asyncio.sleep


@asynccontextmanager
async def _default_session_scope() -> AsyncIterator[Any]:
    from kait_os_main.db_models.database import AsyncSessionLocal

    async with AsyncSessionLocal() as db:
        yield db


async def _default_lookup_target(db: Any, target_ai_instance_id: UUID, owner_user_id: UUID) -> Any | None:
    return await crud_cognitive_architecture.get_ai_instance(
        db,
        target_ai_instance_id,
        user_id=owner_user_id,
    )


async def _default_publish_running_cancel(execution_id: UUID, payload: Mapping[str, Any]) -> None:
    bus = get_event_bus()
    async with bus:
        await bus.publish(str(execution_id), dict(payload))


async def _default_cancel_pending_execution(db: Any, execution_id: UUID, owner_user_id: UUID) -> bool:
    """Cancel only while the owner-scoped row is still PENDING.

    ``crud_execution_state.cancel_execution`` intentionally accepts both PENDING
    and RUNNING states.  The smoke observer must never use that broad mutation
    after a worker claim, so this adapter acquires the existing continuation
    scope lock first, then row-locks and rechecks PENDING before invoking the
    canonical CRUD (including its continuation-suppression side effects).
    """

    initial = await crud_execution_state.get_execution_state_for_user(db, execution_id, owner_user_id)
    if initial is None or _status_text(getattr(initial, "status", None)) != ExecutionStatus.PENDING:
        return False

    state_session_id = getattr(initial, "session_id", None)
    state_ai_instance_id = getattr(initial, "ai_instance_id", None)

    # The first read is identity discovery only. End that transaction before the
    # protected lock/reload so SQLite and other snapshot-isolated paths cannot
    # reuse a stale PENDING view after a worker claim commits.
    await db.rollback()
    if state_session_id is not None and state_ai_instance_id is not None:
        from kait_os_main.services.execution.session_continuation_admission import (
            lock_session_continuation_scope,
        )

        await lock_session_continuation_scope(
            db,
            user_id=owner_user_id,
            session_id=state_session_id,
            ai_instance_id=state_ai_instance_id,
        )

    result = await db.execute(
        select(ExecutionState)
        .where(
            and_(
                ExecutionState.execution_id == execution_id,
                ExecutionState.user_id == owner_user_id,
            )
        )
        .with_for_update()
    )
    locked = result.scalar_one_or_none()
    if locked is None or _status_text(getattr(locked, "status", None)) != ExecutionStatus.PENDING:
        return False

    return await crud_execution_state.cancel_execution(
        db=db,
        execution_id=execution_id,
        user_id=owner_user_id,
        reason="user_cancelled",
        reason_category="cancel",
        message="User cancelled",
    )


async def _default_mark_enqueue_failed(
    db: Any,
    execution_id: UUID,
    owner_user_id: UUID,
    exc: Exception,
    timestamp: datetime,
) -> EnqueueFailureResolution:
    """Terminalize only a still-PENDING execution after an ambiguous enqueue error.

    An enqueue exception does not prove that the queue rejected the job.  The
    backend may have accepted it and lost only the acknowledgement.  Acquire the
    same continuation-scope lock used by cancellation, refresh the owner-scoped
    row under a row lock, and append FAILED journal facts only when PENDING is
    still the protected durable state.  RUNNING or terminal state remains worker
    owned and is returned as acknowledgement ambiguity.
    """

    initial = await crud_execution_state.get_execution_state_for_user(db, execution_id, owner_user_id)
    if initial is None:
        return EnqueueFailureResolution(snapshot=None, terminalized_from_pending=False)

    state_session_id = getattr(initial, "session_id", None)
    state_ai_instance_id = getattr(initial, "ai_instance_id", None)

    # Release the discovery snapshot before acquiring the continuation/row
    # protection and reloading current durable status.
    await db.rollback()
    if state_session_id is not None and state_ai_instance_id is not None:
        from kait_os_main.services.execution.session_continuation_admission import (
            lock_session_continuation_scope,
        )

        await lock_session_continuation_scope(
            db,
            user_id=owner_user_id,
            session_id=state_session_id,
            ai_instance_id=state_ai_instance_id,
        )

    result = await db.execute(
        select(ExecutionState)
        .where(
            and_(
                ExecutionState.execution_id == execution_id,
                ExecutionState.user_id == owner_user_id,
            )
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    state = result.scalar_one_or_none()
    if state is None:
        return EnqueueFailureResolution(snapshot=None, terminalized_from_pending=False)
    if _status_text(getattr(state, "status", None)) != ExecutionStatus.PENDING:
        return EnqueueFailureResolution(
            snapshot=_snapshot_from_state(state),
            terminalized_from_pending=False,
        )

    error_info = {
        "message": "Execution backend enqueue failed",
        "reason": "enqueue_failed",
        "reason_category": "infrastructure",
        "error_type": type(exc).__name__,
        "recoverable": True,
    }
    await append_status_transition_journal_events(
        append_event=partial(append_execution_event, db),
        execution_id=str(execution_id),
        source="ai_manager_smoke",
        session_id=getattr(state, "session_id", None),
        ai_instance_id=getattr(state, "ai_instance_id", None),
        user_id=owner_user_id,
        turn_id=None,
        previous_status=ExecutionStatus.PENDING,
        status=ExecutionStatus.FAILED,
        error_info=error_info,
        error_traceback=None,
        final_output=None,
        reason="enqueue_failed",
        reason_category="infrastructure",
    )
    mark_status_update_state(
        state,
        status=ExecutionStatus.FAILED,
        timestamp=timestamp,
        error_info=error_info,
        error_traceback=None,
    )
    await db.flush()
    return EnqueueFailureResolution(
        snapshot=_snapshot_from_state(state),
        terminalized_from_pending=True,
    )


def default_ai_manager_smoke_adapters() -> AIManagerSmokeAdapters:
    """Build adapters bound to the repository's real lifecycle owners."""

    return AIManagerSmokeAdapters(
        session_scope=_default_session_scope,
        lookup_target=_default_lookup_target,
        upsert_session=crud_chat_session.upsert_session,
        create_execution_state=crud_execution_state.create_execution_state,
        get_session=crud_chat_session.get_session,
        enqueue_execution=enqueue_graph_execution,
        get_execution_state_for_user=crud_execution_state.get_execution_state_for_user,
        cancel_pending_execution=_default_cancel_pending_execution,
        publish_running_cancel=_default_publish_running_cancel,
        mark_enqueue_failed=_default_mark_enqueue_failed,
    )


async def run_ai_manager_smoke_execution(
    request: AIManagerSmokeRequest,
    *,
    adapters: AIManagerSmokeAdapters | None = None,
) -> AIManagerSmokeReceipt:
    """Run one owner-user bounded smoke execution and return one unified receipt."""

    _validate_request(request)
    runtime = adapters or default_ai_manager_smoke_adapters()
    requested_at = _utc(runtime.now())
    receipt = AIManagerSmokeReceipt(
        owner_user_id=request.owner_user_id,
        target=SmokeTargetReceipt(requested_ai_instance_id=request.target_ai_instance_id),
        session=SmokeSessionReceipt(),
        execution=SmokeExecutionReceipt(),
        admission=SmokeAdmissionReceipt(),
        observation=SmokeObservationReceipt(
            timeout_seconds=request.observation_timeout_seconds,
            grace_seconds=request.cancel_grace_seconds,
        ),
        cancellation=SmokeCancellationReceipt(),
        outcome=SmokeOutcomeReceipt(),
        timestamps=SmokeTimestampReceipt(requested_at=requested_at),
    )

    execution_id: UUID | None = None
    try:
        async with runtime.session_scope() as db:
            try:
                target = await runtime.lookup_target(
                    db,
                    request.target_ai_instance_id,
                    request.owner_user_id,
                )
                if target is None:
                    receipt.outcome.kind = "target_unavailable"
                    receipt.outcome.safe_error = {
                        "message": "Target AI is unavailable to the requesting owner"
                    }
                    return _finish(receipt, runtime)

                receipt.target.owner_scoped_admitted = True
                stable_identity = request.stable_session_id is not None
                session_id = request.stable_session_id or runtime.uuid_factory()
                execution_id = request.stable_execution_id or runtime.uuid_factory()
                receipt.session.session_id = session_id
                receipt.session.retained = True
                receipt.execution.execution_id = execution_id

                existing_state = None
                if stable_identity:
                    existing_state = await runtime.get_execution_state_for_user(
                        db,
                        execution_id,
                        request.owner_user_id,
                    )
                if existing_state is not None:
                    if (
                        getattr(existing_state, "session_id", None) != session_id
                        or getattr(existing_state, "ai_instance_id", None) != request.target_ai_instance_id
                        or getattr(existing_state, "user_id", None) != request.owner_user_id
                        or not _matches_smoke_identity(getattr(existing_state, "input_data", None), request)
                    ):
                        raise ValueError("Stable smoke execution identity collides with another execution")
                    existing_session = await runtime.get_session(db, session_id)
                    if (
                        existing_session is None
                        or getattr(existing_session, "user_id", None) != request.owner_user_id
                        or getattr(existing_session, "ai_instance_id", None) != request.target_ai_instance_id
                    ):
                        raise ValueError("Stable smoke session identity is unavailable or mismatched")
                    snapshot = _snapshot_from_state(existing_state)
                    _apply_snapshot(receipt, snapshot)
                    receipt.admission.committed = True
                    receipt.admission.enqueued = None
                    receipt.admission.enqueue_acknowledged = None
                    receipt.admission.enqueue_disposition = "resumed_existing"
                    receipt.timestamps.admission_committed_at = _utc(runtime.now())
                    await db.commit()
                else:
                    existing_session = await runtime.get_session(db, session_id) if stable_identity else None
                    if existing_session is not None:
                        if (
                            getattr(existing_session, "user_id", None) != request.owner_user_id
                            or getattr(existing_session, "ai_instance_id", None) != request.target_ai_instance_id
                        ):
                            raise ValueError("Stable smoke session identity collides with another session")
                        raise ValueError("Stable smoke session exists without its matching execution")
                    session_name = f"AI manager smoke test (retained) - {str(execution_id)[:8]}"
                    await runtime.upsert_session(
                        db,
                        session_id=session_id,
                        user_id=request.owner_user_id,
                        ai_instance_id=request.target_ai_instance_id,
                        name=session_name,
                        summary=(
                            "Bounded execution smoke session. Retained because no canonical "
                            "temporary-session lifecycle field exists."
                        ),
                    )
                    await runtime.create_execution_state(
                        db,
                        execution_id=execution_id,
                        session_id=session_id,
                        ai_instance_id=request.target_ai_instance_id,
                        user_id=request.owner_user_id,
                        input_data=_build_input_data(request),
                    )
                    await db.commit()
                    receipt.admission.committed = True
                    receipt.execution.status = ExecutionStatus.PENDING
                    receipt.timestamps.admission_committed_at = _utc(runtime.now())
            except Exception:
                await db.rollback()
                raise
    except Exception as exc:
        receipt.admission.error = _safe_exception("Smoke execution admission failed", exc)
        receipt.outcome.kind = "admission_failed"
        receipt.outcome.safe_error = receipt.admission.error
        return _finish(receipt, runtime)

    assert execution_id is not None
    if receipt.admission.enqueue_disposition == "resumed_existing":
        resumed = await _read_snapshot_bounded(runtime, execution_id, request.owner_user_id)
        if resumed.timed_out:
            receipt.observation.state_read_timed_out = True
            receipt.outcome.kind = "observer_state_read_timeout"
            receipt.outcome.safe_error = {
                "message": "Owner-scoped execution state read exceeded the bounded smoke read ceiling"
            }
            return _finish(receipt, runtime)
        if resumed.snapshot is None:
            receipt.outcome.kind = "execution_unavailable"
            receipt.outcome.safe_error = {
                "message": "Stable smoke execution became unavailable during resume"
            }
            return _finish(receipt, runtime)
        _apply_snapshot(receipt, resumed.snapshot)
        if resumed.snapshot.terminal:
            receipt.timestamps.terminal_observed_at = _utc(runtime.now())
            _set_terminal_outcome(receipt, resumed.snapshot, after_observer_deadline=False)
            return _finish(receipt, runtime)

    if receipt.admission.enqueue_disposition != "resumed_existing":
        receipt.timestamps.enqueue_attempted_at = _utc(runtime.now())
        receipt.admission.enqueue_disposition = "attempting"
        try:
            await asyncio.wait_for(
                runtime.enqueue_execution(str(execution_id)),
                timeout=MAX_SMOKE_ENQUEUE_ACK_SECONDS,
            )
            receipt.admission.enqueued = True
            receipt.admission.enqueue_acknowledged = True
            receipt.admission.enqueue_disposition = "acknowledged"
            receipt.timestamps.enqueued_at = _utc(runtime.now())
        except Exception as exc:
            failure_error = _safe_exception("Execution backend enqueue acknowledgement failed", exc)

            receipt.admission.enqueue_ack_timed_out = isinstance(exc, TimeoutError)
            receipt.admission.error = failure_error
            receipt.admission.enqueued = None
            receipt.admission.enqueue_acknowledged = False
            receipt.admission.enqueue_disposition = "acknowledgement_ambiguous"
            try:
                async with runtime.session_scope() as db:
                    try:
                        resolution = await runtime.mark_enqueue_failed(
                            db,
                            execution_id,
                            request.owner_user_id,
                            exc,
                            _utc(runtime.now()),
                        )
                        if resolution.snapshot is None:
                            raise RuntimeError("Committed execution row was not found after enqueue acknowledgement failure")
                        if resolution.terminalized_from_pending:
                            await db.commit()
                        else:
                            await db.rollback()
                    except Exception:
                        await db.rollback()
                        raise
                if resolution.terminalized_from_pending:
                    snapshot = resolution.snapshot
                    # Durable PENDING admission was closed, but backend acceptance is
                    # still unknowable when only its acknowledgement failed.
                    receipt.admission.enqueued = None
                    receipt.admission.enqueue_disposition = "unacknowledged_terminalized_from_pending"
                    _apply_snapshot(receipt, snapshot, terminal_observed_at=_utc(runtime.now()))
                    receipt.outcome.kind = "enqueue_failed"
                    receipt.outcome.safe_error = _safe_error_info(snapshot.error_info) or failure_error
                    return _finish(receipt, runtime)
                _apply_snapshot(receipt, resolution.snapshot)
            except Exception as persistence_exc:
                receipt.outcome.kind = "enqueue_failure_persistence_failed"
                receipt.outcome.safe_error = _safe_exception(
                    "Execution enqueue acknowledgement failed and durable state reconciliation could not be confirmed",
                    persistence_exc,
                )
                return _finish(receipt, runtime)

    receipt.timestamps.observation_deadline_at = _utc(runtime.now()) + timedelta(
        seconds=request.observation_timeout_seconds
    )
    observation = await _observe(
        runtime,
        execution_id=execution_id,
        owner_user_id=request.owner_user_id,
        timeout_seconds=request.observation_timeout_seconds,
        poll_interval_seconds=request.poll_interval_seconds,
    )
    snapshot = observation.snapshot
    receipt.observation.observer_timed_out = observation.deadline_reached
    receipt.observation.status_at_deadline = observation.status_at_deadline
    receipt.observation.state_read_timed_out = observation.state_read_timed_out
    if observation.state_read_timed_out:
        if snapshot is not None:
            _apply_snapshot(receipt, snapshot)
        receipt.outcome.kind = "observer_state_read_timeout"
        receipt.outcome.safe_error = {
            "message": "Owner-scoped execution state read exceeded the bounded smoke read ceiling"
        }
        return _finish(receipt, runtime)
    if snapshot is None:
        receipt.outcome.kind = "execution_unavailable"
        receipt.outcome.safe_error = {
            "message": "Owner-scoped execution state became unavailable during observation"
        }
        return _finish(receipt, runtime)

    _apply_snapshot(receipt, snapshot)
    if snapshot.terminal:
        receipt.timestamps.terminal_observed_at = _utc(runtime.now())
        _set_terminal_outcome(
            receipt,
            snapshot,
            after_observer_deadline=not observation.terminal_observed_on_time,
        )
        return _finish(receipt, runtime)

    current_read = await _read_snapshot_bounded(runtime, execution_id, request.owner_user_id)
    if current_read.timed_out:
        receipt.observation.state_read_timed_out = True
        receipt.outcome.kind = "observer_state_read_timeout"
        receipt.outcome.safe_error = {
            "message": "Owner-scoped execution state read exceeded the bounded smoke read ceiling before cancellation"
        }
        return _finish(receipt, runtime)
    current = current_read.snapshot
    if current is None:
        receipt.outcome.kind = "execution_unavailable"
        receipt.outcome.safe_error = {
            "message": "Owner-scoped execution state became unavailable before cancellation"
        }
        return _finish(receipt, runtime)
    _apply_snapshot(receipt, current)

    if current.terminal:
        receipt.timestamps.terminal_observed_at = _utc(runtime.now())
        _set_terminal_outcome(receipt, current, after_observer_deadline=True)
        return _finish(receipt, runtime)

    await _request_state_specific_cancel(
        runtime,
        receipt,
        execution_id=execution_id,
        owner_user_id=request.owner_user_id,
        initial_status=current.status,
    )

    grace_observation = await _observe(
        runtime,
        execution_id=execution_id,
        owner_user_id=request.owner_user_id,
        timeout_seconds=request.cancel_grace_seconds,
        poll_interval_seconds=request.poll_interval_seconds,
    )
    grace_snapshot = grace_observation.snapshot
    receipt.observation.state_read_timed_out = bool(
        receipt.observation.state_read_timed_out or grace_observation.state_read_timed_out
    )
    if grace_observation.state_read_timed_out:
        if grace_snapshot is not None:
            _apply_snapshot(receipt, grace_snapshot)
        receipt.outcome.kind = "cancel_confirmation_read_timeout"
        receipt.outcome.safe_error = {
            "message": "Owner-scoped execution state read exceeded the bounded smoke read ceiling during cancellation grace"
        }
        return _finish(receipt, runtime)
    if grace_snapshot is None:
        receipt.outcome.kind = "execution_unavailable_after_cancel"
        receipt.outcome.safe_error = {
            "message": "Owner-scoped execution state became unavailable during cancellation grace"
        }
        return _finish(receipt, runtime)

    _apply_snapshot(receipt, grace_snapshot)
    receipt.cancellation.terminal_confirmed = grace_snapshot.terminal
    receipt.cancellation.terminal_status = grace_snapshot.status if grace_snapshot.terminal else None
    receipt.observation.grace_expired_nonterminal = bool(
        grace_observation.deadline_reached and not grace_snapshot.terminal
    )
    if grace_snapshot.terminal:
        receipt.timestamps.terminal_observed_at = _utc(runtime.now())
        _set_terminal_outcome(receipt, grace_snapshot, after_observer_deadline=True)
    elif receipt.cancellation.requested and receipt.cancellation.delivered is None:
        receipt.outcome.kind = "cancel_delivery_acknowledgement_ambiguous"
        receipt.outcome.safe_error = receipt.cancellation.error or {
            "message": "Cancellation delivery acknowledgement is ambiguous; execution remains active"
        }
    elif receipt.cancellation.requested and receipt.cancellation.delivered is False:
        receipt.outcome.kind = "cancel_not_delivered"
        receipt.outcome.safe_error = receipt.cancellation.error or {
            "message": "Cancellation intent was not delivered; execution remains active"
        }
    else:
        receipt.outcome.kind = "cancel_grace_expired"
        receipt.outcome.safe_error = {
            "message": "Observer deadline and cancellation grace expired while execution remained nonterminal"
        }
    return _finish(receipt, runtime)


async def _request_state_specific_cancel(
    runtime: AIManagerSmokeAdapters,
    receipt: AIManagerSmokeReceipt,
    *,
    execution_id: UUID,
    owner_user_id: UUID,
    initial_status: str,
) -> None:
    receipt.cancellation.state_at_request = initial_status

    if initial_status == ExecutionStatus.PENDING:
        receipt.cancellation.requested = True
        receipt.cancellation.mode = "pending_direct"

        receipt.cancellation.delivery_disposition = "attempting"
        receipt.timestamps.cancellation_requested_at = _utc(runtime.now())
        try:
            async with runtime.session_scope() as db:
                try:
                    delivered = await runtime.cancel_pending_execution(db, execution_id, owner_user_id)
                    if delivered:
                        await db.commit()
                    else:
                        await db.rollback()
                except Exception:
                    await db.rollback()
                    raise
            receipt.cancellation.delivered = bool(delivered)

            receipt.cancellation.delivery_acknowledged = True
            receipt.cancellation.delivery_disposition = (
                "pending_direct_committed" if delivered else "pending_direct_not_applied"
            )
        except Exception as exc:
            receipt.cancellation.delivered = False
            receipt.cancellation.delivery_acknowledged = False
            receipt.cancellation.delivery_disposition = "pending_direct_failed"
            receipt.cancellation.error = _safe_exception("Pending cancellation failed", exc)
            return

        if receipt.cancellation.delivered:
            return

        raced_read = await _read_snapshot_bounded(runtime, execution_id, owner_user_id)
        if raced_read.timed_out:
            receipt.observation.state_read_timed_out = True
            receipt.cancellation.error = {
                "message": "Cancellation state reconciliation exceeded the bounded smoke read ceiling"
            }
            return
        raced = raced_read.snapshot
        if raced is None or raced.terminal:
            return
        if raced.status != ExecutionStatus.RUNNING:
            receipt.cancellation.error = {
                "message": "Execution changed state before pending cancellation"
            }
            return
        receipt.cancellation.state_at_request = raced.status
        receipt.cancellation.mode = "running_signal"

        receipt.cancellation.delivery_disposition = "attempting"

    elif initial_status == ExecutionStatus.RUNNING:
        receipt.cancellation.requested = True
        receipt.cancellation.mode = "running_signal"

        receipt.cancellation.delivery_disposition = "attempting"
        receipt.timestamps.cancellation_requested_at = _utc(runtime.now())
    else:
        return

    try:
        await asyncio.wait_for(
            runtime.publish_running_cancel(execution_id, _CANCEL_PAYLOAD),
            timeout=MAX_SMOKE_CANCEL_PUBLISH_ACK_SECONDS,
        )
        receipt.cancellation.delivered = True
        receipt.cancellation.delivery_acknowledged = True
        receipt.cancellation.delivery_disposition = "acknowledged"
    except TimeoutError as exc:
        receipt.cancellation.delivered = None
        receipt.cancellation.delivery_acknowledged = False
        receipt.cancellation.delivery_ack_timed_out = True
        receipt.cancellation.delivery_disposition = "acknowledgement_ambiguous"
        receipt.cancellation.error = _safe_exception(
            "Cancellation delivery acknowledgement timed out; execution remains worker-owned",
            exc,
        )
    except Exception as exc:
        receipt.cancellation.delivered = False
        receipt.cancellation.delivery_acknowledged = False
        receipt.cancellation.delivery_disposition = "failed"
        receipt.cancellation.error = _safe_exception(
            "Cancellation signal could not be delivered; execution remains worker-owned",
            exc,
        )


async def _observe(
    runtime: AIManagerSmokeAdapters,
    *,
    execution_id: UUID,
    owner_user_id: UUID,
    timeout_seconds: float,
    poll_interval_seconds: float,
) -> ObservationResult:
    """Observe within a monotonic deadline and a separate bounded DB-read ceiling.

    A terminal snapshot is on-time only when the read completed strictly before
    the observer deadline.  A completion first seen at or after the deadline is
    returned for truth, but remains an observer timeout rather than smoke success.
    Each database read is additionally capped so a stalled query cannot make this
    helper unbounded.
    """

    deadline = runtime.monotonic() + timeout_seconds
    last_before_deadline: ExecutionSnapshot | None = None
    while True:
        read_result = await _read_snapshot_bounded(runtime, execution_id, owner_user_id)
        if read_result.timed_out:
            read_finished = runtime.monotonic()
            return ObservationResult(
                snapshot=last_before_deadline,
                deadline_reached=read_finished >= deadline,
                terminal_observed_on_time=False,
                status_at_deadline=(
                    last_before_deadline.status if last_before_deadline is not None else None
                ),
                state_read_timed_out=True,
            )

        snapshot = read_result.snapshot
        read_finished = runtime.monotonic()
        if snapshot is None:
            return ObservationResult(
                snapshot=None,
                deadline_reached=read_finished >= deadline,
                terminal_observed_on_time=False,
                status_at_deadline=(
                    last_before_deadline.status if last_before_deadline is not None else None
                ),
            )
        if snapshot.terminal:
            observed_on_time = read_finished < deadline
            return ObservationResult(
                snapshot=snapshot,
                deadline_reached=not observed_on_time,
                terminal_observed_on_time=observed_on_time,
                status_at_deadline=(
                    None
                    if observed_on_time
                    else (
                        last_before_deadline.status
                        if last_before_deadline is not None
                        else None
                    )
                ),
            )
        if read_finished >= deadline:
            return ObservationResult(
                snapshot=snapshot,
                deadline_reached=True,
                terminal_observed_on_time=False,
                status_at_deadline=snapshot.status,
            )

        last_before_deadline = snapshot
        remaining = deadline - runtime.monotonic()
        if remaining <= 0:
            return ObservationResult(
                snapshot=snapshot,
                deadline_reached=True,
                terminal_observed_on_time=False,
                status_at_deadline=snapshot.status,
            )
        await runtime.sleep(min(poll_interval_seconds, remaining))


async def _read_snapshot(
    runtime: AIManagerSmokeAdapters,
    execution_id: UUID,
    owner_user_id: UUID,
) -> ExecutionSnapshot | None:
    async with runtime.session_scope() as db:
        state = await runtime.get_execution_state_for_user(db, execution_id, owner_user_id)
        return _snapshot_from_state(state) if state is not None else None


async def _read_snapshot_bounded(
    runtime: AIManagerSmokeAdapters,
    execution_id: UUID,
    owner_user_id: UUID,
) -> SnapshotReadResult:
    try:
        snapshot = await asyncio.wait_for(
            _read_snapshot(runtime, execution_id, owner_user_id),
            timeout=MAX_SMOKE_STATE_READ_SECONDS,
        )
    except TimeoutError:
        return SnapshotReadResult(snapshot=None, timed_out=True)
    return SnapshotReadResult(snapshot=snapshot)


def _build_input_data(request: AIManagerSmokeRequest) -> dict[str, Any]:
    owner_id = str(request.owner_user_id)
    return {
        "user_message": request.user_message.strip(),
        "attachments": [],
        "input_type": "text",
        "source": "human_input",
        "metadata": {
            "source": "human_input",
            "actor": {
                "kind": "owner_user",
                "id": owner_id,
                "account_id": owner_id,
                "origin": "human_input",
            },
            "ai_manager_smoke": {
                "kind": "bounded_execution_smoke",
                "retained_personal_session": True,
                "retention_warning": RETAINED_SESSION_WARNING,
                "target_ai_instance_id": str(request.target_ai_instance_id),
                "stable_execution_id": (
                    str(request.stable_execution_id) if request.stable_execution_id is not None else None
                ),
            },
        },
    }


def _matches_smoke_identity(input_data: Any, request: AIManagerSmokeRequest) -> bool:
    if not isinstance(input_data, Mapping):
        return False
    metadata = input_data.get("metadata") if isinstance(input_data.get("metadata"), Mapping) else {}
    smoke = metadata.get("ai_manager_smoke") if isinstance(metadata.get("ai_manager_smoke"), Mapping) else {}
    return bool(
        smoke.get("kind") == "bounded_execution_smoke"
        and str(smoke.get("target_ai_instance_id") or "") == str(request.target_ai_instance_id)
        and str(input_data.get("user_message") or "").strip() == request.user_message.strip()
    )


def _snapshot_from_state(state: Any) -> ExecutionSnapshot:
    return ExecutionSnapshot(
        status=_status_text(getattr(state, "status", None)),
        final_output=getattr(state, "final_output", None),
        error_info=getattr(state, "error_info", None),
        created_at=getattr(state, "created_at", None),
        updated_at=getattr(state, "updated_at", None),
        started_at=getattr(state, "started_at", None),
        completed_at=getattr(state, "completed_at", None),
    )


def _apply_snapshot(
    receipt: AIManagerSmokeReceipt,
    snapshot: ExecutionSnapshot,
    *,
    terminal_observed_at: datetime | None = None,
) -> None:
    receipt.execution.status = snapshot.status
    receipt.execution.terminal = snapshot.terminal
    receipt.observation.last_observed_status = snapshot.status
    receipt.observation.terminal_observed = snapshot.terminal
    if terminal_observed_at is not None:
        receipt.timestamps.terminal_observed_at = terminal_observed_at


def _set_terminal_outcome(
    receipt: AIManagerSmokeReceipt,
    snapshot: ExecutionSnapshot,
    *,
    after_observer_deadline: bool,
) -> None:
    receipt.outcome.safe_final_output = _safe_value(snapshot.final_output)
    receipt.outcome.safe_error = _safe_error_info(snapshot.error_info)
    status = snapshot.status
    if status == ExecutionStatus.COMPLETED:
        receipt.outcome.kind = (
            "completed_after_observer_deadline" if after_observer_deadline else "completed"
        )
        receipt.outcome.success = not after_observer_deadline
    elif status == ExecutionStatus.FAILED:
        receipt.outcome.kind = "failed_after_observer_deadline" if after_observer_deadline else "failed"
    elif status == ExecutionStatus.TIMEOUT:
        # This label is used only when the durable execution row itself says TIMEOUT.
        receipt.outcome.kind = "execution_timeout"
    elif status == ExecutionStatus.INTERRUPTED:
        receipt.outcome.kind = (
            "cancelled_after_observer_deadline"
            if after_observer_deadline and receipt.cancellation.requested
            else "interrupted"
        )


def _finish(receipt: AIManagerSmokeReceipt, runtime: AIManagerSmokeAdapters) -> AIManagerSmokeReceipt:
    receipt.timestamps.finished_at = _utc(runtime.now())
    return receipt


def _validate_request(request: AIManagerSmokeRequest) -> None:
    if not request.user_message.strip():
        raise ValueError("user_message must not be empty")
    if (request.stable_session_id is None) != (request.stable_execution_id is None):
        raise ValueError("stable_session_id and stable_execution_id must be supplied together")
    _validate_bounded_duration(
        "observation_timeout_seconds",
        request.observation_timeout_seconds,
        minimum=0.0,
        maximum=MAX_SMOKE_OBSERVATION_SECONDS,
    )
    _validate_bounded_duration(
        "cancel_grace_seconds",
        request.cancel_grace_seconds,
        minimum=0.0,
        maximum=MAX_SMOKE_CANCEL_GRACE_SECONDS,
    )
    _validate_bounded_duration(
        "poll_interval_seconds",
        request.poll_interval_seconds,
        minimum=0.0,
        maximum=MAX_SMOKE_POLL_INTERVAL_SECONDS,
        minimum_inclusive=False,
    )


def _validate_bounded_duration(
    name: str,
    value: float,
    *,
    minimum: float,
    maximum: float,
    minimum_inclusive: bool = True,
) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be an int or float")
    normalized = float(value)
    if not math.isfinite(normalized):
        raise ValueError(f"{name} must be finite")
    below_minimum = normalized < minimum if minimum_inclusive else normalized <= minimum
    if below_minimum or normalized > maximum:
        lower_text = f">= {minimum}" if minimum_inclusive else f"> {minimum}"
        raise ValueError(f"{name} must be {lower_text} and <= {maximum}")


def _status_text(status: Any) -> str:
    value = getattr(status, "value", status)
    return str(value or "").strip().lower()


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _safe_exception(message: str, exc: Exception) -> dict[str, Any]:
    return _safe_value(
        {
            "message": message,
            "error_type": type(exc).__name__,
        }
    )


def _safe_error_info(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if isinstance(value, Mapping):
        filtered = {
            str(key): item
            for key, item in value.items()
            if str(key) in _SAFE_ERROR_KEYS
        }
        safe = _safe_value(filtered)
        return safe or {"message": "Execution ended with error metadata"}
    return _safe_value({"message": value})


def _safe_value(value: Any) -> Any:
    sanitized = sanitize_visible_payload(value, max_text_len=8_000)
    return _bounded_visible_value(sanitized)


def _bounded_visible_value(value: Any, *, depth: int = 0) -> Any:
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return _safe_text(value, limit=8_000)
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime):
        return _utc(value).isoformat()
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<{len(value)} bytes>"
    if depth >= 5:
        return "<nested value omitted>"
    if isinstance(value, Mapping):
        return {
            _safe_text(key, limit=256): _bounded_visible_value(item, depth=depth + 1)
            for key, item in list(value.items())[:100]
        }
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return [_bounded_visible_value(item, depth=depth + 1) for item in list(value)[:100]]
    return _safe_text(value, limit=1_000)


def _safe_text(value: Any, *, limit: int) -> str:
    text = str(value)
    if len(text) <= limit:
        return text
    return f"{text[:limit]}...<truncated>"


def _json_compatible(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _json_compatible(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json_compatible(item) for item in value]
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime):
        return _utc(value).isoformat()
    return value


__all__ = [
    "AIManagerSmokeAdapters",
    "AIManagerSmokeReceipt",
    "AIManagerSmokeRequest",
    "DEFAULT_SMOKE_MESSAGE",
    "RETAINED_SESSION_WARNING",
    "default_ai_manager_smoke_adapters",
    "run_ai_manager_smoke_execution",
]
