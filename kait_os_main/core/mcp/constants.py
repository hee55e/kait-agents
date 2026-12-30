"""
MCP (Model Context Protocol) 상수 및 설정

공식 스펙: https://modelcontextprotocol.io
GitHub: https://github.com/modelcontextprotocol

모든 MCP 관련 상수를 중앙 관리하여 일관성 유지

프로토콜 버전 히스토리:
- 2024-11-05: 초기 공개 버전
- 2025-03-26: Streamable HTTP, 세션 관리 강화
- 2025-06-18: OAuth 2.0 RS, structuredContent, elicitation (JSON-RPC batching 제거)
- 2025-11-25: Tasks, Sampling with tools, URL mode elicitation
"""

import os
import re
from enum import Enum
from typing import Any

from kait_os_main.core.common.env_flags import env_int

# ============================================
# 프로토콜 버전
# ============================================
# 환경변수로 오버라이드 가능
MCP_PROTOCOL_VERSION = os.getenv("MCP_PROTOCOL_VERSION", "2025-06-18")

# 지원하는 버전 목록 (협상용)
MCP_SUPPORTED_VERSIONS: list[str] = ["2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"]


# ============================================
# Transport 타입
# ============================================
class MCPTransport(str, Enum):
    """MCP 전송 방식 (공식 스펙 준수)"""

    STDIO = "stdio"
    HTTP = "http"
    SSE = "sse"


# ============================================
# 클라이언트 정보
# ============================================
MCP_CLIENT_INFO = {"name": "KAIT-MCP-Client", "version": "1.0.0"}


# ============================================
# 기본 Capabilities
# ============================================
MCP_DEFAULT_CAPABILITIES = {"tools": {}, "resources": {}, "prompts": {}}


# ============================================
# 타임아웃 설정 (초 단위)
# ============================================
class MCPTimeout:
    """MCP 작업별 타임아웃 설정"""

    DEFAULT = env_int("KAIT_MCP_TIMEOUT_DEFAULT_SECONDS", 30)
    INITIALIZE = env_int("KAIT_MCP_TIMEOUT_INITIALIZE_SECONDS", 20)
    TOOL_CALL = env_int("KAIT_MCP_TIMEOUT_TOOL_CALL_SECONDS", 120)  # 도구 호출은 외부 API 응답 대기 포함
    DISCOVERY = env_int("KAIT_MCP_TIMEOUT_DISCOVERY_SECONDS", 30)
    HTTP_REQUEST = env_int("KAIT_MCP_TIMEOUT_HTTP_REQUEST_SECONDS", 120)  # Exa, Smithery 등 외부 MCP 서버 응답 대기


# ============================================
# 프로세스 풀 설정
# ============================================
class MCPPoolConfig:
    """MCP 프로세스 풀 설정"""

    MAX_POOLS = env_int("KAIT_MCP_POOL_MAX_POOLS", 10000)
    MAX_PROCESSES_PER_USER = env_int("KAIT_MCP_POOL_MAX_PROCESSES_PER_USER", 3)
    PROCESS_TTL_SECONDS = env_int("KAIT_MCP_POOL_PROCESS_TTL_SECONDS", 300)
    POOL_TTL_SECONDS = env_int("KAIT_MCP_POOL_TTL_SECONDS", 3600)
    SSE_CLIENT_TTL_SECONDS = env_int("KAIT_MCP_POOL_SSE_CLIENT_TTL_SECONDS", 600)
    HTTP_CLIENT_TTL_SECONDS = env_int("KAIT_MCP_POOL_HTTP_CLIENT_TTL_SECONDS", 1800)
    SSE_PING_INTERVAL = env_int("KAIT_MCP_POOL_SSE_PING_INTERVAL_SECONDS", 60)
    CLEANUP_INTERVAL = env_int("KAIT_MCP_POOL_CLEANUP_INTERVAL_SECONDS", 60)


# ============================================
# 에러 코드
# ============================================
class MCPErrorCode(str, Enum):
    """MCP 에러 코드 (JSON-RPC 2.0 호환)"""

    PARSE_ERROR = "PARSE_ERROR"
    INVALID_REQUEST = "INVALID_REQUEST"
    METHOD_NOT_FOUND = "METHOD_NOT_FOUND"
    INVALID_PARAMS = "INVALID_PARAMS"
    INTERNAL_ERROR = "INTERNAL_ERROR"
    CONNECTION_FAILED = "CONNECTION_FAILED"
    INITIALIZATION_FAILED = "INITIALIZATION_FAILED"
    TIMEOUT = "TIMEOUT"
    PROCESS_TERMINATED = "PROCESS_TERMINATED"
    TOOL_NOT_FOUND = "TOOL_NOT_FOUND"
    AUTHENTICATION_FAILED = "AUTHENTICATION_FAILED"
    TRANSPORT_ERROR = "TRANSPORT_ERROR"
    SERVER_ERROR = "SERVER_ERROR"


# ============================================
# 환경변수 패턴 (대소문자, 숫자, 언더스코어 지원)
# ============================================
ENV_VAR_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def resolve_env_vars(value: str, env_getter) -> str:
    """문자열 내 환경변수 플레이스홀더 해석"""

    def replace_match(match):
        var_name = match.group(1)
        resolved = env_getter(var_name)
        return str(resolved) if resolved is not None else match.group(0)

    return ENV_VAR_PATTERN.sub(replace_match, value)


# ============================================
# JSON-RPC 2.0 헬퍼
# ============================================
def create_jsonrpc_request(method: str, params: dict[str, Any] = None, request_id: str = None) -> dict[str, Any]:
    """JSON-RPC 2.0 요청 생성"""
    from uuid import uuid4

    request = {
        "jsonrpc": "2.0",
        "id": request_id or str(uuid4()),
        "method": method,
    }
    if params is not None:
        request["params"] = params
    return request


def create_jsonrpc_notification(method: str, params: dict[str, Any] = None) -> dict[str, Any]:
    """JSON-RPC 2.0 알림 생성 (id 없음)"""
    notification = {"jsonrpc": "2.0", "method": method}
    if params is not None:
        notification["params"] = params
    return notification


def create_jsonrpc_error(request_id: str, code: int, message: str, data: Any = None) -> dict[str, Any]:
    """JSON-RPC 2.0 에러 응답 생성"""
    error_obj = {"code": code, "message": message}
    if data is not None:
        error_obj["data"] = data
    return {"jsonrpc": "2.0", "id": request_id, "error": error_obj}


def create_initialize_params(roots: list = None, extra_capabilities: dict[str, Any] = None) -> dict[str, Any]:
    """MCP initialize 요청 파라미터 생성"""
    params = {
        "protocolVersion": MCP_PROTOCOL_VERSION,
        "capabilities": {**MCP_DEFAULT_CAPABILITIES, **(extra_capabilities or {})},
        "clientInfo": MCP_CLIENT_INFO.copy(),
    }
    if roots:
        params["roots"] = roots
    return params


# ============================================
# HTTP 헤더 설정
# ============================================
MCP_HTTP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def create_http_headers(extra_headers: dict[str, str] = None) -> dict[str, str]:
    """MCP HTTP 요청 헤더 생성"""
    headers = MCP_HTTP_HEADERS.copy()
    if extra_headers:
        headers.update(extra_headers)
    return headers
