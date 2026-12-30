"""
Telegram Messenger Adapter

Telegram Bot API를 사용하여 메시지 수신/발신을 처리합니다.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import logging
import mimetypes
import re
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
)

logger = logging.getLogger(__name__)

# Telegram API Base URL
TELEGRAM_API_BASE = "https://api.telegram.org/bot{token}"
DEFAULT_POLLING_TIMEOUT_SECONDS = 10
DEFAULT_POLLING_ERROR_BACKOFF_SECONDS = 1.0
DEFAULT_POLLING_CONFLICT_BACKOFF_SECONDS = 3.0
DEFAULT_POLLING_TIMEOUT_WARNING_INTERVAL_SECONDS = 900.0
DEFAULT_PARSE_MODE = "MarkdownV2"


class TelegramMarkdownV2Formatter:
    """Telegram MarkdownV2 컨텍스트 기반 이스케이프 포맷터."""

    _TOKEN_PATTERN = re.compile(r"```[\s\S]*?```|`[^`\n]*`", re.MULTILINE)

    _GENERAL_ESCAPES = frozenset("_*[]()~`>#+-=|{}.!")
    _CODE_ESCAPES = frozenset("`")
    _LINK_URL_ESCAPES = frozenset(")")

    def format(self, text: str) -> str:
        if not text:
            return ""

        output: list[str] = []
        cursor = 0
        for match in self._TOKEN_PATTERN.finditer(text):
            start, end = match.span()
            if start > cursor:
                output.append(self._escape_general_with_links(text[cursor:start]))

            output.append(self._format_token(match.group(0)))
            cursor = end

        if cursor < len(text):
            output.append(self._escape_general_with_links(text[cursor:]))
        return "".join(output)

    def _format_token(self, token: str) -> str:
        if token.startswith("```") and token.endswith("```"):
            return self._format_code_block(token)

        if token.startswith("`") and token.endswith("`"):
            return self._format_inline_code(token)

        return self._escape_general(token)

    def _format_code_block(self, token: str) -> str:
        content = token[3:-3]
        return f"```{self._escape_code(content)}```"

    def _format_inline_code(self, token: str) -> str:
        if len(token) < 2:
            return self._escape_general(token)
        content = token[1:-1]
        return f"`{self._escape_code(content)}`"

    def _escape_general_with_links(self, value: str) -> str:
        if not value:
            return ""

        output: list[str] = []
        cursor = 0
        length = len(value)

        while cursor < length:
            marker = value.find("[", cursor)
            if marker < 0:
                output.append(self._escape_general(value[cursor:]))
                break

            if marker > cursor:
                output.append(self._escape_general(value[cursor:marker]))

            link_token = self._consume_link_token(value, marker)
            if link_token is None:
                output.append(self._escape_general("["))
                cursor = marker + 1
                continue

            end_index, label, url = link_token
            output.append(f"[{self._escape_general(label)}]({self._escape_link_url(url)})")
            cursor = end_index

        return "".join(output)

    def _consume_link_token(self, text: str, start: int) -> tuple[int, str, str] | None:
        if start >= len(text) or text[start] != "[":
            return None

        label_end = text.find("]", start + 1)
        if label_end < 0:
            return None
        if "\n" in text[start + 1:label_end]:
            return None

        open_paren = label_end + 1
        if open_paren >= len(text) or text[open_paren] != "(":
            return None

        cursor = open_paren + 1
        depth = 1
        length = len(text)
        while cursor < length:
            char = text[cursor]
            if char == "\\":
                cursor += 2
                continue
            if char == "\n":
                return None
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0:
                    label = text[start + 1:label_end]
                    url = text[open_paren + 1:cursor]
                    return cursor + 1, label, url
            cursor += 1

        return None

    def _escape_general(self, value: str) -> str:
        return self._escape_context(value, self._GENERAL_ESCAPES)

    def _escape_code(self, value: str) -> str:
        return self._escape_context(value, self._CODE_ESCAPES)

    def _escape_link_url(self, value: str) -> str:
        return self._escape_context(value, self._LINK_URL_ESCAPES)

    @staticmethod
    def _escape_context(value: str, escapable: frozenset[str]) -> str:
        if not value:
            return ""

        escaped: list[str] = []
        index = 0
        length = len(value)

        while index < length:
            char = value[index]
            if char == "\\":
                if index + 1 < length:
                    next_char = value[index + 1]
                    if next_char in escapable or next_char == "\\":
                        escaped.append("\\")
                        escaped.append(next_char)
                        index += 2
                        continue
                escaped.append("\\\\")
                index += 1
                continue

            if char in escapable:
                escaped.append("\\")
            escaped.append(char)
            index += 1

        return "".join(escaped)


class TelegramAdapter(BaseMessengerAdapter):
    """
    Telegram Bot Adapter
    
    Telegram Bot API v7.0+ 지원
    https://core.telegram.org/bots/api
    """

    _markdown_formatter = TelegramMarkdownV2Formatter()

    @property
    def platform(self) -> str:
        return "telegram"

    def max_text_length(self) -> int | None:
        return 4096

    def supported_connection_modes(self) -> tuple[str, ...]:
        return ("polling", "webhook")

    def default_connection_mode(self) -> str:
        return "polling"

    def interaction_capabilities(self) -> MessengerInteractionCapabilities:
        return MessengerInteractionCapabilities(pin=True, reaction_add=True)

    # 클래스 레벨에서 Polling 태스크 관리
    _polling_tasks: dict[str, asyncio.Task] = {}
    _polling_timeout_warning_state: dict[tuple[str, str], tuple[float, int]] = {}
    _polling_active: dict[str, bool] = {}

    # ========================================
    # 웹훅 관리
    # ========================================

    async def register_webhook(
        self,
        credentials: dict[str, str],
        webhook_url: str,
        channel_id: str,
    ) -> dict[str, Any]:
        """
        Telegram에 웹훅 등록 (setWebhook)
        외부 URL이 없으면 Polling 모드로 전환하기 위해 웹훅을 삭제합니다.
        """
        bot_token = credentials.get("bot_token")
        if not bot_token:
            return {"success": False, "error": "Bot token is required"}

        # Config에서 BASE_URL 가져오기
        from kait_os_main.core.config import config
        base_url = getattr(config, "EXTERNAL_URL", None)
        
        # 연결 모드 확인 (사용자 선택 우선)
        connection_mode = self.resolve_connection_mode(credentials)
        
        # 1. Polling 모드인 경우 (선택했거나, 외부 URL이 없어 강제 전환)
        should_use_polling = (
            connection_mode == "polling" or 
            (not base_url or "localhost" in base_url or "127.0.0.1" in base_url)
        )

        if should_use_polling:
             if connection_mode != "polling":
                 logger.info(f"No valid EXTERNAL_URL found ({base_url}). Switching to Polling mode for Telegram.")
             else:
                 logger.info("Initializing Telegram in Polling mode (User selected).")
             
             # 기존 웹훅이 있다면 삭제해야 getUpdates가 동작함
             delete_url = f"{TELEGRAM_API_BASE.format(token=bot_token)}/deleteWebhook"
             try:
                 async with httpx.AsyncClient(timeout=10.0) as client:
                     await client.post(delete_url, json={"drop_pending_updates": False})
             except Exception as e:
                 logger.warning(f"Failed to delete webhook for polling mode: {e}")

             return {
                "success": True, 
                "message": "Polling mode enabled (Local development)",
                "mode": "polling"
            }

        full_webhook_url = f"{base_url.rstrip('/')}{webhook_url}"

        # 시크릿 토큰 생성 (채널 ID 기반)
        secret_token = self._generate_secret_token(channel_id, bot_token)

        api_url = f"{TELEGRAM_API_BASE.format(token=bot_token)}/setWebhook"
        
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(api_url, json={
                    "url": full_webhook_url,
                    "secret_token": secret_token,
                    "allowed_updates": ["message", "edited_message", "channel_post"],
                    "drop_pending_updates": False,
                })
                
                data = resp.json()
                
                if data.get("ok"):
                    logger.info(f"Telegram webhook registered: {full_webhook_url}")
                    return {
                        "success": True,
                        "message": "Webhook registered successfully",
                        "webhook_url": full_webhook_url,
                        "secret_token": secret_token,
                        "mode": "webhook"
                    }
                else:
                    error = data.get("description", "Unknown error")
                    logger.error(f"Telegram webhook registration failed: {error}")
                    return {"success": False, "error": error}
                    
        except Exception as e:
            logger.error(f"Telegram API error: {e}")
            return {"success": False, "error": str(e)}

    # ========================================
    # Polling 구현
    # ========================================

    async def start_polling(
        self,
        credentials: dict[str, str],
        channel_id: str,
        callback: Any,
    ) -> None:
        """Polling 시작"""
        bot_token = credentials.get("bot_token")
        if not bot_token: return
        
        existing_task = self._polling_tasks.get(channel_id)
        if existing_task:
            if existing_task.done():
                self._polling_tasks.pop(channel_id, None)
                self._polling_active.pop(channel_id, None)
            else:
                logger.info(f"Polling already active for {channel_id}")
                return

        # Polling 루프 시작
        self._polling_active[channel_id] = True
        self._polling_tasks[channel_id] = asyncio.create_task(
            self._polling_loop(
                credentials=credentials,
                bot_token=bot_token,
                channel_id=channel_id,
                callback=callback,
            )
        )
        logger.info(f"Telegram polling started for channel {channel_id}")

    async def stop_polling(self, channel_id: str) -> None:
        """Polling 중지"""
        self._polling_active[channel_id] = False
        task = self._polling_tasks.pop(channel_id, None)
        if task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        logger.info(f"Telegram polling stopped for channel {channel_id}")

    async def stop_all_polling(self) -> int:
        """현재 adapter가 소유한 모든 Telegram polling task를 중지한다."""
        channel_ids = sorted(set(self._polling_tasks) | set(self._polling_active))
        for channel_id in channel_ids:
            await self.stop_polling(channel_id)
        return len(channel_ids)

    async def _polling_loop(
        self,
        *,
        credentials: dict[str, str],
        bot_token: str,
        channel_id: str,
        callback: Any,
    ):
        """getUpdates 루프"""
        offset = 0
        api_url = f"{TELEGRAM_API_BASE.format(token=bot_token)}/getUpdates"
        polling_timeout, error_backoff, conflict_backoff = self._resolve_polling_config(credentials)
        current_task = asyncio.current_task()
        
        logger.info(f"Polling loop started for channel {channel_id}")
        
        http_timeout = max(10.0, float(polling_timeout) + 10.0)

        try:
            # One client per polling session, not per iteration: constructing an
            # httpx.AsyncClient builds an SSL context (load_verify_locations), which is
            # ~1s of synchronous work and would otherwise freeze the shared event loop
            # on every getUpdates round-trip.
            async with httpx.AsyncClient(timeout=http_timeout) as client:
                while self._polling_active.get(channel_id):
                    try:
                        resp = await client.post(api_url, json={
                            "offset": offset,
                            "timeout": polling_timeout, # Long polling
                            "allowed_updates": ["message", "edited_message", "channel_post"]
                        })
                        
                        if resp.status_code == 409: # Conflict: Webhook is active
                            logger.warning("Webhook is active, stopping polling. call deleteWebhook first.")
                            self._polling_active[channel_id] = False
                            break

                        if resp.status_code != 200:
                            logger.warning(f"Telegram polling error {resp.status_code}")
                            await asyncio.sleep(error_backoff)
                            continue

                        data = resp.json()
                        if not data.get("ok"):
                            await asyncio.sleep(error_backoff)
                            continue

                        for result in data.get("result", []):
                            offset = max(offset, result["update_id"] + 1)
                            
                            # 메시지 파싱
                            msg = await self.parse_request(result, {})
                            if msg:
                                try:
                                    # 콜백 호출 (MessengerHandler._on_message)
                                    await callback(msg, channel_id)
                                except Exception as e:
                                    logger.error(f"Error processing polled message: {e}")
                                    
                    except asyncio.CancelledError:
                        break
                    except httpx.TimeoutException as e:
                        error_message = str(e) or "<empty>"
                        exception_name = e.__class__.__name__
                        should_warn, suppressed_count = self._should_log_polling_timeout_warning(
                            channel_id=channel_id,
                            exception_name=exception_name,
                        )
                        if should_warn:
                            suppressed_suffix = (
                                f" Suppressed duplicate warnings since last emission: {suppressed_count}."
                                if suppressed_count
                                else ""
                            )
                            logger.warning(
                                "Polling loop transient timeout (%s): %s%s",
                                exception_name,
                                error_message,
                                suppressed_suffix,
                            )
                        await asyncio.sleep(error_backoff)
                    except httpx.NetworkError as e:
                        error_message = str(e) or "<empty>"
                        exception_name = e.__class__.__name__
                        should_warn, suppressed_count = self._should_log_polling_timeout_warning(
                            channel_id=channel_id,
                            exception_name=exception_name,
                        )
                        if should_warn:
                            suppressed_suffix = (
                                f" Suppressed duplicate warnings since last emission: {suppressed_count}."
                                if suppressed_count
                                else ""
                            )
                            logger.warning(
                                "Polling loop transient network error (%s): %s%s",
                                exception_name,
                                error_message,
                                suppressed_suffix,
                            )
                        await asyncio.sleep(error_backoff)
                    except Exception as e:
                        error_message = str(e) or "<empty>"
                        logger.error(
                            "Polling loop exception (%s): %s",
                            e.__class__.__name__,
                            error_message,
                        )
                        await asyncio.sleep(error_backoff)
        finally:
            self._polling_active.pop(channel_id, None)
            if self._polling_tasks.get(channel_id) is current_task:
                self._polling_tasks.pop(channel_id, None)
            self._clear_polling_timeout_warning_state(channel_id)

    async def unregister_webhook(
        self,
        credentials: dict[str, str],
    ) -> dict[str, Any]:
        """Telegram 웹훅 해제 (deleteWebhook)"""
        bot_token = credentials.get("bot_token")
        if not bot_token:
            return {"success": False, "error": "Bot token is required"}

        api_url = f"{TELEGRAM_API_BASE.format(token=bot_token)}/deleteWebhook"
        
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(api_url, json={"drop_pending_updates": True})
                data = resp.json()
                
                if data.get("ok"):
                    logger.info("Telegram webhook deleted")
                    return {"success": True, "message": "Webhook deleted"}
                else:
                    return {"success": False, "error": data.get("description")}
                    
        except Exception as e:
            return {"success": False, "error": str(e)}

    # ========================================
    # 메시지 파싱
    # ========================================

    async def parse_request(
        self,
        request_data: dict[str, Any],
        headers: dict[str, str],
    ) -> MessengerMessage | None:
        """
        Telegram Update를 MessengerMessage로 변환
        
        https://core.telegram.org/bots/api#update
        """
        # message 또는 edited_message 추출
        message = request_data.get("message") or request_data.get("edited_message")
        
        # channel_post (채널 메시지)
        if not message:
            message = request_data.get("channel_post") or request_data.get("edited_channel_post")
        
        if not message:
            logger.debug("No message in Telegram update")
            return None

        del headers

        # 첨부파일 파싱
        attachments = self._parse_attachments(message)

        # 텍스트 추출
        text = message.get("text", "")
        caption = message.get("caption", "")
        content = text or caption

        # 첨부/텍스트 모두 없는 업데이트는 무시
        if not content and not attachments:
            logger.debug("No text or attachment content in Telegram message")
            return None

        # 발신자 정보
        from_user = message.get("from", {})
        chat = message.get("chat", {})

        # 봇 발신 메시지는 브릿지 루프를 유발하므로 무시한다.
        if isinstance(from_user, dict) and bool(from_user.get("is_bot")):
            logger.debug(
                "Ignore Telegram bot-origin message: chat_id=%s message_id=%s",
                chat.get("id"),
                message.get("message_id"),
            )
            return None

        # 멘션 체크 (봇 username 멘션 또는 private chat)
        is_private = chat.get("type") == "private"
        entities = message.get("entities", []) or message.get("caption_entities", [])
        is_mention = is_private or any(
            e.get("type") == "mention" and e.get("offset") == 0
            for e in entities
        )

        # 리플라이 체크
        reply_to = message.get("reply_to_message")
        is_reply = reply_to is not None

        return MessengerMessage(
            text=content,
            user_id=str(from_user.get("id", "")),
            username=from_user.get("username"),
            display_name=self._get_display_name(from_user),
            chat_id=str(chat.get("id", "")),
            message_id=str(message.get("message_id", "")),
            thread_id=str(message.get("message_thread_id")) if message.get("message_thread_id") else None,
            attachments=attachments,
            is_mention=is_mention,
            is_reply=is_reply,
            reply_to_message_id=str(reply_to.get("message_id")) if reply_to else None,
            raw_data=request_data,
            platform="telegram",
        )

    async def build_ai_input(
        self,
        credentials: dict[str, str],
        message: MessengerMessage,
    ) -> tuple[str, list[dict[str, Any]]]:
        """
        Telegram 첨부(`file_id`)를 실제 바이트로 해석해 AI 입력 첨부로 변환.
        """
        text = message.text if isinstance(message.text, str) else str(message.text or "")
        normalized_attachments: list[dict[str, Any]] = []
        pending_file_attachments: list[tuple[int, dict[str, Any]]] = []

        for index, attachment in enumerate(message.attachments or []):
            if not isinstance(attachment, dict):
                continue
            direct = self._normalize_attachment_for_ai_input(attachment, index=index)
            if direct:
                normalized_attachments.append(direct)
                continue
            pending_file_attachments.append((index, attachment))

        if not pending_file_attachments:
            return text, normalized_attachments

        bot_token = credentials.get("bot_token")
        if not isinstance(bot_token, str) or not bot_token:
            logger.warning("Telegram bot_token is missing, attachment resolution skipped.")
            return text, normalized_attachments

        tasks = [
            asyncio.create_task(
                self._resolve_telegram_attachment_for_ai(
                    bot_token=bot_token,
                    attachment=attachment,
                    index=index,
                )
            )
            for index, attachment in pending_file_attachments
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        for result in results:
            if isinstance(result, Exception):
                logger.warning("Failed to resolve Telegram attachment: %s", result)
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
        Telegram 웹훅 서명 검증
        
        X-Telegram-Bot-Api-Secret-Token 헤더 확인
        """
        # 헤더 키는 대소문자 무관
        header_key = "x-telegram-bot-api-secret-token"
        received_token = None
        for key, value in headers.items():
            if key.lower() == header_key:
                received_token = value
                break

        if not received_token:
            logger.warning("Missing Telegram secret token header")
            return False

        # 저장된 secret_token과 비교
        expected_token = credentials.get("webhook_secret_token")
        if not expected_token:
            logger.warning("No Telegram webhook secret token configured; rejecting request")
            return False

        return hmac.compare_digest(received_token, expected_token)

    # ========================================
    # 메시지 전송
    # ========================================

    async def send_response(
        self,
        credentials: dict[str, str],
        response: MessengerResponse,
    ) -> dict[str, Any]:
        """
        Telegram에 메시지 전송 (sendMessage)
        
        https://core.telegram.org/bots/api#sendmessage
        """
        bot_token = credentials.get("bot_token")
        if not bot_token:
            return {"success": False, "error": "Bot token is required"}

        if not response.chat_id:
            return {"success": False, "error": "chat_id is required"}

        api_url = f"{TELEGRAM_API_BASE.format(token=bot_token)}/sendMessage"

        resolved_parse_mode = self._resolve_parse_mode(response.parse_mode)
        raw_text = response.text if isinstance(response.text, str) else str(response.text or "")

        # 텍스트 포맷팅 및 길이 제한
        if resolved_parse_mode == DEFAULT_PARSE_MODE:
            text = self.format_text_for_platform(raw_text)
        else:
            text = raw_text
        text = self.truncate_text(text, max_length=4096)

        payload: dict[str, Any] = {
            "chat_id": response.chat_id,
            "text": text,
            "parse_mode": resolved_parse_mode,
        }
        if response.attachments:
            # 첨부를 별도로 전송할 때 URL 프리뷰 중복 노출을 방지
            payload["disable_web_page_preview"] = True

        # 리플라이
        if response.reply_to_message_id:
            payload["reply_to_message_id"] = response.reply_to_message_id

        # 스레드
        if response.thread_id:
            payload["message_thread_id"] = response.thread_id

        # 버튼 (inline keyboard)
        if response.buttons:
            payload["reply_markup"] = {
                "inline_keyboard": [
                    [{"text": btn.get("text", ""), "callback_data": btn.get("callback_data", "")}]
                    for btn in response.buttons
                ]
            }

        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(api_url, json=payload)
                data = resp.json()
                
                if data.get("ok"):
                    result = data.get("result", {})
                    return {
                        "success": True,
                        "message_id": str(result.get("message_id", "")),
                    }
                else:
                    error = data.get("description", "Unknown error")
                    logger.error(f"Telegram sendMessage failed: {error}")
                    return {"success": False, "error": error}
                    
        except Exception as e:
            logger.error(f"Telegram API error: {e}")
            return {"success": False, "error": str(e)}

    async def send_attachment(
        self,
        credentials: dict[str, str],
        response: MessengerResponse,
        attachment: dict[str, Any],
    ) -> dict[str, Any]:
        """Telegram에 단일 첨부파일 전송."""
        bot_token = credentials.get("bot_token")
        if not bot_token:
            return {"success": False, "error": "Bot token is required"}
        if not response.chat_id:
            return {"success": False, "error": "chat_id is required"}

        media_type = self._normalize_attachment_type(attachment)
        source = self._resolve_media_source(attachment)
        if not source:
            return {"success": False, "error": "No media source found"}

        endpoint_map = {
            "image": ("sendPhoto", "photo"),
            "video": ("sendVideo", "video"),
            "audio": ("sendAudio", "audio"),
            "voice": ("sendVoice", "voice"),
            "file": ("sendDocument", "document"),
            "document": ("sendDocument", "document"),
        }
        endpoint, field_name = endpoint_map.get(media_type, ("sendDocument", "document"))
        api_url = f"{TELEGRAM_API_BASE.format(token=bot_token)}/{endpoint}"

        payload: dict[str, Any] = {
            "chat_id": response.chat_id,
            field_name: source,
        }

        caption = attachment.get("caption") or attachment.get("prompt")
        if isinstance(caption, str) and caption.strip():
            payload["caption"] = self.truncate_text(caption.strip(), max_length=1024)
            if response.parse_mode:
                payload["parse_mode"] = self._resolve_parse_mode(response.parse_mode)

        if response.reply_to_message_id:
            payload["reply_to_message_id"] = response.reply_to_message_id
        if response.thread_id:
            payload["message_thread_id"] = response.thread_id

        try:
            async with httpx.AsyncClient(timeout=45.0) as client:
                resp = await client.post(api_url, json=payload)
                data = resp.json()
                if data.get("ok"):
                    result = data.get("result", {})
                    return {
                        "success": True,
                        "message_id": str(result.get("message_id", "")),
                    }
                error = data.get("description", "Unknown error")
                logger.error("Telegram %s failed: %s", endpoint, error)
                return {"success": False, "error": error}
        except Exception as e:
            logger.error(f"Telegram API error: {e}")
            return {"success": False, "error": str(e)}

    async def send_typing(
        self,
        credentials: dict[str, str],
        chat_id: str,
    ) -> None:
        """Telegram에 타이핑 액션 전송"""
        bot_token = credentials.get("bot_token")
        if not bot_token:
            return

        api_url = f"{TELEGRAM_API_BASE.format(token=bot_token)}/sendChatAction"
        
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                await client.post(api_url, json={
                    "chat_id": chat_id,
                    "action": "typing",
                })
        except Exception as e:
            logger.debug(f"Failed to send typing action: {e}")

    async def set_message_pin(
        self,
        credentials: dict[str, str],
        action: MessengerPinAction,
    ) -> dict[str, Any]:
        bot_token = credentials.get("bot_token")
        if not bot_token:
            return {"success": False, "error": "Bot token is required"}

        chat_id = action.target.chat_id
        message_id = action.target.message_id
        if not chat_id:
            return {"success": False, "error": "chat_id is required"}
        if not message_id:
            return {"success": False, "error": "message_id is required"}

        method = "pinChatMessage" if action.pinned else "unpinChatMessage"
        api_url = f"{TELEGRAM_API_BASE.format(token=bot_token)}/{method}"
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": message_id,
        }
        if action.pinned and isinstance(action.notify, bool):
            payload["disable_notification"] = not action.notify

        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.post(api_url, json=payload)
                data = resp.json()
        except Exception as exc:
            logger.error("Telegram %s API error: %s", method, exc)
            return {"success": False, "error": str(exc)}

        if data.get("ok"):
            return {"success": True}

        error = data.get("description", "Unknown error")
        logger.error("Telegram %s failed: %s", method, error)
        return {"success": False, "error": error}

    async def add_message_reaction(
        self,
        credentials: dict[str, str],
        action: MessengerReactionAction,
    ) -> dict[str, Any]:
        bot_token = credentials.get("bot_token")
        if not bot_token:
            return {"success": False, "error": "Bot token is required"}

        chat_id = action.target.chat_id
        message_id = action.target.message_id
        emoji = str(action.emoji or "").strip()
        if not chat_id:
            return {"success": False, "error": "chat_id is required"}
        if not message_id:
            return {"success": False, "error": "message_id is required"}
        if not emoji:
            return {"success": False, "error": "emoji is required"}

        api_url = f"{TELEGRAM_API_BASE.format(token=bot_token)}/setMessageReaction"
        payload = {
            "chat_id": chat_id,
            "message_id": message_id,
            "reaction": [{"type": "emoji", "emoji": emoji}],
        }

        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.post(api_url, json=payload)
                data = resp.json()
        except Exception as exc:
            logger.error("Telegram setMessageReaction API error: %s", exc)
            return {"success": False, "error": str(exc)}

        if data.get("ok"):
            return {"success": True}

        error = data.get("description", "Unknown error")
        logger.error("Telegram setMessageReaction failed: %s", error)
        return {"success": False, "error": error}

    # ========================================
    # 봇 정보
    # ========================================

    async def get_bot_info(
        self,
        credentials: dict[str, str],
    ) -> dict[str, Any] | None:
        """Telegram 봇 정보 조회 (getMe)"""
        bot_token = credentials.get("bot_token")
        if not bot_token:
            return None

        api_url = f"{TELEGRAM_API_BASE.format(token=bot_token)}/getMe"
        
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(api_url)
                data = resp.json()
                
                if data.get("ok"):
                    result = data.get("result", {})
                    return {
                        "id": str(result.get("id", "")),
                        "username": result.get("username"),
                        "name": result.get("first_name"),
                        "can_join_groups": result.get("can_join_groups", False),
                        "supports_inline_queries": result.get("supports_inline_queries", False),
                    }
        except Exception as e:
            logger.error(f"Failed to get Telegram bot info: {e}")
        
        return None

    # ========================================
    # 헬퍼 메서드
    # ========================================

    def _generate_secret_token(self, channel_id: str, bot_token: str) -> str:
        """웹훅 시크릿 토큰 생성 (채널별 고유)"""
        data = f"{channel_id}:{bot_token}"
        return hashlib.sha256(data.encode()).hexdigest()[:64]

    def _get_display_name(self, user: dict[str, Any]) -> str:
        """사용자 표시 이름 구성"""
        first = user.get("first_name", "")
        last = user.get("last_name", "")
        return f"{first} {last}".strip() or user.get("username", "Unknown")

    def _parse_attachments(self, message: dict[str, Any]) -> list[dict[str, Any]]:
        """Telegram 메시지에서 첨부파일 파싱"""
        attachments = []
        
        # 사진
        if photos := message.get("photo"):
            # 가장 큰 해상도 선택
            largest = max(photos, key=lambda p: p.get("file_size", 0))
            attachments.append({
                "type": "image",
                "file_id": largest.get("file_id"),
                "file_unique_id": largest.get("file_unique_id"),
                "file_size": largest.get("file_size"),
                "width": largest.get("width"),
                "height": largest.get("height"),
                "mime_type": "image/jpeg",
                "file_name": f"{largest.get('file_unique_id') or largest.get('file_id')}.jpg",
            })
        
        # 문서
        if doc := message.get("document"):
            attachments.append({
                "type": "file",
                "file_id": doc.get("file_id"),
                "file_unique_id": doc.get("file_unique_id"),
                "file_size": doc.get("file_size"),
                "file_name": doc.get("file_name"),
                "mime_type": doc.get("mime_type"),
            })
        
        # 오디오
        if audio := message.get("audio"):
            attachments.append({
                "type": "audio",
                "file_id": audio.get("file_id"),
                "file_unique_id": audio.get("file_unique_id"),
                "file_size": audio.get("file_size"),
                "file_name": audio.get("file_name"),
                "mime_type": audio.get("mime_type"),
                "duration": audio.get("duration"),
            })
        
        # 비디오
        if video := message.get("video"):
            attachments.append({
                "type": "video",
                "file_id": video.get("file_id"),
                "file_unique_id": video.get("file_unique_id"),
                "file_size": video.get("file_size"),
                "file_name": video.get("file_name"),
                "mime_type": video.get("mime_type"),
                "duration": video.get("duration"),
            })
        
        # 음성 메시지
        if voice := message.get("voice"):
            attachments.append({
                "type": "voice",
                "file_id": voice.get("file_id"),
                "file_unique_id": voice.get("file_unique_id"),
                "file_size": voice.get("file_size"),
                "mime_type": voice.get("mime_type") or "audio/ogg",
                "file_name": f"{voice.get('file_unique_id') or voice.get('file_id')}.ogg",
                "duration": voice.get("duration"),
            })
        
        return attachments

    async def _resolve_telegram_attachment_for_ai(
        self,
        *,
        bot_token: str,
        attachment: dict[str, Any],
        index: int,
    ) -> dict[str, Any] | None:
        file_id = attachment.get("file_id")
        if not isinstance(file_id, str) or not file_id:
            return None

        file_path = await self._fetch_file_path(bot_token=bot_token, file_id=file_id)
        if not file_path:
            return None

        file_bytes = await self._download_file_bytes(bot_token=bot_token, file_path=file_path)
        if not file_bytes:
            return None

        mime = self._infer_attachment_mime(attachment=attachment, file_path=file_path)
        filename = self._infer_attachment_filename(
            attachment=attachment,
            file_path=file_path,
            index=index,
            mime=mime,
        )

        return {
            "filename": filename,
            "content_base64": base64.b64encode(file_bytes).decode("utf-8"),
            "mime": mime,
        }

    async def _fetch_file_path(self, *, bot_token: str, file_id: str) -> str | None:
        api_url = f"{TELEGRAM_API_BASE.format(token=bot_token)}/getFile"
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.post(api_url, json={"file_id": file_id})
            data = resp.json()
        except Exception as exc:
            logger.warning("Telegram getFile failed: file_id=%s error=%s", file_id, exc)
            return None

        if not data.get("ok"):
            logger.warning(
                "Telegram getFile returned not ok: file_id=%s description=%s",
                file_id,
                data.get("description"),
            )
            return None

        result = data.get("result") or {}
        file_path = result.get("file_path")
        if isinstance(file_path, str) and file_path:
            return file_path
        return None

    async def _download_file_bytes(self, *, bot_token: str, file_path: str) -> bytes | None:
        file_url = f"https://api.telegram.org/file/bot{bot_token}/{file_path.lstrip('/')}"
        try:
            async with httpx.AsyncClient(timeout=45.0) as client:
                resp = await client.get(file_url)
                resp.raise_for_status()
                return resp.content
        except Exception as exc:
            logger.warning("Telegram file download failed: path=%s error=%s", file_path, exc)
            return None

    def _infer_attachment_mime(self, *, attachment: dict[str, Any], file_path: str) -> str:
        explicit = attachment.get("mime") or attachment.get("mime_type") or attachment.get("content_type")
        if isinstance(explicit, str) and explicit.strip():
            return explicit.strip()

        guessed_mime, _ = mimetypes.guess_type(file_path)
        if isinstance(guessed_mime, str) and guessed_mime:
            return guessed_mime

        media_type = self._normalize_attachment_type(attachment)
        defaults = {
            "image": "image/jpeg",
            "video": "video/mp4",
            "audio": "audio/mpeg",
            "voice": "audio/ogg",
            "file": "application/octet-stream",
            "document": "application/octet-stream",
        }
        return defaults.get(media_type, "application/octet-stream")

    def _infer_attachment_filename(
        self,
        *,
        attachment: dict[str, Any],
        file_path: str,
        index: int,
        mime: str,
    ) -> str:
        for key in ("filename", "file_name", "name"):
            value = attachment.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()

        path_name = file_path.rsplit("/", 1)[-1].strip()
        if path_name:
            return path_name

        media_type = self._normalize_attachment_type(attachment)
        extension = self._guess_extension_from_mime(mime, media_type)
        return f"{media_type}_{index + 1}{extension}"

    def _guess_extension_from_mime(self, mime: str, media_type: str) -> str:
        guessed = mimetypes.guess_extension(mime or "")
        if isinstance(guessed, str) and guessed:
            return guessed
        fallback = {
            "image": ".jpg",
            "video": ".mp4",
            "audio": ".mp3",
            "voice": ".ogg",
            "file": ".bin",
            "document": ".bin",
        }
        return fallback.get(media_type, ".bin")

    def _normalize_attachment_type(self, attachment: dict[str, Any]) -> str:
        declared = attachment.get("type")
        if isinstance(declared, str) and declared.strip():
            lowered = declared.strip().lower()
            alias = {
                "image_url": "image",
                "video_url": "video",
                "audio_url": "audio",
                "file_url": "file",
            }
            return alias.get(lowered, lowered)

        mime = attachment.get("mime_type") or attachment.get("mime")
        if isinstance(mime, str):
            mime_lower = mime.lower()
            if mime_lower.startswith("image/"):
                return "image"
            if mime_lower.startswith("video/"):
                return "video"
            if mime_lower.startswith("audio/"):
                return "audio"
        return "file"

    def _resolve_media_source(self, attachment: dict[str, Any]) -> str | None:
        file_id = attachment.get("file_id")
        if isinstance(file_id, str) and file_id:
            return file_id

        source: str | None = None
        image_url = attachment.get("image_url")
        if isinstance(image_url, dict):
            maybe_url = image_url.get("url")
            if isinstance(maybe_url, str) and maybe_url:
                source = maybe_url

        if not source:
            for key in ("url", "file_url", "reference", "original_url", "video_url", "audio_url"):
                value = attachment.get(key)
                if isinstance(value, str) and value:
                    source = value
                    break

        if not source:
            return None
        if source.startswith("http://") or source.startswith("https://"):
            return source
        if source.startswith("/"):
            from kait_os_main.core.config import config

            base_url = getattr(config, "EXTERNAL_URL", None)
            if isinstance(base_url, str) and base_url.strip():
                return f"{base_url.rstrip('/')}{source}"
        return source

    def _resolve_parse_mode(self, parse_mode: str | None) -> str:
        raw_mode = (parse_mode or "").strip()
        mode = raw_mode.lower()
        parse_mode_map = {
            "": DEFAULT_PARSE_MODE,
            "markdown": "MarkdownV2",
            "markdownv2": "MarkdownV2",
            "html": "HTML",
        }
        return parse_mode_map.get(mode, raw_mode or DEFAULT_PARSE_MODE)

    def _should_log_polling_timeout_warning(
        self,
        *,
        channel_id: str,
        exception_name: str,
    ) -> tuple[bool, int]:
        key = (channel_id, exception_name)
        now = time.monotonic()
        last_logged_at, suppressed_count = self._polling_timeout_warning_state.get(
            key,
            (0.0, 0),
        )
        if (
            last_logged_at <= 0
            or now - last_logged_at >= DEFAULT_POLLING_TIMEOUT_WARNING_INTERVAL_SECONDS
        ):
            self._polling_timeout_warning_state[key] = (now, 0)
            return True, suppressed_count

        self._polling_timeout_warning_state[key] = (last_logged_at, suppressed_count + 1)
        return False, 0

    def _clear_polling_timeout_warning_state(self, channel_id: str) -> None:
        for key in list(self._polling_timeout_warning_state):
            if key[0] == channel_id:
                self._polling_timeout_warning_state.pop(key, None)

    def _resolve_polling_config(self, credentials: dict[str, str]) -> tuple[int, float, float]:
        polling_timeout = int(
            round(
                self._coerce_float(
                    credentials.get("polling_timeout_seconds"),
                    default=DEFAULT_POLLING_TIMEOUT_SECONDS,
                    min_value=1.0,
                    max_value=50.0,
                )
            )
        )
        error_backoff = self._coerce_float(
            credentials.get("polling_error_backoff_seconds"),
            default=DEFAULT_POLLING_ERROR_BACKOFF_SECONDS,
            min_value=0.2,
            max_value=10.0,
        )
        conflict_backoff = self._coerce_float(
            credentials.get("polling_conflict_backoff_seconds"),
            default=DEFAULT_POLLING_CONFLICT_BACKOFF_SECONDS,
            min_value=0.5,
            max_value=30.0,
        )
        return polling_timeout, error_backoff, conflict_backoff

    def _coerce_float(
        self,
        raw: Any,
        *,
        default: float,
        min_value: float,
        max_value: float,
    ) -> float:
        if raw in (None, ""):
            return default
        try:
            parsed = float(raw)
        except (TypeError, ValueError):
            return default
        if parsed < min_value:
            return min_value
        if parsed > max_value:
            return max_value
        return parsed

    def format_text_for_platform(self, text: str) -> str:
        """Markdown 텍스트를 Telegram MarkdownV2 규칙으로 정규화한다."""
        normalized = text if isinstance(text, str) else str(text or "")
        return self._markdown_formatter.format(normalized)
