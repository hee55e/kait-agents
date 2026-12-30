from __future__ import annotations

import asyncio
import logging

from ..patterns import ErrorCategory
from .base import RecoveryContext, RecoveryStrategy, StrategyResult

logger = logging.getLogger(__name__)


class RateLimitStrategy(RecoveryStrategy):
    """속도 제한 전략 (동적 백오프)"""

    def __init__(
        self,
        initial_wait: float = 5.0,
        max_wait: float = 120.0,
        multiplier: float = 2.0,
    ):
        self.initial_wait = initial_wait
        self.max_wait = max_wait
        self.multiplier = multiplier
        self._wait_times: dict[str, float] = {}  # node_id -> last_wait

    @property
    def name(self) -> str:
        return "rate_limit"

    @property
    def priority(self) -> int:
        return 110  # 가장 높은 우선순위

    def can_handle(self, ctx: RecoveryContext) -> bool:
        return ctx.error_category == ErrorCategory.RATE_LIMITED

    async def execute(self, ctx: RecoveryContext) -> StrategyResult:
        # Dynamic Wait Time Extraction
        # 패턴 매처가 추출한 'wait_seconds'가 있다면 우선 사용
        extracted_wait = ctx.metadata.get("wait_seconds") or ctx.metadata.get("match_result", {}).metadata.get(
            "wait_seconds"
        )

        if extracted_wait:
            wait_time = float(extracted_wait)
            # 안전장치: 너무 긴 대기 시간 방지
            wait_time = min(wait_time, self.max_wait)
            logger.info("[RateLimitStrategy] Smart Wait: Extracted %ss from error message", wait_time)
        else:
            # 기본 지수 백오프
            last_wait = self._wait_times.get(ctx.node_id, 0)
            wait_time = max(self.initial_wait, last_wait * self.multiplier)
            wait_time = min(wait_time, self.max_wait)

        self._wait_times[ctx.node_id] = wait_time

        logger.info("[RateLimitStrategy] Rate limited on node '%s', waiting %.1fs", ctx.node_id, wait_time)

        await asyncio.sleep(wait_time)

        return StrategyResult(
            success=True,
            action_taken="rate_limit_wait",
            should_continue=True,
            message=f"속도 제한으로 {wait_time:.1f}초 대기 후 재시도",
            metadata={"wait_time": wait_time},
        )
