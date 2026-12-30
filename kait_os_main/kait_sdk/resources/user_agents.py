"""SDK facade for the Owner-controlled subagent approval surface."""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from kait_os_main.kait_sdk.resources.base import BaseResource


class UserAgentsResource(BaseResource):
    """Discover agent types and manage processor-scoped approvals."""

    async def list_available(
        self,
        *,
        project_root: str | None = None,
        processor_id: UUID | None = None,
    ) -> dict[str, Any]:
        """List discoverable agent types, optionally annotated for a processor."""
        params: dict[str, str] = {}
        if project_root is not None:
            params["project_root"] = project_root
        if processor_id is not None:
            params["processor_id"] = str(processor_id)
        return await self._request("GET", "/api/v1/user/agents/available", params=params or None)

    async def get_processor_profile(self, processor_id: UUID) -> dict[str, Any]:
        """Read the agent approval profile for an owned processor."""
        return await self._request("GET", f"/api/v1/user/agents/processors/{processor_id}/profile")

    async def replace_processor_profile(
        self,
        processor_id: UUID,
        agents: dict[str, Any],
    ) -> dict[str, Any]:
        """Replace the complete agent approval profile for a processor."""
        return await self._request(
            "PUT",
            f"/api/v1/user/agents/processors/{processor_id}/profile",
            json={"agents": agents},
        )

    async def set_processor_surface(
        self,
        processor_id: UUID,
        *,
        enabled: bool,
    ) -> dict[str, Any]:
        """Enable or disable the processor's subagent surface."""
        return await self._request(
            "POST",
            f"/api/v1/user/agents/processors/{processor_id}/surface",
            json={"enabled": enabled},
        )

    async def set_processor_bindings_bulk(
        self,
        processor_id: UUID,
        agent_types: list[str],
        *,
        mode: Literal["enable", "disable", "replace"] = "enable",
        enable_surface: bool | None = None,
    ) -> dict[str, Any]:
        """Apply one approval mode to a processor's agent-type set atomically."""
        payload: dict[str, Any] = {"agent_types": agent_types, "mode": mode}
        if enable_surface is not None:
            payload["enable_surface"] = enable_surface
        return await self._request(
            "POST",
            f"/api/v1/user/agents/processors/{processor_id}/bindings/bulk",
            json=payload,
        )

    async def set_processor_binding(
        self,
        agent_type: str,
        processor_id: UUID,
        *,
        enabled: bool = True,
    ) -> dict[str, Any]:
        """Approve or revoke one agent type for an owned processor."""
        return await self._request(
            "POST",
            f"/api/v1/user/agents/{agent_type}/processors/{processor_id}/binding",
            params={"enabled": enabled},
        )
