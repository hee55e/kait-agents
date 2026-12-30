"""Tool execution orchestration façade."""

from __future__ import annotations

import hashlib
import logging
from collections.abc import AsyncGenerator
from typing import Any
from uuid import UUID

from kait_os_main.core.common.enums import RuntimeTransitionReason, SegmentType
from kait_os_main.core.execution.semantic_durable_ledger import build_semantic_checkpoint_metadata
from kait_os_main.utils.json_utils import clone_json_value, safe_json_dumps
from kait_os_main.core.common.tool_events import (
    OWNER_AUTHORIZATION_SNAPSHOT_DENIED,
    TOOL_EVENT_CALL,
    TOOL_EVENT_ERROR,
    TOOL_EVENT_EXECUTE_ON_CLIENT,
    TOOL_EVENT_RESULT,
)
from kait_os_main.schemas.message import Message
from .continuity_capsule_runtime import apply_continuity_evidence_delta_to_messages

from .tool_barrier_continuity import (
    ToolBarrierCommitRow,
    project_committed_tool_barrier_continuity,
)

from .tool_execution_handlers import (
    handle_execute_on_client_event,
    handle_tool_call_event,
    handle_tool_call_start,
    handle_tool_error_event,
    handle_tool_result_event,
    handle_visual_block_event,
)
from .tool_execution_messages import add_tool_result_to_messages, finalize_batched_tool_results
from .tool_execution_postprocess import (
    apply_orphan_protection,
    build_segments_update_event,
    finalize_tool_execution_batch,
)
from .tool_execution_result_state import normalize_tool_result_event_error_state

from .tool_execution_projection import _build_live_projection_tool_event_data
from .tool_execution_runtime import (
    ToolExecutionRuntime,
    build_id_normalization_context,
    normalize_tool_event_identity,
)

logger = logging.getLogger(__name__)


def _coerce_text_length(value: Any) -> int:
    return len(value) if isinstance(value, str) else 0


def _build_pending_input_injection_stream_data(
    *,
    pending_injection: dict[str, Any],
    recursion_id: str,
) -> dict[str, Any]:
    metadata = pending_injection.get("metadata")
    metadata = dict(metadata) if isinstance(metadata, dict) else {}
    skill_invocation = metadata.get("skill_invocation")
    if isinstance(skill_invocation, dict) and skill_invocation.get("skill_name"):
        user_message = pending_injection.get("user_message")
        text = pending_injection.get("text", "")
        attachments = pending_injection.get("attachments", [])
        delivery = {
            "event_type": "skill_input_injection_stream_preview",
            "source_truth": "backend_model_context_injected_user_message",
            "full_payload_streamed_to_frontend": False,
            "user_message_chars": _coerce_text_length(user_message),
            "text_chars": _coerce_text_length(text),
            "attachments_count": len(attachments) if isinstance(attachments, list) else 0,
        }
        stream_metadata = dict(metadata)
        stream_metadata["input_injection_stream"] = delivery
        skill_name = str(skill_invocation.get("skill_name") or "skill")
        status = str(skill_invocation.get("status") or "inline_ready")
        preview = f"[Skill invoked: {skill_name}; status={status}; body injected into model context]"
        return {
            "user_message": preview,
            "text": preview,
            "attachments": [],
            "inject_as": "user",
            "end_current_turn": False,
            "source_tool": pending_injection.get("source_tool"),
            "metadata": stream_metadata,
            "recursion_id": recursion_id,
            "input_injection_payload_suppressed": True,
        }

    return {
        "user_message": pending_injection.get("user_message"),
        "text": pending_injection.get("text", ""),
        "attachments": pending_injection.get("attachments", []),
        "inject_as": "user",
        "end_current_turn": False,
        "source_tool": pending_injection.get("source_tool"),
        "metadata": pending_injection.get("metadata"),
        "recursion_id": recursion_id,
    }


def _merge_runtime_mounts_into_runtime_state(metadata: Any, *, recursion_state: Any | None = None, processor: Any | None = None) -> None:
    if not isinstance(metadata, dict):
        return
    raw_mounts = metadata.get("runtime_mounts")
    if not isinstance(raw_mounts, list) or not raw_mounts:
        return
    try:
        from kait_os_main.tools.tool_context import get_tool_execution_context, update_tool_execution_context

        current = get_tool_execution_context()
        existing = current.get("runtime_mounts") if isinstance(current, dict) else None
        merged: list[Any] = []
        seen: set[str] = set()
        for item in list(existing or []) + list(raw_mounts):
            if not isinstance(item, dict):
                continue
            alias = str(item.get("alias") or "")
            if not alias or alias in seen:
                continue
            seen.add(alias)
            merged.append(dict(item))
        merge_state = getattr(recursion_state, "merge_runtime_mounts", None)
        if callable(merge_state):
            merged = merge_state(merged or raw_mounts)
        elif recursion_state is not None:
            try:
                setattr(recursion_state, "runtime_mounts", list(merged or raw_mounts))
            except Exception:
                logger.warning(
                    "[ToolExec] Failed to set runtime_mounts on recursion state; "
                    "injected mounts will not be visible to subsequent tool calls",
                    exc_info=True,
                )
        if processor is not None:
            try:
                config = dict(getattr(processor, "config", None) or {})
                existing_config_mounts = config.get("runtime_mounts") if isinstance(config.get("runtime_mounts"), list) else []
                config_merged: list[Any] = []
                config_seen: set[str] = set()
                for item in list(existing_config_mounts or []) + list(merged or raw_mounts):
                    if not isinstance(item, dict):
                        continue
                    alias = str(item.get("alias") or "")
                    if not alias or alias in config_seen:
                        continue
                    config_seen.add(alias)
                    config_merged.append(dict(item))
                if config_merged:
                    config["runtime_mounts"] = config_merged
                    config["mounts"] = config_merged
                    setattr(processor, "config", config)
            except Exception:
                logger.debug("Failed to merge runtime mounts into processor config", exc_info=True)
        if merged:
            update_tool_execution_context({"runtime_mounts": merged, "mounts": merged})
    except Exception:
        logger.debug("Failed to merge runtime mounts into runtime/tool context", exc_info=True)


async def process_tool_execution_events(
    tool_events: list[dict[str, Any]],
    recursion_state: Any,
    processor: Any,
    step: int,
    iteration: int,
    current_group_id: str,
    streaming_enabled: bool,
    segment_recorder: Any | None,
    tool_logs: list[dict[str, Any]],
    messages: list[Message],
    provider: str,
    original_tool_calls: list[dict[str, Any]] | None = None,
    execution_id: str | None = None,
    session_id: str | None = None,
    ai_instance_id: str | None = None,
    user_id: str | None = None,
    turn_id: str | None = None,
    pipeline_state: dict[str, object] | None = None,
    semantic_work_observation: dict[str, Any] | None = None,
    require_durable: bool = False,
) -> AsyncGenerator[str, None]:
    """도구 실행 이벤트를 순회하며 상태/history/stream 이벤트를 반영합니다."""
    runtime = ToolExecutionRuntime(
        recursion_state=recursion_state,
        processor=processor,
        step=step,
        iteration=iteration,
        current_group_id=current_group_id,
        streaming_enabled=streaming_enabled,
        segment_recorder=segment_recorder,
        tool_logs=tool_logs,
        messages=messages,
        provider=provider,
    )
    normalization_context = build_id_normalization_context(original_tool_calls)
    result_closing_event_types = {TOOL_EVENT_RESULT, TOOL_EVENT_ERROR, TOOL_EVENT_EXECUTE_ON_CLIENT}
    tool_barrier_execution_id = _normalize_valid_uuid_text(execution_id)

    debug_enabled = logger.isEnabledFor(logging.DEBUG)
    prepared_events: list[tuple[Any, dict[str, Any], str | None, str]] = []
    for idx, event in enumerate(tool_events or []):
        if debug_enabled:
            logger.debug("[ToolExec] Processing event #%s: type=%s", idx, event.get("event"))

        event_type = event.get("event")
        event_data = event.get("data", {})
        if event_type in result_closing_event_types:
            tool_call_id, tool_name = normalize_tool_event_identity(event_data, normalization_context)
            if event_data.get("tool_call_id_mismatch_rejected"):
                logger.error(
                    "[ToolExec] Dropping rejected foreign tool result: type=%s tool=%s",
                    event_type,
                    tool_name,
                )
                continue
            if tool_call_id:
                if tool_call_id in runtime.processed_tool_call_ids:
                    # Idempotency: two result-closing events resolving to the SAME
                    # tool_call_id within one batch must not each append a tool row /
                    # tool_log / recursion_state entry.  This is reachable when a model
                    # emits two identical text-format tool calls and tool_rescue mints
                    # the same rescued_{name}_{hash(args)} id for both (the intra-batch
                    # uniqueness guard is a no-op for rescued text content).
                    # processed_tool_call_ids is per-batch (runtime is rebuilt each
                    # call), so this never suppresses the same id legitimately reused
                    # across separate iterations.
                    logger.warning(
                        "[ToolExec] Skipping duplicate result for already-processed tool_call_id=%s tool=%s",
                        tool_call_id,
                        tool_name,
                    )
                    continue
                runtime.processed_tool_call_ids.add(tool_call_id)
        else:
            tool_call_id = event_data.get("tool_call_id") or event_data.get("id")
            tool_name = event_data.get("tool_name") or event_data.get("name") or "unknown"

        prepared_events.append((event_type, event_data, tool_call_id, str(tool_name or "unknown")))

    committed_tool_barriers: list[
        tuple[str | None, dict[str, object], ToolBarrierCommitRow]
    ] = []
    if require_durable and not tool_barrier_execution_id:
        raise RuntimeError("tool settlement requires a durable execution identity")
    if tool_barrier_execution_id:
        barrier_events = [
            (event_type, event_data)
            for event_type, event_data, _tool_call_id, _tool_name in prepared_events
            if str(event_type or "").strip() in _TOOL_BARRIER_EVENT_TYPES
        ]
        barrier_rows = await _append_tool_barrier_checkpoints_if_possible(
            events=barrier_events,
            execution_id=tool_barrier_execution_id,
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            user_id=user_id,
            turn_id=turn_id,
            step=step,
            iteration=iteration,
            group_id=current_group_id,
            processor_name=str(getattr(processor, "name", "") or ""),
            semantic_work_observation=semantic_work_observation,
            require_durable=require_durable,
        )
        committed_tool_barriers = [
            (event_type, event_data, row)
            for (event_type, event_data), row in zip(barrier_events, barrier_rows, strict=False)
            if row is not None
        ]

    project_committed_tool_barrier_continuity(
        committed_tool_barriers=committed_tool_barriers,
        pipeline_state=pipeline_state,
        messages=messages,
        execution_id=tool_barrier_execution_id,
        step=step,
        iteration=iteration,
        group_id=current_group_id,
        apply_delta=apply_continuity_evidence_delta_to_messages,
    )

    for event_type, event_data, tool_call_id, tool_name in prepared_events:
        outcome = await _dispatch_event(runtime, event_type, event_data, tool_call_id, tool_name)
        if outcome.events:
            for event_json in outcome.events:
                yield event_json
        if outcome.should_stop:
            return

    apply_orphan_protection(runtime, original_tool_calls, tool_events or [])
    finalize_tool_execution_batch(runtime)

    for pending_injection in runtime.pending_input_injections:
        injected_user_message = pending_injection.get("user_message")
        injected_message = Message.user(injected_user_message)
        metadata = pending_injection.get("metadata")
        if isinstance(metadata, dict) and metadata:
            _merge_runtime_mounts_into_runtime_state(metadata, recursion_state=runtime.recursion_state, processor=runtime.processor)
            message_metadata = dict(metadata)
            if isinstance(message_metadata.get("skill_invocation"), dict):
                message_metadata.update(
                    {
                        "is_meta": True,
                        "visibility": "model_context",
                        "user_visible_projection": False,
                        "input_injection_owner": "skill",
                        "exclude_from_compaction_original_user_prompt": True,
                    }
                )
            injected_message.metadata = message_metadata
        runtime.messages.append(injected_message)
        update_message_count = getattr(runtime.recursion_state, "update_message_count", None)
        if callable(update_message_count):
            update_message_count(len(runtime.messages))
        if runtime.streaming_enabled:
            yield safe_json_dumps(
                {
                    "event": "input_injection",
                    "data": _build_pending_input_injection_stream_data(
                        pending_injection=pending_injection,
                        recursion_id=runtime.recursion_state.recursion_id,
                    ),
                }
            )

    segments_update = build_segments_update_event(runtime)
    if segments_update:
        yield segments_update


_TOOL_BARRIER_EVENT_TYPES = frozenset(
    {
        "tool_call_start",
        TOOL_EVENT_CALL,
        TOOL_EVENT_RESULT,
        TOOL_EVENT_ERROR,
        TOOL_EVENT_EXECUTE_ON_CLIENT,
    }
)


def _normalize_optional_text(value: Any) -> str | None:
    normalized = str(value or "").strip()
    return normalized or None


def _normalize_valid_uuid_text(value: Any) -> str | None:
    normalized = _normalize_optional_text(value)
    if not normalized:
        return None
    try:
        return str(UUID(normalized))
    except (TypeError, ValueError, AttributeError):
        return None


def _tool_barrier_identity(event_type: str | None, event_data: dict[str, Any]) -> tuple[str | None, str | None]:
    tool_call_id = event_data.get("tool_call_id") or event_data.get("tool_use_id") or event_data.get("id")
    tool_name = event_data.get("tool_name") or event_data.get("name")
    return _normalize_optional_text(tool_call_id), _normalize_optional_text(tool_name)


def _tool_barrier_payload(event_type: str, event_data: dict[str, Any], *, step: int, iteration: int, group_id: str, processor_name: str, semantic_work_observation: dict[str, Any] | None = None) -> dict[str, Any]:
    tool_call_id, tool_name = _tool_barrier_identity(event_type, event_data)
    metadata = build_semantic_checkpoint_metadata(
        event_type=event_type,
        reason=RuntimeTransitionReason.TOOL_BARRIER_COMMITTED,
        extra={"tool_barrier": True},
    )
    if event_type == TOOL_EVENT_RESULT:
        tool_result_content = event_data.get("result")
        if tool_result_content is None and "output" in event_data:
            tool_result_content = event_data.get("output")
        normalize_tool_result_event_error_state(event_data, tool_result_content=tool_result_content)

    # Re-entry snapshots rebuild the same expandable tool block contract as the
    # uninterrupted SSE path. Persist the already bounded/public live projection,
    # not only tool identity/status; otherwise refresh can recover just a tool name
    # with no request/result body to expand. Canonical full result ownership stays
    # with tool/history owners, while this journal checkpoint remains capped by the
    # live projection sanitizer.
    projected_event_data = _build_live_projection_tool_event_data(event_data)
    payload: dict[str, Any] = {
        "tool_call_id": tool_call_id,
        "tool_name": tool_name,
        "step": step,
        "iteration": iteration,
        "group_id": group_id,
        "recursion_occurrence_group": (
            event_data.get("recursion_occurrence_group") or group_id
        ),
        "recursion_occurrence_index": event_data.get("recursion_occurrence_index"),
        "processor_name": processor_name or None,
        "metadata": metadata,
    }
    for key in (
        "arguments",
        "tool_args",
        "result",
        "output",
        "status",
        "error",
        "error_code",
        "output_type",
        "hide_tool_call",
        "saved_images",
        "saved_videos",
        "saved_audios",
        "artifact_data",
        "stream_payload_sanitized",
        "stream_projection_full_result_ssot",
        "stream_payload_policy",
        "tool_result_budget",
    ):
        if projected_event_data.get(key) is not None:
            payload[key] = projected_event_data.get(key)
    # This proof is a separate server-generated producer argument. An identically
    # named field in tool data/metadata is never accepted as budget evidence.
    if semantic_work_observation is not None:
        payload['semantic_work_budget_observation'] = clone_json_value(semantic_work_observation)
    if event_type in {TOOL_EVENT_RESULT, TOOL_EVENT_ERROR, TOOL_EVENT_EXECUTE_ON_CLIENT}:
        payload["status"] = "error" if event_type == TOOL_EVENT_ERROR or event_data.get("is_error") else payload.get("status", "completed")
    if event_type == TOOL_EVENT_ERROR or event_data.get("is_error"):
        payload["error_code"] = event_data.get("error_code")
        payload["error"] = event_data.get("error") or event_data.get("message")
        if (
            event_type == TOOL_EVENT_ERROR
            and event_data.get("server_pre_dispatch_denial") is True
            and payload["error_code"] == OWNER_AUTHORIZATION_SNAPSHOT_DENIED
        ):
            payload["server_pre_dispatch_denial"] = True
    return {key: clone_json_value(value) for key, value in payload.items() if value is not None}


def _tool_barrier_idempotency_key(
    *,
    execution_id: str,
    event_type: str,
    event_data: dict[str, Any],
    step: int,
    iteration: int,
    group_id: str,
) -> str:
    tool_call_id, tool_name = _tool_barrier_identity(event_type, event_data)
    digest = hashlib.sha1(
        safe_json_dumps(
            {
                "event_type": event_type,
                "tool_call_id": tool_call_id,
                "tool_name": tool_name,
                "step": step,
                "iteration": iteration,
                "group_id": group_id,
            },
            sort_keys=True,
            ensure_ascii=False,
        ).encode("utf-8"),
        usedforsecurity=False,
    ).hexdigest()[:16]
    return ":".join(["tool_barrier", execution_id, event_type, tool_call_id or tool_name or "unknown", digest])


async def _append_tool_barrier_checkpoint_if_possible(
    *,
    event_type: Any,
    event_data: dict[str, Any],
    execution_id: str | None,
    session_id: str | None,
    ai_instance_id: str | None,
    user_id: str | None,
    turn_id: str | None,
    step: int,
    iteration: int,
    group_id: str,
    processor_name: str,
    require_durable: bool = False,
    semantic_work_observation: dict[str, Any] | None = None,
) -> list[Any]:
    return await _append_tool_barrier_checkpoints_if_possible(
        events=[(event_type, event_data)],
        execution_id=execution_id,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        user_id=user_id,
        turn_id=turn_id,
        step=step,
        iteration=iteration,
        group_id=group_id,
        processor_name=processor_name,
        require_durable=require_durable,
        semantic_work_observation=semantic_work_observation,
    )


async def _append_tool_barrier_checkpoints_if_possible(
    *,
    events: list[tuple[Any, dict[str, Any]]],
    semantic_work_observation: dict[str, Any] | None = None,
    execution_id: str | None,
    session_id: str | None,
    ai_instance_id: str | None,
    user_id: str | None,
    turn_id: str | None,
    step: int,
    iteration: int,
    group_id: str,
    processor_name: str,
    require_durable: bool = False,
) -> list[Any]:
    normalized_execution_id = _normalize_valid_uuid_text(execution_id)
    if not normalized_execution_id:
        if require_durable:
            raise RuntimeError("tool barrier requires a durable execution identity")
        return []

    journal_events: list[dict[str, Any]] = []
    for event_type, event_data in events:
        normalized_event_type = _normalize_optional_text(event_type)
        if not normalized_event_type or normalized_event_type not in _TOOL_BARRIER_EVENT_TYPES:
            continue
        journal_events.append(
            {
                "execution_id": normalized_execution_id,
                "event_type": normalized_event_type,
                "data": _tool_barrier_payload(
                    normalized_event_type,
                    event_data,
                    step=step,
                    iteration=iteration,
                    group_id=group_id,
                    processor_name=processor_name,
                    semantic_work_observation=semantic_work_observation,
                ),
                "session_id": _normalize_optional_text(session_id),
                "ai_instance_id": _normalize_optional_text(ai_instance_id),
                "user_id": _normalize_optional_text(user_id),
                "turn_id": _normalize_optional_text(turn_id),
                "source": "recursion_tool_barrier",
                "transition_reason": RuntimeTransitionReason.TOOL_BARRIER_COMMITTED,
                "idempotency_key": _tool_barrier_idempotency_key(
                    execution_id=normalized_execution_id,
                    event_type=normalized_event_type,
                    event_data=event_data,
                    step=step,
                    iteration=iteration,
                    group_id=group_id,
                ),
            }
        )

    if not journal_events:
        if require_durable:
            raise RuntimeError("durable tool barrier requires an admissible event")
        return []

    from kait_os_main.core.runtime.service_ports import append_execution_journal_events_isolated

    try:
        rows = await append_execution_journal_events_isolated(events=journal_events)
    except ValueError as exc:
        message = str(exc)
        if "requires existing ExecutionState" not in message:
            raise
        if require_durable:
            raise RuntimeError(
                "durable tool barrier requires an existing ExecutionState owner"
            ) from exc
        logger.warning(
            "[ToolExec] Skipping tool barrier journal checkpoint without owner ExecutionState: %s",
            exc,
            exc_info=logger.isEnabledFor(logging.DEBUG),
        )
        return []

    committed_rows = list(rows) if isinstance(rows, (list, tuple)) else []
    if require_durable and (
        len(committed_rows) != len(journal_events)
        or any(row is None for row in committed_rows)
    ):
        raise RuntimeError("durable tool barrier append did not return a commit receipt")
    return committed_rows


async def _dispatch_event(
    runtime: ToolExecutionRuntime,
    event_type: str | None,
    event_data: dict[str, Any],
    tool_call_id: str | None,
    tool_name: str,
):
    """event type에 따른 핸들러를 선택/실행합니다."""
    if event_type == "tool_call_start":
        return handle_tool_call_start(runtime, event_data)
    if event_type == TOOL_EVENT_CALL:
        return handle_tool_call_event(runtime, event_data)
    if event_type == SegmentType.VISUAL_BLOCK.value:
        return handle_visual_block_event(runtime, event_data)
    if event_type == TOOL_EVENT_EXECUTE_ON_CLIENT:
        return await handle_execute_on_client_event(runtime, event_data, tool_call_id, tool_name)
    if event_type == TOOL_EVENT_RESULT:
        return handle_tool_result_event(runtime, event_data)
    if event_type == TOOL_EVENT_ERROR:
        return handle_tool_error_event(runtime, event_data)

    from .tool_execution_handlers import HandlerOutcome

    return HandlerOutcome()


__all__ = [
    "add_tool_result_to_messages",
    "finalize_batched_tool_results",
    "process_tool_execution_events",
]
