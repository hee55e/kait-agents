from __future__ import annotations

from uuid import UUID

from fastapi import HTTPException, status

async def persist_manual_compaction_result(
    service,
    *,
    session_id: UUID,
    ai_instance_id: UUID,
    result,
    publish_session_sync_event_impl,
):
    from kait_os_main.core.execution.processor_types.llm.compaction import persist_compaction_summary_message
    from kait_os_main.schemas.conversation import SessionCompactionResponse
    from kait_os_main.services.board import compaction_handoff as board_handoff

    persisted = await persist_compaction_summary_message(
        db_session=service.db,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        user_id=service.user_id,
        summary_text=result.summary_text,
        original_user_prompt=result.original_user_prompt,
        origin_request=getattr(result, "origin_request", None),
        preserved_state=result.preserved_state,
        snapshot_id=str(result.snapshot_id),
        cutoff_message_order=result.cutoff_message_order,
        mode=result.mode,
        trigger_reason=result.trigger_reason,
        created_at=result.created_at,
    )
    if not persisted:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Manual compact summary persistence failed.",
        )

    await service.db.commit()
    handoff_result = await board_handoff.record_board_compaction_handoffs_best_effort(
        db_session=service.db,
        user_id=service.user_id,
        session_id=session_id,
        snapshot_id=str(result.snapshot_id),
        descriptors=getattr(result, "board_projection_descriptors", ()),
    )
    await publish_session_sync_event_impl(service.db, service.user_id, session_id, service.logger)
    return SessionCompactionResponse(
        snapshot_id=result.snapshot_id,
        cutoff_message_order=result.cutoff_message_order,
        compacted_prompt_messages=result.compacted_prompt_messages,
        mode=result.mode,
        summary_text=result.summary_text,
        preserved_state=result.preserved_state,
        created_at=result.created_at,
        board_handoff_attempted=handoff_result.attempted,
        board_handoff_recorded=handoff_result.recorded,
        board_handoff_failed=handoff_result.failed,
        target_prompt_budget=result.target_prompt_budget,
    )


__all__ = ["persist_manual_compaction_result"]
