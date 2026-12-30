"""
RAG Direct - Retrieval Augmented Generation Infrastructure

Provides abstracted interface for various RAG/vector store backends.
Supports both LLM-integrated search paths and manual query patterns through the
providers currently registered in `core/rag_direct/providers/`.

Usage:
    from kait_os_main.core.rag_direct import DirectRAG

    # Unified interface (recommended)
    rag = DirectRAG(provider="gemini", api_key="...")
    context = await rag.get_context("query", store_ids=["store-123"])

    # Or use a registered provider directly (deprecated)
    provider = get_rag_provider("gemini", api_key="...")
    result = await provider.search("store-123", "query")
"""

from .base import (
    BaseRAGProvider,
    ChunkingConfig,
    RAGChunk,
    RAGDocument,
    RAGMode,
    RAGResult,
    RAGStore,
)
from .providers import get_rag_provider, list_rag_providers
from .rag import DirectRAG

__all__ = [
    # Entry Class (recommended)
    "DirectRAG",
    # Base classes
    "BaseRAGProvider",
    "RAGStore",
    "RAGDocument",
    "RAGChunk",
    "RAGResult",
    "RAGMode",
    "ChunkingConfig",
    # Provider functions (deprecated compatible)
    "get_rag_provider",
    "list_rag_providers",
]
