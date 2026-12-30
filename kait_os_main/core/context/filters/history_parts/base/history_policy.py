from __future__ import annotations

import os
from typing import Any

from kait_os_main.core.common.content import has_visible_content
from kait_os_main.core.common.session_compaction_summary_prompt import (
    has_compaction_summary_boundary,
)
from kait_os_main.core.runtime.service_ports import (
    collect_unresolved_tool_turn_ids,
    normalize_canonical_turn_transcript,
)

_MODEL_VISIBLE_COGNITIVE_SEGMENT_TYPES = frozenset({"content", "llm_output", "processor_output"})
_GENERATED_MEDIA_SEGMENT_TYPES = frozenset({"image_generation", "audio_generation", "video_generation"})
_GENERATED_MEDIA_SOURCE_KEYS = frozenset({"url", "reference", "filepath", "content_base64", "data"})
_EMPTY_ASSISTANT_METADATA_REASON_KEYS = frozenset(
    {"interrupted", "interrupt_reason", "reason", "canonical_turn_transcript"}
)
_NON_TRANSCRIPT_EMPTY_ASSISTANT_METADATA_REASON_KEYS = _EMPTY_ASSISTANT_METADATA_REASON_KEYS - {
    "canonical_turn_transcript"
}


def _read_cfg_value(perception_config: Any, key: str, default: Any = None) -> Any:
    if isinstance(perception_config, dict):
        return perception_config.get(key, default)
    return getattr(perception_config, key, default)


def _read_filter_cfg(perception_config: Any, filter_key: str | None) -> dict[str, Any]:
    if not filter_key:
        return {}

    filter_configs = _read_cfg_value(perception_config, "filter_configs", {})
    if isinstance(filter_configs, dict):
        nested_candidate = filter_configs.get(filter_key)
        if isinstance(nested_candidate, dict):
            return nested_candidate

    candidate = _read_cfg_value(perception_config, filter_key, {})
    if isinstance(candidate, dict):
        return candidate
    return {}


def _normalize_history_limit(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _resolve_bounded_default_history_limit(
    *,
    max_limit: int,
    bounded_default_limit: int,
    env_key: str,
) -> int:
    from kait_os_main.core.config import Config

    raw_env_value = str(os.getenv(env_key, "")).strip().lower()
    configured_limit = getattr(Config, env_key, None)
    if isinstance(configured_limit, int) and not isinstance(configured_limit, bool) and configured_limit > 0:
        return min(configured_limit, max_limit)
    if not raw_env_value or raw_env_value == "none":
        return bounded_default_limit
    if raw_env_value == "0":
        return 0
    try:
        parsed_env_limit = int(raw_env_value)
    except ValueError:
        return bounded_default_limit
    return min(parsed_env_limit, max_limit) if parsed_env_limit > 0 else bounded_default_limit


def resolve_history_limit(
    perception_config: Any,
    *,
    default_limit: int = 0,
    max_limit: int = 1000,
    filter_key: str | None = None,
    respect_pipeline_enabled: bool = True,
    bounded_default_limit: int | None = None,
    env_key: str = "CHAT_HISTORY_MESSAGE_LIMIT",
) -> int:
    """Resolve the canonical history limit policy.

    - Explicit filter/top-level integer limits win.
    - Explicit `history_limit=0` means unlimited.
    - When `bounded_default_limit` is provided, the fallback default becomes
      env/config-aware while remaining bounded by `max_limit`.
    """
    if respect_pipeline_enabled and _read_cfg_value(perception_config, "perception_pipeline_enabled", True) is False:
        return 0

    filter_cfg = _read_filter_cfg(perception_config, filter_key)
    for candidate in (
        filter_cfg.get("history_limit"),
        _read_cfg_value(perception_config, "history_limit", None),
    ):
        limit = _normalize_history_limit(candidate)
        if limit is None:
            continue
        if limit == 0:
            return 0
        if limit > 0:
            return min(limit, max_limit)

    if bounded_default_limit is not None:
        return _resolve_bounded_default_history_limit(
            max_limit=max_limit,
            bounded_default_limit=bounded_default_limit,
            env_key=env_key,
        )

    return default_limit


def remove_trailing_user_message(history: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], bool]:
    if not history:
        return history, False

    last_entry = history[-1]
    sender = str(last_entry.get("sender_type") or last_entry.get("role") or "").lower()
    if sender != "user":
        return history, False

    metadata = extract_entry_metadata(last_entry)
    if has_compaction_summary_boundary(metadata=metadata, content=last_entry.get("content")):
        return history, False

    if _entry_contains_tool_response_payload(last_entry):
        return history, False

    history.pop()
    return history, True


def _entry_contains_tool_response_payload(entry: dict[str, Any]) -> bool:
    if entry.get("tool_call_id"):
        return True

    content = entry.get("content")
    content_parts: list[Any] = []
    if isinstance(content, list):
        content_parts = content
    elif isinstance(content, dict):
        nested_content = content.get("content")
        if isinstance(nested_content, list):
            content_parts = nested_content
        else:
            content_parts = [content]

    for part in content_parts:
        if not isinstance(part, dict):
            continue
        part_type = str(part.get("type") or "").strip().lower()
        if part_type == "tool_result":
            return True
        if "function_response" in part or "functionResponse" in part:
            return True

    return False


def extract_entry_metadata(entry: dict[str, Any]) -> dict[str, Any]:
    metadata = entry.get("message_metadata", {}) or entry.get("metadata", {})
    if not isinstance(metadata, dict):
        return {}
    return metadata


def _segment_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return "".join(_segment_text(item) for item in value).strip()
    if not isinstance(value, dict):
        return str(value).strip()

    for key in ("text", "content", "output", "result", "message"):
        if key not in value:
            continue
        text = _segment_text(value.get(key))
        if text:
            return text
    return ""


def has_model_visible_generated_media_segment(value: Any) -> bool:
    if not isinstance(value, list):
        return False
    for segment in value:
        if not isinstance(segment, dict):
            continue
        segment_type = str(segment.get("type") or "").strip().lower()
        if segment_type in _GENERATED_MEDIA_SEGMENT_TYPES:
            media_key = segment_type.replace("_generation", "")
            media_data = segment.get(media_key)
            if isinstance(media_data, dict) and any(media_data.get(key) for key in _GENERATED_MEDIA_SOURCE_KEYS):
                return True
    return False


def _has_model_visible_cognitive_segment(value: Any) -> bool:
    if not isinstance(value, list):
        return False
    if has_model_visible_generated_media_segment(value):
        return True
    for segment in value:
        if not isinstance(segment, dict):
            continue
        segment_type = str(segment.get("type") or "").strip().lower()
        if segment_type not in _MODEL_VISIBLE_COGNITIVE_SEGMENT_TYPES:
            continue
        if _segment_text(segment):
            return True
    return False


def has_non_media_empty_assistant_preservation_reason(
    *,
    entry: dict[str, Any],
    metadata: dict[str, Any] | None = None,
) -> bool:
    safe_metadata = metadata if isinstance(metadata, dict) else {}
    return any(safe_metadata.get(key) for key in _NON_TRANSCRIPT_EMPTY_ASSISTANT_METADATA_REASON_KEYS) or (
        _has_self_contained_canonical_turn_transcript(safe_metadata)
    )


def _iter_content_parts(content: Any) -> list[dict[str, Any]]:
    if isinstance(content, list):
        return [item for item in content if isinstance(item, dict)]
    if isinstance(content, dict):
        nested_content = content.get("content")
        if isinstance(nested_content, list):
            return [item for item in nested_content if isinstance(item, dict)]
        return [content]
    return []


def _assistant_item_has_tool_turn(item: dict[str, Any]) -> bool:
    raw_tool_calls = item.get("tool_calls")
    if isinstance(raw_tool_calls, list) and raw_tool_calls:
        return True
    return any(
        str(part.get("type") or "").strip().lower() == "tool_use"
        for part in _iter_content_parts(item.get("content"))
    )


def _has_self_contained_canonical_turn_transcript(metadata: dict[str, Any]) -> bool:
    raw_transcript = metadata.get("canonical_turn_transcript")
    transcript = normalize_canonical_turn_transcript(raw_transcript if isinstance(raw_transcript, list) else None)
    if not transcript or collect_unresolved_tool_turn_ids(transcript):
        return False

    has_assistant_item = False
    has_assistant_content = False
    has_tool_turn = False

    for item in transcript:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "").strip().lower()
        if role == "tool":
            has_tool_turn = True
            continue
        if role != "assistant":
            continue

        has_assistant_item = True
        if has_visible_content(item.get("content")):
            has_assistant_content = True
        if _assistant_item_has_tool_turn(item):
            has_tool_turn = True

    return has_assistant_item and (has_tool_turn or has_assistant_content)


def should_allow_empty_assistant_entry(
    *,
    entry: dict[str, Any],
    metadata: dict[str, Any] | None = None,
) -> bool:
    safe_metadata = metadata if isinstance(metadata, dict) else {}
    cognitive_segments = safe_metadata.get("cognitiveSegments")
    has_visible_cognitive_segments = _has_model_visible_cognitive_segment(cognitive_segments)

    if has_visible_cognitive_segments:
        return True

    if entry.get("tool_calls"):
        return _has_self_contained_canonical_turn_transcript(safe_metadata)

    return has_non_media_empty_assistant_preservation_reason(entry=entry, metadata=safe_metadata)
