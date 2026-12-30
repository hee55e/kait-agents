"""
Graph Resource

API wrapper for graph metadata operations (edge types, node schemas).
"""

from typing import Any

from kait_os_main.kait_sdk.resources.base import BaseResource


class GraphResource(BaseResource):
    """
    Graph metadata API operations.

    Provides access to:
    - Edge types (linear, conditional, parallel, etc.)
    - Node schemas
    - Graph structure validation
    """

    async def list_edge_types(self) -> dict[str, Any]:
        """
        List all available edge types.

        Returns:
            Dict with 'edge_types' list and 'count'

        Example:
            >>> response = await client.graph.list_edge_types()
            >>> for edge_type in response['edge_types']:
            ...     print(f"{edge_type['type_name']}: {edge_type['description']}")
        """
        response = await self._request("GET", "/api/v1/graph/edge-types")
        return response

    async def get_edge_type(self, type_name: str) -> dict[str, Any]:
        """
        Get specific edge type details.

        Args:
            type_name: Edge type name (e.g., "linear", "conditional")

        Returns:
            Edge type information

        Example:
            >>> edge_info = await client.graph.get_edge_type("conditional")
            >>> print(edge_info['description'])
        """
        response = await self._request("GET", f"/api/v1/graph/edge-types/{type_name}")
        return response
