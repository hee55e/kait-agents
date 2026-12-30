"""Filesystem path sanitization."""

from __future__ import annotations

import re
import unicodedata

NULL_BYTE_PATTERN = re.compile(r"\x00")


def sanitize_path(path: str) -> str:
    """Sanitize filesystem path for security."""
    if not path:
        return path
    sanitized = NULL_BYTE_PATTERN.sub("", path)
    sanitized = unicodedata.normalize("NFC", sanitized)
    return sanitized.strip()
