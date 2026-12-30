from __future__ import annotations

"""
Message Token Cache - 메시지 해시 기반 토큰 수 캐싱

Layer 0/common owner.
Prompt/history token counting is shared infrastructure used by compaction/budget paths.
Upper layers may depend on this module, but common/foundation modules must not import upward.
"""

from collections import OrderedDict
import hashlib
import json
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from kait_os_main.utils.json_utils import to_json_compatible

if TYPE_CHECKING:
    from kait_os_main.core.llm_direct.utils import TokenCounter

logger = logging.getLogger(__name__)

_SHARED_MESSAGE_TOKEN_CACHE: "MessageTokenCache" | None = None


def get_shared_message_token_cache(*, maxsize: int = 10000) -> "MessageTokenCache":
    global _SHARED_MESSAGE_TOKEN_CACHE
    if _SHARED_MESSAGE_TOKEN_CACHE is None:
        _SHARED_MESSAGE_TOKEN_CACHE = MessageTokenCache(maxsize=maxsize)
        logger.info("[MessageTokenCache] Initialized shared cache (maxsize=%s)", maxsize)
    return _SHARED_MESSAGE_TOKEN_CACHE


@dataclass
class CacheStats:
    """캐시 통계"""

    hits: int = 0
    misses: int = 0
    total_tokens_cached: int = 0
    total_tokens_reused: int = 0

    @property
    def request_count(self) -> int:
        return self.hits + self.misses

    @property
    def hit_rate(self) -> float:
        return (self.hits / self.request_count * 100) if self.request_count > 0 else 0.0

    @property
    def miss_rate(self) -> float:
        return (self.misses / self.request_count * 100) if self.request_count > 0 else 0.0

    @property
    def token_reuse_rate(self) -> float:
        total = self.total_tokens_cached + self.total_tokens_reused
        return (self.total_tokens_reused / total * 100) if total > 0 else 0.0


class MessageTokenCache:
    """
    메시지 토큰 수 캐싱 (메모리 기반, 수동 LRU)

    Features:
    - 메시지 내용 해시 기반 캐싱
    - O(1) LRU 메모리 관리
    - 캐시 통계 추적
    - 모델·provider·tokenizer·계산 정책별 캐시 (논리적 cache_identity 활용)
    """

    def __init__(self, maxsize: int = 10000):
        self.maxsize = maxsize
        self.stats = CacheStats()
        self._cache: OrderedDict[tuple[str, object], int] = OrderedDict()

    def count_message_tokens(
        self,
        message: Any,
        token_counter: "TokenCounter",
    ) -> int:
        msg_hash = self._hash_message(message)
        # Logical policy identity invalidates projection/tokenizer changes and
        # avoids Python object-id reuse across short-lived prompt counters.
        counter_identity = getattr(token_counter, "cache_identity", None)
        if counter_identity is None:
            counter_identity = (type(token_counter), id(token_counter))
        cache_key = (msg_hash, counter_identity)

        if cache_key in self._cache:
            self.stats.hits += 1
            self._cache.move_to_end(cache_key)
            cached_tokens = self._cache[cache_key]
            self.stats.total_tokens_reused += cached_tokens
            return cached_tokens

        self.stats.misses += 1
        tokens = self._count_tokens_direct(message, token_counter)
        self.stats.total_tokens_cached += tokens

        self._cache[cache_key] = tokens
        self._cache.move_to_end(cache_key)

        if len(self._cache) > self.maxsize:
            self._cache.popitem(last=False)

        return tokens

    def count_messages_tokens(
        self,
        messages: list[Any],
        token_counter: "TokenCounter",
    ) -> int:
        total = 0
        for msg in messages:
            total += self.count_message_tokens(msg, token_counter)
        return total

    @staticmethod
    def _hash_message(message: Any) -> str:
        if hasattr(message, "to_dict"):
            content = message.to_dict()
        elif isinstance(message, dict):
            content = message
        else:
            content = message.__dict__ if hasattr(message, "__dict__") else {"_type": type(message).__name__}

        serializable = to_json_compatible(content, circular_value=None)

        try:
            json_str = json.dumps(serializable, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        except TypeError:
            json_str = json.dumps(
                {"_type": type(content).__name__, "_repr": repr(content)[:512]},
                sort_keys=True,
                ensure_ascii=False,
                separators=(",", ":"),
            )

        # Hashing is an internal cache concern, not a text transport boundary.
        # Runtime/provider payloads can occasionally contain lone UTF-16 surrogate
        # code units (for example copied broken emoji halves). Strict UTF-8
        # encoding rejects those strings before token counting can run, which makes
        # prompt-budget enforcement fail closed. Preserve valid Unicode bytes and
        # escape only unencodable surrogate code units into a deterministic ASCII
        # representation for the cache key.
        hash_bytes = json_str.encode("utf-8", errors="backslashreplace")
        hash_obj = hashlib.sha256(hash_bytes)
        return hash_obj.hexdigest()[:16]

    def _count_tokens_direct(
        self,
        message: Any,
        token_counter: "TokenCounter",
    ) -> int:
        return int(token_counter.count_messages_tokens([message]))

    def get_stats(self) -> dict[str, Any]:
        return {
            "hits": self.stats.hits,
            "misses": self.stats.misses,
            "request_count": self.stats.request_count,
            "hit_rate": f"{self.stats.hit_rate:.1f}%",
            "hit_rate_percent": round(self.stats.hit_rate, 4),
            "miss_rate_percent": round(self.stats.miss_rate, 4),
            "total_tokens_cached": self.stats.total_tokens_cached,
            "total_tokens_reused": self.stats.total_tokens_reused,
            "estimated_recompute_tokens_avoided": self.stats.total_tokens_reused,
            "token_reuse_rate_percent": round(self.stats.token_reuse_rate, 4),
            "cache_size": len(self._cache),
            "cache_maxsize": self.maxsize,
        }

    def clear_cache(self):
        self._cache.clear()
        self.stats = CacheStats()
        logger.info("[MessageTokenCache] Cache cleared")


__all__ = ["CacheStats", "MessageTokenCache", "get_shared_message_token_cache"]
