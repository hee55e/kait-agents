from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from kait_os_main.core.common.content import (
    UniversalContent,
    extract_provider_preserved_assistant_content_from_metadata,
)
from kait_os_main.services.conversation.flow import (
    build_current_turn_truth_canonical_turn_transcript,
    build_turn_truth_metadata,
    collect_unresolved_tool_turn_ids,
    resolve_assistant_content_from_canonical_turn_transcript,
    resolve_more_complete_stream_output,
)
from kait_os_main.services.conversation.flow import (
    has_visible_content as _has_visible_content,
)
from kait_os_main.services.execution.journal_writer import append_execution_event
from kait_os_main.utils.json_utils import clone_json_value
from kait_os_main.utils.logger import mask_identifier

from .persistence_stream_progress_boundary import (
    persist_personal_interrupted_canonical_boundary as _persist_personal_interrupted_canonical_boundary_impl,
)
from .persistence_stream_progress_failsafe import (
    build_personal_persistence_failsafe_metadata as _build_personal_persistence_failsafe_metadata_impl,
)
from .persistence_stream_progress_failsafe import (
    persist_personal_session_failsafe as _persist_personal_session_failsafe_impl,
)
from .persistence_stream_progress_journal import append_assistant_stream_progress_checkpoint

logger = logging.getLogger(__name__)



def _get_stream_progress_recovery_session_factory():
    from kait_os_main.db_models.database import AsyncSessionLocal

    return AsyncSessionLocal


async def _append_assistant_stream_progress_checkpoint(
    *,
    db,
    session_id: UUID,
    ai_instance_id: Any,
    user_id: Any,
    message_id: Any,
    content_payload: Any,
    metadata_payload: dict[str, Any],
    canonical_turn_transcript: list[dict[str, Any]] | None,
    processing_time_ms: int | None,
    source: str,
    projection_coverage_receipts: list[dict[str, Any]] | None = None,
    phases_ms: dict[str, float] | None = None,
    projection_admission: dict[str, Any] | None = None,
) -> Any:
    return await append_assistant_stream_progress_checkpoint(
        append_execution_event_fn=append_execution_event,
        db=db,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        user_id=user_id,
        message_id=message_id,
        content_payload=content_payload,
        metadata_payload=metadata_payload,
        canonical_turn_transcript=canonical_turn_transcript,
        processing_time_ms=processing_time_ms,
        source=source,
        projection_coverage_receipts=projection_coverage_receipts,
        phases_ms=phases_ms,
        projection_admission=projection_admission,
    )


def _projection_admission_refusal_reason(projection_admission: Any) -> str | None:
    """Reason the ledger declined to project this checkpoint, when it said so.

    A refusal is not a failed write: the event is committed and the writer chose
    not to project it. The journal records a ``skipped`` admission receipt on the
    row, and the caller needs the reason to tell "retry later" apart from
    "another execution owns the session tail now", which no retry can undo.

    Both checkpoint paths (interrupt boundary and persistence failsafe) report
    this reason, so they read it through this one function instead of each
    re-deriving it from the receipt dict.
    """
    if not isinstance(projection_admission, dict):
        return None
    status = str(projection_admission.get("status") or "").strip().lower()
    if status and status != "skipped":
        return None
    return str(projection_admission.get("reason") or "").strip() or None


def _log_checkpoint_skip(gate: str, **fields: Any) -> None:
    """Name the gate that stopped a stream-progress checkpoint.

    Every early return in this path used to be silent, so a turn could end with
    its final content missing from the assistant row the UI reads while nothing
    appeared in the logs. Exceptions here are already reported by the caller;
    these boolean gates were the blind spot.
    """
    logger.warning(
        "[StreamProgressPersistence] checkpoint_skipped gate=%s %s",
        gate,
        " ".join(f"{key}={value}" for key, value in fields.items()),
    )


def _has_renderable_segments(segments: Any) -> bool:
    if not isinstance(segments, list) or not segments:
        return False
    for segment in segments:
        if not isinstance(segment, dict):
            continue
        for key in ("content", "text", "output", "result", "message", "data"):
            value = segment.get(key)
            if _has_visible_content(value):
                return True
            if isinstance(value, dict) and value:
                return True
        segment_type = str(segment.get("type") or "").strip().lower()
        if segment_type:
            return True
    return False


def _merge_fallback_metadata_for_stream_progress(
    metadata_payload: dict[str, Any],
    fallback_metadata: dict[str, Any] | None,
) -> dict[str, Any]:
    if not isinstance(fallback_metadata, dict) or not fallback_metadata:
        return metadata_payload
    merged = clone_json_value(metadata_payload) if isinstance(metadata_payload, dict) else {}
    for key, value in clone_json_value(fallback_metadata).items():
        if key == "tool_logs":
            continue
        if value in (None, "", []):
            continue
        existing = merged.get(key)
        if existing in (None, "", []):
            merged[key] = value
    return merged


def _resolve_more_complete_optional_stream_content(
    current: Any,
    fallback: Any,
) -> Any:
    if not _has_visible_content(fallback):
        return current
    if not _has_visible_content(current):
        return fallback
    return resolve_more_complete_stream_output(
        full_ai_response=current,
        ui_response_stream=fallback,
    )


def _collect_stream_progress_payloads(
    *,
    owner,
    stream_handler,
    metadata_overrides: dict[str, Any] | None,
    fallback_cognitive_segments: list[dict[str, Any]] | None,
    fallback_metadata: dict[str, Any] | None,
    fallback_final_response: Any,
    fallback_ui_stream: Any,
) -> tuple[dict[str, Any], Any, list[dict[str, Any]] | None]:
    metadata_payload = clone_json_value(stream_handler.metadata) if isinstance(stream_handler.metadata, dict) else {}
    metadata_payload = _merge_fallback_metadata_for_stream_progress(metadata_payload, fallback_metadata)
    last_cognitive_segments = (
        clone_json_value(stream_handler.last_cognitive_segments)
        if isinstance(getattr(stream_handler, "last_cognitive_segments", None), list)
        else None
    )
    if not last_cognitive_segments and isinstance(fallback_cognitive_segments, list):
        last_cognitive_segments = clone_json_value(fallback_cognitive_segments)
    # The raw snapshot log is dropped from the durable payload further down
    # whenever materialized `cognitiveSegments` exist, and `last_cognitive_segments`
    # is exactly the newest snapshot that materialization would select. Cloning and
    # re-normalizing the whole retained log to produce a value we then discard is
    # the dominant cost of this checkpoint, and it runs on the worker event loop
    # between token deliveries. So only carry the raw log when it is the sole
    # source of the materialized segments.
    raw_cognitive_segments_log = getattr(stream_handler, "cognitive_segments_log", None)
    cognitive_segments_log = (
        clone_json_value(raw_cognitive_segments_log)
        if not last_cognitive_segments and isinstance(raw_cognitive_segments_log, list)
        else None
    )
    attach_trace_identity = getattr(owner, "_attach_current_trace_identity", None)
    if callable(attach_trace_identity):
        metadata_payload = attach_trace_identity(response_metadata=metadata_payload)
    if isinstance(metadata_overrides, dict) and metadata_overrides:
        metadata_payload.update(clone_json_value(metadata_overrides))
    metadata_payload.pop("tool_logs", None)
    metadata_payload = build_turn_truth_metadata(
        last_cognitive_segments,
        base_metadata=metadata_payload,
        cognitive_segments_log=cognitive_segments_log,
        # This checkpoint runs on the worker event loop every few seconds, and
        # `cognitive_segments_log` above is a private clone of a log the
        # StreamHandler already keeps normalized.  Declaring that lets the
        # normalizer skip a full deep-copy rebuild of every retained snapshot.
        assume_owned_normalized_log=True,
    )
    # The raw snapshot log is O(turn²) (measured 148MB of a 159MB checkpoint on
    # a long tool-recursion turn) and is write-only downstream: journal recovery
    # strips it and Studio never reads it. The materialized `cognitiveSegments`
    # produced by build_turn_truth_metadata carries the render/recovery truth,
    # so the raw log is dropped from durable checkpoint payloads whenever that
    # materialized truth exists.
    if metadata_payload.get("cognitiveSegments"):
        metadata_payload.pop("cognitive_segments_log", None)
    boundary_response = _resolve_stream_progress_boundary_response(
        stream_handler=stream_handler,
        metadata_payload=metadata_payload,
        fallback_final_response=fallback_final_response,
        fallback_ui_stream=fallback_ui_stream,
    )
    return metadata_payload, boundary_response, last_cognitive_segments


def _resolve_stream_progress_boundary_response(
    *,
    stream_handler,
    metadata_payload: dict[str, Any],
    fallback_final_response: Any,
    fallback_ui_stream: Any,
) -> Any:
    full_stream_response = _resolve_more_complete_optional_stream_content(
        getattr(stream_handler, "full_ai_response", None),
        fallback_final_response,
    )
    ui_stream = _resolve_more_complete_optional_stream_content(
        getattr(stream_handler, "ui_response_stream", None),
        fallback_ui_stream,
    )
    preserved_content = extract_provider_preserved_assistant_content_from_metadata(metadata_payload)
    if _has_visible_content(preserved_content):
        return preserved_content
    return resolve_more_complete_stream_output(
        full_ai_response=full_stream_response,
        ui_response_stream=ui_stream,
    )


def _build_stream_progress_transcript(
    *,
    metadata_payload: dict[str, Any],
    boundary_response: Any,
    session_id: UUID,
    source: str,
) -> tuple[list[dict[str, Any]] | None, Any] | None:
    canonical_turn_transcript = build_current_turn_truth_canonical_turn_transcript(
        metadata_payload=metadata_payload,
        assistant_output=boundary_response,
        interrupt_reason=str(
            metadata_payload.get("interrupt_reason")
            or metadata_payload.get("reason")
            or "interrupted"
        )
        if bool(metadata_payload.get("interrupted"))
        else None,
        allow_unresolved_tool_turns=not bool(metadata_payload.get("interrupted")),
    )
    unresolved_tool_turn_ids = collect_unresolved_tool_turn_ids(canonical_turn_transcript)
    if unresolved_tool_turn_ids and not bool(metadata_payload.get("interrupted")):
        logger.warning(
            "[StreamProgressPersistence] Skipping non-terminal assistant stream progress with unresolved tool turn(s): "
            "session=%s source=%s unresolved_tool_turn_ids=%s",
            mask_identifier(str(session_id)),
            source,
            unresolved_tool_turn_ids,
        )
        return None
    boundary_response = resolve_assistant_content_from_canonical_turn_transcript(
        canonical_turn_transcript=canonical_turn_transcript,
        fallback_content=boundary_response,
    )
    return canonical_turn_transcript, boundary_response


def _append_verified_occurrence_receipts_to_request_carrier(
    owner: Any,
    receipts: list[dict[str, Any]],
) -> None:
    request_input_data = getattr(owner, "_current_request_input_data", None)
    if not isinstance(request_input_data, dict):
        return
    carrier = request_input_data.get("recursion_occurrence_receipts")
    if not isinstance(carrier, list):
        return
    for receipt in receipts:
        if isinstance(receipt, dict) and receipt.get("coverage_verified") is True:
            carrier.append(clone_json_value(receipt))


async def persist_personal_interrupted_canonical_boundary(
    owner,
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
    return await _persist_personal_interrupted_canonical_boundary_impl(
        owner,
        session_id=session_id,
        request=request,
        metadata_overrides=metadata_overrides,
        fallback_final_response=fallback_final_response,
        fallback_ui_stream=fallback_ui_stream,
        fallback_cognitive_segments=fallback_cognitive_segments,
        fallback_metadata=fallback_metadata,
        projection_coverage_receipts=projection_coverage_receipts,
    )


def build_personal_persistence_failsafe_metadata(
    *,
    response_metadata: dict[str, Any] | None,
    override_cognitive_segments: list[dict[str, Any]] | None,
    interrupt_reason: str | None,
    error: Exception,
) -> dict[str, Any]:
    return _build_personal_persistence_failsafe_metadata_impl(
        response_metadata=response_metadata,
        override_cognitive_segments=override_cognitive_segments,
        interrupt_reason=interrupt_reason,
        error=error,
    )


async def persist_personal_session_failsafe(
    owner,
    *,
    session_id: UUID,
    request,
    full_ai_response: UniversalContent,
    response_metadata: dict[str, Any] | None,
    override_cognitive_segments: list[dict[str, Any]] | None,
    processing_time_ms: int,
    interrupt_reason: str | None,
    error: Exception,
    logger,
) -> bool:
    return await _persist_personal_session_failsafe_impl(
        owner,
        session_id=session_id,
        request=request,
        full_ai_response=full_ai_response,
        response_metadata=response_metadata,
        override_cognitive_segments=override_cognitive_segments,
        processing_time_ms=processing_time_ms,
        interrupt_reason=interrupt_reason,
        error=error,
        logger=logger,
    )
