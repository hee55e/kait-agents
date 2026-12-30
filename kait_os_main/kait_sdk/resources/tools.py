"""
User Tools Resource

API wrapper for user tool (UTCP) management.
"""

from typing import Any
from uuid import UUID

from kait_os_main.kait_sdk.models import (
    UserTool,
    UserToolCreate,
    UserToolTest,
    UserToolTestResult,
    UserToolUpdate,
    UserToolValidation,
)
from kait_os_main.kait_sdk.resources.base import BaseResource


class ToolResource(BaseResource):
    """
    User Tools (UTCP) API operations.

    Manage custom user-defined tools that can be called by AI instances.
    """

    async def list(self) -> list[UserTool]:
        """
        List user tools.

        Returns:
            List of UserTool

        Example:
            >>> tools = await client.tools.list()
            >>> for tool in tools:
            ...     print(f"{tool.tool_name}: {tool.description}")
        """
        response = await self._request("GET", "/api/v1/user/tools")
        # Handle both list response and {tools: [...]} wrapper
        result = response if isinstance(response, list) else response.get("tools", [])
        return [UserTool(**item) for item in result]

    async def create(self, tool_data: UserToolCreate) -> UserTool:
        """
        Create user tool.

        Args:
            tool_data: Tool creation data

        Returns:
            Created UserTool

        Example:
            >>> from kait_os_main.kait_sdk.models import UserToolCreate
            >>> tool = await client.tools.create(
            ...     UserToolCreate(
            ...         tool_name="my_tool",
            ...         description="My custom tool",
            ...         definition={...}
            ...     )
            ... )
        """
        response = await self._request(
            "POST",
            "/api/v1/user/tools",
            json=tool_data.model_dump(exclude_none=True),
        )
        return UserTool(**response)

    async def get(self, tool_id: UUID) -> UserTool:
        """
        Get user tool by ID.

        Args:
            tool_id: Tool ID

        Returns:
            UserTool
        """
        response = await self._request("GET", f"/api/v1/user/tools/{tool_id}")
        return UserTool(**response)

    async def update(
        self,
        tool_id: UUID,
        tool_update: UserToolUpdate,
    ) -> UserTool:
        """
        Update user tool.

        Args:
            tool_id: Tool ID
            tool_update: Update data

        Returns:
            Updated UserTool
        """
        response = await self._request(
            "PUT",
            f"/api/v1/user/tools/{tool_id}",
            json=tool_update.model_dump(exclude_none=True),
        )
        return UserTool(**response)

    async def delete(self, tool_id: UUID) -> None:
        """
        Delete user tool.

        Args:
            tool_id: Tool ID
        """
        await self._request("DELETE", f"/api/v1/user/tools/{tool_id}")

    async def validate(self, definition: dict[str, Any]) -> UserToolValidation:
        """
        Validate tool definition.

        Args:
            definition: Tool definition JSON

        Returns:
            UserToolValidation result

        Example:
            >>> result = await client.tools.validate(my_tool_definition)
            >>> if result.valid:
            ...     print("Tool definition is valid!")
            >>> else:
            ...     for error in result.errors:
            ...         print(f"❌ {error}")
        """
        response = await self._request(
            "POST",
            "/api/v1/user/tools/validate",
            json={"definition": definition},
        )
        return UserToolValidation(**response)

    async def test(self, test_data: UserToolTest) -> UserToolTestResult:
        """
        Test tool execution.

        Args:
            test_data: Test data (tool definition + parameters)

        Returns:
            UserToolTestResult

        Example:
            >>> from kait_os_main.kait_sdk.models import UserToolTest
            >>> result = await client.tools.test(
            ...     UserToolTest(
            ...         definition=my_tool_def,
            ...         parameters={"param1": "value1"}
            ...     )
            ... )
            >>> if result.success:
            ...     print(f"Output: {result.output}")
        """
        response = await self._request(
            "POST",
            "/api/v1/user/tools/test",
            json=test_data.model_dump(exclude_none=True),
        )
        return UserToolTestResult(**response)

    async def get_creation_metadata(self) -> dict[str, Any]:
        """
        Get tool creation metadata schema.

        Returns:
            Tool metadata payload
        """
        return await self._request("GET", "/api/v1/user/tools/metadata")

    async def list_tool_templates(
        self,
        category: str | None = None,
        is_active: bool = True,
    ) -> dict[str, Any]:
        """
        List user tool templates.

        Args:
            category: Optional category filter
            is_active: Filter by active templates

        Returns:
            Tool template list payload
        """
        params: dict[str, Any] = {"is_active": is_active}
        if category is not None:
            params["category"] = category
        return await self._request("GET", "/api/v1/user/tool-templates", params=params)

    async def create_tool_template(self, template_data: dict[str, Any]) -> dict[str, Any]:
        """
        Create a user tool template.

        Args:
            template_data: Template creation payload

        Returns:
            Created template payload
        """
        return await self._request(
            "POST",
            "/api/v1/user/tool-templates",
            json=template_data,
        )

    async def get_tool_template(self, template_id: UUID) -> dict[str, Any]:
        """
        Get user tool template detail.

        Args:
            template_id: Template ID

        Returns:
            Template detail payload
        """
        return await self._request("GET", f"/api/v1/user/tool-templates/{template_id}")

    async def update_tool_template(
        self,
        template_id: UUID,
        template_update: dict[str, Any],
    ) -> dict[str, Any]:
        """
        Update user tool template.

        Args:
            template_id: Template ID
            template_update: Update payload

        Returns:
            Updated template payload
        """
        return await self._request(
            "PUT",
            f"/api/v1/user/tool-templates/{template_id}",
            json=template_update,
        )

    async def delete_tool_template(self, template_id: UUID) -> dict[str, Any]:
        """
        Delete user tool template.

        Args:
            template_id: Template ID

        Returns:
            Deletion result payload
        """
        return await self._request("DELETE", f"/api/v1/user/tool-templates/{template_id}")

    async def resolve_tool_template(self, template_id: UUID) -> dict[str, Any]:
        """
        Resolve template tools against currently available tools.

        Args:
            template_id: Template ID

        Returns:
            Resolution payload with resolved/missing tool names
        """
        return await self._request("POST", f"/api/v1/user/tool-templates/{template_id}/resolve")
