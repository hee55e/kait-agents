from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from kait_os_main.schemas.message import Message

from ...message_repository import MessageRepository

logger = logging.getLogger(__name__)

_EMPTY_TEXT_CONTENT = [{"type": "text", "text": ""}]


class ToolMessageSaver:
    """도구 호출/결과 메시지를 MessageRepository로 저장한다."""

    def __init__(self, message_repo: MessageRepository):
        self.repo = message_repo

    @staticmethod
    def _normalize_content(content: Any) -> list[dict[str, Any]]:
        return content if content else list(_EMPTY_TEXT_CONTENT)

    @staticmethod
    def _has_assistant_tool_calls(msg: Message) -> bool:
        return msg.role == "assistant" and bool(msg.tool_calls)

    @staticmethod
    def _has_tool_result(msg: Message) -> bool:
        return msg.role == "tool" and bool(msg.tool_call_id)

    @staticmethod
    def _index_assistant_tool_calls(messages: list[Message]) -> dict[str, list[dict[str, Any]]]:
        indexed: dict[str, list[dict[str, Any]]] = {}
        for message in messages:
            if message.role != "assistant" or not message.tool_calls:
                continue
            tool_calls = [tool_call for tool_call in message.tool_calls if isinstance(tool_call, dict)]
            for tool_call in tool_calls:
                tool_call_id = str(
                    tool_call.get("id")
                    or tool_call.get("tool_call_id")
                    or tool_call.get("tool_use_id")
                    or ""
                ).strip()
                if tool_call_id:
                    indexed[tool_call_id] = tool_calls
        return indexed

    @staticmethod
    def _project_tool_result_content(
        *,
        msg: Message,
        paired_tool_calls: list[dict[str, Any]] | None,
    ) -> Any:
        try:
            from kait_os_main.tools.handlers.agent.network_projection import (
                project_ai_network_tool_result_from_tool_calls,
            )

            return project_ai_network_tool_result_from_tool_calls(
                tool_calls=paired_tool_calls,
                tool_call_id=msg.tool_call_id,
                result=msg.content,
            )
        except Exception:
            return msg.content

    async def _save_assistant_tool_calls(
        self,
        *,
        session_id: UUID,
        user_id: UUID,
        ai_instance_id: UUID,
        msg: Message,
    ) -> None:
        logger.info("[ToolMessageSaver] Saving assistant with tool_calls: %d tools", len(msg.tool_calls))
        await self.repo.save_message(
            session_id=session_id,
            sender_id=user_id,
            ai_instance_id=ai_instance_id,
            content=self._normalize_content(msg.content),
            sender_type="ai",
            tool_calls=msg.tool_calls,
            metadata=msg.metadata or {},
        )

    async def _save_tool_result(
        self,
        *,
        session_id: UUID,
        user_id: UUID,
        ai_instance_id: UUID,
        msg: Message,
        paired_tool_calls: list[dict[str, Any]] | None = None,
    ) -> None:
        logger.info("[ToolMessageSaver] Saving tool result: tool_call_id=%s", msg.tool_call_id)
        projected_content = self._project_tool_result_content(
            msg=msg,
            paired_tool_calls=paired_tool_calls,
        )
        normalized_content = self._normalize_content(projected_content)
        await self.repo.save_message(
            session_id=session_id,
            sender_id=user_id,
            ai_instance_id=ai_instance_id,
            content=normalized_content,
            sender_type="tool",
            tool_call_id=msg.tool_call_id,
            metadata=msg.metadata or {},
        )

    async def save_tool_messages_from_array(
        self,
        session_id: UUID,
        user_id: UUID,
        ai_instance_id: UUID,
        messages: list[Message],
        start_order: int,
    ) -> int:
        """messages 배열에서 도구 관련 메시지를 DB에 저장한다."""
        logger.debug(
            "save_tool_messages_from_array called with %d messages (start_order=%d)",
            len(messages),
            start_order,
        )
        saved_count = 0

        tool_calls_by_id = self._index_assistant_tool_calls(messages)

        for idx, msg in enumerate(messages):
            logger.debug(
                "Message %d: role=%s, has_tool_calls=%s, has_tool_call_id=%s",
                idx,
                msg.role,
                bool(getattr(msg, "tool_calls", None)),
                bool(getattr(msg, "tool_call_id", None)),
            )

            if self._has_assistant_tool_calls(msg):
                await self._save_assistant_tool_calls(
                    session_id=session_id,
                    user_id=user_id,
                    ai_instance_id=ai_instance_id,
                    msg=msg,
                )
                saved_count += 1
                continue

            if self._has_tool_result(msg):
                await self._save_tool_result(
                    session_id=session_id,
                    user_id=user_id,
                    ai_instance_id=ai_instance_id,
                    msg=msg,
                    paired_tool_calls=tool_calls_by_id.get(str(msg.tool_call_id or "").strip()),
                )
                saved_count += 1

        if saved_count > 0:
            logger.info("[ToolMessageSaver] Saved %d tool-related messages to DB", saved_count)
        return saved_count
