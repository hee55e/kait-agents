"""Utilities for working with tool activity payloads."""

from __future__ import annotations

import json
import logging
from typing import TypeAlias, cast

from kait_os_main.core.common.cognitive_segment import (
    is_tool_call_segment_type,
    is_tool_result_segment_type,
    is_utcp_tool_call_segment_type,
)
from kait_os_main.core.common.content import ensure_ucf, to_content_parts
from kait_os_main.core.common.segment_registry import normalize_segment_type
from kait_os_main.core.common.terminal_finality import is_progress_only_tool_activity_segment
from kait_os_main.core.common.tool_result_normalizer import normalize_tool_result_value
from kait_os_main.utils.json_utils import clone_json_value, to_json_compatible

OUTPUT_SUMMARY_KEY = "output_summary"
RESULT_SUMMARY_KEY = "result_summary"
RESULT_KEY = "result"
TOOL_CALL_ID_KEY = "tool_call_id"
TOOL_NAME_KEY = "tool_name"
TOOL_ARGS_KEY = "tool_args"
_TOOL_ARGS_DEPRECATED_KEYS = ("args", "arguments")
logger = logging.getLogger(__name__)

ToolPayload: TypeAlias = dict[str, object]
ToolPayloadList: TypeAlias = list[ToolPayload]
ToolCallTuple: TypeAlias = tuple[str, str, ToolPayload]


def _normalize_tool_call_id(raw_value: object) -> str:
    if raw_value is None:
        return ""
    normalized = str(raw_value).strip()
    return normalized if normalized else ""


def _read_tool_call_id(payload: ToolPayload) -> str:
    for key in (TOOL_CALL_ID_KEY, "tool_use_id", "call_id", "callId", "id"):
        normalized = _normalize_tool_call_id(payload.get(key))
        if normalized:
            return normalized
    return ""


def _read_deprecated_summary(payload: ToolPayload) -> object:
    if OUTPUT_SUMMARY_KEY in payload and payload[OUTPUT_SUMMARY_KEY] is not None:
        return payload[OUTPUT_SUMMARY_KEY]
    if RESULT_SUMMARY_KEY in payload and payload[RESULT_SUMMARY_KEY] is not None:
        return payload[RESULT_SUMMARY_KEY]
    return None


def _set_result_payload(entry: ToolPayload, raw_result: object) -> None:
    entry[RESULT_KEY] = normalize_tool_result_value(raw_result)


def get_tool_result(tool_log: ToolPayload) -> object:
    """
    Get tool result from tool_log with standardized field fallback.

    ✅ SINGLE FALLBACK CHAIN: result → output → output_summary → result_summary → ""
    Prioritizes original result payload over deprecated summary fields.
    Uses explicit key checking to avoid treating empty strings as missing values.

    Args:
        tool_log: Tool log dictionary

    Returns:
        Tool result (str, Dict, or List)
    """
    # 1. 원본 result 우선 (structured/text 모두)
    if RESULT_KEY in tool_log:
        if tool_log[RESULT_KEY] is None:
            return ""
        return normalize_tool_result_value(tool_log[RESULT_KEY])

    # 2. output 호환 키 (일부 핸들러가 result 대신 output 사용)
    output_value = tool_log.get("output")
    if output_value is not None:
        return normalize_tool_result_value(output_value)

    # 3. 요약본 확인 (구식 fallback)
    deprecated_summary = _read_deprecated_summary(tool_log)
    if deprecated_summary is not None:
        return normalize_tool_result_value(deprecated_summary)

    return ""


def get_tool_args(tool_log: ToolPayload, default: object | None = None) -> object:
    """Get normalized tool arguments with single fallback chain.

    Canonical key:
    - tool_args

    Deprecated read-compat:
    - args
    - arguments
    """
    fallback = {} if default is None else default
    if not isinstance(tool_log, dict):
        return clone_json_value(fallback) if isinstance(fallback, (dict, list)) else fallback

    raw = tool_log.get(TOOL_ARGS_KEY)
    if raw is not None:
        return raw

    for key in _TOOL_ARGS_DEPRECATED_KEYS:
        raw = tool_log.get(key)
        if raw is not None:
            return raw

    return clone_json_value(fallback) if isinstance(fallback, (dict, list)) else fallback


def _serialize_tool_args_for_db(tool_args: object) -> str:
    normalized_tool_args = to_json_compatible(tool_args if tool_args is not None else {}, circular_value=None)
    try:
        return json.dumps(normalized_tool_args, sort_keys=True, ensure_ascii=False)
    except (TypeError, ValueError):
        return "{}"


def _extract_segment_thought_signature(segment: ToolPayload) -> str | None:
    direct = segment.get("thought_signature")
    if isinstance(direct, str) and direct:
        return direct

    metadata = segment.get("metadata")
    if isinstance(metadata, dict):
        nested = metadata.get("thought_signature")
        if isinstance(nested, str) and nested:
            return nested

    return None


def _normalize_tool_args_payload(raw_value: object) -> ToolPayload:
    normalized = normalize_tool_result_value(raw_value)
    if isinstance(normalized, dict):
        return cast(ToolPayload, clone_json_value(normalized))
    return {}


def _looks_like_content_part(item: object) -> bool:
    return isinstance(item, dict) and isinstance(item.get("type"), str) and bool(str(item.get("type")).strip())


def _materialize_tool_result_from_content_parts(parts: object) -> object:
    normalized_parts: ToolPayloadList = [
        cast(ToolPayload, clone_json_value(part)) for part in to_content_parts(ensure_ucf(parts)) if isinstance(part, dict)
    ]
    if not normalized_parts:
        return ""

    if len(normalized_parts) == 1 and normalized_parts[0].get("type") == "text":
        return normalize_tool_result_value(normalized_parts[0].get("text"))

    if normalized_parts[0].get("type") == "text":
        head_value = normalize_tool_result_value(normalized_parts[0].get("text"))
        if isinstance(head_value, dict):
            reconstructed = cast(ToolPayload, clone_json_value(head_value))
            reconstructed["content"] = clone_json_value(normalized_parts[1:])
            return reconstructed

    return {"content": clone_json_value(normalized_parts)}


def _materialize_transcript_tool_result(raw_content: object) -> object:
    if raw_content is None:
        return ""
    if isinstance(raw_content, str):
        return normalize_tool_result_value(raw_content)
    if isinstance(raw_content, dict):
        if _looks_like_content_part(raw_content):
            return _materialize_tool_result_from_content_parts([raw_content])
        return normalize_tool_result_value(clone_json_value(raw_content))
    if isinstance(raw_content, list):
        if any(_looks_like_content_part(item) for item in raw_content):
            return _materialize_tool_result_from_content_parts(raw_content)
        return normalize_tool_result_value(clone_json_value(raw_content))
    return normalize_tool_result_value(raw_content)


def _iter_assistant_transcript_tool_calls(item: ToolPayload) -> list[ToolCallTuple]:
    collected: list[ToolCallTuple] = []
    seen_tool_call_ids: set[str] = set()

    raw_tool_calls = item.get("tool_calls")
    if isinstance(raw_tool_calls, list):
        for tool_call in raw_tool_calls:
            if not isinstance(tool_call, dict):
                continue
            tool_call_id = _normalize_tool_call_id(
                tool_call.get("id") or tool_call.get(TOOL_CALL_ID_KEY) or tool_call.get("tool_use_id")
            )
            function_payload: ToolPayload = (
                cast(ToolPayload, tool_call.get("function")) if isinstance(tool_call.get("function"), dict) else {}
            )
            tool_name = str(function_payload.get("name") or tool_call.get(TOOL_NAME_KEY) or tool_call.get("name") or "").strip()
            if not tool_call_id or not tool_name or tool_call_id in seen_tool_call_ids:
                continue
            raw_tool_args = function_payload.get("arguments")
            if raw_tool_args is None:
                raw_tool_args = (
                    tool_call.get(TOOL_ARGS_KEY)
                    or tool_call.get("input")
                    or tool_call.get("args")
                    or tool_call.get("arguments")
                )
            seen_tool_call_ids.add(tool_call_id)
            collected.append((tool_call_id, tool_name, _normalize_tool_args_payload(raw_tool_args)))

    for part in to_content_parts(ensure_ucf(item.get("content"))):
        if not isinstance(part, dict):
            continue
        if str(part.get("type") or "").strip().lower() != "tool_use":
            continue
        tool_call_id = _normalize_tool_call_id(
            part.get("id") or part.get("tool_use_id") or part.get(TOOL_CALL_ID_KEY)
        )
        tool_name = str(part.get("name") or part.get(TOOL_NAME_KEY) or "").strip()
        if not tool_call_id or not tool_name or tool_call_id in seen_tool_call_ids:
            continue
        raw_tool_args = part.get("input")
        if raw_tool_args is None:
            raw_tool_args = part.get(TOOL_ARGS_KEY) or part.get("args") or part.get("arguments")
        seen_tool_call_ids.add(tool_call_id)
        collected.append((tool_call_id, tool_name, _normalize_tool_args_payload(raw_tool_args)))

    return collected


def extract_tool_activity_from_canonical_turn_transcript(
    canonical_turn_transcript: ToolPayloadList | None,
) -> ToolPayloadList:
    """Derive ordered tool activity rows from canonical_turn_transcript.

    Tool call ids are provider/runtime identifiers, not unique completed-history
    row ids. Some providers can replay or reuse a low-level id after a closed
    tool turn, so the projection must preserve transcript order instead of
    collapsing completed turns by ``tool_call_id``.
    """
    if not isinstance(canonical_turn_transcript, list):
        return []

    tool_entries: ToolPayloadList = []
    pending_entry_indices_by_id: dict[str, list[int]] = {}

    def _append_tool_entry(
        *,
        tool_call_id: str,
        tool_name: str,
        tool_args: ToolPayload | None = None,
    ) -> int:
        entry: ToolPayload = {
            TOOL_CALL_ID_KEY: tool_call_id,
            TOOL_NAME_KEY: tool_name or "unknown",
            TOOL_ARGS_KEY: clone_json_value(tool_args) if isinstance(tool_args, dict) else {},
        }
        tool_entries.append(entry)
        index = len(tool_entries) - 1
        pending_entry_indices_by_id.setdefault(tool_call_id, []).append(index)
        return index

    def _get_open_entry_index(tool_call_id: str) -> int | None:
        indices = pending_entry_indices_by_id.get(tool_call_id)
        if not indices:
            return None
        while indices:
            index = indices[0]
            if 0 <= index < len(tool_entries) and RESULT_KEY not in tool_entries[index]:
                return index
            indices.pop(0)
        return None

    for item in canonical_turn_transcript:
        if not isinstance(item, dict):
            continue

        role = str(item.get("role") or "").strip().lower()
        if role == "assistant":
            for tool_call_id, tool_name, tool_args in _iter_assistant_transcript_tool_calls(item):
                existing_index = _get_open_entry_index(tool_call_id)
                if existing_index is None:
                    _append_tool_entry(
                        tool_call_id=tool_call_id,
                        tool_name=tool_name,
                        tool_args=tool_args,
                    )
                    continue

                entry = tool_entries[existing_index]
                if tool_name and (not entry.get(TOOL_NAME_KEY) or entry.get(TOOL_NAME_KEY) == "unknown"):
                    entry[TOOL_NAME_KEY] = tool_name
                if isinstance(tool_args, dict) and tool_args and not entry.get(TOOL_ARGS_KEY):
                    entry[TOOL_ARGS_KEY] = clone_json_value(tool_args)
            continue

        if role != "tool":
            continue

        tool_call_id = _normalize_tool_call_id(item.get(TOOL_CALL_ID_KEY) or item.get("id"))
        if not tool_call_id:
            continue

        entry_index = _get_open_entry_index(tool_call_id)
        if entry_index is None:
            entry_index = _append_tool_entry(
                tool_call_id=tool_call_id,
                tool_name=str(item.get("name") or item.get(TOOL_NAME_KEY) or "").strip() or "unknown",
                tool_args={},
            )

        _set_result_payload(tool_entries[entry_index], _materialize_transcript_tool_result(item.get("content")))
        pending_indices = pending_entry_indices_by_id.get(tool_call_id)
        if pending_indices and pending_indices[0] == entry_index:
            pending_indices.pop(0)

    return [
        cast(ToolPayload, clone_json_value(entry))
        for entry in tool_entries
        if RESULT_KEY in entry and entry.get(RESULT_KEY) is not None
    ]


def extract_tool_activity_from_metadata_payload(metadata_payload: ToolPayload | None) -> ToolPayloadList:
    """Resolve tool activity rows from metadata-like payload.

    Completed history/tool activity projection is owned by canonical_turn_transcript.
    cognitiveSegments are live/current-turn presentation snapshots and must not be
    replayed as model-visible completed history from stored metadata.
    """
    if not isinstance(metadata_payload, dict):
        return []

    canonical_turn_transcript = metadata_payload.get("canonical_turn_transcript")
    if isinstance(canonical_turn_transcript, list) and canonical_turn_transcript:
        return extract_tool_activity_from_canonical_turn_transcript(canonical_turn_transcript)

    return []


def extract_tool_calls_for_db(cognitive_segments: ToolPayloadList | None) -> ToolPayloadList:
    """Extract current-turn OpenAI-compatible tool_calls entries from live cognitive segments."""
    tool_calls_for_db: ToolPayloadList = []
    seen_tool_call_ids: set[str] = set()
    if not cognitive_segments:
        return tool_calls_for_db

    for segment in cognitive_segments:
        if not isinstance(segment, dict):
            continue
        if not is_utcp_tool_call_segment_type(segment.get("type")):
            continue
        if is_progress_only_tool_activity_segment(segment):
            continue

        tool_call_id = _read_tool_call_id(segment)
        if not tool_call_id or tool_call_id in seen_tool_call_ids:
            continue

        raw_tool_name = segment.get(TOOL_NAME_KEY)
        tool_name = str(raw_tool_name).strip() if raw_tool_name is not None else ""
        if not tool_name:
            continue

        seen_tool_call_ids.add(tool_call_id)
        tool_call_entry: ToolPayload = {
            "id": tool_call_id,
            "type": "function",
            "function": {
                "name": tool_name,
                "arguments": _serialize_tool_args_for_db(segment.get(TOOL_ARGS_KEY, {})),
            },
        }
        thought_signature = _extract_segment_thought_signature(segment)
        if thought_signature:
            tool_call_entry["thought_signature"] = thought_signature

        tool_calls_for_db.append(tool_call_entry)
    return tool_calls_for_db


def extract_tool_segments_from_cognitive(cognitive_segments: ToolPayloadList | None) -> ToolPayloadList:
    """
    Extract current-turn tool call/result pairs from live cognitiveSegments.

    This helper is for terminal/current-turn projection while durable rows are
    being written. Stored metadata must not call this as a completed-history
    fallback; use canonical_turn_transcript or explicit persisted tool rows.

    Args:
        cognitive_segments: List of cognitive segment dictionaries from message metadata

    Returns:
        List of tool log dictionaries in the format:
        {
            "tool_call_id": str,
            "tool_name": str,
            "tool_args": dict,
            "result": any
        }
    """
    if cognitive_segments is None:
        return []

    if not isinstance(cognitive_segments, list):
        logger.debug("[extract_tool_segments] Invalid input type: %s", type(cognitive_segments))
        return []

    if not cognitive_segments:
        return []

    tool_logs: ToolPayloadList = []
    tool_index: dict[str, ToolPayload] = {}

    for segment in cognitive_segments:
        if not isinstance(segment, dict):
            continue

        segment_type = normalize_segment_type(segment.get("type"))
        tool_call_id = _read_tool_call_id(segment)

        # ✅ tool_call 타입이면서 isSuccess=True인 경우 (완료된 도구 호출)
        if is_tool_call_segment_type(segment_type):
            if not tool_call_id:
                continue

            # Create or update tool log entry
            if tool_call_id not in tool_index:
                tool_index[tool_call_id] = {
                    TOOL_CALL_ID_KEY: tool_call_id,
                    TOOL_NAME_KEY: segment.get(TOOL_NAME_KEY),
                    TOOL_ARGS_KEY: segment.get(TOOL_ARGS_KEY, {}),
                }

            # ✅ tool_call 타입 세그먼트에 result가 직접 들어있는 경우
            # (DB에서 확인한 실제 구조)
            if RESULT_KEY in segment:
                result = segment.get(RESULT_KEY)
                _set_result_payload(tool_index[tool_call_id], result)
            else:
                deprecated_summary = _read_deprecated_summary(segment)
                if deprecated_summary is not None:
                    _set_result_payload(tool_index[tool_call_id], deprecated_summary)

        # ✅ 별도의 tool_result 타입 세그먼트 (구버전 호환)
        elif is_tool_result_segment_type(segment_type):
            if not tool_call_id:
                continue

            # Add result to existing tool log
            if tool_call_id in tool_index:
                result = segment.get(RESULT_KEY)
                if result is not None:
                    _set_result_payload(tool_index[tool_call_id], result)
                else:
                    deprecated_summary = _read_deprecated_summary(segment)
                    if deprecated_summary is not None:
                        _set_result_payload(tool_index[tool_call_id], deprecated_summary)
            else:
                tool_entry: ToolPayload = {
                    TOOL_CALL_ID_KEY: tool_call_id,
                    TOOL_NAME_KEY: segment.get(TOOL_NAME_KEY, "unknown"),
                    TOOL_ARGS_KEY: segment.get(TOOL_ARGS_KEY, {}),
                }
                result = segment.get(RESULT_KEY)
                if result is not None:
                    _set_result_payload(tool_entry, result)
                else:
                    deprecated_summary = _read_deprecated_summary(segment)
                    if deprecated_summary is not None:
                        _set_result_payload(tool_entry, deprecated_summary)
                tool_index[tool_call_id] = tool_entry

    # Convert index to list, only including entries with results
    tool_logs = [log for log in tool_index.values() if RESULT_KEY in log and log.get(RESULT_KEY) is not None]

    logger.debug(
        "[extract_tool_segments] Extracted %s tool logs from %s segments",
        len(tool_logs),
        len(cognitive_segments),
    )
    if tool_logs:
        logger.debug(
            "[extract_tool_segments] Tool names: %s",
            [log.get(TOOL_NAME_KEY) for log in tool_logs],
        )

    return tool_logs
