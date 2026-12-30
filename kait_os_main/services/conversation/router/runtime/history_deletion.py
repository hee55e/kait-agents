from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from fastapi import HTTPException, status

from kait_os_main.core.sessions.personal.prompt_pins import clear as clear_session_prompt_pins
from kait_os_main.crud.chat import crud_chat_memory, crud_chat_session
from kait_os_main.crud.chat.crud_session_tool_authorization import (
    clear_session_tool_authorization_if_present,
)


async def delete_conversation_history_transaction(
    service: Any,
    *,
    session_id: UUID,
    cancel_active_executions_impl: Any,
    cleanup_session_bound_triggers_impl: Any,
    event_bus_factory: Any,
    get_inprocess_task_impl: Any,
    notify_execution_cancellations_impl: Any,
    publish_session_runtime_state_event_snapshot_impl: Any,
    publish_session_sync_event_impl: Any,
    scrub_parent_session_snapshots_impl: Any,
) -> dict[str, Any]:
    """Commit history deletion and all owner-state cleanup as one transaction."""
    session = await crud_chat_session.get_session(service.db, session_id)
    if session is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="세션을 찾을 수 없습니다.")
    if session.user_id != service.user_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="세션에 대한 권한이 없습니다.")
    parent_ai_instance_id = getattr(session, "ai_instance_id", None)
    if not isinstance(parent_ai_instance_id, UUID):
        raise RuntimeError("authoritative Parent session AI identity is invalid")

    scrub_report = await scrub_parent_session_snapshots_impl(
        service.db,
        user_id=service.user_id,
        parent_session_id=session_id,
        parent_ai_instance_id=parent_ai_instance_id,
        scrubbed_at=datetime.now(UTC),
    )
    deleted = await crud_chat_memory.delete_session_messages(service.db, session_id)
    cleared_session_tool_authorization = await clear_session_tool_authorization_if_present(
        service.db,
        session_id=session_id,
        user_id=service.user_id,
        updated_at=datetime.now(UTC).isoformat(),
    )
    pins_cleared = await clear_session_prompt_pins(
        service.db, session_id=session_id, user_id=service.user_id, ai_instance_id=parent_ai_instance_id,
    )
    cancel_result = await cancel_active_executions_impl(
        service,
        session_id=session_id,
        reason="Session deleted by user",
        event_bus_factory=event_bus_factory,
        get_inprocess_task_impl=get_inprocess_task_impl,
        notify_execution_cancellations_impl=notify_execution_cancellations_impl,
        publish_session_runtime_state_event_snapshot_impl=publish_session_runtime_state_event_snapshot_impl,
        commit=False,
        notify=False,
        publish_runtime_snapshot=False,
    )
    trigger_cleanup_result = await cleanup_session_bound_triggers_impl(
        db=service.db,
        user_id=service.user_id,
        session_id=session_id,
        logger=service.logger,
    )
    if trigger_cleanup_result.get("affected_ai_count", 0) > 0:
        service.logger.info(
            "[ConversationRouter] Session-bound trigger cleanup applied (session=%s, ai=%d, disabled=%d, stripped=%d)",
            session_id,
            int(trigger_cleanup_result.get("affected_ai_count", 0) or 0),
            int(trigger_cleanup_result.get("disabled_trigger_count", 0) or 0),
            int(trigger_cleanup_result.get("stripped_binding_count", 0) or 0),
        )
    service.logger.info(
        "[ConversationRouter] Parent snapshot scrub staged (session=%s, candidates=%d, scrubbed=%d, idempotent=%d)",
        session_id,
        scrub_report.candidate_count,
        scrub_report.scrubbed_count,
        scrub_report.idempotent_count,
    )
    await service.db.commit()
    cancelled_execution_ids = list(cancel_result.get("cancelled_execution_ids", []) or [])
    if cancelled_execution_ids:
        await notify_execution_cancellations_impl(
            execution_ids=cancelled_execution_ids,
            reason="Session deleted by user",
            logger=service.logger,
            event_bus_factory=event_bus_factory,
            inprocess_task_getter=get_inprocess_task_impl,
        )
    await publish_session_runtime_state_event_snapshot_impl(
        db=service.db,
        user_id=service.user_id,
        session_id=session_id,
        source="conversation_runtime_control",
        owner_profile_id=cancel_result.get("owner_profile_id"),
    )
    await publish_session_sync_event_impl(service.db, service.user_id, session_id, service.logger)
    return {
        "deleted": deleted,
        "session_prompt_pins_cleared": pins_cleared,
        "session_tool_authorization_cleared": (
            cleared_session_tool_authorization is not None
        ),
    }
