"""
Rate Limiter for User Request Management
사용자별 요청 제한 관리 (10,000+ 동시 사용자 지원)

주요 기능:
1. 사용자별 요청 제한
2. 슬라이딩 윈도우 방식
3. 버스트 트래픽 허용
4. 자동 메모리 정리
5. 통계 및 모니터링
"""

import asyncio
import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime

from kait_os_main.core.config import Config

logger = logging.getLogger(__name__)


@dataclass
class RateLimitConfig:
    """Rate Limit 설정"""

    requests_per_minute: int = 60  # 분당 요청 수
    requests_per_hour: int = 1000  # 시간당 요청 수
    burst_size: int = 10  # 버스트 허용 크기
    penalty_duration: int = 60  # 제한 초과 시 페널티 시간 (초)


@dataclass
class UserRateLimitState:
    """사용자별 Rate Limit 상태"""

    user_id: str
    request_times: deque = field(default_factory=deque)  # 요청 시간 기록
    total_requests: int = 0
    blocked_until: float | None = None
    last_cleanup: float = field(default_factory=time.time)
    violations: int = 0  # 제한 위반 횟수


class RateLimiter:
    """
    사용자별 요청 제한 관리자

    슬라이딩 윈도우 방식으로 구현하여 부드러운 제한 적용
    """

    def __init__(
        self,
        default_config: RateLimitConfig | None = None,
        cleanup_interval: int = 300,  # 5분
    ):
        """
        초기화

        Args:
            default_config: 기본 설정
            cleanup_interval: 정리 주기 (초)
        """
        self.default_config = default_config or RateLimitConfig(
            requests_per_minute=max(1, Config.RATE_LIMIT_PER_MINUTE),
            requests_per_hour=max(1, Config.RATE_LIMIT_PER_HOUR),
            burst_size=max(0, Config.RATE_LIMIT_BURST_SIZE),
        )
        self.cleanup_interval = cleanup_interval

        # 사용자별 상태 저장
        self._states: dict[str, UserRateLimitState] = {}
        self._states_lock = threading.Lock()

        # 사용자별 설정 (프리미엄 사용자 등)
        self._user_configs: dict[str, RateLimitConfig] = {}

        # 통계
        self._stats = {"total_requests": 0, "blocked_requests": 0, "active_users": 0, "violations": 0}

        # 정리 작업
        self._cleanup_task = None

    def set_user_config(self, user_id: str, config: RateLimitConfig):
        """특정 사용자의 설정 지정 (예: 프리미엄 사용자)"""
        self._user_configs[user_id] = config
        logger.info(f"Set custom rate limit for user {user_id}")

    def get_user_config(self, user_id: str) -> RateLimitConfig:
        """사용자 설정 가져오기"""
        return self._user_configs.get(user_id, self.default_config)

    async def check_rate_limit(self, user_id: str, cost: int = 1) -> tuple[bool, float | None]:
        """
        Rate Limit 체크

        Args:
            user_id: 사용자 ID
            cost: 요청 비용 (기본 1, 무거운 작업은 더 높게)

        Returns:
            (허용 여부, 대기 시간(초) or None)
        """
        current_time = time.time()

        with self._states_lock:
            # 사용자 상태 가져오기/생성
            if user_id not in self._states:
                self._states[user_id] = UserRateLimitState(user_id=user_id)
                self._stats["active_users"] = len(self._states)

            state = self._states[user_id]
            config = self.get_user_config(user_id)

            # 통계 업데이트
            self._stats["total_requests"] += 1

            # 블록 상태 확인
            if state.blocked_until and current_time < state.blocked_until:
                wait_time = state.blocked_until - current_time
                self._stats["blocked_requests"] += 1
                logger.warning(f"User {user_id} is blocked for {wait_time:.1f}s")
                return False, wait_time

            # 오래된 요청 정리 (슬라이딩 윈도우)
            self._cleanup_old_requests(state, current_time)

            # 분당 제한 체크
            minute_ago = current_time - 60
            minute_requests = sum(1 for t in state.request_times if t > minute_ago)

            if minute_requests + cost > config.requests_per_minute:
                # 버스트 허용 체크
                if minute_requests + cost <= config.requests_per_minute + config.burst_size:
                    logger.info(f"User {user_id} using burst allowance")
                else:
                    # 제한 초과
                    state.violations += 1
                    self._stats["violations"] += 1

                    # 페널티 적용 (반복 위반 시 가중)
                    penalty = config.penalty_duration * (1 + state.violations * 0.5)
                    state.blocked_until = current_time + penalty

                    self._stats["blocked_requests"] += 1
                    logger.warning(
                        f"User {user_id} exceeded rate limit. Blocked for {penalty}s (violation #{state.violations})"
                    )
                    return False, penalty

            # 시간당 제한 체크
            hour_ago = current_time - 3600
            hour_requests = sum(1 for t in state.request_times if t > hour_ago)

            if hour_requests + cost > config.requests_per_hour:
                state.violations += 1
                self._stats["violations"] += 1

                penalty = config.penalty_duration
                state.blocked_until = current_time + penalty

                self._stats["blocked_requests"] += 1
                logger.warning(f"User {user_id} exceeded hourly limit")
                return False, penalty

            # 요청 허용
            for _ in range(cost):
                state.request_times.append(current_time)
            state.total_requests += cost

            # 위반 카운터 리셋 (성공적인 요청 시)
            if state.violations > 0 and minute_requests < config.requests_per_minute / 2:
                state.violations = max(0, state.violations - 1)

            return True, None

    def _cleanup_old_requests(self, state: UserRateLimitState, current_time: float):
        """오래된 요청 기록 정리"""
        hour_ago = current_time - 3600

        # 1시간 이상 된 요청 제거
        while state.request_times and state.request_times[0] < hour_ago:
            state.request_times.popleft()

        state.last_cleanup = current_time

    async def cleanup_inactive_users(self):
        """비활성 사용자 정리"""
        current_time = time.time()
        inactive_threshold = current_time - 1800  # 30분

        with self._states_lock:
            users_to_remove = []

            for user_id, state in self._states.items():
                # 최근 요청이 없는 사용자
                if not state.request_times or state.request_times[-1] < inactive_threshold:
                    users_to_remove.append(user_id)

            for user_id in users_to_remove:
                del self._states[user_id]
                logger.debug(f"Cleaned up inactive user {user_id}")

            if users_to_remove:
                self._stats["active_users"] = len(self._states)
                logger.info(f"Cleaned up {len(users_to_remove)} inactive users")

    async def start_cleanup_task(self):
        """정리 작업 시작"""
        if self._cleanup_task is None:
            self._cleanup_task = asyncio.create_task(self._cleanup_loop())
            logger.info("Started rate limiter cleanup task")

    async def stop_cleanup_task(self):
        """정리 작업 중지"""
        if self._cleanup_task is not None:
            self._cleanup_task.cancel()
            try:
                await self._cleanup_task
            except asyncio.CancelledError:
                pass
            self._cleanup_task = None
            logger.info("Stopped rate limiter cleanup task")

    async def _cleanup_loop(self):
        """주기적 정리 루프"""
        while True:
            try:
                await asyncio.sleep(self.cleanup_interval)
                await self.cleanup_inactive_users()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Error in cleanup loop: {e}")

    def get_user_stats(self, user_id: str) -> dict:
        """특정 사용자의 통계"""
        with self._states_lock:
            if user_id not in self._states:
                return {"error": "User not found"}

            state = self._states[user_id]
            config = self.get_user_config(user_id)
            current_time = time.time()

            minute_ago = current_time - 60
            minute_requests = sum(1 for t in state.request_times if t > minute_ago)

            hour_ago = current_time - 3600
            hour_requests = sum(1 for t in state.request_times if t > hour_ago)

            return {
                "user_id": user_id,
                "total_requests": state.total_requests,
                "requests_last_minute": minute_requests,
                "requests_last_hour": hour_requests,
                "limit_per_minute": config.requests_per_minute,
                "limit_per_hour": config.requests_per_hour,
                "violations": state.violations,
                "blocked": state.blocked_until and current_time < state.blocked_until,
                "blocked_until": datetime.fromtimestamp(state.blocked_until).isoformat()
                if state.blocked_until and current_time < state.blocked_until
                else None,
            }

    def get_global_stats(self) -> dict:
        """전체 통계"""
        with self._states_lock:
            return {
                "active_users": self._stats["active_users"],
                "total_requests": self._stats["total_requests"],
                "blocked_requests": self._stats["blocked_requests"],
                "block_rate": f"{(self._stats['blocked_requests'] / max(self._stats['total_requests'], 1)) * 100:.1f}%",
                "total_violations": self._stats["violations"],
                "custom_configs": len(self._user_configs),
            }

    async def reset_user(self, user_id: str):
        """사용자 상태 초기화"""
        with self._states_lock:
            if user_id in self._states:
                del self._states[user_id]
                logger.info(f"Reset rate limit state for user {user_id}")


# 전역 인스턴스
_rate_limiter: RateLimiter | None = None
_rate_limiter_lock = threading.Lock()


def get_rate_limiter() -> RateLimiter:
    """전역 Rate Limiter 인스턴스 반환"""
    global _rate_limiter

    if _rate_limiter is None:
        with _rate_limiter_lock:
            if _rate_limiter is None:
                _rate_limiter = RateLimiter()
                logger.info("Created global RateLimiter instance")

    return _rate_limiter


# 데코레이터
def rate_limit(cost: int = 1):
    """
    Rate Limit 데코레이터

    Usage:
        @rate_limit(cost=1)
        async def api_endpoint(user_id: str, ...):
            pass
    """

    def decorator(func):
        async def wrapper(*args, **kwargs):
            # user_id 추출
            user_id = kwargs.get("user_id")
            if not user_id and args:
                # 첫 번째 인자가 user_id라고 가정
                user_id = args[0] if isinstance(args[0], str) else None

            if not user_id:
                # user_id가 없으면 제한 없이 진행
                return await func(*args, **kwargs)

            # Rate limit 체크
            limiter = get_rate_limiter()
            allowed, wait_time = await limiter.check_rate_limit(user_id, cost)

            if not allowed:
                # 제한 초과
                raise RateLimitExceeded(f"Rate limit exceeded. Please wait {wait_time:.1f} seconds.")

            # 함수 실행
            return await func(*args, **kwargs)

        return wrapper

    return decorator


class RateLimitExceeded(Exception):
    """Rate Limit 초과 예외"""

    pass
