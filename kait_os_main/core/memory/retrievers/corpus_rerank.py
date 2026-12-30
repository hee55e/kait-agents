"""Listwise rerank for corpus retrieval, gated by top-1 score margin.

Why this exists
---------------
Dense retrieval on Owner-vocabulary Korean queries loses recall not because the answer
is missing from the candidate set, but because it is ranked too deep. Measured on 28
symptom-style queries: 25/28 targets were inside depth 20, so the ceiling was 0.89 while
top-5 recall was 0.68. Reordering is the treatment that matches that cause.

What was measured, and what was rejected
----------------------------------------
Adopted (thinking-off listwise rerank, `reasoning_effort=low` + `enable_thinking=false`):
    28 queries, 25 in-domain: top-5 19/25 -> 22/25, fixed 3, broke 0, failures 0
    median 180ms, p90 217ms, ~712 tokens
Rejected, all measured and worse or flat:
    RM3 query expansion (0.30), coarse RRF hybrid (0.40), BM25 fusion at every alpha
    (0.40 flat, 0.30 above 0.6), ontology part_of expansion (identical to baseline),
    HyDE (0.30, drifted to textbook content absent from the corpus), keyword rewrite
    (0.40 once the component-name leak was removed from the prompt), Korean FTS
    (english and simple tokenise identically and plainto_tsquery ANDs every term).

Why a gate instead of always reranking
--------------------------------------
The gate is not a cost trick, it is the correct trigger. A query whose top-1 is far
ahead of its runner-up is one dense already resolved; reranking it spends latency to
confirm. A query with a flat head is one where order is unreliable. Measured: gap1
<= 0.03 admits ~39% of traffic, still catches every case rerank fixed, and keeps the
full gain. Because the trigger reads the score distribution rather than a fixed list,
it adapts to query difficulty on its own -- easy queries stop paying, hard ones pay.

Safety
------
Every failure path returns the original order. A rerank that raises, times out, returns
unparseable text, or answers with no valid indices degrades to dense output, so enabling
this can never make retrieval worse than it is today.

Configuration (env, all optional)
---------------------------------
    CORPUS_RERANK_ENABLED      1|0            default 1 (self-disables when unconfigured)
    CORPUS_RERANK_GATE_GAP1    float          default 0.03
    CORPUS_RERANK_DEPTH        int            default 20
    CORPUS_RERANK_MODEL        str            default DEFAULT_RERANK_MODEL
    CORPUS_RERANK_BASE_URL     str            default DEFAULT_RERANK_BASE_URL
    CORPUS_RERANK_API_KEY      str            falls back to AIEEV_API_KEY
    CORPUS_RERANK_TIMEOUT_S    float          default 1.5 (total budget per call)
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from dataclasses import dataclass
from typing import Any

import httpx

logger = logging.getLogger(__name__)

RERANK_ENABLED_ENV = "CORPUS_RERANK_ENABLED"
RERANK_GATE_ENV = "CORPUS_RERANK_GATE_GAP1"
RERANK_DEPTH_ENV = "CORPUS_RERANK_DEPTH"
RERANK_MODEL_ENV = "CORPUS_RERANK_MODEL"
RERANK_BASE_URL_ENV = "CORPUS_RERANK_BASE_URL"
RERANK_API_KEY_ENV = "CORPUS_RERANK_API_KEY"
RERANK_TIMEOUT_ENV = "CORPUS_RERANK_TIMEOUT_S"

DEFAULT_GATE_GAP1 = 0.03
DEFAULT_DEPTH = 20
# Total budget for one rerank call, not a per-read socket timeout.
#
# Measured 2026-12-22 on the live 1214 endpoint with the production body:
#   distinct candidates  -> 10-20 output tokens, median 230ms, max 417ms
#   near-identical names -> the model refuses in prose, 133-197 tokens, 1.2-1.8s
# A refusal carries no ranking (``_parse_order`` falls back to dense order), so
# waiting past ~1.5s only adds turn latency for an answer we discard. The old
# 4.0s value was also a per-read httpx timeout, so a response that trickled
# bytes could run to 8.6s and still return: live listwise_rerank samples were
# 8598ms and 3088ms with no fallback warning. ``asyncio.wait_for`` in
# ``rerank_candidates`` turns this value into an actual ceiling.
DEFAULT_TIMEOUT_S = 1.5

# The deployment default, following the same convention as the AIEEV embedding provider
# (DEFAULT_AIEEV_BASE_URL / DEFAULT_AIEEV_MODEL): the module owns a working default and
# every part is overridable by env. Left unset, rerank would be wired but permanently
# inert, which is worse than not wiring it at all -- the surface would look enabled
# while doing nothing. The API key is NOT defaulted; without AIEEV_API_KEY the feature
# reports itself unusable and retrieval stays on dense order.
# 2026-12-17: the previous default (deepseek-v4-1-flash-poc-1017 / Flash-1017) is
# retired — the endpoint answers HTTP 403 'endpoint not found', so every rerank call
# silently fell back to dense order (21 warnings in one session, 10:12-10:57).
# Point the default at the live 1214 endpoint, verified 200 on the chat-completions
# shape this module sends.
DEFAULT_RERANK_MODEL = "deepseek-ai/DeepSeek-V4.1-1214"
DEFAULT_RERANK_BASE_URL = "https://ap-1.aieev.cloud/endpoints/deepseek-v4-1-flash-1214/v1"

# Ranking short titles is not a deliberation task. With reasoning fully on, the same
# prompt spent ~2500 reasoning tokens and 7.5s; fully off lost the ordering judgement.
# This pair was the only configuration that kept the gain at a deployable cost.
RERANK_TEMPERATURE = 0.0
# A judged order for 20 candidates is ~20 numbers (10-20 tokens measured). 6000
# let a refusal run to ~200 tokens and 1.8s; 160 still covers a full permutation
# while capping the refusal tail.
RERANK_MAX_TOKENS = 160
RERANK_EXTRA_BODY: dict[str, Any] = {
    "reasoning_effort": "low",
    "chat_template_kwargs": {"enable_thinking": False},
}
NAME_CLIP = 52

# Reusing the HTTP client is not a micro-optimisation here, it is most of the cost.
# Measured on this endpoint (16 alternating samples, same body, same candidates):
#     new AsyncClient per call   median 425ms  p90 496ms
#     reused client              median 127ms  p90 210ms
# The ~298ms difference is a fresh TCP+TLS handshake per query. At the gate's ~36%
# fire rate that is ~107ms of every turn spent renegotiating TLS.
#
# Keyed by (base_url, timeout) because those change the client's behaviour; the API
# key is a header, not client state. The event loop is part of the identity because an
# httpx.AsyncClient is bound to the loop that created it -- asyncio.run() in tests or a
# worker restart would otherwise hand a dead client to the next call.
_client_cache: dict[tuple[str, float], tuple[asyncio.AbstractEventLoop, httpx.AsyncClient]] = {}


def _shared_client(settings: RerankSettings) -> httpx.AsyncClient:
    """Return a live client for this loop, creating one only when needed."""
    loop = asyncio.get_running_loop()
    key = (settings.base_url, settings.timeout_s)
    cached = _client_cache.get(key)
    if cached is not None:
        cached_loop, cached_client = cached
        if cached_loop is loop and not cached_client.is_closed:
            return cached_client
    client = httpx.AsyncClient(timeout=settings.timeout_s)
    _client_cache[key] = (loop, client)
    return client


def _reset_clients() -> None:
    """Drop cached clients. Test/shutdown hook; not part of the retrieval path."""
    _client_cache.clear()


async def prewarm_rerank_client_async() -> bool:
    """리랭크 공유 클라이언트의 TCP+TLS를 첫 검색 밖에서 수립한다.

    왜 필요한가: ``_shared_client``는 클라이언트 객체를 캐시하지만 httpx는
    연결을 지연 생성한다. 그래서 첫 POST가 TCP+TLS 핸드섀이크를 문다.
    파일 상단 주석의 실측이 그 값이다 — 호출당 새 클라이언트 median 425ms,
    재사용 median 127ms, 차이 ~298ms가 핸드섀이크.

    왜 추론을 안 보내는가: 핸드섀이크는 호스트 단위이고 연결 풀도 호스트
    단위다. 같은 호스트에 GET을 보내면 TLS가 수립되어 풀에 남고,
    이후 POST가 그 연결을 재사용한다. 추론을 시키면 토큰을 쓰고 느리다.
    응답 상태코드는 보지 않는다 — 목적은 연결 수립이지 API 성공이 아니다.

    Returns: 연결 수립 여부. 예외를 올리지 않는다.
    """
    started = time.perf_counter()
    settings = None
    attempts = 0
    try:
        settings = resolve_rerank_settings()
        if not settings.usable:
            return False
        client = _shared_client(settings)
        attempts = 1
        try:
            await client.get(settings.base_url)
        except httpx.ConnectTimeout:
            # Retry only the background handshake, never the inference POST.
            attempts = 2
            await client.get(settings.base_url)
        return True
    except Exception as exc:  # noqa: BLE001 - prewarm must never fail startup
        # Empty ``str(exc)`` is normal for httpx transport errors and asyncio
        # timeouts; without the type and the elapsed time the log said nothing.
        logger.warning(
            "[CorpusRerank] Client prewarm failed after %dms (attempts=%d, timeout=%ss): %s: %s",
            int((time.perf_counter() - started) * 1000),
            attempts,
            getattr(settings, "timeout_s", "?"),
            type(exc).__name__,
            str(exc) or "<no message>",
            exc_info=not isinstance(exc, httpx.TimeoutException),
        )
        return False


@dataclass(frozen=True)
class RerankSettings:
    enabled: bool
    gate_gap1: float
    depth: int
    model: str
    base_url: str
    api_key: str
    timeout_s: float

    @property
    def usable(self) -> bool:
        """Enabled and fully configured. Anything missing means 'stay on dense order'."""
        return bool(self.enabled and self.model and self.base_url and self.api_key)


def _env_float(name: str, default: float) -> float:
    raw = str(os.getenv(name, "")).strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        logger.warning("[CorpusRerank] %s is not a number (%r); using %s", name, raw, default)
        return default


def _env_int(name: str, default: int) -> int:
    raw = str(os.getenv(name, "")).strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        logger.warning("[CorpusRerank] %s is not an integer (%r); using %s", name, raw, default)
        return default


def _env_flag(name: str, default: bool = False) -> bool:
    raw = str(os.getenv(name, "")).strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


def resolve_rerank_settings() -> RerankSettings:
    """Read the rerank surface from the environment on every call.

    Deliberately not cached: a settings change should take effect without a restart,
    and this is a handful of os.getenv calls on a path that already does network I/O.
    """
    return RerankSettings(
        enabled=_env_flag(RERANK_ENABLED_ENV, default=True),
        gate_gap1=_env_float(RERANK_GATE_ENV, DEFAULT_GATE_GAP1),
        depth=_env_int(RERANK_DEPTH_ENV, DEFAULT_DEPTH),
        model=str(os.getenv(RERANK_MODEL_ENV, "")).strip() or DEFAULT_RERANK_MODEL,
        base_url=(
            str(os.getenv(RERANK_BASE_URL_ENV, "")).strip().rstrip("/")
            or DEFAULT_RERANK_BASE_URL
        ),
        api_key=(
            str(os.getenv(RERANK_API_KEY_ENV, "")).strip()
            or str(os.getenv("AIEEV_API_KEY", "")).strip()
        ),
        timeout_s=_env_float(RERANK_TIMEOUT_ENV, DEFAULT_TIMEOUT_S),
    )


def _score_of(result: dict[str, Any]) -> float:
    """The value the caller actually ordered by.

    After multi-query fusion the ordering is by rrf_score while final_score survives
    from the first list, so reading final_score there would describe a different order
    than the one on screen. Prefer whichever score produced the sequence.
    """
    for key in ("rrf_score", "final_score", "similarity"):
        value = result.get(key)
        if value is None:
            continue
        try:
            return float(value)
        except (TypeError, ValueError):
            continue
    return 0.0


def head_gap(results: list[dict[str, Any]]) -> float | None:
    """s1 - s2: how far the winner leads the runner-up.

    Small means the head is flat and the order is not trustworthy.
    """
    if len(results) < 2:
        return None
    return _score_of(results[0]) - _score_of(results[1])


def should_rerank(results: list[dict[str, Any]], settings: RerankSettings) -> bool:
    if not settings.usable or len(results) < 2:
        return False
    gap = head_gap(results)
    if gap is None:
        return False
    return gap <= settings.gate_gap1


def _build_prompt(query: str, candidates: list[dict[str, Any]]) -> str:
    listing = "\n".join(
        f"{i}. {str(candidate.get('name') or '')[:NAME_CLIP]}"
        for i, candidate in enumerate(candidates, 1)
    )
    return f"질문: {query}\n\n{listing}\n\n답이 될 가능성 순으로 번호만. 예: 3,1,7"


def _parse_order(content: str, count: int) -> list[int]:
    """Turn '3,1,7' into a complete 1-based permutation, dropping junk and duplicates."""
    numbers = [int(token) for token in re.findall(r"\d+", content or "")]
    numbers = [n for n in numbers if 1 <= n <= count]
    seen: set[int] = set()
    order = [n for n in numbers if not (n in seen or seen.add(n))]
    order.extend(n for n in range(1, count + 1) if n not in seen)
    return order


async def rerank_candidates(
    query: str,
    results: list[dict[str, Any]],
    settings: RerankSettings,
) -> list[dict[str, Any]]:
    """Reorder candidates by judged answer likelihood.

    Returns `results` unchanged on any failure. Callers must not need to handle errors:
    the contract is 'best effort reorder, never worse than the input'.
    """
    if not settings.usable or len(results) < 2:
        return results

    candidates = results[: settings.depth]
    if len(candidates) < 2:
        return results

    body = {
        "model": settings.model,
        "messages": [{"role": "user", "content": _build_prompt(query, candidates)}],
        "temperature": RERANK_TEMPERATURE,
        "max_tokens": RERANK_MAX_TOKENS,
        **RERANK_EXTRA_BODY,
    }

    try:
        client = _shared_client(settings)
        # wait_for is the total budget: httpx's own timeout is per-read, so a
        # slow response that keeps sending bytes never trips it (measured 8.6s
        # against a 4.0s setting). A timeout here degrades to dense order, which
        # is the documented contract.
        response = await asyncio.wait_for(
            client.post(
                f"{settings.base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {settings.api_key}",
                    "Content-Type": "application/json",
                },
                json=body,
            ),
            timeout=settings.timeout_s,
        )
        if response.status_code != 200:
            logger.warning(
                "[CorpusRerank] HTTP %s; keeping dense order", response.status_code
            )
            return results
        payload = response.json()
        choice = (payload.get("choices") or [{}])[0]
        content = (choice.get("message") or {}).get("content")
        if not content or not str(content).strip():
            logger.warning(
                "[CorpusRerank] empty content (finish_reason=%s); keeping dense order",
                choice.get("finish_reason"),
            )
            return results
        order = _parse_order(str(content), len(candidates))
    except Exception as exc:  # noqa: BLE001 - rerank must never break retrieval
        logger.warning("[CorpusRerank] %s: %s; keeping dense order", type(exc).__name__, exc)
        return results

    reranked = [candidates[index - 1] for index in order]
    # Anything beyond the reranked window keeps its dense position behind the window.
    reranked.extend(results[len(candidates):])
    # Stamp the judged order on the window. Downstream consumers re-sort by their own
    # fused score, and without an explicit rank they discard this reordering while its
    # latency and tokens are still paid. Measured 2026-12-07: rerank reordered 7/7
    # calls, yet the corpus handler returned the dense order on 8/8 queries because
    # search_mixin re-sorted by _merge_search_scores. Records outside the judged window
    # are deliberately left unstamped so consumers keep their existing order for
    # everything this function did not judge.
    for rank, item in enumerate(reranked[: len(candidates)]):
        if isinstance(item, dict):
            item["rerank_rank"] = rank
    return reranked


__all__ = [
    "DEFAULT_DEPTH",
    "DEFAULT_GATE_GAP1",
    "DEFAULT_RERANK_BASE_URL",
    "DEFAULT_RERANK_MODEL",
    "RERANK_BASE_URL_ENV",
    "RERANK_DEPTH_ENV",
    "RERANK_ENABLED_ENV",
    "RERANK_GATE_ENV",
    "RERANK_MODEL_ENV",
    "RerankSettings",
    "head_gap",
    "rerank_candidates",
    "resolve_rerank_settings",
    "should_rerank",
]
