"""
MCP Connector Handler (Facade)

퍼블릭 계약(`MCPConnectorHandler`)은 유지하고,
내부 구현은 mcp_handler_parts로 분리한다.
"""

from __future__ import annotations

from .base import ConnectorHandler
from .mcp_handler_parts import (
    MCPConnectorConfigMixin,
    MCPConnectorManagementMixin,
    MCPConnectorToolRegistrationMixin,
)


class MCPConnectorHandler(
    MCPConnectorToolRegistrationMixin,
    MCPConnectorManagementMixin,
    MCPConnectorConfigMixin,
    ConnectorHandler,
):
    """MCP 커넥터 퍼블릭 facade."""

    @property
    def connector_type(self) -> str:
        return "mcp"
