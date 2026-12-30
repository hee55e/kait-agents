from __future__ import annotations

import ast
import math
import operator
from dataclasses import dataclass
from typing import Any

from kait_os_main.core.common.network_url_safety import validate_public_http_url


@dataclass(frozen=True, slots=True)
class UrlSafetyResult:
    ok: bool
    url: str
    error_code: str | None = None
    error: str | None = None
    detail: dict[str, Any] | None = None


async def validate_world_url(url: str) -> UrlSafetyResult:
    result = await validate_public_http_url(url)
    return UrlSafetyResult(
        result.ok,
        result.url,
        result.error_code,
        result.error,
        result.detail,
    )


_ALLOWED_BINARY_OPERATORS: dict[type[ast.operator], Any] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_ALLOWED_UNARY_OPERATORS: dict[type[ast.unaryop], Any] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}
_ALLOWED_FUNCTIONS = {
    name: getattr(math, name)
    for name in (
        "acos",
        "asin",
        "atan",
        "atan2",
        "ceil",
        "cos",
        "degrees",
        "exp",
        "fabs",
        "floor",
        "fmod",
        "hypot",
        "log",
        "log10",
        "log2",
        "pow",
        "radians",
        "sin",
        "sqrt",
        "tan",
        "trunc",
    )
}
_ALLOWED_CONSTANTS = {"pi": math.pi, "e": math.e, "tau": math.tau}


class SafeCalculationError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


def evaluate_safe_expression(expression: str) -> int | float:
    source = str(expression or "").strip()
    if not source:
        raise SafeCalculationError("missing_expression", "expression is required")
    try:
        parsed = ast.parse(source, mode="eval")
    except SyntaxError as exc:
        raise SafeCalculationError("invalid_expression", "expression syntax is invalid") from exc
    return _eval_node(parsed.body)


def _eval_node(node: ast.AST) -> int | float:
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise SafeCalculationError("unsupported_literal", "calculator only supports numeric literals")
        return node.value
    if isinstance(node, ast.BinOp):
        op = _ALLOWED_BINARY_OPERATORS.get(type(node.op))
        if op is None:
            raise SafeCalculationError("unsupported_operator", "calculator operator is not allowed")
        left = _eval_node(node.left)
        right = _eval_node(node.right)
        return op(left, right)
    if isinstance(node, ast.UnaryOp):
        op = _ALLOWED_UNARY_OPERATORS.get(type(node.op))
        if op is None:
            raise SafeCalculationError("unsupported_operator", "calculator unary operator is not allowed")
        return op(_eval_node(node.operand))
    if isinstance(node, ast.Name):
        if node.id in _ALLOWED_CONSTANTS:
            return _ALLOWED_CONSTANTS[node.id]
        raise SafeCalculationError("unsupported_name", f"calculator name is not allowed: {node.id}")
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name):
            raise SafeCalculationError("unsupported_call", "calculator only supports allowlisted math function calls")
        func = _ALLOWED_FUNCTIONS.get(node.func.id)
        if func is None:
            raise SafeCalculationError("unsupported_call", f"calculator function is not allowed: {node.func.id}")
        if node.keywords:
            raise SafeCalculationError("unsupported_call", "calculator keyword arguments are not allowed")
        return func(*(_eval_node(arg) for arg in node.args))
    raise SafeCalculationError("unsafe_expression", f"calculator expression node is not allowed: {type(node).__name__}")
