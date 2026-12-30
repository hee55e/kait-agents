"""
WebRTC Helper Module

Provides a centralized, type-safe way to create WebRTC connections for real-time audio/video.
Follows the same pattern as SSE Helper for consistency.
"""

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from enum import Enum
from typing import Any

from kait_os_main.utils.realtime_connection_mixin import RealtimeConnectionMixin

logger = logging.getLogger(__name__)


class WebRTCEventType(Enum):
    """Standard WebRTC event types used across the application."""

    # Connection events
    CONNECTION_OPENING = "connection_opening"
    CONNECTION_ESTABLISHED = "connection_established"
    CONNECTION_CLOSED = "connection_closed"
    CONNECTION_ERROR = "connection_error"
    CONNECTION_STATE_CHANGE = "connection_state_change"

    # ICE events
    ICE_CANDIDATE_RECEIVED = "ice_candidate_received"
    ICE_GATHERING_STATE_CHANGE = "ice_gathering_state_change"
    ICE_CONNECTION_STATE_CHANGE = "ice_connection_state_change"

    # Audio events
    AUDIO_CHUNK_RECEIVED = "audio_chunk_received"
    AUDIO_CHUNK_SENT = "audio_chunk_sent"
    AUDIO_TRACK_ADDED = "audio_track_added"
    AUDIO_TRACK_REMOVED = "audio_track_removed"

    # Video events (향후 확장)
    VIDEO_CHUNK_RECEIVED = "video_chunk_received"
    VIDEO_CHUNK_SENT = "video_chunk_sent"
    VIDEO_TRACK_ADDED = "video_track_added"
    VIDEO_TRACK_REMOVED = "video_track_removed"

    # Data channel events
    DATA_CHANNEL_OPEN = "data_channel_open"
    DATA_CHANNEL_CLOSE = "data_channel_close"
    DATA_CHANNEL_MESSAGE = "data_channel_message"

    # Session events
    SESSION_CREATED = "session_created"
    SESSION_UPDATED = "session_updated"
    SESSION_ENDED = "session_ended"

    # Turn detection (VAD - Voice Activity Detection)
    SPEECH_STARTED = "speech_started"
    SPEECH_ENDED = "speech_ended"
    TURN_DETECTED = "turn_detected"

    # Interruption
    INTERRUPTION_TRIGGERED = "interruption_triggered"

    # Response events (for AI responses)
    RESPONSE_STARTED = "response_started"
    RESPONSE_AUDIO_DELTA = "response_audio_delta"
    RESPONSE_AUDIO_DONE = "response_audio_done"
    RESPONSE_DONE = "response_done"

    # Transcript events
    TRANSCRIPT_DELTA = "transcript_delta"
    TRANSCRIPT_DONE = "transcript_done"

    # Error events
    ERROR = "error"


class WebRTCHelper(RealtimeConnectionMixin):
    """Helper class for creating consistent WebRTC connections and events."""

    def __init__(self):
        self.peer_connection = None
        self.data_channel = None
        self.session_id = None
        self.event_handlers: dict[str, Callable] = {}
        self._audio_track = None
        self._video_track = None
        self._connected = False
        self._ice_candidates = []

    async def connect(self, endpoint: str, api_key: str, config: dict[str, Any] | None = None) -> dict[str, Any]:
        """
        WebRTC 연결 수립

        Args:
            endpoint: WebRTC signaling endpoint URL
            api_key: API 키
            config: 연결 설정 (STUN/TURN 서버, codec 등)

        Returns:
            세션 정보 dict
        """
        try:
            from aiortc import RTCConfiguration, RTCIceServer, RTCPeerConnection, RTCSessionDescription

            logger.info(f"[WebRTCHelper] Establishing connection to {endpoint}")

            self._emit_event(WebRTCEventType.CONNECTION_OPENING.value, {"endpoint": endpoint})

            # STUN/TURN 서버 설정
            ice_servers = []
            if config and "ice_servers" in config:
                for server in config["ice_servers"]:
                    ice_servers.append(
                        RTCIceServer(
                            urls=server.get("urls", []),
                            username=server.get("username"),
                            credential=server.get("credential"),
                        )
                    )
            else:
                # 기본 Google STUN 서버
                ice_servers.append(RTCIceServer(urls=["stun:stun.l.google.com:19302"]))

            rtc_config = RTCConfiguration(iceServers=ice_servers)

            # PeerConnection 생성
            self.peer_connection = RTCPeerConnection(configuration=rtc_config)

            # 이벤트 핸들러 등록
            self._setup_peer_connection_handlers()

            # Data channel 생성 (signaling용)
            self.data_channel = self.peer_connection.createDataChannel("signaling")
            self._setup_data_channel_handlers()

            # Offer 생성 및 전송
            await self._create_and_send_offer(endpoint, api_key)

            self._connected = True

            self._emit_event(
                WebRTCEventType.CONNECTION_ESTABLISHED.value, {"endpoint": endpoint, "session_id": self.session_id}
            )

            return {"status": "connected", "session_id": self.session_id, "endpoint": endpoint}

        except ImportError:
            error_msg = "aiortc library not installed. Install with: pip install aiortc"
            logger.error(f"[WebRTCHelper] {error_msg}")
            self._emit_event(WebRTCEventType.CONNECTION_ERROR.value, {"error": error_msg})
            raise RuntimeError(error_msg)
        except Exception as e:
            logger.error(f"[WebRTCHelper] Connection failed: {e}")
            self._emit_event(WebRTCEventType.CONNECTION_ERROR.value, {"error": str(e)})
            raise

    def _setup_peer_connection_handlers(self) -> None:
        """PeerConnection 이벤트 핸들러 설정"""

        @self.peer_connection.on("track")
        def on_track(track):
            logger.info(f"[WebRTCHelper] Track received: {track.kind}")
            if track.kind == "audio":
                self._audio_track = track
                self._emit_event(WebRTCEventType.AUDIO_TRACK_ADDED.value, {"track_id": track.id})
            elif track.kind == "video":
                self._video_track = track
                self._emit_event(WebRTCEventType.VIDEO_TRACK_ADDED.value, {"track_id": track.id})

        @self.peer_connection.on("connectionstatechange")
        async def on_connection_state_change():
            state = self.peer_connection.connectionState
            logger.info(f"[WebRTCHelper] Connection state: {state}")
            self._emit_event(WebRTCEventType.CONNECTION_STATE_CHANGE.value, {"state": state})

        @self.peer_connection.on("iceconnectionstatechange")
        async def on_ice_connection_state_change():
            state = self.peer_connection.iceConnectionState
            logger.info(f"[WebRTCHelper] ICE connection state: {state}")
            self._emit_event(WebRTCEventType.ICE_CONNECTION_STATE_CHANGE.value, {"state": state})

        @self.peer_connection.on("icegatheringstatechange")
        async def on_ice_gathering_state_change():
            state = self.peer_connection.iceGatheringState
            logger.info(f"[WebRTCHelper] ICE gathering state: {state}")
            self._emit_event(WebRTCEventType.ICE_GATHERING_STATE_CHANGE.value, {"state": state})

    def _setup_data_channel_handlers(self) -> None:
        """Data Channel 이벤트 핸들러 설정"""

        @self.data_channel.on("open")
        def on_open():
            logger.info("[WebRTCHelper] Data channel opened")
            self._emit_event(WebRTCEventType.DATA_CHANNEL_OPEN.value, {})

        @self.data_channel.on("close")
        def on_close():
            logger.info("[WebRTCHelper] Data channel closed")
            self._emit_event(WebRTCEventType.DATA_CHANNEL_CLOSE.value, {})

        @self.data_channel.on("message")
        def on_message(message):
            logger.debug(f"[WebRTCHelper] Data channel message: {message}")
            self._emit_event(WebRTCEventType.DATA_CHANNEL_MESSAGE.value, {"message": message})

    async def _create_and_send_offer(self, endpoint: str, api_key: str) -> None:
        """
        SDP Offer 생성 및 전송 (Signaling)

        Args:
            endpoint: Signaling endpoint
            api_key: API 키
        """
        import aiohttp

        # Offer 생성
        offer = await self.peer_connection.createOffer()
        await self.peer_connection.setLocalDescription(offer)

        # Signaling 서버로 Offer 전송
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}

        payload = {"type": "offer", "sdp": self.peer_connection.localDescription.sdp}

        async with aiohttp.ClientSession() as session:
            async with session.post(endpoint, json=payload, headers=headers) as response:
                answer_data = await response.json()

                # Answer 수신 및 설정
                from aiortc import RTCSessionDescription

                answer = RTCSessionDescription(sdp=answer_data["sdp"], type=answer_data["type"])
                await self.peer_connection.setRemoteDescription(answer)

                if "session_id" in answer_data:
                    self.session_id = answer_data["session_id"]

    async def send_audio(self, audio_chunk: bytes) -> None:
        """
        오디오 청크 전송

        Args:
            audio_chunk: PCM 오디오 데이터
        """
        if not self.peer_connection or not self._connected:
            raise RuntimeError("WebRTC connection not established")

        # Audio track을 통해 전송
        # (실제 구현은 Provider별로 다를 수 있음)

        self._emit_event(WebRTCEventType.AUDIO_CHUNK_SENT.value, {"size": len(audio_chunk)})

    async def receive_audio(self) -> AsyncIterator[bytes]:
        """
        오디오 스트림 수신

        Yields:
            오디오 청크 (bytes)
        """
        if not self._audio_track:
            raise RuntimeError("No audio track available")

        from av import AudioFrame

        while self._connected:
            try:
                # Audio frame 수신
                frame: AudioFrame = await self._audio_track.recv()

                # Frame을 bytes로 변환
                audio_bytes = frame.to_ndarray().tobytes()

                self._emit_event(
                    WebRTCEventType.AUDIO_CHUNK_RECEIVED.value, {"size": len(audio_bytes), "timestamp": frame.pts}
                )

                yield audio_bytes

            except Exception as e:
                logger.error(f"[WebRTCHelper] Audio receive error: {e}")
                break

    async def send_data(self, data: str | bytes) -> None:
        """
        Data channel을 통한 데이터 전송

        Args:
            data: 전송할 데이터 (텍스트 또는 바이너리)
        """
        if not self.data_channel or self.data_channel.readyState != "open":
            raise RuntimeError("Data channel not open")

        self.data_channel.send(data)

    async def interrupt(self) -> None:
        """현재 응답 중단"""
        if not self._connected:
            raise RuntimeError("WebRTC connection not established")

        # Data channel을 통해 중단 신호 전송
        await self.send_data({"type": "interrupt"})

        self._emit_event(WebRTCEventType.INTERRUPTION_TRIGGERED.value, {"timestamp": asyncio.get_event_loop().time()})

    def on(self, event_type: WebRTCEventType | str, handler: Callable) -> None:
        """
        이벤트 핸들러 등록 (SSE Helper와 동일한 패턴)

        Args:
            event_type: 이벤트 타입
            handler: 콜백 함수
        """
        event_name = event_type.value if isinstance(event_type, WebRTCEventType) else event_type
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

        logger.debug(f"[WebRTCHelper] Event: {event_type}")

    async def close(self) -> None:
        """연결 종료"""
        logger.info("[WebRTCHelper] Closing connection")

        if self.data_channel:
            self.data_channel.close()
            self.data_channel = None

        if self.peer_connection:
            await self.peer_connection.close()
            self.peer_connection = None

        self._audio_track = None
        self._video_track = None
        self._connected = False

        self._emit_event(WebRTCEventType.CONNECTION_CLOSED.value, {"session_id": self.session_id})

    @property
    def connection_state(self) -> str | None:
        """현재 연결 상태 반환"""
        if self.peer_connection:
            return self.peer_connection.connectionState
        return None

    # Convenience methods (SSE Helper 스타일)

    @staticmethod
    def session_created(session_id: str, config: dict[str, Any] | None = None) -> dict[str, Any]:
        """세션 생성 이벤트"""
        data = {"session_id": session_id}
        if config:
            data["config"] = config
        return {"type": "session_created", "data": data}

    @staticmethod
    def audio_delta(audio_chunk: bytes, timestamp: float | None = None) -> dict[str, Any]:
        """오디오 델타 이벤트"""
        import base64

        return {"type": "audio_delta", "audio": base64.b64encode(audio_chunk).decode(), "timestamp": timestamp}


# Convenience instance for direct imports (SSE Helper와 동일한 패턴)
webrtc = WebRTCHelper()
