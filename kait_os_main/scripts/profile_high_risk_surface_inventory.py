#!/usr/bin/env python3
"""Report-only inventory for high-risk architecture surfaces.

This script intentionally does not fail on existing debt.  It produces a stable
JSON-compatible inventory that can be used by tests, CI dashboards, or humans to
track file/function size, debt markers, duplicate chunks, and top-level import
coupling without creating a hard gate over legacy debt.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_EXCLUDED_DIRS = {
    ".git",
    ".pytest_cache",
    ".ruff_cache",
    "__pycache__",
    "chroma_data",
    "files",
    "mcp_state",
    "recordings",
    "storage",
    "user_data",
    "vendor",
    "venv",
}
RUNTIME_OR_GENERATED_SURFACES = {
    "chroma_data",
    "files",
    "mcp_state",
    "recordings",
    "storage",
    "user_data",
    "vendor",
    "venv",
}
MARKER_PATTERNS: dict[str, str] = {
    "todo_fixme_hack": r"\b(TODO|FIXME|HACK|XXX)\b",
    "legacy_deprecated_compat": r"\b(legacy|deprecated|backward.?compat|compatibility|compat)\b",
    "fallback": r"\bfallback\b",
    "broad_exception": r"except\s+(Exception|BaseException)?\s*:",
    "pass_or_not_implemented": r"(NotImplementedError|^\s*pass\s*(#.*)?$)",
    "tool_logs": r"\btool_logs\b",
}


def _to_posix(path: Path) -> str:
    return path.as_posix()


def _relative(root: Path, path: Path) -> str:
    try:
        return _to_posix(path.relative_to(root))
    except ValueError:
        return _to_posix(path)


def _is_excluded(path: Path, *, root: Path, include_tests: bool, excluded_dirs: set[str]) -> bool:
    try:
        parts = path.relative_to(root).parts
    except ValueError:
        parts = path.parts
    if any(part in excluded_dirs for part in parts):
        return True
    if not include_tests and parts and parts[0] in {"tests", "alembic"}:
        return True
    return False


def iter_python_files(
    root: Path = PROJECT_ROOT,
    *,
    include_tests: bool = False,
    excluded_dirs: Iterable[str] = DEFAULT_EXCLUDED_DIRS,
) -> list[Path]:
    root = Path(root)
    excluded = set(excluded_dirs)
    return sorted(
        path
        for path in root.rglob("*.py")
        if path.is_file() and not _is_excluded(path, root=root, include_tests=include_tests, excluded_dirs=excluded)
    )


def _line_record(root: Path, path: Path, text: str) -> dict[str, Any]:
    lines = text.splitlines()
    code_lines = sum(1 for line in lines if line.strip() and not line.lstrip().startswith("#"))
    return {
        "path": _relative(root, path),
        "lines": len(lines),
        "code_lines": code_lines,
        "bytes": path.stat().st_size,
    }


def _ast_size_records(root: Path, path: Path, text: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return [], []
    functions: list[dict[str, Any]] = []
    classes: list[dict[str, Any]] = []
    rel = _relative(root, path)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            end_lineno = getattr(node, "end_lineno", node.lineno)
            functions.append(
                {
                    "path": rel,
                    "name": node.name,
                    "line": node.lineno,
                    "lines": max(1, end_lineno - node.lineno + 1),
                }
            )
        elif isinstance(node, ast.ClassDef):
            end_lineno = getattr(node, "end_lineno", node.lineno)
            method_count = sum(isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) for child in node.body)
            classes.append(
                {
                    "path": rel,
                    "name": node.name,
                    "line": node.lineno,
                    "lines": max(1, end_lineno - node.lineno + 1),
                    "methods": method_count,
                }
            )
    return functions, classes


def _normalized_code_lines(text: str) -> list[str]:
    normalized: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith("\"\"\"") or stripped.startswith("'''"):
            continue
        stripped = re.sub(r"\s+", " ", stripped)
        stripped = re.sub(r'"[^"]*"|\'[^\']*\'', "STR", stripped)
        normalized.append(stripped)
    return normalized


def _duplicate_chunks(
    *,
    files_text: dict[Path, str],
    root: Path,
    chunk_size: int,
    min_chars: int,
    limit: int,
) -> list[dict[str, Any]]:
    chunks: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for path, text in files_text.items():
        norm = _normalized_code_lines(text)
        for index in range(0, max(0, len(norm) - chunk_size + 1)):
            block = "\n".join(norm[index : index + chunk_size])
            if len(block) < min_chars:
                continue
            digest = hashlib.md5(block.encode("utf-8"), usedforsecurity=False).hexdigest()
            chunks[digest].append({"path": _relative(root, path), "normalized_line_index": index})
    duplicate_groups = []
    for digest, occurrences in chunks.items():
        files = sorted({item["path"] for item in occurrences})
        if len(files) < 2:
            continue
        duplicate_groups.append(
            {
                "hash": digest,
                "file_count": len(files),
                "occurrences": len(occurrences),
                "files": files[:limit],
            }
        )
    duplicate_groups.sort(key=lambda item: (item["file_count"], item["occurrences"]), reverse=True)
    return duplicate_groups[:limit]


def _module_component(module_name: str, known_roots: set[str]) -> str | None:
    parts = [part for part in module_name.split(".") if part]
    if not parts:
        return None
    if parts[0] == "kait_os_main" and len(parts) > 1 and parts[1] in known_roots:
        return parts[1]
    if parts[0] in known_roots:
        return parts[0]
    return None


def _collect_import_edge_counter(root: Path, files_text: dict[Path, str]) -> Counter[tuple[str, str]]:
    known_roots = {path.name for path in root.iterdir() if path.is_dir()} | {path.stem for path in root.glob("*.py")}
    counter: Counter[tuple[str, str]] = Counter()
    for path, text in files_text.items():
        rel_parts = Path(_relative(root, path)).parts
        source = rel_parts[0] if len(rel_parts) > 1 else path.stem
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            targets: list[str | None] = []
            if isinstance(node, ast.Import):
                targets.extend(_module_component(alias.name, known_roots) for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and not node.level:
                targets.append(_module_component(node.module or "", known_roots))
            for target in targets:
                if target and target != source:
                    counter[(source, target)] += 1
    return counter


def _import_edges(root: Path, files_text: dict[Path, str], *, limit: int) -> list[dict[str, Any]]:
    counter = _collect_import_edge_counter(root, files_text)
    return [
        {"source": source, "target": target, "count": count}
        for (source, target), count in counter.most_common(limit)
    ]


def _import_boundary_warnings(root: Path, files_text: dict[Path, str], *, limit: int) -> list[dict[str, Any]]:
    """Return report-only warnings for suspicious cross-layer imports.

    These are intentionally advisory: existing coupling is inventoried, not failed.
    """
    counter = _collect_import_edge_counter(root, files_text)
    rule_map: dict[tuple[str, str], str] = {
        ("core", "routers"): "core_must_not_depend_on_http_router_surface",
        ("core", "services"): "core_to_services_dependency_should_be_explicitly_owned",
        ("core", "tools"): "core_to_tool_handler_dependency_can_bypass_execution_gate_ownership",
        ("db_models", "services"): "db_model_must_not_depend_on_runtime_service_layer",
        ("schemas", "services"): "schema_must_not_depend_on_runtime_service_layer",
        ("contracts", "services"): "contract_must_not_depend_on_runtime_service_layer",
        ("contracts", "routers"): "contract_must_not_depend_on_http_router_surface",
    }
    warnings: list[dict[str, Any]] = []
    for (source, target), count in counter.most_common():
        reason = rule_map.get((source, target))
        if not reason:
            continue
        warnings.append({"source": source, "target": target, "count": count, "reason": reason})
        if len(warnings) >= limit:
            break
    return warnings


def _marker_counts(files_text: dict[Path, str], root: Path, *, sample_limit: int) -> dict[str, Any]:
    results: dict[str, Any] = {}
    for name, pattern in MARKER_PATTERNS.items():
        regex = re.compile(pattern, re.IGNORECASE)
        hit_count = 0
        files = 0
        samples: list[dict[str, Any]] = []
        for path, text in files_text.items():
            file_hits = 0
            for line_number, line in enumerate(text.splitlines(), start=1):
                if regex.search(line):
                    hit_count += 1
                    file_hits += 1
                    if len(samples) < sample_limit:
                        samples.append(
                            {
                                "path": _relative(root, path),
                                "line": line_number,
                                "text": line.strip()[:180],
                            }
                        )
            if file_hits:
                files += 1
        results[name] = {"hits": hit_count, "files": files, "samples": samples}
    return results


def collect_inventory(
    root: Path = PROJECT_ROOT,
    *,
    include_tests: bool = False,
    max_items: int = 40,
    duplicate_chunk_size: int = 15,
    duplicate_min_chars: int = 350,
) -> dict[str, Any]:
    root = Path(root).resolve()
    python_files = iter_python_files(root, include_tests=include_tests)
    files_text: dict[Path, str] = {}
    file_records: list[dict[str, Any]] = []
    function_records: list[dict[str, Any]] = []
    class_records: list[dict[str, Any]] = []
    for path in python_files:
        text = path.read_text(encoding="utf-8", errors="ignore")
        files_text[path] = text
        file_records.append(_line_record(root, path, text))
        functions, classes = _ast_size_records(root, path, text)
        function_records.extend(functions)
        class_records.extend(classes)

    file_records.sort(key=lambda item: item["lines"], reverse=True)
    function_records.sort(key=lambda item: item["lines"], reverse=True)
    class_records.sort(key=lambda item: item["lines"], reverse=True)
    runtime_surfaces = sorted(name for name in RUNTIME_OR_GENERATED_SURFACES if (root / name).exists())

    return {
        "status": "report_only",
        "root": str(root),
        "include_tests": include_tests,
        "excluded_dirs": sorted(DEFAULT_EXCLUDED_DIRS),
        "runtime_or_generated_surfaces_present": runtime_surfaces,
        "summary": {
            "python_files": len(python_files),
            "total_lines": sum(item["lines"] for item in file_records),
            "total_code_lines": sum(item["code_lines"] for item in file_records),
        },
        "largest_files": file_records[:max_items],
        "largest_functions": function_records[:max_items],
        "largest_classes": class_records[:max_items],
        "marker_counts": _marker_counts(files_text, root, sample_limit=min(max_items, 12)),
        "duplicate_chunks": _duplicate_chunks(
            files_text=files_text,
            root=root,
            chunk_size=duplicate_chunk_size,
            min_chars=duplicate_min_chars,
            limit=max_items,
        ),
        "top_import_edges": _import_edges(root, files_text, limit=max_items),
        "import_boundary_warnings": _import_boundary_warnings(root, files_text, limit=max_items),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=PROJECT_ROOT)
    parser.add_argument("--include-tests", action="store_true")
    parser.add_argument("--max-items", type=int, default=40)
    parser.add_argument("--duplicate-chunk-size", type=int, default=15)
    parser.add_argument("--duplicate-min-chars", type=int, default=350)
    args = parser.parse_args()
    inventory = collect_inventory(
        args.root,
        include_tests=args.include_tests,
        max_items=args.max_items,
        duplicate_chunk_size=args.duplicate_chunk_size,
        duplicate_min_chars=args.duplicate_min_chars,
    )
    print(json.dumps(inventory, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
