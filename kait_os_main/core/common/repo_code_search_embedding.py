"""Vector layer for the repo RAG scope.

The repo scope is the ``user`` axis: an index of *this user's* code, keyed by
``user_id``. Until now it had no chroma layer at all — the project index is a
sqlite symbol/relation snapshot, which answers "where is ``X`` defined" exactly
and cannot answer "where is retry handled" at all. Every RAG scope is meant to
have a chroma layer that can be switched off, so this module supplies the repo
one.

Unit of embedding: **the file**, not the definition.
The snapshot carries 69,097 definitions. Embedding each one measures at ~74ms
per text on this provider, so a full pass is roughly 85 minutes, and the text
would be little more than a symbol name — which is what the sqlite
``definitions_name`` index already matches. A file-level vector (module path,
module name, and the definitions the file owns) costs ~4,491 texts (~5.5 min)
and answers the question the symbol index cannot: which file is about this.

Text is built from the snapshot only, never from source. The project indexer
emits identifier-only evidence on purpose ("no source literals/credentials in
storage"); reading source here would reintroduce exactly what that avoided.
The cost of that choice is honest and bounded: recall is over names and paths,
so a query phrased purely in prose terms the identifiers never use will not
find the file. Adding docstrings is a parser change plus a rebuild, and is
deliberately not smuggled in here.

Write and read are separate switches, like the session scope: a deployment can
populate vectors before trusting them, or read them without paying to write.
The read half is additive — it only contributes candidates the snapshot query
did not return, so it cannot remove an exact symbol hit.
"""

from __future__ import annotations

import asyncio
import json
import logging
import zlib
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any
from uuid import UUID

from kait_os_main.core.embedding_direct.scope import EmbeddingScope, scoped_collection_name

logger = logging.getLogger(__name__)

COLLECTION_REPO_CODE = "kait_repo_code"

# One file's embedding text: path, module, and the definitions it owns. Bounded
# because a large module can own hundreds of definitions and the tail adds no
# recall that the head did not already carry.
_MAX_EMBED_CHARS = 4_000
_MAX_DEFINITIONS_IN_TEXT = 120

_STORE_CACHE: dict[tuple[str, str], Any] = {}
_STORE_CACHE_LOCK = asyncio.Lock()

# Strong references to fire-and-forget tasks. ``loop.create_task`` alone keeps
# only a weak reference, so a scheduled index can be collected mid-flight.
_INFLIGHT_TASKS: set[asyncio.Task[Any]] = set()


def repo_code_embedding_enabled(user_id: UUID | str | None = None) -> bool:
    """Whether the repo scope writes vectors at all.

    Default on for the same reason as the session scope: a layer nobody writes
    to is dead code wearing a feature's clothes. Indexing is scheduled after the
    snapshot publishes and swallows its own failures, so a build stays correct
    either way.

    ``user_id`` selects the ``user`` axis partition. Omitting it resolves the
    global row and then the process default, which is the pre-existing behaviour.
    """
    try:
        from kait_os_main.core.config import Config

        default = bool(getattr(Config, "REPO_CODE_SEARCH_EMBEDDING_ENABLED", True))
    except Exception:  # noqa: BLE001 - config import must not break indexing
        default = True
    try:
        from kait_os_main.core.embedding_direct import scope_settings

        return scope_settings.effective_write_enabled(
            scope="repo",
            scope_key=scope_settings.user_scope_key(user_id),
            global_default=default,
        )
    except Exception:  # noqa: BLE001 - settings must never break indexing
        return default


def repo_code_embedding_search_enabled(user_id: UUID | str | None = None) -> bool:
    """Whether the repo scope reads vectors.

    Separate from the write switch so vectors can be populated and inspected
    before anything depends on them.
    """
    try:
        from kait_os_main.core.config import Config

        default = bool(getattr(Config, "REPO_CODE_SEARCH_EMBEDDING_SEARCH_ENABLED", True))
    except Exception:  # noqa: BLE001
        default = True
    try:
        from kait_os_main.core.embedding_direct import scope_settings

        return scope_settings.effective_search_enabled(
            scope="repo",
            scope_key=scope_settings.user_scope_key(user_id),
            global_default=default,
        )
    except Exception:  # noqa: BLE001
        return default


def _normalize_persist_directory(persist_directory: str | None) -> str:
    if persist_directory:
        return str(Path(persist_directory).expanduser().resolve())
    try:
        from kait_os_main.core.config import Config

        configured = str(getattr(Config, "CHROMA_PERSIST_DIR", "") or "")
        if configured:
            return str(Path(configured).expanduser().resolve())
    except Exception as exc:  # noqa: BLE001 - config must not break indexing
        logger.debug("[RepoEmbedding] persist directory unresolved, using store default: %s", exc)
    return ""


def repo_code_collection_name(scope: EmbeddingScope | None = None) -> str:
    """Collection for repo-code vectors, scoped by embedding identity."""
    return scoped_collection_name(COLLECTION_REPO_CODE, scope)


def repo_code_scope(user_id: str | UUID | None) -> EmbeddingScope:
    """The repo scope for ``user_id``. Repo is the ``user`` axis."""
    return EmbeddingScope(axis="user", user_id=user_id)


async def _get_repo_code_store(persist_directory: str | None = None) -> Any:
    """Return a cached ``ChromaStore`` for the repo-code collection.

    Built directly from ``ChromaStore`` rather than through a
    ``chroma_store.get_*_store`` helper: that module currently carries unrelated
    in-progress work, and the collection name already comes from ``scope``.
    """
    from kait_os_main.core.memory.store.chroma_store import ChromaStore

    collection_name = repo_code_collection_name()
    normalized = _normalize_persist_directory(persist_directory)
    key = (collection_name, normalized)
    async with _STORE_CACHE_LOCK:
        cached = _STORE_CACHE.get(key)
        if cached is not None:
            return cached
        store = ChromaStore(collection_name=collection_name, persist_directory=normalized or None)
        _STORE_CACHE[key] = store
        return store


def repo_code_document_key(user_id: str | UUID, path: str) -> str:
    """Stable id for one file's vector.

    Includes ``user_id`` because two users indexing the same relative path are
    different documents; without it a shared collection would let one user's
    refresh overwrite the other's vector.
    """
    return f"{user_id}:{path}"


def build_repo_code_embedding_text(entry: dict[str, Any]) -> str:
    """Embedding text for one indexed file, from snapshot facts only."""
    path = str(entry.get("path") or "")
    module = str(entry.get("module") or "")
    definitions = entry.get("definitions") or []

    lines = [f"file {path}"]
    if module:
        lines.append(f"module {module}")
    rendered: list[str] = []
    for definition in definitions[:_MAX_DEFINITIONS_IN_TEXT]:
        kind = str(definition.get("kind") or "")
        name = str(definition.get("name") or "")
        qualname = str(definition.get("qualname") or name)
        if not name:
            continue
        rendered.append(f"{kind} {qualname}".strip())
    if rendered:
        lines.append("definitions: " + ", ".join(rendered))
        omitted = len(definitions) - _MAX_DEFINITIONS_IN_TEXT
        if omitted > 0:
            lines.append(f"... and {omitted} more definitions")
    return "\n".join(lines)[:_MAX_EMBED_CHARS]


def build_repo_code_embedding_metadata(
    entry: dict[str, Any],
    *,
    user_id: str | UUID,
) -> dict[str, Any]:
    """Metadata for one file vector.

    Chroma accepts only str/int/float/bool and rejects ``None``, so optional
    fields are dropped rather than nulled. ``user_id`` is the logical filter that
    lets one collection serve every user without partitioning it.
    """
    definitions = entry.get("definitions") or []
    kinds: dict[str, int] = {}
    for definition in definitions:
        kind = str(definition.get("kind") or "unknown")
        kinds[kind] = kinds.get(kind, 0) + 1
    metadata: dict[str, Any] = {
        "level": "repo_code",
        "user_id": str(user_id),
        "path": str(entry.get("path") or ""),
        "definition_count": len(definitions),
    }
    module = str(entry.get("module") or "")
    if module:
        metadata["module"] = module
    if kinds:
        metadata["definition_kinds"] = json.dumps(kinds, ensure_ascii=False, sort_keys=True)
    return metadata


def repo_code_entries_from_snapshot(connection: Any) -> list[dict[str, Any]]:
    """Build embedding entries from an open project-index snapshot.

    Reads the ``files`` table only: each row already carries the parsed model
    (zlib-compressed JSON) that the build produced, so this needs no file reads
    and no second parse. A row whose model cannot be decoded is skipped rather
    than failing the whole pass.
    """
    entries: list[dict[str, Any]] = []
    for row in connection.execute("SELECT path, model FROM files"):
        try:
            model = json.loads(zlib.decompress(row["model"]))
        except Exception:  # noqa: BLE001 - one corrupt row must not stop the pass
            logger.debug("[RepoEmbedding] skipped undecodable model for %s", row["path"])
            continue
        entries.append(
            {
                "path": str(row["path"]),
                "module": str(model.get("module") or ""),
                "definitions": list(model.get("definitions") or []),
            }
        )
    return entries


async def index_repo_code_search_embeddings(
    entries: Sequence[dict[str, Any]],
    *,
    user_id: str | UUID,
    persist_directory: str | None = None,
) -> int:
    """Embed and upsert vectors for ``entries``. Returns the count written.

    Batched like the corpus and session writers: one ``embed_texts`` call with a
    per-item fallback, so one bad file does not lose the rest. Never deletes;
    pruning is a separate call so a failed write cannot empty the index.
    """
    if not user_id:
        return 0
    usable = [entry for entry in entries if entry and entry.get("path")]
    if not usable:
        return 0

    texts = [build_repo_code_embedding_text(entry) for entry in usable]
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
                "[RepoEmbedding] batch size mismatch: requested=%d returned=%d",
                len(texts),
                len(batch),
            )
    except Exception as batch_error:  # noqa: BLE001 - provider failure is not fatal
        logger.warning("[RepoEmbedding] batched embedding failed, falling back per-file: %s", batch_error)

    if any(embedding is None for embedding in embeddings):
        for index, text in enumerate(texts):
            if embeddings[index] is not None or not text:
                continue
            try:
                embeddings[index] = await vector_service.embed_text(text)
            except Exception as item_error:  # noqa: BLE001
                logger.warning(
                    "[RepoEmbedding] failed to embed %s: %s",
                    usable[index].get("path", "?"),
                    item_error,
                )

    ids: list[str] = []
    vectors: list[list[float]] = []
    metadatas: list[dict[str, Any]] = []
    documents: list[str] = []
    for index, entry in enumerate(usable):
        embedding = embeddings[index]
        if not embedding:
            continue
        ids.append(repo_code_document_key(user_id, str(entry["path"])))
        vectors.append(list(embedding))
        metadatas.append(build_repo_code_embedding_metadata(entry, user_id=user_id))
        documents.append(texts[index])

    if not ids:
        return 0

    store = await _get_repo_code_store(persist_directory)
    await store.add(ids=ids, embeddings=vectors, metadatas=metadatas, documents=documents)
    logger.debug(
        "[RepoEmbedding] upserted %d file vectors into %s", len(ids), repo_code_collection_name()
    )
    return len(ids)


async def index_repo_code_search_embeddings_safely(
    entries: Iterable[dict[str, Any]],
    *,
    user_id: str | UUID,
    persist_directory: str | None = None,
) -> int:
    """``index_repo_code_search_embeddings`` with every failure swallowed.

    Used from the build path, where an embedding problem must not turn a
    successful snapshot publication into a failed build.
    """
    try:
        return await index_repo_code_search_embeddings(
            list(entries), user_id=user_id, persist_directory=persist_directory
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - never break the build
        logger.warning("[RepoEmbedding] repo code embedding indexing skipped: %s", exc, exc_info=True)
        return 0


def schedule_repo_code_search_embedding(
    entries: Sequence[dict[str, Any]],
    *,
    user_id: str | UUID,
) -> asyncio.Task[Any] | None:
    """Fire-and-forget indexing for the current event loop.

    Returns ``None`` when there is nothing to do or no running loop, so callers
    can attach it to a task registry without branching.
    """
    if not repo_code_embedding_enabled(user_id) or not user_id:
        return None
    usable = [entry for entry in entries if entry and entry.get("path")]
    if not usable:
        return None
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    task = loop.create_task(
        index_repo_code_search_embeddings_safely(usable, user_id=user_id)
    )
    _INFLIGHT_TASKS.add(task)
    task.add_done_callback(_INFLIGHT_TASKS.discard)
    return task


def _chroma_result_to_repo_doc(metadata: dict[str, Any], document: str, similarity: float) -> dict[str, Any]:
    """Shape one chroma hit like a repo-code candidate.

    ``search_projection`` marks the hit as a vector candidate so a consumer can
    tell it from an exact snapshot match without inferring from the score.
    """
    return {
        "path": str(metadata.get("path") or ""),
        "module": str(metadata.get("module") or ""),
        "definition_count": int(metadata.get("definition_count") or 0),
        "content": document or "",
        "score": float(similarity),
        "metadata": {
            "search_projection": "repo_code_embeddings",
            "path": str(metadata.get("path") or ""),
        },
    }


async def search_repo_code_embeddings(
    query: str,
    *,
    user_id: str | UUID,
    top_k: int = 10,
    persist_directory: str | None = None,
) -> list[dict[str, Any]]:
    """Vector recall over indexed repo files. Returns candidate dicts.

    This is the read half of the repo scope; without it the vectors written by
    ``index_repo_code_search_embeddings`` would be a write-only layer, which is
    not a RAG layer at all.

    ``user_id`` is mandatory and always applied as a metadata filter: a vector
    index that can surface another user's code is worse than no index.

    Returns an empty list on any failure, so a vector outage degrades to the
    exact snapshot query instead of failing discovery.
    """
    if not query or not str(query).strip():
        return []
    if not user_id:
        return []
    if not repo_code_embedding_search_enabled(user_id):
        return []

    where: dict[str, Any] = {"user_id": str(user_id)}
    try:
        from kait_os_main.core.memory.embedding.vector_service import VectorService

        vector_service = VectorService()
        query_embedding = await vector_service.embed_query(str(query))
        if not query_embedding:
            return []
        store = await _get_repo_code_store(persist_directory)
        result = await store.search(query_embedding, n_results=max(int(top_k), 1), where=where)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - degrade to exact lookup, never fail discovery
        logger.warning("[RepoEmbedding] repo code vector search skipped: %s", exc)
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
        distance = distances[index] if index < len(distances) else None
        try:
            similarity = 1.0 - float(distance) if distance is not None else 0.0
        except (TypeError, ValueError):
            similarity = 0.0
        docs.append(_chroma_result_to_repo_doc(metadata, document, similarity))
    return docs


async def delete_repo_code_search_embeddings(
    document_keys: Sequence[str],
    *,
    persist_directory: str | None = None,
) -> int:
    """Remove vectors for files that no longer exist. Returns deleted count.

    Kept out of the write path on purpose: pruning inside indexing is what made
    the corpus writer lose its index on a failed write.
    """
    ids = [str(key) for key in document_keys if key]
    if not ids:
        return 0
    try:
        store = await _get_repo_code_store(persist_directory)
        await store.delete(ids=ids)
        return len(ids)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.warning("[RepoEmbedding] failed to delete %d repo vectors: %s", len(ids), exc)
        return 0


async def repo_code_embedding_stats(
    *,
    user_id: str | UUID,
    persist_directory: str | None = None,
) -> dict[str, Any]:
    """Read-only state of the repo scope's vector layer, for the settings gauge.

    Reports what the layer actually holds rather than what it is configured to
    do: ``ready`` is about the collection being reachable, ``vector_count`` is
    the number of vectors stored for this user, and ``collection`` names the
    physical collection so the identity fingerprint is visible.
    """
    collection = repo_code_collection_name()
    stats: dict[str, Any] = {
        "scope": "user",
        "user_id": str(user_id) if user_id else None,
        "collection": collection,
        "write_enabled": repo_code_embedding_enabled(user_id),
        "search_enabled": repo_code_embedding_search_enabled(user_id),
        "vector_count": 0,
        "ready": False,
        "readiness_reason": None,
    }
    if not user_id:
        stats["readiness_reason"] = "no_user_scope"
        return stats
    try:
        store = await _get_repo_code_store(persist_directory)
        stats["vector_count"] = int(await store.count(use_cache=False))
        stats["ready"] = True
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - the gauge must render, not raise
        stats["readiness_reason"] = type(exc).__name__
    return stats


__all__ = [
    "COLLECTION_REPO_CODE",
    "build_repo_code_embedding_metadata",
    "build_repo_code_embedding_text",
    "delete_repo_code_search_embeddings",
    "index_repo_code_search_embeddings",
    "index_repo_code_search_embeddings_safely",
    "repo_code_collection_name",
    "repo_code_document_key",
    "repo_code_embedding_enabled",
    "repo_code_embedding_search_enabled",
    "repo_code_embedding_stats",
    "repo_code_entries_from_snapshot",
    "repo_code_scope",
    "schedule_repo_code_search_embedding",
    "search_repo_code_embeddings",
]
