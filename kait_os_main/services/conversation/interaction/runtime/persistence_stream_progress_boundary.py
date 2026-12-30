from __future__ import annotations

import time
from typing import Any
from uuid import UUID

from kait_os_main.core.common.cognitive_segment import materialize_cognitive_segments_from_metadata


def _runtime():
    from . import persistence_stream_progress

    return persistence_stream_progress


def _prepare_boundary_payloads(
    *,
    owner: Any,
    stream_handler: Any,
    session_id: UUID,
    source: str,
    metadata_overrides: dict[str, Any] | None,
    fallback_final_response: Any,
    fallback_ui_stream: Any,
    fallback_cognitive_segments: list[dict[str, Any]] | None,
    fallback_metadata: dict[str, Any] | None,
    phases_ms: dict[str, float],
) -> tuple[dict[str, Any], Any, list[dict[str, Any]]] | None:
    runtime = _runtime()
    phase_at = time.perf_counter()
    metadata_payload, boundary_response, _ = runtime._collect_stream_progress_payloads(
        owner=owner,
        stream_handler=stream_handler,
        metadata_overrides=metadata_overrides,
        fallback_cognitive_segments=fallback_cognitive_segments,
        fallback_metadata=fallback_metadata,
        fallback_final_response=fallback_final_response,
        fallback_ui_stream=fallback_ui_stream,
    )
    phases_ms["collect"] = (time.perf_counter() - phase_at) * 1000.0
    phase_at = time.perf_counter()
    transcript_result = runtime._build_stream_progress_transcript(
        metadata_payload=metadata_payload,
        boundary_response=boundary_response,
        session_id=session_id,
        source=source,
    )
    phases_ms["transcript"] = (time.perf_counter() - phase_at) * 1000.0
    if transcript_result is None:
        runtime._log_checkpoint_skip("no_transcript", session_id=session_id, source=source)
        return None
    canonical_turn_transcript, boundary_response = transcript_result
    phase_at = time.perf_counter()
    has_renderable_progress = (
        runtime._has_visible_content(boundary_response)
        or runtime._has_renderable_segments(
            materialize_cognitive_segments_from_metadata(metadata_payload)
        )
        or bool(canonical_turn_transcript)
    )
    phases_ms["renderable_check"] = (time.perf_counter() - phase_at) * 1000.0
    if not has_renderable_progress:
        runtime._log_checkpoint_skip("no_renderable_progress", session_id=session_id, source=source)
        return None
    return metadata_payload, boundary_response, canonical_turn_transcript


async def _commit_boundary_checkpoint(
    *,
    owner: Any,
    request: Any,
    user_uuid: Any,
    session_id: UUID,
    source: str,
    metadata_payload: dict[str, Any],
    boundary_response: Any,
    canonical_turn_transcript: list[dict[str, Any]],
    phases_ms: dict[str, float],
) -> tuple[Any, list[dict[str, Any]], dict[str, Any]]:
    runtime = _runtime()
    receipts: list[dict[str, Any]] = []
    projection_admission: dict[str, Any] = {}
    factory = runtime._get_stream_progress_recovery_session_factory()
    phase_at = time.perf_counter()
    async with factory() as recovery_db:
        phases_ms["db_session_open"] = (time.perf_counter() - phase_at) * 1000.0
        phase_at = time.perf_counter()
        projected_message_id = await runtime._append_assistant_stream_progress_checkpoint(
            db=recovery_db,
            session_id=session_id,
            ai_instance_id=request.ai_instance_id,
            user_id=user_uuid,
            message_id=getattr(owner, "_current_assistant_message_id", None),
            content_payload=boundary_response,
            metadata_payload=metadata_payload,
            canonical_turn_transcript=canonical_turn_transcript,
            processing_time_ms=None,
            source=source,
            projection_coverage_receipts=receipts,
            phases_ms=phases_ms,
            projection_admission=projection_admission,
        )
        phases_ms["append_checkpoint"] = (time.perf_counter() - phase_at) * 1000.0
        phase_at = time.perf_counter()
        await recovery_db.commit()
        phases_ms["commit"] = (time.perf_counter() - phase_at) * 1000.0
    return projected_message_id, receipts, projection_admission


def _accept_boundary_projection(
    *,
    owner: Any,
    session_id: UUID,
    source: str,
    projected_message_id: Any,
    receipts: list[dict[str, Any]],
    projection_admission: dict[str, Any],
    projection_coverage_receipts: list[dict[str, Any]] | None,
) -> bool:
    runtime = _runtime()
    if projected_message_id is None or not receipts:
        reason = runtime._projection_admission_refusal_reason(projection_admission)
        runtime._log_checkpoint_skip(
            "projection_missing",
            session_id=session_id,
            source=source,
            projected_message_id=projected_message_id,
            receipt_count=len(receipts),
            committed=True,
            admission_reason=reason,
        )
        return False
    owner._current_assistant_message_id = projected_message_id
    runtime._append_verified_occurrence_receipts_to_request_carrier(owner, receipts)
    if projection_coverage_receipts is not None:
        projection_coverage_receipts.extend(runtime.clone_json_value(receipts))
    return True


async def persist_personal_interrupted_canonical_boundary(
    owner: Any,
    *,
    session_id: UUID,
    request: Any,
    metadata_overrides: dict[str, Any] | None = None,
    fallback_final_response: Any = None,
    fallback_ui_stream: Any = None,
    fallback_cognitive_segments: list[dict[str, Any]] | None = None,
    fallback_metadata: dict[str, Any] | None = None,
    projection_coverage_receipts: list[dict[str, Any]] | None = None,
) -> bool:
    runtime = _runtime()
    source = "conversation_stream_interrupt_boundary"
    user_uuid = getattr(owner, "_user_uuid", None)
    stream_handler = getattr(owner, "stream_handler", None)
    if user_uuid is None or stream_handler is None:
        gate = "no_user_uuid" if user_uuid is None else "no_stream_handler"
        runtime._log_checkpoint_skip(gate, session_id=session_id, source=source)
        return False
    phases_ms: dict[str, float] = {}
    prepared = _prepare_boundary_payloads(
        owner=owner,
        stream_handler=stream_handler,
        session_id=session_id,
        source=source,
        metadata_overrides=metadata_overrides,
        fallback_final_response=fallback_final_response,
        fallback_ui_stream=fallback_ui_stream,
        fallback_cognitive_segments=fallback_cognitive_segments,
        fallback_metadata=fallback_metadata,
        phases_ms=phases_ms,
    )
    if prepared is None:
        return False
    metadata_payload, boundary_response, transcript = prepared
    projected_id, receipts, admission = await _commit_boundary_checkpoint(
        owner=owner,
        request=request,
        user_uuid=user_uuid,
        session_id=session_id,
        source=source,
        metadata_payload=metadata_payload,
        boundary_response=boundary_response,
        canonical_turn_transcript=transcript,
        phases_ms=phases_ms,
    )
    return _accept_boundary_projection(
        owner=owner,
        session_id=session_id,
        source=source,
        projected_message_id=projected_id,
        receipts=receipts,
        projection_admission=admission,
        projection_coverage_receipts=projection_coverage_receipts,
    )


__all__ = ["persist_personal_interrupted_canonical_boundary"]
