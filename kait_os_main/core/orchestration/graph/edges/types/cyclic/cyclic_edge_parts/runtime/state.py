from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from kait_os_main.core.orchestration.graph.execution.context_keys import (
    CYCLIC_EDGE_TRAVERSED,
    CYCLIC_TARGET_OVERRIDE,
    PIPELINE_RUN_CACHE,
    CYCLE_DELAY,
    CYCLE_STATE,
)
from kait_os_main.core.orchestration.graph.execution.context_types import CyclicEdgeTraversed

from ..contracts import CycleStrategy

logger = logging.getLogger(__name__)


class CyclicEdgeStateMixin:
    def _log_traverse_start(self) -> None:
        logger.info(
            "[CyclicEdge] traverse() called - source=%s, target=%s, strategy=%s, max_iterations=%s, conditions_count=%s",
            self.source_node_id,
            self.target_node_id,
            self.strategy.value,
            self.max_iterations,
            len(self.conditions) if self.conditions else 0,
        )

    def _resolve_edge_id(self) -> str:
        edge_id = self.metadata.get("id") if self.metadata else None
        return edge_id or f"{self.source_node_id}->{self.target_node_id}"

    def _initialize_cycle_state(self, context: dict[str, Any]) -> tuple[dict[str, Any], int]:
        run_cache = context.get(PIPELINE_RUN_CACHE, {})
        if not isinstance(run_cache, dict):
            run_cache = {}
            context[PIPELINE_RUN_CACHE] = run_cache

        if CYCLE_STATE not in run_cache:
            run_cache[CYCLE_STATE] = {}
            # 하위 호환: context root에도 cycle state 미러링
            context[CYCLE_STATE] = run_cache[CYCLE_STATE]

        all_cycles = run_cache[CYCLE_STATE]
        if "iteration" in all_cycles:
            logger.warning("[CyclicEdge] Legacy flat cycle state detected, resetting to scoped storage.")
            all_cycles.clear()

        edge_id = self._resolve_edge_id()
        if edge_id not in all_cycles:
            all_cycles[edge_id] = {
                "iteration": 1,
                "start_time": datetime.now(),
                "history": [],
                "improvements": [],
            }
            self.start_time = all_cycles[edge_id]["start_time"]

        cycle_state = all_cycles[edge_id]
        current_iteration = cycle_state.get("iteration", 0)
        self.iteration_count = current_iteration
        return cycle_state, current_iteration

    def _resolve_next_targets(self, context: dict[str, Any]) -> list[str]:
        override_targets = context.pop(CYCLIC_TARGET_OVERRIDE, None)
        if isinstance(override_targets, list):
            targets = [target for target in override_targets if target]
        elif isinstance(override_targets, str):
            targets = [override_targets]
        else:
            targets = []
        return targets or [self.target_node_id]

    def _apply_backoff_if_needed(self, context: dict[str, Any], current_iteration: int) -> None:
        if self.strategy != CycleStrategy.EXPONENTIAL_BACKOFF:
            return
        delay = self._calculate_backoff(current_iteration)
        context[CYCLE_DELAY] = delay
        logger.info("[CyclicEdge] Applying backoff delay: %ss", delay)

    def _record_cycle_history(
        self,
        *,
        cycle_state: dict[str, Any],
        current_iteration: int,
        context: dict[str, Any],
    ) -> None:
        cycle_state["history"].append(
            {
                "iteration": current_iteration,
                "output": context.get("output"),
                "timestamp": datetime.now().isoformat(),
            }
        )

    def _set_continue_payload(
        self,
        *,
        context: dict[str, Any],
        current_iteration: int,
        next_iteration: int,
        targets: list[str],
    ) -> None:
        payload: CyclicEdgeTraversed = {
            "iteration": current_iteration,
            "next_iteration": next_iteration,
            "max_iterations": self.max_iterations,
            "targets": targets,
            "is_self_loop": self.is_self_loop,
        }
        context[CYCLIC_EDGE_TRAVERSED] = payload

    def _reset_cycle_tracking(self, context: dict[str, Any]) -> None:
        run_cache = context.get(PIPELINE_RUN_CACHE, {})
        run_cache.pop(CYCLE_STATE, None)
        context.pop(CYCLE_STATE, None)
        self.iteration_count = 0
        self.start_time = None

    def _set_end_payload(self, *, context: dict[str, Any], current_iteration: int) -> None:
        payload: CyclicEdgeTraversed = {
            "iteration": current_iteration,
            "next_iteration": None,
            "max_iterations": self.max_iterations,
            "targets": [self.exit_node_id] if self.exit_node_id else [],
            "is_self_loop": self.is_self_loop,
        }
        context[CYCLIC_EDGE_TRAVERSED] = payload
