"""
Discord Messenger Adapter

Discord Interactions Endpoint(webhook)로 요청을 수신하고,
Bot REST API로 메시지를 전송합니다.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import mimetypes
import random
from typing import Any
from urllib.parse import quote

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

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

DISCORD_API_BASE = "https://discord.com/api/v10"
DISCORD_TYPE_PING = 1
DISCORD_TYPE_APPLICATION_COMMAND = 2
DISCORD_RESP_PONG = 1
DISCORD_RESP_CHANNEL_MESSAGE_WITH_SOURCE = 4
DISCORD_COMMAND_OPTION_TYPE_ATTACHMENT = 11
DISCORD_GATEWAY_BASE_INTENTS = (1 << 0) | (1 << 9) | (1 << 12)
DISCORD_GATEWAY_MESSAGE_CONTENT_INTENT = 1 << 15


class DiscordAdapter(BaseMessengerAdapter):
    """
    Discord Bot Adapter

    - 수신: Interactions Endpoint
    - 발신: Bot Token 기반 채널 메시지 API
    """

    @property
    def platform(self) -> str:
        return "discord"

    def max_text_length(self) -> int | None:
        return 2000

    def supported_connection_modes(self) -> tuple[str, ...]:
        # Gateway is the owner-friendly default: no public HTTPS endpoint is
        # needed, while signed Interactions remains available as an alternative.
        return ("gateway", "webhook")

    def interaction_capabilities(self) -> MessengerInteractionCapabilities:
        return MessengerInteractionCapabilities(outbound_send=True, pin=True, reaction_add=True)

    _gateway_tasks: dict[str, asyncio.Task] = {}
    _gateway_active: dict[str, bool] = {}

    async def register_webhook(
        self,
        credentials: dict[str, str],
        webhook_url: str,
        channel_id: str,
    ) -> dict[str, Any]:
        """Discord 연결 모드(webhook/gateway) 설정 검증."""
        del webhook_url
        try:
            connection_mode = self.resolve_connection_mode(credentials)
        except ValueError as exc:
            return {"success": False, "error": str(exc)}

        if connection_mode == "gateway":
            bot_token = credentials.get("bot_token")
            if not isinstance(bot_token, str) or not bot_token:
                return {
                    "success": False,
                    "error": "Gateway mode requires bot_token",
                }
            return {
                "success": True,
                "message": "Discord Gateway mode is enabled",
                "mode": "gateway",
                "webhook_registered": False,
                "channel_id": channel_id,
            }

        if connection_mode != "webhook":
            return {
                "success": False,
                "error": "Discord adapter supports 'webhook' and 'gateway' modes",
            }

        return {
            "success": True,
            "message": "Configure Interactions Endpoint in Discord Developer Portal",
            "mode": "webhook",
            "webhook_registered": True,
            "manual_setup_required": True,
        }

    async def unregister_webhook(
        self,
        credentials: dict[str, str],
    ) -> dict[str, Any]:
        if self.resolve_connection_mode(credentials) != "webhook":
            return {"success": True, "message": "No Discord Interactions Endpoint cleanup is required"}
        return {
            "success": False,
            "error": "Remove the Interactions Endpoint in Discord Developer Portal, then confirm manual cleanup",
            "manual_cleanup_required": True,
        }

    async def start_polling(
        self,
        credentials: dict[str, str],
        channel_id: str,
        callback: Any,
    ) -> None:
        connection_mode = self.resolve_connection_mode(credentials)
        if connection_mode != "gateway":
            return

        if channel_id in self._gateway_tasks:
            return

        self._gateway_active[channel_id] = True
        self._gateway_tasks[channel_id] = asyncio.create_task(
            self._gateway_loop(
                credentials=credentials,
                channel_id=channel_id,
                callback=callback,
            )
        )
        logger.info("Discord Gateway started for channel %s", channel_id)

    async def stop_polling(self, channel_id: str) -> None:
        self._gateway_active[channel_id] = False
        task = self._gateway_tasks.pop(channel_id, None)
        if task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        logger.info("Discord Gateway stopped for channel %s", channel_id)

    async def stop_all_polling(self) -> int:
        """현재 adapter가 소유한 모든 Discord Gateway task를 중지한다."""
        channel_ids = sorted(set(self._gateway_tasks) | set(self._gateway_active))
        for channel_id in channel_ids:
            await self.stop_polling(channel_id)
        return len(channel_ids)

    async def get_webhook_dispatch_directive(
        self,
        request_data: dict[str, Any],
        headers: dict[str, str],
    ) -> WebhookDispatchDirective | None:
        del headers
        interaction_type = request_data.get("type")

        if interaction_type == DISCORD_TYPE_PING:
            return WebhookDispatchDirective(
                response_body={"type": DISCORD_RESP_PONG},
                status_code=200,
                process_message=False,
            )

        if interaction_type == DISCORD_TYPE_APPLICATION_COMMAND:
            # Discord interaction은 3초 내 ACK 필요.
            return WebhookDispatchDirective(
                response_body={
                    "type": DISCORD_RESP_CHANNEL_MESSAGE_WITH_SOURCE,
                    "data": {
                        "content": "요청을 처리 중입니다...",
                        # interaction ACK 메시지는 ephemeral로 반환해 채널 노이즈를 줄인다.
                        "flags": 64,
                    },
                },
                status_code=200,
                process_message=True,
                async_process_message=True,
            )
        return None

    async def parse_request(
        self,
        request_data: dict[str, Any],
        headers: dict[str, str],
    ) -> MessengerMessage | None:
        """Discord interaction payload를 MessengerMessage로 변환."""
        del headers

        if request_data.get("type") != DISCORD_TYPE_APPLICATION_COMMAND:
            return None

        data = request_data.get("data")
        if not isinstance(data, dict):
            return None

        text = self._extract_prompt_text(data)
        attachments = self._extract_attachments(data)
        if not text and not attachments:
            command_name = data.get("name")
            if isinstance(command_name, str) and command_name.strip():
                text = f"/{command_name.strip()}"

        if not text and not attachments:
            return None

        member = request_data.get("member")
        member_user = member.get("user") if isinstance(member, dict) else None
        user = member_user if isinstance(member_user, dict) else request_data.get("user")
        user_id = ""
        username = None
        display_name = None
        if isinstance(user, dict):
            raw_user_id = user.get("id")
            if isinstance(raw_user_id, str):
                user_id = raw_user_id
            raw_username = user.get("username")
            if isinstance(raw_username, str):
                username = raw_username
            display_name = (
                user.get("global_name")
                if isinstance(user.get("global_name"), str)
                else None
            ) or username

        if isinstance(member, dict):
            nick = member.get("nick")
            if isinstance(nick, str) and nick.strip():
                display_name = nick.strip()

        channel_id = request_data.get("channel_id")
        interaction_id = request_data.get("id")

        return MessengerMessage(
            text=text,
            user_id=user_id or "unknown",
            username=username,
            display_name=display_name,
            chat_id=channel_id if isinstance(channel_id, str) else "",
            message_id=interaction_id if isinstance(interaction_id, str) else "",
            thread_id=None,
            attachments=attachments,
            is_mention=True,
            is_reply=False,
            raw_data=request_data,
            platform="discord",
        )

    async def build_ai_input(
        self,
        credentials: dict[str, str],
        message: MessengerMessage,
    ) -> tuple[str, list[dict[str, Any]]]:
        """
        Discord 첨부 URL을 다운로드해 AI 입력 첨부로 정규화한다.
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
        token_value = bot_token if isinstance(bot_token, str) and bot_token else None
        tasks = [
            asyncio.create_task(
                self._resolve_discord_attachment_for_ai(
                    bot_token=token_value,
                    attachment=attachment,
                    index=index,
                )
            )
            for index, attachment in pending
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        for result in results:
            if isinstance(result, Exception):
                logger.warning("Failed to resolve Discord attachment: %s", result)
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
        Discord Interactions Ed25519 서명 검증.

        ref: https://discord.com/developers/docs/interactions/receiving-and-responding
        """
        public_key_hex = credentials.get("public_key")
        if not isinstance(public_key_hex, str) or not public_key_hex:
            logger.warning("Discord public_key is missing")
            return False

        signature_hex = self._get_header_value(headers, "x-signature-ed25519")
        timestamp = self._get_header_value(headers, "x-signature-timestamp")
        if not signature_hex or not timestamp:
            logger.warning("Missing Discord signature headers")
            return False

        try:
            signature = bytes.fromhex(signature_hex)
            public_key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key_hex))
        except Exception as exc:
            logger.warning("Invalid Discord signature/public key format: %s", exc)
            return False

        message = timestamp.encode("utf-8") + request_body
        try:
            public_key.verify(signature, message)
            return True
        except InvalidSignature:
            logger.warning("Discord signature verification failed")
            return False
        except Exception as exc:
            logger.warning("Discord signature verification error: %s", exc)
            return False

    async def send_response(
        self,
        credentials: dict[str, str],
        response: MessengerResponse,
    ) -> dict[str, Any]:
        """Discord 채널 메시지 전송."""
        bot_token = credentials.get("bot_token")
        if not bot_token:
            return {"success": False, "error": "Bot token is required"}
        if not response.chat_id:
            return {"success": False, "error": "chat_id is required"}

        text = self.truncate_text(self.format_text_for_platform(response.text), max_length=2000)
        payload: dict[str, Any] = {
            "content": text,
            "allowed_mentions": {"parse": []},
        }

        if response.reply_to_message_id:
            payload["message_reference"] = {"message_id": response.reply_to_message_id}

        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(
                    f"{DISCORD_API_BASE}/channels/{response.chat_id}/messages",
                    headers={
                        "Authorization": f"Bot {bot_token}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                )
                if resp.status_code >= 400:
                    return {"success": False, "error": f"HTTP {resp.status_code}: {resp.text[:300]}"}
                data = resp.json()
        except Exception as exc:
            logger.error("Discord API error: %s", exc)
            return {"success": False, "error": str(exc), "outcome_uncertain": True}

        message_id = data.get("id")
        return {"success": True, "message_id": str(message_id) if message_id else None}

    async def send_attachment(
        self,
        credentials: dict[str, str],
        response: MessengerResponse,
        attachment: dict[str, Any],
    ) -> dict[str, Any]:
        """
        URL attachment는 링크 메시지로 전달한다.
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
                reply_to_message_id=response.reply_to_message_id,
                thread_id=response.thread_id,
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
                    f"{DISCORD_API_BASE}/channels/{chat_id}/typing",
                    headers={"Authorization": f"Bot {bot_token}"},
                )
        except Exception as exc:
            logger.debug("Failed to send Discord typing indicator: %s", exc)

    async def set_message_pin(
        self,
        credentials: dict[str, str],
        action: MessengerPinAction,
    ) -> dict[str, Any]:
        bot_token = credentials.get("bot_token")
        if not isinstance(bot_token, str) or not bot_token:
            return {"success": False, "error": "Bot token is required"}

        channel_id = str(action.target.chat_id or "").strip()
        message_id = str(action.target.message_id or "").strip()
        if not channel_id:
            return {"success": False, "error": "chat_id is required"}
        if not message_id:
            return {"success": False, "error": "message_id is required"}

        method = "PUT" if action.pinned else "DELETE"
        url = f"{DISCORD_API_BASE}/channels/{channel_id}/messages/pins/{message_id}"
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.request(
                    method,
                    url,
                    headers={"Authorization": f"Bot {bot_token}"},
                )
        except Exception as exc:
            logger.error("Discord pin API error: %s", exc)
            return {"success": False, "error": str(exc), "outcome_uncertain": True}

        if resp.status_code in (200, 201, 204):
            return {"success": True}

        return {"success": False, "error": f"HTTP {resp.status_code}: {resp.text[:300]}"}

    async def add_message_reaction(
        self,
        credentials: dict[str, str],
        action: MessengerReactionAction,
    ) -> dict[str, Any]:
        bot_token = credentials.get("bot_token")
        if not isinstance(bot_token, str) or not bot_token:
            return {"success": False, "error": "Bot token is required"}

        channel_id = str(action.target.chat_id or "").strip()
        message_id = str(action.target.message_id or "").strip()
        emoji = self._normalize_reaction_emoji(action.emoji)
        if not channel_id:
            return {"success": False, "error": "chat_id is required"}
        if not message_id:
            return {"success": False, "error": "message_id is required"}
        if not emoji:
            return {"success": False, "error": "emoji is required"}

        encoded_emoji = quote(emoji, safe="")
        url = f"{DISCORD_API_BASE}/channels/{channel_id}/messages/{message_id}/reactions/{encoded_emoji}/@me"
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.put(
                    url,
                    headers={"Authorization": f"Bot {bot_token}"},
                )
        except Exception as exc:
            logger.error("Discord reaction API error: %s", exc)
            return {"success": False, "error": str(exc), "outcome_uncertain": True}

        if resp.status_code in (200, 201, 204):
            return {"success": True}
        return {"success": False, "error": f"HTTP {resp.status_code}: {resp.text[:300]}"}

    async def get_bot_info(
        self,
        credentials: dict[str, str],
    ) -> dict[str, Any] | None:
        bot_token = credentials.get("bot_token")
        if not bot_token:
            return None
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(
                    f"{DISCORD_API_BASE}/users/@me",
                    headers={"Authorization": f"Bot {bot_token}"},
                )
                if resp.status_code >= 400:
                    return None
                data = resp.json()
        except Exception as exc:
            logger.warning("Discord get bot info failed: %s", exc)
            return None

        return {
            "id": data.get("id"),
            "username": data.get("username"),
            "name": data.get("global_name") or data.get("username"),
        }

    def _extract_prompt_text(self, data: dict[str, Any]) -> str:
        options = data.get("options")
        if not isinstance(options, list):
            return ""

        preferred = ("text", "message", "prompt", "query", "input", "content")
        seen: list[tuple[str, str]] = []
        for name, value in self._iter_option_strings(options):
            seen.append((name, value))

        for key in preferred:
            for name, value in seen:
                if name == key:
                    return value

        if seen:
            return seen[0][1]
        return ""

    def _iter_option_strings(self, options: list[dict[str, Any]]) -> list[tuple[str, str]]:
        values: list[tuple[str, str]] = []
        for option in options:
            if not isinstance(option, dict):
                continue
            name = option.get("name")
            name_value = name.strip().lower() if isinstance(name, str) and name.strip() else ""

            raw_value = option.get("value")
            if isinstance(raw_value, str) and raw_value.strip():
                values.append((name_value, raw_value.strip()))

            nested = option.get("options")
            if isinstance(nested, list):
                values.extend(self._iter_option_strings(nested))
        return values

    def _extract_attachments(self, data: dict[str, Any]) -> list[dict[str, Any]]:
        resolved = data.get("resolved")
        resolved_attachments = resolved.get("attachments") if isinstance(resolved, dict) else None
        if not isinstance(resolved_attachments, dict):
            return []

        requested_ids = self._extract_attachment_option_ids(data.get("options"))
        if not requested_ids:
            attachment_items = list(resolved_attachments.values())
        else:
            attachment_items = [
                resolved_attachments.get(att_id)
                for att_id in requested_ids
                if isinstance(att_id, str)
            ]

        parsed: list[dict[str, Any]] = []
        for item in attachment_items:
            if not isinstance(item, dict):
                continue
            content_type = item.get("content_type")
            media_type = self._map_content_type_to_media_type(content_type)
            parsed.append(
                {
                    "type": media_type,
                    "file_id": item.get("id"),
                    "file_name": item.get("filename"),
                    "mime_type": content_type,
                    "url": item.get("url"),
                    "proxy_url": item.get("proxy_url"),
                    "size": item.get("size"),
                }
            )
        return parsed

    def _extract_attachment_option_ids(self, options: Any) -> list[str]:
        if not isinstance(options, list):
            return []
        ids: list[str] = []
        for option in options:
            if not isinstance(option, dict):
                continue
            option_type = option.get("type")
            raw_value = option.get("value")
            if option_type == DISCORD_COMMAND_OPTION_TYPE_ATTACHMENT and isinstance(raw_value, str):
                ids.append(raw_value)
            nested = option.get("options")
            if isinstance(nested, list):
                ids.extend(self._extract_attachment_option_ids(nested))
        return ids

    async def _resolve_discord_attachment_for_ai(
        self,
        *,
        bot_token: str | None,
        attachment: dict[str, Any],
        index: int,
    ) -> dict[str, Any] | None:
        file_url = attachment.get("url") or attachment.get("proxy_url")
        if not isinstance(file_url, str) or not file_url:
            return None

        headers: dict[str, str] = {}
        file_bytes = await self._download_url(file_url, headers)
        if file_bytes is None and bot_token:
            file_bytes = await self._download_url(file_url, {"Authorization": f"Bot {bot_token}"})
        if file_bytes is None:
            return None

        filename = attachment.get("file_name")
        if not isinstance(filename, str) or not filename.strip():
            filename = f"discord_attachment_{index + 1}"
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

    async def _download_url(self, url: str, headers: dict[str, str]) -> bytes | None:
        try:
            async with httpx.AsyncClient(timeout=45.0) as client:
                resp = await client.get(url, headers=headers or None)
                if resp.status_code >= 400:
                    return None
                return resp.content
        except Exception as exc:
            logger.debug("Discord attachment download failed: %s", exc)
            return None

    def _map_content_type_to_media_type(self, content_type: Any) -> str:
        if isinstance(content_type, str):
            lowered = content_type.lower()
            if lowered.startswith("image/"):
                return "image"
            if lowered.startswith("video/"):
                return "video"
            if lowered.startswith("audio/"):
                return "audio"
        return "file"

    @staticmethod
    def _normalize_reaction_emoji(emoji: Any) -> str | None:
        value = str(emoji or "").strip()
        if not value:
            return None
        if value.startswith("<") and value.endswith(">"):
            inner = value[1:-1].strip()
            if inner.startswith("a:"):
                inner = inner[2:]
            elif inner.startswith(":"):
                inner = inner[1:]
            value = inner
        if value.startswith(":") and value.endswith(":") and len(value) > 2:
            value = value[1:-1].strip()
        return value or None

    async def _gateway_loop(
        self,
        *,
        credentials: dict[str, str],
        channel_id: str,
        callback: Any,
    ) -> None:
        bot_token = credentials.get("bot_token")
        if not isinstance(bot_token, str) or not bot_token:
            logger.error("Discord Gateway bot_token missing for channel %s", channel_id)
            self._gateway_active[channel_id] = False
            return

        reconnect_delay = 1.0
        max_reconnect_delay = 30.0

        while self._gateway_active.get(channel_id):
            gateway_url = await self._resolve_gateway_url(bot_token)
            if not gateway_url:
                await asyncio.sleep(reconnect_delay)
                reconnect_delay = min(max_reconnect_delay, reconnect_delay * 2.0)
                continue

            try:
                import websockets
                from websockets.exceptions import ConnectionClosed
            except Exception as exc:
                logger.error("websockets package is required for Discord Gateway: %s", exc)
                self._gateway_active[channel_id] = False
                return

            heartbeat_task: asyncio.Task | None = None
            state = {"seq": None}
            try:
                async with websockets.connect(
                    f"{gateway_url}?v=10&encoding=json",
                    ping_interval=20,
                    ping_timeout=20,
                ) as ws:
                    reconnect_delay = 1.0
                    async for raw_message in ws:
                        if not self._gateway_active.get(channel_id):
                            return
                        payload = self._safe_gateway_payload(raw_message)
                        if not isinstance(payload, dict):
                            continue

                        op = payload.get("op")
                        data = payload.get("d")
                        sequence = payload.get("s")
                        event_type = payload.get("t")

                        if isinstance(sequence, int):
                            state["seq"] = sequence

                        if op == 10:
                            interval_ms = 45000
                            if isinstance(data, dict) and isinstance(data.get("heartbeat_interval"), int):
                                interval_ms = data["heartbeat_interval"]

                            if heartbeat_task is not None:
                                heartbeat_task.cancel()
                            heartbeat_task = asyncio.create_task(
                                self._gateway_heartbeat_loop(
                                    websocket=ws,
                                    interval_seconds=max(1.0, float(interval_ms) / 1000.0),
                                    state=state,
                                )
                            )

                            identify_payload = {
                                "op": 2,
                                "d": {
                                    "token": bot_token,
                                    "intents": self._resolve_gateway_intents(credentials),
                                    "properties": {
                                        "os": "linux",
                                        "browser": "kait-messenger-bridge",
                                        "device": "kait-messenger-bridge",
                                    },
                                },
                            }
                            await ws.send(json.dumps(identify_payload))
                            continue

                        if op == 1:
                            await ws.send(json.dumps({"op": 1, "d": state.get("seq")}))
                            continue

                        if op in (7, 9):
                            break

                        if op != 0:
                            continue

                        if event_type != "MESSAGE_CREATE":
                            continue

                        message = self._parse_gateway_message_event(
                            data,
                            bot_user_id=self._normalize_optional_text(credentials.get("bot_user_id")),
                        )
                        if not message:
                            continue
                        try:
                            await callback(message)
                        except Exception as exc:
                            logger.warning("Discord Gateway callback failed: %s", exc)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Discord Gateway loop error: %s", exc)
                await asyncio.sleep(reconnect_delay)
                reconnect_delay = min(max_reconnect_delay, reconnect_delay * 2.0)
            finally:
                if heartbeat_task is not None:
                    heartbeat_task.cancel()
                    # send() may already have failed when recv() observes the
                    # same disconnect. Draining that completed task must not
                    # re-raise ConnectionClosed outside the reconnect handler.
                    with contextlib.suppress(asyncio.CancelledError, ConnectionClosed):
                        await heartbeat_task

    async def _resolve_gateway_url(self, bot_token: str) -> str | None:
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.get(
                    f"{DISCORD_API_BASE}/gateway/bot",
                    headers={"Authorization": f"Bot {bot_token}"},
                )
            if resp.status_code >= 400:
                logger.warning("Discord gateway/bot request failed: HTTP %s", resp.status_code)
                return None
            data = resp.json()
        except Exception as exc:
            logger.warning("Discord gateway/bot request error: %s", exc)
            return None

        if not isinstance(data, dict):
            return None
        url = data.get("url")
        if isinstance(url, str) and url:
            return url
        return None

    async def _gateway_heartbeat_loop(
        self,
        *,
        websocket: Any,
        interval_seconds: float,
        state: dict[str, Any],
    ) -> None:
        await asyncio.sleep(interval_seconds * random.random())
        while True:
            await websocket.send(json.dumps({"op": 1, "d": state.get("seq")}))
            await asyncio.sleep(interval_seconds)

    @staticmethod
    def _safe_gateway_payload(raw_message: Any) -> dict[str, Any] | None:
        if not isinstance(raw_message, str):
            return None
        try:
            parsed = json.loads(raw_message)
        except Exception:
            return None
        return parsed if isinstance(parsed, dict) else None

    def _parse_gateway_message_event(
        self,
        data: Any,
        *,
        bot_user_id: str | None = None,
    ) -> MessengerMessage | None:
        if not isinstance(data, dict):
            return None

        if self._normalize_optional_text(data.get("webhook_id")):
            return None

        author = data.get("author")
        if isinstance(author, dict):
            if bool(author.get("bot")):
                return None
            user_id = str(author.get("id") or "unknown")
            username = author.get("username") if isinstance(author.get("username"), str) else None
            display_name = (
                author.get("global_name")
                if isinstance(author.get("global_name"), str)
                else username
            )
        else:
            user_id = "unknown"
            username = None
            display_name = None

        text = data.get("content")
        text_value = text if isinstance(text, str) else ""
        attachments = self._parse_gateway_message_attachments(data)
        if not text_value.strip() and not attachments:
            return None

        message_id = data.get("id")
        channel_id = data.get("channel_id")
        thread_id = data.get("thread_id")
        message_reference = data.get("message_reference")
        reply_to_message_id = (
            message_reference.get("message_id")
            if isinstance(message_reference, dict) and isinstance(message_reference.get("message_id"), str)
            else None
        )
        is_reply = isinstance(reply_to_message_id, str) and bool(reply_to_message_id)
        guild_id = data.get("guild_id")
        is_direct = not (isinstance(guild_id, str) and guild_id)
        is_mention = is_direct or self._is_exact_bot_mention(data, bot_user_id=bot_user_id)

        return MessengerMessage(
            text=text_value,
            user_id=user_id,
            username=username,
            display_name=display_name,
            chat_id=channel_id if isinstance(channel_id, str) else "",
            message_id=message_id if isinstance(message_id, str) else "",
            thread_id=thread_id if isinstance(thread_id, str) else None,
            attachments=attachments,
            is_mention=is_mention,
            is_reply=is_reply,
            reply_to_message_id=reply_to_message_id,
            raw_data={"gateway_event": "MESSAGE_CREATE", "event": data},
            platform="discord",
        )

    @classmethod
    def _resolve_gateway_intents(cls, credentials: dict[str, str] | None) -> int:
        intents = DISCORD_GATEWAY_BASE_INTENTS
        if cls._is_truthy_setting((credentials or {}).get("allow_broad_message_content")):
            intents |= DISCORD_GATEWAY_MESSAGE_CONTENT_INTENT
        return intents

    @classmethod
    def _is_exact_bot_mention(cls, data: dict[str, Any], *, bot_user_id: str | None) -> bool:
        normalized_bot_user_id = cls._normalize_optional_text(bot_user_id)
        if not normalized_bot_user_id:
            return False
        mentions = data.get("mentions")
        if not isinstance(mentions, list):
            return False
        return any(
            isinstance(mention, dict)
            and cls._normalize_optional_text(mention.get("id")) == normalized_bot_user_id
            for mention in mentions
        )

    @staticmethod
    def _normalize_optional_text(value: Any) -> str | None:
        if not isinstance(value, str):
            return None
        normalized = value.strip()
        return normalized or None

    @staticmethod
    def _is_truthy_setting(value: Any) -> bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return value == 1
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes", "on"}
        return False

    def _parse_gateway_message_attachments(self, data: dict[str, Any]) -> list[dict[str, Any]]:
        raw_attachments = data.get("attachments")
        if not isinstance(raw_attachments, list):
            return []

        parsed: list[dict[str, Any]] = []
        for item in raw_attachments:
            if not isinstance(item, dict):
                continue
            content_type = item.get("content_type")
            parsed.append(
                {
                    "type": self._map_content_type_to_media_type(content_type),
                    "file_id": item.get("id"),
                    "file_name": item.get("filename"),
                    "mime_type": content_type,
                    "url": item.get("url"),
                    "proxy_url": item.get("proxy_url"),
                    "size": item.get("size"),
                }
            )
        return parsed
