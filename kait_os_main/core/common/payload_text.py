"""Boundary-safe payload to text coercion helpers."""

from __future__ import annotations

import json
from typing import Any


def coerce_payload_text(value: Any, *, default: str = "") -> str:
    """
    Convert arbitrary payload to text for protocol boundaries.

    Rules:
    - Keep strings as-is.
    - Decode bytes safely.
    - Serialize non-string payloads via JSON when possible.
    - Avoid blind repr/str casting fallback.
    """
    if value is None:
        return default

    if isinstance(value, str):
        return value

    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).decode("utf-8", errors="replace")

    try:
        text = json.dumps(value, ensure_ascii=False, default=_json_default)
    except Exception:
        text = ""

    if isinstance(text, str) and text:
        return text

    type_name = type(value).__name__
    if default:
        return default
    return f"[unserializable:{type_name}]"


def _json_default(obj: Any) -> Any:
    if isinstance(obj, (bytes, bytearray, memoryview)):
        return bytes(obj).decode("utf-8", errors="replace")
    if hasattr(obj, "isoformat") and callable(getattr(obj, "isoformat")):
        try:
            return obj.isoformat()
        except Exception:
            pass
    if hasattr(obj, "__dict__"):
        return {k: v for k, v in obj.__dict__.items() if not str(k).startswith("_")}
    return {"_non_serializable_type": type(obj).__name__}


__all__ = ["coerce_payload_text"]
