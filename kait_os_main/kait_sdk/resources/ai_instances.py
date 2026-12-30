"""
AI Instance Resource

API wrapper for AIInstance CRUD operations.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from kait_os_main.kait_sdk.models import (
    AIInstance,
    AIInstanceCreate,
    AIInstanceUpdate,
)
from kait_os_main.kait_sdk.resources.base import BaseResource


class AIInstanceResource(BaseResource):
    """
    AIInstance API operations.

    AI Instances are complete AI agents composed of one or more processors
    connected via a cognitive pipeline (graph).
    """

    async def create(self, instance: AIInstanceCreate) -> AIInstance:
        """
        Create a new AI instance.

        Args:
            instance: AI instance creation data

        Returns:
            Created AIInstance

        Example:
            >>> from kait_sdk import GraphBuilder, create_simple_graph
            >>> ai = await client.ai_instances.create(
            ...     AIInstanceCreate(
            ...         name="My AI",
            ...         cognitive_pipeline=create_simple_graph(processor_id)
            ...     )
            ... )
        """
        response = await self._request(
            "POST",
            "/api/v1/ai-instances/",
            json=instance.model_dump(mode="json"),
        )
        return AIInstance(**response)

    async def list(
        self,
        skip: int = 0,
        limit: int = 100,
    ) -> list[AIInstance]:
        """
        List user's AI instances.

        Args:
            skip: Number to skip (pagination)
            limit: Maximum to return

        Returns:
            List of AIInstance

        Example:
            >>> instances = await client.ai_instances.list()
            >>> for ai in instances:
            ...     print(f"{ai.name} (ID: {ai.ai_instance_id})")
        """
        response = await self._request(
            "GET",
            "/api/v1/ai-instances/",
            params={"skip": skip, "limit": limit},
        )
        return [AIInstance(**item) for item in response]

    async def replace_favorites(self, favorite_ai_instance_ids: list[UUID | str]) -> list[AIInstance]:
        """
        Replace the current user's favorite AI instance list.

        Args:
            favorite_ai_instance_ids: Ordered AI instance IDs to mark as favorites

        Returns:
            Current user's AI instances with favorite flags applied
        """
        response = await self._request(
            "PUT",
            "/api/v1/ai-instances/favorites",
            json={"favorite_ai_instance_ids": [str(item) for item in favorite_ai_instance_ids]},
        )
        return [AIInstance(**item) for item in response]

    async def favorite(self, ai_instance_id: UUID) -> AIInstance:
        """
        Add an AI instance to the current user's favorites.
        """
        response = await self._request("POST", f"/api/v1/ai-instances/{ai_instance_id}/favorite")
        return AIInstance(**response)

    async def unfavorite(self, ai_instance_id: UUID) -> AIInstance:
        """
        Remove an AI instance from the current user's favorites.
        """
        response = await self._request("DELETE", f"/api/v1/ai-instances/{ai_instance_id}/favorite")
        return AIInstance(**response)

    async def get(self, ai_instance_id: UUID) -> AIInstance:
        """
        Get AI instance by ID.

        Args:
            ai_instance_id: AI instance ID

        Returns:
            AIInstance
        """
        response = await self._request("GET", f"/api/v1/ai-instances/{ai_instance_id}")
        return AIInstance(**response)

    async def list_tokens(self, ai_instance_id: UUID) -> list[dict[str, Any]]:
        """
        List API tokens issued for a specific AI instance.

        Args:
            ai_instance_id: AI instance ID

        Returns:
            Token metadata list
        """
        response = await self._request("GET", f"/api/v1/ai-instances/{ai_instance_id}/tokens")
        tokens = response.get("tokens", [])
        return tokens if isinstance(tokens, list) else []

    async def create_token(
        self,
        ai_instance_id: UUID,
        name: str,
        description: str | None = None,
    ) -> dict[str, Any]:
        """
        Create a new API token bound to a specific AI instance.

        Args:
            ai_instance_id: AI instance ID
            name: Token display name
            description: Optional token description

        Returns:
            Created token payload (includes one-time raw token)
        """
        payload: dict[str, Any] = {"name": name}
        if description is not None:
            payload["description"] = description
        return await self._request("POST", f"/api/v1/ai-instances/{ai_instance_id}/tokens", json=payload)

    async def revoke_token(self, ai_instance_id: UUID, token_id: UUID) -> None:
        """
        Revoke a token issued for a specific AI instance.

        Args:
            ai_instance_id: AI instance ID
            token_id: Token ID
        """
        await self._request("DELETE", f"/api/v1/ai-instances/{ai_instance_id}/tokens/{token_id}")

    async def update(
        self,
        ai_instance_id: UUID,
        updates: AIInstanceUpdate,
    ) -> AIInstance:
        """
        Update AI instance.

        Args:
            ai_instance_id: AI instance ID
            updates: Update data

        Returns:
            Updated AIInstance

        Example:
            >>> from kait_os_main.kait_sdk.models import AIInstanceUpdate
            >>> updated = await client.ai_instances.update(
            ...     ai_instance_id,
            ...     AIInstanceUpdate(
            ...         name="Updated Name",
            ...         description="New description"
            ...     )
            ... )
        """
        response = await self._request(
            "PUT",
            f"/api/v1/ai-instances/{ai_instance_id}",
            json=updates.model_dump(mode="json", exclude_unset=True),
        )
        return AIInstance(**response)

    async def delete(self, ai_instance_id: UUID) -> None:
        """
        Delete AI instance.

        Args:
            ai_instance_id: AI instance ID
        """
        await self._request("DELETE", f"/api/v1/ai-instances/{ai_instance_id}")

    async def get_with_processors(self, ai_instance_id: UUID) -> dict[str, Any]:
        """
        Get AI instance with associated processors.

        Args:
            ai_instance_id: AI instance ID

        Returns:
            Dict containing 'ai_instance' and 'processors' keys
        """
        response = await self._request("GET", f"/api/v1/ai-instances/{ai_instance_id}/with-processors")
        return response

    async def update_pipeline(self, ai_instance_id: UUID, pipeline_graph: dict[str, Any]) -> AIInstance:
        """
        Update AI instance pipeline (graph) only.

        Args:
            ai_instance_id: AI instance ID
            pipeline_graph: Pipeline graph structure

        Returns:
            Updated AIInstance
        """
        response = await self._request(
            "PUT", f"/api/v1/ai-instances/{ai_instance_id}/pipeline", json={"pipeline_graph": pipeline_graph}
        )
        return AIInstance(**response)

    async def check_edge_compatibility(self, ai_instance_id: UUID, source: str, target: str) -> dict[str, Any]:
        """
        Check edge compatibility between two nodes.

        Args:
            ai_instance_id: AI instance ID
            source: Source node ID
            target: Target node ID

        Returns:
            Compatibility check result
        """
        response = await self._request(
            "POST",
            f"/api/v1/ai-instances/{ai_instance_id}/graph/check-compatibility",
            json={"source": source, "target": target},
        )
        return response

    async def get_node_schema(self, ai_instance_id: UUID, node_id: str) -> dict[str, Any]:
        """
        Get node schema for a specific node in the graph.

        Args:
            ai_instance_id: AI instance ID
            node_id: Node ID

        Returns:
            Node schema information
        """
        response = await self._request("GET", f"/api/v1/ai-instances/{ai_instance_id}/graph/node/{node_id}/schema")
        return response

    async def validate_all_edges(self, ai_instance_id: UUID, strict: bool = False) -> dict[str, Any]:
        """
        Validate all edges in the graph.

        Args:
            ai_instance_id: AI instance ID
            strict: Strict validation mode

        Returns:
            Validation result
        """
        response = await self._request(
            "POST", f"/api/v1/ai-instances/{ai_instance_id}/graph/validate-all-edges", json={"strict": strict}
        )
        return response

    async def export(self, ai_instance_id: UUID) -> dict[str, Any]:
        """
        Export AI instance as JSON.

        Args:
            ai_instance_id: AI instance ID

        Returns:
            Exported AI instance data
        """
        response = await self._request("GET", f"/api/v1/ai-instances/{ai_instance_id}/export")
        return response

    async def import_instance(self, import_data: dict[str, Any]) -> AIInstance:
        """
        Import AI instance from JSON.

        Args:
            import_data: AI instance data to import

        Returns:
            Imported AIInstance
        """
        response = await self._request("POST", "/api/v1/ai-instances/import", json=import_data)
        return AIInstance(**response)

    async def validate_import(self, import_data: dict[str, Any]) -> dict[str, Any]:
        """
        Validate import data before importing.

        Args:
            import_data: AI instance data to validate

        Returns:
            Validation result
        """
        response = await self._request("POST", "/api/v1/ai-instances/import/validate", json=import_data)
        return response
