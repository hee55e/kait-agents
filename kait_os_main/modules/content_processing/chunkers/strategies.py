from .patterns import MARKDOWN_HEADER_RE, PARAGRAPH_SPLIT_RE, SENTENCE_SPLIT_RE, WORD_RE
from .types import ChunkSpan


def chunk_fixed_size(text: str, chunk_size: int, chunk_overlap: int, min_chunk_size: int) -> list[ChunkSpan]:
    """Simple fixed-size chunking."""
    chunks: list[ChunkSpan] = []
    text_length = len(text)

    for start in range(0, text_length, chunk_size - chunk_overlap):
        end = min(start + chunk_size, text_length)
        chunk = text[start:end]

        if len(chunk) >= min_chunk_size:
            chunks.append((chunk, start, end))
        elif chunks and chunk:
            prev_chunk, prev_start, _ = chunks[-1]
            chunks[-1] = (prev_chunk + chunk, prev_start, end)

    return chunks


def chunk_by_sentence(text: str, chunk_size: int, chunk_overlap: int) -> list[ChunkSpan]:
    """Chunk by sentence boundaries."""
    sentences = SENTENCE_SPLIT_RE.split(text)

    chunks: list[ChunkSpan] = []
    current_chunk: list[str] = []
    current_length = 0
    current_start = 0

    for sentence in sentences:
        sentence_length = len(sentence)

        if current_length + sentence_length > chunk_size and current_chunk:
            chunk_text = " ".join(current_chunk)
            chunks.append((chunk_text, current_start, current_start + len(chunk_text)))

            if chunk_overlap > 0 and len(current_chunk) > 1:
                current_chunk = [current_chunk[-1]]
                current_length = len(current_chunk[0])
                current_start += len(chunk_text) - current_length
            else:
                current_chunk = []
                current_length = 0
                current_start += len(chunk_text) + 1

        current_chunk.append(sentence)
        current_length += sentence_length + 1

    if current_chunk:
        chunk_text = " ".join(current_chunk)
        chunks.append((chunk_text, current_start, current_start + len(chunk_text)))

    return chunks


def chunk_by_paragraph(text: str, chunk_size: int) -> list[ChunkSpan]:
    """Chunk by paragraph boundaries."""
    paragraphs = PARAGRAPH_SPLIT_RE.split(text)

    chunks: list[ChunkSpan] = []
    current_chunk: list[str] = []
    current_length = 0
    current_start = 0

    for paragraph in paragraphs:
        paragraph_length = len(paragraph)

        if current_length + paragraph_length > chunk_size and current_chunk:
            chunk_text = "\n\n".join(current_chunk)
            chunks.append((chunk_text, current_start, current_start + len(chunk_text)))
            current_chunk = []
            current_length = 0
            current_start += len(chunk_text) + 2

        current_chunk.append(paragraph)
        current_length += paragraph_length + 2

    if current_chunk:
        chunk_text = "\n\n".join(current_chunk)
        chunks.append((chunk_text, current_start, current_start + len(chunk_text)))

    return chunks


def chunk_semantic(text: str, chunk_size: int, min_chunk_size: int) -> list[ChunkSpan]:
    """
    Semantic chunking based on meaning.
    This is a simplified heuristic implementation.
    """
    sentences = SENTENCE_SPLIT_RE.split(text)

    chunks: list[ChunkSpan] = []
    current_chunk: list[str] = []
    current_topic_words: set[str] = set()
    current_length = 0
    current_start = 0
    char_position = 0

    for sentence in sentences:
        sentence_length = len(sentence)
        words = set(WORD_RE.findall(sentence.lower()))

        if current_topic_words:
            overlap = len(words & current_topic_words) / max(len(words), len(current_topic_words))
            if overlap < 0.3 and current_length > min_chunk_size:
                chunk_text = " ".join(current_chunk)
                chunks.append((chunk_text, current_start, char_position))
                current_chunk = []
                current_length = 0
                current_topic_words = words
                current_start = char_position + 1
        else:
            current_topic_words = words

        if current_chunk:
            current_length += 1
        current_chunk.append(sentence)
        current_length += sentence_length
        char_position += sentence_length + 1

        if current_length > chunk_size:
            chunk_text = " ".join(current_chunk)
            chunks.append((chunk_text, current_start, char_position))
            current_chunk = []
            current_length = 0
            current_topic_words = set()
            current_start = char_position + 1

    if current_chunk:
        chunk_text = " ".join(current_chunk)
        chunks.append((chunk_text, current_start, len(text)))

    return chunks


def _split_text_recursively(text: str, separators: list[str], chunk_size: int) -> list[str]:
    if not separators:
        return [text]

    separator = separators[0]
    if separator == "":
        return list(text)

    splits = text.split(separator)
    final_splits: list[str] = []
    for split in splits:
        if len(split) > chunk_size:
            final_splits.extend(_split_text_recursively(split, separators[1:], chunk_size))
        else:
            final_splits.append(split)
    return final_splits


def chunk_recursive(text: str, chunk_size: int, chunk_overlap: int) -> list[ChunkSpan]:
    """Recursive character text splitter."""
    separators = ["\n\n", "\n", ". ", " ", ""]
    splits = _split_text_recursively(text, separators, chunk_size)

    chunks: list[ChunkSpan] = []
    current_chunk: list[str] = []
    current_length = 0
    current_start = 0
    char_position = 0

    for split in splits:
        split_length = len(split)

        if current_length + split_length > chunk_size and current_chunk:
            chunk_text = "".join(current_chunk)
            chunks.append((chunk_text, current_start, char_position))

            if chunk_overlap > 0:
                overlap_text = chunk_text[-chunk_overlap:]
                current_chunk = [overlap_text, split]
                current_length = len(overlap_text) + split_length
                current_start = char_position - len(overlap_text)
            else:
                current_chunk = [split]
                current_length = split_length
                current_start = char_position
        else:
            current_chunk.append(split)
            current_length += split_length

        char_position += split_length

    if current_chunk:
        chunk_text = "".join(current_chunk)
        chunks.append((chunk_text, current_start, char_position))

    return chunks


def chunk_markdown(text: str, chunk_size: int, chunk_overlap: int, min_chunk_size: int) -> list[ChunkSpan]:
    """Markdown-aware chunking."""
    lines = text.split("\n")

    chunks: list[ChunkSpan] = []
    current_section: list[str] = []
    current_section_len = 0
    current_header: str | None = None
    current_start = 0
    char_position = 0

    for line in lines:
        if MARKDOWN_HEADER_RE.match(line):
            if current_section and current_section_len > min_chunk_size:
                chunk_text = "\n".join(current_section)
                chunks.append((chunk_text, current_start, char_position))
                if chunk_overlap > 0:
                    current_section = [line]
                    current_section_len = len(line)
                    current_start = char_position - len(line)
                else:
                    current_section = []
                    current_section_len = 0
                    current_start = char_position
            else:
                if current_section:
                    current_section_len += 1
                current_section.append(line)
                current_section_len += len(line)
            current_header = line
        else:
            if current_section:
                current_section_len += 1
            current_section.append(line)
            current_section_len += len(line)

            if current_section_len > chunk_size:
                chunk_text = "\n".join(current_section)
                chunks.append((chunk_text, current_start, char_position))
                if current_header and chunk_overlap > 0:
                    current_section = [current_header]
                    current_section_len = len(current_header)
                    current_start = char_position - len(current_header)
                else:
                    current_section = []
                    current_section_len = 0
                    current_start = char_position

        char_position += len(line) + 1

    if current_section:
        chunk_text = "\n".join(current_section)
        chunks.append((chunk_text, current_start, len(text)))

    return chunks
