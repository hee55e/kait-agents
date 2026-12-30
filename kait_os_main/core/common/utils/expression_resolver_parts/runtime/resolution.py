from __future__ import annotations

import logging
from typing import Any

from kait_os_main.core.common.enums import EdgeType
from kait_os_main.core.common.content import extract_text
from kait_os_main.core.common.payload_text import coerce_payload_text

from ..core.shared import (
    EXPRESSION_PATTERN,
    MULTIMODAL_MODIFIER,
    normalize_expression_path,
    try_parse_json,
)

logger = logging.getLogger(__name__)

_VARIABLE_MAP = {
    "input": "current_input",
    "user_input": "user_input",
    "step": "step",
}
_MULTIMODAL_SUFFIX = f":{MULTIMODAL_MODIFIER}"


def is_multimodal_expression(expr: str) -> bool:
    """표현식이 :multimodal 모디파이어를 가지는지 확인."""
    if not isinstance(expr, str):
        return False

    match = EXPRESSION_PATTERN.search(expr)
    if not match:
        return False

    inner = (match.group(1) or match.group(2) or "").strip()
    return inner.endswith(_MULTIMODAL_SUFFIX)


def extract_multimodal_expressions(text: str) -> list[str]:
    """텍스트에서 :multimodal 표현식을 추출한다."""
    if not isinstance(text, str):
        return []

    multimodal_exprs: list[str] = []
    for match in EXPRESSION_PATTERN.finditer(text):
        inner = (match.group(1) or match.group(2) or "").strip()
        if inner.endswith(_MULTIMODAL_SUFFIX):
            multimodal_exprs.append(match.group(0))
    return multimodal_exprs


def resolve_multimodal(expr: str, context: dict[str, Any]) -> Any:
    """멀티모달 표현식을 문자열 변환 없이 원본 데이터로 해석한다."""
    if not isinstance(expr, str):
        return expr

    match = EXPRESSION_PATTERN.fullmatch(expr.strip())
    if not match:
        logger.warning("[ExpressionResolver] Invalid multimodal expression format: %s", expr)
        return None

    inner = (match.group(1) or match.group(2) or "").strip()
    if inner.endswith(_MULTIMODAL_SUFFIX):
        inner = inner[: -len(_MULTIMODAL_SUFFIX)].strip()

    return evaluate_expression(inner, context)


def resolve(value: Any, context: dict[str, Any], seen: set[int] | None = None) -> Any:
    """값 내부의 표현식을 실제 값으로 치환한다."""
    if isinstance(value, str):
        return resolve_string(value, context)

    if isinstance(value, (dict, list)):
        return _resolve_container(value, context, seen)

    return value


def _resolve_container(value: dict[str, Any] | list[Any], context: dict[str, Any], seen: set[int] | None) -> Any:
    if seen is None:
        seen = set()

    obj_id = id(value)
    if obj_id in seen:
        logger.warning("[ExpressionResolver] Cycle detected for object %s, returning original.", obj_id)
        return value

    seen.add(obj_id)
    try:
        if isinstance(value, dict):
            return {key: resolve(item, context, seen) for key, item in value.items()}
        return [resolve(item, context, seen) for item in value]
    finally:
        seen.remove(obj_id)


def resolve_string(value: str, context: dict[str, Any]) -> Any:
    """문자열 내 표현식을 해석한다."""
    if _is_single_expression(value):
        expr = _extract_single_expression(value)
        result = evaluate_expression(expr, context)
        logger.debug("[ExpressionResolver] '%s' -> %s", value, type(result).__name__)
        return result

    replaced = EXPRESSION_PATTERN.sub(lambda match: _replace_expression(match, context), value)
    if replaced != value:
        logger.debug("[ExpressionResolver] '%s' -> '%s'", value, replaced)
    return replaced


def _is_single_expression(value: str) -> bool:
    return (
        value.startswith("${")
        and value.endswith("}")
        and value.count("${") == 1
        or value.startswith("{{")
        and value.endswith("}}")
        and value.count("{{") == 1
    )


def _extract_single_expression(value: str) -> str:
    if value.startswith("{{"):
        return value[2:-2].strip()
    return value[2:-1].strip()


def _replace_expression(match: Any, context: dict[str, Any]) -> str:
    expr = (match.group(1) or match.group(2)).strip()
    result = evaluate_expression(expr, context)
    return coerce_payload_text(result, default="")


def evaluate_expression(expr: str, context: dict[str, Any]) -> Any:
    """표현식을 평가해 최종 값을 반환한다."""
    normalized_expr = normalize_expression_path(expr)
    path_expr, default_value = _split_default_value(normalized_expr)

    parts = path_expr.split(".")
    root_key = parts[0]

    value, found = _resolve_root_value(root_key, context)
    if not found:
        logger.debug("[ExpressionResolver] Variable '%s' not found, using default: %s", root_key, default_value)
        return default_value

    value = try_parse_json(value)
    resolved = _resolve_path(value, parts[1:], path_expr, default_value)
    if resolved is None and default_value is not None:
        return default_value
    return resolved


def _split_default_value(expr: str) -> tuple[str, Any]:
    if ":" not in expr:
        return expr, None

    expr_part, default_part = expr.split(":", 1)
    return expr_part, _parse_default_value(default_part.strip())


def _parse_default_value(default_part: str) -> Any:
    if default_part == "[]":
        return []
    if default_part == "{}":
        return {}
    if default_part.isdigit():
        return int(default_part)
    if default_part.replace(".", "", 1).isdigit():
        return float(default_part)

    lowered = default_part.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    if lowered in {"null", "none"}:
        return None

    return try_parse_json(default_part)


def _resolve_root_value(key: str, context: dict[str, Any]) -> tuple[Any, bool]:
    actual_key = _VARIABLE_MAP.get(key, key)
    if actual_key in context:
        return context[actual_key], True

    if key == EdgeType.AWAIT and "await_outputs" in context:
        value = context["await_outputs"]
        logger.debug(
            "[ExpressionResolver] Found await outputs: %s",
            list(value.keys()) if isinstance(value, dict) else value,
        )
        return value, True

    if key == "run_cache" and "run_cache" in context:
        return context["run_cache"], True

    if "nodes" in context and key in context["nodes"]:
        logger.debug("[ExpressionResolver] Found node output: %s", key)
        return context["nodes"][key], True

    return None, False


def _resolve_path(value: Any, parts: list[str], expr: str, default_value: Any) -> Any:
    current = value
    for part in parts:
        if not part:
            logger.warning("[ExpressionResolver] Invalid empty path part in '%s'", expr)
            return default_value

        if current is None:
            return default_value

        if str(part).startswith("__"):
            logger.warning("[ExpressionResolver] Security blocked: field '%s' access", part)
            return default_value

        if isinstance(current, dict):
            if part in current:
                current = current.get(part)
                continue

            # Backward compatibility: structured output now uses content as SSOT.
            # `${node.output.text}` should still resolve from content-derived text.
            if part == "text" and "content" in current:
                current = extract_text(current.get("content"))
                continue

            current = None
            continue

        if isinstance(current, list) and part.isdigit():
            index = int(part)
            current = current[index] if 0 <= index < len(current) else None
            continue

        if hasattr(current, part):
            current = getattr(current, part)
            continue

        logger.debug(
            "[ExpressionResolver] Field '%s' not found in %s, using default: %s",
            part,
            type(current).__name__,
            default_value,
        )
        return default_value

    return current


def has_expression(value: Any) -> bool:
    """값에 표현식이 포함되어 있는지 확인한다."""
    if isinstance(value, str):
        return bool(EXPRESSION_PATTERN.search(value))
    if isinstance(value, dict):
        return any(has_expression(item) for item in value.values())
    if isinstance(value, list):
        return any(has_expression(item) for item in value)
    return False
