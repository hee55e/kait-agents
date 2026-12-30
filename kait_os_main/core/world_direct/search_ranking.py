"""Near-duplicate removal and relevance scoring for World search results.

The URL dedupe key keeps the full path, so two pages that differ only by slug
(`.../south-korean-interest-rate-decision-473` vs `.../interest-rate-decision-473`,
measured 2026-12-18 on investing.com) both survive and the same evidence is
returned twice. Removing that needs content comparison, not URL comparison.

Two tiers, cheapest first:

1. **Text pass (always, no network).** Same-domain results whose normalized
   snippet text is identical or whose token sets overlap almost completely are
   duplicates. This already catches the measured slug case at zero latency.
2. **Embedding pass (only when duplication is still plausible).** When a domain
   still has two or more candidates after the text pass, the snippets are
   embedded once and pairs above the cosine threshold are collapsed. This
   catches paraphrased duplicates that share no literal text.

Cross-domain near-duplicates are deliberately NOT removed: two outlets
reporting the same story are two sources, and collapsing them would silently
drop a citation target the model might need. Only same-domain content is
collapsed, and every removal is reported with the reason and similarity.

Ranking stays in provider order by default. The embedding pass additionally
attaches a query-relevance score per result; reordering happens only when the
caller asks for it (`rerank=True`), because the provider's own ranking is
evidence about the query that a single embedding cosine does not replace.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import logging
import math
import re
from typing import Any, Awaitable, Callable, Sequence

logger = logging.getLogger(__name__)

# Same-domain, normalized-text equality is a duplicate; token overlap this high
# with the same domain is the same page with minor chrome differences.
TEXT_DUPLICATE_JACCARD = 0.9
# Jaccard is meaningless on tiny snippets: "ordered a" and "ordered b" both
# reduce to the single token {ordered} and scored 1.0, collapsing two distinct
# results (measured 2026-12-18 in the existing dedupe contract test). Near-dup
# by token overlap therefore requires enough text to be evidence at all.
MIN_TOKENS_FOR_OVERLAP = 8
MIN_CHARS_FOR_EXACT = 24
MIN_CHARS_FOR_OVERLAP = 80
# Cosine at or above this between same-domain snippets counts as the same content.
EMBEDDING_DUPLICATE_COSINE = 0.92
# Embedding is billed and bounded; beyond this many candidates the text pass alone decides.
MAX_EMBED_CANDIDATES = 20

_TOKEN = re.compile(r"[0-9a-z가-힣]{2,}")


@dataclass(frozen=True, slots=True)
class DedupeOutcome:
    kept: list[dict[str, Any]]
    removed: list[dict[str, Any]] = field(default_factory=list)
    method: str = "none"
    relevance: dict[int, float] = field(default_factory=dict)


EmbedFn = Callable[[list[str], bool], Awaitable[list[list[float]]]]


def _normalized_text(text: object) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().lower()


def _tokens(text: object) -> set[str]:
    return set(_TOKEN.findall(str(text or "").lower()))


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _same_domain(a: dict[str, Any], b: dict[str, Any]) -> bool:
    domain_a = str(a.get("domain") or "").strip().lower()
    domain_b = str(b.get("domain") or "").strip().lower()
    return bool(domain_a) and domain_a == domain_b


def text_signature(snippet: object) -> tuple[str, set[str]]:
    """(normalized text, token set) used by the same-domain duplicate check."""
    return _normalized_text(snippet), _tokens(snippet)


def text_duplicate_match(
    candidate: dict[str, Any],
    kept: Sequence[tuple[dict[str, Any], str, set[str]]],
) -> tuple[dict[str, Any] | None, float]:
    """Return (prior row, similarity) when `candidate` duplicates a kept row."""
    normalized = _normalized_text(candidate.get("snippet"))
    tokens = _tokens(candidate.get("snippet"))
    for prior, prior_normalized, prior_tokens in kept:
        if not _same_domain(prior, candidate):
            continue
        if normalized and len(normalized) >= MIN_CHARS_FOR_EXACT and normalized == prior_normalized:
            return prior, 1.0
        if (
            len(normalized) >= MIN_CHARS_FOR_OVERLAP
            and len(tokens) >= MIN_TOKENS_FOR_OVERLAP
            and len(prior_tokens) >= MIN_TOKENS_FOR_OVERLAP
        ):
            overlap = _jaccard(tokens, prior_tokens)
            if overlap >= TEXT_DUPLICATE_JACCARD:
                return prior, overlap
    return None, 0.0


def text_duplicate_row(candidate: dict[str, Any], prior: dict[str, Any], similarity: float) -> dict[str, Any]:
    return {
        "url": candidate.get("url"),
        "duplicate_of": prior.get("url"),
        "similarity": round(similarity, 4),
        "method": "text",
    }


def text_duplicates(candidates: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Same-domain pairs whose snippet text is identical or nearly identical."""
    removed: list[dict[str, Any]] = []
    kept: list[tuple[dict[str, Any], str, set[str]]] = []
    for candidate in candidates:
        prior, similarity = text_duplicate_match(candidate, kept)
        if prior is None:
            kept.append((candidate, _normalized_text(candidate.get("snippet")), _tokens(candidate.get("snippet"))))
        else:
            removed.append(text_duplicate_row(candidate, prior, similarity))
    return removed


def _has_domain_collision(candidates: Sequence[dict[str, Any]]) -> bool:
    seen: set[str] = set()
    for candidate in candidates:
        domain = str(candidate.get("domain") or "").strip().lower()
        if not domain:
            continue
        if domain in seen:
            return True
        seen.add(domain)
    return False


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if not norm_a or not norm_b:
        return 0.0
    return dot / (norm_a * norm_b)


async def _default_embed(texts: list[str], is_query: bool) -> list[list[float]]:
    from kait_os_main.core.memory.embedding.vector_service import get_vector_service

    service = get_vector_service()
    if is_query:
        return await service.embed_isolated(texts[:1], is_query=True)
    vectors: list[list[float]] = []
    for start in range(0, len(texts), 64):
        vectors.extend(await service.embed_isolated(texts[start:start + 64], is_query=False))
    return vectors


def _snippet_text(candidate: dict[str, Any]) -> str:
    title = str(candidate.get("title") or "").strip()
    snippet = str(candidate.get("snippet") or "").strip()
    return f"{title}\n{snippet}".strip()


async def embedding_dedupe_and_relevance(
    query: str,
    results: Sequence[dict[str, Any]],
    *,
    embed: EmbedFn | None = None,
    rerank: bool = False,
    score_relevance: bool = False,
    threshold: float = EMBEDDING_DUPLICATE_COSINE,
) -> DedupeOutcome:
    """Embedding pass over results that already survived URL and text dedupe.

    Embedding calls are billed, so nothing runs unless there is a reason: the
    dedupe pass only when a domain still has two candidates, relevance scoring
    only when the caller asked for it (``score_relevance``/``rerank``).
    """
    if len(results) < 2:
        return DedupeOutcome(kept=list(results))
    embed_fn = embed or _default_embed
    removed: list[dict[str, Any]] = []
    kept: list[dict[str, Any]] = list(results)
    method = "none"
    if _has_domain_collision(results) and len(results) <= MAX_EMBED_CANDIDATES:
        try:
            vectors = await embed_fn([_snippet_text(c) for c in results], False)
            if len(vectors) != len(results):
                raise ValueError("embedding count mismatch")
            kept = []
            kept_vectors: list[list[float]] = []
            for candidate, vector in zip(results, vectors):
                prior: dict[str, Any] | None = None
                similarity = 0.0
                for kept_row, kept_vector in zip(kept, kept_vectors):
                    if not _same_domain(kept_row, candidate):
                        continue
                    cosine = _cosine(kept_vector, vector)
                    if cosine >= threshold:
                        prior, similarity = kept_row, cosine
                        break
                if prior is None:
                    kept.append(candidate)
                    kept_vectors.append(vector)
                else:
                    removed.append(
                        {
                            "url": candidate.get("url"),
                            "duplicate_of": prior.get("url"),
                            "similarity": round(similarity, 4),
                            "method": "embedding",
                        }
                    )
            method = "embedding"
        except Exception as exc:  # noqa: BLE001 - text dedupe already ran; never fail search
            logger.info("[WorldSearchRanking] embedding dedupe unavailable: %s", type(exc).__name__)
            kept = list(results)
            removed = []

    relevance: dict[int, float] = {}
    if (score_relevance or rerank) and query.strip() and kept:
        try:
            query_vector = (await embed_fn([query], True))[0]
            vectors = await embed_fn([_snippet_text(c) for c in kept], False)
            if len(vectors) == len(kept):
                relevance = {id(c): round(_cosine(query_vector, v), 6) for c, v in zip(kept, vectors)}
        except Exception as exc:  # noqa: BLE001 - relevance is optional metadata
            logger.info("[WorldSearchRanking] relevance scoring unavailable: %s", type(exc).__name__)

    if rerank and relevance:
        kept = sorted(kept, key=lambda c: relevance.get(id(c), 0.0), reverse=True)

    return DedupeOutcome(kept=kept, removed=removed, method=method, relevance=relevance)


async def dedupe_search_results(
    query: str,
    candidates: Sequence[dict[str, Any]],
    *,
    embed: EmbedFn | None = None,
    rerank: bool = False,
    threshold: float = EMBEDDING_DUPLICATE_COSINE,
) -> DedupeOutcome:
    """Collapse near-duplicate results and optionally score relevance to the query."""
    if len(candidates) < 2:
        return DedupeOutcome(kept=list(candidates))

    text_removed = text_duplicates(candidates)
    removed_urls = {row["url"] for row in text_removed}
    surviving = [c for c in candidates if c.get("url") not in removed_urls]
    method = "text" if text_removed else "none"
    removed = list(text_removed)

    if len(surviving) >= 2 and _has_domain_collision(surviving) and len(surviving) <= MAX_EMBED_CANDIDATES:
        embed_fn = embed or _default_embed
        try:
            vectors = await embed_fn([_snippet_text(c) for c in surviving], False)
            if len(vectors) != len(surviving):
                raise ValueError("embedding count mismatch")
            kept: list[dict[str, Any]] = []
            kept_vectors: list[list[float]] = []
            for candidate, vector in zip(surviving, vectors):
                duplicate_of: dict[str, Any] | None = None
                similarity = 0.0
                for prior, prior_vector in zip(kept, kept_vectors):
                    if not _same_domain(prior, candidate):
                        continue
                    cosine = _cosine(prior_vector, vector)
                    if cosine >= threshold:
                        duplicate_of, similarity = prior, cosine
                        break
                if duplicate_of is None:
                    kept.append(candidate)
                    kept_vectors.append(vector)
                else:
                    removed.append(
                        {
                            "url": candidate.get("url"),
                            "duplicate_of": duplicate_of.get("url"),
                            "similarity": round(similarity, 4),
                            "method": "embedding",
                        }
                    )
            surviving = kept
            method = "embedding"
        except Exception as exc:  # noqa: BLE001 - text dedupe already ran; never fail search
            logger.info("[WorldSearchRanking] embedding dedupe unavailable: %s", type(exc).__name__)

    relevance: dict[int, float] = {}
    if query.strip() and surviving:
        embed_fn = embed or _default_embed
        try:
            query_vector = (await embed_fn([query], True))[0]
            vectors = await embed_fn([_snippet_text(c) for c in surviving], False)
            if len(vectors) == len(surviving):
                relevance = {id(c): round(_cosine(query_vector, v), 6) for c, v in zip(surviving, vectors)}
        except Exception as exc:  # noqa: BLE001 - relevance is optional metadata
            logger.info("[WorldSearchRanking] relevance scoring unavailable: %s", type(exc).__name__)

    if rerank and relevance:
        # Stable sort keeps provider order among equal scores.
        surviving = sorted(surviving, key=lambda c: relevance.get(id(c), 0.0), reverse=True)

    return DedupeOutcome(kept=surviving, removed=removed, method=method, relevance=relevance)
