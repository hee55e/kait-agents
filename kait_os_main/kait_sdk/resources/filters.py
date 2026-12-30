"""
Context Filter Resource

API wrapper for context filter management.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from kait_os_main.kait_sdk.models import (
    ContextFilter,
    ContextFilterCreate,
    ContextFilterUpdate,
)
from kait_os_main.kait_sdk.resources.base import BaseResource


class FilterResource(BaseResource):
    """
    Context Filter API operations.

    Filters control what information is included in the AI's context
    (system prompts, history, user prompts, multimodal content).
    """

    async def list(self) -> list[ContextFilter]:
        """
        List all context filters.

        Returns:
            List of ContextFilter

        Example:
            >>> filters = await client.filters.list()
            >>> for f in filters:
            ...     print(f"{f.name} ({f.filter_type}): {'✅' if f.is_active else '❌'}")
        """
        response = await self._request("GET", "/api/v1/filters/")
        return [ContextFilter(**item) for item in response]

    async def create(self, filter_data: ContextFilterCreate) -> ContextFilter:
        """
        Create context filter.

        Args:
            filter_data: Filter creation data

        Returns:
            Created ContextFilter

        Example:
            >>> from kait_os_main.kait_sdk.models import ContextFilterCreate
            >>> filter = await client.filters.create(
            ...     ContextFilterCreate(
            ...         name="Limited History",
            ...         filter_type="chat_history",
            ...         config={"max_messages": 10}
            ...     )
            ... )
        """
        response = await self._request(
            "POST",
            "/api/v1/filters/",
            json=filter_data.model_dump(exclude_none=True),
        )
        return ContextFilter(**response)

    async def get(self, filter_id: UUID) -> ContextFilter:
        """
        Get filter by ID.

        Args:
            filter_id: Filter ID

        Returns:
            ContextFilter
        """
        response = await self._request("GET", f"/api/v1/filters/{filter_id}")
        return ContextFilter(**response)

    async def update(
        self,
        filter_id: UUID,
        filter_update: ContextFilterUpdate,
    ) -> ContextFilter:
        """
        Update context filter.

        Args:
            filter_id: Filter ID
            filter_update: Update data

        Returns:
            Updated ContextFilter
        """
        response = await self._request(
            "PUT",
            f"/api/v1/filters/{filter_id}",
            json=filter_update.model_dump(exclude_none=True),
        )
        return ContextFilter(**response)

    async def delete(self, filter_id: UUID) -> None:
        """
        Delete context filter.

        Args:
            filter_id: Filter ID
        """
        await self._request("DELETE", f"/api/v1/filters/{filter_id}")

    async def list_grouped(self) -> dict:
        """
        List filters grouped by output type.

        Returns filters organized by their output_type:
        - system_prompt_parts
        - history_parts
        - user_prompt_parts
        - multimodal_parts

        Returns:
            Dict with keys as group names and values as filter lists

        Example:
            >>> grouped = await client.filters.list_grouped()
            >>> for group, filters in grouped.items():
            ...     print(f"{group}: {len(filters)} filters")
            ...     for f in filters:
            ...         print(f"  - {f['name']} (priority: {f['priority']})")
        """
        return await self._request("GET", "/api/v1/filters/grouped")

    async def seed_defaults(self) -> dict[str, Any]:
        """
        Seed system default filters from manifest definitions.

        Returns:
            Seeding result payload
        """
        return await self._request("POST", "/api/v1/filters/seed-defaults")

    async def search_workspace_files(
        self,
        root_path: str,
        filenames: list[str] | str,
        max_depth: int = 10,
        case_sensitive: bool = False,
        exclude_patterns: list[str] | None = None,
    ) -> dict[str, Any]:
        """
        Search files by filename patterns within a workspace path.

        Args:
            root_path: Absolute root directory path
            filenames: Filename patterns (list or comma/space separated string)
            max_depth: Maximum directory traversal depth
            case_sensitive: Whether pattern matching is case-sensitive
            exclude_patterns: Optional glob patterns to exclude

        Returns:
            File search result payload
        """
        payload: dict[str, Any] = {
            "root_path": root_path,
            "filenames": filenames,
            "max_depth": max_depth,
            "case_sensitive": case_sensitive,
        }
        if exclude_patterns is not None:
            payload["exclude_patterns"] = exclude_patterns
        return await self._request("POST", "/api/v1/filters/workspace/search-files", json=payload)

    async def list_workspace_drives(self) -> list[dict[str, Any]]:
        """
        List top-level workspace browser roots for workspace filter configuration.

        Returns:
            Workspace drive/root entries
        """
        response = await self._request("GET", "/api/v1/filters/workspace/drives")
        if not isinstance(response, list):
            raise TypeError("Expected list response from /api/v1/filters/workspace/drives")
        return response

    async def list_workspace_directory(self, path: str | None = None) -> dict[str, Any]:
        """
        Browse a directory using the workspace filter browser surface.

        Args:
            path: Optional absolute path or file URL to inspect

        Returns:
            Directory listing payload
        """
        params: dict[str, Any] | None = None
        if path is not None:
            params = {"path": path}
        return await self._request("GET", "/api/v1/filters/workspace/list", params=params)
