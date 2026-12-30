from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import NAMESPACE_DNS, UUID, uuid5

from kait_os_main.core.common.content import has_visible_content as _has_visible_content
from kait_os_main.core.common.history_compaction import (
    find_latest_completed_session_compaction_summary,
    has_completed_session_compaction_boundary_before_index,
    project_history_for_model,
)
from kait_os_main.core.common.metadata_persistence import (
    canonical_turn_transcript_owns_tool_activity,
    canonicalize_message_metadata_contract,
)
from kait_os_main.core.common.session_compaction_provenance import (
    propagate_runtime_owned_session_compaction_summary_provenance,
)
from kait_os_main.core.common.session_compaction_runtime import (
    normalize_occurrence_expected_rows,
)
from kait_os_main.core.common.tool_activity import get_tool_args
from kait_os_main.core.common.tool_result_normalizer import normalize_tool_result_message_content
from kait_os_main.core.execution.semantic_durable_ledger import (
    JOURNAL_EVENT_TYPE_ASSISTANT_STREAM_PROGRESS,
    JOURNAL_EVENT_TYPE_ASSISTANT_TEXT_PIECE,
    JOURNAL_EVENT_TYPE_CANONICAL_TURN_PROJECTION_RECONCILED,
    JOURNAL_EVENT_TYPE_GOAL_PUBLICATION_HELD,
    JOURNAL_EVENT_TYPE_PARTIAL_CONTENT,
    JOURNAL_EVENT_TYPE_TERMINAL_PROJECTION_COMMITTED,
    is_semantic_durable_event_type,
)
from kait_os_main.core.runtime.service_ports import normalize_canonical_turn_transcript
from kait_os_main.crud.execution import crud_execution_event_journal
from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal
from kait_os_main.services.conversation.flow import (
    build_canonical_turn_transcript,
    build_interrupted_truth_canonical_turn_transcript,
    collect_unresolved_tool_turn_ids,
    resolve_assistant_content_from_canonical_turn_transcript,
    resolve_terminal_final_response_from_canonical_turn_transcript,
)
from kait_os_main.services.execution.canonical_turn_projection_recovery import (
    verify_canonical_turn_projection_reconciliation,
)
from kait_os_main.services.execution.recovery_contracts import (
    RecoveredExecutionEventEnvelope,
    RecoveredHistoryRowDraft,
)
from kait_os_main.utils.json_utils import clone_json_value
from kait_os_main.utils.text_coercion import coerce_optional_text

logger = logging.getLogger(__name__)

_TERMINAL_EVENT_TYPES = frozenset(
    {
        "execution_completed",
        "execution_failed",
        "execution_cancelled",
        "execution_timeout",
        "terminal_projection_committed",
    }
)
_STREAM_SEGMENT_EVENT_TYPES = frozenset(
    {
        JOURNAL_EVENT_TYPE_ASSISTANT_STREAM_PROGRESS,
        JOURNAL_EVENT_TYPE_PARTIAL_CONTENT,
    }
)
_NONCOMPLETED_TERMINAL_EVENT_TYPES = frozenset(
    {
        "execution_failed",
        "execution_cancelled",
        "execution_timeout",
    }
)
_LIVE_SEGMENT_METADATA_KEYS = frozenset(
    {
        "cognitiveSegments",
        "cognitive_segments",
        "cognitive_segments_log",
        "segment_updates",
        "tool_logs",
    }
)
_RECOVERED_HISTORY_MESSAGE_NAMESPACE = UUID(str(uuid5(NAMESPACE_DNS, "kait-os-main-recovered-history-message")))
_LEGACY_ROUTINE_STREAM_CHECKPOINT_SOURCE = "conversation_stream_progress_checkpoint"
_LEGACY_ROUTINE_STREAM_CHECKPOINT_KIND = (
    "provisional_assistant_stream_progress_checkpoint"
)
_ASSISTANT_RESPONSE_FINALITY_KEY = "assistant_response_finality"
_JOURNAL_TAIL_PROJECTION_METADATA_KEY = "journal_tail_projection_recovery"
_JOURNAL_TAIL_PROJECTION_SCHEMA = "kait.journal_tail_projection_recovery.v1"


def _decode_legacy_routine_stream_checkpoint_metadata(
    metadata: dict[str, Any] | None,
) -> dict[str, Any]:
    """Decode a persisted retired-writer event without creating a new checkpoint."""

    projected = clone_json_value(metadata) if isinstance(metadata, dict) else {}
    if not isinstance(projected, dict):
        projected = {}
    projected["projection_kind"] = _LEGACY_ROUTINE_STREAM_CHECKPOINT_KIND
    projected["projection_source"] = _LEGACY_ROUTINE_STREAM_CHECKPOINT_SOURCE

    finality = projected.get(_ASSISTANT_RESPONSE_FINALITY_KEY)
    has_explicit_terminal_finality = bool(
        isinstance(finality, dict)
        and str(finality.get("schema") or "").strip()
        == "kait.assistant_response_finality.v1"
        and str(finality.get("state") or "").strip().lower() == "final"
        and finality.get("terminal") is True
        and finality.get("semantic_final") is True
        and finality.get("durable_checkpoint") is True
    )
    if not has_explicit_terminal_finality:
        projected[_ASSISTANT_RESPONSE_FINALITY_KEY] = {
            "schema": "kait.assistant_response_finality.v1",
            "state": "provisional",
            "terminal": False,
            "semantic_final": False,
            "durable_checkpoint": True,
            "reason": "stream_progress_checkpoint",
        }
    return projected

def _filter_canonical_turn_transcript(raw_messages: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_messages, list):
        return []
    return normalize_canonical_turn_transcript(raw_messages)


_NO_TRANSCRIPT_OVERRIDE = object()


def _normalized_transcript_is_nonempty(raw_messages: Any) -> bool:
    """Cheap truthiness mirror of ``normalize_canonical_turn_transcript``.

    The normalizer keeps only dict rows whose role is assistant/tool, drops the
    whole list unless the first surviving row is an assistant row, and its replay
    dedupe always keeps that first assistant row (nothing is seen yet, so it can
    never be classified as a replay). A non-empty result is therefore decidable
    from the raw list without cloning or reordering a single row.
    """
    if not isinstance(raw_messages, list):
        return False
    for item in raw_messages:
        if isinstance(item, dict):
            role = str(item.get("role") or "").strip().lower()
            if role in {"assistant", "tool"}:
                return role == "assistant"
    return False


def _canonicalize_deferred_metadata(
    raw_metadata: dict[str, Any],
    transcript_raw: Any,
    normalized_transcript: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Canonicalize checkpoint metadata without cloning the transcript into it.

    The eager path copied the normalized transcript into ``raw_metadata`` so the
    dedupe pass could read the tool-activity ownership decision from it, then
    dropped the key again. Passing the decision directly removes two full
    transcript clones per checkpoint.
    """
    if transcript_raw is _NO_TRANSCRIPT_OVERRIDE:
        owns_tool_activity = canonical_turn_transcript_owns_tool_activity(
            raw_metadata.get("canonical_turn_transcript")
        )
    else:
        owns_tool_activity = canonical_turn_transcript_owns_tool_activity(
            normalized_transcript
            if normalized_transcript is not None
            else _filter_canonical_turn_transcript(transcript_raw)
        )
    projected = canonicalize_message_metadata_contract(
        raw_metadata,
        transcript_owns_tool_activity=owns_tool_activity,
    )
    projected.pop("tool_logs", None)
    return projected


def _has_completed_post_tool_projection_provenance(
    event_envelope: RecoveredExecutionEventEnvelope,
    canonical_turn_transcript: list[dict[str, Any]],
    *,
    already_normalized: bool = False,
) -> bool:
    if event_envelope.event_type != JOURNAL_EVENT_TYPE_TERMINAL_PROJECTION_COMMITTED:
        return False
    if str(event_envelope.data.get("status") or "").strip().lower() != "completed":
        return False
    if not canonical_turn_transcript or collect_unresolved_tool_turn_ids(
        canonical_turn_transcript, already_normalized=already_normalized
    ):
        return False

    last_row = canonical_turn_transcript[-1]
    if str(last_row.get("role") or "").strip().lower() != "assistant":
        return False
    if last_row.get("tool_calls"):
        return False
    if not any(
        str(item.get("role") or "").strip().lower() == "tool"
        for item in canonical_turn_transcript[:-1]
    ):
        return False

    terminal_final_content = resolve_terminal_final_response_from_canonical_turn_transcript(
        canonical_turn_transcript=canonical_turn_transcript,
        fallback_content=None,
        already_normalized=already_normalized,
    )
    if not _has_visible_content(terminal_final_content):
        return False

    committed_content = event_envelope.data.get("content")
    transcript_final_content = resolve_assistant_content_from_canonical_turn_transcript(
        canonical_turn_transcript=canonical_turn_transcript,
        fallback_content=None,
        already_normalized=already_normalized,
    )
    return bool(
        _has_visible_content(committed_content)
        and committed_content == transcript_final_content
    )


def _metadata_without_live_segment_snapshot_owners(metadata: dict[str, Any]) -> dict[str, Any]:
    sanitized = clone_json_value(metadata)
    for key in _LIVE_SEGMENT_METADATA_KEYS:
        sanitized.pop(key, None)
    return sanitized


def _build_recovered_message_id(snapshot: RecoveredExecutionSnapshot, idx: int) -> str:
    return str(
        uuid5(
            _RECOVERED_HISTORY_MESSAGE_NAMESPACE,
            f"{snapshot.execution_id}:{snapshot.last_seq}:{snapshot.turn_id or ''}:{idx}",
        )
    )


def _extract_event_payload(
    event: ExecutionEventJournal | dict[str, Any],
    *,
    clone_payload: bool = True,
) -> RecoveredExecutionEventEnvelope:
    return RecoveredExecutionEventEnvelope.from_event(event, clone_payload=clone_payload)


def _raw_event_seq(event: ExecutionEventJournal | dict[str, Any]) -> int | None:
    """Read the event seq without deep-cloning the payload.

    Mirrors ``RecoveredExecutionEventEnvelope.from_event`` seq resolution exactly so
    a caller can skip events before paying for the payload clone.
    """
    if isinstance(event, dict):
        raw_payload = event.get("payload") if isinstance(event.get("payload"), dict) else event
        payload_seq = raw_payload.get("seq") if isinstance(raw_payload, dict) else None
        return int(payload_seq) if isinstance(payload_seq, int) else None
    event_seq = getattr(event, "seq", None)
    return int(event_seq) if isinstance(event_seq, int) else None


def _raw_event_type(event: ExecutionEventJournal | dict[str, Any]) -> str | None:
    """Read the event type without building an envelope.

    Mirrors ``RecoveredExecutionEventEnvelope.from_event`` event_type resolution
    exactly so the snapshot loop can skip events the semantic durable gate
    discards before paying for envelope construction (588 of 2,311 events on the
    six probe journals, 7.6us each).
    """
    if isinstance(event, dict):
        raw_payload = event.get("payload") if isinstance(event.get("payload"), dict) else event
        payload_type = raw_payload.get("event_type") if isinstance(raw_payload, dict) else None
        return coerce_optional_text(event.get("event_type") or payload_type)
    payload = getattr(event, "payload", None)
    payload_type = payload.get("event_type") if isinstance(payload, dict) else None
    return coerce_optional_text(getattr(event, "event_type", None)) or coerce_optional_text(payload_type)


_TOOL_BARRIER_CALL_EVENT_TYPES = frozenset({"tool_call", "tool_call_start"})
_TOOL_BARRIER_RESULT_EVENT_TYPES = frozenset({"tool_result", "tool_error"})
_TOOL_BARRIER_INTERRUPTION_EVENT_TYPES = frozenset(
    {
        "execution_failed",
        "execution_cancelled",
        "execution_timeout",
        "pipeline_interrupted",
        "stream_error_terminalization",
    }
)
_TOOL_BARRIER_PRESENTATION_METADATA_KEYS = (
    "output_type",
    "hide_tool_call",
    "saved_images",
    "saved_videos",
    "saved_audios",
    "artifact_data",
    "template_override",
    "error_code",
    "is_error_fallback",
)


def _tool_barrier_identity(data: dict[str, Any]) -> str | None:
    return coerce_optional_text(
        data.get("tool_call_id")
        or data.get("tool_use_id")
        or data.get("call_id")
        or data.get("callId")
        or data.get("id")
    )


def _tool_barrier_name(data: dict[str, Any]) -> str:
    return coerce_optional_text(data.get("tool_name") or data.get("name")) or "unknown"


def _normalize_tool_barrier_args(tool_args: Any) -> dict[str, Any]:
    if isinstance(tool_args, dict):
        return clone_json_value(tool_args)
    if isinstance(tool_args, str):
        try:
            parsed = json.loads(tool_args)
        except (TypeError, ValueError):
            return {}
        if isinstance(parsed, dict):
            return clone_json_value(parsed)
    return {}


def _build_tool_barrier_call_payload(
    *,
    tool_call_id: str,
    tool_name: str,
    tool_args: Any,
) -> tuple[dict[str, Any], dict[str, Any]]:
    normalized_tool_args = _normalize_tool_barrier_args(tool_args)
    tool_use_part = {
        "type": "tool_use",
        "id": tool_call_id,
        "name": tool_name,
        "input": clone_json_value(normalized_tool_args),
    }
    tool_call = {
        "id": tool_call_id,
        "type": "function",
        "function": {
            "name": tool_name,
            "arguments": json.dumps(normalized_tool_args, ensure_ascii=False, sort_keys=True),
        },
    }
    return tool_use_part, tool_call


def _build_tool_barrier_result_content(data: dict[str, Any]) -> str | list[dict[str, Any]]:
    if "result" in data:
        raw_result = data.get("result")
    elif "output" in data:
        raw_result = data.get("output")
    elif "error" in data:
        raw_result = {
            "error": clone_json_value(data.get("error")),
            "status": data.get("status") or "error",
        }
    else:
        raw_result = {"status": data.get("status") or "completed"}
    return normalize_tool_result_message_content(raw_result)


@dataclass(slots=True)
class _OrderedJournalTailProjection:
    transcript: list[dict[str, Any]] = field(default_factory=list)
    first_seq: int | None = None
    last_seq: int | None = None
    blocked_reason: str | None = None


def _journal_tail_interruption_status(event_type: str, data: dict[str, Any]) -> str:
    """Map a terminal interruption event to the pending tool status it proves."""

    declared = str(data.get("status") or "").strip().lower()
    if declared in {"failed", "timeout"}:
        return declared
    if event_type == "execution_failed":
        return "failed"
    if event_type == "execution_timeout":
        return "timeout"
    return "interrupted"


def _journal_tail_projection_metadata(
    *,
    first_seq: int | None,
    last_seq: int | None,
    piece_ids: list[str] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "schema": _JOURNAL_TAIL_PROJECTION_SCHEMA,
        "first_seq": first_seq,
        "last_seq": last_seq,
    }
    if piece_ids:
        payload["assistant_piece_ids"] = list(piece_ids)
    return {_JOURNAL_TAIL_PROJECTION_METADATA_KEY: payload}


def _assistant_piece_content(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, list):
        return [clone_json_value(item) for item in value if isinstance(item, dict)]
    if isinstance(value, dict):
        return [clone_json_value(value)]
    text = coerce_optional_text(value)
    return [{"type": "text", "text": text}] if text else []


def _build_ordered_journal_tail_projection(
    events: list[ExecutionEventJournal] | list[dict[str, Any]],
    *,
    after_seq: int,
) -> _OrderedJournalTailProjection:
    """Fold a post-checkpoint journal tail one recursion occurrence at a time.

    The journal remains recovery evidence, not a second history owner.  Every
    projected occurrence must close all of its tool calls, and a result-only event
    may reconstruct its call only when activation/interruption evidence carries the
    complete call identity and scope.  No terminal assistant row is synthesized.
    """

    occurrence_order: list[str] = []
    occurrences: dict[str, dict[str, Any]] = {}
    call_owner_by_id: dict[str, str] = {}
    piece_owner_by_id: dict[str, str] = {}
    first_seq: int | None = None
    last_seq: int | None = None
    # A terminal interruption is evidence that no further result for this
    # execution can arrive.  Without it an open call stays unresolved.
    interruption_seq: int | None = None
    interruption_status: str = "interrupted"

    def blocked(reason: str, seq: int | None = None) -> _OrderedJournalTailProjection:
        return _OrderedJournalTailProjection(
            transcript=[],
            first_seq=first_seq,
            last_seq=seq if seq is not None else last_seq,
            blocked_reason=reason,
        )

    def observe_seq(seq: int | None) -> None:
        nonlocal first_seq, last_seq
        if seq is None:
            return
        first_seq = seq if first_seq is None else min(first_seq, seq)
        last_seq = seq if last_seq is None else max(last_seq, seq)

    def occurrence_group(data: dict[str, Any]) -> str | None:
        return coerce_optional_text(
            data.get("recursion_occurrence_group") or data.get("group_id")
        )

    def scoped_value(
        envelope: RecoveredExecutionEventEnvelope,
        data: dict[str, Any],
        key: str,
    ) -> str | None:
        direct = coerce_optional_text(data.get(key))
        if direct:
            return direct
        return coerce_optional_text(getattr(envelope, key, None))

    def get_occurrence(
        envelope: RecoveredExecutionEventEnvelope,
        data: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, str | None]:
        group = occurrence_group(data)
        if not group:
            return None, f"tail_event_missing_occurrence_group:{envelope.seq}"
        execution_id = scoped_value(envelope, data, "execution_id")
        turn_id = scoped_value(envelope, data, "turn_id")
        iteration = data.get("iteration")
        step = data.get("step")
        existing = occurrences.get(group)
        if existing is None:
            existing = {
                "group": group,
                "execution_id": execution_id,
                "turn_id": turn_id,
                "iteration": iteration,
                "step": step,
                "first_seq": envelope.seq,
                "last_seq": envelope.seq,
                "pieces": {},
                "calls": {},
                "results": {},
            }
            occurrences[group] = existing
            occurrence_order.append(group)
            return existing, None
        for key, incoming in (
            ("execution_id", execution_id),
            ("turn_id", turn_id),
            ("iteration", iteration),
            ("step", step),
        ):
            current = existing.get(key)
            if current is not None and incoming is not None and current != incoming:
                return None, f"tail_occurrence_scope_conflict:{group}:{key}"
            if current is None and incoming is not None:
                existing[key] = incoming
        if envelope.seq is not None:
            if existing.get("first_seq") is None:
                existing["first_seq"] = envelope.seq
            existing["last_seq"] = envelope.seq
        return existing, None

    def call_signature(record: dict[str, Any]) -> dict[str, Any]:
        return {
            "tool_name": record.get("tool_name"),
            "tool_args": clone_json_value(record.get("tool_args")),
            "occurrence_index": record.get("occurrence_index"),
        }

    for event in events:
        # The tail only covers events after the checkpoint; read the seq first so
        # pre-checkpoint events never pay for a payload deep copy.
        raw_seq = _raw_event_seq(event)
        if raw_seq is not None and raw_seq <= after_seq:
            continue
        envelope = _extract_event_payload(event)
        if envelope.seq is not None and envelope.seq <= after_seq:
            continue
        event_type = str(envelope.event_type or "").strip().lower()
        if event_type in _TOOL_BARRIER_INTERRUPTION_EVENT_TYPES:
            # Record the terminal interruption instead of discarding it.  The
            # snapshot path already projects an interrupted tool row for a bare
            # call start followed by a restart interruption; the tail builder
            # dropped the same event and therefore blocked the entire tail
            # forever when a call was cut off mid-flight, which stranded the
            # session with no way back.
            #
            # The interruption is evidence, not projected content: it must not
            # extend the projection window, or the tail proof would claim to
            # cover a seq whose row it never emits.
            interruption_seq = envelope.seq
            interruption_status = _journal_tail_interruption_status(
                event_type, envelope.data
            )
            continue
        if event_type not in {
            JOURNAL_EVENT_TYPE_ASSISTANT_TEXT_PIECE,
            *_TOOL_BARRIER_CALL_EVENT_TYPES,
            *_TOOL_BARRIER_RESULT_EVENT_TYPES,
        }:
            continue
        data = envelope.data
        observe_seq(envelope.seq)
        occurrence, error = get_occurrence(envelope, data)
        if occurrence is None:
            return blocked(error or "tail_occurrence_unavailable", envelope.seq)
        group = str(occurrence["group"])

        if event_type == JOURNAL_EVENT_TYPE_ASSISTANT_TEXT_PIECE:
            piece_id = coerce_optional_text(data.get("piece_id"))
            content = _assistant_piece_content(data.get("content"))
            if not piece_id or not content:
                return blocked(f"tail_assistant_piece_incomplete:{envelope.seq}", envelope.seq)
            expected_call_ids = tuple(
                tool_call_id
                for item in (data.get("tool_call_ids") or [])
                if (tool_call_id := coerce_optional_text(item))
            )
            if not expected_call_ids:
                return blocked(f"tail_assistant_piece_without_calls:{piece_id}", envelope.seq)
            prior_group = piece_owner_by_id.get(piece_id)
            if prior_group is not None and prior_group != group:
                return blocked(f"tail_assistant_piece_cross_occurrence:{piece_id}", envelope.seq)
            incoming_piece = {
                "piece_id": piece_id,
                "content": content,
                "expected_call_ids": expected_call_ids,
                "seq": envelope.seq,
            }
            existing_piece = occurrence["pieces"].get(piece_id)
            if existing_piece is not None and (
                existing_piece["content"] != incoming_piece["content"]
                or existing_piece["expected_call_ids"] != incoming_piece["expected_call_ids"]
            ):
                return blocked(f"tail_assistant_piece_conflict:{piece_id}", envelope.seq)
            if existing_piece is None:
                occurrence["pieces"][piece_id] = incoming_piece
            piece_owner_by_id[piece_id] = group
            continue

        tool_call_id = _tool_barrier_identity(data)
        if not tool_call_id:
            return blocked(f"tail_tool_event_missing_call_id:{envelope.seq}", envelope.seq)
        prior_group = call_owner_by_id.get(tool_call_id)
        if prior_group is not None and prior_group != group:
            return blocked(f"tail_tool_call_cross_occurrence:{tool_call_id}", envelope.seq)

        tool_name = _tool_barrier_name(data)
        tool_args = _normalize_tool_barrier_args(get_tool_args(data, default={}))
        occurrence_index = data.get("recursion_occurrence_index")

        if event_type in _TOOL_BARRIER_CALL_EVENT_TYPES:
            if tool_name == "unknown":
                return blocked(f"tail_tool_call_missing_name:{tool_call_id}", envelope.seq)
            incoming_call = {
                "tool_call_id": tool_call_id,
                "tool_name": tool_name,
                "tool_args": tool_args,
                "occurrence_index": occurrence_index,
                "seq": envelope.seq,
                "synthetic_fallback": False,
                "stream_payload_sanitized": data.get("stream_payload_sanitized"),
                "stream_payload_policy": clone_json_value(data.get("stream_payload_policy")),
                "stream_projection_full_result_ssot": data.get("stream_projection_full_result_ssot"),
            }
            existing_call = occurrence["calls"].get(tool_call_id)
            if existing_call is not None and call_signature(existing_call) != call_signature(incoming_call):
                return blocked(f"tail_tool_call_conflict:{tool_call_id}", envelope.seq)
            if existing_call is None:
                occurrence["calls"][tool_call_id] = incoming_call
            call_owner_by_id[tool_call_id] = group
            continue

        existing_call = occurrence["calls"].get(tool_call_id)
        if existing_call is None:
            status = coerce_optional_text(data.get("status"))
            has_result_evidence = any(key in data for key in ("result", "output", "error"))
            complete_scope = all(
                occurrence.get(key) is not None
                for key in ("execution_id", "turn_id", "iteration", "step")
            )
            activation_fold = tool_args.get("__kait_tool_fold")
            # A result-only event may reconstruct its call only when the recorded
            # status proves the call left no successful effect. "completed" claims
            # the tool actually ran, so its call identity must be proven by a call
            # event and stays fail-closed. "activated", "error" and "interrupted"
            # all describe a call whose effect did not land, so the result's own
            # name/args/scope are the complete identity and nothing is invented.
            # Gating on the success status alone discarded the whole
            # post-checkpoint tail whenever one call failed, which lost the stream
            # and blocked automatic continuation after a restart.
            effect_free = status in ("activated", "error", "interrupted")
            is_activation = bool(
                isinstance(activation_fold, dict)
                and activation_fold.get("operation") == "activate"
                and effect_free
            )
            is_interruption = status in ("interrupted", "error") and bool(tool_args)
            if not (
                tool_name != "unknown"
                and has_result_evidence
                and complete_scope
                and (is_activation or is_interruption)
            ):
                return blocked(
                    f"partial_tool_result_without_tail_call:{tool_call_id}",
                    envelope.seq,
                )
            existing_call = {
                "tool_call_id": tool_call_id,
                "tool_name": tool_name,
                "tool_args": tool_args,
                "occurrence_index": occurrence_index,
                "seq": envelope.seq,
                "synthetic_fallback": True,
                "fallback_status": status,
            }
            occurrence["calls"][tool_call_id] = existing_call
            call_owner_by_id[tool_call_id] = group
        else:
            if tool_name != "unknown" and tool_name != existing_call["tool_name"]:
                return blocked(f"tail_tool_result_name_conflict:{tool_call_id}", envelope.seq)
            if tool_args and tool_args != existing_call["tool_args"]:
                # Older live CALL events were 4000-char previews while the
                # result owner retained the issued args.  Recover that recorded
                # contract only by exact reprojection, never by fuzzy prefix or
                # an omission-marker guess. Scope/name/call identity were checked
                # above; the result provides bytes, not permission to replay.
                from kait_os_main.core.common.payload_sanitizer import sanitize_multimodal_payload

                policy = existing_call.get("stream_payload_policy")
                verified_preview = (
                    existing_call.get("stream_payload_sanitized") is True
                    and existing_call.get("stream_projection_full_result_ssot") == "tool_message_history"
                    and isinstance(policy, dict)
                    and policy.get("mode") == "live_projection_preview"
                    and policy.get("max_text_len") == 4000
                    and policy.get("source_truth") == "canonical_tool_result_owner_may_preserve_budgeted_result_not_live_projection"
                    and sanitize_multimodal_payload(tool_args, max_text_len=4000) == existing_call["tool_args"]
                )
                if not verified_preview:
                    return blocked(f"tail_tool_result_args_conflict:{tool_call_id}", envelope.seq)
                existing_call["tool_args"] = clone_json_value(tool_args)
            if (
                occurrence_index is not None
                and existing_call.get("occurrence_index") is not None
                and occurrence_index != existing_call.get("occurrence_index")
            ):
                return blocked(f"tail_tool_result_index_conflict:{tool_call_id}", envelope.seq)

        result_record = {
            "tool_call_id": tool_call_id,
            "tool_name": existing_call["tool_name"],
            "content": _build_tool_barrier_result_content(data),
            "status": coerce_optional_text(data.get("status")),
            "seq": envelope.seq,
            "presentation_metadata": {
                key: clone_json_value(data.get(key))
                for key in _TOOL_BARRIER_PRESENTATION_METADATA_KEYS
                if key in data and data.get(key) is not None
            },
        }
        existing_result = occurrence["results"].get(tool_call_id)
        if existing_result is not None and {
            key: existing_result.get(key)
            for key in ("tool_call_id", "tool_name", "content", "status", "presentation_metadata")
        } != {
            key: result_record.get(key)
            for key in ("tool_call_id", "tool_name", "content", "status", "presentation_metadata")
        }:
            return blocked(f"tail_tool_result_conflict:{tool_call_id}", envelope.seq)
        occurrence["results"][tool_call_id] = result_record

    transcript: list[dict[str, Any]] = []
    for group in occurrence_order:
        occurrence = occurrences[group]
        calls: dict[str, dict[str, Any]] = occurrence["calls"]
        results: dict[str, dict[str, Any]] = occurrence["results"]
        if not calls:
            return blocked(f"tail_occurrence_without_calls:{group}")
        unresolved = [tool_call_id for tool_call_id in calls if tool_call_id not in results]
        if unresolved:
            # Only a terminal interruption that arrived AFTER every open call
            # proves that no result can still land.  Anything else keeps the
            # call unresolved and the tail fail-closed.
            closable = interruption_seq is not None and all(
                int(calls[tool_call_id].get("seq") or 0) < int(interruption_seq)
                for tool_call_id in unresolved
            )
            if not closable:
                return blocked("tail_tool_call_without_result:" + ",".join(unresolved))
            for tool_call_id in unresolved:
                open_call = calls[tool_call_id]
                results[tool_call_id] = {
                    "tool_call_id": tool_call_id,
                    "tool_name": open_call["tool_name"],
                    "content": [
                        {
                            "type": "text",
                            "text": '{"status": "' + interruption_status + '"}',
                        }
                    ],
                    "status": interruption_status,
                    "seq": interruption_seq,
                    "presentation_metadata": {},
                    "interruption_owned": True,
                }
        orphaned = [tool_call_id for tool_call_id in results if tool_call_id not in calls]
        if orphaned:
            return blocked("tail_tool_result_without_call:" + ",".join(orphaned))

        piece_ids = list(occurrence["pieces"])
        assistant_content: list[dict[str, Any]] = []
        for piece_id in piece_ids:
            piece = occurrence["pieces"][piece_id]
            missing = [
                tool_call_id
                for tool_call_id in piece["expected_call_ids"]
                if tool_call_id not in calls
            ]
            if missing:
                return blocked(
                    "assistant_piece_missing_tail_call:"
                    + piece_id
                    + ":"
                    + ",".join(missing)
                )
            assistant_content.extend(clone_json_value(piece["content"]))

        def call_order(record: dict[str, Any]) -> tuple[int, int, int]:
            index = record.get("occurrence_index")
            if isinstance(index, int) and not isinstance(index, bool):
                return (0, index, int(record.get("seq") or 0))
            if record.get("fallback_status") == "activated":
                return (0, 0, int(record.get("seq") or 0))
            return (1, int(record.get("seq") or 0), int(record.get("seq") or 0))

        ordered_calls = sorted(calls.values(), key=call_order)
        assistant_tool_calls: list[dict[str, Any]] = []
        for call in ordered_calls:
            tool_use_part, tool_call = _build_tool_barrier_call_payload(
                tool_call_id=call["tool_call_id"],
                tool_name=call["tool_name"],
                tool_args=call["tool_args"],
            )
            assistant_content.append(tool_use_part)
            assistant_tool_calls.append(tool_call)

        scope_metadata = {
            key: clone_json_value(occurrence.get(key))
            for key in ("execution_id", "turn_id", "iteration", "step")
            if occurrence.get(key) is not None
        }
        scope_metadata["group_id"] = group
        scope_metadata["recursion_occurrence_group"] = group
        scope_metadata.update(
            _journal_tail_projection_metadata(
                first_seq=occurrence.get("first_seq"),
                last_seq=occurrence.get("last_seq"),
                piece_ids=piece_ids,
            )
        )
        transcript.append(
            {
                "role": "assistant",
                "content": assistant_content,
                "tool_calls": assistant_tool_calls,
                "metadata": scope_metadata,
            }
        )

        for call in ordered_calls:
            result = results[call["tool_call_id"]]
            metadata = {
                **scope_metadata,
                **clone_json_value(result["presentation_metadata"]),
            }
            occurrence_index = call.get("occurrence_index")
            if occurrence_index is not None:
                metadata["recursion_occurrence_index"] = occurrence_index
            if call.get("synthetic_fallback"):
                metadata["journal_result_owned_call_reconstruction"] = True
            if result.get("interruption_owned"):
                metadata["journal_interruption_owned_result"] = True
            metadata.update(
                _journal_tail_projection_metadata(
                    first_seq=call.get("seq"),
                    last_seq=result.get("seq"),
                )
            )
            transcript.append(
                {
                    "role": "tool",
                    "tool_call_id": call["tool_call_id"],
                    "name": call["tool_name"],
                    "content": clone_json_value(result["content"]),
                    "metadata": metadata,
                }
            )

    normalized = normalize_canonical_turn_transcript(transcript)
    if not normalized:
        return _OrderedJournalTailProjection()
    if collect_unresolved_tool_turn_ids(normalized):
        return blocked("tail_projection_has_unresolved_tool_calls")
    return _OrderedJournalTailProjection(
        transcript=normalized,
        first_seq=first_seq,
        last_seq=last_seq,
    )


def _build_tool_barrier_fallback_transcript(
    events: list[ExecutionEventJournal] | list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Recover committed tool turns when stream transcript persistence was absent."""

    transcript: list[dict[str, Any]] = []
    call_records_by_id: dict[str, dict[str, Any]] = {}
    result_rows_by_id: dict[str, dict[str, Any]] = {}

    def ensure_call_row(
        data: dict[str, Any],
        *,
        authority_rank: int,
    ) -> tuple[str, str] | None:
        tool_call_id = _tool_barrier_identity(data)
        if not tool_call_id:
            return None
        incoming_name = _tool_barrier_name(data)
        incoming_args = _normalize_tool_barrier_args(get_tool_args(data, default={}))
        existing_record = call_records_by_id.get(tool_call_id)
        if existing_record is not None:
            existing_rank = int(existing_record["authority_rank"])
            existing_name = str(existing_record["tool_name"])
            existing_args = clone_json_value(existing_record["tool_args"])

            if authority_rank >= 2:
                selected_name = incoming_name
                selected_args = incoming_args
            elif authority_rank >= existing_rank:
                selected_name = incoming_name if incoming_name != "unknown" else existing_name
                selected_args = incoming_args if incoming_args or not existing_args else existing_args
            else:
                selected_name = existing_name
                selected_args = existing_args

            if authority_rank >= existing_rank:
                tool_use_part, tool_call = _build_tool_barrier_call_payload(
                    tool_call_id=tool_call_id,
                    tool_name=selected_name,
                    tool_args=selected_args,
                )
                existing_record["tool_use_part"].clear()
                existing_record["tool_use_part"].update(tool_use_part)
                existing_record["tool_call"].clear()
                existing_record["tool_call"].update(tool_call)
                existing_record["tool_name"] = selected_name
                existing_record["tool_args"] = clone_json_value(selected_args)
                existing_record["authority_rank"] = authority_rank
                existing_result_row = result_rows_by_id.get(tool_call_id)
                if existing_result_row is not None:
                    existing_result_row["name"] = selected_name
            return tool_call_id, str(existing_record["tool_name"])

        tool_use_part, tool_call = _build_tool_barrier_call_payload(
            tool_call_id=tool_call_id,
            tool_name=incoming_name,
            tool_args=incoming_args,
        )
        if transcript and str(transcript[-1].get("role") or "").strip().lower() == "assistant":
            assistant_row = transcript[-1]
            assistant_row.setdefault("content", []).append(tool_use_part)
            assistant_row.setdefault("tool_calls", []).append(tool_call)
        else:
            assistant_row = {
                "role": "assistant",
                "content": [tool_use_part],
                "tool_calls": [tool_call],
            }
            transcript.append(assistant_row)
        call_records_by_id[tool_call_id] = {
            "authority_rank": authority_rank,
            "tool_name": incoming_name,
            "tool_args": clone_json_value(incoming_args),
            "tool_use_part": tool_use_part,
            "tool_call": tool_call,
        }
        return tool_call_id, incoming_name

    for event in events:
        envelope = _extract_event_payload(event)
        event_type = str(envelope.event_type or "").strip().lower()
        data = envelope.data
        if event_type in _TOOL_BARRIER_CALL_EVENT_TYPES:
            ensure_call_row(
                data,
                authority_rank=2 if event_type == "tool_call" else 0,
            )
            continue
        if event_type not in _TOOL_BARRIER_RESULT_EVENT_TYPES:
            continue

        identity = ensure_call_row(data, authority_rank=1)
        if identity is None:
            continue
        tool_call_id, tool_name = identity
        metadata = {
            key: clone_json_value(data.get(key))
            for key in _TOOL_BARRIER_PRESENTATION_METADATA_KEYS
            if key in data and data.get(key) is not None
        }
        tool_row = {
            "role": "tool",
            "tool_call_id": tool_call_id,
            "name": tool_name,
            "content": _build_tool_barrier_result_content(data),
        }
        if metadata:
            tool_row["metadata"] = metadata

        existing_result_row = result_rows_by_id.get(tool_call_id)
        if existing_result_row is not None:
            existing_result_row.clear()
            existing_result_row.update(tool_row)
            continue
        transcript.append(tool_row)
        result_rows_by_id[tool_call_id] = tool_row

    return normalize_canonical_turn_transcript(transcript)


@dataclass(slots=True)
class RecoveredExecutionSnapshot:
    execution_id: str
    session_id: str | None = None
    ai_instance_id: str | None = None
    user_id: str | None = None
    turn_id: str | None = None
    status: str | None = None
    final_or_partial_response: Any = None
    canonical_turn_transcript: list[dict[str, Any]] = field(default_factory=list)
    interrupt_reason: str | None = None
    error_info: dict[str, Any] | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    last_seq: int = 0
    terminalized: bool = False
    response_projection_reconciled: bool = False
    last_event_created_at: datetime | None = None


def recover_execution_snapshot_from_events(
    events: list[ExecutionEventJournal] | list[dict[str, Any]],
) -> RecoveredExecutionSnapshot | None:
    if not events:
        return None

    first_event = events[0]
    if isinstance(first_event, dict):
        first_payload = first_event.get("payload") if isinstance(first_event.get("payload"), dict) else first_event
        execution_candidate = first_event.get("execution_id")
        if execution_candidate in (None, "") and isinstance(first_payload, dict):
            execution_candidate = first_payload.get("execution_id")
    else:
        execution_candidate = getattr(first_event, "execution_id", None)
    execution_id = coerce_optional_text(execution_candidate)
    if not execution_id:
        return None

    snapshot = RecoveredExecutionSnapshot(execution_id=execution_id)
    current_transcript_has_completed_terminal_projection_provenance = False
    latest_canonical_checkpoint_seq = 0
    saw_interruption_event = False

    # Every stream checkpoint carries the full cumulative transcript, so eager
    # normalization and metadata canonicalization redo the same work once per
    # checkpoint (30 checkpoints x 3,465 cumulative rows measured 440.9ms of
    # 833ms on a 701-row journal). Only the last writer survives the loop, so
    # hold the raw payload and materialize it once, at the point a consumer
    # actually reads it (the reconciliation branch) or after the loop.
    pending_transcript_raw: Any = None
    pending_transcript_normalized: list[dict[str, Any]] | None = None
    pending_transcript_normalized_source: Any = None
    pending_metadata: dict[str, Any] | None = None
    pending_metadata_transcript_raw: Any = _NO_TRANSCRIPT_OVERRIDE

    for event in events:
        # The loop retains nothing by reference: every field it keeps is a string,
        # a clone (content/final_output/error_info/metadata), or a normalized
        # transcript. Cloning the whole payload here cost 365ms over 2,311 events,
        # 248ms of it on 71 stream checkpoints whose 62MB projection_coverage_receipt
        # this loop never reads.
        # The envelope is built only after the semantic durable gate admits the
        # event: 588 of 2,311 events on the six probe journals are discarded by
        # that gate, and each envelope build cost 7.6us of field coercion the
        # loop then threw away.
        raw_event_type = _raw_event_type(event)
        if not raw_event_type or not is_semantic_durable_event_type(raw_event_type):
            continue
        event_envelope = _extract_event_payload(event, clone_payload=False)
        if not event_envelope.event_type:
            continue
        if not is_semantic_durable_event_type(event_envelope.event_type):
            continue

        if event_envelope.event_type in _STREAM_SEGMENT_EVENT_TYPES:
            current_transcript_has_completed_terminal_projection_provenance = False
        if event_envelope.event_type in _TOOL_BARRIER_INTERRUPTION_EVENT_TYPES:
            saw_interruption_event = True

        if event_envelope.seq is not None:
            snapshot.last_seq = max(snapshot.last_seq, event_envelope.seq)
        if event_envelope.created_at is not None:
            snapshot.last_event_created_at = event_envelope.created_at

        if event_envelope.event_type == JOURNAL_EVENT_TYPE_GOAL_PUBLICATION_HELD:
            return None

        if event_envelope.event_type == JOURNAL_EVENT_TYPE_CANONICAL_TURN_PROJECTION_RECONCILED:
            if pending_metadata is not None:
                snapshot.metadata = _canonicalize_deferred_metadata(
                    pending_metadata,
                    pending_metadata_transcript_raw,
                )
                pending_metadata = None
                pending_metadata_transcript_raw = _NO_TRANSCRIPT_OVERRIDE
            pending_transcript_raw = None
            pending_transcript_normalized = None
            pending_transcript_normalized_source = None
            reconciliation = verify_canonical_turn_projection_reconciliation(
                event_envelope,
                expected_execution_id=snapshot.execution_id,
                expected_turn_id=snapshot.turn_id,
                expected_session_id=snapshot.session_id,
                current_execution_status=snapshot.status,
            )
            if reconciliation is None:
                continue
            snapshot.canonical_turn_transcript = clone_json_value(
                reconciliation.canonical_turn_transcript
            )
            snapshot.final_or_partial_response = clone_json_value(reconciliation.content)
            snapshot.metadata = canonicalize_message_metadata_contract(
                {
                    **snapshot.metadata,
                    "canonical_turn_transcript": clone_json_value(
                        reconciliation.canonical_turn_transcript
                    ),
                    "response_projection_status": reconciliation.response_projection_status,
                    "response_projection_reconciliation_incident_id": reconciliation.incident_id,
                    "response_projection_reconciliation_supersedes_seq": reconciliation.supersedes_seq,
                }
            )
            snapshot.metadata.pop("tool_logs", None)
            snapshot.response_projection_reconciled = True
            if event_envelope.seq is not None:
                latest_canonical_checkpoint_seq = max(
                    latest_canonical_checkpoint_seq,
                    event_envelope.seq,
                )
            continue

        snapshot.session_id = snapshot.session_id or event_envelope.session_id
        snapshot.ai_instance_id = snapshot.ai_instance_id or event_envelope.ai_instance_id
        snapshot.user_id = snapshot.user_id or event_envelope.user_id
        snapshot.turn_id = snapshot.turn_id or event_envelope.turn_id
        # ``metadata_raw`` avoids a full deep copy per event: the loop keeps only
        # the last metadata, and ``_canonicalize_deferred_metadata`` clones that
        # survivor once. Cloning here cost 1,436 copies (206ms) over 6 journals.
        raw_metadata = event_envelope.metadata_raw
        if (
            event_envelope.event_type == JOURNAL_EVENT_TYPE_ASSISTANT_STREAM_PROGRESS
            and event_envelope.source == _LEGACY_ROUTINE_STREAM_CHECKPOINT_SOURCE
        ):
            raw_metadata = _decode_legacy_routine_stream_checkpoint_metadata(
                raw_metadata
            )

        raw_transcript = event_envelope.data.get("canonical_turn_transcript")
        transcript_is_nonempty = _normalized_transcript_is_nonempty(raw_transcript)
        if transcript_is_nonempty:
            pending_transcript_raw = raw_transcript
            pending_transcript_normalized = None
            pending_transcript_normalized_source = None
            if event_envelope.seq is not None:
                latest_canonical_checkpoint_seq = max(
                    latest_canonical_checkpoint_seq,
                    event_envelope.seq,
                )
            # The provenance gate rejects a non-completed terminal projection
            # before it reads the transcript, so normalize only for completed
            # ones (one interrupted projection per six executions still paid
            # ~50ms of normalization for a row it then discarded). The gate's
            # normalized list is kept so the post-loop materialization can
            # reuse it when this same raw object is still the pending one: five
            # of six recovered journals normalized one identical object twice
            # (7-13ms each) and threw the first result away.
            current_transcript_has_completed_terminal_projection_provenance = False
            if (
                event_envelope.event_type == JOURNAL_EVENT_TYPE_TERMINAL_PROJECTION_COMMITTED
                and str(event_envelope.data.get("status") or "").strip().lower() == "completed"
            ):
                gate_normalized_transcript = _filter_canonical_turn_transcript(raw_transcript)
                pending_transcript_normalized = gate_normalized_transcript
                pending_transcript_normalized_source = raw_transcript
                current_transcript_has_completed_terminal_projection_provenance = (
                    _has_completed_post_tool_projection_provenance(
                        event_envelope,
                        gate_normalized_transcript,
                        already_normalized=True,
                    )
                )

        if raw_metadata:
            pending_metadata = raw_metadata
            pending_metadata_transcript_raw = (
                raw_transcript if transcript_is_nonempty else _NO_TRANSCRIPT_OVERRIDE
            )

        content = event_envelope.data.get("content")
        may_replace_committed_final = not (
            current_transcript_has_completed_terminal_projection_provenance
            and event_envelope.event_type in _NONCOMPLETED_TERMINAL_EVENT_TYPES
        )
        if may_replace_committed_final and _has_visible_content(content):
            snapshot.final_or_partial_response = clone_json_value(content)

        final_output = event_envelope.data.get("final_output")
        if may_replace_committed_final and _has_visible_content(final_output):
            snapshot.final_or_partial_response = clone_json_value(final_output)

        reason = coerce_optional_text(
            event_envelope.data.get("reason")
            or event_envelope.data.get("interrupt_reason")
            or (
                event_envelope.data.get("error_info", {}).get("reason")
                if isinstance(event_envelope.data.get("error_info"), dict)
                else None
            )
        )
        if reason:
            snapshot.interrupt_reason = reason

        if isinstance(event_envelope.data.get("error_info"), dict):
            snapshot.error_info = clone_json_value(event_envelope.data["error_info"])

        status = coerce_optional_text(event_envelope.data.get("status"))
        if status:
            snapshot.status = status

        if event_envelope.event_type == "execution_started" and snapshot.status is None:
            snapshot.status = "running"
        elif event_envelope.event_type == "execution_completed":
            snapshot.status = "completed"
        elif event_envelope.event_type == "execution_failed":
            snapshot.status = "failed"
        elif event_envelope.event_type == "execution_cancelled":
            snapshot.status = "interrupted"
        elif event_envelope.event_type == "execution_timeout":
            snapshot.status = "timeout"
        elif event_envelope.event_type in {"pipeline_interrupted", "stream_error_terminalization"} and snapshot.status is None:
            snapshot.status = "interrupted"

        if event_envelope.event_type in _TERMINAL_EVENT_TYPES:
            snapshot.terminalized = True

    if pending_transcript_raw is not None:
        snapshot.canonical_turn_transcript = (
            pending_transcript_normalized
            if pending_transcript_normalized is not None
            and pending_transcript_normalized_source is pending_transcript_raw
            else _filter_canonical_turn_transcript(pending_transcript_raw)
        )
    if pending_metadata is not None:
        snapshot.metadata = _canonicalize_deferred_metadata(
            pending_metadata,
            pending_metadata_transcript_raw,
            snapshot.canonical_turn_transcript
            if pending_metadata_transcript_raw is pending_transcript_raw
            else None,
        )

    ordered_tail = _build_ordered_journal_tail_projection(
        events,
        after_seq=latest_canonical_checkpoint_seq,
    )
    if ordered_tail.transcript:
        snapshot.canonical_turn_transcript = normalize_canonical_turn_transcript(
            [
                *clone_json_value(snapshot.canonical_turn_transcript),
                *clone_json_value(ordered_tail.transcript),
            ]
        )
        current_transcript_has_completed_terminal_projection_provenance = False
        snapshot.metadata = canonicalize_message_metadata_contract(
            {
                **snapshot.metadata,
                "canonical_turn_transcript": clone_json_value(
                    snapshot.canonical_turn_transcript
                ),
                **_journal_tail_projection_metadata(
                    first_seq=ordered_tail.first_seq,
                    last_seq=ordered_tail.last_seq,
                ),
            }
        )
        snapshot.metadata.pop("tool_logs", None)
    elif ordered_tail.blocked_reason:
        snapshot.metadata = canonicalize_message_metadata_contract(
            {
                **snapshot.metadata,
                "journal_tail_projection_blocked_reason": ordered_tail.blocked_reason,
            }
        )

    normalized_status = str(snapshot.status or "").strip().lower()
    has_explicit_interruption_evidence = normalized_status in {"interrupted", "failed", "timeout"} or bool(
        snapshot.interrupt_reason or saw_interruption_event
    )
    if (
        not snapshot.canonical_turn_transcript
        and normalized_status != "completed"
        and has_explicit_interruption_evidence
    ):
        snapshot.canonical_turn_transcript = _build_tool_barrier_fallback_transcript(events)

    # snapshot.canonical_turn_transcript is a normalize output on every path
    # above (checkpoint filter, reconciled clone, tail merge, tool-barrier
    # fallback, or the empty default), so the consumers below read it as-is.
    unresolved_tool_call_ids = collect_unresolved_tool_turn_ids(
        snapshot.canonical_turn_transcript, already_normalized=True
    )
    if (
        not snapshot.terminalized
        and (snapshot.interrupt_reason or saw_interruption_event or unresolved_tool_call_ids)
        and normalized_status not in {"interrupted", "failed", "timeout"}
    ):
        snapshot.status = "interrupted"
        normalized_status = "interrupted"

    has_interruption_evidence = normalized_status in {"interrupted", "failed", "timeout"}
    if not snapshot.response_projection_reconciled and has_interruption_evidence:
        interrupted_truth_metadata = _metadata_without_live_segment_snapshot_owners(snapshot.metadata)
        prior_canonical_turn_transcript = clone_json_value(snapshot.canonical_turn_transcript)
        if snapshot.canonical_turn_transcript:
            interrupted_truth_metadata["canonical_turn_transcript"] = clone_json_value(snapshot.canonical_turn_transcript)
        snapshot.canonical_turn_transcript = (
            build_interrupted_truth_canonical_turn_transcript(
                metadata_payload=interrupted_truth_metadata,
                assistant_output=snapshot.final_or_partial_response,
                interrupt_reason=snapshot.interrupt_reason,
                pending_tool_status=normalized_status if normalized_status in {"failed", "timeout"} else "interrupted",
                terminal_status=normalized_status,
                has_completed_terminal_projection_provenance=(
                    current_transcript_has_completed_terminal_projection_provenance
                ),
            )
            or prior_canonical_turn_transcript
            or []
        )
    elif not snapshot.canonical_turn_transcript:
        snapshot.canonical_turn_transcript = (
            build_canonical_turn_transcript(
                assistant_output=snapshot.final_or_partial_response,
                cognitive_segments=None,
            )
            or []
        )
    snapshot.final_or_partial_response = resolve_assistant_content_from_canonical_turn_transcript(
        canonical_turn_transcript=snapshot.canonical_turn_transcript,
        fallback_content=snapshot.final_or_partial_response,
        already_normalized=True,
    )

    if not (
        snapshot.canonical_turn_transcript
        or _has_visible_content(snapshot.final_or_partial_response)
        or snapshot.metadata
    ):
        return None

    return snapshot


def _signature_matches_across_data_url_payload(
    left: tuple[str, str, str] | None,
    right: tuple[str, str, str] | None,
) -> bool:
    """True when two calls differ only by a journaled data URL placeholder.

    The journal may store a data URL as a length-tagged placeholder
    (``[data-url omitted (N chars)]``) so one inline document cannot bloat the
    event stream, while durable history keeps the original string. Comparing the
    two literally can never match, so a turn whose last call carried a data URL
    was refused as an incomplete durable occurrence and could not resume - the
    restart had nothing to do with the difference.

    This is a *paired* comparison on purpose. Collapsing both sides
    independently would also make two different data URLs of equal length look
    identical, and that is reachable: 327 journaled tool calls still carry a raw
    data URL, so raw-versus-raw is a real comparison. Only the exact
    placeholder the journal writes for that exact payload may be excused.
    """

    if left is None or right is None:
        return False
    if left == right:
        return True
    if left[0] != right[0] or left[1] != right[1]:
        return False
    try:
        left_arguments = json.loads(left[2])
        right_arguments = json.loads(right[2])
    except (TypeError, ValueError):
        return False
    return _arguments_match_across_data_url_payload(left_arguments, right_arguments)


def _signature_matches_across_recorded_projection(
    left: tuple[str, str, str] | None,
    right: tuple[str, str, str] | None,
) -> bool:
    """True when the journal recorded an exact budgeted preview of durable args.

    A live tool_call event stores its arguments through
    ``sanitize_multimodal_payload(..., max_text_len=4000)`` and marks the event
    ``stream_payload_policy.mode == "live_projection_preview"``. Durable history
    keeps the issued arguments. Comparing those two literally can never match, so
    the last occurrence before an interruption was refused as an incomplete
    durable occurrence and the restart had nothing to do with the difference.

    Only the exact, deterministic reprojection of the durable arguments may be
    excused: ``right`` must itself declare an omitted-chars marker and must equal
    ``sanitize_multimodal_payload(left, max_text_len=4000)`` byte for byte. No
    prefix, fuzzy, or omission-count arithmetic is accepted, and the durable row
    is never rewritten - it stays the authority and the preview carries no
    information beyond it.
    """

    if _signature_matches_across_data_url_payload(left, right):
        return True
    if left is None or right is None:
        return False
    if left[0] != right[0] or left[1] != right[1]:
        return False
    try:
        left_arguments = json.loads(left[2])
        right_arguments = json.loads(right[2])
    except (TypeError, ValueError):
        return False
    from kait_os_main.utils.text_truncation import (
        contains_omitted_chars_preview_marker,
    )

    if not contains_omitted_chars_preview_marker(right_arguments):
        return False
    from kait_os_main.core.common.payload_sanitizer import sanitize_multimodal_payload

    # Mirrors the recorded contract used by the tail builder's verified_preview
    # branch; the limit is the journal's live projection text budget.
    return sanitize_multimodal_payload(left_arguments, max_text_len=4000) == right_arguments


def _arguments_match_across_data_url_payload(left: Any, right: Any) -> bool:
    """Structural argument comparison that excuses only a journaled placeholder."""

    if left == right:
        return True
    if isinstance(left, str) and isinstance(right, str):
        return _data_url_matches_placeholder(
            left, right
        ) or _data_url_matches_placeholder(right, left)
    if isinstance(left, dict) and isinstance(right, dict):
        if set(left) != set(right):
            return False
        return all(
            _arguments_match_across_data_url_payload(left[key], right[key])
            for key in left
        )
    if isinstance(left, list) and isinstance(right, list):
        if len(left) != len(right):
            return False
        return all(
            _arguments_match_across_data_url_payload(left_item, right_item)
            for left_item, right_item in zip(left, right, strict=True)
        )
    return False


def _data_url_matches_placeholder(raw: str, placeholder: str) -> bool:
    """True when ``placeholder`` is exactly what the journal writes for ``raw``.

    The character count has to agree, so a payload of a different size stays a
    difference. A raw data URL never matches another raw data URL here, which
    keeps two distinct inline documents distinct.
    """

    if not raw.startswith("data:"):
        return False
    return placeholder == f"[data-url omitted ({len(raw)} chars)]"


def _durable_occurrence_covers_journal(
    durable: list[dict[str, Any]], incoming: list[dict[str, Any]],
) -> bool:
    """Compare one exact occurrence without rewriting its persisted row layout.

    Older checkpoints split parallel calls into assistant/result pairs.  The
    journal folds that same occurrence into one multi-call assistant.  Compare
    exact signatures separately from presentation tool_use parts, then use the
    canonical coverage owner for all prose and result bytes.  Text edge trimming
    mirrors _assistant_piece_content; durable reasoning and content stay intact.
    """
    from kait_os_main.core.common.content import to_content_parts
    from kait_os_main.core.common.repositories.message_repository_parts.execution.canonical_turn_reconciliation import (
        build_projection_coverage_receipt,
    )
    from kait_os_main.core.common.tool_turn_repair import tool_call_semantic_signature

    def grouped(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        from kait_os_main.core.execution.processor_types.llm.tool_fold import (
            TOOL_FOLD_ENVELOPE_KEY,
        )

        def is_fold_activate(arguments: Any) -> bool:
            # A folded `activate` only returns the tool schema; it performs no
            # effect. Whether it appears on one side or the other cannot change
            # what the resumed turn does, so it is excluded from the barrier
            # comparison instead of failing it. Folded `execute` still counts.
            if not isinstance(arguments, dict) or set(arguments) != {TOOL_FOLD_ENVELOPE_KEY}:
                return False
            envelope = arguments[TOOL_FOLD_ENVELOPE_KEY]
            return isinstance(envelope, dict) and envelope.get("operation") == "activate"

        assistant: dict[str, Any] = {"role": "assistant", "content": [], "tool_calls": []}
        fold_activate_ids: set[str] = set()
        for row in rows:
            if row.get("role") != "assistant":
                continue
            calls = clone_json_value(row.get("tool_calls") or [])
            # Durable rows can persist a folded call with no name/args while the
            # canonical identity stays in the content tool_use part. Recover it
            # for comparison only; the persisted row is never rewritten.
            by_id: dict[str, dict[str, Any]] = {}
            for part in to_content_parts(row.get("content")):
                if part.get("type") == "tool_use" and part.get("id"):
                    by_id[str(part["id"])] = part
            kept: list[dict[str, Any]] = []
            for call in calls:
                if not isinstance(call, dict):
                    continue
                if not call.get("name") or (call.get("args") is None and call.get("arguments") is None):
                    part = by_id.get(str(call.get("id") or ""))
                    if part is not None:
                        if not call.get("name"):
                            call["name"] = part.get("name")
                        if call.get("args") is None and call.get("arguments") is None:
                            call["args"] = part.get("input")
                arguments = call.get("args")
                if arguments is None:
                    arguments = call.get("arguments")
                if isinstance(arguments, str):
                    try:
                        arguments = json.loads(arguments)
                    except (TypeError, ValueError):
                        arguments = None
                if is_fold_activate(arguments):
                    # Drop the call AND its result row together. Excluding only
                    # the call leaves an orphan result that still fails coverage.
                    if call.get("id"):
                        fold_activate_ids.add(str(call["id"]))
                    continue
                kept.append(call)
            assistant["tool_calls"].extend(kept)
            for part in to_content_parts(row.get("content")):
                if part.get("type") == "tool_use":
                    continue
                copied = clone_json_value(part)
                if copied.get("type") == "text" and isinstance(copied.get("text"), str):
                    copied["text"] = copied["text"].strip()
                assistant["content"].append(copied)
        def is_fold_result(row: dict[str, Any]) -> bool:
            if not fold_activate_ids:
                return False
            exact = str(
                row.get("tool_call_id") or row.get("tool_use_id") or ""
            ).strip()
            return exact in fold_activate_ids

        return [
            assistant,
            *[
                clone_json_value(row) for row in rows
                if row.get("role") == "tool" and not is_fold_result(row)
            ],
        ]

    def durable_signature(call: dict[str, Any]) -> tuple[str, str, str] | None:
        # Provider history retains the issued Fold envelope; the execution
        # journal records its redeemed arguments. Normalize only this comparison,
        # never persisted history, and never treat activation as execution.
        from kait_os_main.core.execution.processor_types.llm.tool_fold import (
            TOOL_FOLD_ENVELOPE_KEY,
            ToolFoldError,
            parse_fold_envelope,
        )

        signature = tool_call_semantic_signature(call)
        if signature is None:
            return None
        try:
            arguments = json.loads(signature[2])
        except (TypeError, ValueError):
            return None
        if not isinstance(arguments, dict) or TOOL_FOLD_ENVELOPE_KEY not in arguments:
            return signature
        if set(arguments) != {TOOL_FOLD_ENVELOPE_KEY}:
            return None
        try:
            envelope = parse_fold_envelope(arguments)
        except ToolFoldError:
            return None
        if envelope["operation"] != "execute":
            return None
        return tool_call_semantic_signature({
            "id": signature[0], "name": signature[1], "args": envelope["arguments"],
        })

    durable_grouped, incoming_grouped = grouped(durable), grouped(incoming)

    def fold_redemption_signature(call: dict[str, Any]) -> tuple[str, str, str] | None:
        """Compare an incoming call the way durable history records it.

        The journal keeps the issued Fold envelope in tool_args exactly as
        durable history does, so the same redemption normalization has to run on
        both sides. Normalizing only the durable side made a rejected folded
        `execute` compare as `{}` against an untouched envelope, which refused an
        otherwise complete occurrence and blocked restart resume. When the
        envelope cannot be redeemed the raw signature is kept, so an unfolded
        call still takes the ordinary exact comparison.
        """

        signature = tool_call_semantic_signature(call)
        if signature is None:
            return None
        normalized = durable_signature(call)
        return normalized if normalized is not None else signature

    left = [tool_call_semantic_signature(call) for call in durable_grouped[0]["tool_calls"]]
    right = [tool_call_semantic_signature(call) for call in incoming_grouped[0]["tool_calls"]]
    if not left or any(signature is None for signature in left):
        return False
    if len(left) != len(right) or not all(
        _signature_matches_across_recorded_projection(durable_call, incoming_call)
        for durable_call, incoming_call in zip(left, right, strict=True)
    ):
        left = [durable_signature(call) for call in durable_grouped[0]["tool_calls"]]
        right = [fold_redemption_signature(call) for call in incoming_grouped[0]["tool_calls"]]
        if any(signature is None for signature in left) or any(signature is None for signature in right) or left != right:
            # A restart can drop one tool_call journal event while its result
            # survives. The rebuilt occurrence then appends the recovered call
            # after the calls it did record, so the same occurrence arrives with
            # an unreliable intra-turn call order rather than a missing call.
            # Accept only an exact permutation of the same signatures and align
            # the comparison order, so every content, id and count check below
            # still runs against the durable occurrence unchanged.
            if any(signature is None for signature in right):
                return False
            if len(left) != len(right) or sorted(left) != sorted(right):
                return False
            # Align the rebuilt occurrence to the durable call order, then to the
            # durable result order it implies. Only ordering is adopted; every
            # content, id and count check below still runs on unchanged bytes.
            incoming_by_id = {
                str(call.get("id") or ""): call
                for call in incoming_grouped[0]["tool_calls"]
            }
            if len(incoming_by_id) != len(incoming_grouped[0]["tool_calls"]):
                return False
            aligned_calls: list[dict[str, Any]] = []
            for call in durable_grouped[0]["tool_calls"]:
                match = incoming_by_id.pop(str(call.get("id") or ""), None)
                if match is None:
                    return False
                aligned_calls.append(match)
            if incoming_by_id:
                return False
            durable_result_ids = [
                str(row.get("tool_call_id") or row.get("tool_use_id") or "").strip()
                for row in durable_grouped[1:] if row.get("role") == "tool"
            ]
            incoming_results = {
                str(row.get("tool_call_id") or row.get("tool_use_id") or "").strip(): row
                for row in incoming_grouped[1:] if row.get("role") == "tool"
            }
            if sorted(durable_result_ids) != sorted(incoming_results):
                return False
            incoming_grouped = [
                {**incoming_grouped[0], "tool_calls": aligned_calls},
                *[incoming_results[call_id] for call_id in durable_result_ids],
            ]
    # Do not turn orphan/duplicate original result rows into a healthy grouped
    # transcript: verify the persisted sequence independently first.
    original = build_projection_coverage_receipt(
        durable_transcript=durable, incoming_transcript=durable, persisted_transcript=durable,
    )
    if original.get("coverage_verified") is not True:
        return False
    coverage = build_projection_coverage_receipt(
        durable_transcript=durable_grouped, incoming_transcript=incoming_grouped,
        persisted_transcript=durable_grouped,
    )
    return coverage.get("coverage_verified") is True


class RestartJournalTailVerificationRequired(ValueError):
    """Read-only preflight rejection; caller may durably quarantine, never replay.

    Raised only before canonical writes. Database/writer failures must still
    abort the caller's entire transaction rather than commit partial history.
    """

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


async def persist_closed_restart_journal_tail(
    db,
    *,
    source_state,
    events: list[ExecutionEventJournal],
    allow_materialization: bool = True,
) -> dict[str, Any]:
    """Materialize proven closed occurrences through the canonical writer.

    The caller owns the claimed session runnable slot and transaction.  This is
    append/reconcile-only: historical insertion, lifecycle mutation, tool replay,
    commit and enqueue are deliberately outside this boundary. With
    allow_materialization=False, run the same read-only proof/fences but never
    invoke the writer; a safe missing tail returns materialization_required.
    """
    from sqlalchemy import select

    from kait_os_main.core.common.repositories import MessageRepository
    from kait_os_main.core.common.repositories.message_repository_parts.execution.canonical_turn_reconciliation import (
        build_projection_coverage_receipt,
        project_durable_turn_rows,
        reconcile_canonical_turn_transcript,
        require_verified_projection_coverage,
    )
    from kait_os_main.db_models.chat_memory import ChatMessage
    from kait_os_main.db_models.chat_session import ChatSession

    session_id = getattr(source_state, "session_id", None)
    if session_id is None:
        return {"status": "not_applicable", "reason": "not_personal_session"}
    snapshot = recover_execution_snapshot_from_events(events)
    if snapshot is None:
        return {"status": "not_applicable", "reason": "no_recovery_snapshot"}
    tail_proof = snapshot.metadata.get(_JOURNAL_TAIL_PROJECTION_METADATA_KEY)
    if not isinstance(tail_proof, dict):
        # Legacy unscoped event streams retain their existing recovery contract.
        # A modern occurrence stream with a rejected cut must not silently admit
        # a continuation as if its canonical history had been recovered.
        if snapshot.metadata.get("journal_tail_projection_blocked_reason") and any(
            _extract_event_payload(event).data.get("recursion_occurrence_group")
            for event in events
        ):
            raise RestartJournalTailVerificationRequired(
                "restart_journal_tail_projection_incomplete", "restart journal tail projection is incomplete or conflicting",
            )
        return {"status": "not_applicable", "reason": "no_verified_occurrence_tail"}
    session = await db.get(ChatSession, session_id)
    if session is None or (
        session.user_id != source_state.user_id
        or session.ai_instance_id != source_state.ai_instance_id
        or snapshot.execution_id != str(source_state.execution_id)
        or snapshot.session_id != str(session_id)
        or snapshot.user_id != str(source_state.user_id)
        or snapshot.ai_instance_id != str(source_state.ai_instance_id)
    ):
        raise RestartJournalTailVerificationRequired(
            "restart_journal_tail_owner_mismatch", "restart journal tail personal ownership mismatch",
        )

    tail = [
        clone_json_value(row) for row in snapshot.canonical_turn_transcript
        if isinstance(row.get("metadata"), dict)
        and isinstance(row["metadata"].get(_JOURNAL_TAIL_PROJECTION_METADATA_KEY), dict)
    ]
    if not tail or collect_unresolved_tool_turn_ids(tail):
        raise RestartJournalTailVerificationRequired(
            "restart_journal_tail_incomplete_cut", "restart journal tail lacks a complete call/result cut",
        )
    groups: list[list[dict[str, Any]]] = []
    for row in tail:
        metadata = row["metadata"]
        group = coerce_optional_text(metadata.get("recursion_occurrence_group"))
        if not group or metadata.get("execution_id") != str(source_state.execution_id):
            raise RestartJournalTailVerificationRequired(
                "restart_journal_tail_owner_mismatch", "restart journal tail occurrence ownership mismatch",
            )
        if not groups or groups[-1][0]["metadata"]["recursion_occurrence_group"] != group:
            if row.get("role") != "assistant":
                raise RestartJournalTailVerificationRequired(
                    "restart_journal_tail_incomplete_cut", "restart journal tail occurrence has no assistant head",
                )
            groups.append([])
        groups[-1].append(row)
    if len({g[0]["metadata"]["recursion_occurrence_group"] for g in groups}) != len(groups):
        raise RestartJournalTailVerificationRequired(
            "restart_journal_tail_occurrence_order_conflict", "restart journal tail has noncontiguous occurrences",
        )

    # Prove every existing occurrence BEFORE testing append eligibility. A later
    # Owner suffix does not invalidate already durable coverage. Preflight the
    # entire packet before any writer runs so quarantine cannot commit a prefix.
    persisted_ids: list[str] = []
    missing_occurrences: list[list[dict[str, Any]]] = []
    last_covered_order: int | None = None
    for occurrence in groups:
        group = occurrence[0]["metadata"]["recursion_occurrence_group"]
        existing = list((await db.execute(select(ChatMessage).where(
            ChatMessage.session_id == session_id,
            ChatMessage.message_metadata["execution_id"].as_string() == str(source_state.execution_id),
            ChatMessage.message_metadata["recursion_occurrence_group"].as_string() == group,
        ).order_by(ChatMessage.message_order))).scalars())
        if existing:
            if any(row.user_id != source_state.user_id or row.ai_instance_id != source_state.ai_instance_id for row in existing):
                raise RestartJournalTailVerificationRequired(
                    "restart_journal_tail_owner_mismatch", "restart journal tail durable row ownership mismatch",
                )
            if missing_occurrences or (last_covered_order is not None and existing[0].message_order <= last_covered_order):
                raise RestartJournalTailVerificationRequired(
                    "restart_journal_tail_occurrence_order_conflict", "restart journal tail would reorder durable occurrences",
                )
            last_covered_order = existing[-1].message_order
            durable = project_durable_turn_rows(existing)
            reconciled, incoming = reconcile_canonical_turn_transcript(
                durable_transcript=durable, incoming_transcript=occurrence,
            )
            coverage = build_projection_coverage_receipt(
                durable_transcript=durable, incoming_transcript=incoming,
                persisted_transcript=durable,
            )
            if (
                len(reconciled) == len(durable) and coverage.get("coverage_verified") is True
            ) or _durable_occurrence_covers_journal(durable, occurrence):
                persisted_ids.extend(str(row.message_id) for row in existing)
                continue
            raise RestartJournalTailVerificationRequired(
                "restart_journal_tail_incomplete_durable_occurrence",
                "restart journal tail overlaps an incomplete durable occurrence: "
                f"group={group} durable={len(durable)} incoming={len(occurrence)} "
                f"reconciled={len(reconciled)} coverage={coverage.get('coverage_verified')}"
            )
        missing_occurrences.append(occurrence)

    if missing_occurrences:
        # Only an actual append needs the current-session boundary fence. Never
        # move missing old tools behind later Owner work or trust summary shape.
        from kait_os_main.core.common.session_compaction_provenance import (
            has_canonical_persisted_compaction_summary_identity,
        )

        latest_rows = list((await db.execute(select(ChatMessage).where(
            ChatMessage.session_id == session_id,
        ).order_by(ChatMessage.message_order.desc()).limit(16))).scalars())
        for latest in latest_rows:
            metadata = latest.message_metadata if isinstance(latest.message_metadata, dict) else {}
            if str(metadata.get("execution_id") or "") == str(source_state.execution_id):
                break
            if has_canonical_persisted_compaction_summary_identity(
                session_id=session_id, message_id=latest.message_id,
                snapshot_id=metadata.get("session_compaction_snapshot_id"),
            ):
                continue
            raise RestartJournalTailVerificationRequired(
                "restart_journal_tail_foreign_session_boundary",
                "restart journal tail is behind a foreign durable session boundary",
            )
        else:
            if len(latest_rows) == 16:
                raise RestartJournalTailVerificationRequired(
                    "restart_journal_tail_boundary_window_exceeded",
                    "restart journal tail boundary exceeds bounded verification window",
                )

    if missing_occurrences and not allow_materialization:
        return {"status": "materialization_required", "written_occurrences": 0}

    repo = MessageRepository(db)
    written_occurrences = 0
    for occurrence in missing_occurrences:
        group = occurrence[0]["metadata"]["recursion_occurrence_group"]
        provisional_finality = {
            "schema": "kait.assistant_response_finality.v1",
            "state": "provisional", "terminal": False,
            "semantic_final": False, "durable_checkpoint": True,
            "reason": "restart_journal_tail_recovery",
        }
        occurrence[0]["metadata"]["assistant_response_finality"] = provisional_finality
        receipts: list[dict[str, Any]] = []
        await repo.upsert_assistant_message(
            session_id=session_id, user_id=source_state.user_id,
            ai_instance_id=source_state.ai_instance_id,
            canonical_turn_transcript=occurrence,
            ai_metadata={
                "execution_id": str(source_state.execution_id),
                "turn_id": occurrence[0]["metadata"].get("turn_id"),
                "recursion_occurrence_group": group,
                "assistant_response_finality": provisional_finality,
            },
            rollback_on_error=False,
            projection_coverage_receipts=receipts,
            refresh_session_turn_search_projection=False,
        )
        if len(receipts) != 1:
            raise ValueError("restart journal tail canonical writer omitted coverage")
        require_verified_projection_coverage(receipts[0], require_persisted_rows=True)
        persisted_ids.extend(str(row["message_id"]) for row in receipts[0]["persisted_rows"])
        written_occurrences += 1
    if written_occurrences:
        # Cold recovery owns one transaction and may run against an isolated DB.
        # The hot writer's after-commit global factory would cross that boundary.
        # Refresh once through the existing search owner on this same connection;
        # any failure rolls back with canonical rows and continuation admission.
        from kait_os_main.core.common.session_turn_search_projection import (
            upsert_session_turn_search_projection_for_trace,
        )

        await upsert_session_turn_search_projection_for_trace(
            db, session_id=session_id,
            selector={"execution_id": str(source_state.execution_id)},
        )
    return {
        "status": "materialized", "row_count": len(persisted_ids),
        "written_occurrences": written_occurrences,
        "message_ids": persisted_ids, "journal_tail": clone_json_value(tail_proof),
    }


async def recover_execution_snapshot(
    db,
    *,
    execution_id: str,
    personal_session_id: UUID | str | None = None,
) -> RecoveredExecutionSnapshot | None:
    # A journal longer than the bounded window is refused outright. Counting
    # first avoids loading 1,001 payload rows only to discard them on every
    # turn (50-200ms per truncated execution); the read below still owns the
    # authoritative cut for any window that fits.
    if hasattr(db, "execute"):
        # The count is a refusal pre-check only; the bounded read below owns the
        # authoritative cut. A worker whose CRUD module predates this helper (mixed
        # module versions after an in-place source change) must still recover
        # bounded executions instead of failing the whole snapshot.
        count_execution_events = getattr(
            crud_execution_event_journal, "count_execution_events", None
        )
        if callable(count_execution_events):
            observed_count = await count_execution_events(
                db,
                execution_id=execution_id,
                personal_session_id=personal_session_id,
            )
            if observed_count > 1000:
                logger.warning(
                    "journal_recovery_cut_verification_required: execution=%s "
                    "reason=truncated_event_window observed_rows=%s recovery_limit=1000",
                    execution_id,
                    observed_count,
                )
                return None
    rows = await crud_execution_event_journal.list_execution_events(
        db,
        execution_id=execution_id,
        limit=1001,
        tail_window=True,
        personal_session_id=personal_session_id,
    )
    # The extra row witnesses query truncation, not an admissible replay cut.
    # Refuse only this execution; independent bounded recovery must continue.
    if len(rows) > 1000:
        logger.warning(
            "journal_recovery_cut_verification_required: execution=%s "
            "reason=truncated_event_window observed_rows=%s recovery_limit=1000",
            execution_id,
            len(rows),
        )
        return None
    return recover_execution_snapshot_from_events(rows)


def build_recovered_history_rows(
    snapshot: RecoveredExecutionSnapshot,
    *,
    start_message_order: int,
) -> list[dict[str, Any]]:
    transcript = _filter_canonical_turn_transcript(snapshot.canonical_turn_transcript)
    if not transcript:
        return []

    # The canonical transcript owns tool activity for every projected row at once.
    # Deciding that per row re-cloned and re-scanned the whole transcript for each
    # row (O(n^2)); the transcript itself never survives into a recovered row
    # (canonicalize_message_metadata_contract strips it), so the ownership decision
    # is the only thing a row needs from it.
    transcript_owns_tool_activity = canonical_turn_transcript_owns_tool_activity(
        snapshot.canonical_turn_transcript
    )
    sanitized_snapshot_metadata = _metadata_without_live_segment_snapshot_owners(
        snapshot.metadata if isinstance(snapshot.metadata, dict) else {}
    )

    rows: list[dict[str, Any]] = []
    for idx, item in enumerate(transcript):
        role = str(item.get("role") or "").strip().lower()
        sender_type = "tool" if role == "tool" else "ai"
        message_metadata: dict[str, Any] = {
            "execution_id": snapshot.execution_id,
            "turn_id": snapshot.turn_id,
        }
        normalized_status = str(snapshot.status or "").strip().lower()
        if not snapshot.terminalized and normalized_status in {"interrupted", "failed", "timeout"}:
            message_metadata.update(
                {
                    "synthetic_interrupted": True,
                    "synthetic_interrupted_source": "execution_event_journal",
                }
            )
            if snapshot.interrupt_reason:
                message_metadata["interrupt_reason"] = snapshot.interrupt_reason
        if role == "assistant":
            message_metadata.update(sanitized_snapshot_metadata)
        item_metadata = item.get("metadata")
        if isinstance(item_metadata, dict):
            message_metadata.update(_metadata_without_live_segment_snapshot_owners(item_metadata))

        row_draft = RecoveredHistoryRowDraft(
            message_id=_build_recovered_message_id(snapshot, idx),
            sender_type=sender_type,
            role=role,
            sender_id=snapshot.user_id,
            sender_name=coerce_optional_text(item.get("name")),
            content=item["content"] if "content" in item else "",
            timestamp=snapshot.last_event_created_at.isoformat() if snapshot.last_event_created_at else None,
            message_order=start_message_order + idx,
            processing_time_ms=None,
            message_metadata=canonicalize_message_metadata_contract(
                message_metadata,
                transcript_owns_tool_activity=transcript_owns_tool_activity,
            ),
            tool_calls=item.get("tool_calls") if role == "assistant" else None,
            tool_call_id=coerce_optional_text(item.get("tool_call_id")) if role == "tool" else None,
        )
        rows.append(row_draft.to_row_dict())
    return rows


def _extract_history_metadata(row: dict[str, Any]) -> dict[str, Any]:
    if isinstance(row.get("message_metadata"), dict):
        return row["message_metadata"]
    if isinstance(row.get("metadata"), dict):
        return row["metadata"]
    return {}


def _history_row_durable_identity(row: dict[str, Any]) -> tuple[str, int] | None:
    metadata = _extract_history_metadata(row)
    message_id = coerce_optional_text(row.get("message_id") or metadata.get("history_message_id"))
    message_order = row.get("message_order")
    if not isinstance(message_order, int) or isinstance(message_order, bool):
        message_order = metadata.get("history_message_order")
    if (
        not message_id
        or not isinstance(message_order, int)
        or isinstance(message_order, bool)
    ):
        return None
    return message_id, message_order


def _rows_share_execution_trace(
    history_row: dict[str, Any],
    recovered_row: dict[str, Any],
) -> bool:
    history_metadata = _extract_history_metadata(history_row)
    recovered_metadata = _extract_history_metadata(recovered_row)
    history_execution_id = coerce_optional_text(
        history_metadata.get("execution_id") or history_row.get("execution_id")
    )
    recovered_execution_id = coerce_optional_text(
        recovered_metadata.get("execution_id") or recovered_row.get("execution_id")
    )
    if not history_execution_id or history_execution_id != recovered_execution_id:
        return False
    history_turn_id = coerce_optional_text(
        history_metadata.get("turn_id") or history_row.get("turn_id")
    )
    recovered_turn_id = coerce_optional_text(
        recovered_metadata.get("turn_id") or recovered_row.get("turn_id")
    )
    return not history_turn_id or not recovered_turn_id or history_turn_id == recovered_turn_id


def _stamp_verified_occurrence_block(
    rows: list[dict[str, Any]],
    *,
    occurrence_group: str,
    expected_rows: list[dict[str, Any]],
) -> None:
    for occurrence_index, row in enumerate(rows):
        identity = _history_row_durable_identity(row)
        if identity is None:
            continue
        message_id, message_order = identity
        metadata = dict(_extract_history_metadata(row))
        metadata["recursion_occurrence_group"] = occurrence_group
        metadata["recursion_occurrence_index"] = occurrence_index
        metadata["recursion_occurrence_expected_rows"] = clone_json_value(expected_rows)
        metadata["history_message_id"] = message_id
        metadata["history_message_order"] = message_order
        row["message_metadata"] = metadata


def _seal_legacy_complete_occurrence_blocks(
    recovered_rows: list[dict[str, Any]],
    *,
    history_rows: list[dict[str, Any]],
    receipts_by_group: dict[str, tuple[tuple[str, int], ...]],
    conflicted_groups: set[str],
) -> None:
    """Seal receipt-less legacy rows only when journal and durable rows agree.

    This compatibility lane never invents a missing row identity.  It requires one
    durable assistant call row and exactly one durable result row for each call, all
    corroborated by the execution journal transcript.  Ambiguous, partial, duplicate,
    or cross-execution shapes remain unsealed and therefore fail startup admission.
    """

    for recovered_index, recovered_assistant in enumerate(recovered_rows):
        if str(recovered_assistant.get("role") or "").strip().lower() != "assistant":
            continue
        tool_call_ids = _assistant_tool_call_ids(recovered_assistant)
        if not tool_call_ids or len(tool_call_ids) != len(set(tool_call_ids)):
            continue

        next_assistant_index = next(
            (
                index
                for index in range(recovered_index + 1, len(recovered_rows))
                if str(recovered_rows[index].get("role") or "").strip().lower()
                == "assistant"
            ),
            len(recovered_rows),
        )
        recovered_segment = recovered_rows[recovered_index:next_assistant_index]
        recovered_tools_by_id: dict[str, list[dict[str, Any]]] = {
            tool_call_id: [] for tool_call_id in tool_call_ids
        }
        for recovered_row in recovered_segment[1:]:
            if str(recovered_row.get("role") or "").strip().lower() != "tool":
                continue
            tool_call_id = coerce_optional_text(recovered_row.get("tool_call_id"))
            if tool_call_id in recovered_tools_by_id:
                recovered_tools_by_id[tool_call_id].append(recovered_row)
        if any(len(matches) != 1 for matches in recovered_tools_by_id.values()):
            continue

        history_assistant_matches = [
            (index, row)
            for index, row in enumerate(history_rows)
            if str(row.get("role") or "").strip().lower() == "assistant"
            and _rows_share_execution_trace(row, recovered_assistant)
            and _rows_correspond(row, recovered_assistant)
        ]
        if len(history_assistant_matches) != 1:
            continue
        history_assistant_index, history_assistant = history_assistant_matches[0]
        next_history_assistant_index = next(
            (
                index
                for index in range(history_assistant_index + 1, len(history_rows))
                if str(history_rows[index].get("role") or "").strip().lower()
                == "assistant"
                and _rows_share_execution_trace(history_rows[index], recovered_assistant)
            ),
            len(history_rows),
        )
        history_segment = history_rows[
            history_assistant_index:next_history_assistant_index
        ]
        history_tools_by_id: dict[str, list[dict[str, Any]]] = {
            tool_call_id: [] for tool_call_id in tool_call_ids
        }
        for history_row in history_segment[1:]:
            if (
                str(history_row.get("role") or "").strip().lower() != "tool"
                or not _rows_share_execution_trace(history_row, recovered_assistant)
            ):
                continue
            tool_call_id = coerce_optional_text(history_row.get("tool_call_id"))
            if tool_call_id in history_tools_by_id:
                history_tools_by_id[tool_call_id].append(history_row)
        if any(len(matches) != 1 for matches in history_tools_by_id.values()):
            continue

        history_block = [
            history_assistant,
            *sorted(
                (matches[0] for matches in history_tools_by_id.values()),
                key=lambda row: _history_row_durable_identity(row)[1]
                if _history_row_durable_identity(row) is not None
                else -1,
            ),
        ]
        identities = [_history_row_durable_identity(row) for row in history_block]
        if any(identity is None for identity in identities) or len(set(identities)) != len(
            identities
        ):
            continue
        durable_identities = [
            identity for identity in identities if identity is not None
        ]

        occurrence_groups = {
            group
            for row in [*history_block, *recovered_segment]
            if (
                group := coerce_optional_text(
                    _extract_history_metadata(row).get("recursion_occurrence_group")
                )
            )
        }
        if len(occurrence_groups) != 1:
            continue
        occurrence_group = next(iter(occurrence_groups))
        if occurrence_group in conflicted_groups or occurrence_group in receipts_by_group:
            continue

        block_identity_set = set(durable_identities)
        group_rows_outside_block = [
            row
            for row in history_rows
            if coerce_optional_text(
                _extract_history_metadata(row).get("recursion_occurrence_group")
            )
            == occurrence_group
            and _history_row_durable_identity(row) not in block_identity_set
        ]
        if group_rows_outside_block:
            continue

        expected_rows = [
            {"message_id": message_id, "message_order": message_order}
            for message_id, message_order in durable_identities
        ]
        receipt = tuple(
            (row["message_id"], row["message_order"]) for row in expected_rows
        )
        receipts_by_group[occurrence_group] = receipt
        _stamp_verified_occurrence_block(
            history_block,
            occurrence_group=occurrence_group,
            expected_rows=expected_rows,
        )

        recovered_block = [
            recovered_assistant,
            *[
                recovered_tools_by_id[
                    coerce_optional_text(history_tool.get("tool_call_id")) or ""
                ][0]
                for history_tool in history_block[1:]
            ],
        ]
        for occurrence_index, recovered_row in enumerate(recovered_block):
            message_id, message_order = receipt[occurrence_index]
            recovered_row["message_id"] = message_id
            recovered_row["message_order"] = message_order
        _stamp_verified_occurrence_block(
            recovered_block,
            occurrence_group=occurrence_group,
            expected_rows=expected_rows,
        )


def _seal_recovered_occurrence_identities(
    recovered_rows: list[dict[str, Any]],
    *,
    history_rows: list[dict[str, Any]],
) -> None:
    """Bind journal-recovered rows to the writer's exact durable occurrence receipt."""

    receipts_by_group: dict[str, tuple[tuple[str, int], ...]] = {}
    conflicted_groups: set[str] = set()
    for row in [*history_rows, *recovered_rows]:
        metadata = _extract_history_metadata(row)
        group = coerce_optional_text(metadata.get("recursion_occurrence_group"))
        receipt = normalize_occurrence_expected_rows(
            metadata.get("recursion_occurrence_expected_rows")
        )
        if not group or receipt is None:
            continue
        prior = receipts_by_group.get(group)
        if prior is not None and prior != receipt:
            conflicted_groups.add(group)
            continue
        receipts_by_group[group] = receipt

    for group in conflicted_groups:
        receipts_by_group.pop(group, None)

    _seal_legacy_complete_occurrence_blocks(
        recovered_rows,
        history_rows=history_rows,
        receipts_by_group=receipts_by_group,
        conflicted_groups=conflicted_groups,
    )

    for row in recovered_rows:
        metadata = _extract_history_metadata(row)
        group = coerce_optional_text(metadata.get("recursion_occurrence_group"))
        occurrence_index = metadata.get("recursion_occurrence_index")
        receipt = receipts_by_group.get(group or "")
        if (
            receipt is None
            or not isinstance(occurrence_index, int)
            or isinstance(occurrence_index, bool)
            or occurrence_index < 0
            or occurrence_index >= len(receipt)
        ):
            continue
        message_id, message_order = receipt[occurrence_index]
        expected_rows = [
            {"message_id": expected_id, "message_order": expected_order}
            for expected_id, expected_order in receipt
        ]
        row["message_id"] = message_id
        row["message_order"] = message_order
        metadata["history_message_id"] = message_id
        metadata["history_message_order"] = message_order
        metadata["recursion_occurrence_expected_rows"] = expected_rows
        row["message_metadata"] = metadata


def _row_has_receipt_bound_occurrence_identity(row: dict[str, Any]) -> bool:
    metadata = _extract_history_metadata(row)
    receipt = normalize_occurrence_expected_rows(
        metadata.get("recursion_occurrence_expected_rows")
    )
    occurrence_index = metadata.get("recursion_occurrence_index")
    if (
        receipt is None
        or not isinstance(occurrence_index, int)
        or isinstance(occurrence_index, bool)
        or occurrence_index < 0
        or occurrence_index >= len(receipt)
    ):
        return False
    message_id = coerce_optional_text(row.get("message_id"))
    message_order = row.get("message_order")
    return (message_id, message_order) == receipt[occurrence_index]


def _clone_history_row(row: dict[str, Any]) -> dict[str, Any]:
    """Clone serialized fields while preserving process-local boundary authority."""

    cloned = clone_json_value(row)
    if not isinstance(cloned, dict):
        return row
    return propagate_runtime_owned_session_compaction_summary_provenance(row, cloned)


def _clone_history_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [_clone_history_row(row) for row in rows if isinstance(row, dict)]


def _row_matches_snapshot(row: dict[str, Any], snapshot: RecoveredExecutionSnapshot) -> bool:
    metadata = _extract_history_metadata(row)
    execution_id = coerce_optional_text(metadata.get("execution_id") or row.get("execution_id"))
    turn_id = coerce_optional_text(metadata.get("turn_id") or row.get("turn_id"))
    if snapshot.execution_id and execution_id == snapshot.execution_id:
        return True
    if snapshot.turn_id and turn_id == snapshot.turn_id:
        return True
    return False


def _max_message_order(history_rows: list[dict[str, Any]]) -> int:
    max_order = 0
    for row in history_rows:
        message_order = row.get("message_order")
        if isinstance(message_order, int):
            max_order = max(max_order, message_order)
    return max_order


def _merge_assistant_row(existing_row: dict[str, Any], recovered_row: dict[str, Any]) -> None:
    if not _has_visible_content(existing_row.get("content")) and _has_visible_content(recovered_row.get("content")):
        existing_row["content"] = clone_json_value(recovered_row.get("content"))
    if not existing_row.get("tool_calls") and recovered_row.get("tool_calls"):
        existing_row["tool_calls"] = clone_json_value(recovered_row.get("tool_calls"))

    existing_meta = _extract_history_metadata(existing_row)
    merged_meta = clone_json_value(existing_meta)
    merged_meta.update(clone_json_value(recovered_row.get("message_metadata") or {}))
    existing_row["message_metadata"] = merged_meta


def _assistant_tool_call_ids(row: dict[str, Any]) -> tuple[str, ...]:
    tool_calls = row.get("tool_calls")
    if not isinstance(tool_calls, list):
        return ()
    tool_call_ids: list[str] = []
    for tool_call in tool_calls:
        if not isinstance(tool_call, dict):
            continue
        tool_call_id = coerce_optional_text(tool_call.get("id"))
        if tool_call_id:
            tool_call_ids.append(tool_call_id)
    return tuple(tool_call_ids)


def _normalize_content_identity(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        normalized = " ".join(value.split())
        return normalized or None
    if isinstance(value, list):
        parts = [_normalize_content_identity(item) for item in value]
        normalized = " ".join(part for part in parts if part)
        return normalized or None
    if isinstance(value, dict):
        fragments: list[str] = []
        text_value = _normalize_content_identity(value.get("text"))
        if text_value:
            fragments.append(text_value)
        for key in ("content", "output", "message", "result"):
            normalized = _normalize_content_identity(value.get(key))
            if normalized:
                fragments.append(normalized)
        combined = " ".join(fragments)
        return combined or None
    return coerce_optional_text(value)


def _build_transcript_row_match_key(row: dict[str, Any]) -> tuple[Any, ...] | None:
    role = str(row.get("role") or "").strip().lower()
    if role == "tool":
        tool_call_id = coerce_optional_text(row.get("tool_call_id"))
        if tool_call_id:
            return ("tool", tool_call_id)
        tool_name = coerce_optional_text(row.get("name"))
        content_key = _normalize_content_identity(row.get("content"))
        if tool_name or content_key:
            return ("tool_fallback", tool_name, content_key)
        return None
    if role != "assistant":
        return None

    tool_call_ids = _assistant_tool_call_ids(row)
    if tool_call_ids:
        return ("assistant_tool_calls", tool_call_ids)

    content_key = _normalize_content_identity(row.get("content"))
    if content_key:
        return ("assistant_content", content_key)

    return ("assistant_empty",)


def _rows_correspond(existing_row: dict[str, Any], recovered_row: dict[str, Any]) -> bool:
    # Once recovery has bound an occurrence to the writer's durable receipt, that
    # identity is authoritative.  Semantic content can repeat across a long turn;
    # matching a receipt-bound terminal assistant to an older equal-content row
    # would copy the terminal occurrence group/index onto the wrong message.
    if _row_has_receipt_bound_occurrence_identity(
        existing_row
    ) or _row_has_receipt_bound_occurrence_identity(recovered_row):
        existing_identity = _history_row_durable_identity(existing_row)
        recovered_identity = _history_row_durable_identity(recovered_row)
        return bool(
            existing_identity is not None
            and recovered_identity is not None
            and existing_identity == recovered_identity
        )
    return _build_transcript_row_match_key(existing_row) == _build_transcript_row_match_key(recovered_row)


def _filter_insertable_recovered_rows(
    recovered_rows: list[dict[str, Any]],
    *,
    existing_tool_call_ids: set[str | None],
) -> list[dict[str, Any]]:
    insertable_rows: list[dict[str, Any]] = []
    for row in recovered_rows:
        role = str(row.get("role") or "").strip().lower()
        if role == "tool":
            tool_call_id = coerce_optional_text(row.get("tool_call_id"))
            if tool_call_id and tool_call_id in existing_tool_call_ids:
                continue
            if tool_call_id:
                existing_tool_call_ids.add(tool_call_id)
        insertable_rows.append(_clone_history_row(row))
    return insertable_rows


def _insert_recovered_rows(
    *,
    augmented_history: list[dict[str, Any]],
    insert_at: int,
    recovered_rows: list[dict[str, Any]],
    existing_tool_call_ids: set[str | None],
    next_message_order: int,
) -> int:
    rows_to_insert = _filter_insertable_recovered_rows(
        recovered_rows,
        existing_tool_call_ids=existing_tool_call_ids,
    )
    if not rows_to_insert:
        return next_message_order

    for offset, row in enumerate(rows_to_insert):
        if not _row_has_receipt_bound_occurrence_identity(row):
            row["message_order"] = next_message_order + offset
    augmented_history[insert_at:insert_at] = rows_to_insert
    return next_message_order + len(rows_to_insert)


def _parse_history_timestamp(value: Any) -> datetime | None:
    normalized = coerce_optional_text(value)
    if not normalized:
        return None
    try:
        return datetime.fromisoformat(normalized.replace("Z", "+00:00"))
    except ValueError:
        return None


def _assistant_row_has_tool_calls(row: dict[str, Any]) -> bool:
    return str(row.get("role") or "").strip().lower() == "assistant" and bool(row.get("tool_calls"))


def _should_append_unmatched_recovered_rows_after_boundary(
    *,
    augmented_history: list[dict[str, Any]],
    recovered_rows: list[dict[str, Any]],
    snapshot: RecoveredExecutionSnapshot,
) -> bool:
    boundary_index, boundary_entry = find_latest_completed_session_compaction_summary(augmented_history)
    if boundary_index < 0 or boundary_entry is None:
        return True
    if any(_assistant_row_has_tool_calls(row) for row in recovered_rows):
        return False

    projected_before = project_history_for_model(_clone_history_rows(augmented_history))
    candidate_history = [
        *_clone_history_rows(augmented_history),
        *_clone_history_rows(recovered_rows),
    ]
    projected_after = project_history_for_model(candidate_history)
    visible_snapshot_rows_before = [row for row in projected_before if _row_matches_snapshot(row, snapshot)]
    visible_snapshot_rows_after = [row for row in projected_after if _row_matches_snapshot(row, snapshot)]
    if len(visible_snapshot_rows_after) <= len(visible_snapshot_rows_before):
        return False

    boundary_timestamp = _parse_history_timestamp(boundary_entry.get("timestamp"))
    if boundary_timestamp is not None and snapshot.last_event_created_at is not None:
        return snapshot.last_event_created_at >= boundary_timestamp

    normalized_status = str(snapshot.status or "").strip().lower()
    return normalized_status in {"interrupted", "failed", "timeout"} or bool(snapshot.interrupt_reason)


def augment_history_with_recovered_tail(
    history_rows: list[dict[str, Any]],
    *,
    snapshots: list[RecoveredExecutionSnapshot],
) -> list[dict[str, Any]]:
    augmented_history = _clone_history_rows(history_rows)
    next_message_order = _max_message_order(augmented_history) + 1
    existing_tool_call_ids = {
        coerce_optional_text(row.get("tool_call_id"))
        for row in augmented_history
        if coerce_optional_text(row.get("tool_call_id"))
    }

    for snapshot in snapshots:
        snapshot_start_len = len(augmented_history)
        recovered_rows = build_recovered_history_rows(snapshot, start_message_order=next_message_order)
        if not recovered_rows:
            continue
        _seal_recovered_occurrence_identities(
            recovered_rows,
            history_rows=augmented_history,
        )

        matching_indices = [idx for idx, row in enumerate(augmented_history) if _row_matches_snapshot(row, snapshot)]
        suppress_cross_boundary_prefix_recovery = bool(
            matching_indices
            and has_completed_session_compaction_boundary_before_index(
                augmented_history,
                before_index=matching_indices[0],
            )
        )
        matching_transcript_rows = [
            (idx, augmented_history[idx])
            for idx in matching_indices
            if str(augmented_history[idx].get("role") or "").strip().lower() in {"assistant", "tool"}
        ]

        # Receipt-bound rows may appear out of order in a later interrupted
        # snapshot even though their authoritative durable rows already exist.
        # Reconcile those rows globally by exact identity and restore a proven
        # missing row at its durable message_order before the remaining
        # semantic, order-preserving merge.  Otherwise an equal-content older
        # assistant can consume the terminal row, or a missing assistant can
        # be inserted after its already-durable tool result.
        remaining_recovered_rows: list[dict[str, Any]] = []
        for recovered_row in recovered_rows:
            if not _row_has_receipt_bound_occurrence_identity(recovered_row):
                remaining_recovered_rows.append(recovered_row)
                continue
            recovered_identity = _history_row_durable_identity(recovered_row)
            exact_matches = [
                history_row
                for history_row in augmented_history
                if _history_row_durable_identity(history_row) == recovered_identity
            ]
            if len(exact_matches) == 1:
                if (
                    _row_matches_snapshot(exact_matches[0], snapshot)
                    and str(recovered_row.get("role") or "").strip().lower()
                    == "assistant"
                ):
                    _merge_assistant_row(exact_matches[0], recovered_row)
                continue
            if len(exact_matches) > 1 or recovered_identity is None:
                # Duplicate durable identity is corruption, not a recovery
                # invitation.  Leave the durable history unchanged so startup
                # admission can reject its incomplete occurrence.
                continue

            recovered_message_id, recovered_message_order = recovered_identity
            identity_conflict = any(
                existing_identity is not None
                and (
                    existing_identity[0] == recovered_message_id
                    or existing_identity[1] == recovered_message_order
                )
                for existing_row in augmented_history
                if (existing_identity := _history_row_durable_identity(existing_row))
                != recovered_identity
            )
            if identity_conflict:
                continue

            insert_at = next(
                (
                    history_index
                    for history_index, history_row in enumerate(augmented_history)
                    if (
                        (history_identity := _history_row_durable_identity(history_row))
                        is not None
                        and history_identity[1] > recovered_message_order
                    )
                ),
                len(augmented_history),
            )
            next_message_order = _insert_recovered_rows(
                augmented_history=augmented_history,
                insert_at=insert_at,
                recovered_rows=[recovered_row],
                existing_tool_call_ids=existing_tool_call_ids,
                next_message_order=next_message_order,
            )
        recovered_rows = remaining_recovered_rows
        if not recovered_rows:
            continue

        if matching_indices:
            # Receipt restoration above can change row positions.  Rebuild the
            # semantic merge window rather than using stale list indexes.
            matching_indices = [
                idx for idx, row in enumerate(augmented_history) if _row_matches_snapshot(row, snapshot)
            ]
            matching_transcript_rows = [
                (idx, augmented_history[idx])
                for idx in matching_indices
                if str(augmented_history[idx].get("role") or "").strip().lower()
                in {"assistant", "tool"}
            ]

            if not matching_transcript_rows:
                if suppress_cross_boundary_prefix_recovery:
                    continue
                next_message_order = _insert_recovered_rows(
                    augmented_history=augmented_history,
                    insert_at=matching_indices[-1] + 1,
                    recovered_rows=recovered_rows,
                    existing_tool_call_ids=existing_tool_call_ids,
                    next_message_order=next_message_order,
                )
                continue

            matched_pairs: list[tuple[int, int]] = []
            search_start = 0
            for recovered_idx, recovered_row in enumerate(recovered_rows):
                for transcript_pos in range(search_start, len(matching_transcript_rows)):
                    history_idx, history_row = matching_transcript_rows[transcript_pos]
                    if not _rows_correspond(history_row, recovered_row):
                        continue
                    matched_pairs.append((recovered_idx, history_idx))
                    search_start = transcript_pos + 1
                    break

            if not matched_pairs:
                if suppress_cross_boundary_prefix_recovery:
                    continue
                next_message_order = _insert_recovered_rows(
                    augmented_history=augmented_history,
                    insert_at=matching_transcript_rows[-1][0] + 1,
                    recovered_rows=recovered_rows,
                    existing_tool_call_ids=existing_tool_call_ids,
                    next_message_order=next_message_order,
                )
                continue

            for recovered_idx, history_idx in matched_pairs:
                recovered_row = recovered_rows[recovered_idx]
                if str(recovered_row.get("role") or "").strip().lower() == "assistant":
                    _merge_assistant_row(augmented_history[history_idx], recovered_row)

            inserted_count = 0
            previous_recovered_idx = 0
            for recovered_idx, history_idx in matched_pairs:
                missing_segment = recovered_rows[previous_recovered_idx:recovered_idx]
                if missing_segment:
                    if suppress_cross_boundary_prefix_recovery and previous_recovered_idx == 0:
                        previous_recovered_idx = recovered_idx + 1
                        continue
                    next_message_order = _insert_recovered_rows(
                        augmented_history=augmented_history,
                        insert_at=history_idx + inserted_count,
                        recovered_rows=missing_segment,
                        existing_tool_call_ids=existing_tool_call_ids,
                        next_message_order=next_message_order,
                    )
                    inserted_count = len(augmented_history) - snapshot_start_len
                previous_recovered_idx = recovered_idx + 1

            trailing_segment = recovered_rows[previous_recovered_idx:]
            if trailing_segment:
                next_message_order = _insert_recovered_rows(
                    augmented_history=augmented_history,
                    insert_at=matched_pairs[-1][1] + inserted_count + 1,
                    recovered_rows=trailing_segment,
                    existing_tool_call_ids=existing_tool_call_ids,
                    next_message_order=next_message_order,
                )
            continue

        # No messages from this execution appear in the durable history yet.
        # Boundary presence alone must not own crash-gap repair semantics.
        # Use the canonical projector as the gate: append only when the recovered rows
        # would become newly visible in model history after the active boundary.
        if not _should_append_unmatched_recovered_rows_after_boundary(
            augmented_history=augmented_history,
            recovered_rows=recovered_rows,
            snapshot=snapshot,
        ):
            continue

        for offset, row in enumerate(recovered_rows):
            if not _row_has_receipt_bound_occurrence_identity(row):
                row["message_order"] = next_message_order + offset
            tool_call_id = coerce_optional_text(row.get("tool_call_id"))
            if tool_call_id:
                existing_tool_call_ids.add(tool_call_id)
        augmented_history.extend(recovered_rows)
        next_message_order += len(recovered_rows)

    return augmented_history


async def project_missing_restart_history(
    db, *, session_id: UUID, user_id: UUID, history_rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Restore an absent interrupted turn for display, not for model/replay.

    Anchor to an existing user message in this page. Keep its durable cursor
    and emit one provisional transcript, rather than inventing durable row
    orders or appending the work after a newer user message. Normal turns,
    manual stops and orphan/unowned journal rows are never projected here.
    """
    from sqlalchemy import select

    from kait_os_main.db_models.execution_state import ExecutionState

    projected = {
        coerce_optional_text(_extract_history_metadata(row).get("execution_id"))
        for row in history_rows if row.get("role") in {"assistant", "tool"}
    }
    anchors: dict[UUID, dict[str, Any]] = {}
    for row in history_rows:
        if row.get("role") != "user":
            continue
        metadata = _extract_history_metadata(row)
        raw_id = coerce_optional_text(metadata.get("execution_id"))
        if not raw_id or raw_id in projected or not metadata.get("turn_id"):
            continue
        try:
            source_id = UUID(raw_id)
        except ValueError:
            continue
        anchors.setdefault(source_id, row)
    if not anchors:
        return history_rows

    states = (await db.execute(select(ExecutionState.execution_id).where(
        ExecutionState.execution_id.in_(anchors),
        ExecutionState.session_id == session_id,
        ExecutionState.user_id == user_id,
        ExecutionState.status == "interrupted",
        ExecutionState.error_info["reason_category"].as_string() == "restart_recovery",
        ExecutionState.error_info["reason"].as_string() == "backend_restart_orphaned_execution",
    ).order_by(ExecutionState.created_at.desc()).limit(3))).scalars().all()
    recovered_by_anchor: dict[int, dict[str, Any]] = {}
    for execution_id in states:
        anchor = anchors[execution_id]
        snapshot = await recover_execution_snapshot(
            db, execution_id=str(execution_id), personal_session_id=session_id,
        )
        if snapshot is None or (
            snapshot.execution_id != str(execution_id)
            or snapshot.session_id != str(session_id)
            or snapshot.user_id != str(user_id)
            or snapshot.turn_id != coerce_optional_text(_extract_history_metadata(anchor).get("turn_id"))
            or snapshot.status != "interrupted"
            or snapshot.terminalized
        ):
            continue
        transcript = _filter_canonical_turn_transcript(snapshot.canonical_turn_transcript)
        if not any(row.get("role") == "assistant" for row in transcript):
            continue
        recovered_by_anchor[id(anchor)] = {
            "message_id": _build_recovered_message_id(snapshot, 0),
            "message_order": anchor["message_order"],
            "timestamp": snapshot.last_event_created_at.isoformat() if snapshot.last_event_created_at else anchor.get("timestamp"),
            "sender_type": "ai",
            "role": "assistant",
            "content": clone_json_value(snapshot.final_or_partial_response or ""),
            "message_metadata": {
                "execution_id": snapshot.execution_id,
                "turn_id": snapshot.turn_id,
                "canonical_turn_transcript": transcript,
                "synthetic_interrupted": True,
                "synthetic_interrupted_source": "execution_event_journal",
                "interrupt_reason": snapshot.interrupt_reason,
                "assistant_response_finality": {
                    "schema": "kait.assistant_response_finality.v1",
                    "state": "provisional", "terminal": False, "semantic_final": False,
                    "durable_checkpoint": True, "reason": "restart_journal_display_recovery",
                },
            },
        }
    if not recovered_by_anchor:
        return history_rows
    result: list[dict[str, Any]] = []
    for row in history_rows:
        result.append(row)
        if id(row) in recovered_by_anchor:
            result.append(recovered_by_anchor[id(row)])
    return result


async def augment_session_history_with_journal_recovery(
    db,
    *,
    session_id,
    history_rows: list[dict[str, Any]],
    execution_ids: list[str] | None = None,
    limit: int = 3,
    require_personal_binding: bool = False,
) -> list[dict[str, Any]]:
    requested_execution_ids = [str(execution_id).strip() for execution_id in (execution_ids or []) if str(execution_id).strip()]
    if not requested_execution_ids:
        requested_execution_ids = [
            str(execution_id).strip()
            for execution_id in await crud_execution_event_journal.list_recent_execution_ids_for_session(
                db,
                session_id=session_id,
                limit=limit,
                require_personal_binding=require_personal_binding,
            )
            if str(execution_id).strip()
        ]
    if not requested_execution_ids:
        return history_rows

    snapshots: list[RecoveredExecutionSnapshot] = []
    for execution_id in reversed(requested_execution_ids):
        snapshot = await recover_execution_snapshot(
            db,
            execution_id=str(execution_id),
            personal_session_id=session_id if require_personal_binding else None,
        )
        if snapshot is None:
            continue
        snapshots.append(snapshot)

    if not snapshots:
        return history_rows
    return augment_history_with_recovered_tail(history_rows, snapshots=snapshots)


__all__ = [
    "RecoveredExecutionSnapshot",
    "augment_history_with_recovered_tail",
    "augment_session_history_with_journal_recovery",
    "build_recovered_history_rows",
    "recover_execution_snapshot",
    "recover_execution_snapshot_from_events",
]
