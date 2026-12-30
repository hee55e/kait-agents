# 파일명: tools/handlers/mcp/mcp_registry_handler.py
"""
MCP Handler for HandlerRegistry Integration
UserMCPHandler를 BaseHandler 인터페이스로 래핑하여 Registry 패턴에 통합
"""

import logging
from typing import Any

from ..base import BaseHandler, HandlerContext
from .user_mcp_handler import get_user_mcp_manager

logger = logging.getLogger(__name__)


class MCPHandler(BaseHandler):
    """
    MCP (Model Context Protocol) 핸들러

    UserMCPManager를 사용하여 사용자별 격리된 MCP 프로세스 관리
    BaseHandler 인터페이스 준수로 HandlerRegistry 통합
    """

    # HandlerRegistry 등록 정보
    PROVIDER_TYPES = {"mcp"}
    CATEGORY = "context"  # db, user_id 필요

    def __init__(self, timeout_seconds: int = 120):
        self.timeout = timeout_seconds
        self._manager = None

    @property
    def manager(self):
        """Lazy initialization of UserMCPManager"""
        if self._manager is None:
            self._manager = get_user_mcp_manager()
        return self._manager

    async def execute(
        self,
        provider: dict[str, Any],
        args: dict[str, Any],
        manual: dict[str, Any],
        context: HandlerContext,
    ) -> Any:
        """
        MCP 도구 실행

        Args:
            provider: UTCP provider 설정 (mcpServers 포함)
            args: 도구 인자
            manual: UTCP 매뉴얼
            context: HandlerContext (db, user 정보)

        Returns:
            실행 결과 (구조화 payload 또는 에러 문자열)
        """
        # HandlerContext.user_id를 SSOT로 사용 (user.user_id / user.id 호환)
        user_id = context.user_id or "system"
        db = context.db

        try:
            # UserMCPManager를 통해 실행
            result = await self.manager.execute_tool(
                user_id=user_id, provider=provider, args=args, manual=manual, db=db
            )
            # MCP CallToolResult uses camel-case isError, while the execution
            # gate's result contract consumes is_error. Preserve the complete
            # upstream payload (including provenance and diagnostic content),
            # but never report a completed protocol exchange as tool success.
            if isinstance(result, dict) and result.get("isError") is True:
                return {
                    **result,
                    "is_error": True,
                    "error_code": "mcp_tool_error",
                    "error_message": "MCP server reported tool execution failure; inspect content for the original diagnostic.",
                }
            return result

        except Exception as e:
            logger.error(f"[MCP Handler] Execution failed: {e}", exc_info=True)
            return f"[MCP Error] {str(e)}"
