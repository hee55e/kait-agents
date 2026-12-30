"""
MCP Tools API Resource

Provides MCP (Model Context Protocol) tool management:
- Test MCP server connections
- Register/manage MCP servers
- Execute MCP tools
- Get statistics
"""

from typing import Any

from kait_os_main.kait_sdk.models import (
    MCPServerConfig,
    MCPTestRequest,
    MCPToolExecuteRequest,
)
from kait_os_main.kait_sdk.resources.base import BaseResource


class MCPToolsResource(BaseResource):
    """
    MCP Tools API wrapper for MCP server and tool management.
    """

    async def register_tools(
        self,
        tools: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """
        Register MCP tools as user custom tools.

        Args:
            tools: List of tool definitions

        Returns:
            Dictionary with registration result

        Example:
            >>> result = await client.mcp_tools.register_tools(
            ...     tools=[{"name": "search", "description": "Search tool"}]
            ... )
            >>> print(f"Registered: {result['registered']}")
        """
        response = await self._request(
            "POST",
            "/api/v1/tools/mcp/register",
            json={"tools": tools},
        )
        return response

    async def test_connection(
        self,
        provider: dict[str, Any],
    ) -> dict[str, Any]:
        """
        Test MCP server connection and discover tools.

        Args:
            provider: MCP provider configuration

        Returns:
            Dictionary with test results and discovered tools

        Example:
            >>> result = await client.mcp_tools.test_connection(
            ...     provider={
            ...         "provider_type": "mcp",
            ...         "config": {"mcpServers": {...}}
            ...     }
            ... )
            >>> print(f"Tools found: {result['discovered_tools_count']}")
        """
        payload = MCPTestRequest(provider=provider)
        response = await self._request(
            "POST",
            "/api/v1/tools/mcp/test",
            json=payload.model_dump(),
        )
        return response

    async def list_servers(self) -> dict[str, Any]:
        """
        List user's MCP servers.

        Returns:
            Dictionary with server list

        Example:
            >>> result = await client.mcp_tools.list_servers()
            >>> for server in result['servers']:
            ...     print(f"{server['name']}: {server['status']}")
        """
        response = await self._request(
            "GET",
            "/api/v1/tools/mcp/servers",
        )
        return response

    async def add_server(
        self,
        name: str,
        transport: str = "sse",
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """
        Add new MCP server.

        Args:
            name: Server name
            transport: Transport type ("stdio" or "http")
            config: Server configuration

        Returns:
            Dictionary with server ID

        Example:
            >>> result = await client.mcp_tools.add_server(
            ...     name="My MCP Server",
            ...     transport="stdio",
            ...     config={...}
            ... )
            >>> print(f"Server ID: {result['serverId']}")
        """
        config = config or {}
        server_config = MCPServerConfig(
            name=name,
            transport=transport,
            command=config.get("command"),
            args=config.get("args"),
            url=config.get("url") or config.get("mcp_server_url"),
            description=config.get("description"),
            env=config.get("env"),
            auth_type=config.get("auth_type") or "none",
            auth_token=config.get("auth_token"),
            icon_url=config.get("icon_url"),
            headers=config.get("headers"),
            query_params=config.get("query_params"),
        )
        response = await self._request(
            "POST",
            "/api/v1/tools/mcp/servers",
            json=server_config.model_dump(),
        )
        return response

    async def sync_server(
        self,
        server_id: str,
    ) -> dict[str, Any]:
        """
        Sync MCP server tools.

        Args:
            server_id: Server ID

        Returns:
            Dictionary with sync results

        Example:
            >>> result = await client.mcp_tools.sync_server(server_id)
            >>> print(f"Synced {result['toolCount']} tools")
        """
        response = await self._request(
            "POST",
            f"/api/v1/tools/mcp/servers/{server_id}/sync",
        )
        return response

    async def remove_server(
        self,
        server_id: str,
    ) -> dict[str, Any]:
        """
        Remove MCP server.

        Args:
            server_id: Server ID

        Returns:
            Dictionary with removal result

        Example:
            >>> result = await client.mcp_tools.remove_server(server_id)
            >>> print(result['message'])
        """
        response = await self._request(
            "DELETE",
            f"/api/v1/tools/mcp/servers/{server_id}",
        )
        return response

    async def execute_tool(
        self,
        server_id: str,
        tool_name: str,
        parameters: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """
        Execute MCP tool.

        Args:
            server_id: Server ID
            tool_name: Tool name
            parameters: Tool parameters

        Returns:
            Dictionary with execution result

        Example:
            >>> result = await client.mcp_tools.execute_tool(
            ...     server_id=server_id,
            ...     tool_name="search",
            ...     parameters={"query": "test"}
            ... )
            >>> print(result['result'])
        """
        payload = MCPToolExecuteRequest(
            serverId=server_id,
            toolName=tool_name,
            parameters=parameters or {},
        )
        response = await self._request(
            "POST",
            "/api/v1/tools/mcp/execute",
            json=payload.model_dump(),
        )
        return response

    async def get_stats(self) -> dict[str, Any]:
        """
        Get MCP manager statistics.

        Returns:
            Dictionary with detailed statistics

        Example:
            >>> stats = await client.mcp_tools.get_stats()
            >>> print(f"Active pools: {stats['metrics']['active_connections']['stdio_pools']}")
            >>> print(f"Reuse rate: {stats['metrics']['sse_reuse_rate_percent']}%")
        """
        response = await self._request(
            "GET",
            "/api/v1/tools/mcp/stats",
        )
        return response
