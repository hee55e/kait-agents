"""
Shared condition evaluation utilities for edge types.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from enum import Enum
from typing import Any

from kait_os_main.core.common.content import extract_text
from kait_os_main.core.orchestration.graph.execution.context_keys import NODE_OUTPUTS, SOURCE_NODE_ID
from kait_os_main.core.orchestration.graph.execution.context_keys import PIPELINE_RUN_CACHE

logger = logging.getLogger(__name__)


def _regex_match(pattern: str, value: str) -> re.Match[str] | None:
    return re.match(pattern, value)


class ConditionOperator(Enum):
    """Condition operators."""

    EQUALS = "=="
    NOT_EQUALS = "!="
    GREATER = ">"
    GREATER_EQUAL = ">="
    LESS = "<"
    LESS_EQUAL = "<="
    CONTAINS = "contains"
    NOT_CONTAINS = "not_contains"
    MATCHES = "matches"
    IN = "in"
    NOT_IN = "not_in"
    IS_EMPTY = "is_empty"
    IS_NOT_EMPTY = "is_not_empty"
    MODULO = "%"
    CUSTOM = "custom"


class ConditionEvaluatorMixin:
    """Mixin providing shared condition evaluation logic."""

    _operator_map = {
        ConditionOperator.EQUALS: lambda a, b: a == b,
        ConditionOperator.NOT_EQUALS: lambda a, b: a != b,
        ConditionOperator.GREATER: lambda a, b: a > b,
        ConditionOperator.GREATER_EQUAL: lambda a, b: a >= b,
        ConditionOperator.LESS: lambda a, b: a < b,
        ConditionOperator.LESS_EQUAL: lambda a, b: a <= b,
        ConditionOperator.CONTAINS: lambda a, b: str(b) in str(a),
        ConditionOperator.NOT_CONTAINS: lambda a, b: str(b) not in str(a),
        ConditionOperator.MATCHES: lambda a, b: bool(_regex_match(str(b), str(a))),
        ConditionOperator.IN: lambda a, b: a in b,
        ConditionOperator.NOT_IN: lambda a, b: a not in b,
        ConditionOperator.IS_EMPTY: lambda a, b: not a,
        ConditionOperator.IS_NOT_EMPTY: lambda a, b: bool(a),
        ConditionOperator.MODULO: (
            lambda a, b: (a % b) != 0
            if isinstance(a, (int, float)) and isinstance(b, (int, float)) and b != 0
            else False
        ),
    }

    def _log_prefix(self) -> str:
        return f"[{self.__class__.__name__}]"

    def _infer_condition_type(self, condition: Any) -> str:
        if isinstance(condition, dict):
            if isinstance(condition.get("expression"), str):
                return "expression"
            return "structured"
        if callable(condition):
            return "function"
        if isinstance(condition, str):
            return "expression"
        return "unknown"

    def _summarize_condition(self, condition: Any) -> str:
        if isinstance(condition, dict):
            if "expression" in condition:
                return str(condition.get("expression"))
            if "field" in condition or "operator" in condition:
                return f"{condition.get('field')} {condition.get('operator')} {condition.get('value')}"
            if "condition" in condition:
                return self._summarize_condition(condition.get("condition"))
            return str(condition)
        if callable(condition):
            return getattr(condition, "__name__", "callable")
        return str(condition)

    def _normalize_text_value(self, value: Any) -> str:
        if value is None:
            return ""
        if isinstance(value, (dict, list)):
            text = extract_text(value)
            if text:
                return text
        return str(value)

    async def _evaluate_condition_value(
        self,
        condition: Any,
        context: dict[str, Any],
        cond_type: str | None = None,
    ) -> bool:
        cond_type = cond_type or self._infer_condition_type(condition)
        try:
            if cond_type == "structured":
                result = await self._evaluate_structured(condition, context)
            elif cond_type == "function":
                result = await self._evaluate_function(condition, context)
            elif cond_type == "expression":
                expression = condition
                if isinstance(condition, dict):
                    expression = condition.get("expression")
                if not isinstance(expression, str):
                    logger.warning(f"{self._log_prefix()} Invalid expression condition")
                    return False
                result = await self._evaluate_expression(expression, context)
            else:
                logger.warning(f"{self._log_prefix()} Unknown condition type: {cond_type}")
                return False
            logger.info(
                "%s Condition evaluated (type=%s, condition=%s) -> %s",
                self._log_prefix(),
                cond_type,
                self._summarize_condition(condition),
                result,
            )
            return result
        except Exception as e:
            logger.error(f"{self._log_prefix()} Error evaluating condition: {e}")
            return False

    async def _evaluate_function(self, condition: Callable, context: dict[str, Any]) -> bool:
        if callable(condition):
            result = condition(context)
            if hasattr(result, "__await__"):
                return await result
            return bool(result)
        return False

    async def _evaluate_structured(self, condition: dict[str, Any], context: dict[str, Any]) -> bool:
        """
        Structured condition evaluation.

        Format:
        {
            "field": "output.score",
            "operator": ">",
            "value": 0.8,
            "and": [...],
            "or": [...]
        }
        """
        if "field" in condition:
            source_node_id = context.get(SOURCE_NODE_ID)
            evaluation_context = context

            if source_node_id:
                run_cache = context.get(PIPELINE_RUN_CACHE, {})
                node_outputs = run_cache.get(NODE_OUTPUTS, {})

                if source_node_id in node_outputs:
                    actual_output = node_outputs[source_node_id]

                    if isinstance(actual_output, dict) and "output" in actual_output:
                        output_value = actual_output["output"]
                    else:
                        output_value = actual_output

                    evaluation_context = {
                        **context,
                        "output": output_value,
                        "_raw_output": actual_output,
                    }
                    logger.info(
                        f"{self._log_prefix()} Using output from node '{source_node_id}': {str(output_value)[:200]}"
                    )
                else:
                    logger.warning(
                        f"{self._log_prefix()} Source node '{source_node_id}' not found in _node_outputs. "
                        f"Available: {list(node_outputs.keys())}"
                    )
                    # 🔍 DEBUG: context["output"]이 있는지 확인
                    fallback_output = context.get("output")
                    logger.info(
                        f"{self._log_prefix()} Falling back to context['output']: "
                        f"{str(fallback_output)[:200] if fallback_output else 'NONE'}"
                    )

            field_value = self._resolve_structured_field_value(evaluation_context, condition["field"])
            operator = ConditionOperator(condition.get("operator", "=="))
            compare_value = condition.get("value")

            if isinstance(compare_value, str) and ("${" in compare_value or "{{" in compare_value):
                from kait_os_main.core.common.utils.expression_resolver import ExpressionResolver

                run_cache = context.get(PIPELINE_RUN_CACHE, {})
                node_outputs = run_cache.get(NODE_OUTPUTS, {})
                resolver_context = {
                    "current_input": context.get("output"),
                    "user_input": context.get("user_input"),
                    "nodes": node_outputs,
                    PIPELINE_RUN_CACHE: run_cache,
                }
                compare_value = ExpressionResolver.resolve(compare_value, resolver_context)
                logger.info(f"{self._log_prefix()} Resolved compare_value expression: {compare_value}")

            logger.info(
                f"{self._log_prefix()} Field '{condition['field']}' extracted value: "
                f"{field_value} (type: {type(field_value).__name__})"
            )
            logger.info(
                f"{self._log_prefix()} Comparing with operator '{operator.value}' against value: {compare_value}"
            )
            logger.debug(f"{self._log_prefix()} Full context keys: {list(context.keys())}")
            if "output" in evaluation_context:
                logger.debug(
                    f"{self._log_prefix()} evaluation_context['output'] type: "
                    f"{type(evaluation_context['output']).__name__}, "
                    f"value preview: {str(evaluation_context['output'])[:200]}"
                )

            result = await self._compare(field_value, operator, compare_value)
            logger.info(f"{self._log_prefix()} Comparison result: {result}")

            if "and" in condition:
                for sub_cond in condition["and"]:
                    if not await self._evaluate_structured(sub_cond, context):
                        return False
                return result

            if "or" in condition:
                if result:
                    return True
                for sub_cond in condition["or"]:
                    if await self._evaluate_structured(sub_cond, context):
                        return True
                return False

            return result

        if "and" in condition:
            for sub_cond in condition["and"]:
                if not await self._evaluate_structured(sub_cond, context):
                    return False
            return True

        if "or" in condition:
            for sub_cond in condition["or"]:
                if await self._evaluate_structured(sub_cond, context):
                    return True
            return False

        return False

    async def _evaluate_expression(self, expression: str, context: dict[str, Any]) -> bool:
        try:
            local_vars = {
                "output": context.get("output"),
                "status": context.get("status"),
                "step": context.get("step"),
            }

            if " and " in expression:
                parts = expression.split(" and ")
                for p in parts:
                    if not await self._evaluate_simple_expression(p.strip(), local_vars):
                        return False
                return True

            if " or " in expression:
                parts = expression.split(" or ")
                for p in parts:
                    if await self._evaluate_simple_expression(p.strip(), local_vars):
                        return True
                return False

            return await self._evaluate_simple_expression(expression, local_vars)
        except Exception as e:
            logger.debug(f"{self._log_prefix()} Failed to evaluate expression '{expression}': {e}")
            return False

    async def _evaluate_simple_expression(self, expr: str, vars: dict[str, Any]) -> bool:
        pattern = r"(\w+(?:\.\w+)*)\s*(==|!=|>|>=|<|<=|contains|in)\s*(.+)"
        match = _regex_match(pattern, expr.strip())

        if match:
            field, op, value_str = match.groups()
            field_value = self._get_nested_value(vars, field)
            compare_value = self._parse_value(value_str.strip())

            op_map = {
                "==": ConditionOperator.EQUALS,
                "!=": ConditionOperator.NOT_EQUALS,
                ">": ConditionOperator.GREATER,
                ">=": ConditionOperator.GREATER_EQUAL,
                "<": ConditionOperator.LESS,
                "<=": ConditionOperator.LESS_EQUAL,
                "contains": ConditionOperator.CONTAINS,
                "in": ConditionOperator.IN,
            }

            if op in op_map:
                result = await self._compare(field_value, op_map[op], compare_value)
                logger.info(
                    "%s Expression compare: field='%s' operator='%s' field_value=%s compare_value=%s -> %s",
                    self._log_prefix(),
                    field,
                    op,
                    field_value,
                    compare_value,
                    result,
                )
                return result

        return False

    def _resolve_structured_field_value(self, obj: dict[str, Any], path: str) -> Any:
        from kait_os_main.core.common.utils.expression_resolver import ExpressionResolver

        resolver_context = {
            "current_input": obj.get("output"),
            "user_input": obj.get("user_input"),
            "step": obj.get("step"),
            "nodes": obj.get(NODE_OUTPUTS) if isinstance(obj.get(NODE_OUTPUTS), dict) else obj.get("nodes", {}),
            "run_cache": obj.get(PIPELINE_RUN_CACHE, {}),
            "await_outputs": obj.get("await_outputs"),
            "output": obj.get("output"),
        }
        resolver_path = path
        if path == "output":
            resolver_path = "input"
        elif path.startswith("output."):
            resolver_path = f"input.{path[len('output.') :]}"

        resolved = ExpressionResolver.resolve(f"${{{resolver_path}}}", resolver_context)
        if resolved is not None:
            return resolved
        return self._get_nested_value(obj, path)

    def _get_nested_value(self, obj: dict[str, Any], path: str) -> Any:
        keys = path.split(".")
        value: Any = obj

        for key in keys:
            if isinstance(value, str):
                # Strict JSON parsing: Only try if it looks like structure
                stripped = value.strip()
                if (stripped.startswith("{") and stripped.endswith("}")) or (
                    stripped.startswith("[") and stripped.endswith("]")
                ):
                    try:
                        value = json.loads(stripped)
                    except (json.JSONDecodeError, ValueError):
                        pass

            if isinstance(value, dict):
                value = value.get(key)
            elif isinstance(value, list):
                try:
                    index = int(key)
                    value = value[index] if 0 <= index < len(value) else None
                except (ValueError, IndexError):
                    return None
            else:
                return None

        if isinstance(value, str):
            # Strict JSON parsing for final value too
            stripped = value.strip()
            if (stripped.startswith("{") and stripped.endswith("}")) or (
                stripped.startswith("[") and stripped.endswith("]")
            ):
                try:
                    value = json.loads(stripped)
                except (json.JSONDecodeError, ValueError):
                    pass

        return value

    def _parse_value(self, value_str: str) -> Any:
        value_str = value_str.strip()

        if (value_str.startswith('"') and value_str.endswith('"')) or (
            value_str.startswith("'") and value_str.endswith("'")
        ):
            return value_str[1:-1]

        if value_str.lower() == "true":
            return True
        if value_str.lower() == "false":
            return False

        try:
            if "." in value_str:
                return float(value_str)
            return int(value_str)
        except (ValueError, TypeError):
            pass

        if value_str.startswith("[") and value_str.endswith("]"):
            try:
                return json.loads(value_str)
            except (json.JSONDecodeError, TypeError):
                pass

        return value_str

    async def _compare(self, field_value: Any, operator: ConditionOperator, compare_value: Any) -> bool:
        compare_func = self._operator_map.get(operator)
        if not compare_func:
            logger.warning(f"{self._log_prefix()} Unsupported operator: {operator}")
            return False

        try:
            if operator in [ConditionOperator.IS_EMPTY, ConditionOperator.IS_NOT_EMPTY]:
                return compare_func(field_value, None)

            if operator in [ConditionOperator.CONTAINS, ConditionOperator.NOT_CONTAINS]:
                field_value = self._normalize_text_value(field_value)
                compare_value = self._normalize_text_value(compare_value)

            # ReDoS Protection: Run regex matches in a separate thread with timeout
            if operator == ConditionOperator.MATCHES:
                # UCF(list/dict) 출력은 텍스트로 정규화해 조건식을 안정적으로 평가한다.
                field_value = self._normalize_text_value(field_value)
                compare_value = str(compare_value)

                # Simple length check first
                if len(compare_value) > 1000:  # Arbitrary limit for regex pattern
                    logger.warning(f"{self._log_prefix()} Regex pattern too long, blocking execution.")
                    return False

                import asyncio

                loop = asyncio.get_running_loop()

                def _safe_match():
                    return bool(_regex_match(compare_value, field_value))

                try:
                    # 500ms timeout for regex
                    return await asyncio.wait_for(loop.run_in_executor(None, _safe_match), timeout=0.5)
                except TimeoutError:
                    logger.error(f"{self._log_prefix()} Regex execution timed out (ReDoS protection triggered)")
                    return False
                except Exception as e:
                    logger.error(f"{self._log_prefix()} Regex execution failed: {e}")
                    return False

            return compare_func(field_value, compare_value)
        except (TypeError, ValueError) as e:
            logger.debug(f"{self._log_prefix()} Comparison error for operator {operator}: {e}")
            return False
        except Exception as e:
            logger.error(f"{self._log_prefix()} Unexpected comparison error for operator {operator}: {e}")
            return False
