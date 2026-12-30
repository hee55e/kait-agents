"""Vector layer for Skill retrieval — document vectors, cache and backfill.

Why this is separate from ``search_retrieval``
----------------------------------------------
Ranking is pure arithmetic over vectors and scores; producing those vectors is
I/O, caching and failure handling. Keeping them apart means the ranking contract
can be tested with a stub embedder and no network, and the vector layer can be
rewarmed in the background without dragging the ranking rules with it.

What gets embedded, and what deliberately does not
--------------------------------------------------
``skill_search_text`` embeds the **trigger text only**: description,
``when_to_use`` and usage examples (title + prompt). Name, category and tags are
excluded on purpose, and that is a measured decision rather than a preference.

Measured 2026-12-16 on the live 7-Skill catalog with the configured provider
(``aieev`` / ``qwen/qwen3-embedding-8b``, 4096-dim), same queries, same model:

===========================  ==========  ==========
document composition         real match  non-match
===========================  ==========  ==========
name + category + tags +     top 0.4642  top 0.3570
description + examples       (a *wrong* skill outranked a genuine docx match
                             at 0.4132)
trigger text only            >= 0.5004   <= 0.3723
===========================  ==========  ==========

Including identity fields inflated similarity for unrelated queries until a
non-match outscored a real match. Name and tags still matter for retrieval —
they are handled by the exact-name path and the lexical signal, where they are
strong evidence instead of noise in a dense vector.

Body, ``paths``, ``source_ref``, ``authorship``, ``metadata``, ``hooks``,
``agent`` and ``allowed_tools`` are never embedded or transmitted. Only the
metadata fields a caller already holds as ``SkillManifest`` are read here, and
nothing is written back.

Cache design
------------
Vectors are cached in-process, keyed by ``(user_id, embedding identity,
text hash)``:

* **user-separated** — one user's cached vectors are never served to another.
* **model-separated** — the identity string carries provider/model/dimension,
  so a model change cannot silently reuse vectors from a different space.
* **changed parts only** — the key is the hash of the text actually embedded, so
  an unchanged manifest is a cache hit and only edited manifests are re-embedded.
* **never all-per-query** — a lookup misses only on genuinely new text.

Nothing is persisted to Chroma or PostgreSQL. Skill vectors are a derived,
rebuildable projection, and creating a durable collection is not something this
module is authorized to do on its own.

Cold start and backfill
-----------------------
A large catalog must not pay for its whole index on one user query. When more
documents are missing than the inline budget allows, the query proceeds without
the semantic signal and a bounded background task warms the cache instead, so
later queries can use it once complete. Each automatic warm is bounded to 256
unique triggers. ``prepare_skill_vectors`` reports that honestly via
``complete=False`` rather than ranking over a partial index — a semantic ranking
that silently omits documents cannot be trusted to have found the right answer.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import re
import threading
import unicodedata
from array import array
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from uuid import UUID

from kait_os_main.core.common.env_flags import env_float, env_int, is_truthy_env_var

if TYPE_CHECKING:  # pragma: no cover - typing only
    from kait_os_main.core.skills.contracts import SkillManifest

logger = logging.getLogger(__name__)

#: Composition version. Changing how ``skill_search_text`` assembles text must
#: change this, or cached vectors from the old composition would be reused.
SKILL_SEARCH_TEXT_VERSION = "trigger-v1"

#: Per-document ceiling. Descriptions are capped at 4000 chars by contract and
#: usage examples at 4000 each; sending all of it wastes tokens on text that
#: cannot add trigger signal.
SKILL_SEARCH_TEXT_MAX_CHARS = 2000

_DEFAULT_CACHE_MAX_ENTRIES = env_int("KAIT_SKILL_SEARCH_CACHE_MAX_ENTRIES", 12_288, minimum=1)
_CACHE_BYTE_LIMIT = 192 * 1024 * 1024
_AUTO_WARM_LIMIT = 256
# The provider accepts at most 64 documents in one isolated request, so a cold
# catalog is embedded in chunks of this size that run concurrently.
_EMBED_BATCH_SIZE = 32
# The whole catalog is embedded inline on a cold start when it fits this cap:
# measured 2026-12-22, 297 manifests in 32-document chunks finish in ~1.7s.
# The provider rejects a batch over 64, so the work is chunked, not capped.
_DEFAULT_INLINE_MAX_DOCS = env_int("KAIT_SKILL_SEARCH_INLINE_MAX_DOCS", 512, minimum=1)
_DEFAULT_BUDGET_MS = env_float("KAIT_SKILL_SEARCH_EMBED_BUDGET_MS", 6000.0, minimum=1.0)


# ---------------------------------------------------------------------------
# Embedding text
# ---------------------------------------------------------------------------


def skill_search_text(manifest: "SkillManifest") -> str:
    """The text embedded for ``manifest``: trigger signal only.

    Deliberately excludes ``name``, ``category``, ``tags``, ``body``, ``paths``
    and every provenance field; see the module docstring for the measurement
    that made that the right choice.
    """
    parts: list[str] = []

    description = (getattr(manifest, "description", None) or "").strip()
    if description:
        parts.append(description)

    when_to_use = (getattr(manifest, "when_to_use", None) or "").strip()
    if when_to_use:
        parts.append(when_to_use)

    for example in getattr(manifest, "usage_examples", None) or []:
        title = (getattr(example, "title", None) or "").strip()
        prompt = (getattr(example, "prompt", None) or "").strip()
        joined = " ".join(part for part in (title, prompt) if part)
        if joined:
            parts.append(joined)

    text = " | ".join(parts)
    return text[:SKILL_SEARCH_TEXT_MAX_CHARS] if embeddable(text) else ""


def skill_search_text_hash(text: str) -> str:
    """Stable hash of embedded text, carrying the composition version."""
    payload = f"{SKILL_SEARCH_TEXT_VERSION}\x00{text}".encode()
    return hashlib.sha256(payload).hexdigest()


# ---------------------------------------------------------------------------
# Embedding availability and identity
# ---------------------------------------------------------------------------


def skill_search_embedding_enabled() -> bool:
    """Whether the semantic signal may run right now.

    Reuses the already-approved embedding switch rather than introducing a new
    one: ``MEMORY_ENABLED`` is what every other semantic read path in this
    codebase gates on, so a deployment that has embeddings off does not get a
    second, differently-behaving embedding path from Skill search.
    """
    if not is_truthy_env_var("KAIT_SKILL_SEARCH_EMBEDDING_ENABLED", default="true"):
        return False
    try:
        from kait_os_main.core.config import Config

        return bool(getattr(Config, "MEMORY_ENABLED", False))
    except Exception as exc:  # noqa: BLE001 - config import must not break search
        logger.debug("[SkillSearch] embedding gate unavailable: %s", type(exc).__name__)
        return False


def embedding_identity() -> str:
    """Provider/model/dimension of the vector space this module uses.

    Read from the shared scope resolver so Skill search cannot drift onto a
    different identity than the rest of the system.
    """
    try:
        from kait_os_main.core.embedding_direct.scope import resolve_embedding_identity

        identity = resolve_embedding_identity()
        if not identity.provider or not identity.model:
            return 'unresolved'
        return f"{identity.provider}/{identity.model}/{identity.dimension or 'auto'}"
    except Exception as exc:  # noqa: BLE001 - identity failure degrades to a safe key
        logger.debug("[SkillSearch] embedding identity unresolved: %s", type(exc).__name__)
        return "unresolved"


def _vector_service() -> Any:
    """The shared embedding service. Indirection exists so tests can stub it."""
    from kait_os_main.core.memory.embedding.vector_service import get_vector_service

    service = get_vector_service()
    actual = f'{service.provider}/{service.model}/{service.dimensions or "auto"}'
    if actual != embedding_identity():
        raise ValueError('Embedding service identity changed; refresh required')
    return service


# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------


def _configured_dimension(identity: str) -> int | None:
    # Model identifiers may themselves contain '/'. An auto width is learned on first use.
    width = identity.rsplit('/', 1)[-1]
    return int(width) if width.isascii() and width.isdecimal() else None


def embedding_budget_ms() -> float:
    return _DEFAULT_BUDGET_MS


class _VectorCache:
    """Bounded LRU of document vectors, keyed by user + identity + text hash."""

    def __init__(self, max_entries: int = _DEFAULT_CACHE_MAX_ENTRIES) -> None:
        self._entries: OrderedDict[str, array] = OrderedDict()
        self._bytes = 0
        self._widths: dict[str, int] = {}
        self._lock = threading.Lock()
        self.max_entries = max_entries
        self.hits = 0
        self.misses = 0

    def fits(self, identity: str, size: int) -> bool:
        with self._lock:
            width = self._widths.get(identity, 0)
        dimension = _configured_dimension(identity)
        if dimension is not None:
            if not 0 < dimension <= 16384:
                return False
            width = dimension * array('f').itemsize
        return size <= self.max_entries and size * width <= _CACHE_BYTE_LIMIT

    def get(self, key: str) -> array | None:
        with self._lock:
            vector = self._entries.get(key)
            if vector is None:
                self.misses += 1
                return None
            self._entries.move_to_end(key)
            self.hits += 1
            return vector

    def put(self, key: str, vector: array) -> None:
        with self._lock:
            prior = self._entries.pop(key, None)
            if prior is not None:
                self._bytes -= len(prior) * prior.itemsize
            self._entries[key] = vector
            width = len(vector) * vector.itemsize
            self._bytes += width
            identity = key.split('|', 2)[1]
            if identity not in self._widths and len(self._widths) >= 64:
                self._widths.pop(next(iter(self._widths)))
            self._widths[identity] = width
            while len(self._entries) > self.max_entries or self._bytes > _CACHE_BYTE_LIMIT:
                _, evicted = self._entries.popitem(last=False)
                self._bytes -= len(evicted) * evicted.itemsize

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._bytes = 0
            self._widths.clear()
            self.hits = 0
            self.misses = 0

    def stats(self) -> dict[str, Any]:
        with self._lock:
            total = self.hits + self.misses
            return {
                "entries": len(self._entries),
                "vector_bytes": self._bytes,
                "max_entries": self.max_entries,
                "hits": self.hits,
                "misses": self.misses,
                "hit_rate": round(self.hits / total, 4) if total else 0.0,
            }


_CACHE = _VectorCache()

# Single-flight: concurrent queries must not each embed the same missing text.
_INFLIGHT: dict[tuple[asyncio.AbstractEventLoop, str], asyncio.Future[Any]] = {}

# Strong references to background backfill tasks. ``create_task`` keeps only a
# weak reference, so an unreferenced task can be collected mid-flight and drop
# vectors silently.
_BACKFILL_TASKS: dict[tuple[asyncio.AbstractEventLoop, str, str], asyncio.Task[Any]] = {}


def _cache_key(user_key: str, identity: str, text_hash: str) -> str:
    return f"{user_key}|{identity}|{text_hash}"


def _user_key(user_id: UUID | str | None) -> str:
    return str(user_id) if user_id else "anonymous"


def clear_skill_search_cache() -> None:
    """Drop every cached vector. Used by tests and by explicit invalidation."""
    _CACHE.clear()


def skill_search_cache_stats() -> dict[str, Any]:
    return _CACHE.stats()


# ---------------------------------------------------------------------------
# Vector preparation
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SkillVectorBatch:
    """Vectors aligned to the input manifests, plus the honesty flags.

    ``vectors[i]`` is ``None`` when manifest ``i`` has no embeddable text.
    ``complete`` means every embeddable manifest has a vector; only then may the
    caller rank semantically.
    """

    vectors: list[array | None] = field(default_factory=list)
    complete: bool = False
    embedded: int = 0
    cache_hits: int = 0
    reason: str | None = None


# Reject obvious sensitive or environment-specific input before any embedding call.
_PRIVATE_TEXT = re.compile(
    r"(?i)(?:[a-z]:[\\/]|[/\\](?:home|users|mnt|var|etc|private|tmp|root)[/\\]|"
    r"(?:https?|file|assets?|project|skill)://|[\w.+-]+@[\w.-]+\.\w+|"
    r"(?:bearer|password|passwd|secret|access[_ -]?token|api[_ -]?key)\s*[:= ]\s*\S+|"
    r"(?:sk-|gh[pousr]_|github_pat_|AKIA)[A-Za-z0-9_-]{8,}|[a-z0-9_=-]{48,}|"
    r"\b[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\b|-----BEGIN .{0,24}PRIVATE KEY)"
)


def embeddable(text: str) -> bool:
    # Screen the representation the provider will see, including full-width punctuation.
    return bool(text.strip()) and not _PRIVATE_TEXT.search(unicodedata.normalize('NFKC', text))


def _validated_vector(value: Any, dimension: int | None = None) -> array | None:
    if not isinstance(value, (list, tuple)) or not 0 < len(value) <= 16384:
        return None
    if dimension is not None and len(value) != dimension:
        return None
    if not all(type(x) in (int, float) and math.isfinite(x) for x in value):
        return None
    length = math.hypot(*value)
    if not length or not math.isfinite(length):
        return None
    return array('f', (x / length for x in value))


async def _embed_missing(missing: list[tuple[str, str]], *, timeout_s: float) -> dict[str, array | None]:
    """Single flight per loop and identity. Even short responses and cancellation settle all waiters."""
    loop = asyncio.get_running_loop()
    futures = {}
    owned = []
    for key, text in missing:
        future = _INFLIGHT.get((loop, key))
        if future is None:
            future = loop.create_future()
            _INFLIGHT[loop, key] = future
            owned.append((key, text, future))
        futures[key] = future

    async def _embed_chunk(chunk: list[tuple[str, str, asyncio.Future[Any]]]) -> None:
        """One provider request, all-or-nothing for the documents it carries."""
        identity = chunk[0][0].split('|', 2)[1]
        if identity != embedding_identity():
            raise ValueError('Embedding configuration changed')
        vectors = await asyncio.wait_for(
            _vector_service().embed_isolated([text for _, text, _ in chunk], is_query=False), timeout=timeout_s
        )
        if len(vectors) == len(chunk) and identity == embedding_identity():
            dimension = _configured_dimension(identity)
            packed = [_validated_vector(v, dimension) for v in vectors]
            if all(packed) and len({len(v) for v in packed if v is not None}) == 1:
                for (key, _, future), vector in zip(chunk, packed, strict=True):
                    assert vector is not None
                    _CACHE.put(key, vector)
                    future.set_result(vector)

    try:
        if owned:
            # The provider rejects a batch over 64, so the work is chunked and the
            # chunks run concurrently under the one shared deadline. A single
            # chunk of <=64 keeps the all-or-nothing behaviour of one request.
            chunks = [owned[i:i + _EMBED_BATCH_SIZE] for i in range(0, len(owned), _EMBED_BATCH_SIZE)]
            results = await asyncio.gather(*[_embed_chunk(chunk) for chunk in chunks], return_exceptions=True)
            for outcome in results:
                if isinstance(outcome, BaseException):
                    raise outcome
    except Exception as exc:  # Provider errors may contain user input; log only their type.
        logger.info('[SkillSearch] document embedding unavailable: %s', type(exc).__name__)
    finally:
        for key, _, future in owned:
            if not future.done():
                future.set_result(None)
            _INFLIGHT.pop((loop, key), None)
    pending = [f for f in futures.values() if not f.done()]
    if pending:
        await asyncio.wait(pending, timeout=timeout_s)
    return {key: f.result() if f.done() and not f.cancelled() else None for key, f in futures.items()}


async def embed_skill_query(query: str, *, budget_ms: float | None = None) -> array | None:
    if not embeddable(query) or (budget_ms is not None and budget_ms <= 0):
        return None
    timeout_s = (budget_ms if budget_ms is not None else _DEFAULT_BUDGET_MS) / 1000.0
    try:
        identity = embedding_identity()
        if identity == 'unresolved':
            return None
        vectors = await asyncio.wait_for(_vector_service().embed_isolated([query], is_query=True), timeout=timeout_s)
        if len(vectors) != 1 or embedding_identity() != identity:
            return None
        return _validated_vector(vectors[0], _configured_dimension(identity))
    except Exception as exc:
        logger.info('[SkillSearch] query embedding unavailable: %s', type(exc).__name__)
        return None


async def prepare_skill_vectors(
    manifests: "list[SkillManifest]",
    *,
    user_id: UUID | str | None,
    inline_max_docs: int | None = None,
    budget_ms: float | None = None,
) -> SkillVectorBatch:
    """Return vectors for ``manifests``, embedding only what is genuinely new.

    A cold catalog larger than ``inline_max_docs`` is not embedded on the query
    path: the batch comes back ``complete=False`` and a background backfill is
    scheduled. Until the full set is available the caller uses lexical matches.
    """
    if not manifests:
        return SkillVectorBatch(vectors=[], complete=True)

    identity = embedding_identity()
    user_key = _user_key(user_id)
    # No background thrash: a partial or unidentifiable index must not be billed on each query.
    if identity == 'unresolved' or not _CACHE.fits(identity, len(manifests)):
        return SkillVectorBatch(vectors=[], complete=False, reason='embedding_index_unavailable')
    max_inline = inline_max_docs if inline_max_docs is not None else _DEFAULT_INLINE_MAX_DOCS
    timeout_s = max(0.001, (budget_ms if budget_ms is not None else _DEFAULT_BUDGET_MS) / 1000.0)

    texts = [skill_search_text(manifest) for manifest in manifests]
    keys = [_cache_key(user_key, identity, skill_search_text_hash(text)) if text else "" for text in texts]

    vectors: list[array | None] = [None] * len(manifests)
    cache_hits = 0
    missing: list[tuple[str, str]] = []
    seen: set[str] = set()

    for index, (text, key) in enumerate(zip(texts, keys, strict=False)):
        if not text:
            continue
        cached = _CACHE.get(key)
        if cached is not None:
            vectors[index] = cached
            cache_hits += 1
            continue
        if key not in seen:
            seen.add(key)
            missing.append((key, text))

    if not missing:
        return SkillVectorBatch(vectors=vectors, complete=True, cache_hits=cache_hits)

    if len(missing) > max_inline:
        schedule_skill_search_backfill(manifests, user_id=user_id)
        return SkillVectorBatch(
            vectors=vectors,
            complete=False,
            cache_hits=cache_hits,
            reason="cold_start_backfill_scheduled",
        )

    resolved = await _embed_missing(missing, timeout_s=timeout_s)

    embedded = 0
    for index, key in enumerate(keys):
        if not key or vectors[index] is not None:
            continue
        vector = resolved.get(key)
        if vector:
            vectors[index] = vector
            embedded += 1

    complete = all(vector is not None for vector, text in zip(vectors, texts, strict=False) if text)
    if not complete:
        return SkillVectorBatch(
            vectors=vectors,
            complete=False,
            embedded=embedded,
            cache_hits=cache_hits,
            reason="embedding_incomplete",
        )

    return SkillVectorBatch(vectors=vectors, complete=True, embedded=embedded, cache_hits=cache_hits)


async def backfill_skill_search_vectors(
    manifests: "list[SkillManifest]",
    *,
    user_id: UUID | str | None,
    batch_size: int = 64,
    max_documents: int | None = None,
) -> int:
    """Warm missing triggers; the automatic path also caps total documents.

    Bulk path, never called from a user query. Returns how many vectors were
    produced. Failures are logged and swallowed: a cold cache is a latency cost,
    not a reason to fail anything.
    """
    identity = embedding_identity()
    user_key = _user_key(user_id)

    if identity == 'unresolved' or not _CACHE.fits(identity, len(manifests)) or not skill_search_embedding_enabled():
        return 0
    pending = {}
    for manifest in manifests:
        text = skill_search_text(manifest)
        if text:
            key = _cache_key(user_key, identity, skill_search_text_hash(text))
            if _CACHE.get(key) is None:
                pending[key] = text
                if max_documents is not None and len(pending) >= max_documents:
                    break
    produced = 0
    size = max(1, min(batch_size, 64))
    items = list(pending.items())
    for start in range(0, len(items), size):
        if (embedding_identity() != identity or not skill_search_embedding_enabled()
                or not _CACHE.fits(identity, len(manifests))):
            break
        chunk = [(k, t) for k, t in items[start:start + size] if _CACHE.get(k) is None]
        resolved = await _embed_missing(chunk, timeout_s=_DEFAULT_BUDGET_MS / 1000.0)
        produced += sum(bool(v) for v in resolved.values())
        if any(not v for v in resolved.values()):
            break
    return produced


def schedule_skill_search_backfill(
    manifests: "list[SkillManifest]", *, user_id: UUID | str | None,
) -> "asyncio.Task[Any] | None":
    """Coalesce same-account warms, bound concurrent work and never index over capacity."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    key = (loop, _user_key(user_id), embedding_identity())
    if key in _BACKFILL_TASKS:
        return _BACKFILL_TASKS[key]
    if len(_BACKFILL_TASKS) >= 4 or len(manifests) > _CACHE.max_entries:
        return None

    async def _run() -> None:
        try:
            await backfill_skill_search_vectors(manifests, user_id=user_id, max_documents=_AUTO_WARM_LIMIT)
        except Exception as exc:
            logger.info('[SkillSearch] background backfill stopped: %s', type(exc).__name__)

    task = loop.create_task(_run())
    _BACKFILL_TASKS[key] = task
    task.add_done_callback(lambda _: _BACKFILL_TASKS.pop(key, None))
    return task


__all__ = [
    "SKILL_SEARCH_TEXT_MAX_CHARS",
    "SKILL_SEARCH_TEXT_VERSION",
    "SkillVectorBatch",
    "backfill_skill_search_vectors",
    "clear_skill_search_cache",
    "embed_skill_query",
    "embedding_identity",
    "prepare_skill_vectors",
    "schedule_skill_search_backfill",
    "skill_search_cache_stats",
    "skill_search_embedding_enabled",
    "skill_search_text",
    "skill_search_text_hash",
]
