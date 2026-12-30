"""Messenger authenticated management message actions."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import select

from kait_os_main.db_models.user_connector import UserConnector
from kait_os_main.services.connector_handlers.messenger.adapters.base import (
    MessengerMessageTarget,
    MessengerPinAction,
    MessengerReactionAction,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


class MessengerMessageActionMixin:
    """Existing owner-authenticated raw-target pin/reaction actions."""

    async def set_channel_message_pin(
        self,
        db: AsyncSession,
        user_id: UUID,
        *,
        channel_id: UUID,
        chat_id: str,
        message_id: str,
        thread_id: str | None = None,
        pinned: bool = True,
        notify: bool | None = None,
    ) -> dict[str, Any]:
        connector = await self._get_owned_channel_connector(
            db=db,
            user_id=user_id,
            channel_id=channel_id,
        )
        if connector is None:
            raise ValueError("Channel not found")

        platform = self._resolve_channel_platform(connector)
        adapter = self._get_adapter(platform)
        credentials = self.get_decrypted_credentials(connector)
        action = MessengerPinAction(
            target=MessengerMessageTarget(
                chat_id=chat_id,
                message_id=message_id,
                thread_id=thread_id,
            ),
            pinned=bool(pinned),
            notify=notify if isinstance(notify, bool) else None,
        )
        result = await adapter.set_message_pin(credentials, action)
        return {
            "success": bool(result.get("success")),
            "error": result.get("error"),
            "platform": platform,
            "channel_id": str(channel_id),
            "chat_id": chat_id,
            "message_id": message_id,
            "thread_id": thread_id,
            "pinned": bool(pinned),
        }

    async def add_channel_message_reaction(
        self,
        db: AsyncSession,
        user_id: UUID,
        *,
        channel_id: UUID,
        chat_id: str,
        message_id: str,
        emoji: str,
        thread_id: str | None = None,
    ) -> dict[str, Any]:
        connector = await self._get_owned_channel_connector(
            db=db,
            user_id=user_id,
            channel_id=channel_id,
        )
        if connector is None:
            raise ValueError("Channel not found")

        platform = self._resolve_channel_platform(connector)
        adapter = self._get_adapter(platform)
        credentials = self.get_decrypted_credentials(connector)
        action = MessengerReactionAction(
            target=MessengerMessageTarget(
                chat_id=chat_id,
                message_id=message_id,
                thread_id=thread_id,
            ),
            emoji=emoji,
        )
        result = await adapter.add_message_reaction(credentials, action)
        return {
            "success": bool(result.get("success")),
            "error": result.get("error"),
            "platform": platform,
            "channel_id": str(channel_id),
            "chat_id": chat_id,
            "message_id": message_id,
            "thread_id": thread_id,
            "emoji": emoji,
        }

    @staticmethod
    async def _get_owned_channel_connector(
        *,
        db: AsyncSession,
        user_id: UUID,
        channel_id: UUID,
    ) -> UserConnector | None:
        stmt = select(UserConnector).where(
            UserConnector.connector_instance_id == channel_id,
            UserConnector.user_id == user_id,
        )
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    @staticmethod
    def _resolve_channel_platform(connector: UserConnector) -> str:
        config = connector.config or {}
        platform = str(config.get("platform") or "").strip().lower()
        if not platform:
            raise ValueError("Channel platform is not configured")
        return platform
