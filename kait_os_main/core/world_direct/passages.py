"""Query-relevant passage selection inside an already-opened World document.

`open` returns a whole page (often 5k-250k chars) and `find` only matches a
literal string. Between them sits the common question: "what does this page say
about X?" — answered today by reading the entire body into context.

This module closes that gap without inventing a second evidence contract: a
passage is only a *selection* of the document's own lines. Every returned
passage carries the same line_map/citation_ref/render_ref spans `open` and
`find` produce, so a claim cited from a passage is verifiable against the
source exactly like any other World evidence.

Ranking is embedding-based when the shared embedding service is available and
falls back to deterministic lexical overlap otherwise; the chosen method is
reported in the result (`ranking`), never silently implied.
"""
from __future__ import annotations

from dataclasses import dataclass
import logging
import math
import re
from typing import Any, Awaitable, Callable, Sequence

from .citations import build_citation_span, build_document_line_map

logger = logging.getLogger(__name__)

DEFAULT_TARGET_CHARS = 900
MAX_PASSAGE_CHARS = 1800
DEFAULT_MAX_PASSAGES = 5
MAX_MAX_PASSAGES = 20
# Embedding is billed and bounded: candidates beyond this are pre-filtered
# lexically rather than embedded wholesale.
MAX_EMBED_CANDIDATES = 64
MIN_PASSAGE_CHARS = 40

_BLANK_LINE = re.compile(r"\n\s*\n")
_SENTENCE_BREAK = re.compile(r"(?<=[.!?。！？])\s+|\n")


@dataclass(frozen=True, slots=True)
class Passage:
    index: int
    char_start: int
    char_end: int
    text: str


def _split_oversized(block: str, start: int, max_chars: int) -> list[tuple[int, int]]:
    """Split one oversized block at line, then sentence boundaries."""
    spans: list[tuple[int, int]] = []
    cursor = 0
    length = len(block)
    while cursor < length:
        limit = min(length, cursor + max_chars)
        if limit >= length:
            spans.append((start + cursor, start + length))
            break
        window = block[cursor:limit]
        cut = window.rfind("\n")
        if cut < max_chars // 3:
            cuts = [m.end() for m in _SENTENCE_BREAK.finditer(window)]
            cut = cuts[-1] if cuts and cuts[-1] >= max_chars // 3 else -1
        end = cursor + cut if cut > 0 else limit
        spans.append((start + cursor, start + end))
        cursor = end
        while cursor < length and block[cursor] in " \t\r\n":
            cursor += 1
    return spans


def split_passages(
    text: str,
    *,
    target_chars: int = DEFAULT_TARGET_CHARS,
    max_chars: int = MAX_PASSAGE_CHARS,
) -> list[Passage]:
    """Split a document body into paragraph-aligned passages with char offsets.

    Offsets are against the unwrapped source body, so they map to the same
    line numbers `open` reported. Short blocks are merged up to target_chars;
    oversized blocks are split at line/sentence boundaries.
    """
    body = str(text or "")
    if not body.strip():
        return []
    target = max(MIN_PASSAGE_CHARS, min(int(target_chars), max_chars))
    ceiling = max(target, int(max_chars))

    raw_spans: list[tuple[int, int]] = []
    cursor = 0
    for match in _BLANK_LINE.finditer(body):
        raw_spans.append((cursor, match.start()))
        cursor = match.end()
    raw_spans.append((cursor, len(body)))

    units: list[tuple[int, int]] = []
    for start, end in raw_spans:
        while start < end and body[start].isspace():
            start += 1
        while end > start and body[end - 1].isspace():
            end -= 1
        if end <= start:
            continue
        if end - start > ceiling:
            units.extend(_split_oversized(body[start:end], start, ceiling))
        else:
            units.append((start, end))

    merged: list[tuple[int, int]] = []
    for start, end in units:
        if merged and end - merged[-1][0] <= target:
            merged[-1] = (merged[-1][0], end)
        else:
            merged.append((start, end))

    passages: list[Passage] = []
    for start, end in merged:
        chunk = body[start:end]
        if len(chunk) < MIN_PASSAGE_CHARS and passages:
            # Fold a tiny trailing fragment into the previous passage.
            previous = passages[-1]
            passages[-1] = Passage(previous.index, previous.char_start, end, body[previous.char_start:end])
            continue
        passages.append(Passage(len(passages), start, end, chunk))
    return passages


def _terms(text: str) -> set[str]:
    normalized = str(text or "").lower()
    return {token for token in re.findall(r"[0-9a-z가-힣]{2,}", normalized)}


def lexical_scores(query: str, passages: Sequence[Passage]) -> list[float]:
    query_terms = _terms(query)
    if not query_terms:
        return [0.0] * len(passages)
    scores: list[float] = []
    for passage in passages:
        terms = _terms(passage.text)
        if not terms:
            scores.append(0.0)
            continue
        overlap = len(query_terms & terms) / len(query_terms)
        # Exact substring hit is stronger evidence than token overlap alone.
        bonus = 0.25 if query.strip() and query.strip().lower() in passage.text.lower() else 0.0
        scores.append(overlap + bonus)
    return scores


EmbedFn = Callable[[list[str], bool], Awaitable[list[list[float]]]]


async def _default_embed(texts: list[str], is_query: bool) -> list[list[float]]:
    from kait_os_main.core.memory.embedding.vector_service import get_vector_service

    service = get_vector_service()
    vectors: list[list[float]] = []
    if is_query:
        return await service.embed_isolated(texts[:1], is_query=True)
    for start in range(0, len(texts), 64):
        batch = texts[start:start + 64]
        vectors.extend(await service.embed_isolated(batch, is_query=False))
    return vectors


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if not norm_a or not norm_b:
        return 0.0
    return dot / (norm_a * norm_b)


async def rank_passages(
    query: str,
    passages: Sequence[Passage],
    *,
    limit: int,
    embed: EmbedFn | None = None,
) -> tuple[list[tuple[Passage, float]], str, int]:
    """Return (ranked passages with scores, ranking method, candidate count)."""
    if not passages:
        return [], "none", 0
    lex = lexical_scores(query, passages)
    candidates = list(range(len(passages)))
    if len(candidates) > MAX_EMBED_CANDIDATES:
        candidates = sorted(candidates, key=lambda i: lex[i], reverse=True)[:MAX_EMBED_CANDIDATES]
    embed_fn = embed or _default_embed
    try:
        query_vector = (await embed_fn([query], True))[0]
        passage_vectors = await embed_fn([passages[i].text for i in candidates], False)
        if len(passage_vectors) != len(candidates):
            raise ValueError("embedding count mismatch")
        scored = [(passages[i], _cosine(query_vector, vector)) for i, vector in zip(candidates, passage_vectors)]
        scored.sort(key=lambda item: item[1], reverse=True)
        return scored[:limit], "embedding", len(candidates)
    except Exception as exc:  # noqa: BLE001 - lexical fallback must always work
        logger.info("[WorldPassages] embedding ranking unavailable: %s", type(exc).__name__)
        ordered = sorted(candidates, key=lambda i: lex[i], reverse=True)
        return [(passages[i], lex[i]) for i in ordered[:limit]], "lexical", len(candidates)


def build_passage_rows(
    passages_and_scores: Sequence[tuple[Passage, float]],
    *,
    text: str,
    ref_id: str,
    source_id: str,
    url: str | None,
    title: str | None,
    provider: str | None,
    retrieved_at: str | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    line_map = build_document_line_map(text)
    rows: list[dict[str, Any]] = []
    citations: list[dict[str, Any]] = []
    for passage, score in passages_and_scores:
        citation = build_citation_span(
            ref_id=ref_id,
            source_id=source_id,
            url=url,
            title=title,
            provider=provider,
            retrieved_at=retrieved_at,
            kind="passage",
            text=text,
            line_map=line_map,
            char_start=passage.char_start,
            char_end=passage.char_end,
        )
        rows.append(
            {
                "rank": len(rows) + 1,
                "ref_id": ref_id,
                "char_start": passage.char_start,
                "char_end": passage.char_end,
                "line_start": citation["line_start"],
                "line_end": citation["line_end"],
                "citation_ref": citation["citation_ref"],
                "render_ref": citation["render_ref"],
                "score": round(float(score), 6),
                "text": passage.text,
            }
        )
        citations.append(citation)
    return rows, citations
