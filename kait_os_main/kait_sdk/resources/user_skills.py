from __future__ import annotations

from typing import Any
from uuid import UUID

from pydantic import JsonValue

from kait_os_main.kait_sdk.resources.base import BaseResource


class UserSkillsResource(BaseResource):
    """User-owned and available Skill API operations."""

    async def create(self, skill_data: dict[str, Any]) -> dict[str, Any]:
        """Create a user-owned Skill."""
        return await self._request("POST", "/api/v1/user/skills", json=skill_data)

    async def list(
        self,
        *,
        category: str | None = None,
        is_active: bool = True,
        creator_ai_id: UUID | str | None = None,
        creation_origin: str | None = None,
    ) -> dict[str, Any]:
        """List current user's persisted Skills."""
        params: dict[str, Any] = {"is_active": is_active}
        if category is not None:
            params["category"] = category
        if creator_ai_id is not None:
            params["creator_ai_id"] = str(creator_ai_id)
        if creation_origin is not None:
            params["creation_origin"] = creation_origin
        return await self._request("GET", "/api/v1/user/skills", params=params)

    async def list_available(
        self,
        *,
        project_root: str | None = None,
        processor_id: UUID | str | None = None,
        category: str | None = None,
        tag: str | None = None,
        group_by: str | None = None,
        creator_ai_id: UUID | str | None = None,
        creation_origin: str | None = None,
    ) -> dict[str, Any]:
        """List user, project, managed, and system Skills available to bind."""
        params: dict[str, Any] = {}
        if project_root is not None:
            params["project_root"] = project_root
        if processor_id is not None:
            params["processor_id"] = str(processor_id)
        if category is not None:
            params["category"] = category
        if tag is not None:
            params["tag"] = tag
        if group_by is not None:
            params["group_by"] = group_by
        if creator_ai_id is not None:
            params["creator_ai_id"] = str(creator_ai_id)
        if creation_origin is not None:
            params["creation_origin"] = creation_origin
        return await self._request("GET", "/api/v1/user/skills/available", params=params or None)

    async def get_available(
        self, skill_name: str, *, project_root: str | None = None,
        processor_id: UUID | str | None = None,
    ) -> dict[str, Any]:
        """Read an available Skill including its body."""
        params = {"project_root": project_root} if project_root is not None else {}
        if processor_id is not None:
            params["processor_id"] = str(processor_id)
        return await self._request("GET", f"/api/v1/user/skills/available/{skill_name}", params=params or None)

    async def get_available_package(
        self,
        skill_name: str,
        *,
        project_root: str | None = None,
        processor_id: UUID | str | None = None,
    ) -> dict[str, JsonValue]:
        """List the bounded read-only package tree for an available Skill."""
        params = {"project_root": project_root} if project_root is not None else {}
        if processor_id is not None:
            params["processor_id"] = str(processor_id)
        return await self._request(
            "GET",
            f"/api/v1/user/skills/available/{skill_name}/package",
            params=params or None,
        )

    async def read_available_package_file(
        self,
        skill_name: str,
        path: str,
        *,
        project_root: str | None = None,
        processor_id: UUID | str | None = None,
    ) -> dict[str, JsonValue]:
        """Read one bounded text package file or its binary/unsupported metadata."""
        params: dict[str, str] = {"path": path}
        if project_root is not None:
            params["project_root"] = project_root
        if processor_id is not None:
            params["processor_id"] = str(processor_id)
        return await self._request(
            "GET",
            f"/api/v1/user/skills/available/{skill_name}/package/file",
            params=params,
        )

    async def get(self, skill_id: UUID) -> dict[str, Any]:
        """Get a persisted user Skill by id."""
        return await self._request("GET", f"/api/v1/user/skills/{skill_id}")

    async def update(self, skill_id: UUID, updates: dict[str, Any]) -> dict[str, Any]:
        """Update a persisted user Skill."""
        return await self._request("PUT", f"/api/v1/user/skills/{skill_id}", json=updates)

    async def delete(self, skill_id: UUID) -> dict[str, Any]:
        """Delete a persisted user Skill."""
        return await self._request("DELETE", f"/api/v1/user/skills/{skill_id}")

    async def set_processor_binding(
        self,
        skill_name: str,
        processor_id: UUID,
        *,
        enabled: bool = True,
        require_user_skill_exists: bool = False,
    ) -> dict[str, Any]:
        """Enable or disable a Skill binding on a processor."""
        return await self._request(
            "POST",
            f"/api/v1/user/skills/{skill_name}/processors/{processor_id}/binding",
            params={
                "enabled": enabled,
                "require_user_skill_exists": require_user_skill_exists,
            },
        )

    async def set_processor_bindings_bulk(
        self,
        processor_id: UUID,
        skill_names: list[str],
        *,
        mode: str = "enable",
        require_user_skill_exists: bool = False,
    ) -> dict[str, Any]:
        """Apply one binding mode to a processor's Skill-name set atomically."""
        return await self._request(
            "POST",
            f"/api/v1/user/skills/processors/{processor_id}/bindings/bulk",
            json={
                "skill_names": skill_names,
                "mode": mode,
                "require_user_skill_exists": require_user_skill_exists,
            },
        )
