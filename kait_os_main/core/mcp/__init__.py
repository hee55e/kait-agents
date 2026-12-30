"""
KAIT MCP (Model Context Protocol) Core Module

MCP 관련 상수, 에러, 유틸리티 중앙 관리
"""

from .admission import MCPAdmissionError, enforce_mcp_stdio_admission
from .constants import (
    ENV_VAR_PATTERN,
    MCP_CLIENT_INFO,
    MCP_DEFAULT_CAPABILITIES,
    MCP_HTTP_HEADERS,
    MCP_PROTOCOL_VERSION,
    MCP_SUPPORTED_VERSIONS,
    MCPPoolConfig,
    MCPTimeout,
    MCPTransport,
    create_http_headers,
    create_initialize_params,
    create_jsonrpc_error,
    create_jsonrpc_notification,
    create_jsonrpc_request,
    resolve_env_vars,
)
from .errors import (
    MCPConnectionError,
    MCPError,
    MCPErrorCode,
    MCPInitializationError,
    MCPTimeoutError,
    MCPToolError,
    format_mcp_error,
)
from .server_config import (
    normalize_mcp_server_config,
)

__all__ = [
    # Admission
    "MCPAdmissionError",
    "enforce_mcp_stdio_admission",
    # Constants
    "MCP_PROTOCOL_VERSION",
    "MCP_SUPPORTED_VERSIONS",
    "MCPTransport",
    "MCP_CLIENT_INFO",
    "MCP_DEFAULT_CAPABILITIES",
    "MCPTimeout",
    "MCPPoolConfig",
    "ENV_VAR_PATTERN",
    "MCP_HTTP_HEADERS",
    # Helpers
    "resolve_env_vars",
    "create_jsonrpc_request",
    "create_jsonrpc_notification",
    "create_jsonrpc_error",
    "create_initialize_params",
    "create_http_headers",
    "normalize_mcp_server_config",
    # Errors
    "MCPError",
    "MCPConnectionError",
    "MCPTimeoutError",
    "MCPToolError",
    "MCPInitializationError",
    "MCPErrorCode",
    "format_mcp_error",
]
