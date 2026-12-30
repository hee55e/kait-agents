"""Terminal processor helper functions for conversation persistence."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from difflib import SequenceMatcher
from typing import Any

from kait_os_main.core.common.cognitive_segment import (
    is_tool_call_segment_type,
    materialize_cognitive_segments_from_metadata,
    with_materialized_cognitive_segments,
)
from kait_os_main.core.common.content import UniversalContent, ensure_ucf, extract_text, to_content_parts
from kait_os_main.core.common.content import has_visible_content as _has_visible_content
from kait_os_main.core.common.enums import SegmentType
from kait_os_main.core.common.fallback_ladder_observability import record_fallback_ladder_hit
from kait_os_main.core.common.metadata_persistence import (
    canonicalize_message_metadata_contract,
    dedupe_transcript_authoritative_metadata,
)
from kait_os_main.core.common.path_usage_observability import record_path_usage
from kait_os_main.core.common.terminal_finality import (
    is_progress_only_tool_activity_segment,
    is_resolved_tool_activity_segment,
)
from kait_os_main.core.common.tool_activity import (
    extract_tool_calls_for_db as extract_db_tool_calls_from_segments,
)
from kait_os_main.core.common.tool_activity import (
    extract_tool_segments_from_cognitive,
    get_tool_args,
    get_tool_result,
)
from kait_os_main.core.common.tool_activity_compat import get_tool_logs_compat_backfill_result
from kait_os_main.core.common.tool_result_normalizer import normalize_tool_result_message_content

from kait_os_main.core.common.tool_content_authority import (
    project_tool_content_authority_metadata,
    select_authoritative_tool_content,
)
from kait_os_main.utils.json_utils import clone_json_value

logger = logging.getLogger(__name__)

_THINKING_SEGMENT_TYPE = SegmentType.THINKING.value
_CONTENT_SEGMENT_TYPE = SegmentType.CONTENT.value
_NATIVE_TOOL_CALL_SEGMENT_TYPE = SegmentType.NATIVE_TOOL_CALL.value
_IMAGE_GENERATION_SEGMENT_TYPE = SegmentType.IMAGE_GENERATION.value
_AUDIO_GENERATION_SEGMENT_TYPE = SegmentType.AUDIO_GENERATION.value
_VIDEO_GENERATION_SEGMENT_TYPE = SegmentType.VIDEO_GENERATION.value
_MEDIA_GENERATION_SEGMENT_TYPES = frozenset(
    {
        _IMAGE_GENERATION_SEGMENT_TYPE,
        _AUDIO_GENERATION_SEGMENT_TYPE,
        _VIDEO_GENERATION_SEGMENT_TYPE,
    }
)
_REASONING_ONLY_CONTENT_PART_TYPES = frozenset({"thinking", "reasoning", "redacted_thinking"})
_PROVIDER_PROVENANCE_KEY = "provider_provenance"
_RUNTIME_IMAGE_ASSET_URL_PATTERN = re.compile(r"/api/v1/image-search/assets/([A-Za-z0-9_-]+)")

_CANONICAL_TURN_ROW_METADATA_STRIP_KEYS = frozenset(
    {
        "attachments",
        "user_input_segments",
        "attachment_parse_results",
        "input_type",
        "usage",
        "token_usage",
        "billing",
        "cognitiveSegments",
        "cognitive_segments_log",
        "tool_logs",
        "processing_time_ms",
        "ai_instance_name",
        "interrupted",
        "interrupt_reason",
        "interrupted_at",
        "reason",
        "openai_response_id",
        "response_status",
        "checkpoint_id",
        "checkpoint_phase",
        "checkpoint_payload",
        "error",
        "is_error_fallback",
        "synthetic_interrupted",
        "synthetic_interrupted_source",
        "exception_type",
        "exception_message",
        "config",
        "canonical_turn_transcript",
        "interrupt_time",
        "played_chars",
        "total_chars",
        "completion_ratio",
        "playback_mode",
        "played_segment_ids",
        "active_segment_id",
    }
)
_CANONICAL_TURN_TOOL_ERROR_METADATA_KEYS = frozenset({"error", "error_code", "invalid_tool_arguments", "is_error_fallback"})
_TOOL_PRESENTATION_PROJECTION_FIELDS = frozenset(
    {
        "output_type",
        "hide_tool_call",
        "saved_images",
        "saved_videos",
        "saved_audios",
        "artifact_data",
        "template_override",
    }
)


def _normalize_tool_use_input(tool_args: Any) -> dict[str, Any]:
    if isinstance(tool_args, dict):
        return clone_json_value(tool_args)
    if isinstance(tool_args, str):
        try:
            parsed = json.loads(tool_args)
        except (TypeError, ValueError):
            return {}
        if isinstance(parsed, dict):
            return parsed
    return {}


def _read_tool_call_id(payload: dict[str, Any]) -> str:
    for key in ("tool_call_id", "tool_use_id", "call_id", "callId", "id"):
        raw_value = payload.get(key)
        if raw_value is None:
            continue
        normalized = str(raw_value).strip()
        if normalized:
            return normalized
    return ""


def _extract_segment_signature(segment: dict[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = segment.get(key)
        if isinstance(value, str) and value:
            return value

    metadata = segment.get("metadata")
    if isinstance(metadata, dict):
        for key in keys:
            value = metadata.get(key)
            if isinstance(value, str) and value:
                return value
    return None


def _extract_segment_content_parts(segment: dict[str, Any]) -> list[dict[str, Any]]:
    for key in ("content", "text", "output", "message"):
        candidate = segment.get(key)
        if candidate in (None, "", []):
            continue
        parts = _prune_empty_text_parts(clone_json_value(to_content_parts(candidate)))
        if parts:
            return parts
    return []


def _extract_media_generation_data(segment: dict[str, Any], media_key: str) -> dict[str, Any]:
    candidate = segment.get(media_key)
    if isinstance(candidate, dict):
        return clone_json_value(candidate)

    for key in ("result", "output", "data"):
        candidate = segment.get(key)
        if isinstance(candidate, dict):
            nested = candidate.get(media_key)
            if isinstance(nested, dict):
                return clone_json_value(nested)
            return clone_json_value(candidate)
    return {}


def _match_runtime_image_asset_url(url: str | None) -> re.Match[str] | None:
    if not isinstance(url, str) or not url.strip():
        return None
    return _RUNTIME_IMAGE_ASSET_URL_PATTERN.search(url.strip())


def _media_data_proves_runtime_image_asset(data: dict[str, Any], asset_id: str) -> bool:
    for key in ("image_id", "asset_id", "id"):
        value = data.get(key)
        if isinstance(value, str) and value.strip() == asset_id:
            return True
    return False


def _build_image_url_part_from_media_data(data: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(data, dict):
        return None

    image_url = data.get("url") or data.get("reference") or data.get("file_url")
    nested_image_url = data.get("image_url")
    if not image_url and isinstance(nested_image_url, dict):
        image_url = nested_image_url.get("url")
    elif not image_url and isinstance(nested_image_url, str):
        image_url = nested_image_url

    if not image_url:
        raw_b64 = data.get("b64_json") or data.get("image_base64") or data.get("image") or data.get("data")
        if isinstance(raw_b64, str) and raw_b64.strip():
            normalized_b64 = raw_b64.strip()
            if normalized_b64.startswith("data:image/"):
                image_url = normalized_b64
            else:
                mime_type = str(data.get("mime_type") or data.get("media_type") or "image/png").strip() or "image/png"
                image_url = f"data:{mime_type};base64,{normalized_b64}"

    if not isinstance(image_url, str) or not image_url.strip():
        return None

    normalized_image_url = image_url.strip()
    runtime_asset_match = _match_runtime_image_asset_url(normalized_image_url)
    if runtime_asset_match and not _media_data_proves_runtime_image_asset(data, runtime_asset_match.group(1)):
        logger.warning(
            "[TerminalProcessors] Refusing to promote unverified runtime image asset URL into canonical assistant image part: %s",
            normalized_image_url,
        )
        return None

    image_part: dict[str, Any] = {
        "type": "image_url",
        "image_url": {
            "url": normalized_image_url,
            "detail": data.get("detail") or "auto",
        },
    }
    mime_type = data.get("mime_type") or data.get("media_type")
    if isinstance(mime_type, str) and mime_type.strip():
        image_part["image_url"]["mime_type"] = mime_type.strip()
    thought_signature = _extract_segment_signature(data, "thought_signature")
    if thought_signature:
        image_part["thought_signature"] = thought_signature
    return image_part


def _build_media_content_parts_from_segment(segment: dict[str, Any]) -> list[dict[str, Any]]:
    segment_type = str(segment.get("type") or "").strip().lower()
    if segment_type == _IMAGE_GENERATION_SEGMENT_TYPE:
        image_part = _build_image_url_part_from_media_data(_extract_media_generation_data(segment, "image"))
        return [image_part] if image_part is not None else []

    if segment_type in {_AUDIO_GENERATION_SEGMENT_TYPE, _VIDEO_GENERATION_SEGMENT_TYPE}:
        media_key = "audio" if segment_type == _AUDIO_GENERATION_SEGMENT_TYPE else "video"
        media_data = _extract_media_generation_data(segment, media_key)
        media_url = media_data.get("url") or media_data.get("reference") or media_data.get("file_url")
        filename = media_data.get("filename") or media_data.get("name") or "generated media"
        if isinstance(media_url, str) and media_url.strip():
            return [
                {
                    "type": "text",
                    "text": f"[{media_key.capitalize()} generated: {filename}]\nURL: {media_url.strip()}",
                }
            ]
    return []


def _extract_segment_text(segment: dict[str, Any]) -> str:
    for key in ("text", "content", "output", "message"):
        candidate = segment.get(key)
        if candidate in (None, "", []):
            continue
        if isinstance(candidate, str):
            return candidate
        extracted = extract_text(candidate)
        if extracted:
            return extracted
    return ""


def _build_tool_use_part_from_segment(segment: dict[str, Any]) -> dict[str, Any] | None:
    tool_name = str(segment.get("tool_name") or segment.get("name") or "").strip()
    if not tool_name:
        return None

    part: dict[str, Any] = {
        "type": "tool_use",
        "name": tool_name,
        "input": _normalize_tool_use_input(get_tool_args(segment, default={})),
    }
    tool_call_id = _read_tool_call_id(segment)
    if tool_call_id:
        part["id"] = tool_call_id

    thought_signature = _extract_segment_signature(segment, "thought_signature")
    if thought_signature:
        part["thought_signature"] = thought_signature

    caller = segment.get("caller")
    if not isinstance(caller, dict):
        metadata = segment.get("metadata")
        if isinstance(metadata, dict) and isinstance(metadata.get("caller"), dict):
            caller = metadata.get("caller")
    if isinstance(caller, dict) and caller:
        part["caller"] = clone_json_value(caller)

    return part


def _build_tool_call_payload_from_tool_use_part(part: dict[str, Any]) -> dict[str, Any] | None:
    tool_call_id = _normalize_tool_call_id(part.get("id") or part.get("tool_call_id"))
    tool_name = str(part.get("name") or "").strip()
    if not tool_call_id or not tool_name:
        return None
    payload = {
        "id": tool_call_id,
        "type": "function",
        "function": {
            "name": tool_name,
            "arguments": json.dumps(_normalize_tool_use_input(part.get("input")), ensure_ascii=False, sort_keys=True),
        },
    }
    thought_signature = part.get("thought_signature")
    if isinstance(thought_signature, str) and thought_signature:
        payload["thought_signature"] = thought_signature
    caller = part.get("caller")
    if isinstance(caller, dict) and caller:
        payload["caller"] = clone_json_value(caller)
    return payload


def _build_tool_row_from_tool_call_payload(
    *,
    tool_call: dict[str, Any],
    matched_log: dict[str, Any] | None,
) -> dict[str, Any] | None:
    tool_call_id = str(tool_call.get("id") or "").strip()
    if not tool_call_id:
        return None

    function_payload = tool_call.get("function") if isinstance(tool_call.get("function"), dict) else {}
    tool_name = str(function_payload.get("name") or tool_call.get("name") or "").strip() or "unknown"
    if matched_log is None:
        return None

    return {
        "role": "tool",
        "tool_call_id": tool_call_id,
        "name": tool_name,
        "content": normalize_tool_result_message_content(get_tool_result(matched_log)),
    }


def _find_matched_tool_log_for_tool_call(
    *,
    tool_call: dict[str, Any],
    tool_logs_by_id: dict[str, dict[str, Any]],
    tool_segments_for_rows: list[dict[str, Any]],
) -> dict[str, Any] | None:
    tool_call_id = _normalize_tool_call_id(tool_call.get("id"))
    matched_log = tool_logs_by_id.get(tool_call_id)
    if matched_log is not None:
        return matched_log

    # Tool names identify capabilities, not occurrences. A pending call must
    # never borrow an earlier call's result (including activation receipts).
    return None


def _build_tool_call_payload_from_log(tool_log: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(tool_log, dict):
        return None
    tool_call_id = str(tool_log.get("tool_call_id") or "").strip()
    tool_name = str(tool_log.get("tool_name") or tool_log.get("name") or "").strip()
    if not tool_call_id or not tool_name:
        return None
    payload: dict[str, Any] = {
        "id": tool_call_id,
        "type": "function",
        "function": {
            "name": tool_name,
            "arguments": json.dumps(_normalize_tool_use_input(get_tool_args(tool_log, default={})), ensure_ascii=False, sort_keys=True),
        },
    }
    thought_signature = _extract_segment_signature(tool_log, "thought_signature")
    if thought_signature:
        payload["thought_signature"] = thought_signature
    return payload


def _is_transcript_ready_tool_call_segment(segment: dict[str, Any]) -> bool:
    if is_progress_only_tool_activity_segment(segment):
        return False
    segment_type = str(segment.get("type") or "").strip().lower()
    if segment_type != _NATIVE_TOOL_CALL_SEGMENT_TYPE:
        return True
    return segment.get("result") is not None


def _extract_tool_calls_from_assistant_content(content: Any) -> list[dict[str, Any]]:
    tool_calls: list[dict[str, Any]] = []
    seen_tool_call_ids: set[str] = set()
    for part in to_content_parts(content):
        if not isinstance(part, dict):
            continue
        if str(part.get("type") or "").strip().lower() != "tool_use":
            continue
        tool_call = _build_tool_call_payload_from_tool_use_part(part)
        if tool_call is None:
            continue
        tool_call_id = _normalize_tool_call_id(tool_call.get("id"))
        if not tool_call_id or tool_call_id in seen_tool_call_ids:
            continue
        seen_tool_call_ids.add(tool_call_id)
        tool_calls.append(tool_call)
    return tool_calls


def _build_assistant_content_from_segments(
    *,
    cognitive_segments: list[dict[str, Any]] | None,
    require_resolved_tool_rows: bool = True,
) -> list[dict[str, Any]]:
    if not isinstance(cognitive_segments, list):
        return []

    assistant_content: list[dict[str, Any]] = []
    emitted_tool_use_ids: set[str] = set()
    resolved_tool_call_ids: set[str] = set()
    if require_resolved_tool_rows:
        resolved_tool_call_ids = {
            _normalize_tool_call_id(tool_log.get("tool_call_id"))
            for tool_log in extract_tool_segments_from_cognitive(cognitive_segments)
            if isinstance(tool_log, dict) and _normalize_tool_call_id(tool_log.get("tool_call_id"))
        }

    for segment in cognitive_segments:
        if not isinstance(segment, dict):
            continue

        segment_type = str(segment.get("type") or "").strip().lower()
        if segment_type == _THINKING_SEGMENT_TYPE:
            thought_text = _extract_segment_text(segment)
            signature = _extract_segment_signature(segment, "signature")
            thought_signature = _extract_segment_signature(segment, "thought_signature")
            if not thought_text and not signature and not thought_signature:
                continue
            thinking_part: dict[str, Any] = {"type": "thinking"}
            if thought_text:
                thinking_part["text"] = thought_text
            if signature:
                thinking_part["signature"] = signature
            if thought_signature:
                thinking_part["thought_signature"] = thought_signature
            assistant_content.append(thinking_part)
            continue

        if segment_type == _CONTENT_SEGMENT_TYPE:
            assistant_content.extend(_extract_segment_content_parts(segment))
            continue

        media_parts = _build_media_content_parts_from_segment(segment)
        if media_parts:
            assistant_content.extend(media_parts)
            continue

        if not is_tool_call_segment_type(segment_type):
            continue
        if not _is_transcript_ready_tool_call_segment(segment):
            continue

        tool_use_part = _build_tool_use_part_from_segment(segment)
        if tool_use_part is None:
            continue

        tool_call_id = _normalize_tool_call_id(tool_use_part.get("id"))
        if not tool_call_id:
            continue
        if require_resolved_tool_rows and tool_call_id not in resolved_tool_call_ids:
            continue
        if tool_call_id and tool_call_id in emitted_tool_use_ids:
            continue
        emitted_tool_use_ids.add(tool_call_id)
        assistant_content.append(tool_use_part)

    return assistant_content


def _has_non_text_assistant_parts(content_parts: list[dict[str, Any]]) -> bool:
    return any(
        isinstance(part, dict) and str(part.get("type") or "").strip().lower() != "text"
        for part in content_parts
    )


def _assistant_content_has_part_type(content_parts: list[dict[str, Any]], target_type: str) -> bool:
    normalized_target = target_type.strip().lower()
    return any(
        isinstance(part, dict) and str(part.get("type") or "").strip().lower() == normalized_target
        for part in content_parts
    )


def _assistant_content_has_text_parts(content_parts: list[dict[str, Any]]) -> bool:
    return any(
        isinstance(part, dict)
        and str(part.get("type") or "").strip().lower() == "text"
        and str(part.get("text") or "").strip()
        for part in content_parts
    )


def _filter_non_text_assistant_parts(content_parts: Any) -> list[dict[str, Any]]:
    if not isinstance(content_parts, list):
        return []
    return [
        clone_json_value(part)
        for part in content_parts
        if isinstance(part, dict) and str(part.get("type") or "").strip().lower() != "text"
    ]


def _has_non_tool_use_structured_parts(content_parts: list[dict[str, Any]]) -> bool:
    return any(
        isinstance(part, dict)
        and (part_type := str(part.get("type") or "").strip().lower())
        and part_type not in {"text", "tool_use"}
        for part in content_parts
    )


def _merge_segment_content_with_assistant_output(
    *,
    segment_content: list[dict[str, Any]],
    assistant_output_content: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    if not segment_content:
        return clone_json_value(assistant_output_content)
    if not assistant_output_content:
        return clone_json_value(segment_content)

    merged = clone_json_value(segment_content)
    seen_payloads: set[str] = set()
    for part in merged:
        if not isinstance(part, dict):
            continue
        try:
            seen_payloads.add(json.dumps(part, ensure_ascii=False, sort_keys=True))
        except (TypeError, ValueError):
            seen_payloads.add(repr(part))

    segment_text = extract_text(segment_content)
    output_text = extract_text(assistant_output_content)
    if output_text and output_text != segment_text:
        trailing_text = ""
        if segment_text and output_text.startswith(segment_text):
            trailing_text = output_text[len(segment_text) :]
        elif not segment_text:
            if _assistant_content_has_part_type(segment_content, "thinking"):
                trailing_text = output_text
            else:
                leading_text_parts = [
                    clone_json_value(part)
                    for part in assistant_output_content
                    if isinstance(part, dict)
                    and str(part.get("type") or "").strip().lower() == "text"
                    and str(part.get("text") or "").strip()
                ]
                if leading_text_parts:
                    merged = leading_text_parts + merged
        if trailing_text.strip():
            merged.append({"type": "text", "text": trailing_text})

    for part in assistant_output_content:
        if not isinstance(part, dict):
            continue
        part_type = str(part.get("type") or "").strip().lower()
        if part_type in {"text", "thinking", "tool_use"}:
            continue
        try:
            signature = json.dumps(part, ensure_ascii=False, sort_keys=True)
        except (TypeError, ValueError):
            signature = repr(part)
        if signature in seen_payloads:
            continue
        seen_payloads.add(signature)
        merged.append(clone_json_value(part))

    return merged


def _prune_empty_text_parts(content_parts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        part
        for part in content_parts
        if not (
            isinstance(part, dict)
            and str(part.get("type") or "").strip().lower() == "text"
            and not str(part.get("text") or "").strip()
            and not part.get("thought_signature")
            and not part.get("signature")
        )
    ]


def _is_thinking_content_part(part: Any) -> bool:
    return isinstance(part, dict) and str(part.get("type") or "").strip().lower() == _THINKING_SEGMENT_TYPE


def _is_tool_interleaving_content_part(part: Any) -> bool:
    if not isinstance(part, dict):
        return False
    part_type = str(part.get("type") or "").strip().lower()
    return part_type in {
        "tool_use",
        "executable_code",
        "code_execution_result",
        "function_call",
        "function_response",
    }


def _is_visible_text_content_part(part: Any) -> bool:
    if not isinstance(part, dict):
        return bool(str(part or "").strip())
    part_type = str(part.get("type") or "").strip().lower()
    return part_type == "text" and bool(extract_text(part.get("text")).strip())


def _normalize_assistant_content_part_order(content: Any) -> Any:
    """Keep late provider thinking before final text without crossing tool boundaries.

    Gemini/OpenAI can occasionally attach a reasoning/thinking part after a final
    visible text part. That local repair is safe only for text-only assistant rows.
    Tool interleaving is itself semantic order, so thinking must not be hoisted
    across tool_use/function-call parts.
    """
    if not isinstance(content, list):
        return content

    parts = _prune_empty_text_parts(clone_json_value(content))
    if any(_is_tool_interleaving_content_part(part) for part in parts):
        return parts

    seen_visible_text = False
    has_post_output_thinking = False
    for part in parts:
        if _is_thinking_content_part(part):
            if seen_visible_text:
                has_post_output_thinking = True
                break
            continue
        if _is_visible_text_content_part(part):
            seen_visible_text = True

    if not has_post_output_thinking:
        return parts

    thinking_parts = [part for part in parts if _is_thinking_content_part(part)]
    non_thinking_parts = [part for part in parts if not _is_thinking_content_part(part)]
    return [*thinking_parts, *non_thinking_parts]


def _normalize_canonical_role(message: dict[str, Any]) -> str:
    return str(message.get("role") or "").strip().lower()


def _content_part_signature(part: Any) -> str:
    try:
        return json.dumps(part, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        return repr(part)


def _non_empty_string(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _infer_thinking_part_provider(part: dict[str, Any]) -> str | None:
    provider = _non_empty_string(part.get("provider"))
    if provider:
        return provider
    if part.get("openai_input_item_type") or part.get("encrypted_content"):
        return "openai"
    if part.get("thought_signature"):
        return "google"
    if part.get("signature"):
        return "anthropic"
    return None


def _hash_provider_blob(value: Any) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _build_provider_thinking_provenance(part: dict[str, Any], *, part_index: int) -> dict[str, Any] | None:
    provider = _infer_thinking_part_provider(part)
    native_fields: dict[str, Any] = {}

    for source_key, target_key in (
        ("openai_input_item_type", "item_type"),
        ("id", "output_item_id"),
        ("openai_response_id", "response_id"),
        ("response_id", "response_id"),
        ("openai_message_id", "message_id"),
        ("status", "status"),
        ("signature", "signature"),
        ("thought_signature", "thought_signature"),
    ):
        value = _non_empty_string(part.get(source_key))
        if value:
            native_fields[target_key] = value

    encrypted_hash = _hash_provider_blob(part.get("encrypted_content"))
    if encrypted_hash:
        native_fields["encrypted_content_sha256"] = encrypted_hash

    if provider is None and not native_fields:
        return None

    provenance: dict[str, Any] = {
        "source": "provider_assistant_output",
        "part_index": part_index,
    }
    if provider:
        provenance["provider"] = provider
    provenance.update(native_fields)
    return provenance


def _with_provider_thinking_provenance(part: dict[str, Any], *, part_index: int) -> dict[str, Any]:
    normalized = clone_json_value(part)
    existing_provenance = normalized.get(_PROVIDER_PROVENANCE_KEY)
    if isinstance(existing_provenance, dict) and existing_provenance:
        return normalized
    provenance = _build_provider_thinking_provenance(normalized, part_index=part_index)
    if provenance:
        normalized[_PROVIDER_PROVENANCE_KEY] = provenance
    return normalized


def _with_provider_thinking_provenance_for_content_parts(
    content_parts: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    return [
        _with_provider_thinking_provenance(part, part_index=part_index)
        if _is_thinking_content_part(part)
        else clone_json_value(part)
        for part_index, part in enumerate(content_parts)
    ]


def _provider_provenance_identity(part: Any) -> tuple[str, str, str] | None:
    if not isinstance(part, dict):
        return None
    provenance = part.get(_PROVIDER_PROVENANCE_KEY)
    if not isinstance(provenance, dict):
        return None

    provider = _non_empty_string(provenance.get("provider")) or ""
    for key in (
        "output_item_id",
        "message_id",
        "signature",
        "thought_signature",
        "encrypted_content_sha256",
    ):
        value = _non_empty_string(provenance.get(key))
        if value:
            return (key, value, provider)

    response_id = _non_empty_string(provenance.get("response_id"))
    part_index = provenance.get("part_index")
    if response_id and isinstance(part_index, int):
        return ("response_part", f"{response_id}:{part_index}", provider)
    return None


def _native_signature_identity(part: Any) -> tuple[str, str, str] | None:
    if not isinstance(part, dict):
        return None
    provider = _infer_thinking_part_provider(part) or ""
    for key in ("signature", "thought_signature"):
        value = _non_empty_string(part.get(key))
        if value:
            return (key, value, provider)
    encrypted_hash = _hash_provider_blob(part.get("encrypted_content"))
    if encrypted_hash:
        return ("encrypted_content_sha256", encrypted_hash, provider)
    item_type = _non_empty_string(part.get("openai_input_item_type"))
    item_id = _non_empty_string(part.get("id"))
    if item_type and item_id:
        return ("output_item_id", item_id, provider or "openai")
    return None


def _provider_native_identities_match(
    left_identity: tuple[str, str, str],
    right_identity: tuple[str, str, str],
) -> bool | None:
    left_key, left_value, left_provider = left_identity
    right_key, right_value, right_provider = right_identity
    if left_key != right_key:
        return None
    if left_value != right_value:
        if left_key == "response_part":
            return None
        return False
    if left_provider and right_provider and left_provider != right_provider:
        return False
    return True


def _extract_thinking_part_text(part: Any) -> str:
    if not isinstance(part, dict):
        return ""
    for key in ("thinking", "text", "content", "output", "message"):
        candidate = part.get(key)
        if candidate in (None, "", []):
            continue
        if isinstance(candidate, str):
            return candidate
        extracted = extract_text(candidate)
        if extracted:
            return extracted
    return ""


def _normalize_thinking_text_for_compare(text: str) -> str:
    return " ".join(re.sub(r"[^0-9A-Za-z가-힣]+", " ", text.lower()).split())


def _thinking_heading_key(text: str) -> str:
    first_line = next((line.strip() for line in text.splitlines() if line.strip()), "")
    heading_match = re.match(r"^\*\*(.+?)\*\*$", first_line)
    if heading_match:
        return _normalize_thinking_text_for_compare(heading_match.group(1))
    return ""


def _thinking_heading_sequence(text: str) -> list[str]:
    headings: list[str] = []
    for line in text.splitlines():
        heading_match = re.match(r"^\s*\*\*(.+?)\*\*\s*$", line.strip())
        if not heading_match:
            continue
        heading = _normalize_thinking_text_for_compare(heading_match.group(1))
        if heading:
            headings.append(heading)
    return headings


def _thinking_parts_are_semantic_duplicates(left: Any, right: Any) -> bool:
    left_provider_identity = _provider_provenance_identity(left)
    right_provider_identity = _provider_provenance_identity(right)
    if left_provider_identity and right_provider_identity:
        identity_match = _provider_native_identities_match(left_provider_identity, right_provider_identity)
        if identity_match is not None:
            return identity_match

    left_native_identity = _native_signature_identity(left)
    right_native_identity = _native_signature_identity(right)
    for left_identity, right_identity in (
        (left_provider_identity, right_native_identity),
        (left_native_identity, right_provider_identity),
        (left_native_identity, right_native_identity),
    ):
        if left_identity and right_identity:
            identity_match = _provider_native_identities_match(left_identity, right_identity)
            if identity_match is not None:
                return identity_match

    if _content_part_signature(left) == _content_part_signature(right):
        return True

    left_text = _extract_thinking_part_text(left)
    right_text = _extract_thinking_part_text(right)
    if not left_text or not right_text:
        return False

    left_heading = _thinking_heading_key(left_text)
    right_heading = _thinking_heading_key(right_text)
    if left_heading and left_heading == right_heading:
        return True

    left_headings = _thinking_heading_sequence(left_text)
    right_headings = _thinking_heading_sequence(right_text)
    if left_headings and right_headings and left_headings == right_headings:
        return True

    left_normalized = _normalize_thinking_text_for_compare(left_text)
    right_normalized = _normalize_thinking_text_for_compare(right_text)
    if not left_normalized or not right_normalized:
        return False
    if left_normalized == right_normalized:
        return True
    if min(len(left_normalized), len(right_normalized)) >= 80 and (
        left_normalized in right_normalized or right_normalized in left_normalized
    ):
        return True

    left_tokens = set(left_normalized.split())
    right_tokens = set(right_normalized.split())
    min_token_count = min(len(left_tokens), len(right_tokens))
    if min_token_count >= 8 and len(left_tokens & right_tokens) / min_token_count >= 0.75:
        return True

    if min(len(left_normalized), len(right_normalized)) < 80:
        return False

    return SequenceMatcher(None, left_normalized, right_normalized).ratio() >= 0.82


def _thinking_part_has_provider_continuity(part: Any) -> bool:
    return (
        _provider_provenance_identity(part) is not None
        or _native_signature_identity(part) is not None
        or (isinstance(part, dict) and isinstance(part.get("data"), str) and bool(str(part.get("data")).strip()))
    )


def _select_preferred_thinking_part(existing: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
    existing_text = _extract_thinking_part_text(existing)
    candidate_text = _extract_thinking_part_text(candidate)
    if _thinking_part_has_provider_continuity(candidate) or len(candidate_text) >= len(existing_text):
        preferred = clone_json_value(candidate)
        secondary = existing
    else:
        preferred = clone_json_value(existing)
        secondary = candidate

    for key in ("signature", "thought_signature", "data"):
        if preferred.get(key) in (None, "") and isinstance(secondary.get(key), str) and secondary.get(key):
            preferred[key] = secondary[key]
    if (
        isinstance(secondary.get(_PROVIDER_PROVENANCE_KEY), dict)
        and not isinstance(preferred.get(_PROVIDER_PROVENANCE_KEY), dict)
    ):
        preferred[_PROVIDER_PROVENANCE_KEY] = clone_json_value(secondary[_PROVIDER_PROVENANCE_KEY])
    return preferred


def _dedupe_semantic_thinking_content_parts(content_parts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not content_parts:
        return []

    deduped: list[dict[str, Any]] = []
    current_span_thinking_indexes: list[int] = []

    for part in content_parts:
        if not isinstance(part, dict):
            continue

        candidate = clone_json_value(part)
        if not _is_thinking_content_part(candidate):
            deduped.append(candidate)
            if _is_tool_interleaving_content_part(candidate):
                current_span_thinking_indexes = []
            continue

        matched_index: int | None = None
        for existing_index in reversed(current_span_thinking_indexes):
            existing_part = deduped[existing_index]
            if _thinking_parts_are_semantic_duplicates(existing_part, candidate):
                matched_index = existing_index
                break

        if matched_index is None:
            current_span_thinking_indexes.append(len(deduped))
            deduped.append(candidate)
            continue

        deduped[matched_index] = _select_preferred_thinking_part(
            deduped[matched_index],
            candidate,
        )

    return deduped


def _merge_assistant_output_thinking_into_grouped_transcript(
    *,
    transcript: list[dict[str, Any]],
    assistant_output_content: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    thinking_parts = [
        _with_provider_thinking_provenance(part, part_index=part_index)
        for part_index, part in enumerate(_dedupe_semantic_thinking_content_parts(assistant_output_content))
        if _is_thinking_content_part(part)
    ]
    if not thinking_parts:
        return transcript

    merged_transcript = clone_json_value(transcript)
    unmatched_thinking_parts: list[dict[str, Any]] = []
    matched_positions: set[tuple[int, int]] = set()

    for candidate_part in thinking_parts:
        match_position: tuple[int, int] | None = None
        for row_index, row in enumerate(merged_transcript):
            if not isinstance(row, dict) or _normalize_canonical_role(row) != "assistant":
                continue
            content = row.get("content")
            if not isinstance(content, list):
                continue
            for part_index, existing_part in enumerate(content):
                if (row_index, part_index) in matched_positions:
                    continue
                if not _is_thinking_content_part(existing_part):
                    continue
                if _thinking_parts_are_semantic_duplicates(existing_part, candidate_part):
                    match_position = (row_index, part_index)
                    break
            if match_position is not None:
                break

        if match_position is None:
            unmatched_thinking_parts.append(candidate_part)
            continue

        row_index, part_index = match_position
        content = merged_transcript[row_index].get("content")
        if isinstance(content, list) and isinstance(content[part_index], dict):
            content[part_index] = _select_preferred_thinking_part(content[part_index], candidate_part)
            matched_positions.add(match_position)

    if not unmatched_thinking_parts:
        return merged_transcript

    output_text = extract_text(assistant_output_content).strip()
    target_index: int | None = None
    for idx, row in enumerate(merged_transcript):
        if not isinstance(row, dict) or _normalize_canonical_role(row) != "assistant":
            continue
        row_text = extract_text(row.get("content")).strip()
        if output_text and row_text == output_text:
            target_index = idx
            break
        if target_index is None and row_text:
            target_index = idx
    if target_index is None:
        return transcript

    target_row = merged_transcript[target_index]
    content = target_row.get("content")
    content_parts = content if isinstance(content, list) else to_content_parts(content)
    insert_at = 0
    for idx, part in enumerate(content_parts):
        if _is_visible_text_content_part(part):
            insert_at = idx
            break
    target_row["content"] = _normalize_assistant_content_part_order(
        [
            *clone_json_value(content_parts[:insert_at]),
            *clone_json_value(unmatched_thinking_parts),
            *clone_json_value(content_parts[insert_at:]),
        ]
    )
    return merged_transcript


def _normalize_tool_call_id(value: Any) -> str:
    return str(value or "").strip()


def _canonical_tool_use_signature(*, tool_name: Any, tool_args: Any) -> str:
    normalized_name = str(tool_name or "").strip()
    normalized_args = _normalize_tool_use_input(tool_args)
    try:
        args_signature = json.dumps(normalized_args, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        args_signature = "{}"
    return f"{normalized_name}:{args_signature}"


def _collect_assistant_tool_use_signature_inputs(
    message: dict[str, Any],
) -> dict[str, list[tuple[Any, Any]]]:
    """Collect ``(tool_name, tool_args)`` pairs per tool_call_id.

    Building the canonical signature string clones the arguments and serializes
    them with ``json.dumps``.  The replay guard only compares signatures when a
    later assistant row reuses an already-closed tool_call_id, which never
    happened on the real journals, so that work is deferred to the caller.
    """
    inputs_by_id: dict[str, list[tuple[Any, Any]]] = {}

    def remember(tool_call_id: Any, *, tool_name: Any, tool_args: Any) -> None:
        normalized_id = _normalize_tool_call_id(tool_call_id)
        if not normalized_id:
            return
        inputs_by_id.setdefault(normalized_id, []).append((tool_name, tool_args))

    raw_tool_calls = message.get("tool_calls")
    if isinstance(raw_tool_calls, list):
        for tool_call in raw_tool_calls:
            if not isinstance(tool_call, dict):
                continue
            function_payload = tool_call.get("function") if isinstance(tool_call.get("function"), dict) else {}
            tool_name = function_payload.get("name") or tool_call.get("name")
            tool_args = function_payload.get("arguments") if function_payload else tool_call.get("args") or tool_call.get("input")
            remember(tool_call.get("id") or tool_call.get("tool_call_id"), tool_name=tool_name, tool_args=tool_args)

    for part in to_content_parts(message.get("content")):
        if not isinstance(part, dict):
            continue
        if str(part.get("type") or "").strip().lower() != "tool_use":
            continue
        remember(
            part.get("id") or part.get("tool_use_id") or part.get("tool_call_id"),
            tool_name=part.get("name"),
            tool_args=part.get("input"),
        )

    return inputs_by_id


def _signature_set_from_inputs(inputs: list[tuple[Any, Any]]) -> set[str]:
    return {
        _canonical_tool_use_signature(tool_name=tool_name, tool_args=tool_args)
        for tool_name, tool_args in inputs
    }


def _collect_assistant_tool_use_signatures(message: dict[str, Any]) -> dict[str, set[str]]:
    return {
        tool_call_id: _signature_set_from_inputs(inputs)
        for tool_call_id, inputs in _collect_assistant_tool_use_signature_inputs(message).items()
    }


def _assistant_row_has_only_tool_use_content(message: dict[str, Any]) -> bool:
    parts = to_content_parts(message.get("content"))
    if not parts:
        return False

    has_tool_use = False
    for part in parts:
        if not isinstance(part, dict):
            return False
        part_type = str(part.get("type") or "").strip().lower()
        if part_type == "tool_use":
            has_tool_use = True
            continue
        if (
            part_type == "text"
            and not extract_text(part.get("text")).strip()
            and not part.get("signature")
            and not part.get("thought_signature")
        ):
            continue
        return False
    return has_tool_use


def _dedupe_replayed_tool_turns(transcript: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop replayed assistant/tool pairs that reuse an already-resolved tool_call_id.

    Google/Gemini thinking/function-call streams can surface a provider replay of the
    previous function_call after its function_response has already been incorporated.
    A repeated tool_call_id does not represent a new canonical tool turn; if the
    repeated assistant row contains only that already-seen tool_use, keep the first
    closed tool turn and suppress the replay pair.
    """
    if not transcript:
        return transcript

    deduped: list[dict[str, Any]] = []
    seen_tool_rows: set[str] = set()
    seen_signature_inputs_by_id: dict[str, list[tuple[Any, Any]]] = {}
    skip_duplicate_tool_rows_for_ids: set[str] = set()

    for item in transcript:
        role = _normalize_canonical_role(item)
        if role == "assistant":
            tool_call_ids = _extract_assistant_tool_call_ids(item)
            current_inputs = _collect_assistant_tool_use_signature_inputs(item)
            replays_closed_tool_turn = bool(tool_call_ids) and _assistant_row_has_only_tool_use_content(item)
            if replays_closed_tool_turn:
                for tool_call_id in tool_call_ids:
                    if tool_call_id not in seen_tool_rows and tool_call_id not in seen_signature_inputs_by_id:
                        replays_closed_tool_turn = False
                        break
                    current_for_id = _signature_set_from_inputs(current_inputs.get(tool_call_id) or [])
                    seen_for_id = _signature_set_from_inputs(
                        seen_signature_inputs_by_id.get(tool_call_id) or []
                    )
                    if current_for_id and seen_for_id and not current_for_id.issubset(seen_for_id):
                        replays_closed_tool_turn = False
                        break
            if replays_closed_tool_turn:
                skip_duplicate_tool_rows_for_ids.update(tool_call_ids)
                logger.warning(
                    "[TerminalProcessors] Suppressed replayed canonical assistant tool_use row(s): tool_call_ids=%s",
                    sorted(tool_call_ids),
                )
                continue

            deduped.append(item)
            for tool_call_id, inputs in current_inputs.items():
                seen_signature_inputs_by_id.setdefault(tool_call_id, []).extend(inputs)
            continue

        if role == "tool":
            tool_call_id = _normalize_tool_call_id(item.get("tool_call_id"))
            if tool_call_id and tool_call_id in skip_duplicate_tool_rows_for_ids and tool_call_id in seen_tool_rows:
                skip_duplicate_tool_rows_for_ids.discard(tool_call_id)
                logger.warning(
                    "[TerminalProcessors] Suppressed replayed canonical tool row: tool_call_id=%s",
                    tool_call_id,
                )
                continue
            deduped.append(item)
            if tool_call_id:
                seen_tool_rows.add(tool_call_id)
            continue

        deduped.append(item)

    return deduped


def normalize_canonical_turn_transcript(
    canonical_turn_transcript: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    if canonical_turn_transcript is not None:
        record_path_usage(
            "transcript_repair_synthesis_invocation",
            "terminal_processors.normalize_canonical_turn_transcript",
            detail="called",
        )
    if not isinstance(canonical_turn_transcript, list):
        return []

    filtered: list[dict[str, Any]] = []
    for item in canonical_turn_transcript:
        if not isinstance(item, dict):
            continue
        role = _normalize_canonical_role(item)
        if role not in {"assistant", "tool"}:
            continue
        normalized_item = clone_json_value(item)
        normalized_item["role"] = role
        if role == "assistant":
            normalized_item["content"] = _normalize_assistant_content_part_order(normalized_item.get("content"))
        if role == "tool":
            normalized_item["content"] = normalize_tool_result_message_content(normalized_item.get("content"))
        metadata = normalized_item.get("metadata")
        if isinstance(metadata, dict):
            # normalized_item is already a private deep copy (clone_json_value
            # above), so its metadata subtree is owned here. Cloning it a second
            # time doubled the per-item copy cost on cumulative stream-progress
            # transcripts (238 items: 1.7ms item clone vs 0.8ms metadata clone).
            normalized_metadata = metadata
            strip_keys = _CANONICAL_TURN_ROW_METADATA_STRIP_KEYS
            if role == "tool":
                strip_keys = strip_keys - _CANONICAL_TURN_TOOL_ERROR_METADATA_KEYS
            for key in strip_keys:
                normalized_metadata.pop(key, None)
            if normalized_metadata:
                normalized_item["metadata"] = normalized_metadata
            else:
                normalized_item.pop("metadata", None)
        filtered.append(normalized_item)

    if filtered and _normalize_canonical_role(filtered[0]) == "assistant":
        return _dedupe_replayed_tool_turns(filtered)
    return []



def _extract_embedded_tool_use_ids(content: Any) -> list[str]:
    if not isinstance(content, list):
        return []

    tool_use_ids: list[str] = []
    seen_ids: set[str] = set()
    for part in content:
        if not isinstance(part, dict):
            continue
        if str(part.get("type") or "").strip().lower() != "tool_use":
            continue
        tool_use_id = _normalize_tool_call_id(part.get("id") or part.get("tool_use_id") or part.get("tool_call_id"))
        if not tool_use_id or tool_use_id in seen_ids:
            continue
        seen_ids.add(tool_use_id)
        tool_use_ids.append(tool_use_id)
    return tool_use_ids


def _extract_assistant_tool_call_ids(message: dict[str, Any]) -> list[str]:
    tool_call_ids: list[str] = []
    seen_ids: set[str] = set()

    raw_tool_calls = message.get("tool_calls")
    if isinstance(raw_tool_calls, list):
        for tool_call in raw_tool_calls:
            if not isinstance(tool_call, dict):
                continue
            tool_call_id = _normalize_tool_call_id(tool_call.get("id") or tool_call.get("tool_call_id"))
            if not tool_call_id or tool_call_id in seen_ids:
                continue
            seen_ids.add(tool_call_id)
            tool_call_ids.append(tool_call_id)

    for tool_use_id in _extract_embedded_tool_use_ids(message.get("content")):
        if tool_use_id in seen_ids:
            continue
        seen_ids.add(tool_use_id)
        tool_call_ids.append(tool_use_id)

    return tool_call_ids


def _extract_tool_row_ids(transcript: list[dict[str, Any]]) -> list[str]:
    tool_row_ids: list[str] = []
    seen_ids: set[str] = set()
    for item in transcript:
        if _normalize_canonical_role(item) != "tool":
            continue
        tool_call_id = _normalize_tool_call_id(item.get("tool_call_id"))
        if not tool_call_id or tool_call_id in seen_ids:
            continue
        seen_ids.add(tool_call_id)
        tool_row_ids.append(tool_call_id)
    return tool_row_ids


def _estimate_payload_size(value: Any) -> int:
    try:
        return len(json.dumps(value, ensure_ascii=False, sort_keys=True))
    except Exception:
        return len(str(value or ""))


def _payloads_equal(left: Any, right: Any) -> bool:
    try:
        return json.dumps(left, ensure_ascii=False, sort_keys=True) == json.dumps(right, ensure_ascii=False, sort_keys=True)
    except Exception:
        return left == right


def _assistant_content_should_refresh(
    *,
    existing_content: Any,
    synthesized_content: Any,
) -> bool:
    if _payloads_equal(existing_content, synthesized_content):
        return False
    if synthesized_content in (None, "", []):
        return False
    existing_text_len = len(extract_text(existing_content).strip())
    synthesized_text_len = len(extract_text(synthesized_content).strip())
    if existing_content in (None, "", []):
        return True
    if synthesized_text_len > existing_text_len:
        return True
    if synthesized_text_len == existing_text_len:
        if extract_text(existing_content).strip() != extract_text(synthesized_content).strip():
            return True
        return _estimate_payload_size(synthesized_content) > _estimate_payload_size(existing_content)
    if existing_text_len != 0 or synthesized_text_len != 0:
        return False
    return _estimate_payload_size(synthesized_content) >= _estimate_payload_size(existing_content)


def _merge_assistant_content(
    *,
    existing_content: Any,
    synthesized_content: Any,
) -> Any:
    if not _assistant_content_should_refresh(
        existing_content=existing_content,
        synthesized_content=synthesized_content,
    ):
        return clone_json_value(existing_content)
    return clone_json_value(synthesized_content)


def _tool_call_is_richer(
    *,
    existing_tool_call: dict[str, Any],
    synthesized_tool_call: dict[str, Any],
) -> bool:
    if _payloads_equal(existing_tool_call, synthesized_tool_call):
        return False
    return _estimate_payload_size(synthesized_tool_call) > _estimate_payload_size(existing_tool_call)


def _tool_call_should_refresh_for_merge(
    *,
    existing_tool_call: dict[str, Any],
    synthesized_tool_call: dict[str, Any],
) -> bool:
    return not _payloads_equal(existing_tool_call, synthesized_tool_call)


def _merge_tool_call_payloads(
    *,
    existing_tool_call: dict[str, Any] | None,
    synthesized_tool_call: dict[str, Any],
) -> dict[str, Any]:
    if not isinstance(existing_tool_call, dict):
        return clone_json_value(synthesized_tool_call)
    if not _tool_call_should_refresh_for_merge(
        existing_tool_call=existing_tool_call,
        synthesized_tool_call=synthesized_tool_call,
    ):
        return clone_json_value(existing_tool_call)

    merged_tool_call = clone_json_value(existing_tool_call)
    for key, value in synthesized_tool_call.items():
        if key == "function" and isinstance(value, dict):
            merged_function = (
                clone_json_value(merged_tool_call.get("function"))
                if isinstance(merged_tool_call.get("function"), dict)
                else {}
            )
            merged_function.update(clone_json_value(value))
            merged_tool_call["function"] = merged_function
            continue
        merged_tool_call[key] = clone_json_value(value)
    return merged_tool_call


def _merge_assistant_tool_calls(
    *,
    existing_tool_calls: Any,
    synthesized_tool_calls: Any,
) -> list[dict[str, Any]] | None:
    if not isinstance(existing_tool_calls, list) and not isinstance(synthesized_tool_calls, list):
        return None

    existing_items = [
        clone_json_value(candidate)
        for candidate in existing_tool_calls or []
        if isinstance(candidate, dict)
    ]
    existing_indexes_by_id: dict[str, list[int]] = {}
    for existing_index, candidate in enumerate(existing_items):
        tool_call_id = _normalize_tool_call_id(candidate.get("id") or candidate.get("tool_call_id"))
        if tool_call_id:
            existing_indexes_by_id.setdefault(tool_call_id, []).append(existing_index)

    merged_tool_calls: list[dict[str, Any]] = []
    consumed_existing_indexes: set[int] = set()
    synthesized_occurrence_counts: dict[str, int] = {}
    for synthesized_candidate in synthesized_tool_calls or []:
        if not isinstance(synthesized_candidate, dict):
            continue
        tool_call_id = _normalize_tool_call_id(
            synthesized_candidate.get("id") or synthesized_candidate.get("tool_call_id")
        )
        occurrence_index = synthesized_occurrence_counts.get(tool_call_id, 0)
        matching_existing_indexes = existing_indexes_by_id.get(tool_call_id, [])
        existing_index = (
            matching_existing_indexes[occurrence_index]
            if tool_call_id and occurrence_index < len(matching_existing_indexes)
            else None
        )
        merged_tool_calls.append(
            _merge_tool_call_payloads(
                existing_tool_call=(
                    existing_items[existing_index]
                    if existing_index is not None
                    else None
                ),
                synthesized_tool_call=synthesized_candidate,
            )
        )
        if tool_call_id:
            synthesized_occurrence_counts[tool_call_id] = occurrence_index + 1
        if existing_index is not None:
            consumed_existing_indexes.add(existing_index)

    for existing_index, existing_candidate in enumerate(existing_items):
        if existing_index not in consumed_existing_indexes:
            merged_tool_calls.append(clone_json_value(existing_candidate))
    return merged_tool_calls or None


def collect_unresolved_tool_turn_ids(
    canonical_turn_transcript: list[dict[str, Any]] | None,
    *,
    already_normalized: bool = False,
) -> list[str]:
    # Callers that hand over a transcript produced by
    # normalize_canonical_turn_transcript (or an equivalent rebuild) skip the
    # second pass: normalizing is idempotent, and on recovery it ran 61 times
    # over 6 executions for 442ms of pure no-op work.
    transcript = (
        canonical_turn_transcript
        if already_normalized and isinstance(canonical_turn_transcript, list)
        else normalize_canonical_turn_transcript(canonical_turn_transcript)
    )
    if not transcript:
        return []

    unresolved_tool_call_ids: list[str] = []
    pending_tool_call_ids: set[str] = set()
    for item in transcript:
        role = _normalize_canonical_role(item)
        if role == "assistant":
            for tool_call_id in _extract_assistant_tool_call_ids(item):
                if tool_call_id in pending_tool_call_ids:
                    continue
                pending_tool_call_ids.add(tool_call_id)
                unresolved_tool_call_ids.append(tool_call_id)
            continue
        if role != "tool":
            continue
        tool_call_id = _normalize_tool_call_id(item.get("tool_call_id"))
        if tool_call_id and tool_call_id in pending_tool_call_ids:
            pending_tool_call_ids.remove(tool_call_id)
            unresolved_tool_call_ids = [
                pending_id for pending_id in unresolved_tool_call_ids if pending_id != tool_call_id
            ]
    return unresolved_tool_call_ids


def _transcript_has_pending_tool_rows(
    transcript: list[dict[str, Any]],
    *,
    already_normalized: bool = False,
) -> bool:
    return bool(
        collect_unresolved_tool_turn_ids(transcript, already_normalized=already_normalized)
    )


def _strip_unresolved_tool_turns_from_transcript(
    canonical_turn_transcript: list[dict[str, Any]] | None,
    *,
    repair_source: str = "completed_candidate",
) -> list[dict[str, Any]]:
    transcript = normalize_canonical_turn_transcript(canonical_turn_transcript)
    if not transcript:
        return []

    future_tool_row_counts: dict[str, int] = {}
    unresolved_by_index: dict[int, set[str]] = {}

    for idx in range(len(transcript) - 1, -1, -1):
        item = transcript[idx]
        role = _normalize_canonical_role(item)
        if role == "tool":
            tool_call_id = _normalize_tool_call_id(item.get("tool_call_id"))
            if tool_call_id:
                future_tool_row_counts[tool_call_id] = future_tool_row_counts.get(tool_call_id, 0) + 1
            continue
        if role != "assistant":
            continue

        unresolved_ids: set[str] = set()
        for tool_call_id in _extract_assistant_tool_call_ids(item):
            available_count = future_tool_row_counts.get(tool_call_id, 0)
            if available_count > 0:
                future_tool_row_counts[tool_call_id] = available_count - 1
                continue
            unresolved_ids.add(tool_call_id)
        if unresolved_ids:
            unresolved_by_index[idx] = unresolved_ids

    if not unresolved_by_index:
        return transcript

    stripped: list[dict[str, Any]] = []
    stripped_ids: set[str] = set()
    for idx, item in enumerate(transcript):
        role = _normalize_canonical_role(item)
        if role != "assistant" or idx not in unresolved_by_index:
            stripped.append(clone_json_value(item))
            continue

        unresolved_ids = unresolved_by_index[idx]
        stripped_ids.update(unresolved_ids)
        next_item = clone_json_value(item)

        raw_tool_calls = next_item.get("tool_calls")
        if isinstance(raw_tool_calls, list):
            kept_tool_calls = [
                clone_json_value(tool_call)
                for tool_call in raw_tool_calls
                if not (
                    isinstance(tool_call, dict)
                    and _normalize_tool_call_id(tool_call.get("id") or tool_call.get("tool_call_id"))
                    in unresolved_ids
                )
            ]
            next_item["tool_calls"] = kept_tool_calls or None

        content = next_item.get("content")
        if isinstance(content, list):
            kept_content: list[dict[str, Any]] = []
            for part in content:
                if not isinstance(part, dict):
                    continue
                part_type = str(part.get("type") or "").strip().lower()
                part_tool_id = _normalize_tool_call_id(
                    part.get("id") or part.get("tool_call_id") or part.get("tool_use_id")
                )
                if part_type == "tool_use" and part_tool_id in unresolved_ids:
                    continue
                kept_content.append(clone_json_value(part))
            next_item["content"] = kept_content

        if next_item.get("content") or next_item.get("tool_calls"):
            stripped.append(next_item)

    while stripped and _normalize_canonical_role(stripped[0]) != "assistant":
        stripped.pop(0)

    if stripped_ids:
        log = logger.warning if repair_source == "completed_candidate" else logger.info
        log(
            "[TerminalProcessors] Repaired unresolved canonical tool turn(s) from %s: %s",
            repair_source,
            sorted(stripped_ids),
        )
    return stripped


def _collect_tool_row_ids(tool_rows: list[dict[str, Any]]) -> set[str]:
    return {
        _normalize_tool_call_id(tool_row.get("tool_call_id"))
        for tool_row in tool_rows
        if isinstance(tool_row, dict) and _normalize_tool_call_id(tool_row.get("tool_call_id"))
    }


def _filter_tool_calls_to_resolved_rows(
    tool_calls_for_db: list[dict[str, Any]],
    resolved_tool_call_ids: set[str],
) -> list[dict[str, Any]]:
    if not tool_calls_for_db or not resolved_tool_call_ids:
        return []
    return [
        clone_json_value(tool_call)
        for tool_call in tool_calls_for_db
        if isinstance(tool_call, dict)
        and _normalize_tool_call_id(tool_call.get("id") or tool_call.get("tool_call_id")) in resolved_tool_call_ids
    ]


def _filter_assistant_content_to_resolved_tool_turns(
    content_parts: list[dict[str, Any]],
    resolved_tool_call_ids: set[str],
) -> list[dict[str, Any]]:
    filtered: list[dict[str, Any]] = []
    for part in content_parts:
        if not isinstance(part, dict):
            continue
        part_type = str(part.get("type") or "").strip().lower()
        if part_type != "tool_use":
            filtered.append(clone_json_value(part))
            continue
        tool_call_id = _normalize_tool_call_id(part.get("id") or part.get("tool_call_id") or part.get("tool_use_id"))
        if tool_call_id and tool_call_id in resolved_tool_call_ids:
            filtered.append(clone_json_value(part))
    return filtered


def _tool_row_should_be_filled(
    *,
    existing_row: dict[str, Any],
    synthesized_row: dict[str, Any],
) -> bool:
    authoritative, authoritative_content = select_authoritative_tool_content(
        existing_row=existing_row,
        incoming_row=synthesized_row,
    )
    if authoritative:
        return not _payloads_equal(existing_row.get("content"), authoritative_content)
    if not _has_visible_content(existing_row.get("content")) and _has_visible_content(synthesized_row.get("content")):
        return True
    return _estimate_payload_size(synthesized_row.get("content")) > _estimate_payload_size(existing_row.get("content"))


def _tool_row_should_refresh_for_merge(
    *,
    existing_row: dict[str, Any],
    synthesized_row: dict[str, Any],
) -> bool:
    authoritative, authoritative_content = select_authoritative_tool_content(
        existing_row=existing_row,
        incoming_row=synthesized_row,
    )
    if authoritative:
        return not _payloads_equal(existing_row.get("content"), authoritative_content)
    if _payloads_equal(existing_row.get("content"), synthesized_row.get("content")):
        return False
    if synthesized_row.get("content") in (None, "", []):
        return False
    return True


def _should_supplement_existing_transcript(
    *,
    existing_transcript: list[dict[str, Any]],
    synthesized_transcript: list[dict[str, Any]],
) -> bool:
    if not existing_transcript or not synthesized_transcript:
        return False

    # Every caller passes normalized_existing_transcript (build_canonical_turn_transcript
    # normalizes the existing transcript before it reaches this helper).
    if _transcript_has_pending_tool_rows(existing_transcript, already_normalized=True):
        return True

    if len(synthesized_transcript) > len(existing_transcript):
        return True

    for idx, synthesized_item in enumerate(synthesized_transcript):
        if idx >= len(existing_transcript):
            return True

        existing_item = existing_transcript[idx]
        existing_role = _normalize_canonical_role(existing_item)
        synthesized_role = _normalize_canonical_role(synthesized_item)
        if existing_role != synthesized_role:
            return True

        if synthesized_role == "assistant":
            synthesized_content = synthesized_item.get("content")
            if (
                isinstance(synthesized_content, list)
                and _has_non_tool_use_structured_parts(synthesized_content)
                and _assistant_content_should_refresh(
                    existing_content=existing_item.get("content"),
                    synthesized_content=synthesized_content,
                )
            ):
                return True

            merged_tool_calls = _merge_assistant_tool_calls(
                existing_tool_calls=existing_item.get("tool_calls"),
                synthesized_tool_calls=synthesized_item.get("tool_calls"),
            )
            if merged_tool_calls is not None and not _payloads_equal(existing_item.get("tool_calls"), merged_tool_calls):
                return True

            if set(_extract_assistant_tool_call_ids(synthesized_item)) - set(
                _extract_assistant_tool_call_ids(existing_item)
            ):
                return True
            continue

        if _tool_row_should_be_filled(existing_row=existing_item, synthesized_row=synthesized_item):
            return True

    return False


def _overlay_authoritative_tool_row_occurrences(
    candidate_transcript: list[dict[str, Any]],
    *source_transcripts: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Overlay model-history tool content by normalized ID and occurrence order."""
    overlaid = clone_json_value(candidate_transcript)
    candidate_indexes_by_id: dict[str, list[int]] = {}
    for candidate_index, candidate_row in enumerate(overlaid):
        if _normalize_canonical_role(candidate_row) != "tool":
            continue
        tool_call_id = _normalize_tool_call_id(candidate_row.get("tool_call_id"))
        if tool_call_id:
            candidate_indexes_by_id.setdefault(tool_call_id, []).append(candidate_index)

    for source_transcript in source_transcripts:
        source_occurrence_counts: dict[str, int] = {}
        for source_row in source_transcript:
            if _normalize_canonical_role(source_row) != "tool":
                continue
            tool_call_id = _normalize_tool_call_id(source_row.get("tool_call_id"))
            occurrence_index = source_occurrence_counts.get(tool_call_id, 0)
            if tool_call_id:
                source_occurrence_counts[tool_call_id] = occurrence_index + 1
            matching_candidate_indexes = candidate_indexes_by_id.get(tool_call_id, [])
            if not tool_call_id or occurrence_index >= len(matching_candidate_indexes):
                continue

            candidate_index = matching_candidate_indexes[occurrence_index]
            candidate_row = overlaid[candidate_index]
            authoritative, authoritative_content = select_authoritative_tool_content(
                existing_row=candidate_row,
                incoming_row=source_row,
            )
            if not authoritative:
                continue

            candidate_row["content"] = authoritative_content
            source_authority_metadata = project_tool_content_authority_metadata(
                source_row.get("metadata")
            )
            if source_authority_metadata:
                merged_metadata = (
                    clone_json_value(candidate_row.get("metadata"))
                    if isinstance(candidate_row.get("metadata"), dict)
                    else {}
                )
                merged_metadata.update(source_authority_metadata)
                candidate_row["metadata"] = merged_metadata
            if not str(candidate_row.get("name") or "").strip() and str(source_row.get("name") or "").strip():
                candidate_row["name"] = clone_json_value(source_row.get("name"))
    return overlaid


def _merge_canonical_turn_transcripts(
    *,
    existing_transcript: list[dict[str, Any]],
    synthesized_transcript: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    def _with_authoritative_tool_content(
        candidate: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        return _overlay_authoritative_tool_row_occurrences(
            candidate,
            existing_transcript,
            synthesized_transcript,
        )

    if not existing_transcript:
        return _with_authoritative_tool_content(synthesized_transcript)
    if not synthesized_transcript:
        return _with_authoritative_tool_content(existing_transcript)
    if (
        _normalize_canonical_role(existing_transcript[-1]) == "tool"
        and _normalize_canonical_role(synthesized_transcript[0]) == "assistant"
    ):
        existing_tool_ids = set(_extract_tool_row_ids(existing_transcript))
        synthesized_tool_ids = set(_extract_tool_row_ids(synthesized_transcript))
        for item in existing_transcript:
            if _normalize_canonical_role(item) == "assistant":
                existing_tool_ids.update(_extract_assistant_tool_call_ids(item))
        for item in synthesized_transcript:
            if _normalize_canonical_role(item) == "assistant":
                synthesized_tool_ids.update(_extract_assistant_tool_call_ids(item))
        if synthesized_tool_ids and synthesized_tool_ids.issubset(existing_tool_ids):
            if not _should_supplement_existing_transcript(
                existing_transcript=existing_transcript,
                synthesized_transcript=synthesized_transcript,
            ):
                return _with_authoritative_tool_content(existing_transcript)
        if synthesized_tool_ids.isdisjoint(existing_tool_ids):
            return _with_authoritative_tool_content(
                [*clone_json_value(existing_transcript), *clone_json_value(synthesized_transcript)]
            )

    if len(existing_transcript) != len(synthesized_transcript):
        selected_transcript = (
            synthesized_transcript
            if len(synthesized_transcript) >= len(existing_transcript)
            else existing_transcript
        )
        return _with_authoritative_tool_content(selected_transcript)

    merged_transcript: list[dict[str, Any]] = []
    for idx, existing_item in enumerate(existing_transcript):
        synthesized_item = synthesized_transcript[idx]
        existing_role = _normalize_canonical_role(existing_item)
        synthesized_role = _normalize_canonical_role(synthesized_item)
        if existing_role != synthesized_role:
            selected_transcript = (
                synthesized_transcript
                if _estimate_payload_size(synthesized_transcript) >= _estimate_payload_size(existing_transcript)
                else existing_transcript
            )
            return _with_authoritative_tool_content(selected_transcript)

        if synthesized_role == "assistant":
            merged_item = clone_json_value(existing_item)
            merged_item["content"] = _merge_assistant_content(
                existing_content=existing_item.get("content"),
                synthesized_content=synthesized_item.get("content"),
            )
            merged_tool_calls = _merge_assistant_tool_calls(
                existing_tool_calls=existing_item.get("tool_calls"),
                synthesized_tool_calls=synthesized_item.get("tool_calls"),
            )
            if merged_tool_calls is not None:
                merged_item["tool_calls"] = merged_tool_calls
            if not str(merged_item.get("name") or "").strip() and str(synthesized_item.get("name") or "").strip():
                merged_item["name"] = clone_json_value(synthesized_item.get("name"))
            if not isinstance(merged_item.get("metadata"), dict) and isinstance(synthesized_item.get("metadata"), dict):
                merged_item["metadata"] = clone_json_value(synthesized_item.get("metadata"))
            merged_transcript.append(merged_item)
            continue

        if _tool_row_should_refresh_for_merge(existing_row=existing_item, synthesized_row=synthesized_item):
            merged_item = clone_json_value(existing_item)
            authoritative, authoritative_content = select_authoritative_tool_content(
                existing_row=existing_item,
                incoming_row=synthesized_item,
            )
            merged_item["content"] = (
                authoritative_content
                if authoritative
                else clone_json_value(synthesized_item.get("content"))
            )
            if not str(merged_item.get("name") or "").strip() and str(synthesized_item.get("name") or "").strip():
                merged_item["name"] = clone_json_value(synthesized_item.get("name"))
            merged_transcript.append(merged_item)
            continue

        merged_transcript.append(clone_json_value(existing_item))

    return _with_authoritative_tool_content(merged_transcript)


def _build_transcript_tool_calls(
    *,
    assistant_content: Any = None,
    cognitive_segments: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    assistant_content_tool_calls = _extract_tool_calls_from_assistant_content(assistant_content)
    if assistant_content_tool_calls:
        return assistant_content_tool_calls

    tool_calls_for_db = extract_db_tool_calls_from_segments(cognitive_segments)
    if tool_calls_for_db:
        return tool_calls_for_db

    return []


def _build_canonical_tool_rows(
    *,
    tool_calls_for_db: list[dict[str, Any]],
    cognitive_segments: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    tool_segments_for_rows = extract_tool_segments_from_cognitive(cognitive_segments)
    tool_logs_by_id = {
        _normalize_tool_call_id(tool_log.get("tool_call_id")): tool_log
        for tool_log in tool_segments_for_rows
        if isinstance(tool_log, dict) and _normalize_tool_call_id(tool_log.get("tool_call_id"))
    }

    tool_rows: list[dict[str, Any]] = []
    for tool_call in tool_calls_for_db:
        matched_log = _find_matched_tool_log_for_tool_call(
            tool_call=tool_call,
            tool_logs_by_id=tool_logs_by_id,
            tool_segments_for_rows=tool_segments_for_rows,
        )
        tool_row = _build_tool_row_from_tool_call_payload(
            tool_call=tool_call,
            matched_log=matched_log,
        )
        if tool_row is not None:
            tool_rows.append(tool_row)
    return tool_rows


def merge_tool_log_results_into_segments(
    *,
    cognitive_segments: list[dict[str, Any]] | None,
    tool_logs_data: list[dict[str, Any]] | None,
) -> None:
    """Backfill missing tool_call segment results from compatibility tool_logs."""
    if not isinstance(cognitive_segments, list) or not isinstance(tool_logs_data, list):
        return

    tool_logs_by_id = {
        str(tool_log.get("tool_call_id") or "").strip(): tool_log
        for tool_log in tool_logs_data
        if isinstance(tool_log, dict) and str(tool_log.get("tool_call_id") or "").strip()
    }

    for segment in cognitive_segments:
        if not isinstance(segment, dict):
            continue
        if not is_tool_call_segment_type(str(segment.get("type") or "").strip().lower()):
            continue

        tool_call_id = _normalize_tool_call_id(_read_tool_call_id(segment))
        if not tool_call_id:
            continue

        if segment.get("result") is None and segment.get("output_summary") is not None:
            segment["result"] = clone_json_value(segment.get("output_summary"))

        matched_log = tool_logs_by_id.get(tool_call_id)
        if matched_log is None:
            continue

        if segment.get("result") is None:
            compat_result = get_tool_logs_compat_backfill_result(matched_log)
            if compat_result not in (None, ""):
                segment["result"] = clone_json_value(compat_result)
        if "error" not in segment and matched_log.get("error") not in (None, ""):
            segment["error"] = clone_json_value(matched_log.get("error"))
        if "tool_name" not in segment and matched_log.get("tool_name") not in (None, ""):
            segment["tool_name"] = clone_json_value(matched_log.get("tool_name"))


def _build_tool_use_parts_from_tool_calls(
    tool_calls_for_db: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    tool_use_parts: list[dict[str, Any]] = []
    for tool_call in tool_calls_for_db:
        if not isinstance(tool_call, dict):
            continue
        tool_call_id = str(tool_call.get("id") or "").strip()
        function_payload = tool_call.get("function") if isinstance(tool_call.get("function"), dict) else {}
        tool_name = str(function_payload.get("name") or tool_call.get("name") or "").strip()
        if not tool_call_id or not tool_name:
            continue
        tool_use_part: dict[str, Any] = {
            "type": "tool_use",
            "id": tool_call_id,
            "name": tool_name,
            "input": _normalize_tool_use_input(function_payload.get("arguments")),
        }
        thought_signature = tool_call.get("thought_signature")
        if isinstance(thought_signature, str) and thought_signature:
            tool_use_part["thought_signature"] = thought_signature
        caller = tool_call.get("caller")
        if isinstance(caller, dict) and caller:
            tool_use_part["caller"] = clone_json_value(caller)
        tool_use_parts.append(tool_use_part)
    return tool_use_parts


def _collect_assistant_contents_from_transcript(transcript: list[dict[str, Any]]) -> list[dict[str, Any]]:
    collected: list[dict[str, Any]] = []
    emitted_tool_use_ids: set[str] = set()
    for item in transcript:
        if _normalize_canonical_role(item) != "assistant":
            continue
        content = item.get("content")
        if isinstance(content, list):
            for part in content:
                if not isinstance(part, dict):
                    continue
                cloned_part = clone_json_value(part)
                collected.append(cloned_part)
                if str(part.get("type") or "").strip().lower() == "tool_use":
                    tool_use_id = _normalize_tool_call_id(
                        part.get("id") or part.get("tool_call_id") or part.get("tool_use_id")
                    )
                    if tool_use_id:
                        emitted_tool_use_ids.add(tool_use_id)
        for tool_use_part in _build_tool_use_parts_from_tool_calls(item.get("tool_calls") or []):
            tool_use_id = _normalize_tool_call_id(
                tool_use_part.get("id") or tool_use_part.get("tool_call_id") or tool_use_part.get("tool_use_id")
            )
            if tool_use_id and tool_use_id in emitted_tool_use_ids:
                continue
            if tool_use_id:
                emitted_tool_use_ids.add(tool_use_id)
            collected.append(tool_use_part)
    return collected


def _is_reasoning_only_content_part(part: Any) -> bool:
    return isinstance(part, dict) and str(part.get("type") or "").strip().lower() in _REASONING_ONLY_CONTENT_PART_TYPES


def _strip_reasoning_only_parts_for_user_facing_response(content: Any) -> UniversalContent | None:
    """Remove reasoning/thinking-only parts at user-facing final-response boundaries.

    Canonical transcripts preserve provider-native thinking/reasoning blocks for
    replay and history reconstruction.  The pure final response delivered to
    clients/connectors must contain only visible answer/media parts.
    """
    if content in (None, "", []):
        return None
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        if _is_reasoning_only_content_part(content):
            return None
        return clone_json_value(ensure_ucf(content))
    if not isinstance(content, list):
        return clone_json_value(ensure_ucf(content))

    visible_parts = [
        clone_json_value(part)
        for part in content
        if not _is_reasoning_only_content_part(part)
    ]
    if not visible_parts:
        return None
    return visible_parts


def _collect_terminal_tail_assistant_contents_from_transcript(
    transcript: list[dict[str, Any]],
    *,
    already_normalized: bool = False,
) -> list[dict[str, Any]]:
    last_tool_index = -1
    for idx, item in enumerate(transcript):
        if _normalize_canonical_role(item) == "tool":
            last_tool_index = idx

    if collect_unresolved_tool_turn_ids(transcript, already_normalized=already_normalized):
        return []

    if last_tool_index < 0:
        return _collect_assistant_contents_from_transcript(transcript)

    # The terminal assistant row is the last post-tool assistant row without a
    # tool call.  Earlier post-tool rows are intermediate drafts that were
    # superseded before the final answer; concatenating them produced a
    # synthetic tail that matched no persisted row and failed the completion
    # projection gate (executions 101acb63, 0493d689, 879b2898, 28e4fb40).
    tail_rows: list[dict[str, Any]] = []
    for item in transcript[last_tool_index + 1 :]:
        if _normalize_canonical_role(item) != "assistant":
            continue
        if _extract_assistant_tool_call_ids(item):
            continue
        content = item.get("content")
        if not isinstance(content, list):
            continue
        tail_rows.append(item)
    if not tail_rows:
        return []
    return clone_json_value(tail_rows[-1]["content"])


def _normalize_visible_text_for_terminal_compare(value: Any) -> str:
    return " ".join(extract_text(value).split())


def _pre_tool_visible_texts_from_transcript(transcript: list[dict[str, Any]]) -> list[str]:
    last_tool_activity_index = -1
    for idx, item in enumerate(transcript):
        if not isinstance(item, dict):
            continue
        role = _normalize_canonical_role(item)
        if role == "tool" or (role == "assistant" and _extract_assistant_tool_call_ids(item)):
            last_tool_activity_index = idx
    if last_tool_activity_index < 0:
        return []

    texts: list[str] = []
    for item in transcript[: last_tool_activity_index + 1]:
        if not isinstance(item, dict) or _normalize_canonical_role(item) != "assistant":
            continue
        content = item.get("content")
        if not isinstance(content, list):
            continue
        visible_parts = [
            clone_json_value(part)
            for part in content
            if not (
                isinstance(part, dict)
                and str(part.get("type") or "").strip().lower() in {"tool_use", "thinking"}
            )
        ]
        normalized_text = _normalize_visible_text_for_terminal_compare(visible_parts)
        if normalized_text:
            texts.append(normalized_text)
    return texts


def _fallback_content_matches_pre_tool_preamble(
    *,
    transcript: list[dict[str, Any]],
    fallback_content: Any,
) -> bool:
    fallback_text = _normalize_visible_text_for_terminal_compare(fallback_content)
    if not fallback_text:
        return False
    return any(fallback_text == pre_tool_text for pre_tool_text in _pre_tool_visible_texts_from_transcript(transcript))


def _build_grouped_canonical_turn_transcript_from_segments(
    *,
    assistant_output_content: list[dict[str, Any]],
    cognitive_segments: list[dict[str, Any]] | None,
    require_resolved_tool_rows: bool = True,
) -> list[dict[str, Any]]:
    if not isinstance(cognitive_segments, list) or not cognitive_segments:
        return []
    if not any(
        isinstance(segment, dict)
        and str(segment.get("type") or "").strip().lower()
        in {_THINKING_SEGMENT_TYPE, _CONTENT_SEGMENT_TYPE, *_MEDIA_GENERATION_SEGMENT_TYPES}
        for segment in cognitive_segments
    ):
        return []

    transcript: list[dict[str, Any]] = []
    pending_assistant_parts: list[dict[str, Any]] = []
    emitted_tool_use_ids: set[str] = set()
    # Per-turn ordering identity (row level only): rows carry the recorder-owned
    # seq/round so history rebuild sorts like the live stream. Parts and
    # tool_calls payloads stay clean — they are replayed to providers verbatim
    # and must not leak internal fields.
    pending_row_seq: int | None = None
    pending_row_round: int | None = None

    def _note_pending_row_identity(source_segment: dict[str, Any]) -> None:
        nonlocal pending_row_seq, pending_row_round
        if pending_row_seq is None and isinstance(source_segment.get("seq"), int):
            pending_row_seq = source_segment["seq"]
        if pending_row_round is None and isinstance(source_segment.get("iteration"), int):
            pending_row_round = source_segment["iteration"]

    def _stamp_row_identity(row: dict[str, Any], *, seq: int | None, round_index: int | None) -> dict[str, Any]:
        if seq is not None:
            row.setdefault("seq", seq)
        if round_index is not None:
            row.setdefault("round_index", round_index)
        return row

    tool_segments_for_rows = extract_tool_segments_from_cognitive(cognitive_segments)
    tool_logs_by_id = {
        _normalize_tool_call_id(tool_log.get("tool_call_id")): tool_log
        for tool_log in tool_segments_for_rows
        if isinstance(tool_log, dict) and _normalize_tool_call_id(tool_log.get("tool_call_id"))
    }

    idx = 0
    while idx < len(cognitive_segments):
        segment = cognitive_segments[idx]
        if not isinstance(segment, dict):
            idx += 1
            continue

        segment_type = str(segment.get("type") or "").strip().lower()
        if not is_tool_call_segment_type(segment_type):
            if segment_type == _THINKING_SEGMENT_TYPE:
                thought_text = _extract_segment_text(segment)
                signature = _extract_segment_signature(segment, "signature")
                thought_signature = _extract_segment_signature(segment, "thought_signature")
                if thought_text or signature or thought_signature:
                    thinking_part: dict[str, Any] = {"type": "thinking"}
                    if thought_text:
                        thinking_part["text"] = thought_text
                    if signature:
                        thinking_part["signature"] = signature
                    if thought_signature:
                        thinking_part["thought_signature"] = thought_signature
                    pending_assistant_parts.append(thinking_part)
                    _note_pending_row_identity(segment)
            elif segment_type == _CONTENT_SEGMENT_TYPE:
                extracted_parts = _extract_segment_content_parts(segment)
                if extracted_parts:
                    pending_assistant_parts.extend(extracted_parts)
                    _note_pending_row_identity(segment)
            else:
                media_parts = _build_media_content_parts_from_segment(segment)
                if media_parts:
                    pending_assistant_parts.extend(media_parts)
                    _note_pending_row_identity(segment)
            idx += 1
            continue

        run_tool_calls: list[dict[str, Any]] = []
        run_tool_rows: list[dict[str, Any]] = []
        while idx < len(cognitive_segments):
            tool_segment = cognitive_segments[idx]
            if not isinstance(tool_segment, dict):
                idx += 1
                continue
            tool_segment_type = str(tool_segment.get("type") or "").strip().lower()
            if not is_tool_call_segment_type(tool_segment_type):
                break
            if not _is_transcript_ready_tool_call_segment(tool_segment):
                idx += 1
                continue

            tool_use_part = _build_tool_use_part_from_segment(tool_segment)
            if tool_use_part is None:
                idx += 1
                continue

            tool_call_id = _normalize_tool_call_id(tool_use_part.get("id"))
            if not tool_call_id or tool_call_id in emitted_tool_use_ids:
                idx += 1
                continue

            tool_call_payload = _build_tool_call_payload_from_tool_use_part(tool_use_part)
            if tool_call_payload is not None:
                tool_row = _build_tool_row_from_tool_call_payload(
                    tool_call=tool_call_payload,
                    matched_log=_find_matched_tool_log_for_tool_call(
                        tool_call=tool_call_payload,
                        tool_logs_by_id=tool_logs_by_id,
                        tool_segments_for_rows=tool_segments_for_rows,
                    ),
                )
                if tool_row is None and require_resolved_tool_rows:
                    idx += 1
                    continue
                emitted_tool_use_ids.add(tool_call_id)
                pending_assistant_parts.append(tool_use_part)
                run_tool_calls.append(tool_call_payload)
                _note_pending_row_identity(tool_segment)
                if tool_row is not None:
                    run_tool_rows.append(
                        _stamp_row_identity(
                            tool_row,
                            seq=tool_segment.get("seq") if isinstance(tool_segment.get("seq"), int) else None,
                            round_index=tool_segment.get("iteration")
                            if isinstance(tool_segment.get("iteration"), int)
                            else None,
                        )
                    )
            idx += 1

        if pending_assistant_parts or run_tool_calls:
            transcript.append(
                _stamp_row_identity(
                    {
                        "role": "assistant",
                        "content": clone_json_value(_prune_empty_text_parts(pending_assistant_parts)),
                        "tool_calls": clone_json_value(run_tool_calls) if run_tool_calls else None,
                    },
                    seq=pending_row_seq,
                    round_index=pending_row_round,
                )
            )
        transcript.extend(clone_json_value(run_tool_rows))
        pending_assistant_parts = []
        pending_row_seq = None
        pending_row_round = None

    trailing_assistant_parts = _prune_empty_text_parts(clone_json_value(pending_assistant_parts))
    if trailing_assistant_parts:
        transcript.append(
            _stamp_row_identity(
                {
                    "role": "assistant",
                    "content": trailing_assistant_parts,
                    "tool_calls": None,
                },
                seq=pending_row_seq,
                round_index=pending_row_round,
            )
        )

    if not transcript:
        return []

    built_assistant_content = _collect_assistant_contents_from_transcript(transcript)
    built_text = extract_text(built_assistant_content).strip()
    output_text = extract_text(assistant_output_content).strip()
    if output_text:
        if not built_text:
            if transcript and _normalize_canonical_role(transcript[-1]) == "assistant":
                transcript[-1]["content"] = clone_json_value(assistant_output_content)
            else:
                transcript.append(
                    {
                        "role": "assistant",
                        "content": clone_json_value(assistant_output_content),
                        "tool_calls": None,
                    }
                )
        elif output_text.startswith(built_text):
            trailing_text = output_text[len(built_text) :]
            trailing_text_stripped = trailing_text.strip()
            if trailing_text_stripped:
                trailing_part = {"type": "text", "text": trailing_text}
                if transcript and _normalize_canonical_role(transcript[-1]) == "assistant":
                    existing_content = transcript[-1].get("content")
                    last_text_part = None
                    if isinstance(existing_content, list):
                        for part in reversed(existing_content):
                            if not isinstance(part, dict):
                                continue
                            if str(part.get("type") or "").strip().lower() != "text":
                                continue
                            part_text = str(part.get("text") or "")
                            if part_text.strip():
                                last_text_part = part_text.strip()
                                break
                    if trailing_text_stripped != last_text_part:
                        if isinstance(existing_content, list):
                            transcript[-1]["content"] = [*existing_content, trailing_part]
                        else:
                            transcript[-1]["content"] = [trailing_part]
                else:
                    transcript.append(
                        {
                            "role": "assistant",
                            "content": [trailing_part],
                            "tool_calls": None,
                        }
                    )

    return transcript


def build_canonical_turn_transcript(
    *,
    assistant_output: UniversalContent | str | None,
    cognitive_segments: list[dict[str, Any]] | None,
    existing_canonical_turn_transcript: list[dict[str, Any]] | None = None,
    allow_unresolved_tool_turns: bool = False,
    existing_transcript_already_normalized: bool = False,
) -> list[dict[str, Any]]:
    """Build assistant/tool-only canonical transcripts for repository persistence."""
    record_path_usage(
        "transcript_repair_synthesis_invocation",
        "terminal_processors.build_canonical_turn_transcript",
        detail="called",
    )

    def _finalize_transcript(
        candidate: list[dict[str, Any]] | None,
        *,
        repair_source: str = "completed_candidate",
    ) -> list[dict[str, Any]]:
        if allow_unresolved_tool_turns:
            return normalize_canonical_turn_transcript(candidate)
        return _strip_unresolved_tool_turns_from_transcript(candidate, repair_source=repair_source)

    def _record_builder_hit(rung: str, *, detail: str | None = None) -> None:
        record_fallback_ladder_hit(
            "terminal_processors.build_canonical_turn_transcript",
            rung,
            detail=detail,
        )

    normalized_existing_transcript = (
        existing_canonical_turn_transcript
        if existing_transcript_already_normalized
        and isinstance(existing_canonical_turn_transcript, list)
        else normalize_canonical_turn_transcript(existing_canonical_turn_transcript)
    )
    assistant_output_content = _with_provider_thinking_provenance_for_content_parts(
        _prune_empty_text_parts(clone_json_value(to_content_parts(assistant_output)))
    )
    assistant_output_content = _normalize_assistant_content_part_order(assistant_output_content)
    assistant_output_content = _dedupe_semantic_thinking_content_parts(assistant_output_content)
    grouped_transcript = _build_grouped_canonical_turn_transcript_from_segments(
        assistant_output_content=assistant_output_content,
        cognitive_segments=cognitive_segments,
        require_resolved_tool_rows=not allow_unresolved_tool_turns,
    )
    grouped_transcript = _merge_assistant_output_thinking_into_grouped_transcript(
        transcript=grouped_transcript,
        assistant_output_content=assistant_output_content,
    )
    if grouped_transcript:
        _record_builder_hit("current_turn_structured_content", detail="grouped_segments")
        if not normalized_existing_transcript:
            return _finalize_transcript(grouped_transcript)
        if not _should_supplement_existing_transcript(
            existing_transcript=normalized_existing_transcript,
            synthesized_transcript=grouped_transcript,
        ):
            _record_builder_hit("canonical_transcript", detail="existing_kept_over_grouped_segments")
            return _finalize_transcript(
                normalized_existing_transcript,
                repair_source="stale_existing_transcript",
            )
        _record_builder_hit("canonical_transcript", detail="existing_merged_with_grouped_segments")
        return _finalize_transcript(
            _merge_canonical_turn_transcripts(
                existing_transcript=normalized_existing_transcript,
                synthesized_transcript=grouped_transcript,
            ),
            repair_source="merged_existing_transcript",
        )

    segment_assistant_content = _dedupe_semantic_thinking_content_parts(_build_assistant_content_from_segments(
        cognitive_segments=cognitive_segments,
        require_resolved_tool_rows=not allow_unresolved_tool_turns,
    ))
    tool_calls_for_db = _build_transcript_tool_calls(
        assistant_content=segment_assistant_content or assistant_output_content,
        cognitive_segments=cognitive_segments,
    )
    if not segment_assistant_content and not assistant_output_content and not tool_calls_for_db:
        if not cognitive_segments:
            if normalized_existing_transcript:
                _record_builder_hit("canonical_transcript", detail="existing_only_without_live_content")
                return _finalize_transcript(
                    normalized_existing_transcript,
                    repair_source="stale_existing_transcript",
                )
            return []

    tool_rows = _build_canonical_tool_rows(
        tool_calls_for_db=tool_calls_for_db,
        cognitive_segments=cognitive_segments,
    )
    if not allow_unresolved_tool_turns:
        resolved_tool_call_ids = _collect_tool_row_ids(tool_rows)
        tool_calls_for_db = _filter_tool_calls_to_resolved_rows(tool_calls_for_db, resolved_tool_call_ids)
        segment_assistant_content = _filter_assistant_content_to_resolved_tool_turns(
            segment_assistant_content,
            resolved_tool_call_ids,
        )
        assistant_output_content = _filter_assistant_content_to_resolved_tool_turns(
            assistant_output_content,
            resolved_tool_call_ids,
        )

    split_tool_only_fallback = (
        bool(tool_calls_for_db)
        and (
            not segment_assistant_content
            or (
                _assistant_content_has_part_type(segment_assistant_content, "tool_use")
                and not _assistant_content_has_text_parts(segment_assistant_content)
            )
        )
        and not _has_non_text_assistant_parts(assistant_output_content)
        and _has_visible_content(assistant_output_content)
    )

    if split_tool_only_fallback:
        _record_builder_hit("current_turn_structured_content", detail="split_tool_only")
        leading_assistant_content = clone_json_value(
            segment_assistant_content or _build_tool_use_parts_from_tool_calls(tool_calls_for_db)
        )
        canonical_turn_transcript: list[dict[str, Any]] = [
            {
                "role": "assistant",
                "content": leading_assistant_content,
                "tool_calls": clone_json_value(tool_calls_for_db),
            },
            *tool_rows,
            {
                "role": "assistant",
                "content": clone_json_value(assistant_output_content),
                "tool_calls": None,
            },
        ]
        if not normalized_existing_transcript:
            return _finalize_transcript(canonical_turn_transcript)
        if not _should_supplement_existing_transcript(
            existing_transcript=normalized_existing_transcript,
            synthesized_transcript=canonical_turn_transcript,
        ):
            _record_builder_hit("canonical_transcript", detail="existing_kept_over_split_tool_only")
            return _finalize_transcript(
                normalized_existing_transcript,
                repair_source="stale_existing_transcript",
            )
        _record_builder_hit("canonical_transcript", detail="existing_merged_with_split_tool_only")
        return _finalize_transcript(
            _merge_canonical_turn_transcripts(
                existing_transcript=normalized_existing_transcript,
                synthesized_transcript=canonical_turn_transcript,
            ),
            repair_source="merged_existing_transcript",
        )

    if _has_non_text_assistant_parts(segment_assistant_content):
        assistant_content = _merge_segment_content_with_assistant_output(
            segment_content=segment_assistant_content,
            assistant_output_content=assistant_output_content,
        )
    elif segment_assistant_content:
        assistant_content = clone_json_value(assistant_output_content or segment_assistant_content)
    else:
        assistant_content = clone_json_value(assistant_output_content)
    assistant_content = _dedupe_semantic_thinking_content_parts(assistant_content)

    existing_tool_use_ids = {
        str(part.get("id") or "").strip()
        for part in assistant_content
        if isinstance(part, dict) and str(part.get("type") or "").strip().lower() == "tool_use"
    }

    for tool_call in tool_calls_for_db:
        tool_call_id = str(tool_call.get("id") or "").strip()
        function_payload = tool_call.get("function") if isinstance(tool_call.get("function"), dict) else {}
        tool_name = str(function_payload.get("name") or tool_call.get("name") or "").strip()
        if not tool_call_id or not tool_name or tool_call_id in existing_tool_use_ids:
            continue
        assistant_content.append(
            {
                "type": "tool_use",
                "id": tool_call_id,
                "name": tool_name,
                "input": _normalize_tool_use_input(function_payload.get("arguments")),
            }
        )

    if not assistant_content and not tool_calls_for_db:
        canonical_turn_transcript = []
    else:
        canonical_turn_transcript = [
            {
                "role": "assistant",
                "content": assistant_content,
                "tool_calls": clone_json_value(tool_calls_for_db) if tool_calls_for_db else None,
            },
            *tool_rows,
        ]

    finalized_transcript = _finalize_transcript(canonical_turn_transcript)
    if finalized_transcript:
        _record_builder_hit("current_turn_structured_content", detail="assistant_output_or_segments")

    if not normalized_existing_transcript:
        return finalized_transcript
    if not finalized_transcript:
        _record_builder_hit("canonical_transcript", detail="existing_only")
        return _finalize_transcript(
            normalized_existing_transcript,
            repair_source="stale_existing_transcript",
        )
    if not _should_supplement_existing_transcript(
        existing_transcript=normalized_existing_transcript,
        synthesized_transcript=finalized_transcript,
    ):
        _record_builder_hit("canonical_transcript", detail="existing_kept_over_finalized")
        return _finalize_transcript(
            normalized_existing_transcript,
            repair_source="stale_existing_transcript",
        )
    _record_builder_hit("canonical_transcript", detail="existing_merged_with_finalized")
    return _finalize_transcript(
        _merge_canonical_turn_transcripts(
            existing_transcript=normalized_existing_transcript,
            synthesized_transcript=finalized_transcript,
        ),
        repair_source="merged_existing_transcript",
    )

def resolve_assistant_content_from_canonical_turn_transcript(
    *,
    canonical_turn_transcript: list[dict[str, Any]] | None,
    fallback_content: Any = None,
    already_normalized: bool = False,
) -> UniversalContent | None:
    """Reuse canonical assistant content whenever it carries structured turn state."""
    record_path_usage(
        "transcript_repair_synthesis_invocation",
        "terminal_processors.resolve_assistant_content_from_canonical_turn_transcript",
        detail="called",
    )

    normalized_transcript = (
        canonical_turn_transcript
        if already_normalized and isinstance(canonical_turn_transcript, list)
        else normalize_canonical_turn_transcript(canonical_turn_transcript)
    )
    if normalized_transcript:
        assistant_content = _collect_assistant_contents_from_transcript(normalized_transcript)
        if assistant_content not in (None, "", []):
            record_fallback_ladder_hit(
                "terminal_processors.resolve_assistant_content_from_canonical_turn_transcript",
                "canonical_transcript",
                detail="assistant_content",
            )
            if _has_non_text_assistant_parts(to_content_parts(assistant_content)):
                # _collect_assistant_contents_from_transcript already returns a
                # private copy: every content part is cloned and every
                # tool_use part is rebuilt from scratch, so the result shares
                # no mutable object with the transcript (measured: 0 shared
                # ids over 1,802 rows). Cloning it again here doubled the copy
                # on the 11 resolve calls of the 6 real journals.
                return assistant_content
            if fallback_content in (None, "", []):
                return assistant_content

    if fallback_content is None:
        return None
    record_fallback_ladder_hit(
        "terminal_processors.resolve_assistant_content_from_canonical_turn_transcript",
        "synthetic_fallback",
        detail="fallback_content",
    )
    return clone_json_value(ensure_ucf(fallback_content))


def resolve_terminal_final_response_from_canonical_turn_transcript(
    *,
    canonical_turn_transcript: list[dict[str, Any]] | None,
    fallback_content: Any = None,
    already_normalized: bool = False,
) -> UniversalContent | None:
    """Resolve only the post-tool terminal assistant tail from a canonical transcript.

    ``fallback_content`` is accepted only as a terminal-output recovery source:
    unresolved tool turns still block finalization, and a fallback identical to
    a pre-tool assistant preamble is not promoted into a post-tool answer.
    """
    record_path_usage(
        "transcript_repair_synthesis_invocation",
        "terminal_processors.resolve_terminal_final_response_from_canonical_turn_transcript",
        detail="called",
    )

    normalized_transcript = (
        canonical_turn_transcript
        if already_normalized and isinstance(canonical_turn_transcript, list)
        else normalize_canonical_turn_transcript(canonical_turn_transcript)
    )
    if normalized_transcript:
        if collect_unresolved_tool_turn_ids(normalized_transcript, already_normalized=True):
            return None

        assistant_content = _collect_terminal_tail_assistant_contents_from_transcript(
            normalized_transcript,
            already_normalized=True,
        )
        if assistant_content not in (None, "", []):
            record_fallback_ladder_hit(
                "terminal_processors.resolve_terminal_final_response_from_canonical_turn_transcript",
                "canonical_transcript",
                detail="terminal_tail",
            )
            return _strip_reasoning_only_parts_for_user_facing_response(assistant_content)

        if fallback_content in (None, "", []):
            return None
        if _fallback_content_matches_pre_tool_preamble(
            transcript=normalized_transcript,
            fallback_content=fallback_content,
        ):
            return None

    if fallback_content is None:
        return None
    record_fallback_ladder_hit(
        "terminal_processors.resolve_terminal_final_response_from_canonical_turn_transcript",
        "synthetic_fallback",
        detail="fallback_content",
    )
    return _strip_reasoning_only_parts_for_user_facing_response(ensure_ucf(fallback_content))


def _collect_authoritative_transcript_tool_ids(
    canonical_turn_transcript: list[dict[str, Any]],
) -> set[str]:
    tool_call_ids = set(_extract_tool_row_ids(canonical_turn_transcript))
    for item in canonical_turn_transcript:
        if isinstance(item, dict) and _normalize_canonical_role(item) == "assistant":
            tool_call_ids.update(_extract_assistant_tool_call_ids(item))
    return tool_call_ids


def _filter_resultless_tool_activity_absent_from_transcript(
    segments: Any,
    *,
    authoritative_tool_ids: set[str],
) -> list[dict[str, Any]]:
    if not isinstance(segments, list):
        return []

    filtered: list[dict[str, Any]] = []
    for segment in segments:
        if not isinstance(segment, dict):
            continue
        if not is_tool_call_segment_type(segment.get("type")):
            filtered.append(clone_json_value(segment))
            continue

        tool_call_id = _read_tool_call_id(segment)
        has_presentation_projection = any(
            segment.get(field) not in (None, "", [], {}) for field in _TOOL_PRESENTATION_PROJECTION_FIELDS
        )
        if (
            not tool_call_id
            or tool_call_id in authoritative_tool_ids
            or is_resolved_tool_activity_segment(segment)
            or has_presentation_projection
        ):
            filtered.append(clone_json_value(segment))
    return filtered


def _drop_resultless_tool_activity_absent_from_transcript_in_place(
    metadata: dict[str, Any],
    *,
    authoritative_transcript: list[dict[str, Any]],
) -> None:
    """Prevent terminal metadata from reviving tool calls rejected by the transcript owner."""
    authoritative_tool_ids = _collect_authoritative_transcript_tool_ids(authoritative_transcript)

    segments = metadata.get("cognitiveSegments")
    if isinstance(segments, list):
        filtered_segments = _filter_resultless_tool_activity_absent_from_transcript(
            segments,
            authoritative_tool_ids=authoritative_tool_ids,
        )
        if filtered_segments:
            metadata["cognitiveSegments"] = filtered_segments
        else:
            metadata.pop("cognitiveSegments", None)

    log_entries = metadata.get("cognitive_segments_log")
    if isinstance(log_entries, list):
        filtered_log_entries: list[dict[str, Any]] = []
        for entry in log_entries:
            if not isinstance(entry, dict):
                continue
            filtered_segments = _filter_resultless_tool_activity_absent_from_transcript(
                entry.get("segments"),
                authoritative_tool_ids=authoritative_tool_ids,
            )
            if not filtered_segments:
                continue
            next_entry = clone_json_value(entry)
            next_entry["segments"] = filtered_segments
            filtered_log_entries.append(next_entry)
        if filtered_log_entries:
            metadata["cognitive_segments_log"] = filtered_log_entries
        else:
            metadata.pop("cognitive_segments_log", None)


def _build_verified_terminal_assistant_finality(
    *,
    authoritative_transcript: list[dict[str, Any]],
    is_interrupted: bool,
    is_last_terminal: bool,
) -> dict[str, Any] | None:
    """Return explicit finality only for a verified terminal visible assistant tail."""
    if is_interrupted or not is_last_terminal or not authoritative_transcript:
        return None
    if collect_unresolved_tool_turn_ids(authoritative_transcript):
        return None

    terminal_row = authoritative_transcript[-1]
    if _normalize_canonical_role(terminal_row) != "assistant":
        return None
    if _extract_assistant_tool_call_ids(terminal_row):
        return None
    terminal_content = _strip_reasoning_only_parts_for_user_facing_response(
        terminal_row.get("content")
    )
    if not _has_visible_content(terminal_content):
        return None

    return {
        "schema": "kait.assistant_response_finality.v1",
        "state": "final",
        "terminal": True,
        "semantic_final": True,
        "durable_checkpoint": True,
        "reason": "canonical_turn_transcript",
    }


def build_persistable_processor_metadata(
    *,
    terminal_proc: dict[str, Any],
    terminal_metadata: dict[str, Any],
    processor_snapshot: dict[str, Any],
    ai_instance_name: str,
    processing_time_ms: int,
    cognitive_segments: list[dict[str, Any]] | None,
    response_metadata: dict[str, Any] | None,
    is_interrupted: bool,
    interrupt_reason: str | None,
    is_last_terminal: bool = True,
    canonical_turn_transcript: list[dict[str, Any]] | None = None,
    log: logging.Logger | None = None,
) -> dict[str, Any]:
    """저장 대상 프로세서별 assistant 저장 메타데이터를 구성한다."""
    response_transcript = (
        response_metadata.get("canonical_turn_transcript")
        if isinstance(response_metadata, dict)
        else None
    )
    authoritative_transcript = normalize_canonical_turn_transcript(
        canonical_turn_transcript
        or terminal_metadata.get("canonical_turn_transcript")
        or response_transcript
    )
    sanitized_cognitive_segments = clone_json_value(cognitive_segments) if isinstance(cognitive_segments, list) else None
    if authoritative_transcript and sanitized_cognitive_segments:
        transcript_deduped_metadata = dedupe_transcript_authoritative_metadata(
            {
                "canonical_turn_transcript": clone_json_value(authoritative_transcript),
                "cognitiveSegments": clone_json_value(sanitized_cognitive_segments),
            },
            keep_runtime_root_keys=True,
        )
        deduped_segments = materialize_cognitive_segments_from_metadata(transcript_deduped_metadata)
        sanitized_cognitive_segments = deduped_segments if isinstance(deduped_segments, list) and deduped_segments else None

    per_processor_metadata = {
        "processor_name": terminal_proc.get("processor_name"),
        "processor_id": terminal_proc.get("processor_id"),
        "step": terminal_proc.get("step"),
        "ai_instance_name": ai_instance_name,
        "processing_time_ms": processing_time_ms,
    }
    if isinstance(sanitized_cognitive_segments, list) and sanitized_cognitive_segments:
        per_processor_metadata = with_materialized_cognitive_segments(
            per_processor_metadata,
            fallback_segments=sanitized_cognitive_segments,
        )

    # NOTE:
    # - 마지막 terminal만 turn-level metadata(전역 스냅샷)를 상속한다.
    # - 그 외 terminal은 로컬 스냅샷만 저장하되, canonical transcript row가 같은
    #   durable turn으로 재결합될 수 있도록 최소 trace identity는 보존한다.
    if is_last_terminal and isinstance(response_metadata, dict):
        merged_response_metadata = clone_json_value(response_metadata)
    else:
        merged_response_metadata = {}
        if isinstance(response_metadata, dict):
            for key in ("execution_id", "turn_id", "trace_key", "trace_key_source"):
                value = response_metadata.get(key)
                if value not in (None, ""):
                    merged_response_metadata[key] = clone_json_value(value)
    merged_response_metadata.pop("tool_logs", None)
    existing_segments = materialize_cognitive_segments_from_metadata(merged_response_metadata)
    if isinstance(sanitized_cognitive_segments, list) and sanitized_cognitive_segments and (
        not is_last_terminal or not (isinstance(existing_segments, list) and existing_segments)
    ):
        merged_response_metadata = with_materialized_cognitive_segments(
            merged_response_metadata,
            fallback_segments=clone_json_value(sanitized_cognitive_segments),
        )
    if is_interrupted and is_last_terminal:
        per_processor_metadata["interrupted"] = True
        if interrupt_reason:
            per_processor_metadata["interrupt_reason"] = str(interrupt_reason)
        merged_response_metadata.setdefault("interrupted", True)
        if interrupt_reason:
            merged_response_metadata.setdefault("interrupt_reason", str(interrupt_reason))
    if merged_response_metadata:
        for key, value in merged_response_metadata.items():
            per_processor_metadata[key] = value
    per_processor_metadata.pop("tool_logs", None)
    if authoritative_transcript:
        per_processor_metadata["canonical_turn_transcript"] = clone_json_value(authoritative_transcript)
        per_processor_metadata = dedupe_transcript_authoritative_metadata(
            per_processor_metadata,
            keep_runtime_root_keys=True,
        )
        if not is_interrupted:
            _drop_resultless_tool_activity_absent_from_transcript_in_place(
                per_processor_metadata,
                authoritative_transcript=authoritative_transcript,
            )
    # A stale stream-progress marker remains useful audit provenance, but it must
    # never define semantic finality after a verified terminal canonical tail.
    # Conversely, interrupted/tool-tail/non-last snapshots must not inherit a
    # response-level finality claim that this producer did not verify.
    per_processor_metadata.pop("assistant_response_finality", None)
    observed_completed_at = per_processor_metadata.pop("_observed_personal_answer_completed_at", None)
    per_processor_metadata.pop("timestamped_model_history", None)
    if terminal_metadata.get("timestamped_model_history") is True:
        per_processor_metadata["timestamped_model_history"] = True
    terminal_finality = _build_verified_terminal_assistant_finality(
        authoritative_transcript=authoritative_transcript,
        is_interrupted=is_interrupted,
        is_last_terminal=is_last_terminal,
    )
    if terminal_finality:
        if isinstance(observed_completed_at, str):
            terminal_finality["completed_at"] = observed_completed_at
        per_processor_metadata["assistant_response_finality"] = terminal_finality
    persistable_metadata = canonicalize_message_metadata_contract(per_processor_metadata)
    if (
        is_last_terminal
        and "token_usage" not in persistable_metadata
        and isinstance(response_metadata, dict)
        and isinstance(response_metadata.get("token_usage"), dict)
        and response_metadata.get("token_usage")
    ):
        # Legacy compat: some workbench/contracts still pass a simple token_usage dict
        # (for example {"prompt": 10}) that the canonical telemetry normalizer drops.
        # Keep the canonical path first, and only revive the legacy shape when normalization
        # removed it entirely.
        # response_metadata.token_usage is the turn-level total: only the last terminal may
        # inherit it. Copying it onto non-last terminals duplicated one turn total onto every
        # terminal message (token_ledger rows all carried the same session total).
        persistable_metadata["token_usage"] = clone_json_value(response_metadata.get("token_usage"))
    persistable_metadata.pop("tool_logs", None)
    return persistable_metadata


def extract_tool_calls_for_db(
    *,
    cognitive_segments: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """cognitive segments에서 DB 저장용 tool_calls 배열을 추출한다."""
    return extract_db_tool_calls_from_segments(cognitive_segments)
