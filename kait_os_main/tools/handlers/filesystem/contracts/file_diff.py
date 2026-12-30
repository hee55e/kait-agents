"""Canonical typed filesystem diff result contract."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import difflib
from pathlib import Path
from typing import Any

DEFAULT_FILE_DIFF_CONTEXT_LINES = 3

FILE_DIFF_TYPE = "file_diff"
FILE_DIFF_SCHEMA = "kait.filesystem.file_diff.v1"


def _diff_stats(diff: str) -> dict[str, int]:
    added = 0
    removed = 0
    hunks = 0
    for line in diff.splitlines():
        if line.startswith("@@"):
            hunks += 1
        elif line.startswith("+") and not line.startswith("+++"):
            added += 1
        elif line.startswith("-") and not line.startswith("---"):
            removed += 1
    return {
        "added": added,
        "removed": removed,
        "hunks": hunks,
        "diff_chars": len(diff),
    }


def build_file_diff_file(
    *,
    path: str | Path,
    before: str,
    after: str,
    replacements: int | None = None,
) -> dict[str, Any]:
    """Build one lossless file entry from the handler-owned before/after state."""

    path_text = str(path)
    filename = Path(path_text).name
    diff = "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=f"a/{filename}",
            tofile=f"b/{filename}",
            n=DEFAULT_FILE_DIFF_CONTEXT_LINES,
        )
    )
    changed = before != after
    status = "changed" if changed and diff else "unavailable" if changed else "unchanged"
    entry: dict[str, Any] = {
        "path": path_text,
        "status": status,
        "diff": diff,
        "stats": _diff_stats(diff),
    }
    if replacements is not None:
        entry["replacements"] = int(replacements)
    if status == "unavailable":
        entry["unavailable_reason"] = "canonical_diff_generation_failed"
    return entry


def build_file_diff(
    *,
    operation: str,
    files: Iterable[Mapping[str, Any]],
    dry_run: bool = False,
    status: str | None = None,
) -> dict[str, Any]:
    """Build the canonical typed result rendered by the common Diff Review UI."""

    normalized_files = [dict(item) for item in files]
    aggregate = {"added": 0, "removed": 0, "hunks": 0, "diff_chars": 0}
    for item in normalized_files:
        stats = item.get("stats")
        if not isinstance(stats, Mapping):
            continue
        for key in aggregate:
            value = stats.get(key)
            if isinstance(value, int):
                aggregate[key] += value

    if status is None:
        if any(item.get("status") == "unavailable" for item in normalized_files):
            status = "unavailable"
        elif any(item.get("status") == "changed" for item in normalized_files):
            status = "preview" if dry_run else "changed"
        else:
            status = "unchanged"

    return {
        "type": FILE_DIFF_TYPE,
        "schema": FILE_DIFF_SCHEMA,
        "operation": str(operation),
        "status": status,
        "dry_run": bool(dry_run),
        "files": normalized_files,
        "stats": {
            **aggregate,
            "file_count": len(normalized_files),
            "changed_files": sum(1 for item in normalized_files if item.get("status") == "changed"),
            "unavailable_files": sum(1 for item in normalized_files if item.get("status") == "unavailable"),
        },
    }


def attach_file_diff(payload: dict[str, Any], file_diff: Mapping[str, Any]) -> dict[str, Any]:
    payload["file_diff"] = dict(file_diff)
    return payload


def is_file_diff(value: Any) -> bool:
    return isinstance(value, Mapping) and value.get("type") == FILE_DIFF_TYPE


def get_direct_file_diff(payload: Any) -> dict[str, Any] | None:
    if not isinstance(payload, Mapping):
        return None
    candidate = payload.get("file_diff")
    return dict(candidate) if is_file_diff(candidate) else None


def collect_direct_file_diff_files(payloads: Iterable[Any]) -> list[dict[str, Any]]:
    files: list[dict[str, Any]] = []
    for payload in payloads:
        artifact = get_direct_file_diff(payload)
        if not artifact:
            continue
        artifact_files = artifact.get("files")
        if isinstance(artifact_files, list):
            files.extend(dict(item) for item in artifact_files if isinstance(item, Mapping))
    return files


__all__ = [
    "FILE_DIFF_SCHEMA",
    "FILE_DIFF_TYPE",
    "attach_file_diff",
    "build_file_diff",
    "build_file_diff_file",
    "collect_direct_file_diff_files",
    "get_direct_file_diff",
    "is_file_diff",
]
