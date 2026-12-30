from dataclasses import dataclass
from enum import Enum
from typing import Any


class ChunkingStrategy(Enum):
    """Chunking strategies."""

    FIXED_SIZE = "fixed_size"
    SENTENCE = "sentence"
    PARAGRAPH = "paragraph"
    SEMANTIC = "semantic"
    RECURSIVE = "recursive"
    MARKDOWN = "markdown"


ChunkSpan = tuple[str, int, int]


@dataclass
class DocumentChunk:
    """Individual document chunk with metadata."""

    chunk_id: str
    content: str
    metadata: dict[str, Any]
    chunk_index: int
    total_chunks: int
    start_char: int
    end_char: int
    overlap_with_previous: int = 0
    overlap_with_next: int = 0
    embedding: list[float] | None = None
