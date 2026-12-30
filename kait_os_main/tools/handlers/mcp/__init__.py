# 파일명: tools/handlers/mcp/__init__.py
"""
MCP (Model Context Protocol) 핸들러 모듈

MCP 서버 연동을 위한 핸들러들:
- MCPHandler: stdio 기반 로컬 MCP 서버 (Windows 호환)
- MCPStreamableHTTPClient: Streamable HTTP 기반 MCP 서버
- UserMCPHandler: 사용자별 MCP 프로세스 관리
"""

from .mcp_handler import MCPHandler, MCPSession, get_mcp_handler
from .mcp_sse_handler import MCPStreamableHTTPClient, call_tool_sse, discover_tools_sse
from .user_mcp_handler import (
    UserMCPHandler,
    UserMCPManager,
    UserMCPPool,
    UserMCPProcess,
    UserSSEClient,
    get_user_mcp_manager,
    shutdown_user_mcp_manager,
)

__all__ = [
    # mcp_handler.py
    "MCPHandler",
    "MCPSession",
    "get_mcp_handler",
    # mcp_sse_handler.py
    "MCPStreamableHTTPClient",
    "discover_tools_sse",
    "call_tool_sse",
    # user_mcp_handler.py
    "UserMCPHandler",
    "UserMCPManager",
    "UserMCPPool",
    "UserMCPProcess",
    "UserSSEClient",
    "get_user_mcp_manager",
    "shutdown_user_mcp_manager",
]
