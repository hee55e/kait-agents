from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import delete, select

from kait_os_main.core.common.enums import CheckpointNamespace, CheckpointType
from kait_os_main.core.common.interrupted_policy import classify_interrupted_reason
from kait_os_main.core.execution.graph_hitl_transition_contract import (
    GRAPH_HITL_ACTIONABLE_WAIT_TRANSITION_KIND,
    GRAPH_HITL_CHECKPOINT_PARTICIPANT_KIND,
    GRAPH_HITL_VALIDATED_RECEIPT_FIELD,
)
from kait_os_main.services.execution.execution_lease import claim_execution_lease, renew_execution_lease
from kait_os_main.db_models.checkpoint_record import CheckpointRecord
from kait_os_main.db_models.execution_state import ExecutionState, ExecutionStatus
from kait_os_main.services.execution.durable_transition_barrier import (
    DurableParticipantRef,
    DurableTransitionConflict,
    DurableTransitionReceipt,
    DurableTransitionSpec,
    DurableTransitionVerificationRequired,
    ReceiptFreshnessPolicy,
    ReceiptRequirement,
    ReceiptValidationResult,
    commit_transition,
    transition_receipt_from_dict,
    validate_transition_receipt,
)
from kait_os_main.services.execution.liveness_policy import (
    RUNNER_HEARTBEAT_INTERVAL_SECONDS,
    RUNNER_LEASE_TTL_SECONDS,
)
from kait_os_main.services.execution.process_identity import (
    ExecutionProcessIdentity,
    build_execution_process_identity,
)
from kait_os_main.services.execution.session_runnable_slot import (
    SessionRunnableSlotReceipt,
    lock_owned_session_runnable_slot,
    release_session_runnable_slot,
    serialize_sqlite_session_runnable_claim,
)
from kait_os_main.services.execution.state_transition_mutator import (
    mark_completed_state,
    mark_pipeline_interrupted_state,
)
from kait_os_main.services.execution.status_transition_service import (
    append_completed_transition_journal_events,
    append_pipeline_interrupted_transition_journal_events,
    build_terminalized_lease_identity,
)
from kait_os_main.utils.json_utils import clone_json_value, safe_json_dumps

GRAPH_HITL_RESUME_ADMISSION_TRANSITION_KIND = "graph_hitl_resume_admission"
GRAPH_HITL_RESUME_ADMISSION_EVENT_TYPE = "graph_hitl_resume_admission_committed"
GRAPH_HITL_RESUME_ACTOR_COMPONENT = "graph-resume-service"
GRAPH_HITL_RESUME_EXECUTION_PARTICIPANT_KIND = "execution_state"


class GraphHitlResumeAdmissionError(RuntimeError):
    """The checkpoint cannot prove a fresh, exclusive Graph resume actor."""


@dataclass(frozen=True, slots=True)
class GraphHitlResumeAdmissionResult:
    checkpoint_id: str
    execution_id: str
    session_id: str
    user_id: str
    ai_instance_id: str
    turn_id: str | None
    user_decision: str
    modified_input: Any | None
    decision_digest: str
    wait_receipt: DurableTransitionReceipt
    admission_receipt: DurableTransitionReceipt
    lease_owner: str
    process_generation: str
    process_identity: ExecutionProcessIdentity
    session_runnable_slot_receipt: SessionRunnableSlotReceipt


@dataclass(slots=True)
class GraphHitlResumeLifecycle:
    """One in-process settlement coordinator for a claimed Graph resume actor.

    The database receipt remains the authority.  This object only prevents the
    router, pipeline, and GraphExecutor layers of one request from competing to
    terminalize the same exact epoch after authority has already been handed off.
    """

    authority: GraphHitlResumeAdmissionResult
    checkpoint_id: str
    unit_of_work: Any
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False, repr=False)
    _settlement_attempted: bool = field(default=False, init=False, repr=False)
    _settled: bool = field(default=False, init=False, repr=False)
    _settlement_error: BaseException | None = field(default=None, init=False, repr=False)
    _terminal_event_type: str | None = field(default=None, init=False, repr=False)
    _preferred_terminal_event: Any | None = field(default=None, init=False, repr=False)

    @property
    def settlement_attempted(self) -> bool:
        return self._settlement_attempted

    @property
    def settled(self) -> bool:
        return self._settled

    @property
    def needs_terminal_settlement(self) -> bool:
        return not self._settlement_attempted

    @property
    def settlement_error(self) -> BaseException | None:
        return self._settlement_error

    @property
    def terminal_event_type(self) -> str | None:
        return self._terminal_event_type

    def request_terminal(self, event: Any) -> None:
        """Reserve the root-cause terminal event before cancelling lower layers."""

        if not self._settlement_attempted and self._preferred_terminal_event is None:
            self._preferred_terminal_event = event

    async def settle(self, event: Any) -> bool:
        """Commit terminal state at most once for this request-local lifecycle."""

        async with self._lock:
            if self._settlement_attempted:
                if self._settled:
                    return False
                raise GraphHitlResumeAdmissionError(
                    "graph resume terminal settlement previously failed"
                ) from self._settlement_error

            effective_event = self._preferred_terminal_event or event
            self._settlement_attempted = True
            self._terminal_event_type = _event_type_text(effective_event)
            try:
                await terminalize_graph_hitl_resume_actor(
                    authority=self.authority,
                    event=effective_event,
                    checkpoint_id=self.checkpoint_id,
                    unit_of_work=self.unit_of_work,
                )
            except BaseException as exc:
                self._settlement_error = exc
                raise
            self._settled = True
            return True


def _text(value: Any) -> str | None:
    normalized = str(value or "").strip()
    return normalized or None



def _canonical_json_digest(value: Any) -> str:
    payload = safe_json_dumps(
        clone_json_value(value),
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def normalize_graph_resume_decision(
    *,
    user_response: Mapping[str, Any] | None,
    approved: bool | None,
) -> tuple[str, Any | None, str]:
    """Match the low-level Graph resolver and bind the semantic decision to a digest."""

    response = dict(user_response) if isinstance(user_response, Mapping) else None
    if approved is False or (response and response.get("approved") is False):
        user_decision = "reject"
    elif response and "modified_input" in response:
        user_decision = "modify"
    else:
        user_decision = "approve"
    modified_input = response.get("modified_input") if response else None
    digest = _canonical_json_digest(
        {
            "user_decision": user_decision,
            "modified_input": modified_input,
        }
    )
    return user_decision, modified_input, digest


def _extract_execution_turn_id(state: ExecutionState) -> str | None:
    input_data = getattr(state, "input_data", None)
    if not isinstance(input_data, Mapping):
        return None
    turn_id = _text(input_data.get("turn_id"))
    if turn_id:
        return turn_id
    metadata = input_data.get("metadata")
    return _text(metadata.get("turn_id")) if isinstance(metadata, Mapping) else None


def _is_hitl_execution_state(state: ExecutionState | None) -> bool:
    if state is None or _text(getattr(state, "status", None)) != ExecutionStatus.INTERRUPTED:
        return False
    error_info = getattr(state, "error_info", None)
    if not isinstance(error_info, Mapping):
        return False
    for key in ("reason_category", "normalized_reason", "reason"):
        reason = _text(error_info.get(key))
        if reason:
            return reason.lower() == "hitl"
    return False


def _require_identity(value: Any, *, field_name: str) -> str:
    normalized = _text(value)
    if normalized is None:
        raise GraphHitlResumeAdmissionError(f"{field_name} is missing")
    return normalized


async def verify_graph_hitl_checkpoint_participant(
    db: Any,
    ref: DurableParticipantRef,
) -> bool:
    """Verify that the receipt still owns the persisted resumable Graph checkpoint."""

    if (
        ref.kind != GRAPH_HITL_CHECKPOINT_PARTICIPANT_KIND
        or ref.expected_version_or_status != CheckpointType.INTERRUPT.value
    ):
        return False
    result = await db.execute(
        select(CheckpointRecord)
        .where(
            CheckpointRecord.checkpoint_id == ref.stable_id,
            CheckpointRecord.namespace == CheckpointNamespace.GRAPH.value,
        )
        .limit(1)
    )
    record = result.scalar_one_or_none()
    payload = getattr(record, "payload", None)
    if record is None or not isinstance(payload, Mapping):
        return False
    if _text(payload.get("checkpoint_type")) != CheckpointType.INTERRUPT.value:
        return False
    interrupt_info = payload.get("interrupt_info")
    if not isinstance(interrupt_info, Mapping):
        return False
    raw_receipt = interrupt_info.get("durable_transition_receipt")
    try:
        stored_receipt = transition_receipt_from_dict(raw_receipt)
    except (TypeError, ValueError):
        return False

    metadata = getattr(record, "metadata_", None)
    metadata = metadata if isinstance(metadata, Mapping) else {}
    return (
        stored_receipt.transition_kind == GRAPH_HITL_ACTIONABLE_WAIT_TRANSITION_KIND
        and stored_receipt.execution_id == ref.owner_scope
        and stored_receipt.session_id == _text(getattr(record, "session_id", None))
        and stored_receipt.user_id == _text(getattr(record, "user_id", None))
        and stored_receipt.ai_instance_id
        == _text(getattr(record, "ai_instance_id", None))
        and _text(metadata.get("transition_kind"))
        == GRAPH_HITL_ACTIONABLE_WAIT_TRANSITION_KIND
        and _text(metadata.get("transition_id")) == stored_receipt.transition_id
        and ref in stored_receipt.participant_refs
    )


def graph_hitl_checkpoint_participant_verifiers() -> dict[str, Any]:
    return {
        GRAPH_HITL_CHECKPOINT_PARTICIPANT_KIND: (
            verify_graph_hitl_checkpoint_participant
        )
    }


async def _load_execution_state(
    unit_of_work: Any,
    *,
    execution_id: str,
) -> ExecutionState | None:
    async with unit_of_work.open("execution.graph_hitl_resume_state_load") as db:
        result = await db.execute(
            select(ExecutionState)
            .where(ExecutionState.execution_id == UUID(execution_id))
            .limit(1)
        )
        return result.scalar_one_or_none()


async def admit_graph_hitl_checkpoint_resume(
    *,
    checkpoint_data: Mapping[str, Any],
    checkpoint_id: Any,
    authenticated_user_id: Any,
    requested_execution_id: Any | None,
    user_response: Mapping[str, Any] | None,
    approved: bool | None,
    unit_of_work: Any,
) -> GraphHitlResumeAdmissionResult:
    """Commit the decision and current-process actor claim before Graph execution."""

    normalized_checkpoint_id = _require_identity(
        checkpoint_id, field_name="checkpoint_id"
    )
    if _text(checkpoint_data.get("checkpoint_id")) != normalized_checkpoint_id:
        raise GraphHitlResumeAdmissionError("checkpoint identity mismatch")

    checkpoint_session_id = _require_identity(
        checkpoint_data.get("session_id"), field_name="checkpoint session_id"
    )
    checkpoint_user_id = _require_identity(
        checkpoint_data.get("user_id"), field_name="checkpoint user_id"
    )
    checkpoint_ai_instance_id = _require_identity(
        checkpoint_data.get("ai_instance_id"), field_name="checkpoint ai_instance_id"
    )
    if checkpoint_user_id != _require_identity(
        authenticated_user_id, field_name="authenticated user_id"
    ):
        raise GraphHitlResumeAdmissionError("authenticated checkpoint owner mismatch")

    checkpoint_state = checkpoint_data.get("state")
    if not isinstance(checkpoint_state, Mapping):
        raise GraphHitlResumeAdmissionError("checkpoint state is missing")
    interrupt_info = checkpoint_state.get("interrupt_info")
    if not isinstance(interrupt_info, Mapping):
        raise GraphHitlResumeAdmissionError("checkpoint interrupt_info is missing")
    try:
        wait_receipt = transition_receipt_from_dict(
            interrupt_info.get("durable_transition_receipt")
        )
    except (TypeError, ValueError) as exc:
        raise GraphHitlResumeAdmissionError(
            "checkpoint durable wait receipt is invalid"
        ) from exc

    execution_id = wait_receipt.execution_id
    if requested_execution_id is not None and _text(requested_execution_id) != execution_id:
        raise GraphHitlResumeAdmissionError("requested execution does not own the checkpoint")
    if (
        wait_receipt.session_id != checkpoint_session_id
        or wait_receipt.user_id != checkpoint_user_id
        or wait_receipt.ai_instance_id != checkpoint_ai_instance_id
    ):
        raise GraphHitlResumeAdmissionError("checkpoint and wait receipt occurrence mismatch")

    live_state = await _load_execution_state(
        unit_of_work,
        execution_id=execution_id,
    )
    if not _is_hitl_execution_state(live_state):
        raise GraphHitlResumeAdmissionError(
            "execution is not in a resumable HITL interrupted state"
        )
    assert live_state is not None
    if (
        _text(live_state.execution_id) != execution_id
        or _text(live_state.session_id) != checkpoint_session_id
        or _text(live_state.user_id) != checkpoint_user_id
        or _text(live_state.ai_instance_id) != checkpoint_ai_instance_id
    ):
        raise GraphHitlResumeAdmissionError(
            "checkpoint, receipt, and live execution owner mismatch"
        )
    turn_id = _extract_execution_turn_id(live_state)
    if wait_receipt.turn_id != turn_id:
        raise GraphHitlResumeAdmissionError("wait receipt turn owner mismatch")

    wait_validation = await validate_graph_hitl_actionable_wait_receipt(
        wait_receipt,
        unit_of_work=unit_of_work,
        expected_execution_id=execution_id,
        expected_session_id=checkpoint_session_id,
        expected_user_id=checkpoint_user_id,
        expected_ai_instance_id=checkpoint_ai_instance_id,
        expected_turn_id=turn_id,
    )
    if not wait_validation.accepted or wait_validation.current_tail_seq is None:
        raise GraphHitlResumeAdmissionError(
            f"graph HITL wait receipt is not fresh: {wait_validation.reason}"
        )

    user_decision, modified_input, decision_digest = normalize_graph_resume_decision(
        user_response=user_response,
        approved=approved,
    )
    process_identity = build_execution_process_identity(
        component=GRAPH_HITL_RESUME_ACTOR_COMPONENT
    )
    admission_identity = _canonical_json_digest(
        {
            "checkpoint_id": normalized_checkpoint_id,
            "wait_execution_id": wait_receipt.execution_id,
            "wait_seq": wait_receipt.committed_seq,
            "wait_idempotency_key": wait_receipt.idempotency_key,
            "decision_digest": decision_digest,
            "predecessor_seq": wait_validation.current_tail_seq,
        }
    )
    participant_ref = DurableParticipantRef(
        kind=GRAPH_HITL_RESUME_EXECUTION_PARTICIPANT_KIND,
        stable_id=execution_id,
        owner_scope=execution_id,
        expected_version_or_status=ExecutionStatus.RUNNING,
        digest=decision_digest,
    )

    resume_slot_receipt: SessionRunnableSlotReceipt | None = None

    async def _claim_resume_actor(db: Any, _spec: DurableTransitionSpec) -> None:
        nonlocal resume_slot_receipt
        claimed = await claim_execution_lease(
            db,
            execution_id=UUID(execution_id),
            lease_owner=process_identity.lease_owner,
            process_generation=process_identity.process_generation,
            lease_ttl_seconds=RUNNER_LEASE_TTL_SECONDS,
        )
        if claimed is None:
            raise DurableTransitionConflict(
                "graph resume actor claim was denied"
            )
        observed_slot_receipt = getattr(
            claimed,
            "_session_runnable_slot_receipt",
            None,
        )
        if not isinstance(observed_slot_receipt, SessionRunnableSlotReceipt):
            raise DurableTransitionConflict(
                "graph resume actor claim omitted session slot epoch receipt"
            )
        resume_slot_receipt = observed_slot_receipt

    try:
        admission_receipt = await commit_transition(
            DurableTransitionSpec(
                transition_kind=GRAPH_HITL_RESUME_ADMISSION_TRANSITION_KIND,
                transition_id=f"graph_hitl_resume:{admission_identity}",
                execution_id=execution_id,
                event_type=GRAPH_HITL_RESUME_ADMISSION_EVENT_TYPE,
                idempotency_key=f"graph-hitl-resume:{admission_identity}",
                data={
                    "checkpoint_id": normalized_checkpoint_id,
                    "user_decision": user_decision,
                    "modified_input": clone_json_value(modified_input),
                    "decision_digest": decision_digest,
                    "caused_by_execution_id": wait_receipt.execution_id,
                    "caused_by_seq": wait_receipt.committed_seq,
                    "caused_by_idempotency_key": wait_receipt.idempotency_key,
                },
                session_id=checkpoint_session_id,
                ai_instance_id=checkpoint_ai_instance_id,
                user_id=checkpoint_user_id,
                turn_id=turn_id,
                source="graph_hitl_resume",
                expected_predecessor_seq=wait_validation.current_tail_seq,
                participant_refs=(participant_ref,),
                process_generation=process_identity.process_generation,
                require_process_generation=True,
            ),
            unit_of_work=unit_of_work,
            pre_journal_participants=(_claim_resume_actor,),
        )
    except (DurableTransitionConflict, DurableTransitionVerificationRequired) as exc:
        raise GraphHitlResumeAdmissionError(str(exc)) from exc

    admission_validation = await validate_transition_receipt(
        admission_receipt,
        requirement=ReceiptRequirement(
            expected_transition_kind=GRAPH_HITL_RESUME_ADMISSION_TRANSITION_KIND,
            expected_execution_id=execution_id,
            expected_session_id=checkpoint_session_id,
            expected_user_id=checkpoint_user_id,
            expected_ai_instance_id=checkpoint_ai_instance_id,
            expected_turn_id=turn_id,
            expected_process_generation=process_identity.process_generation,
            require_current_process_generation=True,
            freshness_policy=ReceiptFreshnessPolicy.EXACT_TAIL,
            required_participant_kinds=frozenset(
                {GRAPH_HITL_RESUME_EXECUTION_PARTICIPANT_KIND}
            ),
        ),
        unit_of_work=unit_of_work,
    )
    wait_successor_validation = await validate_transition_receipt(
        wait_receipt,
        requirement=ReceiptRequirement(
            expected_transition_kind=GRAPH_HITL_ACTIONABLE_WAIT_TRANSITION_KIND,
            expected_execution_id=execution_id,
            expected_session_id=checkpoint_session_id,
            expected_user_id=checkpoint_user_id,
            expected_ai_instance_id=checkpoint_ai_instance_id,
            expected_turn_id=turn_id,
            freshness_policy=ReceiptFreshnessPolicy.EXPECTED_SUCCESSOR,
            expected_successor_seq=admission_receipt.committed_seq,
            required_participant_kinds=frozenset(
                {GRAPH_HITL_CHECKPOINT_PARTICIPANT_KIND}
            ),
        ),
        unit_of_work=unit_of_work,
        participant_verifiers=graph_hitl_checkpoint_participant_verifiers(),
    )
    if not admission_validation.accepted or not wait_successor_validation.accepted:
        raise GraphHitlResumeAdmissionError(
            "graph resume admission could not be freshly proven: "
            f"admission={admission_validation.reason}; "
            f"wait={wait_successor_validation.reason}"
        )

    if resume_slot_receipt is None:
        raise GraphHitlResumeAdmissionError(
            "graph resume admission omitted session slot epoch receipt"
        )

    return GraphHitlResumeAdmissionResult(
        checkpoint_id=normalized_checkpoint_id,
        execution_id=execution_id,
        session_id=checkpoint_session_id,
        user_id=checkpoint_user_id,
        ai_instance_id=checkpoint_ai_instance_id,
        turn_id=turn_id,
        user_decision=user_decision,
        modified_input=modified_input,
        decision_digest=decision_digest,
        wait_receipt=wait_receipt,
        admission_receipt=admission_receipt,
        lease_owner=process_identity.lease_owner,
        process_generation=process_identity.process_generation,
        process_identity=process_identity,
        session_runnable_slot_receipt=resume_slot_receipt,
    )


def _event_type_text(event: Any) -> str:
    event_type = getattr(event, "event_type", None)
    return str(getattr(event_type, "value", event_type) or "").strip().lower()


def _event_data(event: Any) -> dict[str, Any]:
    data = getattr(event, "data", None)
    return dict(data) if isinstance(data, Mapping) else {}


async def heartbeat_graph_hitl_resume_actor(
    *,
    authority: GraphHitlResumeAdmissionResult,
    unit_of_work: Any,
) -> None:
    """Renew the exact Graph resume lease/slot until terminal settlement cancels it."""

    if not isinstance(authority, GraphHitlResumeAdmissionResult):
        raise GraphHitlResumeAdmissionError(
            "graph resume heartbeat requires trusted admission authority"
        )
    while True:
        await asyncio.sleep(RUNNER_HEARTBEAT_INTERVAL_SECONDS)
        async with unit_of_work.open("execution.graph_hitl_resume_heartbeat") as db:
            renewed = await renew_execution_lease(
                db,
                execution_id=UUID(authority.execution_id),
                lease_owner=authority.lease_owner,
                process_generation=authority.process_generation,
                lease_ttl_seconds=RUNNER_LEASE_TTL_SECONDS,
            )
            if not renewed:
                raise GraphHitlResumeAdmissionError(
                    "graph resume actor lease/slot heartbeat was denied"
                )
            await db.commit()


async def terminalize_graph_hitl_resume_actor(
    *,
    authority: GraphHitlResumeAdmissionResult,
    event: Any,
    checkpoint_id: Any,
    unit_of_work: Any,
) -> None:
    """Terminalize the exact Graph HITL resume actor and release its slot epoch."""

    if not isinstance(authority, GraphHitlResumeAdmissionResult):
        raise GraphHitlResumeAdmissionError(
            "graph resume terminalization requires trusted admission authority"
        )
    normalized_checkpoint_id = _require_identity(
        checkpoint_id,
        field_name="checkpoint_id",
    )
    if authority.checkpoint_id != normalized_checkpoint_id:
        raise GraphHitlResumeAdmissionError(
            "graph resume terminal checkpoint identity mismatch"
        )
    slot_receipt = authority.session_runnable_slot_receipt
    if (
        slot_receipt.execution_id != UUID(authority.execution_id)
        or slot_receipt.user_id != UUID(authority.user_id)
        or slot_receipt.session_id != UUID(authority.session_id)
        or slot_receipt.ai_instance_id != UUID(authority.ai_instance_id)
        or slot_receipt.lease_owner != authority.lease_owner
        or slot_receipt.process_generation != authority.process_generation
    ):
        raise GraphHitlResumeAdmissionError(
            "graph resume terminal slot authority mismatch"
        )

    event_type = _event_type_text(event)
    if event_type not in {
        "pipeline_end",
        "execution_complete",
        "pipeline_interrupted",
        "error",
        "execution_error",
        "execution_timeout",
        "execution_rejected",
    }:
        raise GraphHitlResumeAdmissionError(
            f"graph resume terminalization received non-terminal event {event_type or '<missing>'}"
        )
    data = _event_data(event)
    now_ts = datetime.now(UTC)

    from kait_os_main.services.execution.journal_writer import append_execution_event

    async with unit_of_work.open("execution.graph_hitl_resume_terminal") as db:
        await serialize_sqlite_session_runnable_claim(db)
        slot = await lock_owned_session_runnable_slot(
            db,
            user_id=slot_receipt.user_id,
            session_id=slot_receipt.session_id,
            ai_instance_id=slot_receipt.ai_instance_id,
            execution_id=slot_receipt.execution_id,
            lease_owner=slot_receipt.lease_owner,
            process_generation=slot_receipt.process_generation,
            owner_epoch=slot_receipt.owner_epoch,
        )
        if slot is None:
            raise GraphHitlResumeAdmissionError(
                "graph resume terminal slot epoch is no longer owned"
            )
        result = await db.execute(
            select(ExecutionState)
            .where(
                ExecutionState.execution_id == slot_receipt.execution_id,
                ExecutionState.user_id == slot_receipt.user_id,
                ExecutionState.session_id == slot_receipt.session_id,
                ExecutionState.ai_instance_id == slot_receipt.ai_instance_id,
                ExecutionState.status == ExecutionStatus.RUNNING,
                ExecutionState.lease_owner == slot_receipt.lease_owner,
                ExecutionState.process_generation == slot_receipt.process_generation,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        state = result.scalar_one_or_none()
        if state is None:
            raise GraphHitlResumeAdmissionError(
                "graph resume execution lease is no longer owned"
            )

        async def _append_event(**kwargs: Any) -> Any:
            return await append_execution_event(db, **kwargs)

        terminalized_lease = build_terminalized_lease_identity(
            execution_id=authority.execution_id,
            lease_owner=authority.lease_owner,
            process_generation=authority.process_generation,
        )
        if event_type in {"pipeline_end", "execution_complete"}:
            final_output = data.get("final_response")
            await append_completed_transition_journal_events(
                append_event=_append_event,
                execution_id=authority.execution_id,
                source="graph_hitl_resume_terminal",
                session_id=state.session_id,
                ai_instance_id=state.ai_instance_id,
                user_id=state.user_id,
                turn_id=authority.turn_id,
                previous_status=state.status,
                final_output=final_output,
                terminalized_lease=terminalized_lease,
            )
            mark_completed_state(
                state,
                completed_at=now_ts,
                completed_status=ExecutionStatus.COMPLETED,
                final_output=final_output,
            )
            state.updated_at = now_ts
            checkpoint_delete = await db.execute(
                delete(CheckpointRecord).where(
                    CheckpointRecord.checkpoint_id == normalized_checkpoint_id,
                    CheckpointRecord.namespace == CheckpointNamespace.GRAPH.value,
                )
            )
            if checkpoint_delete.rowcount != 1:
                raise GraphHitlResumeAdmissionError(
                    "graph resume success could not consume its checkpoint atomically"
                )
        else:
            raw_reason = _text(data.get("reason"))
            if event_type in {"error", "execution_error"}:
                raw_reason = raw_reason or "graph_hitl_resume_error"
            elif event_type == "execution_timeout":
                raw_reason = raw_reason or "graph_hitl_resume_timeout"
            elif event_type == "execution_rejected":
                raw_reason = raw_reason or "graph_hitl_resume_rejected"
            else:
                raw_reason = raw_reason or "graph_hitl_resume_interrupted"
            reason_category = (
                "hitl"
                if event_type == "execution_rejected"
                else "cancel"
                if raw_reason == "graph_hitl_resume_consumer_closed"
                else classify_interrupted_reason(raw_reason)
            )
            final_response = data.get("final_response")
            has_partial_output = final_response not in (None, "", [])
            desired_status = (
                ExecutionStatus.TIMEOUT
                if event_type == "execution_timeout"
                else ExecutionStatus.FAILED
                if event_type in {"error", "execution_error"}
                else ExecutionStatus.INTERRUPTED
                if raw_reason == "error_partial_stream" and has_partial_output
                else ExecutionStatus.FAILED
                if reason_category == "error"
                else ExecutionStatus.INTERRUPTED
            )
            raw_error_info = data.get("error_info")
            error_info = (
                clone_json_value(dict(raw_error_info))
                if isinstance(raw_error_info, Mapping)
                else {}
            )
            error_info.update(
                {
                    "reason": raw_reason,
                    "reason_category": reason_category,
                    "recoverable": event_type not in {"execution_rejected"},
                    "source": "graph_hitl_resume_terminal",
                    "checkpoint_id": normalized_checkpoint_id,
                }
            )
            message = _text(data.get("message"))
            if message is not None:
                error_info.setdefault("message", message)
            await append_pipeline_interrupted_transition_journal_events(
                append_event=_append_event,
                execution_id=authority.execution_id,
                source="graph_hitl_resume_terminal",
                session_id=state.session_id,
                ai_instance_id=state.ai_instance_id,
                user_id=state.user_id,
                turn_id=authority.turn_id,
                previous_status=state.status,
                desired_status=desired_status,
                reason=raw_reason,
                reason_category=reason_category,
                error_info=error_info,
                final_response=final_response,
                event_payload=data,
                terminalized_lease=terminalized_lease,
            )
            mark_pipeline_interrupted_state(
                state,
                status=desired_status,
                timestamp=now_ts,
                error_info=error_info,
                final_response=final_response,
            )

        released = await release_session_runnable_slot(
            db,
            user_id=slot_receipt.user_id,
            session_id=slot_receipt.session_id,
            ai_instance_id=slot_receipt.ai_instance_id,
            execution_id=slot_receipt.execution_id,
            lease_owner=slot_receipt.lease_owner,
            process_generation=slot_receipt.process_generation,
            owner_epoch=slot_receipt.owner_epoch,
            now=now_ts,
        )
        if not released:
            raise GraphHitlResumeAdmissionError(
                "graph resume terminal slot release was denied"
            )
        state.lease_owner = None
        state.process_generation = None
        state.lease_expires_at = None
        await db.commit()


async def validate_graph_hitl_actionable_wait_receipt(
    receipt: DurableTransitionReceipt,
    *,
    unit_of_work: Any,
    expected_execution_id: Any | None = None,
    expected_session_id: Any | None = None,
    expected_user_id: Any | None = None,
    expected_ai_instance_id: Any | None = None,
    expected_turn_id: Any | None = None,
) -> ReceiptValidationResult:
    """Validate Graph checkpoint actionability for read/re-entry at its committed cut.

    Rehydration deliberately uses ``AT_LEAST_CUT`` and does not require the current
    process generation. The durable checkpoint remains the resume capability after
    later journal events or a process-generation rollover. Actual resume admission
    remains a separate owner and must consume the checkpoint with its own checks.
    """

    return await validate_transition_receipt(
        receipt,
        requirement=ReceiptRequirement(
            expected_transition_kind=GRAPH_HITL_ACTIONABLE_WAIT_TRANSITION_KIND,
            expected_execution_id=(
                receipt.execution_id
                if expected_execution_id is None
                else expected_execution_id
            ),
            expected_session_id=(
                receipt.session_id if expected_session_id is None else expected_session_id
            ),
            expected_user_id=(
                receipt.user_id if expected_user_id is None else expected_user_id
            ),
            expected_ai_instance_id=(
                receipt.ai_instance_id
                if expected_ai_instance_id is None
                else expected_ai_instance_id
            ),
            expected_turn_id=(
                receipt.turn_id if expected_turn_id is None else expected_turn_id
            ),
            require_current_process_generation=False,
            freshness_policy=ReceiptFreshnessPolicy.AT_LEAST_CUT,
            required_participant_kinds=frozenset(
                {GRAPH_HITL_CHECKPOINT_PARTICIPANT_KIND}
            ),
        ),
        unit_of_work=unit_of_work,
        participant_verifiers=graph_hitl_checkpoint_participant_verifiers(),
    )


__all__ = [
    "GRAPH_HITL_ACTIONABLE_WAIT_TRANSITION_KIND",
    "GRAPH_HITL_CHECKPOINT_PARTICIPANT_KIND",
    "GRAPH_HITL_VALIDATED_RECEIPT_FIELD",
    "GRAPH_HITL_RESUME_ADMISSION_TRANSITION_KIND",
    "GraphHitlResumeAdmissionError",
    "GraphHitlResumeAdmissionResult",
    "GraphHitlResumeLifecycle",
    "admit_graph_hitl_checkpoint_resume",
    "graph_hitl_checkpoint_participant_verifiers",
    "normalize_graph_resume_decision",
    "heartbeat_graph_hitl_resume_actor",
    "terminalize_graph_hitl_resume_actor",
    "validate_graph_hitl_actionable_wait_receipt",
    "verify_graph_hitl_checkpoint_participant",
]
