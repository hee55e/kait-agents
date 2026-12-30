from __future__ import annotations

import logging
from typing import Any

from kait_os_main.core.config import config
from kait_os_main.core.orchestration.graph.edges.base import EdgeBase
from kait_os_main.core.orchestration.graph.edges.condition_evaluator import ConditionEvaluatorMixin

from ..contracts import ConditionValue, CycleStrategy
from ..runtime.conditional import CyclicEdgeConditionalMixin
from ..runtime.state import CyclicEdgeStateMixin
from ..runtime.strategies import CyclicEdgeStrategyMixin
from kait_os_main.core.orchestration.graph.execution.context_keys import CYCLIC_TARGET_OVERRIDE

logger = logging.getLogger(__name__)


class CyclicEdge(
    CyclicEdgeConditionalMixin,
    CyclicEdgeStrategyMixin,
    CyclicEdgeStateMixin,
    ConditionEvaluatorMixin,
    EdgeBase,
):
    """
    순환 엣지 - 자기 참조 및 반복 실행 지원.
    """

    def __init__(
        self,
        source_node_id: str,
        target_node_id: str,
        exit_node_id: str | None = None,
        strategy: str = "fixed_count",
        max_iterations: int = 5,
        condition: ConditionValue | None = None,
        conditions: list[ConditionValue] | None = None,
        backoff_base: float = 2.0,
        max_delay: float = 60.0,
        timeout_seconds: float | None = None,
        metadata: dict[str, Any] | None = None,
    ):
        super().__init__(source_node_id, metadata)
        self.target_node_id = target_node_id
        self.exit_node_id = exit_node_id
        self.strategy = CycleStrategy(strategy)
        self.priority = config.EDGE_PRIORITY_CYCLIC
        self.max_iterations = max_iterations
        self.condition = condition
        self.conditions = self._normalize_conditions(conditions, condition)
        self.backoff_base = backoff_base
        self.max_delay = max_delay
        self.timeout_seconds = timeout_seconds

        self.iteration_count = 0
        self.start_time = None
        self.last_results: list[Any] = []
        self.improvement_threshold = 0.01
        self.is_self_loop = source_node_id == target_node_id

    async def traverse(self, context: dict[str, Any]) -> list[str]:
        self._log_traverse_start()
        cycle_state, current_iteration = self._initialize_cycle_state(context)

        context.pop(CYCLIC_TARGET_OVERRIDE, None)
        should_continue = await self._evaluate_cycle_condition(context, cycle_state)
        if should_continue:
            return self._continue_cycle(context, cycle_state, current_iteration)
        return self._end_cycle(context, current_iteration)

    def _continue_cycle(
        self,
        context: dict[str, Any],
        cycle_state: dict[str, Any],
        current_iteration: int,
    ) -> list[str]:
        next_targets = self._resolve_next_targets(context)

        cycle_state["iteration"] += 1
        next_iteration = cycle_state["iteration"]
        logger.info("[CyclicEdge] Iteration %s/%s", current_iteration, self.max_iterations)
        logger.info("[CyclicEdge] Continuing cycle -> %s", next_targets)

        self._apply_backoff_if_needed(context, current_iteration)
        self._record_cycle_history(
            cycle_state=cycle_state,
            current_iteration=current_iteration,
            context=context,
        )
        self._set_continue_payload(
            context=context,
            current_iteration=current_iteration,
            next_iteration=next_iteration,
            targets=next_targets,
        )
        return next_targets

    def _end_cycle(self, context: dict[str, Any], current_iteration: int) -> list[str]:
        logger.info("[CyclicEdge] Ending cycle after %s iterations", current_iteration)
        self._reset_cycle_tracking(context)
        self._set_end_payload(context=context, current_iteration=current_iteration)

        if self.exit_node_id:
            logger.info("[CyclicEdge] Moving to exit node: %s", self.exit_node_id)
            return [self.exit_node_id]

        logger.info("[CyclicEdge] No exit node, ending pipeline")
        return []

    def reset(self) -> None:
        self.iteration_count = 0
        self.start_time = None
        self.last_results = []

    def get_cycle_info(self) -> dict[str, Any]:
        return {
            "type": "cyclic",
            "source": self.source_node_id,
            "target": self.target_node_id,
            "exit": self.exit_node_id,
            "strategy": self.strategy.value,
            "max_iterations": self.max_iterations,
            "current_iteration": self.iteration_count,
            "is_self_loop": self.is_self_loop,
        }
