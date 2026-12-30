"""
Embedding Direct - Unified Embedding Interface

Provider-agnostic embedding abstraction layer.

Supported Providers:
- OpenAI (text-embedding-3-small, text-embedding-3-large, ada-002)
- Voyage AI (voyage-3.5, voyage-3-large, voyage-code-3, ...)

Planned (not yet implemented):
- Cohere (embed-multilingual-v3.0)
- Google Vertex AI (textembedding-gecko)
- HuggingFace (sentence-transformers, local)
- Jina AI
- BGE (BAAI, local)

Usage:
    from kait_os_main.core.embedding_direct import DirectEmbedding

    embedder = DirectEmbedding(provider="openai", config={
        "api_key": "sk-...",
        "model": "text-embedding-3-small",
        "dimensions": 512  # Optional dimension reduction
    })
    vector = await embedder.embed_query("user query")
    vectors = await embedder.embed_documents(["doc1", "doc2"])
"""

from .base import BaseEmbeddingProvider, EmbeddingResult
from .embedding import DirectEmbedding
from .providers import get_embedding_provider, list_embedding_providers
from .scope import (
    EmbeddingIdentity,
    EmbeddingScope,
    resolve_embedding_identity,
    scoped_collection_name,
)

__all__ = [
    "BaseEmbeddingProvider",
    "EmbeddingResult",
    "DirectEmbedding",
    "get_embedding_provider",
    "list_embedding_providers",
    "EmbeddingIdentity",
    "EmbeddingScope",
    "resolve_embedding_identity",
    "scoped_collection_name",
]
