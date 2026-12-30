"""
Execution Runner (shared)

목적:
- 비동기 실행(Worker)과 로컬 in-process 실행(Client Local)이 동일한 실행 로직을 공유한다.
- 이벤트 발행은 `publish_event(execution_id, event_dict)` 콜백으로 추상화한다.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import traceback
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
from contextvars import Context, copy_context
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select

from kait_os_main.core.common.events import EventType, normalize_event_envelope
from kait_os_main.core.common.interrupted_policy import (
    classify_interrupted_reason,
    is_backend_lifecycle_reason,
)
from kait_os_main.core.common.observability import emit_execution_trace
from kait_os_main.core.common.payload_sanitizer import sanitize_multimodal_payload
from kait_os_main.core.common.terminal_finality import (
    provider_response_partial_terminal_reason,
)
from kait_os_main.core.execution.browser_auth_wait import (
    BrowserAuthOfferSlot,
    BrowserAuthParkRequested,
    BrowserAuthVerificationRequired,
    browser_auth_offer_slot,
)
from kait_os_main.core.execution.delegation_events import (
    JOURNAL_EVENT_TYPE_WORKER_FACT,
)
from kait_os_main.core.execution.delegation_observability import (
    build_delegate_execution_obs_context,
    emit_delegate_obs,
)
from kait_os_main.core.execution.park_wait import (
    ParkOfferSlot,
    ParkVerificationRequired,
    ParkWaitRequested,
    park_offer_slot,
)
from kait_os_main.core.orchestration.graph.execution.context_keys import (
    MESSENGER_DELIVERY_PIPELINE_KEY,
    REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY,
)
from kait_os_main.schemas.execution import ExecutionProgressUpdate
from kait_os_main.services.events.event_types import EventEnvelope, is_canonical_idle_terminal_event, is_terminal_event
from kait_os_main.services.execution import (
    result_diagnostics,
    runner_runtime_cleanup,
    runner_signal_watch,
    worker_fact_publication,
)
from kait_os_main.services.execution import terminalization as execution_terminalization
from kait_os_main.services.execution.delegation_state_events import (
    is_delegation_execution_input,
    publish_delegation_session_event,
)
from kait_os_main.services.execution.durable_transition_barrier import DurableTransitionVerificationRequired
from kait_os_main.services.execution.execution_input_metadata import extract_execution_turn_id
from kait_os_main.services.execution.generic_pre_dispatch_continuation import (
    extract_generic_pre_dispatch_candidate_marker,
    materialize_generic_pre_dispatch_continuation_in_transaction,
)
from kait_os_main.services.execution.goal_automatic_work_admission import (
    reject_claimed_goal_automatic_work_if_unauthorized,
)
from kait_os_main.services.execution.journal_writer import (
    append_execution_event,
    append_execution_event_isolated,
)
from kait_os_main.services.execution.liveness_policy import (
    RUNNER_HEARTBEAT_INTERVAL_SECONDS,
    RUNNER_LEASE_TTL_SECONDS,
)
from kait_os_main.services.execution.managed_restart_transition_barrier import (
    commit_managed_restart_ack,
    managed_restart_request_from_binding,
    recover_managed_restart_preservation_receipt,
)
from kait_os_main.services.execution.pipeline_interrupted_contract import (
    build_pipeline_interrupted_payload,
)
from kait_os_main.services.execution.process_identity import (
    ExecutionProcessIdentity,
    bind_execution_process_identity,
    reset_execution_process_identity,
)
from kait_os_main.services.execution.session_runnable_slot import (
    SessionRunnableSlotReceipt,
    bind_session_runnable_slot_receipt,
    inspect_session_runnable_admission,
    match_bound_session_runnable_slot_receipt,
    release_session_runnable_slot,
    reset_session_runnable_slot_receipt,
)
from kait_os_main.services.execution.session_runtime_state_events import (
    publish_session_runtime_state_event_snapshot,
)
from kait_os_main.services.execution.state_transition_mutator import (
    mark_completed_state,
    mark_pipeline_interrupted_state,
    mark_status_update_state,
)
from kait_os_main.services.execution.status_transition_service import (
    append_completed_transition_journal_events,
    append_pipeline_interrupted_transition_journal_events,
    append_start_transition_journal_events,
    append_status_transition_journal_events,
    build_terminalized_lease_identity,
)
from kait_os_main.services.execution.terminal_event_factory import build_failure_terminal_events
from kait_os_main.utils.logger import (
    bind_log_correlation_context,
    mask_identifier,
    reset_log_correlation_context,
)
from kait_os_main.utils.sse_helper import sse
from kait_os_main.utils.text_coercion import coerce_optional_text
from kait_os_main.utils.text_truncation import contains_omitted_chars_preview_marker


def _create_stream_next_event_task(stream_iterator, *, stream_context: Context):
    """Advance in one isolated stream context, not a fresh copy per event.

    Each yielded event returns to the runner task. ContextVar writes made inside
    a child task never flow back to that parent. Reusing the stream's Context
    preserves frozen tool/registry/owner state without leaking across executions.
    Only one next-event task may be outstanding for this iterator.
    """
    return asyncio.create_task(stream_iterator.__anext__(), context=stream_context)


logger = logging.getLogger(__name__)

_BOOTSTRAP_PREPARING_PROCESSOR_NAME = "Preparing execution"
_BOOTSTRAP_PREPARING_NODE_ID = "__bootstrap_preparing_execution__"
_HIGH_VOLUME_PUBLISHED_EVENT_TYPES = frozenset(
    {
        "llm_token",
        "intermediate_token",
        "content_chunk",
        "final_chunk",
        "tool_call_partial",
        "thinking",
    }
)


PublishEvent = Callable[[str, EventEnvelope], Awaitable[None]]

EnqueueExecution = Callable[[str], Awaitable[None]]


class ExecutionLeaseLostError(RuntimeError):
    """Raised when this runner can no longer prove exact execution lease ownership."""


# Reason recorded when a turn is ended because its lease could not be renewed in
# time (DB/event-loop stall) while nobody else ever took it over.
EXECUTION_LEASE_RENEWAL_UNPROVEN_REASON = "execution_lease_renewal_unproven"


class ExecutionLeaseRenewalUnprovenError(ExecutionLeaseLostError):
    """The renewal budget ran out, but no takeover was ever observed.

    This is NOT a proven loss: the row may still be ours. The runner must try to
    re-establish the lease and end the turn truthfully instead of walking away
    and leaving it RUNNING with no owner (the 2026-09-09 10:24 zombie cluster).
    """


def _clear_execution_lease_fields(state: Any) -> None:
    state.lease_owner = None
    state.process_generation = None
    state.lease_expires_at = None


async def _release_session_runnable_slot_for_state(
    *,
    db: Any,
    state: Any,
    process_identity: ExecutionProcessIdentity | None,
    explicit_receipt: SessionRunnableSlotReceipt | None = None,
) -> None:
    session_id = getattr(state, "session_id", None)
    if session_id is None:
        return
    if process_identity is None:
        raise ExecutionLeaseLostError(
            "session-bound execution terminalization requires a trusted runner identity"
        )

    receipt = explicit_receipt or match_bound_session_runnable_slot_receipt(
        user_id=getattr(state, "user_id", None),
        session_id=session_id,
        ai_instance_id=getattr(state, "ai_instance_id", None),
        execution_id=getattr(state, "execution_id", None),
        lease_owner=process_identity.lease_owner,
        process_generation=process_identity.process_generation,
    )
    if receipt is None:
        raise ExecutionLeaseLostError(
            "session runnable-slot epoch receipt is missing or belongs to another owner"
        )
    released = await release_session_runnable_slot(
        db,
        user_id=receipt.user_id,
        session_id=receipt.session_id,
        ai_instance_id=receipt.ai_instance_id,
        execution_id=receipt.execution_id,
        lease_owner=receipt.lease_owner,
        process_generation=receipt.process_generation,
        owner_epoch=receipt.owner_epoch,
    )
    if not released:
        raise ExecutionLeaseLostError(
            f"session runnable-slot epoch {receipt.owner_epoch} is no longer owned"
        )


async def _settle_unproven_lease_loss(
    execution_id: str,
    *,
    process_identity: ExecutionProcessIdentity,
    publish_event: Any,
    lease_lost: ExecutionLeaseLostError,
    cancel_signal: Mapping[str, Any] | None = None,
) -> str | None:
    """End a turn whose lease renewal stalled but was never taken over.

    Returns the interruption reason when an INTERRUPTED terminal is durably
    committed, else None (the row is left to its current owner or to periodic
    recovery - a stale runner never overwrites anyone).

    One self-healing renewal decides: it succeeds only while the row is still
    RUNNING under exactly this owner and generation and no recovery owner has
    claimed it. Authority order:

    * a managed-restart request observed with the stall: no write here; the
      restart/recovery owners decide;
    * an explicit cancel observed with the stall, or the authenticated owner's
      durable stop intent found under the re-established lease: persisted as an
      explicit (never auto-resumed) stop - the intent itself was made durable
      by its producer (execution_cancel_request), not by this runner;
    * otherwise: persisted with the resumable backend reason.

    Commit boundary: the terminal commits before its post-commit notifications.
    A failure or timeout after that commit is not "nothing written" - the row
    is re-read (up to 5s more) and a committed terminal is reported as settled.
    The bound is one lease TTL plus that re-read, and only for
    cancellation-cooperative awaits: an exit, not a hard real-time guarantee
    and not liveness by itself.
    """
    explicit = bool(cancel_signal)
    if explicit and str(cancel_signal.get("kind") or "") == "managed_restart_request":
        return None
    reason = (
        str(cancel_signal.get("reason") or "cancelled")
        if explicit
        else EXECUTION_LEASE_RENEWAL_UNPROVEN_REASON
    )
    try:
        async with asyncio.timeout(max(1.0, float(RUNNER_LEASE_TTL_SECONDS))):
            return await _attempt_unproven_lease_settlement(
                execution_id,
                process_identity=process_identity,
                publish_event=publish_event,
                lease_lost=lease_lost,
                reason=reason,
                cancel_signal=cancel_signal if explicit else None,
            )
    except TimeoutError:
        logger.warning(
            "[ExecutionRunner] Lease settlement timed out: %s",
            mask_identifier(execution_id),
        )
        emit_execution_trace(
            "execution_runner.lease_renewal_unproven_settlement_timeout",
            status="warning",
            execution_id=execution_id,
            lease_owner=process_identity.lease_owner,
        )
        return await _committed_interruption_reason(execution_id)


async def _committed_interruption_reason(execution_id: str) -> str | None:
    """Bounded re-read (up to 5s): the reason of a committed INTERRUPTED row, else None."""
    from kait_os_main.crud.execution import crud_execution_state
    from kait_os_main.db_models.database import AsyncSessionLocal
    from kait_os_main.db_models.execution_state import ExecutionStatus

    try:
        async with asyncio.timeout(5.0):
            async with AsyncSessionLocal() as db:
                state = await crud_execution_state.get_execution_state(db, UUID(execution_id))
    except Exception:
        return None
    if state is None or str(getattr(state, "status", "") or "").lower() != ExecutionStatus.INTERRUPTED:
        return None
    error_info = getattr(state, "error_info", None)
    reason = str(error_info.get("reason") or "") if isinstance(error_info, dict) else ""
    return reason or ExecutionStatus.INTERRUPTED


async def _durable_stop_signal(execution_id: str) -> dict[str, Any] | None:
    """The authenticated owner's accepted stop, read while this runner holds the lease."""
    from kait_os_main.db_models.database import AsyncSessionLocal
    from kait_os_main.services.execution.execution_cancel_request import load_explicit_stop_intent

    async with AsyncSessionLocal() as db:
        intent = await load_explicit_stop_intent(db, execution_id=UUID(execution_id))
    if intent is None:
        return None
    return {
        "reason": str(intent.get("reason") or "cancelled").strip().lower(),
        "message": intent.get("message"),
        "kind": "explicit_stop_intent",
    }


async def _attempt_unproven_lease_settlement(
    execution_id: str,
    *,
    process_identity: ExecutionProcessIdentity,
    publish_event: Any,
    lease_lost: ExecutionLeaseLostError,
    reason: str,
    cancel_signal: Mapping[str, Any] | None,
) -> str | None:
    from kait_os_main.db_models.execution_state import ExecutionStatus

    explicit = cancel_signal is not None
    try:
        still_owned = await _renew_execution_lease(
            execution_id,
            process_identity=process_identity,
        )
    except ExecutionLeaseLostError:
        return None
    except Exception as exc:
        logger.warning(
            "[ExecutionRunner] Lease still unprovable after renewal stall: %s error=%s",
            mask_identifier(execution_id),
            exc,
        )
        return None
    if not still_owned:
        return None
    if not explicit:
        # Read under our re-established lease: a stop the owner accepted after
        # the heartbeat branch already ran still decides how this turn ends.
        try:
            durable_signal = await _durable_stop_signal(execution_id)
        except Exception:
            durable_signal = None
        if durable_signal is not None:
            cancel_signal = durable_signal
            explicit = True
            reason = str(durable_signal["reason"])
    if explicit:
        error_info = {
            "reason": reason,
            "reason_category": classify_interrupted_reason(reason),
            "message": str(cancel_signal.get("message") or reason),
            "source": "cancel_requested",
            "explicit_user_action": True,
            "lease_renewal_error": str(lease_lost)[:300],
        }
    else:
        error_info = {
            "reason": reason,
            "reason_category": classify_interrupted_reason(reason),
            "message": (
                "The runner could not renew its lease in time (a stall, not a "
                "user cancel); the turn was ended here and can be continued."
            ),
            "source": reason,
            "explicit_user_action": False,
            "recoverable": True,
            "lease_renewal_error": str(lease_lost)[:300],
        }
    try:
        await update_execution_status(
            execution_id,
            ExecutionStatus.INTERRUPTED,
            publish_event,
            error_info=error_info,
            process_identity=process_identity,
        )
    except ExecutionLeaseLostError:
        return None
    except Exception as exc:
        # Either the commit itself failed (nothing written) or a post-commit
        # notification failed (terminal already durable). The row decides.
        logger.warning(
            "[ExecutionRunner] Lease settlement raised after/around persistence: %s error=%s",
            mask_identifier(execution_id),
            exc,
        )
        return await _committed_interruption_reason(execution_id)
    emit_execution_trace(
        "execution_runner.lease_renewal_unproven_settled",
        status="interrupted",
        execution_id=execution_id,
        lease_owner=process_identity.lease_owner,
        process_generation=process_identity.process_generation,
        explicit_user_action=explicit,
    )
    # The locked terminal owner may have replaced this reason with a stop the
    # cancel owner accepted after our read; report what was committed.
    return await _committed_interruption_reason(execution_id) or reason


def _build_execution_lease_lost_result(
    *,
    execution_id: str,
    process_identity: ExecutionProcessIdentity,
    lease_lost: ExecutionLeaseLostError,
    event_count: int,
) -> dict[str, Any]:
    logger.warning(
        "[ExecutionRunner] Lease lost; runner fenced without terminal overwrite: %s owner=%s error=%s",
        mask_identifier(execution_id),
        process_identity.lease_owner,
        lease_lost,
    )
    emit_execution_trace(
        "execution_runner.lease_lost",
        status="warning",
        execution_id=execution_id,
        lease_owner=process_identity.lease_owner,
        process_generation=process_identity.process_generation,
        error_message=str(lease_lost),
    )
    return {
        "execution_id": execution_id,
        "status": "lease_lost",
        "events_count": event_count,
        "error": str(lease_lost),
    }


def _normalize_trace_text(value: Any) -> str | None:
    if value is None:
        return None
    normalized = str(value).strip()
    return normalized or None


def _normalize_status_text(value: Any) -> str:
    return str(value or "").strip().lower()


def _is_terminal_execution_status(value: Any) -> bool:
    return _normalize_status_text(value) in {"completed", "failed", "timeout", "interrupted"}




def _is_terminal_but_incomplete_payload(event_data: Any) -> bool:
    """Did this interrupted terminal end the turn with a partial answer?

    Two canonical statements count: the provider-level partial terminal status
    (``incomplete``) and the subagent worker's own partial marker. Both mean the
    turn is over and is NOT a completion, so a trailing end marker for the same
    turn must not overwrite it.
    """
    if not isinstance(event_data, dict):
        return False
    metadata = event_data.get("metadata")
    metadata = metadata if isinstance(metadata, dict) else {}
    if metadata.get("subagent_worker_partial") is True:
        return True
    for source in (event_data, metadata):
        status = source.get("response_status")
        if isinstance(status, str) and provider_response_partial_terminal_reason(status):
            return True
    return False


def _extract_terminal_authoritative_final_output(data: Any, current: Any = None) -> Any:
    """Resolve terminal final output without promoting volatile read models."""

    if not isinstance(data, dict):
        return current
    final_response = data.get("final_response")
    if final_response not in (None, "", []) and not contains_omitted_chars_preview_marker(final_response):
        return final_response
    return current


def _compute_execution_duration_ms(state: Any) -> int | None:
    started_at = getattr(state, "started_at", None)
    if started_at is None:
        return None
    completed_at = getattr(state, "completed_at", None) or datetime.now(UTC)
    try:
        return max(0, int((completed_at - started_at).total_seconds() * 1000))
    except Exception:
        return None


def _log_stop_outcome(
    *, state: Any, execution_id: str, turn_id: str | None,
    receipt: dict[str, Any] | None,
) -> None:
    from kait_os_main.db_models.execution_state import ExecutionStatus
    from kait_os_main.services.execution.execution_cancel_request import EXPLICIT_STOP_ERROR_SOURCE
    from kait_os_main.services.execution.runtime_continuity import RUNTIME_CONTINUITY_CHECKPOINT_EVENT

    if state is None or state.status != ExecutionStatus.INTERRUPTED:
        return
    info = state.error_info if isinstance(state.error_info, dict) else {}
    reason = coerce_optional_text(info.get("reason"))
    if info.get("source") == EXPLICIT_STOP_ERROR_SOURCE:
        actor = info.get("stop_actor")
        actor_kind = actor.get("kind") if isinstance(actor, dict) else None
        source = actor_kind if actor_kind in ("owner", "resident_ai") else "explicit_stop"
    elif is_backend_lifecycle_reason(reason):
        source = "system"
    elif reason in {"system_cancelled", "cancelled", "canceled"} or info.get("source") in {
        "cancel_requested", "asyncio_cancelled_error",
    }:
        logger.warning(
            "[ExecutionRunner] Unexpected interruption execution=%s reason=%s",
            mask_identifier(execution_id), reason or "unknown",
        )
        return
    else:
        return

    checkpoint = (receipt or {}).get("durable_checkpoint_event")
    payload = (receipt or {}).get("durable_checkpoint_payload")
    data = payload.get("data") if isinstance(payload, dict) else None
    preservation = (receipt or {}).get("stop_preservation")
    if (
        isinstance(checkpoint, dict)
        and checkpoint.get("event_type") == RUNTIME_CONTINUITY_CHECKPOINT_EVENT
        and checkpoint.get("execution_id") == execution_id
        and turn_id and checkpoint.get("turn_id") == turn_id
        and checkpoint.get("journal_id")
        and isinstance(data, dict) and data.get("reason") == reason
        and (
            (preservation == "progress_saved" and checkpoint.get("message_id"))
            or (preservation == "no_progress_to_save" and not checkpoint.get("message_id"))
        )
    ):
        logger.info(
            "[ExecutionRunner] Normal stop execution=%s source=%s reason=%s preservation=%s",
            mask_identifier(execution_id), source, reason, preservation,
        )
    else:
        logger.warning(
            "[ExecutionRunner] Stop preservation unverified execution=%s source=%s reason=%s",
            mask_identifier(execution_id), source, reason,
        )
def _log_execution_summary(
    *,
    state: Any,
    execution_id: str,
    status: str,
    event_count: int,
    tool_call_count: int,
    tool_result_count: int,
    tool_error_count: int,
    high_volume_event_counts: Mapping[str, int] | None = None,
    indexing_error: dict[str, Any] | None = None,
    interrupt_reason: str | None = None,
) -> None:
    duration_ms = _compute_execution_duration_ms(state) if state is not None else None
    logger.info(
        "[ExecutionRunner] summary execution=%s session=%s ai=%s status=%s duration_ms=%s events=%s tool_calls=%s tool_results=%s tool_errors=%s interrupted=%s indexing_error=%s",
        mask_identifier(execution_id),
        mask_identifier(getattr(state, "session_id", None)),
        mask_identifier(getattr(state, "ai_instance_id", None)),
        status,
        duration_ms,
        event_count,
        tool_call_count,
        tool_result_count,
        tool_error_count,
        bool(interrupt_reason),
        bool(indexing_error),
    )
    emit_execution_trace(
        "execution_runner.summary",
        status=status,
        execution_id=execution_id,
        session_id=str(getattr(state, "session_id", "") or "") or None,
        ai_instance_id=str(getattr(state, "ai_instance_id", "") or "") or None,
        user_id=str(getattr(state, "user_id", "") or "") or None,
        duration_ms=duration_ms,
        event_count=event_count,
        tool_call_count=tool_call_count,
        tool_result_count=tool_result_count,
        tool_error_count=tool_error_count,
        high_volume_event_counts=dict(sorted((high_volume_event_counts or {}).items())) or None,
        interrupt_reason=interrupt_reason,
        indexing_error=bool(indexing_error),
    )


def _summarize_event_for_execution_trace(payload: EventEnvelope) -> dict[str, Any]:
    data = payload.get("data") if isinstance(payload, dict) else None
    data_dict = data if isinstance(data, dict) else {}
    stream_error = None
    metadata = data_dict.get("metadata")
    if isinstance(metadata, dict) and isinstance(metadata.get("stream_error"), dict):
        stream_error = metadata.get("stream_error")
    return {
        "event_type": payload.get("event") if isinstance(payload, dict) else None,
        "data_keys": sorted(data_dict.keys()) if data_dict else None,
        "event_execution_id": data_dict.get("execution_id"),
        "node_id": data_dict.get("node_id"),
        "processor_name": data_dict.get("processor_name") or data_dict.get("name"),
        "step": data_dict.get("step") or data_dict.get("current_step"),
        "status_value": data_dict.get("status"),
        "tool_name": data_dict.get("tool_name") or data_dict.get("name"),
        "tool_call_id": data_dict.get("tool_call_id") or data_dict.get("id"),
        "final_response_present": data_dict.get("final_response") not in (None, "", []),
        "stream_error_present": isinstance(stream_error, dict),
        "openai_response_id": (stream_error or {}).get("openai_response_id") if isinstance(stream_error, dict) else None,
        "response_status": (stream_error or {}).get("response_status") if isinstance(stream_error, dict) else None,
    }


def _emit_published_event_trace(
    *,
    target_execution_id: str,
    payload: EventEnvelope,
    high_volume_event_counts: dict[str, int],
) -> bool:
    event_type = str(payload.get("event") or "") if isinstance(payload, dict) else ""
    if event_type in _HIGH_VOLUME_PUBLISHED_EVENT_TYPES:
        high_volume_event_counts[event_type] = high_volume_event_counts.get(event_type, 0) + 1
        return False

    trace_summary = _summarize_event_for_execution_trace(payload)
    emit_execution_trace(
        "execution_runner.event_published",
        execution_id=target_execution_id,
        **trace_summary,
    )
    return True


async def _append_execution_journal_event(
    *,
    execution_id: str,
    event_type: str,
    source: str,
    session_id: Any = None,
    ai_instance_id: Any = None,
    user_id: Any = None,
    turn_id: str | None = None,
    data: dict[str, Any] | None = None,
    idempotency_key: str | None = None,
) -> None:
    await append_execution_event_isolated(
        execution_id=execution_id,
        event_type=event_type,
        data=copy.deepcopy(data) if isinstance(data, dict) else None,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        user_id=user_id,
        turn_id=turn_id,
        source=source,
        idempotency_key=idempotency_key,
    )


def _build_transactional_journal_append(db: Any):
    async def _append(
        *,
        execution_id: str,
        event_type: str,
        source: str,
        session_id: Any = None,
        ai_instance_id: Any = None,
        user_id: Any = None,
        turn_id: str | None = None,
        data: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> None:
        await append_execution_event(
            db,
            execution_id=execution_id,
            event_type=event_type,
            data=copy.deepcopy(data) if isinstance(data, dict) else None,
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            user_id=user_id,
            turn_id=turn_id,
            source=source,
            idempotency_key=idempotency_key,
        )

    return _append


async def _require_exact_personal_execution_scope_binding(
    db: Any,
    *,
    state: Any,
) -> None:
    """Reject corrupted personal scope identity before session-scope locking."""

    input_data = getattr(state, "input_data", None)
    if isinstance(input_data, dict) and _normalize_trace_text(input_data.get("world_session_id")):
        return
    session_id = getattr(state, "session_id", None)
    if session_id is None:
        return

    from kait_os_main.db_models.chat_session import ChatSession

    binding_result = await db.execute(
        select(ChatSession.session_id)
        .where(
            ChatSession.session_id == session_id,
            ChatSession.user_id == getattr(state, "user_id", None),
            ChatSession.ai_instance_id == getattr(state, "ai_instance_id", None),
        )
        .limit(1)
    )
    if binding_result.scalar_one_or_none() is None:
        raise ValueError(
            "Personal execution completion requires exact ChatSession user/AI/session binding"
        )


async def _lock_execution_for_runner_mutation(
    db: Any,
    *,
    execution_id: str,
    process_identity: ExecutionProcessIdentity | None,
):
    from sqlalchemy.ext.asyncio import AsyncSession

    from kait_os_main.db_models.execution_state import ExecutionState, ExecutionStatus
    from kait_os_main.services.execution import execution_lease

    execution_uuid = UUID(execution_id)
    observed_scope: tuple[UUID, UUID, UUID] | None = None
    locked_parent_snapshot_session_id: UUID | None = None
    if isinstance(db, AsyncSession):
        from kait_os_main.services.execution.parent_session_snapshot_lifecycle import (
            lock_execution_mutation_scopes,
        )

        # Shared lock-order owner (Parent snapshot scope -> worker scope); the
        # sync wait-timeout delivery promotion serializes on the same order.
        scope_lock = await lock_execution_mutation_scopes(
            db,
            execution_id=execution_uuid,
            purpose="terminal mutation",
        )
        if scope_lock is None:
            return None
        observed_scope = scope_lock.worker_scope
        locked_parent_snapshot_session_id = scope_lock.parent_snapshot_session_id

    if process_identity is not None:
        state = await execution_lease.lock_execution_state_for_owned_lease(
            db,
            execution_id=execution_uuid,
            lease_owner=process_identity.lease_owner,
            process_generation=process_identity.process_generation,
        )
    else:
        result = await db.execute(
            select(ExecutionState)
            .where(
                ExecutionState.execution_id == execution_uuid,
                ExecutionState.status == ExecutionStatus.RUNNING,
                ExecutionState.lease_owner.is_(None),
                ExecutionState.process_generation.is_(None),
                ExecutionState.lease_expires_at.is_(None),
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        state = result.scalar_one_or_none()

    if state is not None and observed_scope is not None:
        locked_scope = (
            UUID(str(getattr(state, "user_id", ""))),
            UUID(str(getattr(state, "session_id", ""))),
            UUID(str(getattr(state, "ai_instance_id", ""))),
        )
        if locked_scope != observed_scope:
            raise RuntimeError("execution scope changed while acquiring terminal mutation locks")
        locked_locator = getattr(state, "parent_snapshot_session_id", None)
        normalized_locked_locator = (
            UUID(str(locked_locator)) if locked_locator is not None else None
        )
        if normalized_locked_locator != locked_parent_snapshot_session_id:
            raise RuntimeError(
                "execution Parent snapshot locator changed while acquiring terminal mutation locks"
            )
        setattr(
            state,
            "_runner_parent_snapshot_scope_locked_session_id",
            locked_parent_snapshot_session_id,
        )
    return state


def _build_bootstrap_preparing_processor_start_event(
    *,
    execution_id: str,
    ai_instance_id: Any = None,
    session_id: Any = None,
    source: str,
) -> EventEnvelope:
    data: dict[str, Any] = {
        "execution_id": execution_id,
        "processor_name": _BOOTSTRAP_PREPARING_PROCESSOR_NAME,
        "processor_type": "system",
        "node_id": _BOOTSTRAP_PREPARING_NODE_ID,
        "step": 0,
        "bootstrap": True,
        "source": source,
    }
    if ai_instance_id not in (None, ""):
        data["ai_instance_id"] = str(ai_instance_id)
    if session_id not in (None, ""):
        data["session_id"] = str(session_id)
    return {
        "event": EventType.PROCESSOR_START.value,
        "data": data,
    }































async def ensure_context_builder_initialized() -> None:
    from kait_os_main.core.context.provider import (
        ensure_context_builder_initialized as _ensure_context_builder_initialized,
    )
    from kait_os_main.db_models.database import AsyncSessionLocal

    await _ensure_context_builder_initialized(
        AsyncSessionLocal,
        log=logger,
    )


async def _enqueue_execution_indexing(
    execution_id: str,
    *,
    stage: str,
) -> dict[str, Any] | None:
    try:
        from kait_os_main.core.memory import enqueue_execution_indexing

        await enqueue_execution_indexing(UUID(execution_id))
        return None
    except Exception as exc:
        logger.warning(
            "[ExecutionRunner] enqueue_execution_indexing failed (%s): %s",
            stage,
            exc,
        )
        return {"stage": stage, "error": str(exc), "type": type(exc).__name__}


def _extract_progress_fields(event: dict[str, Any]) -> ExecutionProgressUpdate | None:
    if not isinstance(event, dict):
        return None

    data = event.get("data", {}) or {}
    event_type = event.get("event")

    node_id = data.get("node_id")
    step = data.get("step")
    if step is None:
        step = data.get("current_step")
    total_steps = data.get("total_steps")
    if total_steps is None:
        total_steps = data.get("new_total_steps")

    if event_type == EventType.PIPELINE_START.value and data.get("total_steps") is not None:
        total_steps = data.get("total_steps")

    if event_type == EventType.CONDITIONAL_BRANCH.value and data.get("current_step") is not None:
        step = data.get("current_step")

    if node_id is None and step is None and total_steps is None:
        return None

    return ExecutionProgressUpdate(
        current_node_id=node_id,
        current_step=step,
        total_steps=total_steps,
    )


def _changed_progress_fields(
    update: ExecutionProgressUpdate,
    persisted: dict[str, Any],
) -> ExecutionProgressUpdate | None:
    """Project only progress values that actually changed in this execution."""
    changed: ExecutionProgressUpdate = {}
    for key in ("current_node_id", "current_step", "total_steps"):
        value = update.get(key)
        if value is not None and persisted.get(key) != value:
            changed[key] = value  # type: ignore[literal-required]
    return changed or None


async def _update_progress(
    execution_id: str,
    *,
    current_node_id: str | None = None,
    current_step: int | None = None,
    total_steps: int | None = None,
) -> bool:
    if current_node_id is None and current_step is None and total_steps is None:
        return False

    import kait_os_main.db_models  # noqa: F401
    from kait_os_main.crud.execution import crud_execution_state
    from kait_os_main.db_models.database import AsyncSessionLocal

    try:
        try:
            session_scope = AsyncSessionLocal(purpose="execution.progress")
        except TypeError as exc:
            if "argument" not in str(exc) and "purpose" not in str(exc):
                raise
            session_scope = AsyncSessionLocal()
        async with session_scope as db:
            updated = await crud_execution_state.update_execution_progress(
                db,
                UUID(execution_id),
                current_node_id=current_node_id,
                current_step=current_step,
                total_steps=total_steps,
                refresh_after_commit=False,
            )
            return updated is not None
    except Exception as exc:
        # Progress updates are live/read-model bookkeeping. A transient DB timeout here
        # must not convert an otherwise recoverable/terminal stream into a hard
        # execution failure; terminal state persistence is handled by the explicit
        # status-transition paths below.
        logger.warning(
            "[ExecutionRunner] Progress update skipped for %s: %s: %s",
            execution_id,
            type(exc).__name__,
            exc,
        )
        emit_execution_trace(
            "execution_runner.progress_update_failed",
            status="warning",
            execution_id=execution_id,
            error_type=type(exc).__name__,
            error_message=str(exc),
        )
        return False


async def _renew_execution_lease(
    execution_id: str,
    *,
    process_identity: ExecutionProcessIdentity,
) -> bool:
    """Renew the owned lease.

    Returns True when renewed, False when the execution row is gone or
    terminal (heartbeat should end quietly), and raises
    ``ExecutionLeaseLostError`` only on a proven takeover of a still-live row.
    """
    import kait_os_main.db_models  # noqa: F401
    from kait_os_main.crud.execution import crud_execution_state
    from kait_os_main.db_models.database import AsyncSessionLocal
    from kait_os_main.db_models.execution_state import ExecutionStatus
    from kait_os_main.services.execution import execution_lease

    async with AsyncSessionLocal() as db:
        renewed = await execution_lease.renew_execution_lease(
            db,
            execution_id=UUID(execution_id),
            lease_owner=process_identity.lease_owner,
            process_generation=process_identity.process_generation,
            lease_ttl_seconds=RUNNER_LEASE_TTL_SECONDS,
        )
        if renewed:
            await db.commit()
            return True

        # Renewal proves nothing by itself: a row that reached a terminal
        # status through our own completion path also stops renewing. Only a
        # row that is still RUNNING under someone else's authority is a real
        # loss; a terminal row means the heartbeat's job is simply over.
        state = await crud_execution_state.get_execution_state(db, UUID(execution_id))
        status = str(getattr(state, "status", "") or "").lower() if state is not None else ""
        if state is None or status not in (ExecutionStatus.PENDING, ExecutionStatus.RUNNING):
            return False

        raise ExecutionLeaseLostError(
            f"execution lease is no longer owned by {process_identity.lease_owner}"
        )


async def _heartbeat_execution_liveness(
    execution_id: str,
    *,
    process_identity: ExecutionProcessIdentity,
    stop_intent_future: asyncio.Future | None = None,
) -> None:
    """Renew the execution lease periodically.

    Only a *proven* loss (renewal returned False: terminal / re-owned /
    recovery-claimed) may fence the execution. Transient renewal failures
    (DB timeout, event-loop stall) are retried within a bounded budget —
    the lease TTL deliberately carries a multi-interval margin, and the
    renewal itself self-heals an expired-but-unclaimed lease, so aborting a
    healthy live turn on the first hiccup converts availability blips into
    lost work.
    """
    transient_retry_delay = max(1.0, RUNNER_HEARTBEAT_INTERVAL_SECONDS / 4)
    loop = asyncio.get_running_loop()
    while True:
        await asyncio.sleep(RUNNER_HEARTBEAT_INTERVAL_SECONDS)
        retry_deadline = loop.time() + RUNNER_LEASE_TTL_SECONDS
        while True:
            try:
                still_live = await _renew_execution_lease(
                    execution_id,
                    process_identity=process_identity,
                )
                if not still_live:
                    # The execution reached a terminal state (typically our own
                    # completion racing this tick during long terminal
                    # persistence). The heartbeat's job is over; ending quietly
                    # keeps a successful run from being reported as a lease
                    # loss by cleanup.
                    logger.debug(
                        "[ExecutionRunner] Heartbeat ending: execution %s is terminal",
                        mask_identifier(execution_id),
                    )
                    return
                break
            except ExecutionLeaseLostError:
                raise
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if loop.time() >= retry_deadline:
                    raise ExecutionLeaseRenewalUnprovenError(
                        f"execution lease renewal could not be proven for {process_identity.lease_owner} "
                        f"within {RUNNER_LEASE_TTL_SECONDS}s"
                    ) from exc
                logger.warning(
                    "[ExecutionRunner] Transient lease renewal failure for execution=%s; retrying: %s",
                    mask_identifier(execution_id),
                    exc,
                )
                emit_execution_trace(
                    "execution_runner.lease_renewal_transient_failure",
                    status="warning",
                    execution_id=execution_id,
                    error_type=type(exc).__name__,
                    error_message=str(exc)[:300],
                )
                await asyncio.sleep(transient_retry_delay)
        # The accepted stop is a durable fact (execution_cancel_request). Read it
        # on the tick that just proved our lease, so a lost/failed bus delivery
        # still reaches this turn within one heartbeat interval.
        if stop_intent_future is not None and not stop_intent_future.done():
            try:
                durable_signal = await _durable_stop_signal(execution_id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.debug(
                    "[ExecutionRunner] durable stop intent read failed for %s: %s",
                    mask_identifier(execution_id),
                    exc,
                )
                durable_signal = None
            if durable_signal is not None and not stop_intent_future.done():
                stop_intent_future.set_result(durable_signal)













async def _mark_execution_interrupted_from_pipeline_event(
    execution_id: str,
    *,
    reason: str | None,
    event_payload: dict[str, Any] | None = None,
    process_identity: ExecutionProcessIdentity | None = None,
    managed_restart_ack_receipt: Any | None = None,
) -> None:
    """Compatibility facade for the durable interruption terminalization owner."""

    await execution_terminalization.terminalize_pipeline_interruption(
        execution_id,
        reason=reason,
        event_payload=event_payload,
        process_identity=process_identity,
        managed_restart_ack_receipt=managed_restart_ack_receipt,
        dependencies=execution_terminalization.PipelineInterruptionDependencies(
            classify_interrupted_reason=classify_interrupted_reason,
            extract_generic_pre_dispatch_candidate_marker=(
                extract_generic_pre_dispatch_candidate_marker
            ),
            materialize_generic_pre_dispatch_continuation_in_transaction=(
                materialize_generic_pre_dispatch_continuation_in_transaction
            ),
            lock_execution_for_runner_mutation=_lock_execution_for_runner_mutation,
            build_transactional_journal_append=_build_transactional_journal_append,
            append_pipeline_interrupted_transition_journal_events=(
                append_pipeline_interrupted_transition_journal_events
            ),
            build_terminalized_lease_identity=build_terminalized_lease_identity,
            mark_pipeline_interrupted_state=mark_pipeline_interrupted_state,
            release_session_runnable_slot_for_state=(
                _release_session_runnable_slot_for_state
            ),
            clear_execution_lease_fields=_clear_execution_lease_fields,
            settle_evidence_cohort_synthesis_terminal_in_transaction=(
                _settle_evidence_cohort_synthesis_terminal_in_transaction
            ),
            drain_session_continuations_after_terminal_best_effort=(
                _drain_session_continuations_after_terminal_best_effort
            ),
            dispatch_delegation_queue_after_terminal_if_needed=(
                _dispatch_delegation_queue_after_terminal_if_needed
            ),
            commit_managed_restart_execution_terminal_receipt=(
                _commit_managed_restart_execution_terminal_receipt
            ),
            lease_lost_error_factory=ExecutionLeaseLostError,
        ),
    )


async def _settle_evidence_cohort_synthesis_terminal_in_transaction(
    *,
    db: Any,
    state: Any,
    execution_id: str,
) -> bool:
    return await execution_terminalization.settle_evidence_cohort_synthesis_terminal_in_transaction(
        db=db,
        state=state,
        execution_id=execution_id,
    )


async def _drain_session_continuations_after_terminal_best_effort(
    *,
    execution_id: str,
) -> None:
    await execution_terminalization.drain_session_continuations_after_terminal_best_effort(
        execution_id=execution_id,
    )


async def _dispatch_delegation_queue_after_terminal_if_needed(
    *,
    db: Any,
    execution_id: str,
    state: Any,
) -> None:
    await execution_terminalization.dispatch_delegation_queue_after_terminal_if_needed(
        db=db,
        execution_id=execution_id,
        state=state,
    )


async def _get_execution_state(execution_id: str):
    from kait_os_main.db_models.database import AsyncSessionLocal
    from kait_os_main.db_models.execution_state import ExecutionState

    async with AsyncSessionLocal() as db:
        result = await db.execute(select(ExecutionState).where(ExecutionState.execution_id == UUID(execution_id)))
        return result.scalar_one_or_none()


@dataclass(frozen=True, slots=True)
class PublicationHeldTerminalization:
    reason: str
    reason_category: str = "continuation"
    recoverable: bool = True


async def _materialize_preterminal_pending_worker_wake_continuation_in_transaction(
    *,
    db: Any,
    parent_state: Any,
    authority: dict[str, Any],
) -> UUID | None:
    """Bind an already-committed worker_fact before the parent terminal commit."""

    from kait_os_main.crud.execution import crud_execution_state
    from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal
    from kait_os_main.db_models.execution_state import ExecutionState
    from kait_os_main.services.execution.session_continuation_admission import (
        claim_pending_worker_wake_reservation,
        load_delegation_result_consumption_authority,
        mark_session_continuation_candidate,
        settle_reserved_worker_wake_for_consumed_result,
    )
    from kait_os_main.services.execution.worker_fact_continuation_scheduler import (
        TERMINAL_PARENT_WORKER_FACT_CONTINUATION_SOURCE,
        build_terminal_parent_worker_fact_continuation_execution_id,
        build_terminal_parent_worker_fact_continuation_input,
    )

    parent_execution_id = _normalize_trace_text(getattr(parent_state, "execution_id", None))
    ticket_id = _normalize_trace_text(authority.get("ticket_id"))
    tool_call_id = _normalize_trace_text(authority.get("tool_call_id"))
    if not parent_execution_id or not ticket_id or not tool_call_id:
        return None
    try:
        worker_execution_id = UUID(ticket_id)
    except (TypeError, ValueError):
        return None

    fact_result = await db.execute(
        select(ExecutionEventJournal)
        .where(
            ExecutionEventJournal.execution_id == UUID(parent_execution_id),
            ExecutionEventJournal.event_type == JOURNAL_EVENT_TYPE_WORKER_FACT,
        )
        .order_by(ExecutionEventJournal.seq.asc(), ExecutionEventJournal.created_at.asc())
    )
    worker_fact_data = None
    for row in fact_result.scalars().all():
        payload = getattr(row, "payload", None)
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            continue
        if (
            _normalize_trace_text(data.get("ticket_id")) == ticket_id
            and _normalize_trace_text(data.get("parent_execution_id")) == parent_execution_id
            and _normalize_trace_text(data.get("worker_execution_id")) == ticket_id
            and _normalize_trace_text(data.get("tool_call_id")) == tool_call_id
        ):
            worker_fact_data = data
            break
    if worker_fact_data is None:
        return None

    worker_state = await db.get(ExecutionState, worker_execution_id)
    if worker_state is None or not _is_terminal_execution_status(
        getattr(worker_state, "status", None)
    ):
        return None
    parent_state, worker_state, result_consumed = (
        await load_delegation_result_consumption_authority(
            db,
            parent_state=parent_state,
            worker_state=worker_state,
        )
    )
    if result_consumed:
        await settle_reserved_worker_wake_for_consumed_result(
            db,
            parent_state=parent_state,
            worker_state=worker_state,
        )
        return None
    continuation_execution_id = build_terminal_parent_worker_fact_continuation_execution_id(
        parent_execution_id=parent_execution_id,
        worker_execution_id=worker_execution_id,
        worker_status=getattr(worker_state, "status", worker_fact_data.get("worker_status")),
    )
    continuation_state = await db.get(ExecutionState, continuation_execution_id)
    if continuation_state is None:
        input_data = mark_session_continuation_candidate(
            build_terminal_parent_worker_fact_continuation_input(
                parent_state=parent_state,
                worker_state=worker_state,
                worker_fact_data=worker_fact_data,
                continuation_execution_id=continuation_execution_id,
            ),
            source=TERMINAL_PARENT_WORKER_FACT_CONTINUATION_SOURCE,
        )
        continuation_state = await crud_execution_state.create_execution_state(
            db=db,
            execution_id=continuation_execution_id,
            session_id=parent_state.session_id,
            ai_instance_id=parent_state.ai_instance_id,
            user_id=parent_state.user_id,
            input_data=input_data,
        )
    await claim_pending_worker_wake_reservation(
        db,
        parent_state=parent_state,
        continuation_state=continuation_state,
        worker_state=worker_state,
        worker_fact_data=worker_fact_data,
    )
    return continuation_execution_id


async def _recover_specific_session_continuation_after_commit_best_effort(
    *,
    continuation_execution_id: UUID,
) -> None:
    try:
        from kait_os_main.services.execution.session_continuation_admission import (
            recover_session_continuations_on_startup,
        )

        report = await recover_session_continuations_on_startup(
            batch_limit=1,
            execution_ids=[continuation_execution_id],
        )
        logger.info(
            "[ExecutionRunner] Preterminal worker continuation publication recovery processed: "
            "execution=%s report=%s",
            mask_identifier(str(continuation_execution_id)),
            report,
        )
    except Exception as exc:
        logger.warning(
            "[ExecutionRunner] Preterminal worker continuation publication recovery failed: "
            "execution=%s error=%s",
            mask_identifier(str(continuation_execution_id)),
            exc,
            exc_info=True,
        )


async def _materialize_terminalizing_background_fact_continuations_in_transaction(
    *,
    db: Any,
    parent_state: Any,
    leaf_evaluation: Any,
) -> tuple[UUID, ...]:
    """Create deterministic successors for valid facts beyond the sealed cursor."""

    continuation_ids: list[UUID] = []
    terminal_facts = getattr(leaf_evaluation, "terminal_facts_after_cursor", ())
    for terminal_fact in terminal_facts:
        event_type = _normalize_trace_text(getattr(terminal_fact, "event_type", None))
        fact_data = getattr(terminal_fact, "fact_data", None)
        if not isinstance(fact_data, dict):
            raise RuntimeError("Late background terminal fact is missing canonical fact data")
        if event_type == "tool_background_task":
            from kait_os_main.services.execution.tool_background_task_continuation_scheduler import (
                create_tool_background_task_continuation_candidate_from_committed_fact,
            )

            outcome = await create_tool_background_task_continuation_candidate_from_committed_fact(
                db=db,
                parent_state=parent_state,
                task_fact_data=fact_data,
            )
        elif event_type == "shell_background_task":
            from kait_os_main.services.execution.shell_background_task_continuation_scheduler import (
                create_shell_background_task_continuation_candidate_from_committed_fact,
            )

            outcome = await create_shell_background_task_continuation_candidate_from_committed_fact(
                db=db,
                parent_state=parent_state,
                shell_fact_data=fact_data,
            )
        else:
            raise RuntimeError(
                f"Unsupported late background terminal fact event type: {event_type or 'missing'}"
            )

        reason = _normalize_trace_text(outcome.get("reason")) if isinstance(outcome, dict) else None
        continuation_id = outcome.get("execution_id") if isinstance(outcome, dict) else None
        if continuation_id not in (None, ""):
            continuation_ids.append(UUID(str(continuation_id)))
        if isinstance(outcome, dict) and (
            outcome.get("candidate_ready") is True or reason == "already_exists"
        ):
            continue
        if isinstance(outcome, dict) and outcome.get("deferred") is True:
            # Quota-held subagent lineage: the fact is retained and journaled
            # as deferred; the lineage's next slot release promotes it. Not a
            # materialization failure and never a reason to block the terminal.
            logger.info(
                "[ExecutionRunner] Late background terminal continuation deferred: event_type=%s reason=%s",
                event_type,
                reason,
            )
            continue
        raise RuntimeError(
            "Failed to materialize late background terminal continuation: "
            f"event_type={event_type} reason={reason or 'unknown'}"
        )
    return tuple(dict.fromkeys(continuation_ids))


async def _settle_pending_worker_wake_terminal_in_transaction(
    *,
    db: Any,
    state: Any,
    terminal_status: Any,
) -> None:
    from kait_os_main.services.execution.session_continuation_admission import (
        settle_pending_worker_wake_reservation,
    )

    result = await settle_pending_worker_wake_reservation(
        db,
        continuation_state=state,
        terminal_status=terminal_status,
    )
    if result.get("settled"):
        logger.info(
            "[ExecutionRunner] Pending worker wake reservation settled: continuation=%s status=%s",
            mask_identifier(str(getattr(state, "execution_id", "") or "")),
            terminal_status,
        )


async def _mark_execution_completed(
    execution_id: str,
    final_output: Any | None,
    *,
    process_identity: ExecutionProcessIdentity | None = None,
) -> Any | PublicationHeldTerminalization | None:
    """Compatibility facade for verified completion terminalization."""

    return await execution_terminalization.terminalize_execution_completion(
        execution_id,
        final_output,
        process_identity=process_identity,
        dependencies=execution_terminalization.CompletionTerminalizationDependencies(
            require_exact_personal_execution_scope_binding=(
                _require_exact_personal_execution_scope_binding
            ),
            lock_execution_for_runner_mutation=_lock_execution_for_runner_mutation,
            extract_execution_turn_id=extract_execution_turn_id,
            build_transactional_journal_append=_build_transactional_journal_append,
            build_terminalized_lease_identity=build_terminalized_lease_identity,
            append_pipeline_interrupted_transition_journal_events=(
                append_pipeline_interrupted_transition_journal_events
            ),
            materialize_preterminal_pending_worker_wake_continuation_in_transaction=(
                _materialize_preterminal_pending_worker_wake_continuation_in_transaction
            ),
            mark_pipeline_interrupted_state=mark_pipeline_interrupted_state,
            release_session_runnable_slot_for_state=(
                _release_session_runnable_slot_for_state
            ),
            clear_execution_lease_fields=_clear_execution_lease_fields,
            settle_pending_worker_wake_terminal_in_transaction=(
                _settle_pending_worker_wake_terminal_in_transaction
            ),
            settle_evidence_cohort_synthesis_terminal_in_transaction=(
                _settle_evidence_cohort_synthesis_terminal_in_transaction
            ),
            recover_specific_session_continuation_after_commit_best_effort=(
                _recover_specific_session_continuation_after_commit_best_effort
            ),
            drain_session_continuations_after_terminal_best_effort=(
                _drain_session_continuations_after_terminal_best_effort
            ),
            publish_session_runtime_state_event_snapshot=(
                publish_session_runtime_state_event_snapshot
            ),
            publication_held_terminalization_factory=PublicationHeldTerminalization,
            append_completed_transition_journal_events=(
                append_completed_transition_journal_events
            ),
            materialize_terminalizing_background_fact_continuations_in_transaction=(
                _materialize_terminalizing_background_fact_continuations_in_transaction
            ),
            mark_completed_state=mark_completed_state,
            dispatch_delegation_queue_after_terminal_if_needed=(
                _dispatch_delegation_queue_after_terminal_if_needed
            ),
            lease_lost_error_factory=ExecutionLeaseLostError,
        ),
    )


async def _commit_managed_restart_execution_terminal_receipt(
    *,
    db: Any,
    execution_id: str,
    terminal_status: str,
    terminalized_lease: Mapping[str, Any] | None,
    managed_restart_ack_receipt: Any,
    parent_scope_locked_session_id: UUID | None = None,
) -> None:
    """Compatibility facade for the managed-restart terminal receipt owner."""

    await execution_terminalization.commit_managed_restart_execution_terminal_receipt(
        db=db,
        execution_id=execution_id,
        terminal_status=terminal_status,
        terminalized_lease=terminalized_lease,
        managed_restart_ack_receipt=managed_restart_ack_receipt,
        parent_scope_locked_session_id=parent_scope_locked_session_id,
    )


async def update_execution_status(
    execution_id: str,
    status: str,
    publish_event: PublishEvent,
    *,
    error_info: dict[str, Any] | None = None,
    error_traceback: str | None = None,
    process_identity: ExecutionProcessIdentity | None = None,
    managed_restart_ack_receipt: Any | None = None,
) -> None:
    from kait_os_main.db_models.database import AsyncSessionLocal
    from kait_os_main.db_models.execution_state import ExecutionStatus

    terminal_statuses = (
        ExecutionStatus.INTERRUPTED,
        ExecutionStatus.TIMEOUT,
        ExecutionStatus.FAILED,
    )
    if status in terminal_statuses:
        try:
            await execution_terminalization.terminalize_status_update(
                execution_id,
                status=status,
                publish_event=publish_event,
                error_info=error_info,
                error_traceback=error_traceback,
                process_identity=process_identity,
                managed_restart_ack_receipt=managed_restart_ack_receipt,
                dependencies=execution_terminalization.StatusTerminalizationDependencies(
                    lock_execution_for_runner_mutation=_lock_execution_for_runner_mutation,
                    mark_status_update_state=mark_status_update_state,
                    build_transactional_journal_append=_build_transactional_journal_append,
                    append_status_transition_journal_events=(
                        append_status_transition_journal_events
                    ),
                    build_terminalized_lease_identity=build_terminalized_lease_identity,
                    normalize_trace_text=_normalize_trace_text,
                    classify_interrupted_reason=classify_interrupted_reason,
                    release_session_runnable_slot_for_state=(
                        _release_session_runnable_slot_for_state
                    ),
                    clear_execution_lease_fields=_clear_execution_lease_fields,
                    settle_pending_worker_wake_terminal_in_transaction=(
                        _settle_pending_worker_wake_terminal_in_transaction
                    ),
                    settle_evidence_cohort_synthesis_terminal_in_transaction=(
                        _settle_evidence_cohort_synthesis_terminal_in_transaction
                    ),
                    commit_managed_restart_execution_terminal_receipt=(
                        _commit_managed_restart_execution_terminal_receipt
                    ),
                    drain_session_continuations_after_terminal_best_effort=(
                        _drain_session_continuations_after_terminal_best_effort
                    ),
                    dispatch_delegation_queue_after_terminal_if_needed=(
                        _dispatch_delegation_queue_after_terminal_if_needed
                    ),
                    publish_session_runtime_state_event_snapshot=(
                        publish_session_runtime_state_event_snapshot
                    ),
                    publish_delegation_session_event=publish_delegation_session_event,
                    build_failure_terminal_events=build_failure_terminal_events,
                    is_delegation_execution_input=is_delegation_execution_input,
                    extract_execution_turn_id=extract_execution_turn_id,
                    lease_lost_error_factory=ExecutionLeaseLostError,
                ),
            )
        except Exception as exc:
            logger.error("[ExecutionRunner] Failed to update status: %s", exc, exc_info=True)
            raise
        return

    try:
        effective_error_info = error_info
        delegated_user_id: Any = None
        delegated_ai_instance_id: Any = None
        delegated_session_id: Any = None
        is_delegated_execution = False
        runtime_sync_user_id: Any = None
        runtime_sync_session_id: Any = None
        runtime_sync_ai_instance_id: Any = None
        async with AsyncSessionLocal() as db:
            state = await _lock_execution_for_runner_mutation(
                db,
                execution_id=execution_id,
                process_identity=process_identity,
            )
            if state is None and process_identity is not None:
                raise ExecutionLeaseLostError(
                    f"execution lease lost before status terminalization: {process_identity.lease_owner}"
                )

            if state:
                previous_status = state.status
                if state.status in terminal_statuses:
                    logger.info(
                        "[ExecutionRunner] Skipping status update for %s (current=%s, requested=%s)",
                        execution_id,
                        state.status,
                        status,
                    )
                    return

                now_ts = datetime.now(UTC)
                existing_error_info_was_dict = isinstance(
                    getattr(state, "error_info", None),
                    dict,
                )
                mark_status_update_state(
                    state,
                    status=status,
                    timestamp=now_ts,
                    error_info=effective_error_info,
                    error_traceback=error_traceback,
                    interrupted_default_error_info=None,
                )
                if isinstance(state.error_info, dict):
                    augmented_error_info = result_diagnostics.augment_terminal_error_info(state.error_info)
                    effective_error_info = augmented_error_info
                    if error_info is not None or not existing_error_info_was_dict:
                        state.error_info = augmented_error_info
                input_data = state.input_data if isinstance(state.input_data, dict) else {}
                is_delegated_execution = is_delegation_execution_input(input_data)
                delegated_user_id = state.user_id
                delegated_ai_instance_id = state.ai_instance_id
                delegated_session_id = state.session_id
                runtime_sync_user_id = state.user_id
                runtime_sync_session_id = state.session_id
                runtime_sync_ai_instance_id = state.ai_instance_id
                turn_id = extract_execution_turn_id(input_data)

                normalized_reason = None
                reason_category = None
                if isinstance(effective_error_info, dict):
                    normalized_reason = _normalize_trace_text(
                        effective_error_info.get("reason")
                    )
                    reason_category = effective_error_info.get("reason_category")
                    if reason_category is None and normalized_reason is not None:
                        reason_category = classify_interrupted_reason(normalized_reason)
                await append_status_transition_journal_events(
                    append_event=_build_transactional_journal_append(db),
                    execution_id=execution_id,
                    source="execution_runner_status_update",
                    session_id=state.session_id,
                    ai_instance_id=state.ai_instance_id,
                    user_id=state.user_id,
                    turn_id=turn_id,
                    previous_status=previous_status,
                    status=status,
                    error_info=effective_error_info,
                    error_traceback=error_traceback,
                    final_output=state.final_output,
                    reason=normalized_reason,
                    reason_category=reason_category,
                    terminalized_lease=None,
                )
                await db.commit()
                await worker_fact_publication.append_parent_worker_fact_if_needed(
                    db=db,
                    execution_id=execution_id,
                    state=state,
                )
                await _dispatch_delegation_queue_after_terminal_if_needed(
                    db=db,
                    execution_id=execution_id,
                    state=state,
                )
                if runtime_sync_session_id:
                    await publish_session_runtime_state_event_snapshot(
                        db=db,
                        user_id=runtime_sync_user_id,
                        session_id=runtime_sync_session_id,
                        source="execution_runner_status_update",
                        execution_id=execution_id,
                        owner_profile_id=runtime_sync_ai_instance_id,
                    )

        if is_delegated_execution and delegated_user_id and delegated_ai_instance_id:
            reason_category = (
                effective_error_info.get("reason_category")
                if isinstance(effective_error_info, dict)
                else None
            )
            await publish_delegation_session_event(
                user_id=delegated_user_id,
                ai_instance_id=delegated_ai_instance_id,
                session_id=delegated_session_id,
                execution_id=execution_id,
                status=status,
                reason_category=reason_category,
            )

        event_type = (
            EventType.EXECUTION_ERROR.value
            if effective_error_info
            else EventType.EXECUTION_COMPLETE.value
        )
        await publish_event(
            execution_id,
            {
                "event": event_type,
                "data": {
                    "execution_id": execution_id,
                    "status": status,
                    "error": effective_error_info,
                },
            },
        )
    except Exception as exc:
        logger.error("[ExecutionRunner] Failed to update status: %s", exc, exc_info=True)
        raise


def _execution_state_has_committed_failure(
    state: Any,
    *,
    expected_status: Any,
    expected_primary_error_info: dict[str, Any],
) -> bool:
    if state is None or getattr(state, "status", None) != expected_status:
        return False
    committed_error_info = getattr(state, "error_info", None)
    if not isinstance(committed_error_info, dict):
        return False
    expected_committed_error_info = (
        result_diagnostics.augment_terminal_error_info(expected_primary_error_info) or expected_primary_error_info
    )
    return all(
        committed_error_info.get(key) == value
        for key, value in expected_committed_error_info.items()
    )


async def _append_post_terminal_failure_diagnostic(
    *,
    execution_id: str,
    state: Any,
    primary_error_info: dict[str, Any],
    error: Exception,
) -> None:
    diagnostic = {
        "source": "execution_runner_post_terminal",
        "message": result_diagnostics.bounded_secondary_failure_text(
            error,
            max_chars=result_diagnostics._MAX_SECONDARY_EXECUTION_FAILURE_MESSAGE_CHARS,
        ),
        "type": type(error).__name__,
    }
    diagnostic_digest = result_diagnostics.stable_payload_digest(diagnostic)
    try:
        await append_execution_event_isolated(
            execution_id=execution_id,
            event_type="execution_failure_diagnostic",
            source="execution_runner_post_terminal",
            session_id=getattr(state, "session_id", None),
            ai_instance_id=getattr(state, "ai_instance_id", None),
            user_id=getattr(state, "user_id", None),
            turn_id=extract_execution_turn_id(
                getattr(state, "input_data", None) if isinstance(getattr(state, "input_data", None), dict) else {}
            ),
            idempotency_key=f"execution_failure_diagnostic:{diagnostic_digest}",
            data={
                "terminal_status": str(getattr(state, "status", "") or ""),
                "primary_failure_digest": result_diagnostics.stable_payload_digest(primary_error_info),
                "secondary_failure": diagnostic,
            },
        )
    except Exception as diagnostic_exc:  # noqa: BLE001 - primary terminal truth is already committed
        logger.error(
            "[ExecutionRunner] Failed to append post-terminal failure diagnostic for %s: %s",
            mask_identifier(execution_id),
            diagnostic_exc,
            exc_info=True,
        )
        emit_execution_trace(
            "execution_runner.post_terminal_failure_diagnostic_append_failed",
            status="error",
            execution_id=execution_id,
            error_type=type(diagnostic_exc).__name__,
            error_message=str(diagnostic_exc)[:300],
        )


async def _terminalize_failed_execution(
    *,
    execution_id: str,
    publish_event: PublishEvent,
    error_info: dict[str, Any],
    expected_primary_error_info: dict[str, Any],
    expected_status: Any,
    process_identity: ExecutionProcessIdentity | None,
    error_traceback: str | None = None,
    post_commit_error: Exception | None = None,
) -> bool:
    """Commit FAILED once; treat later delivery failures as append-only diagnostics."""

    if post_commit_error is not None:
        try:
            current_state = await _get_execution_state(execution_id)
        except Exception as state_read_exc:  # noqa: BLE001 - terminal update remains the fallback
            logger.warning(
                "[ExecutionRunner] Failed to verify pre-existing terminal state for %s: %s",
                mask_identifier(execution_id),
                state_read_exc,
            )
        else:
            if _execution_state_has_committed_failure(
                current_state,
                expected_status=expected_status,
                expected_primary_error_info=expected_primary_error_info,
            ):
                await _append_post_terminal_failure_diagnostic(
                    execution_id=execution_id,
                    state=current_state,
                    primary_error_info=expected_primary_error_info,
                    error=post_commit_error,
                )
                return True

    try:
        await update_execution_status(
            execution_id,
            expected_status,
            publish_event,
            error_info=error_info,
            error_traceback=error_traceback,
            process_identity=process_identity,
        )
        return False
    except Exception as terminal_error:  # noqa: BLE001 - distinguish commit from delivery failure
        try:
            current_state = await _get_execution_state(execution_id)
        except Exception as state_read_exc:  # noqa: BLE001
            raise terminal_error from state_read_exc
        if not _execution_state_has_committed_failure(
            current_state,
            expected_status=expected_status,
            expected_primary_error_info=expected_primary_error_info,
        ):
            raise
        await _append_post_terminal_failure_diagnostic(
            execution_id=execution_id,
            state=current_state,
            primary_error_info=expected_primary_error_info,
            error=terminal_error,
        )
        emit_execution_trace(
            "execution_runner.failure_committed_delivery_failed",
            status="warning",
            execution_id=execution_id,
            error_type=type(terminal_error).__name__,
            error_message=str(terminal_error)[:300],
        )
        return True


def _build_execution_run_snapshot(state: Any) -> dict[str, Any]:
    """Freeze the authoritative owner identity required by runner consumers."""

    return {
        "execution_id": state.execution_id,
        "ai_instance_id": state.ai_instance_id,
        "session_id": state.session_id,
        "user_id": state.user_id,
        "input_data": state.input_data or {},
        "current_node_id": state.current_node_id,
        "current_step": state.current_step,
        "total_steps": state.total_steps,
    }


async def _terminalize_pending_session_runnable_rollout_block(
    *,
    db: Any,
    execution_id: str,
) -> dict[str, Any] | None:
    """Close only a durable rollout blocker after a runner claim is denied.

    A denied claim is normally an idempotent loser signal.  Terminalization is
    therefore restricted to an unleased ``PENDING`` row whose exact scope still
    proves a global control outage or quarantine while locked.  Healthy occupied
    slots and status/lease races keep the existing no-op loser behavior.
    """

    from kait_os_main.db_models.execution_state import ExecutionState, ExecutionStatus

    result = await db.execute(
        select(ExecutionState)
        .where(
            ExecutionState.execution_id == UUID(execution_id),
            ExecutionState.status == ExecutionStatus.PENDING,
            ExecutionState.lease_owner.is_(None),
            ExecutionState.process_generation.is_(None),
            ExecutionState.lease_expires_at.is_(None),
            ExecutionState.session_id.is_not(None),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    state = result.scalar_one_or_none()
    if state is None:
        return None

    rollout = await inspect_session_runnable_admission(
        db,
        user_id=state.user_id,
        session_id=state.session_id,
        ai_instance_id=state.ai_instance_id,
        lock=True,
    )
    if not rollout.rollout_blocked:
        return None

    reason = str(rollout.reason or "session_runnable_rollout_unavailable")
    error_info = result_diagnostics.augment_terminal_error_info(
        {
            "code": "SESSION_RUNNABLE_ADMISSION_BLOCKED",
            "reason": reason,
            "reason_category": "error",
            "message": (
                "Execution could not start because session execution admission "
                "is temporarily unavailable."
            ),
            "retryable": True,
            "control_mode": rollout.control_mode,
            "slot_state": rollout.slot_state,
        }
    )
    if not isinstance(error_info, dict):  # pragma: no cover - guarded by construction
        raise RuntimeError("session runnable rollout error payload was not materialized")

    input_data = state.input_data if isinstance(state.input_data, dict) else {}
    interrupt_mode = str(input_data.get("interrupt_mode") or "cancel")
    turn_id = extract_execution_turn_id(input_data)
    await append_status_transition_journal_events(
        append_event=_build_transactional_journal_append(db),
        execution_id=execution_id,
        source="execution_runner_session_runnable_rollout_blocked",
        session_id=state.session_id,
        ai_instance_id=state.ai_instance_id,
        user_id=state.user_id,
        turn_id=turn_id,
        previous_status=ExecutionStatus.PENDING,
        status=ExecutionStatus.FAILED,
        error_info=error_info,
        error_traceback=None,
        final_output=state.final_output,
        reason=reason,
        reason_category="error",
        terminalized_lease=None,
    )
    now_ts = datetime.now(UTC)
    mark_status_update_state(
        state,
        status=ExecutionStatus.FAILED,
        timestamp=now_ts,
        error_info=error_info,
        error_traceback=None,
    )
    from kait_os_main.services.execution.goal_publication_recovery import (
        append_goal_publication_recovery_failure_if_needed,
    )

    await append_goal_publication_recovery_failure_if_needed(
        db=db,
        continuation_state=state,
        continuation_status=ExecutionStatus.FAILED,
        continuation_error_info=error_info,
        occurred_at=now_ts,
    )
    _clear_execution_lease_fields(state)

    from kait_os_main.services.execution.terminal_hitl_cleanup import (
        queue_terminal_hitl_cleanup_for_state,
    )

    queue_terminal_hitl_cleanup_for_state(db, state)
    await db.commit()
    await publish_session_runtime_state_event_snapshot(
        db=db,
        user_id=state.user_id,
        session_id=state.session_id,
        source="execution_runner_session_runnable_rollout_blocked",
        execution_id=execution_id,
        owner_profile_id=state.ai_instance_id,
    )

    terminal_events = build_failure_terminal_events(
        execution_id=execution_id,
        status=ExecutionStatus.FAILED,
        final_output=state.final_output,
        error_info=error_info,
        error_traceback=None,
        interrupt_mode=interrupt_mode,
        metadata_source="execution_runner_session_runnable_rollout_blocked",
        deprecated_payload={
            "execution_id": execution_id,
            "status": ExecutionStatus.FAILED,
            "error": error_info,
        },
    )
    emit_execution_trace(
        "execution_runner.session_runnable_rollout_blocked",
        status="failed",
        execution_id=execution_id,
        reason=reason,
        control_mode=rollout.control_mode,
        slot_state=rollout.slot_state,
    )
    return {
        "terminal": {
            "execution_id": execution_id,
            "status": ExecutionStatus.FAILED,
            "reason": reason,
            "events_count": len(terminal_events),
            "error": error_info,
        },
        "terminal_events": terminal_events,
    }


async def _prepare_execution_run_start(
    *,
    execution_id: str,
    runtime_monitor: Any | None,
    process_identity: ExecutionProcessIdentity,
) -> dict[str, Any]:
    """Atomically claim a runnable execution and persist its ordered start facts."""
    from kait_os_main.db_models.database import AsyncSessionLocal
    from kait_os_main.db_models.execution_state import ExecutionState, ExecutionStatus
    from kait_os_main.services.execution import execution_lease

    async with AsyncSessionLocal() as db:
        result = await db.execute(select(ExecutionState).where(ExecutionState.execution_id == UUID(execution_id)))
        existing_state = result.scalar_one_or_none()
        if not existing_state:
            logger.error("[ExecutionRunner] Execution not found: %s", mask_identifier(execution_id))
            return {"error": {"error": "Execution not found"}}

        from kait_os_main.services.execution.session_continuation_admission import (
            suppress_collected_batch_ready_continuation,
        )

        if await suppress_collected_batch_ready_continuation(db, state=existing_state):
            await db.commit()
            return {
                "terminal": {
                    "execution_id": execution_id,
                    "status": ExecutionStatus.INTERRUPTED,
                    "reason": "manual_collection_batch_already_collected",
                    "events_count": 0,
                },
                "terminal_events": [],
            }

        followup = None
        from kait_os_main.services.execution.owner_login_offer import LOGIN_FOLLOWUP_SOURCES

        if (existing_state.input_data or {}).get("source") in LOGIN_FOLLOWUP_SOURCES:
            from kait_os_main.services.execution import owner_login_offer

            if existing_state.status != ExecutionStatus.PENDING:
                return {"error": {"error": "Login sign-in follow-up already handled"}}
            followup = await owner_login_offer.authorize_followup_start(db, existing_state)
            if followup is None:
                from sqlalchemy import update

                await db.execute(update(ExecutionState).where(
                    ExecutionState.execution_id == UUID(execution_id),
                    ExecutionState.status == ExecutionStatus.PENDING,
                ).values(status=ExecutionStatus.INTERRUPTED,
                         error_info={"reason": "login_followup_not_authorized"},
                         completed_at=datetime.now(UTC)))
                await db.commit()
                return {"terminal": {"execution_id": execution_id, "status": ExecutionStatus.INTERRUPTED,
                                     "reason": "login_followup_not_authorized", "events_count": 0},
                        "terminal_events": []}

        previous_status = existing_state.status
        state = await execution_lease.claim_execution_lease(
            db,
            execution_id=UUID(execution_id),
            lease_owner=process_identity.lease_owner,
            process_generation=process_identity.process_generation,
            lease_ttl_seconds=RUNNER_LEASE_TTL_SECONDS,
        )
        if state is None:
            blocked_terminal = await _terminalize_pending_session_runnable_rollout_block(
                db=db,
                execution_id=execution_id,
            )
            if blocked_terminal is not None:
                logger.error(
                    "[ExecutionRunner] Session runnable rollout blocked execution start: %s reason=%s",
                    mask_identifier(execution_id),
                    blocked_terminal["terminal"]["reason"],
                )
                return blocked_terminal
            logger.warning(
                "[ExecutionRunner] Execution lease claim denied: %s (status=%s owner=%s)",
                mask_identifier(execution_id),
                previous_status,
                process_identity.lease_owner,
            )
            return {"error": {"error": "Execution lease claim denied"}}

        slot_receipt = getattr(state, "_session_runnable_slot_receipt", None)
        if state.session_id is not None and not isinstance(
            slot_receipt,
            SessionRunnableSlotReceipt,
        ):
            raise RuntimeError(
                "session-bound execution claim omitted its runnable-slot epoch receipt"
            )


        goal_automatic_authorization = await reject_claimed_goal_automatic_work_if_unauthorized(
            db,
            state=state,
            previous_status=previous_status,
        )
        if not goal_automatic_authorization.allowed:
            await _release_session_runnable_slot_for_state(
                db=db,
                state=state,
                process_identity=process_identity,
                explicit_receipt=slot_receipt,
            )
            await db.commit()
            logger.info(
                "[ExecutionRunner] Goal-bound automatic execution denied before start: %s reason=%s",
                mask_identifier(execution_id),
                goal_automatic_authorization.reason,
            )
            if state.session_id:
                await publish_session_runtime_state_event_snapshot(
                    db=db,
                    user_id=state.user_id,
                    session_id=state.session_id,
                    source="goal_automatic_work_admission_denied",
                    execution_id=execution_id,
                    owner_profile_id=state.ai_instance_id,
                )
            return {
                "terminal": {
                    "execution_id": execution_id,
                    "status": ExecutionStatus.INTERRUPTED,
                    "reason": goal_automatic_authorization.reason,
                    "events_count": 0,
                }
            }

        if followup is not None:
            await owner_login_offer.record_followup_start(db, followup[0])
        input_data = state.input_data or {}
        execution_snapshot = _build_execution_run_snapshot(state)
        is_delegated_execution = is_delegation_execution_input(input_data)
        delegate_obs_context = (
            build_delegate_execution_obs_context(
                execution_id=execution_id,
                state=state,
                input_data=input_data,
            )
            if is_delegated_execution
            else None
        )

        if delegate_obs_context is not None:
            emit_delegate_obs(
                logger,
                "info",
                "delegate.child.execution_started",
                delegate_obs_context,
                stage="child_execution",
                outcome="started",
            )

        turn_id = extract_execution_turn_id(input_data)
        await append_start_transition_journal_events(
            append_event=_build_transactional_journal_append(db),
            execution_id=execution_id,
            source="execution_runner_start",
            session_id=state.session_id,
            ai_instance_id=state.ai_instance_id,
            user_id=state.user_id,
            turn_id=turn_id,
            previous_status=previous_status,
            input_type=input_data.get("input_type"),
            interrupt_mode=input_data.get("interrupt_mode"),
            is_resumption=previous_status == ExecutionStatus.INTERRUPTED,
        )
        await db.commit()
        if runtime_monitor is not None:
            try:
                runtime_monitor.observe_execution_start(
                    execution_id=execution_id,
                    session_id=execution_snapshot["session_id"],
                    user_id=execution_snapshot["user_id"],
                    ai_instance_id=execution_snapshot["ai_instance_id"],
                    input_data=input_data,
                )
            except Exception as runtime_monitor_exc:
                logger.debug("[ExecutionRunner] Runtime monitor start observe skipped: %s", runtime_monitor_exc)
        if execution_snapshot["session_id"]:
            await publish_session_runtime_state_event_snapshot(
                db=db,
                user_id=execution_snapshot["user_id"],
                session_id=execution_snapshot["session_id"],
                source="execution_runner_start",
                execution_id=execution_id,
                owner_profile_id=execution_snapshot["ai_instance_id"],
            )
        return {
            "execution_snapshot": execution_snapshot,
            "input_data": input_data,
            "is_delegated_execution": is_delegated_execution,
            "delegate_obs_context": delegate_obs_context,
            "session_runnable_slot_receipt": slot_receipt,
            "vault_save_receipt_only": followup is not None and followup[1] == "notice_only",
        }


def _extract_server_owned_messenger_delivery_contract(
    input_data: dict[str, Any],
) -> dict[str, Any] | None:
    """Restore only the trusted Messenger contract persisted by execution admission."""
    server_owned_state = input_data.get(REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY)
    if server_owned_state is None:
        return None
    if not isinstance(server_owned_state, dict):
        raise ValueError("Server-owned execution pipeline state must be an object")

    contract = server_owned_state.get(MESSENGER_DELIVERY_PIPELINE_KEY)
    if contract is None:
        return None
    if not isinstance(contract, dict):
        raise ValueError("Server-owned Messenger delivery contract must be an object")
    if contract.get("schema") != "kait.messenger.delivery.v1":
        raise ValueError("Unsupported server-owned Messenger delivery contract schema")
    provider = str(contract.get("provider") or "").strip()
    completion_policy = str(contract.get("completion_policy") or "").strip()
    if not provider or not completion_policy:
        raise ValueError("Server-owned Messenger delivery contract is incomplete")
    return copy.deepcopy(contract)


# Literal, not an import: this module is on the ordinary chat path and must be
# able to decide "is this a worker turn?" before any worker module is loaded.
_SUBAGENT_WORKER_PIPELINE_KEY = "subagent_worker"
_SUBAGENT_FORK_SNAPSHOT_INPUT_KEY = "parent_session_snapshot"
_SUBAGENT_ROOT_SESSION_INPUT_KEY = "subagent_root_session_id"


def _extract_server_owned_execution_config_overrides(
    input_data: dict[str, Any],
) -> dict[str, dict[str, Any]] | None:
    """Restore the per-execution processor config overrides (e.g. a trigger preset).

    Server-owned: written by trigger admission into ``_server_owned_pipeline_state``
    and never accepted from request parameters.
    """
    server_owned_state = input_data.get(REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY)
    if not isinstance(server_owned_state, dict):
        return None
    overrides = server_owned_state.get("execution_config_overrides")
    if overrides is None:
        return None
    if not isinstance(overrides, dict):
        raise ValueError("Server-owned execution config overrides must be an object")
    normalized: dict[str, dict[str, Any]] = {}
    for processor_id, config in overrides.items():
        if not isinstance(config, dict):
            raise ValueError("Server-owned execution config override must be an object")
        normalized[str(processor_id)] = copy.deepcopy(config)
    return normalized or None


def _extract_server_owned_subagent_worker_runtime(
    input_data: dict[str, Any],
) -> dict[str, Any] | None:
    """Restore the frozen worker contract this durable turn was admitted with.

    A subagent worker is a persisted child turn: its authority (tool narrowing,
    permission mode, hooks, memory scope, worktree) and its forked parent
    context live in the row, and the graph only ever sees what the runner hands
    forward. Without this the child would run as an ordinary turn of the parent
    AI - with the parent's full authority and none of its own finality.
    """
    server_owned_state = input_data.get(REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY)
    if not isinstance(server_owned_state, dict):
        return None
    contract = server_owned_state.get(_SUBAGENT_WORKER_PIPELINE_KEY)
    if contract is None:
        return None
    if not isinstance(contract, dict):
        raise ValueError("Server-owned subagent worker contract must be an object")
    runtime: dict[str, Any] = {_SUBAGENT_WORKER_PIPELINE_KEY: copy.deepcopy(contract)}
    snapshot = input_data.get(_SUBAGENT_FORK_SNAPSHOT_INPUT_KEY)
    if isinstance(snapshot, dict):
        runtime[_SUBAGENT_FORK_SNAPSHOT_INPUT_KEY] = copy.deepcopy(snapshot)
    root_session_id = input_data.get(_SUBAGENT_ROOT_SESSION_INPUT_KEY)
    if root_session_id not in (None, ""):
        runtime[_SUBAGENT_ROOT_SESSION_INPUT_KEY] = str(root_session_id)
    return runtime


def _extract_server_owned_owner_input_admission(
    input_data: dict[str, Any],
    *,
    execution_snapshot: dict[str, Any],
) -> dict[str, Any] | None:
    """Restore only a valid provisional Owner-input admission from execution storage."""

    from kait_os_main.services.execution.owner_input_attestation import (
        OWNER_INPUT_ATTESTATION_PIPELINE_KEY,
        validate_provisional_owner_input_admission,
    )

    server_owned_state = input_data.get(REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY)
    if server_owned_state is None:
        return None
    if not isinstance(server_owned_state, dict):
        raise ValueError("Server-owned execution pipeline state must be an object")
    admission = server_owned_state.get(OWNER_INPUT_ATTESTATION_PIPELINE_KEY)
    if admission is None:
        return None
    def _required_snapshot_uuid(field: str) -> UUID:
        value = execution_snapshot.get(field)
        try:
            return value if isinstance(value, UUID) else UUID(str(value))
        except (TypeError, ValueError, AttributeError) as exc:
            raise ValueError(
                f"Authoritative execution snapshot has invalid {field}"
            ) from exc

    execution_id = _required_snapshot_uuid("execution_id")
    user_id = _required_snapshot_uuid("user_id")
    ai_instance_id = _required_snapshot_uuid("ai_instance_id")
    session_value = execution_snapshot.get("session_id")
    session_id = (
        _required_snapshot_uuid("session_id")
        if session_value not in (None, "")
        else None
    )
    return validate_provisional_owner_input_admission(
        admission,
        execution_id=execution_id,
        user_id=user_id,
        ai_instance_id=ai_instance_id,
        session_id=session_id,
    )


def _build_execution_turn_request(*, execution_snapshot: dict[str, Any], input_data: dict[str, Any]):
    from kait_os_main.schemas.conversation import ConversationTurnRequest
    from kait_os_main.services.conversation.interaction import (
        consume_direct_personal_ephemeral_payload,
    )

    ephemeral_payload = consume_direct_personal_ephemeral_payload(
        execution_snapshot=execution_snapshot,
        input_data=input_data,
    )
    return ConversationTurnRequest(
        ai_instance_id=execution_snapshot["ai_instance_id"],
        session_id=execution_snapshot["session_id"],
        session_seed=input_data.get("session_seed"),
        user_message=input_data.get("user_message", ""),
        attachments=input_data.get("attachments"),
        client_secrets=ephemeral_payload.get("client_secrets"),
        custom_tools=ephemeral_payload.get("custom_tools"),
        input_type=input_data.get("input_type", "text"),
        world_session_id=input_data.get("world_session_id"),
        metadata=input_data.get("metadata"),
        filter_params=input_data.get("filter_params"),
        start_node_id=input_data.get("start_node_id"),
    )


async def run_execution(
    execution_id: str,
    *,
    publish_event: PublishEvent,
    process_identity: ExecutionProcessIdentity,
) -> dict[str, Any]:
    """Execute a durable graph execution and require its authoritative terminal event."""
    from kait_os_main.crud.auth import get_user
    from kait_os_main.db_models.database import AsyncSessionLocal
    from kait_os_main.db_models.execution_state import ExecutionStatus
    from kait_os_main.services.conversation.conversation_service import ConversationService
    try:
        from fastapi import BackgroundTasks

        background_tasks_cls = BackgroundTasks
    except Exception:  # pragma: no cover
        background_tasks_cls = None  # type: ignore[assignment]

    logger.info("[ExecutionRunner] Starting execution: %s", mask_identifier(execution_id))
    execution_started_monotonic = asyncio.get_running_loop().time()
    emit_execution_trace(
        "execution_runner.started",
        execution_id=execution_id,
    )

    cancel_watch_task: asyncio.Task | None = None
    heartbeat_task: asyncio.Task | None = None
    durable_stop_future: asyncio.Future | None = None
    cancel_requested_signal: dict[str, str | None] | None = None
    stop_preservation_receipt: dict[str, Any] | None = None
    stop_turn_id: str | None = None
    # A reply may declare several protected sign-in cards, so live issuance is tracked per card.
    response_login_tasks: list[asyncio.Task[bool]] = []
    event_count = 0
    tool_call_count = 0
    tool_result_count = 0
    tool_error_count = 0
    high_volume_event_counts: dict[str, int] = {}
    seen_tool_call_ids: set[str] = set()
    runtime_monitor = None
    log_correlation_token = None
    session_runnable_slot_token = None
    tool_narrowing_token = None
    from kait_os_main.core.execution.tool_exposure_narrowing import (
        ToolExposureNarrowing,
        execution_tool_narrowing,
    )

    process_identity_token = bind_execution_process_identity(process_identity)
    failure_accumulator = result_diagnostics.ExecutionFailureAccumulator()

    try:
        from kait_os_main.services.system.dashboard_runtime_monitor_service import (
            get_dashboard_runtime_monitor_service,
        )

        runtime_monitor = get_dashboard_runtime_monitor_service()
    except Exception as runtime_monitor_exc:
        logger.debug("[ExecutionRunner] Runtime monitor unavailable: %s", runtime_monitor_exc)

    async def _publish_and_track(
        execution_id_or_event: str | EventEnvelope,
        event: EventEnvelope | None = None,
    ) -> None:
        target_execution_id = execution_id
        payload = event
        if payload is None:
            payload = execution_id_or_event  # type: ignore[assignment]
        else:
            target_execution_id = str(execution_id_or_event)

        if not isinstance(payload, dict):
            return
        _emit_published_event_trace(
            target_execution_id=target_execution_id,
            payload=payload,
            high_volume_event_counts=high_volume_event_counts,
        )
        if runtime_monitor is not None:
            try:
                runtime_monitor.observe_execution_event(target_execution_id, payload)
            except Exception as runtime_monitor_exc:
                logger.debug("[ExecutionRunner] Runtime monitor event observe skipped: %s", runtime_monitor_exc)
        # Terminal processors carry full model-side tool history, unlike live
        # tool previews. Inline media can be duplicated by compatibility aliases
        # and exceed Redis Pub/Sub output limits. Project only at delivery: keep
        # durable/model data untouched, semantic text exact and asset refs intact.
        delivery_payload = payload
        if is_terminal_event(payload.get("event"), payload.get("data")):
            delivery_payload = sanitize_multimodal_payload(
                payload, preserve_semantic_text=True, preserve_diff_fields=True,
            )
        await publish_event(target_execution_id, delivery_payload)

    try:
        start_phase = await _prepare_execution_run_start(
            execution_id=execution_id,
            runtime_monitor=runtime_monitor,
            process_identity=process_identity,
        )
        if "error" in start_phase:
            return start_phase["error"]

        if "terminal" in start_phase:
            for terminal_event in start_phase.get("terminal_events") or ():
                await _publish_and_track(terminal_event)
            return start_phase["terminal"]
        if start_phase.get("vault_save_receipt_only"):
            tool_narrowing_token = execution_tool_narrowing.set(
                ToolExposureNarrowing.build(allowed=(), owner="protected_vault_save_receipt"),
            )
        execution_snapshot = start_phase["execution_snapshot"]
        slot_receipt = start_phase.get("session_runnable_slot_receipt")
        if execution_snapshot.get("session_id") is not None:
            if not isinstance(slot_receipt, SessionRunnableSlotReceipt):
                raise ExecutionLeaseLostError(
                    "session-bound execution start has no runnable-slot epoch receipt"
                )
            session_runnable_slot_token = bind_session_runnable_slot_receipt(
                slot_receipt
            )
        persisted_progress: dict[str, Any] = {
            "current_node_id": execution_snapshot.get("current_node_id"),
            "current_step": execution_snapshot.get("current_step"),
            "total_steps": execution_snapshot.get("total_steps"),
        }
        input_data = start_phase["input_data"]
        is_delegated_execution = bool(start_phase["is_delegated_execution"])
        delegate_obs_context = start_phase["delegate_obs_context"]
        log_correlation_token = bind_log_correlation_context(
            replace=True,
            execution_id=execution_id,
            session_id=execution_snapshot.get("session_id"),
            ai_instance_id=execution_snapshot.get("ai_instance_id"),
            user_id=execution_snapshot.get("user_id"),
            turn_id=extract_execution_turn_id(input_data),
        )

        cancel_watch_task = asyncio.create_task(
            runner_signal_watch.wait_for_runner_signal(execution_id),
            name=f"kait_cancel_watch_{execution_id}",
        )
        durable_stop_future = asyncio.get_running_loop().create_future()
        heartbeat_task = asyncio.create_task(
            _heartbeat_execution_liveness(
                execution_id,
                process_identity=process_identity,
                stop_intent_future=durable_stop_future,
            ),
            name=f"kait_heartbeat_{execution_id}",
        )

        await _publish_and_track(
            {
                "event": EventType.EXECUTION_START.value,
                "data": {
                    "execution_id": execution_id,
                    "ai_instance_id": str(execution_snapshot["ai_instance_id"]),
                    "status": ExecutionStatus.RUNNING,
                },
            },
        )
        await _publish_and_track(
            _build_bootstrap_preparing_processor_start_event(
                execution_id=execution_id,
                ai_instance_id=execution_snapshot["ai_instance_id"],
                session_id=execution_snapshot["session_id"],
                source="execution_runner_preflight",
            )
        )

        await ensure_context_builder_initialized()

        state_after_start = await _get_execution_state(execution_id)
        if state_after_start and state_after_start.status == ExecutionStatus.INTERRUPTED:
            raise asyncio.CancelledError()

        final_output: Any = None
        saw_pipeline_end = False
        saw_terminal_incomplete = False
        saw_pipeline_interrupted = False
        last_pipeline_interrupted_payload: dict[str, Any] | None = None
        saw_error_event = False

        async with AsyncSessionLocal(purpose="execution.prepare") as preparation_db:
            user = await get_user(preparation_db, execution_snapshot["user_id"])
            if not user:
                raise ValueError(f"User not found: {execution_snapshot['user_id']}")

        turn_request = _build_execution_turn_request(
            execution_snapshot=execution_snapshot,
            input_data=input_data,
        )
        messenger_delivery_contract = _extract_server_owned_messenger_delivery_contract(input_data)
        owner_input_admission = _extract_server_owned_owner_input_admission(
            input_data,
            execution_snapshot=execution_snapshot,
        )
        subagent_worker_runtime = _extract_server_owned_subagent_worker_runtime(input_data)
        execution_config_overrides = _extract_server_owned_execution_config_overrides(input_data)
        service = ConversationService(
            db=None,
            user=user,
            messenger_delivery_contract=messenger_delivery_contract,
            owner_input_admission=owner_input_admission,
            subagent_worker_runtime=subagent_worker_runtime,
            execution_config_overrides=execution_config_overrides,
        )
        stop_turn_id = extract_execution_turn_id(input_data)
        if stop_turn_id is None:
            stop_turn_id = str(uuid4())
            turn_request.metadata = {**(turn_request.metadata or {}), "turn_id": stop_turn_id}
        background_tasks = background_tasks_cls() if background_tasks_cls else None
        interrupt_mode = input_data.get("interrupt_mode") or "cancel"
        stream_iterator = service.stream_turn(
            turn_request,
            background_tasks,
            interrupt_mode=interrupt_mode,
            execution_id=str(execution_id),
        ).__aiter__()

        stream_context = copy_context()
        stream_context.run(browser_auth_offer_slot.set, BrowserAuthOfferSlot(UUID(execution_id)))
        stream_context.run(park_offer_slot.set, ParkOfferSlot(UUID(execution_id)))
        from kait_os_main.services.execution.response_browser_login import (
            ResponseLoginStream,
            issue_response_login,
            prepare_response_login,
        )

        response_login_stream = ResponseLoginStream() if owner_input_admission is not None else None

        async def _issue_live_response_login(turn_id: str, origin: str) -> bool:
            try:
                async with asyncio.timeout(15):
                    if not await issue_response_login(execution_id, turn_id, origin):
                        return False
            except Exception as exc:
                logger.warning('Live response login publication failed (%s)', type(exc).__name__)
                return False
            try:
                async with asyncio.timeout(2):
                    await _publish_and_track({"event": "response_login_offer_ready", "data": {
                        "execution_id": execution_id, "turn_id": turn_id,
                        "session_id": str(execution_snapshot["session_id"]),
                    }})
            except Exception as exc:
                # Notification is only a lookup hint; the committed offer is authoritative.
                logger.warning('Live response login refresh hint undelivered (%s)', type(exc).__name__)
            return True

        auth_park = None
        auth_park_uow = None
        park_wait = None
        try:
            cancel_requested_during_stream = False
            while True:
                next_event_task = _create_stream_next_event_task(
                    stream_iterator, stream_context=stream_context,
                )
                try:
                    wait_set: set[asyncio.Task[Any]] = {next_event_task}
                    if cancel_watch_task is not None:
                        wait_set.add(cancel_watch_task)
                    if heartbeat_task is not None:
                        wait_set.add(heartbeat_task)
                    if durable_stop_future is not None:
                        wait_set.add(durable_stop_future)
                    done, _pending = await asyncio.wait(
                        wait_set,
                        return_when=asyncio.FIRST_COMPLETED,
                    )

                    if heartbeat_task is not None and heartbeat_task in done:
                        completed_heartbeat_task = heartbeat_task
                        heartbeat_task = None
                        heartbeat_error = completed_heartbeat_task.exception()
                        concurrent_signal = None
                        if cancel_watch_task is not None and cancel_watch_task in done:
                            # A cancel / managed-restart signal ready in the SAME
                            # wait keeps its authority; it must not be hidden
                            # behind the resumable stall label.
                            concurrent_signal = cancel_watch_task.result()
                            cancel_watch_task = None
                        if (
                            not concurrent_signal
                            and durable_stop_future is not None
                            and durable_stop_future.done()
                        ):
                            concurrent_signal = durable_stop_future.result()
                            durable_stop_future = None
                        if concurrent_signal:
                            cancel_requested_signal = concurrent_signal
                            service._current_cancel_reason = concurrent_signal.get("reason") or "cancelled"
                            service._current_cancel_message = concurrent_signal.get("message")
                            managed_request_binding = concurrent_signal.get("request")
                            if (
                                concurrent_signal.get("kind") == "managed_restart_request"
                                and isinstance(managed_request_binding, Mapping)
                            ):
                                service._current_managed_restart_request = dict(
                                    managed_request_binding
                                )
                        elif isinstance(heartbeat_error, ExecutionLeaseRenewalUnprovenError):
                            # The stream's cancel flush journals this reason: a
                            # renewal stall must never read as a user's cancel.
                            service._current_cancel_reason = EXECUTION_LEASE_RENEWAL_UNPROVEN_REASON
                            service._current_cancel_message = str(heartbeat_error)
                        if not next_event_task.done():
                            next_event_task.cancel()
                        if heartbeat_error is None:
                            raise ExecutionLeaseLostError("execution heartbeat stopped unexpectedly")
                        raise heartbeat_error

                    if durable_stop_future is not None and durable_stop_future in done:
                        # The owner's accepted stop, read from durable truth - the
                        # same save-stop path as a bus-delivered cancel.
                        stop_signal = durable_stop_future.result()
                        durable_stop_future = None
                        cancel_requested_during_stream = True
                        cancel_requested_signal = stop_signal
                        service._current_cancel_reason = stop_signal.get("reason") or "cancelled"
                        service._current_cancel_message = stop_signal.get("message")
                        if not next_event_task.done():
                            next_event_task.cancel()

                    if cancel_watch_task is not None and cancel_watch_task in done:
                        signal = cancel_watch_task.result()
                        cancel_watch_task = None
                        cancel_requested_during_stream = cancel_requested_during_stream or bool(signal)
                        if signal and not cancel_requested_signal:
                            cancel_requested_signal = signal
                            service._current_cancel_reason = signal.get("reason") or "cancelled"
                            service._current_cancel_message = signal.get("message")
                            managed_request_binding = signal.get("request")
                            if (
                                signal.get("kind") == "managed_restart_request"
                                and isinstance(managed_request_binding, Mapping)
                            ):
                                service._current_managed_restart_request = dict(
                                    managed_request_binding
                                )
                        if cancel_requested_during_stream and not next_event_task.done():
                            next_event_task.cancel()

                    try:
                        event_str = await next_event_task
                    except BrowserAuthParkRequested as park_requested:
                        if not cancel_requested_during_stream:
                            from kait_os_main.services.execution.browser_auth_wait import park_browser_auth_wait
                            from kait_os_main.services.execution.orchestration_uow import (
                                SQLAlchemyOrchestrationUnitOfWork,
                            )

                            auth_park_uow = SQLAlchemyOrchestrationUnitOfWork()
                            try:
                                await park_browser_auth_wait(park_requested, unit_of_work=auth_park_uow, turn_id=stop_turn_id)
                            except BrowserAuthVerificationRequired:
                                # The stop can commit after the stream signal check but before
                                # the park fence. Use the ordinary accepted-stop path.
                                signal = await _durable_stop_signal(execution_id)
                                if signal is None:
                                    raise
                                cancel_requested_signal = signal
                                service._current_cancel_reason = signal.get("reason") or "cancelled"
                                service._current_cancel_message = signal.get("message")
                            else:
                                auth_park = park_requested
                        break
                    except ParkWaitRequested as neutral_park_requested:
                        # Kind-neutral twin of the browser branch above: the park
                        # core owns the transition, so any kind commits identically.
                        if not cancel_requested_during_stream:
                            from kait_os_main.services.execution.orchestration_uow import (
                                SQLAlchemyOrchestrationUnitOfWork,
                            )
                            from kait_os_main.services.execution.park_evidence import park_execution

                            neutral_park_uow = SQLAlchemyOrchestrationUnitOfWork()
                            try:
                                await park_execution(
                                    neutral_park_requested.offer.wait,
                                    transcript=neutral_park_requested.transcript,
                                    turn_id=stop_turn_id, unit_of_work=neutral_park_uow,
                                    owner_user_id=neutral_park_requested.offer.owner_user_id,
                                    session_id=neutral_park_requested.offer.session_id,
                                )
                            except ParkVerificationRequired:
                                # Same accepted-stop fallback as browser auth: a stop
                                # can commit between the stream check and the fence.
                                signal = await _durable_stop_signal(execution_id)
                                if signal is None:
                                    raise
                                cancel_requested_signal = signal
                                service._current_cancel_reason = signal.get("reason") or "cancelled"
                                service._current_cancel_message = signal.get("message")
                            else:
                                park_wait = neutral_park_requested
                        break
                    except StopAsyncIteration:
                        break
                    except asyncio.CancelledError:
                        if cancel_requested_during_stream:
                            break
                        raise
                finally:
                    if not next_event_task.done():
                        next_event_task.cancel()
                        with suppress(asyncio.CancelledError):
                            await next_event_task

                event_count += 1
                parsed_event = sse.parse_event_data(event_str)

                if isinstance(parsed_event, dict):
                    normalized_event = (
                        normalize_event_envelope(parsed_event, default_execution_id=execution_id) or parsed_event
                    )
                    normalized_event_type = str(normalized_event.get("event") or "")
                    normalized_event_data = (
                        normalized_event.get("data")
                        if isinstance(normalized_event.get("data"), dict)
                        else {}
                    )
                    if normalized_event_type == EventType.ERROR.value:
                        # Capture the original failure before any fallible delivery/projection work.
                        # A publish failure is a secondary diagnostic, never the replacement truth.
                        saw_error_event = True
                        failure_accumulator.capture_error_event(normalized_event_data)

                    await _publish_and_track(normalized_event)
                    if response_login_stream is not None and not cancel_requested_during_stream:
                        live_turn_id = getattr(service, '_current_turn_id', None)
                        boundary_id = getattr(service, '_assistant_boundary_id', None)
                        if live_turn_id and boundary_id and str(boundary_id) == normalized_event_data.get('assistant_boundary_id'):
                            origin = response_login_stream.accept(normalized_event_type, normalized_event_data,
                                execution_id=execution_id, turn_id=live_turn_id)
                            if origin:
                                response_login_tasks.append(
                                    asyncio.create_task(_issue_live_response_login(live_turn_id, origin)))
                    if is_delegated_execution and event_count == 1 and delegate_obs_context is not None:
                        emit_delegate_obs(
                            logger,
                            "info",
                            "delegate.child.first_stream_event",
                            delegate_obs_context,
                            stage="child_execution",
                            first_event_type=normalized_event_type or "unknown",
                            duration_ms=int((asyncio.get_running_loop().time() - execution_started_monotonic) * 1000),
                        )

                    if normalized_event_type == EventType.PIPELINE_END.value or is_canonical_idle_terminal_event(
                        normalized_event_type,
                        normalized_event_data,
                    ):
                        # The conversation terminal flow ships pipeline_end as an idle
                        # pipeline_status_update; both spellings are the same durable terminal.
                        saw_pipeline_end = True
                        data = normalized_event.get("data", normalized_event)
                        final_output = _extract_terminal_authoritative_final_output(data, final_output)
                    elif normalized_event_type == EventType.PIPELINE_INTERRUPTED.value:
                        saw_pipeline_interrupted = True
                        last_pipeline_interrupted_payload = dict(normalized_event_data) if normalized_event_data else {}
                        if _is_terminal_but_incomplete_payload(normalized_event_data):
                            # A turn that answered over less than it should have
                            # is terminal AND not a completion. The conversation
                            # flow still ships its ordinary end marker after this
                            # one; that marker must not upgrade the answer.
                            saw_terminal_incomplete = True
                        final_output = _extract_terminal_authoritative_final_output(
                            normalized_event_data,
                            final_output,
                        )

                    tool_event_id = str(
                        normalized_event_data.get("tool_call_id")
                        or normalized_event_data.get("id")
                        or ""
                    ).strip()
                    if normalized_event_type in {"tool_call", "tool_call_start"}:
                        if tool_event_id:
                            if tool_event_id not in seen_tool_call_ids:
                                seen_tool_call_ids.add(tool_event_id)
                                tool_call_count += 1
                        elif normalized_event_type == "tool_call":
                            tool_call_count += 1
                    elif normalized_event_type == "tool_result":
                        tool_result_count += 1
                    elif normalized_event_type == "tool_error":
                        tool_error_count += 1

                    progress_update = _extract_progress_fields(normalized_event)
                    if progress_update:
                        changed_progress = _changed_progress_fields(progress_update, persisted_progress)
                        if changed_progress and await _update_progress(execution_id, **changed_progress):
                            persisted_progress.update(changed_progress)
                else:
                    await _publish_and_track({"event": "raw", "data": event_str})

                if cancel_requested_during_stream:
                    break
        finally:
            # Save-stop fallback. A user cancel is not the only abnormal end:
            # lease loss, heartbeat failure, and unexpected drive-loop errors
            # also tear the stream down without a terminal event, and the
            # in-flight assistant prefix must still be preserved. The flush is
            # idempotent (guarded by _cancel_flush_attempted / terminal
            # persistence checks inside), so a permissive condition is safe.
            terminal_observed = saw_pipeline_end or saw_pipeline_interrupted
            should_flush_stream_state = (
                bool(cancel_requested_signal) or (not terminal_observed and auth_park is None and park_wait is None)
            ) and not bool(getattr(service, "_cancel_flush_attempted", False))
            if should_flush_stream_state:
                flush_cancelled = getattr(service, "_flush_cancelled_stream_state", None)
                if callable(flush_cancelled):
                    with suppress(asyncio.CancelledError, Exception):
                        fallback_receipt = await flush_cancelled(
                            request=turn_request,
                            interrupt_mode=interrupt_mode,
                        )
                        if isinstance(fallback_receipt, dict):
                            service.record_preservation_receipt(
                                execution_id=execution_id,
                                turn_id=stop_turn_id,
                                receipt=fallback_receipt,
                            )
            close_stream = getattr(stream_iterator, "aclose", None)
            if callable(close_stream):
                with suppress(asyncio.CancelledError, Exception):
                    await asyncio.create_task(close_stream(), context=stream_context)
            consume_receipt = getattr(service, "consume_preservation_receipt", None)
            if callable(consume_receipt):
                stop_preservation_receipt = consume_receipt(
                    execution_id=execution_id, turn_id=stop_turn_id,
                )

        if (
            not saw_pipeline_end
            and not saw_pipeline_interrupted
            and not saw_error_event
            and not cancel_requested_signal
            and auth_park is None
            and park_wait is None
        ):
            raise RuntimeError(
                "execution stream exhausted without a durable pipeline terminal event"
            )

        # Intentional park is not a pipeline terminal, cancellation, or lease loss.
        # Only this outer runner can commit it, after the source stream has unwound.
        if auth_park is not None:
            from kait_os_main.services.execution.browser_auth_wait import (
                commit_browser_auth_prompt,
                coordinate_verified_browser_auth,
                verify_parked_browser_auth_wait,
            )

            offer = auth_park.offer

            async def accept_verified() -> UUID:
                return await coordinate_verified_browser_auth(
                    offer.wait, turn_id=stop_turn_id, owner_user_id=offer.owner_user_id,
                    session_id=offer.session_id,
                )

            try:
                await verify_parked_browser_auth_wait(
                    offer.wait, unit_of_work=auth_park_uow, turn_id=stop_turn_id,
                    owner_user_id=offer.owner_user_id, session_id=offer.session_id,
                )
                await offer.activate(accept_verified)
                await commit_browser_auth_prompt(
                    offer.wait, offer.prompt, unit_of_work=auth_park_uow, turn_id=stop_turn_id,
                )
            except Exception:
                # Browser activation/delivery failure never changes committed park truth.
                logger.warning("[ExecutionRunner] Parked browser auth challenge not published: %s", mask_identifier(execution_id))
            return {"execution_id": execution_id, "status": ExecutionStatus.INTERRUPTED,
                    "events_count": event_count, "reason": "browser_auth_wait"}
        if park_wait is not None:
            from kait_os_main.services.execution.park_evidence import commit_park_evidence

            offer = park_wait.offer

            async def accept_park_evidence() -> UUID:
                return await commit_park_evidence(
                    offer.wait, verdict=offer.evidence_verdict, producer=offer.evidence_producer,
                    turn_id=stop_turn_id, owner_user_id=offer.owner_user_id, session_id=offer.session_id,
                )

            try:
                await offer.activate(accept_park_evidence)
            except Exception:
                # Activation failure never changes committed park truth; the
                # watcher and the deadline still own waking this wait.
                logger.warning("[ExecutionRunner] Parked wait activation failed: %s", mask_identifier(execution_id))
            return {"execution_id": execution_id, "status": ExecutionStatus.INTERRUPTED,
                    "events_count": event_count, "reason": "park_wait"}
        managed_restart_ack_receipt = None
        if (
            cancel_requested_signal
            and cancel_requested_signal.get("kind") == "managed_restart_request"
        ):
            managed_request_binding = cancel_requested_signal.get("request")
            if not isinstance(managed_request_binding, Mapping):
                raise DurableTransitionVerificationRequired(
                    "managed restart signal omitted its request binding"
                )
            managed_request = managed_restart_request_from_binding(
                managed_request_binding
            )
            managed_restart_turn_id = stop_turn_id
            preservation_receipt = stop_preservation_receipt
            if preservation_receipt is None:
                preservation_receipt = (
                    await recover_managed_restart_preservation_receipt(
                        request=managed_request,
                        execution_id=execution_id,
                        turn_id=managed_restart_turn_id,
                    )
                )
            managed_restart_ack_receipt = await commit_managed_restart_ack(
                request=managed_request,
                preservation_receipt=preservation_receipt,
                lease_owner=process_identity.lease_owner,
                process_generation=process_identity.process_generation,
            )

        if cancel_requested_signal and not saw_pipeline_end and not saw_pipeline_interrupted:
            state_after_cancel_signal = await _get_execution_state(execution_id)
            if state_after_cancel_signal and state_after_cancel_signal.status not in (
                ExecutionStatus.COMPLETED,
                ExecutionStatus.FAILED,
                ExecutionStatus.TIMEOUT,
                ExecutionStatus.INTERRUPTED,
            ):
                cancel_reason = str(cancel_requested_signal.get("reason") or "cancelled")
                cancel_message = cancel_requested_signal.get("message") or cancel_reason
                cancel_reason_category = classify_interrupted_reason(cancel_reason)
                await update_execution_status(
                    execution_id,
                    ExecutionStatus.INTERRUPTED,
                    _publish_and_track,
                    error_info={
                        "reason": cancel_reason,
                        "reason_category": cancel_reason_category,
                        "message": cancel_message,
                        "source": "cancel_requested",
                    },
                    process_identity=process_identity,
                    managed_restart_ack_receipt=managed_restart_ack_receipt,
                )

        # Conversation cleanup may emit an idle/end transport marker after an
        # interrupted projection. That marker cannot upgrade the persisted turn
        # to completion or replace its original interruption with a receipt error.
        if saw_pipeline_interrupted:
            await _mark_execution_interrupted_from_pipeline_event(
                execution_id,
                reason=(last_pipeline_interrupted_payload or {}).get("reason"),
                event_payload=last_pipeline_interrupted_payload or {},
                process_identity=process_identity,
                managed_restart_ack_receipt=managed_restart_ack_receipt,
            )

        state_after = await _get_execution_state(execution_id)
        if is_delegated_execution and state_after is not None and delegate_obs_context is not None:
            emit_delegate_obs(
                logger,
                "info",
                "delegate.child.terminal_state_reached",
                delegate_obs_context,
                stage="child_terminal",
                status_after=str(getattr(state_after, "status", "") or ""),
                event_count=event_count,
                tool_call_count=tool_call_count,
                tool_result_count=tool_result_count,
                tool_error_count=tool_error_count,
                duration_ms=int((asyncio.get_running_loop().time() - execution_started_monotonic) * 1000),
            )
        if state_after and state_after.status == ExecutionStatus.INTERRUPTED:
            reason = None
            reason_category = None
            if isinstance(state_after.error_info, dict):
                reason = state_after.error_info.get("reason")
                reason_category = state_after.error_info.get("reason_category")

            _log_stop_outcome(
                state=state_after, execution_id=execution_id,
                turn_id=stop_turn_id, receipt=stop_preservation_receipt,
            )
            if reason_category == "hitl":
                logger.info("[ExecutionRunner] Execution paused (HITL interrupt): %s", mask_identifier(execution_id))
                await _publish_and_track(
                    {
                        "event": EventType.EXECUTION_PAUSED.value,
                        "data": {
                            "execution_id": execution_id,
                            "status": ExecutionStatus.INTERRUPTED,
                            "reason": str(reason or "hitl"),
                            "resumable": True,
                        },
                    },
                )

            if is_delegated_execution:
                await publish_delegation_session_event(
                    user_id=execution_snapshot["user_id"],
                    ai_instance_id=execution_snapshot["ai_instance_id"],
                    session_id=execution_snapshot["session_id"],
                    execution_id=execution_id,
                    status=ExecutionStatus.INTERRUPTED,
                    reason_category=reason_category,
                )

            if is_delegated_execution:
                async with AsyncSessionLocal() as interrupted_db:
                    await worker_fact_publication.append_parent_worker_fact_if_needed(
                        db=interrupted_db,
                        execution_id=execution_id,
                        state=state_after,
                    )

            _log_execution_summary(
                state=state_after,
                execution_id=execution_id,
                status=ExecutionStatus.INTERRUPTED,
                event_count=event_count,
                tool_call_count=tool_call_count,
                tool_result_count=tool_result_count,
                tool_error_count=tool_error_count,
                high_volume_event_counts=high_volume_event_counts,
                interrupt_reason=coerce_optional_text(reason),
            )
            return {
                "execution_id": execution_id,
                "status": ExecutionStatus.INTERRUPTED,
                "events_count": event_count,
                "reason": reason,
            }

        if state_after and state_after.status == ExecutionStatus.TIMEOUT:
            logger.warning("[ExecutionRunner] Execution timed out before completion: %s", mask_identifier(execution_id))
            await _publish_and_track(
                {
                    "event": EventType.EXECUTION_TIMEOUT.value,
                    "data": {
                        "execution_id": execution_id,
                        "status": ExecutionStatus.TIMEOUT,
                        "error": state_after.error_info or {"reason": "Timeout before completion"},
                    },
                },
            )
            if is_delegated_execution:
                await publish_delegation_session_event(
                    user_id=execution_snapshot["user_id"],
                    ai_instance_id=execution_snapshot["ai_instance_id"],
                    session_id=execution_snapshot["session_id"],
                    execution_id=execution_id,
                    status=ExecutionStatus.TIMEOUT,
                )
            _log_execution_summary(
                state=state_after,
                execution_id=execution_id,
                status=ExecutionStatus.TIMEOUT,
                event_count=event_count,
                tool_call_count=tool_call_count,
                tool_result_count=tool_result_count,
                tool_error_count=tool_error_count,
                high_volume_event_counts=high_volume_event_counts,
                interrupt_reason=_normalize_trace_text((state_after.error_info or {}).get("reason")) if isinstance(state_after.error_info, dict) else None,
            )
            return {"execution_id": execution_id, "status": ExecutionStatus.TIMEOUT, "events_count": event_count}

        if state_after and state_after.status == ExecutionStatus.FAILED:
            logger.warning("[ExecutionRunner] Execution failed by interrupted contract: %s", mask_identifier(execution_id))
            if is_delegated_execution:
                await publish_delegation_session_event(
                    user_id=execution_snapshot["user_id"],
                    ai_instance_id=execution_snapshot["ai_instance_id"],
                    session_id=execution_snapshot["session_id"],
                    execution_id=execution_id,
                    status=ExecutionStatus.FAILED,
                )
            indexing_error = await _enqueue_execution_indexing(execution_id, stage="failed")
            _log_execution_summary(
                state=state_after,
                execution_id=execution_id,
                status=ExecutionStatus.FAILED,
                event_count=event_count,
                tool_call_count=tool_call_count,
                tool_result_count=tool_result_count,
                tool_error_count=tool_error_count,
                high_volume_event_counts=high_volume_event_counts,
                indexing_error=indexing_error,
                interrupt_reason=_normalize_trace_text((state_after.error_info or {}).get("reason")) if isinstance(state_after.error_info, dict) else None,
            )
            return {
                "execution_id": execution_id,
                "status": ExecutionStatus.FAILED,
                "events_count": event_count,
                "indexing_error": indexing_error,
            }

        if saw_error_event and not saw_pipeline_end:
            pipeline_error_info = failure_accumulator.build_error_info()

            await _terminalize_failed_execution(
                execution_id=execution_id,
                publish_event=_publish_and_track,
                error_info=pipeline_error_info,
                expected_primary_error_info=result_diagnostics.build_pipeline_error_event_info(
                    failure_accumulator.primary_error_payload
                ),
                expected_status=ExecutionStatus.FAILED,
                process_identity=process_identity,
            )

            if is_delegated_execution:
                await publish_delegation_session_event(
                    user_id=execution_snapshot["user_id"],
                    ai_instance_id=execution_snapshot["ai_instance_id"],
                    session_id=execution_snapshot["session_id"],
                    execution_id=execution_id,
                    status=ExecutionStatus.FAILED,
                )

            indexing_error = await _enqueue_execution_indexing(execution_id, stage="failed")
            state_after_failure = await _get_execution_state(execution_id)
            _log_execution_summary(
                state=state_after_failure,
                execution_id=execution_id,
                status=ExecutionStatus.FAILED,
                event_count=event_count,
                tool_call_count=tool_call_count,
                tool_result_count=tool_result_count,
                tool_error_count=tool_error_count,
                high_volume_event_counts=high_volume_event_counts,
                indexing_error=indexing_error,
                interrupt_reason=_normalize_trace_text((state_after_failure.error_info or {}).get("reason")) if state_after_failure and isinstance(state_after_failure.error_info, dict) else None,
            )
            return {
                "execution_id": execution_id,
                "status": ExecutionStatus.FAILED,
                "events_count": event_count,
                "indexing_error": indexing_error,
            }

        if saw_terminal_incomplete:
            # Already terminalized above as a non-completed terminal; a partial
            # answer must never be re-published as a completion.
            state_after_incomplete = await _get_execution_state(execution_id)
            indexing_error = await _enqueue_execution_indexing(execution_id, stage="interrupted")
            _log_execution_summary(
                state=state_after_incomplete,
                execution_id=execution_id,
                status=ExecutionStatus.INTERRUPTED,
                event_count=event_count,
                tool_call_count=tool_call_count,
                tool_result_count=tool_result_count,
                tool_error_count=tool_error_count,
                high_volume_event_counts=high_volume_event_counts,
                indexing_error=indexing_error,
                interrupt_reason=_normalize_trace_text(
                    (last_pipeline_interrupted_payload or {}).get("reason")
                ),
            )
            return {
                "execution_id": execution_id,
                "status": ExecutionStatus.INTERRUPTED,
                "events_count": event_count,
                "indexing_error": indexing_error,
            }

        live_login_issued = False
        for login_task in response_login_tasks:
            if await login_task:
                live_login_issued = True
        # The terminal path is the fallback for a turn whose live lane issued nothing.
        if not live_login_issued:
            await prepare_response_login(execution_id)
        completion_result = await _mark_execution_completed(
            execution_id,
            final_output,
            process_identity=process_identity,
        )
        if isinstance(completion_result, execution_terminalization.AcceptedStopTerminalization):
            await _publish_and_track(
                {
                    "event": EventType.PIPELINE_INTERRUPTED.value,
                    "data": build_pipeline_interrupted_payload(
                        status=ExecutionStatus.INTERRUPTED,
                        execution_id=execution_id,
                        final_response=completion_result.final_output,
                        error_info=completion_result.error_info,
                        metadata={"source": "execution_runner_accepted_stop"},
                        interrupt_mode="cancel",
                        reason=completion_result.reason,
                    ),
                },
            )
            stopped_state = await _get_execution_state(execution_id)
            _log_stop_outcome(
                state=stopped_state, execution_id=execution_id,
                turn_id=stop_turn_id, receipt=stop_preservation_receipt,
            )
            _log_execution_summary(
                state=stopped_state,
                execution_id=execution_id,
                status=ExecutionStatus.INTERRUPTED,
                event_count=event_count,
                tool_call_count=tool_call_count,
                tool_result_count=tool_result_count,
                tool_error_count=tool_error_count,
                high_volume_event_counts=high_volume_event_counts,
                interrupt_reason=completion_result.reason,
            )
            return {
                "execution_id": execution_id,
                "status": ExecutionStatus.INTERRUPTED,
                "events_count": event_count,
                "reason": completion_result.reason,
                "explicit_user_action": True,
            }
        if isinstance(completion_result, PublicationHeldTerminalization):
            interrupted_payload = build_pipeline_interrupted_payload(
                status=ExecutionStatus.INTERRUPTED,
                execution_id=execution_id,
                final_response=None,
                error_info={
                    "reason": completion_result.reason,
                    "reason_category": completion_result.reason_category,
                    "recoverable": completion_result.recoverable,
                },
                metadata={"source": "execution_runner_goal_publication_hold"},
                interrupt_mode="continuation",
                reason=completion_result.reason,
            )
            interrupted_payload["recoverable"] = completion_result.recoverable
            interrupted_payload["final_response"] = None
            await _publish_and_track(
                {
                    "event": EventType.PIPELINE_INTERRUPTED.value,
                    "data": interrupted_payload,
                },
            )
            state_after_hold = await _get_execution_state(execution_id)
            _log_execution_summary(
                state=state_after_hold,
                execution_id=execution_id,
                status=ExecutionStatus.INTERRUPTED,
                event_count=event_count,
                tool_call_count=tool_call_count,
                tool_result_count=tool_result_count,
                tool_error_count=tool_error_count,
                high_volume_event_counts=high_volume_event_counts,
                interrupt_reason=completion_result.reason,
            )
            return {
                "execution_id": execution_id,
                "status": ExecutionStatus.INTERRUPTED,
                "events_count": event_count,
                "reason": completion_result.reason,
                "recoverable": completion_result.recoverable,
            }

        final_output = completion_result
        await _publish_and_track(
            {
                "event": EventType.EXECUTION_COMPLETE.value,
                "data": {
                    "execution_id": execution_id,
                    "status": ExecutionStatus.COMPLETED,
                    "final_output": final_output,
                },
            },
        )

        if is_delegated_execution:
            await publish_delegation_session_event(
                user_id=execution_snapshot["user_id"],
                ai_instance_id=execution_snapshot["ai_instance_id"],
                session_id=execution_snapshot["session_id"],
                execution_id=execution_id,
                status=ExecutionStatus.COMPLETED,
            )

        indexing_error = await _enqueue_execution_indexing(execution_id, stage="completed")
        state_after_complete = await _get_execution_state(execution_id)
        _log_execution_summary(
            state=state_after_complete,
            execution_id=execution_id,
            status=ExecutionStatus.COMPLETED,
            event_count=event_count,
            tool_call_count=tool_call_count,
            tool_result_count=tool_result_count,
            tool_error_count=tool_error_count,
            high_volume_event_counts=high_volume_event_counts,
            indexing_error=indexing_error,
        )

        return {
            "execution_id": execution_id,
            "status": ExecutionStatus.COMPLETED,
            "events_count": event_count,
            "indexing_error": indexing_error,
        }

    except asyncio.CancelledError:
        from kait_os_main.db_models.execution_state import ExecutionStatus

        cancel_reason = "system_cancelled"
        cancel_message = "Execution task was cancelled without an explicit user cancel signal"
        if cancel_requested_signal:
            cancel_reason = str(cancel_requested_signal.get("reason") or "cancelled")
            cancel_message = str(cancel_requested_signal.get("message") or cancel_reason)

        try:
            await update_execution_status(
                execution_id,
                ExecutionStatus.INTERRUPTED,
                _publish_and_track,
                error_info={
                    "reason": cancel_reason,
                    "reason_category": classify_interrupted_reason(cancel_reason),
                    "message": cancel_message,
                    "source": "cancel_requested" if cancel_requested_signal else "asyncio_cancelled_error",
                    "explicit_user_action": bool(cancel_requested_signal),
                },
                process_identity=process_identity,
            )
        except ExecutionLeaseLostError as lease_lost:
            return _build_execution_lease_lost_result(
                execution_id=execution_id,
                process_identity=process_identity,
                lease_lost=lease_lost,
                event_count=event_count,
            )
        state_after_cancel = await _get_execution_state(execution_id)
        _log_stop_outcome(
            state=state_after_cancel, execution_id=execution_id,
            turn_id=stop_turn_id, receipt=stop_preservation_receipt,
        )
        _log_execution_summary(
            state=state_after_cancel,
            execution_id=execution_id,
            status=ExecutionStatus.INTERRUPTED,
            event_count=event_count,
            tool_call_count=tool_call_count,
            tool_result_count=tool_result_count,
            tool_error_count=tool_error_count,
            high_volume_event_counts=high_volume_event_counts,
            interrupt_reason=cancel_reason,
        )
        return {
            "execution_id": execution_id,
            "status": ExecutionStatus.INTERRUPTED,
            "events_count": event_count,
        }

    except ExecutionLeaseLostError as lease_lost:
        settled_reason = (
            await _settle_unproven_lease_loss(
                execution_id,
                process_identity=process_identity,
                publish_event=_publish_and_track,
                lease_lost=lease_lost,
                cancel_signal=cancel_requested_signal,
            )
            if isinstance(lease_lost, ExecutionLeaseRenewalUnprovenError)
            else None
        )
        if settled_reason:
            return {
                "execution_id": execution_id,
                "status": ExecutionStatus.INTERRUPTED,
                "events_count": event_count,
                "reason": settled_reason,
            }
        return _build_execution_lease_lost_result(
            execution_id=execution_id,
            process_identity=process_identity,
            lease_lost=lease_lost,
            event_count=event_count,
        )

    except Exception as e:
        error_traceback = traceback.format_exc()
        logger.error("[ExecutionRunner] Execution failed: %s - %s", mask_identifier(execution_id), e, exc_info=True)
        if failure_accumulator.has_primary_failure:
            failure_accumulator.capture_runner_exception(e)
            terminal_error_info = failure_accumulator.build_error_info()
        else:
            terminal_error_info = {"message": str(e), "type": type(e).__name__}
        primary_error_message = str(terminal_error_info.get("message") or e)
        expected_primary_error_info = (
            result_diagnostics.build_pipeline_error_event_info(failure_accumulator.primary_error_payload)
            if failure_accumulator.has_primary_failure
            else dict(terminal_error_info)
        )
        try:
            await _terminalize_failed_execution(
                execution_id=execution_id,
                publish_event=_publish_and_track,
                error_info=terminal_error_info,
                expected_primary_error_info=expected_primary_error_info,
                expected_status=ExecutionStatus.FAILED,
                error_traceback=error_traceback,
                process_identity=process_identity,
                post_commit_error=e,
            )
        except ExecutionLeaseLostError as lease_lost:
            return _build_execution_lease_lost_result(
                execution_id=execution_id,
                process_identity=process_identity,
                lease_lost=lease_lost,
                event_count=event_count,
            )
        indexing_error = await _enqueue_execution_indexing(execution_id, stage="failed")
        state_after_exception = await _get_execution_state(execution_id)
        _log_execution_summary(
            state=state_after_exception,
            execution_id=execution_id,
            status=ExecutionStatus.FAILED,
            event_count=event_count,
            tool_call_count=tool_call_count,
            tool_result_count=tool_result_count,
            tool_error_count=tool_error_count,
            high_volume_event_counts=high_volume_event_counts,
            indexing_error=indexing_error,
            interrupt_reason=primary_error_message,
        )
        return {
            "execution_id": execution_id,
            "status": ExecutionStatus.FAILED,
            "error": primary_error_message,
            "indexing_error": indexing_error,
        }
    finally:
        for login_task in response_login_tasks:
            if not login_task.done():
                login_task.cancel()
                with suppress(asyncio.CancelledError):
                    await login_task
        try:
            # Background subagent worker turns report their terminal outcome to
            # the parent through the generic tool_background_task fact. This is
            # idempotent per (worker, status) and a no-op for every other run.
            from kait_os_main.services.execution.subagent_worker_terminal import (
                settle_subagent_worker_terminal_best_effort,
            )

            await settle_subagent_worker_terminal_best_effort(execution_id)
        finally:
            try:
                await runner_runtime_cleanup._cleanup_execution_run_runtime(
                    execution_id=execution_id,
                    process_identity=process_identity,
                    heartbeat_task=heartbeat_task,
                    cancel_watch_task=cancel_watch_task,
                )
            finally:
                if tool_narrowing_token is not None:
                    execution_tool_narrowing.reset(tool_narrowing_token)
                if session_runnable_slot_token is not None:
                    reset_session_runnable_slot_receipt(session_runnable_slot_token)
                reset_execution_process_identity(process_identity_token)
                if log_correlation_token is not None:
                    reset_log_correlation_context(log_correlation_token)
