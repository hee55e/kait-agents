"""Filesystem reading: code-intelligence handlers."""

from __future__ import annotations

import ast
from typing import Any

from kait_os_main.core.filesystem import FileService

from ..contracts import filesystem_public_handler


def _visit_python_node(node, outline: list, prefix: str = "") -> None:
    name = node.name
    kind = "class" if isinstance(node, ast.ClassDef) else "function"
    line = node.lineno
    signature = f"{prefix}{name}"
    if kind != "class":
        signature += "(...)"

    outline.append({"name": signature, "type": kind, "line": line, "end_line": getattr(node, "end_lineno", line)})
    if isinstance(node, ast.ClassDef):
        for child in node.body:
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                _visit_python_node(child, outline, prefix=f"{name}.")


def parse_python_outline(content: str) -> list[dict[str, Any]]:
    outline = []
    try:
        tree = ast.parse(content)
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                _visit_python_node(node, outline)
    except Exception:
        pass
    return outline


@filesystem_public_handler()
async def view_file_outline(params: dict[str, Any], context: dict[str, Any] = None) -> dict[str, Any]:
    """View structure of a code file (Functions, Classes). Python only."""
    file_service = FileService.from_context(context)
    fs = file_service.fs
    path = params.get("path")

    if not path:
        return {"error": "Path is required"}

    try:
        path = await file_service.resolve_path(path)
        if not await fs.exists(path):
            return {"error": f"File not found: {path}"}

        content = await fs.read_text(path, encoding="utf-8")
        ext = path.suffix.lower()
        if ext != ".py":
            return {
                "path": str(path),
                "message": f"Outline view not yet supported for {ext} files (Python only)",
                "outline": [],
            }

        items = parse_python_outline(content)
        return {
            "path": str(path),
            "language": ext,
            "outline": items,
            "total_items": len(items),
            "message": f"Found {len(items)} outline items",
        }
    except Exception as e:
        return {"error": str(e)}


def _find_python_item(tree: ast.AST, item_name: str):
    target_node = None
    current_scope = tree.body
    for part in item_name.split("."):
        match = None
        for node in current_scope:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == part:
                match = node
                break
        if not match:
            return None
        target_node = match
        current_scope = getattr(match, "body", [])
    return target_node


@filesystem_public_handler()
async def view_code_item(params: dict[str, Any], context: dict[str, Any] = None) -> dict[str, Any]:
    """View source code of a specific item (Class.method or Function). Python only."""
    file_service = FileService.from_context(context)
    fs = file_service.fs
    path = params.get("path")
    item_name = params.get("item_name")

    if not path or not item_name:
        return {"error": "Path and item_name are required"}

    try:
        path = await file_service.resolve_path(path)
        if not await fs.exists(path):
            return {"error": f"File not found: {path}"}
        if path.suffix.lower() != ".py":
            return {"error": "view_code_item currently only supports Python files"}

        content = await fs.read_text(path, encoding="utf-8")
        try:
            tree = ast.parse(content)
        except SyntaxError:
            return {"error": "Syntax error in file, cannot parse code item"}

        target_node = _find_python_item(tree, str(item_name))
        if not target_node:
            return {"error": f"Item '{item_name}' not found in {path.name}"}

        segment = ast.get_source_segment(content, target_node)
        return {
            "path": str(path),
            "item_name": item_name,
            "content": segment,
            "line": target_node.lineno,
            "type": type(target_node).__name__,
        }
    except Exception as e:
        return {"error": str(e)}


__all__ = [
    "view_code_item",
    "view_file_outline",
]
