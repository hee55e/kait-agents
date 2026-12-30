from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from ..contracts.models import BulkValidationResult, ExpressionValidationResult
from ..core.shared import EXPRESSION_PATTERN, normalize_expression_path

_BASE_VARIABLES = {"input", "user_input", "step", "run_cache"}
_INVALID_PATH_PATTERN = re.compile(r"\$\{[^}]*\.\s*\}|\$\{[^}]*\.\.|\{\{[^}]*\.\s*\}\}|\{\{[^}]*\.\.")


@dataclass(frozen=True)
class _ValidationSchema:
    available_variables: set[str]
    available_nodes: set[str]
    available_fields: dict[str, Any]


def validate_expression(expr: str, context_schema: dict[str, Any] | None = None) -> ExpressionValidationResult:
    """표현식의 유효성을 Dry-Run으로 검증한다."""
    result = ExpressionValidationResult(
        is_valid=True,
        expression=expr,
        errors=[],
        warnings=[],
        referenced_variables=set(),
        referenced_nodes=set(),
    )
    if not expr or not isinstance(expr, str):
        return result

    if not _validate_syntax(expr, result):
        return result

    schema = _build_validation_schema(context_schema)
    for expr_content in _iter_expression_contents(expr):
        _validate_expression_content(expr_content, schema, result)

    return result


def _validate_syntax(expr: str, result: ExpressionValidationResult) -> bool:
    if "${}" in expr or "{{}}" in expr:
        result.errors.append("빈 표현식은 허용되지 않습니다: ${} 또는 {{}}")
        result.is_valid = False
        return False

    if not _validate_dollar_braces(expr, result):
        return False

    if not _validate_double_braces(expr, result):
        return False

    if _INVALID_PATH_PATTERN.search(expr):
        result.errors.append("잘못된 경로 형식: 빈 필드 이름이나 연속된 점(.)은 허용되지 않습니다")
        result.is_valid = False
        return False

    return True


def _validate_dollar_braces(expr: str, result: ExpressionValidationResult) -> bool:
    open_dollar = expr.count("${")
    if open_dollar <= 0:
        return True

    remaining = expr
    for _ in range(open_dollar):
        start = remaining.find("${")
        if start == -1:
            break
        end = remaining.find("}", start + 2)
        if end == -1:
            snippet = remaining[start + 2 :][:20]
            result.errors.append(f"닫히지 않은 표현식: '${{{snippet}...' - '}}' 가 필요합니다")
            result.is_valid = False
            return False
        remaining = remaining[end + 1 :]
    return True


def _validate_double_braces(expr: str, result: ExpressionValidationResult) -> bool:
    open_double = expr.count("{{")
    close_double = expr.count("}}")
    if open_double > 0 and open_double != close_double:
        result.errors.append(f"불균형한 '{{{{' 및 '}}}}' 개수: open={open_double}, close={close_double}")
        result.is_valid = False
        return False
    return True


def _build_validation_schema(context_schema: dict[str, Any] | None) -> _ValidationSchema:
    schema = context_schema or {}
    variables = set(schema.get("available_variables", list(_BASE_VARIABLES)))
    nodes = set(schema.get("available_nodes", []))
    fields = schema.get("available_fields", {})
    return _ValidationSchema(available_variables=variables, available_nodes=nodes, available_fields=fields)


def _iter_expression_contents(expr: str):
    for match in EXPRESSION_PATTERN.findall(expr):
        expr_content = (match[0] or match[1]).strip()
        if not expr_content:
            continue

        normalized = normalize_expression_path(expr_content)
        if ":" in normalized:
            normalized = normalized.rsplit(":", 1)[0].strip()

        yield normalized


def _validate_expression_content(
    expr_content: str,
    schema: _ValidationSchema,
    result: ExpressionValidationResult,
) -> None:
    parts = expr_content.split(".")
    root_var = parts[0]

    if root_var in _BASE_VARIABLES:
        result.referenced_variables.add(root_var)
        _validate_known_field(parts, root_var, schema, result)
        return

    if root_var == "nodes":
        _validate_nodes_expression(parts, schema, result)
        return

    if root_var == "env":
        _validate_env_expression(parts, expr_content, result)
        return

    if schema.available_nodes and root_var in schema.available_nodes:
        result.referenced_nodes.add(root_var)
        return

    _validate_unknown_root(root_var, schema, result)


def _validate_known_field(
    parts: list[str],
    root_var: str,
    schema: _ValidationSchema,
    result: ExpressionValidationResult,
) -> None:
    if len(parts) <= 1 or root_var not in schema.available_fields:
        return

    field_name = parts[1]
    valid_fields = schema.available_fields[root_var]
    if valid_fields and field_name not in valid_fields:
        result.warnings.append(
            f"필드 '{field_name}'가 '{root_var}'의 알려진 필드 목록에 없습니다. "
            f"사용 가능: {valid_fields}"
        )


def _validate_nodes_expression(parts: list[str], schema: _ValidationSchema, result: ExpressionValidationResult) -> None:
    if len(parts) <= 1:
        result.errors.append("'nodes' 표현식에는 노드 ID가 필요합니다. 예: ${nodes.node_id}")
        result.is_valid = False
        return

    node_ref = parts[1]
    result.referenced_nodes.add(node_ref)

    if schema.available_nodes and node_ref not in schema.available_nodes:
        result.errors.append(f"노드 '{node_ref}'를 찾을 수 없습니다. 사용 가능한 노드: {list(schema.available_nodes)}")
        result.is_valid = False


def _validate_env_expression(parts: list[str], expr_content: str, result: ExpressionValidationResult) -> None:
    if len(parts) <= 1:
        result.errors.append("'env' 표현식에는 변수 이름이 필요합니다. 예: ${env.API_KEY}")
        result.is_valid = False
        return

    result.warnings.append(f"환경 변수 '${{{expr_content}}}'는 런타임에 확인됩니다.")


def _validate_unknown_root(root_var: str, schema: _ValidationSchema, result: ExpressionValidationResult) -> None:
    if schema.available_nodes:
        available = list(schema.available_variables | schema.available_nodes)
        result.errors.append(f"알 수 없는 변수 또는 노드: '{root_var}'. 사용 가능: {available}")
        result.is_valid = False
        return

    result.warnings.append(f"변수 '{root_var}'의 존재 여부를 확인할 수 없습니다. 런타임에 검증됩니다.")


def validate_config(config: Any, context_schema: dict[str, Any] | None = None) -> BulkValidationResult:
    """config 객체의 모든 표현식을 일괄 검증한다."""
    bulk_result = BulkValidationResult(all_valid=True)
    _extract_and_validate(config, context_schema, bulk_result)
    return bulk_result


def _extract_and_validate(
    value: Any,
    context_schema: dict[str, Any] | None,
    bulk_result: BulkValidationResult,
    path: str = "",
) -> None:
    if isinstance(value, str):
        if EXPRESSION_PATTERN.search(value):
            expr_result = validate_expression(value, context_schema)
            expr_result.expression = f"{path}: {value}" if path else value
            bulk_result.add_result(expr_result)
        return

    if isinstance(value, dict):
        for key, item in value.items():
            next_path = f"{path}.{key}" if path else key
            _extract_and_validate(item, context_schema, bulk_result, next_path)
        return

    if isinstance(value, list):
        for index, item in enumerate(value):
            next_path = f"{path}[{index}]"
            _extract_and_validate(item, context_schema, bulk_result, next_path)


def create_context_schema_from_graph(pipeline_graph: dict[str, Any], current_node_id: str) -> dict[str, Any]:
    """그래프에서 현재 노드 기준 컨텍스트 스키마를 생성한다."""
    nodes = pipeline_graph.get("nodes", {})
    available_nodes = [node_id for node_id in nodes if node_id != current_node_id]

    return {
        "available_variables": ["input", "user_input", "step", "run_cache"],
        "available_nodes": available_nodes,
        "available_fields": {},
    }
