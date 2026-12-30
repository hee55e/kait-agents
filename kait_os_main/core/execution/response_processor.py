# 파일명: core/execution/response_processor.py
# AI 응답 처리 및 결합 모듈

import json
import logging
import re
from typing import Any, Dict, List, NamedTuple, Optional, Set, Tuple

from kait_os_main.core.common.cognitive_segment import (
    COGNITIVE_SEGMENTS_KEY,
    COGNITIVE_SEGMENTS_LOG_KEY,
    materialize_cognitive_segments_from_metadata,
    materialize_stream_text_from_cognitive_segments,
    with_materialized_cognitive_segments,
)
from kait_os_main.core.common.content import (
    UniversalContent,
    extract_text,
    is_multimodal,
    to_content_parts,
)
from kait_os_main.core.common.enums import ContentPartType
from kait_os_main.core.common.message_actor import (
    is_durable_actor_input_boundary_metadata,
    is_durable_owner_input_boundary_metadata,
    is_non_final_actor_boundary_metadata,
)
from kait_os_main.core.common.metadata_persistence import (
    canonicalize_message_metadata_contract,
    dedupe_transcript_authoritative_metadata,
)
from kait_os_main.core.common.session_compaction_runtime import ends_retained_projection
from kait_os_main.core.common.token_usage import (
    USAGE_REPORTING_KEY,
    merge_token_usage_payload,
    merge_usage_totals,
)
from kait_os_main.core.common.tool_activity import extract_tool_segments_from_cognitive, get_tool_result

from kait_os_main.core.common.tool_content_authority import project_internal_tool_metadata
from kait_os_main.core.common.tool_turn_repair import (
    normalize_tool_turn_id,
    repair_canonical_tool_turn_transcript,
    tool_call_semantic_signature,
)
from kait_os_main.core.runtime.service_ports import (
    build_canonical_turn_transcript as build_runtime_canonical_turn_transcript,
    normalize_canonical_turn_transcript,
    resolve_terminal_final_response_from_canonical_turn_transcript,
)
from kait_os_main.utils.json_utils import clone_json_value

logger = logging.getLogger(__name__)


class CanonicalTurnProjection(NamedTuple):
    transcript: List[Dict[str, Any]]
    source_count: int
    assistant_metadata: Optional[Dict[str, Any]]


class ResponseProcessor:
    """
    AI 응답 처리, 중복 제거, 도구 결과 통합
    """

    @staticmethod
    def _normalize_segment_for_compare(value: Any) -> Any:
        """Normalize segment payload for stable comparison."""

        volatile_keys = {
            "timestamp",
            "sequence",
            "start_time",
            "startTime",
            "end_time",
            "endTime",
            "elapsed_ms",
            "duration_ms",
            "segment_id",
            "segmentId",
            "seq",
        }

        if isinstance(value, dict):
            normalized: Dict[str, Any] = {}
            for key, item in value.items():
                key_str = str(key)
                if key_str in volatile_keys:
                    continue
                normalized[key_str] = ResponseProcessor._normalize_segment_for_compare(item)
            return normalized
        if isinstance(value, list):
            return [ResponseProcessor._normalize_segment_for_compare(item) for item in value]
        if isinstance(value, tuple):
            return [ResponseProcessor._normalize_segment_for_compare(item) for item in value]
        return value

    @staticmethod
    def _is_prefix_sequence(prefix: List[Any], full: List[Any]) -> bool:
        if len(prefix) > len(full):
            return False
        return all(prefix[idx] == full[idx] for idx in range(len(prefix)))

    @staticmethod
    def _merge_cognitive_segments(existing: List[Any], incoming: List[Any]) -> List[Any]:
        """
        Merge cognitiveSegments without triangular duplication.

        Recursion iterations emit cumulative snapshots:
          [A], [A,B], [A,B,C]
        Existing logic concatenating snapshots creates:
          [A, A,B, A,B,C]
        We treat prefix-expansion snapshots as replacement of the latest state.
        """
        existing_norm = ResponseProcessor._normalize_segment_for_compare(existing)
        incoming_norm = ResponseProcessor._normalize_segment_for_compare(incoming)

        if ResponseProcessor._is_prefix_sequence(existing_norm, incoming_norm):
            logger.debug(
                "[ResponseProcessor] cognitiveSegments snapshot replace (prefix): %s -> %s",
                len(existing),
                len(incoming),
            )
            return clone_json_value(incoming)
        if ResponseProcessor._is_prefix_sequence(incoming_norm, existing_norm):
            logger.debug(
                "[ResponseProcessor] cognitiveSegments keep existing snapshot: %s >= %s",
                len(existing),
                len(incoming),
            )
            return clone_json_value(existing)

        existing_text_len = len(materialize_stream_text_from_cognitive_segments(existing).strip())
        incoming_text_len = len(materialize_stream_text_from_cognitive_segments(incoming).strip())
        if incoming_text_len > existing_text_len:
            logger.debug(
                "[ResponseProcessor] cognitiveSegments choose incoming (richer text): %s -> %s",
                existing_text_len,
                incoming_text_len,
            )
            return clone_json_value(incoming)
        if incoming_text_len < existing_text_len:
            logger.debug(
                "[ResponseProcessor] cognitiveSegments keep existing (richer text): %s >= %s",
                existing_text_len,
                incoming_text_len,
            )
            return clone_json_value(existing)

        if existing_norm == incoming_norm:
            return clone_json_value(existing)

        if len(incoming) >= len(existing):
            return clone_json_value(incoming)
        return clone_json_value(existing)

    @staticmethod
    def _merge_metadata(
        base: Optional[Dict[str, Any]], incoming: Optional[Dict[str, Any]]
    ) -> Optional[Dict[str, Any]]:
        """Safely merge metadata dictionaries, concatenating cognitive segments."""

        if not incoming:
            return clone_json_value(base) if base is not None else None

        if base is None:
            return clone_json_value(incoming)

        if not isinstance(base, dict) or not isinstance(incoming, dict):
            return clone_json_value(incoming)

        merged = clone_json_value(base)
        return ResponseProcessor._merge_metadata_inplace(merged, incoming)

    @staticmethod
    def _merge_metadata_inplace(
        merged: Dict[str, Any], incoming: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Merge ``incoming`` into an already private ``merged`` accumulator.

        Same result as ``_merge_metadata``; the caller owns ``merged``, so the
        accumulator is extended in place instead of being re-cloned for every
        turn message. Re-cloning the whole accumulated metadata per message made
        a long recursion turn quadratic in metadata bytes (measured 7.3s at 261
        messages with a 2.4MB accumulator, on the event loop).
        """

        had_base_usage_key = any(k in merged for k in ("usage", "token_usage", USAGE_REPORTING_KEY))
        for key, value in incoming.items():
            if value is None:
                continue

            if key == COGNITIVE_SEGMENTS_KEY and isinstance(value, list):
                existing_segments = materialize_cognitive_segments_from_metadata(merged)
                merged_segments = ResponseProcessor._merge_cognitive_segments(existing_segments, value)
                merged = with_materialized_cognitive_segments(
                    merged,
                    fallback_segments=merged_segments,
                    copy_metadata=False,
                )
                continue

            if key == COGNITIVE_SEGMENTS_LOG_KEY and isinstance(value, list):
                merged = with_materialized_cognitive_segments(
                    merged,
                    log_entries=value,
                    fallback_segments=materialize_cognitive_segments_from_metadata(merged),
                    copy_metadata=False,
                )
                continue

            if key == "token_usage" and isinstance(value, dict):
                merged[key] = merge_token_usage_payload(merged.get(key), value)
                continue

            if key == "usage" and isinstance(value, dict):
                merged[key] = merge_usage_totals(merged.get(key), value)
                continue

            existing_value = merged.get(key)
            if isinstance(existing_value, dict) and isinstance(value, dict):
                merged[key] = ResponseProcessor._merge_metadata_inplace(existing_value, value)
            else:
                merged[key] = clone_json_value(value)

        # Do not mistake unrelated metadata fragments for a usage rollup.
        if had_base_usage_key and any(k in incoming for k in ("usage", "token_usage", USAGE_REPORTING_KEY)):
            merged.pop(USAGE_REPORTING_KEY, None)

        return merged

    @staticmethod
    def _normalize_canonical_transcript_role(value: Any) -> str:
        return str(value or "").strip().lower()

    @staticmethod
    def _is_runtime_internal_message(message: Any) -> bool:
        metadata = getattr(message, "metadata", None)
        if not isinstance(metadata, dict):
            return False
        return bool(
            metadata.get("kait_runtime_internal")
            or metadata.get("exclude_from_final_context")
            or metadata.get("exclude_from_canonical_turn_transcript")
        )

    @staticmethod
    def _is_non_final_actor_boundary_message(message: Any) -> bool:
        """Runtime actor/recovery user-role inputs do not reset final boundaries."""

        metadata = getattr(message, "metadata", None)
        return is_non_final_actor_boundary_metadata(metadata if isinstance(metadata, dict) else None)

    @staticmethod
    def _is_durable_owner_input_boundary_message(message: Any) -> bool:
        """Only durable human ingress can slice a completed assistant turn."""

        metadata = getattr(message, "metadata", None)
        return is_durable_owner_input_boundary_metadata(metadata if isinstance(metadata, dict) else None)

    @staticmethod
    def _is_durable_actor_input_boundary_message(message: Any) -> bool:
        """Trusted actor ingress can slice assistant projection without ending the owner turn."""

        metadata = getattr(message, "metadata", None)
        return is_durable_actor_input_boundary_metadata(metadata if isinstance(metadata, dict) else None)

    @staticmethod
    def _is_worker_fact_model_context_recovery_message(message: Any) -> bool:
        """Model-context worker_fact recovery is not a durable owner-user turn boundary."""

        metadata = getattr(message, "metadata", None)
        if not isinstance(metadata, dict):
            return False
        if metadata.get("source") != "execution_event_journal.worker_fact":
            return False
        if metadata.get("projection_kind") != "worker_fact_model_context_recovery":
            return False
        return bool(
            metadata.get("is_meta")
            or metadata.get("visibility") == "model_context"
            or metadata.get("user_visible_projection") is False
        )

    @staticmethod
    def _is_skill_input_injection_model_context_message(message: Any) -> bool:
        """Inline Skill input injection is model-context control, not a new owner turn.

        ``invoke_skill`` closes its tool call with an ACK and then injects the
        expanded Skill body as a synthetic user/meta message for the next
        recursion step.  Treating that meta message as a durable user boundary
        makes final answer persistence slice away the already-completed
        assistant/tool rows (including the ``invoke_skill`` call/result and any
        pre-skill tools).  Only explicit owner/user steering should reset the
        canonical turn boundary.
        """

        metadata = getattr(message, "metadata", None)
        if not isinstance(metadata, dict):
            return False

        has_skill_marker = bool(
            isinstance(metadata.get("skill_invocation"), dict)
            or metadata.get("input_injection_owner") == "skill"
            or metadata.get("canonical_turn_transcript_hint") == "skill_input_injection"
        )
        if not has_skill_marker:
            return False

        return bool(
            metadata.get("is_meta")
            or metadata.get("visibility") == "model_context"
            or metadata.get("user_visible_projection") is False
        )

    @staticmethod
    def _build_tool_call_from_tool_use_part(part: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        tool_call_id = str(part.get("id") or "").strip()
        tool_name = str(part.get("name") or "").strip()
        if not tool_call_id or not tool_name:
            return None
        tool_input = part.get("input")
        if not isinstance(tool_input, dict):
            tool_input = {}
        call = {
            "id": tool_call_id,
            "type": "function",
            "function": {
                "name": tool_name,
                "arguments": json.dumps(tool_input, ensure_ascii=False, sort_keys=True),
            },
        }
        caller = part.get("caller")
        if isinstance(caller, (dict, str)) and caller:
            call["caller"] = clone_json_value(caller)
        return call

    @classmethod
    def _extract_tool_calls_from_content(cls, content: Any) -> List[Dict[str, Any]]:
        tool_calls: List[Dict[str, Any]] = []
        for part in to_content_parts(content):
            if not isinstance(part, dict):
                continue
            if cls._normalize_canonical_transcript_role(part.get("type")) != "tool_use":
                continue
            tool_call = cls._build_tool_call_from_tool_use_part(part)
            if tool_call is not None:
                tool_calls.append(tool_call)
        return tool_calls

    @classmethod
    def _filter_tool_use_parts_to_explicit_rows(
        cls,
        content_parts: List[Dict[str, Any]],
        explicit_tool_call_ids: Set[str] | None,
    ) -> List[Dict[str, Any]]:
        if explicit_tool_call_ids is None:
            return clone_json_value(content_parts)

        filtered_parts: List[Dict[str, Any]] = []
        for part in content_parts:
            if not isinstance(part, dict):
                continue
            if cls._normalize_canonical_transcript_role(part.get("type")) != "tool_use":
                filtered_parts.append(clone_json_value(part))
                continue
            tool_call_id = normalize_tool_turn_id(
                part.get("id") or part.get("tool_use_id") or part.get("tool_call_id")
            )
            if tool_call_id and tool_call_id in explicit_tool_call_ids:
                filtered_parts.append(clone_json_value(part))
        return filtered_parts

    @staticmethod
    def _has_resolved_tool_activity_segments(metadata: Any) -> bool:
        if not isinstance(metadata, dict):
            return False
        return bool(extract_tool_segments_from_cognitive(materialize_cognitive_segments_from_metadata(metadata)))

    @classmethod
    def _slice_turn_messages_after_latest_durable_boundary(
        cls,
        new_messages_for_turn: Optional[List[Any]],
    ) -> List[Tuple[int, Any]]:
        if not isinstance(new_messages_for_turn, list):
            return []

        visible_messages = []
        for index, message in enumerate(new_messages_for_turn):
            if cls._is_runtime_internal_message(message):
                continue
            role = cls._normalize_canonical_transcript_role(getattr(message, "role", None))
            if role == "user" and (
                cls._is_durable_owner_input_boundary_message(message)
                or cls._is_durable_actor_input_boundary_message(message)
            ):
                visible_messages.clear()
            else:
                visible_messages.append((index, message))
        return visible_messages

    @classmethod
    def is_journal_partial(cls, message: Any) -> bool:
        """A steering partial is a separate projection, not the next call's prefix."""
        metadata = getattr(message, "metadata", None)
        return bool(
            getattr(message, "role", None) == "assistant"
            and isinstance(metadata, dict)
            and metadata.get("synthetic_interrupted_source") == "partial_content"
            and metadata.get("interrupt_reason") == "input_injection"
            and metadata.get("synthetic_interrupted") is True
            and not getattr(message, "tool_calls", None)
            and not cls._extract_tool_calls_from_content(getattr(message, "content", None))
        )

    @classmethod
    def group_canonical_assistant_prefix_rows(
        cls,
        transcript: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """Preserve plain assistant prefixes under the next call's canonical owner.

        Callers must supply one input-bounded transcript. Compaction identity
        derivation uses this same grouping as the turn projection producer.
        """
        grouped_transcript: List[Dict[str, Any]] = []
        for item in transcript:
            normalized_item = clone_json_value(item)
            is_function_call_assistant = bool(
                cls._normalize_canonical_transcript_role(normalized_item.get("role")) == "assistant"
                and (
                    normalized_item.get("tool_calls")
                    or cls._extract_tool_calls_from_content(normalized_item.get("content"))
                )
            )
            if not is_function_call_assistant:
                grouped_transcript.append(normalized_item)
                continue

            current_name = str(normalized_item.get("name") or "").strip()
            inherited_name = current_name
            merge_start = len(grouped_transcript)
            while merge_start > 0:
                previous = grouped_transcript[merge_start - 1]
                previous_is_plain_assistant = bool(
                    isinstance(previous, dict)
                    and cls._normalize_canonical_transcript_role(previous.get("role")) == "assistant"
                    and not (previous.get("metadata") or {}).get("journal_partial")
                    and not previous.get("tool_calls")
                    and not cls._extract_tool_calls_from_content(previous.get("content"))
                )
                if not previous_is_plain_assistant:
                    break
                previous_name = str(previous.get("name") or "").strip()
                if inherited_name and previous_name and inherited_name != previous_name:
                    break
                if not inherited_name and previous_name:
                    inherited_name = previous_name
                merge_start -= 1

            if merge_start == len(grouped_transcript):
                grouped_transcript.append(normalized_item)
                continue

            prefix_rows = grouped_transcript[merge_start:]
            merged_item = normalized_item
            merged_content: List[Dict[str, Any]] = []
            merged_metadata: Dict[str, Any] = {}
            for prefix_row in prefix_rows:
                merged_content.extend(clone_json_value(prefix_row.get("content") or []))
                prefix_metadata = prefix_row.get("metadata")
                if isinstance(prefix_metadata, dict):
                    merged_metadata.update(clone_json_value(prefix_metadata))
            merged_content.extend(clone_json_value(normalized_item.get("content") or []))
            merged_item["content"] = merged_content
            if inherited_name and not current_name:
                merged_item["name"] = inherited_name
            current_metadata = normalized_item.get("metadata")
            if isinstance(current_metadata, dict):
                merged_metadata.update(clone_json_value(current_metadata))
            if merged_metadata:
                merged_item["metadata"] = merged_metadata
            del grouped_transcript[merge_start:]
            grouped_transcript.append(merged_item)
        return grouped_transcript

    @classmethod
    def build_canonical_turn_projection(
        cls,
        *,
        new_messages_for_turn: Optional[List[Any]],
    ) -> CanonicalTurnProjection:
        """Carry local row origins through expansion, prefix folding and replay suppression.

        Only the retained sources own progress. The transient top-level index never
        enters message metadata, a public transcript, its fingerprint or the journal.
        """
        candidate_messages = cls._slice_turn_messages_after_latest_durable_boundary(new_messages_for_turn)
        if not candidate_messages:
            return CanonicalTurnProjection([], 0, None)
        source_key = "_canonical_source_index"

        def _synthesize_from_message_metadata(message: Any) -> List[Dict[str, Any]]:
            metadata = getattr(message, "metadata", None)
            message_content = getattr(message, "content", None)
            if not extract_text(message_content).strip() and not cls._has_resolved_tool_activity_segments(metadata):
                return []
            return build_runtime_canonical_turn_transcript(
                assistant_output=message_content,
                cognitive_segments=materialize_cognitive_segments_from_metadata(metadata),
                existing_canonical_turn_transcript=None,
            )

        def _build_tool_use_parts_from_tool_calls(tool_calls: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
            tool_use_parts: List[Dict[str, Any]] = []
            for tool_call in tool_calls:
                if not isinstance(tool_call, dict):
                    continue
                tool_call_id = str(tool_call.get("id") or "").strip()
                function_payload = tool_call.get("function") if isinstance(tool_call.get("function"), dict) else {}
                tool_name = str(function_payload.get("name") or tool_call.get("name") or "").strip()
                if not tool_call_id or not tool_name:
                    continue
                raw_arguments = function_payload.get("arguments")
                if raw_arguments is None:
                    raw_arguments = tool_call.get("args")
                if raw_arguments is None:
                    raw_arguments = tool_call.get("input")
                tool_input: Dict[str, Any] = {}
                if isinstance(raw_arguments, str):
                    try:
                        parsed_arguments = json.loads(raw_arguments)
                    except (TypeError, ValueError):
                        parsed_arguments = None
                    if isinstance(parsed_arguments, dict):
                        tool_input = parsed_arguments
                elif isinstance(raw_arguments, dict):
                    tool_input = clone_json_value(raw_arguments)
                tool_use_parts.append(
                    {
                        "type": "tool_use",
                        "id": tool_call_id,
                        "name": tool_name,
                        "input": tool_input,
                    }
                )
            return tool_use_parts

        def _build_assistant_entry(
            message: Any,
            content_parts: List[Dict[str, Any]],
            explicit_tool_call_ids: Set[str] | None = None,
        ) -> Optional[Dict[str, Any]]:
            if not isinstance(content_parts, list):
                return None
            content_parts = cls._filter_tool_use_parts_to_explicit_rows(
                content_parts,
                explicit_tool_call_ids,
            )
            if not content_parts:
                return None
            entry: Dict[str, Any] = {
                "role": "assistant",
                source_key: source_index,
                "content": clone_json_value(content_parts),
            }
            name = getattr(message, "name", None)
            if isinstance(name, str) and name.strip():
                entry["name"] = name
            tool_calls = cls._extract_tool_calls_from_content(content_parts)
            if explicit_tool_call_ids is not None:
                tool_calls = [
                    tool_call
                    for tool_call in tool_calls
                    if normalize_tool_turn_id(tool_call.get("id") or tool_call.get("tool_call_id"))
                    in explicit_tool_call_ids
                ]
            # Keep canonical function.arguments normalized for other consumers.
            # Only a unique, semantically identical provider call can attest its
            # original spelling or program link. Never copy execution-only keys.
            source_calls = getattr(message, "tool_calls", None)
            if tool_calls and isinstance(source_calls, list):
                for call in tool_calls:
                    matches = [c for c in source_calls if isinstance(c, dict) and c.get("id") == call["id"]]
                    if len(matches) != 1:
                        continue
                    source = matches[0]
                    function = source.get("function")
                    raw = function.get("arguments") if isinstance(function, dict) else source.get("args")
                    caller = source.get("caller")
                    if not isinstance(raw, str) and not caller:
                        continue
                    if tool_call_semantic_signature(source) != tool_call_semantic_signature(call):
                        continue
                    if isinstance(caller, (dict, str)) and caller:
                        call["caller"] = clone_json_value(caller)
                    if isinstance(raw, str) and raw != call["function"]["arguments"]:
                        call["replay_arguments"] = raw
            entry["tool_calls"] = clone_json_value(tool_calls) if tool_calls else None
            metadata = getattr(message, "metadata", None)
            if isinstance(metadata, dict):
                occurrence_metadata = {
                    key: clone_json_value(metadata.get(key))
                    for key in (
                        "recursion_occurrence_group",
                        "recursion_occurrence_index",
                    )
                    if metadata.get(key) is not None
                }
                if occurrence_metadata:
                    entry["metadata"] = occurrence_metadata
            return entry

        def _build_tool_entry(index: int, message: Any) -> Optional[Dict[str, Any]]:
            tool_call_id = str(getattr(message, "tool_call_id", None) or "").strip()
            if not tool_call_id:
                return None
            entry: Dict[str, Any] = {
                "role": "tool",
                source_key: index,
                "content": clone_json_value(getattr(message, "content", None)),
                "tool_call_id": tool_call_id,
            }
            name = getattr(message, "name", None)
            if isinstance(name, str) and name.strip():
                entry["name"] = name
            metadata = getattr(message, "metadata", None)
            if isinstance(metadata, dict):
                tool_metadata = {
                    key: clone_json_value(metadata.get(key))
                    for key in (
                        "error",
                        "error_code",
                        "invalid_tool_arguments",
                        "is_error_fallback",
                        "recursion_occurrence_group",
                        "recursion_occurrence_index",
                    )
                    if metadata.get(key) is not None
                }

                internal_tool_metadata = project_internal_tool_metadata(metadata)
                if internal_tool_metadata:
                    tool_metadata.update(internal_tool_metadata)
                if tool_metadata:
                    entry["metadata"] = tool_metadata
            return entry

        def _index_explicit_tool_row_occurrences(
            explicit_tool_rows: List[Dict[str, Any]],
        ) -> Dict[str, List[int]]:
            indexes_by_id: Dict[str, List[int]] = {}
            for row_index, explicit_tool_row in enumerate(explicit_tool_rows):
                tool_call_id = normalize_tool_turn_id(explicit_tool_row.get("tool_call_id"))
                if tool_call_id:
                    indexes_by_id.setdefault(tool_call_id, []).append(row_index)
            return indexes_by_id

        def _validated_expanded_occurrence_group(
            message: Any,
            assistant_parts: List[Dict[str, Any]],
            explicit_tool_rows: List[Dict[str, Any]],
        ) -> str | None:
            message_metadata = getattr(message, "metadata", None)
            if not isinstance(message_metadata, dict):
                return None
            occurrence_group = message_metadata.get("recursion_occurrence_group")
            if not isinstance(occurrence_group, str) or not occurrence_group.strip():
                return None
            if type(message_metadata.get("recursion_occurrence_index")) is not int:
                return None
            if message_metadata["recursion_occurrence_index"] != 0:
                return None

            assistant_tool_call_ids = [
                normalize_tool_turn_id(
                    part.get("id") or part.get("tool_use_id") or part.get("tool_call_id")
                )
                for part in assistant_parts
                if isinstance(part, dict)
                and cls._normalize_canonical_transcript_role(part.get("type")) == "tool_use"
            ]
            explicit_tool_call_ids = [
                normalize_tool_turn_id(explicit_tool_row.get("tool_call_id"))
                for explicit_tool_row in explicit_tool_rows
            ]
            # Tool results may arrive in a different order than the calls were
            # issued (a fast permission error can land before a slower result).
            # The durable writer rebases occurrence indexes by message_order, so
            # the batch is still exact when the id multiset matches; the stamp
            # below then assigns canonical chunk order instead of arrival order.
            if (
                not assistant_tool_call_ids
                or any(not tool_call_id for tool_call_id in assistant_tool_call_ids)
                or len(set(assistant_tool_call_ids)) != len(assistant_tool_call_ids)
                or sorted(assistant_tool_call_ids) != sorted(explicit_tool_call_ids)
            ):
                return None

            expected_tool_indexes = list(range(1, len(explicit_tool_rows) + 1))
            observed_tool_indexes: List[int] = []
            normalized_group = occurrence_group.strip()
            for explicit_tool_row in explicit_tool_rows:
                tool_metadata = explicit_tool_row.get("metadata")
                if not isinstance(tool_metadata, dict):
                    return None
                if tool_metadata.get("recursion_occurrence_group") != normalized_group:
                    return None
                tool_index = tool_metadata.get("recursion_occurrence_index")
                if type(tool_index) is not int:
                    return None
                observed_tool_indexes.append(tool_index)
            if sorted(observed_tool_indexes) != expected_tool_indexes:
                return None
            return normalized_group

        def _stamp_expanded_occurrence_indexes(
            chunk: List[Dict[str, Any]],
            occurrence_group: str,
        ) -> None:
            for occurrence_index, row in enumerate(chunk):
                metadata = row.get("metadata")
                normalized_metadata = clone_json_value(metadata) if isinstance(metadata, dict) else {}
                normalized_metadata["recursion_occurrence_group"] = occurrence_group
                normalized_metadata["recursion_occurrence_index"] = occurrence_index
                row["metadata"] = normalized_metadata

        def _replace_synthesized_tool_rows(
            synthesized_transcript: List[Dict[str, Any]],
            explicit_tool_rows: List[Dict[str, Any]],
        ) -> List[Dict[str, Any]]:
            replaced: List[Dict[str, Any]] = []
            explicit_indexes_by_id = _index_explicit_tool_row_occurrences(explicit_tool_rows)
            consumed_counts: Dict[str, int] = {}
            consumed_row_indexes: Set[int] = set()
            for item in synthesized_transcript:
                if not isinstance(item, dict):
                    continue
                normalized_item = clone_json_value(item)
                if normalized_item.get("role") == "assistant":
                    name = getattr(message, "name", None)
                    if (
                        isinstance(name, str)
                        and name.strip()
                        and not str(normalized_item.get("name") or "").strip()
                    ):
                        normalized_item["name"] = name
                    replaced.append(normalized_item)
                    continue

                tool_call_id = normalize_tool_turn_id(normalized_item.get("tool_call_id"))
                occurrence_index = consumed_counts.get(tool_call_id, 0)
                matching_indexes = explicit_indexes_by_id.get(tool_call_id, [])
                if tool_call_id and occurrence_index < len(matching_indexes):
                    explicit_row_index = matching_indexes[occurrence_index]
                    replaced.append(clone_json_value(explicit_tool_rows[explicit_row_index]))
                    consumed_counts[tool_call_id] = occurrence_index + 1
                    consumed_row_indexes.add(explicit_row_index)
                    continue
                replaced.append(normalized_item)

            for row_index, explicit_tool_row in enumerate(explicit_tool_rows):
                if row_index not in consumed_row_indexes:
                    replaced.append(clone_json_value(explicit_tool_row))
            return replaced

        def _build_explicit_interleaved_chunk(
            message: Any,
            assistant_parts: List[Dict[str, Any]],
            explicit_tool_rows: List[Dict[str, Any]],
        ) -> List[Dict[str, Any]]:
            chunk: List[Dict[str, Any]] = []
            pending_parts: List[Dict[str, Any]] = []
            explicit_indexes_by_id = _index_explicit_tool_row_occurrences(explicit_tool_rows)
            explicit_tool_call_ids = set(explicit_indexes_by_id)
            consumed_counts: Dict[str, int] = {}
            consumed_row_indexes: Set[int] = set()

            for part in assistant_parts:
                if not isinstance(part, dict):
                    continue
                pending_parts.append(clone_json_value(part))
                if cls._normalize_canonical_transcript_role(part.get("type")) != "tool_use":
                    continue

                tool_call_id = normalize_tool_turn_id(
                    part.get("id") or part.get("tool_use_id") or part.get("tool_call_id")
                )
                occurrence_index = consumed_counts.get(tool_call_id, 0)
                matching_indexes = explicit_indexes_by_id.get(tool_call_id, [])
                if not tool_call_id or occurrence_index >= len(matching_indexes):
                    continue
                explicit_row_index = matching_indexes[occurrence_index]

                assistant_entry = _build_assistant_entry(message, pending_parts, explicit_tool_call_ids)
                if assistant_entry is not None:
                    chunk.append(assistant_entry)
                chunk.append(clone_json_value(explicit_tool_rows[explicit_row_index]))
                consumed_counts[tool_call_id] = occurrence_index + 1
                consumed_row_indexes.add(explicit_row_index)
                pending_parts = []

            if pending_parts:
                assistant_entry = _build_assistant_entry(message, pending_parts, explicit_tool_call_ids)
                if assistant_entry is not None:
                    chunk.append(assistant_entry)
            elif not chunk and assistant_parts:
                assistant_entry = _build_assistant_entry(message, assistant_parts, explicit_tool_call_ids)
                if assistant_entry is not None:
                    chunk.append(assistant_entry)

            for row_index, explicit_tool_row in enumerate(explicit_tool_rows):
                if row_index not in consumed_row_indexes:
                    chunk.append(clone_json_value(explicit_tool_row))

            occurrence_group = _validated_expanded_occurrence_group(
                message,
                assistant_parts,
                explicit_tool_rows,
            )
            if occurrence_group is not None:
                _stamp_expanded_occurrence_indexes(chunk, occurrence_group)
                # Canonical rows interleave each result with its call. Only the
                # original, complete message batch knows the actual result order.
                calls = getattr(message, "tool_calls", None)
                embedded = [p for p in assistant_parts if isinstance(p, dict) and p.get("type") == "tool_use"]
                ids = [part.get("id") for part in embedded]
                result_ids = [row["tool_call_id"] for row in explicit_tool_rows]
                if (
                    len(ids) > 1 and all(isinstance(v, str) and v.strip() for v in ids)
                    and len(ids) == len(result_ids) and set(ids) == set(result_ids)
                    and (not calls or [tool_call_semantic_signature(c) for c in calls]
                         == [tool_call_semantic_signature(p) for p in embedded])
                ):
                    chunk[0]["metadata"]["recursion_tool_batch"] = {"calls": ids, "results": result_ids}
            return chunk

        grouped: List[Dict[str, Any]] = []
        transcript: List[Dict[str, Any]] = []
        after_projection_end = False
        idx = 0
        while idx < len(candidate_messages):
            source_index, message = candidate_messages[idx]
            role = cls._normalize_canonical_transcript_role(getattr(message, "role", None))
            if role == "user" and cls._is_non_final_actor_boundary_message(message):
                idx += 1
                continue

            if role not in {"assistant", "tool"}:
                idx += 1
                continue

            if role == "tool":
                tool_entry = _build_tool_entry(source_index, message)
                if tool_entry is not None:
                    transcript.append(tool_entry)
                idx += 1
                continue

            # Only prefix folding is local to the producer range; repair and
            # replay suppression still see the complete turn, including results.
            if after_projection_end:
                grouped.extend(cls.group_canonical_assistant_prefix_rows(transcript))
                transcript = []
            after_projection_end = ends_retained_projection(message)

            # The injection coordinator journals this text independently before
            # the inline input. Retain its position even on cumulative replays.
            if cls.is_journal_partial(message):
                partial = _build_assistant_entry(message, to_content_parts(message.content))
                if partial is not None:
                    partial.setdefault("metadata", {})["journal_partial"] = True
                    transcript.append(partial)
                idx += 1
                continue

            explicit_tool_rows: List[Dict[str, Any]] = []
            next_idx = idx + 1
            while next_idx < len(candidate_messages):
                tool_index, tool_message = candidate_messages[next_idx]
                if cls._normalize_canonical_transcript_role(getattr(tool_message, "role", None)) != "tool":
                    break
                tool_entry = _build_tool_entry(tool_index, tool_message)
                if tool_entry is not None:
                    explicit_tool_rows.append(tool_entry)
                next_idx += 1
            explicit_tool_call_ids = {
                normalized_id
                for explicit_tool_row in explicit_tool_rows
                if (normalized_id := normalize_tool_turn_id(explicit_tool_row.get("tool_call_id")))
            }

            assistant_tool_calls = getattr(message, "tool_calls", None)
            if not isinstance(assistant_tool_calls, list) or not assistant_tool_calls:
                assistant_tool_calls = cls._extract_tool_calls_from_content(getattr(message, "content", None))
            assistant_content_parts = to_content_parts(getattr(message, "content", None))
            embedded_tool_calls = cls._extract_tool_calls_from_content(assistant_content_parts)

            if assistant_tool_calls and explicit_tool_rows:
                should_split_interleaved_turn = len(explicit_tool_rows) > 1 or len(embedded_tool_calls) > 1
                if should_split_interleaved_turn:
                    interleaved_parts = assistant_content_parts
                    if not any(
                        isinstance(part, dict)
                        and cls._normalize_canonical_transcript_role(part.get("type")) == "tool_use"
                        for part in interleaved_parts
                    ):
                        interleaved_parts = [
                            *assistant_content_parts,
                            *_build_tool_use_parts_from_tool_calls(assistant_tool_calls),
                        ]
                    transcript.extend(
                        _build_explicit_interleaved_chunk(
                            message,
                            interleaved_parts,
                            explicit_tool_rows,
                        )
                    )
                else:
                    assistant_turn_parts = assistant_content_parts
                    if not any(
                        isinstance(part, dict)
                        and cls._normalize_canonical_transcript_role(part.get("type")) == "tool_use"
                        for part in assistant_turn_parts
                    ):
                        assistant_turn_parts = [
                            *assistant_turn_parts,
                            *_build_tool_use_parts_from_tool_calls(assistant_tool_calls),
                        ]
                    assistant_entry = _build_assistant_entry(
                        message,
                        assistant_turn_parts,
                        explicit_tool_call_ids,
                    )
                    if assistant_entry is not None:
                        transcript.append(assistant_entry)
                    for explicit_tool_row in explicit_tool_rows:
                        transcript.append(clone_json_value(explicit_tool_row))
                idx = next_idx
                continue

            synthesized_transcript = [
                {**item, source_key: source_index} for item in _synthesize_from_message_metadata(message)
            ]
            if synthesized_transcript:
                if explicit_tool_rows:
                    transcript.extend(_replace_synthesized_tool_rows(synthesized_transcript, explicit_tool_rows))
                else:
                    for item in synthesized_transcript:
                        normalized_item = clone_json_value(item)
                        if normalized_item.get("role") == "assistant":
                            name = getattr(message, "name", None)
                            if (
                                isinstance(name, str)
                                and name.strip()
                                and not str(normalized_item.get("name") or "").strip()
                            ):
                                normalized_item["name"] = name
                        transcript.append(normalized_item)
                idx = next_idx
                continue

            assistant_entry = _build_assistant_entry(message, assistant_content_parts)
            if assistant_tool_calls and not explicit_tool_rows:
                assistant_entry = _build_assistant_entry(message, assistant_content_parts, set())
            if assistant_entry is not None:
                transcript.append(assistant_entry)
            for explicit_tool_row in explicit_tool_rows:
                transcript.append(clone_json_value(explicit_tool_row))
            idx = next_idx

        grouped.extend(cls.group_canonical_assistant_prefix_rows(transcript))

        if grouped and cls._normalize_canonical_transcript_role(grouped[0].get("role")) == "assistant":
            # Runs last: normalization re-derives row content from the source
            # messages, so an earlier strip would be restored here.
            normalized = normalize_canonical_turn_transcript(
                repair_canonical_tool_turn_transcript(
                    grouped,
                    reason="response_processor_canonical_tool_turn_repaired",
                )
            )
            # Repair rows need no extra source. Tool order can differ from call
            # order, so do not infer the source extent from the final row alone.
            retained = {row.pop(source_key, None) for row in normalized}
            count = 0
            metadata = None
            for index, message in candidate_messages:
                if index not in retained:
                    continue
                count = index + 1
                if cls._normalize_canonical_transcript_role(getattr(message, "role", None)) == "assistant":
                    metadata = getattr(message, "metadata", None)
            return CanonicalTurnProjection(normalized, count, metadata if isinstance(metadata, dict) else None)
        return CanonicalTurnProjection([], 0, None)

    @classmethod
    def build_canonical_turn_transcript(
        cls,
        *,
        new_messages_for_turn: Optional[List[Any]] = None,
    ) -> List[Dict[str, Any]]:
        return cls.build_canonical_turn_projection(new_messages_for_turn=new_messages_for_turn).transcript

    @classmethod
    def _merge_response_metadata_from_turn_messages(
        cls,
        new_messages_for_turn: Optional[List[Any]],
    ) -> Optional[Dict[str, Any]]:
        candidate_messages = cls._slice_turn_messages_after_latest_durable_boundary(new_messages_for_turn)
        if not candidate_messages:
            return None

        merged_metadata: Optional[Dict[str, Any]] = None
        for _, message in candidate_messages:
            metadata = getattr(message, "metadata", None)
            if not (isinstance(metadata, dict) and metadata):
                continue
            if merged_metadata is None:
                merged_metadata = clone_json_value(metadata)
                continue
            merged_metadata = cls._merge_metadata_inplace(merged_metadata, metadata)
        return merged_metadata

    @staticmethod
    def extract_images_from_tools(tool_logs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        도구 실행 결과에서 이미지 추출 (Rich Object Support)
        Returns:
            List[Dict[str, Any]]: UCF Content Parts (image_url or image type)
        """
        images: List[Dict[str, Any]] = []
        img_pattern = r"!\[.*?\]\((.*?)\)"

        if not tool_logs:
            return []

        def _iter_candidates(value: Any):
            """중첩 리스트/튜플/셋을 안전하게 펼쳐 dict 후보만 반환"""
            if value is None:
                return
            if isinstance(value, dict):
                yield value
                return
            if isinstance(value, (list, tuple, set)):
                for item in value:
                    yield from _iter_candidates(item)
                return
            # 문자열/바이너리 등 스칼라는 후보 아님
            return

        for tool_log in tool_logs:
            tool_result = get_tool_result(tool_log)

            # 1. Structured UCF Content Checks (Rich Objects)
            # If tool_result is a dict or list with UCF 'image_url' or 'image' type
            candidates = list(_iter_candidates(tool_result))
            if isinstance(tool_result, dict):
                # Check for nested output keys like 'generated_image', 'generated_video'
                for key in ["generated_image", "image", "images", "output", "generated_video", "video", "videos"]:
                    if key in tool_result:
                        candidates.extend(list(_iter_candidates(tool_result[key])))

            for candidate in candidates:
                if isinstance(candidate, dict):
                    c_type = candidate.get("type")
                    # Use Enum values for standard types
                    valid_types = {
                        ContentPartType.IMAGE_URL.value,
                        ContentPartType.IMAGE.value,
                        ContentPartType.VIDEO.value,
                        "base64_image",
                        "video_url",  # Legacy/Alias support
                    }
                    if c_type in valid_types:
                        images.append(candidate)
                        continue
                    # Check for direct 'mime_type' and 'data' (Blob style)
                    if "mime_type" in candidate and "data" in candidate:
                        # Convert specific blob formats to UCF if needed, or pass through
                        # Assuming UCF compatibility or 'inline_data'
                        images.append(
                            {"type": "inline_data", "mime_type": candidate["mime_type"], "data": candidate["data"]}
                        )
                        continue

            # 2. Markdown Image Fallback (Video handled via structured output mostly)
            # Markdown doesn't have standard video syntax that renders inline in all viewers,
            # but we assume images/thumbnails for now or raw links.
            markdown_sources: List[str] = []
            if isinstance(tool_result, str):
                markdown_sources.append(tool_result)
            elif isinstance(tool_result, dict):
                for key in ("text", "content", "output", "message"):
                    value = tool_result.get(key)
                    if isinstance(value, str):
                        markdown_sources.append(value)

            for source in markdown_sources:
                matches = re.findall(img_pattern, source)
                for img_url in matches:
                    if img_url:
                        images.append({"type": ContentPartType.IMAGE_URL.value, "image_url": {"url": img_url}})
                        logger.info(f"[ResponseProcessor] Extracted media from markdown: {img_url[:100]}...")

        return images

    @staticmethod
    def integrate_images_to_output(text_output: UniversalContent, images: List[Dict[str, Any]]) -> UniversalContent:
        """이미지 통합 - 멀티모달 처리 개선 (Accepts rich content parts)"""
        if not images:
            return text_output

        base_parts = to_content_parts(text_output)

        for img_part in images:
            if not isinstance(img_part, dict):
                continue
            # 중복 제거 로직이 필요할 수 있음 (simple append for now)
            base_parts.append(img_part)

        return base_parts

    @staticmethod
    def create_structured_output(
        text: UniversalContent, processor: Any, metadata: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """
        구조화된 출력 생성
        """
        parts = to_content_parts(text)
        # Use centralized UCF utility for checking multimodal content
        content_type = "multimodal" if is_multimodal(parts) or len(parts) > 1 else "text"

        structured = {
            "content": parts,
            "type": content_type,
            "processor_type": getattr(processor, "processor_type", "llm"),
        }

        if metadata:
            structured["metadata"] = metadata

        return structured

    @staticmethod
    def process_final_output(
        fallback_output: Optional[UniversalContent],
        tool_logs: List[Dict[str, Any]],
        processor: Any,
        new_messages_for_turn: Optional[List[Any]] = None,
    ) -> Tuple[Dict[str, Any], UniversalContent, Optional[Dict[str, Any]], Optional[List[Dict[str, Any]]]]:
        """
        최종 출력 처리 (메인 메서드) - 단순화된 버전
        """
        canonical_turn_transcript = ResponseProcessor.build_canonical_turn_transcript(
            new_messages_for_turn=new_messages_for_turn,
        )

        if canonical_turn_transcript:
            final_text = resolve_terminal_final_response_from_canonical_turn_transcript(
                canonical_turn_transcript=canonical_turn_transcript,
            )
        else:
            final_text = clone_json_value(fallback_output) if fallback_output is not None else ""

        if final_text is None:
            final_text = ""

        images = ResponseProcessor.extract_images_from_tools(tool_logs)

        final_text = ResponseProcessor.integrate_images_to_output(final_text, images)

        response_metadata = ResponseProcessor._merge_response_metadata_from_turn_messages(
            new_messages_for_turn
        )

        if isinstance(response_metadata, dict):
            raw_token_usage = (
                clone_json_value(response_metadata.get("token_usage"))
                if isinstance(response_metadata.get("token_usage"), dict) and response_metadata.get("token_usage")
                else None
            )
            if canonical_turn_transcript:
                response_metadata = {
                    **response_metadata,
                    "canonical_turn_transcript": clone_json_value(canonical_turn_transcript),
                }
                response_metadata = dedupe_transcript_authoritative_metadata(response_metadata)
            response_metadata.pop("thinking", None)
            response_metadata.pop("reasoning", None)
            response_metadata = canonicalize_message_metadata_contract(response_metadata)
            if "token_usage" not in response_metadata and raw_token_usage:
                # Runtime final-output metadata must not silently drop legacy/simple
                # token_usage snapshots that tests and downstream non-persistence
                # consumers still read, even when durable telemetry rejects them as
                # incomplete authoritative usage.
                response_metadata["token_usage"] = raw_token_usage

        structured = ResponseProcessor.create_structured_output(final_text, processor, metadata=response_metadata)

        return structured, final_text, response_metadata, canonical_turn_transcript or None
