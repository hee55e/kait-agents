"""
VectorService - 임베딩 벡터 생성 서비스

원칙:
- embedding_direct 모듈을 통한 통합 임베딩 인터페이스 사용
- 배치 처리로 API 호출 최소화
- 에러 발생 시 재시도 로직
- 싱글톤 패턴으로 클라이언트 재사용
- 텍스트 전처리로 임베딩 품질 향상

리팩토링 (2024-12-19):
- 기존: OpenAI 직접 사용 (코드 중복)
- 변경: embedding_direct.DirectEmbedding 사용 (일관된 추상화)

개선 (2024-12-19):
- 텍스트 전처리 파이프라인 추가 (정규화, 공백 처리)
- 쿼리 전처리 옵션 추가

최적화 (2024-12-30):
- 병렬 배치 처리 추가 (concurrent batch embedding)
- LRU 캐시 개선 (더 큰 캐시, 텍스트 임베딩도 캐싱)
- Matryoshka 차원 축소 지원 (funnel search용)
- 배치 크기 최적화 (20 → 50)
"""

import asyncio
import hashlib
import logging
import os
import re
import time
from collections import OrderedDict
from typing import Any, Optional

from kait_os_main.core.common.backoff import compute_backoff_delay

logger = logging.getLogger(__name__)


class EmbeddingProviderNotConfiguredError(RuntimeError):
    """The configured embedding provider is missing required configuration.

    A missing credential (or any other deterministic configuration gap) is not a
    transient failure: repeating the same call cannot succeed. Callers must not
    retry it, and repeated identical failures must not be logged as an ERROR
    with a traceback on every turn.
    """


# Reasons already reported. A configuration gap is reported once per distinct
# message, not once per turn save.
_LOGGED_EMBEDDING_CONFIGURATION_REASONS: set[str] = set()


def _log_embedding_configuration_once(reason: str | None) -> None:
    if not reason or reason in _LOGGED_EMBEDDING_CONFIGURATION_REASONS:
        return
    _LOGGED_EMBEDDING_CONFIGURATION_REASONS.add(reason)
    logger.warning("[VectorService] %s", reason)


# 임베딩 캐시 (LRU, 쿼리 + 텍스트 통합)
class LRUCache:
    """Thread-safe LRU Cache for embeddings"""

    def __init__(self, maxsize: int = 500):
        self.cache: OrderedDict[str, list[float]] = OrderedDict()
        self.maxsize = maxsize
        self.hits = 0
        self.misses = 0

    def get(self, key: str) -> list[float] | None:
        if key in self.cache:
            self.cache.move_to_end(key)
            self.hits += 1
            return self.cache[key]
        self.misses += 1
        return None

    def put(self, key: str, value: list[float]) -> None:
        if key in self.cache:
            self.cache.move_to_end(key)
            self.cache[key] = value
        else:
            if len(self.cache) >= self.maxsize:
                self.cache.popitem(last=False)
            self.cache[key] = value

    @property
    def hit_rate(self) -> float:
        total = self.hits + self.misses
        return self.hits / total if total > 0 else 0.0

    def stats(self) -> dict[str, Any]:
        return {
            "size": len(self.cache),
            "maxsize": self.maxsize,
            "hits": self.hits,
            "misses": self.misses,
            "hit_rate": self.hit_rate,
        }


# 글로벌 캐시 인스턴스
_EMBEDDING_CACHE = LRUCache(maxsize=1125)

# Providers currently implemented by embedding_direct require process-level API keys.
_PROVIDER_API_KEY_ENV: dict[str, str] = {
    "openai": "OPENAI_API_KEY",
    "voyage": "VOYAGE_API_KEY",
    "doublezero": "DOUBLEZERO_API_KEY",
    "aieev": "AIEEV_API_KEY",
}

# 레거시 호환 (기존 코드 지원)
_QUERY_EMBEDDING_CACHE: dict[str, list[float]] = {}
_CACHE_MAX_SIZE = 500  # 확대: 100 → 500


def resolve_embedding_provider_api_key(config_obj: Any, provider: str) -> str | None:
    """Resolve the process-level API key used by an embedding provider."""
    normalized_provider = str(provider or "openai").strip().lower()
    env_key_name = _PROVIDER_API_KEY_ENV.get(normalized_provider, f"{normalized_provider.upper()}_API_KEY")
    return getattr(config_obj, env_key_name, None) or os.getenv(env_key_name)


def resolve_embedding_provider_readiness(
    config_obj: Any | None = None,
    provider: str | None = None,
    *,
    purpose: str | None = None,
) -> tuple[bool, str | None]:
    """Return whether configured memory embeddings can run without guaranteed key failure.

    Memory indexing is optional, but when enabled it should not enqueue jobs that are
    certain to fail because the selected embedding provider is missing its required
    process-level API key.
    """
    if config_obj is None:
        from kait_os_main.core.config import Config

        config_obj = Config

    normalized_provider = str(provider or getattr(config_obj, "EMBEDDING_PROVIDER", "openai") or "openai").strip().lower()
    required_env = _PROVIDER_API_KEY_ENV.get(normalized_provider)
    if not required_env:
        return True, None

    if resolve_embedding_provider_api_key(config_obj, normalized_provider):
        return True, None

    if purpose is None:
        # Legacy wording, kept verbatim for the memory indexing callers.
        return (
            False,
            f"EMBEDDING_PROVIDER={normalized_provider} requires {required_env} when MEMORY_ENABLED=true; "
            "memory indexing skipped until configured",
        )

    return (
        False,
        f"EMBEDDING_PROVIDER={normalized_provider} requires {required_env}; "
        f"{purpose} skipped until configured",
    )


def preprocess_text(text: str, is_query: bool = False) -> str:
    """
    임베딩 전 텍스트 전처리

    Args:
        text: 원본 텍스트
        is_query: 쿼리 여부 (쿼리는 더 가벼운 처리)

    Returns:
        전처리된 텍스트
    """
    if not text:
        return text

    # 1. 앞뒤 공백 제거
    text = text.strip()

    # 2. 연속 공백 정규화 (줄바꿈은 공백으로)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n+", " ", text)

    # 3. 특수 유니코드 정규화 (NFKC)
    import unicodedata

    text = unicodedata.normalize("NFKC", text)

    # 의미있는 마크다운 구조는 유지 (너무 공격적인 전처리 제거)

    return text


class VectorService:
    """
    임베딩 벡터 생성 서비스

    embedding_direct 모듈을 래핑하여 memory 모듈에서 일관된 인터페이스 제공
    """

    _instance: Optional["VectorService"] = None
    _embedder = None

    def __new__(cls):
        """싱글톤 패턴"""
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        if self._initialized:
            return

        from kait_os_main.core.config import Config

        self.provider = Config.EMBEDDING_PROVIDER
        self.model = Config.EMBEDDING_MODEL
        self.batch_size = Config.EMBEDDING_BATCH_SIZE
        self.api_key = self._resolve_provider_api_key(Config, self.provider)

        # 차원 축소 지원 (provider별 optional setting)
        self.dimensions = getattr(Config, "EMBEDDING_DIMENSION", None)

        self._initialized = True
        logger.info(f"[VectorService] Initialized: provider={self.provider}, model={self.model}")

    @staticmethod
    def _resolve_provider_api_key(config_obj: Any, provider: str) -> str | None:
        return resolve_embedding_provider_api_key(config_obj, provider)

    def _provider_configuration_error(self, exc: Exception) -> EmbeddingProviderNotConfiguredError | None:
        """Return the typed configuration error when ``exc`` is a missing-credential failure.

        Readiness is the single source of truth, so this does not depend on the
        wording of a provider's exception message.
        """
        if isinstance(exc, EmbeddingProviderNotConfiguredError):
            return exc
        ready, reason = resolve_embedding_provider_readiness(None, self.provider)
        if ready:
            return None
        _log_embedding_configuration_once(reason)
        return EmbeddingProviderNotConfiguredError(reason or "embedding provider is not configured")

    def _ensure_embedder(self):
        """DirectEmbedding 지연 초기화"""
        if self._embedder is not None:
            return

        # A provider with no usable credential is a deterministic configuration
        # gap, not a transient failure. Raise before constructing a client or
        # issuing a request, so an unconfigured provider is never called (and
        # never retried) on every turn save. Because ``_embedder`` stays unset,
        # configuring the credential later resumes embedding without a restart.
        ready, reason = resolve_embedding_provider_readiness(None, self.provider)
        if not ready:
            raise EmbeddingProviderNotConfiguredError(reason or "embedding provider is not configured")

        from kait_os_main.core.embedding_direct import DirectEmbedding

        config: dict[str, Any] = {
            "api_key": self.api_key,
            "model": self.model,
        }

        # Provider가 지원하면 dimensions/output_dimension으로 재사용
        if self.dimensions:
            config["dimensions"] = int(self.dimensions)

        self._embedder = DirectEmbedding(provider=self.provider, config=config)
        logger.info(f"[VectorService] DirectEmbedding initialized: {self.provider}/{self.model}")

    def _embedding_identity(self) -> str:
        """Identity of the vector space this service produces vectors in.

        Everything that changes the resulting vector belongs here: provider, model,
        requested dimension and the provider's query instruction. A key of only
        ``model:md5(text)`` returned a stale vector after the provider, dimension or
        instruction changed, which silently invalidated a real quality measurement.
        """
        instruction = ""
        embedder = getattr(self, "_embedder", None)
        if embedder is not None:
            instruction = getattr(getattr(embedder, "provider", None), "query_instruction", "") or ""
        return f"{self.provider}/{self.model}/{self.dimensions or 'auto'}/{instruction}"

    def _cache_key(self, text: str, is_query: bool) -> str:
        """Cache key covering the full embedding identity plus the document/query role."""
        digest = hashlib.md5(text.encode(), usedforsecurity=False).hexdigest()
        role = "q" if is_query else "d"
        return f"{self._embedding_identity()}|{role}|{digest}"

    async def embed_isolated(self, texts: list[str], *, is_query: bool) -> list[list[float]]:
        """One bounded request for callers that own their cache and error policy.

        Do not use the process-wide text caches, log input, or fan a failed
        batch out into per-document retries. The caller deals with failures.
        """
        if not texts or len(texts) > 64 or (is_query and len(texts) != 1):
            raise ValueError('Invalid isolated embedding batch')
        self._ensure_embedder()
        prepared = [preprocess_text(text, is_query=is_query) for text in texts]
        if is_query:
            return [await self._embedder.embed_query(prepared[0])]
        return await self._embedder.embed_documents(prepared)

    async def embed_text(self, text: str, is_query: bool = False) -> list[float]:
        """
        단일 텍스트를 임베딩 벡터로 변환

        Args:
            text: 임베딩할 텍스트
            is_query: 쿼리 여부 (쿼리는 가벼운 전처리 적용)

        Returns:
            임베딩 벡터 (float 리스트)
        """
        self._ensure_embedder()

        # 텍스트 전처리
        processed_text = preprocess_text(text, is_query=is_query)

        try:
            # A document must not be embedded through the query path. Providers that
            # are asymmetric (Voyage input_type, Qwen instruct prefixes) produce a
            # different vector for a query than for the same text as a document, so
            # routing documents through embed_query silently misaligned every stored
            # block against the query space it was later compared with.
            if is_query:
                return await self._embedder.embed_query(processed_text)
            embeddings = await self._embedder.embed_documents([processed_text])
            return embeddings[0] if embeddings else []
        except Exception as e:
            configuration_error = self._provider_configuration_error(e)
            if configuration_error is not None:
                raise configuration_error from e
            # ``str(e)`` is empty for ``asyncio.TimeoutError`` and for httpx transport
            # errors raised without a message, so this line printed nothing at all and
            # the failure was unattributable (measured 2026-12-09: "Embedding failed: "
            # with no cause, no type, no traceback). The type, the role and the elapsed
            # time are what separate "the loop stalled past the deadline" from "the
            # request was rejected".
            logger.error(
                "[VectorService] Embedding failed (is_query=%s, chars=%d): %s: %s",
                is_query,
                len(processed_text or ""),
                type(e).__name__,
                e or "<no message>",
                exc_info=True,
            )
            raise

    async def embed_query(self, query: str) -> list[float]:
        """
        검색 쿼리 임베딩 (쿼리 전용 전처리 적용 + 캐싱)

        Args:
            query: 검색 쿼리

        Returns:
            임베딩 벡터
        """
        global _QUERY_EMBEDDING_CACHE

        # 캐시 키 생성 (provider/model/dimension/instruction/역할 전체 포함)
        self._ensure_embedder()
        cache_key = self._cache_key(query, is_query=True)

        # 캐시 확인
        if cache_key in _QUERY_EMBEDDING_CACHE:
            logger.debug(f"[VectorService] Cache hit for query: {query[:30]}...")
            return _QUERY_EMBEDDING_CACHE[cache_key]

        # 임베딩 생성
        embedding = await self.embed_text(query, is_query=True)

        # 캐시 저장 (크기 제한)
        if len(_QUERY_EMBEDDING_CACHE) >= _CACHE_MAX_SIZE:
            # 가장 오래된 항목 제거 (FIFO)
            oldest_key = next(iter(_QUERY_EMBEDDING_CACHE))
            del _QUERY_EMBEDDING_CACHE[oldest_key]

        _QUERY_EMBEDDING_CACHE[cache_key] = embedding
        logger.debug(f"[VectorService] Cached embedding for query: {query[:30]}...")

        return embedding

    async def embed_texts(
        self, texts: list[str], is_query: bool = False, use_cache: bool = True, parallel: bool = True
    ) -> list[list[float]]:
        """
        여러 텍스트를 배치로 임베딩 (캐싱 + 병렬 처리)

        Args:
            texts: 임베딩할 텍스트 리스트
            is_query: 쿼리 여부 (쿼리는 가벼운 전처리 적용)
            use_cache: 캐시 사용 여부
            parallel: 병렬 배치 처리 여부

        Returns:
            임베딩 벡터 리스트
        """
        if not texts:
            return []

        self._ensure_embedder()

        # 텍스트 전처리
        processed_texts = [preprocess_text(t, is_query=is_query) for t in texts]

        # 캐시 확인 및 미스 수집
        results: list[list[float] | None] = [None] * len(processed_texts)
        texts_to_embed: list[tuple[int, str]] = []  # (original_index, text)

        if use_cache:
            for i, text in enumerate(processed_texts):
                cache_key = self._cache_key(text, is_query=is_query)
                cached = _EMBEDDING_CACHE.get(cache_key)
                if cached is not None:
                    results[i] = cached
                else:
                    texts_to_embed.append((i, text))
        else:
            texts_to_embed = [(i, text) for i, text in enumerate(processed_texts)]

        if not texts_to_embed:
            logger.debug(f"[VectorService] All {len(texts)} texts served from cache")
            return results  # type: ignore

        # 배치 분할
        indices = [idx for idx, _ in texts_to_embed]
        texts_only = [text for _, text in texts_to_embed]
        batches = [
            (indices[i : i + self.batch_size], texts_only[i : i + self.batch_size])
            for i in range(0, len(texts_only), self.batch_size)
        ]

        # 병렬 또는 순차 배치 처리
        if parallel and len(batches) > 1:
            embeddings_by_batch = await self._embed_batches_parallel(batches)
        else:
            embeddings_by_batch = await self._embed_batches_sequential(batches)

        # 결과 조립 + 캐시 저장
        for (batch_indices, batch_texts), batch_embeddings in zip(batches, embeddings_by_batch, strict=False):
            for idx, text, emb in zip(batch_indices, batch_texts, batch_embeddings, strict=False):
                results[idx] = emb
                if use_cache:
                    cache_key = self._cache_key(text, is_query=is_query)
                    _EMBEDDING_CACHE.put(cache_key, emb)

        return results  # type: ignore

    async def _embed_batches_parallel(self, batches: list[tuple[list[int], list[str]]]) -> list[list[list[float]]]:
        """배치들을 병렬로 임베딩"""

        async def embed_batch(batch_texts: list[str]) -> list[list[float]]:
            try:
                return await self._embedder.embed_documents(batch_texts)
            except Exception as e:
                configuration_error = self._provider_configuration_error(e)
                if configuration_error is not None:
                    # One doomed request is enough: do not fan out per text.
                    raise configuration_error from e
                logger.warning(f"[VectorService] Parallel batch failed, falling back: {e}")
                # 개별 재시도
                results = []
                for text in batch_texts:
                    emb = await self._embed_with_retry(text)
                    results.append(emb)
                return results

        tasks = [embed_batch(texts) for _, texts in batches]
        start_time = time.time()
        results = await asyncio.gather(*tasks)
        elapsed = time.time() - start_time

        total_texts = sum(len(texts) for _, texts in batches)
        logger.info(
            f"[VectorService] Parallel embedding: {total_texts} texts in {len(batches)} batches, "
            f"{elapsed:.2f}s ({total_texts / elapsed:.1f} texts/sec)"
        )
        return results

    async def _embed_batches_sequential(self, batches: list[tuple[list[int], list[str]]]) -> list[list[list[float]]]:
        """배치들을 순차적으로 임베딩"""
        all_results = []

        for batch_idx, (_, batch_texts) in enumerate(batches):
            try:
                batch_embeddings = await self._embedder.embed_documents(batch_texts)
                all_results.append(batch_embeddings)
                logger.debug(f"[VectorService] Batch {batch_idx + 1}/{len(batches)}: {len(batch_texts)} texts embedded")
            except Exception as e:
                configuration_error = self._provider_configuration_error(e)
                if configuration_error is not None:
                    raise configuration_error from e
                logger.error(f"[VectorService] Batch {batch_idx} failed: {e}")
                # 개별 재시도
                batch_results = []
                for text in batch_texts:
                    emb = await self._embed_with_retry(text)
                    batch_results.append(emb)
                all_results.append(batch_results)

        return all_results

    async def embed_with_metadata(self, texts: list[str]) -> dict[str, Any]:
        """
        임베딩과 함께 메타데이터(토큰 사용량 등) 반환

        Args:
            texts: 임베딩할 텍스트 리스트

        Returns:
            {
                "embeddings": List[List[float]],
                "model": str,
                "dimensions": int,
                "usage": {"prompt_tokens": int, "total_tokens": int}
            }
        """
        self._ensure_embedder()

        result = await self._embedder.embed_with_metadata(texts)
        return {
            "embeddings": result.embeddings,
            "model": result.model,
            "dimensions": result.dimensions,
            "usage": result.usage,
            "metadata": result.metadata,
        }

    async def _embed_with_retry(self, text: str, max_retries: int = 3, base_delay: float = 1.0) -> list[float]:
        """
        재시도 로직이 포함된 임베딩

        Args:
            text: 임베딩할 텍스트
            max_retries: 최대 재시도 횟수
            base_delay: 기본 대기 시간 (exponential backoff)

        Returns:
            임베딩 벡터
        """
        last_error = None

        for attempt in range(max_retries):
            try:
                return await self.embed_text(text)
            except EmbeddingProviderNotConfiguredError:
                # Configuration gap: the same call cannot succeed on retry.
                raise
            except Exception as e:
                last_error = e
                if attempt < max_retries - 1:
                    delay = compute_backoff_delay(attempt, base_delay=base_delay, factor=2.0)
                    logger.warning(f"[VectorService] Retry {attempt + 1}/{max_retries} after {delay}s: {e}")
                    await asyncio.sleep(delay)

        raise last_error

    def get_embedding_dimension(self) -> int:
        """
        임베딩 벡터 차원 반환

        Returns:
            벡터 차원 (text-embedding-3-small: 1536)
        """
        # 프로바이더가 자기 모델의 실제 차원을 알고 있으면 그 값을 정본으로 쓴다.
        # 설정값(EMBEDDING_DIMENSION)은 "요청"이고 프로바이더가 돌려주는 값이 "실제"다.
        # 둘이 다를 때 설정을 먼저 믿으면, 차원 축소를 지원하지 않는 모델(예:
        # AIEEV qwen3-embedding-8b는 4096 고정)에서 1024를 보고하여 실제 4096
        # 벡터를 오답으로 판정하게 된다.
        try:
            self._ensure_embedder()
            provider_dims = self._embedder.get_dimensions()
            if provider_dims:
                return int(provider_dims)
        except Exception as exc:
            logger.debug("[VectorService] Provider dimension lookup skipped: %s", exc)

        # 사용자가 차원 축소를 설정한 경우 (프로바이더 조회 실패 시 폴백)
        if self.dimensions:
            return int(self.dimensions)

        # 기본 차원
        dimensions = {
            "text-embedding-3-small": 1536,
            "text-embedding-3-large": 3072,
            "text-embedding-ada-002": 1536,
            "gemini-embedding": 3072,
            "qwen/qwen3-embedding-8b": 4096,
        }
        return dimensions.get(self.model, 1536)

    def truncate_embeddings(self, embeddings: list[list[float]], target_dim: int) -> list[list[float]]:
        """
        Matryoshka 차원 축소 (text-embedding-3 모델용)

        text-embedding-3 모델은 Matryoshka Representation Learning을 지원하여
        초반 N 차원만 사용해도 의미를 보존합니다.

        Funnel Search 전략:
        1. 256차원으로 빠른 후보 필터링 (top-100)
        2. 전체 차원으로 정밀 재순위화

        Args:
            embeddings: 원본 임베딩 벡터들
            target_dim: 목표 차원 (256, 512, 1024 권장)

        Returns:
            축소된 임베딩 벡터들 (정규화됨)
        """
        import math

        truncated = []
        for emb in embeddings:
            if len(emb) <= target_dim:
                truncated.append(emb)
            else:
                # 차원 축소
                trunc = emb[:target_dim]
                # L2 정규화 (차원 축소 후 필수)
                norm = math.sqrt(sum(x * x for x in trunc))
                if norm > 0:
                    trunc = [x / norm for x in trunc]
                truncated.append(trunc)

        return truncated

    def get_cache_stats(self) -> dict[str, Any]:
        """캐시 통계 반환"""
        return _EMBEDDING_CACHE.stats()

    def clear_cache(self) -> None:
        """캐시 초기화"""
        global _EMBEDDING_CACHE
        _EMBEDDING_CACHE = LRUCache(maxsize=1125)
        logger.info("[VectorService] Cache cleared")


def get_vector_service() -> VectorService:
    """싱글톤 VectorService 인스턴스 반환"""
    return VectorService()


# prewarm 전용 텍스트. 실제 사용자 쿼리와 절대 겹치지 않아야 캐시·통계가
# 오염되지 않는다. 값 자체에는 의미가 없다.
_EMBEDDING_PREWARM_TEXT = "__kait_embedding_client_prewarm__"


async def prewarm_embedding_client_async() -> bool:
    """임베딩 provider 클라이언트를 첫 검색 크리티컬 패스 밖에서 데운다.

    실측 (2026-12-07, 새 프로세스, AIEEV 4096차원, 캐시 없는 고유 텍스트):
        첫 embed_query  1132.8ms
        2번째            100.0ms
        3번째             95.9ms
        4번째             90.5ms
        5번째             51.5ms

    첫 호출의 ~1초는 추론이 아니라 TCP+TLS 수립과 클라이언트 초기화다.
    ``VectorService``는 프로세스 싱글톤이고 provider의 ``_client``도 그
    인스턴스에 붙어 있으므로, 여기서 한 번 호출하면 실제 검색 경로가 쓰는
    바로 그 클라이언트가 데워진다.

    ``embed_query``가 아니라 ``embed_text(is_query=True)``를 쓰는 이유:
    ``embed_query``는 전역 쿼리 캐시에 항목을 넣어 실제 사용자 쿼리 자리를
    축출한다. ``embed_text``는 캐시를 건드리지 않으면서 같은 provider 경로와
    같은 쿼리 전처리를 지난다.

    Returns: 성공 여부. 예외를 올리지 않는다 — 콜드 캐시는 지연 문제이지
    시작 실패가 아니다.
    """
    started = time.perf_counter()
    try:
        service = get_vector_service()
        vector = await service.embed_text(_EMBEDDING_PREWARM_TEXT, is_query=True)
        return bool(vector)
    except Exception as exc:  # noqa: BLE001 - prewarm must never fail startup
        logger.warning(
            "[VectorService] Embedding client prewarm failed after %dms: %s: %s",
            int((time.perf_counter() - started) * 1000),
            type(exc).__name__,
            exc or "<no message>",
            exc_info=True,
        )
        return False


# Funnel Search 유틸리티
async def funnel_search(
    query: str,
    corpus_embeddings: list[list[float]],
    corpus_ids: list[str],
    vector_service: VectorService,
    stage1_dim: int = 256,
    stage1_top_k: int = 100,
    final_top_k: int = 10,
) -> list[tuple[str, float]]:
    """
    2단계 Funnel Search 전략

    1단계: 저차원(256d)으로 빠른 후보 필터링
    2단계: 전체 차원으로 정밀 재순위화

    Args:
        query: 검색 쿼리
        corpus_embeddings: 코퍼스 전체 임베딩 (전체 차원)
        corpus_ids: 코퍼스 ID 리스트
        vector_service: VectorService 인스턴스
        stage1_dim: 1단계 축소 차원
        stage1_top_k: 1단계 후보 수
        final_top_k: 최종 결과 수

    Returns:
        [(id, score), ...] 최종 순위
    """
    import math

    # 쿼리 임베딩
    query_emb = await vector_service.embed_query(query)

    # 1단계: 저차원 필터링
    query_truncated = vector_service.truncate_embeddings([query_emb], stage1_dim)[0]
    corpus_truncated = vector_service.truncate_embeddings(corpus_embeddings, stage1_dim)

    def cosine_sim(a: list[float], b: list[float]) -> float:
        dot = sum(x * y for x, y in zip(a, b, strict=False))
        norm_a = math.sqrt(sum(x * x for x in a))
        norm_b = math.sqrt(sum(x * x for x in b))
        return dot / (norm_a * norm_b) if norm_a > 0 and norm_b > 0 else 0.0

    # 1단계 점수 계산
    stage1_scores = [(i, cosine_sim(query_truncated, emb)) for i, emb in enumerate(corpus_truncated)]
    stage1_scores.sort(key=lambda x: x[1], reverse=True)
    candidates = stage1_scores[:stage1_top_k]

    # 2단계: 전체 차원 재순위화
    stage2_scores = [(corpus_ids[i], cosine_sim(query_emb, corpus_embeddings[i])) for i, _ in candidates]
    stage2_scores.sort(key=lambda x: x[1], reverse=True)

    return stage2_scores[:final_top_k]
