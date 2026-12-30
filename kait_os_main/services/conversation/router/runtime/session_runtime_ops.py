from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import HTTPException, status

from kait_os_main.crud.ai import crud_cognitive_architecture
from kait_os_main.crud.chat import crud_chat_memory, crud_chat_session
from kait_os_main.crud.execution import crud_execution_state
from kait_os_main.services.events.event_bus import get_event_bus
from kait_os_main.services.execution import execution_liveness_reconciliation
from kait_os_main.services.execution.execution_backend import get_inprocess_task
from kait_os_main.services.execution.hitl_runtime_state import (
    build_session_hitl_residue,
    build_session_live_hitl_actionability,
)
from kait_os_main.services.execution.parent_session_snapshot_lifecycle import (
    scrub_parent_session_snapshots_for_history_delete,
)
from kait_os_main.services.execution.session_runtime_state_events import (
    build_runtime_pending_input_fields,
    build_session_runtime_summary_fields,
    publish_session_runtime_state_event_snapshot,
)

from .history_deletion import delete_conversation_history_transaction
from .manual_compaction import persist_manual_compaction_result
from .persistence_helpers import cleanup_session_bound_triggers, notify_execution_cancellations


def _is_llm_processor(processor: object | None) -> bool:
    return str(getattr(processor, "processor_type", "") or "").strip().lower() == "llm"


async def _resolve_manual_compaction_processor(
    service,
    *,
    ai_instance_id: UUID,
    processor_id: UUID | None,
):
    if processor_id is not None:
        processor = await crud_cognitive_architecture.get_processor(
            service.db,
            processor_id,
            user_id=service.user_id,
        )
        if processor is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Processor not found.")
        if not _is_llm_processor(processor):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Processor must be LLM.")
        return processor

    processors = list(
        await crud_cognitive_architecture.get_processors_by_ai_instance(
            service.db,
            ai_instance_id,
        )
        or []
    )
    llm_processors = [item for item in processors if _is_llm_processor(item)]
    if not llm_processors:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Manual compact requires a runnable LLM processor.",
        )
    if len(llm_processors) != 1:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Manual compact requires processor_id when multiple LLM processors exist.",
        )
    return llm_processors[0]


def _resolve_manual_compaction_llm(service, *, session_id: UUID, processor):
    from kait_os_main.core.runtime import service_ports

    try:
        return service_ports.get_llm_for_processor(processor, db=service.db)
    except Exception as exc:
        service.logger.warning(
            "[ConversationRouter] Manual compact processor unavailable (session=%s, processor=%s): %s",
            session_id,
            getattr(processor, "processor_id", None),
            exc,
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Manual compact requires a runnable LLM processor.",
        ) from exc


async def _cancel_active_executions_for_session(
    service,
    *,
    session_id: UUID,
    reason: str,
    event_bus_factory=get_event_bus,
    get_inprocess_task_impl=get_inprocess_task,
    notify_execution_cancellations_impl=notify_execution_cancellations,
    publish_session_runtime_state_event_snapshot_impl=publish_session_runtime_state_event_snapshot,
    commit: bool = True,
    notify: bool = True,
    publish_runtime_snapshot: bool = True,
) -> dict[str, object]:
    active_executions = await crud_execution_state.get_active_executions_for_session(
        service.db,
        session_id=session_id,
        user_id=service.user_id,
    )
    cancelled_execution_ids: list[str] = []
    for execution_state in active_executions:
        cancelled = await crud_execution_state.cancel_execution(
            db=service.db,
            execution_id=execution_state.execution_id,
            user_id=service.user_id,
            reason=reason,
            reason_category="cancel",
            message=reason,
        )
        if cancelled:
            cancelled_execution_ids.append(str(execution_state.execution_id))

    if cancelled_execution_ids:
        if commit:
            await service.db.commit()
        if notify:
            await notify_execution_cancellations_impl(
                execution_ids=cancelled_execution_ids,
                reason=reason,
                logger=service.logger,
                event_bus_factory=event_bus_factory,
                inprocess_task_getter=get_inprocess_task_impl,
            )

    owner_profile_id = (
        active_executions[0].ai_instance_id
        if active_executions and getattr(active_executions[0], "ai_instance_id", None)
        else None
    )
    if publish_runtime_snapshot:
        await publish_session_runtime_state_event_snapshot_impl(
            db=service.db,
            user_id=service.user_id,
            session_id=session_id,
            source="conversation_runtime_control",
            owner_profile_id=owner_profile_id,
        )

    return {
        "active_count": len(active_executions),
        "cancelled_count": len(cancelled_execution_ids),
        "cancelled_execution_ids": cancelled_execution_ids,
        "owner_profile_id": owner_profile_id,
    }


async def get_token_ledger_history(service, *, session_id: UUID, limit: int = 200) -> dict[str, Any]:
    try:
        from kait_os_main.core.common.repositories.message_repository import MessageRepository

        repo = MessageRepository(service.db)
        return await repo.get_session_token_ledger(
            session_id=session_id,
            user_id=service.user_id,
            limit=limit,
        )
    except Exception as exc:
        service.logger.error("Error retrieving token ledger history: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="토큰 원장 기록을 불러오는 중 오류가 발생했습니다.",
        ) from exc


async def _load_manual_compaction_messages(
    service,
    *,
    session_id: UUID,
    processor,
    processor_config,
) -> tuple[list[object], int | None]:
    from kait_os_main.core.common.repositories.message_repository import MessageRepository
    from kait_os_main.core.common.session_compaction_budget import SessionCompactionBudgetManager
    from kait_os_main.core.common.session_compaction_context import (
        build_model_visible_history_payload,
        convert_history_payload_to_messages,
        resolve_canonical_model_history_limit,
    )

    history_limit = resolve_canonical_model_history_limit(processor)
    repo = MessageRepository(service.db)
    durable_history_rows = await repo.get_session_history(
        session_id=session_id,
        limit=None,
    )
    history_rows = build_model_visible_history_payload(
        durable_history_rows,
        limit=history_limit,
    )
    messages, _has_multimodal = convert_history_payload_to_messages(history_rows)
    if len(messages) < 3:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Compact requires at least one compactable turn plus an active boundary/user tail.",
        )

    budget_manager = SessionCompactionBudgetManager()
    prompt_budget = budget_manager.resolve_prompt_budget(processor_config) if processor_config else None
    return messages, prompt_budget


async def compact_session(
    service,
    *,
    session_id: UUID,
    payload,
    publish_session_sync_event_impl,
):
    from kait_os_main.core.common.session_compaction_config import merge_runtime_processor_config
    from kait_os_main.core.common.session_compaction_manager import SessionCompactionManager

    session_meta = await crud_chat_session.get_session(service.db, session_id)
    if session_meta is None or session_meta.user_id != service.user_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found.")

    processor = await _resolve_manual_compaction_processor(
        service,
        ai_instance_id=session_meta.ai_instance_id,
        processor_id=payload.processor_id,
    )
    preferred_llm = _resolve_manual_compaction_llm(service, session_id=session_id, processor=processor)
    processor_config = merge_runtime_processor_config(
        getattr(processor, "config", None),
        llm=preferred_llm,
    )
    messages, prompt_budget = await _load_manual_compaction_messages(
        service,
        session_id=session_id,
        processor=processor,
        processor_config=processor_config,
    )
    compaction_service = SessionCompactionManager()
    try:
        result = await compaction_service.compact_session_manually(
            session_id=session_id,
            ai_instance_id=session_meta.ai_instance_id,
            messages=messages,
            processor_config=processor_config,
            preferred_llm=preferred_llm,
            custom_instructions=payload.custom_instructions,
            prompt_budget=prompt_budget,
            provider_limit=prompt_budget,
            db_session=service.db,
            user_id=service.user_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if result is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Manual compact could not build a valid compaction boundary.",
        )
    return await persist_manual_compaction_result(
        service,
        session_id=session_id,
        ai_instance_id=session_meta.ai_instance_id,
        result=result,
        publish_session_sync_event_impl=publish_session_sync_event_impl,
    )


async def delete_conversation_history(
    service,
    *,
    session_id: UUID,
    cleanup_session_bound_triggers_impl=cleanup_session_bound_triggers,
    event_bus_factory=get_event_bus,
    get_inprocess_task_impl=get_inprocess_task,
    notify_execution_cancellations_impl=notify_execution_cancellations,
    publish_session_runtime_state_event_snapshot_impl=publish_session_runtime_state_event_snapshot,
    publish_session_sync_event_impl,
    scrub_parent_session_snapshots_impl=scrub_parent_session_snapshots_for_history_delete,
) -> dict[str, Any]:
    try:
        return await delete_conversation_history_transaction(
            service,
            session_id=session_id,
            cancel_active_executions_impl=_cancel_active_executions_for_session,
            cleanup_session_bound_triggers_impl=cleanup_session_bound_triggers_impl,
            event_bus_factory=event_bus_factory,
            get_inprocess_task_impl=get_inprocess_task_impl,
            notify_execution_cancellations_impl=notify_execution_cancellations_impl,
            publish_session_runtime_state_event_snapshot_impl=publish_session_runtime_state_event_snapshot_impl,
            publish_session_sync_event_impl=publish_session_sync_event_impl,
            scrub_parent_session_snapshots_impl=scrub_parent_session_snapshots_impl,
        )
    except HTTPException:
        rollback = getattr(service.db, "rollback", None)
        if callable(rollback):
            await rollback()
        raise
    except Exception as exc:
        rollback = getattr(service.db, "rollback", None)
        if callable(rollback):
            try:
                await rollback()
            except Exception:
                service.logger.warning(
                    "[ConversationRouter] Session deletion rollback failed (session=%s)",
                    session_id,
                    exc_info=True,
                )
        raise HTTPException(status_code=500, detail=f"세션 삭제 실패: {str(exc)}") from exc


SESSION_INTERRUPT_REASON = "Session interrupted by user"
SESSION_INTERRUPT_SURFACE = "session_interrupt"


async def interrupt_session_runtime(
    service,
    *,
    session_id: UUID,
    publish_session_runtime_state_event_snapshot_impl=publish_session_runtime_state_event_snapshot,
    request_execution_cancel_impl=None,
) -> dict[str, Any]:
    """Owner stop of every active execution of one session (Studio fallback stop).

    Each execution goes through the shared cooperative cancel owner
    (services/execution/execution_cancel_request.py): a PENDING row is
    terminalized there, a RUNNING row gets a durable Owner stop intent and its
    worker saves its partial output, publishes worker_fact / queue effects and
    commits INTERRUPTED itself. Never pre-terminalize a running row here.
    """
    msgs = await crud_chat_memory.get_recent_messages_for_session(service.db, session_id, recent_count=1)
    if msgs and msgs[0].user_id != service.user_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="세션에 대한 권한이 없습니다.")

    if request_execution_cancel_impl is None:
        from kait_os_main.services.execution.execution_cancel_request import request_execution_cancel

        request_execution_cancel_impl = request_execution_cancel

    active_executions = await crud_execution_state.get_active_executions_for_session(
        service.db,
        session_id=session_id,
        user_id=service.user_id,
    )
    cancelled_execution_ids: list[str] = []
    cancel_outcomes: dict[str, str] = {}
    for execution_state in active_executions:
        outcome = await request_execution_cancel_impl(
            service.db,
            execution_id=execution_state.execution_id,
            user_id=service.user_id,
            reason=SESSION_INTERRUPT_REASON,
            message=SESSION_INTERRUPT_REASON,
            source=SESSION_INTERRUPT_SURFACE,
            actor={
                "kind": "owner",
                "id": str(service.user_id),
                "surface": SESSION_INTERRUPT_SURFACE,
            },
        )
        cancel_outcomes[str(execution_state.execution_id)] = str(outcome.kind)
        if outcome.accepted:
            cancelled_execution_ids.append(str(execution_state.execution_id))

    owner_profile_id = (
        active_executions[0].ai_instance_id
        if active_executions and getattr(active_executions[0], "ai_instance_id", None)
        else None
    )
    await publish_session_runtime_state_event_snapshot_impl(
        db=service.db,
        user_id=service.user_id,
        session_id=session_id,
        source="conversation_runtime_control",
        owner_profile_id=owner_profile_id,
    )
    return {
        "interrupted": True,
        "session_id": str(session_id),
        "active_count": len(active_executions),
        "cancelled_count": len(cancelled_execution_ids),
        "cancelled_execution_ids": cancelled_execution_ids,
        "cancel_outcomes": cancel_outcomes,
    }


async def get_session_runtime_status(
    service,
    *,
    session_id: UUID,
    build_session_live_hitl_actionability_impl=build_session_live_hitl_actionability,
    build_session_hitl_residue_impl=build_session_hitl_residue,
) -> dict[str, Any]:
    msgs = await crud_chat_memory.get_recent_messages_for_session(service.db, session_id, recent_count=1)
    if msgs and msgs[0].user_id != service.user_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="세션에 대한 권한이 없습니다.")

    reconciled_count = await execution_liveness_reconciliation.reconcile_stale_executions_for_session(
        service.db,
        session_id=session_id,
        user_id=service.user_id,
    )
    if reconciled_count:
        await service.db.commit()

    active_executions = await crud_execution_state.get_active_executions_for_session(
        service.db,
        session_id=session_id,
        user_id=service.user_id,
    )
    active_execution_list = list(active_executions)
    runtime_actionability = await build_session_live_hitl_actionability_impl(
        service.db,
        session_id=session_id,
        user_id=service.user_id,
    )
    runtime_residue = await build_session_hitl_residue_impl(
        service.db,
        session_id=session_id,
        user_id=service.user_id,
    )
    runtime_summary = build_session_runtime_summary_fields(
        active_execution_list,
        runtime_actionability=runtime_actionability,
        runtime_residue=runtime_residue,
    )
    pending_input_count, pending_input_injections, pending_input_revision = build_runtime_pending_input_fields(
        active_execution_list
    )
    runtime_ai_instance_id = None
    if active_execution_list:
        candidate_ai_instance_id = getattr(active_execution_list[-1], "ai_instance_id", None)
        if candidate_ai_instance_id is not None:
            candidate_ai_instance_text = str(candidate_ai_instance_id).strip()
            if candidate_ai_instance_text:
                runtime_ai_instance_id = candidate_ai_instance_text
    return {
        "session_id": str(session_id),
        "ai_instance_id": runtime_ai_instance_id,
        "active_count": runtime_summary["runtime_active_count"],
        "active_execution_ids": runtime_summary["runtime_active_execution_ids"],
        "active_execution_sources": runtime_summary["runtime_active_execution_sources"],
        "execution_source": runtime_summary["runtime_execution_source"],
        "execution_status": runtime_summary["execution_status"],
        "delivery_status": runtime_summary["delivery_status"],
        "pending_input_count": pending_input_count,
        "pending_input_revision": pending_input_revision,
        "pending_input_injections": pending_input_injections,
        "pending_hitl_request": None,
        "runtime_actionability": runtime_actionability,
        "runtime_residue": runtime_residue,
    }


__all__ = [
    "compact_session",
    "delete_conversation_history",
    "get_session_runtime_status",
    "get_token_ledger_history",
    "interrupt_session_runtime",
]
