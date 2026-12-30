from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGE_ROOT = REPO_ROOT / "kait_os_main"
MEMORY_EXECUTION_STATE_FILES = (
    "workers/memory_worker.py",
    "core/memory/schemas/__init__.py",
    "core/memory/schemas/memory_schemas.py",
)
MEMORY_SCHEMA_OWNER_FILES = {
    "core/memory/schemas/__init__.py",
    "core/memory/schemas/memory_schemas.py",
}

DB_EXECUTION_STATE_IMPORT_RE = re.compile(
    r"(?:from\s+kait_os_main\.db_models\.execution_state\s+import\s+ExecutionState|"
    r"from\s+\.\.db_models\.execution_state\s+import\s+ExecutionState|"
    r"db_models\.execution_state\s+import\s+ExecutionState|"
    r"kait_os_main\.db_models\.execution_state\.ExecutionState)"
)
DB_EXECUTION_WRITE_RE = re.compile(
    r"\b(?:create_execution_state\s*\(|INSERT\s+INTO\s+(?:public\.)?execution_states\b|UPDATE\s+(?:public\.)?execution_states\b)",
    re.IGNORECASE,
)
EXECUTION_STATE_NAME_RE = re.compile(r"\bExecutionState\b")
MEMORY_SCHEMA_DEFINITION_RE = re.compile(r"\bclass\s+ExecutionState\b|\bExecutionState\s*=\s*", re.MULTILINE)


def _read(rel_path: str) -> str:
    path = PACKAGE_ROOT / rel_path
    if not path.exists():
        return ""
    return path.read_text(encoding="utf-8", errors="replace")


def scan_memory_execution_state_identity() -> dict[str, Any]:
    files: list[dict[str, Any]] = []
    forbidden: list[dict[str, Any]] = []
    missing_files: list[str] = []

    for rel in MEMORY_EXECUTION_STATE_FILES:
        path = PACKAGE_ROOT / rel
        if not path.exists():
            missing_files.append(rel)
            continue
        text = _read(rel)
        uses_execution_state_name = bool(EXECUTION_STATE_NAME_RE.search(text))
        imports_db_execution_state = bool(DB_EXECUTION_STATE_IMPORT_RE.search(text))
        writes_db_execution_state = bool(DB_EXECUTION_WRITE_RE.search(text))
        defines_memory_execution_state = bool(MEMORY_SCHEMA_DEFINITION_RE.search(text))
        row = {
            "path": rel,
            "uses_execution_state_name": uses_execution_state_name,
            "imports_db_execution_state": imports_db_execution_state,
            "writes_db_execution_state": writes_db_execution_state,
            "defines_memory_execution_state": defines_memory_execution_state,
            "classification": "memory_execution_state_namespace" if uses_execution_state_name else "memory_file_no_execution_state_name",
        }
        files.append(row)
        if imports_db_execution_state or writes_db_execution_state:
            # `workers/memory_worker.py` is legacy/arq compatibility glue. It may
            # touch DB execution rows, but it is not the conversation/trigger/
            # connector ingress identity owner. Keep it as HOLD_ONLY instead of
            # silently merging it into the hard create-boundary invariant.
            row["hold_only_db_execution_touch"] = rel == "workers/memory_worker.py"
            if rel != "workers/memory_worker.py":
                forbidden.append(row)

    schema_owner_present = any(
        row["path"] in MEMORY_SCHEMA_OWNER_FILES
        and row["defines_memory_execution_state"]
        for row in files
    )
    memory_worker_uses_name = any(
        row["path"] == "workers/memory_worker.py" and row["uses_execution_state_name"]
        for row in files
    )
    findings: list[str] = []
    if missing_files:
        findings.append("memory_execution_state_expected_files_missing")
    if forbidden:
        findings.append("memory_execution_state_db_execution_authority_leak")
    # Current memory schemas classify ExecutionState as an embedding level
    # value (RUN / execution log), not as a second class named ExecutionState.
    # Missing schema files are a hard failure; absence of a duplicate
    # ExecutionState class is the desired anti-identity-split state.

    return {
        "ok": not findings,
        "findings": findings,
        "classification": "hold_only_separate_from_conversation_execution_identity_boundary",
        "files": files,
        "missing_files": missing_files,
        "forbidden": forbidden,
        "schema_owner_present": schema_owner_present,
        "memory_worker_uses_execution_state_name": memory_worker_uses_name,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Audit memory ExecutionState namespace so it is not confused with DB execution identity authority.")
    parser.add_argument("--json", action="store_true")
    return parser


def main() -> None:
    _args = build_parser().parse_args()
    result = scan_memory_execution_state_identity()
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    if not result["ok"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
