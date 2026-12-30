# kait_os_main/tools/handlers/sse_handler.py
"""
Server-Sent Events (SSE) 프로토콜 핸들러

UTCP SSE Provider를 위한 순수 SSE 스트림 처리.
MCP SSE와 다름 - 이것은 범용 SSE 엔드포인트용.

지원 기능:
- 실시간 스트리밍 데이터 수신
- 이벤트 타입 필터링
- 최대 이벤트 수 제한 (무한 스트림 대응)
- URL 템플릿 렌더링 (${inputs.var})
"""

import json
import logging
from typing import Any

import httpx

from kait_os_main.config.loaders.env_integration import env_resolver
from kait_os_main.tools.processing.schema_utils import get_input_schema
from kait_os_main.tools.handlers.common.template_rendering import render_text_template

from ..base import BaseHandler, HandlerContext

logger = logging.getLogger(__name__)


class SSEHandler(BaseHandler):
    """
    Server-Sent Events 프로토콜 처리 전용 핸들러

    특징:
    - 실시간 스트리밍 데이터 수신
    - 이벤트 타입 필터링
    - max_events로 무한 스트림 제어
    - 단방향 통신 (서버 → 클라이언트)
    """

    # HandlerRegistry 등록 정보
    PROVIDER_TYPES = {"sse"}
    CATEGORY = "simple"  # 상태 없음, 싱글톤 가능

    def __init__(self, timeout_seconds: int = 60):
        """
        Args:
            timeout_seconds: SSE 연결 타임아웃 (기본 60초)
        """
        self.timeout_seconds = timeout_seconds

    async def execute(
        self,
        provider: dict[str, Any],
        args: dict[str, Any],
        manual: dict[str, Any] | None = None,
        context: HandlerContext | None = None,
    ) -> str:
        """
        SSE 스트림 연결 및 이벤트 수신

        Args:
            provider: UTCP tool_provider 정의
            args: 도구 인자 (쿼리 파라미터로 전달됨)
            manual: 전체 UTCP 매뉴얼 (선택적)
            context: 실행 컨텍스트 (HandlerRegistry 호출 시 제공)

        Returns:
            수신된 이벤트들을 JSON 배열로 반환
        """
        url = provider.get("url")
        if not url:
            return "[SSE] Missing URL in provider"

        # URL 템플릿 렌더링
        url = render_text_template(url, args)

        # SSE 설정 추출
        event_type = provider.get("event_type")  # 특정 이벤트만 필터링 (None이면 전체)
        max_events = args.get("max_events") or provider.get("max_events", 10)  # 기본 10개

        # 헤더 준비
        headers = await self._prepare_headers(provider.get("headers", {}), provider.get("auth", {}), args)

        # 쿼리 파라미터 준비 (내부 파라미터 제외)
        params = self._prepare_params(args, manual)

        try:
            events = await self._connect_and_listen(
                url=url,
                headers=headers,
                params=params,
                event_type=event_type,
                max_events=int(max_events),
                timeout=self.timeout_seconds,
            )

            # 이벤트 배열을 JSON으로 반환
            return json.dumps({"events": events, "count": len(events)}, ensure_ascii=False, indent=2)

        except TimeoutError:
            logger.warning(f"[SSE] Connection timeout after {self.timeout_seconds}s")
            return f"[SSE] Connection timeout after {self.timeout_seconds} seconds"
        except Exception as e:
            logger.error(f"[SSE] Execution failed: {e}", exc_info=True)
            return f"[SSE] Execution error: {str(e)}"

    async def _connect_and_listen(
        self,
        url: str,
        headers: dict[str, str],
        params: dict[str, Any],
        event_type: str | None,
        max_events: int,
        timeout: int,
    ) -> list[dict[str, Any]]:
        """
        SSE 스트림 연결 및 이벤트 수신

        Args:
            url: SSE 엔드포인트 URL
            headers: HTTP 헤더
            params: 쿼리 파라미터
            event_type: 필터링할 이벤트 타입 (None이면 전체)
            max_events: 최대 수신할 이벤트 수
            timeout: 타임아웃 (초)

        Returns:
            수신된 이벤트 리스트
        """
        events = []
        last_event_id = None

        # SSE 표준 헤더 추가
        headers["Accept"] = "text/event-stream"
        headers["Cache-Control"] = "no-cache"

        logger.info(f"[SSE] Connecting to {url} (event_type={event_type}, max_events={max_events})")

        async with httpx.AsyncClient(timeout=timeout) as client:
            # Last-Event-ID 지원 (재연결용)
            if last_event_id:
                headers["Last-Event-ID"] = last_event_id

            async with client.stream("GET", url, headers=headers, params=params) as response:
                if response.status_code >= 400:
                    raise Exception(f"HTTP {response.status_code}: {response.text[:200]}")

                # SSE 이벤트 파싱
                current_event = {
                    "event": "message",  # 기본 이벤트 타입
                    "data": "",
                    "id": None,
                }

                async for line in response.aiter_lines():
                    line = line.strip()

                    # 빈 라인 = 이벤트 종료
                    if not line:
                        if current_event["data"]:
                            # 이벤트 타입 필터링
                            if event_type is None or current_event["event"] == event_type:
                                events.append(self._parse_event(current_event))
                                last_event_id = current_event["id"]

                                # max_events 도달 시 종료
                                if len(events) >= max_events:
                                    logger.info(f"[SSE] Reached max_events ({max_events}), closing connection")
                                    return events

                        # 이벤트 초기화
                        current_event = {"event": "message", "data": "", "id": None}
                        continue

                    # 주석 라인 무시
                    if line.startswith(":"):
                        continue

                    # 필드 파싱
                    if ":" in line:
                        field, _, value = line.partition(":")
                        value = value.lstrip()  # 첫 공백 제거 (SSE 스펙)

                        if field == "event":
                            current_event["event"] = value
                        elif field == "data":
                            if current_event["data"]:
                                current_event["data"] += "\n"
                            current_event["data"] += value
                        elif field == "id":
                            current_event["id"] = value
                        elif field == "retry":
                            # 재연결 타임아웃 설정 (선택적 처리)
                            try:
                                retry_timeout = int(value) / 1000  # ms -> seconds
                                logger.debug(f"[SSE] Server requested retry timeout: {retry_timeout}s")
                            except ValueError:
                                pass

        logger.info(f"[SSE] Received {len(events)} events")
        return events

    def _parse_event(self, event: dict[str, Any]) -> dict[str, Any]:
        """
        SSE 이벤트 데이터 파싱

        Args:
            event: 원시 이벤트 (event, data, id)

        Returns:
            파싱된 이벤트 (JSON 또는 텍스트)
        """
        data = event["data"]

        # JSON 파싱 시도
        try:
            parsed_data = json.loads(data)
            return {"event": event["event"], "id": event["id"], "data": parsed_data}
        except json.JSONDecodeError:
            # JSON이 아니면 텍스트로 반환
            return {"event": event["event"], "id": event["id"], "data": data}

    async def _prepare_headers(
        self, raw_headers: dict[str, str], auth_config: dict[str, Any], args: dict[str, Any]
    ) -> dict[str, str]:
        """
        HTTP 헤더 준비 (환경변수 치환 + 인증)

        Args:
            raw_headers: provider.headers
            auth_config: provider.auth
            args: 도구 인자 (header_fields용)

        Returns:
            준비된 헤더
        """
        headers = {}

        # 정적 헤더 처리
        for k, v in raw_headers.items():
            if isinstance(v, str) and v.startswith("${") and v.endswith("}"):
                var_name = v[2:-1]
                resolved_value = await env_resolver.get(key=var_name)
                if resolved_value:
                    headers[k] = str(resolved_value)
                else:
                    logger.warning(f"[SSE] Header variable not found: {var_name}")
            else:
                headers[k] = v

        # 인증 처리
        if auth_config:
            auth_type = auth_config.get("auth_type")

            if auth_type == "api_key":
                api_key = auth_config.get("api_key", "")
                if api_key.startswith("$"):
                    api_key = await env_resolver.get(key=api_key[1:]) or api_key

                var_name = auth_config.get("var_name", "X-API-Key")
                headers[var_name] = api_key

            elif auth_type == "bearer":
                token = auth_config.get("token", "")
                if token.startswith("$"):
                    token = await env_resolver.get(key=token[1:]) or token
                headers["Authorization"] = f"Bearer {token}"

            elif auth_type == "basic":
                import base64

                username = auth_config.get("username", "")
                password = auth_config.get("password", "")
                credentials = f"{username}:{password}"
                encoded = base64.b64encode(credentials.encode()).decode()
                headers["Authorization"] = f"Basic {encoded}"

        return headers

    def _prepare_params(self, args: dict[str, Any], manual: dict[str, Any] | None) -> dict[str, Any]:
        """
        쿼리 파라미터 준비

        Args:
            args: 도구 인자
            manual: UTCP 매뉴얼 (스키마 검증용)

        Returns:
            쿼리 파라미터
        """
        params = dict(args) if args else {}

        # 스키마 기반 필터링 (선택적)
        schema = get_input_schema(manual)
        if schema and "properties" in schema:
            allowed = set(schema["properties"].keys())
            params = {k: v for k, v in params.items() if k in allowed}

        return params
