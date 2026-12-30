"""
Admin API Resource

Provides admin-only operations:
- Orchestrator cache management
- Memory health monitoring
"""

from typing import Any
from uuid import UUID

from kait_os_main.kait_sdk.models import (
    AdminResponse,
    MemoryHealth,
)
from kait_os_main.kait_sdk.resources.base import BaseResource


class AdminResource(BaseResource):
    """
    Admin API wrapper for administrative operations.

    All methods require admin privileges.
    """

    async def get_orchestrator_stats(self) -> dict[str, Any]:
        """
        Get Orchestrator cache statistics.

        Requires admin privileges.

        Returns:
            Dictionary containing cache statistics

        Example:
            >>> stats = await client.admin.get_orchestrator_stats()
            >>> print(f"Cached instances: {stats['data']['cached_instances']}")
        """
        response = await self._request(
            "GET",
            "/api/v1/admin/orchestrator/stats",
        )
        return response

    async def invalidate_orchestrator(
        self,
        ai_instance_id: UUID,
    ) -> AdminResponse:
        """
        Invalidate (clear) the cached orchestrator for a specific AI instance.

        Requires admin privileges.

        Args:
            ai_instance_id: AI instance ID to invalidate

        Returns:
            AdminResponse with operation result

        Example:
            >>> result = await client.admin.invalidate_orchestrator(ai_id)
            >>> print(result.message)
        """
        response = await self._request(
            "POST",
            f"/api/v1/admin/orchestrator/invalidate/{ai_instance_id}",
        )
        return AdminResponse(**response)

    async def clear_all_orchestrators(self) -> AdminResponse:
        """
        Clear all cached orchestrators.

        Requires admin privileges.

        Returns:
            AdminResponse with operation result

        Example:
            >>> result = await client.admin.clear_all_orchestrators()
            >>> print(result.message)
        """
        response = await self._request(
            "POST",
            "/api/v1/admin/orchestrator/clear-all",
        )
        return AdminResponse(**response)

    async def clear_tool_cache(self, tool_name: str | None = None) -> dict[str, Any]:
        """
        Clear UTCP tool implementation cache.

        Args:
            tool_name: Optional specific tool name (clear all when omitted)

        Returns:
            Cache clear result payload
        """
        params: dict[str, Any] = {}
        if tool_name is not None:
            params["tool_name"] = tool_name
        return await self._request("POST", "/api/v1/admin/tools/clear-cache", params=params)

    async def get_memory_health(self) -> MemoryHealth:
        """
        Get memory usage and health information.

        Requires admin privileges.

        Returns:
            MemoryHealth object with detailed memory statistics

        Example:
            >>> health = await client.admin.get_memory_health()
            >>> print(f"Process memory: {health.process_memory.rss_mb:.2f} MB")
            >>> print(f"System memory used: {health.system_memory.percent_used:.1f}%")
            >>> print(f"Cached AI instances: {health.orchestrator_cache.cached_instances}")
        """
        response = await self._request(
            "GET",
            "/api/v1/admin/health/memory",
        )
        return MemoryHealth(**response["data"])
