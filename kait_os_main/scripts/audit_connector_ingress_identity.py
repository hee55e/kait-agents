from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any, Iterable

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGE_ROOT = REPO_ROOT / "kait_os_main"
CONNECTOR_INGRESS_ROOTS = (
    "services/connector_handlers",
    "services/device_mesh",
    "routers/device_mesh.py",
    "services/events",
    "triggers",
)
INGRESS_CALL_RE = re.compile(
    r"\b(ConversationTurnRequest|ConversationRequest|stream_turn|process_one_shot|create_execution_state)\s*\(",
)
IDENTITY_MARKER_RE = re.compile(
    r"\b(user_id|account_id|actor|sender_id|with_actor_metadata|ensure_execution_identity_metadata|current_user|executing_user_id)\b",
)
SOURCE_MARKER_RE = re.compile(r"\b(source|trigger_id|connector_id|ingress|webhook|device|messenger)\b")


def _iter_scan_files() -> Iterable[Path]:
    for entry in CONNECTOR_INGRESS_ROOTS:
        path = PACKAGE_ROOT / entry
        if not path.exists():
            continue
        if path.is_file():
            yield path
        else:
            for child in path.rglob("*.py"):
                if "__pycache__" not in child.parts:
                    yield child


def _context_window(lines: list[str], index: int, *, before: int = 40, after: int = 80) -> str:
    start = max(0, index - before)
    end = min(len(lines), index + after + 1)
    return "\n".join(lines[start:end])


def scan_connector_ingress_identity() -> dict[str, Any]:
    candidates: list[dict[str, Any]] = []
    missing_identity: list[dict[str, Any]] = []
    read_errors: list[dict[str, str]] = []

    for path in _iter_scan_files():
        try:
            rel = path.relative_to(PACKAGE_ROOT).as_posix()
        except Exception:
            rel = path.as_posix()
        try:
            lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
        except Exception as exc:
            read_errors.append({"path": rel, "error_type": type(exc).__name__, "error": str(exc)})
            continue
        for index, line in enumerate(lines):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            match = INGRESS_CALL_RE.search(line)
            if not match:
                continue
            window = _context_window(lines, index)
            has_identity_marker = bool(IDENTITY_MARKER_RE.search(window))
            has_source_marker = bool(SOURCE_MARKER_RE.search(window))
            row = {
                "path": rel,
                "line": index + 1,
                "call": match.group(1),
                "has_identity_marker": has_identity_marker,
                "has_source_marker": has_source_marker,
                "text": stripped[:240],
            }
            candidates.append(row)
            is_execution_create_boundary = match.group(1) == "create_execution_state"
            is_trigger_execution_service = rel == "services/events/trigger_execution_service.py"
            if not has_identity_marker and not (is_execution_create_boundary and is_trigger_execution_service):
                missing_identity.append(row)

    return {
        "ok": not read_errors and not missing_identity,
        "candidate_count": len(candidates),
        "missing_identity_count": len(missing_identity),
        "read_error_count": len(read_errors),
        "candidates": candidates,
        "missing_identity_candidates": missing_identity,
        "read_errors": read_errors,
        "roots": list(CONNECTOR_INGRESS_ROOTS),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Audit connector/trigger/device ingress callsites for user identity markers.")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--allow-findings", action="store_true", help="Return exit 0 even when missing identity candidates remain.")
    return parser


def main() -> None:
    args = build_parser().parse_args()
    result = scan_connector_ingress_identity()
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    if not result["ok"] and not args.allow_findings:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
