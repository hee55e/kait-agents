# kait_os_main/tools/handlers/webrtc_handler.py
"""
WebRTC 프로토콜 핸들러
UTCP WebRTC 도구 실행을 위한 순수한 프로토콜 처리

지원 기능:
- WebRTC DataChannel을 통한 데이터 송수신
- 시그널링 서버 연동 (WebSocket 기반)
- STUN/TURN 서버 구성
- Offer/Answer SDP 교환

의존성:
- aiortc: pip install aiortc

참조:
- UTCP 스펙: WebRTC Provider
- aiortc: https://github.com/aiortc/aiortc
"""

import asyncio
import json
import logging
from typing import Any

from kait_os_main.tools.handlers.common.template_rendering import render_payload_template, render_text_template

from ..base import BaseHandler

logger = logging.getLogger(__name__)


def _payload_byte_length(payload: object) -> int:
    if isinstance(payload, bytes):
        return len(payload)
    return len(str(payload).encode("utf-8"))


class WebRTCHandler(BaseHandler):
    """
    WebRTC 프로토콜 처리 전용 핸들러

    특징:
    - P2P 실시간 통신
    - DataChannel을 통한 데이터 전송
    - 시그널링 서버 통합

    제약사항:
    - aiortc 라이브러리 필요
    - 시그널링 서버 필요 (또는 수동 SDP 교환)
    """

    # HandlerRegistry 등록 정보
    PROVIDER_TYPES = {"webrtc"}
    CATEGORY = "simple"

    def __init__(self, timeout_seconds: int = 30):
        """
        Args:
            timeout_seconds: 연결 및 응답 타임아웃
        """
        self.timeout_seconds = timeout_seconds
        self._aiortc_available = self._check_aiortc_availability()

    def _check_aiortc_availability(self) -> bool:
        """
        aiortc 라이브러리 설치 여부 확인

        Returns:
            aiortc 사용 가능 여부
        """
        try:
            import aiortc  # noqa: F401 - importing proves the optional runtime can actually load

            return True
        except ImportError:
            logger.warning("[WebRTC] aiortc not installed. Install with: pip install aiortc")
            return False

    async def execute(
        self, provider: dict[str, Any], args: dict[str, Any], manual: dict[str, Any] | None = None
    ) -> Any:
        """
        WebRTC DataChannel을 통해 메시지를 전송하고 응답을 받음

        Args:
            provider: UTCP tool_provider 정의
                - signaling_url: 시그널링 서버 WebSocket URL (필수)
                - ice_servers: STUN/TURN 서버 목록 (선택)
                - channel_name: DataChannel 이름 (기본: "data")
                - payload: 전송할 메시지 템플릿 (선택)
                - role: "offer" 또는 "answer" (기본: "offer")
            args: 도구 인자
            manual: 전체 UTCP 매뉴얼 (선택적)

        Returns:
            WebRTC 응답 (구조화 payload)
        """
        signaling_url = provider.get("signaling_url")
        if not signaling_url:
            return {"success": False, "error": "[WebRTC] Missing required field: signaling_url"}

        if not self._aiortc_available:
            return {"success": False, "error": "[WebRTC] Error: aiortc library not installed. Run: pip install aiortc"}

        # URL 템플릿 렌더링
        signaling_url = render_text_template(signaling_url, args)

        # ICE 서버 설정
        ice_servers = provider.get("ice_servers", [{"urls": ["stun:stun.l.google.com:19302"]}])

        channel_name = provider.get("channel_name", "data")
        role = provider.get("role", "offer")

        # 메시지 준비
        payload_template = provider.get("payload")
        message = None
        if payload_template:
            if isinstance(payload_template, dict):
                message = json.dumps(render_payload_template(payload_template, args))
            else:
                message = render_text_template(str(payload_template), args)

        logger.info("[WebRTC] Connecting via signaling endpoint")

        try:
            result = await self._establish_webrtc_connection(
                signaling_url=signaling_url,
                ice_servers=ice_servers,
                channel_name=channel_name,
                role=role,
                message=message,
            )

            return result

        except Exception as e:
            logger.error(f"[WebRTC] Execution failed: {e}", exc_info=True)
            return {"success": False, "error": f"[WebRTC] Execution error: {str(e)}"}

    async def _establish_webrtc_connection(
        self, signaling_url: str, ice_servers: list[dict[str, Any]], channel_name: str, role: str, message: str | None
    ) -> dict[str, Any]:
        """
        WebRTC 연결 수립 및 데이터 교환

        Args:
            signaling_url: 시그널링 서버 URL
            ice_servers: ICE 서버 설정
            channel_name: DataChannel 이름
            role: offer 또는 answer
            message: 전송할 메시지

        Returns:
            응답 데이터
        """
        import websockets
        from aiortc import RTCConfiguration, RTCIceServer, RTCPeerConnection, RTCSessionDescription

        # ICE 서버 구성
        rtc_ice_servers = []
        for server in ice_servers:
            urls = server.get("urls", [])
            if isinstance(urls, str):
                urls = [urls]
            rtc_ice_servers.append(
                RTCIceServer(urls=urls, username=server.get("username"), credential=server.get("credential"))
            )

        config = RTCConfiguration(iceServers=rtc_ice_servers)
        pc = RTCPeerConnection(configuration=config)

        response_data = {"status": "connected", "messages": []}
        response_event = asyncio.Event()
        data_channel = None

        @pc.on("datachannel")
        def on_datachannel(channel):
            nonlocal data_channel
            data_channel = channel
            logger.info(f"[WebRTC] DataChannel '{channel.label}' received")

            @channel.on("message")
            def on_message(msg):
                logger.info("[WebRTC] Received payload (%s bytes)", _payload_byte_length(msg))
                response_data["messages"].append(msg)
                response_event.set()

        @pc.on("connectionstatechange")
        async def on_connectionstatechange():
            logger.info(f"[WebRTC] Connection state: {pc.connectionState}")
            if pc.connectionState == "failed":
                response_data["status"] = "failed"
                response_event.set()

        try:
            async with websockets.connect(signaling_url) as ws:
                if role == "offer":
                    # DataChannel 생성 (Offer 역할)
                    data_channel = pc.createDataChannel(channel_name)

                    @data_channel.on("open")
                    def on_open():
                        logger.info(f"[WebRTC] DataChannel '{channel_name}' opened")
                        if message:
                            data_channel.send(message)
                            logger.debug("[WebRTC] Sent payload (%s bytes)", _payload_byte_length(message))

                    @data_channel.on("message")
                    def on_message(msg):
                        logger.info("[WebRTC] Received payload (%s bytes)", _payload_byte_length(msg))
                        response_data["messages"].append(msg)
                        response_event.set()

                    # Offer 생성 및 전송
                    offer = await pc.createOffer()
                    await pc.setLocalDescription(offer)

                    await ws.send(json.dumps({"type": "offer", "sdp": pc.localDescription.sdp}))

                    # Answer 대기
                    answer_msg = await asyncio.wait_for(ws.recv(), timeout=self.timeout_seconds)
                    answer_data = json.loads(answer_msg)

                    if answer_data.get("type") == "answer":
                        answer = RTCSessionDescription(sdp=answer_data["sdp"], type="answer")
                        await pc.setRemoteDescription(answer)

                else:  # role == "answer"
                    # Offer 대기
                    offer_msg = await asyncio.wait_for(ws.recv(), timeout=self.timeout_seconds)
                    offer_data = json.loads(offer_msg)

                    if offer_data.get("type") == "offer":
                        offer = RTCSessionDescription(sdp=offer_data["sdp"], type="offer")
                        await pc.setRemoteDescription(offer)

                        # Answer 생성 및 전송
                        answer = await pc.createAnswer()
                        await pc.setLocalDescription(answer)

                        await ws.send(json.dumps({"type": "answer", "sdp": pc.localDescription.sdp}))

                # ICE candidate 교환 (간소화: trickle ICE 없이)
                # 실제 환경에서는 ICE candidate 교환 로직 필요

                # 응답 대기
                try:
                    await asyncio.wait_for(response_event.wait(), timeout=self.timeout_seconds)
                except TimeoutError:
                    if message:
                        response_data["status"] = "sent_no_response"
                    else:
                        response_data["status"] = "timeout"

        finally:
            await pc.close()

        return response_data
