"""
Tool System API Resource

Provides tool system status and management:
- Check tool system status
- List available tools
- Preload tools (lazy loading mode)
- Get memory statistics
"""

from typing import Any

from kait_os_main.kait_sdk.models import (
    MemoryStats,
    ToolListResponse,
    ToolPreloadResponse,
)
from kait_os_main.kait_sdk.resources.base import BaseResource


class ToolSystemResource(BaseResource):
    """
    Tool System API wrapper for tool management operations.
    """

    async def get_status(self) -> dict[str, Any]:
        """
        Get tool system status.

        Returns:
            Dictionary containing tool system information (mode, loaded tools, memory usage)

        Example:
            >>> status = await client.tool_system.get_status()
            >>> print(f"Tool loading mode: {status.get('mode')}")
            >>> print(f"Loaded tools: {status.get('loaded_tools_count')}")
        """
        response = await self._request(
            "GET",
            "/api/v1/tool-system/status",
        )
        return response

    async def list_tools(
        self,
        category: str | None = None,
    ) -> ToolListResponse:
        """
        List available tools with optional category filtering.

        Args:
            category: Optional category filter

        Returns:
            ToolListResponse with list of tools and metadata

        Example:
            >>> # List all tools
            >>> tools = await client.tool_system.list_tools()
            >>> print(f"Total tools: {tools.total}")
            >>> for tool in tools.tools:
            ...     print(f"- {tool.name}: {tool.description}")
            ...
            >>> # List tools by category
            >>> web_tools = await client.tool_system.list_tools(category="web")
        """
        params = {}
        if category:
            params["category"] = category

        response = await self._request(
            "GET",
            "/api/v1/tool-system/tools",
            params=params,
        )
        return ToolListResponse(**response)

    async def preload_tool(
        self,
        tool_name: str,
    ) -> ToolPreloadResponse:
        """
        Preload a specific tool (only in lazy loading mode).

        Args:
            tool_name: Name of the tool to preload

        Returns:
            ToolPreloadResponse with operation result

        Example:
            >>> result = await client.tool_system.preload_tool("web_search")
            >>> if result.success:
            ...     print(f"Tool loaded: {result.tool['name']}")
            ... else:
            ...     print(f"Failed: {result.message}")
        """
        response = await self._request(
            "POST",
            f"/api/v1/tool-system/preload/{tool_name}",
        )
        return ToolPreloadResponse(**response)

    async def get_memory_stats(self) -> MemoryStats:
        """
        Get memory usage statistics (lazy loading mode only).

        Returns:
            MemoryStats with memory usage information

        Example:
            >>> stats = await client.tool_system.get_memory_stats()
            >>> if stats.mode == "lazy":
            ...     print(f"Memory stats: {stats.stats}")
            ... else:
            ...     print(f"Mode: {stats.mode} - {stats.message}")
        """
        response = await self._request(
            "GET",
            "/api/v1/tool-system/memory-stats",
        )
        return MemoryStats(**response)

    async def generate_from_source(
        self,
        source: str,
        service_name: str | None = None,
        use_llm: bool = True,
    ) -> dict[str, Any]:
        """
        Generate a tool definition from cURL/OpenAPI/natural language source.

        Args:
            source: Raw source text to convert
            service_name: Optional service name hint
            use_llm: Whether to allow LLM-assisted conversion

        Returns:
            Tool generation result payload
        """
        payload: dict[str, Any] = {"source": source, "use_llm": use_llm}
        if service_name is not None:
            payload["service_name"] = service_name
        return await self._request("POST", "/api/v1/tools/generate", json=payload)

    async def submit_client_result(
        self,
        request_id: str,
        result: Any | None = None,
        error: str | None = None,
    ) -> dict[str, Any]:
        """
        Submit client-side tool execution result.

        Args:
            request_id: Pending client tool execution request ID
            result: Execution result payload
            error: Optional error message

        Returns:
            Submission status payload
        """
        payload: dict[str, Any] = {"request_id": request_id, "result": result, "error": error}
        return await self._request("POST", "/api/v1/tools/client-result", json=payload)

    async def bridge_tool_app(
        self,
        tool_name: str,
        method: str,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """
        Bridge a tool_app RPC request through the unified tool app surface.

        Returns:
            Tool app bridge result payload
        """
        payload = {
            "tool_name": tool_name,
            "method": method,
            "params": params or {},
        }
        return await self._request("POST", "/api/v1/tools/apps/bridge", json=payload)

    async def get_tool_app_state(
        self,
        tool_name: str,
        key: str,
        namespace: str | None = None,
    ) -> dict[str, Any]:
        """
        Load persisted tool_app state for a tool.

        Returns:
            Tool app state payload
        """
        payload: dict[str, Any] = {"tool_name": tool_name, "key": key}
        if namespace is not None:
            payload["namespace"] = namespace
        return await self._request("POST", "/api/v1/tools/apps/state/get", json=payload)

    async def set_tool_app_state(
        self,
        tool_name: str,
        key: str,
        value: Any,
        namespace: str | None = None,
    ) -> dict[str, Any]:
        """
        Persist tool_app state for a tool.

        Returns:
            Tool app save result payload
        """
        payload: dict[str, Any] = {"tool_name": tool_name, "key": key, "value": value}
        if namespace is not None:
            payload["namespace"] = namespace
        return await self._request("POST", "/api/v1/tools/apps/state/set", json=payload)

    async def delete_tool_app_state(
        self,
        tool_name: str,
        key: str,
        namespace: str | None = None,
    ) -> dict[str, Any]:
        """
        Delete persisted tool_app state for a tool.

        Returns:
            Tool app delete result payload
        """
        payload: dict[str, Any] = {"tool_name": tool_name, "key": key}
        if namespace is not None:
            payload["namespace"] = namespace
        return await self._request("POST", "/api/v1/tools/apps/state/delete", json=payload)

    async def list_available_tools(self) -> list[dict[str, Any]]:
        """
        List all available tools from the unified tools endpoint.

        Returns:
            Tool metadata list
        """
        response = await self._request("GET", "/api/v1/tools/list")
        if isinstance(response, list):
            return response
        tools = response.get("tools")
        return tools if isinstance(tools, list) else []
