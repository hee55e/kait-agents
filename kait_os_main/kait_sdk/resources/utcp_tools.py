"""
UTCP Tools Resource

Provides access to Universal Tool Call Protocol (UTCP) tool manifests.
Essential for AI agents to understand tool specifications before using them in graphs.
"""

import builtins
from typing import Any

from .base import BaseResource


class UTCPToolsResource(BaseResource):
    """
    UTCP Tools API Resource

    Allows querying tool manifests to understand:
    - Required input parameters
    - Optional parameters and defaults
    - Output structure
    - Tool description and usage

    Use this before creating tool nodes to avoid parameter errors.
    """

    async def list(self, category: str | None = None, search: str | None = None) -> list[dict[str, Any]]:
        """
        List all available UTCP tools

        Args:
            category: Filter by category (e.g., "data_transform", "flow_control")
            search: Search in tool name and description

        Returns:
            List of tool manifests with full specifications

        Example:
            >>> tools = await client.utcp_tools.list(category="data_transform")
            >>> print(f"Found {len(tools)} data transformation tools")
        """
        params = {}
        if category:
            params["category"] = category
        if search:
            params["search"] = search

        response = await self._request("GET", "/api/v1/utcp/tools", auth_required=False, params=params)
        return response

    async def get(self, tool_name: str) -> dict[str, Any]:
        """
        Get detailed manifest for a specific tool

        Args:
            tool_name: Name of the tool (e.g., "csv_to_json", "filter")

        Returns:
            Complete tool manifest including inputs, outputs, description

        Example:
            >>> manifest = await client.utcp_tools.get("csv_to_json")
            >>> required = manifest['inputs']['required']
            >>> print(f"Required params: {required}")
        """
        response = await self._request("GET", f"/api/v1/utcp/tools/{tool_name}", auth_required=False)
        return response

    async def get_by_category(self, category: str) -> builtins.list[dict[str, Any]]:
        """
        Get all tools in a specific category

        Args:
            category: Category name (e.g., "data_transform", "flow_control")

        Returns:
            List of tool manifests in the category

        Example:
            >>> tools = await client.utcp_tools.get_by_category("flow_control")
        """
        response = await self._request("GET", f"/api/v1/utcp/tools/category/{category}", auth_required=False)
        return response

    async def list_categories(self) -> builtins.list[dict[str, Any]]:
        """
        List all available tool categories with counts

        Returns:
            List of categories with id, name, and count

        Example:
            >>> categories = await client.utcp_tools.list_categories()
            >>> for cat in categories:
            ...     print(f"{cat['name']}: {cat['count']} tools")
        """
        response = await self._request("GET", "/api/v1/utcp/categories", auth_required=False)
        return response

    async def list_category_tree(self) -> builtins.list[dict[str, Any]]:
        """
        List hierarchical UTCP categories (category/subcategory tree).

        Returns:
            Tree nodes with path/depth/count/children.

        Example:
            >>> tree = await client.utcp_tools.list_category_tree()
            >>> for root in tree:
            ...     print(root["path"], root["total_count"])
        """
        response = await self._request("GET", "/api/v1/utcp/categories/tree", auth_required=False)
        return response

    async def reload(self) -> dict[str, Any]:
        """
        Reload UTCP tools from disk

        Admin operation. Useful when new tools are added.

        Returns:
            Reload status with success, message, and count
        """
        response = await self._request("POST", "/api/v1/utcp/reload", auth_required=True)
        return response

    async def reload_tool(self, tool_name: str) -> dict[str, Any]:
        """
        Reload a specific UTCP tool from disk.

        Args:
            tool_name: Tool name to reload

        Returns:
            Reload status payload
        """
        response = await self._request("POST", f"/api/v1/utcp/reload/{tool_name}", auth_required=True)
        return response

    async def validate_tool_config(self, tool_name: str, config: dict[str, Any]) -> dict[str, Any]:
        """
        Validate tool configuration against manifest (client-side)

        Args:
            tool_name: Name of the tool
            config: Tool configuration to validate

        Returns:
            Validation result with valid, errors, missing_required, unknown_params

        Example:
            >>> config = {"csv_data": "..."}  # Wrong param
            >>> result = await client.utcp_tools.validate_tool_config("csv_to_json", config)
            >>> if not result['valid']:
            ...     print("Errors:", result['errors'])
        """
        try:
            manifest = await self.get(tool_name)
        except Exception as e:
            return {
                "valid": False,
                "errors": [f"Tool '{tool_name}' not found: {str(e)}"],
                "missing_required": [],
                "unknown_params": [],
            }

        inputs_spec = manifest.get("inputs", {})
        properties = inputs_spec.get("properties", {})
        required_fields = inputs_spec.get("required", [])

        errors = []
        missing_required = []
        unknown_params = []

        # Check required parameters
        for req_field in required_fields:
            if req_field not in config:
                missing_required.append(req_field)
                errors.append(f"Required field '{req_field}' is missing")

        # Check for unknown parameters
        for param in config.keys():
            if param not in properties:
                unknown_params.append(param)
                errors.append(f"Unknown parameter '{param}' (not in manifest)")

        return {
            "valid": len(errors) == 0,
            "errors": errors,
            "missing_required": missing_required,
            "unknown_params": unknown_params,
        }

    async def get_parameter_info(self, tool_name: str, parameter: str) -> dict[str, Any] | None:
        """
        Get detailed information about a specific tool parameter

        Args:
            tool_name: Name of the tool
            parameter: Parameter name

        Returns:
            Parameter specification or None if not found

        Example:
            >>> info = await client.utcp_tools.get_parameter_info("csv_to_json", "delimiter")
            >>> print(f"Type: {info['type']}, Default: {info.get('default')}")
        """
        manifest = await self.get(tool_name)
        properties = manifest.get("inputs", {}).get("properties", {})
        required = manifest.get("inputs", {}).get("required", [])

        if parameter not in properties:
            return None

        param_info = properties[parameter].copy()
        param_info["required"] = parameter in required

        return param_info

    async def execute(self, tool_name: str, parameters: dict[str, Any]) -> dict[str, Any]:
        """
        Execute a UTCP tool directly (without graph)

        Args:
            tool_name: Name of the tool to execute
            parameters: Tool parameters as dict

        Returns:
            Tool execution result

        Example:
            >>> result = await client.utcp_tools.execute(
            ...     tool_name="build_transaction_graph",
            ...     parameters={"transactions": [...]}
            ... )
            >>> print(f"Graph nodes: {result['metadata']['total_nodes']}")
        """
        response = await self._request(
            "POST", "/api/v1/utcp/execute", auth_required=True, json={"tool_name": tool_name, "parameters": parameters}
        )
        return response
