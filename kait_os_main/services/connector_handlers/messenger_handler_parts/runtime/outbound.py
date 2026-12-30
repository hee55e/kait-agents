"""Messenger outbound relay mixin.

session_updated payload를 기반으로 메신저 채널에 AI 응답을 미러링한다.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import desc, select

from kait_os_main.core.common.content import ensure_ucf, extract_text
from kait_os_main.db_models.chat_memory import ChatMessage
from kait_os_main.db_models.chat_session import ChatSession
from kait_os_main.db_models.user_connector import UserConnector

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

_MESSENGER_SESSION_PREFIX = "messenger:"
_OUTBOUND_DEDUPE_LIMIT = 200


@dataclass
class _OutboundDeliveryTarget:
    connector: UserConnector
    chat_id: str
    thread_id: str | None
    mode: str


class MessengerOutboundMixin:
    """session_updated -> 메신저 outbound 릴레이 책임."""

    async def relay_session_update_to_connected_channels(
        self,
        *,
        db: AsyncSession,
        owner_user_id: UUID,
        payload: dict[str, Any],
    ) -> int:
        session_id = self._extract_session_id_from_payload(payload)
        if session_id is None:
            return 0
        if self._should_skip_payload_for_outbound(payload):
            return 0

        session_row = await self._load_session_row(db=db, session_id=session_id, owner_user_id=owner_user_id)
        if session_row is None:
            return 0

        latest_message = await self._load_latest_assistant_message(db=db, session_id=session_id)
        if latest_message is None:
            return 0
        session_id_text = str(session_row.session_id)
        message_id_text = str(latest_message.message_id)
        text, attachments = self._extract_delivery_payload(latest_message)
        if not text and not attachments:
            return 0

        targets = await self._resolve_delivery_targets(
            db=db,
            owner_user_id=owner_user_id,
            session_row=session_row,
        )
        if not targets:
            return 0

        delivered = 0
        config_mutated = False
        for target in targets:
            if self._is_duplicate_outbound_delivery(
                connector=target.connector,
                session_id=session_id_text,
                message_id=message_id_text,
            ):
                continue
            sent = await self._send_outbound_delivery(
                target=target,
                text=text,
                attachments=attachments,
            )
            if not sent:
                continue
            delivered += 1
            config_mutated = True
            self._record_outbound_delivery(
                connector=target.connector,
                session_id=session_id_text,
                message_id=message_id_text,
            )

        if config_mutated:
            await self._commit_outbound_marker_updates(db)
        return delivered

    @staticmethod
    def _extract_session_id_from_payload(payload: dict[str, Any]) -> UUID | None:
        raw_session_id = payload.get("session_id")
        if raw_session_id is None:
            return None
        try:
            return UUID(str(raw_session_id))
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _should_skip_payload_for_outbound(payload: dict[str, Any]) -> bool:
        source = str(payload.get("source") or "").strip().lower()
        if source == "messenger_bridge":
            return True

        delivery_status = str(payload.get("delivery_status") or "").strip().lower()
        if delivery_status in {"pending"}:
            return True
        if source == "goal_continue" and delivery_status != "persisted":
            return True

        goal_silent_close = payload.get("goal_silent_close")
        if (
            source == "goal_continue"
            and isinstance(goal_silent_close, dict)
            and goal_silent_close.get("intentional") is True
        ):
            return True

        execution_status = str(payload.get("execution_status") or "").strip().lower()
        if execution_status in {"queued", "streaming", "hitl"}:
            return True

        return False

    async def _load_session_row(
        self,
        *,
        db: AsyncSession,
        session_id: UUID,
        owner_user_id: UUID,
    ) -> ChatSession | None:
        stmt = select(ChatSession).where(
            ChatSession.session_id == session_id,
            ChatSession.user_id == owner_user_id,
        )
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    async def _load_latest_assistant_message(
        self,
        *,
        db: AsyncSession,
        session_id: UUID,
    ) -> ChatMessage | None:
        stmt = (
            select(ChatMessage)
            .where(
                ChatMessage.session_id == session_id,
                ChatMessage.sender_type.in_(("assistant", "ai")),
            )
            .order_by(desc(ChatMessage.message_order))
            .limit(1)
        )
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    async def _resolve_delivery_targets(
        self,
        *,
        db: AsyncSession,
        owner_user_id: UUID,
        session_row: ChatSession,
    ) -> list[_OutboundDeliveryTarget]:
        channels = await self._list_active_user_channels(db=db, owner_user_id=owner_user_id)
        if not channels:
            return []

        resolved: dict[str, _OutboundDeliveryTarget] = {}
        auto_target = self._resolve_auto_target(session_row=session_row, channels=channels)
        if auto_target is not None:
            resolved[str(auto_target.connector.connector_instance_id)] = auto_target

        for target in self._resolve_mode_targets(session_row=session_row, channels=channels):
            resolved[str(target.connector.connector_instance_id)] = target

        return list(resolved.values())

    async def _list_active_user_channels(
        self,
        *,
        db: AsyncSession,
        owner_user_id: UUID,
    ) -> list[UserConnector]:
        stmt = select(UserConnector).where(
            UserConnector.user_id == owner_user_id,
            UserConnector.connector_id.like(f"{self.CONNECTOR_ID_PREFIX}:%"),
            UserConnector.status.in_(("connected", "active")),
        )
        result = await db.execute(stmt)
        return list(result.scalars().all())

    def _resolve_auto_target(
        self,
        *,
        session_row: ChatSession,
        channels: list[UserConnector],
    ) -> _OutboundDeliveryTarget | None:
        auto_binding = self._parse_auto_binding_from_session_name(session_row.name)
        if auto_binding is None:
            return None

        platform, channel_id, chat_id, thread_id = auto_binding
        for connector in channels:
            connector_id = str(connector.connector_instance_id)
            if connector_id != channel_id:
                continue
            config = connector.config or {}
            mode = self.resolve_channel_session_binding_mode(config)
            if mode != "auto":
                return None
            configured_platform = str(config.get("platform") or "").strip().lower()
            if configured_platform and configured_platform != platform:
                return None
            return _OutboundDeliveryTarget(
                connector=connector,
                chat_id=chat_id,
                thread_id=thread_id,
                mode="auto",
            )
        return None

    def _resolve_mode_targets(
        self,
        *,
        session_row: ChatSession,
        channels: list[UserConnector],
    ) -> list[_OutboundDeliveryTarget]:
        targets: list[_OutboundDeliveryTarget] = []
        session_id = str(session_row.session_id)
        session_ai_id = str(session_row.ai_instance_id)
        for connector in channels:
            config = connector.config or {}
            mode = self.resolve_channel_session_binding_mode(config)
            if mode == "auto":
                continue

            channel_ai_id = str(config.get("ai_instance_id") or "").strip()
            if channel_ai_id and channel_ai_id != session_ai_id:
                continue

            if mode == "session":
                bound_session_id = self.normalize_bound_session_id(config.get("bound_session_id"))
                if bound_session_id != session_id:
                    continue

            target_info = self._resolve_connector_delivery_target(
                config=config,
                session_id=session_id,
            )
            if target_info is None and mode == "session":
                legacy_target = self._resolve_legacy_connector_delivery_target(config)
                if legacy_target is not None:
                    chat_id, thread_id = legacy_target
                    self._record_session_delivery_context(
                        config=config,
                        session_id=session_id,
                        chat_id=chat_id,
                        thread_id=thread_id,
                    )
                    connector.config = config
                    target_info = legacy_target
            if target_info is None:
                continue

            chat_id, thread_id = target_info
            targets.append(
                _OutboundDeliveryTarget(
                    connector=connector,
                    chat_id=chat_id,
                    thread_id=thread_id,
                    mode=mode,
                )
            )
        return targets

    def _resolve_connector_delivery_target(
        self,
        *,
        config: dict[str, Any],
        session_id: str,
    ) -> tuple[str, str | None] | None:
        return self.resolve_session_delivery_target(config, session_id=session_id)

    @staticmethod
    def _resolve_legacy_connector_delivery_target(config: dict[str, Any]) -> tuple[str, str | None] | None:
        chat_id = str(config.get("last_chat_id") or "").strip()
        if not chat_id:
            return None
        thread_id = str(config.get("last_thread_id") or "").strip()
        return chat_id, (thread_id or None)

    @staticmethod
    def _parse_auto_binding_from_session_name(
        session_name: str | None,
    ) -> tuple[str, str, str, str | None] | None:
        if not isinstance(session_name, str):
            return None
        if not session_name.startswith(_MESSENGER_SESSION_PREFIX):
            return None
        raw_key = session_name[len(_MESSENGER_SESSION_PREFIX) :]
        parts = raw_key.split(":")
        if len(parts) < 3:
            return None

        platform = parts[0].strip().lower()
        channel_id = parts[1].strip()
        chat_id = parts[2].strip()
        if not platform or not channel_id or not chat_id:
            return None
        thread_id = ":".join(parts[3:]).strip() if len(parts) > 3 else ""
        return platform, channel_id, chat_id, (thread_id or None)

    def _extract_delivery_payload(self, message: ChatMessage) -> tuple[str, list[dict[str, Any]]]:
        text = extract_text(ensure_ucf(message.content)).strip()
        metadata = message.message_metadata if isinstance(message.message_metadata, dict) else {}
        raw_attachments = metadata.get("attachments")
        normalized_attachments = [
            item for item in raw_attachments if isinstance(item, dict)
        ] if isinstance(raw_attachments, list) else []
        return text, self.select_delivery_attachments(normalized_attachments)

    @staticmethod
    def _is_duplicate_outbound_delivery(
        *,
        connector: UserConnector,
        session_id: str,
        message_id: str,
    ) -> bool:
        config = connector.config or {}
        marker_map = config.get("last_outbound_message_id_by_session")
        if not isinstance(marker_map, dict):
            return False
        return str(marker_map.get(session_id) or "") == message_id

    @staticmethod
    def _record_outbound_delivery(
        *,
        connector: UserConnector,
        session_id: str,
        message_id: str,
    ) -> None:
        config = connector.config or {}
        marker_map = config.get("last_outbound_message_id_by_session")
        if not isinstance(marker_map, dict):
            marker_map = {}

        marker_map = {str(key): str(value) for key, value in marker_map.items() if key and value}
        marker_map[session_id] = message_id
        while len(marker_map) > _OUTBOUND_DEDUPE_LIMIT:
            oldest_key = next(iter(marker_map.keys()))
            marker_map.pop(oldest_key, None)

        config["last_outbound_message_id_by_session"] = marker_map
        connector.config = config

    async def _send_outbound_delivery(
        self,
        *,
        target: _OutboundDeliveryTarget,
        text: str,
        attachments: list[dict[str, Any]],
    ) -> bool:
        config = target.connector.config or {}
        platform = str(config.get("platform") or "").strip()
        if not platform:
            return False

        from ...messenger.adapters.base import MessengerResponse

        try:
            adapter = self._get_adapter(platform)
            credentials = self.get_decrypted_credentials(target.connector)
            response = MessengerResponse(
                text=text,
                chat_id=target.chat_id,
                thread_id=target.thread_id,
                attachments=attachments,
            )
            send_result = await adapter.send_multimodal_response(credentials, response)
            if bool(send_result.get("success")):
                return True
            logger.warning(
                "Messenger outbound relay failed: channel=%s mode=%s error=%s",
                target.connector.connector_instance_id,
                target.mode,
                send_result.get("error"),
            )
            return False
        except Exception as exc:
            logger.warning(
                "Messenger outbound relay exception: channel=%s mode=%s error=%s",
                target.connector.connector_instance_id,
                target.mode,
                exc,
            )
            return False

    @staticmethod
    async def _commit_outbound_marker_updates(db: AsyncSession) -> None:
        try:
            await db.commit()
        except Exception as exc:
            try:
                await db.rollback()
            except Exception as rollback_exc:
                logger.warning("Failed to rollback messenger outbound marker transaction: %s", rollback_exc)
            logger.warning("Failed to persist messenger outbound dedupe markers: %s", exc)
