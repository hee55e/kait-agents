from __future__ import annotations

import copy
import json
from typing import Any

from kait_os_main.core.common.content import (
    UniversalContent,
    ensure_ucf,
    extract_provider_preserved_assistant_content_from_metadata,
)
from kait_os_main.core.common.enums import SegmentType
from kait_os_main.core.common.segment_registry import normalize_segment_type

COGNITIVE_SEGMENTS_KEY = "cognitiveSegments"
COGNITIVE_SEGMENTS_LOG_KEY = "cognitive_segments_log"

_DEFAULT_SEGMENT_EVENT = "cognitive_segments_update"
CONTROL_ONLY_SEGMENT_TYPES: frozenset[str] = frozenset(
    {
        "parallel_group_start",
        "parallel_execution_complete",
    }
)
TOOL_CALL_SEGMENT_TYPES: frozenset[str] = frozenset(
    {
        SegmentType.TOOL_CALL.value,
        SegmentType.NATIVE_TOOL_CALL.value,
    }
)
TOOL_RESULT_SEGMENT_TYPES: frozenset[str] = frozenset(
    {
        SegmentType.TOOL_OUTPUT.value,
        SegmentType.NATIVE_TOOL_RESULT.value,
    }
)
TOOL_ACTIVITY_SEGMENT_TYPES: frozenset[str] = frozenset(TOOL_CALL_SEGMENT_TYPES | TOOL_RESULT_SEGMENT_TYPES)
RESPONSE_RENDER_SIGNAL_SEGMENT_TYPES: frozenset[str] = frozenset(
    TOOL_ACTIVITY_SEGMENT_TYPES
    | {
        SegmentType.ERROR.value,
        SegmentType.HITL_INPUT.value,
        SegmentType.VISUAL_BLOCK.value,
    }
)
NON_TOOL_RENDER_SIGNAL_SEGMENT_TYPES: frozenset[str] = frozenset(
    {
        SegmentType.ERROR.value,
        SegmentType.HITL_INPUT.value,
        SegmentType.VISUAL_BLOCK.value,
    }
)
NON_RENDERABLE_SEGMENT_TYPES: frozenset[str] = frozenset(
    TOOL_ACTIVITY_SEGMENT_TYPES
    | {
        SegmentType.THINKING.value,
        SegmentType.PROCESSOR_START.value,
        SegmentType.PERCEPTION_LOG.value,
        SegmentType.API_RESPONSE.value,
        SegmentType.SCRIPT_RESULT.value,
        SegmentType.MERGE_RESULT.value,
        SegmentType.STREAM_INVALIDATION.value,
    }
)
_SEGMENT_COMPARE_IGNORED_KEYS = {
    "timestamp",
    "startTime",
    "segment_id",
    "segmentId",
    "seq",
}


def is_control_only_segment_type(type_name: Any) -> bool:
    segment_type = normalize_segment_type(type_name)
    return segment_type in CONTROL_ONLY_SEGMENT_TYPES


def is_non_renderable_segment_type(type_name: Any) -> bool:
    segment_type = normalize_segment_type(type_name)
    return segment_type in NON_RENDERABLE_SEGMENT_TYPES


def is_tool_call_segment_type(type_name: Any) -> bool:
    segment_type = normalize_segment_type(type_name)
    return segment_type in TOOL_CALL_SEGMENT_TYPES


def is_utcp_tool_call_segment_type(type_name: Any) -> bool:
    segment_type = normalize_segment_type(type_name)
    return segment_type == SegmentType.TOOL_CALL.value


def is_tool_result_segment_type(type_name: Any) -> bool:
    segment_type = normalize_segment_type(type_name)
    return segment_type in TOOL_RESULT_SEGMENT_TYPES


def is_utcp_tool_output_segment_type(type_name: Any) -> bool:
    segment_type = normalize_segment_type(type_name)
    return segment_type == SegmentType.TOOL_OUTPUT.value


def is_response_render_signal_segment_type(type_name: Any) -> bool:
    segment_type = normalize_segment_type(type_name)
    return segment_type in RESPONSE_RENDER_SIGNAL_SEGMENT_TYPES


def is_non_tool_render_signal_segment_type(type_name: Any) -> bool:
    segment_type = normalize_segment_type(type_name)
    return segment_type in NON_TOOL_RENDER_SIGNAL_SEGMENT_TYPES


def _extract_text_preserve_spacing(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        text_chunks: list[str] = []
        for item in value:
            if isinstance(item, str):
                text_chunks.append(item)
                continue
            if not isinstance(item, dict):
                continue
            if item.get("type") == "text" and item.get("text") is not None:
                text_chunks.append(str(item.get("text")))
                continue
            for key in ("text", "content", "output", "result", "message"):
                if item.get(key) is None:
                    continue
                text_chunks.append(_extract_text_preserve_spacing(item.get(key)))
                break
        return "".join(text_chunks)
    if isinstance(value, dict):
        for key in ("text", "content", "output", "result", "message"):
            if value.get(key) is None:
                continue
            return _extract_text_preserve_spacing(value.get(key))
        return ""
    return str(value)


def _normalize_cognitive_segments(segments: Any) -> list[dict[str, Any]]:
    if not isinstance(segments, list):
        return []
    normalized: list[dict[str, Any]] = []
    dedup_index: dict[str, int] = {}
    for segment in segments:
        if not isinstance(segment, dict):
            continue
        segment_type = normalize_segment_type(segment.get("type"))
        if is_control_only_segment_type(segment_type):
            continue
        segment_copy = copy.deepcopy(segment)
        if segment_type:
            segment_copy["type"] = segment_type
        if segment_type == SegmentType.THINKING.value:
            # Thinking segments are append-only trace entries.  Do not collapse,
            # replace, or reorder them by semantic/payload identity: repeated
            # thoughts can be distinct live phases and their array position is
            # the SSOT consumed by Studio.
            normalized.append(segment_copy)
            continue
        # Only TOOL segments carry a cross-round-unique dedup key
        # (tool_call_id + iteration/group_id/node_id).  Every other segment is
        # keyed solely by a content-payload signature (sig:...), which COLLIDES
        # across distinct recursion rounds that emit byte-identical text.
        # In-place replacing on that colliding key collapses two rounds into one
        # and relocates the survivor to the first round's index — the same
        # hazard the THINKING exemption above avoids.  So dedup/replace ONLY
        # tool segments; append all others to preserve per-round order and count.
        #
        # Because the sig:... key is consequently never consulted, building it
        # is dead work — and expensive dead work: it deep-normalizes and
        # JSON-serializes every non-tool segment, once per snapshot per
        # normalize pass.  Gate the key build on the same tool identity
        # ``_build_segment_dedup_key`` itself requires to emit a tool: key, so
        # non-tool segments skip the serialization entirely.
        if _extract_tool_dedup_identity(segment_copy) is not None:
            dedup_key = _build_segment_dedup_key(segment_copy)
            if dedup_key in dedup_index:
                normalized[dedup_index[dedup_key]] = segment_copy
                continue
            dedup_index[dedup_key] = len(normalized)
        normalized.append(segment_copy)
    return normalized


def _normalize_cognitive_segments_readonly(segments: Any) -> list[dict[str, Any]]:
    """Apply the same filter/dedup shape as ``_normalize_cognitive_segments`` without copying.

    Text materialization only reads segment fields and returns a string, so the
    per-segment ``copy.deepcopy`` in the full normalizer is pure overhead on the
    live streaming path (measured 86% of
    ``materialize_stream_text_from_cognitive_segments``).  Returned dicts are the
    caller's own objects and must never be mutated by the caller.
    """

    if not isinstance(segments, list):
        return []
    normalized: list[dict[str, Any]] = []
    dedup_index: dict[str, int] = {}
    for segment in segments:
        if not isinstance(segment, dict):
            continue
        segment_type = normalize_segment_type(segment.get("type"))
        if segment_type in CONTROL_ONLY_SEGMENT_TYPES:
            continue
        if segment_type == SegmentType.THINKING.value:
            normalized.append(segment)
            continue
        if _extract_tool_dedup_identity(segment) is not None:
            dedup_key = _build_segment_dedup_key(segment)
            if dedup_key in dedup_index:
                normalized[dedup_index[dedup_key]] = segment
                continue
            dedup_index[dedup_key] = len(normalized)
        normalized.append(segment)
    return normalized


def _extract_tool_dedup_identity(segment: dict[str, Any]) -> str | None:
    """Return the tool-call identity that makes a segment dedup-keyable, else None.

    Shared by ``_build_segment_dedup_key`` and its caller so the "does this
    segment produce a usable (tool:) key?" test cannot drift from the key
    builder's own precondition.
    """

    tool_call_id = (
        segment.get("tool_call_id")
        or segment.get("call_id")
        or segment.get("callId")
        or segment.get("toolCallId")
    )
    if isinstance(tool_call_id, str) and tool_call_id.strip():
        return tool_call_id.strip()
    return None


def _build_segment_dedup_key(segment: dict[str, Any]) -> str:
    segment_type = normalize_segment_type(segment.get("type"))
    tool_call_id = _extract_tool_dedup_identity(segment)
    if tool_call_id is not None:
        iteration = segment.get("iteration")
        group_id = segment.get("group_id")
        node_id = segment.get("node_id")
        return (
            f"tool:{segment_type}:{tool_call_id}:"
            f"{iteration if iteration is not None else ''}:"
            f"{group_id if group_id is not None else ''}:"
            f"{node_id if node_id is not None else ''}"
        )

    normalized_payload = _normalize_segment_for_compare(segment)
    try:
        payload_signature = json.dumps(
            normalized_payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    except Exception:
        payload_signature = str(normalized_payload)
    return f"sig:{segment_type}:{payload_signature}"


def _normalize_segment_for_compare(value: Any) -> Any:
    if isinstance(value, dict):
        normalized: dict[str, Any] = {}
        for key in sorted(value.keys(), key=lambda item: str(item)):
            key_str = str(key)
            if key_str in _SEGMENT_COMPARE_IGNORED_KEYS:
                continue
            normalized[key_str] = _normalize_segment_for_compare(value.get(key))
        return normalized
    if isinstance(value, list):
        return [_normalize_segment_for_compare(item) for item in value]
    if isinstance(value, tuple):
        return [_normalize_segment_for_compare(item) for item in value]
    return value


def _is_normalized_prefix(prefix: list[Any], candidate: list[Any]) -> bool:
    if len(prefix) > len(candidate):
        return False
    return prefix == candidate[: len(prefix)]


def _are_equivalent_segment_snapshots(left: Any, right: Any) -> bool:
    normalized_left = _normalize_segment_for_compare(_normalize_cognitive_segments(left))
    normalized_right = _normalize_segment_for_compare(_normalize_cognitive_segments(right))
    return normalized_left == normalized_right


def _are_equivalent_normalized_segment_snapshots(left: Any, right: Any) -> bool:
    normalized_left = _normalize_segment_for_compare(left)
    normalized_right = _normalize_segment_for_compare(right)
    return normalized_left == normalized_right


def _segment_quality_score(segments: list[dict[str, Any]]) -> tuple[int, int, int]:
    rendered_text_len = len(materialize_stream_text_from_cognitive_segments(segments).strip())
    renderable_segment_count = 0
    for segment in segments:
        if not is_non_renderable_segment_type(segment.get("type")):
            renderable_segment_count += 1
    return (rendered_text_len, renderable_segment_count, len(segments))


def _select_richer_segment_snapshot(
    *,
    log_segments: list[dict[str, Any]],
    fallback_segments: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    normalized_log = _normalize_segment_for_compare(log_segments)
    normalized_fallback = _normalize_segment_for_compare(fallback_segments)

    if normalized_log == normalized_fallback:
        return log_segments
    if _is_normalized_prefix(normalized_log, normalized_fallback):
        return fallback_segments
    if _is_normalized_prefix(normalized_fallback, normalized_log):
        return log_segments

    return (
        fallback_segments
        if _segment_quality_score(fallback_segments) > _segment_quality_score(log_segments)
        else log_segments
    )


def normalize_cognitive_segments_log_entries(
    log_entries: Any,
    *,
    assume_normalized: bool = False,
) -> list[dict[str, Any]]:
    """Normalize an append-log of cognitive-segment snapshots.

    ``assume_normalized`` is an opt-in for callers that both (a) know the log
    already came out of this module and (b) own the object graph they pass in.
    It swaps the full deep-copy rebuild for the cheap envelope/type shape check
    already used by ``append_cognitive_segments_snapshot`` — no deep copy, no
    JSON — and returns entries by reference.  Callers holding a live, shared
    log must leave it False (the default) so they keep getting private copies.
    """

    if not isinstance(log_entries, list):
        return []

    if assume_normalized and _can_append_to_normalized_cognitive_segments_log(log_entries):
        return list(log_entries)

    normalized: list[dict[str, Any]] = []
    for entry in log_entries:
        if isinstance(entry, dict):
            normalized.append(
                {
                    "seq": len(normalized) + 1,
                    "event": str(entry.get("event") or _DEFAULT_SEGMENT_EVENT),
                    "segments": _normalize_cognitive_segments(entry.get("segments")),
                }
            )
            continue
        if isinstance(entry, list):
            normalized.append(
                {
                    "seq": len(normalized) + 1,
                    "event": _DEFAULT_SEGMENT_EVENT,
                    "segments": _normalize_cognitive_segments(entry),
                }
            )
    return normalized


def _can_append_to_normalized_cognitive_segments_log(log_entries: Any) -> bool:
    """Return true when an existing log is already in append-log shape.

    ``append_cognitive_segments_snapshot`` is on the live streaming path.  The
    StreamHandler passes the already-normalized log returned by this module on
    every cognitive snapshot update.  Re-normalizing the full bounded log on
    every append copies and re-deduplicates up to 48 historical snapshots, which
    scales with total retained snapshot bytes rather than the incoming snapshot.

    This predicate intentionally verifies only the envelope/segment-type shape
    needed for safe append.  It does not deep-copy or JSON-normalize historical
    segment payloads; unknown/manual log shapes still fall back to the full
    normalizer above.
    """

    if not isinstance(log_entries, list):
        return False
    # Segment type strings repeat across the bounded log entries (a handful of
    # distinct types over up to 48 snapshots).  canonicalize_segment_type is a
    # pure, idempotent lookup, so memoize it per call instead of re-normalizing
    # the same type for every segment of every entry on every live event.
    normalized_type_cache: dict[str, str] = {}
    for expected_seq, entry in enumerate(log_entries, start=1):
        if not isinstance(entry, dict):
            return False
        if entry.get("seq") != expected_seq:
            return False
        event = entry.get("event")
        if event is not None and not isinstance(event, str):
            return False
        segments = entry.get("segments")
        if not isinstance(segments, list):
            return False
        for segment in segments:
            if not isinstance(segment, dict):
                return False
            segment_type = segment.get("type")
            if segment_type in (None, ""):
                continue
            if isinstance(segment_type, str):
                normalized_type = normalized_type_cache.get(segment_type)
                if normalized_type is None:
                    normalized_type = normalize_segment_type(segment_type)
                    normalized_type_cache[segment_type] = normalized_type
            else:
                normalized_type = normalize_segment_type(segment_type)
            if normalized_type != segment_type:
                return False
            # normalized_type == segment_type here and canonicalization is
            # idempotent, so this matches is_control_only_segment_type(normalized_type)
            # without a second canonicalization pass.
            if normalized_type in CONTROL_ONLY_SEGMENT_TYPES:
                return False
    return True


def append_cognitive_segments_snapshot(
    log_entries: Any,
    segments: Any,
    *,
    event: str = _DEFAULT_SEGMENT_EVENT,
    assume_log_entries_normalized: bool = False,
) -> list[dict[str, Any]]:
    using_normalized_log_fast_path = (
        assume_log_entries_normalized
        and _can_append_to_normalized_cognitive_segments_log(log_entries)
    )
    if using_normalized_log_fast_path:
        next_log = list(log_entries)
    else:
        next_log = normalize_cognitive_segments_log_entries(log_entries)
    normalized_segments = _normalize_cognitive_segments(segments)
    if next_log:
        previous_segments = next_log[-1].get("segments")
        snapshots_equivalent = (
            _are_equivalent_normalized_segment_snapshots(previous_segments, normalized_segments)
            if using_normalized_log_fast_path
            else _are_equivalent_segment_snapshots(previous_segments, normalized_segments)
        )
        if snapshots_equivalent:
            return next_log
    next_log.append(
        {
            "seq": len(next_log) + 1,
            "event": str(event or _DEFAULT_SEGMENT_EVENT),
            "segments": normalized_segments,
        }
    )
    return next_log


def extract_cognitive_segments_log(metadata: Any) -> list[dict[str, Any]]:
    if not isinstance(metadata, dict):
        return []

    raw_log = metadata.get(COGNITIVE_SEGMENTS_LOG_KEY)
    if isinstance(raw_log, list):
        return normalize_cognitive_segments_log_entries(raw_log)
    return []


def materialize_cognitive_segments_from_log(
    log_entries: Any,
    *,
    fallback_segments: Any = None,
    assume_normalized: bool = False,
) -> list[dict[str, Any]]:
    if assume_normalized and isinstance(log_entries, list):
        # The caller normalized this log immediately before handing it over, so
        # rebuilding it here is a second full deep-copy pass over every retained
        # snapshot — the dominant cost of a stream-progress checkpoint.  Skip
        # only that whole-log pass; the returned segments are still built as an
        # independent copy of the last snapshot, so callers keep the previous
        # "result does not alias the log" guarantee.
        normalized_log = log_entries
    else:
        normalized_log = normalize_cognitive_segments_log_entries(log_entries)
    log_segments = (
        _normalize_cognitive_segments(normalized_log[-1].get("segments"))
        if normalized_log
        else []
    )
    normalized_fallback = _normalize_cognitive_segments(fallback_segments)
    if not log_segments:
        return normalized_fallback
    if not normalized_fallback:
        return log_segments

    return _select_richer_segment_snapshot(
        log_segments=log_segments,
        fallback_segments=normalized_fallback,
    )


def materialize_cognitive_segments_from_metadata(
    metadata: Any,
    *,
    fallback_segments: Any = None,
) -> list[dict[str, Any]]:
    fallback = fallback_segments
    if fallback is None and isinstance(metadata, dict):
        fallback = metadata.get(COGNITIVE_SEGMENTS_KEY)
    return materialize_cognitive_segments_from_log(
        extract_cognitive_segments_log(metadata),
        fallback_segments=fallback,
    )


def with_materialized_cognitive_segments(
    metadata: dict[str, Any] | None,
    *,
    log_entries: Any | None = None,
    fallback_segments: Any = None,
    copy_metadata: bool = True,
    assume_normalized_log: bool = False,
) -> dict[str, Any]:
    if isinstance(metadata, dict):
        merged = copy.deepcopy(metadata) if copy_metadata else metadata
    else:
        merged = {}
    normalized_log = normalize_cognitive_segments_log_entries(
        log_entries if log_entries is not None else extract_cognitive_segments_log(merged),
        assume_normalized=assume_normalized_log,
    )

    if normalized_log:
        merged[COGNITIVE_SEGMENTS_LOG_KEY] = normalized_log

    effective_fallback = fallback_segments if fallback_segments is not None else merged.get(COGNITIVE_SEGMENTS_KEY)
    materialized = materialize_cognitive_segments_from_log(
        normalized_log,
        fallback_segments=effective_fallback,
        # ``normalized_log`` is this module's own output either way, so the
        # rebuild inside would always be redundant here.
        assume_normalized=True,
    )
    if normalized_log or materialized:
        merged[COGNITIVE_SEGMENTS_KEY] = materialized
    return merged


def materialize_stream_text_from_cognitive_segments(cognitive_segments: Any) -> str:
    segments = _normalize_cognitive_segments_readonly(cognitive_segments)
    text_chunks: list[str] = []
    for segment in segments:
        if is_non_renderable_segment_type(segment.get("type")):
            continue

        content_value = None
        for key in ("content", "text", "output", "result", "message"):
            candidate = segment.get(key)
            if candidate in (None, "", []):
                continue
            content_value = candidate
            break

        if content_value in (None, ""):
            continue

        extracted = _extract_text_preserve_spacing(ensure_ucf(content_value))
        if extracted:
            text_chunks.append(extracted)
    return "".join(text_chunks)


def materialize_thinking_text_from_cognitive_segments(cognitive_segments: Any) -> str:
    segments = _normalize_cognitive_segments_readonly(cognitive_segments)
    text_chunks: list[str] = []
    for segment in segments:
        if normalize_segment_type(segment.get("type")) != SegmentType.THINKING.value:
            continue

        content_value = None
        for key in ("content", "text", "output", "message"):
            candidate = segment.get(key)
            if candidate in (None, "", []):
                continue
            content_value = candidate
            break

        if content_value in (None, ""):
            continue

        extracted = _extract_text_preserve_spacing(ensure_ucf(content_value))
        if extracted:
            text_chunks.append(extracted)
    return "".join(text_chunks)


def materialize_stream_text_from_metadata(metadata: Any) -> str:
    segments = materialize_cognitive_segments_from_metadata(metadata)
    return materialize_stream_text_from_cognitive_segments(segments)


def materialize_thinking_text_from_metadata(metadata: Any) -> str:
    segments = materialize_cognitive_segments_from_metadata(metadata)
    return materialize_thinking_text_from_cognitive_segments(segments)


def materialize_stream_content_from_metadata(
    metadata: Any,
    *,
    fallback_content: Any = None,
) -> UniversalContent:
    rendered_text = materialize_stream_text_from_metadata(metadata)
    if rendered_text.strip():
        return ensure_ucf(rendered_text)
    preserved_content = extract_provider_preserved_assistant_content_from_metadata(metadata)
    if preserved_content not in (None, "", []):
        return ensure_ucf(preserved_content)
    if fallback_content is None:
        return ""
    return ensure_ucf(fallback_content)
