"""KakaoTalk Channel chatbot skill-server adapter."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
from ipaddress import ip_address
from time import monotonic
from typing import Any
from urllib.parse import urlparse

import httpx

from kait_os_main.core.common.network_url_safety import (
    PublicNetworkAsyncHTTPTransport,
    validate_public_http_url,
)

from .base import (
    BaseMessengerAdapter,
    MessengerMessage,
    MessengerResponse,
    WebhookDispatchDirective,
)

logger = logging.getLogger(__name__)

KAKAO_SKILL_RESPONSE_VERSION = "2.0"
KAKAO_SIMPLE_TEXT_LIMIT = 1000
KAKAO_SKILL_MAX_OUTPUTS = 3
KAKAO_SKILL_HEADER_NAME = "X-KAIT-Webhook-Secret"
KAKAO_REQUEST_ID_HEADER_NAME = "X-Request-Id"
KAKAO_MIN_SECRET_LENGTH = 32
KAKAO_DIRECT_RESPONSE_TIMEOUT_SECONDS = 2.5
KAKAO_CALLBACK_TOTAL_TIMEOUT_SECONDS = 55.0
KAKAO_CALLBACK_PROCESSING_TIMEOUT_SECONDS = 48.0
KAKAO_CALLBACK_DELIVERY_TIMEOUT_SECONDS = 5.0

KAKAO_CALLBACK_PROVIDER_VALIDITY_MS = 60_000

KAKAO_TRUNCATION_NOTICE = "\n\n[응답이 길어 일부만 표시했습니다. KAIT에서 전체 내용을 확인하세요.]"

class KakaoChannelAdapter(BaseMessengerAdapter):
    """Official KakaoTalk Channel chatbot skill request/response adapter."""

    @property
    def platform(self) -> str:
        return "kakao_channel"

    def max_text_length(self) -> int | None:
        return KAKAO_SIMPLE_TEXT_LIMIT

    def replies_via_webhook_response(self) -> bool:
        return True

    def direct_webhook_timeout_seconds(self) -> float | None:
        return KAKAO_DIRECT_RESPONSE_TIMEOUT_SECONDS

    def callback_processing_timeout_seconds(self) -> float:
        """Keep final callback delivery inside Kakao's shortest documented token window."""
        return KAKAO_CALLBACK_PROCESSING_TIMEOUT_SECONDS

    def callback_total_timeout_seconds(self) -> float:
        """Absolute webhook-receipt-to-delivery budget for provider callback mode."""
        return KAKAO_CALLBACK_TOTAL_TIMEOUT_SECONDS

    def callback_delivery_timeout_seconds(self) -> float:
        """Maximum final POST budget; the absolute deadline may shorten it further."""
        return KAKAO_CALLBACK_DELIVERY_TIMEOUT_SECONDS

    def callback_delivery_contract(
        self,
        *,
        effective_processing_budget_seconds: float,
    ) -> dict[str, object]:
        """Return non-secret request-scoped constraints for bounded recursion."""
        return {
            "schema": "kait.messenger.delivery.v1",
            "provider": self.platform,
            "reply_mode": "one_shot_callback",
            "completion_policy": "deadline_bounded_single_reply",
            "provider_validity_ms": KAKAO_CALLBACK_PROVIDER_VALIDITY_MS,
            "kait_total_budget_ms": int(KAKAO_CALLBACK_TOTAL_TIMEOUT_SECONDS * 1000),
            "processing_cap_ms": int(KAKAO_CALLBACK_PROCESSING_TIMEOUT_SECONDS * 1000),
            "delivery_reserve_ms": int(KAKAO_CALLBACK_DELIVERY_TIMEOUT_SECONDS * 1000),
            "effective_processing_budget_ms": max(
                0,
                int(float(effective_processing_budget_seconds) * 1000),
            ),
            "max_deliveries": 1,
            "supports_streaming": False,
            "supports_proactive_delivery": False,
            "supports_later_delivery": False,
            "supports_pull": False,
            "text_limit": KAKAO_SIMPLE_TEXT_LIMIT,
            "max_outputs": KAKAO_SKILL_MAX_OUTPUTS,
            "allowed_outcomes": ["complete", "partial", "timeout", "failed"],
        }

    async def get_webhook_dispatch_directive(
        self,
        request_data: dict[str, Any],
        headers: dict[str, str],
    ) -> WebhookDispatchDirective | None:
        del headers
        callback_url = self._extract_callback_url(request_data)
        if callback_url is None:
            return None
        return WebhookDispatchDirective(
            response_body={
                "version": KAKAO_SKILL_RESPONSE_VERSION,
                "useCallback": True,
            },
            status_code=200,
            process_message=True,
            async_process_message=True,
            requires_deferred_completion=True,
        )

    def validate_registration_prerequisites(
        self,
        credentials: dict[str, str],
        webhook_url: str,
    ) -> None:
        self._require_webhook_secret(credentials)
        self._resolve_public_skill_url(webhook_url)

    async def register_webhook(
        self,
        credentials: dict[str, str],
        webhook_url: str,
        channel_id: str,
    ) -> dict[str, Any]:
        del channel_id
        try:
            connection_mode = self.resolve_connection_mode(credentials)
        except ValueError as exc:
            return {"success": False, "error": str(exc)}
        if connection_mode != "webhook":
            return {"success": False, "error": "Kakao Channel supports only 'webhook' mode"}
        try:
            self._require_webhook_secret(credentials)
            public_skill_url = self._resolve_public_skill_url(webhook_url)
        except ValueError as exc:
            return {"success": False, "error": str(exc)}
        return {
            "success": True,
            "message": "Configure this URL and the required secret header in Kakao Chatbot Admin Center",
            "mode": "webhook",
            "webhook_registered": False,
            "manual_setup_required": True,
            "webhook_url": public_skill_url,
            "required_header_name": KAKAO_SKILL_HEADER_NAME,
        }

    async def unregister_webhook(self, credentials: dict[str, str]) -> dict[str, Any]:
        del credentials
        return {
            "success": False,
            "error": "Remove the skill URL in Kakao Chatbot Admin Center, then confirm manual cleanup",
            "manual_cleanup_required": True,
        }

    async def verify_signature(
        self,
        request_body: bytes,
        headers: dict[str, str],
        credentials: dict[str, str],
    ) -> bool:
        """Verify the fixed secret header configured in Kakao Chatbot Admin Center."""
        del request_body
        webhook_secret = credentials.get("webhook_secret")
        if not isinstance(webhook_secret, str) or len(webhook_secret) < KAKAO_MIN_SECRET_LENGTH:
            logger.warning("Kakao Channel webhook_secret is missing or too short")
            return False

        received = self._get_header_value(headers, KAKAO_SKILL_HEADER_NAME)
        if not isinstance(received, str) or not received:
            logger.warning("Kakao Channel fixed secret header is missing")
            return False
        return hmac.compare_digest(received, webhook_secret)

    async def parse_request(
        self,
        request_data: dict[str, Any],
        headers: dict[str, str],
    ) -> MessengerMessage | None:
        user_request = request_data.get("userRequest")
        if not isinstance(user_request, dict):
            return None

        utterance = user_request.get("utterance")
        if not isinstance(utterance, str):
            return None
        text = utterance
        user = user_request.get("user")
        if not isinstance(user, dict):
            return None
        provider_user_id = str(user.get("id") or "").strip()
        bot = request_data.get("bot")
        if not isinstance(bot, dict):
            return None
        bot_id = str(bot.get("id") or "").strip()
        if not provider_user_id or not bot_id:
            return None

        scoped_user_id = f"{bot_id}:{provider_user_id}"
        callback_url = self._extract_callback_url(request_data)
        block = user_request.get("block")
        block_id = block.get("id") if isinstance(block, dict) else None
        timezone = user_request.get("timezone")
        message_id = self._resolve_message_id(
            request_data,
            user_request,
            headers=headers,
        )
        sanitized_user_request = dict(user_request)
        sanitized_user_request.pop("callbackUrl", None)
        raw_data = dict(request_data)
        raw_data["userRequest"] = sanitized_user_request
        if isinstance(block_id, str) and block_id.strip():
            raw_data["kakao_block_id"] = block_id.strip()
        if isinstance(timezone, str) and timezone.strip():
            raw_data["kakao_timezone"] = timezone.strip()
        response_context: dict[str, object] = {}
        if callback_url is not None:
            response_context["callback_url"] = callback_url
            response_context["provider_dedupe_key"] = self._callback_dedupe_key(callback_url)

        return MessengerMessage(
            text=text,
            user_id=scoped_user_id,
            username=None,
            display_name=None,
            chat_id=scoped_user_id,
            message_id=message_id,
            is_mention=True,
            raw_data=raw_data,
            response_context=response_context,
            platform=self.platform,
        )

    async def send_response(
        self,
        credentials: dict[str, str],
        response: MessengerResponse,
    ) -> dict[str, Any]:
        del credentials
        response_context = response.response_context or {}
        callback_url = self._normalize_callback_url(response_context.get("callback_url"))
        if callback_url is None:
            return {
                "success": False,
                "error": "Kakao callback response requires a valid callback_url",
            }

        # The provider URL is one-shot. Mark the attempt before validation/network I/O
        # so background fallback logic never consumes the same token twice.
        response_context["callback_delivery_attempted"] = True
        response.response_context = response_context

        timeout_seconds = KAKAO_CALLBACK_DELIVERY_TIMEOUT_SECONDS
        deadline = response_context.get("callback_deadline_monotonic")
        if isinstance(deadline, (int, float)):
            timeout_seconds = min(timeout_seconds, float(deadline) - monotonic())
        if timeout_seconds <= 0:
            return {
                "success": False,
                "error": "Kakao callback deadline expired before delivery",
            }

        payload = self.build_sync_response(response.text, response.attachments)
        return await self._post_callback_payload(
            callback_url,
            payload,
            timeout_seconds=timeout_seconds,
        )

    async def send_multimodal_response(
        self,
        credentials: dict[str, str],
        response: MessengerResponse,
    ) -> dict[str, object]:
        """Kakao callback URLs are one-shot, so deliver one complete SkillResponse only."""
        return await self.send_response(credentials, response)

    def build_direct_webhook_response(
        self,
        message: MessengerMessage | None,
        response_text: str,
        response_attachments: list[dict[str, object]] | None = None,
    ) -> object | None:
        del message
        return self.build_sync_response(response_text, response_attachments)

    def build_sync_response(
        self,
        text: str,
        attachments: list[dict[str, object]] | None = None,
    ) -> dict[str, object]:
        normalized_text = text if isinstance(text, str) else str(text or "")
        attachment_outputs: list[dict[str, object]] = []
        for attachment in attachments or []:
            if not isinstance(attachment, dict):
                continue
            url = self._resolve_attachment_public_url(attachment)
            if not url:
                continue
            media_type = str(attachment.get("type") or "").strip().lower()
            if media_type == "image":
                attachment_outputs.append({"simpleImage": {"imageUrl": url, "altText": "Aria image"}})
            else:
                attachment_outputs.append({"simpleText": {"text": f"첨부파일: {url}"}})

        text_chunks = self.split_text_for_platform(
            normalized_text,
            max_length=KAKAO_SIMPLE_TEXT_LIMIT,
        )
        reserved_attachment_count = min(
            len(attachment_outputs),
            KAKAO_SKILL_MAX_OUTPUTS - (1 if text_chunks else 0),
        )
        text_limit = KAKAO_SKILL_MAX_OUTPUTS - reserved_attachment_count
        outputs = [{"simpleText": {"text": chunk}} for chunk in text_chunks[:text_limit]]
        outputs.extend(attachment_outputs[:reserved_attachment_count])

        was_truncated = len(text_chunks) > text_limit or len(attachment_outputs) > reserved_attachment_count
        if was_truncated:
            self._append_truncation_notice(outputs)

        if not outputs:
            outputs.append({"simpleText": {"text": "응답을 생성하지 못했습니다."}})
        return {
            "version": KAKAO_SKILL_RESPONSE_VERSION,
            "template": {"outputs": outputs[:KAKAO_SKILL_MAX_OUTPUTS]},
        }

    @classmethod
    def _extract_callback_url(cls, request_data: dict[str, Any]) -> str | None:
        user_request = request_data.get("userRequest")
        if not isinstance(user_request, dict):
            return None
        return cls._normalize_callback_url(user_request.get("callbackUrl"))

    @staticmethod
    def _normalize_callback_url(raw_url: object) -> str | None:
        if not isinstance(raw_url, str):
            return None
        callback_url = raw_url.strip()
        if not callback_url:
            return None
        try:
            parsed = urlparse(callback_url)
            hostname = str(parsed.hostname or "").rstrip(".").lower()
            port = parsed.port
        except ValueError:
            return None
        if (
            parsed.scheme.lower() != "https"
            or not hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.fragment
            or port not in (None, 443)
        ):
            return None
        if hostname == "localhost" or hostname.endswith((".localhost", ".local")):
            return None
        try:
            address = ip_address(hostname)
        except ValueError:
            if "." not in hostname:
                return None
        else:
            if not address.is_global:
                return None
        return callback_url

    @staticmethod
    def _callback_dedupe_key(callback_url: str) -> str:
        digest = hashlib.sha256(callback_url.encode("utf-8")).hexdigest()
        return f"callback:{digest}"

    @staticmethod
    async def _post_callback_payload(
        callback_url: str,
        payload: dict[str, object],
        *,
        timeout_seconds: float = KAKAO_CALLBACK_DELIVERY_TIMEOUT_SECONDS,
    ) -> dict[str, object]:
        try:
            async with asyncio.timeout(timeout_seconds):
                safety = await validate_public_http_url(callback_url)
                if not safety.ok:
                    return {
                        "success": False,
                        "error": f"Kakao callback URL rejected: {safety.error_code or 'unsafe_url'}",
                    }

                transport = PublicNetworkAsyncHTTPTransport()
                timeout = httpx.Timeout(timeout_seconds)
                async with httpx.AsyncClient(
                    timeout=timeout,
                    transport=transport,
                    trust_env=False,
                    follow_redirects=False,
                ) as client:
                    response = await client.post(
                        callback_url,
                        json=payload,
                        headers={"Content-Type": "application/json"},
                    )
        except TimeoutError:
            logger.warning("Kakao callback delivery exceeded its wall-clock budget")
            return {
                "success": False,
                "error": "Kakao callback delivery timed out",
            }
        except Exception as exc:
            logger.warning(
                "Kakao callback delivery failed before provider response: %s",
                type(exc).__name__,
            )
            return {
                "success": False,
                "error": f"Kakao callback delivery failed: {type(exc).__name__}",
            }

        if response.status_code < 200 or response.status_code >= 300:
            return {
                "success": False,
                "error": f"Kakao callback returned HTTP {response.status_code}",
            }
        try:
            response_data = response.json()
        except ValueError:
            return {
                "success": False,
                "error": "Kakao callback returned a non-JSON response",
            }
        if not isinstance(response_data, dict):
            return {
                "success": False,
                "error": "Kakao callback returned an invalid response body",
            }
        callback_status = str(response_data.get("status") or "").strip().upper()
        if callback_status != "SUCCESS":
            return {
                "success": False,
                "error": f"Kakao callback status was {callback_status or 'UNKNOWN'}",
            }
        task_id = response_data.get("taskId")
        return {
            "success": True,
            "message_id": str(task_id) if task_id not in (None, "") else None,
        }

    @staticmethod
    def _require_webhook_secret(credentials: dict[str, str]) -> str:
        webhook_secret = credentials.get("webhook_secret")
        if not isinstance(webhook_secret, str) or len(webhook_secret) < KAKAO_MIN_SECRET_LENGTH:
            raise ValueError(f"webhook_secret must be at least {KAKAO_MIN_SECRET_LENGTH} characters")
        return webhook_secret

    @staticmethod
    def _resolve_public_skill_url(webhook_url: str) -> str:
        from kait_os_main.core.config import config

        base_url = str(getattr(config, "EXTERNAL_URL", "") or "").strip().rstrip("/")
        if not base_url:
            raise ValueError("EXTERNAL_URL is required for Kakao Channel skill setup")

        parsed = urlparse(base_url)
        hostname = str(parsed.hostname or "").rstrip(".").lower()
        if parsed.scheme.lower() != "https" or not hostname:
            raise ValueError("Kakao Channel requires a public HTTPS EXTERNAL_URL")
        if parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ("", "/"):
            raise ValueError("EXTERNAL_URL must be a clean public HTTPS origin")
        if hostname == "localhost" or hostname.endswith((".localhost", ".local")):
            raise ValueError("Kakao Channel EXTERNAL_URL cannot use a local hostname")
        try:
            address = ip_address(hostname)
        except ValueError:
            if "." not in hostname:
                raise ValueError("Kakao Channel EXTERNAL_URL must use a public hostname") from None
        else:
            if not address.is_global:
                raise ValueError("Kakao Channel EXTERNAL_URL must use a public IP address")

        if not isinstance(webhook_url, str) or not webhook_url.startswith("/"):
            raise ValueError("Kakao Channel webhook path must be absolute")
        return f"{base_url}{webhook_url}"

    @staticmethod
    def _append_truncation_notice(outputs: list[dict[str, object]]) -> None:
        for output in reversed(outputs):
            simple_text = output.get("simpleText")
            if not isinstance(simple_text, dict):
                continue
            current = str(simple_text.get("text") or "")
            prefix_limit = max(0, KAKAO_SIMPLE_TEXT_LIMIT - len(KAKAO_TRUNCATION_NOTICE))
            simple_text["text"] = current[:prefix_limit].rstrip() + KAKAO_TRUNCATION_NOTICE
            return

        notice_output = {"simpleText": {"text": KAKAO_TRUNCATION_NOTICE.strip()}}
        if len(outputs) >= KAKAO_SKILL_MAX_OUTPUTS:
            outputs[-1] = notice_output
        else:
            outputs.append(notice_output)

    def _resolve_message_id(
        self,
        request_data: dict[str, Any],
        user_request: dict[str, Any],
        *,
        headers: dict[str, str] | None = None,
    ) -> str | None:
        # Kakao's documented stable skill-request identity is delivered in the
        # X-Request-Id HTTP header. Body aliases remain compatibility fallbacks
        # for older fixtures/proxies, but must not override the provider header.
        header_request_id = self._get_header_value(headers or {}, KAKAO_REQUEST_ID_HEADER_NAME)
        if isinstance(header_request_id, str) and header_request_id.strip():
            return header_request_id.strip()

        for source in (user_request, request_data):
            for key in ("requestId", "request_id", "messageId", "message_id"):
                value = source.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
        return None


__all__ = [
    "KAKAO_REQUEST_ID_HEADER_NAME",
    "KAKAO_SKILL_HEADER_NAME",
    "KAKAO_SKILL_MAX_OUTPUTS",
    "KAKAO_SIMPLE_TEXT_LIMIT",
    "KakaoChannelAdapter",
]
