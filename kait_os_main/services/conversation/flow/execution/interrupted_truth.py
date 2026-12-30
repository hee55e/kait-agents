"""Single interrupted-truth owner for canonical transcript synthesis."""

from __future__ import annotations

from typing import Any

from kait_os_main.core.common.cognitive_segment import (
    materialize_cognitive_segments_from_metadata,
    with_materialized_cognitive_segments,
)
from kait_os_main.core.common.content import extract_text, to_content_parts
from kait_os_main.core.common.terminal_finality import is_terminal_finalization_interrupt_reason
from kait_os_main.core.common.tool_turn_repair import normalize_tool_turn_id
from kait_os_main.utils.json_utils import clone_json_value
from kait_os_main.services.conversation.flow.terminal import (
    build_canonical_turn_transcript,
    normalize_canonical_turn_transcript,
    resolve_assistant_content_from_canonical_turn_transcript,
)


def build_turn_truth_metadata(
    cognitive_segments: list[dict[str, Any]] | None = None,
    *,
    interrupted: bool = False,
    reason: str | None = None,
    trace_metadata: dict[str, Any] | None = None,
    base_metadata: dict[str, Any] | None = None,
    cognitive_segments_log: list[dict[str, Any]] | None = None,
    include_reason_field: bool = False,
    assume_owned_normalized_log: bool = False,
) -> dict[str, Any]:
    """Build the turn-truth metadata payload.

    ``assume_owned_normalized_log`` is an opt-in for callers that pass a
    ``cognitive_segments_log`` they privately own and that already came out of
    the cognitive-segment normalizer.  It lets the normalizer take its
    shape-verified fast path instead of deep-copying every retained snapshot.
    Callers passing a live/shared log must leave it False.
    """

    truth_metadata = clone_json_value(base_metadata) if isinstance(base_metadata, dict) else {}
    if interrupted:
        truth_metadata.setdefault("interrupted", True)
        if reason not in (None, ""):
            normalized_reason = str(reason)
            truth_metadata.setdefault("interrupt_reason", normalized_reason)
            if include_reason_field:
                truth_metadata.setdefault("reason", normalized_reason)
    if isinstance(trace_metadata, dict):
        for key in ("execution_id", "turn_id", "trace_key", "trace_key_source"):
            value = trace_metadata.get(key)
            if value in (None, ""):
                continue
            truth_metadata.setdefault(key, value)
    if cognitive_segments_log or cognitive_segments:
        # No defensive clones here: the normalizer never mutates its inputs and
        # returns independent copies (the fast path only shares entries the
        # caller has explicitly declared it owns).  ``truth_metadata`` is
        # already a private clone of ``base_metadata``, so re-copying it inside
        # would be a third full pass over the same payload.
        truth_metadata = with_materialized_cognitive_segments(
            truth_metadata,
            log_entries=cognitive_segments_log if isinstance(cognitive_segments_log, list) else None,
            fallback_segments=cognitive_segments if isinstance(cognitive_segments, list) else None,
            copy_metadata=False,
            assume_normalized_log=assume_owned_normalized_log,
        )
    return truth_metadata


def build_interrupted_ai_metadata(
    cognitive_segments: list[dict[str, Any]] | None = None,
    *,
    reason: str | None = None,
    trace_metadata: dict[str, Any] | None = None,
    base_metadata: dict[str, Any] | None = None,
    cognitive_segments_log: list[dict[str, Any]] | None = None,
    include_reason_field: bool = False,
) -> dict[str, Any]:
    return build_turn_truth_metadata(
        cognitive_segments,
        interrupted=True,
        reason=reason,
        trace_metadata=trace_metadata,
        base_metadata=base_metadata,
        cognitive_segments_log=cognitive_segments_log,
        include_reason_field=include_reason_field,
    )


def build_current_turn_truth_canonical_turn_transcript(
    *,
    metadata_payload: dict[str, Any] | None,
    assistant_output: Any = None,
    interrupt_reason: str | None = None,
    collapse_assistant_rows: bool = False,
    pending_tool_status: str = "interrupted",
    terminal_status: str | None = None,
    allow_unresolved_tool_turns: bool = False,
) -> list[dict[str, Any]] | None:
    payload = metadata_payload if isinstance(metadata_payload, dict) else {}
    if bool(payload.get("interrupted")) or interrupt_reason not in (None, ""):
        return build_interrupted_truth_canonical_turn_transcript(
            metadata_payload=payload,
            assistant_output=assistant_output,
            interrupt_reason=interrupt_reason,
            collapse_assistant_rows=collapse_assistant_rows,
            pending_tool_status=pending_tool_status,
            terminal_status=terminal_status,
        )
    canonical_turn_transcript = build_canonical_turn_transcript(
        assistant_output=assistant_output,
        cognitive_segments=materialize_cognitive_segments_from_metadata(payload),
        existing_canonical_turn_transcript=normalize_canonical_turn_transcript(payload.get("canonical_turn_transcript")),
        allow_unresolved_tool_turns=allow_unresolved_tool_turns,
    )
    return canonical_turn_transcript or None


def _collapse_interrupted_assistant_rows(
    *,
    canonical_turn_transcript: list[dict[str, Any]],
    assistant_output: Any = None,
) -> list[dict[str, Any]]:
    assistant_rows = [
        row
        for row in canonical_turn_transcript
        if isinstance(row, dict) and str(row.get("role") or "").strip().lower() == "assistant"
    ]
    if len(assistant_rows) <= 1:
        return canonical_turn_transcript

    merged_tool_calls: list[dict[str, Any]] = []
    seen_tool_call_ids: set[str] = set()
    for assistant_row in assistant_rows:
        for tool_call in assistant_row.get("tool_calls") or []:
            if not isinstance(tool_call, dict):
                continue
            tool_call_id = str(tool_call.get("id") or "").strip()
            dedupe_key = tool_call_id or repr(tool_call)
            if dedupe_key in seen_tool_call_ids:
                continue
            seen_tool_call_ids.add(dedupe_key)
            merged_tool_calls.append(tool_call)

    merged_assistant_content = resolve_assistant_content_from_canonical_turn_transcript(
        canonical_turn_transcript=canonical_turn_transcript,
        fallback_content=assistant_output,
    )

    collapsed_transcript: list[dict[str, Any]] = [
        {
            "role": "assistant",
            "content": merged_assistant_content,
            "tool_calls": merged_tool_calls or None,
        }
    ]
    collapsed_transcript.extend(
        row
        for row in canonical_turn_transcript
        if isinstance(row, dict) and str(row.get("role") or "").strip().lower() == "tool"
    )
    return collapsed_transcript


def _assistant_row_has_only_tool_use_content(row: dict[str, Any]) -> bool:
    parts = to_content_parts(row.get("content"))
    if not parts:
        return False
    for part in parts:
        if not isinstance(part, dict):
            return False
        if str(part.get("type") or "").strip().lower() != "tool_use":
            return False
    return True


def _assistant_row_has_visible_text_content(row: dict[str, Any]) -> bool:
    for part in to_content_parts(row.get("content")):
        if not isinstance(part, dict):
            continue
        if str(part.get("type") or "").strip().lower() != "text":
            continue
        if extract_text(part.get("text")).strip():
            return True
    return False


def _reorder_split_interrupted_assistant_tail(
    canonical_turn_transcript: list[dict[str, Any]] | None,
    *,
    already_normalized: bool = False,
) -> list[dict[str, Any]] | None:
    # Callers that hand over a transcript produced by
    # normalize_canonical_turn_transcript skip the second pass: the normalizer
    # is idempotent and its output is a fixed point (measured on 6 recovered
    # journals and on the pending-row/reorder/drop variants).
    normalized_transcript = (
        canonical_turn_transcript
        if already_normalized and isinstance(canonical_turn_transcript, list)
        else normalize_canonical_turn_transcript(canonical_turn_transcript)
    )
    if not normalized_transcript:
        return None

    reordered_transcript: list[dict[str, Any]] = []
    idx = 0
    while idx < len(normalized_transcript):
        current_row = normalized_transcript[idx]
        next_row = normalized_transcript[idx + 1] if idx + 1 < len(normalized_transcript) else None
        if (
            isinstance(next_row, dict)
            and str(current_row.get("role") or "").strip().lower() == "assistant"
            and str(next_row.get("role") or "").strip().lower() == "assistant"
            and _assistant_row_has_only_tool_use_content(current_row)
            and _assistant_row_has_visible_text_content(next_row)
            and not (next_row.get("tool_calls") or [])
        ):
            reordered_transcript.append(clone_json_value(next_row))
            reordered_transcript.append(clone_json_value(current_row))
            idx += 2
            continue

        reordered_transcript.append(clone_json_value(current_row))
        idx += 1

    return reordered_transcript



def _normalize_tool_call_id_set(values: Any) -> set[str]:
    if values in (None, ""):
        return set()
    if isinstance(values, (str, bytes)):
        candidates = [values]
    elif isinstance(values, (list, tuple, set)):
        candidates = list(values)
    else:
        candidates = [values]
    return {
        normalized_id
        for normalized_id in (normalize_tool_turn_id(candidate) for candidate in candidates)
        if normalized_id
    }


def _stream_error_payload(payload: dict[str, Any]) -> dict[str, Any]:
    stream_error = payload.get("stream_error")
    return stream_error if isinstance(stream_error, dict) else {}



def _resolve_explicit_pending_tool_ids(
    *,
    payload: dict[str, Any],
    interrupt_reason: str | None,
) -> set[str] | None:
    stream_error = _stream_error_payload(payload)
    reason_candidates = [
        interrupt_reason,
        payload.get("interrupt_reason"),
        payload.get("reason"),
        stream_error.get("reason"),
        stream_error.get("normalized_reason"),
        stream_error.get("diagnostic"),
        stream_error.get("stream_cutoff_kind"),
        stream_error.get("transition_reason"),
        stream_error.get("terminal_blocked_reason"),
    ]
    if not any(is_terminal_finalization_interrupt_reason(candidate) for candidate in reason_candidates):
        return None

    for source in (stream_error, payload):
        if not isinstance(source, dict) or "open_tool_call_ids" not in source:
            continue
        return _normalize_tool_call_id_set(source.get("open_tool_call_ids"))

    terminal_blocked_reason = stream_error.get("terminal_blocked_reason") or stream_error.get("stream_cutoff_kind")
    if is_terminal_finalization_interrupt_reason(terminal_blocked_reason):
        return set()
    return None


def _tool_call_id_from_tool_call(tool_call: dict[str, Any]) -> str:
    return normalize_tool_turn_id(
        tool_call.get("id") or tool_call.get("tool_call_id") or tool_call.get("tool_use_id")
    )


def _tool_call_id_from_tool_use_part(part: dict[str, Any]) -> str:
    return normalize_tool_turn_id(part.get("id") or part.get("tool_call_id") or part.get("tool_use_id"))


def _collect_resolved_tool_row_ids(canonical_turn_transcript: list[dict[str, Any]]) -> set[str]:
    resolved_ids: set[str] = set()
    for row in canonical_turn_transcript:
        if not isinstance(row, dict) or str(row.get("role") or "").strip().lower() != "tool":
            continue
        normalized_id = normalize_tool_turn_id(row.get("tool_call_id"))
        if normalized_id:
            resolved_ids.add(normalized_id)
    return resolved_ids


def _strip_uncovered_tool_turns(
    canonical_turn_transcript: list[dict[str, Any]],
    *,
    covered_tool_ids: set[str],
) -> list[dict[str, Any]]:
    stripped_transcript: list[dict[str, Any]] = []
    for row in canonical_turn_transcript:
        if not isinstance(row, dict) or str(row.get("role") or "").strip().lower() != "assistant":
            stripped_transcript.append(clone_json_value(row))
            continue

        filtered_content: list[dict[str, Any]] = []
        for part in to_content_parts(row.get("content")):
            if not isinstance(part, dict):
                continue
            if str(part.get("type") or "").strip().lower() == "tool_use":
                tool_call_id = _tool_call_id_from_tool_use_part(part)
                if tool_call_id and tool_call_id not in covered_tool_ids:
                    continue
            filtered_content.append(clone_json_value(part))

        filtered_tool_calls: list[dict[str, Any]] = []
        for tool_call in row.get("tool_calls") or []:
            if not isinstance(tool_call, dict):
                continue
            tool_call_id = _tool_call_id_from_tool_call(tool_call)
            if tool_call_id and tool_call_id not in covered_tool_ids:
                continue
            filtered_tool_calls.append(clone_json_value(tool_call))

        if not filtered_content and not filtered_tool_calls:
            continue

        next_row = clone_json_value(row)
        next_row["content"] = filtered_content
        next_row["tool_calls"] = filtered_tool_calls or None
        stripped_transcript.append(next_row)
    return stripped_transcript


def _build_interrupted_pending_tool_rows(
    canonical_turn_transcript: list[dict[str, Any]],
    *,
    explicit_pending_tool_ids: set[str] | None = None,
    already_normalized: bool = False,
) -> list[dict[str, Any]]:
    normalized_transcript = (
        canonical_turn_transcript
        if already_normalized and isinstance(canonical_turn_transcript, list)
        else normalize_canonical_turn_transcript(canonical_turn_transcript)
    )
    if not normalized_transcript:
        return []

    resolved_ids: set[str] = set()
    pending_by_id: dict[str, dict[str, str]] = {}

    def remember_pending(tool_call_id: Any, tool_name: Any) -> None:
        normalized_id = normalize_tool_turn_id(tool_call_id)
        if not normalized_id or normalized_id in pending_by_id:
            return
        raw_tool_call_id = str(tool_call_id or "").strip() or normalized_id
        resolved_name = str(tool_name or "").strip() or "unknown"
        pending_by_id[normalized_id] = {
            "tool_call_id": raw_tool_call_id,
            "name": resolved_name,
        }

    for row in normalized_transcript:
        role = str(row.get("role") or "").strip().lower()
        if role == "tool":
            tool_call_id = normalize_tool_turn_id(row.get("tool_call_id"))
            if tool_call_id:
                resolved_ids.add(tool_call_id)
            continue
        if role != "assistant":
            continue

        for tool_call in row.get("tool_calls") or []:
            if not isinstance(tool_call, dict):
                continue
            function_payload = tool_call.get("function") if isinstance(tool_call.get("function"), dict) else {}
            remember_pending(
                tool_call.get("id") or tool_call.get("tool_call_id") or tool_call.get("tool_use_id"),
                function_payload.get("name") or tool_call.get("name"),
            )

        for part in to_content_parts(row.get("content")):
            if not isinstance(part, dict):
                continue
            if str(part.get("type") or "").strip().lower() != "tool_use":
                continue
            remember_pending(
                part.get("id") or part.get("tool_call_id") or part.get("tool_use_id"),
                part.get("name"),
            )

    pending_rows: list[dict[str, Any]] = []
    for normalized_id, pending in pending_by_id.items():
        if normalized_id in resolved_ids:
            continue
        if explicit_pending_tool_ids is not None and normalized_id not in explicit_pending_tool_ids:
            continue
        pending_rows.append(
            {
                "role": "tool",
                "tool_call_id": pending["tool_call_id"],
                "name": pending["name"],
                "content": [{"type": "text", "text": '{"status": "interrupted"}'}],
            }
        )
    return pending_rows


def _close_pending_tool_turns_with_interrupted_results(
    canonical_turn_transcript: list[dict[str, Any]] | None,
    *,
    pending_tool_status: str = "interrupted",
    explicit_pending_tool_ids: set[str] | None = None,
    already_normalized: bool = False,
) -> list[dict[str, Any]] | None:
    normalized_transcript = (
        canonical_turn_transcript
        if already_normalized and isinstance(canonical_turn_transcript, list)
        else normalize_canonical_turn_transcript(canonical_turn_transcript)
    )
    if not normalized_transcript:
        return None
    pending_rows = _build_interrupted_pending_tool_rows(
        normalized_transcript,
        explicit_pending_tool_ids=explicit_pending_tool_ids,
        already_normalized=True,
    )
    if explicit_pending_tool_ids is not None:
        covered_tool_ids = _collect_resolved_tool_row_ids(normalized_transcript)
        covered_tool_ids.update(normalize_tool_turn_id(row.get("tool_call_id")) for row in pending_rows)
        covered_tool_ids.discard("")
        normalized_transcript = _strip_uncovered_tool_turns(
            normalized_transcript,
            covered_tool_ids=covered_tool_ids,
        )
        if not normalized_transcript:
            return None
        # Stripping can drop the leading assistant row, which the normalizer
        # rejects. Re-normalize here so the stages that trust already_normalized
        # still receive a fixed point, and so the outcome matches what the next
        # stage produced when it normalized this list itself.
        normalized_transcript = normalize_canonical_turn_transcript(normalized_transcript)
        if not normalized_transcript:
            return None
    if not pending_rows:
        return normalized_transcript

    normalized_pending_tool_status = str(pending_tool_status or "").strip() or "interrupted"
    for pending_row in pending_rows:
        pending_row["content"] = [
            {"type": "text", "text": '{"status": "' + normalized_pending_tool_status + '"}'}
        ]
    return [*normalized_transcript, *clone_json_value(pending_rows)]


def _drop_incomplete_terminal_assistant_tail(
    canonical_turn_transcript: list[dict[str, Any]] | None,
    *,
    terminal_status: str | None,
    has_completed_terminal_projection_provenance: bool = False,
    already_normalized: bool = False,
) -> list[dict[str, Any]] | None:
    normalized_transcript = (
        canonical_turn_transcript
        if already_normalized and isinstance(canonical_turn_transcript, list)
        else normalize_canonical_turn_transcript(canonical_turn_transcript)
    )
    if not normalized_transcript:
        return None
    if has_completed_terminal_projection_provenance:
        return normalized_transcript

    normalized_terminal_status = str(terminal_status or "").strip().lower()
    if normalized_terminal_status not in {"failed", "interrupted", "timeout"}:
        return normalized_transcript
    if len(normalized_transcript) < 2:
        return normalized_transcript

    last_row = normalized_transcript[-1]
    if str(last_row.get("role") or "").strip().lower() != "assistant":
        return normalized_transcript
    if last_row.get("tool_calls"):
        return normalized_transcript
    if not any(str(item.get("role") or "").strip().lower() == "tool" for item in normalized_transcript[:-1]):
        return normalized_transcript
    return clone_json_value(normalized_transcript[:-1])


def build_interrupted_truth_canonical_turn_transcript(
    *,
    metadata_payload: dict[str, Any] | None,
    assistant_output: Any = None,
    interrupt_reason: str | None = None,
    collapse_assistant_rows: bool = False,
    pending_tool_status: str = "interrupted",
    terminal_status: str | None = None,
    has_completed_terminal_projection_provenance: bool = False,
) -> list[dict[str, Any]] | None:
    """Build interrupted canonical transcript from transcript/segments truth only."""
    payload = metadata_payload if isinstance(metadata_payload, dict) else {}
    explicit_pending_tool_ids = _resolve_explicit_pending_tool_ids(
        payload=payload,
        interrupt_reason=interrupt_reason,
    )
    existing_canonical_turn_transcript = normalize_canonical_turn_transcript(payload.get("canonical_turn_transcript"))
    canonical_turn_transcript = build_canonical_turn_transcript(
        assistant_output=assistant_output,
        cognitive_segments=materialize_cognitive_segments_from_metadata(payload),
        existing_canonical_turn_transcript=existing_canonical_turn_transcript,
        allow_unresolved_tool_turns=True,
        existing_transcript_already_normalized=True,
    )
    # Every stage below returns a fixed point of the normalizer (measured on 6
    # recovered journals and on the pending-row/reorder/drop variants), so the
    # chain hands its own output on with already_normalized instead of
    # re-normalizing the same 86-row transcript once per stage.
    if not canonical_turn_transcript:
        canonical_turn_transcript = _close_pending_tool_turns_with_interrupted_results(
            existing_canonical_turn_transcript,
            pending_tool_status=pending_tool_status,
            explicit_pending_tool_ids=explicit_pending_tool_ids,
            already_normalized=True,
        )
        if not canonical_turn_transcript:
            return None
    else:
        canonical_turn_transcript = _close_pending_tool_turns_with_interrupted_results(
            canonical_turn_transcript,
            pending_tool_status=pending_tool_status,
            explicit_pending_tool_ids=explicit_pending_tool_ids,
            already_normalized=True,
        )
        if not canonical_turn_transcript:
            return None
    canonical_turn_transcript = _reorder_split_interrupted_assistant_tail(
        canonical_turn_transcript,
        already_normalized=True,
    )
    if not canonical_turn_transcript:
        return None
    canonical_turn_transcript = _drop_incomplete_terminal_assistant_tail(
        canonical_turn_transcript,
        terminal_status=terminal_status,
        has_completed_terminal_projection_provenance=has_completed_terminal_projection_provenance,
        already_normalized=True,
    )
    if not canonical_turn_transcript:
        return None
    if collapse_assistant_rows:
        return _collapse_interrupted_assistant_rows(
            canonical_turn_transcript=canonical_turn_transcript,
            assistant_output=assistant_output,
        )
    return canonical_turn_transcript
