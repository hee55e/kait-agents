"""
ChromaDB RAG Provider

Uses KAIT's internal memory module for ChromaDB-based vector search.
Operates in MANUAL mode - returns chunks for manual context injection.

This provider bridges the gap between:
- rag_direct (usage layer - "how to use data")
- memory (schema layer - "intelligent memory specification")
- embedding_direct (model layer - "which embedding model")

Chain: corpus_filter -> DirectRAG -> ChromaProvider -> memory -> embedding_direct
"""

import logging
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from ...base import (
    BaseRAGProvider,
    ChunkingConfig,
    RAGChunk,
    RAGDocument,
    RAGMode,
    RAGResult,
    RAGStore,
)

logger = logging.getLogger(__name__)


class ChromaRAGProvider(BaseRAGProvider):
    """
    ChromaDB-based RAG provider using KAIT's memory module.

    This provider uses the internal memory module which provides:
    - Intelligent chunking (Contextual Retrieval)
    - Multi-query retrieval with RRF
    - Quality scoring and metrics
    - Metacognitive search capabilities

    Unlike external providers (Gemini, OpenAI), this uses local ChromaDB
    with KAIT's embedding_direct for vector embeddings.
    """

    def __init__(
        self,
        api_key: str = "",  # Not used for local ChromaDB
        db: AsyncSession | None = None,
        persist_directory: str | None = None,
        **kwargs,
    ):
        """
        Initialize ChromaDB RAG Provider.

        Args:
            api_key: Not used (kept for interface compatibility)
            db: SQLAlchemy async session for database operations
            persist_directory: ChromaDB persist directory (uses Config default if None)
            **kwargs: Additional configuration
        """
        super().__init__(api_key, **kwargs)
        self.db = db
        self._persist_directory = persist_directory

    @property
    def provider_name(self) -> str:
        return "chroma"

    @property
    def mode(self) -> RAGMode:
        return RAGMode.MANUAL

    @property
    def supports_answer_generation(self) -> bool:
        return False  # ChromaDB is just vector search, no LLM

    @property
    def supports_metadata_filter(self) -> bool:
        return True

    def _get_persist_dir(self) -> str:
        """Get ChromaDB persist directory"""
        if self._persist_directory:
            return self._persist_directory
        from kait_os_main.core.config import Config

        return Config.CHROMA_PERSIST_DIR

    # Store Management

    async def create_store(self, name: str, metadata: dict[str, Any] | None = None, **kwargs) -> RAGStore:
        """
        Create a new ChromaDB collection.

        Note: ChromaDB collections are created lazily on first use.
        This method just returns a store representation.
        """
        from kait_os_main.core.memory.store.chroma_store import ChromaStore

        persist_dir = self._get_persist_dir()
        ChromaStore(collection_name=name, persist_directory=persist_dir)

        return RAGStore(
            id=name,
            name=name,
            provider=self.provider_name,
            status="active",
            metadata=metadata or {},
            created_at=datetime.utcnow(),
        )

    async def get_store(self, store_id: str) -> RAGStore | None:
        """Get store by ID (collection name)"""
        from kait_os_main.core.memory.store.chroma_store import ChromaStore

        try:
            persist_dir = self._get_persist_dir()
            store = ChromaStore(collection_name=store_id, persist_directory=persist_dir)
            count = await store.count()

            return RAGStore(
                id=store_id,
                name=store_id,
                provider=self.provider_name,
                status="active",
                document_count=count,
                metadata={},
            )
        except Exception as e:
            logger.warning(f"[ChromaProvider] Failed to get store {store_id}: {e}")
            return None

    async def list_stores(self) -> list[RAGStore]:
        """List all ChromaDB collections"""
        # ChromaDB doesn't have a direct way to list collections
        # via our ChromaStore wrapper. Return known stores.
        from kait_os_main.core.memory.store.chroma_store import (
            get_corpus_store,
            get_graph_store,
            get_processor_store,
        )

        persist_dir = self._get_persist_dir()
        stores = []

        store_factories = [
            ("kait_graphs", get_graph_store),
            ("kait_processors", get_processor_store),
            ("kait_corpus", get_corpus_store),
        ]

        for name, factory in store_factories:
            try:
                store = factory(persist_dir)
                count = await store.count()
                stores.append(
                    RAGStore(
                        id=name,
                        name=name,
                        provider=self.provider_name,
                        status="active",
                        document_count=count,
                    )
                )
            except Exception as e:
                logger.debug(f"[ChromaProvider] Store {name} not accessible: {e}")

        return stores

    async def delete_store(self, store_id: str, force: bool = False) -> bool:
        """Delete a ChromaDB collection"""
        # ChromaDB collection deletion is not directly supported
        # via our ChromaStore wrapper. Would need chromadb client access.
        logger.warning(f"[ChromaProvider] delete_store not implemented for {store_id}")
        return False

    # Document Management

    async def upload_document(
        self,
        store_id: str,
        content: str | bytes,
        filename: str,
        content_type: str = "text/plain",
        metadata: dict[str, Any] | None = None,
        chunking_config: ChunkingConfig | None = None,
    ) -> RAGDocument:
        """
        Upload and index a document.

        For ChromaDB, this uses the memory module's indexing pipeline.
        """
        from kait_os_main.core.memory.embedding import VectorService
        from kait_os_main.core.memory.store.chroma_store import get_corpus_store

        if isinstance(content, bytes):
            content = content.decode("utf-8")

        persist_dir = self._get_persist_dir()
        store = get_corpus_store(persist_dir)
        vector_service = VectorService()

        # Generate embedding
        embedding = await vector_service.embed_text(content)

        # Prepare metadata
        doc_metadata = metadata or {}
        doc_metadata["filename"] = filename
        doc_metadata["content_type"] = content_type

        # Add to store
        doc_id = f"{store_id}_{filename}"
        await store.add(ids=[doc_id], embeddings=[embedding], metadatas=[doc_metadata], documents=[content])

        return RAGDocument(
            id=doc_id,
            store_id=store_id,
            filename=filename,
            status="indexed",
            size_bytes=len(content.encode("utf-8")),
            metadata=doc_metadata,
            created_at=datetime.utcnow(),
        )

    async def list_documents(self, store_id: str) -> list[RAGDocument]:
        """List documents in a store"""
        # ChromaDB doesn't have a direct document listing API
        # This would require iterating through the collection
        logger.warning(f"[ChromaProvider] list_documents not fully implemented for {store_id}")
        return []

    async def delete_document(self, store_id: str, document_id: str) -> bool:
        """Delete a document from store"""
        from kait_os_main.core.memory.store.chroma_store import get_corpus_store

        try:
            persist_dir = self._get_persist_dir()
            store = get_corpus_store(persist_dir)
            await store.delete([document_id])
            return True
        except Exception as e:
            logger.error(f"[ChromaProvider] Failed to delete document: {e}")
            return False

    # Search Operations

    async def search(
        self,
        store_ids: str | list[str],
        query: str,
        top_k: int = 5,
        metadata_filter: str | None = None,
        user_id: UUID | None = None,
        processor_id: UUID | None = None,
        processor_ids: list[UUID] | None = None,
        use_query_expansion: bool = True,
        **kwargs,
    ) -> RAGResult:
        """
        Search ChromaDB for relevant content.

        Uses the memory module's SimilaritySearcher for intelligent search.

        Args:
            store_ids: Collection name(s) to search
            query: Search query
            top_k: Number of results to return
            metadata_filter: Optional metadata filter (ChromaDB where clause)
            user_id: User ID for filtering (required for corpus search)
            processor_id: Processor ID for filtering
            processor_ids: Explicit processor allowlist for user-scope corpus search
            use_query_expansion: Whether to use multi-query retrieval
            **kwargs: Additional search options

        Returns:
            RAGResult with chunks for manual context injection
        """
        if not self.db:
            logger.warning("[ChromaProvider] No database session provided, search limited")
            return RAGResult(mode=RAGMode.MANUAL, query=query, chunks=[])

        if not user_id:
            logger.warning("[ChromaProvider] No user_id provided, cannot search")
            return RAGResult(mode=RAGMode.MANUAL, query=query, chunks=[])

        from kait_os_main.core.memory.retrievers.similarity_search import SimilaritySearcher

        searcher = SimilaritySearcher(self.db)

        try:
            # Use corpus search for now (most common use case)
            results = await searcher.search_corpus(
                query=query,
                user_id=user_id,
                processor_id=processor_id,
                processor_ids=processor_ids,
                top_k=top_k,
                use_query_expansion=use_query_expansion,
                include_full_content=True,
                deduplicate_by_imprint=True,
            )

            # Convert to RAGChunks
            chunks = []
            for r in results:
                content = r.get("content") or r.get("block_text") or r.get("snippet", "")
                chunks.append(
                    RAGChunk(
                        content=content,
                        score=r.get("final_score", r.get("similarity", 0.0)),
                        document_id=str(r.get("imprint_id", r.get("id", ""))),
                        filename=r.get("name", "Unknown"),
                        metadata={
                            "processor_id": r.get("processor_id"),
                            "imprint_type": r.get("imprint_type"),
                            "node_type": r.get("node_type"),
                            "folder": r.get("folder"),
                            "header_path": r.get("header_path", []),
                            "depth": r.get("depth"),
                            "similarity": r.get("similarity"),
                            "rrf_score": r.get("rrf_score"),
                        },
                    )
                )

            return RAGResult(
                mode=RAGMode.MANUAL,
                query=query,
                chunks=chunks,
            )

        except Exception as e:
            logger.error(f"[ChromaProvider] Search failed: {e}")
            return RAGResult(mode=RAGMode.MANUAL, query=query, chunks=[])

    async def unified_search(
        self,
        query: str,
        user_id: UUID,
        domains: list[str] | None = None,
        filters: dict[str, dict[str, Any]] | None = None,
        top_k: int = 10,
    ) -> dict[str, RAGResult]:
        """
        Perform unified search across multiple domains (corpus, session, graph).

        Args:
            query: Search query
            user_id: User ID
            domains: Domains to search (default: all)
            filters: Domain-specific filters
            top_k: Results per domain

        Returns:
            Dictionary of domain -> RAGResult
        """
        if not self.db:
            return {}

        from kait_os_main.core.memory.retrievers.similarity_search import SimilaritySearcher

        searcher = SimilaritySearcher(self.db)

        try:
            unified_results = await searcher.unified_search(
                query=query,
                user_id=user_id,
                domains=domains,
                filters=filters,
                top_k=top_k,
            )

            # Convert to RAGResults per domain
            results = {}
            for domain in ["corpus", "session", "graph"]:
                domain_results = unified_results.get(domain, [])
                chunks = []
                for r in domain_results:
                    content = r.get("content") or r.get("snippet", "")
                    chunks.append(
                        RAGChunk(
                            content=content,
                            score=r.get("final_score", r.get("similarity", 0.0)),
                            document_id=str(r.get("id", "")),
                            filename=r.get("name", "Unknown"),
                            metadata=r,
                        )
                    )

                results[domain] = RAGResult(
                    mode=RAGMode.MANUAL,
                    query=query,
                    chunks=chunks,
                )

            return results

        except Exception as e:
            logger.error(f"[ChromaProvider] Unified search failed: {e}")
            return {}
