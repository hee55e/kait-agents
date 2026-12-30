from __future__ import annotations

import logging
from typing import Any

from kait_os_main.core.orchestration.graph.execution.context_keys import CYCLIC_TARGET_OVERRIDE
from ..contracts import ConditionValue

logger = logging.getLogger(__name__)


class CyclicEdgeConditionalMixin:
    def _normalize_conditions(
        self,
        conditions: list[ConditionValue] | None,
        condition: ConditionValue | None,
    ) -> list[dict[str, Any]]:
        normalized: list[dict[str, Any]] = []

        raw_conditions: list[tuple[ConditionValue, str]] = []
        if conditions:
            raw_conditions.extend((cond, "exit") for cond in conditions)
        if condition is not None:
            mode = "continue" if callable(condition) else "exit"
            raw_conditions.append((condition, mode))

        for idx, (cond, mode) in enumerate(raw_conditions):
            if cond is None:
                continue

            if isinstance(cond, dict) and "condition" in cond:
                condition_value = cond.get("condition")
                name = cond.get("name", f"condition_{idx}")
                target = cond.get("target")
                explicit_mode = cond.get("mode")
            else:
                condition_value = cond
                name = f"condition_{idx}"
                target = None
                explicit_mode = None

            cond_type = self._infer_condition_type(condition_value)
            if explicit_mode:
                resolved_mode = explicit_mode
            elif target:
                resolved_mode = "continue"
            elif callable(condition_value):
                resolved_mode = "continue"
            else:
                resolved_mode = mode
            normalized.append(
                {
                    "condition": condition_value,
                    "type": cond_type,
                    "name": name,
                    "mode": resolved_mode,
                    "target": target,
                }
            )

        return normalized

    async def _evaluate_conditional(self, context: dict[str, Any], cycle_state: dict[str, Any]) -> bool:
        """조건 기반 전략."""
        if self._is_max_iterations_exceeded(cycle_state):
            logger.info("[CyclicEdge] Max iterations reached: %s > %s", cycle_state["iteration"], self.max_iterations)
            return False

        logger.info(
            "[CyclicEdge] _evaluate_conditional called - iteration=%s, conditions_count=%s, strategy=%s",
            cycle_state["iteration"],
            len(self.conditions) if self.conditions else 0,
            self.strategy.value,
        )

        output_value = context.get("output")
        output_preview = str(output_value)[:200] if output_value else "NONE"
        logger.info("[CyclicEdge] context['output'] preview: %s", output_preview)

        if self.conditions:
            exit_matches: list[bool] = []
            continue_targets: list[str] = []
            has_continue = False
            continue_matched = False

            for cond_info in self.conditions:
                logger.info(
                    "[CyclicEdge] Evaluating condition '%s' - mode=%s, target=%s, condition=%s",
                    cond_info.get("name"),
                    cond_info.get("mode"),
                    cond_info.get("target"),
                    cond_info.get("condition"),
                )

                matched = await self._evaluate_condition_value(
                    cond_info["condition"],
                    context,
                    cond_info["type"],
                )
                logger.info("[CyclicEdge] Condition '%s' result: matched=%s", cond_info.get("name"), matched)

                if cond_info.get("mode") == "continue":
                    has_continue = True
                    if matched:
                        continue_matched = True
                        target = cond_info.get("target")
                        if target:
                            continue_targets.append(target)
                else:
                    exit_matches.append(matched)
                    if matched:
                        logger.info("[CyclicEdge] Exit condition '%s' matched", cond_info["name"])

            logger.info(
                "[CyclicEdge] Final evaluation - has_continue=%s, continue_matched=%s, exit_matches=%s, continue_targets=%s",
                has_continue,
                continue_matched,
                exit_matches,
                continue_targets,
            )

            if exit_matches and any(exit_matches):
                logger.info("[CyclicEdge] Returning False due to exit condition matched")
                return False
            if has_continue:
                if not continue_matched:
                    logger.info("[CyclicEdge] Returning False - has continue conditions but none matched")
                    return False
                if continue_targets:
                    context[CYCLIC_TARGET_OVERRIDE] = continue_targets
                logger.info("[CyclicEdge] Returning True - continue condition matched")
                return True
            logger.info("[CyclicEdge] Returning True - no continue conditions, default continue")
            return True

        output = context.get("output", "")
        success_patterns = ["success", "completed", "done", "finished"]
        if isinstance(output, str):
            output_lower = output.lower()
            for pattern in success_patterns:
                if pattern in output_lower:
                    return False

        error_patterns = ["error", "failed", "exception"]
        error_count = sum(1 for pattern in error_patterns if pattern in str(output).lower())
        if error_count >= 2:
            return cycle_state["iteration"] <= 3

        return True
