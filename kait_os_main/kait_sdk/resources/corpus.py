"""
Corpus Resource (Neural Imprints)

API wrapper for corpus/neural imprint management.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from kait_os_main.kait_sdk.models import (
    NeuralImprint,
    NeuralImprintCreate,
    NeuralImprintUpdate,
)
from kait_os_main.kait_sdk.resources.base import BaseResource


class CorpusResource(BaseResource):
    """
    Neural Imprints (Corpus) API operations.

    Neural Imprints are knowledge embeddings attached to processors
    to provide additional context and expertise.
    """

    async def list(self, processor_id: UUID) -> list[NeuralImprint]:
        """
        List neural imprints for a processor.

        Args:
            processor_id: Processor ID

        Returns:
            List of NeuralImprint

        Example:
            >>> imprints = await client.corpus.list(processor_id)
            >>> for imprint in imprints:
            ...     print(f"{imprint.context_projection} {imprint.name}")
        """
        response = await self._request(
            "GET",
            f"/api/v1/corpus/{processor_id}/imprints",
        )
        return [NeuralImprint(**item) for item in response]

    async def create(
        self,
        processor_id: UUID,
        imprint_data: NeuralImprintCreate,
    ) -> NeuralImprint:
        """
        Create neural imprint.

        Args:
            processor_id: Processor ID
            imprint_data: Imprint creation data

        Returns:
            Created NeuralImprint

        Example:
            >>> from kait_os_main.kait_sdk.models import NeuralImprintCreate
            >>> imprint = await client.corpus.create(
            ...     processor_id,
            ...     NeuralImprintCreate(
            ...         imprint_type="knowledge",
            ...         name="Python Expertise",
            ...         content="Expert knowledge about Python..."
            ...     )
            ... )
        """
        response = await self._request(
            "POST",
            f"/api/v1/corpus/{processor_id}/imprints",
            json=imprint_data.model_dump(exclude_none=True),
        )
        return NeuralImprint(**response)

    async def update(
        self,
        processor_id: UUID,
        imprint_id: UUID,
        imprint_update: NeuralImprintUpdate,
    ) -> NeuralImprint:
        """
        Update neural imprint.

        Args:
            processor_id: Processor ID
            imprint_id: Imprint ID
            imprint_update: Update data

        Returns:
            Updated NeuralImprint
        """
        response = await self._request(
            "PUT",
            f"/api/v1/corpus/{processor_id}/imprints/{imprint_id}",
            json=imprint_update.model_dump(exclude_none=True),
        )
        return NeuralImprint(**response)

    async def delete(self, processor_id: UUID, imprint_id: UUID) -> None:
        """
        Delete neural imprint.

        Args:
            processor_id: Processor ID
            imprint_id: Imprint ID
        """
        await self._request("DELETE", f"/api/v1/corpus/{processor_id}/imprints/{imprint_id}")

    async def set_context_projection(
        self,
        processor_id: UUID,
        imprint_id: UUID,
        context_projection: str,
    ) -> NeuralImprint:
        """
        Set corpus default-context projection explicitly.

        Args:
            processor_id: Processor ID
            imprint_id: Imprint ID
            context_projection: One of ``content``, ``index``, or ``none``

        Returns:
            Updated NeuralImprint
        """
        response = await self._request(
            "PUT",
            f"/api/v1/corpus/{processor_id}/imprints/{imprint_id}",
            json={"context_projection": context_projection},
        )
        return NeuralImprint(**response)

    async def get_graph(self, processor_id: UUID) -> dict[str, Any]:
        """
        Fetch graph visualization data for a processor corpus.

        Args:
            processor_id: Processor ID

        Returns:
            Graph payload with nodes and edges
        """
        return await self._request("GET", f"/api/v1/corpus/{processor_id}/graph")

    async def list_edges(self, processor_id: UUID) -> list[dict[str, Any]]:
        """
        List all corpus edges for a processor.

        Args:
            processor_id: Processor ID

        Returns:
            List of edge records
        """
        response = await self._request("GET", f"/api/v1/corpus/{processor_id}/edges")
        if not isinstance(response, list):
            raise TypeError("Expected list response from /api/v1/corpus/{processor_id}/edges")
        return response

    async def create_edge(
        self,
        processor_id: UUID,
        source_id: UUID,
        target_id: UUID,
        relation_type: str,
        provenance: str = "manual",
        weight: float = 1.0,
        is_directed: bool = False,
    ) -> dict[str, Any]:
        """
        Create an edge between two corpus nodes.

        Args:
            processor_id: Processor ID
            source_id: Source imprint ID
            target_id: Target imprint ID
            relation_type: Edge relation type
            provenance: Edge origin (manual, wikilink, hierarchy, mined)
            weight: Relation weight
            is_directed: Whether edge is directed

        Returns:
            Created edge record
        """
        return await self._request(
            "POST",
            f"/api/v1/corpus/{processor_id}/edges",
            json={
                "source_id": str(source_id),
                "target_id": str(target_id),
                "relation_type": relation_type,
                "provenance": provenance,
                "weight": weight,
                "is_directed": is_directed,
            },
        )

    async def delete_edge(self, processor_id: UUID, edge_id: UUID) -> None:
        """
        Delete a corpus edge.

        Args:
            processor_id: Processor ID
            edge_id: Edge ID
        """
        await self._request("DELETE", f"/api/v1/corpus/{processor_id}/edges/{edge_id}")

    async def update_position(
        self,
        processor_id: UUID,
        imprint_id: UUID,
        x: float,
        y: float,
    ) -> NeuralImprint:
        """
        Update visual coordinates of a corpus node.

        Args:
            processor_id: Processor ID
            imprint_id: Imprint ID
            x: X position
            y: Y position

        Returns:
            Updated NeuralImprint
        """
        response = await self._request(
            "PUT",
            f"/api/v1/corpus/{processor_id}/imprints/{imprint_id}/position",
            json={"x": x, "y": y},
        )
        return NeuralImprint(**response)

    async def set_embed_enabled(
        self,
        processor_id: UUID,
        imprint_id: UUID,
        embed_enabled: bool,
        cascade: bool = False,
    ) -> NeuralImprint:
        """
        Set embedding enable/disable state for a node.

        Args:
            processor_id: Processor ID
            imprint_id: Imprint ID
            embed_enabled: Desired embedding state
            cascade: Apply same state to descendants when folder

        Returns:
            Updated NeuralImprint
        """
        response = await self._request(
            "PUT",
            f"/api/v1/corpus/{processor_id}/imprints/{imprint_id}/embed",
            json={"embed_enabled": embed_enabled, "cascade": cascade},
        )
        return NeuralImprint(**response)

    async def enable_embedding(self, processor_id: UUID, imprint_id: UUID) -> NeuralImprint:
        """
        Enable embedding on a corpus node.

        Args:
            processor_id: Processor ID
            imprint_id: Imprint ID

        Returns:
            Updated NeuralImprint
        """
        response = await self._request(
            "POST",
            f"/api/v1/corpus/{processor_id}/imprints/{imprint_id}/enable",
        )
        return NeuralImprint(**response)

    async def disable_embedding(self, processor_id: UUID, imprint_id: UUID) -> NeuralImprint:
        """
        Disable embedding on a corpus node.

        Args:
            processor_id: Processor ID
            imprint_id: Imprint ID

        Returns:
            Updated NeuralImprint
        """
        response = await self._request(
            "POST",
            f"/api/v1/corpus/{processor_id}/imprints/{imprint_id}/disable",
        )
        return NeuralImprint(**response)

    async def get_embed_stats(self, processor_id: UUID) -> dict[str, Any]:
        """
        Fetch embedding statistics for a processor corpus.

        Args:
            processor_id: Processor ID

        Returns:
            Embedding statistics payload
        """
        return await self._request("GET", f"/api/v1/corpus/{processor_id}/embed-stats")

    async def get_embedding_runtime(self, processor_id: UUID) -> dict[str, Any]:
        """Read the effective process-wide embedding provider/model projection."""
        return await self._request("GET", f"/api/v1/corpus/{processor_id}/embedding-runtime")

    async def reindex(self, processor_id: UUID) -> dict[str, Any]:
        """
        Reindex all embed-enabled corpus nodes for a processor.

        Args:
            processor_id: Processor ID

        Returns:
            Reindex operation result
        """
        return await self._request("POST", f"/api/v1/corpus/{processor_id}/reindex")

    async def reindex_imprint(self, processor_id: UUID, imprint_id: UUID) -> dict[str, Any]:
        """
        Reindex one corpus node.

        Args:
            processor_id: Processor ID
            imprint_id: Imprint ID

        Returns:
            Reindex operation result
        """
        return await self._request(
            "POST",
            f"/api/v1/corpus/{processor_id}/imprints/{imprint_id}/reindex",
        )

    async def sync_chromadb(self, processor_id: UUID) -> dict[str, Any]:
        """
        Synchronize ChromaDB vectors with corpus records.

        Args:
            processor_id: Processor ID

        Returns:
            Synchronization result
        """
        return await self._request("POST", f"/api/v1/corpus/{processor_id}/sync-chromadb")

    async def list_content_projection(self, processor_id: UUID) -> list[NeuralImprint]:
        """
        List corpus nodes projected into default context content.

        Args:
            processor_id: Processor ID

        Returns:
            List of content-projected NeuralImprint
        """
        response = await self._request("GET", f"/api/v1/corpus/{processor_id}/imprints/projection/content")
        if not isinstance(response, list):
            raise TypeError("Expected list response from /api/v1/corpus/{processor_id}/imprints/projection/content")
        return [NeuralImprint(**item) for item in response]

    async def move_imprints(
        self,
        processor_id: UUID,
        imprint_ids: list[UUID],
        target_folder_id: UUID | None = None,
    ) -> dict[str, Any]:
        """
        Move corpus nodes in folder hierarchy.

        Args:
            processor_id: Processor ID
            imprint_ids: Imprint IDs to move
            target_folder_id: Destination folder ID (None for root)

        Returns:
            Bulk move result
        """
        payload: dict[str, Any] = {"imprint_ids": [str(imprint_id) for imprint_id in imprint_ids]}
        payload["target_folder_id"] = str(target_folder_id) if target_folder_id is not None else None
        return await self._request(
            "POST",
            f"/api/v1/corpus/{processor_id}/imprints/move",
            json=payload,
        )

    async def upload_file(
        self,
        processor_id: UUID,
        filename: str,
        content: bytes,
        content_type: str | None = None,
    ) -> NeuralImprint:
        """
        Upload a file and ingest it as corpus node.

        Args:
            processor_id: Processor ID
            filename: File name
            content: File bytes
            content_type: Optional MIME type

        Returns:
            Created NeuralImprint

        Raises:
            APIError: The server returns HTTP 415 with a structured
                ``corpus_import_unsupported`` capability detail when the payload is
                binary, non-UTF-8, or requires an unavailable parser.
        """
        files = {"file": (filename, content, content_type or "application/octet-stream")}
        response = await self._request(
            "POST",
            f"/api/v1/corpus/{processor_id}/upload",
            files=files,
        )
        return NeuralImprint(**response)
