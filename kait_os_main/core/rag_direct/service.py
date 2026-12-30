"""
RAG Direct Service Layer

Provides UTCP tool functions and high-level service interface
for RAG operations.
"""

import base64
import binascii
import hashlib
import json
import logging
from typing import Any

from .base import ChunkingConfig
from .providers import get_rag_provider


class RAGService:
    """
    High-level service for RAG operations.

    Wraps provider management and provides convenient methods
    for common RAG tasks.
    """

    def __init__(self):
        self._providers = {}

    def get_provider(self, provider_name: str, api_key: str, **kwargs):
        """Get or create a provider instance"""
        key_fingerprint = hashlib.sha256(api_key.encode("utf-8")).hexdigest()
        try:
            options_payload = json.dumps(kwargs, sort_keys=True, separators=(",", ":"))
        except (TypeError, ValueError):
            # DB sessions and other runtime-scoped objects must never alias through
            # a process-wide provider cache.
            return get_rag_provider(provider_name, api_key=api_key, **kwargs)
        options_fingerprint = hashlib.sha256(options_payload.encode("utf-8")).hexdigest()
        cache_key = f"{provider_name}:{key_fingerprint}:{options_fingerprint}"
        if cache_key not in self._providers:
            self._providers[cache_key] = get_rag_provider(provider_name, api_key=api_key, **kwargs)
        return self._providers[cache_key]


# Singleton service instance
_service = RAGService()


def get_rag_service() -> RAGService:
    """Get the RAG service singleton"""
    return _service


# UTCP Tool Functions

logger = logging.getLogger(__name__)


def _public_error(code: str, message: str) -> dict[str, Any]:
    """Keep legacy string error/message keys; add machine-readable failure state."""
    return {"success": False, "status": "error", "error_code": code,
            "error": message, "message": message}


def _provider_error(operation: str) -> dict[str, Any]:
    # Called only from an exception handler. Never reflect provider exception
    # text (including ValueError) into public output or a retry instruction:
    # the external operation may already have taken effect.
    logger.exception("[RAG UTCP] %s failed", operation)
    return _public_error(
        "rag_provider_error",
        f"RAG {operation} failed. Check provider status and diagnostic logs before retrying.",
    )


async def utcp_create_rag_store(
    name: str,
    api_key: str,
    provider: str = "gemini",
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    UTCP tool: Create a new RAG store.

    Args:
        name: Display name for the store
        api_key: Provider API key
        provider: Registered RAG provider name (for example gemini, chroma, postgres_fts)
        metadata: Optional metadata for organization

    Returns:
        Store information dict
    """
    try:
        rag_provider = get_rag_provider(provider, api_key=api_key)
        store = await rag_provider.create_store(name=name, metadata=metadata)

        return {
            "store_id": store.id,
            "name": store.name,
            "status": store.status,
            "provider": provider,
            "message": f"Successfully created RAG store: {name}",
        }
    except Exception:
        return _provider_error("create_store")


async def utcp_upload_to_rag(
    store_id: str,
    content: str,
    filename: str,
    api_key: str,
    provider: str = "gemini",
    content_type: str = "text",
    custom_metadata: dict[str, Any] | None = None,
    chunking_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    UTCP tool: Upload content to a RAG store.

    Args:
        store_id: Target store ID
        content: Text content or base64-encoded file
        filename: Filename for the document
        api_key: Provider API key
        provider: Registered RAG provider name
        content_type: "text" or "base64"
        custom_metadata: Metadata for filtering
        chunking_config: Chunking configuration

    Returns:
        Document information dict
    """
    # Validate public input before provider construction or external mutation.
    if content_type not in ("text", "base64"):
        return _public_error("rag_invalid_content_type", "content_type must be 'text' or 'base64'.")
    if not isinstance(content, str):
        return _public_error("rag_invalid_content", "content must be a string containing text or base64.")
    try:
        content_bytes = (base64.b64decode(content, validate=True)
                         if content_type == "base64" else content.encode("utf-8"))
    except UnicodeEncodeError:
        return _public_error("rag_invalid_content", "content must contain valid UTF-8 encodable text.")
    except (binascii.Error, ValueError):
        return _public_error(
            "rag_invalid_base64",
            "content must be valid standard base64 with correct padding and no whitespace or non-alphabet characters.",
        )

    try:
        rag_provider = get_rag_provider(provider, api_key=api_key)

        # Parse chunking config if provided
        chunk_config = None
        if chunking_config:
            chunk_config = ChunkingConfig(
                max_tokens_per_chunk=chunking_config.get("max_tokens_per_chunk", 512),
                overlap_tokens=chunking_config.get("overlap_tokens", 50),
            )

        doc = await rag_provider.upload_document(
            store_id=store_id,
            content=content_bytes,
            filename=filename,
            metadata=custom_metadata,
            chunking_config=chunk_config,
        )

        return {
            "document_id": doc.id,
            "filename": doc.filename,
            "status": doc.status,
            "size_bytes": doc.size_bytes,
            "message": f"Successfully uploaded: {filename}",
        }
    except Exception:
        return _provider_error("upload")


async def utcp_rag_search(
    store_ids: str | list[str],
    query: str,
    api_key: str,
    provider: str = "gemini",
    model: str = "gemini-2.5-flash",
    metadata_filter: str | None = None,
    top_k: int = 5,
) -> dict[str, Any]:
    """
    UTCP tool: Search RAG stores and generate answers.

    Args:
        store_ids: Store ID(s) to search
        query: Search query
        api_key: Provider API key
        provider: Registered RAG provider name
        model: Model for search and answer generation (default: gemini-2.5-flash)
        metadata_filter: Metadata filter expression
        top_k: Number of results to return

    Returns:
        Search results with AI-generated answer
    """
    try:
        rag_provider = get_rag_provider(provider, api_key=api_key)

        # Always use search_with_generation for UTCP tool calls
        result = await rag_provider.search_with_generation(
            store_ids=store_ids,
            query=query,
            model=model,
            top_k=top_k,
            metadata_filter=metadata_filter,
        )

        return {
            "query": result.query,
            "answer": result.answer,
            "grounding_metadata": result.grounding_metadata,
        }
    except Exception:
        return _provider_error("search")


async def utcp_list_rag_stores(
    api_key: str,
    provider: str = "gemini",
) -> dict[str, Any]:
    """
    UTCP tool: List all RAG stores.

    Args:
        api_key: Provider API key
        provider: Registered RAG provider name

    Returns:
        List of stores dict
    """
    try:
        rag_provider = get_rag_provider(provider, api_key=api_key)
        stores = await rag_provider.list_stores()

        return {
            "stores": [s.to_dict() for s in stores],
            "count": len(stores),
        }
    except Exception:
        return _provider_error("list_stores")


async def utcp_delete_rag_store(
    store_id: str,
    api_key: str,
    provider: str = "gemini",
    force: bool = False,
) -> dict[str, Any]:
    """
    UTCP tool: Delete a RAG store.

    Args:
        store_id: Store ID to delete
        api_key: Provider API key
        provider: Registered RAG provider name
        force: Force delete even if not empty

    Returns:
        Deletion result dict
    """
    try:
        rag_provider = get_rag_provider(provider, api_key=api_key)
        success = await rag_provider.delete_store(store_id, force=force)

        return {
            "store_id": store_id,
            "deleted": success,
            "message": f"Store {store_id} deleted" if success else "Deletion failed",
        }
    except Exception:
        return _provider_error("delete_store")


async def utcp_import_file_to_rag(
    store_id: str,
    file_name: str,
    api_key: str,
    provider: str = "gemini",
    custom_metadata: dict[str, Any] | None = None,
    chunking_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    UTCP tool: Import an existing File (from Files API) into a RAG store.

    Use this when you've already uploaded a file via the Files API
    and want to import it into a File Search Store for RAG.

    Args:
        store_id: Target File Search Store ID
        file_name: File name from Files API (e.g., "files/abc-123")
        api_key: Provider API key
        provider: Registered RAG provider name
        custom_metadata: Metadata for filtering (key-value pairs)
        chunking_config: Chunking configuration

    Returns:
        Document information dict
    """
    try:
        rag_provider = get_rag_provider(provider, api_key=api_key)

        # Parse chunking config if provided
        chunk_config = None
        if chunking_config:
            chunk_config = ChunkingConfig(
                max_tokens_per_chunk=chunking_config.get("max_tokens_per_chunk", 512),
                overlap_tokens=chunking_config.get("overlap_tokens", 50),
            )

        doc = await rag_provider.import_file(
            store_id=store_id,
            file_name=file_name,
            metadata=custom_metadata,
            chunking_config=chunk_config,
        )

        return {
            "document_id": doc.id,
            "store_id": doc.store_id,
            "filename": doc.filename,
            "status": doc.status,
            "message": f"Successfully imported: {file_name}",
        }
    except Exception:
        return _provider_error("import_file")


async def utcp_get_rag_document(
    store_id: str,
    document_id: str,
    api_key: str,
    provider: str = "gemini",
) -> dict[str, Any]:
    """
    UTCP tool: Get information about a specific document.

    Args:
        store_id: File Search Store ID
        document_id: Document ID
        api_key: Provider API key
        provider: Registered RAG provider name

    Returns:
        Document information dict
    """
    try:
        rag_provider = get_rag_provider(provider, api_key=api_key)
        doc = await rag_provider.get_document(store_id=store_id, document_id=document_id)

        if doc:
            return {
                "document_id": doc.id,
                "store_id": doc.store_id,
                "filename": doc.filename,
                "status": doc.status,
                "size_bytes": doc.size_bytes,
                "metadata": doc.metadata,
                "created_at": doc.created_at.isoformat() if doc.created_at else None,
            }
        else:
            result = _public_error("rag_document_not_found", f"Document {document_id} not found in store {store_id}")
            result["error"] = "Document not found"
            return result
    except Exception:
        return _provider_error("get_document")
