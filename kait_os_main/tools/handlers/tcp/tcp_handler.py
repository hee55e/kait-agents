# kait_os_main/tools/handlers/tcp_handler.py
"""
TCP 프로토콜 핸들러
UTCP TCP 도구 실행을 위한 순수한 프로토콜 처리

지원 기능:
- TCP 소켓 연결 및 데이터 송수신
- URL 템플릿 렌더링 (${inputs.var} 형식)
- 연결 전용 모드 (메시지 없이 응답 수신)
- 요청-응답 모드 (메시지 전송 후 응답 수신)
- TLS/SSL 지원
"""

import asyncio
import json
import logging
import ssl
from typing import Any

from kait_os_main.tools.handlers.common.template_rendering import render_payload_template, render_text_template

from ..base import BaseHandler, HandlerContext

logger = logging.getLogger(__name__)


class TCPHandler(BaseHandler):
    """TCP 프로토콜 처리 전용 핸들러"""

    # HandlerRegistry 등록 정보
    PROVIDER_TYPES = {"tcp"}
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
        TCP 연결을 통해 메시지를 전송하고 응답을 받음

        Args:
            provider: UTCP provider 설정
                - host: 호스트 주소 (필수)
                - port: 포트 번호 (필수)
                - use_ssl: SSL/TLS 사용 여부 (기본: False)
                - payload: 전송할 메시지 템플릿 (선택)
                - delimiter: 응답 구분자 (기본: '\n')
                - read_bytes: 읽을 바이트 수 (기본: 4096)
            args: 도구 인수
            manual: 전체 UTCP 매뉴얼 (선택적)

        Returns:
            TCP 응답 또는 에러 메시지
        """
        host = provider.get("host")
        port = provider.get("port")

        if not host or not port:
            return "[TCP] Missing required fields: host, port"

        # 호스트/포트 템플릿 렌더링
        host = render_text_template(str(host), args)
        port = int(render_text_template(str(port), args))

        use_ssl = provider.get("use_ssl", False)
        delimiter = provider.get("delimiter", "\n")
        read_bytes = provider.get("read_bytes", 4096)

        # 메시지 준비
        payload_template = provider.get("payload")
        message = None
        if payload_template:
            if isinstance(payload_template, dict):
                message = json.dumps(render_payload_template(payload_template, args))
            else:
                message = render_text_template(str(payload_template), args)

        logger.info(f"[TCP] Connecting to {host}:{port} (SSL: {use_ssl})")

        try:
            # SSL 컨텍스트 준비
            ssl_context = None
            if use_ssl:
                ssl_context = ssl.create_default_context()
                # 자체 서명 인증서 허용 옵션
                if provider.get("allow_self_signed", False):
                    ssl_context.check_hostname = False
                    ssl_context.verify_mode = ssl.CERT_NONE

            # TCP 연결
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(host, port, ssl=ssl_context), timeout=self.timeout_seconds
            )

            try:
                # 메시지 전송 (있는 경우)
                if message is not None:
                    logger.debug("[TCP] Sending payload (%s bytes)", len(message.encode("utf-8")))
                    writer.write((message + delimiter).encode())
                    await writer.drain()

                # 응답 수신
                response = await asyncio.wait_for(reader.read(read_bytes), timeout=self.timeout_seconds)

                decoded_response = response.decode("utf-8", errors="replace").strip()
                logger.info(f"[TCP] Received response ({len(decoded_response)} bytes)")

                # JSON 파싱 시도
                try:
                    parsed = json.loads(decoded_response)
                    return json.dumps(parsed, ensure_ascii=False, indent=2)
                except json.JSONDecodeError:
                    return decoded_response

            finally:
                writer.close()
                await writer.wait_closed()

        except TimeoutError:
            logger.error(f"[TCP] Timeout after {self.timeout_seconds} seconds")
            return f"[TCP] Timeout after {self.timeout_seconds} seconds"
        except ConnectionRefusedError:
            logger.error(f"[TCP] Connection refused to {host}:{port}")
            return f"[TCP] Connection refused to {host}:{port}"
        except Exception as e:
            logger.error(f"[TCP] Execution failed: {e}", exc_info=True)
            return f"[TCP] Execution error: {str(e)}"
