"""
User Storage API Resource

Provides user file storage for tools:
- List/get/create/update/delete tools
- Export/import tools
- Get storage statistics
"""

from typing import Any

from kait_os_main.kait_sdk.models import (
    ToolCreateRequest,
    ToolUpdateRequest,
)
from kait_os_main.kait_sdk.resources.base import BaseResource


class UserStorageResource(BaseResource):
    """
    User Storage API wrapper for managing user tool files.
    """

    async def list_tools(self) -> dict[str, Any]:
        """
        List all user tools.

        Returns:
            Dictionary with tool list

        Example:
            >>> result = await client.user_storage.list_tools()
            >>> for tool in result['tools']:
            ...     print(f"{tool['namespace']}: {tool['name']}")
        """
        response = await self._request(
            "GET",
            "/api/v1/user/storage/tools",
        )
        return response

    async def get_tool(
        self,
        category: str,
        tool_name: str,
    ) -> dict[str, Any]:
        """
        Get tool file content.

        Args:
            category: Tool category
            tool_name: Tool name

        Returns:
            Dictionary with tool definition

        Example:
            >>> tool = await client.user_storage.get_tool("custom", "my_tool")
            >>> print(tool['definition'])
        """
        response = await self._request(
            "GET",
            f"/api/v1/user/storage/tools/{category}/{tool_name}",
        )
        return response

    async def create_tool(
        self,
        category: str,
        name: str,
        definition: dict[str, Any],
    ) -> dict[str, Any]:
        """
        Create new tool.

        Args:
            category: Tool category
            name: Tool name
            definition: Tool definition

        Returns:
            Dictionary with creation result

        Example:
            >>> result = await client.user_storage.create_tool(
            ...     category="custom",
            ...     name="my_tool",
            ...     definition={
            ...         "name": "my_tool",
            ...         "description": "My custom tool",
            ...         "inputs": {...}
            ...     }
            ... )
        """
        payload = ToolCreateRequest(
            category=category,
            name=name,
            definition=definition,
        )
        response = await self._request(
            "POST",
            "/api/v1/user/storage/tools",
            json=payload.model_dump(),
        )
        return response

    async def update_tool(
        self,
        category: str,
        tool_name: str,
        definition: dict[str, Any],
    ) -> dict[str, Any]:
        """
        Update existing tool.

        Args:
            category: Tool category
            tool_name: Tool name
            definition: Updated tool definition

        Returns:
            Dictionary with update result

        Example:
            >>> result = await client.user_storage.update_tool(
            ...     category="custom",
            ...     tool_name="my_tool",
            ...     definition={...}
            ... )
        """
        payload = ToolUpdateRequest(definition=definition)
        response = await self._request(
            "PUT",
            f"/api/v1/user/storage/tools/{category}/{tool_name}",
            json=payload.model_dump(),
        )
        return response

    async def delete_tool(
        self,
        category: str,
        tool_name: str,
    ) -> dict[str, Any]:
        """
        Delete tool.

        Args:
            category: Tool category
            tool_name: Tool name

        Returns:
            Dictionary with deletion result

        Example:
            >>> result = await client.user_storage.delete_tool("custom", "my_tool")
            >>> print(result['status'])
        """
        response = await self._request(
            "DELETE",
            f"/api/v1/user/storage/tools/{category}/{tool_name}",
        )
        return response

    async def export_tools(
        self,
        category: str | None = None,
    ) -> dict[str, Any]:
        """
        Export tools to JSON.

        Args:
            category: Optional category filter

        Returns:
            Dictionary with exported tools

        Example:
            >>> export = await client.user_storage.export_tools()
            >>> # Save to file
            >>> import json
            >>> with open('tools.json', 'w') as f:
            ...     json.dump(export, f)
        """
        params = {}
        if category:
            params["category"] = category

        response = await self._request(
            "POST",
            "/api/v1/user/storage/tools/export",
            params=params,
        )
        return response

    async def import_tools(
        self,
        import_data: dict[str, Any],
    ) -> dict[str, Any]:
        """
        Import tools from JSON.

        Args:
            import_data: Import data dictionary

        Returns:
            Dictionary with import result

        Example:
            >>> import json
            >>> with open('tools.json') as f:
            ...     data = json.load(f)
            >>> result = await client.user_storage.import_tools(data)
            >>> print(f"Imported: {result['imported']}")
        """
        response = await self._request(
            "POST",
            "/api/v1/user/storage/tools/import",
            json=import_data,
        )
        return response

    async def get_stats(self) -> dict[str, Any]:
        """
        Get storage statistics.

        Returns:
            Dictionary with storage stats

        Example:
            >>> stats = await client.user_storage.get_stats()
            >>> print(f"Total tools: {stats['total_tools']}")
            >>> print(f"Categories: {stats['categories']}")
        """
        response = await self._request(
            "GET",
            "/api/v1/user/storage/stats",
        )
        return response
