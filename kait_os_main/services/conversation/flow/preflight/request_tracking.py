"""World session request tracking helpers for ConversationService."""

from __future__ import annotations

import asyncio as _asyncio
from typing import Any

from kait_os_main.core.common.content import extract_text


def should_skip_request_tracking(*, world_session_id: Any, metadata: dict[str, Any] | None) -> bool:
    if not world_session_id:
        return True
    return bool(metadata and metadata.get("input_type") == "ai_call")


def build_request_message_preview(*, user_message: Any, preview_length: int) -> str:
    full_text = extract_text(user_message)
    return full_text[:preview_length]


def _load_request_tracker_components():
    from kait_os_main.core.sessions.world.managers.active_tasks import active_tasks_manager
    from kait_os_main.core.sessions.world.managers.request_tracker import RequestStatus, request_tracker

    return active_tasks_manager, RequestStatus, request_tracker


async def register_request_tracking(
    *,
    world_session_id: Any,
    ai_instance_id: Any,
    ai_instance_name: str | None,
    user_uuid: Any,
    message_preview: str,
    current_task: Any | None = None,
):
    active_tasks_manager, request_status_enum, request_tracker = _load_request_tracker_components()

    request_info = await request_tracker.add_request(
        session_id=world_session_id,
        participant_id=ai_instance_id,
        participant_name=ai_instance_name or "AI",
        sender_id=user_uuid,
        sender_name="User",
        message=message_preview,
    )
    await request_tracker.update_status(request_info.request_id, request_status_enum.PROCESSING)

    task = current_task or _asyncio.current_task()
    if task:
        await active_tasks_manager.register_task(
            session_id=world_session_id,
            request_id=request_info.request_id,
            task=task,
        )

    return request_info


async def complete_request_tracking(*, request_info: Any) -> None:
    """request_tracker 상태를 COMPLETED로 마감한다."""
    if not request_info:
        return

    _, request_status_enum, request_tracker = _load_request_tracker_components()
    await request_tracker.update_status(request_info.request_id, request_status_enum.COMPLETED)


async def terminate_request_tracking(
    *,
    request_info: Any,
    status_name: str,
    error: str | None = None,
) -> None:
    """Close a tracked world request without overwriting an existing terminal state."""

    if not request_info:
        return
    _, request_status_enum, request_tracker = _load_request_tracker_components()
    terminal_statuses = {
        request_status_enum.COMPLETED,
        request_status_enum.CANCELLED,
        request_status_enum.FAILED,
    }
    if getattr(request_info, "status", None) in terminal_statuses:
        return
    status_value = getattr(request_status_enum, str(status_name).strip().upper(), None)
    if status_value not in terminal_statuses:
        raise ValueError(f"Unsupported terminal request status: {status_name}")
    await request_tracker.update_status(request_info.request_id, status_value, error=error)
