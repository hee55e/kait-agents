"""Whole-file content version for read-then-write conflict detection (SSOT).

Reads return ``file_sha256`` (SHA-256 of the file bytes on disk) whenever they
saw the whole file. A later write/edit may pass it back as
``expected_file_sha256``; the mutation then commits only if the file still has
exactly those bytes, so a change made by another writer between the read and
the write is refused instead of silently overwritten. The check is opt-in:
writing without a prior read stays allowed.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

from .errors import FS_FILE_CHANGED, FS_VALIDATION_FAILED

FILE_VERSION_FIELD = "file_sha256"
EXPECTED_FILE_VERSION_PARAM = "expected_file_sha256"

_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


def file_version(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def parse_expected_file_version(
    value: Any,
    *,
    field: str = EXPECTED_FILE_VERSION_PARAM,
) -> tuple[str | None, dict[str, Any] | None]:
    """Return the normalized expected version, or a validation error payload."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None, None
    text = str(value).strip().lower()
    if _SHA256_HEX_RE.fullmatch(text) is None:
        return None, {
            "error": f"{field} must be the {FILE_VERSION_FIELD} value returned by a previous read.",
            "error_code": FS_VALIDATION_FAILED,
            "detail": {"field": field, "expected": "64-character lowercase hex SHA-256", "provided": value},
        }
    return text, None


def file_changed_error(
    *,
    path: Path | str,
    expected: str,
    current: bytes | None,
    field: str = EXPECTED_FILE_VERSION_PARAM,
) -> dict[str, Any]:
    """The file no longer has the bytes the caller read (``current=None``: it is gone)."""
    detail: dict[str, Any] = {
        "field": field,
        "path": str(path),
        "reason": "file_changed_since_read" if current is not None else "file_missing_since_read",
        EXPECTED_FILE_VERSION_PARAM: expected,
    }
    if current is not None:
        detail[f"current_{FILE_VERSION_FIELD}"] = file_version(current)
    return {
        "error": f"File changed after it was read: {path}",
        "error_code": FS_FILE_CHANGED,
        "detail": detail,
        "hint": "Read the file again and rebuild the change from its current content.",
    }


__all__ = [
    "EXPECTED_FILE_VERSION_PARAM",
    "FILE_VERSION_FIELD",
    "file_changed_error",
    "file_version",
    "parse_expected_file_version",
]
