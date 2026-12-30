# kait_os_main/tools/handlers/udp_handler.py
"""
UDP 프로토콜 핸들러
UTCP UDP 도구 실행을 위한 순수한 프로토콜 처리

지원 기능:
- UDP 데이터그램 송수신
- URL 템플릿 렌더링 (${inputs.var} 형식)
- 단방향 전송 모드 (응답 없음)
- 요청-응답 모드 (메시지 전송 후 응답 수신)
- 브로드캐스트 지원
"""

import asyncio
import json
import logging
import socket
from typing import Any

from kait_os_main.tools.handlers.common.template_rendering import render_payload_template, render_text_template

from ..base import BaseHandler, HandlerContext

logger = logging.getLogger(__name__)


class UDPProtocol(asyncio.DatagramProtocol):
    """비동기 UDP 프로토콜 핸들러"""

    def __init__(self):
        self.transport = None
        self.response_future = None
        self.loop = asyncio.get_event_loop()

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        if self.response_future and not self.response_future.done():
            self.response_future.set_result((data, addr))

    def error_received(self, exc):
        if self.response_future and not self.response_future.done():
            self.response_future.set_exception(exc)

    def connection_lost(self, exc):
        if exc and self.response_future and not self.response_future.done():
            self.response_future.set_exception(exc)


class UDPHandler(BaseHandler):
    """UDP 프로토콜 처리 전용 핸들러"""

    # HandlerRegistry 등록 정보
    PROVIDER_TYPES = {"udp"}
    CATEGORY = "simple"

    def __init__(self, timeout_seconds: int = 30):
        self.timeout_seconds = timeout_seconds

    async def execute(
        self,
        provider: dict[str, Any],
        args: dict[str, Any],
        manual: dict[str, Any] | None = None,
        context: HandlerContext | None = None,
    ) -> str:
        """
        UDP 데이터그램을 전송하고 응답을 받음

        Args:
            provider: UTCP provider 설정
                - host: 호스트 주소 (필수)
                - port: 포트 번호 (필수)
                - payload: 전송할 메시지 템플릿 (필수)
                - wait_response: 응답 대기 여부 (기본: True)
                - broadcast: 브로드캐스트 모드 (기본: False)
                - local_port: 로컬 바인딩 포트 (선택)
            args: 도구 인수
            manual: 전체 UTCP 매뉴얼 (선택적)
            context: 실행 컨텍스트 (HandlerRegistry 호출 시 제공)

        Returns:
            UDP 응답 또는 에러 메시지
        """
        host = provider.get("host")
        port = provider.get("port")

        if not host or not port:
            return "[UDP] Missing required fields: host, port"

        # 호스트/포트 템플릿 렌더링
        host = render_text_template(str(host), args)
        port = int(render_text_template(str(port), args))

        wait_response = provider.get("wait_response", True)
        broadcast = provider.get("broadcast", False)
        local_port = provider.get("local_port", 0)

        # 메시지 준비
        payload_template = provider.get("payload")
        if not payload_template and not provider.get("receive_only", False):
            return "[UDP] Missing payload for send operation"

        message = None
        if payload_template:
            if isinstance(payload_template, dict):
                message = json.dumps(render_payload_template(payload_template, args)).encode()
            else:
                message = render_text_template(str(payload_template), args).encode()

        logger.info(f"[UDP] {'Broadcast to' if broadcast else 'Sending to'} {host}:{port}")

        try:
            loop = asyncio.get_event_loop()

            # UDP 소켓 생성
            transport, protocol = await loop.create_datagram_endpoint(
                lambda: UDPProtocol(),
                local_addr=("0.0.0.0", local_port),
                family=socket.AF_INET,
                allow_broadcast=broadcast,
            )

            try:
                # 브로드캐스트 설정
                if broadcast:
                    sock = transport.get_extra_info("socket")
                    if sock:
                        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)

                # 메시지 전송
                if message:
                    logger.debug("[UDP] Sending payload (%s bytes)", len(message))
                    transport.sendto(message, (host, port))

                # 응답 대기
                if wait_response:
                    protocol.response_future = loop.create_future()

                    try:
                        data, addr = await asyncio.wait_for(protocol.response_future, timeout=self.timeout_seconds)

                        decoded_response = data.decode("utf-8", errors="replace").strip()
                        logger.info(f"[UDP] Received from {addr}: {len(decoded_response)} bytes")

                        # JSON 파싱 시도
                        try:
                            parsed = json.loads(decoded_response)
                            return json.dumps(parsed, ensure_ascii=False, indent=2)
                        except json.JSONDecodeError:
                            return decoded_response

                    except TimeoutError:
                        logger.warning(f"[UDP] No response within {self.timeout_seconds} seconds")
                        return "[UDP] Timeout waiting for response"
                else:
                    # 응답 대기 없이 전송만
                    return json.dumps(
                        {
                            "status": "sent",
                            "message": "UDP datagram sent successfully",
                            "target": f"{host}:{port}",
                            "bytes_sent": len(message) if message else 0,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )

            finally:
                transport.close()

        except Exception as e:
            logger.error(f"[UDP] Execution failed: {e}", exc_info=True)
            return f"[UDP] Execution error: {str(e)}"
