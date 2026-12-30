"""
Advanced Document Chunking System for RAG.
Supports semantic chunking, overlap, and metadata preservation.
"""

import hashlib
from typing import Any

from .quality import is_quality_chunk
from .strategies import (
    chunk_by_paragraph,
    chunk_by_sentence,
    chunk_fixed_size,
    chunk_markdown,
    chunk_recursive,
    chunk_semantic,
)
from .types import ChunkSpan, ChunkingStrategy, DocumentChunk


class DocumentChunker:
    """Advanced document chunking for RAG systems."""

    def __init__(
        self,
        chunk_size: int = 1000,
        chunk_overlap: int = 200,
        strategy: ChunkingStrategy = ChunkingStrategy.RECURSIVE,
        min_chunk_size: int = 100,
        max_chunk_size: int = 2000,
    ):
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap
        self.strategy = strategy
        self.min_chunk_size = min_chunk_size
        self.max_chunk_size = max_chunk_size
        self.chars_per_token = 4

    def chunk_text(
        self,
        text: str,
        metadata: dict[str, Any] | None = None,
        strategy: ChunkingStrategy | None = None,
    ) -> list[DocumentChunk]:
        """Alias for `chunk_document` for backward compatibility."""
        return self.chunk_document(text, metadata, strategy)

    def chunk_document(
        self,
        text: str,
        metadata: dict[str, Any] | None = None,
        strategy: ChunkingStrategy | None = None,
    ) -> list[DocumentChunk]:
        """Chunk a document into smaller pieces."""
        strategy = strategy or self.strategy
        metadata = metadata or {}
        chunks = self._chunk_with_strategy(text, strategy)
        return self._build_document_chunks(text=text, chunks=chunks, metadata=metadata, strategy=strategy)

    def _chunk_with_strategy(self, text: str, strategy: ChunkingStrategy) -> list[ChunkSpan]:
        if strategy == ChunkingStrategy.FIXED_SIZE:
            return self._chunk_fixed_size(text)
        if strategy == ChunkingStrategy.SENTENCE:
            return self._chunk_by_sentence(text)
        if strategy == ChunkingStrategy.PARAGRAPH:
            return self._chunk_by_paragraph(text)
        if strategy == ChunkingStrategy.SEMANTIC:
            return self._chunk_semantic(text)
        if strategy == ChunkingStrategy.RECURSIVE:
            return self._chunk_recursive(text)
        if strategy == ChunkingStrategy.MARKDOWN:
            return self._chunk_markdown(text)
        return self._chunk_recursive(text)

    def _chunk_fixed_size(self, text: str) -> list[ChunkSpan]:
        return chunk_fixed_size(
            text=text,
            chunk_size=self.chunk_size,
            chunk_overlap=self.chunk_overlap,
            min_chunk_size=self.min_chunk_size,
        )

    def _chunk_by_sentence(self, text: str) -> list[ChunkSpan]:
        return chunk_by_sentence(
            text=text,
            chunk_size=self.chunk_size,
            chunk_overlap=self.chunk_overlap,
        )

    def _chunk_by_paragraph(self, text: str) -> list[ChunkSpan]:
        return chunk_by_paragraph(text=text, chunk_size=self.chunk_size)

    def _chunk_semantic(self, text: str) -> list[ChunkSpan]:
        return chunk_semantic(
            text=text,
            chunk_size=self.chunk_size,
            min_chunk_size=self.min_chunk_size,
        )

    def _chunk_recursive(self, text: str) -> list[ChunkSpan]:
        return chunk_recursive(
            text=text,
            chunk_size=self.chunk_size,
            chunk_overlap=self.chunk_overlap,
        )

    def _chunk_markdown(self, text: str) -> list[ChunkSpan]:
        return chunk_markdown(
            text=text,
            chunk_size=self.chunk_size,
            chunk_overlap=self.chunk_overlap,
            min_chunk_size=self.min_chunk_size,
        )

    def _build_document_chunks(
        self,
        text: str,
        chunks: list[ChunkSpan],
        metadata: dict[str, Any],
        strategy: ChunkingStrategy,
    ) -> list[DocumentChunk]:
        document_chunks: list[DocumentChunk] = []
        total_chunks = len(chunks)

        for index, (chunk_text, start, end) in enumerate(chunks):
            if not self._is_quality_chunk(chunk_text):
                continue

            chunk_id = self._generate_chunk_id(text, index)
            overlap_prev, overlap_next = self._calculate_overlaps(index, start, end, chunks)

            chunk_metadata = {
                **metadata,
                "chunk_strategy": strategy.value,
                "source_length": len(text),
                "chunk_size_target": self.chunk_size,
            }

            document_chunks.append(
                DocumentChunk(
                    chunk_id=chunk_id,
                    content=chunk_text,
                    metadata=chunk_metadata,
                    chunk_index=index,
                    total_chunks=total_chunks,
                    start_char=start,
                    end_char=end,
                    overlap_with_previous=overlap_prev,
                    overlap_with_next=overlap_next,
                )
            )

        return document_chunks

    def _calculate_overlaps(
        self,
        index: int,
        start: int,
        end: int,
        chunks: list[ChunkSpan],
    ) -> tuple[int, int]:
        overlap_prev = 0
        overlap_next = 0

        if index > 0 and self.chunk_overlap > 0:
            prev_end = chunks[index - 1][2]
            if start < prev_end:
                overlap_prev = prev_end - start

        if index < len(chunks) - 1 and self.chunk_overlap > 0:
            next_start = chunks[index + 1][1]
            if end > next_start:
                overlap_next = end - next_start

        return overlap_prev, overlap_next

    def _generate_chunk_id(self, text: str, index: int) -> str:
        text_sample = text[:100]
        content = f"{text_sample}_{index}"
        return hashlib.md5(content.encode(), usedforsecurity=False).hexdigest()[:12]

    def _is_quality_chunk(self, chunk_text: str) -> bool:
        return is_quality_chunk(chunk_text)

    def estimate_tokens(self, text: str) -> int:
        """Estimate token count (simplified)."""
        return len(text) // self.chars_per_token


__all__ = ["ChunkingStrategy", "DocumentChunk", "DocumentChunker"]
