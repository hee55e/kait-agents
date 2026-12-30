"""
MCP 에러 클래스 정의

표준화된 에러 처리를 위한 예외 클래스들
"""

from enum import Enum
from typing import Any


class MCPErrorCode(str, Enum):
    """MCP 에러 코드"""

    CONNECTION_FAILED = "CONNECTION_FAILED"
    INITIALIZATION_FAILED = "INITIALIZATION_FAILED"
    TIMEOUT = "TIMEOUT"
    PROCESS_TERMINATED = "PROCESS_TERMINATED"
    TOOL_NOT_FOUND = "TOOL_NOT_FOUND"
    AUTHENTICATION_FAILED = "AUTHENTICATION_FAILED"
    TRANSPORT_ERROR = "TRANSPORT_ERROR"
    SERVER_ERROR = "SERVER_ERROR"
    INVALID_RESPONSE = "INVALID_RESPONSE"


class MCPError(Exception):
    """MCP 기본 예외 클래스"""

    def __init__(
        self,
        message: str,
        code: MCPErrorCode = MCPErrorCode.SERVER_ERROR,
        transport: str = "unknown",
        details: dict[str, Any] | None = None,
    ):
        super().__init__(message)
        self.message = message
        self.code = code
        self.transport = transport
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        """에러를 딕셔너리로 변환"""
        return {
            "success": False,
            "error": {
                "code": self.code.value,
                "message": self.message,
                "transport": self.transport,
                "details": self.details,
            },
        }

    def __str__(self) -> str:
        return f"[MCP {self.code.value}] {self.message}"


class MCPConnectionError(MCPError):
    """MCP 연결 에러"""

    def __init__(self, message: str, transport: str = "unknown", details: dict[str, Any] | None = None):
        super().__init__(message=message, code=MCPErrorCode.CONNECTION_FAILED, transport=transport, details=details)


class MCPTimeoutError(MCPError):
    """MCP 타임아웃 에러"""

    def __init__(
        self, message: str, transport: str = "unknown", timeout_seconds: int = 30, details: dict[str, Any] | None = None
    ):
        details = details or {}
        details["timeout_seconds"] = timeout_seconds
        super().__init__(message=message, code=MCPErrorCode.TIMEOUT, transport=transport, details=details)


class MCPToolError(MCPError):
    """MCP 도구 실행 에러"""

    def __init__(
        self,
        message: str,
        tool_name: str = "unknown",
        transport: str = "unknown",
        details: dict[str, Any] | None = None,
    ):
        details = details or {}
        details["tool_name"] = tool_name
        super().__init__(message=message, code=MCPErrorCode.SERVER_ERROR, transport=transport, details=details)


class MCPInitializationError(MCPError):
    """MCP 초기화 에러"""

    def __init__(self, message: str, transport: str = "unknown", details: dict[str, Any] | None = None):
        super().__init__(message=message, code=MCPErrorCode.INITIALIZATION_FAILED, transport=transport, details=details)


def format_mcp_error(error: Exception, transport: str = "unknown") -> str:
    """예외를 표준화된 MCP 에러 문자열로 변환"""
    if isinstance(error, MCPError):
        return str(error)
    return f"[MCP {MCPErrorCode.SERVER_ERROR.value}] {str(error)}"
