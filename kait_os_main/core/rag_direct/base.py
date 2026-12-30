"""
Base interfaces for RAG Direct providers.

Defines the abstraction layer for RAG/vector store backends,
supporting both LLM-integrated tools and manual query patterns.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any


class RAGMode(str, Enum):
    """RAG provider operation mode"""

    LLM_TOOL = "llm_tool"  # Provider returns tool config for LLM integration
    MANUAL = "manual"  # Provider returns chunks for manual context injection


@dataclass
class ChunkingConfig:
    """Configuration for document chunking"""

    strategy: str = "whitespace"  # whitespace, sentence, semantic
    max_tokens_per_chunk: int = 512
    overlap_tokens: int = 50

    def to_dict(self) -> dict[str, Any]:
        return {
            "strategy": self.strategy,
            "max_tokens_per_chunk": self.max_tokens_per_chunk,
            "overlap_tokens": self.overlap_tokens,
        }


@dataclass
class RAGStore:
    """Represents a RAG/vector store"""

    id: str
    name: str
    provider: str
    status: str = "active"
    document_count: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "provider": self.provider,
            "status": self.status,
            "document_count": self.document_count,
            "metadata": self.metadata,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


@dataclass
class RAGDocument:
    """Represents a document in a RAG store"""

    id: str
    store_id: str
    filename: str
    status: str = "indexed"
    size_bytes: int = 0
    chunk_count: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "store_id": self.store_id,
            "filename": self.filename,
            "status": self.status,
            "size_bytes": self.size_bytes,
            "chunk_count": self.chunk_count,
            "metadata": self.metadata,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


@dataclass
class RAGChunk:
    """A chunk of content from search results"""

    content: str
    score: float
    document_id: str
    filename: str
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "content": self.content,
            "score": self.score,
            "document_id": self.document_id,
            "filename": self.filename,
            "metadata": self.metadata,
        }


@dataclass
class RAGResult:
    """
    Result from RAG search operation.

    Supports two modes:
    - LLM_TOOL: Returns tool_config for LLM to use directly
    - MANUAL: Returns chunks for manual context injection
    """

    mode: RAGMode
    query: str

    # For MANUAL mode - direct chunk results
    chunks: list[RAGChunk] = field(default_factory=list)

    # For LLM_TOOL mode - tool configuration for LLM
    tool_config: dict[str, Any] | None = None

    # Optional generated answer (if provider supports it)
    answer: str | None = None

    # Grounding/citation metadata
    grounding_metadata: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode.value,
            "query": self.query,
            "chunks": [c.to_dict() for c in self.chunks],
            "tool_config": self.tool_config,
            "answer": self.answer,
            "grounding_metadata": self.grounding_metadata,
        }

    def get_context_text(self, max_chunks: int = 5) -> str:
        """Get formatted context text for manual injection"""
        if self.mode == RAGMode.LLM_TOOL:
            return ""

        chunks = self.chunks[:max_chunks]
        context_parts = []
        for i, chunk in enumerate(chunks, 1):
            context_parts.append(f"[{i}] {chunk.filename}:\n{chunk.content}")

        return "\n\n".join(context_parts)


class BaseRAGProvider(ABC):
    """
    Abstract base class for RAG/vector store providers.

    Implementations should handle:
    - Store lifecycle (create, list, delete)
    - Document management (upload, list, delete)
    - Search operations
    """

    def __init__(self, api_key: str, **kwargs):
        self.api_key = api_key
        self.config = kwargs

    @property
    @abstractmethod
    def provider_name(self) -> str:
        """Unique identifier for this provider"""
        pass

    @property
    @abstractmethod
    def mode(self) -> RAGMode:
        """The operation mode this provider supports"""
        pass

    @property
    def supports_answer_generation(self) -> bool:
        """Whether provider can generate answers from search results"""
        return False

    @property
    def supports_metadata_filter(self) -> bool:
        """Whether provider supports metadata-based filtering"""
        return False

    # Store Management

    @abstractmethod
    async def create_store(self, name: str, metadata: dict[str, Any] | None = None, **kwargs) -> RAGStore:
        """Create a new RAG store"""
        pass

    @abstractmethod
    async def get_store(self, store_id: str) -> RAGStore | None:
        """Get store by ID"""
        pass

    @abstractmethod
    async def list_stores(self) -> list[RAGStore]:
        """List all stores"""
        pass

    @abstractmethod
    async def delete_store(self, store_id: str, force: bool = False) -> bool:
        """Delete a store"""
        pass

    # Document Management

    @abstractmethod
    async def upload_document(
        self,
        store_id: str,
        content: str | bytes,
        filename: str,
        content_type: str = "text/plain",
        metadata: dict[str, Any] | None = None,
        chunking_config: ChunkingConfig | None = None,
    ) -> RAGDocument:
        """Upload and index a document"""
        pass

    @abstractmethod
    async def list_documents(self, store_id: str) -> list[RAGDocument]:
        """List documents in a store"""
        pass

    @abstractmethod
    async def delete_document(self, store_id: str, document_id: str) -> bool:
        """Delete a document from store"""
        pass

    # Search Operations

    @abstractmethod
    async def search(
        self, store_ids: str | list[str], query: str, top_k: int = 5, metadata_filter: str | None = None, **kwargs
    ) -> RAGResult:
        """
        Search for relevant content.

        Returns RAGResult with either:
        - chunks (MANUAL mode) - for direct context injection
        - tool_config (LLM_TOOL mode) - for LLM tool integration
        """
        pass

    async def search_with_generation(
        self,
        store_ids: str | list[str],
        query: str,
        model: str,
        top_k: int = 5,
        metadata_filter: str | None = None,
        **kwargs,
    ) -> RAGResult:
        """
        Search and generate answer using retrieved context.

        Default implementation falls back to basic search.
        Providers with native answer generation should override.
        """
        return await self.search(
            store_ids=store_ids, query=query, top_k=top_k, metadata_filter=metadata_filter, **kwargs
        )

    # Utility Methods

    def get_tool_spec(self, store_ids: str | list[str]) -> dict[str, Any]:
        """
        Get tool specification for LLM integration.

        Only applicable for LLM_TOOL mode providers.
        """
        if self.mode != RAGMode.LLM_TOOL:
            raise NotImplementedError(f"{self.provider_name} uses MANUAL mode and doesn't provide tool specs")
        raise NotImplementedError("Subclass must implement get_tool_spec")
