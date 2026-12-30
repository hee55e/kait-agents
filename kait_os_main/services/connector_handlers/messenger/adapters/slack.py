"""
Slack Messenger Adapter

Slack Events API를 통해 메시지 수신, Slack Web API로 응답을 전송합니다.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import hmac
import json
import logging
import mimetypes
import time
from typing import Any

import httpx

from .base import (
    BaseMessengerAdapter,
    MessengerInteractionCapabilities,
    MessengerMessage,
    MessengerPinAction,
    MessengerReactionAction,
    MessengerResponse,
    WebhookDispatchDirective,
)

logger = logging.getLogger(__name__)

SLACK_API_BASE = "https://slack.com/api"
SLACK_REQUEST_TTL_SECONDS = 60 * 5
SLACK_STREAM_MAX_MARKDOWN_TEXT_LENGTH = 12000


class SlackAdapter(BaseMessengerAdapter):
    """
    Slack Bot Adapter

    - 수신: Slack Events API (webhook)
    - 발신: chat.postMessage
    """

    @property
    def platform(self) -> str:
        return "slack"

    def max_text_length(self) -> int | None:
        return 40000

    def supported_connection_modes(self) -> tuple[str, ...]:
        return ("webhook", "socket_mode")

    def interaction_capabilities(self) -> MessengerInteractionCapabilities:
        return MessengerInteractionCapabilities(pin=True, reaction_add=True)

    _socket_mode_tasks: dict[str, asyncio.Task] = {}
    _socket_mode_active: dict[str, bool] = {}

    async def register_webhook(
        self,
        credentials: dict[str, str],
        webhook_url: str,
        channel_id: str,
    ) -> dict[str, Any]:
        """Slack 연결 모드(webhook/socket_mode) 설정 검증."""
        del webhook_url
        try:
            connection_mode = self.resolve_connection_mode(credentials)
        except ValueError as exc:
            return {"success": False, "error": str(exc)}

        if connection_mode == "socket_mode":
            app_token = credentials.get("app_token")
            bot_token = credentials.get("bot_token")
            if not isinstance(app_token, str) or not app_token:
                return {
                    "success": False,
                    "error": "Socket Mode requires app_token (xapp-...)",
                }
            if not isinstance(bot_token, str) or not bot_token:
                return {
                    "success": False,
                    "error": "Socket Mode requires bot_token (xoxb-...)",
                }
            return {
                "success": True,
                "message": "Slack Socket Mode is enabled",
                "mode": "socket_mode",
                "webhook_registered": False,
                "channel_id": channel_id,
            }

        if connection_mode != "webhook":
            return {
                "success": False,
                "error": "Slack adapter supports 'webhook' and 'socket_mode' modes",
            }

        return {
            "success": True,
            "message": "Configure Request URL in Slack App settings",
            "mode": "webhook",
            "webhook_registered": True,
            "manual_setup_required": True,
        }

    async def unregister_webhook(
        self,
        credentials: dict[str, str],
    ) -> dict[str, Any]:
        if self.resolve_connection_mode(credentials) != "webhook":
            return {"success": True, "message": "No Slack Request URL cleanup is required"}
        return {
            "success": False,
            "error": "Remove the Request URL in Slack App settings, then confirm manual cleanup",
            "manual_cleanup_required": True,
        }

    async def start_polling(
        self,
        credentials: dict[str, str],
        channel_id: str,
        callback: Any,
    ) -> None:
        connection_mode = self.resolve_connection_mode(credentials)
        if connection_mode != "socket_mode":
            return

        if channel_id in self._socket_mode_tasks:
            return

        self._socket_mode_active[channel_id] = True
        self._socket_mode_tasks[channel_id] = asyncio.create_task(
            self._socket_mode_loop(
                credentials=credentials,
                channel_id=channel_id,
                callback=callback,
            )
        )
        logger.info("Slack Socket Mode started for channel %s", channel_id)

    async def stop_polling(self, channel_id: str) -> None:
        self._socket_mode_active[channel_id] = False
        task = self._socket_mode_tasks.pop(channel_id, None)
        if task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        logger.info("Slack Socket Mode stopped for channel %s", channel_id)

    async def stop_all_polling(self) -> int:
        """현재 adapter가 소유한 모든 Slack Socket Mode task를 중지한다."""
        channel_ids = sorted(set(self._socket_mode_tasks) | set(self._socket_mode_active))
        for channel_id in channel_ids:
            await self.stop_polling(channel_id)
        return len(channel_ids)

    async def get_webhook_dispatch_directive(
        self,
        request_data: dict[str, Any],
        headers: dict[str, str],
    ) -> WebhookDispatchDirective | None:
        del headers
        request_type = request_data.get("type")
        if request_type == "url_verification":
            challenge = request_data.get("challenge")
            if isinstance(challenge, str) and challenge:
                return WebhookDispatchDirective(
                    response_body={"challenge": challenge},
                    status_code=200,
                    process_message=False,
                )
            return WebhookDispatchDirective(
                response_body={"error": "missing_challenge"},
                status_code=400,
                process_message=False,
            )

        if request_type == "event_callback":
            # Slack은 3초 내 ACK가 필요하므로 기본 비동기 처리로 돌린다.
            return WebhookDispatchDirective(
                response_body={"ok": True},
                status_code=200,
                process_message=True,
                async_process_message=True,
            )

        if request_type == "app_rate_limited":
            return WebhookDispatchDirective(
                response_body={"ok": True},
                status_code=200,
                process_message=False,
            )
        return None

    async def parse_request(
        self,
        request_data: dict[str, Any],
        headers: dict[str, str],
    ) -> MessengerMessage | None:
        """Slack Event payload를 MessengerMessage로 변환."""
        del headers

        if request_data.get("type") != "event_callback":
            return None

        event = request_data.get("event")
        if not isinstance(event, dict):
            return None
        if event.get("type") != "message":
            return None

        # bot message/수정 이벤트 등은 제외
        if event.get("subtype") or event.get("bot_id") or event.get("bot_profile"):
            return None

        text = event.get("text")
        text_value = text if isinstance(text, str) else ""
        attachments = self._parse_attachments(event)
        if not text_value.strip() and not attachments:
            return None

        user_id = event.get("user")
        if not isinstance(user_id, str) or not user_id:
            user_id = "unknown"

        channel_id = event.get("channel")
        if not isinstance(channel_id, str) or not channel_id:
            channel_id = ""

        ts = event.get("ts")
        message_id = ts if isinstance(ts, str) else ""

        thread_ts = event.get("thread_ts")
        thread_id = thread_ts if isinstance(thread_ts, str) and thread_ts else None
        is_reply = bool(thread_id and thread_id != message_id)

        channel_type = event.get("channel_type")
        is_mention = bool(channel_type == "im" or text_value.strip().startswith("<@"))

        return MessengerMessage(
            text=text_value,
            user_id=user_id,
            username=user_id,
            display_name=user_id,
            chat_id=channel_id,
            message_id=message_id,
            thread_id=thread_id,
            attachments=attachments,
            is_mention=is_mention,
            is_reply=is_reply,
            reply_to_message_id=thread_id if is_reply else None,
            raw_data=request_data,
            platform="slack",
        )

    async def build_ai_input(
        self,
        credentials: dict[str, str],
        message: MessengerMessage,
    ) -> tuple[str, list[dict[str, Any]]]:
        """
        Slack 첨부의 private URL을 bot token으로 다운로드해 AI 입력 첨부로 정규화한다.
        """
        text = message.text if isinstance(message.text, str) else str(message.text or "")
        normalized_attachments: list[dict[str, Any]] = []
        pending: list[tuple[int, dict[str, Any]]] = []

        for index, attachment in enumerate(message.attachments or []):
            if not isinstance(attachment, dict):
                continue
            direct = self._normalize_attachment_for_ai_input(attachment, index=index)
            if direct:
                normalized_attachments.append(direct)
                continue
            pending.append((index, attachment))

        if not pending:
            return text, normalized_attachments

        bot_token = credentials.get("bot_token")
        if not isinstance(bot_token, str) or not bot_token:
            logger.warning("Slack bot_token is missing, attachment resolution skipped.")
            return text, normalized_attachments

        tasks = [
            asyncio.create_task(
                self._resolve_slack_attachment_for_ai(
                    bot_token=bot_token,
                    attachment=attachment,
                    index=index,
                )
            )
            for index, attachment in pending
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        for result in results:
            if isinstance(result, Exception):
                logger.warning("Failed to resolve Slack attachment: %s", result)
                continue
            if result:
                normalized_attachments.append(result)

        return text, normalized_attachments

    async def verify_signature(
        self,
        request_body: bytes,
        headers: dict[str, str],
        credentials: dict[str, str],
    ) -> bool:
        """
        Slack 요청 서명 검증.

        ref: https://api.slack.com/authentication/verifying-requests-from-slack
        """
        signing_secret = credentials.get("signing_secret")
        if not isinstance(signing_secret, str) or not signing_secret:
            logger.warning("Slack signing_secret is missing")
            return False

        timestamp = self._get_header_value(headers, "x-slack-request-timestamp")
        signature = self._get_header_value(headers, "x-slack-signature")
        if not timestamp or not signature:
            logger.warning("Missing Slack signature headers")
            return False

        try:
            ts_value = int(timestamp)
        except (TypeError, ValueError):
            logger.warning("Invalid Slack request timestamp: %s", timestamp)
            return False

        now = int(time.time())
        if abs(now - ts_value) > SLACK_REQUEST_TTL_SECONDS:
            logger.warning("Slack request timestamp is out of allowed window")
            return False

        body_text = request_body.decode("utf-8", errors="replace")
        sig_basestring = f"v0:{timestamp}:{body_text}".encode("utf-8")
        expected = "v0=" + hmac.new(
            signing_secret.encode("utf-8"),
            sig_basestring,
            hashlib.sha256,
        ).hexdigest()
        return hmac.compare_digest(signature, expected)

    async def send_response(
        self,
        credentials: dict[str, str],
        response: MessengerResponse,
    ) -> dict[str, Any]:
        """Slack 채널/스레드로 메시지 전송."""
        bot_token = credentials.get("bot_token")
        if not bot_token:
            return {"success": False, "error": "Bot token is required"}
        if not response.chat_id:
            return {"success": False, "error": "chat_id is required"}

        text = self.truncate_text(self.format_text_for_platform(response.text), max_length=40000)
        payload: dict[str, Any] = {
            "channel": response.chat_id,
            "text": text,
        }

        thread_ts = response.thread_id or response.reply_to_message_id
        if isinstance(thread_ts, str) and thread_ts:
            payload["thread_ts"] = thread_ts

        if response.attachments:
            payload["unfurl_links"] = False
            payload["unfurl_media"] = False

        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(
                    f"{SLACK_API_BASE}/chat.postMessage",
                    headers={
                        "Authorization": f"Bearer {bot_token}",
                        "Content-Type": "application/json; charset=utf-8",
                    },
                    json=payload,
                )
                data = resp.json()
        except Exception as exc:
            logger.error("Slack API error: %s", exc)
            return {"success": False, "error": str(exc)}

        if data.get("ok"):
            return {"success": True, "message_id": data.get("ts")}

        error = data.get("error") or data.get("message") or "Unknown error"
        logger.error("Slack chat.postMessage failed: %s", error)
        return {"success": False, "error": str(error)}

    async def send_attachment(
        self,
        credentials: dict[str, str],
        response: MessengerResponse,
        attachment: dict[str, Any],
    ) -> dict[str, Any]:
        """
        Slack 파일 업로드 API 복잡도를 피하기 위해 URL attachment는 링크 메시지로 전달한다.
        """
        url = self._resolve_attachment_public_url(attachment)
        if not url:
            return {"success": False, "error": "No attachment URL available"}

        caption = attachment.get("caption")
        caption_text = caption.strip() if isinstance(caption, str) and caption.strip() else ""
        text = f"{caption_text}\n{url}" if caption_text else url
        return await self.send_response(
            credentials,
            MessengerResponse(
                text=text,
                chat_id=response.chat_id,
                thread_id=response.thread_id,
                reply_to_message_id=response.reply_to_message_id,
            ),
        )

    async def send_typing(
        self,
        credentials: dict[str, str],
        chat_id: str,
    ) -> None:
        bot_token = credentials.get("bot_token")
        if not bot_token or not chat_id:
            return
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                await client.post(
                    f"{SLACK_API_BASE}/chat.typing",
                    headers={
                        "Authorization": f"Bearer {bot_token}",
                        "Content-Type": "application/json; charset=utf-8",
                    },
                    json={"channel": chat_id},
                )
        except Exception as exc:
            logger.debug("Failed to send Slack typing indicator: %s", exc)

    async def set_message_pin(
        self,
        credentials: dict[str, str],
        action: MessengerPinAction,
    ) -> dict[str, Any]:
        bot_token = credentials.get("bot_token")
        if not isinstance(bot_token, str) or not bot_token:
            return {"success": False, "error": "Bot token is required"}

        channel = str(action.target.chat_id or "").strip()
        message_ts = str(action.target.message_id or "").strip()
        if not channel:
            return {"success": False, "error": "chat_id is required"}
        if not message_ts:
            return {"success": False, "error": "message_id is required"}

        method = "pins.add" if action.pinned else "pins.remove"
        data = await self._call_slack_api(
            bot_token=bot_token,
            method=method,
            payload={"channel": channel, "timestamp": message_ts},
            timeout=20.0,
        )
        if data.get("ok"):
            return {"success": True}

        error = data.get("error") or data.get("message") or "Unknown error"
        logger.warning("Slack %s failed: %s", method, error)
        return {"success": False, "error": str(error)}

    async def add_message_reaction(
        self,
        credentials: dict[str, str],
        action: MessengerReactionAction,
    ) -> dict[str, Any]:
        bot_token = credentials.get("bot_token")
        if not isinstance(bot_token, str) or not bot_token:
            return {"success": False, "error": "Bot token is required"}

        channel = str(action.target.chat_id or "").strip()
        message_ts = str(action.target.message_id or "").strip()
        if not channel:
            return {"success": False, "error": "chat_id is required"}
        if not message_ts:
            return {"success": False, "error": "message_id is required"}

        reaction_name = self._normalize_reaction_name(action.emoji)
        if not reaction_name:
            return {
                "success": False,
                "error": "Slack reaction은 :thumbsup: 또는 thumbsup 형식 이름이 필요합니다.",
            }

        data = await self._call_slack_api(
            bot_token=bot_token,
            method="reactions.add",
            payload={"channel": channel, "timestamp": message_ts, "name": reaction_name},
            timeout=20.0,
        )
        if data.get("ok"):
            return {"success": True}

        error = data.get("error") or data.get("message") or "Unknown error"
        logger.warning("Slack reactions.add failed: %s", error)
        return {"success": False, "error": str(error)}

    async def start_text_stream(
        self,
        credentials: dict[str, str],
        message: MessengerMessage,
        *,
        initial_text: str,
    ) -> dict[str, Any] | None:
        bot_token = credentials.get("bot_token")
        if not isinstance(bot_token, str) or not bot_token:
            return None

        channel = message.chat_id
        if not isinstance(channel, str) or not channel:
            return None

        thread_ts = self._resolve_stream_thread_ts(message)
        if not thread_ts:
            return None

        payload: dict[str, Any] = {"channel": channel, "thread_ts": thread_ts}
        recipient_team_id, recipient_user_id = self._resolve_stream_recipient(message)
        if recipient_team_id and recipient_user_id:
            payload["recipient_team_id"] = recipient_team_id
            payload["recipient_user_id"] = recipient_user_id

        chunks = self.split_text_for_platform(
            self.format_text_for_platform(initial_text),
            max_length=SLACK_STREAM_MAX_MARKDOWN_TEXT_LENGTH,
        )
        if chunks:
            payload["markdown_text"] = chunks[0]

        data = await self._call_slack_api(
            bot_token=bot_token,
            method="chat.startStream",
            payload=payload,
            timeout=30.0,
        )
        if not data.get("ok"):
            logger.info(
                "Slack chat.startStream unavailable, fallback to default send path: %s",
                data.get("error") or "unknown",
            )
            return None

        ts = data.get("ts")
        if not isinstance(ts, str) or not ts:
            return None

        stream_context: dict[str, Any] = {"channel": channel, "ts": ts}

        for chunk in chunks[1:]:
            append_ok = await self.append_text_stream(
                credentials=credentials,
                stream_context=stream_context,
                text=chunk,
            )
            if not append_ok:
                break

        return stream_context

    async def append_text_stream(
        self,
        credentials: dict[str, str],
        stream_context: dict[str, Any],
        *,
        text: str,
    ) -> bool:
        bot_token = credentials.get("bot_token")
        if not isinstance(bot_token, str) or not bot_token:
            return False

        channel = stream_context.get("channel")
        ts = stream_context.get("ts")
        if not isinstance(channel, str) or not channel:
            return False
        if not isinstance(ts, str) or not ts:
            return False

        chunks = self.split_text_for_platform(
            self.format_text_for_platform(text),
            max_length=SLACK_STREAM_MAX_MARKDOWN_TEXT_LENGTH,
        )
        if not chunks:
            return True

        for chunk in chunks:
            data = await self._call_slack_api(
                bot_token=bot_token,
                method="chat.appendStream",
                payload={
                    "channel": channel,
                    "ts": ts,
                    "markdown_text": chunk,
                },
                timeout=30.0,
            )
            if not data.get("ok"):
                logger.warning("Slack chat.appendStream failed: %s", data.get("error") or "unknown")
                return False
        return True

    async def stop_text_stream(
        self,
        credentials: dict[str, str],
        stream_context: dict[str, Any],
    ) -> bool:
        bot_token = credentials.get("bot_token")
        if not isinstance(bot_token, str) or not bot_token:
            return False

        channel = stream_context.get("channel")
        ts = stream_context.get("ts")
        if not isinstance(channel, str) or not channel:
            return False
        if not isinstance(ts, str) or not ts:
            return False

        data = await self._call_slack_api(
            bot_token=bot_token,
            method="chat.stopStream",
            payload={
                "channel": channel,
                "ts": ts,
            },
            timeout=30.0,
        )
        if not data.get("ok"):
            logger.warning("Slack chat.stopStream failed: %s", data.get("error") or "unknown")
            return False
        return True

    async def get_bot_info(
        self,
        credentials: dict[str, str],
    ) -> dict[str, Any] | None:
        bot_token = credentials.get("bot_token")
        if not bot_token:
            return None
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(
                    f"{SLACK_API_BASE}/auth.test",
                    headers={
                        "Authorization": f"Bearer {bot_token}",
                        "Content-Type": "application/json; charset=utf-8",
                    },
                    json={},
                )
                data = resp.json()
        except Exception as exc:
            logger.warning("Slack auth.test failed: %s", exc)
            return None

        if not data.get("ok"):
            return None

        return {
            "id": data.get("user_id"),
            "username": data.get("user"),
            "team_id": data.get("team_id"),
            "team": data.get("team"),
        }

    async def _call_slack_api(
        self,
        *,
        bot_token: str,
        method: str,
        payload: dict[str, Any],
        timeout: float,
    ) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post(
                    f"{SLACK_API_BASE}/{method}",
                    headers={
                        "Authorization": f"Bearer {bot_token}",
                        "Content-Type": "application/json; charset=utf-8",
                    },
                    json=payload,
                )
            data = resp.json()
            if isinstance(data, dict):
                return data
            return {"ok": False, "error": f"invalid_response:{method}"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    @staticmethod
    def _resolve_stream_thread_ts(message: MessengerMessage) -> str | None:
        thread_ts = message.thread_id if isinstance(message.thread_id, str) else None
        if thread_ts and thread_ts.strip():
            return thread_ts.strip()
        message_ts = message.message_id if isinstance(message.message_id, str) else None
        if message_ts and message_ts.strip():
            return message_ts.strip()
        return None

    @staticmethod
    def _normalize_reaction_name(emoji: Any) -> str | None:
        value = str(emoji or "").strip()
        if not value:
            return None

        if value.startswith(":") and value.endswith(":") and len(value) > 2:
            value = value[1:-1].strip()
        candidate = value.lower()
        if not candidate:
            return None

        allowed = set("abcdefghijklmnopqrstuvwxyz0123456789_+-")
        if any(ch not in allowed for ch in candidate):
            return None
        return candidate

    @staticmethod
    def _resolve_stream_recipient(message: MessengerMessage) -> tuple[str | None, str | None]:
        raw_data = message.raw_data if isinstance(message.raw_data, dict) else {}
        event = raw_data.get("event")
        channel_type = event.get("channel_type") if isinstance(event, dict) else None
        if channel_type == "im":
            return None, None

        team_id = raw_data.get("team_id")
        if not isinstance(team_id, str) or not team_id.strip():
            authorizations = raw_data.get("authorizations")
            if isinstance(authorizations, list):
                for item in authorizations:
                    if not isinstance(item, dict):
                        continue
                    candidate = item.get("team_id")
                    if isinstance(candidate, str) and candidate.strip():
                        team_id = candidate.strip()
                        break

        user_id = message.user_id if isinstance(message.user_id, str) else None
        if not isinstance(team_id, str) or not team_id.strip():
            return None, None
        if not user_id or not user_id.strip():
            return None, None
        return team_id.strip(), user_id.strip()

    def _parse_attachments(self, event: dict[str, Any]) -> list[dict[str, Any]]:
        files = event.get("files")
        if not isinstance(files, list):
            return []

        attachments: list[dict[str, Any]] = []
        for file_obj in files:
            if not isinstance(file_obj, dict):
                continue
            mime = file_obj.get("mimetype")
            if isinstance(mime, str):
                lowered = mime.lower()
                if lowered.startswith("image/"):
                    media_type = "image"
                elif lowered.startswith("video/"):
                    media_type = "video"
                elif lowered.startswith("audio/"):
                    media_type = "audio"
                else:
                    media_type = "file"
            else:
                media_type = "file"

            attachments.append(
                {
                    "type": media_type,
                    "file_id": file_obj.get("id"),
                    "file_name": file_obj.get("name"),
                    "mime_type": mime,
                    "private_url": file_obj.get("url_private"),
                    "private_url_download": file_obj.get("url_private_download"),
                    "size": file_obj.get("size"),
                }
            )
        return attachments

    async def _resolve_slack_attachment_for_ai(
        self,
        *,
        bot_token: str,
        attachment: dict[str, Any],
        index: int,
    ) -> dict[str, Any] | None:
        file_url = attachment.get("private_url_download") or attachment.get("private_url")
        if not isinstance(file_url, str) or not file_url:
            return None

        try:
            async with httpx.AsyncClient(timeout=45.0) as client:
                resp = await client.get(
                    file_url,
                    headers={"Authorization": f"Bearer {bot_token}"},
                )
                resp.raise_for_status()
                file_bytes = resp.content
        except Exception as exc:
            logger.warning("Slack file download failed: %s", exc)
            return None

        filename = attachment.get("file_name")
        if not isinstance(filename, str) or not filename.strip():
            filename = f"slack_attachment_{index + 1}"
        filename = filename.strip()

        mime = attachment.get("mime_type")
        if not isinstance(mime, str) or not mime.strip():
            guessed, _ = mimetypes.guess_type(filename)
            mime = guessed or "application/octet-stream"

        return {
            "filename": filename,
            "content_base64": base64.b64encode(file_bytes).decode("utf-8"),
            "mime": mime,
        }

    async def _socket_mode_loop(
        self,
        *,
        credentials: dict[str, str],
        channel_id: str,
        callback: Any,
    ) -> None:
        app_token = credentials.get("app_token")
        if not isinstance(app_token, str) or not app_token:
            logger.error("Slack Socket Mode app_token missing for channel %s", channel_id)
            self._socket_mode_active[channel_id] = False
            return

        reconnect_delay = 1.0
        max_reconnect_delay = 30.0

        while self._socket_mode_active.get(channel_id):
            socket_url = await self._open_socket_mode_url(app_token)
            if not socket_url:
                await asyncio.sleep(reconnect_delay)
                reconnect_delay = min(max_reconnect_delay, reconnect_delay * 2.0)
                continue

            try:
                import websockets
            except Exception as exc:
                logger.error("websockets package is required for Slack Socket Mode: %s", exc)
                self._socket_mode_active[channel_id] = False
                return

            try:
                async with websockets.connect(socket_url, ping_interval=20, ping_timeout=20) as ws:
                    reconnect_delay = 1.0
                    async for raw_message in ws:
                        if not self._socket_mode_active.get(channel_id):
                            return
                        envelope = self._safe_json_loads(raw_message)
                        if not isinstance(envelope, dict):
                            continue
                        envelope_id = envelope.get("envelope_id")
                        if isinstance(envelope_id, str) and envelope_id:
                            with contextlib.suppress(Exception):
                                await ws.send(json.dumps({"envelope_id": envelope_id}))
                        request_payload = self._normalize_socket_mode_payload(envelope)
                        if not request_payload:
                            continue
                        parsed_message = await self.parse_request(request_payload, {})
                        if not parsed_message:
                            continue
                        try:
                            await callback(parsed_message)
                        except Exception as exc:
                            logger.warning("Slack Socket Mode callback failed: %s", exc)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Slack Socket Mode loop error: %s", exc)
                await asyncio.sleep(reconnect_delay)
                reconnect_delay = min(max_reconnect_delay, reconnect_delay * 2.0)

    async def _open_socket_mode_url(self, app_token: str) -> str | None:
        data = await self._call_slack_api(
            bot_token=app_token,
            method="apps.connections.open",
            payload={},
            timeout=20.0,
        )
        if not data.get("ok"):
            logger.warning("Slack apps.connections.open failed: %s", data.get("error") or "unknown")
            return None
        url = data.get("url")
        if isinstance(url, str) and url:
            return url
        return None

    @staticmethod
    def _safe_json_loads(payload: Any) -> dict[str, Any] | None:
        if not isinstance(payload, str):
            return None
        try:
            parsed = json.loads(payload)
        except Exception:
            return None
        return parsed if isinstance(parsed, dict) else None

    @staticmethod
    def _normalize_socket_mode_payload(envelope: dict[str, Any]) -> dict[str, Any] | None:
        payload = envelope.get("payload")
        if not isinstance(payload, dict):
            return None

        payload_type = payload.get("type")
        if payload_type == "event_callback":
            return payload

        if payload_type == "events_api":
            event = payload.get("event")
            if not isinstance(event, dict):
                return None
            normalized = {
                "type": "event_callback",
                "event": event,
            }
            for key in ("team_id", "api_app_id", "event_id", "event_time", "authorizations"):
                value = payload.get(key)
                if value is not None:
                    normalized[key] = value
            return normalized

        return None
