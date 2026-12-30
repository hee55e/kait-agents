from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGE_ROOT = REPO_ROOT / "kait_os_main"
_ALLOWED_DIRECT_EXECUTIONSTATE = {
    "crud/execution/crud_execution_state.py",
    "scripts/audit_execution_identity_callsites.py",
    "tests/test_execution_identity_callsite_contract.py",
}
# Test-only/migration-only files are excluded from production execution-state owner checks.
_EXCLUDED_PATH_PREFIXES = (
    "tests/",
    "scripts/",
)
_EXCLUDED_PATHS = {
    # Memory worker rows are legacy/arq compatibility construction, not the
    # conversation/execution create boundary. They remain audited separately
    # before being promoted into the hard execution identity invariant.
    "workers/memory_worker.py",
    "core/memory/schemas.py",
    "core/memory/schema.py",
}
_SCAN_EXCLUDED_PARTS = {"__pycache__", ".git", ".venv", "venv"}
_SCAN_EXCLUDED_PREFIXES = (
    "files/attachments/",
)


def _rel_path(path: Path) -> str:
    try:
        return path.resolve().relative_to(PACKAGE_ROOT.resolve()).as_posix()
    except Exception:
        try:
            return path.resolve().relative_to(REPO_ROOT.resolve()).as_posix()
        except Exception:
            return path.as_posix()


def _line_text(lines: list[str], lineno: int | None) -> str:
    if not isinstance(lineno, int) or lineno < 1 or lineno > len(lines):
        return ""
    return lines[lineno - 1].strip()[:200]


def _call_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _scan_python_calls(path: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, str] | None]:
    rel = _rel_path(path)
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except Exception as exc:
        return [], [], {"path": rel, "error_type": type(exc).__name__, "error": str(exc)}

    try:
        tree = ast.parse(text, filename=str(path))
    except SyntaxError as exc:
        return [], [], {"path": rel, "error_type": type(exc).__name__, "error": str(exc)}

    lines = text.splitlines()
    direct_execution_state: list[dict[str, Any]] = []
    create_execution_state_calls: list[dict[str, Any]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        call_name = _call_name(node.func)
        if call_name == "ExecutionState":
            direct_execution_state.append(
                {"path": rel, "line": int(getattr(node, "lineno", 0) or 0), "text": _line_text(lines, getattr(node, "lineno", None))}
            )
        elif call_name == "create_execution_state":
            create_execution_state_calls.append(
                {"path": rel, "line": int(getattr(node, "lineno", 0) or 0), "text": _line_text(lines, getattr(node, "lineno", None))}
            )
    return direct_execution_state, create_execution_state_calls, None


def _iter_python_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for path in root.rglob("*.py"):
        rel = _rel_path(path)
        if any(part in _SCAN_EXCLUDED_PARTS for part in path.parts):
            continue
        if any(rel.startswith(prefix) for prefix in _SCAN_EXCLUDED_PREFIXES):
            continue
        files.append(path)
    return sorted(files, key=lambda p: _rel_path(p))


def scan_execution_identity_callsites() -> dict[str, Any]:
    """Audit real Python callsites, not comments/doc strings/grep substrings.

    The invariant is about construction/write boundaries. Plain text references
    such as enum comments or architecture prose are intentionally not findings.
    """

    direct_execution_state: list[dict[str, Any]] = []
    create_execution_state_calls: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []

    for path in _iter_python_files(PACKAGE_ROOT):
        direct_rows, create_rows, parse_error = _scan_python_calls(path)
        direct_execution_state.extend(direct_rows)
        create_execution_state_calls.extend(create_rows)
        if parse_error is not None:
            errors.append(parse_error)

    unexpected_direct = [
        row
        for row in direct_execution_state
        if row["path"] not in _ALLOWED_DIRECT_EXECUTIONSTATE
        and not any(str(row["path"]).startswith(prefix) for prefix in _EXCLUDED_PATH_PREFIXES)
        and row["path"] not in _EXCLUDED_PATHS
    ]
    return {
        "ok": not unexpected_direct and not errors,
        "unexpected_direct_execution_state_count": len(unexpected_direct),
        "unexpected_direct_execution_state": unexpected_direct,
        "direct_execution_state": direct_execution_state,
        "create_execution_state_calls": create_execution_state_calls,
        "parse_errors": errors,
    }


def main() -> None:
    result = scan_execution_identity_callsites()
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    if not result["ok"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
