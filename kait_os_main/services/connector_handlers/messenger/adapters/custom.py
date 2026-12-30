"""
Custom Webhook Messenger Adapter

사용자 정의 HTTP Webhook을 통한 메시지 수신/발신을 처리합니다.
범용 웹훅 형식을 지원합니다.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
from typing import Any

from .base import BaseMessengerAdapter, MessengerMessage, MessengerResponse

logger = logging.getLogger(__name__)


class CustomAdapter(BaseMessengerAdapter):
    """
    Custom Webhook Adapter
    
    범용 HTTP Webhook 형식 지원
    사용자가 자체 시스템에서 KAIT AI를 호출할 때 사용
    """

    @property
    def platform(self) -> str:
        return "custom"

    async def register_webhook(
        self,
        credentials: dict[str, str],
        webhook_url: str,
        channel_id: str,
    ) -> dict[str, Any]:
        """Custom webhook은 별도 등록 불필요 (URL만 제공하면 됨)"""
        del channel_id
        try:
            connection_mode = self.resolve_connection_mode(credentials)
        except ValueError as exc:
            return {"success": False, "error": str(exc)}

        if connection_mode != "webhook":
            return {
                "success": False,
                "error": "Custom adapter currently supports only 'webhook' mode",
            }

        return {
            "success": True,
            "message": "Webhook URL ready for use",
            "webhook_url": webhook_url,
        }

    async def unregister_webhook(
        self,
        credentials: dict[str, str],
    ) -> dict[str, Any]:
        return {"success": True, "message": "Webhook unregistered"}

    async def parse_request(
        self,
        request_data: dict[str, Any],
        headers: dict[str, str],
    ) -> MessengerMessage | None:
        """
        Custom 웹훅 요청을 MessengerMessage로 변환
        
        기대 형식:
        {
            "text": "사용자 메시지",
            "user_id": "user123",
            "username": "john_doe",  // optional
            "chat_id": "chat123",    // optional
            "attachments": [...]     // optional
        }
        """
        text = request_data.get("text") or request_data.get("message") or request_data.get("content")
        if not text:
            logger.debug("No text in custom webhook request")
            return None

        user_id = str(request_data.get("user_id") or request_data.get("sender_id") or "unknown")
        
        return MessengerMessage(
            text=text,
            user_id=user_id,
            username=request_data.get("username"),
            display_name=request_data.get("display_name") or request_data.get("name"),
            chat_id=str(request_data.get("chat_id") or request_data.get("channel_id") or user_id),
            message_id=str(request_data.get("message_id") or ""),
            attachments=request_data.get("attachments", []),
            raw_data=request_data,
            platform="custom",
        )

    async def verify_signature(
        self,
        request_body: bytes,
        headers: dict[str, str],
        credentials: dict[str, str],
    ) -> bool:
        """
        Custom 웹훅 서명 검증
        
        X-Webhook-Signature 헤더 (선택적)
        형식: sha256={hmac_hex}
        """
        webhook_secret = credentials.get("webhook_secret")
        if not webhook_secret:
            logger.warning("No custom webhook secret configured; rejecting request")
            return False

        # 헤더에서 서명 추출
        signature_header = None
        for key, value in headers.items():
            if key.lower() in ("x-webhook-signature", "x-signature"):
                signature_header = value
                break

        if not signature_header:
            logger.warning("Missing webhook signature header")
            return False

        # sha256= 접두사 제거
        if signature_header.startswith("sha256="):
            received_sig = signature_header[7:]
        else:
            received_sig = signature_header

        # HMAC-SHA256 계산
        expected_sig = hmac.new(
            webhook_secret.encode(),
            request_body,
            hashlib.sha256
        ).hexdigest()

        return hmac.compare_digest(received_sig, expected_sig)

    async def send_response(
        self,
        credentials: dict[str, str],
        response: MessengerResponse,
    ) -> dict[str, Any]:
        """
        Custom 웹훅은 응답을 HTTP Response로 직접 반환
        
        별도 API 호출 없이 웹훅 응답에 포함됨
        """
        # Custom adapter는 HTTP 응답으로 직접 반환됨
        # 별도 전송 로직 불필요
        return {
            "success": True,
            "message": "Response will be included in webhook response",
            "response_text": response.text,
        }
