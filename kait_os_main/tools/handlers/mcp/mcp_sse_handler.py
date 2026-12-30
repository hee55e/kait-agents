"""
MCP Streamable HTTP Handler

Smithery.ai와 같은 Streamable HTTP 기반 MCP 서버와 통신하기 위한 핸들러.
MCP Streamable HTTP 사양 (2025-03-26+)을 따릅니다.

Architecture:
- 단일 엔드포인트 (POST) 사용
- 요청: JSON-RPC 2.0 (Content-Type: application/json)
- 응답: SSE 스트림 (Content-Type: text/event-stream) 또는 단일 JSON
"""

import asyncio
import json
import logging
from typing import Any
from uuid import uuid4

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.config.core.mcp import MCPConfig
from kait_os_main.config.loaders.env_integration import resolve_env_in_string
from kait_os_main.core.mcp import MCPTimeout
from kait_os_main.core.mcp.remote_http import (
    admit_remote_mcp_url,
    create_remote_mcp_http_client,
    send_remote_mcp_request,
)
from kait_os_main.utils.logger import (
    summarize_http_error_response,
    summarize_provider_error_payload,
    summarize_tool_args,
    summarize_url_for_log,
)

logger = logging.getLogger(__name__)


class MCPStreamableHTTPClient:
    """MCP Streamable HTTP 클라이언트"""

    def __init__(
        self, mcp_endpoint: str, headers: dict[str, str] | None = None, query_params: dict[str, str] | None = None
    ):
        """
        Args:
            mcp_endpoint: MCP 엔드포인트 (예: https://mcp.exa.ai/mcp)
            headers: 인증 헤더 등
            query_params: URL 쿼리 파라미터 (api_key, profile 등)
        """
        # MCP Streamable HTTP: /sse는 SSE 구독용, /mcp는 JSON-RPC용
        # 일부 서버(Exa 등)는 /sse URL을 제공하지만 JSON-RPC는 /mcp에서 처리
        endpoint = mcp_endpoint.rstrip("/")
        if endpoint.endswith("/sse"):
            endpoint = endpoint[:-4] + "/mcp"
            logger.info("[MCP SSE] Converted /sse endpoint to /mcp: %s", summarize_url_for_log(endpoint))
        self.mcp_endpoint = endpoint
        self.headers = headers or {}
        self.query_params = query_params or {}
        self.session_id: str | None = None
        self.protocol_version: str | None = None
        self.last_error: Exception | None = None
        self._client: httpx.AsyncClient | None = None

    async def _admit_endpoint(self) -> None:
        await admit_remote_mcp_url(self.mcp_endpoint)

    def _create_http_client(self) -> httpx.AsyncClient:
        return create_remote_mcp_http_client(timeout=MCPConfig.HTTP_TIMEOUT)

    async def _send_http_request(self, request: httpx.Request, *, stream: bool = False) -> httpx.Response:
        return await send_remote_mcp_request(self._client, request, stream=stream)

    def _validate_jsonrpc_response(self, response_data: Any, request_id: str) -> None:
        """Reject notifications, unrelated IDs and incomplete/ambiguous envelopes."""
        if (not isinstance(response_data, dict) or response_data.get("jsonrpc") != "2.0"
                or response_data.get("id") != request_id
                or ("result" in response_data) == ("error" in response_data)):
            raise RuntimeError("Invalid or uncorrelated MCP JSON-RPC response")
        if "error" in response_data and not isinstance(response_data["error"], dict):
            raise RuntimeError("Invalid MCP JSON-RPC error envelope")

    async def connect(self) -> bool:
        """
        클라이언트를 초기화하고 initialize 요청을 전송합니다.

        Returns:
            성공 여부
        """
        try:
            await self.disconnect()
            self.last_error = None
            await self._admit_endpoint()
            self._client = self._create_http_client()

            # initialize 요청 - MCPConfig에서 파라미터 로드
            result = await self._send_request("initialize", MCPConfig.get_init_params())

            self.initialize_result = result
            if result and "capabilities" in result:
                self.protocol_version = result.get("protocolVersion") or MCPConfig.PROTOCOL_VERSION
                if self.protocol_version not in MCPConfig.SUPPORTED_VERSIONS:
                    raise RuntimeError("Unsupported MCP protocol version")
                # MCP 스펙: initialized notification 전송 (응답 불필요)
                await self._send_notification("notifications/initialized", {})
                logger.info("MCP Streamable HTTP session initialized successfully")
                return True
            else:
                logger.error("MCP initialization failed: invalid response")
                await self.disconnect()
                return False

        except Exception as e:
            self.last_error = e.__cause__ if isinstance(e.__cause__, httpx.HTTPStatusError) else e
            logger.error("Failed to connect to MCP server: error_type=%s", type(e).__name__)
            await self.disconnect()
            return False

    async def _send_notification(self, method: str, params: dict[str, Any]) -> None:
        """
        JSON-RPC notification 전송 (응답 없음, id 없음)

        Args:
            method: JSON-RPC 메서드
            params: 메서드 파라미터
        """
        if not self._client:
            raise RuntimeError("Client not connected")

        payload = {"jsonrpc": "2.0", "method": method, "params": params}

        logger.info(
            "[MCP SSE] Sending notification: endpoint=%s method=%s",
            summarize_url_for_log(self.mcp_endpoint),
            method,
        )

        try:
            headers = {
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
                **self.headers,
            }
            if self.protocol_version:
                headers["MCP-Protocol-Version"] = self.protocol_version
            if self.session_id:
                headers["MCP-Session-Id"] = self.session_id

            request = self._client.build_request(
                "POST",
                self.mcp_endpoint,
                json=payload,
                params=self.query_params,
                headers=headers,
            )
            response = await self._send_http_request(request)
            try:
                response.raise_for_status()
            finally:
                await response.aclose()

        except Exception as e:
            raise RuntimeError("MCP initialized notification failed") from e

    async def _send_request(self, method: str, params: dict[str, Any]) -> Any:
        """
        Streamable HTTP POST 요청을 전송하고 응답을 받습니다.

        Args:
            method: JSON-RPC 메서드 (예: "tools/list")
            params: 메서드 파라미터

        Returns:
            응답 result 부분
        """
        if not self._client:
            raise RuntimeError("Client not connected")

        request_id = str(uuid4())
        payload = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}

        logger.debug(
            "[MCP SSE] Sending request: endpoint=%s method=%s params=%s",
            summarize_url_for_log(self.mcp_endpoint),
            method,
            summarize_tool_args(params),
        )

        try:
            # POST 요청 전송 (Accept: text/event-stream으로 SSE 응답 요청)
            headers = {
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
                **self.headers,
            }
            if self.protocol_version:
                headers["MCP-Protocol-Version"] = self.protocol_version
            if self.session_id:
                headers["MCP-Session-Id"] = self.session_id

            request = self._client.build_request(
                "POST",
                self.mcp_endpoint,
                json=payload,
                params=self.query_params,
                headers=headers,
            )
            response = await self._send_http_request(request, stream=True)
            try:
                logger.debug(
                    f"[MCP SSE] Response: status={response.status_code}, content_type={response.headers.get('content-type')}"
                )

                if response.status_code >= 400:
                    await response.aread()
                    error_summary = summarize_http_error_response(response)
                    logger.error("[MCP SSE] HTTP error: %s", error_summary)
                    response.raise_for_status()

                response_session_id = response.headers.get("mcp-session-id")
                if response_session_id:
                    self.session_id = response_session_id

                content_type = response.headers.get("content-type", "")
                if "text/event-stream" in content_type:
                    messages = await self._read_sse_stream(response, request_id=request_id)
                    for msg in messages:
                        if msg.get("id") == request_id:
                            self._validate_jsonrpc_response(msg, request_id)
                            if "error" in msg:
                                raise RuntimeError(
                                    f"MCP RPC Error: {summarize_provider_error_payload(msg['error'])}"
                                )
                            return msg.get("result")
                    raise RuntimeError(f"No matching response for request {request_id}")

                if "application/json" in content_type:
                    response_json = await response.aread()
                    response_data = json.loads(response_json)
                    self._validate_jsonrpc_response(response_data, request_id)
                    if "error" in response_data:
                        raise RuntimeError(
                            f"MCP RPC Error: {summarize_provider_error_payload(response_data['error'])}"
                        )
                    return response_data.get("result")

                raise RuntimeError(f"Unexpected content type: {content_type}")
            finally:
                await response.aclose()

        except httpx.HTTPStatusError as e:
            error_summary = summarize_http_error_response(e.response)
            logger.error("[MCP SSE] HTTP error: %s", error_summary)
            raise RuntimeError(f"MCP HTTP error: {error_summary}") from e
        except Exception:
            raise

    async def _read_sse_stream(
        self, response: httpx.Response, timeout: float = 60.0, *, request_id: str | None = None
    ) -> list[dict[str, Any]]:
        """Read complete SSE data frames until the correlated response, not any ID."""
        messages = []
        data_lines: list[str] = []

        def dispatch() -> bool:
            if not data_lines:
                return False
            data = "\n".join(data_lines)
            data_lines.clear()
            try:
                message = json.loads(data)
            except json.JSONDecodeError:
                return False
            if not isinstance(message, dict):
                return False
            messages.append(message)
            return message.get("id") == request_id if request_id is not None else "id" in message

        async def read_lines():
            async for line in response.aiter_lines():
                if not line:
                    if dispatch():
                        return
                elif line.startswith("data:"):
                    data_lines.append(line[5:].removeprefix(" "))
            dispatch()

        await asyncio.wait_for(read_lines(), timeout=timeout)
        return messages

    async def list_tools(self) -> list[dict[str, Any]]:
        """
        도구 목록을 가져옵니다.

        Returns:
            도구 정보 리스트
        """
        result = await self._send_request("tools/list", {})

        if isinstance(result, dict) and "tools" in result:
            return result["tools"]
        elif isinstance(result, list):
            return result
        else:
            logger.warning("Unexpected tools/list response format: %s", summarize_tool_args(result))
            return []

    async def call_tool(self, tool_name: str, arguments: dict[str, Any], timeout: float = 120.0) -> Any:
        """
        도구를 호출합니다.

        Args:
            tool_name: 도구 이름
            arguments: 도구 인자
            timeout: 전체 요청 타임아웃 (초)

        Returns:
            도구 실행 결과
        """
        logger.info(f"[MCP SSE] Calling tool '{tool_name}' with timeout={timeout}s")

        return await self.call_method(
            "tools/call",
            {"name": tool_name, "arguments": arguments},
            timeout=timeout,
        )

    async def call_method(self, method: str, params: dict[str, Any], timeout: float = MCPTimeout.DEFAULT) -> Any:
        """임의 MCP JSON-RPC method를 호출합니다."""
        try:
            result = await asyncio.wait_for(
                self._send_request(method, params),
                timeout=timeout,
            )
            logger.info("[MCP SSE] Method '%s' completed successfully", method)
            return result
        except TimeoutError:
            logger.error("[MCP SSE] Method '%s' timed out after %ss", method, timeout)
            raise RuntimeError(f"MCP method '{method}' timed out after {timeout}s")

    async def ping(self) -> dict[str, Any] | None:
        """
        MCP 서버에 ping 요청을 보내 연결 상태를 확인합니다.

        MCP 표준에는 ping이 명시되어 있지 않으므로,
        가벼운 요청(tools/list)으로 연결 상태를 확인합니다.

        Returns:
            성공 시 응답 데이터, 실패 시 None
        """
        try:
            # tools/list는 가장 가벼운 요청 중 하나
            result = await asyncio.wait_for(
                self._send_request("tools/list", {}),
                timeout=MCPTimeout.DEFAULT,
            )
            return result
        except Exception as e:
            logger.debug("MCP ping failed (connection may be dead): error_type=%s", type(e).__name__)
            return None

    async def disconnect(self):
        """연결을 종료합니다."""
        if self._client:
            await self._client.aclose()
            self._client = None
        self.session_id = None
        self.protocol_version = None

        logger.info("MCP Streamable HTTP client disconnected")


async def discover_tools_sse(
    user_id: str, server_config: dict[str, Any], db: AsyncSession | None = None
) -> list[dict[str, Any]]:
    """
    Streamable HTTP 기반 MCP 서버에서 도구를 발견합니다.

    Args:
        user_id: 사용자 ID
        server_config: 서버 설정 (url, query_params, headers)
        db: 데이터베이스 세션 (변수 해석용)

    Returns:
        발견된 도구 목록
    """
    url = server_config.get("url")
    if not url:
        raise RuntimeError("Streamable HTTP MCP server configuration missing 'url'")

    await admit_remote_mcp_url(url)

    # 헤더 및 쿼리 파라미터 준비 (환경변수 치환)
    headers = {}
    for key, value in server_config.get("headers", {}).items():
        if isinstance(value, str) and "${" in value:
            headers[key] = resolve_env_in_string(value)
        else:
            headers[key] = str(value)

    query_params = server_config.get("query_params", {})

    client = MCPStreamableHTTPClient(url, headers, query_params)

    try:
        connected = await client.connect()
        if not connected:
            raise RuntimeError("Failed to initialize MCP connection")

        tools = await client.list_tools()
        logger.info(f"Discovered {len(tools)} tools from Streamable HTTP MCP server for user {user_id[:8]}")
        return tools

    finally:
        await client.disconnect()


async def call_tool_sse(
    user_id: str,
    server_config: dict[str, Any],
    tool_name: str,
    arguments: dict[str, Any],
    db: AsyncSession | None = None,
) -> Any:
    """
    Streamable HTTP 기반 MCP 서버의 도구를 호출합니다.

    Args:
        user_id: 사용자 ID
        server_config: 서버 설정
        tool_name: 도구 이름
        arguments: 도구 인자
        db: 데이터베이스 세션

    Returns:
        도구 실행 결과
    """
    url = server_config.get("url")
    if not url:
        raise RuntimeError("Streamable HTTP MCP server configuration missing 'url'")

    await admit_remote_mcp_url(url)

    # 헤더 및 쿼리 파라미터 준비 (환경변수 치환)
    headers = {}
    for key, value in server_config.get("headers", {}).items():
        if isinstance(value, str) and "${" in value:
            headers[key] = resolve_env_in_string(value)
        else:
            headers[key] = str(value)

    query_params = server_config.get("query_params", {})

    client = MCPStreamableHTTPClient(url, headers, query_params)

    try:
        connected = await client.connect()
        if not connected:
            raise RuntimeError("Failed to initialize MCP connection")

        result = await client.call_tool(tool_name, arguments)
        return result

    finally:
        await client.disconnect()
