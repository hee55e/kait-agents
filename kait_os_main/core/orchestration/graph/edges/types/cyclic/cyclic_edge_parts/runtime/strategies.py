from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from kait_os_main.core.common.backoff import compute_backoff_delay

from ..contracts import CycleStrategy

logger = logging.getLogger(__name__)


class CyclicEdgeStrategyMixin:
    async def _evaluate_cycle_condition(self, context: dict[str, Any], cycle_state: dict[str, Any]) -> bool:
        if self.timeout_seconds and self.start_time:
            elapsed = (datetime.now() - self.start_time).total_seconds()
            if elapsed >= self.timeout_seconds:
                logger.info("[CyclicEdge] Timeout reached: %ss >= %ss", elapsed, self.timeout_seconds)
                return False

        if self.strategy == CycleStrategy.FIXED_COUNT:
            return self._evaluate_fixed_count(cycle_state)
        if self.strategy == CycleStrategy.CONDITIONAL:
            return await self._evaluate_conditional(context, cycle_state)
        if self.strategy == CycleStrategy.TIME_BASED:
            return self._evaluate_time_based(cycle_state)
        if self.strategy == CycleStrategy.EXPONENTIAL_BACKOFF:
            return self._evaluate_with_backoff(context, cycle_state)
        if self.strategy == CycleStrategy.ADAPTIVE:
            return self._evaluate_adaptive(context, cycle_state)
        if self.strategy == CycleStrategy.MANUAL:
            return self._evaluate_manual(context)
        return False

    def _is_max_iterations_exceeded(self, cycle_state: dict[str, Any]) -> bool:
        return cycle_state["iteration"] > self.max_iterations

    def _evaluate_fixed_count(self, cycle_state: dict[str, Any]) -> bool:
        return cycle_state["iteration"] <= self.max_iterations

    def _evaluate_time_based(self, cycle_state: dict[str, Any]) -> bool:
        if self._is_max_iterations_exceeded(cycle_state):
            return False
        if cycle_state["history"]:
            last_time = datetime.fromisoformat(cycle_state["history"][-1]["timestamp"])
            time_since_last = (datetime.now() - last_time).total_seconds()
            if time_since_last < 1.0:
                return False
        return True

    def _evaluate_with_backoff(self, context: dict[str, Any], cycle_state: dict[str, Any]) -> bool:
        if self._is_max_iterations_exceeded(cycle_state):
            return False

        output = str(context.get("output", ""))
        is_error = "error" in output.lower() or "failed" in output.lower()
        if not is_error:
            return False

        delay = self._calculate_backoff(cycle_state["iteration"])
        if delay > self.max_delay:
            return False
        return True

    def _evaluate_adaptive(self, context: dict[str, Any], cycle_state: dict[str, Any]) -> bool:
        if self._is_max_iterations_exceeded(cycle_state):
            return False

        current_score = self._calculate_quality_score(context)
        if cycle_state["history"]:
            previous_output = cycle_state["history"][-1].get("output")
            previous_score = self._calculate_quality_score({"output": previous_output})
            improvement = current_score - previous_score
            cycle_state["improvements"].append(improvement)

            if improvement < self.improvement_threshold:
                logger.info("[CyclicEdge] No significant improvement: %s", improvement)
                return False

            recent_improvements = cycle_state["improvements"][-3:]
            if len(recent_improvements) >= 3:
                avg_improvement = sum(recent_improvements) / len(recent_improvements)
                if avg_improvement < self.improvement_threshold:
                    logger.info("[CyclicEdge] Stagnation detected")
                    return False

        return True

    def _evaluate_manual(self, context: dict[str, Any]) -> bool:
        continue_cycle = context.get("_continue_cycle", False)
        return bool(continue_cycle and self.iteration_count < self.max_iterations)

    def _calculate_backoff(self, iteration: int) -> float:
        return compute_backoff_delay(
            iteration - 1, base_delay=1.0, factor=self.backoff_base, max_delay=self.max_delay
        )

    def _calculate_quality_score(self, context: dict[str, Any]) -> float:
        output = context.get("output", "")
        if not output:
            return 0.0

        score = 0.0
        if isinstance(output, str):
            length_score = min(len(output) / 1000, 1.0)
            score += length_score * 0.3

        if isinstance(output, dict):
            score += 0.2
            if len(output) > 3:
                score += 0.1

        if isinstance(output, str) and "error" not in output.lower():
            score += 0.2

        completion_keywords = ["completed", "success", "done", "finished"]
        if any(keyword in str(output).lower() for keyword in completion_keywords):
            score += 0.2

        return min(score, 1.0)
