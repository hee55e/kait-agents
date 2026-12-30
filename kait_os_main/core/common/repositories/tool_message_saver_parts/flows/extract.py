from __future__ import annotations

from uuid import UUID

from kait_os_main.schemas.message import Message

from ...message_repository import MessageRepository
from ..execution.saver import ToolMessageSaver


async def extract_and_save_tool_messages(
    session_id: UUID,
    user_id: UUID,
    ai_instance_id: UUID,
    messages: list[Message],
    message_repo: MessageRepository,
    start_order: int = 1,
) -> int:
    """messages 배열에서 도구 메시지만 추출해 저장한다."""
    saver = ToolMessageSaver(message_repo)
    return await saver.save_tool_messages_from_array(
        session_id=session_id,
        user_id=user_id,
        ai_instance_id=ai_instance_id,
        messages=messages,
        start_order=start_order,
    )
