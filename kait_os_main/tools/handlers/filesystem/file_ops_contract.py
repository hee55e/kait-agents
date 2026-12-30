"""Runtime semantics for file_ops."""

from __future__ import annotations

from pathlib import PurePath
from typing import Any

FILE_OPS_VISIBLE_ACTIONS: tuple[str, ...] = (
    "read",
    "write",
    "edit",
    "batch_edit",
    "move",
    "copy",
    "delete",
    "mkdir",
    "stat",
)
FILE_OPS_FS_ACTION_BY_ACTION: dict[str, str] = {
    "read": "read",
    "stat": "read",
    "write": "overwrite",
    "edit": "overwrite",
    "batch_edit": "overwrite",
    "move": "overwrite",
    "copy": "copy",
    "delete": "delete",
    "mkdir": "mkdir",
}
FILE_OPS_DEFAULT_VIEW = "compact"
FILE_OPS_READ_MODE_ACTION_ALIASES = frozenset({"auto", "preview", "range", "full", "head", "tail", "page"})
FILE_OPS_UNSUPPORTED_CONTROL_KEYS = frozenset(
    {
        "view",
        "max_output_chars",
        "profile",
        "time_budget_ms",
        "options",
    }
)

_FILE_OPS_ACTION_HINTS: dict[str, str] = {
    "read": "Use action=read with path to inspect file contents. Use action=stat for file or directory metadata.",
    "write": "Use action=write with path and content to create or fully replace a file.",
    "edit": "Use action=edit with path and edits=[{oldText,newText}] for targeted patches; use line for line-relative insert semantics.",
    "batch_edit": "Use action=batch_edit with files=[{path,edits}] for bounded all-or-none multi-file edits.",
    "move": "Use action=move with source and destination to relocate a file or directory; missing destination parents are created automatically.",
    "copy": "Use action=copy with source and destination to duplicate a file or directory; missing destination parents are created automatically.",
    "delete": "Use action=delete with path, and add recursive=true only for directory tree removal.",
    "mkdir": "Use action=mkdir with path to create a directory and any missing parent directories in one step.",
    "stat": "Use action=stat with path to inspect file or directory metadata.",
}


_FILE_OPS_ACTION_QUOTE_ARTIFACTS = "\"'<>`"


def normalize_file_ops_action(raw_action: Any) -> tuple[str | None, str | None]:
    if not isinstance(raw_action, str):
        return None, None
    requested = raw_action.strip().lower()
    if not requested:
        return None, None
    # Models occasionally mirror the quoted markup of the tool context and emit
    # the action token with a trailing attribute artifact (e.g. 'batch_edit">').
    # Strip only trailing quote/bracket/backtick characters so a declared action
    # is not lost to the artifact; any other unknown token stays unknown.
    cleaned = requested.rstrip(_FILE_OPS_ACTION_QUOTE_ARTIFACTS).strip()
    if cleaned:
        requested = cleaned
    if requested in FILE_OPS_READ_MODE_ACTION_ALIASES:
        return requested, "read"
    return requested, requested


def resolve_file_ops_filesystem_action(raw_action: Any) -> str | None:
    requested, normalized = normalize_file_ops_action(raw_action)
    if requested is None or normalized is None:
        return None
    return FILE_OPS_FS_ACTION_BY_ACTION.get(normalized)


def is_file_ops_action_declared(raw_action: Any) -> bool:
    requested, normalized = normalize_file_ops_action(raw_action)
    if requested is None or normalized is None:
        return False
    return normalized in FILE_OPS_VISIBLE_ACTIONS


def _safe_path_label(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    return text


def _basename_or_path(value: Any) -> str | None:
    label = _safe_path_label(value)
    if label is None:
        return None
    try:
        name = PurePath(label).name
    except Exception:
        return label
    return name or label


def build_file_ops_summary(*, action: str | None, success: bool, data: Any) -> str | None:
    if not success or not isinstance(data, dict) or not action:
        return None

    if action == "read":
        path = _safe_path_label(data.get("path"))
        if path:
            return f"Read {path}"
    elif action == "write":
        path = _safe_path_label(data.get("path"))
        if path:
            if data.get("dry_run") is True:
                return f"[DRY RUN] Would {'create' if data.get('created') is True else 'write'} {path}"
            if data.get("created") is True:
                return f"Created {path}"
            return f"Wrote {path}"
    elif action == "edit":
        path = _safe_path_label(data.get("path"))
        replacements = int(data.get("replacements") or 0)
        dry_run = bool(data.get("dry_run"))
        if path:
            prefix = "[DRY RUN] " if dry_run else ""
            return f"{prefix}Patched {max(1, replacements)} edit{'s' if max(1, replacements) != 1 else ''} in {path}"
    elif action == "batch_edit":
        files_changed = int(data.get("files_changed") or 0)
        files_requested = int(data.get("files_requested") or 0)
        replacements = int(data.get("total_replacements") or 0)
        dry_run = bool(data.get("dry_run"))
        prefix = "[DRY RUN] " if dry_run else ""
        return (
            f"{prefix}Batch patched {files_changed}/{files_requested} file"
            f"{'s' if files_requested != 1 else ''} with {replacements} replacement"
            f"{'s' if replacements != 1 else ''}"
        )
    elif action == "move":
        source = _basename_or_path(data.get("source"))
        destination = _safe_path_label(data.get("destination"))
        if source and destination:
            return f"Moved {source} to {destination}"
    elif action == "copy":
        source = _basename_or_path(data.get("source"))
        destination = _safe_path_label(data.get("destination"))
        if source and destination:
            return f"Copied {source} to {destination}"
    elif action == "delete":
        path = _safe_path_label(data.get("path"))
        if path:
            if data.get("deleted") is False:
                return f"No deletion needed for {path}"
            return f"Deleted {path}"
    elif action == "mkdir":
        path = _safe_path_label(data.get("path"))
        if path:
            return f"Prepared directory {path}"
    elif action == "stat":
        path = _safe_path_label(data.get("path"))
        if path:
            return f"Inspected {path}"

    return None


def build_file_ops_hint(*, action: str | None, envelope: dict[str, Any]) -> str | None:
    if not isinstance(envelope, dict) or envelope.get("success") is True:
        return None

    explicit_hint = envelope.get("hint")
    if isinstance(explicit_hint, str) and explicit_hint.strip():
        return explicit_hint.strip()

    error_obj = envelope.get("error")
    if isinstance(error_obj, dict):
        for key in ("hint", "retry_guidance"):
            value = error_obj.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        detail = error_obj.get("detail")
        if isinstance(detail, dict):
            for key in ("retry_guidance", "hint", "remediation"):
                value = detail.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()

    if action and action in _FILE_OPS_ACTION_HINTS:
        return _FILE_OPS_ACTION_HINTS[action]
    return None


__all__ = [
    "FILE_OPS_DEFAULT_VIEW",
    "FILE_OPS_FS_ACTION_BY_ACTION",
    "FILE_OPS_READ_MODE_ACTION_ALIASES",
    "FILE_OPS_UNSUPPORTED_CONTROL_KEYS",
    "FILE_OPS_VISIBLE_ACTIONS",
    "build_file_ops_hint",
    "build_file_ops_summary",
    "is_file_ops_action_declared",
    "normalize_file_ops_action",
    "resolve_file_ops_filesystem_action",
]
