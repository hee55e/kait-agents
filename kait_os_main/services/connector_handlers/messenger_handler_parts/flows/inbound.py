"""Messenger inbound webhook/polling processing mixin."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import TYPE_CHECKING, Any
from uuid import UUID

from .inbound_admission import (
    MessengerInboundAdmissionMixin,
    require_channel_ai_ownership,
    verify_channel_webhook_signature,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

class MessengerInboundMixin(MessengerInboundAdmissionMixin):
    """메신저 인바운드 진입점 및 외부 대화 호출 오케스트레이션 책임."""
    _TYPING_PULSE_INTERVAL_SECONDS = 4.0

    async def handle_webhook(
        self,
        db: AsyncSession,
        channel_uuid: str,
        request_data: dict[str, Any],
        headers: dict[str, str],
        body_bytes: bytes | None = None,
    ) -> dict[str, Any]:
        """Process a handler-owned webhook with signature and AI-owner checks."""
        connector = await self.get_channel_by_uuid(db, channel_uuid)
        if not connector:
            raise ValueError("Channel not found")

        platform = (connector.config or {}).get("platform")
        adapter = self._get_adapter(platform)
        if getattr(adapter, "replies_via_webhook_response", lambda: False)():
            raise ValueError("Provider-native synchronous webhook replies must use the public messenger router")
        credentials = self.get_decrypted_credentials(connector)
        if body_bytes is None:
            raise ValueError("Raw webhook request body is required for signature verification")

        signature_credentials = await verify_channel_webhook_signature(
            adapter=adapter,
            connector=connector,
            request_body=body_bytes,
            headers=headers,
            credentials=credentials,
        )
        await require_channel_ai_ownership(db, connector)

        message = await adapter.parse_request(request_data, headers)
        if not message:
            return {"status": "ignored", "reason": "no_message"}

        await self._process_message(db, connector, adapter, message, signature_credentials)
        return {"status": "processed"}

    async def handle_polled_message(self, message: Any, channel_id: str) -> None:
        """Polling으로 수신된 메시지 처리 (Adapter 콜백)."""
        from kait_os_main.db_models.database import AsyncSessionLocal

        async with AsyncSessionLocal() as db:
            try:
                connector = await self.get_channel_by_uuid(db, channel_id)
                if not connector:
                    logger.warning("Polled message for unknown channel %s", channel_id)
                    return

                platform = connector.config.get("platform")
                adapter = self._get_adapter(platform)
                credentials = self.get_decrypted_credentials(connector)
                await require_channel_ai_ownership(db, connector)
                await self._process_message(db, connector, adapter, message, credentials)
            except Exception as exc:
                logger.error("Error handling polled message: %s", exc)

    async def _process_message(
        self,
        db: AsyncSession,
        connector: Any,
        adapter: Any,
        message: Any,
        credentials: dict[str, str],
    ) -> None:
        """메시지 처리 및 AI 호출 공통 로직."""
        logger.info("Processing message from %s: %s...", message.platform, self._build_message_preview(message)[:50])
        if self._should_skip_inbound_message(connector, message, credentials):
            return

        config = connector.config or {}
        ai_instance_id = config.get("ai_instance_id")
        if not ai_instance_id:
            logger.error("AI Instance not configured for this channel")
            return

        dedupe_key = self._extract_message_dedupe_key(message)
        if dedupe_key and not await self._acquire_inflight_dedupe_key(dedupe_key):
            logger.info(
                "Skipping inflight duplicate messenger message: platform=%s chat_id=%s message_id=%s dedupe_key=%s",
                message.platform,
                getattr(message, "chat_id", None),
                getattr(message, "message_id", None),
                dedupe_key,
            )
            return

        try:
            session_key, session_id_override = await self.resolve_inbound_session_context(
                db=db,
                connector=connector,
                message=message,
                ai_instance_id=ai_instance_id,
            )
            stream_state, stream_callback = self._build_stream_callback(adapter, credentials, message)
            typing_task = self._start_typing_pulse_if_supported(
                adapter=adapter,
                credentials=credentials,
                message=message,
                stream_state=stream_state,
            )
            ai_user_message, ai_attachments = await adapter.build_ai_input(credentials, message)

            try:
                # Close the connector/session-resolution transaction before the
                # conversation provider stream. External conversation DB phases
                # run through their own bounded UoW.
                await db.commit()
                response_text, response_attachments, resolved_session_id = await self._invoke_external_processor(
                    db=db,
                    ai_instance_id=ai_instance_id,
                    session_type=config.get("session_type", "personal"),
                    session_key=session_key,
                    session_id_override=session_id_override,
                    connector=connector,
                    message=message,
                    ai_user_message=ai_user_message,
                    ai_attachments=ai_attachments,
                    stream_callback=stream_callback,
                    stream_state=stream_state,
                )
            finally:
                await self._stop_typing_pulse(
                    typing_task=typing_task,
                    stream_state=stream_state,
                )
            if self._should_suppress_final_text(response_text, stream_state):
                response_text = ""

            if not await self._send_processed_response(adapter, credentials, message, response_text, response_attachments):
                return

            self._record_message_processed(
                connector,
                message,
                session_id=resolved_session_id,
            )
            await self._commit_dedupe_state(db)
        finally:
            if dedupe_key:
                await self._release_inflight_dedupe_key(dedupe_key)

    def _should_skip_inbound_message(
        self,
        connector: Any,
        message: Any,
        credentials: dict[str, str] | None = None,
    ) -> bool:
        ingress_state = self.get_effective_ingress_runtime_state_for_connector(connector)
        if bool(ingress_state.get("paused")):
            logger.warning(
                "Skipping messenger message while ingress paused: platform=%s chat_id=%s message_id=%s scope=%s reason=%s",
                message.platform,
                getattr(message, "chat_id", None),
                getattr(message, "message_id", None),
                ingress_state.get("scope"),
                ingress_state.get("reason"),
            )
            return True

        if self._should_skip_discord_admission(message, credentials):
            return True
        if self._is_bot_origin_message(message):
            logger.info(
                "Skipping bot-origin messenger message: platform=%s chat_id=%s message_id=%s",
                message.platform,
                getattr(message, "chat_id", None),
                getattr(message, "message_id", None),
            )
            return True
        if self._is_duplicate_message(connector, message):
            logger.info(
                "Skipping duplicate messenger message: platform=%s chat_id=%s message_id=%s update_id=%s",
                message.platform,
                getattr(message, "chat_id", None),
                getattr(message, "message_id", None),
                self._extract_update_id(message),
            )
            return True
        return False

    @staticmethod
    def _build_message_preview(message: Any) -> str:
        if isinstance(message.text, str):
            return message.text
        return str(message.text or "")

    @staticmethod
    async def _send_typing_if_supported(adapter: Any, credentials: dict[str, str], message: Any) -> None:
        if hasattr(adapter, "send_typing") and message.chat_id:
            await adapter.send_typing(credentials, message.chat_id)

    def _start_typing_pulse_if_supported(
        self,
        *,
        adapter: Any,
        credentials: dict[str, str],
        message: Any,
        stream_state: dict[str, Any],
    ) -> asyncio.Task | None:
        if bool(getattr(adapter, "replies_via_webhook_response", lambda: False)()):
            return None
        if not hasattr(adapter, "send_typing"):
            return None
        if not getattr(message, "chat_id", None):
            return None
        stream_state.setdefault("first_token_received", False)
        stream_state.setdefault("typing_stop_requested", False)
        return asyncio.create_task(
            self._typing_pulse_loop(
                adapter=adapter,
                credentials=credentials,
                message=message,
                stream_state=stream_state,
            )
        )

    async def _typing_pulse_loop(
        self,
        *,
        adapter: Any,
        credentials: dict[str, str],
        message: Any,
        stream_state: dict[str, Any],
    ) -> None:
        interval = float(getattr(self, "_TYPING_PULSE_INTERVAL_SECONDS", 4.0) or 4.0)
        if interval <= 0:
            interval = 4.0

        while True:
            if stream_state.get("typing_stop_requested"):
                return
            if stream_state.get("first_token_received"):
                return
            await self._send_typing_if_supported(adapter, credentials, message)
            await asyncio.sleep(interval)

    @staticmethod
    async def _stop_typing_pulse(*, typing_task: asyncio.Task | None, stream_state: dict[str, Any]) -> None:
        stream_state["typing_stop_requested"] = True
        if typing_task is None:
            return
        typing_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await typing_task

    def _build_stream_callback(
        self,
        adapter: Any,
        credentials: dict[str, str],
        message: Any,
    ) -> tuple[dict[str, Any], Any]:
        stream_state: dict[str, Any] = {}
        stream_callback = None
        replies_directly = bool(getattr(adapter, "replies_via_webhook_response", lambda: False)())
        if not replies_directly and getattr(adapter, "platform", None) != "custom":
            stream_callback = self.create_tool_progress_callback(
                adapter=adapter,
                credentials=credentials,
                message=message,
                state=stream_state,
            )
        return stream_state, stream_callback

    async def _invoke_external_processor(
        self,
        *,
        db: AsyncSession,
        ai_instance_id: str,
        session_type: str,
        session_key: str,
        session_id_override: UUID | None,
        connector: Any,
        message: Any,
        ai_user_message: str,
        ai_attachments: list[dict[str, Any]],
        stream_callback: Any,
        stream_state: dict[str, Any],
    ) -> tuple[str, list[dict[str, Any]], UUID | None]:
        from kait_os_main.services.conversation.external import process_external_message

        response_text = ""
        response_attachments: list[dict[str, Any]] = []
        resolved_session_id = session_id_override
        try:
            response_result = await process_external_message(
                db=db,
                ai_instance_id=UUID(ai_instance_id),
                user_message=ai_user_message,
                session_key=session_key,
                connector_instance_id=UUID(str(connector.connector_instance_id)),
                session_type=session_type,
                session_id_override=session_id_override,
                metadata=self._build_external_metadata(connector, message, ai_attachments),
                attachments=ai_attachments,
                on_stream_event=stream_callback,
                return_result=True,
            )
            response_text, response_attachments, resolved_session_id = self._extract_external_response_payload(
                response_result
            )
        except Exception as exc:
            logger.error("External processor error: %s", exc)
            response_text = f"[오류] {exc}"
        finally:
            await self.finalize_tool_progress_callback(stream_state)
        return response_text, response_attachments, resolved_session_id

    @staticmethod
    def _build_external_metadata(connector: Any, message: Any, ai_attachments: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "platform": message.platform,
            "user_id": message.user_id,
            "username": message.username,
            "display_name": getattr(message, "display_name", None),
            "chat_id": message.chat_id,
            "channel_id": str(connector.connector_instance_id),
            "message_id": message.message_id,
            "thread_id": message.thread_id,
            "is_mention": message.is_mention,
            "is_reply": message.is_reply,
            "attachment_count": len(ai_attachments),
        }

    def _extract_external_response_payload(
        self,
        response_result: Any,
    ) -> tuple[str, list[dict[str, Any]], UUID | None]:
        if isinstance(response_result, str):
            return response_result, [], None

        text = getattr(response_result, "text", "")
        attachments = getattr(response_result, "attachments", []) or []
        session_id = self._extract_external_response_session_id(response_result)
        return text, self.select_delivery_attachments(attachments), session_id

    @staticmethod
    def _extract_external_response_session_id(response_result: Any) -> UUID | None:
        raw_session_id = getattr(response_result, "session_id", None)
        if raw_session_id is None:
            return None
        if isinstance(raw_session_id, UUID):
            return raw_session_id
        try:
            return UUID(str(raw_session_id))
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _should_suppress_final_text(response_text: str, stream_state: dict[str, Any]) -> bool:
        streamed_text_count = int(stream_state.get("streamed_text_count", 0) or 0)
        return streamed_text_count > 0 and not str(response_text).startswith("[오류]")

    @staticmethod
    async def _commit_dedupe_state(db: AsyncSession) -> None:
        try:
            await db.commit()
        except Exception as exc:
            logger.warning("Failed to persist messenger dedupe state: %s", exc)

    async def _send_processed_response(
        self,
        adapter: Any,
        credentials: dict[str, str],
        message: Any,
        response_text: str,
        response_attachments: list[dict[str, Any]],
    ) -> bool:
        normalized_text = response_text if isinstance(response_text, str) else str(response_text or "")
        if not normalized_text.strip():
            normalized_text = ""

        if not normalized_text and not response_attachments:
            return True

        from ...messenger.adapters.base import MessengerResponse

        response = MessengerResponse(
            text=normalized_text,
            chat_id=message.chat_id,
            reply_to_message_id=message.message_id if message.is_reply else None,
            thread_id=message.thread_id,
            attachments=response_attachments,
            response_context=getattr(message, "response_context", {}) or {},
        )
        result = await adapter.send_multimodal_response(credentials, response)
        if result.get("success"):
            return True

        logger.error("Failed to send response: %s", result.get("error"))
        return False

    @staticmethod
    def _is_bot_origin_message(message: Any) -> bool:
        platform = str(getattr(message, "platform", "") or "").strip().lower()
        raw = getattr(message, "raw_data", None)
        if not isinstance(raw, dict):
            raw = {}

        if platform == "telegram":
            payload = (
                raw.get("message")
                or raw.get("edited_message")
                or raw.get("channel_post")
                or raw.get("edited_channel_post")
            )
            if isinstance(payload, dict):
                sender = payload.get("from")
                if isinstance(sender, dict) and bool(sender.get("is_bot")):
                    return True
            return False

        if platform == "slack":
            event = raw.get("event")
            if isinstance(event, dict) and (event.get("bot_id") or event.get("bot_profile")):
                return True
            return False

        if platform == "discord":
            event = raw.get("event")
            if isinstance(event, dict):
                author = event.get("author")
                if isinstance(author, dict) and bool(author.get("bot")):
                    return True
            if bool(raw.get("author_bot")):
                return True
            return False

        return False
