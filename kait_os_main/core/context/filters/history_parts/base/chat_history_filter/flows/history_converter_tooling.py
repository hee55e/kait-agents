from __future__ import annotations

import logging
import time
from typing import Any

from kait_os_main.core.common.tool_activity import get_tool_args
from kait_os_main.core.common.tool_result_normalizer import (
    materialize_tool_result_content,
)
from kait_os_main.utils.json_utils import clone_json_value, safe_json_dumps

logger = logging.getLogger(__name__)


def _iter_content_parts(content: Any) -> list[dict[str, Any]]:
    if isinstance(content, list):
        return [item for item in content if isinstance(item, dict)]
    if isinstance(content, dict):
        nested_content = content.get("content")
        if isinstance(nested_content, list):
            return [item for item in nested_content if isinstance(item, dict)]
        return [content]
    return []


def normalize_tool_result(tool_result: Any) -> Any:
    tool_result = materialize_tool_result_content(tool_result)
    if isinstance(tool_result, dict):
        embedded_content = tool_result.get("content")
        if isinstance(embedded_content, list) and any(
            isinstance(item, dict) and isinstance(item.get("type"), str) for item in embedded_content
        ):
            return embedded_content

        if "type" in tool_result:
            return [tool_result]

        if "mime_type" in tool_result and "content" in tool_result:
            mime = tool_result["mime_type"]
            if mime.startswith("image/"):
                return [
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": mime,
                            "data": tool_result["content"],
                        },
                    }
                ]
            return [{"type": "text", "text": f"[Media File: {mime}]"}]

        return [{"type": "text", "text": safe_json_dumps(tool_result)}]

    return tool_result if tool_result is not None else ""


def collect_tool_call_ids(history: list[dict[str, Any]]) -> set[str]:
    tool_call_ids: set[str] = set()
    for entry in history:
        raw_tool_calls = entry.get("tool_calls") or []
        if not isinstance(raw_tool_calls, list):
            raw_tool_calls = []
        for tool_call in raw_tool_calls:
            if not isinstance(tool_call, dict):
                continue
            tool_call_id = tool_call.get("id") or tool_call.get("tool_call_id")
            if tool_call_id:
                tool_call_ids.add(tool_call_id)

        for part in _iter_content_parts(entry.get("content")):
            if str(part.get("type") or "").strip().lower() != "tool_use":
                continue
            tool_call_id = part.get("id") or part.get("tool_use_id") or part.get("tool_call_id")
            if isinstance(tool_call_id, str) and tool_call_id.strip():
                tool_call_ids.add(tool_call_id.strip())
    return tool_call_ids


def collect_tool_result_ids(history: list[dict[str, Any]]) -> set[str]:
    tool_result_ids: set[str] = set()
    for entry in history:
        sender_type = (entry.get("sender_type") or "").lower()
        role = str(entry.get("role") or "").strip().lower()
        if sender_type in ("tool", "function") or role == "tool":
            tool_call_id = entry.get("tool_call_id")
            if tool_call_id:
                tool_result_ids.add(tool_call_id)
            continue

        if sender_type != "user" and role != "user":
            continue

        for part in _iter_content_parts(entry.get("content")):
            part_type = str(part.get("type") or "").strip().lower()
            if part_type == "tool_result":
                tool_call_id = part.get("tool_use_id") or part.get("tool_call_id") or part.get("id")
                if isinstance(tool_call_id, str) and tool_call_id.strip():
                    tool_result_ids.add(tool_call_id.strip())
            function_response = part.get("function_response") or part.get("functionResponse")
            if isinstance(function_response, dict):
                response_id = function_response.get("id")
                if isinstance(response_id, str) and response_id.strip():
                    tool_result_ids.add(response_id.strip())
    return tool_result_ids


def _extract_tool_call_thought_signature(tool_call: dict[str, Any]) -> str | None:
    direct = tool_call.get("thought_signature")
    if isinstance(direct, str) and direct:
        return direct

    extra_content = tool_call.get("extra_content")
    if isinstance(extra_content, dict):
        google_extra = extra_content.get("google")
        if isinstance(google_extra, dict):
            nested = google_extra.get("thought_signature")
            if isinstance(nested, str) and nested:
                return nested

    return None


def normalize_tool_calls(tool_calls: Any) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    if not isinstance(tool_calls, list):
        return normalized

    for idx, tool_call in enumerate(tool_calls):
        if not isinstance(tool_call, dict):
            continue

        if "function" in tool_call:
            preserved = clone_json_value(tool_call)
            thought_signature = _extract_tool_call_thought_signature(tool_call)
            if thought_signature and not preserved.get("thought_signature"):
                preserved["thought_signature"] = thought_signature
            normalized.append(preserved)
            continue

        tool_name = tool_call.get("tool_name") or tool_call.get("name")
        if not tool_name:
            continue

        tool_args = get_tool_args(tool_call, default={})

        args_payload = tool_args if isinstance(tool_args, str) else safe_json_dumps(tool_args)
        tool_call_id = tool_call.get("tool_call_id") or tool_call.get("id")
        if not tool_call_id:
            tool_call_id = f"call_{tool_name}_{int(time.time() * 1000)}_{idx}"
            logger.warning("[HistoryMessageConverter] fallback tool_call_id generated: %s", tool_call_id)

        normalized_call = {
            "id": tool_call_id,
            "type": "function",
            "function": {"name": tool_name, "arguments": args_payload},
        }
        thought_signature = _extract_tool_call_thought_signature(tool_call)
        if thought_signature:
            normalized_call["thought_signature"] = thought_signature

        original_name = tool_call.get("original_name")
        if isinstance(original_name, str) and original_name:
            normalized_call["original_name"] = original_name

        extra_content = tool_call.get("extra_content")
        if isinstance(extra_content, dict) and extra_content:
            normalized_call["extra_content"] = clone_json_value(extra_content)

        normalized.append(normalized_call)

    return normalized
