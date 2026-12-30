from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

from sqlalchemy import select

from kait_os_main.core.execution.semantic_durable_ledger import (
    JOURNAL_EVENT_TYPE_TERMINAL_PROJECTION_COMMITTED,
    JOURNAL_EVENT_TYPE_WORKER_RESULT_CONSUMED_NON_PROJECTION,
    WORKER_RESULT_CONSUMED_NON_PROJECTION_SCHEMA_VERSION,
    build_terminal_projection_commit_idempotency_key,
    build_worker_result_consumed_non_projection_idempotency_key,
)
from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal
from kait_os_main.services.execution.durable_transition_barrier import (
    DurableParticipantRef,
    DurableTransitionReceipt,
    DurableTransitionSpec,
    ReceiptFreshnessPolicy,
    ReceiptRequirement,
    ReceiptValidationResult,
    transition_receipt_from_dict,
    transition_receipt_to_dict,
    validate_transition_receipt,
)
from kait_os_main.services.execution.orchestration_uow import SQLAlchemyOrchestrationUnitOfWork

TERMINAL_PROJECTION_TRANSITION_KIND = "terminal_projection"
WORKER_RESULT_CONSUMED_NON_PROJECTION_TRANSITION_KIND = (
    "worker_result_consumed_non_projection"
)
EXECUTION_TERMINAL_TRANSITION_KIND = "execution_terminal"
EXECUTION_TERMINAL_TRANSITION_EVENT_TYPE = "execution_terminal_transition_committed"
GOAL_CONTINUATION_ADMISSION_TRANSITION_KIND = "goal_continuation_admission"
TERMINAL_PROJECTION_PARTICIPANT_KIND = "canonical_turn_projection"
TERMINAL_PROJECTION_COVERAGE_PACKET_PARTICIPANT_KIND = (
    "terminal_projection_coverage_packet"
)
WORKER_RESULT_CONSUMPTION_PARTICIPANT_KIND = "delegation_result_consumption_claim"
CONTINUATION_EXECUTION_PARTICIPANT_KIND = "continuation_execution_state"
EXECUTION_TERMINAL_RECEIPT_METADATA_KEY = "execution_terminal_transition_receipt"
GOAL_CONTINUATION_ADMISSION_RECEIPT_METADATA_KEY = (
    "goal_continuation_admission_transition_receipt"
)
TERMINAL_PROJECTION_SOURCE = "conversation_terminal_persistence"
WORKER_RESULT_CONSUMED_NON_PROJECTION_SOURCE = (
    "conversation_worker_result_consumption_barrier"
)

EXECUTION_TERMINAL_LEASE_PARTICIPANT_KIND = "terminalized_execution_lease"


def _text(value: Any) -> str | None:
    normalized = str(value or "").strip()
    return normalized or None



def normalize_terminalized_lease_identity(
    value: Mapping[str, Any] | None,
    *,
    expected_execution_id: Any | None = None,
) -> dict[str, str] | None:
    """Normalize exact historical lease identity; incomplete/foreign proof is absent."""
    if not isinstance(value, Mapping):
        return None
    execution_id = _text(value.get("execution_id"))
    lease_owner = _text(value.get("lease_owner"))
    process_generation = _text(value.get("process_generation"))
    expected_execution = _text(expected_execution_id)
    if not execution_id or not lease_owner or not process_generation:
        return None
    if expected_execution is not None and execution_id != expected_execution:
        return None
    return {
        "execution_id": execution_id,
        "lease_owner": lease_owner,
        "process_generation": process_generation,
    }


def _terminalized_lease_stable_id(value: Mapping[str, str]) -> str:
    return (
        f"{value['execution_id']}:{value['lease_owner']}:"
        f"{value['process_generation']}"
    )


def _terminal_projection_coverage_packet_binding(
    terminal_data: Mapping[str, Any],
) -> tuple[str, int] | None:
    from kait_os_main.services.execution.terminal_projection_payload import (
        require_terminal_projection_coverage_packet_binding,
    )

    return require_terminal_projection_coverage_packet_binding(terminal_data)


class ExistingSessionCommitUnitOfWork:
    """Use the caller session only for the barrier commit and fresh scopes otherwise."""

    def __init__(self, db: Any, *, fresh_unit_of_work: Any | None = None) -> None:
        self._db = db
        self._fresh = fresh_unit_of_work or SQLAlchemyOrchestrationUnitOfWork()
        self.commit_scope_entered = False

    @asynccontextmanager
    async def open(self, purpose: str) -> AsyncIterator[Any]:
        if purpose == "execution.durable_transition.commit":
            self.commit_scope_entered = True
            yield self._db
            return
        async with self._fresh.open(purpose) as db:
            yield db



def fresh_unit_of_work_from_session(db: Any) -> SQLAlchemyOrchestrationUnitOfWork:
    """Open fresh scopes on the caller session's engine, including plain test factories."""

    from sqlalchemy.ext.asyncio import async_sessionmaker

    bind = getattr(db, "bind", None)
    if bind is None:
        raise RuntimeError("A bound AsyncSession is required for fresh durable validation")
    factory = async_sessionmaker(
        bind=bind,
        class_=type(db),
        expire_on_commit=False,
    )
    return SQLAlchemyOrchestrationUnitOfWork(
        session_factory=lambda **_kwargs: factory()
    )


def build_terminal_projection_transition_spec(
    *,
    execution_id: Any,
    session_id: Any,
    user_id: Any,
    ai_instance_id: Any,
    turn_id: Any,
    terminal_receipt: Mapping[str, Any],
    bind_coverage_packet: bool = True,
) -> DurableTransitionSpec:
    """Bind DTT identity to the existing terminal_projection_committed journal row."""

    execution_text = str(execution_id).strip()
    turn_text = _text(turn_id)
    occurrence = turn_text or "execution"
    terminal_data = dict(terminal_receipt)
    terminal_status = str(terminal_data.get("status") or "completed").strip().lower()
    message_id = _text(terminal_data.get("message_id"))
    if message_id is None:
        raise ValueError("terminal projection transition requires the assistant message identity")
    participant_refs = [
        DurableParticipantRef(
            kind=TERMINAL_PROJECTION_PARTICIPANT_KIND,
            stable_id=message_id,
            owner_scope=execution_text,
            expected_version_or_status=terminal_status,
        )
    ]
    packet_binding = (
        _terminal_projection_coverage_packet_binding(terminal_data)
        if bind_coverage_packet
        else None
    )
    if packet_binding is not None:
        packet_digest, packet_count = packet_binding
        participant_refs.append(
            DurableParticipantRef(
                kind=TERMINAL_PROJECTION_COVERAGE_PACKET_PARTICIPANT_KIND,
                stable_id=packet_digest,
                owner_scope=execution_text,
                expected_version_or_status=str(packet_count),
                digest=packet_digest,
            )
        )
    return DurableTransitionSpec(
        transition_kind=TERMINAL_PROJECTION_TRANSITION_KIND,
        transition_id=f"terminal-projection:{execution_text}:{occurrence}",
        execution_id=execution_text,
        event_type=JOURNAL_EVENT_TYPE_TERMINAL_PROJECTION_COMMITTED,
        idempotency_key=build_terminal_projection_commit_idempotency_key(
            execution_id=execution_text,
            turn_id=turn_text,
        ),
        data=terminal_data,
        session_id=session_id,
        user_id=user_id,
        ai_instance_id=ai_instance_id,
        turn_id=turn_text,
        source=TERMINAL_PROJECTION_SOURCE,
        participant_refs=tuple(participant_refs),
    )


def build_worker_result_consumed_non_projection_transition_spec(
    *,
    execution_id: Any,
    session_id: Any,
    user_id: Any,
    ai_instance_id: Any,
    turn_id: Any,
    worker_execution_id: Any,
) -> DurableTransitionSpec:
    """Bind one silent completion to the authoritative consumed worker ticket."""

    execution_text = str(execution_id).strip()
    worker_text = str(worker_execution_id).strip()
    turn_text = _text(turn_id)
    occurrence = turn_text or "execution"
    if not execution_text or not worker_text:
        raise ValueError(
            "worker result non-projection transition requires continuation and worker identity"
        )
    return DurableTransitionSpec(
        transition_kind=WORKER_RESULT_CONSUMED_NON_PROJECTION_TRANSITION_KIND,
        transition_id=f"worker-result-consumed-non-projection:{execution_text}:{occurrence}",
        execution_id=execution_text,
        event_type=JOURNAL_EVENT_TYPE_WORKER_RESULT_CONSUMED_NON_PROJECTION,
        idempotency_key=build_worker_result_consumed_non_projection_idempotency_key(
            execution_id=execution_text,
            turn_id=turn_text,
        ),
        data={
            "schema_version": WORKER_RESULT_CONSUMED_NON_PROJECTION_SCHEMA_VERSION,
            "status": "completed",
            "assistant_projection_committed": False,
            "final_output_projected": False,
            "reason": "worker_result_manually_consumed",
            "worker_execution_id": worker_text,
        },
        session_id=session_id,
        user_id=user_id,
        ai_instance_id=ai_instance_id,
        turn_id=turn_text,
        source=WORKER_RESULT_CONSUMED_NON_PROJECTION_SOURCE,
        participant_refs=(
            DurableParticipantRef(
                kind=WORKER_RESULT_CONSUMPTION_PARTICIPANT_KIND,
                stable_id=worker_text,
                owner_scope=execution_text,
                expected_version_or_status="consumed",
            ),
        ),
    )


async def reconstruct_worker_result_consumed_non_projection_receipt(
    *,
    execution_id: Any,
    session_id: Any,
    user_id: Any,
    ai_instance_id: Any,
    turn_id: Any,
    worker_execution_id: Any,
    unit_of_work: Any,
) -> DurableTransitionReceipt:
    """Freshly reconstruct the silent-close predecessor from deterministic identity."""

    from kait_os_main.services.execution.durable_transition_barrier import commit_transition

    spec = build_worker_result_consumed_non_projection_transition_spec(
        execution_id=execution_id,
        session_id=session_id,
        user_id=user_id,
        ai_instance_id=ai_instance_id,
        turn_id=turn_id,
        worker_execution_id=worker_execution_id,
    )
    return await commit_transition(
        spec,
        unit_of_work=unit_of_work,
        participant_verifiers=worker_result_consumption_participant_verifiers(
            continuation_execution_id=execution_id,
            worker_execution_id=worker_execution_id,
        ),
    )


async def _existing_terminal_projection_uses_v1_coverage(
    *,
    execution_id: Any,
    turn_id: Any,
    unit_of_work: Any,
) -> bool:
    execution_text = str(execution_id).strip()
    turn_text = _text(turn_id)
    marker_key = build_terminal_projection_commit_idempotency_key(
        execution_id=execution_text,
        turn_id=turn_text,
    )
    async with unit_of_work.open(
        "execution.terminal_projection.resolve_existing_schema"
    ) as db:
        result = await db.execute(
            select(ExecutionEventJournal)
            .where(
                ExecutionEventJournal.execution_id == execution_text,
                ExecutionEventJournal.idempotency_key == marker_key,
            )
            .limit(1)
        )
        row = result.scalar_one_or_none()
    if row is None:
        return False
    payload = getattr(row, "payload", None)
    data = payload.get("data") if isinstance(payload, Mapping) else None
    coverage = data.get("projection_coverage_receipt") if isinstance(data, Mapping) else None
    return (
        isinstance(coverage, Mapping)
        and coverage.get("schema") == "kait.canonical_turn_projection_coverage.v1"
    )


async def commit_terminal_projection_transition(
    *,
    execution_id: Any,
    session_id: Any,
    user_id: Any,
    ai_instance_id: Any,
    turn_id: Any,
    terminal_receipt: Mapping[str, Any],
    unit_of_work: Any,
    commit_transition_fn: Any | None = None,
    deliver_staged_results: bool = False,
) -> DurableTransitionReceipt:
    """Commit/reconstruct T1 with persisted-version dispatch for immutable V1 rows."""

    from kait_os_main.services.execution.durable_transition_barrier import (
        DurableTransitionConflict,
        commit_transition,
    )

    from kait_os_main.services.execution.actor_input_transition_barrier import (
        settle_personal_steering_at_terminal,
    )

    commit_transition_owner = commit_transition_fn or commit_transition

    terminal_data = dict(terminal_receipt)
    terminal_data.pop("durable_transition", None)
    def _spec(*, bind_coverage_packet: bool) -> DurableTransitionSpec:
        return build_terminal_projection_transition_spec(
            execution_id=execution_id,
            session_id=session_id,
            user_id=user_id,
            ai_instance_id=ai_instance_id,
            turn_id=turn_id,
            terminal_receipt=terminal_data,
            bind_coverage_packet=bind_coverage_packet,
        )

    async def _settle_selected_results(db, spec):
        from kait_os_main.services.conversation.results import settle_staged_results

        await settle_staged_results(
            db, execution_id=UUID(str(execution_id)), user_id=UUID(str(user_id)),
            ai_instance_id=UUID(str(ai_instance_id)), session_id=UUID(str(session_id)),
            completed_message_id=(
                UUID(str(terminal_data["message_id"])) if terminal_data.get("status") == "completed" else None
            ),
        )

    participants = (settle_personal_steering_at_terminal,)
    if deliver_staged_results:
        participants = (_settle_selected_results, *participants)  # Lock order: execution row, then journal.
    try:
        return await commit_transition_owner(
            _spec(bind_coverage_packet=True),
            unit_of_work=unit_of_work,
            pre_journal_participants=participants,
            participant_verifiers=terminal_projection_participant_verifiers(
                execution_id=execution_id,
                turn_id=turn_id,
                expected_status=terminal_data.get("status"),
                expected_message_id=terminal_data.get("message_id"),
            ),
        )
    except DurableTransitionConflict:
        if not await _existing_terminal_projection_uses_v1_coverage(
            execution_id=execution_id,
            turn_id=turn_id,
            unit_of_work=unit_of_work,
        ):
            raise
        return await commit_transition_owner(
            _spec(bind_coverage_packet=False),
            unit_of_work=unit_of_work,
            participant_verifiers=terminal_projection_participant_verifiers(
                execution_id=execution_id,
                turn_id=turn_id,
                expected_status=terminal_data.get("status"),
                expected_message_id=terminal_data.get("message_id"),
            ),
        )


async def reconstruct_terminal_projection_receipt(
    *,
    execution_id: Any,
    session_id: Any,
    user_id: Any,
    ai_instance_id: Any,
    turn_id: Any,
    terminal_receipt: Mapping[str, Any],
    unit_of_work: Any,
) -> DurableTransitionReceipt:
    """Freshly reconstruct T1 from its deterministic existing journal identity."""

    return await commit_terminal_projection_transition(
        execution_id=execution_id,
        session_id=session_id,
        user_id=user_id,
        ai_instance_id=ai_instance_id,
        turn_id=turn_id,
        terminal_receipt=terminal_receipt,
        unit_of_work=unit_of_work,
    )


def build_execution_terminal_transition_spec(
    *,
    terminal_projection_receipt: DurableTransitionReceipt,
    terminal_status: str,
    terminalized_lease: Mapping[str, Any] | None = None,
) -> DurableTransitionSpec:
    status = str(terminal_status or "completed").strip().lower()
    occurrence = terminal_projection_receipt.turn_id or "execution"
    lease_proof = normalize_terminalized_lease_identity(
        terminalized_lease,
        expected_execution_id=terminal_projection_receipt.execution_id,
    )
    data = {
        "terminal_status": status,
        "caused_by_execution_id": terminal_projection_receipt.execution_id,
        "caused_by_seq": terminal_projection_receipt.committed_seq,
        "caused_by_idempotency_key": terminal_projection_receipt.idempotency_key,
    }
    participant_refs = [
        DurableParticipantRef(
            kind="execution_state",
            stable_id=terminal_projection_receipt.execution_id,
            owner_scope=terminal_projection_receipt.execution_id,
            expected_version_or_status=status,
        )
    ]
    if lease_proof is not None:
        data.update(
            {
                "previous_status": "running",
                "terminalized": True,
                "terminalized_lease": lease_proof,
            }
        )
        participant_refs.append(
            DurableParticipantRef(
                kind=EXECUTION_TERMINAL_LEASE_PARTICIPANT_KIND,
                stable_id=_terminalized_lease_stable_id(lease_proof),
                owner_scope=terminal_projection_receipt.execution_id,
                expected_version_or_status="terminalized",
            )
        )
    return DurableTransitionSpec(
        transition_kind=EXECUTION_TERMINAL_TRANSITION_KIND,
        transition_id=(
            f"execution-terminal:{terminal_projection_receipt.execution_id}:{occurrence}:{status}"
        ),
        execution_id=terminal_projection_receipt.execution_id,
        event_type=EXECUTION_TERMINAL_TRANSITION_EVENT_TYPE,
        idempotency_key=(
            "durable-transition:execution-terminal:"
            f"{terminal_projection_receipt.execution_id}:{occurrence}:{status}"
        ),
        data=data,
        session_id=terminal_projection_receipt.session_id,
        user_id=terminal_projection_receipt.user_id,
        ai_instance_id=terminal_projection_receipt.ai_instance_id,
        turn_id=terminal_projection_receipt.turn_id,
        participant_refs=tuple(participant_refs),
    )


def terminal_projection_participant_verifier(
    *,
    execution_id: Any,
    turn_id: Any,
    expected_status: str,
    expected_message_id: Any,
):
    execution_text = str(execution_id).strip()
    turn_text = _text(turn_id)
    marker_key = build_terminal_projection_commit_idempotency_key(
        execution_id=execution_text,
        turn_id=turn_text,
    )
    normalized_status = str(expected_status or "completed").strip().lower()
    message_id = _text(expected_message_id)

    async def _verify(db: Any, ref: DurableParticipantRef) -> bool:
        result = await db.execute(
            select(ExecutionEventJournal)
            .where(
                ExecutionEventJournal.execution_id == execution_text,
                ExecutionEventJournal.idempotency_key == marker_key,
            )
            .limit(1)
        )
        row = result.scalar_one_or_none()
        if row is None or _text(getattr(row, "event_type", None)) != JOURNAL_EVENT_TYPE_TERMINAL_PROJECTION_COMMITTED:
            return False
        if turn_text is not None and _text(getattr(row, "turn_id", None)) != turn_text:
            return False
        payload = getattr(row, "payload", None)
        data = payload.get("data") if isinstance(payload, Mapping) else None
        if not isinstance(data, Mapping):
            return False
        if str(data.get("status") or "").strip().lower() != normalized_status:
            return False
        if _text(data.get("message_id")) != message_id or ref.stable_id != message_id:
            return False
        if not isinstance(data.get("projection_coverage_receipt"), Mapping):
            return False
        return ref.owner_scope == execution_text

    return _verify


def terminal_projection_coverage_packet_participant_verifier(
    *,
    execution_id: Any,
    turn_id: Any,
):
    execution_text = str(execution_id).strip()
    turn_text = _text(turn_id)
    marker_key = build_terminal_projection_commit_idempotency_key(
        execution_id=execution_text,
        turn_id=turn_text,
    )

    async def _verify(db: Any, ref: DurableParticipantRef) -> bool:
        result = await db.execute(
            select(ExecutionEventJournal)
            .where(
                ExecutionEventJournal.execution_id == execution_text,
                ExecutionEventJournal.idempotency_key == marker_key,
            )
            .limit(1)
        )
        row = result.scalar_one_or_none()
        if row is None:
            return False
        payload = getattr(row, "payload", None)
        data = payload.get("data") if isinstance(payload, Mapping) else None
        if not isinstance(data, Mapping):
            return False
        try:
            packet_binding = _terminal_projection_coverage_packet_binding(data)
        except ValueError:
            return False
        if packet_binding is None:
            return False
        packet_digest, packet_count = packet_binding
        return (
            ref.kind == TERMINAL_PROJECTION_COVERAGE_PACKET_PARTICIPANT_KIND
            and ref.stable_id == packet_digest
            and ref.owner_scope == execution_text
            and ref.expected_version_or_status == str(packet_count)
            and ref.digest == packet_digest
        )

    return _verify


def terminal_projection_participant_verifiers(
    *,
    execution_id: Any,
    turn_id: Any,
    expected_status: str,
    expected_message_id: Any,
) -> dict[str, Any]:
    return {
        TERMINAL_PROJECTION_PARTICIPANT_KIND: terminal_projection_participant_verifier(
            execution_id=execution_id,
            turn_id=turn_id,
            expected_status=expected_status,
            expected_message_id=expected_message_id,
        ),
        TERMINAL_PROJECTION_COVERAGE_PACKET_PARTICIPANT_KIND: (
            terminal_projection_coverage_packet_participant_verifier(
                execution_id=execution_id,
                turn_id=turn_id,
            )
        ),
    }


def worker_result_consumption_participant_verifier(
    *,
    continuation_execution_id: Any,
    worker_execution_id: Any,
):
    continuation_text = str(continuation_execution_id).strip()
    worker_text = str(worker_execution_id).strip()

    async def _verify(db: Any, ref: DurableParticipantRef) -> bool:
        from uuid import UUID

        from kait_os_main.core.execution.delegation_obligation import (
            delegation_result_manually_consumed,
            extract_delegation_obligation_metadata,
        )
        from kait_os_main.db_models.execution_state import ExecutionState

        try:
            continuation_identity = UUID(continuation_text)
            worker_identity = UUID(worker_text)
        except (TypeError, ValueError):
            return False
        continuation_state = await db.get(ExecutionState, continuation_identity)
        worker_state = await db.get(ExecutionState, worker_identity)
        if continuation_state is None or worker_state is None:
            return False
        continuation_input = getattr(continuation_state, "input_data", None)
        continuation_metadata = (
            continuation_input.get("metadata")
            if isinstance(continuation_input, Mapping)
            else None
        )
        linkage = (
            continuation_metadata.get("worker_fact_terminal_parent_continuation")
            if isinstance(continuation_metadata, Mapping)
            else None
        )
        if not isinstance(linkage, Mapping):
            return False
        try:
            parent_identity = UUID(str(linkage.get("parent_execution_id") or ""))
        except (TypeError, ValueError, AttributeError):
            return False
        parent_state = await db.get(ExecutionState, parent_identity)
        if parent_state is None:
            return False
        delegation = extract_delegation_obligation_metadata(
            getattr(worker_state, "input_data", None)
        )
        parent_text = str(parent_identity)
        parent_user_text = _text(getattr(parent_state, "user_id", None))
        parent_session_text = _text(getattr(parent_state, "session_id", None))
        parent_ai_text = _text(getattr(parent_state, "ai_instance_id", None))
        worker_ai_text = _text(getattr(worker_state, "ai_instance_id", None))
        return (
            _text(continuation_input.get("source"))
            == "worker_fact_terminal_parent_continuation"
            and _text(linkage.get("parent_execution_id")) == parent_text
            and _text(linkage.get("parent_session_id")) == parent_session_text
            and _text(linkage.get("parent_ai_instance_id")) == parent_ai_text
            and _text(linkage.get("worker_execution_id") or linkage.get("ticket_id"))
            == worker_text
            and _text(linkage.get("worker_ai_instance_id")) == worker_ai_text
            and _text(linkage.get("continuation_execution_id") or linkage.get("execution_id"))
            == continuation_text
            and _text(getattr(continuation_state, "user_id", None)) == parent_user_text
            and _text(getattr(continuation_state, "session_id", None)) == parent_session_text
            and _text(getattr(continuation_state, "ai_instance_id", None)) == parent_ai_text
            and _text(getattr(worker_state, "user_id", None)) == parent_user_text
            and _text(delegation.get("parent_execution_id")) == parent_text
            and _text(delegation.get("parent_session_id")) == parent_session_text
            and _text(delegation.get("caller_ai_id") or delegation.get("parent_ai_id"))
            == parent_ai_text
            and delegation_result_manually_consumed(
                getattr(worker_state, "input_data", None)
            )
            and ref.kind == WORKER_RESULT_CONSUMPTION_PARTICIPANT_KIND
            and ref.stable_id == worker_text
            and ref.owner_scope == continuation_text
            and ref.expected_version_or_status == "consumed"
        )

    return _verify


def worker_result_consumption_participant_verifiers(
    *,
    continuation_execution_id: Any,
    worker_execution_id: Any,
) -> dict[str, Any]:
    return {
        WORKER_RESULT_CONSUMPTION_PARTICIPANT_KIND: (
            worker_result_consumption_participant_verifier(
                continuation_execution_id=continuation_execution_id,
                worker_execution_id=worker_execution_id,
            )
        )
    }


async def validate_worker_result_consumed_non_projection_receipt(
    receipt: DurableTransitionReceipt,
    *,
    worker_execution_id: Any,
    unit_of_work: Any,
) -> ReceiptValidationResult:
    return await validate_transition_receipt(
        receipt,
        requirement=ReceiptRequirement(
            expected_transition_kind=(
                WORKER_RESULT_CONSUMED_NON_PROJECTION_TRANSITION_KIND
            ),
            expected_execution_id=receipt.execution_id,
            expected_session_id=receipt.session_id,
            expected_user_id=receipt.user_id,
            expected_ai_instance_id=receipt.ai_instance_id,
            expected_turn_id=receipt.turn_id,
            freshness_policy=ReceiptFreshnessPolicy.AT_LEAST_CUT,
            required_participant_kinds=frozenset(
                {WORKER_RESULT_CONSUMPTION_PARTICIPANT_KIND}
            ),
        ),
        unit_of_work=unit_of_work,
        participant_verifiers=worker_result_consumption_participant_verifiers(
            continuation_execution_id=receipt.execution_id,
            worker_execution_id=worker_execution_id,
        ),
    )


async def validate_terminal_projection_receipt(
    receipt: DurableTransitionReceipt,
    *,
    unit_of_work: Any,
    participant_verifiers: Mapping[str, Any],
) -> ReceiptValidationResult:
    return await validate_transition_receipt(
        receipt,
        requirement=ReceiptRequirement(
            expected_transition_kind=TERMINAL_PROJECTION_TRANSITION_KIND,
            expected_execution_id=receipt.execution_id,
            expected_session_id=receipt.session_id,
            expected_user_id=receipt.user_id,
            expected_ai_instance_id=receipt.ai_instance_id,
            expected_turn_id=receipt.turn_id,
            freshness_policy=ReceiptFreshnessPolicy.AT_LEAST_CUT,
            required_participant_kinds=frozenset(
                ref.kind for ref in receipt.participant_refs
            ),
        ),
        unit_of_work=unit_of_work,
        participant_verifiers=participant_verifiers,
    )



def reconstruct_terminalized_lease_from_execution_terminal_receipt(
    receipt: DurableTransitionReceipt | None,
    *,
    expected_execution_id: Any,
    expected_lease_owner: Any,
    expected_process_generation: Any,
) -> dict[str, str] | None:
    """Accept historical terminalization only from exact digest-bound lease proof."""
    if receipt is None or receipt.transition_kind != EXECUTION_TERMINAL_TRANSITION_KIND:
        return None
    expected = normalize_terminalized_lease_identity(
        {
            "execution_id": expected_execution_id,
            "lease_owner": expected_lease_owner,
            "process_generation": expected_process_generation,
        },
        expected_execution_id=receipt.execution_id,
    )
    if expected is None:
        return None
    expected_stable_id = _terminalized_lease_stable_id(expected)
    matching_refs = [
        ref
        for ref in receipt.participant_refs
        if ref.kind == EXECUTION_TERMINAL_LEASE_PARTICIPANT_KIND
    ]
    if len(matching_refs) != 1:
        return None
    ref = matching_refs[0]
    if (
        ref.stable_id != expected_stable_id
        or ref.owner_scope != expected["execution_id"]
        or ref.expected_version_or_status != "terminalized"
    ):
        return None
    return expected


def persist_execution_terminal_receipt_participant(
    *,
    parent_scope_locked_session_id: Any | None = None,
):
    """Persist the canonical bounded T2 transport on its parent owner state."""

    async def _prepare(db: Any, context: Any) -> None:
        from uuid import UUID

        from kait_os_main.services.execution.parent_session_snapshot_lifecycle import (
            mutate_execution_input_data_for_user,
        )

        execution_id = UUID(context.candidate_receipt.execution_id)
        try:
            user_id = UUID(str(context.candidate_receipt.user_id))
        except (TypeError, ValueError, AttributeError) as exc:
            raise RuntimeError(
                "execution terminal receipt owner user identity is missing"
            ) from exc
        receipt_transport = transition_receipt_to_dict(context.candidate_receipt)

        def _persist_receipt(input_data: dict[str, Any]) -> tuple[dict[str, Any], bool]:
            metadata = input_data.get("metadata")
            metadata = dict(metadata) if isinstance(metadata, dict) else {}
            changed = (
                metadata.get(EXECUTION_TERMINAL_RECEIPT_METADATA_KEY)
                != receipt_transport
            )
            metadata[EXECUTION_TERMINAL_RECEIPT_METADATA_KEY] = receipt_transport
            input_data["metadata"] = metadata
            return input_data, changed

        mutation_result = await mutate_execution_input_data_for_user(
            db,
            execution_id=execution_id,
            user_id=user_id,
            mutate=_persist_receipt,
            parent_scope_locked_session_id=parent_scope_locked_session_id,
        )
        if mutation_result is None:
            raise RuntimeError("execution terminal receipt owner state is missing")

    return _prepare


def execution_terminal_receipt_from_state(value: Any) -> DurableTransitionReceipt | None:
    input_data = getattr(value, "input_data", value)
    if not isinstance(input_data, Mapping):
        return None
    metadata = input_data.get("metadata")
    if not isinstance(metadata, Mapping):
        return None
    transport = metadata.get(EXECUTION_TERMINAL_RECEIPT_METADATA_KEY)
    if not isinstance(transport, Mapping):
        return None
    try:
        return transition_receipt_from_dict(transport)
    except (TypeError, ValueError):
        return None


def execution_terminal_participant_verifier(
    *,
    expected_status: str,
    expected_terminalized_lease: Mapping[str, Any] | None = None,
):
    normalized_status = str(expected_status or "completed").strip().lower()
    expected_lease = normalize_terminalized_lease_identity(expected_terminalized_lease)

    async def _verify(db: Any, ref: DurableParticipantRef) -> bool:
        from uuid import UUID

        from kait_os_main.db_models.execution_state import ExecutionState

        if ref.kind == EXECUTION_TERMINAL_LEASE_PARTICIPANT_KIND:
            if expected_lease is None:
                return False
            try:
                execution_identity = UUID(expected_lease["execution_id"])
            except (TypeError, ValueError):
                return False
            state = await db.get(ExecutionState, execution_identity)
            persisted_receipt = execution_terminal_receipt_from_state(state)
            return (
                persisted_receipt is not None
                and reconstruct_terminalized_lease_from_execution_terminal_receipt(
                    persisted_receipt,
                    expected_execution_id=expected_lease["execution_id"],
                    expected_lease_owner=expected_lease["lease_owner"],
                    expected_process_generation=expected_lease["process_generation"],
                )
                == expected_lease
                and ref.stable_id == _terminalized_lease_stable_id(expected_lease)
                and ref.owner_scope == expected_lease["execution_id"]
                and ref.expected_version_or_status == "terminalized"
            )
        try:
            execution_identity = UUID(ref.stable_id)
        except (TypeError, ValueError):
            return False
        state = await db.get(ExecutionState, execution_identity)
        state_status = str(getattr(state, "status", "") or "").strip().lower()
        persisted_receipt = execution_terminal_receipt_from_state(state)
        return (
            state is not None
            and ref.kind == "execution_state"
            and ref.owner_scope == ref.stable_id
            and ref.expected_version_or_status == normalized_status
            and state_status == normalized_status
            and persisted_receipt is not None
            and persisted_receipt.transition_kind == EXECUTION_TERMINAL_TRANSITION_KIND
            and persisted_receipt.execution_id == ref.stable_id
        )

    return _verify


def execution_terminal_participant_verifiers(
    *,
    expected_status: str,
    expected_terminalized_lease: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    verifier = execution_terminal_participant_verifier(
        expected_status=expected_status,
        expected_terminalized_lease=expected_terminalized_lease,
    )
    verifiers = {"execution_state": verifier}
    if normalize_terminalized_lease_identity(expected_terminalized_lease) is not None:
        verifiers[EXECUTION_TERMINAL_LEASE_PARTICIPANT_KIND] = verifier
    return verifiers


async def _resolve_terminalized_lease_for_receipt_validation(
    receipt: DurableTransitionReceipt,
    *,
    unit_of_work: Any,
) -> dict[str, str] | None:
    """Recover exact lease proof from the fresh committed T2 journal row.

    Historical consumers such as Goal continuation admission no longer have the
    pre-terminal RUNNING lease in ``ExecutionState``.  The committed T2 payload
    is therefore the authority for registering the lease participant verifier;
    the generic durable validator still rechecks the journal marker, digests,
    receipt identity, and participant evidence afterwards.
    """

    lease_refs = tuple(
        ref
        for ref in receipt.participant_refs
        if ref.kind == EXECUTION_TERMINAL_LEASE_PARTICIPANT_KIND
    )
    if len(lease_refs) != 1:
        return None
    lease_ref = lease_refs[0]
    async with unit_of_work.open("execution.execution_terminal.validate_lease") as db:
        result = await db.execute(
            select(ExecutionEventJournal)
            .where(
                ExecutionEventJournal.execution_id == receipt.execution_id,
                ExecutionEventJournal.idempotency_key == receipt.idempotency_key,
            )
            .limit(1)
        )
        row = result.scalar_one_or_none()
    if (
        row is None
        or _text(getattr(row, "event_type", None))
        != EXECUTION_TERMINAL_TRANSITION_EVENT_TYPE
    ):
        return None
    payload = getattr(row, "payload", None)
    data = payload.get("data") if isinstance(payload, Mapping) else None
    if not isinstance(data, Mapping) or data.get("terminalized") is not True:
        return None
    lease = normalize_terminalized_lease_identity(
        data.get("terminalized_lease"),
        expected_execution_id=receipt.execution_id,
    )
    if lease is None:
        return None
    if (
        lease_ref.stable_id != _terminalized_lease_stable_id(lease)
        or lease_ref.owner_scope != lease["execution_id"]
        or lease_ref.expected_version_or_status != "terminalized"
    ):
        return None
    return lease


async def validate_execution_terminal_receipt(
    receipt: DurableTransitionReceipt,
    *,
    unit_of_work: Any,
    expected_status: str = "completed",
    expected_terminalized_lease: Mapping[str, Any] | None = None,
) -> ReceiptValidationResult:
    expected_lease = normalize_terminalized_lease_identity(
        expected_terminalized_lease,
        expected_execution_id=receipt.execution_id,
    )
    if expected_terminalized_lease is None and any(
        ref.kind == EXECUTION_TERMINAL_LEASE_PARTICIPANT_KIND
        for ref in receipt.participant_refs
    ):
        expected_lease = await _resolve_terminalized_lease_for_receipt_validation(
            receipt,
            unit_of_work=unit_of_work,
        )
    required_participant_kinds = {"execution_state"}
    if expected_lease is not None:
        required_participant_kinds.add(EXECUTION_TERMINAL_LEASE_PARTICIPANT_KIND)
    return await validate_transition_receipt(
        receipt,
        requirement=ReceiptRequirement(
            expected_transition_kind=EXECUTION_TERMINAL_TRANSITION_KIND,
            expected_execution_id=receipt.execution_id,
            expected_session_id=receipt.session_id,
            expected_user_id=receipt.user_id,
            expected_ai_instance_id=receipt.ai_instance_id,
            expected_turn_id=receipt.turn_id,
            freshness_policy=ReceiptFreshnessPolicy.AT_LEAST_CUT,
            required_participant_kinds=frozenset(required_participant_kinds),
        ),
        unit_of_work=unit_of_work,
        participant_verifiers=execution_terminal_participant_verifiers(
            expected_status=expected_status,
            expected_terminalized_lease=expected_lease,
        ),
    )




def build_goal_continuation_admission_transition_spec(
    *,
    execution_terminal_receipt: DurableTransitionReceipt,
    continuation_execution_id: Any,
    expected_predecessor_seq: int | None = None,
) -> DurableTransitionSpec:
    continuation_id = str(continuation_execution_id).strip()
    if not continuation_id:
        raise ValueError("goal continuation admission requires a continuation execution identity")
    return DurableTransitionSpec(
        transition_kind=GOAL_CONTINUATION_ADMISSION_TRANSITION_KIND,
        transition_id=(
            f"goal-continuation-admission:{execution_terminal_receipt.execution_id}:"
            f"{continuation_id}"
        ),
        execution_id=execution_terminal_receipt.execution_id,
        event_type="goal_continuation_admission_committed",
        idempotency_key=(
            "durable-transition:goal-continuation-admission:"
            f"{execution_terminal_receipt.execution_id}:{continuation_id}"
        ),
        data={
            "continuation_execution_id": continuation_id,
            "caused_by_execution_id": execution_terminal_receipt.execution_id,
            "caused_by_seq": execution_terminal_receipt.committed_seq,
            "caused_by_idempotency_key": execution_terminal_receipt.idempotency_key,
        },
        session_id=execution_terminal_receipt.session_id,
        user_id=execution_terminal_receipt.user_id,
        ai_instance_id=execution_terminal_receipt.ai_instance_id,
        turn_id=execution_terminal_receipt.turn_id,
        expected_predecessor_seq=(
            execution_terminal_receipt.committed_seq
            if expected_predecessor_seq is None
            else expected_predecessor_seq
        ),
        participant_refs=(
            DurableParticipantRef(
                kind=CONTINUATION_EXECUTION_PARTICIPANT_KIND,
                stable_id=continuation_id,
                owner_scope=execution_terminal_receipt.execution_id,
                expected_version_or_status="runnable",
            ),
        ),
    )


def persist_goal_continuation_admission_receipt_participant(
    *, continuation_execution_id: Any,
):
    """Persist canonical admission transport with the claimed continuation marker."""

    continuation_id = str(continuation_execution_id).strip()

    async def _prepare(db: Any, context: Any) -> None:
        from uuid import UUID

        from kait_os_main.db_models.execution_state import ExecutionState
        from kait_os_main.services.execution.session_continuation_admission import (
            ADMISSION_STATE_RUNNABLE,
            _set_marker,
        )

        state = await db.get(ExecutionState, UUID(continuation_id))
        if state is None:
            raise RuntimeError("goal continuation admission participant is missing")
        _set_marker(
            state,
            admission_state=ADMISSION_STATE_RUNNABLE,
            now=context.candidate_receipt.committed_at,
            updates={
                GOAL_CONTINUATION_ADMISSION_RECEIPT_METADATA_KEY: (
                    transition_receipt_to_dict(context.candidate_receipt)
                )
            },
        )

    return _prepare


def goal_continuation_admission_receipt_from_state(
    value: Any,
) -> DurableTransitionReceipt | None:
    from kait_os_main.services.execution.session_continuation_admission import (
        get_session_continuation_admission,
    )

    marker = get_session_continuation_admission(value)
    transport = marker.get(GOAL_CONTINUATION_ADMISSION_RECEIPT_METADATA_KEY)
    if not isinstance(transport, Mapping):
        return None
    try:
        return transition_receipt_from_dict(transport)
    except (TypeError, ValueError):
        return None


def continuation_execution_participant_verifier(
    *,
    continuation_execution_id: Any,
    parent_execution_id: Any,
):
    from uuid import UUID

    continuation_id = str(continuation_execution_id).strip()
    parent_id = str(parent_execution_id).strip()

    async def _verify(db: Any, ref: DurableParticipantRef) -> bool:
        from kait_os_main.db_models.execution_state import ExecutionState, ExecutionStatus
        from kait_os_main.services.execution.session_continuation_admission import (
            ADMISSION_STATE_RUNNABLE,
            QUEUE_STATE_ENQUEUE_CLAIMED,
            QUEUE_STATE_ENQUEUE_FAILED,
            QUEUE_STATE_ENQUEUED,
            get_session_continuation_admission,
        )

        try:
            continuation_identity = UUID(continuation_id)
        except (TypeError, ValueError):
            return False
        result = await db.execute(
            select(ExecutionState)
            .where(ExecutionState.execution_id == continuation_identity)
            .limit(1)
        )
        state = result.scalar_one_or_none()
        if state is None or str(getattr(state, "status", "")) != ExecutionStatus.PENDING:
            return False
        marker = get_session_continuation_admission(state)
        persisted_receipt = goal_continuation_admission_receipt_from_state(state)
        return (
            ref.stable_id == continuation_id
            and ref.owner_scope == parent_id
            and marker.get("state") == ADMISSION_STATE_RUNNABLE
            and marker.get("queue_state")
            in {
                QUEUE_STATE_ENQUEUE_CLAIMED,
                QUEUE_STATE_ENQUEUE_FAILED,
                QUEUE_STATE_ENQUEUED,
            }
            and persisted_receipt is not None
            and persisted_receipt.transition_kind
            == GOAL_CONTINUATION_ADMISSION_TRANSITION_KIND
            and persisted_receipt.execution_id == parent_id
        )

    return _verify


def continuation_execution_participant_verifiers(
    *,
    continuation_execution_id: Any,
    parent_execution_id: Any,
) -> dict[str, Any]:
    return {
        CONTINUATION_EXECUTION_PARTICIPANT_KIND: continuation_execution_participant_verifier(
            continuation_execution_id=continuation_execution_id,
            parent_execution_id=parent_execution_id,
        )
    }

async def validate_goal_continuation_admission_receipt(
    receipt: DurableTransitionReceipt,
    *,
    continuation_execution_id: Any,
    unit_of_work: Any,
) -> ReceiptValidationResult:
    return await validate_transition_receipt(
        receipt,
        requirement=ReceiptRequirement(
            expected_transition_kind=GOAL_CONTINUATION_ADMISSION_TRANSITION_KIND,
            expected_execution_id=receipt.execution_id,
            expected_session_id=receipt.session_id,
            expected_user_id=receipt.user_id,
            expected_ai_instance_id=receipt.ai_instance_id,
            expected_turn_id=receipt.turn_id,
            freshness_policy=ReceiptFreshnessPolicy.EXACT_TAIL,
            required_participant_kinds=frozenset(
                {CONTINUATION_EXECUTION_PARTICIPANT_KIND}
            ),
        ),
        unit_of_work=unit_of_work,
        participant_verifiers=continuation_execution_participant_verifiers(
            continuation_execution_id=continuation_execution_id,
            parent_execution_id=receipt.execution_id,
        ),
    )


__all__ = [
    "CONTINUATION_EXECUTION_PARTICIPANT_KIND",
    "EXECUTION_TERMINAL_RECEIPT_METADATA_KEY",

    "EXECUTION_TERMINAL_LEASE_PARTICIPANT_KIND",
    "EXECUTION_TERMINAL_TRANSITION_EVENT_TYPE",
    "EXECUTION_TERMINAL_TRANSITION_KIND",
    "ExistingSessionCommitUnitOfWork",
    "GOAL_CONTINUATION_ADMISSION_RECEIPT_METADATA_KEY",
    "GOAL_CONTINUATION_ADMISSION_TRANSITION_KIND",
    "TERMINAL_PROJECTION_PARTICIPANT_KIND",
    "TERMINAL_PROJECTION_COVERAGE_PACKET_PARTICIPANT_KIND",
    "TERMINAL_PROJECTION_SOURCE",
    "TERMINAL_PROJECTION_TRANSITION_KIND",
    "WORKER_RESULT_CONSUMED_NON_PROJECTION_SOURCE",
    "WORKER_RESULT_CONSUMED_NON_PROJECTION_TRANSITION_KIND",
    "WORKER_RESULT_CONSUMPTION_PARTICIPANT_KIND",
    "build_execution_terminal_transition_spec",

    "build_goal_continuation_admission_transition_spec",
    "build_terminal_projection_transition_spec",
    "commit_terminal_projection_transition",
    "build_worker_result_consumed_non_projection_transition_spec",

    "execution_terminal_participant_verifiers",
    "execution_terminal_receipt_from_state",

    "fresh_unit_of_work_from_session",
    "goal_continuation_admission_receipt_from_state",

    "normalize_terminalized_lease_identity",

    "continuation_execution_participant_verifiers",
    "persist_execution_terminal_receipt_participant",
    "persist_goal_continuation_admission_receipt_participant",
    "reconstruct_terminal_projection_receipt",

    "reconstruct_terminalized_lease_from_execution_terminal_receipt",
    "reconstruct_worker_result_consumed_non_projection_receipt",
    "terminal_projection_participant_verifiers",
    "transition_receipt_from_dict",
    "transition_receipt_to_dict",

    "validate_execution_terminal_receipt",
    "validate_goal_continuation_admission_receipt",
    "validate_terminal_projection_receipt",
    "validate_worker_result_consumed_non_projection_receipt",
    "worker_result_consumption_participant_verifiers",
]
