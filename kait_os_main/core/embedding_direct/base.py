"""
Base Embedding Provider Interface
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any


@dataclass
class EmbeddingResult:
    """Unified embedding result structure"""

    embeddings: list[list[float]]  # List of vectors
    model: str
    dimensions: int
    usage: dict[str, int] | None = None  # tokens used
    metadata: dict[str, Any] | None = None


class BaseEmbeddingProvider(ABC):
    """Abstract base class for embedding providers"""

    def __init__(self, config: dict[str, Any]):
        self.config = config
        self.api_key = config.get("api_key")
        self.model = config.get("model")
        self.dimensions = config.get("dimensions")  # Some models support variable dims

    @abstractmethod
    async def embed_query(self, text: str, **kwargs) -> list[float]:
        """
        Embed a single query text
        Typically adds instruction prefix for retrieval queries
        """
        pass

    @abstractmethod
    async def embed_documents(self, texts: list[str], **kwargs) -> list[list[float]]:
        """
        Embed multiple documents in batch
        More efficient than calling embed_query multiple times
        """
        pass

    def get_dimensions(self) -> int:
        """Get embedding vector dimensions"""
        return self.dimensions or self._default_dimensions()

    def _default_dimensions(self) -> int:
        """Default dimensions for this provider (override in subclasses)"""
        return 1536  # OpenAI ada-002 default

    def supports_batching(self) -> bool:
        """Check if provider supports batch embedding"""
        return True  # Most providers support batching

    def max_batch_size(self) -> int:
        """Maximum texts per batch request"""
        return 100  # Override in subclasses

    def max_text_length(self) -> int:
        """Maximum text length (in tokens)"""
        return 8191  # OpenAI default, override in subclasses
