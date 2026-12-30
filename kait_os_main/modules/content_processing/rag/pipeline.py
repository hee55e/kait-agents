"""
Complete RAG Pipeline: Search → Crawl → Extract → Chunk → Store → Retrieve
"""

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ..chunkers.document_chunker import ChunkingStrategy, DocumentChunk, DocumentChunker
from ..extractors.advanced_web_crawler import AdvancedWebCrawler, CrawlerBackend
from ..extractors.web_content import ContentExtractor

logger = logging.getLogger(__name__)


@dataclass
class RAGDocument:
    """Document ready for RAG processing"""

    doc_id: str
    url: str
    title: str
    chunks: list[DocumentChunk]
    metadata: dict[str, Any]
    extracted_at: datetime
    total_tokens: int


class RAGPipeline:
    """
    Complete RAG pipeline for web content
    """

    def __init__(
        self,
        chunk_size: int = 1000,
        chunk_overlap: int = 200,
        chunking_strategy: ChunkingStrategy = ChunkingStrategy.RECURSIVE,
        crawler_backend: CrawlerBackend | None = None,
        extraction_method: str | None = None,
    ):
        """
        Initialize RAG pipeline

        Args:
            chunk_size: Target chunk size
            chunk_overlap: Overlap between chunks
            chunking_strategy: How to split documents
            crawler_backend: Preferred crawler backend
            extraction_method: Preferred extraction method
        """
        self.crawler = AdvancedWebCrawler(backend=crawler_backend)
        self.extractor = ContentExtractor(prefer_method=extraction_method)
        self.chunker = DocumentChunker(chunk_size=chunk_size, chunk_overlap=chunk_overlap, strategy=chunking_strategy)

        # Vector store would be initialized here
        self.vector_store = None  # Placeholder for vector DB

    async def process_search_results(
        self, search_results: list[dict[str, str]], max_pages: int = 10, force_js_rendering: bool = False
    ) -> list[RAGDocument]:
        """
        Process search results through complete RAG pipeline

        Args:
            search_results: List of search results with 'url' and 'title'
            max_pages: Maximum pages to process
            force_js_rendering: Force JavaScript rendering for all pages

        Returns:
            List of processed RAG documents
        """
        # Limit to max_pages
        urls_to_process = [result["url"] for result in search_results[:max_pages] if "url" in result]

        logger.debug(f"Processing {len(urls_to_process)} URLs through RAG pipeline")

        # Step 1: Crawl all URLs
        crawled_content = await self.crawler.batch_fetch(urls_to_process, max_concurrent=5, force_js=force_js_rendering)

        # Step 2: Extract content from HTML
        extracted_documents = []

        for url, html in crawled_content.items():
            if not html:
                logger.warning(f"No content fetched for {url}")
                continue

            try:
                content = await self.extractor.extract(
                    html=html,
                    url=url,
                    include_links=False,  # Don't need links for RAG
                    include_images=False,  # Don't need images for RAG
                )
                extracted_documents.append(content)
            except Exception as e:
                logger.error(f"Failed to extract content from {url}: {e}")

        # Step 3: Chunk documents
        logger.info("Step 3: Chunking documents...")
        rag_documents = []

        for doc in extracted_documents:
            if not doc.text or len(doc.text) < 100:
                logger.warning(f"Skipping {doc.url} - insufficient content")
                continue

            try:
                # Create metadata for chunks
                chunk_metadata = {
                    "url": doc.url,
                    "title": doc.title,
                    "author": doc.author,
                    "publish_date": doc.publish_date,
                    "extraction_method": doc.extraction_method,
                    "language": doc.language,
                }

                # Chunk the document
                chunks = self.chunker.chunk_document(text=doc.text, metadata=chunk_metadata)

                # Create RAG document
                doc_id = self._generate_doc_id(doc.url)
                total_tokens = self.chunker.estimate_tokens(doc.text)

                rag_doc = RAGDocument(
                    doc_id=doc_id,
                    url=doc.url,
                    title=doc.title or "Untitled",
                    chunks=chunks,
                    metadata=chunk_metadata,
                    extracted_at=datetime.now(),
                    total_tokens=total_tokens,
                )

                rag_documents.append(rag_doc)

            except Exception as e:
                logger.error(f"Failed to chunk document from {doc.url}: {e}")

        logger.info(
            f"Processed {len(rag_documents)} documents with {sum(len(d.chunks) for d in rag_documents)} total chunks"
        )

        # Step 4: Store in vector database (placeholder)
        if self.vector_store:
            await self._store_in_vector_db(rag_documents)

        return rag_documents

    async def process_single_url(self, url: str, force_js: bool = False) -> RAGDocument | None:
        """
        Process a single URL through RAG pipeline

        Args:
            url: URL to process
            force_js: Force JavaScript rendering

        Returns:
            Processed RAG document or None if failed
        """
        results = await self.process_search_results(
            [{"url": url, "title": ""}], max_pages=1, force_js_rendering=force_js
        )

        return results[0] if results else None

    def _generate_doc_id(self, url: str) -> str:
        """Generate unique document ID"""
        import hashlib

        return hashlib.md5(url.encode(), usedforsecurity=False).hexdigest()[:16]

    async def _store_in_vector_db(self, documents: list[RAGDocument]):
        """
        Store documents in vector database
        This is a placeholder - implement with your vector DB of choice
        (ChromaDB, Pinecone, Weaviate, Qdrant, etc.)
        """
        # Example structure for vector storage
        for doc in documents:
            for chunk in doc.chunks:
                # Generate embedding for chunk
                # embedding = await self.generate_embedding(chunk.content)

                # Store in vector DB
                # self.vector_store.add(
                #     id=chunk.chunk_id,
                #     embedding=embedding,
                #     metadata={
                #         **chunk.metadata,
                #         "chunk_index": chunk.chunk_index,
                #         "doc_id": doc.doc_id
                #     },
                #     text=chunk.content
                # )
                pass

    async def search_and_retrieve(
        self, query: str, search_engine: str = "duckduckgo", max_results: int = 5, max_chunks_per_doc: int = 3
    ) -> list[dict[str, Any]]:
        """
        Complete RAG flow: Search → Process → Retrieve relevant chunks

        Args:
            query: Search query
            search_engine: Which search engine to use
            max_results: Maximum search results to process
            max_chunks_per_doc: Maximum chunks to return per document

        Returns:
            List of relevant chunks with metadata
        """
        # Step 1: Web search (using existing web_search tool)
        # This would integrate with your existing web_search implementation
        search_results = []  # Placeholder

        # Step 2: Process search results
        rag_documents = await self.process_search_results(search_results, max_pages=max_results)

        # Step 3: Find most relevant chunks
        # In production, this would use vector similarity search
        relevant_chunks = []

        for doc in rag_documents:
            # Simple relevance scoring (replace with vector search)
            scored_chunks = []
            query_lower = query.lower()

            for chunk in doc.chunks:
                # Simple keyword matching (replace with embedding similarity)
                score = sum(1 for word in query_lower.split() if word in chunk.content.lower())
                scored_chunks.append((score, chunk))

            # Sort by score and take top chunks
            scored_chunks.sort(key=lambda x: x[0], reverse=True)

            for score, chunk in scored_chunks[:max_chunks_per_doc]:
                if score > 0:
                    relevant_chunks.append(
                        {
                            "content": chunk.content,
                            "score": score,
                            "url": doc.url,
                            "title": doc.title,
                            "chunk_index": chunk.chunk_index,
                            "total_chunks": chunk.total_chunks,
                            "metadata": chunk.metadata,
                        }
                    )

        # Sort all chunks by relevance
        relevant_chunks.sort(key=lambda x: x["score"], reverse=True)

        return relevant_chunks

    def format_for_llm(self, chunks: list[dict[str, Any]]) -> str:
        """
        Format retrieved chunks for LLM context

        Args:
            chunks: List of relevant chunks

        Returns:
            Formatted string for LLM context
        """
        formatted_parts = []

        for i, chunk in enumerate(chunks, 1):
            formatted_parts.append(f"[Source {i}]")
            formatted_parts.append(f"Title: {chunk['title']}")
            formatted_parts.append(f"URL: {chunk['url']}")
            formatted_parts.append(f"Chunk: {chunk['chunk_index'] + 1}/{chunk['total_chunks']}")
            formatted_parts.append(f"Content:\n{chunk['content']}")
            formatted_parts.append("-" * 40)

        return "\n".join(formatted_parts)


# Integration with existing UTCP tool
async def enhanced_web_search_with_rag(
    query: str, use_rag: bool = True, max_results: int = 5, chunk_size: int = 1000, **kwargs
) -> str:
    """
    Enhanced web search with full RAG pipeline

    This function can be integrated into your UTCP manual as a new tool
    """
    if not use_rag:
        # Fallback to simple search
        return f"Simple search results for: {query}"

    # Initialize RAG pipeline
    pipeline = RAGPipeline(chunk_size=chunk_size, chunk_overlap=200, chunking_strategy=ChunkingStrategy.RECURSIVE)

    # Get search results (integrate with your web_search tool)
    # For now, using placeholder
    search_results = [
        {"url": "https://example.com/1", "title": "Example 1"},
        {"url": "https://example.com/2", "title": "Example 2"},
    ]

    # Process through RAG pipeline
    rag_documents = await pipeline.process_search_results(search_results, max_pages=max_results)

    # Format for response
    result_parts = [f"Found and processed {len(rag_documents)} documents"]

    for doc in rag_documents:
        result_parts.append(f"\n📄 {doc.title}")
        result_parts.append(f"   URL: {doc.url}")
        result_parts.append(f"   Chunks: {len(doc.chunks)}")
        result_parts.append(f"   Tokens: ~{doc.total_tokens}")

        # Include first chunk as preview
        if doc.chunks:
            preview = doc.chunks[0].content[:200] + "..."
            result_parts.append(f"   Preview: {preview}")

    return "\n".join(result_parts)


# Example usage
async def main():
    # Initialize pipeline
    pipeline = RAGPipeline(chunk_size=500, chunk_overlap=50, chunking_strategy=ChunkingStrategy.RECURSIVE)

    # Process a single URL
    url = "https://example.com"
    rag_doc = await pipeline.process_single_url(url)

    if rag_doc:
        print(f"Processed: {rag_doc.title}")
        print(f"Chunks: {len(rag_doc.chunks)}")
        print(f"Total tokens: {rag_doc.total_tokens}")

        # Show first chunk
        if rag_doc.chunks:
            first_chunk = rag_doc.chunks[0]
            print("\nFirst chunk preview:")
            print(first_chunk.content[:300] + "...")


if __name__ == "__main__":
    asyncio.run(main())
