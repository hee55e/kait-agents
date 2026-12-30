from __future__ import annotations

import hashlib
import logging
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.checkpoints import close_checkpoint_store, get_graph_checkpoint_store
from kait_os_main.core.common.payload_sanitizer import sanitize_visible_payload
from kait_os_main.core.execution.hitl_registry import get_hitl_registry
from kait_os_main.db_models.checkpoint_record import CheckpointRecord
from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal
from kait_os_main.db_models.execution_state import ExecutionState, ExecutionStatus
from kait_os_main.services.execution.browser_auth_wait import load_browser_auth_prompt_residue
from kait_os_main.services.execution.durable_transition_barrier import (
    DurableTransitionReceipt,
    ReceiptFreshnessPolicy,
    ReceiptRequirement,
    ReceiptValidationResult,
    transition_receipt_from_dict,
    transition_receipt_to_dict,
    validate_transition_receipt,
)
from kait_os_main.services.execution.graph_hitl_transition_barrier import (
    GRAPH_HITL_CHECKPOINT_PARTICIPANT_KIND,
    validate_graph_hitl_actionable_wait_receipt,
)
from kait_os_main.services.execution.orchestration_uow import SQLAlchemyOrchestrationUnitOfWork
from kait_os_main.utils.json_utils import clone_json_value, safe_json_dumps
from kait_os_main.utils.text_coercion import coerce_optional_text

logger = logging.getLogger(__name__)

_RECURSION_HITL_WAIT_TRANSITION_KIND = "recursion_hitl_wait_admission"
_RECURSION_HITL_WAIT_CHECKPOINT_PARTICIPANT_KIND = "recursion_hitl_checkpoint"
_DURABLE_TRANSITION_RECEIPT_FIELD = "durable_transition_receipt"


def _canonical_receipt_participant_digest(value: Any) -> str:
    return hashlib.sha256(
        safe_json_dumps(
            clone_json_value(value),
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()


async def _verify_recursion_hitl_checkpoint_participant(db: Any, ref: Any) -> bool:
    row = await db.get(CheckpointRecord, ref.stable_id)
    if row is None or str(getattr(row, "namespace", "") or "") != "recursion":
        return False
    payload = getattr(row, "payload", None)
    if not isinstance(payload, Mapping):
        return False
    receipt_data = payload.get(_DURABLE_TRANSITION_RECEIPT_FIELD)
    if not isinstance(receipt_data, Mapping):
        return False
    try:
        receipt = transition_receipt_from_dict(receipt_data)
    except Exception:
        return False
    core_payload = dict(payload)
    core_payload.pop(_DURABLE_TRANSITION_RECEIPT_FIELD, None)
    metadata = getattr(row, "metadata_", None)
    metadata = metadata if isinstance(metadata, Mapping) else {}
    row_session_id = str(getattr(row, "session_id", "") or "") or None
    row_user_id = str(getattr(row, "user_id", "") or "") or None
    row_ai_instance_id = str(getattr(row, "ai_instance_id", "") or "") or None
    return (
        receipt.transition_kind == _RECURSION_HITL_WAIT_TRANSITION_KIND
        and receipt.execution_id == str(ref.owner_scope or "").strip()
        and str(payload.get("execution_id") or "").strip() == receipt.execution_id
        and str(payload.get("turn_id") or "").strip() == str(receipt.turn_id or "")
        and str(metadata.get("transition_id") or "").strip() == receipt.transition_id
        and row_session_id == receipt.session_id
        and row_user_id == receipt.user_id
        and row_ai_instance_id == receipt.ai_instance_id
        and ref.digest == _canonical_receipt_participant_digest(core_payload)
    )


def _normalize_uuid_text(value: UUID | str | None) -> str | None:
    if value is None:
        return None
    try:
        return str(UUID(str(value).strip()))
    except Exception:
        return coerce_optional_text(value)


def _extract_execution_turn_id(state: ExecutionState | None) -> str | None:
    input_data = getattr(state, "input_data", None)
    if not isinstance(input_data, Mapping):
        return None
    direct_turn_id = coerce_optional_text(input_data.get("turn_id"))
    if direct_turn_id:
        return direct_turn_id
    metadata = input_data.get("metadata")
    if not isinstance(metadata, Mapping):
        return None
    return coerce_optional_text(metadata.get("turn_id"))


def _normalize_choice_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item.strip() for item in value if isinstance(item, str) and item.strip()]


def _extract_hitl_reason_text(error_info: dict[str, Any] | None) -> str | None:
    if not isinstance(error_info, dict):
        return None

    for key in ("reason_category", "normalized_reason", "reason"):
        value = coerce_optional_text(error_info.get(key))
        if value:
            return value.lower()

    return None


def _normalize_ask_questions(raw: Any) -> list[dict[str, Any]]:
    """Project an ASK question set for the client, dropping anything unanswerable.

    A question with no options cannot be answered, so forwarding it would put an
    empty modal in front of the owner. Drop it here rather than downstream.
    """
    if not isinstance(raw, list):
        return []

    questions: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        question_text = coerce_optional_text(sanitize_visible_payload(item.get("question")))
        header = coerce_optional_text(sanitize_visible_payload(item.get("header")))
        if not question_text or not header:
            continue

        options: list[dict[str, str]] = []
        for option in item.get("options") or []:
            if not isinstance(option, dict):
                continue
            label = coerce_optional_text(sanitize_visible_payload(option.get("label")))
            if not label:
                continue
            options.append(
                {
                    "label": label,
                    "description": coerce_optional_text(
                        sanitize_visible_payload(option.get("description"))
                    )
                    or "",
                }
            )
        if not options:
            continue

        questions.append(
            {
                "question": question_text,
                "header": header,
                "multi_select": bool(item.get("multi_select")),
                "options": options,
            }
        )
    return questions


def _normalize_runtime_actionability_payload(
    payload: dict[str, Any] | None,
) -> dict[str, Any] | None:
    if not isinstance(payload, dict):
        return None

    action_token = coerce_optional_text(payload.get("action_token"))
    if not action_token:
        return None

    timeout_seconds = payload.get("timeout_seconds")
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)):
        timeout_seconds = None
    journal_watermark = payload.get("journal_watermark")
    if isinstance(journal_watermark, bool) or not isinstance(journal_watermark, int):
        journal_watermark = None

    normalized = {
        "kind": coerce_optional_text(payload.get("kind")) or "hitl_approval",
        "action_token": action_token,
        "checkpoint_id": coerce_optional_text(payload.get("checkpoint_id")),
        "execution_id": _normalize_uuid_text(payload.get("execution_id")),
        "session_id": _normalize_uuid_text(payload.get("session_id")),
        "issuer": coerce_optional_text(payload.get("issuer")) or "hitl_registry",
        "status": coerce_optional_text(payload.get("status")) or "live",
        "expires_at": coerce_optional_text(payload.get("expires_at")),
        "tool_name": coerce_optional_text(payload.get("tool_name")),
        "risk_level": coerce_optional_text(payload.get("risk_level")),
        "message": coerce_optional_text(sanitize_visible_payload(payload.get("message"))) or "Approval is required.",
        "interrupt_type": coerce_optional_text(payload.get("interrupt_type")) or "approval",
        "input_type": coerce_optional_text(payload.get("input_type"))
        or coerce_optional_text(payload.get("interrupt_type"))
        or "approval",
        "choices": _normalize_choice_list(payload.get("choices")),
        "pending_output": sanitize_visible_payload(payload.get("pending_output")),
        "skeleton_args": sanitize_visible_payload(payload.get("skeleton_args"))
        if isinstance(payload.get("skeleton_args"), dict)
        else None,
        "source_node_id": coerce_optional_text(payload.get("source_node_id"))
        or coerce_optional_text(payload.get("node_id")),
        "continue_node_id": coerce_optional_text(payload.get("continue_node_id")),
        "reject_node_id": coerce_optional_text(payload.get("reject_node_id")),
        "timeout_seconds": timeout_seconds,
        "validation_status": coerce_optional_text(payload.get("validation_status")),
        "journal_watermark": journal_watermark,
    }

    # 이 함수는 화이트리스트다. 여기에 넣지 않으면 위에서 실어 보낸 필드가
    # 조용히 사라진다 — questions가 재수화에서 유실되던 원인이 이것이었다.
    questions = _normalize_ask_questions(payload.get("questions"))
    if questions:
        normalized["questions"] = questions
    receipt_data = payload.get(_DURABLE_TRANSITION_RECEIPT_FIELD)
    if isinstance(receipt_data, dict):
        normalized[_DURABLE_TRANSITION_RECEIPT_FIELD] = clone_json_value(receipt_data)

    return normalized


def _normalize_runtime_residue_payload(
    payload: dict[str, Any] | None,
) -> dict[str, Any] | None:
    if not isinstance(payload, dict):
        return None

    normalized = {
        "kind": coerce_optional_text(payload.get("kind")) or "hitl_interrupted_residue",
        "execution_id": _normalize_uuid_text(payload.get("execution_id")),
        "session_id": _normalize_uuid_text(payload.get("session_id")),
        "checkpoint_id": coerce_optional_text(payload.get("checkpoint_id")),
        "reason": coerce_optional_text(payload.get("reason")),
        "message": coerce_optional_text(sanitize_visible_payload(payload.get("message"))) or "Approval was pending.",
        "source": coerce_optional_text(payload.get("source")),
        "recoverable": bool(payload.get("recoverable")),
        "tool_name": coerce_optional_text(payload.get("tool_name")),
        "risk_level": coerce_optional_text(payload.get("risk_level")),
        "interrupt_type": coerce_optional_text(payload.get("interrupt_type")) or "approval",
        "input_type": coerce_optional_text(payload.get("input_type"))
        or coerce_optional_text(payload.get("interrupt_type"))
        or "approval",
        "choices": _normalize_choice_list(payload.get("choices")),
        "pending_output": sanitize_visible_payload(payload.get("pending_output")),
        "source_node_id": coerce_optional_text(payload.get("source_node_id")),
        "continue_node_id": coerce_optional_text(payload.get("continue_node_id")),
        "reject_node_id": coerce_optional_text(payload.get("reject_node_id")),
    }

    if not (
        normalized["checkpoint_id"]
        or normalized["execution_id"]
        or normalized["reason"]
        or normalized["message"]
    ):
        return None

    return normalized


def _is_hitl_execution_state(state: ExecutionState | None) -> bool:
    if state is None:
        return False
    if str(state.status or "").strip().lower() != ExecutionStatus.INTERRUPTED:
        return False
    reason_text = _extract_hitl_reason_text(
        state.error_info if isinstance(state.error_info, dict) else None
    )
    return reason_text == "hitl"


def _can_execution_own_live_hitl_actionability(state: ExecutionState | None) -> bool:
    """Return whether this execution can still consume a human decision.

    A running recursion may own a live registry waiter. An interrupted execution
    may expose actionability only when the interruption itself is the canonical
    HITL pause. Restart recovery, cancellation, timeout, and other terminal
    interruptions must not retain—or rehydrate—a decision capability.
    """

    if state is None:
        return False
    status = str(getattr(state, "status", "") or "").strip().lower()
    if status == ExecutionStatus.RUNNING:
        return True
    return status == ExecutionStatus.INTERRUPTED and _is_hitl_execution_state(state)


def _parked_recursion_wait(state: ExecutionState | None) -> Mapping[str, Any] | None:
    """Select recovery's exact parked wait, never a generic terminal capability.

    This is only a candidate selector. The checkpoint receipt and absence of a
    later terminal tool fact must still be freshly verified before activation.
    """
    if (state is None or str(getattr(state, "status", "")) != ExecutionStatus.INTERRUPTED
            or getattr(state, "recovery_disposition", None) != "recursion_hitl_parked"):
        return None
    error = getattr(state, "error_info", None)
    if (not isinstance(error, Mapping) or error.get("explicit_user_action") is True
            or error.get("recovery_disposition") != "recursion_hitl_parked"):
        return None
    capsule = error.get("runtime_resume_capsule")
    if not isinstance(capsule, Mapping) or capsule.get("recursion_hitl_wait_pending") is not True:
        return None
    scope = capsule.get("scope")
    if not isinstance(scope, Mapping) or any(
        _normalize_uuid_text(scope.get(key)) != _normalize_uuid_text(getattr(state, attr, None))
        for key, attr in (("source_execution_id", "execution_id"), ("session_id", "session_id"),
                          ("ai_instance_id", "ai_instance_id"))
    ):
        return None
    wait = capsule.get("recursion_hitl_wait")
    return wait if isinstance(wait, Mapping) else None


async def _get_latest_execution_state_for_session(
    db: AsyncSession,
    *,
    session_id: UUID | str,
    user_id: UUID | str,
) -> ExecutionState | None:
    result = await db.execute(
        select(ExecutionState)
        .where(
            and_(
                ExecutionState.session_id == UUID(str(session_id)),
                ExecutionState.user_id == UUID(str(user_id)),
            )
        )
        .order_by(ExecutionState.updated_at.desc(), ExecutionState.created_at.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()


async def _get_latest_execution_states_for_sessions(
    db: AsyncSession,
    *,
    session_ids: Sequence[UUID | str],
    user_id: UUID | str,
) -> dict[str, ExecutionState]:
    normalized_session_ids = list(
        dict.fromkeys(
            UUID(session_id_text)
            for session_id in session_ids
            if (session_id_text := _normalize_uuid_text(session_id)) is not None
        )
    )
    if not normalized_session_ids:
        return {}

    user_uuid = UUID(str(user_id))
    ranked_latest_subquery = (
        select(
            ExecutionState.execution_id.label("execution_id"),
            func.row_number()
            .over(
                partition_by=ExecutionState.session_id,
                order_by=(ExecutionState.updated_at.desc(), ExecutionState.created_at.desc()),
            )
            .label("row_num"),
        )
        .where(
            and_(
                ExecutionState.user_id == user_uuid,
                ExecutionState.session_id.in_(normalized_session_ids),
            )
        )
        .subquery()
    )

    result = await db.execute(
        select(ExecutionState)
        .join(
            ranked_latest_subquery,
            ExecutionState.execution_id == ranked_latest_subquery.c.execution_id,
        )
        .where(ranked_latest_subquery.c.row_num == 1)
    )
    return {
        str(state.session_id): state
        for state in result.scalars().all()
        if getattr(state, "session_id", None) is not None
    }


async def _load_latest_graph_hitl_checkpoint_residue_payload(
    db: AsyncSession,
    *,
    session_id: str,
    user_id: str,
    execution_id: str | None,
) -> dict[str, Any] | None:
    checkpoint_store = get_graph_checkpoint_store(db=db)
    try:
        record = await checkpoint_store.get_latest(session_id, user_id=user_id)
        if not isinstance(record, dict):
            return None

        state = record.get("state")
        if not isinstance(state, dict):
            return None

        interrupt_info = state.get("interrupt_info")
        if not isinstance(interrupt_info, dict):
            return None

        return _normalize_runtime_residue_payload(
            {
                "kind": "hitl_interrupted_residue",
                "execution_id": execution_id,
                "session_id": session_id,
                "checkpoint_id": record.get("checkpoint_id"),
                "reason": interrupt_info.get("interrupt_type") or "hitl",
                "message": interrupt_info.get("message") or "Approval was pending.",
                "source": "checkpoint",
                "recoverable": bool(record.get("checkpoint_id")),
                "tool_name": interrupt_info.get("tool_name"),
                "risk_level": interrupt_info.get("risk_level"),
                "interrupt_type": interrupt_info.get("interrupt_type"),
                "input_type": interrupt_info.get("input_type") or interrupt_info.get("interrupt_type"),
                "choices": interrupt_info.get("choices"),
                "pending_output": interrupt_info.get("pending_output"),
                "source_node_id": interrupt_info.get("source_node_id") or interrupt_info.get("node_id"),
                "continue_node_id": interrupt_info.get("continue_node_id"),
                "reject_node_id": interrupt_info.get("reject_node_id"),
            }
        )
    finally:
        await close_checkpoint_store(checkpoint_store)


async def _build_validated_graph_checkpoint_hitl_actionability_payload(
    db: AsyncSession,
    *,
    state: ExecutionState | None,
    unit_of_work: Any,
) -> dict[str, Any] | None:
    if not _is_hitl_execution_state(state):
        return None

    execution_id = _normalize_uuid_text(getattr(state, "execution_id", None))
    session_id = _normalize_uuid_text(getattr(state, "session_id", None))
    user_id = _normalize_uuid_text(getattr(state, "user_id", None))
    ai_instance_id = _normalize_uuid_text(getattr(state, "ai_instance_id", None))
    if not execution_id or not session_id or not user_id or not ai_instance_id:
        return None

    checkpoint_store = get_graph_checkpoint_store(db=db)
    try:
        record = await checkpoint_store.get_latest(session_id, user_id=user_id)
    finally:
        await close_checkpoint_store(checkpoint_store)
    if not isinstance(record, dict):
        return None

    checkpoint_id = coerce_optional_text(record.get("checkpoint_id"))
    checkpoint_state = record.get("state")
    if not checkpoint_id or not isinstance(checkpoint_state, dict):
        return None
    interrupt_info = checkpoint_state.get("interrupt_info")
    if not isinstance(interrupt_info, dict):
        return None

    raw_receipt = interrupt_info.get(_DURABLE_TRANSITION_RECEIPT_FIELD)
    if not isinstance(raw_receipt, dict):
        return None
    try:
        receipt = transition_receipt_from_dict(raw_receipt)
    except Exception:
        return None

    expected_turn_id = _extract_execution_turn_id(state)
    if receipt.turn_id is not None and expected_turn_id is None:
        return None
    validation = await validate_graph_hitl_actionable_wait_receipt(
        receipt,
        unit_of_work=unit_of_work,
        expected_execution_id=execution_id,
        expected_session_id=session_id,
        expected_user_id=user_id,
        expected_ai_instance_id=ai_instance_id,
        expected_turn_id=expected_turn_id,
    )
    if not validation.accepted or validation.receipt is None:
        return None
    validated_receipt = validation.receipt
    if not isinstance(validated_receipt.committed_seq, int) or validated_receipt.committed_seq < 1:
        return None
    if not any(
        ref.kind == GRAPH_HITL_CHECKPOINT_PARTICIPANT_KIND
        and ref.stable_id == checkpoint_id
        and ref.owner_scope == execution_id
        for ref in validated_receipt.participant_refs
    ):
        return None

    return _normalize_runtime_actionability_payload(
        {
            "kind": "hitl_approval",
            "action_token": checkpoint_id,
            "checkpoint_id": checkpoint_id,
            "execution_id": execution_id,
            "session_id": session_id,
            "issuer": "graph_checkpoint",
            "status": "live",
            "tool_name": interrupt_info.get("tool_name"),
            "risk_level": interrupt_info.get("risk_level"),
            "message": interrupt_info.get("message") or "Approval is required.",
            "interrupt_type": interrupt_info.get("interrupt_type") or "approval",
            "input_type": interrupt_info.get("input_type")
            or interrupt_info.get("interrupt_type")
            or "approval",
            "choices": interrupt_info.get("choices"),
            "pending_output": interrupt_info.get("pending_output"),
            "skeleton_args": interrupt_info.get("skeleton_args"),
            "source_node_id": interrupt_info.get("source_node_id")
            or interrupt_info.get("node_id"),
            "continue_node_id": interrupt_info.get("continue_node_id"),
            "reject_node_id": interrupt_info.get("reject_node_id"),
            "timeout_seconds": interrupt_info.get("timeout_seconds"),
            _DURABLE_TRANSITION_RECEIPT_FIELD: transition_receipt_to_dict(
                validated_receipt
            ),
            "validation_status": validation.status.value,
            "journal_watermark": validated_receipt.committed_seq,
        }
    )


def _build_registry_hitl_actionability_payload(
    pending_info: dict[str, Any] | None,
) -> dict[str, Any] | None:
    # This synchronous projector only formats already-admitted evidence. Public
    # actionability builders must call the async fresh-validation gate below first.
    if not isinstance(pending_info, dict):
        return None

    token = coerce_optional_text(pending_info.get("token"))
    if not token:
        return None

    created_at = pending_info.get("created_at")
    timeout_seconds = pending_info.get("timeout_seconds")
    expires_at: str | None = None
    if isinstance(created_at, (int, float)) and isinstance(timeout_seconds, (int, float)):
        try:
            expires_at = datetime.fromtimestamp(
                float(created_at) + float(timeout_seconds),
                tz=UTC,
            ).isoformat()
        except Exception:
            expires_at = None

    # 질문 인터럽트는 선택지가 없으면 답할 수 없다. 레지스트리는 이미 questions를
    # 들고 있으므로(register_pending), 투영하지 않으면 새로고침 후 오너에게
    # 선택지 없는 승인 카드만 남는다.
    payload: dict[str, Any] = {
        "kind": "hitl_approval",
        "action_token": token,
        "execution_id": pending_info.get("execution_id"),
        "session_id": pending_info.get("session_id"),
        "issuer": "hitl_registry",
        "status": "live",
        "expires_at": expires_at,
        "tool_name": pending_info.get("tool_name"),
        "risk_level": pending_info.get("risk_level"),
        "message": pending_info.get("reason") or "Approval is required.",
        "interrupt_type": pending_info.get("interrupt_type") or "approval",
    }
    questions = pending_info.get("questions")
    if isinstance(questions, list) and questions:
        payload["questions"] = questions

    # 재시작 후 재수화되는 승인 카드도 live 이벤트와 같은 인자 요약을 보여야 한다.
    # 레지스트리는 tool_args를 보존하지만 이 빌더가 투영하지 않으면 Studio가
    # 방법·대상·기술 페이로드를 잃는다. 민감 키/문자열 마스킹은 아래
    # _normalize_runtime_actionability_payload의 skeleton_args 화이트리스트가 수행한다.
    tool_args = pending_info.get("tool_args")
    if isinstance(tool_args, dict) and tool_args:
        payload["skeleton_args"] = tool_args

    return _normalize_runtime_actionability_payload(payload)


async def validate_recursion_hitl_wait_receipt(
    receipt: DurableTransitionReceipt,
    *,
    unit_of_work: Any,
) -> ReceiptValidationResult:
    """Freshly validate the canonical Recursion wait admission at the exact journal tail."""

    return await validate_transition_receipt(
        receipt,
        requirement=ReceiptRequirement(
            expected_transition_kind=_RECURSION_HITL_WAIT_TRANSITION_KIND,
            expected_execution_id=receipt.execution_id,
            expected_session_id=receipt.session_id,
            expected_user_id=receipt.user_id,
            expected_ai_instance_id=receipt.ai_instance_id,
            expected_turn_id=receipt.turn_id,
            expected_process_generation=None,
            require_current_process_generation=False,
            allow_execution_state_status_drift=True,
            freshness_policy=ReceiptFreshnessPolicy.AT_LEAST_CUT,
            required_participant_kinds=frozenset(
                {"execution_state", _RECURSION_HITL_WAIT_CHECKPOINT_PARTICIPANT_KIND}
            ),
        ),
        unit_of_work=unit_of_work,
        participant_verifiers={
            _RECURSION_HITL_WAIT_CHECKPOINT_PARTICIPANT_KIND: (
                _verify_recursion_hitl_checkpoint_participant
            )
        },
    )


async def _build_validated_registry_hitl_actionability_payload(
    pending_info: dict[str, Any] | None,
    *,
    unit_of_work: Any,
) -> dict[str, Any] | None:
    if not isinstance(pending_info, dict):
        return None
    receipt_data = pending_info.get("durable_transition_receipt")
    if not isinstance(receipt_data, dict):
        return None
    try:
        receipt = transition_receipt_from_dict(receipt_data)
    except Exception:
        return None
    if any(
        expected is not None and coerce_optional_text(expected) != actual
        for expected, actual in (
            (pending_info.get("execution_id"), receipt.execution_id),
            (pending_info.get("session_id"), receipt.session_id),
            (pending_info.get("user_id"), receipt.user_id),
        )
    ):
        return None
    validation = await validate_recursion_hitl_wait_receipt(
        receipt,
        unit_of_work=unit_of_work,
    )
    if not validation.accepted or validation.receipt is None:
        return None
    current_tail_seq = validation.current_tail_seq
    if not isinstance(current_tail_seq, int) or current_tail_seq < validation.receipt.committed_seq:
        return None
    payload = _build_registry_hitl_actionability_payload(pending_info)
    if payload is not None:
        payload["durable_transition_receipt"] = transition_receipt_to_dict(
            validation.receipt
        )
        payload["validation_status"] = validation.status.value
        payload["journal_watermark"] = current_tail_seq
    return payload


async def _recursion_wait_has_terminal_tool_fact(
    db: AsyncSession,
    *,
    execution_id: str,
    tool_call_id: str,
    committed_seq: int,
) -> bool:
    result = await db.execute(
        select(ExecutionEventJournal)
        .where(
            ExecutionEventJournal.execution_id == UUID(execution_id),
            ExecutionEventJournal.seq > committed_seq,
            ExecutionEventJournal.event_type.in_(("tool_result", "tool_error")),
        )
        .order_by(ExecutionEventJournal.seq.asc())
    )
    for row in result.scalars().all():
        payload = getattr(row, "payload", None)
        data = payload.get("data") if isinstance(payload, Mapping) else None
        if not isinstance(data, Mapping):
            continue
        candidate_id = coerce_optional_text(
            data.get("tool_call_id") or data.get("tool_use_id") or data.get("id")
        )
        if candidate_id == tool_call_id:
            return True
    return False


async def _build_validated_recursion_checkpoint_hitl_actionability_payload(
    db: AsyncSession,
    *,
    state: ExecutionState | None,
    unit_of_work: Any,
) -> dict[str, Any] | None:
    """Rehydrate one live capability from canonical recursion wait evidence."""

    execution_id = _normalize_uuid_text(getattr(state, "execution_id", None))
    session_id = _normalize_uuid_text(getattr(state, "session_id", None))
    user_id = _normalize_uuid_text(getattr(state, "user_id", None))
    ai_instance_id = _normalize_uuid_text(getattr(state, "ai_instance_id", None))
    parked_wait = _parked_recursion_wait(state)
    if (
        not execution_id
        or not session_id
        or not user_id
        or not ai_instance_id
        or (not _can_execution_own_live_hitl_actionability(state) and parked_wait is None)
    ):
        return None

    result = await db.execute(
        select(CheckpointRecord)
        .where(
            CheckpointRecord.namespace == "recursion",
            CheckpointRecord.session_id == UUID(session_id),
            CheckpointRecord.user_id == UUID(user_id),
            CheckpointRecord.ai_instance_id == UUID(ai_instance_id),
        )
        .order_by(CheckpointRecord.created_at.desc())
        .limit(50)
    )
    for row in result.scalars().all():
        payload = getattr(row, "payload", None)
        if not isinstance(payload, Mapping):
            continue
        if _normalize_uuid_text(payload.get("execution_id")) != execution_id:
            continue
        hitl_info = payload.get("hitl_info")
        receipt_data = payload.get(_DURABLE_TRANSITION_RECEIPT_FIELD)
        if not isinstance(hitl_info, Mapping) or not isinstance(receipt_data, Mapping):
            continue
        try:
            receipt = transition_receipt_from_dict(receipt_data)
        except Exception:
            logger.warning(
                "Ignoring malformed recursion HITL transition receipt for execution %s",
                execution_id,
                exc_info=True,
            )
            continue
        checkpoint_id = coerce_optional_text(getattr(row, "checkpoint_id", None))
        tool_call_id = coerce_optional_text(hitl_info.get("tool_call_id"))
        if (
            not checkpoint_id
            or not tool_call_id
            or receipt.execution_id != execution_id
            or receipt.session_id != session_id
            or receipt.user_id != user_id
            or receipt.ai_instance_id != ai_instance_id
            or not any(
                ref.kind == _RECURSION_HITL_WAIT_CHECKPOINT_PARTICIPANT_KIND
                and ref.stable_id == checkpoint_id
                and ref.owner_scope == execution_id
                for ref in receipt.participant_refs
            )
        ):
            continue
        if parked_wait is not None and any(
            parked_wait.get(key) != value
            for key, value in (("checkpoint_id", checkpoint_id), ("transition_id", receipt.transition_id),
                               ("committed_seq", receipt.committed_seq), ("tool_call_id", tool_call_id))
        ):
            continue
        validation = await validate_recursion_hitl_wait_receipt(
            receipt,
            unit_of_work=unit_of_work,
        )
        if not validation.accepted or validation.receipt is None:
            continue
        if await _recursion_wait_has_terminal_tool_fact(
            db,
            execution_id=execution_id,
            tool_call_id=tool_call_id,
            committed_seq=receipt.committed_seq,
        ):
            continue

        registry = get_hitl_registry()
        token = registry.activate_pending(
            activation_id=receipt.transition_id,
            intent_digest=receipt.transition_payload_digest,
            tool_name=coerce_optional_text(hitl_info.get("tool_name")) or "unknown",
            tool_args=clone_json_value(hitl_info.get("tool_args") or {}),
            tool_call_id=tool_call_id,
            reason=coerce_optional_text(hitl_info.get("reason")) or "Approval is required.",
            risk_level=coerce_optional_text(hitl_info.get("risk_level")) or "moderate",
            user_id=user_id,
            session_id=session_id,
            execution_id=execution_id,
            timeout_seconds=None,
            interrupt_type=coerce_optional_text(hitl_info.get("interrupt_type")) or "approval",
            questions=clone_json_value(hitl_info.get("questions")),
            durable_transition_receipt=transition_receipt_to_dict(validation.receipt),
        )
        pending_info = registry.get_pending_info(token)
        projected = _build_registry_hitl_actionability_payload(pending_info)
        if projected is None:
            continue
        projected.update(
            {
                "checkpoint_id": checkpoint_id,
                "issuer": "recursion_checkpoint",
                "durable_transition_receipt": transition_receipt_to_dict(
                    validation.receipt
                ),
                "validation_status": validation.status.value,
                "journal_watermark": validation.current_tail_seq,
            }
        )
        return _normalize_runtime_actionability_payload(projected)
    return None


def _build_execution_state_hitl_residue_payload(
    state: ExecutionState | None,
) -> dict[str, Any] | None:
    if not _is_hitl_execution_state(state):
        return None

    error_info = state.error_info if isinstance(state.error_info, dict) else {}
    reason_text = _extract_hitl_reason_text(error_info)

    return _normalize_runtime_residue_payload(
        {
            "kind": "hitl_interrupted_residue",
            "execution_id": getattr(state, "execution_id", None),
            "session_id": getattr(state, "session_id", None),
            "checkpoint_id": None,
            "reason": reason_text or "hitl",
            "message": error_info.get("message") or "Approval was pending when execution stopped.",
            "source": "execution_state",
            "recoverable": False,
            "tool_name": error_info.get("tool_name"),
            "risk_level": error_info.get("risk_level"),
            "interrupt_type": error_info.get("interrupt_type") or "approval",
            "input_type": error_info.get("input_type"),
            "choices": error_info.get("choices"),
            "pending_output": error_info.get("pending_output"),
            "source_node_id": error_info.get("source_node_id") or error_info.get("node_id"),
            "continue_node_id": error_info.get("continue_node_id"),
            "reject_node_id": error_info.get("reject_node_id"),
        }
    )


def _merge_runtime_residue_payloads(
    primary: dict[str, Any] | None,
    fallback: dict[str, Any] | None,
) -> dict[str, Any] | None:
    if primary is None and fallback is None:
        return None
    if primary is None:
        return _normalize_runtime_residue_payload(fallback)
    if fallback is None:
        return _normalize_runtime_residue_payload(primary)

    merged = dict(primary)
    for key, value in fallback.items():
        if merged.get(key) in (None, "", [], False):
            merged[key] = value

    primary_source = coerce_optional_text(primary.get("source"))
    fallback_source = coerce_optional_text(fallback.get("source"))
    if primary_source and fallback_source and primary_source != fallback_source:
        merged["source"] = f"{primary_source}+{fallback_source}"

    merged["recoverable"] = bool(primary.get("recoverable")) or bool(fallback.get("recoverable"))
    return _normalize_runtime_residue_payload(merged)


async def build_session_live_hitl_actionability(
    db: AsyncSession,
    *,
    session_id: UUID | str,
    user_id: UUID | str,
) -> dict[str, Any] | None:
    session_id_text = _normalize_uuid_text(session_id)
    user_id_text = _normalize_uuid_text(user_id)
    if not session_id_text or not user_id_text:
        return None

    latest_state = await _get_latest_execution_state_for_session(
        db,
        session_id=session_id_text,
        user_id=user_id_text,
    )
    if not _can_execution_own_live_hitl_actionability(latest_state):
        if _parked_recursion_wait(latest_state) is None:
            return None
        return await _build_validated_recursion_checkpoint_hitl_actionability_payload(
            db, state=latest_state, unit_of_work=SQLAlchemyOrchestrationUnitOfWork(),
        )
    execution_id_text = _normalize_uuid_text(getattr(latest_state, "execution_id", None))

    registry_pending = get_hitl_registry().find_pending_info(
        session_id=session_id_text,
        execution_id=execution_id_text,
        user_id=user_id_text,
    )

    unit_of_work = SQLAlchemyOrchestrationUnitOfWork()
    if registry_pending is not None:
        return await _build_validated_registry_hitl_actionability_payload(
            registry_pending,
            unit_of_work=unit_of_work,
        )
    recursion_actionability = (
        await _build_validated_recursion_checkpoint_hitl_actionability_payload(
            db,
            state=latest_state,
            unit_of_work=unit_of_work,
        )
    )
    if recursion_actionability is not None:
        return recursion_actionability
    return await _build_validated_graph_checkpoint_hitl_actionability_payload(
        db,
        state=latest_state,
        unit_of_work=unit_of_work,
    )


async def build_session_hitl_residue(
    db: AsyncSession,
    *,
    session_id: UUID | str,
    user_id: UUID | str,
) -> dict[str, Any] | None:
    session_id_text = _normalize_uuid_text(session_id)
    user_id_text = _normalize_uuid_text(user_id)
    if not session_id_text or not user_id_text:
        return None

    latest_state = await _get_latest_execution_state_for_session(
        db,
        session_id=session_id_text,
        user_id=user_id_text,
    )
    if latest_state is None:
        return None

    browser_auth = await load_browser_auth_prompt_residue(db, state=latest_state)
    if browser_auth is not None:
        return browser_auth
    state_residue = _build_execution_state_hitl_residue_payload(latest_state)
    checkpoint_residue = None
    if _is_hitl_execution_state(latest_state):
        checkpoint_residue = await _load_latest_graph_hitl_checkpoint_residue_payload(
            db,
            session_id=session_id_text,
            user_id=user_id_text,
            execution_id=_normalize_uuid_text(getattr(latest_state, "execution_id", None)),
        )

    return _merge_runtime_residue_payloads(
        checkpoint_residue,
        state_residue,
    )


async def build_session_live_hitl_actionability_batch(
    db: AsyncSession,
    *,
    session_ids: list[UUID | str],
    user_id: UUID | str,
) -> dict[str, dict[str, Any] | None]:
    user_id_text = _normalize_uuid_text(user_id)
    if not user_id_text:
        return {}

    normalized_session_keys = list(
        dict.fromkeys(
            session_key
            for session_id in session_ids
            if (session_key := _normalize_uuid_text(session_id)) is not None
        )
    )
    if not normalized_session_keys:
        return {}

    latest_states = await _get_latest_execution_states_for_sessions(
        db,
        session_ids=normalized_session_keys,
        user_id=user_id_text,
    )

    out: dict[str, dict[str, Any] | None] = {}
    registry = get_hitl_registry()

    for session_key in normalized_session_keys:
        latest_state = latest_states.get(session_key)
        if not _can_execution_own_live_hitl_actionability(latest_state):
            out[session_key] = (
                await _build_validated_recursion_checkpoint_hitl_actionability_payload(
                    db, state=latest_state, unit_of_work=SQLAlchemyOrchestrationUnitOfWork(),
                ) if _parked_recursion_wait(latest_state) is not None else None
            )
            continue
        execution_id_text = _normalize_uuid_text(getattr(latest_state, "execution_id", None))
        registry_pending = registry.find_pending_info(
            session_id=session_key,
            execution_id=execution_id_text,
            user_id=user_id_text,
        )
        unit_of_work = SQLAlchemyOrchestrationUnitOfWork()
        if registry_pending is not None:
            out[session_key] = await _build_validated_registry_hitl_actionability_payload(
                registry_pending,
                unit_of_work=unit_of_work,
            )
            continue
        recursion_actionability = (
            await _build_validated_recursion_checkpoint_hitl_actionability_payload(
                db,
                state=latest_state,
                unit_of_work=unit_of_work,
            )
        )
        if recursion_actionability is not None:
            out[session_key] = recursion_actionability
            continue
        out[session_key] = await _build_validated_graph_checkpoint_hitl_actionability_payload(
            db,
            state=latest_state,
            unit_of_work=unit_of_work,
        )

    return out


async def build_session_hitl_residue_batch(
    db: AsyncSession,
    *,
    session_ids: list[UUID | str],
    user_id: UUID | str,
) -> dict[str, dict[str, Any] | None]:
    user_id_text = _normalize_uuid_text(user_id)
    if not user_id_text:
        return {}

    normalized_session_keys = list(
        dict.fromkeys(
            session_key
            for session_id in session_ids
            if (session_key := _normalize_uuid_text(session_id)) is not None
        )
    )
    if not normalized_session_keys:
        return {}

    latest_states = await _get_latest_execution_states_for_sessions(
        db,
        session_ids=normalized_session_keys,
        user_id=user_id_text,
    )

    out: dict[str, dict[str, Any] | None] = {}
    for session_key in normalized_session_keys:
        latest_state = latest_states.get(session_key)
        if latest_state is None:
            out[session_key] = None
            continue

        browser_auth = await load_browser_auth_prompt_residue(db, state=latest_state)
        if browser_auth is not None:
            out[session_key] = browser_auth
            continue
        state_residue = _build_execution_state_hitl_residue_payload(latest_state)
        checkpoint_residue = None
        if _is_hitl_execution_state(latest_state):
            checkpoint_residue = await _load_latest_graph_hitl_checkpoint_residue_payload(
                db,
                session_id=session_key,
                user_id=user_id_text,
                execution_id=_normalize_uuid_text(getattr(latest_state, "execution_id", None)),
            )

        out[session_key] = _merge_runtime_residue_payloads(
            checkpoint_residue,
            state_residue,
        )

    return out


async def build_execution_live_hitl_actionability(
    db: AsyncSession,
    *,
    state: ExecutionState,
) -> dict[str, Any] | None:
    session_id_text = _normalize_uuid_text(getattr(state, "session_id", None))
    execution_id_text = _normalize_uuid_text(getattr(state, "execution_id", None))
    user_id_text = _normalize_uuid_text(getattr(state, "user_id", None))

    if not session_id_text or not execution_id_text or not user_id_text:
        return None

    if not _can_execution_own_live_hitl_actionability(state):
        if _parked_recursion_wait(state) is None:
            return None
        return await _build_validated_recursion_checkpoint_hitl_actionability_payload(
            db, state=state, unit_of_work=SQLAlchemyOrchestrationUnitOfWork(),
        )

    registry_pending = get_hitl_registry().find_pending_info(
        execution_id=execution_id_text,
        session_id=session_id_text,
        user_id=user_id_text,
    )

    unit_of_work = SQLAlchemyOrchestrationUnitOfWork()
    if registry_pending is not None:
        return await _build_validated_registry_hitl_actionability_payload(
            registry_pending,
            unit_of_work=unit_of_work,
        )
    recursion_actionability = (
        await _build_validated_recursion_checkpoint_hitl_actionability_payload(
            db,
            state=state,
            unit_of_work=unit_of_work,
        )
    )
    if recursion_actionability is not None:
        return recursion_actionability
    return await _build_validated_graph_checkpoint_hitl_actionability_payload(
        db,
        state=state,
        unit_of_work=unit_of_work,
    )


async def execution_awaits_hitl_decision(
    db: AsyncSession,
    *,
    state: ExecutionState,
) -> bool:
    """True when a person can still approve or decline this execution's HITL request.

    A terminal (INTERRUPTED) row that still owns live, validated actionability is
    parked for a human decision, not stopped: approving it may run it again. When
    the validation itself fails, the canonical HITL pause marker decides
    (fail toward "a person may still decide").
    """

    try:
        return await build_execution_live_hitl_actionability(db, state=state) is not None
    except Exception as exc:  # noqa: BLE001 - validation failure is not "no decision pending"
        logger.warning(
            "[HITLRuntimeState] Live HITL actionability validation failed for %s: %s",
            getattr(state, "execution_id", None),
            exc,
        )
        return _is_hitl_execution_state(state)


async def build_execution_hitl_residue(
    db: AsyncSession,
    *,
    state: ExecutionState,
) -> dict[str, Any] | None:
    browser_auth = await load_browser_auth_prompt_residue(db, state=state)
    if browser_auth is not None:
        return browser_auth
    state_residue = _build_execution_state_hitl_residue_payload(state)
    if state_residue is None:
        return None

    session_id_text = _normalize_uuid_text(getattr(state, "session_id", None))
    execution_id_text = _normalize_uuid_text(getattr(state, "execution_id", None))
    user_id_text = _normalize_uuid_text(getattr(state, "user_id", None))

    checkpoint_residue = None
    if session_id_text and user_id_text and _is_hitl_execution_state(state):
        checkpoint_residue = await _load_latest_graph_hitl_checkpoint_residue_payload(
            db,
            session_id=session_id_text,
            user_id=user_id_text,
            execution_id=execution_id_text,
        )

    return _merge_runtime_residue_payloads(
        checkpoint_residue,
        state_residue,
    )
