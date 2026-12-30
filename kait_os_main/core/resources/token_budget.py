"""
Token Budget Manager
LLM 토큰 예산 관리 및 추적
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any


@dataclass
class TokenBudget:
    """토큰 예산"""

    max_tokens: int  # 최대 토큰 수
    used_tokens: int = 0  # 사용된 토큰 수
    reserved_tokens: int = 0  # 예약된 토큰 수 (진행 중인 요청)

    @property
    def available_tokens(self) -> int:
        """사용 가능한 토큰 수"""
        return max(0, self.max_tokens - self.used_tokens - self.reserved_tokens)

    @property
    def usage_percent(self) -> float:
        """사용률 (%)"""
        if self.max_tokens == 0:
            return 0.0
        return (self.used_tokens / self.max_tokens) * 100

    def can_allocate(self, tokens: int) -> bool:
        """토큰 할당 가능 여부"""
        return self.available_tokens >= tokens

    def reserve(self, tokens: int) -> bool:
        """토큰 예약 (임시 할당)"""
        if not self.can_allocate(tokens):
            return False

        self.reserved_tokens += tokens
        return True

    def commit(self, tokens: int):
        """예약한 토큰을 실제 사용으로 전환"""
        self.reserved_tokens = max(0, self.reserved_tokens - tokens)
        self.used_tokens += tokens

    def release(self, tokens: int):
        """예약 취소"""
        self.reserved_tokens = max(0, self.reserved_tokens - tokens)

    def reset(self):
        """사용량 초기화"""
        self.used_tokens = 0
        self.reserved_tokens = 0

    def to_dict(self) -> dict[str, Any]:
        """딕셔너리 변환"""
        return {
            "max_tokens": self.max_tokens,
            "used_tokens": self.used_tokens,
            "reserved_tokens": self.reserved_tokens,
            "available_tokens": self.available_tokens,
            "usage_percent": self.usage_percent,
        }


class TokenBudgetExceededError(Exception):
    """토큰 예산 초과 예외"""

    def __init__(self, requested: int, available: int):
        self.requested = requested
        self.available = available
        super().__init__(f"Token budget exceeded: requested {requested}, available {available}")


class TokenBudgetManager:
    """
    토큰 예산 관리자

    Example:
        manager = TokenBudgetManager(max_tokens=2_000_000)

        # 토큰 예약
        if manager.reserve(5000):
            try:
                # LLM 호출
                response = await llm.call(...)
                actual_tokens = response.usage.total_tokens

                # 실제 사용량으로 commit
                manager.commit(actual_tokens)
            except Exception as e:
                # 실패 시 예약 취소
                manager.release(5000)
                raise

        # 사용량 조회
        usage = manager.get_usage()
        print(f"사용: {usage['used_tokens']} / {usage['max_tokens']}")
    """

    DEFAULT_MAX_TOKENS = 2_000_000

    def __init__(self, max_tokens: int = DEFAULT_MAX_TOKENS):
        self.budget = TokenBudget(max_tokens=max_tokens)
        self.history: list = []

    def reserve(self, tokens: int, strict: bool = True) -> bool:
        """
        토큰 예약

        Args:
            tokens: 예약할 토큰 수
            strict: True면 예산 초과 시 예외 발생, False면 False 반환

        Returns:
            예약 성공 여부

        Raises:
            TokenBudgetExceededError: strict=True이고 예산 초과 시
        """
        if not self.budget.reserve(tokens):
            if strict:
                raise TokenBudgetExceededError(requested=tokens, available=self.budget.available_tokens)
            return False

        # 기록
        self.history.append(
            {
                "action": "reserve",
                "tokens": tokens,
                "timestamp": datetime.now(),
                "available_after": self.budget.available_tokens,
            }
        )

        return True

    def commit(self, tokens: int):
        """예약 → 사용 확정"""
        self.budget.commit(tokens)

        self.history.append(
            {"action": "commit", "tokens": tokens, "timestamp": datetime.now(), "used_total": self.budget.used_tokens}
        )

    def release(self, tokens: int):
        """예약 취소"""
        self.budget.release(tokens)

        self.history.append(
            {
                "action": "release",
                "tokens": tokens,
                "timestamp": datetime.now(),
                "available_after": self.budget.available_tokens,
            }
        )

    def track(self, estimated_tokens: int):
        """
        토큰 사용 추적 컨텍스트 매니저

        Example:
            async with manager.track(5000) as tracker:
                response = await llm.call(...)
                # 자동으로 reserve → commit/release
        """
        return TokenTracker(self, estimated_tokens)

    def get_usage(self) -> dict[str, Any]:
        """사용량 조회"""
        return self.budget.to_dict()

    def reset(self):
        """예산 초기화"""
        self.budget.reset()
        self.history.clear()

    def set_budget(self, max_tokens: int):
        """예산 변경"""
        old_max = self.budget.max_tokens
        self.budget.max_tokens = max_tokens

        self.history.append(
            {"action": "set_budget", "old_max": old_max, "new_max": max_tokens, "timestamp": datetime.now()}
        )


class TokenTracker:
    """토큰 사용 추적 컨텍스트 매니저"""

    def __init__(self, manager: TokenBudgetManager, estimated_tokens: int):
        self.manager = manager
        self.estimated_tokens = estimated_tokens
        self.actual_tokens = None

    async def __aenter__(self):
        """예약"""
        self.manager.reserve(self.estimated_tokens)
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """commit 또는 release"""
        if exc_type is None and self.actual_tokens is not None:
            # 성공 - 실제 사용량으로 commit
            self.manager.commit(self.actual_tokens)
        else:
            # 실패 또는 actual_tokens 미설정 - release
            self.manager.release(self.estimated_tokens)

        return False  # 예외 전파

    def set_actual(self, tokens: int):
        """실제 사용 토큰 수 설정"""
        self.actual_tokens = tokens
