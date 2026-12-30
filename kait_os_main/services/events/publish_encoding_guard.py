from __future__ import annotations

import json
from typing import Any

from kait_os_main.utils.text_truncation import truncate_text_middle


def sanitize_payload_for_utf8(value: Any) -> tuple[Any, bool]:
    if isinstance(value, str):
        return _sanitize_text_for_utf8(value)
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace"), True
    if isinstance(value, list):
        changed = False
        sanitized_items: list[Any] = []
        for item in value:
            sanitized_item, item_changed = sanitize_payload_for_utf8(item)
            sanitized_items.append(sanitized_item)
            changed = changed or item_changed
        return sanitized_items, changed
    if isinstance(value, tuple):
        changed = False
        sanitized_items: list[Any] = []
        for item in value:
            sanitized_item, item_changed = sanitize_payload_for_utf8(item)
            sanitized_items.append(sanitized_item)
            changed = changed or item_changed
        return tuple(sanitized_items), changed
    if isinstance(value, set):
        sanitized_items: list[Any] = []
        for item in value:
            sanitized_item, _ = sanitize_payload_for_utf8(item)
            sanitized_items.append(sanitized_item)
        return sanitized_items, True
    if isinstance(value, dict):
        changed = False
        sanitized_dict: dict[Any, Any] = {}
        for key, item in value.items():
            sanitized_key: Any = key
            key_changed = False
            if isinstance(key, str):
                sanitized_key, key_changed = _sanitize_text_for_utf8(key)
            sanitized_item, item_changed = sanitize_payload_for_utf8(item)
            sanitized_dict[sanitized_key] = sanitized_item
            changed = changed or key_changed or item_changed
        return sanitized_dict, changed
    return value, False


def _json_default_without_stringify(obj: Any) -> Any:
    if isinstance(obj, (bytes, bytearray, memoryview)):
        return bytes(obj).decode("utf-8", errors="replace")
    if hasattr(obj, "isoformat") and callable(getattr(obj, "isoformat")):
        try:
            return obj.isoformat()
        except Exception:
            pass
    if hasattr(obj, "__dict__"):
        try:
            return {str(k): v for k, v in vars(obj).items() if not str(k).startswith("_")}
        except Exception:
            pass
    return {"_non_serializable_type": type(obj).__name__}


def dumps_utf8_safe_json(payload: Any, *, ensure_ascii: bool = False) -> tuple[str, bool]:
    sanitized_payload, changed = sanitize_payload_for_utf8(payload)
    serialized = json.dumps(sanitized_payload, ensure_ascii=ensure_ascii, default=_json_default_without_stringify)
    try:
        serialized.encode("utf-8")
    except UnicodeEncodeError:
        serialized = serialized.encode("utf-8", errors="replace").decode("utf-8")
        changed = True
    return serialized, changed


def build_publish_payload_sample(payload: Any, *, max_chars: int = 240) -> str:
    serialized, _ = dumps_utf8_safe_json(payload, ensure_ascii=True)
    if max_chars > 0 and len(serialized) > max_chars:
        return truncate_text_middle(serialized, max_chars=max_chars)
    return serialized


def _sanitize_text_for_utf8(value: str) -> tuple[str, bool]:
    try:
        value.encode("utf-8")
        return value, False
    except UnicodeEncodeError:
        return value.encode("utf-8", errors="replace").decode("utf-8"), True
