"""Metadata persistence sanitization helpers."""

from __future__ import annotations

import json
import os
from typing import Final, TypeAlias, cast

from kait_os_main.core.common.cognitive_segment import (
    COGNITIVE_SEGMENTS_KEY,
    COGNITIVE_SEGMENTS_LOG_KEY,
    is_control_only_segment_type,
    is_tool_call_segment_type,
    is_tool_result_segment_type,
    materialize_thinking_text_from_metadata,
    with_materialized_cognitive_segments,
)
from kait_os_main.core.common.timestamps import normalize_iso_timestamp

from kait_os_main.core.common.tool_content_authority import (
    TOOL_CONTENT_AUTHORITY_METADATA_KEY,
    project_tool_presentation_result_metadata,
)
from kait_os_main.core.common.token_usage import (
    build_token_usage_payload,
    normalize_observed_usage_payload,
)
from kait_os_main.core.common.path_usage_observability import record_path_usage
from kait_os_main.core.common.request_analytics import (
    REQUEST_ANALYTICS_PERSISTED_KEYS,
    with_persistable_request_analytics,
)
from kait_os_main.utils.json_utils import clone_json_value
_RUNTIME_ONLY_ROOT_KEYS = {"config", "canonical_turn_transcript"}

# Per-iteration turn ``Message`` objects must not re-own payloads whose owner is
# the turn-level record: cognitive segments belong to the segment log/transcript
# owners and provider assistant blocks are already the message content.
TURN_MESSAGE_DUPLICATE_METADATA_KEYS: Final[frozenset[str]] = frozenset(
    {COGNITIVE_SEGMENTS_KEY, COGNITIVE_SEGMENTS_LOG_KEY, "anthropic_assistant_blocks"}
)
_COGNITIVE_SEGMENTS_LOG_MAX_ENTRIES = max(1, int(os.getenv("KAIT_PERSISTED_COGNITIVE_SEGMENTS_LOG_MAX_ENTRIES", "50") or "50"))
_COGNITIVE_SEGMENTS_LOG_MAX_BYTES = max(1024, int(os.getenv("KAIT_PERSISTED_COGNITIVE_SEGMENTS_LOG_MAX_BYTES", "262144") or "262144"))

MetadataPayload: TypeAlias = dict[str, object]
MetadataPayloadList: TypeAlias = list[MetadataPayload]

# Session compaction summary metadata must survive persistence.
_SESSION_COMPACTION_PERSISTABLE_KEYS = {
    "payload_kind",
    "session_compaction_mode",
    "session_compaction_cutoff_order",
    "session_compaction_snapshot_id",
    "session_compaction_active_prompt_count",
    "synthetic",
}

_GOAL_CONTINUATION_PERSISTABLE_KEYS = {
    "exclude_from_compaction_original_user_prompt",
}

# DB persisted metadata allowlist (single canonical contract)
_PERSISTABLE_METADATA_KEYS = {
    "actor",
    # Model-context rows remain durable inputs, but their display/meta projection
    # identity must survive persistence so history/UI read models can hide them.
    "is_meta",
    "visibility",
    "user_visible_projection",
    # Owner steering identity must survive the input-injection projection so a
    # later history -> Message rebuild retains the durable slicing boundary.
    "canonical_turn_transcript_hint",
    "input_injection_owner",
    # The attempt identity itself must survive too. The journal boundary carries
    # `input_injection_id` and the client matches its optimistic row against the
    # durable row by exactly this key. Omitting it here left every durable
    # steering row anonymous (0/5175) while the journal kept it (2298/6556), so
    # the client fell back to text/tail comparison and inserted a duplicate user
    # row that copied its neighbour's timestamp.
    "input_injection_id",
    "durable_owner_input_boundary",
    "durable_actor_input_boundary",
    "recursion_occurrence_group",
    "recursion_occurrence_index",
    "recursion_occurrence_expected_rows",
    "recursion_tool_batch",
    "attachments",
    "user_input_segments",
    "attachment_parse_results",
    "input_type",

    # Versioned recovery manifest for owner-scoped durable long user input.
    "long_input_asset",
    "owner_input_attestation",
    "execution_id",
    "turn_id",
    "assistant_boundary_id",

    # Verified terminal semantic-final authority. Provisional projection markers
    # may coexist for audit provenance; read models give this explicit contract
    # precedence only when all finality fields are satisfied.
    "assistant_response_finality",
    "timestamped_model_history",
    # The runtime suffix the live wire carried after </user_input> on this turn's
    # user message. Replayed history must re-attach it or the prefix diverges
    # at this row and every later cached token is lost.
    "user_prompt_runtime_suffix",
    "trace_key",
    "trace_key_source",
    "usage",
    "token_usage",
    "context_token_trace",
    "tool_context_trace",
    "billing",
    COGNITIVE_SEGMENTS_KEY,
    COGNITIVE_SEGMENTS_LOG_KEY,
    "ai_instance_name",
    "interrupted",
    "interrupt_reason",
    "interrupted_at",
    "openai_response_id",
    # GPT-6.3 Astra persistent reasoning: the 24h deadline (and its reason) must
    # survive persistence so the next turn can detect expiry and renew it with a
    # configuration_update item. Dropping it here silently disables renewal.
    "persistent_reasoning",
    "error",
    "error_code",
    "invalid_tool_arguments",
    "is_error_fallback",

    TOOL_CONTENT_AUTHORITY_METADATA_KEY,
    "synthetic_interrupted",
    "synthetic_interrupted_source",
    "synthetic_tool_result",
    "synthetic_tool_call_repair",
    "tool_result_repair_reason",
    # A synthetic closure proves only that no durable result exists. Persist the
    # started-but-unverified verdict so a reloaded turn never reads it as a
    # confirmed failure.
    "outcome_unknown",
    "dispatch_state",
    "tool_call_id_repaired",
    "original_tool_call_id",
    "tool_call_id_recovery_source",
    "orphan_tool_anchor_attached_to_previous_assistant",
    # worker_fact / projection anchors that must survive terminal assistant persistence
    "projection_kind",
    "projection_source",
    "ticket_id",
    "tool_call_id",
    "result_digest",
    "result_ssot",
    "worker_fact_result_digest",
    "worker_fact_result_ssot",
    # voice interrupt metadata
    "interrupt_time",
    "played_chars",
    "total_chars",
    "completion_ratio",
    "playback_mode",
    "played_segment_ids",
    "active_segment_id",
} | _SESSION_COMPACTION_PERSISTABLE_KEYS | _GOAL_CONTINUATION_PERSISTABLE_KEYS | REQUEST_ANALYTICS_PERSISTED_KEYS


def sanitize_message_metadata_for_persistence(
    metadata: MetadataPayload | None,
    *,
    drop_runtime_root_keys: bool = True,
    canonical_turn_transcript_owner: object | None = None,
) -> MetadataPayload:
    """Return persistence-safe metadata.

    Rules:
    - Build persisted payload from allowlisted keys only
    - Runtime-only keys (`config`, `canonical_turn_transcript`) are never persisted
    - A separately verified canonical transcript may prove that duplicate tool
      activity projections can be removed without copying that transcript into
      the metadata payload first.
    """
    if not isinstance(metadata, dict):
        return {}

    # Canonical transcript is a runtime-only persistence input, but it must be
    # visible to the metadata dedupe pass before allowlisting. Otherwise the
    # allowlist drops `canonical_turn_transcript` first and leaves duplicate
    # tool activity in persisted cognitiveSegments, splitting completed-history
    # SSOT between transcript rows and segment snapshots.
    transcript_deduped_metadata = dedupe_transcript_authoritative_metadata(
        metadata,
        keep_runtime_root_keys=True,
    )
    if (
        not _canonical_turn_transcript_owns_tool_activity(
            transcript_deduped_metadata.get("canonical_turn_transcript")
        )
        and _canonical_turn_transcript_owns_tool_activity(canonical_turn_transcript_owner)
    ):
        record_path_usage(
            "metadata_dedupe_path_usage",
            "metadata_persistence.sanitize_message_metadata_for_persistence",
            detail="canonical_turn_transcript_owner_hint",
        )
        _drop_transcript_owned_tool_activity_projections_in_place(
            transcript_deduped_metadata
        )
    persistable_metadata = with_persistable_request_analytics(transcript_deduped_metadata)
    projected: MetadataPayload = {}

    for key in _PERSISTABLE_METADATA_KEYS:
        if key in persistable_metadata:
            projected[key] = clone_json_value(persistable_metadata.get(key))

    presentation_metadata = project_tool_presentation_result_metadata(persistable_metadata)
    if presentation_metadata:
        projected.update(presentation_metadata)

    if drop_runtime_root_keys:
        for key in _RUNTIME_ONLY_ROOT_KEYS:
            projected.pop(key, None)

    return canonicalize_message_metadata_contract(projected)


def strip_parsed_attachment_metadata(metadata: MetadataPayload | None) -> MetadataPayload | None:
    """Drop deprecated parsed_attachments blobs from ad-hoc metadata payloads."""
    if not metadata or not isinstance(metadata, dict):
        return metadata
    if "parsed_attachments" not in metadata:
        return metadata
    return {key: value for key, value in metadata.items() if key != "parsed_attachments"}


def dedupe_transcript_authoritative_metadata(
    metadata: MetadataPayload | None,
    *,
    keep_runtime_root_keys: bool = True,
    transcript_owns_tool_activity: bool | None = None,
) -> MetadataPayload:
    """Strip duplicate root metadata owners when canonical transcript already owns tool activity.

    ``transcript_owns_tool_activity`` lets a caller that projects many rows from one
    canonical transcript reuse that single ownership decision instead of re-scanning
    the transcript for every row. Omitted, the decision is read from
    ``metadata["canonical_turn_transcript"]`` exactly as before.
    """
    if not isinstance(metadata, dict):
        return {}

    projected = cast(MetadataPayload, clone_json_value(metadata))
    owns_tool_activity = (
        _canonical_turn_transcript_owns_tool_activity(projected.get("canonical_turn_transcript"))
        if transcript_owns_tool_activity is None
        else bool(transcript_owns_tool_activity)
    )
    if owns_tool_activity:
        record_path_usage(
            "metadata_dedupe_path_usage",
            "metadata_persistence.dedupe_transcript_authoritative_metadata",
            detail="canonical_turn_transcript_owns_tool_activity",
        )
        _drop_transcript_owned_tool_activity_projections_in_place(projected)

    if not keep_runtime_root_keys:
        projected.pop("config", None)
        projected.pop("canonical_turn_transcript", None)
    return projected



def canonicalize_message_metadata_contract(
    metadata: MetadataPayload | None,
    *,
    transcript_owns_tool_activity: bool | None = None,
) -> MetadataPayload:
    """Normalize message metadata around canonical owners without persistence allowlisting."""
    if not isinstance(metadata, dict):
        return {}

    projected = dedupe_transcript_authoritative_metadata(
        metadata,
        keep_runtime_root_keys=True,
        transcript_owns_tool_activity=transcript_owns_tool_activity,
    )
    projected.pop("config", None)
    projected.pop("canonical_turn_transcript", None)
    projected.pop("thinking", None)
    projected.pop("reasoning", None)
    _drop_control_only_cognitive_segments_in_place(projected)
    _materialize_cognitive_segments_in_place(projected)
    _normalize_cognitive_segment_timestamps_in_place(projected)
    _cap_cognitive_segments_log_in_place(projected)
    _enforce_token_usage_ssot_in_place(projected)
    _drop_redundant_billing_usage_in_place(projected)
    _drop_redundant_reasoning_in_place(projected)
    return projected


def project_turn_message_metadata(metadata: MetadataPayload | None) -> MetadataPayload | None:
    """Project finished-iteration metadata onto the in-turn assistant ``Message``.

    Streaming and non-streaming response modes hand each finished iteration to
    the recursion loop through this single projection, so the turn message
    always carries the canonical contract (``token_usage`` owns usage and
    request traces) and never re-owns the turn-level payloads listed in
    ``TURN_MESSAGE_DUPLICATE_METADATA_KEYS``. An empty projection is returned as
    ``None`` so callers can keep ``Message.metadata`` optional.
    """
    if not isinstance(metadata, dict):
        return None
    projected = canonicalize_message_metadata_contract(metadata)
    for key in TURN_MESSAGE_DUPLICATE_METADATA_KEYS:
        projected.pop(key, None)
    return projected or None


def persistable_metadata_keys() -> frozenset[str]:
    """Read-only view of the persisted top-level allowlist for registry validation."""
    return frozenset(_PERSISTABLE_METADATA_KEYS)


def runtime_only_root_keys() -> frozenset[str]:
    """Read-only view of the root keys general sanitization strips before persistence."""
    return frozenset(_RUNTIME_ONLY_ROOT_KEYS)


def _is_control_only_segment(segment: object) -> bool:
    if not isinstance(segment, dict):
        return False
    return is_control_only_segment_type(segment.get("type"))



def _normalize_transcript_role(value: object) -> str:
    return str(value or "").strip().lower()



def _extract_transcript_tool_call_id(value: object) -> str | None:
    if not isinstance(value, dict):
        return None
    for key in ("id", "tool_call_id", "tool_use_id", "call_id", "callId"):
        raw = value.get(key)
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    return None



def _collect_content_tool_use_ids(content: object) -> set[str]:
    tool_use_ids: set[str] = set()
    if not isinstance(content, list):
        return tool_use_ids
    for part in content:
        if not isinstance(part, dict):
            continue
        if _normalize_transcript_role(part.get("type")) != "tool_use":
            continue
        tool_call_id = _extract_transcript_tool_call_id(part)
        if tool_call_id:
            tool_use_ids.add(tool_call_id)
    return tool_use_ids



def _collect_assistant_tool_call_ids(item: dict[str, object]) -> set[str]:
    tool_call_ids = _collect_content_tool_use_ids(item.get("content"))
    raw_tool_calls = item.get("tool_calls")
    if isinstance(raw_tool_calls, list):
        for tool_call in raw_tool_calls:
            tool_call_id = _extract_transcript_tool_call_id(tool_call)
            if tool_call_id:
                tool_call_ids.add(tool_call_id)
    return tool_call_ids



def _canonical_turn_transcript_owns_tool_activity(canonical_turn_transcript: object) -> bool:
    """Return True only when the transcript fully owns completed tool turns.

    A transcript with orphan ``role=tool`` rows or assistant tool-call ids without
    matching tool result rows is not a complete owner. In that case metadata
    ``cognitiveSegments`` may be the only Studio-restorable tool trace, so it must
    not be deduped away as a duplicate projection.
    """
    if not isinstance(canonical_turn_transcript, list):
        return False

    assistant_tool_ids: set[str] = set()
    tool_result_ids: set[str] = set()

    for item in canonical_turn_transcript:
        if not isinstance(item, dict):
            continue
        role = _normalize_transcript_role(item.get("role"))
        if role == "assistant":
            assistant_tool_ids.update(_collect_assistant_tool_call_ids(item))
            continue
        if role == "tool":
            tool_call_id = _extract_transcript_tool_call_id(item)
            if tool_call_id:
                tool_result_ids.add(tool_call_id)

    if not assistant_tool_ids:
        return False
    return assistant_tool_ids.issubset(tool_result_ids) and tool_result_ids.issubset(assistant_tool_ids)


def canonical_turn_transcript_owns_tool_activity(canonical_turn_transcript: object) -> bool:
    """Public read-only view of the transcript tool-activity ownership decision."""
    return _canonical_turn_transcript_owns_tool_activity(canonical_turn_transcript)



def _is_tool_activity_segment(segment: object) -> bool:
    if not isinstance(segment, dict):
        return False
    segment_type = segment.get("type")
    return is_tool_call_segment_type(segment_type) or is_tool_result_segment_type(segment_type)



_TOOL_PRESENTATION_PROJECTION_FIELDS = (
    "output_type",
    "hide_tool_call",
    "saved_images",
    "saved_videos",
    "saved_audios",
    "artifact_data",
    "template_override",
)
_TOOL_PRESENTATION_IDENTITY_FIELDS = (
    "type",
    "tool_call_id",
    "tool_use_id",
    "call_id",
    "callId",
    "tool_name",
    "provider",
    "native_tool_provider",
    "provider_native_tool_name",
    "attribution_provider",
    "usage_observability",
    "node_id",
    "processor_name",
    "processor_id",
    "timestamp",
    "completed",
    "status",
)


def _project_tool_presentation_segment(segment: object) -> MetadataPayload | None:
    """Keep Studio-only presentation data after transcript semantic dedupe."""
    if not _is_tool_activity_segment(segment) or not isinstance(segment, dict):
        return None
    if not any(field in segment and segment.get(field) is not None for field in _TOOL_PRESENTATION_PROJECTION_FIELDS):
        return None

    projected: MetadataPayload = {}
    for field in (*_TOOL_PRESENTATION_IDENTITY_FIELDS, *_TOOL_PRESENTATION_PROJECTION_FIELDS):
        if field in segment:
            projected[field] = clone_json_value(segment.get(field))
    return projected


def _filter_non_tool_activity_segments(segments: object) -> MetadataPayloadList:
    if not isinstance(segments, list):
        return []

    filtered: MetadataPayloadList = []
    for segment in segments:
        if not isinstance(segment, dict):
            continue
        if not _is_tool_activity_segment(segment):
            filtered.append(segment)
            continue
        presentation_projection = _project_tool_presentation_segment(segment)
        if presentation_projection:
            filtered.append(presentation_projection)
    return filtered



def _drop_transcript_owned_tool_activity_projections_in_place(projected: MetadataPayload) -> None:
    projected.pop("tool_logs", None)

    segments = projected.get(COGNITIVE_SEGMENTS_KEY)
    if isinstance(segments, list):
        filtered_segments = _filter_non_tool_activity_segments(segments)
        if filtered_segments:
            projected[COGNITIVE_SEGMENTS_KEY] = filtered_segments
        else:
            projected.pop(COGNITIVE_SEGMENTS_KEY, None)

    log_entries = projected.get(COGNITIVE_SEGMENTS_LOG_KEY)
    if isinstance(log_entries, list):
        filtered_log_entries: MetadataPayloadList = []
        for entry in log_entries:
            if not isinstance(entry, dict):
                continue
            filtered_segments = _filter_non_tool_activity_segments(entry.get("segments"))
            next_entry = cast(MetadataPayload, clone_json_value(entry))
            if filtered_segments:
                next_entry["segments"] = filtered_segments
                filtered_log_entries.append(next_entry)
        if filtered_log_entries:
            projected[COGNITIVE_SEGMENTS_LOG_KEY] = filtered_log_entries
        else:
            projected.pop(COGNITIVE_SEGMENTS_LOG_KEY, None)


def _drop_control_only_cognitive_segments_in_place(projected: MetadataPayload) -> None:
    segments = projected.get(COGNITIVE_SEGMENTS_KEY)
    if isinstance(segments, list):
        next_segments = [segment for segment in segments if not _is_control_only_segment(segment)]
        merged = with_materialized_cognitive_segments(
            projected,
            log_entries=projected.get(COGNITIVE_SEGMENTS_LOG_KEY),
            fallback_segments=next_segments,
        )
        projected.clear()
        projected.update(merged)

    log_entries = projected.get(COGNITIVE_SEGMENTS_LOG_KEY)
    if isinstance(log_entries, list):
        for entry in log_entries:
            if not isinstance(entry, dict):
                continue
            entry_segments = entry.get("segments")
            if not isinstance(entry_segments, list):
                continue
            entry["segments"] = [segment for segment in entry_segments if not _is_control_only_segment(segment)]


def _json_size_bytes(value: object) -> int:
    try:
        return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    except Exception:
        return 0


def _cap_cognitive_segments_log_in_place(projected: MetadataPayload) -> None:
    log_entries = projected.get(COGNITIVE_SEGMENTS_LOG_KEY)
    if not isinstance(log_entries, list):
        return

    capped_entries = [entry for entry in log_entries if isinstance(entry, dict)][-_COGNITIVE_SEGMENTS_LOG_MAX_ENTRIES:]
    while capped_entries and _json_size_bytes(capped_entries) > _COGNITIVE_SEGMENTS_LOG_MAX_BYTES:
        capped_entries.pop(0)

    if capped_entries:
        for index, entry in enumerate(capped_entries, start=1):
            entry["seq"] = index
        projected[COGNITIVE_SEGMENTS_LOG_KEY] = capped_entries
    else:
        projected.pop(COGNITIVE_SEGMENTS_LOG_KEY, None)


def _materialize_cognitive_segments_in_place(projected: MetadataPayload) -> None:
    materialized = with_materialized_cognitive_segments(
        projected,
        log_entries=projected.get(COGNITIVE_SEGMENTS_LOG_KEY),
        fallback_segments=projected.get(COGNITIVE_SEGMENTS_KEY),
    )
    projected.clear()
    projected.update(materialized)


def _normalize_segment_timestamp_in_place(segment: object) -> None:
    if not isinstance(segment, dict):
        return
    normalized = normalize_iso_timestamp(segment.get("timestamp"))
    if isinstance(normalized, str):
        segment["timestamp"] = normalized


def _normalize_cognitive_segment_timestamps_in_place(projected: MetadataPayload) -> None:
    segments = projected.get(COGNITIVE_SEGMENTS_KEY)
    if isinstance(segments, list):
        for segment in segments:
            _normalize_segment_timestamp_in_place(segment)

    log_entries = projected.get(COGNITIVE_SEGMENTS_LOG_KEY)
    if isinstance(log_entries, list):
        for entry in log_entries:
            if not isinstance(entry, dict):
                continue
            entry_segments = entry.get("segments")
            if not isinstance(entry_segments, list):
                continue
            for segment in entry_segments:
                _normalize_segment_timestamp_in_place(segment)


def _extract_authoritative_usage(token_usage: object, usage_root: object) -> dict[str, int]:
    if isinstance(token_usage, dict):
        totals = token_usage.get("totals")
        if isinstance(totals, dict):
            normalized = normalize_observed_usage_payload(totals)
            if normalized:
                return normalized
        usage = token_usage.get("usage")
        if isinstance(usage, dict):
            normalized = normalize_observed_usage_payload(usage)
            if normalized:
                return normalized

    if isinstance(usage_root, dict):
        normalized = normalize_observed_usage_payload(usage_root)
        if normalized:
            return normalized

    return {}


def _normalize_token_usage_record_in_place(record: object) -> None:
    if not isinstance(record, dict):
        return

    usage_candidate = record.get("totals")
    if not isinstance(usage_candidate, dict):
        usage_candidate = record.get("usage")

    normalized = normalize_observed_usage_payload(usage_candidate if isinstance(usage_candidate, dict) else {})
    if normalized and any(int(value or 0) > 0 for value in normalized.values()):
        record["totals"] = clone_json_value(normalized)
    else:
        record.pop("totals", None)
    record.pop("usage", None)


def _token_usage_record_has_meaningful_content(record: object) -> bool:
    if not isinstance(record, dict):
        return False
    totals = record.get("totals")
    if isinstance(totals, dict) and any(int(value or 0) > 0 for value in totals.values()):
        return True
    for key in ("prompt", "context", "tools", "tool_context"):
        value = record.get(key)
        if isinstance(value, dict) and value:
            return True
    overflow_recovery_mode = record.get("overflow_recovery_mode")
    return isinstance(overflow_recovery_mode, str) and bool(overflow_recovery_mode.strip())


_TURN_OWNED_TOKEN_USAGE_TRACE_KEYS = ("context", "tools", "tool_context")


def _drop_turn_owned_traces_from_iteration_in_place(record: object) -> None:
    """Strip turn-level trace footprints from one persisted iteration record.

    ``token_usage.context``/``tools``/``tool_context`` already own the turn's
    context, tool-catalog and tool-context traces.  Every iteration carried a
    full copy of the same payload, so a 64-iteration turn stored the identical
    tool catalog 64 times (measured: 2.81MB of iterations, of which 98.9% were
    these three keys and every ``tools`` blob was byte-identical).  The persisted
    consumers -- token ledger pricing projection and dashboard cache metrics --
    read only ``totals``, and the metadata registry declares no
    ``token_usage.iterations.*`` sub-keys.

    Callers must run ``_token_usage_record_has_meaningful_content`` *before*
    this, because that predicate treats these keys as evidence of meaningful
    content; stripping first would silently change which iterations survive.
    """
    if not isinstance(record, dict):
        return
    for key in _TURN_OWNED_TOKEN_USAGE_TRACE_KEYS:
        record.pop(key, None)


def _enforce_token_usage_ssot_in_place(projected: MetadataPayload) -> None:
    token_usage = projected.get("token_usage")
    usage_root = projected.get("usage")
    root_context_token_trace = projected.get("context_token_trace")
    root_context_payload = (
        clone_json_value(root_context_token_trace)
        if isinstance(root_context_token_trace, dict) and root_context_token_trace
        else None
    )
    root_tool_context_trace = projected.get("tool_context_trace")
    root_tool_context_payload = (
        clone_json_value(root_tool_context_trace)
        if isinstance(root_tool_context_trace, dict) and root_tool_context_trace
        else None
    )
    authoritative_usage = _extract_authoritative_usage(token_usage, usage_root)

    normalized_token_usage = clone_json_value(token_usage) if isinstance(token_usage, dict) else None
    if normalized_token_usage is None and (authoritative_usage or root_context_payload or root_tool_context_payload):
        normalized_token_usage = build_token_usage_payload(
            usage=authoritative_usage or None,
            context_token_trace=root_context_payload if isinstance(root_context_payload, dict) else None,
            tool_context_trace=root_tool_context_payload if isinstance(root_tool_context_payload, dict) else None,
        ) or {}

    if isinstance(normalized_token_usage, dict):
        if root_context_payload and not isinstance(normalized_token_usage.get("context"), dict):
            normalized_token_usage["context"] = root_context_payload
        if root_tool_context_payload and not isinstance(normalized_token_usage.get("tool_context"), dict):
            normalized_token_usage["tool_context"] = root_tool_context_payload
        iterations = normalized_token_usage.get("iterations")
        if isinstance(iterations, list):
            meaningful_iterations: list[object] = []
            for record in iterations:
                _normalize_token_usage_record_in_place(record)
                if _token_usage_record_has_meaningful_content(record):
                    _drop_turn_owned_traces_from_iteration_in_place(record)
                    meaningful_iterations.append(record)
            if meaningful_iterations:
                normalized_token_usage["iterations"] = meaningful_iterations
            else:
                normalized_token_usage.pop("iterations", None)
        if authoritative_usage:
            normalized_token_usage["totals"] = clone_json_value(authoritative_usage)
        _normalize_token_usage_record_in_place(normalized_token_usage)
        if _token_usage_record_has_meaningful_content(normalized_token_usage) or (
            isinstance(normalized_token_usage.get("iterations"), list) and normalized_token_usage.get("iterations")
        ):
            projected["token_usage"] = normalized_token_usage
        else:
            projected.pop("token_usage", None)
    else:
        projected.pop("token_usage", None)

    # Persisted metadata SSOT: token_usage only.
    # ``context_token_trace`` and ``tool_context_trace`` may arrive as runtime root
    # diagnostics/live projections, but the persisted owners are
    # ``token_usage.context`` and ``token_usage.tool_context`` to avoid storing the
    # same footprint twice.
    projected.pop("usage", None)
    projected.pop("context_token_trace", None)
    projected.pop("tool_context_trace", None)


def _drop_redundant_billing_usage_in_place(projected: MetadataPayload) -> None:
    billing = projected.get("billing")
    if isinstance(billing, dict):
        billing.pop("usage", None)


def _drop_redundant_reasoning_in_place(projected: MetadataPayload) -> None:
    reasoning = projected.get("reasoning")
    if not isinstance(reasoning, str) or not reasoning.strip():
        return
    if materialize_thinking_text_from_metadata(projected).strip():
        projected.pop("reasoning", None)
