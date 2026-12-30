"""AI-to-AI call flow helpers for ConversationService."""

from __future__ import annotations

import asyncio as _asyncio
from collections.abc import AsyncGenerator, Callable
from typing import Any
from uuid import UUID

from fastapi import BackgroundTasks

from kait_os_main.core.common.content import UniversalContent, extract_text, merge_parts
from kait_os_main.crud.ai import crud_cognitive_architecture
from kait_os_main.schemas.conversation import ConversationTurnRequest


def build_ai_call_message_preview(*, message: UniversalContent, preview_length: int) -> str:
    """AI-to-AI request tracker에 저장할 메시지 preview 생성."""
    message_text = extract_text(message)
    if message_text and len(message_text) > preview_length:
        return f"{message_text[:preview_length]}..."
    return message_text or ""


async def initialize_ai_call_request_tracking(
    *,
    db: Any,
    world_session_id: UUID,
    target_ai_id: UUID,
    caller_ai_id: UUID,
    caller_name: str,
    user_uuid: UUID | None,
    message_preview: str,
) -> tuple[Any, str, Any, Any]:
    """AI-to-AI 호출용 request tracker 상태를 생성/등록한다."""
    from kait_os_main.core.sessions.world.managers.active_tasks import active_tasks_manager
    from kait_os_main.core.sessions.world.managers.request_tracker import RequestStatus, request_tracker

    target_ai = await crud_cognitive_architecture.get_ai_instance(db, target_ai_id)
    target_name = target_ai.name if target_ai else "Unknown AI"

    request_info = await request_tracker.add_request(
        session_id=world_session_id,
        participant_id=target_ai_id,
        participant_name=target_name,
        sender_id=caller_ai_id,
        sender_name=caller_name,
        message=message_preview,
    )
    await request_tracker.update_status(request_info.request_id, RequestStatus.PROCESSING)

    current_task = _asyncio.current_task()
    if current_task:
        await active_tasks_manager.register_task(
            session_id=world_session_id,
            request_id=request_info.request_id,
            task=current_task,
        )

    return request_info, target_name, request_tracker, RequestStatus


def build_ai_call_turn_request(
    *,
    world_session_id: UUID,
    target_ai_id: UUID,
    caller_ai_id: UUID,
    caller_name: str,
    message: UniversalContent,
    call_depth: int,
    request_id: UUID,
) -> ConversationTurnRequest:
    """AI-to-AI 내부 재귀 호출용 ConversationTurnRequest를 구성한다."""
    call_annotation = [{"type": "text", "text": f"[AI Call from {caller_name}]: "}]
    merged_message = merge_parts([call_annotation, message])
    return ConversationTurnRequest(
        ai_instance_id=target_ai_id,
        session_id=None,
        user_message=merged_message,
        world_session_id=world_session_id,
        metadata={
            "input_type": "ai_call",
            "caller_ai_id": str(caller_ai_id),
            "caller_name": caller_name,
            "call_depth": call_depth,
            "request_id": str(request_id),
        },
    )


async def execute_ai_call_turn_stream(
    *,
    stream_turn: Callable[..., AsyncGenerator[Any, None]],
    ai_request: ConversationTurnRequest,
    target_name: str,
    caller_name: str,
    request_id: UUID,
    log: Any,
) -> None:
    """AI-to-AI 하위 턴을 실행하고 스트림 이벤트를 소비한다."""
    bg_tasks = BackgroundTasks()
    log.info(
        "🤔 %s is thinking... (called by %s, request: %s)",
        target_name,
        caller_name,
        request_id,
    )
    async for event in stream_turn(ai_request, bg_tasks):
        log.debug("AI-to-AI response event: %s...", str(event)[:100])


async def update_ai_call_request_status(
    *,
    request_tracker: Any | None,
    request_status: Any | None,
    request_info: Any | None,
    status_name: str,
    error: str | None = None,
) -> None:
    """AI-to-AI request tracker 상태를 안전하게 갱신한다."""
    if request_tracker is None or request_status is None or request_info is None:
        return

    status_value = getattr(request_status, status_name, None)
    if status_value is None:
        return

    if error is None:
        await request_tracker.update_status(request_info.request_id, status_value)
        return

    await request_tracker.update_status(request_info.request_id, status_value, error=error)


async def trigger_ai_response(
    *,
    db: Any,
    stream_turn: Callable[..., AsyncGenerator[Any, None]],
    world_session_id: UUID,
    target_ai_id: UUID,
    caller_ai_id: UUID,
    caller_name: str,
    message: UniversalContent,
    call_depth: int,
    max_self_invokes: int,
    preview_length: int,
    user_uuid: UUID | None,
    log: Any,
) -> None:
    """AI-to-AI 호출 전체 흐름을 실행한다."""
    if call_depth > max_self_invokes:
        log.warning(
            "[ConversationService] Max self-invokes reached: depth=%s, limit=%s",
            call_depth,
            max_self_invokes,
        )
        return

    request_info = None
    request_tracker = None
    request_status = None
    target_name = "Unknown AI"
    try:
        log.info("🤖 Triggering AI response: %s (called by %s, depth=%s)", target_ai_id, caller_name, call_depth)

        message_preview = build_ai_call_message_preview(
            message=message,
            preview_length=preview_length,
        )
        (
            request_info,
            target_name,
            request_tracker,
            request_status,
        ) = await initialize_ai_call_request_tracking(
            db=db,
            world_session_id=world_session_id,
            target_ai_id=target_ai_id,
            caller_ai_id=caller_ai_id,
            caller_name=caller_name,
            user_uuid=user_uuid,
            message_preview=message_preview,
        )

        ai_request = build_ai_call_turn_request(
            world_session_id=world_session_id,
            target_ai_id=target_ai_id,
            caller_ai_id=caller_ai_id,
            caller_name=caller_name,
            message=message,
            call_depth=call_depth,
            request_id=request_info.request_id,
        )

        await execute_ai_call_turn_stream(
            stream_turn=stream_turn,
            ai_request=ai_request,
            target_name=target_name,
            caller_name=caller_name,
            request_id=request_info.request_id,
            log=log,
        )

        await update_ai_call_request_status(
            request_tracker=request_tracker,
            request_status=request_status,
            request_info=request_info,
            status_name="COMPLETED",
        )

        log.info("✅ AI-to-AI call completed: %s -> %s (depth=%s)", caller_name, target_name, call_depth)

    except _asyncio.CancelledError:
        log.info("🛑 AI-to-AI call cancelled: %s -> target AI", caller_name)
        await update_ai_call_request_status(
            request_tracker=request_tracker,
            request_status=request_status,
            request_info=request_info,
            status_name="CANCELLED",
        )
        raise

    except Exception as exc:
        log.error("Error triggering AI response: %s", exc)
        await update_ai_call_request_status(
            request_tracker=request_tracker,
            request_status=request_status,
            request_info=request_info,
            status_name="FAILED",
            error=str(exc),
        )
        raise


__all__ = [
    "build_ai_call_message_preview",
    "build_ai_call_turn_request",
    "execute_ai_call_turn_stream",
    "initialize_ai_call_request_tracking",
    "trigger_ai_response",
    "update_ai_call_request_status",
]
