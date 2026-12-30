from __future__ import annotations

from fastapi import HTTPException

from kait_os_main.crud.execution import crud_execution_state
from kait_os_main.core.common.content import ensure_ucf
from kait_os_main.core.common.metadata_persistence import strip_parsed_attachment_metadata
from kait_os_main.core.common.repositories.message_repository import MessageRepository
from kait_os_main.schemas.conversation import SaveInterruptedMessageRequest
from kait_os_main.services.conversation.flow import (
    build_interrupted_ai_metadata,
    build_interrupted_truth_canonical_turn_transcript,
)

from .interrupted_ops import (
    is_duplicate_interrupted_response,
    load_latest_session_message,
    resolve_interrupted_reconciliation_anchor,
    save_interrupted_turn,
    try_complete_existing_interrupted_turn,
    try_complete_pending_user_message,
)
from ..flows.session_sync import publish_session_sync_event


async def _prepare_interrupted_turn_context(
    service,
    *,
    session_id,
    user_message,
    ai_content,
    cognitive_segments,
    interrupt_reason,
):
    ai_ucf = ensure_ucf(ai_content)
    user_ucf = ensure_ucf(user_message) if user_message is not None else None
    last_message = None
    anchor_message = None

    if user_ucf is not None:
        last_message = await load_latest_session_message(
            service.db,
            session_id=session_id,
            user_id=service.user_id,
        )
        anchor_message = await resolve_interrupted_reconciliation_anchor(
            service.db,
            session_id=session_id,
            user_id=service.user_id,
            last_message=last_message,
        )

    trace_source_message = anchor_message or last_message
    trace_metadata = (
        trace_source_message.message_metadata
        if trace_source_message is not None
        and isinstance(getattr(trace_source_message, "message_metadata", None), dict)
        else None
    )
    ai_metadata = build_interrupted_ai_metadata(
        cognitive_segments,
        reason=interrupt_reason,
        trace_metadata=trace_metadata,
    )
    canonical_turn_transcript = build_interrupted_truth_canonical_turn_transcript(
        metadata_payload=ai_metadata,
        assistant_output=ai_ucf,
        collapse_assistant_rows=True,
    )
    return ai_ucf, user_ucf, anchor_message, ai_metadata, canonical_turn_transcript


async def _try_reconcile_interrupted_turn(
    service,
    *,
    repo,
    session_id,
    anchor_message,
    user_ucf,
    ai_ucf,
    ai_instance_id,
    user_metadata,
    ai_metadata,
    canonical_turn_transcript,
    processing_time_ms,
) -> dict | None:
    if user_ucf is None:
        return None

    if is_duplicate_interrupted_response(last_message=anchor_message, ai_ucf=ai_ucf):
        service.logger.info(
            "[save_interrupted_message] Already saved interrupted response for session %s",
            session_id,
        )
        return {"status": "already_saved", "session_id": str(session_id)}

    shared_kwargs = {
        "db": service.db,
        "repo": repo,
        "logger": service.logger,
        "session_id": session_id,
        "user_id": service.user_id,
        "last_message": anchor_message,
        "user_ucf": user_ucf,
        "ai_ucf": ai_ucf,
        "ai_instance_id": ai_instance_id,
        "user_metadata": user_metadata,
        "ai_metadata": ai_metadata,
        "canonical_turn_transcript": canonical_turn_transcript,
        "processing_time_ms": processing_time_ms,
    }
    if await try_complete_pending_user_message(**shared_kwargs):
        return {"status": "saved", "session_id": str(session_id)}
    if await try_complete_existing_interrupted_turn(**shared_kwargs):
        return {"status": "saved", "session_id": str(session_id)}
    return None


async def save_interrupted_message(service, payload: SaveInterruptedMessageRequest) -> dict:
    session_id = payload.session_id
    user_message = payload.user_message
    ai_content = payload.content
    ai_instance_id = payload.ai_instance_id
    cognitive_segments = payload.cognitive_segments or []
    user_metadata = payload.user_metadata
    interrupt_reason = payload.reason
    normalized_user_metadata = strip_parsed_attachment_metadata(user_metadata)
    if normalized_user_metadata is not user_metadata:
        service.logger.info("[save_interrupted_message] Dropping deprecated parsed_attachments metadata from payload")
    user_metadata = normalized_user_metadata
    processing_time_ms = payload.processing_time_ms

    service.logger.info("Saving interrupted turn for session %s", session_id)
    active_executions = await crud_execution_state.get_active_executions_for_session(
        service.db,
        session_id=session_id,
        user_id=service.user_id,
    )
    if active_executions:
        service.logger.info(
            "[save_interrupted_message] Skip interrupted save while execution is still active: session=%s active=%s",
            session_id,
            len(active_executions),
        )
        return {"status": "active_execution", "session_id": str(session_id)}
    repo = MessageRepository(service.db)

    try:
        ai_ucf, user_ucf, anchor_message, ai_metadata, canonical_turn_transcript = await _prepare_interrupted_turn_context(
            service,
            session_id=session_id,
            user_message=user_message,
            ai_content=ai_content,
            cognitive_segments=cognitive_segments,
            interrupt_reason=interrupt_reason,
        )
        reconciliation_result = await _try_reconcile_interrupted_turn(
            service,
            repo=repo,
            session_id=session_id,
            anchor_message=anchor_message,
            user_ucf=user_ucf,
            ai_ucf=ai_ucf,
            ai_instance_id=ai_instance_id,
            user_metadata=user_metadata,
            ai_metadata=ai_metadata,
            canonical_turn_transcript=canonical_turn_transcript,
            processing_time_ms=processing_time_ms,
        )
        if reconciliation_result is not None:
            return reconciliation_result

        await save_interrupted_turn(
            repo=repo,
            logger=service.logger,
            session_id=session_id,
            user_id=service.user_id,
            user_message=user_message,
            user_ucf=user_ucf,
            ai_ucf=ai_ucf,
            ai_instance_id=ai_instance_id,
            user_metadata=user_metadata,
            ai_metadata=ai_metadata,
            canonical_turn_transcript=canonical_turn_transcript,
            processing_time_ms=processing_time_ms,
        )
        await service.db.commit()
        await publish_session_sync_event(service.db, service.user_id, session_id, service.logger)
        service.logger.info("Interrupted turn saved for session %s", session_id)
        return {"status": "saved", "session_id": str(session_id)}
    except Exception as exc:
        await service.db.rollback()
        service.logger.error("Failed to save interrupted turn: %s", exc)
        raise HTTPException(status_code=500, detail=f"Failed to save interrupted turn: {str(exc)}") from exc
