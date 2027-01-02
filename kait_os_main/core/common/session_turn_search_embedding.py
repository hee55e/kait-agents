"""Session turn embedding index — the ``session`` RAG scope.

Why this module exists
----------------------
``session_turn_search_documents`` is a PostgreSQL FTS/trigram read model. That
gives lexical recall only: a Korean query that shares no surface token with the
stored turn cannot find it. The corpus scope already solved this with vectors
(69,958 in ``kait_corpus_431bd6ce``), and the Owner direction is that *every*
RAG scope has a chroma layer it may switch off, not that only corpus has one.

So this module is the session scope's vector layer. It is deliberately separate
from ``session_turn_search_projection``: that builder is documented as "pure and
embedding-free so it can be tested without DB/API side effects", and putting a
network call inside it would break that contract and the transaction boundary
its callers own.

Scope and axis
--------------
Session is the ``ai`` axis: the partition that matters is which AI instance
produced the turn. That value is a metadata filter, not a collection suffix —
per ``embedding_direct.scope``, only the embedding identity (provider/model/
dimension) belongs in the collection name, because Chroma fixes a collection's
dimension at creation and vectors from different models are not in the same
coordinate space.

The collection is therefore ``scoped_collection_name("kait_sessions")``, which
today resolves to ``kait_sessions_<fingerprint>``. The bare ``kait_sessions``
collection that exists in the store with count 0 was never populated by any
writer; it is not this module's target and is left untouched.

Ordering contract: upsert first, prune second
---------------------------------------------
The corpus writer learned this the expensive way (see
``corpus_routes/indexing.py``): deleting before writing destroyed a document's
index whenever the write failed, leaving it unsearchable with no error
surfaced. This module only upserts, and never deletes as part of indexing. A
turn's ``document_key`` is stable across re-indexing, so upsert is sufficient
and a failed embedding simply leaves the previous vector in place.

Cost posture
------------
Indexing is fire-and-forget and bounded: one embedding call per turn, failures
logged and swallowed, and no retry loop. Turn persistence must never fail or
stall because an embedding provider is slow. Bulk backfill is a separate,
explicitly invoked path (``index_session_turn_search_embeddings``) so that
17,411 existing rows are never re-embedded as a side effect of saving one turn.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Iterable, Sequence
from typing import Any
from uuid import UUID

from kait_os_main.core.embedding_direct.scope import EmbeddingScope, scoped_collection_name

logger = logging.getLogger(__name__)

COLLECTION_SESSION_TURNS = "kait_sessions"

# Embedding text ceiling.
#
# ``search_text`` is capped at 36,000 chars and averages 16,980 across the live
# 17,411 rows. Sending that whole thing to an embedding model is both wasteful
# and lossy: the model truncates at its own token limit, silently keeping only
# the head. We therefore truncate deliberately and record the fact in metadata,
# so a later quality pass can see which turns were clipped rather than guessing.
#
# Head-heavy split: a turn's meaning is carried by the user's question and the
# opening of the answer; the tail keeps the conclusion. 4,000 + 2,000 chars
# stays inside a 8k-token budget for Korean text (roughly 1 char ~ 0.5-1 token)
# with margin for the provider's own tokenizer.
_MAX_EMBED_CHARS = 6_000
_EMBED_HEAD_CHARS = 4_000

_STORE_CACHE: dict[tuple[str, str], Any] = {}
_STORE_CACHE_LOCK = asyncio.Lock()

# Strong references to in-flight indexing tasks.
#
# ``loop.create_task`` keeps only a weak reference: an unreferenced task can be
# garbage-collected mid-execution, which would drop vectors silently and
# intermittently. Holding the task here until it finishes is the documented
# remedy. The set is bounded by concurrency, not by history, because each task
# removes itself in its done callback.
_INFLIGHT_TASKS: set[asyncio.Task[Any]] = set()


# Readiness reasons already reported. The same configuration gap must not log a
# warning on every turn save.
_LOGGED_READINESS_REASONS: set[str] = set()


def _session_embedding_provider_not_ready_reason() -> str | None:
    """Why the configured embedding provider cannot run, or ``None`` when it can.

    The session vector layer is optional. When the provider has no usable
    credential the layer is skipped (writes) or degrades to the lexical path
    (reads) instead of calling a provider that is guaranteed to fail.
    """
    try:
        from kait_os_main.core.memory.embedding.vector_service import resolve_embedding_provider_readiness

        ready, reason = resolve_embedding_provider_readiness(
            None, None, purpose="session turn search embedding"
        )
    except Exception:  # noqa: BLE001 - a broken readiness probe must not break turn saving
        return None
    if ready:
        return None
    return reason or "embedding provider is not configured"


def _log_readiness_once(reason: str) -> None:
    if reason in _LOGGED_READINESS_REASONS:
        return
    _LOGGED_READINESS_REASONS.add(reason)
    logger.warning("[SessionEmbedding] %s", reason)


def _first_ai_instance_id(projections: Sequence[Any]) -> UUID | str | None:
    """The ``ai`` axis value a batch of turn projections belongs to.

    A batch is always one AI instance's turns, so the first non-empty id is the
    partition. Returning ``None`` when nothing carries an id makes the caller fall
    back to the global row instead of inventing a partition.
    """
    for projection in projections:
        value = getattr(projection, "ai_instance_id", None)
        if value:
            return value
    return None


def session_turn_embedding_enabled(ai_instance_id: UUID | str | None = None) -> bool:
    """Whether the session scope writes vectors at all.

    Owner direction is that every RAG scope *has* a chroma layer and may switch
    it off; this flag is that switch. Default on, because a layer nobody writes
    to is not a layer — it is dead code that looks like a feature. Turn saving
    stays correct either way: indexing is fire-and-forget and failures are
    swallowed.

    ``ai_instance_id`` selects the ``ai`` axis partition. Omitting it resolves the
    global row and then the process default, which is exactly the pre-existing
    behaviour: an empty settings table changes nothing.
    """
    try:
        from kait_os_main.core.config import Config

        default = bool(getattr(Config, "SESSION_TURN_SEARCH_EMBEDDING_ENABLED", True))
    except Exception:  # noqa: BLE001 - config import must not break turn saving
        default = True
    try:
        from kait_os_main.core.embedding_direct import scope_settings

        return scope_settings.effective_write_enabled(
            scope="session",
            scope_key=scope_settings.ai_scope_key(ai_instance_id),
            global_default=default,
        )
    except Exception:  # noqa: BLE001 - settings must never break turn saving
        return default


def session_turn_embedding_search_enabled(ai_instance_id: UUID | str | None = None) -> bool:
    """Whether the session scope reads vectors.

    Separate from the write switch so vectors can be populated and inspected
    before anything depends on them. The read path in the postgres_fts provider
    reads the same config key directly; this accessor exists so the settings
    surface and any other consumer ask the same question in one place instead of
    each reaching into ``Config``.
    """
    try:
        from kait_os_main.core.config import Config

        default = bool(getattr(Config, "SESSION_TURN_SEARCH_EMBEDDING_SEARCH_ENABLED", True))
    except Exception:  # noqa: BLE001
        default = True
    try:
        from kait_os_main.core.embedding_direct import scope_settings

        return scope_settings.effective_search_enabled(
            scope="session",
            scope_key=scope_settings.ai_scope_key(ai_instance_id),
            global_default=default,
        )
    except Exception:  # noqa: BLE001
        return default


def _normalize_persist_directory(persist_directory: str | None) -> str:
    if persist_directory:
        from pathlib import Path

        return str(Path(persist_directory).expanduser().resolve())
    try:
        from kait_os_main.core.config import Config

        configured = str(getattr(Config, "CHROMA_PERSIST_DIR", "") or "")
        if configured:
            from pathlib import Path

            return str(Path(configured).expanduser().resolve())
    except Exception as exc:  # noqa: BLE001 - config must not break indexing
        logger.debug("[SessionEmbedding] persist directory unresolved, using store default: %s", exc)
    return ""


def session_turn_collection_name(scope: EmbeddingScope | None = None) -> str:
    """Collection for session-turn vectors, scoped by embedding identity."""
    return scoped_collection_name(COLLECTION_SESSION_TURNS, scope)


async def _get_session_turn_store(persist_directory: str | None = None) -> Any:
    """Return a cached ``ChromaStore`` for the session-turn collection.

    ``chroma_store.get_session_store`` exists in HEAD but references an undefined
    ``COLLECTION_SESSIONS`` constant, so calling it raises ``NameError``; the
    working tree has removed the function outright. Rather than edit a file that
    currently carries unrelated in-progress work, this module resolves the
    collection name through ``scope`` and constructs the store directly. When the
    constant is restored, this can delegate.
    """
    from kait_os_main.core.memory.store.chroma_store import ChromaStore

    collection_name = session_turn_collection_name()
    normalized = _normalize_persist_directory(persist_directory)
    key = (collection_name, normalized)
    async with _STORE_CACHE_LOCK:
        cached = _STORE_CACHE.get(key)
        if cached is not None:
            return cached
        store = ChromaStore(collection_name=collection_name, persist_directory=normalized or None)
        _STORE_CACHE[key] = store
        return store


def _truncate_for_embedding(text: str) -> tuple[str, bool]:
    """Clip ``text`` to the embedding budget, keeping head and tail."""
    normalized = str(text or "").strip()
    if len(normalized) <= _MAX_EMBED_CHARS:
        return normalized, False
    tail_chars = _MAX_EMBED_CHARS - _EMBED_HEAD_CHARS
    head = normalized[:_EMBED_HEAD_CHARS]
    tail = normalized[-tail_chars:] if tail_chars > 0 else ""
    return f"{head}\n...\n{tail}", True


def build_session_turn_embedding_text(projection: Any) -> tuple[str, bool]:
    """Compose the text to embed for one turn projection.

    ``search_text`` already merges body, tool output and the tool-name list, so
    it is the right source; prepending the sender shape gives the model the
    "who said what" signal that a bare concatenation loses.
    """
    search_text = str(getattr(projection, "search_text", "") or "")
    sender_types = getattr(projection, "sender_types", None) or []
    prefix_parts: list[str] = []
    if sender_types:
        prefix_parts.append("Turn participants: " + ", ".join(str(s) for s in sender_types))
    tools_used = getattr(projection, "tools_used", None) or []
    if tools_used:
        prefix_parts.append("Tools: " + ", ".join(str(t) for t in tools_used))
    prefix = "\n".join(prefix_parts)
    combined = f"{prefix}\n\n{search_text}".strip() if prefix else search_text
    return _truncate_for_embedding(combined)


def build_session_turn_embedding_metadata(projection: Any, *, truncated: bool) -> dict[str, Any]:
    """Metadata for one turn vector.

    Chroma accepts only str/int/float/bool values, and rejects ``None``, so every
    optional field is dropped rather than nulled. ``user_id``/``session_id``/
    ``ai_instance_id`` are the logical filters that let one collection serve
    every user and AI instance without partitioning it.
    """
    metadata: dict[str, Any] = {
        "level": "session_turn",
        "document_key": str(getattr(projection, "document_key", "") or ""),
        "embedding_text_truncated": bool(truncated),
        "has_tool_activity": bool(getattr(projection, "has_tool_activity", False)),
    }
    for key in ("user_id", "session_id", "ai_instance_id"):
        value = getattr(projection, key, None)
        if isinstance(value, UUID):
            metadata[key] = str(value)
        elif value:
            metadata[key] = str(value)
    for key in ("turn_id", "execution_id", "trace_key"):
        value = getattr(projection, key, None)
        if value:
            metadata[key] = str(value)
    anchor_ts = getattr(projection, "anchor_message_timestamp", None)
    if anchor_ts is not None:
        try:
            metadata["anchor_message_timestamp"] = anchor_ts.isoformat()
        except Exception as exc:  # noqa: BLE001 - timestamp formatting is best effort
            logger.debug("[SessionEmbedding] anchor timestamp dropped: %s", exc)
    for key in ("sender_types", "tools_used"):
        value = getattr(projection, key, None)
        if value:
            try:
                metadata[key] = json.dumps(list(value), ensure_ascii=False)
            except Exception as exc:  # noqa: BLE001
                logger.debug("[SessionEmbedding] metadata field %s dropped: %s", key, exc)
    return metadata


async def index_session_turn_search_embeddings(
    projections: Sequence[Any],
    *,
    persist_directory: str | None = None,
) -> int:
    """Embed and upsert vectors for ``projections``. Returns the count written.

    Batched like the corpus writer: one ``embed_texts`` call for the whole set,
    with a per-item fallback when the batch raises, so a single bad turn does not
    lose the others. Never deletes. Never raises for provider failures.
    """
    usable = [p for p in projections if p is not None and getattr(p, "document_key", None)]
    if not usable:
        return 0

    readiness_reason = _session_embedding_provider_not_ready_reason()
    if readiness_reason:
        _log_readiness_once(readiness_reason)
        return 0

    texts: list[str] = []
    truncated_flags: list[bool] = []
    for projection in usable:
        text, truncated = build_session_turn_embedding_text(projection)
        texts.append(text)
        truncated_flags.append(truncated)

    if not any(texts):
        return 0

    from kait_os_main.core.memory.embedding.vector_service import VectorService

    vector_service = VectorService()
    embeddings: list[list[float] | None] = [None] * len(texts)
    try:
        batch = await vector_service.embed_texts(texts)
        if len(batch) == len(texts):
            embeddings = list(batch)
        else:
            logger.warning(
                "[SessionEmbedding] batch size mismatch: requested=%d returned=%d",
                len(texts),
                len(batch),
            )
    except Exception as batch_error:  # noqa: BLE001 - provider failure is not fatal
        logger.warning("[SessionEmbedding] batched embedding failed, falling back per-turn: %s", batch_error)

    if any(embedding is None for embedding in embeddings):
        for index, text in enumerate(texts):
            if embeddings[index] is not None or not text:
                continue
            try:
                embeddings[index] = await vector_service.embed_text(text)
            except Exception as item_error:  # noqa: BLE001
                logger.warning(
                    "[SessionEmbedding] failed to embed turn %s: %s",
                    getattr(usable[index], "document_key", "?"),
                    item_error,
                )

    ids: list[str] = []
    vectors: list[list[float]] = []
    metadatas: list[dict[str, Any]] = []
    documents: list[str] = []
    for index, projection in enumerate(usable):
        embedding = embeddings[index]
        if not embedding:
            continue
        ids.append(str(projection.document_key))
        vectors.append(list(embedding))
        metadatas.append(build_session_turn_embedding_metadata(projection, truncated=truncated_flags[index]))
        documents.append(texts[index])

    if not ids:
        return 0

    store = await _get_session_turn_store(persist_directory)
    await store.add(ids=ids, embeddings=vectors, metadatas=metadatas, documents=documents)
    logger.debug("[SessionEmbedding] upserted %d turn vectors into %s", len(ids), session_turn_collection_name())
    return len(ids)


async def index_session_turn_search_embeddings_safely(
    projections: Iterable[Any],
    *,
    persist_directory: str | None = None,
) -> int:
    """``index_session_turn_search_embeddings`` with every failure swallowed.

    Used from the turn-save path, where an embedding problem must not surface as
    a conversation failure.
    """
    try:
        return await index_session_turn_search_embeddings(list(projections), persist_directory=persist_directory)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - never break turn persistence
        logger.warning("[SessionEmbedding] session turn embedding indexing skipped: %s", exc, exc_info=True)
        return 0


def schedule_session_turn_search_embedding(projections: Sequence[Any]) -> asyncio.Task[Any] | None:
    """Fire-and-forget indexing for the current event loop.

    Returns ``None`` when there is nothing to do or no running loop, so callers
    can attach it to a task registry without branching.
    """
    if not session_turn_embedding_enabled(_first_ai_instance_id(projections)):
        return None
    readiness_reason = _session_embedding_provider_not_ready_reason()
    if readiness_reason:
        _log_readiness_once(readiness_reason)
        return None
    usable = [p for p in projections if p is not None and getattr(p, "document_key", None)]
    if not usable:
        return None
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    task = loop.create_task(index_session_turn_search_embeddings_safely(usable))
    _INFLIGHT_TASKS.add(task)
    task.add_done_callback(_INFLIGHT_TASKS.discard)
    return task


def _chroma_result_to_turn_doc(metadata: dict[str, Any], document: str, similarity: float) -> dict[str, Any]:
    """Shape one chroma hit like a ``session_turn_search_documents`` result.

    The provider's result contract is a list of message-shaped dicts, so the
    vector arm has to speak that shape or the caller cannot merge it. The
    distinguishing marker is ``metadata["search_projection"]``: consumers can
    tell a lexical hit from a vector hit without guessing from the score.
    """
    document_key = str(metadata.get("document_key") or "")
    return {
        "message_id": document_key or str(metadata.get("anchor_message_id") or ""),
        "session_id": str(metadata.get("session_id") or ""),
        "ai_instance_id": str(metadata.get("ai_instance_id") or "") or None,
        "sender_type": "turn",
        "message_order": None,
        "content": [{"type": "text", "text": document or ""}],
        "timestamp": metadata.get("anchor_message_timestamp"),
        "metadata": {
            "search_projection": "session_turn_embeddings",
            "document_key": document_key,
            "embedding_text_truncated": bool(metadata.get("embedding_text_truncated")),
            "has_tool_activity": bool(metadata.get("has_tool_activity")),
        },
        "is_tool_related": bool(metadata.get("has_tool_activity")),
        "score": float(similarity),
    }


async def search_session_turn_embeddings(
    query: str,
    *,
    user_id: str | UUID,
    ai_instance_id: str | UUID | None = None,
    session_id: str | UUID | None = None,
    top_k: int = 10,
    persist_directory: str | None = None,
) -> list[dict[str, Any]]:
    """Vector recall over session turns. Returns provider-shaped docs.

    This is the read half of the session scope. Without it the vectors written by
    ``index_session_turn_search_embeddings`` would be a write-only layer, which is
    not a RAG layer at all.

    ``user_id`` is mandatory and always applied as a metadata filter: a vector
    index that can leak another user's conversation is worse than no index. The
    ``ai_instance_id``/``session_id`` filters narrow further when supplied.

    Returns an empty list on any failure. A vector outage must degrade to the
    lexical path rather than fail the search.
    """
    if not query or not str(query).strip():
        return []
    if not user_id:
        return []
    if not session_turn_embedding_search_enabled(ai_instance_id):
        return []
    readiness_reason = _session_embedding_provider_not_ready_reason()
    if readiness_reason:
        _log_readiness_once(readiness_reason)
        return []

    # Chroma accepts exactly one operator per `where` dict, so two or more
    # equality filters must be joined with an explicit ``$and``. A plain
    # multi-key dict raises ``Expected where to have exactly one operator``
    # (chromadb 1.5.9, reproduced 2026-12-22 against the live session
    # collection) — and because the failure is swallowed below, every
    # AI-scoped session search silently got zero vector hits.
    conditions: list[dict[str, Any]] = [{"user_id": str(user_id)}]
    if ai_instance_id:
        conditions.append({"ai_instance_id": str(ai_instance_id)})
    if session_id:
        conditions.append({"session_id": str(session_id)})
    where: dict[str, Any] = conditions[0] if len(conditions) == 1 else {"$and": conditions}

    try:
        from kait_os_main.core.memory.embedding.vector_service import VectorService

        vector_service = VectorService()
        query_embedding = await vector_service.embed_query(str(query))
        if not query_embedding:
            return []
        store = await _get_session_turn_store(persist_directory)
        result = await store.search(query_embedding, n_results=max(int(top_k), 1), where=where)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - degrade to lexical, never fail search
        logger.warning("[SessionEmbedding] session turn vector search skipped: %s", exc)
        return []

    ids = result.get("ids") or []
    if ids and isinstance(ids[0], list):
        ids = ids[0]
    documents = result.get("documents") or []
    if documents and isinstance(documents[0], list):
        documents = documents[0]
    metadatas = result.get("metadatas") or []
    if metadatas and isinstance(metadatas[0], list):
        metadatas = metadatas[0]
    distances = result.get("distances") or []
    if distances and isinstance(distances[0], list):
        distances = distances[0]

    docs: list[dict[str, Any]] = []
    for index, _id in enumerate(ids):
        metadata = metadatas[index] if index < len(metadatas) and isinstance(metadatas[index], dict) else {}
        document = documents[index] if index < len(documents) and isinstance(documents[index], str) else ""
        # Chroma returns a distance; cosine distance 0 means identical, so
        # similarity = 1 - distance keeps the score monotone in relevance and
        # bounded to [0, 1] for the common cosine space.
        distance = distances[index] if index < len(distances) else None
        try:
            similarity = 1.0 - float(distance) if distance is not None else 0.0
        except (TypeError, ValueError):
            similarity = 0.0
        docs.append(_chroma_result_to_turn_doc(metadata, document, similarity))
    return docs


async def delete_session_turn_search_embeddings(
    document_keys: Sequence[str],
    *,
    persist_directory: str | None = None,
) -> int:
    """Remove vectors for turns that no longer exist. Returns deleted count.

    Kept separate from indexing on purpose: pruning inside the write path is what
    made the corpus writer lose indexes on a failed write.
    """
    ids = [str(key) for key in document_keys if key]
    if not ids:
        return 0
    try:
        store = await _get_session_turn_store(persist_directory)
        await store.delete(ids=ids)
        return len(ids)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.warning("[SessionEmbedding] failed to delete %d turn vectors: %s", len(ids), exc)
        return 0


async def session_turn_embedding_stats(
    *,
    user_id: str | UUID | None = None,
    ai_instance_id: str | UUID | None = None,
    persist_directory: str | None = None,
) -> dict[str, Any]:
    """Read-only state of the session scope's vector layer, for the settings gauge.

    Reports what the layer actually holds rather than what it is configured to
    do: ``ready`` is about the collection being reachable, ``vector_count`` is
    the number of vectors stored, and ``collection`` names the physical
    collection so the identity fingerprint is visible.

    ``vector_count`` is the whole collection, not a per-user slice. Chroma can
    filter a search but not count with a ``where`` clause cheaply, and the gauge
    is meant to answer "is this layer alive and populated", not to audit one
    user's rows. ``scope_selector`` states which filter the read path applies so
    the number is never mistaken for a per-user count.
    """
    collection = session_turn_collection_name()
    selector: dict[str, str] = {}
    if user_id:
        selector["user_id"] = str(user_id)
    if ai_instance_id:
        selector["ai_instance_id"] = str(ai_instance_id)
    stats: dict[str, Any] = {
        "scope": "ai",
        "collection": collection,
        "write_enabled": session_turn_embedding_enabled(ai_instance_id),
        "search_enabled": session_turn_embedding_search_enabled(ai_instance_id),
        "scope_selector": selector,
        "vector_count": 0,
        "ready": False,
        "readiness_reason": None,
        "provider_ready": True,
        "provider_readiness_reason": None,
    }
    provider_reason = _session_embedding_provider_not_ready_reason()
    stats["provider_ready"] = provider_reason is None
    stats["provider_readiness_reason"] = provider_reason
    try:
        store = await _get_session_turn_store(persist_directory)
        stats["vector_count"] = int(await store.count(use_cache=False))
        stats["ready"] = True
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - the gauge must render, not raise
        stats["readiness_reason"] = type(exc).__name__
    return stats


__all__ = [
    "COLLECTION_SESSION_TURNS",
    "build_session_turn_embedding_metadata",
    "build_session_turn_embedding_text",
    "delete_session_turn_search_embeddings",
    "index_session_turn_search_embeddings",
    "index_session_turn_search_embeddings_safely",
    "schedule_session_turn_search_embedding",
    "search_session_turn_embeddings",
    "session_turn_collection_name",
    "session_turn_embedding_enabled",
    "session_turn_embedding_search_enabled",
    "session_turn_embedding_stats",
]
