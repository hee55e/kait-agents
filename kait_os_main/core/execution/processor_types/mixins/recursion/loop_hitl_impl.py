"""HITL runtime implementations for recursion loop."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
import uuid
from collections.abc import AsyncGenerator, Mapping
from typing import Any

from kait_os_main.core.common.enums import RecursionCheckpointPhase
from kait_os_main.core.common.events import EventType
from kait_os_main.core.execution.durable_transition_contract import (
    DurableParticipantRef,
    DurableTransitionContext,
    DurableTransitionReceipt,
    DurableTransitionSpec,
    ReceiptFreshnessPolicy,
    ReceiptRequirement,
    transition_receipt_from_dict,
    transition_receipt_to_dict,
)
from kait_os_main.core.execution.hitl_registry import get_hitl_registry
from kait_os_main.core.runtime.service_ports import (
    commit_durable_transition,
    validate_durable_transition_receipt,
)
from kait_os_main.db_models.checkpoint_record import CheckpointRecord
from kait_os_main.tools.handlers.ask.contracts import (
    INTERRUPT_TYPE_QUESTION,
    RESOLUTION_ANSWERED,
    RESOLUTION_CANCELLED,
)
from kait_os_main.tools.handlers.ask.handler import ASK_RESOLUTIONS_CONTEXT_KEY
from kait_os_main.utils.json_utils import clone_json_value, safe_json_dumps

from .hitl import (
    HitlProcessResult,
    build_hitl_approved_event,
    build_hitl_rejection_event,
    build_hitl_required_event,
    build_hitl_resumed_event,
    build_hitl_timeout_event,
    prepare_hitl_resume,
)

logger = logging.getLogger(__name__)

_HITL_CHILD_TASK_DRAIN_TIMEOUT_SECONDS = 0.25
_DEFAULT_HITL_CHECKPOINT_TIMEOUT_SECONDS = 0.25
_HITL_WAIT_TRANSITION_KIND = "recursion_hitl_wait_admission"
_HITL_WAIT_TRANSITION_EVENT_TYPE = "recursion_hitl_wait_admission"
_HITL_WAIT_RECEIPT_FIELD = "durable_transition_receipt"
_HITL_WAIT_CHECKPOINT_PARTICIPANT_KIND = "recursion_hitl_checkpoint"
_HITL_WAIT_TRANSCRIPT_MAX_MESSAGES = 8
_HITL_WAIT_TRANSCRIPT_MAX_CHARS = 32_000


def _canonical_digest(value: Any) -> str:
    return hashlib.sha256(
        safe_json_dumps(
            clone_json_value(value),
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()


def _bounded_pre_wait_transcript(messages: list[Any] | None) -> list[dict[str, Any]]:
    transcript: list[dict[str, Any]] = []
    for message in list(messages or [])[-_HITL_WAIT_TRANSCRIPT_MAX_MESSAGES:]:
        to_dict = getattr(message, "to_dict", None)
        if callable(to_dict):
            value = to_dict(include_internal_metadata=True)
        elif isinstance(message, Mapping):
            value = dict(message)
        else:
            value = {
                "role": str(getattr(message, "role", "") or "unknown"),
                "content": getattr(message, "content", None),
                "tool_calls": getattr(message, "tool_calls", None),
                "tool_call_id": getattr(message, "tool_call_id", None),
            }
        transcript.append(clone_json_value(value))
    while transcript and len(safe_json_dumps(transcript, ensure_ascii=False)) > _HITL_WAIT_TRANSCRIPT_MAX_CHARS:
        transcript.pop(0)
    return transcript


def _normalize_required_identity(value: Any, *, label: str) -> str:
    normalized = str(value or "").strip()
    if not normalized:
        raise RuntimeError(f"recursion HITL wait admission requires {label}")
    return normalized


def _build_hitl_wait_transition_identity(
    *,
    execution_id: str,
    turn_id: str,
    recursion_id: str,
    tool_call_id: str,
    step: int,
    iteration: int,
    interrupt_type: str = "approval",
) -> tuple[str, str]:
    occurrence = {
        "execution_id": execution_id,
        "turn_id": turn_id,
        "recursion_id": recursion_id,
        "tool_call_id": tool_call_id,
        "step": int(step),
        "iteration": int(iteration),
    }
    # Approval and its ASK question are two waits for one tool occurrence.
    # Preserve the historical approval key; question receipts get their own phase.
    # Existing persisted receipts remain authoritative and are never rewritten.
    if interrupt_type == INTERRUPT_TYPE_QUESTION:
        occurrence["interrupt_type"] = INTERRUPT_TYPE_QUESTION
    digest = _canonical_digest(occurrence)
    transition_id = f"rhitl_wait_{digest[:32]}"
    return transition_id, f"dtt:recursion_hitl_wait:{digest}"


def _build_barrier_checkpoint_payload(
    *,
    context: dict[str, Any],
    recursion_state: Any,
    execution_id: str,
    turn_id: str,
    step: int,
    iteration: int,
    transcript: list[dict[str, Any]],
) -> dict[str, Any]:
    from kait_os_main.core.common.run_cache_keys import RUN_CACHE_KEY
    from kait_os_main.core.execution.external_input_boundary import (
        EXTERNAL_INPUT_SEEN_KEY,
        external_input_seen,
        snapshot_entries_declare_external_input,
    )
    from kait_os_main.tools.tool_context import get_tool_execution_context

    cache = get_tool_execution_context().get(RUN_CACHE_KEY)
    return {
        "version": 1,
        EXTERNAL_INPUT_SEEN_KEY: (not isinstance(cache, dict) or external_input_seen(cache)
                                  or snapshot_entries_declare_external_input(transcript)),
        "phase": RecursionCheckpointPhase.HITL_REQUIRED.value,
        "recursion_id": _normalize_required_identity(
            getattr(recursion_state, "recursion_id", None), label="recursion_id"
        ),
        "execution_id": execution_id,
        "turn_id": turn_id,
        "step": int(step),
        "iteration": int(iteration),
        "wait_intent": "external_human_decision",
        "hitl_info": {
            "tool_name": context.get("tool_name"),
            "tool_call_id": context.get("tool_call_id"),
            "tool_args": clone_json_value(context.get("tool_args") or {}),
            "reason": context.get("reason"),
            "risk_level": context.get("risk_level"),
            "interrupt_type": context.get("interrupt_type") or "approval",
            "questions": clone_json_value(context.get("questions")),
        },
        "pre_wait_transcript": transcript,
    }


def _build_checkpoint_participant(
    *,
    checkpoint_id: str,
    checkpoint_payload: dict[str, Any],
    session_id: str,
    ai_instance_id: str,
    user_id: str,
) -> Any:
    async def _prepare(db: Any, transition_context: DurableTransitionContext) -> None:
        existing = await db.get(CheckpointRecord, checkpoint_id)
        if existing is not None:
            raise RuntimeError("recursion HITL checkpoint identity already exists before admission")
        receipt_data = transition_context.receipt_transport()
        payload = clone_json_value(checkpoint_payload)
        payload[_HITL_WAIT_RECEIPT_FIELD] = receipt_data
        db.add(
            CheckpointRecord(
                checkpoint_id=checkpoint_id,
                namespace="recursion",
                session_id=session_id,
                ai_instance_id=ai_instance_id,
                user_id=user_id,
                payload=payload,
                metadata_={
                    "phase": RecursionCheckpointPhase.HITL_REQUIRED.value,
                    "writer": "durable_transition_barrier",
                    "transition_id": transition_context.spec.transition_id,
                },
            )
        )
        await db.flush()

    return _prepare


async def _verify_barrier_checkpoint(db: Any, ref: DurableParticipantRef) -> bool:
    row = await db.get(CheckpointRecord, ref.stable_id)
    if row is None or str(getattr(row, "namespace", "") or "") != "recursion":
        return False
    payload = getattr(row, "payload", None)
    if not isinstance(payload, Mapping):
        return False
    receipt_data = payload.get(_HITL_WAIT_RECEIPT_FIELD)
    if not isinstance(receipt_data, Mapping):
        return False
    try:
        receipt = transition_receipt_to_dict(transition_receipt_from_dict(receipt_data))
    except Exception:
        return False
    core_payload = dict(payload)
    core_payload.pop(_HITL_WAIT_RECEIPT_FIELD, None)
    metadata = getattr(row, "metadata_", None)
    metadata = metadata if isinstance(metadata, Mapping) else {}
    return (
        str(receipt.get("transition_kind") or "") == _HITL_WAIT_TRANSITION_KIND
        and ref.owner_scope == str(receipt.get("execution_id") or "")
        and str(payload.get("execution_id") or "").strip()
        == str(receipt.get("execution_id") or "").strip()
        and str(payload.get("turn_id") or "").strip()
        == str(receipt.get("turn_id") or "").strip()
        and str(metadata.get("transition_id") or "").strip()
        == str(receipt.get("transition_id") or "").strip()
        and str(getattr(row, "session_id", "") or "").strip()
        == str(receipt.get("session_id") or "").strip()
        and str(getattr(row, "user_id", "") or "").strip()
        == str(receipt.get("user_id") or "").strip()
        and str(getattr(row, "ai_instance_id", "") or "").strip()
        == str(receipt.get("ai_instance_id") or "").strip()
        and ref.digest == _canonical_digest(core_payload)
    )


async def _commit_and_validate_hitl_wait_admission(
    *,
    unit_of_work: Any,
    context: dict[str, Any],
    recursion_state: Any,
    messages: list[Any] | None,
    execution_id: str,
    session_id: str,
    user_id: str,
    ai_instance_id: str,
    turn_id: str,
    step: int,
    iteration: int,
) -> DurableTransitionReceipt:
    if not callable(getattr(unit_of_work, "open", None)):
        raise RuntimeError("recursion HITL wait admission requires unit_of_work")
    tool_call_id = _normalize_required_identity(context.get("tool_call_id"), label="tool_call_id")
    recursion_id = _normalize_required_identity(
        getattr(recursion_state, "recursion_id", None), label="recursion_id"
    )
    transition_id, idempotency_key = _build_hitl_wait_transition_identity(
        execution_id=execution_id,
        turn_id=turn_id,
        recursion_id=recursion_id,
        tool_call_id=tool_call_id,
        step=step,
        iteration=iteration,
        interrupt_type=context.get("interrupt_type") or "approval",
    )
    transcript = _bounded_pre_wait_transcript(messages)
    checkpoint_payload = _build_barrier_checkpoint_payload(
        context=context,
        recursion_state=recursion_state,
        execution_id=execution_id,
        turn_id=turn_id,
        step=step,
        iteration=iteration,
        transcript=transcript,
    )
    checkpoint_digest = _canonical_digest(checkpoint_payload)
    checkpoint_id = f"rhitl_{_canonical_digest(idempotency_key)[:48]}"
    participant_refs = (
        DurableParticipantRef(
            kind="execution_state",
            stable_id=execution_id,
            owner_scope=execution_id,
            expected_version_or_status="running",
        ),
        DurableParticipantRef(
            kind=_HITL_WAIT_CHECKPOINT_PARTICIPANT_KIND,
            stable_id=checkpoint_id,
            owner_scope=execution_id,
            expected_version_or_status=RecursionCheckpointPhase.HITL_REQUIRED.value,
            digest=checkpoint_digest,
        ),
    )
    spec = DurableTransitionSpec(
        transition_kind=_HITL_WAIT_TRANSITION_KIND,
        transition_id=transition_id,
        execution_id=execution_id,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        user_id=user_id,
        turn_id=turn_id,
        event_type=_HITL_WAIT_TRANSITION_EVENT_TYPE,
        idempotency_key=idempotency_key,
        data={
            "wait_intent": "external_human_decision",
            "checkpoint_id": checkpoint_id,
            "recursion_id": recursion_id,
            "step": int(step),
            "iteration": int(iteration),
            "tool_name": context.get("tool_name"),
            "tool_call_id": tool_call_id,
            "interrupt_type": context.get("interrupt_type") or "approval",
            "questions": clone_json_value(context.get("questions")),
            "pre_wait_transcript_digest": _canonical_digest(transcript),
        },
        participant_refs=participant_refs,
        require_process_generation=True,
    )
    receipt = await commit_durable_transition(
        spec,
        unit_of_work=unit_of_work,
        participants=(
            _build_checkpoint_participant(
                checkpoint_id=checkpoint_id,
                checkpoint_payload=checkpoint_payload,
                session_id=session_id,
                ai_instance_id=ai_instance_id,
                user_id=user_id,
            ),
        ),
        participant_verifiers={
            _HITL_WAIT_CHECKPOINT_PARTICIPANT_KIND: _verify_barrier_checkpoint,
        },
    )
    validation = await validate_durable_transition_receipt(
        receipt,
        requirement=ReceiptRequirement(
            expected_transition_kind=_HITL_WAIT_TRANSITION_KIND,
            expected_execution_id=execution_id,
            expected_session_id=session_id,
            expected_user_id=user_id,
            expected_ai_instance_id=ai_instance_id,
            expected_turn_id=turn_id,
            expected_process_generation=receipt.process_generation,
            require_current_process_generation=True,
            freshness_policy=ReceiptFreshnessPolicy.AT_LEAST_CUT,
            required_participant_kinds=frozenset(
                {"execution_state", _HITL_WAIT_CHECKPOINT_PARTICIPANT_KIND}
            ),
        ),
        unit_of_work=unit_of_work,
        participant_verifiers={
            _HITL_WAIT_CHECKPOINT_PARTICIPANT_KIND: _verify_barrier_checkpoint,
        },
    )
    if not validation.accepted:
        raise RuntimeError(
            f"recursion HITL wait admission receipt rejected: {validation.status.value}: {validation.reason}"
        )
    return receipt


async def _cancel_and_drain_task(
    task: asyncio.Task[Any],
    *,
    timeout_seconds: float = _HITL_CHILD_TASK_DRAIN_TIMEOUT_SECONDS,
) -> bool:
    """Cancel one parent-owned child and give cancellation a bounded drain window."""
    if not task.done():
        task.cancel()
    done, _pending = await asyncio.wait({task}, timeout=timeout_seconds)
    if task not in done:
        logger.warning(
            "[Recursion] HITL child task did not stop within %.3fs: %s",
            timeout_seconds,
            task.get_name(),
        )
        return False
    try:
        task.result()
    except asyncio.CancelledError:
        pass
    except Exception:
        logger.warning(
            "[Recursion] HITL child task failed while being cancelled: %s",
            task.get_name(),
            exc_info=True,
        )
    return True


async def _cancel_and_settle_execution_task(task: asyncio.Task[Any]) -> None:
    """Cancel a claim-protected execution and retain ownership until it terminates.

    A bounded drain is insufficient here: dropping a slow-cancelling execution
    would let a recovered question owner overlap the old continuation and would
    make ``aclose()`` race an active ``anext()`` call.
    """
    if not task.done():
        task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    except Exception:
        logger.warning(
            "[Recursion] Claim-protected HITL execution failed while being cancelled: %s",
            task.get_name(),
            exc_info=True,
        )


async def _settle_parent_owned_tasks(
    tasks: set[asyncio.Task[Any]],
    *,
    cancel_pending: bool,
) -> None:
    """Settle all HITL children before the public parent generator terminates."""
    pending = {task for task in tasks if not task.done()}
    if pending and cancel_pending:
        await asyncio.gather(
            *(_cancel_and_drain_task(task) for task in pending),
            return_exceptions=True,
        )
    elif pending:
        await asyncio.gather(*pending, return_exceptions=True)
    for task in tasks:
        if task.done():
            try:
                task.result()
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.warning(
                    "HITL child task failed while settling the parent generator",
                    exc_info=True,
                )


def _resolve_hitl_checkpoint_timeout_seconds(checkpoint_writer: Any) -> float:
    writer_timeout = getattr(checkpoint_writer, "write_timeout_seconds", None)
    if isinstance(writer_timeout, (int, float)) and not isinstance(writer_timeout, bool):
        if writer_timeout > 0:
            return float(writer_timeout)
    return _DEFAULT_HITL_CHECKPOINT_TIMEOUT_SECONDS


def _to_positive_timeout(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _resolve_hitl_timeout_seconds(processor_config: dict[str, Any]) -> float | None:
    if not isinstance(processor_config, dict):
        return None

    hitl_config = processor_config.get("hitl")
    nested_timeout = hitl_config.get("timeout_seconds") if isinstance(hitl_config, dict) else None

    for raw in (
        processor_config.get("hitl_timeout_seconds"),
        nested_timeout,
        processor_config.get("manual_decision_timeout"),
    ):
        timeout = _to_positive_timeout(raw)
        if timeout is not None:
            return timeout

    return None


def _build_hitl_termination_result(
    context: dict[str, Any],
    *,
    reason: str,
    message: str,
) -> HitlProcessResult:
    return HitlProcessResult(
        is_terminated=True,
        termination_reason=reason,
        tool_name=str(context.get("tool_name") or "unknown"),
        tool_call_id=str(context.get("tool_call_id") or "").strip() or None,
        message=message,
    )


async def handle_hitl_resume_flow(
    *,
    hitl_resume_info: Any,
    recursion_state: Any,
    streaming_enabled: bool,
    resume_context: dict[str, Any],
) -> AsyncGenerator[str, None]:
    """HITL 재개 흐름 처리 로직."""
    logger.info(
        "[RecursionMixin] 🔄 Resuming from HITL: decision=%s, tool=%s, iteration=%s",
        hitl_resume_info.decision,
        hitl_resume_info.pending_tool_call.get("tool_name"),
        hitl_resume_info.iteration,
    )

    hitl_result = prepare_hitl_resume(hitl_resume_info)

    if hitl_result.is_rejected:
        set_terminal_reason = getattr(recursion_state, "set_terminal_reason", None)
        if callable(set_terminal_reason):
            set_terminal_reason("hitl_rejected")
        if streaming_enabled:
            yield safe_json_dumps(
                build_hitl_rejection_event(hitl_resume_info.pending_tool_call.get("tool_name"))
            )

        final_output = hitl_result.rejection_message or ""
        recursion_state.complete(final_output)

        if streaming_enabled:
            yield safe_json_dumps({"event": "recursion_finished", "data": recursion_state.to_dict()})

        resume_context["is_rejected"] = True
        resume_context["rejection_message"] = final_output
        return

    resume_context["start_iteration"] = hitl_result.start_iteration
    resume_context["ai_message_content"] = hitl_result.ai_message_content
    resume_context["pending_tool"] = hitl_result.pending_tool
    resume_context["is_rejected"] = False

    if hitl_result.recursion_id:
        recursion_state.recursion_id = hitl_result.recursion_id
        logger.info("[RecursionMixin] Restored recursion_id: %s", recursion_state.recursion_id)

    if streaming_enabled:
        yield safe_json_dumps(
            build_hitl_resumed_event(
                hitl_result.pending_tool.get("tool_name"),
                hitl_resume_info.decision,
                hitl_result.start_iteration,
            )
        )


async def execute_hitl_process(
    *,
    tool_handler: Any,
    hitl_event: dict,
    tool_calls: list[dict],
    recursion_state: Any,
    session_id_str: str | None,
    user_id_str: str | None,
    ai_instance_id_str: str | None,
    execution_id_str: str | None,
    turn_id_str: str | None,
    unit_of_work: Any | None,
    messages: list[Any] | None,
    processor: Any,
    processor_config: dict,
    step: int,
    iteration: int,
    streaming_enabled: bool,
    checkpoint_writer: Any | None = None,
) -> AsyncGenerator[Any, None]:
    """Run one parent-owned HITL lifecycle and settle every spawned child."""
    checkpoint_tasks: set[asyncio.Task[Any]] = set()
    completed_normally = False
    try:
        async for event in _execute_hitl_process_impl(
            tool_handler=tool_handler,
            hitl_event=hitl_event,
            tool_calls=tool_calls,
            recursion_state=recursion_state,
            session_id_str=session_id_str,
            user_id_str=user_id_str,
            ai_instance_id_str=ai_instance_id_str,
            execution_id_str=execution_id_str,
            turn_id_str=turn_id_str,
            unit_of_work=unit_of_work,
            messages=messages,
            processor=processor,
            processor_config=processor_config,
            step=step,
            iteration=iteration,
            streaming_enabled=streaming_enabled,
            checkpoint_writer=checkpoint_writer,
            checkpoint_tasks=checkpoint_tasks,
        ):
            yield event
        completed_normally = True
    finally:
        await _settle_parent_owned_tasks(
            checkpoint_tasks,
            cancel_pending=not completed_normally,
        )


async def _execute_hitl_process_impl(
    *,
    tool_handler: Any,
    hitl_event: dict,
    tool_calls: list[dict],
    recursion_state: Any,
    session_id_str: str | None,
    user_id_str: str | None,
    ai_instance_id_str: str | None,
    execution_id_str: str | None,
    turn_id_str: str | None,
    unit_of_work: Any | None,
    messages: list[Any] | None,
    processor: Any,
    processor_config: dict,
    step: int,
    iteration: int,
    streaming_enabled: bool,
    checkpoint_writer: Any | None,
    checkpoint_tasks: set[asyncio.Task[Any]],
) -> AsyncGenerator[Any, None]:
    """HITL Interruption 처리 및 사용자 결정 대기 로직."""
    context = _extract_hitl_interrupt_context(hitl_event)
    # Owner questions are not expiring approvals. A processor HITL timeout is a
    # safety bound for pending tool actions; applying it to ASK can discard a
    # submitted answer in the timeout/resolve race and falsely report no answer.
    hitl_timeout_seconds = (
        None
        if _is_question_interrupt(context)
        else _resolve_hitl_timeout_seconds(processor_config)
    )
    logger.info(
        "[RecursionMixin] HITL required for tool '%s' - waiting for decision (timeout=%s)",
        context["tool_name"],
        hitl_timeout_seconds if hitl_timeout_seconds is not None else "none",
    )
    session_binding = _normalize_uuid_binding(session_id_str)
    execution_binding = _normalize_uuid_binding(execution_id_str)
    user_binding = _normalize_uuid_binding(user_id_str)
    ai_instance_binding = _normalize_uuid_binding(ai_instance_id_str)
    turn_binding = _normalize_required_identity(turn_id_str, label="turn_id")
    if not all((session_binding, execution_binding, user_binding, ai_instance_binding)):
        raise RuntimeError(
            "recursion HITL wait admission requires owner/session/execution/AI UUID bindings"
        )

    receipt = await _commit_and_validate_hitl_wait_admission(
        unit_of_work=unit_of_work,
        context=context,
        recursion_state=recursion_state,
        messages=messages,
        execution_id=execution_binding,
        session_id=session_binding,
        user_id=user_binding,
        ai_instance_id=ai_instance_binding,
        turn_id=turn_binding,
        step=step,
        iteration=iteration,
    )
    registry = get_hitl_registry()

    set_waiting_hitl = getattr(recursion_state, "set_waiting_hitl", None)
    if callable(set_waiting_hitl):
        set_waiting_hitl(True, risk_level=context.get("risk_level"))

    wait_context: dict[str, Any] = {
        _HITL_WAIT_RECEIPT_FIELD: transition_receipt_to_dict(receipt),
    }
    async for event in _prepare_hitl_wait(
        registry=registry,
        context=context,
        recursion_state=recursion_state,
        checkpoint_writer=checkpoint_writer,
        user_id_str=user_binding,
        session_binding=session_binding,
        execution_binding=execution_binding,
        step=step,
        iteration=iteration,
        streaming_enabled=streaming_enabled,
        hitl_timeout_seconds=hitl_timeout_seconds,
        wait_context=wait_context,
        checkpoint_tasks=checkpoint_tasks,
    ):
        yield event

    resume_token = wait_context["resume_token"]

    decision_holder: dict[str, Any] = {}
    async for heartbeat_event in _wait_for_hitl_decision(
        registry=registry,
        resume_token=resume_token,
        streaming_enabled=streaming_enabled,
        hitl_timeout_seconds=hitl_timeout_seconds,
        decision_holder=decision_holder,
    ):
        yield heartbeat_event
    decision = decision_holder.get("decision")

    if _is_question_interrupt(context) or (
        decision is not None and bool(getattr(decision, "approved", False))
    ):
        await _settle_hitl_required_checkpoint_before_tool(wait_context)

    if _is_question_interrupt(context):
        # 질문은 승인이 아니다. 답변 또는 명시적 닫힘만 도구 결과로 돌아간다.
        # None은 사용자 무응답이 아니라 registry/runtime continuity loss다.
        if decision is None:
            if callable(set_waiting_hitl):
                set_waiting_hitl(False)
            set_terminal_reason = getattr(recursion_state, "set_terminal_reason", None)
            if callable(set_terminal_reason):
                set_terminal_reason("ask_resolution_unavailable")
            logger.error(
                "[RecursionMixin] ASK wait ended without an owner resolution: token_id=%s",
                resume_token,
            )
            yield _build_hitl_termination_result(
                context,
                reason="ask_resolution_unavailable",
                message=(
                    "The owner question wait ended without an answer or explicit dismissal because "
                    "the runtime resolution channel was lost. Do not invent a decision or describe "
                    "this as a user timeout."
                ),
            )
            return
        async for event in _deliver_question_resolution(
            registry=registry,
            tool_handler=tool_handler,
            context=context,
            decision=decision,
            tool_calls=tool_calls,
            processor=processor,
            processor_config=processor_config,
            step=step,
            iteration=iteration,
            streaming_enabled=streaming_enabled,
            recursion_state=recursion_state,
            resume_token=resume_token,
            set_waiting_hitl=set_waiting_hitl,
        ):
            yield event
        return

    if decision is None:
        if callable(set_waiting_hitl):
            set_waiting_hitl(False)
        set_terminal_reason = getattr(recursion_state, "set_terminal_reason", None)
        if hitl_timeout_seconds is not None:
            logger.warning("[RecursionMixin] HITL timeout - treating as rejection")
            if callable(set_terminal_reason):
                set_terminal_reason("hitl_timeout")
            if streaming_enabled:
                yield safe_json_dumps(build_hitl_timeout_event(context["tool_name"], resume_token))
        else:
            logger.warning(
                "[RecursionMixin] HITL decision unresolved without timeout - treating as rejection"
            )
            if callable(set_terminal_reason):
                set_terminal_reason("hitl_rejected")
            if streaming_enabled:
                yield safe_json_dumps(build_hitl_rejection_event(context["tool_name"]))
        termination_reason = "hitl_timeout" if hitl_timeout_seconds is not None else "hitl_rejected"
        termination_message = (
            "Human-in-the-loop approval timed out. The pending tool action was not executed. "
            "Do not retry it unless the user explicitly asks again."
            if termination_reason == "hitl_timeout"
            else "The user rejected the pending tool action. It was not executed. "
            "Do not request or retry the same action again in this turn unless the user explicitly changes that decision."
        )
        yield _build_hitl_termination_result(
            context,
            reason=termination_reason,
            message=termination_message,
        )
        return

    if not decision.approved:
        if callable(set_waiting_hitl):
            set_waiting_hitl(False)
        set_terminal_reason = getattr(recursion_state, "set_terminal_reason", None)
        if callable(set_terminal_reason):
            set_terminal_reason("hitl_rejected")
        logger.info("[RecursionMixin] HITL rejected - ending recursion gracefully")
        if streaming_enabled:
            yield safe_json_dumps(build_hitl_rejection_event(context["tool_name"]))
        yield _build_hitl_termination_result(
            context,
            reason="hitl_rejected",
            message=(
                "The user rejected the pending tool action. It was not executed. "
                "Do not request or retry the same action again in this turn unless the user explicitly changes that decision."
            ),
        )
        return

    async for event in _execute_approved_hitl(
        tool_handler=tool_handler,
        context=context,
        decision=decision,
        tool_calls=tool_calls,
        processor=processor,
        processor_config=processor_config,
        step=step,
        iteration=iteration,
        streaming_enabled=streaming_enabled,
        recursion_state=recursion_state,
        resume_token=resume_token,
        set_waiting_hitl=set_waiting_hitl,
    ):
        yield event


def _extract_hitl_interrupt_context(hitl_event: dict) -> dict[str, Any]:
    """HITL interrupt payload를 표준화된 컨텍스트로 변환합니다."""
    interrupt_info = hitl_event.get("data", {})
    questions = interrupt_info.get("questions")
    return {
        "tool_name": interrupt_info.get("tool_name"),
        "tool_args": interrupt_info.get("skeleton_args", {}),
        "tool_call_id": interrupt_info.get("tool_call_id"),
        "reason": interrupt_info.get("reason") or interrupt_info.get("message", ""),
        "risk_level": interrupt_info.get("risk_level", "moderate"),
        "interrupt_type": str(interrupt_info.get("interrupt_type") or "approval").strip().lower(),
        "questions": questions if isinstance(questions, list) else None,
    }


def _is_question_interrupt(context: dict[str, Any]) -> bool:
    """질문 인터럽트인가.

    승인과 질문은 결과가 정반대다. 승인 거절은 턴을 끝내야 하지만, 질문을 닫은
    것은 '아무것도 정해지지 않았다'는 도구 결과일 뿐이라 턴이 계속돼야 한다.
    """
    return context.get("interrupt_type") == INTERRUPT_TYPE_QUESTION and bool(context.get("questions"))


async def _prepare_hitl_wait(
    *,
    registry: Any,
    context: dict[str, Any],
    recursion_state: Any,
    checkpoint_writer: Any | None,
    user_id_str: str | None,
    session_binding: str | None,
    execution_binding: str | None,
    step: int,
    iteration: int,
    streaming_enabled: bool,
    hitl_timeout_seconds: float | None,
    wait_context: dict[str, Any],
    checkpoint_tasks: set[asyncio.Task[Any]],
) -> AsyncGenerator[str, None]:
    """HITL pending 등록 및 required 이벤트를 처리합니다."""
    receipt_data = wait_context[_HITL_WAIT_RECEIPT_FIELD]
    receipt = transition_receipt_from_dict(receipt_data)
    resume_token = registry.activate_pending(
        activation_id=receipt.transition_id,
        intent_digest=receipt.transition_payload_digest,
        tool_name=context["tool_name"],
        tool_args=context["tool_args"],
        tool_call_id=context["tool_call_id"],
        reason=context["reason"],
        risk_level=context["risk_level"],
        user_id=user_id_str,
        session_id=session_binding,
        execution_id=execution_binding,
        timeout_seconds=hitl_timeout_seconds,
        interrupt_type=context.get("interrupt_type") or "approval",
        questions=context.get("questions"),
        durable_transition_receipt=receipt_data,
    )
    wait_context["resume_token"] = resume_token

    checkpoint_task = _emit_hitl_required_checkpoint(
        checkpoint_writer=checkpoint_writer,
        recursion_state=recursion_state,
        iteration=iteration,
        step=step,
        context=context,
        resume_token=resume_token,
        timeout_seconds=hitl_timeout_seconds,
    )
    if checkpoint_task is not None:
        checkpoint_tasks.add(checkpoint_task)
        wait_context["checkpoint_task"] = checkpoint_task

    if not streaming_enabled:
        return

    yield safe_json_dumps(
        build_hitl_required_event(
            tool_name=context["tool_name"],
            tool_args=context["tool_args"],
            tool_call_id=context["tool_call_id"],
            reason=context["reason"],
            risk_level=context["risk_level"],
            resume_token=resume_token,
            recursion_id=recursion_state.recursion_id,
            iteration=iteration,
            timeout_seconds=hitl_timeout_seconds,
            session_id=session_binding,
            execution_id=execution_binding,
            interrupt_type=context.get("interrupt_type") or "approval",
            questions=context.get("questions"),
            durable_transition_receipt=receipt_data,
            validation_status="valid",
            journal_watermark=receipt.committed_seq,
        )
    )


async def _settle_hitl_required_checkpoint_before_tool(
    wait_context: dict[str, Any],
) -> None:
    """Do not start an approved tool side effect before its HITL checkpoint settles."""
    checkpoint_task = wait_context.get("checkpoint_task")
    if not isinstance(checkpoint_task, asyncio.Task):
        return
    await checkpoint_task


async def _wait_for_hitl_decision(
    *,
    registry: Any,
    resume_token: str,
    streaming_enabled: bool,
    hitl_timeout_seconds: float | None,
    decision_holder: dict[str, Any],
) -> AsyncGenerator[str, None]:
    """HITL 사용자 결정을 기다리면서 heartbeat를 전송합니다."""
    wait_task = asyncio.create_task(
        registry.wait_for_decision(resume_token, timeout=hitl_timeout_seconds),
        name=f"recursion-hitl-decision:{resume_token}",
    )

    try:
        while not wait_task.done():
            done, _pending = await asyncio.wait([wait_task], timeout=5.0)
            if wait_task in done:
                break

            if streaming_enabled:
                yield safe_json_dumps(
                    {
                        "event": EventType.HEARTBEAT.value,
                        "data": {
                            "timestamp": time.time(),
                            "status": "waiting_for_approval",
                            "resume_token": resume_token,
                        },
                    }
                )

        decision_holder["decision"] = await wait_task
    finally:
        if not wait_task.done():
            await _cancel_and_drain_task(wait_task)


async def run_external_approval_wait(
    *,
    context: dict[str, Any],
    recursion_state: Any,
    session_id_str: str | None,
    user_id_str: str | None,
    ai_instance_id_str: str | None,
    execution_id_str: str | None,
    turn_id_str: str | None,
    unit_of_work: Any | None,
    processor_config: dict[str, Any],
    step: int,
    iteration: int,
    emit: Any,
    hitl_timeout_seconds: float | None = None,
) -> Any | None:
    """Owner approval wait for an approval that did not come from a KAIT tool call.

    An external harness (Codex app-server) asks the host to approve its own
    built-in actions. The Owner sees the ordinary approval card and resolves it
    through the same durable path as a KAIT tool approval: the wait is admitted
    against the execution's durable transition, the pending capability is
    registered in the HITL registry and the decision is published to the live
    waiter. Returns the ``HITLDecision``, or ``None`` when the wait could not be
    admitted or timed out — callers must then fail closed.
    """
    session_binding = _normalize_uuid_binding(session_id_str)
    execution_binding = _normalize_uuid_binding(execution_id_str)
    user_binding = _normalize_uuid_binding(user_id_str)
    ai_instance_binding = _normalize_uuid_binding(ai_instance_id_str)
    turn_binding = _normalize_required_identity(turn_id_str, label="turn_id")
    if not all((session_binding, execution_binding, user_binding, ai_instance_binding)):
        raise RuntimeError(
            "external approval wait admission requires owner/session/execution/AI UUID bindings"
        )
    if hitl_timeout_seconds is None:
        hitl_timeout_seconds = _resolve_hitl_timeout_seconds(processor_config)

    receipt = await _commit_and_validate_hitl_wait_admission(
        unit_of_work=unit_of_work,
        context=context,
        recursion_state=recursion_state,
        messages=[],
        execution_id=execution_binding,
        session_id=session_binding,
        user_id=user_binding,
        ai_instance_id=ai_instance_binding,
        turn_id=turn_binding,
        step=step,
        iteration=iteration,
    )
    registry = get_hitl_registry()
    wait_context: dict[str, Any] = {
        _HITL_WAIT_RECEIPT_FIELD: transition_receipt_to_dict(receipt),
    }
    checkpoint_tasks: set[asyncio.Task[Any]] = set()
    try:
        async for event in _prepare_hitl_wait(
            registry=registry,
            context=context,
            recursion_state=recursion_state,
            checkpoint_writer=None,
            user_id_str=user_binding,
            session_binding=session_binding,
            execution_binding=execution_binding,
            step=step,
            iteration=iteration,
            streaming_enabled=True,
            hitl_timeout_seconds=hitl_timeout_seconds,
            wait_context=wait_context,
            checkpoint_tasks=checkpoint_tasks,
        ):
            await emit(json.loads(event) if isinstance(event, str) else event)

        resume_token = wait_context.get("resume_token")
        if not resume_token:
            return None
        decision_holder: dict[str, Any] = {}
        async for heartbeat in _wait_for_hitl_decision(
            registry=registry,
            resume_token=resume_token,
            streaming_enabled=True,
            hitl_timeout_seconds=hitl_timeout_seconds,
            decision_holder=decision_holder,
        ):
            await emit(json.loads(heartbeat) if isinstance(heartbeat, str) else heartbeat)
        return decision_holder.get("decision")
    finally:
        await _settle_parent_owned_tasks(checkpoint_tasks, cancel_pending=False)


def _resolve_hitl_execute_calls(*, tool_calls: list[dict], decision: Any, tool_call_id: str, tool_name: str) -> list[dict]:
    """Resolve exactly the interrupted tool occurrence and fail closed otherwise."""
    expected_tool_call_id = str(tool_call_id or "").strip()
    expected_tool_name = str(tool_name or "").strip()
    matches: list[dict[str, Any]] = []

    for raw_call in tool_calls:
        if not isinstance(raw_call, Mapping):
            continue
        candidate_id = str(raw_call.get("id") or raw_call.get("tool_call_id") or "").strip()
        candidate_name = str(raw_call.get("name") or raw_call.get("tool_name") or "").strip()
        if candidate_id == expected_tool_call_id and candidate_name == expected_tool_name:
            matches.append(dict(raw_call))

    if len(matches) != 1:
        raise RuntimeError(
            "HITL approval requires exactly one matching tool occurrence "
            f"for tool_call_id={expected_tool_call_id!r}, tool_name={expected_tool_name!r}; "
            f"found {len(matches)}"
        )

    selected_call = matches[0]
    modified_args = getattr(decision, "modified_args", None) if decision is not None else None
    if not isinstance(modified_args, dict):
        return [selected_call]

    logger.debug("[RecursionMixin] Using modified args for exact tool execution")
    if "args" in selected_call or "tool_args" not in selected_call:
        selected_call["args"] = clone_json_value(modified_args)
    else:
        selected_call["tool_args"] = clone_json_value(modified_args)
    return [selected_call]


async def _deliver_question_resolution(
    *,
    registry: Any,
    tool_handler: Any,
    context: dict[str, Any],
    decision: Any,
    tool_calls: list[dict],
    processor: Any,
    processor_config: dict,
    step: int,
    iteration: int,
    streaming_enabled: bool,
    recursion_state: Any,
    resume_token: str,
    set_waiting_hitl: Any | None = None,
) -> AsyncGenerator[Any, None]:
    """질문 인터럽트의 결과를 도구 결과로 되돌립니다.

    ask 도구를 같은 tool_call_id로 다시 호출하되, 답변은 인자가 아니라 scoped
    tool execution context로 전달한다. 인자를 고쳐 쓰면 저장된 턴이 재생될 때
    이미 끝난 질문을 다시 묻게 된다.
    """
    if decision is None:
        raise RuntimeError("ASK resolution delivery requires an owner answer or explicit dismissal")
    if not decision.approved:
        resolution = {"resolution": RESOLUTION_CANCELLED}
        logger.info("[RecursionMixin] Question dismissed - resuming turn with no selection")
    else:
        resolution = {
            "resolution": RESOLUTION_ANSWERED,
            "answer": getattr(decision, "answer", None),
        }
        logger.info("[RecursionMixin] Question answered - resuming turn with selection")

    question_resolution_event = (
        safe_json_dumps(
            {
                "event": EventType.HITL_APPROVED.value,
                "data": {
                    "tool_name": context["tool_name"],
                    "resume_token": resume_token,
                    "interrupt_type": INTERRUPT_TYPE_QUESTION,
                    "resolution": resolution["resolution"],
                },
            }
        )
        if streaming_enabled
        else None
    )

    claim_id = getattr(decision, "delivery_claim_id", None)
    claim_renewal_task: asyncio.Task[Any] | None = None
    if claim_id:
        renew_claim = getattr(registry, "renew_question_decision_claim", None)
        if not callable(renew_claim):
            raise RuntimeError("ASK question decision claim cannot be renewed")

        from kait_os_main.core.execution.hitl_registry import (
            HITL_QUESTION_DELIVERY_CLAIM_RENEW_INTERVAL,
        )

        # Prove ownership before the first public resolution event. Merely creating
        # a background task does not guarantee that it runs before this generator
        # yields control to the caller.
        if not await renew_claim(resume_token, claim_id):
            raise RuntimeError("ASK question decision delivery claim was lost")

        async def _renew_claim_until_committed() -> None:
            while True:
                await asyncio.sleep(HITL_QUESTION_DELIVERY_CLAIM_RENEW_INTERVAL)
                if not await renew_claim(resume_token, claim_id):
                    raise RuntimeError("ASK question decision delivery claim was lost")

        claim_renewal_task = asyncio.create_task(
            _renew_claim_until_committed(),
            name=f"ask-question-claim-renewal:{resume_token}",
        )

    execution_stream = _execute_approved_hitl(
        tool_handler=tool_handler,
        context=context,
        decision=decision,
        tool_calls=tool_calls,
        processor=processor,
        processor_config=processor_config,
        step=step,
        iteration=iteration,
        streaming_enabled=False,
        recursion_state=recursion_state,
        resume_token=resume_token,
        set_waiting_hitl=set_waiting_hitl,
        ask_resolution=resolution,
    )
    execution_next_task: asyncio.Task[Any] | None = None
    try:
        if question_resolution_event is not None:
            yield question_resolution_event

        while True:
            execution_next_task = asyncio.create_task(
                anext(execution_stream),
                name=f"ask-question-resolution-execution:{resume_token}",
            )
            guarded_tasks = {execution_next_task}
            if claim_renewal_task is not None:
                guarded_tasks.add(claim_renewal_task)
            done, _pending = await asyncio.wait(
                guarded_tasks,
                return_when=asyncio.FIRST_COMPLETED,
            )

            if claim_renewal_task is not None and claim_renewal_task in done:
                # A continuation that no longer owns the answer must stop before a
                # recovered waiter can execute the same ASK resolution concurrently.
                await _cancel_and_settle_execution_task(execution_next_task)
                execution_next_task = None
                await claim_renewal_task
                raise RuntimeError("ASK question decision delivery claim renewal stopped")

            try:
                event = execution_next_task.result()
            except StopAsyncIteration:
                execution_next_task = None
                break
            execution_next_task = None
            yield event
            # The caller must first integrate (and, when configured, checkpoint)
            # the HitlProcessResult. Async-generator suspension keeps claim renewal
            # alive until the caller requests the next item and commits delivery.
            if isinstance(event, HitlProcessResult) and claim_id:
                acknowledge = getattr(registry, "acknowledge_question_decision", None)
                if not callable(acknowledge) or not await acknowledge(resume_token, claim_id):
                    raise RuntimeError(
                        "ASK question decision delivery claim was lost before result commitment"
                    )
                decision.delivery_claim_id = None
                claim_id = None
    finally:
        if execution_next_task is not None:
            await _cancel_and_settle_execution_task(execution_next_task)
        await execution_stream.aclose()
        if claim_renewal_task is not None:
            await _cancel_and_drain_task(claim_renewal_task)


async def _execute_approved_hitl(
    *,
    tool_handler: Any,
    context: dict[str, Any],
    decision: Any,
    tool_calls: list[dict],
    processor: Any,
    processor_config: dict,
    step: int,
    iteration: int,
    streaming_enabled: bool,
    recursion_state: Any,
    resume_token: str,
    set_waiting_hitl: Any | None = None,
    side_effect_fence: Any | None = None,
    ask_resolution: dict[str, Any] | None = None,
) -> AsyncGenerator[Any, None]:
    """HITL 승인 후 도구 재실행을 수행합니다."""
    logger.info("[RecursionMixin] HITL approved - continuing with tool execution")
    from kait_os_main.tools.tool_context import get_tool_execution_context, set_tool_execution_context

    # Streaming consumers may pull the next item in a different task. Capture
    # the execution-owned scope before yielding; ContextVar writes in the first
    # pull are not inherited by later pulls, while generator locals survive.
    previous_tool_context = get_tool_execution_context() or {}
    scoped_tool_context = dict(previous_tool_context) if isinstance(previous_tool_context, dict) else {}
    if streaming_enabled:
        yield safe_json_dumps(build_hitl_approved_event(context["tool_name"], resume_token))

    execute_calls = _resolve_hitl_execute_calls(
        tool_calls=tool_calls,
        decision=decision,
        tool_call_id=context["tool_call_id"],
        tool_name=context["tool_name"],
    )
    from kait_os_main.core.permissions.approval_policy import ApprovalPolicyService
    from kait_os_main.tools.handlers.terminal.shell_semantic_preflight import (
        build_shell_policy_input_fingerprint,
    )
    modified_args = getattr(decision, "modified_args", None) if decision is not None else None
    has_modified_args = isinstance(modified_args, dict)
    approved_fingerprint = None
    if not has_modified_args:
        tool_name = context.get("tool_name")
        tool_args = context.get("tool_args")
        is_exact_action_approval = (
            ask_resolution is None
            and decision is not None
            and bool(getattr(decision, "approved", False))
        )
        if (
            is_exact_action_approval
            and isinstance(tool_name, str)
            and tool_name
            and isinstance(tool_args, dict)
        ):
            exact_fingerprint = ApprovalPolicyService().fingerprint_action(tool_name, tool_args)
            existing_approved_actions = scoped_tool_context.get("approved_actions")
            if isinstance(existing_approved_actions, (list, tuple, set, frozenset)):
                approved_actions = [
                    token
                    for token in existing_approved_actions
                    if isinstance(token, str) and token
                ]
            else:
                approved_actions = []
            if exact_fingerprint not in approved_actions:
                approved_actions.append(exact_fingerprint)
            scoped_tool_context["approved_actions"] = approved_actions

        approved_fingerprint = build_shell_policy_input_fingerprint(
            tool_name,
            tool_args,
        )
    approved_tool_call_id = str(context.get("tool_call_id") or "").strip()
    if ask_resolution is not None and approved_tool_call_id:
        # tool_call_id로 키를 잡아야 한 배치의 두 질문이 서로의 답을 읽지 않는다.
        ask_resolutions = scoped_tool_context.get(ASK_RESOLUTIONS_CONTEXT_KEY)
        ask_resolutions = dict(ask_resolutions) if isinstance(ask_resolutions, dict) else {}
        ask_resolutions[approved_tool_call_id] = ask_resolution
        scoped_tool_context[ASK_RESOLUTIONS_CONTEXT_KEY] = ask_resolutions
    if approved_fingerprint and approved_tool_call_id:
        approved_fingerprints = scoped_tool_context.get("_approved_shell_policy_fingerprints")
        approved_fingerprints = (
            dict(approved_fingerprints) if isinstance(approved_fingerprints, dict) else {}
        )
        approved_fingerprints[approved_tool_call_id] = approved_fingerprint
        scoped_tool_context["_approved_shell_policy_fingerprints"] = approved_fingerprints

    set_tool_execution_context(scoped_tool_context)
    try:
        if callable(side_effect_fence):
            await side_effect_fence()
        if ask_resolution is not None and not has_modified_args and context.get("tool_name") == "ask":
            from kait_os_main.tools.handlers.ask.handler import (
                ASK_COMPLETION_CONTEXT_KEY,
                issue_question_completion,
            )

            completion = issue_question_completion(
                context=scoped_tool_context, tool_call_id=approved_tool_call_id,
                tool_args=context["tool_args"], resolution=ask_resolution,
            )
            if completion is not None:
                scoped_tool_context[ASK_COMPLETION_CONTEXT_KEY] = completion
                set_tool_execution_context(scoped_tool_context)
        from kait_os_main.core.permissions.generation_consent import approved_generation_replay

        with approved_generation_replay(
            context, scoped_tool_context,
            approved=(not has_modified_args and ask_resolution is None
                      and getattr(decision, 'approved', None) is True),
        ):
            new_events = await tool_handler.execute_tool_calls(
                execute_calls,
                processor,
                processor_config,
                step,
                iteration,
                streaming_enabled,
                recursion_id=recursion_state.recursion_id,
                skip_hitl=not has_modified_args,
            )
    finally:
        set_tool_execution_context(previous_tool_context if isinstance(previous_tool_context, dict) else {})
        if callable(set_waiting_hitl):
            set_waiting_hitl(False)
    yield HitlProcessResult(is_terminated=False, new_tool_events=new_events)


def _normalize_uuid_binding(value: str | None) -> str | None:
    """session/execution binding 문자열을 UUID 형식으로 정규화합니다."""
    if not value:
        return None

    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        return None


def _emit_hitl_required_checkpoint(
    *,
    checkpoint_writer: Any | None,
    recursion_state: Any,
    iteration: int,
    step: int,
    context: dict[str, Any],
    resume_token: str,
    timeout_seconds: float | None,
) -> asyncio.Task[Any] | None:
    if checkpoint_writer is None:
        return None

    hitl_info = {
        "tool_name": context.get("tool_name"),
        "tool_call_id": context.get("tool_call_id"),
        "tool_args": context.get("tool_args"),
        "reason": context.get("reason"),
        "risk_level": context.get("risk_level"),
        "resume_token": resume_token,
        "interrupt_type": context.get("interrupt_type") or "approval",
    }
    if timeout_seconds is not None:
        hitl_info["timeout_seconds"] = timeout_seconds
    # 체크포인트에 질문을 적지 않으면 히스토리에서 되살린 카드가 선택지를 잃는다.
    questions = context.get("questions")
    if isinstance(questions, list) and questions:
        hitl_info["questions"] = questions

    checkpoint_timeout_seconds = _resolve_hitl_checkpoint_timeout_seconds(checkpoint_writer)

    async def _write() -> None:
        write_task = asyncio.create_task(
            checkpoint_writer.write_checkpoint(
                phase=RecursionCheckpointPhase.HITL_REQUIRED,
                recursion_state=recursion_state,
                iteration=iteration,
                step=step,
                hitl_info=hitl_info,
                tool_calls=[],
                tool_events=[],
                tool_logs=[],
            ),
            name=f"recursion-hitl-checkpoint-write:{resume_token}",
        )
        try:
            done, _pending = await asyncio.wait(
                {write_task},
                timeout=checkpoint_timeout_seconds,
            )
            if write_task not in done:
                logger.debug(
                    "[Recursion] HITL checkpoint write timed out: timeout=%.3fs",
                    checkpoint_timeout_seconds,
                )
                await _cancel_and_drain_task(write_task)
                return
            await write_task
        except asyncio.CancelledError:
            if not write_task.done():
                await _cancel_and_drain_task(write_task)
            raise
        except Exception as exc:
            logger.debug("[Recursion] HITL checkpoint write skipped: %s", exc)
        finally:
            if not write_task.done():
                await _cancel_and_drain_task(write_task)

    return asyncio.create_task(
        _write(),
        name=f"recursion-hitl-checkpoint:{resume_token}",
    )


__all__ = ["handle_hitl_resume_flow", "execute_hitl_process"]
