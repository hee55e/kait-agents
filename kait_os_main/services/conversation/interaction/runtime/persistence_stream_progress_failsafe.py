from __future__ import annotations

from typing import Any
from uuid import UUID

from kait_os_main.core.common.content import UniversalContent


def _runtime():
    from . import persistence_stream_progress

    return persistence_stream_progress


def build_personal_persistence_failsafe_metadata(
    *,
    response_metadata: dict[str, Any] | None,
    override_cognitive_segments: list[dict[str, Any]] | None,
    interrupt_reason: str | None,
    error: Exception,
) -> dict[str, Any]:
    runtime = _runtime()
    metadata_payload = runtime.build_turn_truth_metadata(
        runtime.clone_json_value(override_cognitive_segments)
        if isinstance(override_cognitive_segments, list)
        else None,
        interrupted=True,
        reason=str(interrupt_reason or "persistence_failed"),
        base_metadata=response_metadata,
    )
    metadata_payload.pop("tool_logs", None)
    metadata_payload["persistence_fallback"] = True
    metadata_payload["persistence_error_type"] = type(error).__name__
    metadata_payload["persistence_error_message"] = str(error)
    return metadata_payload


def _materialize_failsafe_turn(
    *,
    owner: Any,
    full_ai_response: UniversalContent,
    response_metadata: dict[str, Any] | None,
    override_cognitive_segments: list[dict[str, Any]] | None,
    interrupt_reason: str | None,
    error: Exception,
) -> tuple[dict[str, Any], Any, list[dict[str, Any]]]:
    runtime = _runtime()
    metadata_payload = build_personal_persistence_failsafe_metadata(
        response_metadata=response_metadata,
        override_cognitive_segments=override_cognitive_segments,
        interrupt_reason=interrupt_reason,
        error=error,
    )
    attach_trace_identity = getattr(owner, "_attach_current_trace_identity", None)
    if callable(attach_trace_identity):
        metadata_payload = attach_trace_identity(response_metadata=metadata_payload)
    stream_handler = getattr(owner, "stream_handler", None)
    preserved = runtime.extract_provider_preserved_assistant_content_from_metadata(
        metadata_payload
    )
    if runtime._has_visible_content(preserved):
        fallback_response = preserved
    else:
        fallback_response = runtime.resolve_more_complete_stream_output(
            full_ai_response=(
                full_ai_response
                if runtime._has_visible_content(full_ai_response)
                else getattr(stream_handler, "full_ai_response", None)
            ),
            ui_response_stream=getattr(stream_handler, "ui_response_stream", None),
        )
    transcript = runtime.build_current_turn_truth_canonical_turn_transcript(
        metadata_payload=metadata_payload,
        assistant_output=fallback_response,
        interrupt_reason=str(
            metadata_payload.get("interrupt_reason")
            or metadata_payload.get("reason")
            or "interrupted"
        )
        if bool(metadata_payload.get("interrupted"))
        else None,
    )
    fallback_response = runtime.resolve_assistant_content_from_canonical_turn_transcript(
        canonical_turn_transcript=transcript,
        fallback_content=fallback_response,
    )
    return metadata_payload, fallback_response, transcript


async def _commit_failsafe_turn(
    *,
    owner: Any,
    session_id: UUID,
    request: Any,
    metadata_payload: dict[str, Any],
    fallback_response: Any,
    canonical_turn_transcript: list[dict[str, Any]],
    processing_time_ms: int,
    log: Any,
) -> bool:
    runtime = _runtime()
    receipts: list[dict[str, Any]] = []
    projection_admission: dict[str, Any] = {}
    factory = runtime._get_stream_progress_recovery_session_factory()
    async with factory() as recovery_db:
        projected_message_id = await runtime._append_assistant_stream_progress_checkpoint(
            db=recovery_db,
            session_id=session_id,
            ai_instance_id=request.ai_instance_id,
            user_id=owner._user_uuid,
            message_id=owner._current_assistant_message_id,
            content_payload=fallback_response,
            metadata_payload=metadata_payload,
            canonical_turn_transcript=canonical_turn_transcript,
            processing_time_ms=processing_time_ms,
            source="conversation_stream_progress_failsafe",
            projection_coverage_receipts=receipts,
            projection_admission=projection_admission,
        )
        await recovery_db.commit()
    if projected_message_id is None or not receipts:
        runtime._log_checkpoint_skip(
            "projection_missing",
            session_id=session_id,
            source="conversation_stream_progress_failsafe",
            projected_message_id=projected_message_id,
            receipt_count=len(receipts),
            committed=True,
            admission_reason=runtime._projection_admission_refusal_reason(
                projection_admission
            ),
        )
        return False
    owner._current_assistant_message_id = projected_message_id
    owner._terminal_persisted = True
    log.warning(
        "[ConversationService] personal persistence failsafe applied: session=%s ai=%s message_id=%s",
        runtime.mask_identifier(session_id),
        runtime.mask_identifier(request.ai_instance_id),
        runtime.mask_identifier(projected_message_id),
    )
    return True


async def persist_personal_session_failsafe(
    owner: Any,
    *,
    session_id: UUID,
    request: Any,
    full_ai_response: UniversalContent,
    response_metadata: dict[str, Any] | None,
    override_cognitive_segments: list[dict[str, Any]] | None,
    processing_time_ms: int,
    interrupt_reason: str | None,
    error: Exception,
    logger: Any,
) -> bool:
    if not owner._user_uuid:
        return False
    metadata, fallback_response, transcript = _materialize_failsafe_turn(
        owner=owner,
        full_ai_response=full_ai_response,
        response_metadata=response_metadata,
        override_cognitive_segments=override_cognitive_segments,
        interrupt_reason=interrupt_reason,
        error=error,
    )
    try:
        return await _commit_failsafe_turn(
            owner=owner,
            session_id=session_id,
            request=request,
            metadata_payload=metadata,
            fallback_response=fallback_response,
            canonical_turn_transcript=transcript,
            processing_time_ms=processing_time_ms,
            log=logger,
        )
    except Exception:
        runtime = _runtime()
        logger.error(
            "[ConversationService] personal persistence failsafe also failed: session=%s ai=%s",
            runtime.mask_identifier(session_id),
            runtime.mask_identifier(request.ai_instance_id),
            exc_info=True,
        )
        return False


__all__ = [
    "build_personal_persistence_failsafe_metadata",
    "persist_personal_session_failsafe",
]
