"""
Rate Limiter
API 호출, LLM 요청 등의 속도 제한
"""

import asyncio
import time
from collections import deque
from dataclasses import dataclass
from typing import Any


@dataclass
class RateLimitConfig:
    """Rate Limit 설정"""

    max_requests: int  # 최대 요청 수
    window_seconds: float  # 시간 윈도우 (초)

    @property
    def requests_per_second(self) -> float:
        """초당 요청 수"""
        return self.max_requests / self.window_seconds


class RateLimitExceededError(Exception):
    """Rate Limit 초과 예외"""

    def __init__(self, retry_after: float):
        self.retry_after = retry_after
        super().__init__(f"Rate limit exceeded. Retry after {retry_after:.2f} seconds")


class RateLimiter:
    """
    Rate Limiter (Sliding Window)

    Example:
        # 초당 10 요청 제한
        limiter = RateLimiter(
            config=RateLimitConfig(max_requests=10, window_seconds=1.0)
        )

        # 요청 허용 여부 확인
        if await limiter.acquire():
            # 요청 실행
            await make_api_call()

        # 자동 대기
        async with limiter:
            # 자동으로 rate limit 체크 및 대기
            await make_api_call()
    """

    def __init__(self, config: RateLimitConfig, auto_wait: bool = True):
        """
        Args:
            config: Rate Limit 설정
            auto_wait: True면 제한 초과 시 자동 대기, False면 예외 발생
        """
        self.config = config
        self.auto_wait = auto_wait

        # 요청 타임스탬프 기록 (Sliding Window)
        self.requests = deque()

        # 통계
        self.total_requests = 0
        self.blocked_requests = 0
        self.total_wait_time = 0.0

    def _cleanup_old_requests(self):
        """오래된 요청 제거 (window 밖)"""
        now = time.time()
        cutoff = now - self.config.window_seconds

        while self.requests and self.requests[0] < cutoff:
            self.requests.popleft()

    def _get_retry_after(self) -> float:
        """다음 요청까지 대기 시간 (초)"""
        if not self.requests:
            return 0.0

        # 가장 오래된 요청이 window 밖으로 나갈 때까지 시간
        oldest = self.requests[0]
        now = time.time()
        return max(0.0, (oldest + self.config.window_seconds) - now)

    async def acquire(self, wait: bool | None = None) -> bool:
        """
        요청 허용 획득

        Args:
            wait: 대기 여부 (None이면 auto_wait 설정 사용)

        Returns:
            허용 여부

        Raises:
            RateLimitExceededError: wait=False이고 제한 초과 시
        """
        should_wait = wait if wait is not None else self.auto_wait

        # 오래된 요청 제거
        self._cleanup_old_requests()

        # 제한 체크
        if len(self.requests) >= self.config.max_requests:
            self.blocked_requests += 1
            retry_after = self._get_retry_after()

            if not should_wait:
                raise RateLimitExceededError(retry_after=retry_after)

            # 대기
            if retry_after > 0:
                self.total_wait_time += retry_after
                await asyncio.sleep(retry_after)

            # 재귀 호출 (대기 후 다시 체크)
            return await self.acquire(wait=wait)

        # 요청 기록
        self.requests.append(time.time())
        self.total_requests += 1

        return True

    async def __aenter__(self):
        """컨텍스트 매니저 진입"""
        await self.acquire()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """컨텍스트 매니저 종료"""
        return False  # 예외 전파

    def get_stats(self) -> dict[str, Any]:
        """통계 조회"""
        self._cleanup_old_requests()

        return {
            "config": {
                "max_requests": self.config.max_requests,
                "window_seconds": self.config.window_seconds,
                "requests_per_second": self.config.requests_per_second,
            },
            "stats": {
                "total_requests": self.total_requests,
                "blocked_requests": self.blocked_requests,
                "current_window_requests": len(self.requests),
                "available_requests": max(0, self.config.max_requests - len(self.requests)),
                "total_wait_time_seconds": self.total_wait_time,
            },
        }

    def reset(self):
        """통계 및 요청 기록 초기화"""
        self.requests.clear()
        self.total_requests = 0
        self.blocked_requests = 0
        self.total_wait_time = 0.0


class MultiLimiter:
    """
    여러 Rate Limiter 통합 관리

    Example:
        # OpenAI API: 분당 20 요청, 시간당 500 요청
        limiter = MultiLimiter([
            RateLimiter(RateLimitConfig(max_requests=20, window_seconds=60)),
            RateLimiter(RateLimitConfig(max_requests=500, window_seconds=3600))
        ])

        async with limiter:
            # 모든 제한 통과 시에만 실행
            await make_api_call()
    """

    def __init__(self, limiters: list):
        self.limiters = limiters

    async def acquire(self, wait: bool | None = None) -> bool:
        """모든 limiter에서 획득"""
        for limiter in self.limiters:
            if not await limiter.acquire(wait=wait):
                return False
        return True

    async def __aenter__(self):
        await self.acquire()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        return False

    def get_stats(self) -> dict[str, Any]:
        """전체 통계"""
        return {f"limiter_{i}": limiter.get_stats() for i, limiter in enumerate(self.limiters)}

    def reset(self):
        """전체 초기화"""
        for limiter in self.limiters:
            limiter.reset()
