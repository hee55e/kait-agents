"""
Client Pool
Thread-safe client pooling utility for LLM providers

Why pooling matters:
- Client initialization is expensive (~800ms-2s)
- HTTP connections can be reused
- Memory efficiency for multiple requests
"""

import logging
import threading
from collections.abc import Callable
from typing import Any, Generic, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")


class ClientPool(Generic[T]):
    """
    Thread-safe client pool with double-checked locking.

    Usage:
        # In provider module (global)
        _client_pool = ClientPool[AsyncOpenAI]("openai")

        # In __init__
        pool_key = f"{api_key}:{base_url or 'default'}"
        self.client = _client_pool.get_or_create(
            pool_key,
            lambda: AsyncOpenAI(api_key=api_key, base_url=base_url)
        )
    """

    # 토큰 로테이션 등으로 키가 바뀌면 죽은 클라이언트가 풀에 남는다.
    # 상한 도달 시 가장 오래 안 쓰인 항목부터 축출해 소켓/메모리 무한 적재를 막는다.
    DEFAULT_MAX_SIZE = 16

    def __init__(self, name: str, max_size: int = DEFAULT_MAX_SIZE):
        """
        Initialize client pool.

        Args:
            name: Pool name for logging (e.g., "openai", "google")
            max_size: Maximum cached clients before LRU eviction
        """
        self.name = name
        self.max_size = max(1, int(max_size))
        self._pool: dict[str, T] = {}  # insertion/재사용 순 유지 (LRU)
        self._lock = threading.Lock()

    def get_or_create(self, key: str, factory: Callable[[], T]) -> T:
        """
        Get existing client or create new one.

        Args:
            key: Pool key (typically api_key + base_url combination)
            factory: Callable that creates new client instance

        Returns:
            Client instance (reused or newly created)
        """
        # Fast path: check without lock
        if key in self._pool:
            logger.debug(f"[{self.name}] Using cached client")
            with self._lock:
                client = self._pool.get(key)
                if client is not None:
                    # LRU 갱신: 최근 사용 항목을 뒤로 보낸다.
                    self._pool.pop(key, None)
                    self._pool[key] = client
                    return client

        # Slow path: create with lock (double-checked locking)
        with self._lock:
            # Check again inside lock
            if key in self._pool:
                logger.debug(f"[{self.name}] Using cached client (race avoided)")
                return self._pool[key]

            logger.info(f"[{self.name}] Creating new client (first use)")
            client = factory()
            while len(self._pool) >= self.max_size:
                evicted_key = next(iter(self._pool))
                self._pool.pop(evicted_key)
                # 강제 close 금지: 풀은 참조 소유권을 모르므로 진행 중인 스트림이
                # 축출된 클라이언트를 아직 쓰고 있을 수 있다. 참조만 놓으면
                # 마지막 사용자가 끝난 뒤 GC가 소켓을 회수한다.
                logger.info(f"[{self.name}] Pool full ({self.max_size}); evicting LRU client (GC will reclaim)")
            self._pool[key] = client
            logger.debug(f"[{self.name}] Client created and cached")
            return client

    def remove(self, key: str) -> T | None:
        """
        Remove client from pool.

        Args:
            key: Pool key to remove

        Returns:
            Removed client or None if not found
        """
        with self._lock:
            return self._pool.pop(key, None)

    def clear(self) -> int:
        """
        Clear all clients from pool.

        Returns:
            Number of clients cleared
        """
        with self._lock:
            count = len(self._pool)
            self._pool.clear()
            logger.info(f"[{self.name}] Cleared {count} clients from pool")
            return count

    @property
    def size(self) -> int:
        """Return current pool size."""
        return len(self._pool)

    def __contains__(self, key: str) -> bool:
        """Check if key exists in pool."""
        return key in self._pool


def make_pool_key(*parts: Any) -> str:
    """
    Create a consistent pool key from multiple parts.

    Args:
        *parts: Key components (api_key, base_url, etc.)

    Returns:
        Concatenated key string

    Example:
        >>> make_pool_key(api_key, base_url)
        "sk-xxx:https://api.example.com"
        >>> make_pool_key(api_key, None)
        "sk-xxx:default"
    """
    normalized = []
    for part in parts:
        if part is None:
            normalized.append("default")
        else:
            normalized.append(str(part))
    return ":".join(normalized)
