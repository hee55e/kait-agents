"""
Shared arq Redis pool manager for enqueueing background jobs.

Avoids creating/destroying a pool on every request, reducing TCP and auth
overhead while keeping a simple async interface.

Circuit Breaker Pattern:
- Redis 연결 실패 시 일정 시간 동안 재시도하지 않음
- 무한 재시도 방지
"""

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Optional

from arq import create_pool
from arq.connections import RedisSettings

from kait_os_main.core.config import Config

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from arq import ArqRedis

_redis_pool: Optional["ArqRedis"] = None
_pool_lock = asyncio.Lock()

# Circuit Breaker 상태
_circuit_open_until: float = 0.0  # 이 시간까지 연결 시도 안 함
_CIRCUIT_OPEN_DURATION: float = 30.0  # 30초 동안 재시도 안 함


class RedisUnavailableError(Exception):
    """Redis가 현재 사용 불가능할 때 발생하는 예외"""

    pass


async def get_arq_pool():
    """
    Get (or create) a shared arq Redis pool.

    Circuit Breaker 패턴 적용:
    - Redis 연결 실패 시 30초 동안 재시도하지 않음
    - 빠른 실패로 무한 재시도 방지

    Raises:
        RedisUnavailableError: Redis가 다운되어 있을 때
    """
    global _redis_pool, _circuit_open_until

    # Circuit breaker 체크: 열려있으면 즉시 실패
    current_time = time.monotonic()
    if current_time < _circuit_open_until:
        remaining = _circuit_open_until - current_time
        raise RedisUnavailableError(
            f"Redis unavailable (circuit open for {remaining:.1f}s more). Docker worker가 실행 중인지 확인하세요."
        )

    async with _pool_lock:
        # Lock 안에서 다시 체크 (다른 요청이 circuit을 열었을 수 있음)
        current_time = time.monotonic()
        if current_time < _circuit_open_until:
            remaining = _circuit_open_until - current_time
            raise RedisUnavailableError(f"Redis unavailable (circuit open for {remaining:.1f}s more)")

        if _redis_pool is not None:
            try:
                await _redis_pool.ping()
                return _redis_pool
            except Exception as e:
                logger.warning(f"[RedisPool] Existing pool unhealthy, recreating: {e}")
                try:
                    await _redis_pool.close()
                except Exception:
                    pass
                _redis_pool = None

        # Redis 연결 시도 (재시도 최소화)
        try:
            settings = RedisSettings.from_dsn(Config.REDIS_URL)
            # 재시도 횟수를 1회로 제한하여 빠른 실패
            settings.conn_retries = 1
            settings.conn_timeout = 5  # 5초 타임아웃

            _redis_pool = await create_pool(settings)
            logger.info("[RedisPool] Created shared arq Redis pool")
            return _redis_pool

        except Exception as e:
            # Circuit breaker 열기
            _circuit_open_until = time.monotonic() + _CIRCUIT_OPEN_DURATION
            logger.error(f"[RedisPool] Failed to connect to Redis, circuit open for {_CIRCUIT_OPEN_DURATION}s: {e}")
            raise RedisUnavailableError(
                f"Failed to connect to Redis: {e}. "
                f"Circuit breaker open for {_CIRCUIT_OPEN_DURATION}s. "
                "Docker worker가 실행 중인지 확인하세요."
            ) from e


async def close_arq_pool() -> None:
    """Close the shared pool (called on graceful shutdown)."""
    global _redis_pool

    async with _pool_lock:
        if _redis_pool is not None:
            try:
                await _redis_pool.close()
                logger.info("[RedisPool] Closed shared arq Redis pool")
            finally:
                _redis_pool = None
