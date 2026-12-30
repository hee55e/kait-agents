"""Current-turn projection persistence at a compaction boundary.

The caller owns transaction/adoption decisions. These functions prepare the
matching transcript and source identity, write through the borrowed repository
session, and delegate receipt proof to compaction_projection_receipts.
"""
from __future__ import annotations

import copy
import json
import logging
from collections.abc import Sequence
from typing import cast

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.cognitive_segment import (
    is_tool_call_segment_type,
    is_tool_result_segment_type,
    materialize_cognitive_segments_from_metadata,
)
from kait_os_main.core.common.observability import execution_trace_span
from kait_os_main.core.common.session_compaction_runtime import absorbed_projection_endpoints, ends_retained_projection
from kait_os_main.core.common.tool_turn_repair import repair_canonical_tool_turn_transcript
from kait_os_main.core.execution.processor_types.llm.compaction_projection_receipts import (
    ProjectionReceipt,
    ProjectionRow,
    derive_orderless_compaction_source_identity,
    load_prior_verified_compaction_projection_receipts,
    resolve_verified_compaction_cutoff,
)
from kait_os_main.schemas.message import Message
from kait_os_main.utils.json_utils import clone_json_value

# Preserve the prior channel and ledger identity through this source relocation.
logger = logging.getLogger("kait_os_main.core.execution.processor_types.llm.execution_pipeline")
# quality-gate: allow-deepcopy because=Four existing snapshot copies moved unchanged from execution_pipeline; preserve transcript/content isolation, including extension values. No new copy operation.


def _extract_source_tool_call_ids(message: Message) -> set[str]:
    tool_call_ids: set[str] = set()
    tool_calls = getattr(message, "tool_calls", None)
    if isinstance(tool_calls, list):
        for tool_call in tool_calls:
            if not isinstance(tool_call, dict):
                continue
            tool_call_id = str(
                tool_call.get("id")
                or tool_call.get("tool_call_id")
                or tool_call.get("tool_use_id")
                or ""
            ).strip()
            if tool_call_id:
                tool_call_ids.add(tool_call_id)

    content = getattr(message, "content", None)
    if isinstance(content, list):
        for part in content:
            if not isinstance(part, dict):
                continue
            if str(part.get("type") or "").strip().lower() != "tool_use":
                continue
            tool_call_id = str(
                part.get("id")
                or part.get("tool_call_id")
                or part.get("tool_use_id")
                or ""
            ).strip()
            if tool_call_id:
                tool_call_ids.add(tool_call_id)

    return tool_call_ids


def _extract_transcript_tool_call_ids(transcript: list[dict[str, object]] | None) -> set[str]:
    tool_call_ids: set[str] = set()
    if not isinstance(transcript, list):
        return tool_call_ids
    for row in transcript:
        if not isinstance(row, dict):
            continue
        if str(row.get("role") or "").strip().lower() != "assistant":
            continue
        raw_tool_calls = row.get("tool_calls")
        if isinstance(raw_tool_calls, list):
            for tool_call in raw_tool_calls:
                if not isinstance(tool_call, dict):
                    continue
                tool_call_id = str(
                    tool_call.get("id")
                    or tool_call.get("tool_call_id")
                    or tool_call.get("tool_use_id")
                    or ""
                ).strip()
                if tool_call_id:
                    tool_call_ids.add(tool_call_id)
        content = row.get("content")
        if not isinstance(content, list):
            continue
        for part in content:
            if not isinstance(part, dict):
                continue
            if str(part.get("type") or "").strip().lower() not in {
                "tool_use",
                "tool_call",
            }:
                continue
            tool_call_id = str(
                part.get("id")
                or part.get("tool_call_id")
                or part.get("tool_use_id")
                or ""
            ).strip()
            if tool_call_id:
                tool_call_ids.add(tool_call_id)
    return tool_call_ids


def _extract_transcript_tool_result_ids(transcript: list[dict[str, object]] | None) -> set[str]:
    tool_result_ids: set[str] = set()
    if not isinstance(transcript, list):
        return tool_result_ids
    for row in transcript:
        if not isinstance(row, dict):
            continue
        if str(row.get("role") or "").strip().lower() != "tool":
            continue
        tool_call_id = str(row.get("tool_call_id") or "").strip()
        if tool_call_id:
            tool_result_ids.add(tool_call_id)
    return tool_result_ids


def _extract_source_tool_result_id(message: Message) -> str | None:
    if str(getattr(message, "role", "") or "").strip().lower() != "tool":
        return None
    tool_call_id = str(getattr(message, "tool_call_id", None) or "").strip()
    return tool_call_id or None


def _select_closed_compaction_source_segment(
    *,
    turn_message: Message,
    source_messages: list[Message],
    source_tool_ids: set[str],
) -> list[Message] | None:
    """Return the newest input- and projection-bounded segment closing all target calls.

    Streaming recursion can keep one cumulative assistant snapshot while the
    authoritative source list stores several assistant/tool batches.  A selector
    limited to the immediately following tool rows mistakes those completed calls
    for unresolved work and synthesizes a role-destructive transcript.
    """
    if not source_tool_ids:
        return None

    segments: list[list[Message]] = []
    current_segment: list[Message] = []
    after_projection_end = False
    for source_message in source_messages:
        role = str(getattr(source_message, "role", "") or "").strip().lower()
        # A closed assistant still owns its following tool rows, but cannot
        # lend them to a cumulative snapshot spanning two producer ranges.
        if role not in {"assistant", "tool"} or (role == "assistant" and after_projection_end):
            if current_segment:
                segments.append(current_segment)
                current_segment = []
            after_projection_end = False
        if role == "assistant":
            after_projection_end = ends_retained_projection(source_message)
        if role in {"assistant", "tool"}:
            current_segment.append(source_message)
    if current_segment:
        segments.append(current_segment)

    for segment in reversed(segments):
        assistant_tool_ids: set[str] = set()
        tool_result_ids: set[str] = set()
        for source_message in segment:
            role = str(getattr(source_message, "role", "") or "").strip().lower()
            if role == "assistant":
                assistant_tool_ids.update(
                    _extract_source_tool_call_ids(source_message)
                )
            elif role == "tool":
                tool_result_id = _extract_source_tool_result_id(source_message)
                if tool_result_id:
                    tool_result_ids.add(tool_result_id)
        if not (
            source_tool_ids.issubset(assistant_tool_ids)
            and source_tool_ids.issubset(tool_result_ids)
        ):
            continue

        selected = list(segment)
        snapshot_already_present = any(
            str(getattr(source_message, "role", "") or "").strip().lower()
            == "assistant"
            and _extract_source_tool_call_ids(source_message) == source_tool_ids
            and getattr(source_message, "content", None)
            == getattr(turn_message, "content", None)
            for source_message in segment
        )
        if not snapshot_already_present:
            selected.append(turn_message)
        return selected
    return None


def _select_compaction_turn_source_messages(
    *,
    turn_message: Message,
    source_messages: list[Message] | None,
) -> list[Message]:
    if not isinstance(source_messages, list) or not source_messages:
        return [turn_message]

    source_tool_ids = _extract_source_tool_call_ids(turn_message)
    matched_index: int | None = None
    for index, source_message in enumerate(source_messages):
        if source_message is turn_message:
            matched_index = index
            break
        if str(getattr(source_message, "role", "") or "").strip().lower() != "assistant":
            continue
        if source_tool_ids:
            candidate_ids = _extract_source_tool_call_ids(source_message)
            if candidate_ids and source_tool_ids.issubset(candidate_ids):
                matched_index = index
                break
            continue
        if getattr(source_message, "content", None) == getattr(turn_message, "content", None):
            matched_index = index
            break

    selected: list[Message] = []
    if matched_index is not None:
        selected = [source_messages[matched_index]]
        next_index = matched_index + 1
        while next_index < len(source_messages):
            next_message = source_messages[next_index]
            if str(getattr(next_message, "role", "") or "").strip().lower() != "tool":
                break
            selected.append(next_message)
            next_index += 1
        selected_result_ids = {
            tool_result_id
            for source_message in selected
            if (
                tool_result_id := _extract_source_tool_result_id(source_message)
            )
        }
        if not source_tool_ids or source_tool_ids.issubset(selected_result_ids):
            return selected

    closed_segment = _select_closed_compaction_source_segment(
        turn_message=turn_message,
        source_messages=source_messages,
        source_tool_ids=source_tool_ids,
    )
    if closed_segment is not None:
        return closed_segment
    return selected or [turn_message]


def _build_unresolved_pre_compaction_tool_transcript(
    turn_message: Message,
    missing_tool_result_ids: set[str],
    *,
    reason: str,
) -> list[dict[str, object]]:
    """Build a provider-valid transcript for an in-flight pre-compaction tool turn.

    Compaction can run between a streamed assistant tool-call chunk and the
    corresponding tool-result append. That is not a user-visible terminal
    error; it only means the current assistant turn is not yet durable enough
    to persist as canonical history. Preserve the assistant tool-call fact and
    close unresolved calls with synthetic error tool rows so the compaction
    boundary can proceed without pretending real tool results exist.
    """
    content_parts = clone_json_value(getattr(turn_message, "content", None))
    if not isinstance(content_parts, list):
        content_parts = []

    existing_tool_use_ids = {
        str(part.get("id") or part.get("tool_call_id") or part.get("tool_use_id") or "").strip()
        for part in content_parts
        if isinstance(part, dict) and str(part.get("type") or "").strip().lower() == "tool_use"
    }
    assistant_tool_calls = clone_json_value(
        getattr(turn_message, "tool_calls", None)
    )
    if not isinstance(assistant_tool_calls, list):
        assistant_tool_calls = []

    for tool_call in assistant_tool_calls:
        if not isinstance(tool_call, dict):
            continue
        tool_call_id = str(
            tool_call.get("id")
            or tool_call.get("tool_call_id")
            or tool_call.get("tool_use_id")
            or ""
        ).strip()
        if not tool_call_id or tool_call_id in existing_tool_use_ids:
            continue
        function_payload = tool_call.get("function") if isinstance(tool_call.get("function"), dict) else {}
        tool_name = str(function_payload.get("name") or tool_call.get("name") or "unknown").strip() or "unknown"
        raw_arguments = function_payload.get("arguments")
        tool_input: dict[str, object] = {}
        if isinstance(raw_arguments, str):
            try:
                parsed_arguments = json.loads(raw_arguments)
            except (TypeError, ValueError):
                parsed_arguments = None
            if isinstance(parsed_arguments, dict):
                tool_input = parsed_arguments
        elif isinstance(raw_arguments, dict):
            tool_input = copy.deepcopy(raw_arguments)
        content_parts.append(
            {
                "type": "tool_use",
                "id": tool_call_id,
                "name": tool_name,
                "input": tool_input,
            }
        )
        existing_tool_use_ids.add(tool_call_id)

    raw_metadata = getattr(turn_message, "metadata", None)
    metadata = (
        {key: clone_json_value(value) for key, value in raw_metadata.items()}
        if isinstance(raw_metadata, dict)
        else {}
    )
    metadata.update(
        {
            "pre_compaction_unresolved_tool_turn_repaired": True,
            "tool_result_repair_reason": reason,
            "missing_tool_result_ids": sorted(missing_tool_result_ids),
        }
    )
    transcript = [
        {
            "role": "assistant",
            "content": content_parts,
            "tool_calls": assistant_tool_calls or None,
            "metadata": metadata,
        }
    ]
    return repair_canonical_tool_turn_transcript(transcript, reason=reason)


def _derive_canonical_turn_transcript_for_compaction_persistence(
    turn_message: Message,
    *,
    source_messages: list[Message] | None = None,
) -> list[dict[str, object]] | None:
    metadata = getattr(turn_message, "metadata", None)
    source_tool_call_ids = _extract_source_tool_call_ids(turn_message)
    if isinstance(metadata, dict) and isinstance(metadata.get("canonical_turn_transcript"), list):
        canonical_turn_transcript = clone_json_value(
            metadata.get("canonical_turn_transcript")
        )
        if canonical_turn_transcript:
            transcript_tool_call_ids = _extract_transcript_tool_call_ids(
                canonical_turn_transcript
            )
            transcript_tool_result_ids = _extract_transcript_tool_result_ids(
                canonical_turn_transcript
            )
            missing_tool_result_ids = (
                transcript_tool_call_ids - transcript_tool_result_ids
            )
            orphan_tool_result_ids = (
                transcript_tool_result_ids - transcript_tool_call_ids
            )
            repaired_metadata_transcript = repair_canonical_tool_turn_transcript(
                canonical_turn_transcript,
                reason="pre_compaction_metadata_tool_turn_probe",
            )
            if (
                repaired_metadata_transcript == canonical_turn_transcript
                and (
                    transcript_tool_call_ids
                    or transcript_tool_result_ids
                    or not source_tool_call_ids
                )
            ):
                # A sealed canonical transcript owns its own bounded row range. A
                # cumulative runtime assistant snapshot can legitimately carry a
                # broader tool-call set, so comparing that outer set to this owner
                # falsely converts alternating durable assistant/tool rows into one
                # assistant followed by synthetic tool rows.
                return canonical_turn_transcript
            logger.warning(
                "[LLMExecutionPipelineService] Metadata canonical_turn_transcript has incomplete "
                "pre-compaction tool closure; attempting source-message reconstruction before repair: "
                "missing=%s orphan=%s",
                sorted(missing_tool_result_ids),
                sorted(orphan_tool_result_ids),
            )

    tool_activity_segments = [
        segment
        for segment in materialize_cognitive_segments_from_metadata(metadata)
        if isinstance(segment, dict)
        and (
            is_tool_call_segment_type(segment.get("type"))
            or is_tool_result_segment_type(segment.get("type"))
        )
    ]
    # Content tool_use and tool_calls are equivalent call-identity carriers.
    # Both must select the actual source results before considering synthetic repair.
    has_tool_activity = bool(source_tool_call_ids) or bool(tool_activity_segments)

    from kait_os_main.core.execution.response_processor import ResponseProcessor

    candidate_messages = (
        _select_compaction_turn_source_messages(
            turn_message=turn_message,
            source_messages=source_messages,
        )
        if has_tool_activity
        else [turn_message]
    )
    canonical_turn_transcript = ResponseProcessor.build_canonical_turn_transcript(
        new_messages_for_turn=candidate_messages,
    )
    if canonical_turn_transcript:
        transcript_tool_call_ids = _extract_transcript_tool_call_ids(
            canonical_turn_transcript
        )
        transcript_tool_result_ids = _extract_transcript_tool_result_ids(
            canonical_turn_transcript
        )
        missing_tool_result_ids = transcript_tool_call_ids - transcript_tool_result_ids
        orphan_tool_result_ids = transcript_tool_result_ids - transcript_tool_call_ids
        if (
            source_tool_call_ids
            and not transcript_tool_call_ids
            and not transcript_tool_result_ids
        ):
            logger.warning(
                "[LLMExecutionPipelineService] Repairing pre-compaction assistant tool activity "
                "that source projection reduced to text-only: tool_call_ids=%s",
                sorted(source_tool_call_ids),
            )
            return _build_unresolved_pre_compaction_tool_transcript(
                turn_message,
                source_tool_call_ids,
                reason="pre_compaction_unresolved_source_tool_turn",
            )
        if source_tool_call_ids - transcript_tool_call_ids:
            # The canonicalizer may filter a call whose result is absent. A
            # shorter closed subset cannot prove coverage of the summarized batch.
            raise ValueError("Pre-compaction canonical projection lost source tool call identity")
        repaired_source_transcript = repair_canonical_tool_turn_transcript(
            canonical_turn_transcript,
            reason="pre_compaction_unresolved_source_tool_turn",
        )
        if repaired_source_transcript != canonical_turn_transcript:
            logger.warning(
                "[LLMExecutionPipelineService] Repairing incomplete pre-compaction source tool "
                "closure: missing=%s orphan=%s",
                sorted(missing_tool_result_ids),
                sorted(orphan_tool_result_ids),
            )
            return repaired_source_transcript
        return copy.deepcopy(canonical_turn_transcript)

    logger.warning(
        "[LLMExecutionPipelineService] Repairing pre-compaction assistant tool activity without "
        "canonical_turn_transcript: tool_call_ids=%s",
        sorted(source_tool_call_ids),
    )
    return _build_unresolved_pre_compaction_tool_transcript(
        turn_message,
        source_tool_call_ids,
        reason="pre_compaction_unresolved_source_tool_turn",
    )


def split_projection_endpoints(source: Sequence[Message], candidates: list[Message]) -> set[int]:
    """Return object ids of candidate endpoints absorbed by a later live call.

    Use the original source, not just the eviction/capacity window. A closed tool
    batch can leave a plain assistant row *after* its last interleaved result.
    Only the producer can say which of those rows a later call actually absorbs.
    """
    return absorbed_projection_endpoints(
        source, candidates, derive_transcript=_derive_canonical_turn_transcript_for_compaction_persistence,
    )


def _prepare_compaction_projection_batches(
    current_messages: list[Message],
    source_messages: list[Message],
) -> list[tuple[Message, list[ProjectionRow] | None, int]]:
    """Group connected response projections before any of their rows are written.

    The response buffer is reset at actor/owner admission. Source boundary groups
    additionally prevent callers with a wider buffer from merging across inputs.
    Unidentified projections stay separate when that boundary cannot be proven.
    """
    from kait_os_main.core.execution.response_processor import ResponseProcessor

    segment = 0
    after_projection_end = False
    has_journal_partial = False
    group_segments: dict[str, set[int]] = {}
    for message in source_messages:
        if not isinstance(message, Message) or ResponseProcessor._is_runtime_internal_message(message):
            continue
        if message.role == "assistant":
            # Leave the closed assistant's results in its segment, even when
            # a caller supplies a buffer containing both sides of a restart.
            if after_projection_end:
                segment += 1
            after_projection_end = ends_retained_projection(message)
        # In-flight text is journaled directly and is absent from the provider
        # response buffer. Keep the same grouping fence on both sides of it.
        if ResponseProcessor.is_journal_partial(message):
            has_journal_partial = True
            segment += 1
            continue
        if message.role == "user" and (
            ResponseProcessor._is_durable_owner_input_boundary_message(message)
            or ResponseProcessor._is_durable_actor_input_boundary_message(message)
        ):
            segment += 1
        metadata = message.metadata if isinstance(message.metadata, dict) else {}
        group = str(metadata.get("recursion_occurrence_group") or "").strip()
        if group:
            group_segments.setdefault(group, set()).add(segment)

    batches: list[tuple[Message, list[ProjectionRow] | None, int]] = []
    pending: list[tuple[Message, list[ProjectionRow] | None, int]] = []
    pending_segment: int | None = None

    def flush() -> None:
        if not pending:
            return
        rows = [row for _, transcript, _ in pending for row in (transcript or [])]
        grouped = ResponseProcessor.group_canonical_assistant_prefix_rows(rows)
        if grouped != rows or (has_journal_partial and len(pending) > 1 and all(t for _, t, _ in pending)):
            # Preserve a single projection per connected block. A journal partial
            # can split a long cumulative replay into two independent batches;
            # don't reproject the entire durable turn for every response.
            batches.append((pending[-1][0], grouped, len(pending)))
        else:
            batches.extend(pending)
        pending.clear()

    for message in current_messages:
        if not isinstance(message, Message):
            continue
        if message.role == "user" and (
            ResponseProcessor._is_durable_owner_input_boundary_message(message)
            or ResponseProcessor._is_durable_actor_input_boundary_message(message)
        ):
            flush()
            pending_segment = None
        if message.role != "assistant":
            continue
        transcript = _derive_canonical_turn_transcript_for_compaction_persistence(
            message, source_messages=source_messages,
        )
        groups = {
            str(row.get("metadata", {}).get("recursion_occurrence_group") or "").strip()
            for row in (transcript or []) if isinstance(row.get("metadata"), dict)
        } - {""}
        segments = set().union(*(group_segments.get(group, set()) for group in groups))
        proven_segment = 0 if not segment else None
        if segment and groups and len(segments) == 1 and all(
            group_segments.get(group) == segments for group in groups
        ):
            proven_segment = next(iter(segments))
        if proven_segment is None or proven_segment != pending_segment:
            flush()
        pending_segment = proven_segment
        pending.append((message, transcript, 1))
        if proven_segment is None:
            flush()
    flush()
    return batches


async def _persist_current_turn_messages_before_compaction(
    *,
    db_session: object,
    session_uuid: object,
    ai_instance_uuid: object,
    user_uuid: object,
    current_turn_messages: list[Message] | None,
    current_turn_source_messages: list[Message] | None = None,
    execution_id: object | None = None,
    turn_id: object | None = None,
    projection_coverage_receipts: list[dict[str, object]] | None = None,
) -> int:
    if (
        db_session is None
        or session_uuid is None
        or ai_instance_uuid is None
        or user_uuid is None
        or not isinstance(current_turn_messages, list)
        or not current_turn_messages
    ):
        return 0

    from kait_os_main.core.common.repositories import MessageRepository

    repo = MessageRepository(db_session)

    def _normalize_trace_value(value: object) -> str | None:
        if value in (None, ""):
            return None
        normalized = str(value).strip()
        return normalized or None

    normalized_execution_id = _normalize_trace_value(execution_id)
    normalized_turn_id = _normalize_trace_value(turn_id)
    structured_traces: set[tuple[str, str]] = set()

    def _message_has_structured_occurrence(message: Message) -> bool:
        message_metadata = getattr(message, "metadata", None)
        if not isinstance(message_metadata, dict):
            return False
        occurrence_group = _normalize_trace_value(
            message_metadata.get("recursion_occurrence_group")
        )
        if occurrence_group and message_metadata.get("recursion_occurrence_index") == 0:
            return True
        canonical_transcript = message_metadata.get("canonical_turn_transcript")
        if not isinstance(canonical_transcript, list):
            return False
        for transcript_row in canonical_transcript:
            if not isinstance(transcript_row, dict):
                continue
            row_metadata = transcript_row.get("metadata")
            if not isinstance(row_metadata, dict):
                continue
            if (
                _normalize_trace_value(row_metadata.get("recursion_occurrence_group"))
                and row_metadata.get("recursion_occurrence_index") == 0
            ):
                return True
        return False

    trace_sources = list(current_turn_messages)
    if isinstance(current_turn_source_messages, list):
        trace_sources.extend(current_turn_source_messages)
    has_structured_occurrence = any(
        isinstance(message, Message)
        and str(getattr(message, "role", "") or "").strip().lower() == "assistant"
        and _message_has_structured_occurrence(message)
        for message in trace_sources
    )
    for trace_message in trace_sources:
        if not isinstance(trace_message, Message):
            continue
        if str(getattr(trace_message, "role", "") or "").strip().lower() != "assistant":
            continue
        trace_metadata = getattr(trace_message, "metadata", None)
        if not isinstance(trace_metadata, dict):
            continue
        occurrence_group = _normalize_trace_value(
            trace_metadata.get("recursion_occurrence_group")
        )
        occurrence_index = trace_metadata.get("recursion_occurrence_index")
        if not occurrence_group or occurrence_index != 0:
            continue

        metadata_execution_id = _normalize_trace_value(trace_metadata.get("execution_id"))
        metadata_turn_id = _normalize_trace_value(trace_metadata.get("turn_id"))
        if metadata_execution_id and metadata_turn_id:
            structured_traces.add((metadata_execution_id, metadata_turn_id))

    if not (normalized_execution_id and normalized_turn_id) and structured_traces:
        compatible_traces = {
            (trace_execution_id, trace_turn_id)
            for trace_execution_id, trace_turn_id in structured_traces
            if (
                normalized_execution_id is None
                or trace_execution_id == normalized_execution_id
            )
            and (normalized_turn_id is None or trace_turn_id == normalized_turn_id)
        }
        if len(compatible_traces) == 1:
            recovered_execution_id, recovered_turn_id = next(iter(compatible_traces))
            normalized_execution_id = normalized_execution_id or recovered_execution_id
            normalized_turn_id = normalized_turn_id or recovered_turn_id
        elif len(compatible_traces) > 1:
            raise ValueError(
                "Ambiguous structured assistant trace before compaction persistence"
            )
        else:
            raise ValueError(
                "Incompatible structured assistant trace before compaction persistence"
            )

    anchor_message_id = None
    if normalized_execution_id and normalized_turn_id and not has_structured_occurrence:
        latest_boundary_found = False
        boundary_resolver = getattr(
            repo,
            "resolve_latest_assistant_message_id_after_trace_user_boundary",
            None,
        )
        if callable(boundary_resolver):
            anchor_message_id, latest_boundary_found = await boundary_resolver(
                session_id=session_uuid,
                execution_id=normalized_execution_id,
                turn_id=normalized_turn_id,
            )
        if not latest_boundary_found:
            anchor_message_id = await repo.resolve_first_assistant_message_id_by_trace(
                session_id=session_uuid,
                execution_id=normalized_execution_id,
                turn_id=normalized_turn_id,
            )

    persisted_count = 0
    with execution_trace_span(
        "compaction.current_turn_persistence",
        compaction_session_id=str(session_uuid),
        compaction_ai_instance_id=str(ai_instance_uuid),
        compaction_execution_id=normalized_execution_id,
        compaction_turn_id=normalized_turn_id,
        current_turn_message_count=len(current_turn_messages),
    ) as persistence_span:
        batches = _prepare_compaction_projection_batches(
            list(current_turn_messages), current_turn_source_messages or current_turn_messages,
        )
        for turn_message, canonical_turn_transcript, response_count in batches:
            raw_metadata = getattr(turn_message, "metadata", None)
            metadata = (
                {key: clone_json_value(value) for key, value in raw_metadata.items()}
                if isinstance(raw_metadata, dict)
                else {}
            )
            if normalized_execution_id:
                metadata["execution_id"] = normalized_execution_id
                metadata["trace_key"] = f"execution_id:{normalized_execution_id}"
                metadata["trace_key_source"] = "execution_id"
            if normalized_turn_id:
                metadata["turn_id"] = normalized_turn_id
            if isinstance(canonical_turn_transcript, list) and (
                normalized_execution_id or normalized_turn_id
            ):
                for transcript_row in canonical_turn_transcript:
                    if not isinstance(transcript_row, dict):
                        continue
                    raw_row_metadata = transcript_row.get("metadata")
                    row_metadata = (
                        copy.deepcopy(raw_row_metadata)
                        if isinstance(raw_row_metadata, dict)
                        else {}
                    )
                    if normalized_execution_id:
                        row_metadata["execution_id"] = normalized_execution_id
                        row_metadata["trace_key"] = f"execution_id:{normalized_execution_id}"
                        row_metadata["trace_key_source"] = "execution_id"
                    if normalized_turn_id:
                        row_metadata["turn_id"] = normalized_turn_id
                    transcript_row["metadata"] = row_metadata

            saved_message_id = await repo.upsert_assistant_message(
                session_id=session_uuid,
                user_id=user_uuid,
                ai_instance_id=ai_instance_uuid,
                message_id=anchor_message_id,
                content=copy.deepcopy(getattr(turn_message, "content", None)),
                tool_calls=None,
                ai_metadata=metadata,
                canonical_turn_transcript=canonical_turn_transcript,
                processing_time_ms=None,
                ledger_owner_path="execution_pipeline.compaction_boundary",
                projection_coverage_receipts=projection_coverage_receipts,
                refresh_session_turn_search_projection=False,
            )
            if anchor_message_id is None:
                anchor_message_id = saved_message_id
            persisted_count += response_count

        persistence_span.add_fields(persisted_message_count=persisted_count)
    if persisted_count > 0:
        current_turn_messages.clear()
        logger.info(
            "[LLMExecutionPipelineService] Persisted %s current-turn assistant message(s) before compaction boundary.",
            persisted_count,
        )

    return persisted_count


def _derive_orderless_compaction_source_identity(
    *,
    provisional_cutoff: int,
    summarized_source_messages: list[Message] | tuple[Message, ...] | None,
) -> tuple[int, list[ProjectionRow], bool]:
    return derive_orderless_compaction_source_identity(
        provisional_cutoff=provisional_cutoff,
        summarized_source_messages=summarized_source_messages,
        derive_transcript=_derive_canonical_turn_transcript_for_compaction_persistence,
    )


async def _load_prior_verified_compaction_projection_receipts(
    *,
    db_session: object,
    execution_id: object,
    turn_id: object | None,
    provisional_cutoff: int,
    summarized_source_messages: list[Message] | tuple[Message, ...] | None,
) -> list[ProjectionReceipt]:
    _, expected_rows, _ = _derive_orderless_compaction_source_identity(
        provisional_cutoff=provisional_cutoff,
        summarized_source_messages=summarized_source_messages,
    )
    return await load_prior_verified_compaction_projection_receipts(
        db_session=cast(AsyncSession | None, db_session),
        execution_id=execution_id,
        turn_id=turn_id,
        expected_transcript_rows=expected_rows,
    )


def _resolve_verified_compaction_cutoff(
    *,
    provisional_cutoff: int,
    summarized_source_messages: list[Message] | tuple[Message, ...] | None,
    projection_coverage_receipts: list[ProjectionReceipt],
) -> int:
    try:
        last_explicit_order, expected_rows, has_orderless_tail = (
            _derive_orderless_compaction_source_identity(
                provisional_cutoff=provisional_cutoff,
                summarized_source_messages=summarized_source_messages,
            )
        )
        return resolve_verified_compaction_cutoff(
            provisional_cutoff=provisional_cutoff,
            last_explicit_order=last_explicit_order,
            expected_transcript_rows=expected_rows,
            has_orderless_tail=has_orderless_tail,
            projection_coverage_receipts=projection_coverage_receipts,
        )
    except ValueError as error:
        # Counts only: frozen source bodies and tool arguments must not enter logs.
        assistants = [
            message for message in (summarized_source_messages or ())
            if isinstance(message, Message) and message.role == "assistant"
        ]
        content_only_count = sum(
            bool(_extract_source_tool_call_ids(message)) and not bool(message.tool_calls)
            for message in assistants
        )
        error.add_note(
            "compaction_source_carriers: "
            f"assistant_source_count={len(assistants)} "
            f"content_only_tool_source_count={content_only_count}"
        )
        raise
