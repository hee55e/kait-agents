"""
Repository Map Generator - Symbol Extraction & Structural Summary.

This module implements the "PageRank Repo Map" pattern from Aider and Claude Code.
It extracts class/function signatures from a codebase to create a "Logical Blueprint"
that gives AI agents a bird's-eye view without consuming massive token budgets.

Features:
- AST-based symbol extraction (Python)
- Signature-only output (bodies elided)
- Importance ranking based on import/usage frequency
- Token-efficient output format

Reference: Aider's repomap, RepoMapper project
"""

import ast
import asyncio
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from kait_os_main.core.common.sensitive_file_source import private_recovery_path
from kait_os_main.core.filesystem import FileService

from .contracts import filesystem_public_handler

logger = logging.getLogger(__name__)


@dataclass
class Symbol:
    """Represents a code symbol (class, function, method)."""

    name: str
    kind: str  # "class", "function", "method", "async_function", "async_method"
    signature: str
    line_start: int
    line_end: int
    docstring: str | None = None
    children: list["Symbol"] = field(default_factory=list)
    references: int = 0  # How many times this symbol is referenced


@dataclass
class FileSymbols:
    """Symbols extracted from a single file."""

    path: str
    relative_path: str
    symbols: list[Symbol]
    imports: list[str]  # What this file imports
    errors: str | None = None


# ============================================================================
# AST-Based Symbol Extraction (Python)
# ============================================================================


class PythonSymbolExtractor(ast.NodeVisitor):
    """Extract symbols from Python AST."""

    def __init__(self, source_lines: list[str]):
        self.source_lines = source_lines
        self.symbols: list[Symbol] = []
        self.imports: list[str] = []
        self._class_stack: list[Symbol] = []

    def get_signature(self, node: ast.FunctionDef) -> str:
        """Extract function signature as string."""
        args = []

        # Regular args
        for arg in node.args.args:
            arg_str = arg.arg
            if arg.annotation:
                arg_str += f": {ast.unparse(arg.annotation)}"
            args.append(arg_str)

        # *args
        if node.args.vararg:
            arg_str = f"*{node.args.vararg.arg}"
            if node.args.vararg.annotation:
                arg_str += f": {ast.unparse(node.args.vararg.annotation)}"
            args.append(arg_str)

        # **kwargs
        if node.args.kwarg:
            arg_str = f"**{node.args.kwarg.arg}"
            if node.args.kwarg.annotation:
                arg_str += f": {ast.unparse(node.args.kwarg.annotation)}"
            args.append(arg_str)

        sig = f"({', '.join(args)})"

        # Return type
        if node.returns:
            sig += f" -> {ast.unparse(node.returns)}"

        return sig

    def get_docstring(self, node) -> str | None:
        """Extract first line of docstring."""
        docstring = ast.get_docstring(node)
        if docstring:
            first_line = docstring.split("\n")[0].strip()
            if len(first_line) > 80:
                first_line = first_line[:77] + "..."
            return first_line
        return None

    def visit_Import(self, node: ast.Import):
        for alias in node.names:
            self.imports.append(alias.name)
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom):
        module = node.module or ""
        for alias in node.names:
            self.imports.append(f"{module}.{alias.name}")
        self.generic_visit(node)

    def visit_ClassDef(self, node: ast.ClassDef):
        # Build class signature with bases
        bases = [ast.unparse(b) for b in node.bases]
        base_str = f"({', '.join(bases)})" if bases else ""

        symbol = Symbol(
            name=node.name,
            kind="class",
            signature=f"class {node.name}{base_str}:",
            line_start=node.lineno,
            line_end=node.end_lineno or node.lineno,
            docstring=self.get_docstring(node),
            children=[],
        )

        # Process class body for methods
        self._class_stack.append(symbol)
        self.generic_visit(node)
        self._class_stack.pop()

        if self._class_stack:
            self._class_stack[-1].children.append(symbol)
        else:
            self.symbols.append(symbol)

    def visit_FunctionDef(self, node: ast.FunctionDef):
        self._process_function(node, is_async=False)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef):
        self._process_function(node, is_async=True)

    def _process_function(self, node, is_async: bool):
        sig = self.get_signature(node)
        prefix = "async def" if is_async else "def"

        if self._class_stack:
            kind = "async_method" if is_async else "method"
        else:
            kind = "async_function" if is_async else "function"

        symbol = Symbol(
            name=node.name,
            kind=kind,
            signature=f"{prefix} {node.name}{sig}:",
            line_start=node.lineno,
            line_end=node.end_lineno or node.lineno,
            docstring=self.get_docstring(node),
        )

        if self._class_stack:
            self._class_stack[-1].children.append(symbol)
        else:
            self.symbols.append(symbol)


def extract_python_symbols(file_path: str, relative_path: str) -> FileSymbols:
    """Extract symbols from a Python file."""
    try:
        with open(file_path, encoding="utf-8", errors="ignore") as f:
            source = f.read()
            lines = source.splitlines()

        tree = ast.parse(source, filename=file_path)
        extractor = PythonSymbolExtractor(lines)
        extractor.visit(tree)

        return FileSymbols(
            path=file_path,
            relative_path=relative_path,
            symbols=extractor.symbols,
            imports=extractor.imports,
        )
    except SyntaxError as e:
        return FileSymbols(
            path=file_path,
            relative_path=relative_path,
            symbols=[],
            imports=[],
            errors=f"SyntaxError: {e.msg} at line {e.lineno}",
        )
    except Exception as e:
        return FileSymbols(
            path=file_path,
            relative_path=relative_path,
            symbols=[],
            imports=[],
            errors=str(e),
        )


# ============================================================================
# Repo Map Generator
# ============================================================================


def generate_repo_map(
    directory: str,
    extensions: list[str] | None = None,
    max_depth: int = 10,
    include_docstrings: bool = True,
    include_methods: bool = True,
    exclude_patterns: list[str] | None = None,
) -> dict[str, Any]:
    """
    Generate a repository map (structural summary) for a directory.

    Args:
        directory: Root directory to scan
        extensions: File extensions to include (default: [".py"])
        max_depth: Maximum directory depth
        include_docstrings: Include first-line docstrings
        include_methods: Include class methods (vs just classes)
        exclude_patterns: Directory names to exclude

    Returns:
        {
            "root": str,
            "total_files": int,
            "total_symbols": int,
            "files": [FileSymbols, ...],
            "map_text": str,  # Human/AI readable text format
        }
    """
    extensions = extensions or [".py"]
    exclude_patterns = exclude_patterns or [
        "__pycache__",
        ".git",
        ".venv",
        "venv",
        "node_modules",
        ".pytest_cache",
        "__pypackages__",
        ".mypy_cache",
        "dist",
        "build",
    ]

    root_path = Path(directory).resolve()
    files: list[FileSymbols] = []

    if private_recovery_path(directory) or private_recovery_path(root_path):
        raise PermissionError('Private file recovery storage is not a workspace resource')
    for root, dirs, filenames in os.walk(directory):
        dirs[:] = [d for d in dirs if d not in exclude_patterns and not private_recovery_path(d)]

        # Check depth
        rel_root = os.path.relpath(root, directory)
        depth = 0 if rel_root == "." else rel_root.count(os.sep) + 1
        if depth > max_depth:
            continue

        for filename in filenames:
            if not private_recovery_path(filename) and any(filename.endswith(ext) for ext in extensions):
                file_path = os.path.join(root, filename)
                relative_path = os.path.relpath(file_path, directory)

                # Extract based on extension
                if filename.endswith(".py"):
                    # Skip huge files to avoid AST parsing MemoryErrors
                    try:
                        if os.path.getsize(file_path) > 1 * 1024 * 1024:
                            continue
                    except Exception:
                        continue
                    file_symbols = extract_python_symbols(file_path, relative_path)
                    files.append(file_symbols)

    # Generate text map
    map_text = _format_map_text(files, include_docstrings, include_methods)

    # Count symbols
    total_symbols = sum(len(f.symbols) + sum(len(s.children) for s in f.symbols) for f in files)

    return {
        "root": str(root_path),
        "total_files": len(files),
        "total_symbols": total_symbols,
        "files": files,
        "map_text": map_text,
    }


def _format_map_text(
    files: list[FileSymbols],
    include_docstrings: bool,
    include_methods: bool,
) -> str:
    """Format the repo map as readable text."""
    lines = []

    for file in sorted(files, key=lambda f: f.relative_path):
        if not file.symbols and not file.errors:
            continue

        lines.append(f"\n# {file.relative_path}")

        if file.errors:
            lines.append(f"# ⚠️ {file.errors}")
            continue

        for symbol in file.symbols:
            _format_symbol(
                lines, symbol, indent=0, include_docstrings=include_docstrings, include_methods=include_methods
            )

    return "\n".join(lines)


def _format_symbol(
    lines: list[str],
    symbol: Symbol,
    indent: int,
    include_docstrings: bool,
    include_methods: bool,
):
    """Format a single symbol and its children."""
    prefix = "    " * indent

    lines.append(f"{prefix}{symbol.signature}")

    if include_docstrings and symbol.docstring:
        lines.append(f'{prefix}    """{symbol.docstring}"""')

    if symbol.kind == "class":
        if include_methods and symbol.children:
            for child in symbol.children:
                if child.kind in ("method", "async_method"):
                    _format_symbol(lines, child, indent + 1, include_docstrings, include_methods=False)
        else:
            lines.append(f"{prefix}    ...")


# ============================================================================
# Tool Handler Entry Point
# ============================================================================


@filesystem_public_handler(
    allowed_params=(
        "path",
        "directory",
        "extensions",
        "max_depth",
        "include_docstrings",
        "include_methods",
        "exclude_patterns",
        "max_output_chars",
    ),
)
async def generate_repomap_tool(params: dict[str, Any], context: dict[str, Any] | None = None) -> dict[str, Any]:
    """
    UTCP Tool: Generate a repository map.
    """
    # Normalize input: prioritize path, fallback to directory, then default to current
    target_dir = params.get("path") or params.get("directory") or "."

    extensions = params.get("extensions", [".py"])
    max_depth = params.get("max_depth", 10)
    include_docstrings = params.get("include_docstrings", True)
    include_methods = params.get("include_methods", True)
    exclude_patterns = params.get("exclude_patterns")

    file_service = FileService.from_context(context)

    try:
        resolved_dir = await file_service.resolve_path(target_dir)
        if not await file_service.exists(resolved_dir):
            return {"error": f"Directory not found: {resolved_dir}", "error_code": "FS_NOT_FOUND"}
        if not await file_service.is_dir(resolved_dir):
            return {"error": f"Path is not a directory: {resolved_dir}", "error_code": "FS_NOT_DIR"}
    except PermissionError as e:
        return {"error": str(e), "error_code": "FS_PERMISSION_DENIED"}
    except Exception as e:
        return {"error": f"Failed to resolve path: {e}", "error_code": "FS_INVALID_PATH"}

    result = await asyncio.to_thread(
        generate_repo_map,
        directory=str(resolved_dir),
        extensions=extensions,
        max_depth=max_depth,
        include_docstrings=include_docstrings,
        include_methods=include_methods,
        exclude_patterns=exclude_patterns,
    )

    return {
        "root": result["root"],
        "total_files": result["total_files"],
        "total_symbols": result["total_symbols"],
        "map": result["map_text"],
    }


# ============================================================================
# CLI Usage (for testing)
# ============================================================================

if __name__ == "__main__":
    import sys

    target = sys.argv[1] if len(sys.argv) > 1 else "."

    result = generate_repo_map(target, max_depth=3)
    print(f"# Repository Map: {result['root']}")
    print(f"# Files: {result['total_files']}, Symbols: {result['total_symbols']}")
    print(result["map_text"])
