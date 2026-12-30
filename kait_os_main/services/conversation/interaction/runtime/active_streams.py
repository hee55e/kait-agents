from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from kait_os_main.services.conversation.flow import (
    TurnRuntimeState,
    bind_turn_runtime,
)

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class ActiveConversationStream:
    stream_id: str
    owner: Any
    request: Any
    interrupt_mode: str
    execution_id: str | None
    turn_id: str | None
    task: asyncio.Task[Any] | None
    session_id: str | None
    ai_instance_id: str | None
    turn_runtime: TurnRuntimeState | None = None
    registered_at: datetime = field(default_factory=lambda: datetime.now(UTC))


_ACTIVE_STREAMS: dict[str, ActiveConversationStream] = {}


def _normalize_optional_text(value: Any) -> str | None:
    if value is None:
        return None
    raw_value = getattr(value, "value", value)
    normalized = str(raw_value).strip()
    return normalized or None


def register_active_conversation_stream(
    *,
    owner: Any,
    request: Any,
    interrupt_mode: str,
    execution_id: str | None,
    turn_id: str | None,
    task: asyncio.Task[Any] | None = None,
    turn_runtime: TurnRuntimeState | None = None,
) -> str:
    """Register one live ConversationService stream for graceful shutdown drain."""
    stream_id = str(uuid4())
    _ACTIVE_STREAMS[stream_id] = ActiveConversationStream(
        stream_id=stream_id,
        owner=owner,
        request=request,
        interrupt_mode=str(interrupt_mode or "cancel"),
        execution_id=_normalize_optional_text(execution_id),
        turn_id=_normalize_optional_text(turn_id),
        task=task,
        session_id=_normalize_optional_text(
            getattr(request, "world_session_id", None) or getattr(request, "session_id", None)
        ),
        ai_instance_id=_normalize_optional_text(getattr(request, "ai_instance_id", None)),
        turn_runtime=turn_runtime,
    )
    return stream_id


def unregister_active_conversation_stream(stream_id: str | None) -> None:
    if not stream_id:
        return
    _ACTIVE_STREAMS.pop(str(stream_id), None)


def list_active_conversation_streams() -> list[ActiveConversationStream]:
    return list(_ACTIVE_STREAMS.values())


def get_active_conversation_stream_count() -> int:
    return len(_ACTIVE_STREAMS)


_RESTART_SAFE_CHECKPOINT_KINDS = {"shutdown_precommit", "stream_turn_precommit", "restart_precommit"}


def _text_matches_expected(*, expected: str | None, actual: Any) -> bool:
    if expected is None:
        return True
    return str(actual or "").strip() == expected


def _extract_preservation_record(
    *,
    handle: ActiveConversationStream,
    flush_result: Any,
    error: Exception | None = None,
) -> dict[str, Any]:
    """Normalize restart-safe preservation evidence returned by the stream owner.

    The active-stream registry is only an orchestration shim. It must not
    fabricate restart safety from a direct flush call; it can only expose and
    verify durable checkpoint/capsule evidence produced by the owner flush path.
    """

    checkpoint: dict[str, Any] | None = None
    capsule: dict[str, Any] | None = None
    missing: list[str] = []

    if isinstance(flush_result, dict):
        raw_checkpoint = flush_result.get("durable_checkpoint_event") or flush_result.get(
            "runtime_continuity_checkpoint"
        )
        if isinstance(raw_checkpoint, dict):
            checkpoint = dict(raw_checkpoint)
        raw_capsule = flush_result.get("runtime_resume_capsule")
        if isinstance(raw_capsule, dict):
            capsule = dict(raw_capsule)

    if error is not None:
        missing.append("direct_flush_exception")

    if checkpoint is None:
        missing.append("runtime_continuity_checkpoint")
    else:
        if checkpoint.get("event_type") != "runtime_continuity_checkpoint":
            missing.append("runtime_continuity_checkpoint.event_type")
        if str(checkpoint.get("kind") or "") not in _RESTART_SAFE_CHECKPOINT_KINDS:
            missing.append("runtime_continuity_checkpoint.kind")
        if not _text_matches_expected(expected=handle.execution_id, actual=checkpoint.get("execution_id")):
            missing.append("runtime_continuity_checkpoint.execution_id")
        if not _text_matches_expected(expected=handle.turn_id, actual=checkpoint.get("turn_id")):
            missing.append("runtime_continuity_checkpoint.turn_id")

    if capsule is None:
        missing.append("runtime_resume_capsule")
    else:
        if capsule.get("schema_version") != "runtime_resume_capsule.v1":
            missing.append("runtime_resume_capsule.schema_version")
        scope = capsule.get("scope")
        if not isinstance(scope, dict):
            missing.append("runtime_resume_capsule.scope")
        else:
            expected_scope = {
                "session_id": handle.session_id,
                "ai_instance_id": handle.ai_instance_id,
                "source_execution_id": handle.execution_id,
                "source_turn_id": handle.turn_id,
            }
            for key, expected in expected_scope.items():
                if not _text_matches_expected(expected=expected, actual=scope.get(key)):
                    missing.append(f"runtime_resume_capsule.scope.{key}")
        if not isinstance(capsule.get("lost_region"), dict):
            missing.append("runtime_resume_capsule.lost_region")
        if not isinstance(capsule.get("pending_next_action"), dict):
            missing.append("runtime_resume_capsule.pending_next_action")
        if not isinstance(capsule.get("resume_verification_policy"), dict):
            missing.append("runtime_resume_capsule.resume_verification_policy")

    return {
        "stream_id": handle.stream_id,
        "execution_id": handle.execution_id,
        "turn_id": handle.turn_id,
        "session_id": handle.session_id,
        "ai_instance_id": handle.ai_instance_id,
        "checkpoint": checkpoint,
        "capsule": capsule,
        "missing": missing,
        "error_type": type(error).__name__ if error is not None else None,
        "error_message": str(error) if error is not None else None,
    }


def _build_state_preservation_gate(
    *,
    handles: list[ActiveConversationStream],
    preservation_records: list[dict[str, Any]],
) -> dict[str, Any]:
    records_by_stream_id = {str(record.get("stream_id")): record for record in preservation_records}
    runtime_continuity_checkpoints: list[dict[str, Any]] = []
    runtime_resume_capsules: list[dict[str, Any]] = []
    missing_preservation_evidence: list[dict[str, Any]] = []

    for handle in handles:
        record = records_by_stream_id.get(handle.stream_id)
        if record and not record.get("missing") and record.get("checkpoint") and record.get("capsule"):
            runtime_continuity_checkpoints.append(dict(record["checkpoint"]))
            runtime_resume_capsules.append(dict(record["capsule"]))
            continue
        missing_preservation_evidence.append(
            {
                "stream_id": handle.stream_id,
                "execution_id": handle.execution_id,
                "turn_id": handle.turn_id,
                "session_id": handle.session_id,
                "ai_instance_id": handle.ai_instance_id,
                "missing": list(record.get("missing") if record else ["state_preservation_evidence"]),
                "error_type": record.get("error_type") if record else None,
                "error_message": record.get("error_message") if record else None,
            }
        )

    return {
        "status": "ok" if not missing_preservation_evidence else "missing_evidence",
        "active_stream_count": len(handles),
        "preserved_stream_count": len(runtime_resume_capsules),
        "missing_preservation_evidence": missing_preservation_evidence,
        "runtime_resume_capsules": runtime_resume_capsules,
        "runtime_continuity_checkpoints": runtime_continuity_checkpoints,
    }


async def _flush_stream_directly(
    handle: ActiveConversationStream,
) -> tuple[bool, Any]:
    owner = handle.owner
    cancel_flush_attempted = (
        handle.turn_runtime.cancel_flush_attempted
        if handle.turn_runtime is not None
        else bool(getattr(owner, "_cancel_flush_attempted", False))
    )
    if cancel_flush_attempted:
        return False, None
    flush_cancelled = getattr(owner, "_flush_cancelled_stream_state", None)
    if not callable(flush_cancelled):
        return False, None
    with bind_turn_runtime(handle.turn_runtime):
        flush_result = await flush_cancelled(
            request=handle.request,
            interrupt_mode=handle.interrupt_mode,
        )
    if handle.turn_runtime is not None and isinstance(flush_result, dict):
        handle.turn_runtime.preservation_receipt = flush_result
    return True, flush_result


def _empty_shutdown_interrupt_result(*, reason: str, timeout: float) -> dict[str, Any]:
    return {
        "status": "ok",
        "reason": reason,
        "active_count": 0,
        "cancelled_task_count": 0,
        "finished_count": 0,
        "pending_after_grace_count": 0,
        "direct_flush_count": 0,
        "timeout_seconds": float(timeout or 0.0),
        "state_preservation_gate": _build_state_preservation_gate(
            handles=[],
            preservation_records=[],
        ),
    }


def _mark_shutdown_cancellable_streams(
    *,
    handles: list[ActiveConversationStream],
    current_task: asyncio.Task[Any] | None,
    reason: str,
    message: str,
) -> tuple[list[tuple[ActiveConversationStream, asyncio.Task[Any]]], list[ActiveConversationStream]]:
    cancellable_pairs: list[tuple[ActiveConversationStream, asyncio.Task[Any]]] = []
    fallback_handles: list[ActiveConversationStream] = []
    for handle in handles:
        owner = handle.owner
        owner._current_cancel_reason = reason
        owner._current_cancel_message = message
        task = handle.task
        if task is not None and task is not current_task and not task.done():
            task.cancel()
            cancellable_pairs.append((handle, task))
        else:
            fallback_handles.append(handle)
    return cancellable_pairs, fallback_handles


def _collect_pending_shutdown_tasks(
    cancellable_pairs: list[tuple[ActiveConversationStream, asyncio.Task[Any]]],
) -> tuple[list[ActiveConversationStream], list[ActiveConversationStream]]:
    finished_handles: list[ActiveConversationStream] = []
    pending_after_grace: list[ActiveConversationStream] = []
    for handle, task in cancellable_pairs:
        if task.done():
            finished_handles.append(handle)
        else:
            pending_after_grace.append(handle)
    return finished_handles, pending_after_grace


async def _flush_shutdown_fallback_streams(
    *,
    handles: list[ActiveConversationStream],
    active_log: logging.Logger,
) -> tuple[int, list[dict[str, Any]]]:
    direct_flush_count = 0
    preservation_records: list[dict[str, Any]] = []
    for handle in handles:
        try:
            flushed, flush_result = await _flush_stream_directly(handle)
            if flushed:
                direct_flush_count += 1
                preservation_records.append(_extract_preservation_record(handle=handle, flush_result=flush_result))
        except Exception as exc:  # pragma: no cover - defensive best-effort shutdown path
            preservation_records.append(_extract_preservation_record(handle=handle, flush_result=None, error=exc))
            active_log.warning(
                "[ActiveConversationStreams] backend_shutdown direct flush failed stream=%s execution=%s: %s",
                handle.stream_id,
                handle.execution_id,
                exc,
            )
    return direct_flush_count, preservation_records


async def interrupt_active_conversation_streams_for_backend_shutdown(
    *,
    reason: str,
    message: str,
    timeout: float,
    log: logging.Logger | None = None,
    excluded_stream_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Interrupt live ConversationService streams before application teardown.

    This registry is intentionally an orchestration shim only: it does not write
    history directly. It annotates the live stream owner with the shutdown reason
    and then lets ``ConversationStreamMixin._flush_cancelled_stream_state`` route
    through ``persist_cancelled_stream_state`` / journal / canonical transcript
    owners.
    """

    active_log = log or logger
    excluded_ids = {
        str(stream_id).strip()
        for stream_id in (excluded_stream_ids or set())
        if str(stream_id).strip()
    }
    handles = [
        handle
        for handle in list_active_conversation_streams()
        if str(handle.stream_id) not in excluded_ids
    ]
    if not handles:
        result = _empty_shutdown_interrupt_result(reason=reason, timeout=timeout)
        result["excluded_stream_count"] = len(excluded_ids)
        return result

    cancellable_pairs, fallback_handles = _mark_shutdown_cancellable_streams(
        handles=handles,
        current_task=asyncio.current_task(),
        reason=reason,
        message=message,
    )
    timeout_seconds = max(0.0, float(timeout or 0.0))
    if cancellable_pairs and timeout_seconds > 0:
        await asyncio.wait([task for _handle, task in cancellable_pairs], timeout=timeout_seconds)

    finished_handles, pending_after_grace = _collect_pending_shutdown_tasks(cancellable_pairs)
    finished_preservation_records = [
        _extract_preservation_record(
            handle=handle,
            flush_result=(handle.turn_runtime.preservation_receipt if handle.turn_runtime is not None else None),
        )
        for handle in finished_handles
    ]
    direct_flush_count, direct_preservation_records = await _flush_shutdown_fallback_streams(
        handles=[*fallback_handles, *pending_after_grace],
        active_log=active_log,
    )
    preservation_records = [*finished_preservation_records, *direct_preservation_records]

    state_preservation_gate = _build_state_preservation_gate(
        handles=handles,
        preservation_records=preservation_records,
    )

    active_log.info(
        "[ActiveConversationStreams] backend_shutdown active=%s cancelled_tasks=%s finished=%s pending_after_grace=%s direct_flush=%s state_preservation=%s",
        len(handles),
        len(cancellable_pairs),
        len(finished_handles),
        len(pending_after_grace),
        direct_flush_count,
        state_preservation_gate["status"],
    )
    return {
        "status": "ok",
        "reason": reason,
        "active_count": len(handles),
        "cancelled_task_count": len(cancellable_pairs),
        "finished_count": len(finished_handles),
        "pending_after_grace_count": len(pending_after_grace),
        "pending_after_grace_stream_ids": [handle.stream_id for handle in pending_after_grace],
        "direct_flush_count": direct_flush_count,
        "timeout_seconds": timeout_seconds,
        "state_preservation_gate": state_preservation_gate,
        "excluded_stream_count": len(excluded_ids),
    }


__all__ = [
    "ActiveConversationStream",
    "get_active_conversation_stream_count",
    "interrupt_active_conversation_streams_for_backend_shutdown",
    "list_active_conversation_streams",
    "register_active_conversation_stream",
    "unregister_active_conversation_stream",
]
