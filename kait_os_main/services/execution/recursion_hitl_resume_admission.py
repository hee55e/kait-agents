from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import and_, func, select
from sqlalchemy.orm import aliased

from kait_os_main.core.execution.durable_transition_contract import (
    DurableParticipantRef,
    DurableTransitionConflict,
    DurableTransitionContext,
    DurableTransitionReceipt,
    DurableTransitionSpec,
    DurableTransitionVerificationRequired,
    ReceiptFreshnessPolicy,
    ReceiptRequirement,
)
from kait_os_main.core.execution.session_continuation_contract import (
    ADMISSION_STATE_DEFERRED,
    ADMISSION_STATE_RUNNABLE,
    get_session_continuation_admission,
)
from kait_os_main.crud.execution import crud_execution_event_journal, crud_execution_state
from kait_os_main.db_models.checkpoint_record import CheckpointRecord
from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal
from kait_os_main.db_models.execution_state import ExecutionState, ExecutionStatus
from kait_os_main.services.execution import (
    execution_lease, execution_recovery, execution_recovery_continuations,
)
from kait_os_main.services.execution.liveness_policy import RUNNER_LEASE_TTL_SECONDS
from kait_os_main.services.execution.durable_transition_barrier import (
    commit_transition,
    transition_receipt_from_committed_journal_row,
    transition_receipt_from_dict,
    transition_receipt_to_dict,
    validate_transition_receipt,
)
from kait_os_main.services.execution.process_identity import (
    ExecutionProcessIdentity,
    build_execution_process_identity,
)
from kait_os_main.services.execution.orchestration_uow import (
    SQLAlchemyOrchestrationUnitOfWork,
)
from kait_os_main.services.execution.recursion_hitl_decision import (
    RECURSION_HITL_DECISION_EVENT_TYPE,
    RECURSION_HITL_DECISION_TRANSITION_KIND,
    RECURSION_HITL_WAIT_CHECKPOINT_PARTICIPANT_KIND,
    RECURSION_HITL_WAIT_TRANSITION_KIND,
)
from kait_os_main.services.execution.restart_recovery_classification import tool_barrier_identity
from kait_os_main.services.execution.session_continuation_admission import (
    admit_session_continuation,
    mark_session_continuation_candidate,
    publish_session_continuation_exact_claim,
)
from kait_os_main.services.execution.tool_occurrence_settlement import (
    TOOL_CLIENT_EVENT_TYPE,
    TOOL_TERMINAL_EVENT_TYPES,
    client_tool_event_is_terminal,
    shell_background_terminal_settlements,
    tool_terminal_event_is_semantically_settled,
)
from kait_os_main.utils.json_utils import clone_json_value, safe_json_dumps

RECURSION_HITL_RESUME_ADMISSION_TRANSITION_KIND = "recursion_hitl_resume_admission"
RECURSION_HITL_RESUME_ADMISSION_EVENT_TYPE = "recursion_hitl_resume_admission_committed"
RECURSION_HITL_RESUME_ADMISSION_SOURCE = "recursion_hitl_resume_admission"
RECURSION_HITL_RESUME_EXECUTION_PARTICIPANT_KIND = "recursion_hitl_resume_execution"
RECURSION_HITL_RESUME_ACTOR_COMPONENT = "recursion-hitl-resume-admission"
RECURSION_HITL_RESUME_INPUT_SOURCE = "recursion_hitl_resume"
RECURSION_HITL_STRUCTURED_RESUME_SCHEMA = "kait.recursion_hitl_structured_resume.v1"
RECURSION_HITL_RESUME_ADMISSION_SCHEMA_VERSION = 1

_TOOL_INTENT_EVENT_TYPES = frozenset({"tool_call_start", "tool_call"})
_DURABLE_TRANSITION_RECEIPT_FIELD = "durable_transition_receipt"


class RecursionHitlResumeAdmissionError(RuntimeError):
    """A committed recursion HITL decision cannot be safely admitted for resume."""


class RecursionHitlResumeAdmissionConflict(RecursionHitlResumeAdmissionError):
    """Another actor or incompatible semantic transition already owns admission."""


class RecursionHitlResumeAdmissionVerificationRequired(RecursionHitlResumeAdmissionError):
    """Current durable evidence cannot prove an exact resume authority."""


@dataclass(frozen=True, slots=True)
class RecursionHitlDecisionEvidence:
    wait_receipt: DurableTransitionReceipt
    decision_receipt: DurableTransitionReceipt
    checkpoint_id: str
    checkpoint_payload: dict[str, Any]
    hitl_info: dict[str, Any]
    recursion_id: str
    step: int
    iteration: int
    tool_call_id: str
    tool_name: str
    interrupt_type: str
    semantic_decision: str
    decision: dict[str, Any]
    decision_digest: str


@dataclass(frozen=True, slots=True)
class RecursionHitlResumeAdmissionResult:
    evidence: RecursionHitlDecisionEvidence
    admission_receipt: DurableTransitionReceipt
    continuation_execution_id: str
    structured_resume: dict[str, Any]
    input_data: dict[str, Any]
    session_admission_state: str
    blocking_execution_id: str | None
    publication_claim_acquired_by_call: bool
    should_enqueue: bool
    publication_claim_token: str | None
    publication_process_generation: str | None
    lease_owner: str
    process_generation: str


def _text(value: Any) -> str | None:
    normalized = str(value or "").strip()
    return normalized or None


def _required_text(value: Any, *, field_name: str) -> str:
    normalized = _text(value)
    if normalized is None:
        raise RecursionHitlResumeAdmissionVerificationRequired(f"{field_name} is required")
    return normalized


def _canonical_digest(value: Any) -> str:
    return hashlib.sha256(
        safe_json_dumps(
            clone_json_value(value),
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()


def _event_data(row: Any) -> dict[str, Any]:
    payload = getattr(row, "payload", None)
    data = payload.get("data") if isinstance(payload, Mapping) else None
    return dict(data) if isinstance(data, Mapping) else {}


def _checkpoint_ref(receipt: DurableTransitionReceipt) -> DurableParticipantRef:
    refs = [
        ref
        for ref in receipt.participant_refs
        if ref.kind == RECURSION_HITL_WAIT_CHECKPOINT_PARTICIPANT_KIND
    ]
    if len(refs) != 1:
        raise RecursionHitlResumeAdmissionVerificationRequired(
            "recursion HITL wait must own exactly one checkpoint participant"
        )
    ref = refs[0]
    if ref.owner_scope != receipt.execution_id:
        raise RecursionHitlResumeAdmissionVerificationRequired(
            "recursion HITL checkpoint participant owner mismatch"
        )
    return ref


async def verify_recursion_hitl_checkpoint_participant(
    db: Any,
    ref: DurableParticipantRef,
) -> bool:
    row = await db.get(CheckpointRecord, ref.stable_id)
    if row is None or _text(getattr(row, "namespace", None)) != "recursion":
        return False
    payload = getattr(row, "payload", None)
    if not isinstance(payload, Mapping):
        return False
    try:
        receipt = transition_receipt_from_dict(payload.get(_DURABLE_TRANSITION_RECEIPT_FIELD))
    except (TypeError, ValueError):
        return False
    core_payload = dict(payload)
    core_payload.pop(_DURABLE_TRANSITION_RECEIPT_FIELD, None)
    metadata = getattr(row, "metadata_", None)
    metadata = metadata if isinstance(metadata, Mapping) else {}
    return (
        receipt.transition_kind == RECURSION_HITL_WAIT_TRANSITION_KIND
        and receipt.execution_id == ref.owner_scope
        and _text(payload.get("execution_id")) == receipt.execution_id
        and _text(payload.get("turn_id")) == receipt.turn_id
        and _text(getattr(row, "session_id", None)) == receipt.session_id
        and _text(getattr(row, "user_id", None)) == receipt.user_id
        and _text(getattr(row, "ai_instance_id", None)) == receipt.ai_instance_id
        and _text(metadata.get("transition_id")) == receipt.transition_id
        and ref.digest == _canonical_digest(core_payload)
    )


def recursion_hitl_checkpoint_participant_verifiers() -> dict[str, Any]:
    return {
        RECURSION_HITL_WAIT_CHECKPOINT_PARTICIPANT_KIND: (
            verify_recursion_hitl_checkpoint_participant
        )
    }


async def verify_recursion_hitl_resume_execution_participant(
    db: Any,
    ref: DurableParticipantRef,
) -> bool:
    """Verify the exact durable successor and its embedded admission authority."""

    if ref.kind != RECURSION_HITL_RESUME_EXECUTION_PARTICIPANT_KIND:
        return False
    try:
        continuation_id = UUID(ref.stable_id)
        source_execution_id = UUID(ref.owner_scope)
    except (TypeError, ValueError):
        return False
    state = await db.get(ExecutionState, continuation_id)
    if state is None:
        return False
    input_data = getattr(state, "input_data", None)
    metadata = input_data.get("metadata") if isinstance(input_data, Mapping) else None
    structured_resume = (
        metadata.get("structured_recursion_hitl_resume")
        if isinstance(metadata, Mapping)
        else None
    )
    if not isinstance(structured_resume, Mapping):
        return False
    try:
        wait_receipt = transition_receipt_from_dict(structured_resume.get("wait_receipt"))
        decision_receipt = transition_receipt_from_dict(
            structured_resume.get("decision_receipt")
        )
        admission_receipt = transition_receipt_from_dict(
            structured_resume.get("admission_receipt")
        )
    except (TypeError, ValueError):
        return False
    matching_refs = [
        candidate
        for candidate in admission_receipt.participant_refs
        if candidate.kind == ref.kind and candidate.stable_id == ref.stable_id
    ]
    structured_digest = _text(
        metadata.get("structured_recursion_hitl_resume_digest")
        if isinstance(metadata, Mapping)
        else None
    )
    marker = get_session_continuation_admission(state)
    return bool(
        _text(getattr(state, "execution_id", None)) == ref.stable_id
        and getattr(state, "recovery_source_execution_id", None) == source_execution_id
        and isinstance(input_data, Mapping)
        and input_data.get("source") == RECURSION_HITL_RESUME_INPUT_SOURCE
        and input_data.get("user_message") == ""
        and _text(input_data.get("session_id")) == wait_receipt.session_id
        and _text(input_data.get("ai_instance_id")) == wait_receipt.ai_instance_id
        and _text(metadata.get("continuation_execution_id")) == ref.stable_id
        and _text(metadata.get("source_execution_id")) == ref.owner_scope
        and structured_resume.get("schema") == ref.expected_version_or_status
        and structured_resume.get("initial_status") == ExecutionStatus.PENDING
        and _text(structured_resume.get("continuation_execution_id")) == ref.stable_id
        and _text(structured_resume.get("source_execution_id")) == ref.owner_scope
        and _text(structured_resume.get("decision_digest")) == ref.digest
        and structured_digest == _canonical_digest(dict(structured_resume))
        and wait_receipt.execution_id == ref.owner_scope
        and decision_receipt.execution_id == ref.owner_scope
        and admission_receipt.execution_id == ref.owner_scope
        and admission_receipt.transition_kind
        == RECURSION_HITL_RESUME_ADMISSION_TRANSITION_KIND
        and admission_receipt.predecessor_seq == decision_receipt.committed_seq
        and len(matching_refs) == 1
        and matching_refs[0] == ref
        and marker.get("state") in {ADMISSION_STATE_RUNNABLE, ADMISSION_STATE_DEFERRED}
    )


def recursion_hitl_resume_participant_verifiers() -> dict[str, Any]:
    return {
        **recursion_hitl_checkpoint_participant_verifiers(),
        RECURSION_HITL_RESUME_EXECUTION_PARTICIPANT_KIND: (
            verify_recursion_hitl_resume_execution_participant
        ),
    }


def current_recursion_hitl_transition_clause(execution_id: Any) -> Any:
    """Select candidates after the newest wait, not authority to resume.

    Use the raw journal sequence, including malformed waits, so an older phase
    can never become current by filtering its successor away. Missing waits and
    malformed post-wait transitions remain candidates for fail-closed validation.
    Correlation works both for one execution and before the startup batch LIMIT.
    """
    wait = aliased(ExecutionEventJournal)
    latest_wait_seq = (
        select(func.max(wait.seq))
        .where(
            wait.execution_id == execution_id,
            wait.event_type == RECURSION_HITL_WAIT_TRANSITION_KIND,
        )
        .correlate_except(wait)
        .scalar_subquery()
    )
    return and_(
        ExecutionEventJournal.execution_id == execution_id,
        ExecutionEventJournal.event_type.in_(
            (RECURSION_HITL_DECISION_EVENT_TYPE, RECURSION_HITL_RESUME_ADMISSION_EVENT_TYPE)
        ),
        ExecutionEventJournal.seq > func.coalesce(latest_wait_seq, 0),
    )


async def _load_decision_row(
    db: Any,
    *,
    execution_id: str,
    decision_receipt: DurableTransitionReceipt | None,
) -> ExecutionEventJournal | None:
    if decision_receipt is not None:
        result = await db.execute(
            select(ExecutionEventJournal)
            .where(
                ExecutionEventJournal.execution_id == UUID(execution_id),
                ExecutionEventJournal.idempotency_key == decision_receipt.idempotency_key,
            )
            .limit(1)
        )
        return result.scalar_one_or_none()
    result = await db.execute(
        select(ExecutionEventJournal)
        .where(
            current_recursion_hitl_transition_clause(UUID(execution_id)),
            ExecutionEventJournal.event_type == RECURSION_HITL_DECISION_EVENT_TYPE,
        )
        .order_by(ExecutionEventJournal.seq.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()


async def load_recursion_hitl_decision_evidence(
    *,
    execution_id: Any,
    unit_of_work: Any,
    decision_receipt: DurableTransitionReceipt | None = None,
) -> RecursionHitlDecisionEvidence | None:
    normalized_execution_id = _required_text(execution_id, field_name="execution_id")
    async with unit_of_work.open("execution.recursion_hitl_resume.evidence_load") as db:
        decision_row = await _load_decision_row(
            db,
            execution_id=normalized_execution_id,
            decision_receipt=decision_receipt,
        )
        if decision_row is None:
            return None
        try:
            committed_decision_receipt = transition_receipt_from_committed_journal_row(
                decision_row
            )
        except ValueError as exc:
            raise RecursionHitlResumeAdmissionVerificationRequired(
                "recursion HITL decision journal receipt is invalid"
            ) from exc
        if decision_receipt is not None and committed_decision_receipt != decision_receipt:
            raise RecursionHitlResumeAdmissionVerificationRequired(
                "recursion HITL decision receipt does not match committed evidence"
            )
        decision_data = _event_data(decision_row)
        checkpoint_id = _required_text(
            decision_data.get("checkpoint_id"), field_name="decision checkpoint_id"
        )
        checkpoint = await db.get(CheckpointRecord, checkpoint_id)
        if checkpoint is None:
            raise RecursionHitlResumeAdmissionVerificationRequired(
                "recursion HITL checkpoint is missing"
            )
        checkpoint_payload = getattr(checkpoint, "payload", None)
        if not isinstance(checkpoint_payload, Mapping):
            raise RecursionHitlResumeAdmissionVerificationRequired(
                "recursion HITL checkpoint payload is invalid"
            )
        try:
            wait_receipt = transition_receipt_from_dict(
                checkpoint_payload.get(_DURABLE_TRANSITION_RECEIPT_FIELD)
            )
        except (TypeError, ValueError) as exc:
            raise RecursionHitlResumeAdmissionVerificationRequired(
                "recursion HITL wait receipt is invalid"
            ) from exc
        hitl_info = checkpoint_payload.get("hitl_info")
        if not isinstance(hitl_info, Mapping):
            raise RecursionHitlResumeAdmissionVerificationRequired(
                "recursion HITL checkpoint hitl_info is invalid"
            )

    if committed_decision_receipt.transition_kind != RECURSION_HITL_DECISION_TRANSITION_KIND:
        raise RecursionHitlResumeAdmissionVerificationRequired(
            "committed event is not a recursion HITL decision"
        )
    if wait_receipt.transition_kind != RECURSION_HITL_WAIT_TRANSITION_KIND:
        raise RecursionHitlResumeAdmissionVerificationRequired(
            "checkpoint event is not a recursion HITL wait"
        )
    checkpoint_ref = _checkpoint_ref(wait_receipt)
    tool_call_id = _required_text(
        hitl_info.get("tool_call_id"), field_name="checkpoint tool_call_id"
    )
    tool_name = _required_text(
        hitl_info.get("tool_name"), field_name="checkpoint tool_name"
    )
    interrupt_type = _required_text(
        hitl_info.get("interrupt_type") or "approval",
        field_name="checkpoint interrupt_type",
    ).lower()
    recursion_id = _required_text(
        checkpoint_payload.get("recursion_id"), field_name="checkpoint recursion_id"
    )
    step = checkpoint_payload.get("step")
    iteration = checkpoint_payload.get("iteration")
    if not isinstance(step, int) or isinstance(step, bool):
        raise RecursionHitlResumeAdmissionVerificationRequired("checkpoint step is invalid")
    if not isinstance(iteration, int) or isinstance(iteration, bool):
        raise RecursionHitlResumeAdmissionVerificationRequired(
            "checkpoint iteration is invalid"
        )
    semantic_decision = _required_text(
        decision_data.get("semantic_decision"), field_name="semantic_decision"
    )
    decision = decision_data.get("decision")
    if not isinstance(decision, Mapping):
        raise RecursionHitlResumeAdmissionVerificationRequired(
            "recursion HITL decision payload is invalid"
        )
    decision_digest = _required_text(
        decision_data.get("decision_digest"), field_name="decision_digest"
    )
    if decision_digest != _canonical_digest(dict(decision)):
        raise RecursionHitlResumeAdmissionVerificationRequired(
            "recursion HITL decision digest mismatch"
        )
    if (
        wait_receipt.execution_id != normalized_execution_id
        or committed_decision_receipt.execution_id != normalized_execution_id
        or wait_receipt.session_id != committed_decision_receipt.session_id
        or wait_receipt.user_id != committed_decision_receipt.user_id
        or wait_receipt.ai_instance_id != committed_decision_receipt.ai_instance_id
        or wait_receipt.turn_id != committed_decision_receipt.turn_id
        or checkpoint_ref.stable_id != checkpoint_id
        or _text(decision_data.get("tool_call_id")) != tool_call_id
        or _text(decision_data.get("tool_name")) != tool_name
        or (_text(decision_data.get("interrupt_type")) or "approval").lower()
        != interrupt_type
        or _text(decision_data.get("caused_by_execution_id"))
        != wait_receipt.execution_id
        or decision_data.get("caused_by_seq") != wait_receipt.committed_seq
        or _text(decision_data.get("caused_by_idempotency_key"))
        != wait_receipt.idempotency_key
    ):
        raise RecursionHitlResumeAdmissionVerificationRequired(
            "recursion HITL wait, decision, and checkpoint occurrence mismatch"
        )

    verifiers = recursion_hitl_checkpoint_participant_verifiers()
    wait_validation = await validate_transition_receipt(
        wait_receipt,
        requirement=ReceiptRequirement(
            expected_transition_kind=RECURSION_HITL_WAIT_TRANSITION_KIND,
            expected_execution_id=wait_receipt.execution_id,
            expected_session_id=wait_receipt.session_id,
            expected_user_id=wait_receipt.user_id,
            expected_ai_instance_id=wait_receipt.ai_instance_id,
            expected_turn_id=wait_receipt.turn_id,
            require_current_process_generation=False,
            allow_execution_state_status_drift=True,
            freshness_policy=ReceiptFreshnessPolicy.AT_LEAST_CUT,
            required_participant_kinds=frozenset(
                {"execution_state", RECURSION_HITL_WAIT_CHECKPOINT_PARTICIPANT_KIND}
            ),
        ),
        unit_of_work=unit_of_work,
        participant_verifiers=verifiers,
    )
    decision_validation = await validate_transition_receipt(
        committed_decision_receipt,
        requirement=ReceiptRequirement(
            expected_transition_kind=RECURSION_HITL_DECISION_TRANSITION_KIND,
            expected_execution_id=wait_receipt.execution_id,
            expected_session_id=wait_receipt.session_id,
            expected_user_id=wait_receipt.user_id,
            expected_ai_instance_id=wait_receipt.ai_instance_id,
            expected_turn_id=wait_receipt.turn_id,
            require_current_process_generation=False,
            allow_execution_state_status_drift=True,
            freshness_policy=ReceiptFreshnessPolicy.AT_LEAST_CUT,
            required_participant_kinds=frozenset(
                {RECURSION_HITL_WAIT_CHECKPOINT_PARTICIPANT_KIND}
            ),
        ),
        unit_of_work=unit_of_work,
        participant_verifiers=verifiers,
    )
    if not wait_validation.accepted or wait_validation.receipt is None:
        raise RecursionHitlResumeAdmissionVerificationRequired(
            f"recursion HITL wait could not be proven: {wait_validation.reason}"
        )
    if not decision_validation.accepted or decision_validation.receipt is None:
        raise RecursionHitlResumeAdmissionVerificationRequired(
            f"recursion HITL decision could not be proven: {decision_validation.reason}"
        )
    return RecursionHitlDecisionEvidence(
        wait_receipt=wait_validation.receipt,
        decision_receipt=decision_validation.receipt,
        checkpoint_id=checkpoint_id,
        checkpoint_payload=clone_json_value(dict(checkpoint_payload)),
        hitl_info=clone_json_value(dict(hitl_info)),
        recursion_id=recursion_id,
        step=step,
        iteration=iteration,
        tool_call_id=tool_call_id,
        tool_name=tool_name,
        interrupt_type=interrupt_type,
        semantic_decision=semantic_decision,
        decision=clone_json_value(dict(decision)),
        decision_digest=decision_digest,
    )


async def _assert_only_decided_tool_barrier_remains(
    *,
    unit_of_work: Any,
    evidence: RecursionHitlDecisionEvidence,
) -> None:
    async with unit_of_work.open("execution.recursion_hitl_resume.barrier_check") as db:
        events = await crud_execution_event_journal.list_execution_events(
            db,
            execution_id=UUID(evidence.wait_receipt.execution_id),
            limit=5001,
        )
    if len(events) > 5000:
        raise RecursionHitlResumeAdmissionVerificationRequired(
            "recursion HITL resume barrier scan exceeded its safety bound"
        )
    current_wait_row = next(
        (row for row in reversed(events)
         if _text(getattr(row, "event_type", None)) == RECURSION_HITL_WAIT_TRANSITION_KIND),
        None,
    )
    try:
        current_wait_receipt = (
            transition_receipt_from_committed_journal_row(current_wait_row)
            if current_wait_row is not None else None
        )
    except (TypeError, ValueError) as exc:
        raise RecursionHitlResumeAdmissionVerificationRequired(
            "recursion HITL current wait receipt is invalid"
        ) from exc
    if current_wait_receipt != evidence.wait_receipt:
        raise RecursionHitlResumeAdmissionVerificationRequired(
            "recursion HITL decision does not belong to the current pending wait"
        )
    unresolved: set[str] = set()
    unknown: list[str] = []
    target_identity = f"call:{evidence.tool_call_id}"
    shell_settlements = shell_background_terminal_settlements(events)
    for row in events:
        event_type = _text(getattr(row, "event_type", None))
        if event_type == "shell_background_task":
            identity = shell_settlements.get(getattr(row, "seq", None))
            if identity is not None:
                unresolved.discard(identity)
            continue
        if event_type not in _TOOL_INTENT_EVENT_TYPES | TOOL_TERMINAL_EVENT_TYPES | {
            TOOL_CLIENT_EVENT_TYPE
        }:
            continue
        data = _event_data(row)
        identity = tool_barrier_identity(data)
        if identity is None:
            unknown.append(f"{event_type}@{getattr(row, 'seq', 0)}")
            continue
        if event_type in TOOL_TERMINAL_EVENT_TYPES:
            if shell_settlements.get(getattr(row, "seq", None)) == identity or tool_terminal_event_is_semantically_settled(event_type, data):
                unresolved.discard(identity)
            else:
                unresolved.add(identity)
            continue
        if event_type == TOOL_CLIENT_EVENT_TYPE and client_tool_event_is_terminal(data):
            unresolved.discard(identity)
            continue
        unresolved.add(identity)
    unexpected = sorted(identity for identity in unresolved if identity != target_identity)
    if unknown or target_identity not in unresolved or unexpected:
        raise RecursionHitlResumeAdmissionVerificationRequired(
            "recursion HITL resume requires exactly the decided unresolved occurrence; "
            f"target_present={target_identity in unresolved} unexpected={unexpected} unknown={unknown}"
        )


def build_structured_recursion_hitl_resume(
    *,
    evidence: RecursionHitlDecisionEvidence,
    admission_receipt: DurableTransitionReceipt,
    source_execution_id: str,
    continuation_execution_id: Any | None = None,
) -> dict[str, Any]:
    transcript = evidence.checkpoint_payload.get("pre_wait_transcript")
    if not isinstance(transcript, list):
        raise RecursionHitlResumeAdmissionVerificationRequired(
            "recursion HITL checkpoint pre_wait_transcript is invalid"
        )
    pending_tool_call = {
        "tool_name": evidence.tool_name,
        "tool_call_id": evidence.tool_call_id,
        "tool_args": clone_json_value(evidence.hitl_info.get("tool_args") or {}),
    }
    # Carry only a server-produced, matching cost disclosure from the verified
    # wait checkpoint. Do not treat a decision payload as the disclosed notice.
    from kait_os_main.core.permissions.generation_consent import generation_notice

    notice = generation_notice(evidence.tool_name, pending_tool_call['tool_args'])
    if notice and notice == evidence.hitl_info.get('reason'):
        pending_tool_call['generation_notice'] = notice
    semantic = evidence.semantic_decision
    if semantic == "question_answered":
        decision_kind = "question_answered"
        ask_resolution = {
            "resolution": "answered",
            "answer": clone_json_value(evidence.decision.get("answer")),
        }
        modified_args = None
    elif semantic == "question_dismissed":
        decision_kind = "question_dismissed"
        ask_resolution = {"resolution": "cancelled"}
        modified_args = None
    elif semantic == "approval_approved":
        modified_args_value = evidence.decision.get("modified_args")
        modified_args = (
            clone_json_value(dict(modified_args_value))
            if isinstance(modified_args_value, Mapping)
            else None
        )
        decision_kind = "modify" if modified_args is not None else "approve"
        ask_resolution = None
    elif semantic == "approval_rejected":
        decision_kind = "reject"
        ask_resolution = None
        modified_args = None
    else:
        raise RecursionHitlResumeAdmissionVerificationRequired(
            f"unsupported recursion HITL semantic decision: {semantic}"
        )
    return {
        "schema": RECURSION_HITL_STRUCTURED_RESUME_SCHEMA,
        "initial_status": ExecutionStatus.PENDING,
        "source_execution_id": source_execution_id,
        "continuation_execution_id": (
            _required_text(
                continuation_execution_id,
                field_name="continuation_execution_id",
            )
            if continuation_execution_id is not None
            else None
        ),
        "source_turn_id": evidence.wait_receipt.turn_id,
        "checkpoint_id": evidence.checkpoint_id,
        "recursion_id": evidence.recursion_id,
        "step": evidence.step,
        "iteration": evidence.iteration,
        "interrupt_type": evidence.interrupt_type,
        "semantic_decision": semantic,
        "decision_kind": decision_kind,
        "decision_digest": evidence.decision_digest,
        "decision": clone_json_value(evidence.decision),
        "pending_tool_call": pending_tool_call,
        "modified_args": modified_args,
        "ask_resolution": ask_resolution,
        "pre_wait_transcript": clone_json_value(transcript),
        "wait_receipt": transition_receipt_to_dict(evidence.wait_receipt),
        "decision_receipt": transition_receipt_to_dict(evidence.decision_receipt),
        "admission_receipt": transition_receipt_to_dict(admission_receipt),
    }


def build_recursion_hitl_resume_continuation_input(
    *,
    source_state: Any,
    continuation_execution_id: Any,
    structured_resume: Mapping[str, Any],
) -> dict[str, Any]:
    source_execution_id = _required_text(
        getattr(source_state, "execution_id", None), field_name="source execution_id"
    )
    ai_instance_id = _required_text(
        getattr(source_state, "ai_instance_id", None), field_name="source ai_instance_id"
    )
    session_id = _required_text(
        getattr(source_state, "session_id", None), field_name="source session_id"
    )
    user_id = _required_text(
        getattr(source_state, "user_id", None), field_name="source user_id"
    )
    continuation_id = _required_text(
        continuation_execution_id, field_name="continuation execution_id"
    )
    structured_payload = clone_json_value(dict(structured_resume))
    structured_digest = _canonical_digest(structured_payload)
    return mark_session_continuation_candidate(
        {
            "source": RECURSION_HITL_RESUME_INPUT_SOURCE,
            "ai_instance_id": ai_instance_id,
            "session_id": session_id,
            "user_message": "",
            "input_type": "text",
            "attachments": [],
            "metadata": {
                "source": RECURSION_HITL_RESUME_INPUT_SOURCE,
                "turn_id": structured_resume.get("source_turn_id"),
                "structured_recursion_hitl_resume": structured_payload,
                "structured_recursion_hitl_resume_digest": structured_digest,
                "continuation_execution_id": continuation_id,
                "source_execution_id": source_execution_id,
                "actor": {
                    "kind": "resident_ai",
                    "origin": "recursion_hitl_resume_admission",
                    "id": ai_instance_id,
                    "account_id": user_id,
                    "name": "RecursionHITLResume",
                },
                "is_meta": True,
                "visibility": "model_context",
                "user_visible_projection": False,
                "exclude_from_compaction_original_user_prompt": True,
            },
            "interrupt_mode": "save",
        },
        source=RECURSION_HITL_RESUME_INPUT_SOURCE,
    )


def _continuation_execution_id(
    *,
    transition_identity: str,
    requested: Any | None,
) -> UUID:
    deterministic = uuid5(
        NAMESPACE_URL,
        f"kait:recursion-hitl-resume:{transition_identity}",
    )
    if requested is None:
        return deterministic
    requested_id = UUID(str(requested))
    if requested_id != deterministic:
        raise RecursionHitlResumeAdmissionConflict(
            "recursion HITL continuation identity must be deterministic"
        )
    return requested_id


def _existing_continuation_matches(
    state: Any,
    *,
    source_execution_id: str,
    continuation_execution_id: UUID,
    decision_digest: str,
    admission_receipt: DurableTransitionReceipt,
) -> bool:
    input_data = getattr(state, "input_data", None)
    metadata = input_data.get("metadata") if isinstance(input_data, Mapping) else None
    structured = (
        metadata.get("structured_recursion_hitl_resume")
        if isinstance(metadata, Mapping)
        else None
    )
    if not isinstance(structured, Mapping):
        return False
    try:
        wait_receipt = transition_receipt_from_dict(structured.get("wait_receipt"))
        decision_receipt = transition_receipt_from_dict(structured.get("decision_receipt"))
    except (TypeError, ValueError):
        return False
    return bool(
        _text(getattr(state, "execution_id", None)) == str(continuation_execution_id)
        and _text(getattr(state, "recovery_source_execution_id", None))
        == source_execution_id
        and _text(getattr(state, "session_id", None)) == admission_receipt.session_id
        and _text(getattr(state, "user_id", None)) == admission_receipt.user_id
        and _text(getattr(state, "ai_instance_id", None))
        == admission_receipt.ai_instance_id
        and isinstance(input_data, Mapping)
        and input_data.get("source") == RECURSION_HITL_RESUME_INPUT_SOURCE
        and input_data.get("user_message") == ""
        and isinstance(metadata, Mapping)
        and _text(metadata.get("continuation_execution_id"))
        == str(continuation_execution_id)
        and _text(metadata.get("source_execution_id")) == source_execution_id
        and structured.get("schema") == RECURSION_HITL_STRUCTURED_RESUME_SCHEMA
        and structured.get("initial_status") == ExecutionStatus.PENDING
        and _text(structured.get("source_execution_id")) == source_execution_id
        and _text(structured.get("continuation_execution_id"))
        == str(continuation_execution_id)
        and _text(structured.get("decision_digest")) == decision_digest
        and wait_receipt.execution_id == source_execution_id
        and decision_receipt.execution_id == source_execution_id
        and structured.get("admission_receipt")
        == transition_receipt_to_dict(admission_receipt)
        and _text(metadata.get("structured_recursion_hitl_resume_digest"))
        == _canonical_digest(dict(structured))
    )


async def _verify_committed_admission(
    *, unit_of_work: Any, evidence: RecursionHitlDecisionEvidence,
    admission_receipt: DurableTransitionReceipt,
) -> DurableTransitionReceipt:
    source_execution_id = evidence.wait_receipt.execution_id
    validation = await validate_transition_receipt(
        admission_receipt,
        requirement=ReceiptRequirement(
            expected_transition_kind=RECURSION_HITL_RESUME_ADMISSION_TRANSITION_KIND,
            expected_execution_id=source_execution_id,
            expected_session_id=evidence.wait_receipt.session_id,
            expected_user_id=evidence.wait_receipt.user_id,
            expected_ai_instance_id=evidence.wait_receipt.ai_instance_id,
            expected_turn_id=evidence.wait_receipt.turn_id,
            require_current_process_generation=False,
            allow_execution_state_status_drift=True,
            freshness_policy=ReceiptFreshnessPolicy.AT_LEAST_CUT,
            required_participant_kinds=frozenset(
                {RECURSION_HITL_RESUME_EXECUTION_PARTICIPANT_KIND}
            ),
        ),
        unit_of_work=unit_of_work,
        participant_verifiers=recursion_hitl_resume_participant_verifiers(),
    )
    if not validation.accepted or validation.receipt is None:
        raise RecursionHitlResumeAdmissionVerificationRequired(
            f"recursion HITL resume admission could not be proven: {validation.reason}"
        )
    committed_receipt = validation.receipt
    decision_successor_validation = await validate_transition_receipt(
        evidence.decision_receipt,
        requirement=ReceiptRequirement(
            expected_transition_kind=RECURSION_HITL_DECISION_TRANSITION_KIND,
            expected_execution_id=source_execution_id,
            expected_session_id=evidence.wait_receipt.session_id,
            expected_user_id=evidence.wait_receipt.user_id,
            expected_ai_instance_id=evidence.wait_receipt.ai_instance_id,
            expected_turn_id=evidence.wait_receipt.turn_id,
            require_current_process_generation=False,
            allow_execution_state_status_drift=True,
            freshness_policy=ReceiptFreshnessPolicy.EXPECTED_SUCCESSOR,
            expected_successor_seq=committed_receipt.committed_seq,
            required_participant_kinds=frozenset(
                {RECURSION_HITL_WAIT_CHECKPOINT_PARTICIPANT_KIND}
            ),
        ),
        unit_of_work=unit_of_work,
        participant_verifiers=recursion_hitl_checkpoint_participant_verifiers(),
    )
    if not decision_successor_validation.accepted:
        raise RecursionHitlResumeAdmissionVerificationRequired(
            "recursion HITL decision was not exactly consumed by admission: "
            f"{decision_successor_validation.reason}"
        )

    return committed_receipt


def _matches_committed_decision(structured, evidence, receipt, successor_id) -> bool:
    # The successor digest lives next to its payload. Reconstruct the expected
    # order AND decision from independent, verified checkpoint/journal facts.
    expected = build_structured_recursion_hitl_resume(
        evidence=evidence, admission_receipt=receipt, source_execution_id=evidence.wait_receipt.execution_id,
        continuation_execution_id=successor_id,
    )
    return _canonical_digest(dict(structured)) == _canonical_digest(expected)


async def load_recursion_hitl_recovery_cut(*, unit_of_work: Any, source: Any, successor: Any) -> int:
    """Inherit work up to the proved wait. Historical links cannot grant a live execution lease."""
    source_id = str(source.execution_id)
    successor_id = UUID(str(successor.execution_id))
    metadata = (successor.input_data or {}).get('metadata') or {}
    structured = metadata.get('structured_recursion_hitl_resume') if isinstance(metadata, Mapping) else None
    if (not isinstance(structured, Mapping) or source.status != ExecutionStatus.INTERRUPTED
            or source.recovery_disposition != 'continuation_created'
            or any(getattr(source, k, None) is not None for k in ('lease_owner', 'process_generation', 'lease_expires_at'))):
        raise ValueError('unproven recursion HITL predecessor')
    decision = transition_receipt_from_dict(structured.get('decision_receipt'))
    admission = transition_receipt_from_dict(structured.get('admission_receipt'))
    evidence = await load_recursion_hitl_decision_evidence(
        execution_id=source_id, unit_of_work=unit_of_work, decision_receipt=decision,
    )
    if evidence is None or not _existing_continuation_matches(
        successor, source_execution_id=source_id, continuation_execution_id=successor_id,
        decision_digest=evidence.decision_digest, admission_receipt=admission,
    ):
        raise ValueError('unproven recursion HITL successor')
    receipt = await _verify_committed_admission(
        unit_of_work=unit_of_work, evidence=evidence, admission_receipt=admission,
    )
    if (not any(ref.kind == RECURSION_HITL_RESUME_EXECUTION_PARTICIPANT_KIND
                and ref.stable_id == str(successor_id) and ref.owner_scope == source_id
                for ref in receipt.participant_refs)
            or metadata.get('turn_id') != evidence.wait_receipt.turn_id
            or not _matches_committed_decision(structured, evidence, receipt, successor_id)):
        raise ValueError('recursion HITL receipt or order mismatch')
    return evidence.wait_receipt.committed_seq - 1


async def _load_committed_resume_result(
    *,
    unit_of_work: Any,
    evidence: RecursionHitlDecisionEvidence,
    admission_receipt: DurableTransitionReceipt,
    continuation_execution_id: UUID,
    identity: ExecutionProcessIdentity,
    publication_claim_acquired_by_call: bool = False,
    acquired_publication_claim_token: str | None = None,
    acquired_publication_process_generation: str | None = None,
) -> RecursionHitlResumeAdmissionResult:
    source_execution_id = evidence.wait_receipt.execution_id
    committed_receipt = await _verify_committed_admission(
        unit_of_work=unit_of_work, evidence=evidence, admission_receipt=admission_receipt,
    )
    async with unit_of_work.open("execution.recursion_hitl_resume.fresh_result") as db:
        source_state = await db.get(ExecutionState, UUID(source_execution_id))
        continuation_state = await db.get(ExecutionState, continuation_execution_id)
        if source_state is None or continuation_state is None:
            raise RecursionHitlResumeAdmissionVerificationRequired(
                "recursion HITL source or linked successor is missing after admission"
            )
        if not _existing_continuation_matches(
            continuation_state,
            source_execution_id=source_execution_id,
            continuation_execution_id=continuation_execution_id,
            decision_digest=evidence.decision_digest,
            admission_receipt=committed_receipt,
        ):
            raise RecursionHitlResumeAdmissionConflict(
                "existing linked continuation belongs to another recovery owner"
            )
        if (
            _text(getattr(source_state, "status", None)) != ExecutionStatus.INTERRUPTED
            or _text(getattr(source_state, "recovery_disposition", None))
            != "continuation_created"
            or getattr(source_state, "lease_owner", None) is not None
            or getattr(source_state, "process_generation", None) is not None
            or getattr(source_state, "lease_expires_at", None) is not None
        ):
            raise RecursionHitlResumeAdmissionVerificationRequired(
                "recursion HITL source lifecycle was not durably finalized"
            )
        input_data = clone_json_value(dict(continuation_state.input_data or {}))
        metadata = input_data.get("metadata") if isinstance(input_data, Mapping) else None
        structured = (
            metadata.get("structured_recursion_hitl_resume")
            if isinstance(metadata, Mapping)
            else None
        )
        if (not isinstance(structured, Mapping) or metadata.get('turn_id') != evidence.wait_receipt.turn_id
                or not _matches_committed_decision(structured, evidence, committed_receipt, continuation_execution_id)):
            raise RecursionHitlResumeAdmissionVerificationRequired(
                "structured recursion HITL resume does not match the committed decision"
            )
        marker = get_session_continuation_admission(continuation_state)
        admission_state = _text(marker.get("state"))
        if admission_state not in {ADMISSION_STATE_RUNNABLE, ADMISSION_STATE_DEFERRED}:
            raise RecursionHitlResumeAdmissionVerificationRequired(
                "linked recursion HITL successor has no durable session admission"
            )
        queue_state = _text(marker.get("queue_state"))
        claim_token = _text(marker.get("enqueue_claim_token"))
        claim_generation = _text(marker.get("enqueue_claim_process_generation"))
        should_enqueue = False
        if publication_claim_acquired_by_call:
            if (
                admission_state != ADMISSION_STATE_RUNNABLE
                or queue_state != "enqueue_claimed"
                or not acquired_publication_claim_token
                or not acquired_publication_process_generation
                or acquired_publication_process_generation
                != identity.process_generation
                or claim_token != acquired_publication_claim_token
                or claim_generation != acquired_publication_process_generation
            ):
                raise RecursionHitlResumeAdmissionVerificationRequired(
                    "caller-acquired recursion HITL publication claim is no longer authoritative"
                )
            should_enqueue = True
        blocking_execution_id = _text(marker.get("blocked_by_execution_id"))

    return RecursionHitlResumeAdmissionResult(
        evidence=evidence,
        admission_receipt=committed_receipt,
        continuation_execution_id=str(continuation_execution_id),
        structured_resume=clone_json_value(dict(structured)),
        input_data=input_data,
        session_admission_state=admission_state,
        blocking_execution_id=blocking_execution_id,
        publication_claim_acquired_by_call=publication_claim_acquired_by_call,
        should_enqueue=should_enqueue,
        publication_claim_token=(
            acquired_publication_claim_token if should_enqueue else None
        ),
        publication_process_generation=(
            acquired_publication_process_generation if should_enqueue else None
        ),
        lease_owner=identity.lease_owner,
        process_generation=identity.process_generation,
    )


async def verify_structured_recursion_hitl_resume_consumer(
    *,
    structured_resume: Mapping[str, Any],
    continuation_execution_id: Any,
    unit_of_work: Any,
    process_identity: ExecutionProcessIdentity,
) -> RecursionHitlResumeAdmissionResult:
    """Fresh-verify one v1 successor payload and its exact live runner lease.

    The structured marker is authority-bearing. Any mismatch fails closed rather
    than degrading into a fresh turn or generic continuation.
    """

    if not isinstance(structured_resume, Mapping):
        raise RecursionHitlResumeAdmissionVerificationRequired(
            "structured recursion HITL resume payload is required"
        )
    if structured_resume.get("schema") != RECURSION_HITL_STRUCTURED_RESUME_SCHEMA:
        raise RecursionHitlResumeAdmissionVerificationRequired(
            "unsupported structured recursion HITL resume schema"
        )
    if not isinstance(process_identity, ExecutionProcessIdentity):
        raise RecursionHitlResumeAdmissionVerificationRequired(
            "structured recursion HITL resume requires the current runner identity"
        )

    continuation_id = UUID(
        _required_text(continuation_execution_id, field_name="continuation_execution_id")
    )
    if _text(structured_resume.get("continuation_execution_id")) != str(continuation_id):
        raise RecursionHitlResumeAdmissionVerificationRequired(
            "structured recursion HITL successor identity mismatch"
        )
    source_execution_id = _required_text(
        structured_resume.get("source_execution_id"),
        field_name="source_execution_id",
    )
    try:
        wait_receipt = transition_receipt_from_dict(structured_resume.get("wait_receipt"))
        decision_receipt = transition_receipt_from_dict(
            structured_resume.get("decision_receipt")
        )
        admission_receipt = transition_receipt_from_dict(
            structured_resume.get("admission_receipt")
        )
    except (TypeError, ValueError) as exc:
        raise RecursionHitlResumeAdmissionVerificationRequired(
            "structured recursion HITL receipt chain is invalid"
        ) from exc
    if (
        wait_receipt.execution_id != source_execution_id
        or decision_receipt.execution_id != source_execution_id
        or admission_receipt.execution_id != source_execution_id
    ):
        raise RecursionHitlResumeAdmissionVerificationRequired(
            "structured recursion HITL receipt owner mismatch"
        )

    evidence = await load_recursion_hitl_decision_evidence(
        execution_id=source_execution_id,
        unit_of_work=unit_of_work,
        decision_receipt=decision_receipt,
    )
    if evidence is None:
        raise RecursionHitlResumeAdmissionVerificationRequired(
            "structured recursion HITL decision evidence is missing"
        )
    if evidence.wait_receipt != wait_receipt:
        raise RecursionHitlResumeAdmissionVerificationRequired(
            "structured recursion HITL wait receipt mismatch"
        )
    await _assert_only_decided_tool_barrier_remains(
        unit_of_work=unit_of_work,
        evidence=evidence,
    )
    result = await _load_committed_resume_result(
        unit_of_work=unit_of_work,
        evidence=evidence,
        admission_receipt=admission_receipt,
        continuation_execution_id=continuation_id,
        identity=process_identity,
    )
    if result.structured_resume != clone_json_value(dict(structured_resume)):
        raise RecursionHitlResumeAdmissionVerificationRequired(
            "structured recursion HITL payload does not match committed successor"
        )

    async with unit_of_work.open("execution.recursion_hitl_resume.consumer_lease") as db:
        state = await execution_lease.lock_execution_state_for_owned_lease(
            db,
            execution_id=continuation_id,
            lease_owner=process_identity.lease_owner,
            process_generation=process_identity.process_generation,
        )
        if state is None:
            raise RecursionHitlResumeAdmissionVerificationRequired(
                "structured recursion HITL successor lease is not current and unexpired"
            )
    return result


async def fence_structured_recursion_hitl_resume_side_effect(
    *,
    continuation_execution_id: Any,
    unit_of_work: Any,
    process_identity: ExecutionProcessIdentity,
) -> None:
    """Fence the exact successor lease immediately before approved tool dispatch."""

    continuation_id = UUID(
        _required_text(continuation_execution_id, field_name="continuation_execution_id")
    )
    async with unit_of_work.open("execution.recursion_hitl_resume.side_effect_fence") as db:
        state = await execution_lease.lock_execution_state_for_owned_lease(
            db,
            execution_id=continuation_id,
            lease_owner=process_identity.lease_owner,
            process_generation=process_identity.process_generation,
        )
        if state is None:
            raise RecursionHitlResumeAdmissionVerificationRequired(
                "structured recursion HITL successor lease was lost before tool dispatch"
            )


async def admit_recursion_hitl_decision_resume(
    *,
    source_execution_id: Any,
    unit_of_work: Any,
    process_identity: ExecutionProcessIdentity | None = None,
    continuation_execution_id: Any | None = None,
    decision_receipt: DurableTransitionReceipt | None = None,
) -> RecursionHitlResumeAdmissionResult:
    evidence = await load_recursion_hitl_decision_evidence(
        execution_id=source_execution_id,
        unit_of_work=unit_of_work,
        decision_receipt=decision_receipt,
    )
    if evidence is None:
        raise RecursionHitlResumeAdmissionVerificationRequired(
            "recursion HITL decision is missing"
        )
    await _assert_only_decided_tool_barrier_remains(
        unit_of_work=unit_of_work,
        evidence=evidence,
    )
    identity = process_identity or build_execution_process_identity(
        component=RECURSION_HITL_RESUME_ACTOR_COMPONENT
    )
    source_execution_id_text = evidence.wait_receipt.execution_id
    transition_identity = _canonical_digest(
        {
            "decision_execution_id": evidence.decision_receipt.execution_id,
            "decision_seq": evidence.decision_receipt.committed_seq,
            "decision_idempotency_key": evidence.decision_receipt.idempotency_key,
            "decision_digest": evidence.decision_digest,
        }
    )
    continuation_id = _continuation_execution_id(
        transition_identity=transition_identity,
        requested=continuation_execution_id,
    )
    participant_ref = DurableParticipantRef(
        kind=RECURSION_HITL_RESUME_EXECUTION_PARTICIPANT_KIND,
        stable_id=str(continuation_id),
        owner_scope=source_execution_id_text,
        expected_version_or_status=RECURSION_HITL_STRUCTURED_RESUME_SCHEMA,
        digest=evidence.decision_digest,
    )
    spec = DurableTransitionSpec(
        transition_kind=RECURSION_HITL_RESUME_ADMISSION_TRANSITION_KIND,
        transition_id=f"rhitl_resume_{transition_identity[:32]}",
        execution_id=source_execution_id_text,
        event_type=RECURSION_HITL_RESUME_ADMISSION_EVENT_TYPE,
        idempotency_key=f"dtt:recursion_hitl_resume:{transition_identity}",
        data={
            "schema_version": RECURSION_HITL_RESUME_ADMISSION_SCHEMA_VERSION,
            "checkpoint_id": evidence.checkpoint_id,
            "recursion_id": evidence.recursion_id,
            "step": evidence.step,
            "iteration": evidence.iteration,
            "tool_call_id": evidence.tool_call_id,
            "tool_name": evidence.tool_name,
            "interrupt_type": evidence.interrupt_type,
            "semantic_decision": evidence.semantic_decision,
            "decision_digest": evidence.decision_digest,
            "continuation_execution_id": str(continuation_id),
            "caused_by_execution_id": evidence.decision_receipt.execution_id,
            "caused_by_seq": evidence.decision_receipt.committed_seq,
            "caused_by_idempotency_key": evidence.decision_receipt.idempotency_key,
        },
        session_id=evidence.wait_receipt.session_id,
        ai_instance_id=evidence.wait_receipt.ai_instance_id,
        user_id=evidence.wait_receipt.user_id,
        turn_id=evidence.wait_receipt.turn_id,
        source=RECURSION_HITL_RESUME_ADMISSION_SOURCE,
        expected_predecessor_seq=evidence.decision_receipt.committed_seq,
        participant_refs=(participant_ref,),
        process_generation=None,
        require_process_generation=False,
    )

    acquired_publication_claim_token: str | None = None
    acquired_publication_process_generation: str | None = None
    publication_claim_acquired_by_call = False

    async def _prepare_successor(
        db: Any,
        context: DurableTransitionContext,
    ) -> None:
        nonlocal acquired_publication_claim_token
        nonlocal acquired_publication_process_generation
        nonlocal publication_claim_acquired_by_call
        source_state = await db.get(ExecutionState, UUID(source_execution_id_text))
        if source_state is None:
            raise DurableTransitionConflict("recursion HITL source execution is missing")
        if _text(getattr(source_state, "status", None)) == ExecutionStatus.RUNNING:
            # An answer can beat startup recovery after process death. The exact
            # decided occurrence was validated above; do not require a previous
            # scanner to have parked it. Claim and release the existing session
            # epoch in this SAME admission transaction, never bypass its fence.
            claimed = await execution_recovery.claim_expired_execution_for_recovery(
                db,
                execution_id=UUID(source_execution_id_text),
                lease_owner=identity.lease_owner,
                process_generation=identity.process_generation,
                lease_ttl_seconds=RUNNER_LEASE_TTL_SECONDS,
            )
            if claimed is None:
                raise DurableTransitionConflict(
                    "HITL answer is saved, but the source is live or its recovery "
                    "lease/session slot cannot be claimed; no continuation was started."
                )
            parked = await execution_recovery.park_claimed_execution_for_recursion_hitl(
                db,
                execution_id=UUID(source_execution_id_text),
                lease_owner=identity.lease_owner,
                process_generation=identity.process_generation,
                slot_receipt=getattr(claimed, "_session_runnable_slot_receipt", None),
                error_info={
                    "reason": "recursion_hitl_decision_after_waiter_loss",
                    "reason_category": "hitl",
                    "decision_seq": evidence.decision_receipt.committed_seq,
                },
            )
            if not parked:
                raise DurableTransitionConflict(
                    "HITL answer is saved, but the source recovery epoch could not "
                    "be parked; no continuation was started."
                )
            await db.refresh(source_state)
        if _text(getattr(source_state, "status", None)) != ExecutionStatus.INTERRUPTED:
            raise DurableTransitionConflict(
                "recursion HITL source is not in interrupted wait state"
            )
        if _text(getattr(source_state, "recovery_disposition", None)) not in {
            "recursion_hitl_parked",
            "claimed",
        }:
            raise DurableTransitionConflict(
                "recursion HITL source does not own the parked lifecycle"
            )
        existing_owner = _text(getattr(source_state, "lease_owner", None))
        existing_generation = _text(getattr(source_state, "process_generation", None))
        if existing_owner not in (None, identity.lease_owner) or existing_generation not in (
            None,
            identity.process_generation,
        ):
            raise DurableTransitionConflict(
                "recursion HITL source is claimed by another resume actor"
            )

        structured_resume = build_structured_recursion_hitl_resume(
            evidence=evidence,
            admission_receipt=context.candidate_receipt,
            source_execution_id=source_execution_id_text,
            continuation_execution_id=continuation_id,
        )
        input_data = build_recursion_hitl_resume_continuation_input(
            source_state=source_state,
            continuation_execution_id=continuation_id,
            structured_resume=structured_resume,
        )
        existing = await execution_recovery_continuations.get_recovery_continuation_for_source(
            db,
            source_execution_id=UUID(source_execution_id_text),
        )
        if existing is None:
            continuation_state = await crud_execution_state.create_execution_state(
                db=db,
                execution_id=continuation_id,
                session_id=source_state.session_id,
                ai_instance_id=source_state.ai_instance_id,
                user_id=source_state.user_id,
                input_data=input_data,
                recovery_source_execution_id=UUID(source_execution_id_text),
            )
        else:
            continuation_state = existing
            if not _existing_continuation_matches(
                continuation_state,
                source_execution_id=source_execution_id_text,
                continuation_execution_id=continuation_id,
                decision_digest=evidence.decision_digest,
                admission_receipt=context.candidate_receipt,
            ):
                raise DurableTransitionConflict(
                    "existing linked continuation belongs to another recovery owner"
                )

        session_admission = await admit_session_continuation(
            db,
            state=continuation_state,
            process_generation=identity.process_generation,
        )
        if session_admission.state not in {
            ADMISSION_STATE_RUNNABLE,
            ADMISSION_STATE_DEFERRED,
        }:
            raise DurableTransitionConflict(
                f"structured recursion resume was suppressed: {session_admission.state}"
            )
        if session_admission.should_enqueue:
            if (
                not session_admission.publication_claim_token
                or session_admission.publication_process_generation
                != identity.process_generation
            ):
                raise DurableTransitionConflict(
                    "structured recursion resume acquired an incomplete publication claim"
                )
            acquired_publication_claim_token = (
                session_admission.publication_claim_token
            )
            acquired_publication_process_generation = (
                session_admission.publication_process_generation
            )
            publication_claim_acquired_by_call = True
        source_state.recovery_disposition = "continuation_created"
        source_state.lease_owner = None
        source_state.process_generation = None
        source_state.lease_expires_at = None
        await db.flush()

    try:
        admission_receipt = await commit_transition(
            spec,
            unit_of_work=unit_of_work,
            participants=(_prepare_successor,),
            participant_verifiers=recursion_hitl_resume_participant_verifiers(),
        )
    except DurableTransitionConflict as exc:
        raise RecursionHitlResumeAdmissionConflict(str(exc)) from exc
    except DurableTransitionVerificationRequired as exc:
        raise RecursionHitlResumeAdmissionVerificationRequired(str(exc)) from exc

    return await _load_committed_resume_result(
        unit_of_work=unit_of_work,
        evidence=evidence,
        admission_receipt=admission_receipt,
        continuation_execution_id=continuation_id,
        identity=identity,
        publication_claim_acquired_by_call=publication_claim_acquired_by_call,
        acquired_publication_claim_token=acquired_publication_claim_token,
        acquired_publication_process_generation=(
            acquired_publication_process_generation
        ),
    )


async def coordinate_recursion_hitl_decision_resume(
    *,
    source_execution_id: Any,
    decision_receipt: DurableTransitionReceipt | None = None,
    session_factory: Any | None = None,
    enqueue_execution: Any | None = None,
    process_identity: ExecutionProcessIdentity | None = None,
) -> dict[str, Any]:
    """Admit one deterministic successor, then reuse common queue reconciliation.

    This coordinator owns no runner/consumer behavior. It only connects committed
    decision evidence to the admission owner and the shared session publication
    owner. Replays return the same successor and cannot create a second link.
    """
    if session_factory is None:
        from kait_os_main.db_models.database import AsyncSessionLocal

        session_factory = AsyncSessionLocal
    if enqueue_execution is None:
        from kait_os_main.services.execution.execution_backend import (
            enqueue_graph_execution,
        )

        enqueue_execution = enqueue_graph_execution

    identity = process_identity or build_execution_process_identity(
        component=RECURSION_HITL_RESUME_ACTOR_COMPONENT
    )
    unit_of_work = SQLAlchemyOrchestrationUnitOfWork(
        session_factory=lambda **_kwargs: session_factory()
    )
    admission = await admit_recursion_hitl_decision_resume(
        source_execution_id=source_execution_id,
        unit_of_work=unit_of_work,
        process_identity=identity,
        decision_receipt=decision_receipt,
    )
    publication: dict[str, Any] = {
        "selected_execution_ids": [],
        "enqueued_execution_ids": [],
        "enqueued_count": 0,
        "enqueue_failures": [],
        "already_settled": False,
    }
    if admission.publication_claim_acquired_by_call:
        if (
            not admission.should_enqueue
            or not admission.publication_claim_token
            or admission.publication_process_generation
            != identity.process_generation
        ):
            raise RecursionHitlResumeAdmissionVerificationRequired(
                "recursion HITL coordinator did not receive its exact publication claim"
            )
        publication = await publish_session_continuation_exact_claim(
            execution_id=UUID(admission.continuation_execution_id),
            claim_token=admission.publication_claim_token,
            process_generation=identity.process_generation,
            session_factory=session_factory,
            enqueue_execution=enqueue_execution,
        )
    return {
        "admission": admission,
        "publication": publication,
        "enqueued": admission.continuation_execution_id
        in {
            str(value)
            for value in publication.get("enqueued_execution_ids") or []
        },
    }


__all__ = [
    "RECURSION_HITL_RESUME_ADMISSION_EVENT_TYPE",
    "RECURSION_HITL_RESUME_ADMISSION_SOURCE",
    "RECURSION_HITL_RESUME_ADMISSION_TRANSITION_KIND",
    "RECURSION_HITL_RESUME_INPUT_SOURCE",
    "RECURSION_HITL_STRUCTURED_RESUME_SCHEMA",
    "RecursionHitlDecisionEvidence",
    "RecursionHitlResumeAdmissionConflict",
    "RecursionHitlResumeAdmissionError",
    "RecursionHitlResumeAdmissionResult",
    "RecursionHitlResumeAdmissionVerificationRequired",
    "admit_recursion_hitl_decision_resume",
    "build_recursion_hitl_resume_continuation_input",
    "build_structured_recursion_hitl_resume",
    "coordinate_recursion_hitl_decision_resume",
    "load_recursion_hitl_decision_evidence",
    "recursion_hitl_checkpoint_participant_verifiers",
    "recursion_hitl_resume_participant_verifiers",
    "fence_structured_recursion_hitl_resume_side_effect",
    "verify_structured_recursion_hitl_resume_consumer",
    "verify_recursion_hitl_checkpoint_participant",
    "verify_recursion_hitl_resume_execution_participant",
]
