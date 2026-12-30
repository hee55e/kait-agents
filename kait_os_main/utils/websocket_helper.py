"""
WebSocket Helper Module

Provides a centralized, type-safe way to create WebSocket connections and events.
Follows the same pattern as SSE Helper for consistency.
"""

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Callable
from enum import Enum
from typing import Any

from kait_os_main.utils.realtime_connection_mixin import RealtimeConnectionMixin

logger = logging.getLogger(__name__)


class WebSocketEventType(Enum):
    """Standard WebSocket event types used across the application."""

    # Connection events
    CONNECTED = "connected"
    DISCONNECTED = "disconnected"
    ERROR = "error"

    # Message events
    MESSAGE_SENT = "message_sent"
    MESSAGE_RECEIVED = "message_received"

    # Realtime API events (OpenAI)
    SESSION_UPDATE = "session.update"
    SESSION_CREATED = "session.created"

    # Input events
    INPUT_AUDIO_BUFFER_APPEND = "input_audio_buffer.append"
    INPUT_AUDIO_BUFFER_COMMIT = "input_audio_buffer.commit"
    INPUT_AUDIO_BUFFER_CLEAR = "input_audio_buffer.clear"

    # Conversation events
    CONVERSATION_ITEM_CREATE = "conversation.item.create"
    CONVERSATION_ITEM_TRUNCATE = "conversation.item.truncate"
    CONVERSATION_ITEM_DELETE = "conversation.item.delete"

    # Response events
    RESPONSE_CREATE = "response.create"
    RESPONSE_CANCEL = "response.cancel"
    RESPONSE_AUDIO_DELTA = "response.audio.delta"
    RESPONSE_AUDIO_DONE = "response.audio.done"
    RESPONSE_AUDIO_TRANSCRIPT_DELTA = "response.audio_transcript.delta"
    RESPONSE_AUDIO_TRANSCRIPT_DONE = "response.audio_transcript.done"
    RESPONSE_TEXT_DELTA = "response.text.delta"
    RESPONSE_TEXT_DONE = "response.text.done"
    RESPONSE_FUNCTION_CALL_ARGUMENTS_DELTA = "response.function_call_arguments.delta"
    RESPONSE_FUNCTION_CALL_ARGUMENTS_DONE = "response.function_call_arguments.done"
    RESPONSE_DONE = "response.done"

    # Rate limit events
    RATE_LIMITS_UPDATED = "rate_limits.updated"


class WebSocketHelper(RealtimeConnectionMixin):
    """Helper class for creating consistent WebSocket connections and events."""

    def __init__(self):
        self.websocket = None
        self.session_id = None
        self.event_handlers: dict[str, Callable] = {}
        self._receive_task = None
        self._connected = False

    async def connect(
        self, url: str, headers: dict[str, str] | None = None, extra_params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """
        WebSocket 연결 수립

        Args:
            url: WebSocket URL
            headers: 연결 헤더 (Authorization 등)
            extra_params: 추가 연결 파라미터

        Returns:
            연결 정보 dict
        """
        try:
            import websockets

            logger.info(f"[WebSocketHelper] Connecting to {url}")

            self.websocket = await websockets.connect(url, extra_headers=headers or {})

            self._connected = True

            # 수신 태스크 시작
            self._receive_task = asyncio.create_task(self._receive_loop())

            self._emit_event(
                WebSocketEventType.CONNECTED.value, {"url": url, "timestamp": asyncio.get_event_loop().time()}
            )

            return {"status": "connected", "url": url}

        except Exception as e:
            logger.error(f"[WebSocketHelper] Connection failed: {e}")
            self._emit_event(WebSocketEventType.ERROR.value, {"error": str(e), "phase": "connection"})
            raise

    async def send(self, event_type: WebSocketEventType | str, data: dict[str, Any] | None = None) -> None:
        """
        메시지 전송 (SSE Helper의 create_event와 유사)

        Args:
            event_type: 이벤트 타입 (WebSocketEventType 또는 문자열)
            data: 전송할 데이터
        """
        if not self.websocket or not self._connected:
            raise RuntimeError("WebSocket not connected")

        event_name = event_type.value if isinstance(event_type, WebSocketEventType) else event_type

        message = {"type": event_name}

        if data:
            message.update(data)

        await self.websocket.send(json.dumps(message))

        self._emit_event(WebSocketEventType.MESSAGE_SENT.value, {"event_type": event_name, "data": data})

    async def send_audio(self, audio_chunk: bytes) -> None:
        """
        오디오 전송 (base64 인코딩)

        Args:
            audio_chunk: PCM 오디오 데이터
        """
        import base64

        audio_b64 = base64.b64encode(audio_chunk).decode()

        await self.send(WebSocketEventType.INPUT_AUDIO_BUFFER_APPEND, {"audio": audio_b64})

    async def send_text(self, text: str, role: str = "user") -> None:
        """
        텍스트 메시지 전송

        Args:
            text: 텍스트 내용
            role: 메시지 역할 (user/assistant/system)
        """
        await self.send(
            WebSocketEventType.CONVERSATION_ITEM_CREATE,
            {"item": {"type": "message", "role": role, "content": [{"type": "input_text", "text": text}]}},
        )

    async def create_response(
        self, modalities: list | None = None, instructions: str | None = None, temperature: float | None = None
    ) -> None:
        """
        응답 생성 요청

        Args:
            modalities: 응답 모달리티 (text, audio)
            instructions: 시스템 지시사항
            temperature: 온도 설정
        """
        response_config = {}

        if modalities:
            response_config["modalities"] = modalities
        if instructions:
            response_config["instructions"] = instructions
        if temperature is not None:
            response_config["temperature"] = temperature

        await self.send(WebSocketEventType.RESPONSE_CREATE, {"response": response_config})

    async def cancel_response(self) -> None:
        """현재 응답 취소 (중단)"""
        await self.send(WebSocketEventType.RESPONSE_CANCEL, {})

    async def update_session(self, session_config: dict[str, Any]) -> None:
        """
        세션 설정 업데이트

        Args:
            session_config: 세션 설정 (modalities, instructions, voice 등)
        """
        await self.send(WebSocketEventType.SESSION_UPDATE, {"session": session_config})

    def on(self, event_type: WebSocketEventType | str, handler: Callable) -> None:
        """
        이벤트 핸들러 등록 (SSE Helper와 동일한 패턴)

        Args:
            event_type: 이벤트 타입
            handler: 콜백 함수
        """
        event_name = event_type.value if isinstance(event_type, WebSocketEventType) else event_type
        self.event_handlers[event_name] = handler

    def _emit_event(self, event_type: str, data: dict[str, Any]) -> None:
        """
        이벤트 발생 (내부 사용)

        Args:
            event_type: 이벤트 타입
            data: 이벤트 데이터
        """
        if event_type in self.event_handlers:
            handler = self.event_handlers[event_type]
            if asyncio.iscoroutinefunction(handler):
                asyncio.create_task(handler(data))
            else:
                handler(data)

        logger.debug(f"[WebSocketHelper] Event: {event_type}")

    async def _receive_loop(self) -> None:
        """수신 루프 (백그라운드 태스크)"""
        try:
            async for message in self.websocket:
                try:
                    data = json.loads(message)
                    event_type = data.get("type", "unknown")

                    self._emit_event(event_type, data)
                    self._emit_event(WebSocketEventType.MESSAGE_RECEIVED.value, data)

                except json.JSONDecodeError:
                    logger.warning(f"[WebSocketHelper] Invalid JSON: {message}")

        except Exception as e:
            logger.error(f"[WebSocketHelper] Receive loop error: {e}")
            self._emit_event(WebSocketEventType.ERROR.value, {"error": str(e), "phase": "receive"})
        finally:
            self._connected = False

    async def receive_audio(self) -> AsyncIterator[bytes]:
        """
        오디오 스트림 수신 (제너레이터)

        Yields:
            오디오 청크 (bytes)
        """
        import base64

        audio_queue = asyncio.Queue()

        def audio_handler(data):
            if data.get("type") == WebSocketEventType.RESPONSE_AUDIO_DELTA.value:
                audio_b64 = data.get("delta")
                if audio_b64:
                    audio_bytes = base64.b64decode(audio_b64)
                    audio_queue.put_nowait(audio_bytes)

        self.on(WebSocketEventType.RESPONSE_AUDIO_DELTA, audio_handler)

        try:
            while self._connected:
                try:
                    audio_chunk = await asyncio.wait_for(audio_queue.get(), timeout=0.1)
                    yield audio_chunk
                except TimeoutError:
                    continue
        finally:
            # Cleanup handler
            if WebSocketEventType.RESPONSE_AUDIO_DELTA.value in self.event_handlers:
                del self.event_handlers[WebSocketEventType.RESPONSE_AUDIO_DELTA.value]

    async def receive_text(self) -> AsyncIterator[str]:
        """
        텍스트 스트림 수신 (트랜스크립트)

        Yields:
            텍스트 청크
        """
        text_queue = asyncio.Queue()

        def text_handler(data):
            if data.get("type") == WebSocketEventType.RESPONSE_TEXT_DELTA.value:
                text = data.get("delta")
                if text:
                    text_queue.put_nowait(text)

        self.on(WebSocketEventType.RESPONSE_TEXT_DELTA, text_handler)

        try:
            while self._connected:
                try:
                    text_chunk = await asyncio.wait_for(text_queue.get(), timeout=0.1)
                    yield text_chunk
                except TimeoutError:
                    continue
        finally:
            # Cleanup handler
            if WebSocketEventType.RESPONSE_TEXT_DELTA.value in self.event_handlers:
                del self.event_handlers[WebSocketEventType.RESPONSE_TEXT_DELTA.value]

    async def close(self) -> None:
        """연결 종료"""
        if self._receive_task:
            self._receive_task.cancel()
            try:
                await self._receive_task
            except asyncio.CancelledError:
                pass

        if self.websocket:
            await self.websocket.close()
            self.websocket = None

        self._connected = False

        self._emit_event(WebSocketEventType.DISCONNECTED.value, {"timestamp": asyncio.get_event_loop().time()})

    # Convenience methods (SSE Helper 스타일)

    @staticmethod
    def create_message(event_type: str, data: dict[str, Any]) -> str:
        """
        WebSocket 메시지 생성 (JSON 문자열)
        SSE Helper의 create_event와 동일한 역할

        Args:
            event_type: 이벤트 타입
            data: 데이터

        Returns:
            JSON 문자열
        """
        message = {"type": event_type, **data}
        return json.dumps(message, ensure_ascii=False)


# Convenience instance for direct imports (SSE Helper와 동일한 패턴)
websocket = WebSocketHelper()
