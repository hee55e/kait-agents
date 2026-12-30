"""Filesystem size field helpers.

SSOT:
- size_bytes_on_disk: physical bytes on disk
- size_bytes_normalized_utf8: logical UTF-8 bytes of returned/edited text
"""

from __future__ import annotations

from typing import Any


def _to_int(value: Any, default: int = 0) -> int:
    try:
        return max(0, int(value))
    except Exception:
        return max(0, int(default))


def utf8_size(text: Any) -> int:
    if text is None:
        return 0
    if isinstance(text, bytes):
        return len(text)
    return len(str(text).encode("utf-8", errors="ignore"))


def apply_size_fields(
    payload: dict[str, Any],
    *,
    on_disk_bytes: int | None = None,
    normalized_utf8_bytes: int | None = None,
    text: Any = None,
    legacy_key: str = "size",
) -> dict[str, Any]:
    """Attach normalized dual-size fields and keep legacy size alias."""
    if not isinstance(payload, dict):
        return payload

    normalized = (
        _to_int(normalized_utf8_bytes)
        if normalized_utf8_bytes is not None
        else utf8_size(text)
    )
    on_disk = _to_int(on_disk_bytes, default=normalized)

    payload["size_bytes_on_disk"] = on_disk
    payload["size_bytes_normalized_utf8"] = normalized
    if legacy_key:
        payload[legacy_key] = on_disk
    return payload


__all__ = [
    "apply_size_fields",
    "utf8_size",
]
