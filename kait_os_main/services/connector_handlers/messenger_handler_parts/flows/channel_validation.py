"""Owner-scoped validation helpers for durable messenger channels."""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import select

from kait_os_main.crud.ai import crud_cognitive_architecture
from kait_os_main.db_models.chat_session import ChatSession

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


class MessengerChannelValidationMixin:
    """Validate AI and session ownership without expanding CRUD/lifecycle code."""

    def _normalize_bound_session_id_for_mode(
        self,
        *,
        mode: str,
        bound_session_id: str | None,
    ) -> str | None:
        normalized_bound = self.normalize_bound_session_id(bound_session_id)
        if mode == "session" and not normalized_bound:
            raise ValueError("session_binding_mode=session 일 때 bound_session_id가 필요합니다.")
        if mode != "session":
            return None
        return normalized_bound

    @staticmethod
    async def _validate_channel_ai_owner(
        *,
        db: AsyncSession,
        owner_user_id: UUID,
        ai_instance_id: UUID,
    ) -> None:
        ai_instance = await crud_cognitive_architecture.get_ai_instance(
            db,
            ai_instance_id,
            user_id=owner_user_id,
        )
        if not ai_instance:
            raise ValueError("연결할 AI 인스턴스를 찾을 수 없거나 소유하지 않습니다.")

    async def _validate_bound_session_for_channel(
        self,
        *,
        db: AsyncSession,
        owner_user_id: UUID,
        ai_instance_id: UUID,
        mode: str,
        bound_session_id: str | None,
    ) -> None:
        if mode != "session":
            return
        if not bound_session_id:
            raise ValueError("bound_session_id가 비어 있습니다.")

        try:
            session_uuid = UUID(bound_session_id)
        except ValueError as exc:
            raise ValueError("bound_session_id는 UUID 형식이어야 합니다.") from exc

        stmt = select(ChatSession).where(
            ChatSession.session_id == session_uuid,
            ChatSession.user_id == owner_user_id,
        )
        result = await db.execute(stmt)
        session_row = result.scalar_one_or_none()
        if not session_row:
            raise ValueError("지정한 세션을 찾을 수 없습니다.")
        if session_row.ai_instance_id != ai_instance_id:
            raise ValueError("선택한 세션이 채널 AI 인스턴스와 일치하지 않습니다.")


__all__ = ["MessengerChannelValidationMixin"]
