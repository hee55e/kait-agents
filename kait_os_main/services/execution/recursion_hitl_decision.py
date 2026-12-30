from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select

from kait_os_main.core.execution.durable_transition_contract import (
    DurableParticipantRef,
    DurableTransitionConflict,
    DurableTransitionReceipt,
    DurableTransitionSpec,
    DurableTransitionVerificationRequired,
    ReceiptFreshnessPolicy,
    ReceiptRequirement,
    transition_receipt_from_dict,
)
from kait_os_main.db_models.checkpoint_record import CheckpointRecord
from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal
from kait_os_main.services.execution.durable_transition_barrier import (
    commit_transition,
    transition_receipt_from_committed_journal_row,
    validate_transition_receipt,
)
from kait_os_main.services.execution.orchestration_uow import SQLAlchemyOrchestrationUnitOfWork
from kait_os_main.tools.handlers.ask.contracts import (
    INTERRUPT_TYPE_QUESTION,
    AskContractError,
    normalize_answer,
)
from kait_os_main.utils.json_utils import clone_json_value, safe_json_dumps

RECURSION_HITL_WAIT_TRANSITION_KIND = "recursion_hitl_wait_admission"
RECURSION_HITL_WAIT_CHECKPOINT_PARTICIPANT_KIND = "recursion_hitl_checkpoint"
RECURSION_HITL_DECISION_TRANSITION_KIND = "recursion_hitl_decision"
RECURSION_HITL_DECISION_EVENT_TYPE = "recursion_hitl_decision_committed"
RECURSION_HITL_DECISION_SOURCE = "recursion_hitl_decision"
RECURSION_HITL_DECISION_SCHEMA_VERSION = 1
_DURABLE_TRANSITION_RECEIPT_FIELD = "durable_transition_receipt"


class RecursionHitlDecisionError(RuntimeError):
    """A recursion HITL decision cannot be safely normalized or committed."""


class RecursionHitlDecisionConflict(RecursionHitlDecisionError):
    """The same wait occurrence already owns a different durable decision."""


class RecursionHitlDecisionVerificationRequired(RecursionHitlDecisionError):
    """The wait or committed decision cannot be freshly proven."""


@dataclass(frozen=True, slots=True)
class RecursionHitlDecisionResult:
    wait_receipt: DurableTransitionReceipt
    decision_receipt: DurableTransitionReceipt
    approved: bool
    modified_args: dict[str, Any] | None
    answer: dict[str, Any] | None
    semantic_decision: str
    decision_digest: str
    checkpoint_id: str
    tool_call_id: str
    tool_name: str
    interrupt_type: str


def _text(value: Any) -> str | None:
    normalized = str(value or "").strip()
    return normalized or None


def _required_text(value: Any, *, field_name: str) -> str:
    normalized = _text(value)
    if normalized is None:
        raise RecursionHitlDecisionError(f"{field_name} is required")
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


def _checkpoint_participant_ref(receipt: DurableTransitionReceipt) -> DurableParticipantRef:
    refs = [
        ref
        for ref in receipt.participant_refs
        if ref.kind == RECURSION_HITL_WAIT_CHECKPOINT_PARTICIPANT_KIND
    ]
    if len(refs) != 1:
        raise RecursionHitlDecisionVerificationRequired(
            "recursion HITL wait receipt must own exactly one checkpoint participant"
        )
    ref = refs[0]
    if ref.owner_scope != receipt.execution_id:
        raise RecursionHitlDecisionVerificationRequired(
            "recursion HITL checkpoint participant owner mismatch"
        )
    return ref


async def _verify_recursion_hitl_checkpoint_participant(
    db: Any,
    ref: DurableParticipantRef,
) -> bool:
    row = await db.get(CheckpointRecord, ref.stable_id)
    if row is None or _text(getattr(row, "namespace", None)) != "recursion":
        return False
    payload = getattr(row, "payload", None)
    if not isinstance(payload, Mapping):
        return False
    raw_receipt = payload.get(_DURABLE_TRANSITION_RECEIPT_FIELD)
    try:
        receipt = transition_receipt_from_dict(raw_receipt)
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
        and _text(metadata.get("transition_id")) == receipt.transition_id
        and _text(getattr(row, "session_id", None)) == receipt.session_id
        and _text(getattr(row, "user_id", None)) == receipt.user_id
        and _text(getattr(row, "ai_instance_id", None)) == receipt.ai_instance_id
        and ref.digest == _canonical_digest(core_payload)
    )


async def _load_checkpoint(
    unit_of_work: Any,
    *,
    checkpoint_id: str,
) -> CheckpointRecord:
    async with unit_of_work.open("execution.recursion_hitl_decision.checkpoint_load") as db:
        row = await db.get(CheckpointRecord, checkpoint_id)
    if row is None:
        raise RecursionHitlDecisionVerificationRequired("recursion HITL checkpoint is missing")
    return row


async def _load_existing_decision_receipt(
    unit_of_work: Any,
    *,
    execution_id: str,
    idempotency_key: str,
) -> DurableTransitionReceipt | None:
    async with unit_of_work.open("execution.recursion_hitl_decision.replay_load") as db:
        result = await db.execute(
            select(ExecutionEventJournal)
            .where(
                ExecutionEventJournal.execution_id == execution_id,
                ExecutionEventJournal.idempotency_key == idempotency_key,
            )
            .limit(1)
        )
        row = result.scalar_one_or_none()
    if row is None:
        return None
    try:
        return transition_receipt_from_committed_journal_row(row)
    except ValueError as exc:
        raise RecursionHitlDecisionVerificationRequired(
            "existing recursion HITL decision receipt is invalid"
        ) from exc


def _validate_checkpoint_occurrence(
    *,
    row: CheckpointRecord,
    wait_receipt: DurableTransitionReceipt,
    checkpoint_ref: DurableParticipantRef,
    pending_info: Mapping[str, Any],
) -> tuple[dict[str, Any], str, str, str]:
    if _text(getattr(row, "namespace", None)) != "recursion":
        raise RecursionHitlDecisionVerificationRequired(
            "recursion HITL checkpoint namespace mismatch"
        )
    payload = getattr(row, "payload", None)
    if not isinstance(payload, Mapping):
        raise RecursionHitlDecisionVerificationRequired(
            "recursion HITL checkpoint payload is invalid"
        )
    try:
        stored_receipt = transition_receipt_from_dict(
            payload.get(_DURABLE_TRANSITION_RECEIPT_FIELD)
        )
    except (TypeError, ValueError) as exc:
        raise RecursionHitlDecisionVerificationRequired(
            "recursion HITL checkpoint receipt is invalid"
        ) from exc
    if stored_receipt != wait_receipt:
        raise RecursionHitlDecisionVerificationRequired(
            "recursion HITL checkpoint receipt does not match pending wait evidence"
        )
    if (
        _text(getattr(row, "checkpoint_id", None)) != checkpoint_ref.stable_id
        or _text(getattr(row, "session_id", None)) != wait_receipt.session_id
        or _text(getattr(row, "user_id", None)) != wait_receipt.user_id
        or _text(getattr(row, "ai_instance_id", None)) != wait_receipt.ai_instance_id
        or _text(payload.get("execution_id")) != wait_receipt.execution_id
        or _text(payload.get("turn_id")) != wait_receipt.turn_id
    ):
        raise RecursionHitlDecisionVerificationRequired(
            "recursion HITL checkpoint owner or occurrence mismatch"
        )

    hitl_info = payload.get("hitl_info")
    if not isinstance(hitl_info, Mapping):
        raise RecursionHitlDecisionVerificationRequired(
            "recursion HITL checkpoint has no structured hitl_info"
        )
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
    for pending_value, expected, label in (
        (pending_info.get("execution_id"), wait_receipt.execution_id, "execution"),
        (pending_info.get("session_id"), wait_receipt.session_id, "session"),
        (pending_info.get("user_id"), wait_receipt.user_id, "user"),
        (pending_info.get("tool_call_id"), tool_call_id, "tool occurrence"),
        (pending_info.get("tool_name"), tool_name, "tool name"),
        (pending_info.get("interrupt_type") or "approval", interrupt_type, "interrupt type"),
    ):
        if _text(pending_value) != expected:
            raise RecursionHitlDecisionVerificationRequired(
                f"pending HITL {label} does not match the durable checkpoint"
            )
    return dict(hitl_info), tool_call_id, tool_name, interrupt_type


def _normalize_decision(
    *,
    approved: bool,
    modified_args: Mapping[str, Any] | None,
    answer: Mapping[str, Any] | None,
    interrupt_type: str,
    questions: Any,
) -> tuple[str, dict[str, Any] | None, dict[str, Any] | None, dict[str, Any]]:
    if interrupt_type == INTERRUPT_TYPE_QUESTION:
        if modified_args is not None:
            raise RecursionHitlDecisionError(
                "question decisions cannot modify tool arguments"
            )
        if approved:
            if not isinstance(questions, list) or not questions:
                raise RecursionHitlDecisionVerificationRequired(
                    "question decision has no canonical checkpoint questions"
                )
            try:
                canonical_answers = normalize_answer(answer, clone_json_value(questions))
            except AskContractError as exc:
                raise RecursionHitlDecisionError(exc.message) from exc
            canonical_answer = {"answers": canonical_answers}
            semantic_decision = "question_answered"
        else:
            if answer is not None:
                raise RecursionHitlDecisionError(
                    "dismissed question decisions cannot include an answer"
                )
            canonical_answer = None
            semantic_decision = "question_dismissed"
        canonical_modified_args = None
    else:
        if answer is not None:
            raise RecursionHitlDecisionError(
                "approval decisions cannot include a question answer"
            )
        if not approved and modified_args is not None:
            raise RecursionHitlDecisionError(
                "rejected approval decisions cannot modify tool arguments"
            )
        canonical_modified_args = (
            clone_json_value(dict(modified_args))
            if isinstance(modified_args, Mapping)
            else None
        )
        canonical_answer = None
        semantic_decision = "approval_approved" if approved else "approval_rejected"

    decision_payload = {
        "approved": bool(approved),
        "modified_args": canonical_modified_args,
        "answer": canonical_answer,
    }
    return semantic_decision, canonical_modified_args, canonical_answer, decision_payload


async def commit_recursion_hitl_decision(
    *,
    pending_info: Mapping[str, Any],
    approved: bool,
    modified_args: Mapping[str, Any] | None = None,
    answer: Mapping[str, Any] | None = None,
    unit_of_work: Any | None = None,
) -> RecursionHitlDecisionResult:
    """Commit an owner decision before publishing it through the HITL registry."""

    try:
        wait_receipt = transition_receipt_from_dict(
            pending_info.get(_DURABLE_TRANSITION_RECEIPT_FIELD)
        )
    except (TypeError, ValueError) as exc:
        raise RecursionHitlDecisionVerificationRequired(
            "pending HITL durable wait receipt is invalid"
        ) from exc
    if wait_receipt.transition_kind != RECURSION_HITL_WAIT_TRANSITION_KIND:
        raise RecursionHitlDecisionVerificationRequired(
            "pending HITL receipt is not a recursion wait admission"
        )

    uow = unit_of_work or SQLAlchemyOrchestrationUnitOfWork()
    checkpoint_ref = _checkpoint_participant_ref(wait_receipt)
    verifiers = {
        RECURSION_HITL_WAIT_CHECKPOINT_PARTICIPANT_KIND: (
            _verify_recursion_hitl_checkpoint_participant
        )
    }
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
        unit_of_work=uow,
        participant_verifiers=verifiers,
    )
    if (
        not wait_validation.accepted
        or wait_validation.receipt is None
        or wait_validation.current_tail_seq is None
    ):
        raise RecursionHitlDecisionVerificationRequired(
            f"recursion HITL wait receipt is not valid: {wait_validation.reason}"
        )

    checkpoint = await _load_checkpoint(uow, checkpoint_id=checkpoint_ref.stable_id)
    hitl_info, tool_call_id, tool_name, interrupt_type = _validate_checkpoint_occurrence(
        row=checkpoint,
        wait_receipt=wait_validation.receipt,
        checkpoint_ref=checkpoint_ref,
        pending_info=pending_info,
    )
    semantic_decision, canonical_modified_args, canonical_answer, decision_payload = (
        _normalize_decision(
            approved=bool(approved),
            modified_args=modified_args,
            answer=answer,
            interrupt_type=interrupt_type,
            questions=hitl_info.get("questions"),
        )
    )
    decision_digest = _canonical_digest(decision_payload)
    transition_identity = _canonical_digest(
        {
            "wait_execution_id": wait_receipt.execution_id,
            "wait_seq": wait_receipt.committed_seq,
            "wait_idempotency_key": wait_receipt.idempotency_key,
            "tool_call_id": tool_call_id,
        }
    )
    transition_data = {
        "schema_version": RECURSION_HITL_DECISION_SCHEMA_VERSION,
        "checkpoint_id": checkpoint_ref.stable_id,
        "tool_call_id": tool_call_id,
        "tool_name": tool_name,
        "interrupt_type": interrupt_type,
        "semantic_decision": semantic_decision,
        "decision": decision_payload,
        "decision_digest": decision_digest,
        "caused_by_execution_id": wait_receipt.execution_id,
        "caused_by_seq": wait_receipt.committed_seq,
        "caused_by_idempotency_key": wait_receipt.idempotency_key,
    }
    decision_idempotency_key = f"dtt:recursion_hitl_decision:{transition_identity}"
    existing_decision_receipt = await _load_existing_decision_receipt(
        uow,
        execution_id=wait_receipt.execution_id,
        idempotency_key=decision_idempotency_key,
    )
    expected_predecessor_seq = (
        existing_decision_receipt.predecessor_seq
        if existing_decision_receipt is not None
        else wait_validation.current_tail_seq
    )
    spec = DurableTransitionSpec(
        transition_kind=RECURSION_HITL_DECISION_TRANSITION_KIND,
        transition_id=f"rhitl_decision_{transition_identity[:32]}",
        execution_id=wait_receipt.execution_id,
        event_type=RECURSION_HITL_DECISION_EVENT_TYPE,
        idempotency_key=decision_idempotency_key,
        data=transition_data,
        session_id=wait_receipt.session_id,
        ai_instance_id=wait_receipt.ai_instance_id,
        user_id=wait_receipt.user_id,
        turn_id=wait_receipt.turn_id,
        source=RECURSION_HITL_DECISION_SOURCE,
        expected_predecessor_seq=expected_predecessor_seq,
        participant_refs=(checkpoint_ref,),
        require_process_generation=False,
    )
    try:
        decision_receipt = await commit_transition(
            spec,
            unit_of_work=uow,
            participant_verifiers=verifiers,
        )
    except DurableTransitionConflict as exc:
        raise RecursionHitlDecisionConflict(str(exc)) from exc
    except DurableTransitionVerificationRequired as exc:
        raise RecursionHitlDecisionVerificationRequired(str(exc)) from exc

    decision_validation = await validate_transition_receipt(
        decision_receipt,
        requirement=ReceiptRequirement(
            expected_transition_kind=RECURSION_HITL_DECISION_TRANSITION_KIND,
            expected_transition_data=transition_data,
            expected_execution_id=wait_receipt.execution_id,
            expected_session_id=wait_receipt.session_id,
            expected_user_id=wait_receipt.user_id,
            expected_ai_instance_id=wait_receipt.ai_instance_id,
            expected_turn_id=wait_receipt.turn_id,
            require_current_process_generation=False,
            freshness_policy=ReceiptFreshnessPolicy.EXACT_TAIL,
            required_participant_kinds=frozenset(
                {RECURSION_HITL_WAIT_CHECKPOINT_PARTICIPANT_KIND}
            ),
        ),
        unit_of_work=uow,
        participant_verifiers=verifiers,
    )
    wait_successor_validation = await validate_transition_receipt(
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
            freshness_policy=ReceiptFreshnessPolicy.EXPECTED_SUCCESSOR,
            expected_successor_seq=decision_receipt.committed_seq,
            required_participant_kinds=frozenset(
                {"execution_state", RECURSION_HITL_WAIT_CHECKPOINT_PARTICIPANT_KIND}
            ),
        ),
        unit_of_work=uow,
        participant_verifiers=verifiers,
    )
    if (
        not decision_validation.accepted
        or decision_validation.receipt is None
        or not wait_successor_validation.accepted
    ):
        raise RecursionHitlDecisionVerificationRequired(
            "recursion HITL decision could not be freshly proven: "
            f"decision={decision_validation.reason}; "
            f"wait={wait_successor_validation.reason}"
        )

    return RecursionHitlDecisionResult(
        wait_receipt=wait_validation.receipt,
        decision_receipt=decision_validation.receipt,
        approved=bool(approved),
        modified_args=canonical_modified_args,
        answer=canonical_answer,
        semantic_decision=semantic_decision,
        decision_digest=decision_digest,
        checkpoint_id=checkpoint_ref.stable_id,
        tool_call_id=tool_call_id,
        tool_name=tool_name,
        interrupt_type=interrupt_type,
    )


__all__ = [
    "RECURSION_HITL_DECISION_EVENT_TYPE",
    "RECURSION_HITL_DECISION_SOURCE",
    "RECURSION_HITL_DECISION_TRANSITION_KIND",
    "RecursionHitlDecisionConflict",
    "RecursionHitlDecisionError",
    "RecursionHitlDecisionResult",
    "RecursionHitlDecisionVerificationRequired",
    "commit_recursion_hitl_decision",
]
