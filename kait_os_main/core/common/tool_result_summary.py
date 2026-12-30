"""Utilities for summarizing rich tool results without flattening payloads."""

from __future__ import annotations

import json
from typing import Any

from kait_os_main.core.common.tool_result_normalizer import project_tool_result_for_summary
from kait_os_main.utils.json_utils import safe_json_dumps
from kait_os_main.utils.text_truncation import truncate_text_middle

_JSON_NATIVE_SUMMARY_TYPES = (dict, list, tuple, int, float, bool)


def _try_json_native_summary(result: Any) -> str | None:
    if not isinstance(result, _JSON_NATIVE_SUMMARY_TYPES):
        return None
    try:
        return json.dumps(result, ensure_ascii=False)
    except (TypeError, ValueError):
        return None


def summarize_projected_tool_result(result: Any, *, max_len: int | None = None) -> str:
    """Stringify an already projected tool-result summary payload.

    Callers that must both append a projected tool message and record a compact
    state/log summary can project once, then reuse that projection here instead
    of traversing the same structured result a second time.
    """
    if result is None:
        text = ""
    elif isinstance(result, str):
        text = result
    else:
        text = _try_json_native_summary(result)
        if text is None:
            try:
                text = safe_json_dumps(result, ensure_ascii=False)
            except Exception:
                if isinstance(result, (bytes, bytearray, memoryview)):
                    text = bytes(result).decode("utf-8", errors="replace")
                else:
                    text = f"<unserializable:{type(result).__name__}>"

    if isinstance(max_len, int) and max_len > 0 and len(text) > max_len:
        return truncate_tool_result_text_for_model_context(text, max_chars=max_len)

    return text


def summarize_tool_result(result: Any, *, max_len: int | None = None) -> str:
    """
    Build a human-readable summary string for logs/state fields.

    This function intentionally preserves the original result object elsewhere.
    Bytes-like results are a legacy safe-json contract: they are UTF-8 decoded by
    ``safe_json_dumps`` instead of being treated as raw multimodal binary blobs.
    """
    if isinstance(result, (bytes, bytearray, memoryview)):
        text = safe_json_dumps(result, ensure_ascii=False)
        if isinstance(max_len, int) and max_len > 0 and len(text) > max_len:
            return truncate_tool_result_text_for_model_context(text, max_chars=max_len)
        return text

    return summarize_projected_tool_result(
        project_tool_result_for_summary(result),
        max_len=max_len,
    )


def truncate_tool_result_text_for_model_context(text: str, *, max_chars: int) -> str:
    """Apply an exact, middle-preserving budget to provider-visible tool text."""

    return truncate_text_middle(text, max_chars=max_chars)
