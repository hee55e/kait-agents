"""Lossless canonical-turn reconciliation over durable ordered message rows.

Durable ChatMessage rows are the history authority. Processor/terminal transcripts
are local projections that may add information, but they may not delete, reorder,
or re-role durable rows. This module is deliberately pure: database selection and
mutation remain owned by ``write_core.py``.
"""

from __future__ import annotations

from typing import Any, Callable, Iterable

from kait_os_main.core.common.content import to_content_parts
from kait_os_main.core.common.tool_content_authority import (
    project_internal_tool_metadata,
    select_authoritative_tool_content,
    tool_row_has_model_projection_content_authority,
)
from kait_os_main.core.common.tool_turn_repair import (
    normalize_tool_turn_id,
    tool_call_semantic_signature,
)
from kait_os_main.utils.json_utils import clone_json_value

_COVERAGE_SCHEMA = "kait.canonical_turn_projection_coverage.v1"


def _is_truthy_flag(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return False


def is_synthetic_meta_separator_row(row: Any) -> bool:
    """Return whether a durable chat row is a runtime-only mid-turn separator.

    A runtime-only model-context injection (durable background-task fact, skill
    input, model-context recovery) is appended after the assistant/tool rows of
    the turn it belongs to. It is never part of the canonical assistant
    transcript, so it must not break turn contiguity for a later checkpoint of
    that same turn. A real owner boundary (durable_owner_input_boundary) is not
    a separator.
    """

    metadata = (
        row.message_metadata
        if isinstance(getattr(row, "message_metadata", None), dict)
        else {}
    )
    if metadata.get("synthetic") is True:
        return True
    if str(metadata.get("session_compaction_snapshot_id") or "").strip():
        return True
    if (
        metadata.get("is_meta") is True
        and str(metadata.get("visibility") or "").strip().lower() == "model_context"
        and metadata.get("user_visible_projection") is False
        and not _is_truthy_flag(metadata.get("durable_owner_input_boundary"))
    ):
        return True
    content = getattr(row, "content", None)
    return bool(
        isinstance(content, list)
        and any(
            isinstance(part, dict)
            and str(part.get("kind") or "").strip()
            == "session_compaction_summary"
            for part in content
        )
    )


def _role(item: dict[str, Any]) -> str:
    role = str(item.get("role") or "").strip().lower()
    return "assistant" if role == "ai" else role


def _normalized_tool_id(value: Any) -> str:
    return normalize_tool_turn_id(value)


def _assistant_exact_tool_id_occurrences(item: dict[str, Any]) -> list[str]:
    """Return exact call IDs with multiplicity, preferring explicit tool_calls."""
    occurrences: list[str] = []
    raw_tool_calls = item.get("tool_calls")
    if isinstance(raw_tool_calls, list):
        for tool_call in raw_tool_calls:
            if not isinstance(tool_call, dict):
                continue
            exact = str(
                tool_call.get("id") or tool_call.get("tool_call_id") or tool_call.get("tool_use_id") or ""
            ).strip()
            if exact:
                occurrences.append(exact)
        if occurrences:
            return occurrences
    for part in to_content_parts(item.get("content")):
        if not isinstance(part, dict) or str(part.get("type") or "").strip().lower() != "tool_use":
            continue
        exact = str(part.get("id") or part.get("tool_call_id") or part.get("tool_use_id") or "").strip()
        if exact:
            occurrences.append(exact)
    return occurrences


def _assistant_tool_id_occurrences(item: dict[str, Any]) -> list[str]:
    """Return normalized call IDs with multiplicity for candidate association."""
    return [
        normalized
        for exact in _assistant_exact_tool_id_occurrences(item)
        if (normalized := _normalized_tool_id(exact))
    ]


def _assistant_tool_ids(item: dict[str, Any]) -> list[str]:
    ids: list[str] = []
    seen: set[str] = set()
    for normalized in _assistant_tool_id_occurrences(item):
        if normalized not in seen:
            seen.add(normalized)
            ids.append(normalized)
    return ids


def _exact_tool_result_id(item: dict[str, Any]) -> str:
    return str(item.get("tool_call_id") or item.get("tool_use_id") or "").strip()


def _tool_result_id(item: dict[str, Any]) -> str:
    return _normalized_tool_id(_exact_tool_result_id(item))


def _merge_unique_list(existing: Any, incoming: Any) -> list[Any]:
    existing_items = clone_json_value(existing) if isinstance(existing, list) else []
    incoming_items = incoming if isinstance(incoming, list) else []
    for item in incoming_items:
        if item not in existing_items:
            existing_items.append(clone_json_value(item))
    return existing_items


def _merge_ordered_supersequence(
    existing_items: list[Any],
    incoming_items: list[Any],
    *,
    items_equal: Callable[[Any, Any], bool] | None = None,
    merge_equal: Callable[[Any, Any], Any] | None = None,
) -> list[Any]:
    """Return a shortest sequence that preserves both inputs as ordered subsequences.

    Content parts are not a set: repeated text/thinking/tool-use parts and their
    relative order are meaningful.  A plain unique-union can therefore claim
    coverage after silently dropping multiplicity or reordering provider parts.
    """
    equal = items_equal or (lambda left, right: left == right)
    existing_count = len(existing_items)
    incoming_count = len(incoming_items)
    lcs_lengths = [[0] * (incoming_count + 1) for _ in range(existing_count + 1)]
    for existing_index in range(existing_count - 1, -1, -1):
        for incoming_index in range(incoming_count - 1, -1, -1):
            if equal(existing_items[existing_index], incoming_items[incoming_index]):
                lcs_lengths[existing_index][incoming_index] = (
                    1 + lcs_lengths[existing_index + 1][incoming_index + 1]
                )
            else:
                lcs_lengths[existing_index][incoming_index] = max(
                    lcs_lengths[existing_index + 1][incoming_index],
                    lcs_lengths[existing_index][incoming_index + 1],
                )

    merged: list[Any] = []
    existing_index = 0
    incoming_index = 0
    while existing_index < existing_count and incoming_index < incoming_count:
        existing_item = existing_items[existing_index]
        incoming_item = incoming_items[incoming_index]
        if equal(existing_item, incoming_item):
            merged.append(
                clone_json_value(
                    merge_equal(existing_item, incoming_item)
                    if merge_equal is not None
                    else existing_item
                )
            )
            existing_index += 1
            incoming_index += 1
            continue
        if (
            lcs_lengths[existing_index + 1][incoming_index]
            >= lcs_lengths[existing_index][incoming_index + 1]
        ):
            merged.append(clone_json_value(existing_item))
            existing_index += 1
        else:
            merged.append(clone_json_value(incoming_item))
            incoming_index += 1

    merged.extend(clone_json_value(existing_items[existing_index:]))
    merged.extend(clone_json_value(incoming_items[incoming_index:]))
    return merged


def _merge_content(existing: Any, incoming: Any) -> list[dict[str, Any]]:
    """Preserve durable and incoming content order without discarding duplicates."""
    return _merge_ordered_supersequence(
        to_content_parts(existing),
        to_content_parts(incoming),
    )


_REASONING_PART_TYPES = {"thinking", "reasoning", "reasoning_content", "analysis"}
_TEXT_REVISION_MARKER = {"__kait_visible_text_revision__": True}


def _assistant_visible_text_revision(
    item: dict[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, Any], str] | None:
    """Return one revision-safe visible text plus optional reasoning-only parts.

    Tool calls, multiple visible text parts, and any non-reasoning rich content stay
    on the general lossless reconciliation path.
    """
    if _assistant_tool_id_occurrences(item):
        return None
    parts = to_content_parts(item.get("content"))
    if not parts:
        return None

    text_parts: list[dict[str, Any]] = []
    for part in parts:
        if not isinstance(part, dict):
            return None
        part_type = str(part.get("type") or "").strip().lower()
        if part_type == "text":
            if not set(part).issubset({"type", "text"}):
                return None
            text = part.get("text")
            if not isinstance(text, str) or not text:
                return None
            text_parts.append(part)
            continue
        if part_type not in _REASONING_PART_TYPES:
            return None

    if len(text_parts) != 1:
        return None
    text_part = text_parts[0]
    return parts, text_part, str(text_part["text"])



def _text_revision_shape(parts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        clone_json_value(_TEXT_REVISION_MARKER)
        if str(part.get("type") or "").strip().lower() == "text"
        else clone_json_value(part)
        for part in parts
    ]


def _merge_cumulative_assistant_text_revision(
    existing: dict[str, Any],
    incoming: dict[str, Any],
) -> list[dict[str, Any]] | None:
    """Replace one cumulative visible-text revision while preserving reasoning parts."""
    existing_revision = _assistant_visible_text_revision(existing)
    incoming_revision = _assistant_visible_text_revision(incoming)
    if existing_revision is None or incoming_revision is None:
        return None
    existing_parts, existing_part, existing_text = existing_revision
    incoming_parts, incoming_part, incoming_text = incoming_revision
    if incoming_text.startswith(existing_text):
        selected_part = incoming_part
    elif existing_text.startswith(incoming_text):
        selected_part = existing_part
    else:
        return None

    merged_shape = _merge_ordered_supersequence(
        _text_revision_shape(existing_parts),
        _text_revision_shape(incoming_parts),
    )
    return [
        clone_json_value(selected_part) if part == _TEXT_REVISION_MARKER else clone_json_value(part)
        for part in merged_shape
    ]


def _assistant_text_revisions_related(
    left: dict[str, Any],
    right: dict[str, Any],
) -> bool:
    left_revision = _assistant_visible_text_revision(left)
    right_revision = _assistant_visible_text_revision(right)
    if left_revision is None or right_revision is None:
        return False
    left_text = left_revision[2]
    right_text = right_revision[2]
    return left_text.startswith(right_text) or right_text.startswith(left_text)


def _assistant_text_revision_is_covered(
    source: dict[str, Any],
    candidate: dict[str, Any],
) -> bool:
    source_revision = _assistant_visible_text_revision(source)
    candidate_revision = _assistant_visible_text_revision(candidate)
    if source_revision is None or candidate_revision is None:
        return False
    source_parts, _source_part, source_text = source_revision
    candidate_parts, _candidate_part, candidate_text = candidate_revision
    return candidate_text.startswith(source_text) and _ordered_sequence_is_covered(
        _text_revision_shape(source_parts),
        _text_revision_shape(candidate_parts),
    )


def _merge_metadata(existing: Any, incoming: Any) -> dict[str, Any] | None:
    merged = clone_json_value(existing) if isinstance(existing, dict) else {}
    if isinstance(incoming, dict):
        for key, value in incoming.items():
            if key not in merged:
                merged[key] = clone_json_value(value)
            elif key == "recursion_tool_batch":
                # A permutation is a single observation, never a list union.
                # False is a sticky conflict: later checkpoints cannot revive it.
                if merged[key] != value:
                    merged[key] = False
            elif isinstance(merged[key], dict) and isinstance(value, dict):
                nested = _merge_metadata(merged[key], value)
                if nested is not None:
                    merged[key] = nested
            elif isinstance(merged[key], list) and isinstance(value, list):
                merged[key] = _merge_unique_list(merged[key], value)
            elif merged[key] in (None, "", [], {}):
                merged[key] = clone_json_value(value)
    return merged or None


def _tool_calls_semantically_equal(left: Any, right: Any) -> bool:
    left_signature = tool_call_semantic_signature(left)
    return left_signature is not None and left_signature == tool_call_semantic_signature(right)


def _merge_tool_call_occurrences(existing: Any, incoming: Any) -> list[Any]:
    """Merge semantically identical call snapshots while preserving real multiplicity."""
    existing_items = existing if isinstance(existing, list) else []
    incoming_items = incoming if isinstance(incoming, list) else []
    return _merge_ordered_supersequence(
        existing_items,
        incoming_items,
        items_equal=_tool_calls_semantically_equal,
        merge_equal=lambda left, right: _merge_metadata(left, right) or left,
    )


def _merge_assistant(existing: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    merged = clone_json_value(existing)
    merged["role"] = "assistant"
    cumulative_revision = _merge_cumulative_assistant_text_revision(existing, incoming)
    merged["content"] = (
        cumulative_revision
        if cumulative_revision is not None
        else _merge_content(existing.get("content"), incoming.get("content"))
    )
    existing_tool_calls = existing.get("tool_calls") if isinstance(existing.get("tool_calls"), list) else []
    incoming_tool_calls = incoming.get("tool_calls") if isinstance(incoming.get("tool_calls"), list) else []
    tool_calls = _merge_tool_call_occurrences(existing_tool_calls, incoming_tool_calls)
    if tool_calls:
        merged["tool_calls"] = tool_calls
    metadata = _merge_metadata(existing.get("metadata"), incoming.get("metadata"))
    if metadata:
        merged["metadata"] = metadata
    for key, value in incoming.items():
        if key in {"role", "content", "tool_calls", "metadata"} or value in (None, ""):
            continue
        merged.setdefault(key, clone_json_value(value))
    return merged


def _merge_tool(existing: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    merged = clone_json_value(existing)
    merged["role"] = "tool"
    authoritative, authoritative_content = select_authoritative_tool_content(
        existing_row=existing,
        incoming_row=incoming,
    )
    merged["content"] = (
        authoritative_content
        if authoritative
        else _merge_content(existing.get("content"), incoming.get("content"))
    )
    metadata = _merge_metadata(existing.get("metadata"), incoming.get("metadata"))
    if metadata:
        merged["metadata"] = metadata
    for key, value in incoming.items():
        if key in {"role", "content", "metadata"} or value in (None, ""):
            continue
        merged.setdefault(key, clone_json_value(value))
    return merged


def _is_provider_reasoning_fragment(item: dict[str, Any]) -> bool:
    if _role(item) != "assistant" or _assistant_tool_id_occurrences(item):
        return False
    parts = to_content_parts(item.get("content"))
    if not parts:
        return False
    fragment_types = {"thinking", "reasoning", "reasoning_content", "analysis"}
    return all(
        isinstance(part, dict) and str(part.get("type") or "").strip().lower() in fragment_types
        for part in parts
    )


def _normalize_transcript_rows(transcript: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for raw_item in transcript:
        if not isinstance(raw_item, dict):
            continue
        item = clone_json_value(raw_item)
        item["role"] = _role(item)
        normalized.append(item)
    return normalized


def _can_fold_reasoning_into(fragment: dict[str, Any], following: dict[str, Any]) -> bool:
    """Do not undo the producer's separate journal rows on cumulative replay."""
    left = fragment.get("metadata") if isinstance(fragment.get("metadata"), dict) else {}
    right = following.get("metadata") if isinstance(following.get("metadata"), dict) else {}
    if left.get("journal_partial") or right.get("journal_partial"):
        return False
    # A raw provider fragment can still enrich its owner. Two already assigned
    # occurrences must not acquire one another's content or call identity.
    return all(
        left.get(key) is None or right.get(key) is None or left[key] == right[key]
        for key in ("recursion_occurrence_group", "recursion_occurrence_index")
    )


def _coalesce_adjacent_assistant_rows(transcript: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Fold only explicit provider reasoning fragments into the following assistant row."""
    normalized = _normalize_transcript_rows(transcript)
    folded: list[dict[str, Any]] = []
    index = 0
    while index < len(normalized):
        item = normalized[index]
        if (
            _is_provider_reasoning_fragment(item)
            and index + 1 < len(normalized)
            and _role(normalized[index + 1]) == "assistant"
            and _can_fold_reasoning_into(item, normalized[index + 1])
        ):
            folded.append(_merge_assistant(item, normalized[index + 1]))
            index += 2
            continue
        folded.append(item)
        index += 1
    return folded


def project_durable_turn_rows(rows: Iterable[Any]) -> list[dict[str, Any]]:
    """Project ordered ChatMessage-like rows into canonical assistant/tool dicts."""
    projected: list[dict[str, Any]] = []
    for row in rows:
        sender_type = str(getattr(row, "sender_type", "") or "").strip().lower()
        role = "assistant" if sender_type in {"assistant", "ai"} else sender_type
        if role not in {"assistant", "tool"}:
            continue
        item: dict[str, Any] = {
            "role": role,
            "content": clone_json_value(to_content_parts(getattr(row, "content", None))),
        }
        message_id = str(getattr(row, "message_id", None) or "").strip()
        if message_id:
            item["message_id"] = message_id
        message_order = getattr(row, "message_order", None)
        if isinstance(message_order, int):
            item["message_order"] = message_order
        tool_calls = getattr(row, "tool_calls", None)
        if role == "assistant" and isinstance(tool_calls, list) and tool_calls:
            item["tool_calls"] = clone_json_value(tool_calls)
        row_metadata = getattr(row, "message_metadata", None)
        projected_metadata = {
            key: clone_json_value(row_metadata.get(key))
            for key in (
                "recursion_occurrence_group",
                "recursion_occurrence_index",
                "recursion_occurrence_expected_rows",
                "recursion_tool_batch",
            )
            if isinstance(row_metadata, dict) and row_metadata.get(key) is not None
        }
        tool_call_id = getattr(row, "tool_call_id", None)
        if role == "tool" and str(tool_call_id or "").strip():
            item["tool_call_id"] = str(tool_call_id).strip()
            internal_tool_metadata = project_internal_tool_metadata(row_metadata)
            if internal_tool_metadata:
                projected_metadata.update(internal_tool_metadata)
        if projected_metadata:
            item["metadata"] = projected_metadata
        projected.append(item)
    return projected


def _ordered_sequence_is_covered(source_items: list[Any], candidate_items: list[Any]) -> bool:
    candidate_index = 0
    for source_item in source_items:
        while candidate_index < len(candidate_items) and candidate_items[candidate_index] != source_item:
            candidate_index += 1
        if candidate_index >= len(candidate_items):
            return False
        candidate_index += 1
    return True


def _content_parts_are_covered(source: dict[str, Any], candidate: dict[str, Any]) -> bool:
    return _ordered_sequence_is_covered(
        to_content_parts(source.get("content")),
        to_content_parts(candidate.get("content")),
    )


def _assistant_content_related(left: dict[str, Any], right: dict[str, Any]) -> bool:
    if _assistant_text_revisions_related(left, right):
        return True
    left_parts = to_content_parts(left.get("content"))
    right_parts = to_content_parts(right.get("content"))
    if any(part in right_parts for part in left_parts) or any(part in left_parts for part in right_parts):
        return True
    left_text = "".join(str(part.get("text") or "") for part in left_parts if isinstance(part, dict))
    right_text = "".join(str(part.get("text") or "") for part in right_parts if isinstance(part, dict))
    return bool(left_text and right_text and (left_text.startswith(right_text) or right_text.startswith(left_text)))


def _assistant_rows_related(left: dict[str, Any], right: dict[str, Any]) -> bool:
    left_ids = set(_assistant_tool_ids(left))
    right_ids = set(_assistant_tool_ids(right))
    if left_ids and right_ids and not (left_ids <= right_ids or right_ids <= left_ids):
        return False
    return _assistant_content_related(left, right)


def _find_match(
    result: list[dict[str, Any]],
    incoming: dict[str, Any],
    *,
    cursor: int,
) -> int | None:
    role = _role(incoming)
    if role == "tool":
        incoming_id = _tool_result_id(incoming)
        if not incoming_id:
            return None
        # Tool results are occurrence-ordered. Never wrap behind the cursor:
        # doing so lets a repeated stable ID reuse an already-consumed result
        # row and silently collapse multiplicity within the same fold pass.
        for idx in range(cursor, len(result)):
            if _role(result[idx]) == "tool" and _tool_result_id(result[idx]) == incoming_id:
                return idx
        return None

    if role != "assistant":
        return None
    incoming_occurrences = _assistant_tool_id_occurrences(incoming)
    incoming_ids = set(incoming_occurrences)
    if incoming_ids:
        compatible_candidates: list[int] = []
        for idx in range(cursor, len(result)):
            if _role(result[idx]) != "assistant":
                continue
            existing_ids = set(_assistant_tool_ids(result[idx]))
            if existing_ids and (incoming_ids <= existing_ids or existing_ids <= incoming_ids):
                compatible_candidates.append(idx)
        content_candidates = [
            idx for idx in compatible_candidates if _assistant_content_related(result[idx], incoming)
        ]
        if content_candidates:
            return content_candidates[0]
        if len(compatible_candidates) == 1 and not to_content_parts(incoming.get("content")):
            return compatible_candidates[0]

        # Lexical overlap is not identity. Only an already structured assistant
        # or an exact content match may claim this merge.
        for idx in range(cursor, len(result)):
            existing = result[idx]
            if _role(existing) != "assistant" or not _assistant_rows_related(existing, incoming):
                continue
            existing_tool_ids = _assistant_tool_id_occurrences(existing)
            exact_content_match = to_content_parts(existing.get("content")) == to_content_parts(
                incoming.get("content")
            )
            if existing_tool_ids or exact_content_match:
                return idx

        # Provider shape drift is allowed only when every incoming call ID is a
        # distinct, unambiguous result occurrence in the durable trace. Reused
        # stable IDs are occurrence-ambiguous and must append rather than mutate
        # an arbitrary earlier assistant owner.
        result_indexes_by_id: dict[str, list[int]] = {}
        for idx, item in enumerate(result):
            if _role(item) != "tool":
                continue
            tool_id = _tool_result_id(item)
            if tool_id:
                result_indexes_by_id.setdefault(tool_id, []).append(idx)
        if len(incoming_occurrences) == len(incoming_ids) and all(
            len(result_indexes_by_id.get(tool_id, [])) == 1 for tool_id in incoming_ids
        ):
            first_result_index = min(result_indexes_by_id[tool_id][0] for tool_id in incoming_ids)
            for idx in range(first_result_index - 1, -1, -1):
                if _role(result[idx]) == "assistant":
                    return idx
        return None

    for idx in range(cursor, len(result)):
        if _role(result[idx]) == "assistant" and _assistant_rows_related(result[idx], incoming):
            return idx
    return None


def reconcile_canonical_turn_transcript(
    *,
    durable_transcript: list[dict[str, Any]],
    incoming_transcript: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Fold local projection information into the durable base without replacement.

    The returned target keeps one row for every durable row in the same order.
    Novel local rows are appended at the tail; stable call/result identities merge
    only into rows with the same role and identity.
    """
    result = clone_json_value(durable_transcript)
    folded_incoming = _coalesce_adjacent_assistant_rows(incoming_transcript)
    cursor = 0
    backward_result_matches: dict[str, list[int]] = {}
    consumed_backward_result_indexes: set[int] = set()

    for incoming in folded_incoming:
        role = _role(incoming)
        if role not in {"assistant", "tool"}:
            continue

        match_index: int | None = None
        if role == "tool":
            tool_id = _tool_result_id(incoming)
            reserved_indexes = backward_result_matches.get(tool_id, [])
            while reserved_indexes:
                candidate_index = reserved_indexes.pop(0)
                if candidate_index in consumed_backward_result_indexes:
                    continue
                if (
                    candidate_index < len(result)
                    and _role(result[candidate_index]) == "tool"
                    and _tool_result_id(result[candidate_index]) == tool_id
                ):
                    match_index = candidate_index
                    consumed_backward_result_indexes.add(candidate_index)
                    break

        if match_index is None:
            match_index = _find_match(
                result,
                incoming,
                cursor=cursor,
            )
        if match_index is None:
            result.append(clone_json_value(incoming))
            cursor = len(result)
            continue
        if role == "assistant":
            prior_cursor = cursor
            result[match_index] = _merge_assistant(result[match_index], incoming)
            if match_index < prior_cursor:
                for tool_id in _assistant_tool_id_occurrences(incoming):
                    result_indexes = [
                        idx
                        for idx, item in enumerate(result)
                        if (
                            idx > match_index
                            and idx not in consumed_backward_result_indexes
                            and _role(item) == "tool"
                            and _tool_result_id(item) == tool_id
                        )
                    ]
                    if len(result_indexes) == 1:
                        backward_result_matches.setdefault(tool_id, []).append(result_indexes[0])
        else:
            result[match_index] = _merge_tool(result[match_index], incoming)
        cursor = max(cursor, match_index + 1)
    return result, folded_incoming


def _row_is_covered(
    source: dict[str, Any],
    candidate: dict[str, Any],
    *,
    allow_authoritative_revision: bool = False,
) -> bool:
    source_role = _role(source)
    if source_role != _role(candidate):
        return False
    if source_role == "tool":
        source_exact_id = _exact_tool_result_id(source)
        if source_exact_id and source_exact_id != _exact_tool_result_id(candidate):
            return False
        source_authoritative = tool_row_has_model_projection_content_authority(source)
        candidate_authoritative = tool_row_has_model_projection_content_authority(candidate)
        if source_authoritative and not candidate_authoritative:
            return False
        if candidate_authoritative:
            if not source_authoritative or allow_authoritative_revision:
                return True
            return to_content_parts(source.get("content")) == to_content_parts(candidate.get("content"))
    elif source_role == "assistant":
        if not _ordered_sequence_is_covered(
            _assistant_exact_tool_id_occurrences(source),
            _assistant_exact_tool_id_occurrences(candidate),
        ):
            return False
        if _assistant_text_revision_is_covered(source, candidate):
            return True
    return _content_parts_are_covered(source, candidate)


def canonical_turn_row_covers_source_identity(
    source: dict[str, Any],
    candidate: dict[str, Any],
) -> bool:
    """Require one persisted row to cover the exact summarized source occurrence.

    Projection coverage may merge cumulative assistant revisions, but a compaction
    cutoff must not advance by matching only a role. Tool-call multiplicity and
    recursion occurrence provenance are causal identity and therefore fail closed.
    """

    if not isinstance(source, dict) or not isinstance(candidate, dict):
        return False
    source_role = _role(source)
    if source_role != _role(candidate):
        return False

    source_metadata = source.get("metadata") if isinstance(source.get("metadata"), dict) else {}
    candidate_metadata = (
        candidate.get("metadata") if isinstance(candidate.get("metadata"), dict) else {}
    )
    for field_name in ("recursion_occurrence_group", "recursion_occurrence_index"):
        source_value = source_metadata.get(field_name)
        if source_value is not None and candidate_metadata.get(field_name) != source_value:
            return False

    if source_role == "assistant":
        if _assistant_exact_tool_id_occurrences(source) != _assistant_exact_tool_id_occurrences(
            candidate
        ):
            return False
    elif source_role == "tool":
        source_exact_id = _exact_tool_result_id(source)
        if not source_exact_id or source_exact_id != _exact_tool_result_id(candidate):
            return False

    return _row_is_covered(
        source,
        candidate,
        allow_authoritative_revision=True,
    )


def _missing_row_indexes(
    source: list[dict[str, Any]],
    persisted: list[dict[str, Any]],
) -> list[int]:
    missing: list[int] = []
    cursor = 0
    for source_index, source_row in enumerate(source):
        matched_index: int | None = None
        for idx in range(cursor, len(persisted)):
            if _row_is_covered(
                source_row,
                persisted[idx],
                allow_authoritative_revision=True,
            ):
                matched_index = idx
                break
        if matched_index is None:
            missing.append(source_index)
            continue
        cursor = matched_index + 1
    return missing


def _incoming_coverage(
    source: list[dict[str, Any]],
    persisted: list[dict[str, Any]],
) -> tuple[list[int], list[int]]:
    """Verify local information, allowing one explicit provider shape-drift fold.

    If a durable tool result already exists before the terminal projection reveals
    its assistant call chunk, the call is folded into the nearest earlier durable
    assistant owner.  That assistant can therefore appear before the strict local
    row cursor, but only when its stable call IDs are present and every matching
    result remains after the owning assistant.
    """
    missing: list[int] = []
    identity_folded: list[int] = []
    cursor = 0
    result_positions: dict[str, list[int]] = {}
    reserved_backward_results: dict[str, list[int]] = {}
    consumed_backward_result_indexes: set[int] = set()
    for idx, item in enumerate(persisted):
        if _role(item) != "tool":
            continue
        tool_id = _tool_result_id(item)
        if tool_id:
            result_positions.setdefault(tool_id, []).append(idx)
    for source_index, source_row in enumerate(source):
        source_role = _role(source_row)
        matched_index: int | None = None

        if source_role == "tool":
            tool_id = _tool_result_id(source_row)
            reserved_indexes = reserved_backward_results.get(tool_id, [])
            while reserved_indexes:
                candidate_index = reserved_indexes.pop(0)
                if candidate_index in consumed_backward_result_indexes:
                    continue
                if (
                    candidate_index < len(persisted)
                    and _row_is_covered(source_row, persisted[candidate_index])
                ):
                    consumed_backward_result_indexes.add(candidate_index)
                    matched_index = candidate_index
                    break
            if matched_index is not None:
                continue

        for idx in range(cursor, len(persisted)):
            if _row_is_covered(source_row, persisted[idx]):
                matched_index = idx
                break
        if matched_index is not None:
            cursor = matched_index + 1
            continue

        source_tool_ids = _assistant_tool_ids(source_row) if source_role == "assistant" else []
        if source_tool_ids:
            for idx, candidate in enumerate(persisted):
                if not _row_is_covered(source_row, candidate):
                    continue
                if all(
                    len(result_positions.get(tool_id, [])) == 1
                    and idx < result_positions[tool_id][0]
                    and result_positions[tool_id][0] not in consumed_backward_result_indexes
                    for tool_id in source_tool_ids
                ):
                    identity_folded.append(source_index)
                    matched_index = idx
                    for tool_id in source_tool_ids:
                        reserved_backward_results.setdefault(tool_id, []).append(
                            result_positions[tool_id][0]
                        )
                    break
        if matched_index is None:
            missing.append(source_index)
    return missing, identity_folded


def _tool_closure(transcript: list[dict[str, Any]]) -> tuple[list[str], list[str], list[str], list[str]]:
    call_ids: list[str] = []
    result_ids: list[str] = []
    pending_counts: dict[str, int] = {}
    orphan_results: list[str] = []
    for item in transcript:
        role = _role(item)
        if role == "assistant":
            for tool_id in _assistant_tool_id_occurrences(item):
                call_ids.append(tool_id)
                pending_counts[tool_id] = pending_counts.get(tool_id, 0) + 1
        elif role == "tool":
            tool_id = _tool_result_id(item)
            if not tool_id:
                orphan_results.append("<missing-tool-call-id>")
                continue
            result_ids.append(tool_id)
            pending_count = pending_counts.get(tool_id, 0)
            if pending_count <= 0:
                orphan_results.append(tool_id)
                continue
            pending_counts[tool_id] = pending_count - 1
    unresolved_calls = [
        tool_id
        for tool_id, count in pending_counts.items()
        for _ in range(count)
    ]
    return call_ids, result_ids, unresolved_calls, orphan_results


def build_projection_coverage_receipt(
    *,
    durable_transcript: list[dict[str, Any]],
    incoming_transcript: list[dict[str, Any]],
    persisted_transcript: list[dict[str, Any]],
    persisted_rows: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    normalized_incoming = _normalize_transcript_rows(incoming_transcript)
    missing_durable = _missing_row_indexes(
        durable_transcript,
        persisted_transcript,
    )
    missing_incoming, identity_folded_incoming = _incoming_coverage(
        normalized_incoming,
        persisted_transcript,
    )
    call_ids, result_ids, unresolved_calls, orphan_results = _tool_closure(persisted_transcript)
    (
        incoming_call_ids,
        incoming_result_ids,
        incoming_unresolved_calls,
        incoming_orphan_results,
    ) = _tool_closure(normalized_incoming)
    verified = (
        not missing_durable
        and not missing_incoming
        and not unresolved_calls
        and not orphan_results
        and not incoming_unresolved_calls
        and not incoming_orphan_results
    )
    return {
        "schema": _COVERAGE_SCHEMA,
        "coverage_verified": verified,
        "durable_row_count": len(durable_transcript),
        "incoming_row_count": len(normalized_incoming),
        "persisted_row_count": len(persisted_transcript),
        "missing_durable_row_indexes": missing_durable,
        "missing_incoming_row_indexes": missing_incoming,
        "identity_folded_incoming_row_indexes": identity_folded_incoming,
        "tool_call_ids": call_ids,
        "tool_result_ids": result_ids,
        "unresolved_tool_call_ids": unresolved_calls,
        "orphan_tool_result_ids": orphan_results,
        "incoming_tool_call_ids": incoming_call_ids,
        "incoming_tool_result_ids": incoming_result_ids,
        "incoming_unresolved_tool_call_ids": incoming_unresolved_calls,
        "incoming_orphan_tool_result_ids": incoming_orphan_results,
        "canonical_turn_transcript": clone_json_value(persisted_transcript),
        "persisted_rows": clone_json_value(persisted_rows) if isinstance(persisted_rows, list) else [],
    }


def _has_verified_persisted_row_identity(receipt: dict[str, Any]) -> bool:
    persisted_rows = receipt.get("persisted_rows")
    persisted_row_count = receipt.get("persisted_row_count")
    if not isinstance(persisted_rows, list) or not persisted_rows:
        return False
    if not isinstance(persisted_row_count, int) or persisted_row_count != len(persisted_rows):
        return False

    message_ids: set[str] = set()
    previous_order: int | None = None
    for row in persisted_rows:
        if not isinstance(row, dict):
            return False
        message_id = str(row.get("message_id") or "").strip()
        message_order = row.get("message_order")
        if not message_id or message_id in message_ids or not isinstance(message_order, int):
            return False
        if previous_order is not None and message_order <= previous_order:
            return False
        message_ids.add(message_id)
        previous_order = message_order
    return True


def require_verified_projection_coverage(
    receipt: dict[str, Any],
    *,
    require_persisted_rows: bool = False,
) -> None:
    verified = (
        isinstance(receipt, dict)
        and receipt.get("schema") == _COVERAGE_SCHEMA
        and receipt.get("coverage_verified") is True
    )
    if verified and (not require_persisted_rows or _has_verified_persisted_row_identity(receipt)):
        return
    raise ValueError(
        "Canonical turn projection coverage verification failed: "
        f"schema={receipt.get('schema') if isinstance(receipt, dict) else None} "
        f"missing_durable={receipt.get('missing_durable_row_indexes') if isinstance(receipt, dict) else None} "
        f"missing_incoming={receipt.get('missing_incoming_row_indexes') if isinstance(receipt, dict) else None} "
        f"unresolved_calls={receipt.get('unresolved_tool_call_ids') if isinstance(receipt, dict) else None} "
        f"orphan_results={receipt.get('orphan_tool_result_ids') if isinstance(receipt, dict) else None} "
        f"incoming_unresolved_calls={receipt.get('incoming_unresolved_tool_call_ids') if isinstance(receipt, dict) else None} "
        f"incoming_orphan_results={receipt.get('incoming_orphan_tool_result_ids') if isinstance(receipt, dict) else None} "
        f"persisted_rows={receipt.get('persisted_rows') if isinstance(receipt, dict) else None}"
    )
