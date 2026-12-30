"""Decorator-style native tool spec compiler (decorator -> UTCP-ready native code)."""

from __future__ import annotations

import ast
import copy
from typing import Any

from .apply_contract import normalize_provider_type

_SUPPORTED_DECORATOR_NAMES = {"tool", "utcp_tool", "kait_tool"}
_DEFAULT_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"result": {"type": "object"}},
}


def _safe_literal(node: ast.AST | None) -> Any:
    if node is None:
        return None
    try:
        return ast.literal_eval(node)
    except Exception:
        return None


def _decorator_name(node: ast.AST) -> str:
    target = node.func if isinstance(node, ast.Call) else node
    if isinstance(target, ast.Name):
        return target.id
    if isinstance(target, ast.Attribute):
        return target.attr
    return ""


def _find_decorated_function(tree: ast.AST) -> tuple[ast.FunctionDef | None, ast.Call | None]:
    for node in getattr(tree, "body", []):
        if not isinstance(node, ast.FunctionDef):
            continue
        for decorator in node.decorator_list:
            name = _decorator_name(decorator)
            if name in _SUPPORTED_DECORATOR_NAMES:
                return node, decorator if isinstance(decorator, ast.Call) else None
    return None, None


def _annotation_to_schema(annotation: ast.AST | None) -> dict[str, Any]:
    if annotation is None:
        return {"type": "string"}

    if isinstance(annotation, ast.Name):
        mapping = {
            "str": {"type": "string"},
            "int": {"type": "integer"},
            "float": {"type": "number"},
            "bool": {"type": "boolean"},
            "dict": {"type": "object"},
            "list": {"type": "array", "items": {"type": "string"}},
            "tuple": {"type": "array", "items": {"type": "string"}},
            "set": {"type": "array", "items": {"type": "string"}},
            "Any": {"type": "object"},
        }
        return mapping.get(annotation.id, {"type": "string"})

    if isinstance(annotation, ast.Subscript):
        base_name = ""
        if isinstance(annotation.value, ast.Name):
            base_name = annotation.value.id
        elif isinstance(annotation.value, ast.Attribute):
            base_name = annotation.value.attr

        base_name = str(base_name).lower()
        if base_name in {"list", "tuple", "set"}:
            inner = annotation.slice
            item_schema = _annotation_to_schema(inner if isinstance(inner, ast.AST) else None)
            return {"type": "array", "items": item_schema}
        if base_name == "dict":
            return {"type": "object"}
        if base_name in {"optional"}:
            inner = annotation.slice
            inner_schema = _annotation_to_schema(inner if isinstance(inner, ast.AST) else None)
            inner_type = inner_schema.get("type")
            if isinstance(inner_type, str):
                return {"type": [inner_type, "null"]}
            return {"type": ["string", "null"]}
        if base_name in {"union"}:
            # Best-effort fallback for Union[T, None]
            return {"type": "string"}

    if isinstance(annotation, ast.Constant) and isinstance(annotation.value, str):
        return {"type": "string"}

    return {"type": "string"}


def _build_inputs_schema(func: ast.FunctionDef) -> dict[str, Any]:
    if func.args.vararg is not None or func.args.kwarg is not None:
        raise ValueError("decorated tool function cannot use *args/**kwargs")

    arg_nodes = list(func.args.args)
    defaults = [None] * (len(arg_nodes) - len(func.args.defaults)) + list(func.args.defaults)
    properties: dict[str, Any] = {}
    required: list[str] = []

    for arg_node, default_node in zip(arg_nodes, defaults):
        arg_name = str(arg_node.arg)
        if arg_name == "self":
            continue
        properties[arg_name] = _annotation_to_schema(arg_node.annotation)
        if default_node is None:
            required.append(arg_name)

    return {
        "type": "object",
        "properties": properties,
        "required": required,
    }


def _build_outputs_schema(func: ast.FunctionDef) -> dict[str, Any]:
    return_schema = _annotation_to_schema(func.returns)
    return {
        "type": "object",
        "properties": {
            "result": return_schema,
        },
    }


def _extract_decorator_kwargs(decorator_call: ast.Call | None) -> dict[str, Any]:
    if decorator_call is None:
        return {}
    data: dict[str, Any] = {}
    for kw in decorator_call.keywords:
        if kw.arg is None:
            continue
        data[kw.arg] = _safe_literal(kw.value)
    return data


def _build_execute_wrapper(func: ast.FunctionDef) -> str:
    arg_nodes = list(func.args.args)
    defaults = [None] * (len(arg_nodes) - len(func.args.defaults)) + list(func.args.defaults)
    lines = [
        "def execute(params):",
        "    params = params or {}",
    ]
    call_args: list[str] = []
    for arg_node, default_node in zip(arg_nodes, defaults):
        arg_name = str(arg_node.arg)
        if arg_name == "self":
            continue
        if default_node is None:
            lines.append(f"    if '{arg_name}' not in params:")
            lines.append(f"        raise ValueError('missing required param: {arg_name}')")
            lines.append(f"    {arg_name} = params.get('{arg_name}')")
        else:
            default_val = _safe_literal(default_node)
            lines.append(f"    {arg_name} = params.get('{arg_name}', {repr(default_val)})")
        call_args.append(f"{arg_name}={arg_name}")

    lines.append(f"    return {func.name}({', '.join(call_args)})")
    return "\n".join(lines) + "\n"


def extract_tool_decorator_spec(python_code: str) -> dict[str, Any] | None:
    code = str(python_code or "")
    if not code.strip():
        return None

    try:
        tree = ast.parse(code)
    except Exception:
        return None

    func, decorator_call = _find_decorated_function(tree)
    if func is None:
        return None

    kwargs = _extract_decorator_kwargs(decorator_call)
    decorator_name = kwargs.get("name")
    decorator_description = kwargs.get("description")
    decorator_provider_type = normalize_provider_type(kwargs.get("provider_type")) or "native"
    env_keys = kwargs.get("env_keys") if isinstance(kwargs.get("env_keys"), list) else []

    inferred_inputs_schema = _build_inputs_schema(func)
    inferred_outputs_schema = _build_outputs_schema(func)
    inputs_schema = kwargs.get("inputs_schema") if isinstance(kwargs.get("inputs_schema"), dict) else inferred_inputs_schema
    outputs_schema = kwargs.get("outputs_schema") if isinstance(kwargs.get("outputs_schema"), dict) else inferred_outputs_schema

    cloned = copy.deepcopy(func)
    cloned.decorator_list = []
    function_source = ast.unparse(cloned).strip() + "\n"
    execute_source = _build_execute_wrapper(func)

    description = str(decorator_description or ast.get_docstring(func) or f"{func.name} tool").strip()
    return {
        "tool_name": str(decorator_name or func.name).strip(),
        "description": description,
        "provider_type": decorator_provider_type or "native",
        "inputs_schema": inputs_schema,
        "outputs_schema": outputs_schema or _DEFAULT_OUTPUT_SCHEMA,
        "env_keys": [str(item).strip().upper() for item in env_keys if str(item).strip()],
        "function_name": func.name,
        "compiled_python_code": f"{function_source}\n{execute_source}",
        "is_decorated": True,
    }


__all__ = ["extract_tool_decorator_spec"]
