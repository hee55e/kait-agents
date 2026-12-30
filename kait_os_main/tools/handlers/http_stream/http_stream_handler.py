# kait_os_main/tools/handlers/http_stream_handler.py
"""
HTTP Stream (Chunked Transfer Encoding) 프로토콜 핸들러

HTTP Chunked Transfer Encoding을 통한 스트리밍 데이터 수신.
LLM 스트리밍 응답, 대용량 파일 다운로드 등에 사용.

참조:
- UTCP 스펙: docs/UTCP/Provider Types/HTTP Stream Provider (WIP).md
- 구현 가이드: docs/UTCP_HANDLER_IMPLEMENTATION_GUIDE.md
"""

import json
import logging
from typing import Any

import httpx

from kait_os_main.config.loaders.env_integration import env_resolver
from kait_os_main.tools.processing.schema_utils import get_input_schema

from ..base import BaseHandler, HandlerContext

logger = logging.getLogger(__name__)


class HTTPStreamHandler(BaseHandler):
    """
    HTTP Stream 프로토콜 처리 전용 핸들러

    특징:
    - Chunked Transfer Encoding 지원
    - 대용량 데이터 스트리밍 수신
    - 점진적 데이터 처리
    - HTTP 표준 기반 (프록시/방화벽 친화적)
    """

    # HandlerRegistry 등록 정보
    PROVIDER_TYPES = {"http_stream"}
    CATEGORY = "simple"

    def __init__(self, timeout_seconds: int = 60):
        """
        Args:
            timeout_seconds: HTTP 스트림 타임아웃 (기본 60초, 장시간 스트리밍용)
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
        HTTP 스트림 연결 및 청크 수신

        Args:
            provider: UTCP tool_provider 정의
            args: 도구 인자
            manual: 전체 UTCP 매뉴얼 (선택적)

        Returns:
            모든 청크를 합친 전체 응답
        """
        method = provider.get("http_method", "GET").upper()
        url = provider.get("url")

        if not url:
            return "[HTTP Stream] Missing URL in provider"

        # 헤더 준비
        headers = await self._prepare_headers(
            provider.get("headers", {}), provider.get("auth", {}), args, provider.get("header_fields", [])
        )

        # Content-Type 설정
        content_type = provider.get("content_type", "application/octet-stream")
        headers["Content-Type"] = content_type

        # 청크 크기 설정 (바이트)
        chunk_size = provider.get("chunk_size", 4096)

        try:
            # HTTP 메서드별 처리
            if method in {"GET", "DELETE"}:
                # 쿼리 파라미터로 전달
                params = self._prepare_params(args, manual)
                return await self._stream_request(
                    method=method, url=url, headers=headers, params=params, chunk_size=chunk_size
                )
            else:  # POST, PUT, PATCH
                # 요청 본문으로 전달
                body = self._prepare_body(args, provider, manual)
                return await self._stream_request(
                    method=method, url=url, headers=headers, body=body, chunk_size=chunk_size
                )

        except Exception as e:
            logger.error(f"[HTTP Stream] Execution failed: {e}", exc_info=True)
            return f"[HTTP Stream] Execution error: {str(e)}"

    async def _stream_request(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
        chunk_size: int = 4096,
    ) -> str:
        """
        HTTP 스트림 요청 실행 및 청크 수신

        Args:
            method: HTTP 메서드
            url: 요청 URL
            headers: HTTP 헤더
            params: 쿼리 파라미터 (GET용)
            body: 요청 본문 (POST용)
            chunk_size: 청크 크기 (바이트)

        Returns:
            전체 응답 텍스트
        """
        logger.info(f"[HTTP Stream] {method} {url} (chunk_size={chunk_size})")

        chunks = []
        total_bytes = 0

        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            # 스트림 모드로 요청
            async with client.stream(
                method=method, url=url, headers=headers, params=params, json=body if body else None
            ) as response:
                # 에러 응답 처리
                if response.status_code >= 400:
                    error_text = await response.aread()
                    return f"[HTTP Stream Error {response.status_code}] {error_text.decode()[:500]}"

                # 청크 단위로 수신
                async for chunk in response.aiter_bytes(chunk_size):
                    chunks.append(chunk)
                    total_bytes += len(chunk)
                    logger.debug(f"[HTTP Stream] Received chunk: {len(chunk)} bytes (total: {total_bytes})")

        # 모든 청크 결합
        full_response = b"".join(chunks).decode("utf-8", errors="replace")
        logger.info(f"[HTTP Stream] Completed: {total_bytes} bytes total")

        # JSON 응답 시도
        try:
            json_response = json.loads(full_response)
            return json.dumps(json_response, ensure_ascii=False, indent=2)
        except json.JSONDecodeError:
            # JSON이 아니면 텍스트로 반환
            return full_response

    async def _prepare_headers(
        self, raw_headers: dict[str, str], auth_config: dict[str, Any], args: dict[str, Any], header_fields: list
    ) -> dict[str, str]:
        """
        HTTP 헤더 준비 (환경변수 치환 + 인증 + 동적 헤더)

        Args:
            raw_headers: provider.headers
            auth_config: provider.auth
            args: 도구 인자
            header_fields: args에서 헤더로 보낼 필드 목록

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
                    logger.warning(f"[HTTP Stream] Header variable not found: {var_name}")
            else:
                headers[k] = v

        # header_fields 처리 (args의 특정 필드를 헤더로 전송)
        for field in header_fields:
            if field in args:
                # 필드명을 헤더명으로 변환 (예: stream_format -> X-Stream-Format)
                header_name = "X-" + field.replace("_", "-").title()
                headers[header_name] = str(args[field])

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
        쿼리 파라미터 준비 (GET/DELETE용)

        Args:
            args: 도구 인자
            manual: UTCP 매뉴얼 (스키마 검증용)

        Returns:
            쿼리 파라미터
        """
        params = dict(args) if args else {}

        # 스키마 기반 필터링
        schema = get_input_schema(manual)
        if schema and "properties" in schema:
            allowed = set(schema["properties"].keys())
            params = {k: v for k, v in params.items() if k in allowed}

        return params

    def _prepare_body(
        self, args: dict[str, Any], provider: dict[str, Any], manual: dict[str, Any] | None
    ) -> dict[str, Any]:
        """
        요청 본문 준비 (POST/PUT/PATCH용)

        Args:
            args: 도구 인자
            provider: provider 설정
            manual: UTCP 매뉴얼

        Returns:
            요청 본문 (JSON)
        """
        # body_field 지정 시: 단일 필드만 전송
        body_field = provider.get("body_field")
        if body_field and body_field in args:
            return {body_field: args[body_field]}

        # 기본: 전체 args 전송
        body = dict(args) if args else {}

        # provider.payload와 병합 (정적 페이로드)
        const_payload = provider.get("payload")
        if const_payload and isinstance(const_payload, dict):
            body.update(const_payload)

        return body
