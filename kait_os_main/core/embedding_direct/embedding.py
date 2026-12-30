"""
Direct Embedding - Unified embedding interface

Provides a consistent API for embedding text using various providers.
Currently supported: OpenAI, Voyage AI, DoubleZero Billing AI
"""

from typing import Any

from .base import EmbeddingResult
from .providers import get_embedding_provider, list_embedding_providers


class DirectEmbedding:
    """
    Unified embedding interface supporting multiple providers.

    Usage:
        embedder = DirectEmbedding(provider="openai", config={
            "api_key": "sk-...",
            "model": "text-embedding-3-small",
            "dimensions": 512  # Optional: reduce dimensions
        })
        vector = await embedder.embed_query("search query")
        vectors = await embedder.embed_documents(["doc1", "doc2"])

    Supported Providers:
        - openai: text-embedding-3-small, text-embedding-3-large, ada-002
        - voyage: voyage-3.5, voyage-3-large, voyage-code-3, voyage-law-2
        - doublezero: gemini-embedding (3072 dimensions, 2048-token input limit)
    """

    def __init__(self, provider: str, config: dict[str, Any] | None = None):
        self.provider_name = provider.lower()
        self.config = config or {}
        self.provider = get_embedding_provider(provider, self.config)

    async def embed_query(self, text: str, **kwargs) -> list[float]:
        """Embed a single query text"""
        return await self.provider.embed_query(text, **kwargs)

    async def embed_documents(self, texts: list[str], **kwargs) -> list[list[float]]:
        """Embed multiple documents in batch"""
        return await self.provider.embed_documents(texts, **kwargs)

    async def embed_with_metadata(self, texts: list[str], **kwargs) -> EmbeddingResult:
        """Embed documents and return full result with usage metadata"""
        if hasattr(self.provider, "embed_with_metadata"):
            return await self.provider.embed_with_metadata(texts, **kwargs)
        # Fallback for providers without metadata support
        embeddings = await self.provider.embed_documents(texts, **kwargs)
        return EmbeddingResult(
            embeddings=embeddings,
            model=getattr(self.provider, "model", "unknown"),
            dimensions=len(embeddings[0]) if embeddings else 0,
        )

    def get_dimensions(self) -> int:
        """Get embedding vector dimensions"""
        return self.provider.get_dimensions()

    @staticmethod
    def list_providers() -> list:
        """List available embedding providers"""
        return list_embedding_providers()
