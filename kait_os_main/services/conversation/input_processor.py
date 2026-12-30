# 파일명: services/conversation/input_processor.py
"""
입력 처리 서비스
- 입력 타입 감지
- 입력 파싱
- URL 패턴 처리
"""

import logging
import re
from typing import Any

from kait_os_main.core.common.content import extract_text
from kait_os_main.core.input import normalize_request_payload
from kait_os_main.schemas.conversation import ConversationTurnRequest

logger = logging.getLogger(__name__)


class InputProcessor:
    """입력 감지 및 파싱 전담 서비스"""

    async def detect_and_parse(self, request: ConversationTurnRequest) -> dict[str, Any]:
        """core.input SSOT 정규화 경로를 통해 입력을 감지/정규화한다."""
        preferred_input_type = self._resolve_requested_input_type(request)
        input_type, normalized_user_message, normalized_attachments, parsed = await normalize_request_payload(
            request.user_message,
            request.attachments,
            input_type=preferred_input_type,
        )

        if input_type == "text" and normalized_user_message:
            message_text = extract_text(normalized_user_message)
            if message_text and re.search(r"https?://[^\s]+", message_text):
                logger.info("URL detected, keeping as text for input routing")

        return {
            "type": input_type,
            "parsed": parsed,
            "user_message": normalized_user_message,
            "attachments": normalized_attachments,
        }

    @staticmethod
    def _resolve_requested_input_type(request: ConversationTurnRequest) -> str | None:
        raw_input_type = request.input_type if hasattr(request, "input_type") else None
        explicit_input_type = str(raw_input_type).strip() if raw_input_type is not None else ""
        if explicit_input_type:
            return explicit_input_type

        if hasattr(request, "metadata") and request.metadata and request.metadata.get("voice_mode"):
            logger.info("Voice mode detected from metadata (voice_mode: true)")
            return "voice"

        return None

    def prepare_message_for_logging(self, user_message: str | list) -> str:
        """로깅용 메시지 준비 (UCF extract_text 사용)"""
        # ✅ UCF extract_text 사용 (일관성 통합)
        text = extract_text(user_message)
        return text[:50] + "..." if len(text) > 50 else text
