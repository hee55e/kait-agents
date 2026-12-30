"""Hybrid Skill retrieval over caller-supplied manifests.

Responsibility boundary
-----------------------
This module ranks. It does **not** decide which Skills a caller is allowed to
see. Authorization, trust, trash/lifecycle filtering and result projection all
belong to the caller, which passes an already-filtered ``manifests`` list and
receives ranked ``SkillManifest`` objects back. ``db`` is accepted for interface
compatibility with the caller's session and is deliberately unused: touching the
database here would create a second, competing filter path.

Nothing is transmitted except the trigger metadata described in
``search_embedding.skill_search_text``. Bodies, ``paths``, ``source_ref``,
``authorship``, ``metadata``, ``hooks`` and ``allowed_tools`` are never embedded,
logged or returned beyond the manifest the caller already supplied.

Public contract
---------------
``rank_skills(manifests, *, query, user_id, limit=3, db=None)`` returns
``(ranked_manifests, mode)`` where ``mode`` is one of:

``exact``
    The query is a Skill name (or display name). Embedding is skipped entirely.
``hybrid``
    Both the semantic and the lexical signal contributed; fused by RRF.
``semantic``
    Only the semantic signal cleared the floor. Typical for Korean natural
    language, which shares no surface token with English Skill metadata.
``lexical``
    Semantic was unavailable, incomplete, or gated everything out, and lexical
    metadata matching produced the results.
``none``
    No evidence. The caller should not recommend a Skill.

The mode reports what actually produced the returned list, not what was
attempted. An empty list always means "no evidence", never "the search broke".

Why the semantic gate is an absolute floor
------------------------------------------
Measured 2026-12-16 on the live catalog with the configured provider
(``aieev`` / ``qwen/qwen3-embedding-8b``, 4096-dim), trigger-only document text,
18 queries (10 real, 8 non-matching):

* real matches: top cosine **>= 0.5004**
* non-matches:  top cosine **<= 0.3723**

``SEMANTIC_FLOOR`` sits between those bands. Two alternatives were measured and
rejected:

* **A relative margin gate** (top minus second) looks attractive on the real
  catalog but suppresses legitimately similar Skills: ``docx`` and a
  document-writing Skill can both be correct, and a margin rule would drop one
  for no reason.
* **A z-score gate** overlapped between the classes (a real match measured
  z=1.54 while a non-match measured z=2.05), so it cannot separate them.

The floor is a calibrated default, not a universal constant. A larger catalog
raises the chance that some unrelated Skill clears it, so it is exposed as
``KAIT_SKILL_SEARCH_SEMANTIC_FLOOR`` and should be recalibrated when the catalog
grows substantially. There is no per-query or per-Skill special case anywhere in
this module.
"""

from __future__ import annotations

import asyncio
import logging
import math
from array import array
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from uuid import UUID

from kait_os_main.core.common.env_flags import env_float
from kait_os_main.core.skills.search_embedding import (
    SkillVectorBatch,
    embed_skill_query,
    embeddable,
    embedding_budget_ms,
    prepare_skill_vectors,
    skill_search_embedding_enabled,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from kait_os_main.core.skills.contracts import SkillManifest

logger = logging.getLogger(__name__)

#: Cosine floor a Skill must clear to be a semantic candidate. See the module
#: docstring for the measurement that produced this default.
SEMANTIC_FLOOR = env_float("KAIT_SKILL_SEARCH_SEMANTIC_FLOOR", 0.45, minimum=0.0)

#: RRF damping. 60 is the standard value and is all that is needed here: the
#: candidate set is small, so only the induced ordering matters.
RRF_K = 60

#: Query length ceiling, matching the lexical owner's contract in ``taxonomy``.
MAX_QUERY_CHARS = 500

#: Default result count. Fixed by the public contract, not configurable: a
#: caller that wants a different count passes ``limit``.
_DEFAULT_LIMIT = 3


@dataclass
class SkillRankOutcome:
    """Detailed ranking result. ``rank_skills`` projects this to its contract."""

    skills: "list[SkillManifest]" = field(default_factory=list)
    mode: str = "none"
    semantic_candidates: int = 0
    lexical_candidates: int = 0
    top_score: float | None = None
    reason: str | None = None


def _canonical_name(value: str | None) -> str:
    """Name comparison form: case-folded, separator-insensitive.

    ``kait-docs``, ``KAIT_DOCS`` and ``/kait-docs`` are the same Skill to a
    person typing its name, so they are the same Skill here.
    """
    return (value or "").strip().lstrip("/").casefold().replace("_", "-")


def _find_exact_name_matches(
    manifests: "list[SkillManifest]", query: str
) -> "list[SkillManifest]":
    """Manifests whose name or display name is exactly ``query``.

    Returns every tie so the caller sees the ambiguity rather than an arbitrary
    winner.
    """
    target = _canonical_name(query)
    if not target:
        return []
    matches = [
        manifest
        for manifest in manifests
        if target in {_canonical_name(getattr(manifest, "name", None)), _canonical_name(getattr(manifest, "display_name", None))}
    ]
    # Stable, deterministic order independent of input order.
    matches.sort(key=lambda manifest: str(getattr(manifest, "name", "")))
    return matches


def _cosine(left, right) -> float:
    """Cosine similarity, tolerant of unnormalized provider output."""
    if not left or not right or len(left) != len(right):
        return 0.0
    if (isinstance(left, array) and isinstance(right, array) and left.typecode == right.typecode == 'f'
            and hasattr(math, 'sumprod')):
        # Both inputs were normalized before packing. Avoid three Python loops.
        score = math.sumprod(left, right)
        return min(1.0, max(-1.0, score)) if math.isfinite(score) else 0.0
    dot = 0.0
    left_norm = 0.0
    right_norm = 0.0
    for a, b in zip(left, right, strict=False):
        dot += a * b
        left_norm += a * a
        right_norm += b * b
    if left_norm <= 0.0 or right_norm <= 0.0:
        return 0.0
    return dot / (math.sqrt(left_norm) * math.sqrt(right_norm))


def _lexical_ranking(manifests: "list[SkillManifest]", query: str) -> "list[SkillManifest]":
    """Ranked lexical candidates from the existing metadata-search owner.

    ``filter_skill_manifests`` requires every query token to appear somewhere in
    a Skill's metadata, which is a genuinely conservative signal: a natural
    language sentence that shares no token with any Skill yields nothing rather
    than a guess. A query too long for its contract is skipped rather than
    truncated, because truncating would silently change the question.
    """
    if len(query) > MAX_QUERY_CHARS:
        return []
    try:
        from kait_os_main.core.skills.taxonomy import filter_skill_manifests

        return list(filter_skill_manifests(manifests, query=query))
    except Exception as exc:  # noqa: BLE001 - lexical is a signal, not a dependency
        logger.info("[SkillSearch] lexical ranking skipped: %s", type(exc).__name__)
        return []


def _rrf_fuse(
    semantic: "list[tuple[float, SkillManifest]]",
    lexical: "list[SkillManifest]",
) -> "list[SkillManifest]":
    """Reciprocal Rank Fusion of the semantic and lexical rankings.

    A Skill present in both lists outranks one present in only one, which is the
    behaviour wanted here: independent agreement between a dense vector and an
    exact token match is stronger evidence than either alone.
    """
    scores: dict[str, float] = {}
    by_name: dict[str, "SkillManifest"] = {}
    semantic_score: dict[str, float] = {}

    for rank, (score, manifest) in enumerate(semantic):
        name = str(getattr(manifest, "name", ""))
        by_name[name] = manifest
        semantic_score[name] = score
        scores[name] = scores.get(name, 0.0) + 1.0 / (RRF_K + rank + 1)

    for rank, manifest in enumerate(lexical):
        name = str(getattr(manifest, "name", ""))
        by_name.setdefault(name, manifest)
        scores[name] = scores.get(name, 0.0) + 1.0 / (RRF_K + rank + 1)

    ordered = sorted(
        scores.items(),
        key=lambda item: (
            -item[1],
            -semantic_score.get(item[0], 0.0),
            item[0],
        ),
    )
    return [by_name[name] for name, _ in ordered]


def _score_candidates(manifests, vectors, query_vector):
    if len(manifests) != len(vectors) or any(v is not None and len(v) != len(query_vector) for v in vectors):
        return []
    scored = []
    # Packed, normalized vectors: consume views, not a second full dense matrix.
    # The accelerator is optional on lightweight hosts.
    if (len(vectors) >= 256 and isinstance(query_vector, array) and query_vector.typecode == 'f'
            and all(v is None or (isinstance(v, array) and v.typecode == 'f') for v in vectors)):
        try:
            import numpy as np
        except ImportError:
            pass
        else:
            query = np.frombuffer(query_vector, dtype=np.float32)
            for manifest, vector in zip(manifests, vectors, strict=True):
                if not isinstance(vector, array):
                    continue
                score = float(np.dot(query, np.frombuffer(vector, dtype=np.float32)))
                if math.isfinite(score) and score >= SEMANTIC_FLOOR:
                    scored.append((min(score, 1.0), manifest))
            return sorted(scored, key=lambda item: (-item[0], item[1].name))
    for manifest, vector in zip(manifests, vectors, strict=True):
        if vector:
            score = _cosine(query_vector, vector)
            if score >= SEMANTIC_FLOOR:
                scored.append((score, manifest))
    scored.sort(key=lambda item: (-item[0], item[1].name))
    return scored


async def _rank_skills_detailed(
    manifests: "list[SkillManifest]",
    *,
    query: str,
    user_id: UUID | str | None,
    limit: int,
    inline_max_docs: int | None = None,
    budget_ms: float | None = None,
    vectors: SkillVectorBatch | None = None,
) -> SkillRankOutcome:
    """Ranking with full diagnostics. ``rank_skills`` is the public projection.

    Only the caller-supplied ``manifests`` are ever embedded, and only through
    ``skill_search_text`` (description, when_to_use, usage examples). Bodies,
    paths, source refs and metadata never leave.
    """
    if not manifests:
        return SkillRankOutcome(mode="none", reason="empty_catalog")

    normalized_query = (query or "").strip()
    if not normalized_query:
        return SkillRankOutcome(mode="none", reason="empty_query")

    # 1. Exact name: no embedding, no lexical, no ambiguity about intent.
    exact = _find_exact_name_matches(manifests, normalized_query)
    if exact:
        return SkillRankOutcome(
            skills=exact[:limit],
            mode="exact",
            top_score=1.0,
            reason="exact_name",
        )

    # 2. Lexical candidates (always cheap, and the fallback signal).
    lexical = (await asyncio.to_thread(_lexical_ranking, manifests, normalized_query)
               if len(manifests) > 256 else _lexical_ranking(manifests, normalized_query))

    # 3. Semantic candidates, gated by the calibrated floor.
    semantic: list[tuple[float, "SkillManifest"]] = []
    semantic_available = False

    if embeddable(normalized_query) and skill_search_embedding_enabled():
        # All inline embedding work shares one deadline, including single-flight waits.
        budget = embedding_budget_ms() if budget_ms is None else budget_ms
        query_vector = None
        if budget > 0:
            try:
                async with asyncio.timeout(budget / 1000):
                    batch = vectors or await prepare_skill_vectors(
                        manifests, user_id=user_id, inline_max_docs=inline_max_docs, budget_ms=budget,
                    )
                    if batch.complete and any(batch.vectors):
                        query_vector = await embed_skill_query(normalized_query, budget_ms=budget)
            except TimeoutError:
                logger.info('[SkillSearch] inline embedding deadline reached')
        if query_vector is not None:
            semantic_available = True
            args = (manifests, batch.vectors, query_vector)
            semantic = (await asyncio.to_thread(_score_candidates, *args)
                        if len(manifests) > 64 else _score_candidates(*args))

    # 4. Fuse. Semantic is the calibrated signal; lexical can promote but cannot
    #    manufacture a semantic claim. The mode names the signals that actually
    #    contributed: a Korean sentence that shares no token with any Skill is
    #    "semantic", not "hybrid", and reporting it as hybrid would overstate
    #    how much agreement the evidence had.
    if semantic and lexical:
        fused = _rrf_fuse(semantic, lexical)
        mode = "hybrid"
    elif semantic:
        fused = [manifest for _, manifest in semantic]
        mode = "semantic"
    elif lexical:
        fused = lexical
        mode = "lexical"
    else:
        return SkillRankOutcome(
            mode="none",
            semantic_candidates=0,
            lexical_candidates=0,
            reason="no_candidate_above_floor" if semantic_available else "no_signal",
        )

    return SkillRankOutcome(
        skills=fused[:limit],
        mode=mode,
        semantic_candidates=len(semantic),
        lexical_candidates=len(lexical),
        top_score=semantic[0][0] if semantic else None,
        reason=None if semantic_available else "semantic_unavailable",
    )


async def rank_skills(
    manifests: "list[SkillManifest]",
    *,
    query: str,
    user_id: UUID,
    limit: int = _DEFAULT_LIMIT,
    db: Any = None,
) -> "tuple[list[SkillManifest], str]":
    """Rank ``manifests`` against ``query``; return ``(skills, mode)``.

    ``manifests`` must already be filtered for authorization, trust and
    lifecycle by the caller; this function ranks whatever it is given and has no
    way to know what the caller withheld. ``db`` is accepted for interface
    compatibility and intentionally unused — see the module docstring.

    ``mode`` is ``exact``, ``hybrid``, ``semantic``, ``lexical`` or ``none``, and
    describes the path that actually produced the returned list. An empty list
    with mode ``none`` means no Skill applies; it is not an error.
    """
    _ = db  # Accepted for caller compatibility; ranking never touches the DB.

    try:
        bounded_limit = max(1, int(limit))
    except (TypeError, ValueError):
        bounded_limit = _DEFAULT_LIMIT

    outcome = await _rank_skills_detailed(
        manifests,
        query=query,
        user_id=user_id,
        limit=bounded_limit,
    )
    return outcome.skills, outcome.mode


__all__ = [
    "MAX_QUERY_CHARS",
    "RRF_K",
    "SEMANTIC_FLOOR",
    "SkillRankOutcome",
    "rank_skills",
]
