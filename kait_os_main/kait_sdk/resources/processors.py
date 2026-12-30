"""
Processor Resource

API wrapper for ProcessorUnit CRUD operations.
"""

import builtins
from typing import Any
from uuid import UUID

from kait_os_main.kait_sdk.models import (
    ProcessorTypeMetadata,
    ProcessorUnit,
    ProcessorUnitCreate,
    ProcessorUnitUpdate,
)
from kait_os_main.kait_sdk.resources.base import BaseResource


class ProcessorResource(BaseResource):
    """
    ProcessorUnit API operations.

    Processors are the building blocks of AI instances - individual
    units that perform specific tasks (LLM calls, tool execution, etc.).
    """

    async def create(self, processor: ProcessorUnitCreate) -> ProcessorUnit:
        """
        Create a new processor.

        Args:
            processor: Processor creation data

        Returns:
            Created ProcessorUnit

        Example:
            >>> from kait_sdk import ProcessorBuilder
            >>> processor = await client.processors.create(
            ...     ProcessorBuilder("llm")
            ...     .set_name("GPT-4 Assistant")
            ...     .set_model("gpt-4")
            ...     .build()
            ... )
        """
        response = await self._request(
            "POST",
            "/api/v1/processors/",
            json=processor.model_dump(mode="json"),
        )
        return ProcessorUnit(**response)

    async def list(
        self,
        skip: int = 0,
        limit: int = 100,
    ) -> list[ProcessorUnit]:
        """
        List user's processors.

        Args:
            skip: Number to skip (pagination)
            limit: Maximum to return

        Returns:
            List of ProcessorUnit

        Example:
            >>> processors = await client.processors.list(limit=10)
            >>> for p in processors:
            ...     print(f"{p.name} ({p.processor_type})")
        """
        response = await self._request(
            "GET",
            "/api/v1/processors/",
            params={"skip": skip, "limit": limit},
        )
        return [ProcessorUnit(**item) for item in response]

    async def get(self, processor_id: UUID) -> ProcessorUnit:
        """
        Get processor by ID.

        Args:
            processor_id: Processor ID

        Returns:
            ProcessorUnit
        """
        response = await self._request("GET", f"/api/v1/processors/{processor_id}")
        return ProcessorUnit(**response)

    async def update(
        self,
        processor_id: UUID,
        updates: ProcessorUnitUpdate,
    ) -> ProcessorUnit:
        """
        Update processor.

        Args:
            processor_id: Processor ID
            updates: Update data

        Returns:
            Updated ProcessorUnit

        Example:
            >>> from kait_os_main.kait_sdk.models import ProcessorUnitUpdate
            >>> updated = await client.processors.update(
            ...     processor_id,
            ...     ProcessorUnitUpdate(
            ...         name="New Name",
            ...         config={"temperature": 0.8}
            ...     )
            ... )
        """
        response = await self._request(
            "PATCH",
            f"/api/v1/processors/{processor_id}",
            json=updates.model_dump(mode="json", exclude_unset=True),
        )
        return ProcessorUnit(**response)

    async def delete(self, processor_id: UUID) -> None:
        """
        Delete processor.

        Args:
            processor_id: Processor ID
        """
        await self._request("DELETE", f"/api/v1/processors/{processor_id}")

    async def list_types(self) -> builtins.list[ProcessorTypeMetadata]:
        """
        List available processor types.

        Returns:
            List of ProcessorTypeMetadata

        Example:
            >>> types = await client.processors.list_types()
            >>> for t in types:
            ...     print(f"{t.type}: {t.description}")
        """
        response = await self._request("GET", "/api/v1/processors/types")
        return [ProcessorTypeMetadata(**item) for item in response]

    async def get_type_manifest(self, type_name: str) -> dict:
        """
        Get processor type manifest.

        Args:
            type_name: Processor type (llm, utcp, chain, custom, etc.)

        Returns:
            Manifest JSON

        Example:
            >>> manifest = await client.processors.get_type_manifest("llm")
            >>> print(manifest["config_schema"])
        """
        return await self._request("GET", f"/api/v1/processors/types/{type_name}/manifest")

    async def list_config_presets(self, processor_id: UUID) -> dict[str, Any]:
        """List the named configuration snapshots owned by a processor."""
        return await self._request("GET", f"/api/v1/processors/{processor_id}/config-presets")

    async def create_config_preset(
        self,
        processor_id: UUID,
        *,
        name: str,
        config: dict[str, Any],
    ) -> dict[str, Any]:
        """Capture a named config snapshot without activating it."""
        return await self._request(
            "POST",
            f"/api/v1/processors/{processor_id}/config-presets",
            json={"name": name, "config": config},
        )

    async def save_current_config_preset(
        self,
        processor_id: UUID,
        preset_id: UUID,
        *,
        config: dict[str, Any],
    ) -> dict[str, Any]:
        """Replace a preset snapshot with the supplied current config."""
        return await self._request(
            "PUT",
            f"/api/v1/processors/{processor_id}/config-presets/{preset_id}/save-current",
            json={"config": config},
        )

    async def rename_config_preset(
        self,
        processor_id: UUID,
        preset_id: UUID,
        *,
        name: str,
    ) -> dict[str, Any]:
        """Rename a processor config preset."""
        return await self._request(
            "PATCH",
            f"/api/v1/processors/{processor_id}/config-presets/{preset_id}",
            json={"name": name},
        )

    async def activate_config_preset(
        self,
        processor_id: UUID,
        preset_id: UUID,
    ) -> dict[str, Any]:
        """Activate a processor config preset."""
        return await self._request(
            "POST",
            f"/api/v1/processors/{processor_id}/config-presets/{preset_id}/activate",
        )

    async def delete_config_preset(
        self,
        processor_id: UUID,
        preset_id: UUID,
    ) -> dict[str, Any]:
        """Delete a processor config preset."""
        return await self._request(
            "DELETE",
            f"/api/v1/processors/{processor_id}/config-presets/{preset_id}",
        )
