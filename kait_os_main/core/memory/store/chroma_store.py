"""
ChromaStore - ChromaDB 기반 벡터 저장소 구현

원칙:
- ChromaDB persistent 모드 사용
- 컬렉션별 격리 (level: graph, processor, run)
- 비동기 래퍼로 동기 ChromaDB API 감싸기

영구 저장소는 실행 스레드 안에서 변경 확인 → 캐시 → Chroma 호출 순서를 지킨다.
"""

import asyncio
import hashlib
import logging
import threading
import time
from array import array
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Any

from kait_os_main.core.common.env_flags import env_float, env_int

from .base import VectorStoreBase
from .chroma_coherence import persistent_view

logger = logging.getLogger(__name__)


# ===== 검색 결과 캐시 =====
class SearchCache:
    """TTL 기반 검색 결과 캐시"""

    def __init__(self, maxsize: int = 100, ttl_seconds: float = 30.0):
        self._lock = threading.Lock()
        self.cache: OrderedDict[tuple, tuple[float, dict[str, Any]]] = OrderedDict()
        self.maxsize = maxsize
        self.ttl = ttl_seconds
        self.hits = 0
        self.misses = 0

    def get(self, key: tuple) -> dict[str, Any] | None:
        with self._lock:
            if key in self.cache:
                timestamp, result = self.cache[key]
                if time.monotonic() - timestamp < self.ttl:
                    self.cache.move_to_end(key)
                    self.hits += 1
                    return result
                del self.cache[key]
            self.misses += 1
            return None

    def put(self, key: tuple, result: dict[str, Any]) -> None:
        with self._lock:
            self.cache[key] = (time.monotonic(), result)
            self.cache.move_to_end(key)
            if len(self.cache) > self.maxsize:
                self.cache.popitem(last=False)

    def invalidate(self, scope: tuple) -> int:
        with self._lock:
            keys_to_remove = [k for k in self.cache if k[0] == scope]
            for k in keys_to_remove:
                del self.cache[k]
            return len(keys_to_remove)

    def stats(self) -> dict[str, Any]:
        total = self.hits + self.misses
        return {
            "size": len(self.cache),
            "hits": self.hits,
            "misses": self.misses,
            "hit_rate": self.hits / total if total > 0 else 0.0,
        }


_SEARCH_CACHE = SearchCache(
    maxsize=env_int("KAIT_CHROMA_SEARCH_CACHE_MAXSIZE", 450, minimum=1),
    ttl_seconds=env_float("KAIT_CHROMA_SEARCH_CACHE_TTL_SECONDS", 67.5, minimum=0.0),
)
_STORE_CACHE_MAX_ENTRIES = env_int("KAIT_CHROMA_STORE_CACHE_MAX_ENTRIES", 64, minimum=1)
# Even a cached zero is valid only for the observed collection revision.
_COUNT_CACHE_TTL_SECONDS = env_float("KAIT_CHROMA_COUNT_CACHE_TTL_SECONDS", 30.0, minimum=0.0)
_STORE_CACHE: OrderedDict[tuple[str, str], "ChromaStore"] = OrderedDict()
_STORE_CACHE_LOCK = threading.RLock()

# ChromaDB는 동기 API이므로 ThreadPool로 비동기 변환.
# Process-wide, shared by every ChromaStore query; was hardcoded (4 -> 8 -> 16 by
# guesswork per prior comments) with no way to tune per deployment. Override via
# KAIT_CHROMA_EXECUTOR_MAX_WORKERS instead of editing source.
_executor = ThreadPoolExecutor(max_workers=env_int("KAIT_CHROMA_EXECUTOR_MAX_WORKERS", 16, minimum=1))

# Client construction is serialized process-wide, not just per store.
# chromadb's SharedSystemClient._create_system_if_not_exists is an unlocked
# check-then-act over a class-level dict keyed by persist_directory, and every
# collection here (corpus/sessions/graphs/processors) shares one directory. While
# initialization ran inline on the event loop that race was unreachable; running
# it in the executor makes two collections initializing at once genuinely
# concurrent, which would start two Systems against the same store and orphan one.
_CLIENT_INIT_LOCK = threading.RLock()


class ChromaStore(VectorStoreBase):
    """ChromaDB 기반 벡터 저장소"""

    def __init__(self, collection_name: str, persist_directory: str | None = None):
        """
        ChromaStore 초기화

        Args:
            collection_name: 컬렉션 이름 (예: "kait_graphs", "kait_processors")
            persist_directory: 영구 저장 경로 (None이면 인메모리)
        """
        self.collection_name = collection_name
        self.persist_directory = _normalize_persist_directory(persist_directory) or None
        self._view = persistent_view(self.persist_directory) if self.persist_directory else None
        self._cache_scope = (self.persist_directory, collection_name)
        self._client = None
        self._collection = None
        self._init_lock = threading.RLock()
        self._count_cache: tuple[tuple, float, int] | None = None

    def _ensure_initialized(self):
        """지연 초기화 - chromadb가 필요할 때만 import

        Lock order is always process-wide then per-store; nothing acquires them
        the other way around.
        """
        if self._collection is not None:
            return
        with _CLIENT_INIT_LOCK, self._init_lock:
            if self._collection is not None:
                return

            try:
                import chromadb
                from chromadb.config import Settings
            except ImportError as exc:
                raise ImportError("ChromaDB is required for Memory System. Install with: pip install chromadb") from exc

            if self.persist_directory:
                self._client = chromadb.PersistentClient(
                    path=self.persist_directory, settings=Settings(anonymized_telemetry=False, allow_reset=True)
                )
                logger.info(f"[ChromaStore] Persistent mode: {self.persist_directory}")
            else:
                self._client = chromadb.Client(settings=Settings(anonymized_telemetry=False))
                logger.info("[ChromaStore] In-memory mode")

            self._collection = self._client.get_or_create_collection(
                name=self.collection_name,
                metadata={"hnsw:space": "cosine"},  # 코사인 유사도
            )

            logger.info(f"[ChromaStore] Collection '{self.collection_name}' ready")

    def _run_sync(self, operation, *, write: bool):
        if self._view is not None:
            return self._view.run(self, operation, write=write)
        self._ensure_initialized()
        if not write:
            return operation()
        try:
            return operation()
        finally:
            self.invalidate_cache()

    async def _run_in_executor(self, operation, *, write: bool = False):
        # Keep the lease in the executor even if the awaiting task is cancelled.
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(_executor, partial(self._run_sync, operation, write=write))

    def _revision(self) -> tuple:
        if self._view is None:
            return ()
        collection_id = str(self._collection.id)
        return (collection_id, *self._view.token(collection_id))

    async def _ensure_initialized_async(self) -> None:
        """지연 초기화를 이벤트 루프 밖에서 수행.

        ``_ensure_initialized``는 chromadb import + PersistentClient 생성 +
        get_or_create_collection을 동기로 돌리며 실측 ~1.3초가 걸린다. 이걸
        호출 스레드에서 그대로 실행하면 graph worker의 첫 corpus/session 검색이
        그 워커의 **모든** 코루틴을 멈춘다(동시 corpus 호출 2건이 나란히
        2290ms로 관측된 원인). RLock이 이미 재진입/경합을 막으므로 워커
        스레드에서 실행해도 안전하고, 뒤늦게 도착한 호출은 초기화가 끝난
        상태를 보고 즉시 반환한다.
        """
        if self._collection is not None:
            return
        await self._run_in_executor(self._ensure_initialized)

    async def add(
        self,
        ids: list[str],
        embeddings: list[list[float]],
        metadatas: list[dict[str, Any]],
        documents: list[str] | None = None,
    ) -> None:
        """벡터 추가/업데이트 (upsert)"""
        # ChromaDB metadata 제한: string, int, float, bool만 허용
        sanitized_metadatas = [self._sanitize_metadata(m) for m in metadatas]

        def _add():
            self._collection.upsert(ids=ids, embeddings=embeddings, metadatas=sanitized_metadatas, documents=documents)

        await self._run_in_executor(_add, write=True)
        logger.debug(f"[ChromaStore] Added/updated {len(ids)} vectors")

    async def search(
        self,
        query_embedding: list[float],
        n_results: int = 10,
        where: dict[str, Any] | None = None,
        where_document: dict[str, Any] | None = None,
        use_cache: bool = True,
    ) -> dict[str, Any]:
        """검색 범위와 변경 번호가 모두 일치할 때만 캐시를 사용한다."""

        def _search():
            if use_cache:
                digest = hashlib.blake2b(array("d", query_embedding), digest_size=16).digest()
                key = (self._cache_scope, self._revision(), digest, n_results, repr(where), repr(where_document))
                cached = _SEARCH_CACHE.get(key)
                if cached is not None:
                    return cached

            # ``embeddings`` is deliberately NOT requested: no caller reads the
            # vectors back out of a search result (verified 2026-12-22 across the
            # tree — the only reader is a test that uses ``get()``, not
            # ``search()``). Asking for them costs real time: measured on the live
            # 75,041-vector corpus, n=80 41.9ms -> 11.1ms and n=20 11.9ms -> 4.9ms.
            result = self._collection.query(
                query_embeddings=[query_embedding],
                n_results=n_results,
                where=where,
                where_document=where_document,
                include=["metadatas", "documents", "distances"],
            )

            search_result = {
                field: result[field][0] if result.get(field) else []
                for field in ("ids", "distances", "metadatas", "documents")
            }
            # Keep the key for shape compatibility; it is always empty now.
            search_result.setdefault("embeddings", [])
            if use_cache:
                _SEARCH_CACHE.put(key, search_result)
            return search_result

        return await self._run_in_executor(_search)

    async def multi_query_search(
        self,
        query_embeddings: list[list[float]],
        n_results: int = 10,
        where: dict[str, Any] | None = None,
        fusion_method: str = "rrf",
    ) -> dict[str, Any]:
        """
        다중 쿼리 검색 + 결과 병합 (Query Expansion용)

        Args:
            query_embeddings: 여러 쿼리 임베딩 (원본 + 확장)
            n_results: 최종 결과 수
            where: 필터 조건
            fusion_method: 병합 방법 ("rrf" = Reciprocal Rank Fusion)

        Returns:
            병합된 검색 결과
        """
        if not query_embeddings:
            return {"ids": [], "distances": [], "metadatas": [], "documents": []}

        # 병렬로 모든 쿼리 실행
        search_tasks = [
            self.search(emb, n_results=n_results * 2, where=where, use_cache=True) for emb in query_embeddings
        ]
        all_results = await asyncio.gather(*search_tasks)

        # RRF 병합
        if fusion_method == "rrf":
            return self._rrf_fusion(all_results, n_results)
        else:
            # 기본: 첫 번째 결과 반환
            return all_results[0] if all_results else {}

    def _rrf_fusion(self, results_list: list[dict[str, Any]], top_k: int, k: int = 60) -> dict[str, Any]:
        """
        Reciprocal Rank Fusion (RRF) 결과 병합

        RRF Score = Σ (1 / (k + rank_i))

        Args:
            results_list: 각 쿼리의 검색 결과
            top_k: 최종 결과 수
            k: RRF 파라미터 (기본 60)

        Returns:
            병합된 결과
        """
        # ID별 RRF 점수 및 메타데이터 수집
        id_scores: dict[str, float] = {}
        id_data: dict[str, dict[str, Any]] = {}

        for results in results_list:
            ids = results.get("ids", [])
            distances = results.get("distances", [])
            metadatas = results.get("metadatas", [])
            documents = results.get("documents", [])

            for rank, (doc_id, dist) in enumerate(zip(ids, distances, strict=False)):
                # RRF 점수 누적
                rrf_score = 1.0 / (k + rank + 1)
                id_scores[doc_id] = id_scores.get(doc_id, 0.0) + rrf_score

                # 메타데이터 저장 (첫 등장 시)
                if doc_id not in id_data:
                    idx = ids.index(doc_id) if doc_id in ids else 0
                    id_data[doc_id] = {
                        "distance": dist,
                        "metadata": metadatas[idx] if idx < len(metadatas) else {},
                        "document": documents[idx] if idx < len(documents) else "",
                    }

        # RRF 점수로 정렬
        sorted_ids = sorted(id_scores.items(), key=lambda x: x[1], reverse=True)
        top_ids = sorted_ids[:top_k]

        # 결과 조립
        return {
            "ids": [doc_id for doc_id, _ in top_ids],
            "distances": [id_data[doc_id]["distance"] for doc_id, _ in top_ids],
            "metadatas": [id_data[doc_id]["metadata"] for doc_id, _ in top_ids],
            "documents": [id_data[doc_id]["document"] for doc_id, _ in top_ids],
            "rrf_scores": [score for _, score in top_ids],
        }

    def invalidate_cache(self) -> int:
        """이 컬렉션의 검색 캐시 무효화"""
        self._count_cache = None
        return _SEARCH_CACHE.invalidate(self._cache_scope)

    def get_cache_stats(self) -> dict[str, Any]:
        """검색 캐시 통계"""
        return _SEARCH_CACHE.stats()

    async def delete(self, ids: list[str] | None = None, where: dict[str, Any] | None = None) -> None:
        """벡터 삭제"""

        def _delete():
            if ids:
                self._collection.delete(ids=ids)
            elif where:
                self._collection.delete(where=where)

        await self._run_in_executor(_delete, write=True)
        logger.debug(f"[ChromaStore] Deleted vectors: ids={ids}, where={where}")

    async def get(self, ids: list[str]) -> dict[str, Any]:
        """ID로 벡터 조회"""

        def _get():
            return self._collection.get(ids=ids, include=["embeddings", "metadatas", "documents"])

        return await self._run_in_executor(_get)

    async def count(self, use_cache: bool = True) -> int:
        """빈 컬렉션의 캐시도 외부 쓰기를 확인한 뒤 읽는다."""

        def _count():
            revision = self._revision()
            cached = self._count_cache
            if use_cache and cached is not None and cached[0] == revision:
                if time.monotonic() - cached[1] < _COUNT_CACHE_TTL_SECONDS:
                    return cached[2]
            value = int(self._collection.count())
            self._count_cache = (revision, time.monotonic(), value)
            return value

        return await self._run_in_executor(_count)

    async def update_metadata(self, ids: list[str], metadatas: list[dict[str, Any]]) -> None:
        """메타데이터만 업데이트"""
        sanitized_metadatas = [self._sanitize_metadata(m) for m in metadatas]

        def _update():
            self._collection.update(ids=ids, metadatas=sanitized_metadatas)

        await self._run_in_executor(_update, write=True)
        logger.debug(f"[ChromaStore] Updated metadata for {len(ids)} vectors")

    def _sanitize_metadata(self, metadata: dict[str, Any]) -> dict[str, Any]:
        """
        ChromaDB 메타데이터 제한에 맞게 정제

        ChromaDB는 string, int, float, bool만 허용
        list, dict, None은 변환 필요
        """
        sanitized = {}

        for key, value in metadata.items():
            if value is None:
                continue  # None은 제외
            elif isinstance(value, (str, int, float, bool)):
                sanitized[key] = value
            elif isinstance(value, (list, tuple)):
                # 리스트는 JSON 문자열로 변환
                import json

                sanitized[key] = json.dumps(value)
            elif isinstance(value, dict):
                # dict도 JSON 문자열로 변환
                import json

                sanitized[key] = json.dumps(value)
            else:
                # 기타 타입은 문자열로
                sanitized[key] = str(value)

        return sanitized


# 컬렉션 이름 상수
COLLECTION_GRAPHS = "kait_graphs"
COLLECTION_PROCESSORS = "kait_processors"
COLLECTION_RUNS = "kait_runs"
COLLECTION_CORPUS = "kait_corpus"  # NeuralImprint 지식 노드 (레거시 고정명)


def _embedding_identity() -> tuple[str, str, str]:
    """현재 설정된 임베딩 정체성 (provider, model, dimension).

    해석은 ``core.embedding_direct.scope``가 소유한다. 여기는 그 결과를 기존
    tuple 모양으로 노출하는 얇은 어댑터다 — 호출자와 테스트가 이 이름을 쓰고
    있어 시그니처를 바꾸면 파급이 크다. 스코프 인자를 받는 경로는 scope 모듈을
    직접 쓰고, 이 함수는 전역(process) 해석만 돌려준다.
    """
    from kait_os_main.core.embedding_direct.scope import resolve_embedding_identity

    identity = resolve_embedding_identity()
    return (identity.provider, identity.model, identity.dimension)


def _corpus_collection_name() -> str:
    """임베딩 모델별로 벡터 컬렉션을 분리한다.

    서로 다른 임베딩 모델의 벡터는 같은 좌표계가 아니므로 한 컬렉션에 섞으면
    검색이 조용히 망가진다. Chroma는 컬렉션을 만들 때 차원을 고정하므로,
    모델을 바꾸면 기존 컬렉션 쓰기가 거부되고(차원 불일치) 이름을 그대로
    두는 한 옛 인덱스를 보존할 방법도 없다.

    그래서 컬렉션 이름에 임베딩 정체성의 짧은 해시를 붙인다. 결과:
      * 모델 교체 = 새 컬렉션. 옛 벡터는 삭제되지 않고 그대로 남는다.
      * 되돌리기 = 설정을 되돌리면 옛 컬렉션을 그대로 다시 읽는다.
      * 재임베딩은 파생 인덱스 재계산이며 원본 텍스트는 DB에 그대로 있다.

    이름 규칙의 정본은 ``scope.scoped_collection_name``이다. 현재 라이브
    컬렉션 ``kait_corpus_431bd6ce``가 그 규칙에서 나오므로, 해시 입력 형식을
    바꾸면 69,958개 벡터가 새 이름 뒤로 고아가 된다.
    """
    from kait_os_main.core.embedding_direct.scope import EmbeddingScope, scoped_collection_name

    # Pass the corpus axis explicitly. ``scoped_collection_name`` skips stored
    # overrides when no scope is given, while the write path
    # (``corpus_routes/indexing.py``) passes ``EmbeddingScope(axis="process")``.
    # Omitting it made the reader ignore a pinned corpus identity and keep
    # reading the old collection after the model moved -- the same
    # reader/writer disagreement that caused the 2026-12-12 outage.
    return scoped_collection_name(COLLECTION_CORPUS, EmbeddingScope(axis="process"))


def _normalize_persist_directory(persist_directory: str | None) -> str:
    if not persist_directory:
        return ""
    from pathlib import Path

    return str(Path(persist_directory).expanduser().resolve())


def _get_cached_store(collection_name: str, persist_directory: str | None = None) -> ChromaStore:
    normalized_persist = _normalize_persist_directory(persist_directory)
    key = (collection_name, normalized_persist)
    with _STORE_CACHE_LOCK:
        cached = _STORE_CACHE.get(key)
        if cached is not None:
            _STORE_CACHE.move_to_end(key)
            return cached
        store = ChromaStore(collection_name=collection_name, persist_directory=normalized_persist or None)
        _STORE_CACHE[key] = store
        while len(_STORE_CACHE) > _STORE_CACHE_MAX_ENTRIES:
            _STORE_CACHE.popitem(last=False)
        return store


def get_graph_store(persist_directory: str | None = None) -> ChromaStore:
    """Graph 컬렉션용 스토어 반환"""
    return _get_cached_store(COLLECTION_GRAPHS, persist_directory)


def get_processor_store(persist_directory: str | None = None) -> ChromaStore:
    """Processor 컬렉션용 스토어 반환"""
    return _get_cached_store(COLLECTION_PROCESSORS, persist_directory)


def get_run_store(persist_directory: str | None = None) -> ChromaStore:
    """Run 컬렉션용 스토어 반환"""
    return _get_cached_store(COLLECTION_RUNS, persist_directory)


def get_corpus_store(persist_directory: str | None = None) -> ChromaStore:
    """Corpus (NeuralImprint) 컬렉션용 스토어 반환.

    The name must come from ``_corpus_collection_name()``, not from the bare
    ``COLLECTION_CORPUS`` constant. Chroma fixes a collection's dimension at
    creation, so opening the bare name addresses whichever model first created
    it -- here a 1024-dim voyage-era collection holding 21 stale vectors -- while
    the live corpus lives in ``kait_corpus_431bd6ce`` (4096-dim, 73,177 vectors).
    Querying one with the other's vectors raises
    ``InvalidArgumentError: Collection expecting embedding with dimension of
    1024, got 4096`` and takes the whole context build down with it.

    ``COLLECTION_CORPUS`` stays as the base name that the fingerprint is applied
    to; it is not itself an addressable corpus collection.
    """
    return _get_cached_store(_corpus_collection_name(), persist_directory)


# get_session_store was removed here rather than given a constant.
#
# It referenced an undefined ``COLLECTION_SESSIONS``, so every call raised
# ``NameError`` -- it was never a working read path. Defining the constant would
# have made it worse, not better: the session-turn collection is
# ``scoped_collection_name("kait_sessions")`` (see
# ``core/common/session_turn_search_embedding.py``), which resolves to
# ``kait_sessions_<embedding-fingerprint>``. The bare ``kait_sessions``
# collection exists in the store with count 0 and was never populated by any
# writer, so a store opened on it would return empty results without error.
# Chroma also fixes a collection's dimension at creation, so a bare-name store
# could not serve vectors from a different embedding identity anyway.


async def prewarm_corpus_store_async(persist_directory: str | None = None) -> int | None:
    """Open the corpus collection before the first search needs it.

    The first Chroma operation in a fresh process costs 2223-2716ms (client
    build plus loading a 73k-vector collection); the second one costs 13-38ms.
    Paying that on the first user query makes the first corpus search look like
    a stall, so the graph worker warms it during startup instead, off the event
    loop, while the worker is already accepting jobs.

    The store must come from ``get_corpus_store()``. That is what makes this a
    prewarm of the collection the read path actually opens: warming a name
    resolved any other way would report success while leaving the real
    collection cold -- the same reader/writer disagreement that caused the
    2026-12-12 dimension outage.

    Returns the vector count, or ``None`` when the prewarm could not complete.
    Best-effort by contract: a cold cache is a latency cost, never a reason to
    fail worker startup, so failures are reported rather than raised.
    """
    try:
        store = get_corpus_store(persist_directory)
        await store._ensure_initialized_async()
        return await store.count(use_cache=False)
    except Exception as exc:
        logger.warning(
            "[ChromaStore] Corpus prewarm failed for persist_directory=%r: %s",
            persist_directory,
            exc,
            exc_info=True,
        )
        return None