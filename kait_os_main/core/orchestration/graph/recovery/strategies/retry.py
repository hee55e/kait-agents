from __future__ import annotations

import asyncio
import logging

from kait_os_main.core.common.backoff import compute_backoff_delay

from ..patterns import ErrorCategory
from .base import RecoveryContext, RecoveryStrategy, StrategyResult

logger = logging.getLogger(__name__)


class RetryStrategy(RecoveryStrategy):
    """재시도 전략 (지수 백오프)"""

    def __init__(
        self,
        max_retries: int = 3,
        base_delay: float = 1.0,
        max_delay: float = 60.0,
        exponential_base: float = 2.0,
        jitter: bool = True,
        retryable_categories: list[ErrorCategory] | None = None,
    ):
        """
        Args:
            max_retries: 최대 재시도 횟수
            base_delay: 기본 대기 시간 (초)
            max_delay: 최대 대기 시간 (초)
            exponential_base: 지수 백오프 밑수
            jitter: 무작위 지연 추가 여부
            retryable_categories: 재시도 가능한 에러 카테고리들
        """
        self.max_retries = max_retries
        self.base_delay = base_delay
        self.max_delay = max_delay
        self.exponential_base = exponential_base
        self.jitter = jitter
        self.retryable_categories = retryable_categories or [
            ErrorCategory.TRANSIENT,
            ErrorCategory.RATE_LIMITED,
            ErrorCategory.RESOURCE_BUSY,
            ErrorCategory.API_ERROR,
            ErrorCategory.LLM_ERROR,
        ]

    @property
    def name(self) -> str:
        return "retry"

    @property
    def priority(self) -> int:
        return 100

    def can_handle(self, ctx: RecoveryContext) -> bool:
        return ctx.error_category in self.retryable_categories and ctx.attempt < self.max_retries

    def _calculate_delay(self, attempt: int) -> float:
        """지수 백오프 지연 시간 계산"""
        return compute_backoff_delay(
            attempt,
            base_delay=self.base_delay,
            factor=self.exponential_base,
            max_delay=self.max_delay,
            jitter=0.25 if self.jitter else 0.0,
            jitter_mode="symmetric",
            floor=0.1,
        )

    async def execute(self, ctx: RecoveryContext) -> StrategyResult:
        delay = self._calculate_delay(ctx.attempt)

        logger.info(
            "[RetryStrategy] Retrying node '%s' (attempt %d/%d) after %.2fs delay",
            ctx.node_id,
            ctx.attempt + 1,
            self.max_retries,
            delay,
        )

        await asyncio.sleep(delay)

        return StrategyResult(
            success=True,
            action_taken="retry",
            should_continue=True,
            message=f"재시도 예정 (시도 {ctx.attempt + 1}/{self.max_retries})",
            metadata={"delay": delay, "attempt": ctx.attempt + 1},
        )
