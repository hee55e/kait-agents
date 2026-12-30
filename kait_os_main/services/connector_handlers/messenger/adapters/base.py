"""
Messenger Adapter Base Class

모든 플랫폼 어댑터가 구현해야 하는 인터페이스 정의.
일관된 메시지 파싱/전송 계약을 보장합니다.
"""

from __future__ import annotations

import base64
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from uuid import UUID


@dataclass
class MessengerMessage:
    """
    플랫폼에서 파싱된 표준 메시지 형식

    모든 어댑터는 플랫폼별 메시지를 이 형식으로 변환합니다.
    """
    # 메시지 내용
    text: str

    # 발신자 정보
    user_id: str  # 플랫폼별 사용자 ID
    username: str | None = None  # @username
    display_name: str | None = None  # 표시 이름

    # 대화 컨텍스트
    chat_id: str | None = None  # 채팅방/채널 ID
    message_id: str | None = None  # 메시지 고유 ID
    thread_id: str | None = None  # 스레드 ID (있는 경우)

    # 첨부파일
    attachments: list[dict[str, object]] = field(default_factory=list)
    # [{"type": "image", "url": "...", "file_id": "..."}]

    # 멘션/리플라이
    is_mention: bool = False  # 봇이 멘션되었는지
    is_reply: bool = False  # 다른 메시지에 대한 리플라이인지
    reply_to_message_id: str | None = None

    # 원본 데이터 (디버깅/확장용)
    raw_data: dict[str, object] = field(default_factory=dict)

    # Provider-specific reply/callback context. Keep secrets out of logs/metadata.
    response_context: dict[str, object] = field(default_factory=dict)

    # 플랫폼 정보
    platform: str = "unknown"


@dataclass
class MessengerResponse:
    """
    플랫폼으로 보낼 응답 형식

    AI의 응답을 이 형식으로 구성하면 어댑터가 플랫폼에 맞게 전송합니다.
    """
    # 텍스트 응답
    text: str

    # 대상 지정
    chat_id: str | None = None
    reply_to_message_id: str | None = None
    thread_id: str | None = None

    # 포맷팅
    parse_mode: str | None = None  # "markdown", "html", None

    # 첨부파일
    attachments: list[dict[str, object]] = field(default_factory=list)
    # [{"type": "image", "url": "..."}, {"type": "file", "path": "..."}]

    # 인터랙션 (버튼 등)
    buttons: list[dict[str, object]] = field(default_factory=list)
    # [{"text": "Yes", "callback_data": "yes"}]


    # Provider-specific reply/callback context propagated only to the adapter.
    response_context: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class MessengerMessageTarget:
    """메시지 액션 대상 식별자."""

    chat_id: str
    message_id: str
    thread_id: str | None = None


@dataclass(frozen=True)
class MessengerPinAction:
    """메시지 pin/unpin 요청."""

    target: MessengerMessageTarget
    pinned: bool = True
    notify: bool | None = None


@dataclass(frozen=True)
class MessengerReactionAction:
    """메시지 이모지 반응 추가 요청."""

    target: MessengerMessageTarget
    emoji: str


@dataclass(frozen=True)
class MessengerInteractionCapabilities:
    """메신저 상호작용 액션 지원 여부."""

    outbound_send: bool = False
    pin: bool = False
    reaction_add: bool = False


@dataclass
class WebhookDispatchDirective:
    """
    웹훅 요청 처리 흐름 제어 객체.

    - response_body가 있으면 즉시 HTTP 응답으로 반환 가능
    - process_message=True면 AI 파이프라인 실행
    - async_process_message=True면 백그라운드 처리 후 즉시 응답
    - requires_deferred_completion=True면 ACK가 최종 provider 응답을 약속하므로
      처리 불가 시 ACK 대신 provider-native 오류 응답으로 닫아야 함
    """

    response_body: object | None = None
    status_code: int = 200
    response_headers: dict[str, str] = field(default_factory=dict)
    process_message: bool = False
    async_process_message: bool = False
    requires_deferred_completion: bool = False


class BaseMessengerAdapter(ABC):
    """
    플랫폼별 어댑터 기본 클래스

    각 플랫폼(Telegram, Slack, Discord 등)은 이 클래스를 상속받아
    플랫폼 고유 로직을 구현합니다.
    """

    @property
    @abstractmethod
    def platform(self) -> str:
        """플랫폼 식별자 (telegram, slack, discord, custom)"""
        pass

    # ========================================
    # 연결 모드 계약
    # ========================================

    def supported_connection_modes(self) -> tuple[str, ...]:
        """
        플랫폼이 지원하는 연결 모드.
        기본은 webhook 전용으로 가정한다.
        """
        return ("webhook",)

    def default_connection_mode(self) -> str:
        supported = self.supported_connection_modes()
        if supported:
            return supported[0]
        return "webhook"

    def resolve_connection_mode(self, credentials: dict[str, str] | None) -> str:
        """
        credentials.connection_mode를 정규화하고 지원 여부를 검증한다.
        """
        raw_mode = None
        if isinstance(credentials, dict):
            raw_mode = credentials.get("connection_mode")

        if isinstance(raw_mode, str) and raw_mode.strip():
            normalized = raw_mode.strip().lower()
        else:
            normalized = self.default_connection_mode()

        supported = tuple(mode.strip().lower() for mode in self.supported_connection_modes() if mode)
        if normalized not in supported:
            raise ValueError(
                f"Unsupported connection_mode '{normalized}' for platform '{self.platform}'. "
                f"Supported: {list(supported)}"
            )
        return normalized

    def validate_registration_prerequisites(
        self,
        credentials: dict[str, str],
        webhook_url: str,
    ) -> None:
        """Fail before persistence when a platform cannot be configured safely."""
        del credentials, webhook_url

    def replies_via_webhook_response(self) -> bool:
        """Whether provider replies must be returned in the inbound HTTP response."""
        return False

    def direct_webhook_timeout_seconds(self) -> float | None:
        """Application-side processing budget for provider-native synchronous replies."""
        return None

    # ========================================
    # 메시지 상호작용 액션
    # ========================================

    def interaction_capabilities(self) -> MessengerInteractionCapabilities:
        """플랫폼별 메시지 액션 지원 여부."""
        return MessengerInteractionCapabilities()

    async def set_message_pin(
        self,
        credentials: dict[str, str],
        action: MessengerPinAction,
    ) -> dict[str, object]:
        """
        메시지 pin/unpin 액션.
        기본 구현은 미지원으로 처리한다.
        """
        del credentials, action
        return {"success": False, "error": "Message pin is not implemented"}

    async def add_message_reaction(
        self,
        credentials: dict[str, str],
        action: MessengerReactionAction,
    ) -> dict[str, object]:
        """
        메시지 반응(이모지) 추가 액션.
        기본 구현은 미지원으로 처리한다.
        """
        del credentials, action
        return {"success": False, "error": "Message reaction is not implemented"}

    # ========================================
    # 웹훅 관리
    # ========================================

    @abstractmethod
    async def register_webhook(
        self,
        credentials: dict[str, str],
        webhook_url: str,
        channel_id: str,
    ) -> dict[str, object]:
        """
        플랫폼에 웹훅 URL 등록

        Args:
            credentials: 봇 토큰 등 인증 정보
            webhook_url: 등록할 웹훅 URL (상대 경로)
            channel_id: 채널 UUID (시크릿 토큰 생성에 사용)

        Returns:
            {"success": bool, "message": str, "error": str | None}
        """
        pass

    @abstractmethod
    async def unregister_webhook(
        self,
        credentials: dict[str, str],
    ) -> dict[str, object]:
        """
        플랫폼에서 웹훅 URL 해제

        Returns:
            {"success": bool, "message": str}
        """
        pass

    # ========================================
    # 메시지 파싱
    # ========================================

    async def get_webhook_dispatch_directive(
        self,
        request_data: dict[str, object],
        headers: dict[str, str],
    ) -> WebhookDispatchDirective | None:
        """
        플랫폼별 웹훅 제어 응답(예: handshake, deferred ack)을 정의한다.

        기본 구현은 특별 처리 없음(None)이며, 라우터는 일반 파이프라인을 진행한다.
        """
        del request_data, headers
        return None


    def build_direct_webhook_response(
        self,
        message: MessengerMessage | None,
        response_text: str,
        response_attachments: list[dict[str, object]] | None = None,
    ) -> object | None:
        """Return a provider-native HTTP response when replies travel in the webhook response."""
        del message, response_text, response_attachments
        return None

    @abstractmethod
    async def parse_request(
        self,
        request_data: dict[str, object],
        headers: dict[str, str],
    ) -> MessengerMessage | None:
        """
        웹훅 요청을 표준 메시지 형식으로 파싱

        Args:
            request_data: 웹훅 요청 바디 (JSON)
            headers: HTTP 헤더

        Returns:
            파싱된 메시지, 처리 불필요시 None
        """
        pass

    @abstractmethod
    async def verify_signature(
        self,
        request_body: bytes,
        headers: dict[str, str],
        credentials: dict[str, str],
    ) -> bool:
        """
        웹훅 요청 서명 검증

        Args:
            request_body: 원본 요청 바디
            headers: HTTP 헤더
            credentials: 서명 검증에 필요한 시크릿

        Returns:
            검증 성공 여부
        """
        pass

    # ========================================
    # 메시지 전송
    # ========================================

    @abstractmethod
    async def send_response(
        self,
        credentials: dict[str, str],
        response: MessengerResponse,
    ) -> dict[str, object]:
        """
        플랫폼에 응답 전송

        Args:
            credentials: 봇 토큰 등
            response: 전송할 응답

        Returns:
            {"success": bool, "message_id": str | None, "error": str | None}
        """
        pass

    async def send_multimodal_response(
        self,
        credentials: dict[str, str],
        response: MessengerResponse,
    ) -> dict[str, object]:
        """
        텍스트 + 첨부파일을 일관된 순서로 전송하는 공통 오케스트레이션.

        기본 전략:
        1) 텍스트 전송 (존재 시)
        2) 첨부파일 순차 전송 (플랫폼 미지원 시 링크 텍스트 폴백)
        """
        attachments = [item for item in (response.attachments or []) if isinstance(item, dict)]
        message_id: str | None = None
        sent_any = False

        text_chunks = self._chunk_text_for_sending(response.text)
        if not text_chunks and not attachments:
            return {
                "success": True,
                "message_id": None,
                "attachment_results": [],
            }

        if text_chunks:
            for index, chunk in enumerate(text_chunks):
                text_response = MessengerResponse(
                    text=chunk,
                    chat_id=response.chat_id,
                    reply_to_message_id=response.reply_to_message_id,
                    thread_id=response.thread_id,
                    parse_mode=response.parse_mode,
                    attachments=attachments if index == 0 else [],
                    buttons=response.buttons if index == 0 else [],
                    response_context=response.response_context,
                )
                text_result = await self.send_response(credentials, text_response)
                if not text_result.get("success"):
                    return text_result
                sent_any = True
                if isinstance(text_result.get("message_id"), str):
                    message_id = text_result.get("message_id")

        attachment_results: list[dict[str, object]] = []
        for attachment in attachments:
            send_result = await self.send_attachment(
                credentials=credentials,
                response=response,
                attachment=attachment,
            )
            if not send_result.get("success"):
                fallback_text = self._build_attachment_fallback_text(attachment)
                if fallback_text:
                    fallback_response = MessengerResponse(
                        text=fallback_text,
                        chat_id=response.chat_id,
                        reply_to_message_id=response.reply_to_message_id,
                        thread_id=response.thread_id,
                        parse_mode=response.parse_mode,
                        response_context=response.response_context,
                    )
                    fallback_result = await self.send_response(credentials, fallback_response)
                    send_result = {
                        "success": bool(fallback_result.get("success")),
                        "fallback": True,
                        "error": fallback_result.get("error"),
                        "message_id": fallback_result.get("message_id"),
                    }
            attachment_results.append(send_result)
            if send_result.get("success"):
                sent_any = True
                if not message_id and isinstance(send_result.get("message_id"), str):
                    message_id = send_result.get("message_id")

        overall_success = sent_any and all(item.get("success") for item in attachment_results)
        return {
            "success": overall_success,
            "message_id": message_id,
            "attachment_results": attachment_results,
        }

    def max_text_length(self) -> int | None:
        """
        플랫폼별 단일 메시지 텍스트 길이 제한.
        None이면 청크 분할 없이 원문을 단일 메시지로 전송한다.
        """
        return None

    async def send_attachment(
        self,
        credentials: dict[str, str],
        response: MessengerResponse,
        attachment: dict[str, object],
    ) -> dict[str, object]:
        """
        단일 첨부파일 전송 (플랫폼별 선택 구현).
        기본 구현은 미지원으로 처리하고 상위 send_multimodal_response가 링크 폴백을 수행한다.
        """
        return {"success": False, "error": "Attachment sending is not implemented"}

    # ========================================
    # AI 입력 변환
    # ========================================

    async def build_ai_input(
        self,
        credentials: dict[str, str],
        message: MessengerMessage,
    ) -> tuple[str, list[dict[str, object]]]:
        """
        플랫폼 메시지를 ConversationTurnRequest 입력 계약으로 정규화한다.

        Returns:
            (user_message_text, attachments)
            attachments는 Attachment 스키마(dict) 호환 형식이어야 한다.
        """
        del credentials

        text = message.text if isinstance(message.text, str) else str(message.text or "")
        normalized_attachments: list[dict[str, object]] = []
        for index, attachment in enumerate(message.attachments or []):
            normalized = self._normalize_attachment_for_ai_input(attachment, index=index)
            if normalized:
                normalized_attachments.append(normalized)
        return text, normalized_attachments

    def _normalize_attachment_for_ai_input(
        self,
        attachment: object,
        *,
        index: int,
    ) -> dict[str, object] | None:
        if not isinstance(attachment, dict):
            return None

        content_base64, data_url_mime = self._extract_attachment_content_base64(attachment)
        if not content_base64:
            return None

        raw_filename = attachment.get("filename") or attachment.get("file_name") or attachment.get("name")
        filename = str(raw_filename).strip() if isinstance(raw_filename, str) and raw_filename.strip() else ""
        if not filename:
            filename = f"attachment_{index + 1}"

        mime = (
            attachment.get("mime")
            or attachment.get("mime_type")
            or attachment.get("content_type")
            or data_url_mime
            or "application/octet-stream"
        )
        if not isinstance(mime, str):
            mime = "application/octet-stream"

        normalized: dict[str, object] = {
            "filename": filename,
            "content_base64": content_base64,
            "mime": mime,
        }

        raw_url = (
            attachment.get("url")
            or attachment.get("file_url")
            or attachment.get("reference")
            or attachment.get("original_url")
        )
        if isinstance(raw_url, str) and raw_url.strip():
            normalized["url"] = raw_url.strip()

        return normalized

    def _extract_attachment_content_base64(self, attachment: dict[str, object]) -> tuple[str, str | None]:
        raw_content = (
            attachment.get("content_base64")
            or attachment.get("base64")
            or attachment.get("data")
            or attachment.get("content")
        )
        if isinstance(raw_content, bytes):
            return base64.b64encode(raw_content).decode("utf-8"), None
        if not isinstance(raw_content, str):
            return "", None

        payload = raw_content.strip()
        if not payload:
            return "", None

        if payload.startswith("data:"):
            header, sep, encoded = payload.partition(",")
            if sep and encoded:
                mime = header[5:].split(";", 1)[0] if header.startswith("data:") else None
                return encoded.strip(), mime or None

        return payload, None

    def _resolve_attachment_public_url(self, attachment: dict[str, object]) -> str | None:
        raw_url = (
            attachment.get("url")
            or attachment.get("file_url")
            or attachment.get("reference")
            or attachment.get("original_url")
        )
        if not isinstance(raw_url, str) or not raw_url.strip():
            return None

        url = raw_url.strip()
        if url.startswith("http://") or url.startswith("https://"):
            return url
        if not url.startswith("/"):
            return None

        from kait_os_main.core.config import config

        base_url = getattr(config, "EXTERNAL_URL", None)
        if isinstance(base_url, str) and base_url.strip():
            return f"{base_url.rstrip('/')}{url}"
        return None

    def _get_header_value(self, headers: dict[str, str], key: str) -> str | None:
        target = key.lower()
        for header_key, header_value in headers.items():
            if header_key.lower() == target and isinstance(header_value, str):
                return header_value
        return None

    async def send_typing(
        self,
        credentials: dict[str, str],
        chat_id: str,
    ) -> None:
        """
        타이핑 표시 전송 (선택적 구현)

        AI가 응답을 생성하는 동안 "typing..." 표시
        """
        pass

    # ========================================
    # 봇 정보
    # ========================================

    async def get_bot_info(
        self,
        credentials: dict[str, str],
    ) -> dict[str, object] | None:
        """
        봇 정보 조회 (선택적 구현)

        Returns:
            {"id": "...", "username": "...", "name": "..."}
        """
        return None

    # ========================================
    # Polling (선택적 구현)
    # ========================================

    async def start_polling(
        self,
        credentials: dict[str, str],
        channel_id: str,
        callback: object,
    ) -> None:
        """
        Polling 시작 (로컬 개발 환경용)

        Args:
            credentials: 인증 정보
            channel_id: 채널 ID
            callback: 메시지 수신 시 호출할 비동기 콜백 함수 (message: MessengerMessage) -> None
        """
        pass

    async def stop_polling(self, channel_id: str) -> None:
        """Polling 중지"""
        pass

    async def stop_all_polling(self) -> int:
        """
        Adapter-owned runtime listeners 전체 중지.

        Webhook-only adapters는 관리 중인 background listener가 없으므로 no-op이다.
        Runtime listener를 소유하는 adapters는 이 메서드를 override해 자신의
        active task/socket/gateway state를 canonical stop path로 닫아야 한다.
        """
        return 0

    # ========================================
    # 유틸리티
    # ========================================

    def format_text_for_platform(self, text: str) -> str:
        """
        텍스트를 플랫폼에 맞게 포맷팅

        기본 구현은 그대로 반환. 필요시 오버라이드.
        (예: Markdown 스타일 변환)
        """
        return text

    def truncate_text(self, text: str, max_length: int = 4096) -> str:
        """텍스트 길이 제한 (플랫폼 제한 준수)"""
        if len(text) <= max_length:
            return text
        return text[:max_length - 3] + "..."

    def split_text_for_platform(self, text: str, *, max_length: int) -> list[str]:
        """
        플랫폼 길이 제한에 맞춰 텍스트를 보수적으로 분할한다.
        우선순위: 문단(\n\n) > 줄바꿈(\n) > 공백 > 하드컷.
        """
        if max_length <= 0:
            return [text] if text else []
        if not text:
            return []
        if len(text) <= max_length:
            return [text]

        chunks: list[str] = []
        remaining = text
        min_soft_break = max(1, int(max_length * 0.3))

        while len(remaining) > max_length:
            window = remaining[: max_length + 1]
            split_index = window.rfind("\n\n")
            if split_index < min_soft_break:
                split_index = window.rfind("\n")
            if split_index < min_soft_break:
                split_index = window.rfind(" ")
            if split_index < min_soft_break:
                split_index = max_length

            chunk = remaining[:split_index].rstrip()
            if not chunk:
                chunk = remaining[:max_length]
                split_index = max_length

            chunks.append(chunk)
            remaining = remaining[split_index:].lstrip()

        if remaining:
            chunks.append(remaining)

        return chunks

    def _chunk_text_for_sending(self, text: str) -> list[str]:
        normalized = text if isinstance(text, str) else str(text or "")
        max_length = self.max_text_length()
        if not isinstance(max_length, int) or max_length <= 0:
            return [normalized] if normalized else []
        return self.split_text_for_platform(normalized, max_length=max_length)

    def _build_attachment_fallback_text(self, attachment: dict[str, object]) -> str:
        """
        첨부 전송 실패 시 URL 링크로 최소 정보 전달.
        """
        if not isinstance(attachment, dict):
            return ""
        url = attachment.get("url")
        if not isinstance(url, str) or not url:
            return ""

        media_type = str(attachment.get("type") or "file")
        label_map = {
            "image": "이미지",
            "video": "비디오",
            "audio": "오디오",
            "voice": "오디오",
            "file": "파일",
            "document": "파일",
        }
        label = label_map.get(media_type.lower(), "첨부파일")
        return f"{label} 링크: {url}"
