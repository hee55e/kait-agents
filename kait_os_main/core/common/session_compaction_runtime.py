from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from kait_os_main.core.common.session_compaction_candidate import build_compaction_source_message_digests
from kait_os_main.core.common.session_compaction_config import COMPACTION_MODE_AUTO
from kait_os_main.core.common.session_compaction_provenance import (
    has_runtime_owned_session_compaction_summary_provenance,
    mark_runtime_owned_session_compaction_summary,
)
from kait_os_main.core.common.session_compaction_summary_prompt import (
    CompactionOriginRequest,
    build_compaction_summary_content_parts,
    build_compaction_summary_payload_metadata,
    is_compaction_summary_payload,
)
from kait_os_main.schemas.message import Message

logger = logging.getLogger(__name__)


def summarize_compaction_roles(items: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in items:
        role = str(item.get("role") or "").strip().lower() or "unknown"
        counts[role] = counts.get(role, 0) + 1
    return counts


def should_force_full_recovery_compaction(trigger_reason: str | None) -> bool:
    normalized = str(trigger_reason or "").strip().lower()
    if not normalized:
        return False
    return (
        normalized.startswith("pre_call_prompt_over_budget:")
        or normalized.startswith("provider_prompt_overflow:")
        or normalized.startswith("metabolic_idle_over_budget:")
        or ":token_threshold:" in normalized
    )


def _is_soft_auto_compaction_trigger(normalized: str) -> bool:
    return (
        ":token_threshold:" in normalized
        or ":message_threshold:" in normalized
        or ":turn_threshold:" in normalized
        or ":on_turn_end:" in normalized
    )


def should_refresh_active_summary_compaction(trigger_reason: str | None) -> bool:
    normalized = str(trigger_reason or "").strip().lower()
    if not normalized:
        return False
    return (
        normalized.startswith("pre_call_prompt_over_budget:")
        or normalized.startswith("provider_prompt_overflow:")
        or normalized.startswith("metabolic_idle_over_budget:")
        or _is_soft_auto_compaction_trigger(normalized)
    )


def should_require_post_summary_tail_for_active_refresh(trigger_reason: str | None) -> bool:
    normalized = str(trigger_reason or "").strip().lower()
    if not normalized:
        return False
    return _is_soft_auto_compaction_trigger(normalized)


def extract_history_order_from_prompt_message(message: Any) -> int | None:
    metadata = getattr(message, "metadata", None)
    if not isinstance(metadata, dict):
        return None
    value = metadata.get("history_message_order")
    if value is None:
        value = metadata.get("message_order")
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def prompt_message_has_tool_calls(message: Any) -> bool:
    tool_calls = getattr(message, "tool_calls", None)
    if isinstance(tool_calls, list) and len(tool_calls) > 0:
        return True
    # Also check content blocks for embedded tool_use parts (Anthropic content-block format)
    content = getattr(message, "content", None)
    if isinstance(content, list):
        for part in content:
            if isinstance(part, dict) and str(part.get("type") or "").strip().lower() == "tool_use":
                return True
    return False


def _normalize_tool_call_id(value: Any) -> str:
    return str(value or "").strip()


def _extract_prompt_tool_call_ids(message: Any) -> set[str]:
    tool_call_ids: set[str] = set()
    raw_tool_calls = getattr(message, "tool_calls", None)
    if isinstance(raw_tool_calls, list):
        for tool_call in raw_tool_calls:
            if not isinstance(tool_call, dict):
                continue
            tool_call_id = _normalize_tool_call_id(
                tool_call.get("id")
                or tool_call.get("tool_call_id")
                or tool_call.get("tool_use_id")
            )
            if tool_call_id:
                tool_call_ids.add(tool_call_id)

    content = getattr(message, "content", None)
    if isinstance(content, list):
        for part in content:
            if not isinstance(part, dict):
                continue
            if str(part.get("type") or "").strip().lower() != "tool_use":
                continue
            tool_call_id = _normalize_tool_call_id(
                part.get("id")
                or part.get("tool_call_id")
                or part.get("tool_use_id")
            )
            if tool_call_id:
                tool_call_ids.add(tool_call_id)
    return tool_call_ids


def _extract_prompt_tool_result_id(message: Any) -> str:
    return _normalize_tool_call_id(getattr(message, "tool_call_id", None))


def _compaction_working_entries(history_window: list[Any]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    working_order = 0
    for message in history_window:
        if is_compaction_summary_prompt_message(message):
            continue
        working_order += 1
        entries.append(
            {
                "message": message,
                "role": serialize_compaction_role(getattr(message, "role", None)),
                "working_order": working_order,
            }
        )
    return entries


def serialize_compaction_role(value: Any) -> str:
    role = str(value or "").strip().lower()
    if role in {"assistant", "ai"}:
        return "assistant"
    if role == "tool":
        return "tool"
    if role == "system":
        return "system"
    return "user"


def compute_auto_compaction_bounds(
    *,
    working_items: list[dict[str, Any]],
    retention_window: int,
    eviction_window: float | None,
) -> tuple[int, int] | None:
    if not working_items:
        return None
    first_assistant_index: int | None = None
    for idx, item in enumerate(working_items):
        if item.get("role") == "assistant":
            first_assistant_index = idx
            break
    if first_assistant_index is None:
        return None

    total_messages = len(working_items)
    eligible_count = total_messages - first_assistant_index
    compactable_by_retention = max(eligible_count - max(retention_window, 0), 0)
    if compactable_by_retention <= 0:
        return None

    compact_count = compactable_by_retention
    if isinstance(eviction_window, float):
        compactable_by_eviction = int(total_messages * eviction_window)
        if compactable_by_eviction <= 0 and eviction_window > 0:
            compactable_by_eviction = 1
        compact_count = min(compact_count, max(compactable_by_eviction, 0))
    if compact_count <= 0:
        return None

    start_order = int(working_items[first_assistant_index]["working_order"])
    cutoff_index = first_assistant_index + compact_count - 1
    cutoff_order = int(working_items[cutoff_index]["working_order"])
    return start_order, cutoff_order


def describe_auto_compaction_bounds(
    *,
    working_items: list[dict[str, Any]],
    retention_window: int,
    eviction_window: float | None,
) -> dict[str, Any]:
    """Explain WHY ``compute_auto_compaction_bounds`` returned what it returned.

    That function collapses four distinct declines into a bare ``None``, so the
    ``no_compaction_bounds`` skip log cannot say which one fired. This mirrors its
    arithmetic for diagnostics only and never raises.
    """

    try:
        total_messages = len(working_items)
        if not working_items:
            return {"decline": "no_working_items", "total_messages": 0}

        first_assistant_index: int | None = None
        for idx, item in enumerate(working_items):
            if item.get("role") == "assistant":
                first_assistant_index = idx
                break
        if first_assistant_index is None:
            return {
                "decline": "no_assistant_message",
                "total_messages": total_messages,
                "first_assistant_index": None,
            }

        eligible_count = total_messages - first_assistant_index
        compactable_by_retention = max(eligible_count - max(retention_window, 0), 0)
        details: dict[str, Any] = {
            "total_messages": total_messages,
            "first_assistant_index": first_assistant_index,
            "eligible_count": eligible_count,
            "compactable_by_retention": compactable_by_retention,
        }
        if compactable_by_retention <= 0:
            # Everything compactable sits inside the retention window: the history
            # is long but almost all of it is tool results ahead of the first
            # assistant message, so nothing is eligible.
            details["decline"] = "retention_window_covers_all_eligible"
            return details

        compact_count = compactable_by_retention
        if isinstance(eviction_window, float):
            compactable_by_eviction = int(total_messages * eviction_window)
            if compactable_by_eviction <= 0 and eviction_window > 0:
                compactable_by_eviction = 1
            compact_count = min(compact_count, max(compactable_by_eviction, 0))
            details["compactable_by_eviction"] = compactable_by_eviction
        details["compact_count"] = compact_count
        details["decline"] = "eviction_window_zero" if compact_count <= 0 else "none"
        return details
    except Exception:  # pragma: no cover - diagnostics must never break logging
        return {"decline": "diagnostic_failed"}


def normalize_occurrence_expected_rows(value: Any) -> tuple[tuple[str, int], ...] | None:
    if not isinstance(value, list) or not value:
        return None
    normalized: list[tuple[str, int]] = []
    seen: set[tuple[str, int]] = set()
    for row in value:
        if not isinstance(row, dict):
            return None
        raw_message_id = row.get("message_id")
        if not isinstance(raw_message_id, str):
            return None
        message_id = raw_message_id.strip()
        message_order = row.get("message_order")
        if (
            not message_id
            or not isinstance(message_order, int)
            or isinstance(message_order, bool)
        ):
            return None
        identity = (message_id, message_order)
        if identity in seen:
            return None
        seen.add(identity)
        normalized.append(identity)
    return tuple(normalized)


def _prompt_occurrence_identity(message: Any) -> tuple[str, int] | None:
    metadata = getattr(message, "metadata", None)
    if not isinstance(metadata, dict):
        return None
    message_id = str(metadata.get("history_message_id") or "").strip()
    message_order = metadata.get("history_message_order")
    if (
        not message_id
        or not isinstance(message_order, int)
        or isinstance(message_order, bool)
    ):
        return None
    return message_id, message_order


def _occurrence_identity_key(metadata: object) -> tuple[str, int] | None:
    if not isinstance(metadata, dict):
        return None
    group = str(metadata.get("recursion_occurrence_group") or "").strip()
    index = metadata.get("recursion_occurrence_index")
    if not group or not isinstance(index, int) or isinstance(index, bool) or index < 0:
        return None
    return group, index


@dataclass(frozen=True, slots=True)
class _CommittedSpan:
    """One immutable proof shared by the original local messages, never provider metadata."""

    digests: tuple[str, ...]
    rows: tuple[tuple[str, int], ...]


_SPAN_ATTRIBUTE = "_kait_committed_compaction_span"
_PROJECTION_END_ATTRIBUTE = "_kait_compaction_projection_end"


@dataclass(frozen=True, slots=True)
class _ProjectionEnd:
    """Local grouping only. Neither a row identity nor evidence of persistence."""


def close_retained_projection(
    messages: Sequence[Message], *, snapshot_id: str, boundary_index: int | None,
) -> None:
    """Record the old producer's end, not the position of the inserted summary.

    A retained suffix can still need verification on the *next* compaction.
    Its tools and inline notices can disappear from an assistant-only view, so
    bind the cut to the last retained assistant, not to a list offset or notice.
    """
    from kait_os_main.core.common.history_compaction import extract_session_compaction_snapshot_id
    from kait_os_main.core.execution.response_processor import ResponseProcessor

    if type(boundary_index) is not int or not 0 <= boundary_index < len(messages) or not snapshot_id:
        return
    marker = messages[boundary_index]
    if (not isinstance(marker, Message) or marker.role != "user"
            or not is_compaction_summary_prompt_message(marker)
            or extract_session_compaction_snapshot_id(marker.metadata) != snapshot_id):
        return
    for index in range(len(messages) - 1, boundary_index, -1):
        message = messages[index]
        if not isinstance(message, Message) or ResponseProcessor._is_runtime_internal_message(message):
            continue
        if message.role == "user" and (is_compaction_summary_prompt_message(message)
                or ResponseProcessor._is_durable_owner_input_boundary_message(message)
                or ResponseProcessor._is_durable_actor_input_boundary_message(message)):
            return
        if message.role == "assistant":
            setattr(message, _PROJECTION_END_ATTRIBUTE, _ProjectionEnd())
            return


def ends_retained_projection(message: Message) -> bool:
    return isinstance(getattr(message, _PROJECTION_END_ATTRIBUTE, None), _ProjectionEnd)


def propagate_projection_end(source: Message, clone: Message) -> None:
    if ends_retained_projection(source):
        setattr(clone, _PROJECTION_END_ATTRIBUTE, getattr(source, _PROJECTION_END_ATTRIBUTE))


def propagate_committed_span(source: Message, clone: Message) -> None:
    proof = getattr(source, _SPAN_ATTRIBUTE, None)
    if isinstance(proof, _CommittedSpan):
        setattr(clone, _SPAN_ATTRIBUTE, proof)


def _span_members(messages: Sequence[Message]) -> list[Message]:
    """Skip context-only insertions, but never bridge a real input or an adopted summary."""
    from kait_os_main.core.execution.response_processor import ResponseProcessor

    return [
        m for m in messages
        if isinstance(m, Message) and not ResponseProcessor._is_runtime_internal_message(m)
        and (
            m.role in {"assistant", "tool"} or is_compaction_summary_prompt_message(m)
            or (m.role == "user" and (
                ResponseProcessor._is_durable_owner_input_boundary_message(m)
                or ResponseProcessor._is_durable_actor_input_boundary_message(m)
            ))
        )
    ]


def committed_span_boundaries(
    messages: Sequence[Message], *, strict: bool = False,
) -> tuple[set[int], dict[int, int]]:
    """Return forbidden endpoint ids and complete local endpoint -> durable cutoff.

    A truncated, reordered or changed block cannot authorize *any* later cut. Do
    not give any member a fictitious row identity, even the last tool: an actual
    trailing plain assistant row can belong to this same local message batch.
    """
    blocked: set[int] = set()
    ends: dict[int, int] = {}
    if not any(isinstance(getattr(m, _SPAN_ATTRIBUTE, None), _CommittedSpan) for m in messages):
        return blocked, ends
    messages = _span_members(messages)
    previous_order = -1
    index = 0
    while index < len(messages):
        proof = getattr(messages[index], _SPAN_ATTRIBUTE, None)
        if not isinstance(proof, _CommittedSpan):
            index += 1
            continue
        end = index + len(proof.digests)
        block = messages[index:end]
        if (
            len(block) != len(proof.digests) or proof.rows[0][1] <= previous_order
            or any(getattr(m, _SPAN_ATTRIBUTE, None) is not proof for m in block)
            or build_compaction_source_message_digests(block) != proof.digests
        ):
            if strict:
                raise ValueError("Summarized source splits, repeats or changes a committed occurrence span")
            blocked.update(id(m) for m in messages[index:])
            break
        blocked.update(id(m) for m in block[:-1])
        previous_order = proof.rows[-1][1]
        ends[id(block[-1])] = previous_order
        index = end
    return blocked, ends


def _embedded_calls(message: Message) -> list[dict[str, Any]]:
    return [
        part for part in (message.content if isinstance(message.content, list) else ())
        if isinstance(part, dict) and str(part.get("type") or "").strip().lower() == "tool_use"
    ]


def _expanded_assistants(messages: list[Message]) -> set[int]:
    # Detect either side of an expansion. A missing assistant key or a shorter
    # call carrier must not route the surviving results to the 1:1 writer.
    expanded: set[int] = set()
    for i, message in enumerate(messages):
        if not isinstance(message, Message) or message.role != "assistant":
            continue
        if isinstance(getattr(message, _SPAN_ATTRIBUTE, None), _CommittedSpan):
            continue
        if (
            (message.tool_calls is not None and not isinstance(message.tool_calls, list))
            or len(message.tool_calls or []) > 1 or len(_embedded_calls(message)) > 1
            or (i + 2 < len(messages) and all(getattr(m, "role", None) == "tool" for m in messages[i + 1:i + 3]))
        ):
            expanded.add(id(message))
    return expanded


def _prove_expansion(
    block: list[Message],
    persisted: dict[tuple[str, int], dict[str, Any]],
    expected: dict[str, tuple[tuple[str, int], ...]],
) -> _CommittedSpan | None:
    from kait_os_main.core.common.content import to_content_parts
    from kait_os_main.core.common.repositories.message_repository_parts.execution.canonical_turn_reconciliation import (
        canonical_turn_row_covers_source_identity,
    )
    from kait_os_main.core.common.tool_turn_repair import tool_call_semantic_signature
    from kait_os_main.core.execution.response_processor import ResponseProcessor

    # Check both carriers *before* canonicalization can filter a missing result,
    # deduplicate a repeated id, or prefer embedded calls over explicit ones.
    offset = 0
    call_groups: set[str] = set()
    batches: dict[str, dict[str, list[str]]] = {}
    while offset < len(block):
        assistant = block[offset]
        if assistant.role != "assistant":
            return None
        if assistant.tool_calls is not None and not isinstance(assistant.tool_calls, list):
            return None
        explicit = [tool_call_semantic_signature(c) for c in assistant.tool_calls or ()]
        embedded = [tool_call_semantic_signature(c) for c in _embedded_calls(assistant)]
        signatures = explicit or embedded
        calls = [s[0] for s in signatures if s is not None]
        if (explicit and embedded and explicit != embedded) or len(set(calls)) != len(signatures):
            return None
        results = block[offset + 1:offset + 1 + len(calls)]
        arrival = [_extract_prompt_tool_result_id(m) for m in results]
        if any(m.role != "tool" for m in results) or len(arrival) != len(calls) or set(arrival) != set(calls):
            return None
        group = (assistant.metadata or {}).get("recursion_occurrence_group")
        if not isinstance(group, str) or not group or group in call_groups:
            return None
        if calls:
            call_groups.add(group)
        if len(calls) > 1:
            batches[group] = {"calls": calls, "results": arrival}
        if any(_occurrence_identity_key(m.metadata) != (group, i) for i, m in enumerate([assistant, *results])):
            return None
        offset += 1 + len(results)

    canonical = ResponseProcessor.build_canonical_turn_transcript(new_messages_for_turn=block)
    identities: list[tuple[str, int]] = []
    groups: dict[str, int] = {}
    for source in canonical:
        key = _occurrence_identity_key(source.get("metadata"))
        if key is None or key not in persisted or key[1] != groups.get(key[0], 0):
            return None
        group, index = key
        rows = expected.get(group, ())
        candidate = persisted[key]
        batch = batches.get(group)
        if batch is not None:
            # Durable pairs follow call order. A different live arrival order
            # needs the same first-row observation on both sides, in addition
            # to full positional and content proof. Older in-order rows can
            # lack this field; a conflicting observation never counts as one.
            for metadata in (source["metadata"], candidate["metadata"]):
                if "recursion_tool_batch" in metadata:
                    if index != 0 or metadata["recursion_tool_batch"] != batch:
                        return None
                elif index == 0 and batch["calls"] != batch["results"]:
                    return None
        if (
            index >= len(rows)
            or not canonical_turn_row_covers_source_identity(source, candidate)
            or [tool_call_semantic_signature(c) for c in source.get("tool_calls") or ()]
            != [tool_call_semantic_signature(c) for c in candidate.get("tool_calls") or ()]
            or to_content_parts(source.get("content")) != to_content_parts(candidate.get("content"))
        ):
            return None
        identities.append(rows[index])
        groups[group] = index + 1
    if (
        not identities or not call_groups.issubset(groups)
        or any(count != len(expected[group]) for group, count in groups.items())
        or len({row_id for row_id, _ in identities}) != len(identities)
        or any(left[1] + 1 != right[1] for left, right in zip(identities, identities[1:], strict=False))
    ):
        return None
    return _CommittedSpan(build_compaction_source_message_digests(block), tuple(identities))


def absorbed_projection_endpoints(
    source: Sequence[Message],
    candidates: Sequence[Message],
    *,
    derive_transcript: Callable[..., Any] | None = None,
) -> set[int]:
    """Find cuts that would separate a plain assistant suffix from its actual call owner."""
    from kait_os_main.core.execution.response_processor import ResponseProcessor

    live = {
        id(m) for m in candidates
        if extract_history_order_from_prompt_message(m) is None and not isinstance(getattr(m, _SPAN_ATTRIBUTE, None), _CommittedSpan)
    }
    blocked: set[int] = set()
    pending: list[dict[str, Any]] = []
    positions: list[int] = []
    for index, message in enumerate(source):
        if not live and not pending:
            break
        in_candidate = id(message) in live
        live.discard(id(message))
        if ResponseProcessor._is_runtime_internal_message(message):
            continue
        if is_compaction_summary_prompt_message(message) or (message.role == "user" and (
            ResponseProcessor._is_durable_owner_input_boundary_message(message)
            or ResponseProcessor._is_durable_actor_input_boundary_message(message)
        )) or (message.role in {"assistant", "tool"} and (
            extract_history_order_from_prompt_message(message) is not None
            or isinstance(getattr(message, _SPAN_ATTRIBUTE, None), _CommittedSpan)
        )):
            pending.clear()
            positions.clear()
            continue
        if message.role != "assistant" or (not in_candidate and not pending):
            continue
        end = index + 1
        while end < len(source) and source[end].role == "tool":
            end += 1
        local = list(source[index:end])
        rows = (
            derive_transcript(message, source_messages=local) if derive_transcript is not None
            else ResponseProcessor.build_canonical_turn_transcript(new_messages_for_turn=local)
        )
        for row in rows or ():
            if row.get("role") == "assistant":
                if not row.get("tool_calls") and not ResponseProcessor._extract_tool_calls_from_content(row.get("content")):
                    if pending or in_candidate:
                        pending.append(row)
                        positions.append(index)
                    continue
                if pending:
                    grouped = ResponseProcessor.group_canonical_assistant_prefix_rows([*pending, row])
                    absorbed = len(pending) + 1 - len(grouped)
                    if absorbed:
                        blocked.update(id(source[i]) for i in range(positions[-absorbed], index))
            pending.clear()
            positions.clear()
        if ends_retained_projection(message):
            pending.clear()
            positions.clear()
    return blocked


def _resolve_expanded_blocks(
    messages: list[Message],
    expanded: set[int],
    persisted: dict[tuple[str, int], dict[str, Any]],
    expected: dict[str, tuple[tuple[str, int], ...]],
) -> tuple[dict[int, _CommittedSpan], set[int]]:
    """Never send members of a many-to-many block through the positional writer."""
    live = _span_members(messages)
    counts = Counter(_occurrence_identity_key(m.metadata) for m in live)
    linked = absorbed_projection_endpoints(live, live)
    foreign_fields = {"history_message_id", "history_message_order", "message_order", "recursion_occurrence_expected_rows"}
    reserved: set[int] = set()
    spans: dict[int, _CommittedSpan] = {}
    block: list[Message] = []
    for i, message in enumerate(live):
        if message.role not in {"assistant", "tool"}:
            continue
        block.append(message)
        if id(message) in linked or (i + 1 < len(live) and live[i + 1].role == "tool"):
            continue
        if any(id(m) in expanded for m in block):
            reserved.update(map(id, block))
            if all(_prompt_occurrence_identity(m) is not None for m in block):
                block = []
                continue
            clean = all(
                counts[_occurrence_identity_key(m.metadata)] == 1
                and getattr(m, _SPAN_ATTRIBUTE, None) is None
                and foreign_fields.isdisjoint(m.metadata or {})
                for m in block
            )
            proof = _prove_expansion(block, persisted, expected) if clean else None
            if proof is None:
                # An explicit stamp after this hole would erase it in orderless-tail derivation.
                reserved.update(map(id, live[i + 1:]))
                break
            for member in block:
                spans[id(member)] = proof
        block = []
    return spans, reserved


@dataclass(frozen=True, slots=True)
class OccurrenceStamp:
    """A write-back for one position in the exact source. No message bodies or raw receipts."""

    index: int
    identity: tuple[str, int] | _CommittedSpan
    expected_rows: tuple[tuple[str, int], ...] = ()

    def apply(self, messages: list[Message]) -> None:
        message = messages[self.index]
        if isinstance(self.identity, _CommittedSpan):
            setattr(message, _SPAN_ATTRIBUTE, self.identity)
            return
        message_id, message_order = self.identity
        message.metadata = {
            **(message.metadata or {}),
            "history_message_id": message_id,
            "history_message_order": message_order,
            "recursion_occurrence_expected_rows": [
                {"message_id": row_id, "message_order": order} for row_id, order in self.expected_rows
            ],
        }


def can_apply_occurrence_stamps(
    messages: list[Message], stamps: tuple[OccurrenceStamp, ...],
    *, source_digests: tuple[str, ...], boundary_index: int,
) -> bool:
    """Validate the entire deferred write set against an already matched prefix."""
    if not isinstance(stamps, tuple) or len(source_digests) > len(messages):
        return False
    if not stamps:
        return True
    previous = -1
    aliases = Counter(map(id, messages))
    rows_by_group: dict[str, tuple[tuple[str, int], ...]] = {}
    spans: dict[int, tuple[_CommittedSpan, list[int]]] = {}
    for stamp in stamps:
        if not isinstance(stamp, OccurrenceStamp) or type(stamp.index) is not int:
            return False
        index = stamp.index
        if not previous < index < len(source_digests):
            return False
        previous = index
        target = messages[index]
        if not isinstance(target, Message) or aliases[id(target)] != 1 or getattr(target, _SPAN_ATTRIBUTE, None) is not None:
            return False
        if isinstance(stamp.identity, _CommittedSpan):
            spans.setdefault(id(stamp.identity), (stamp.identity, []))[1].append(index)
            continue
        key = _occurrence_identity_key(target.metadata)
        rows = stamp.expected_rows
        if (
            key is None or not isinstance(rows, tuple) or key[1] >= len(rows)
            or not isinstance(stamp.identity, tuple) or len(stamp.identity) != 2
            or type(stamp.identity[1]) is not int or rows[key[1]] != stamp.identity
            or any(not isinstance(row, tuple) or len(row) != 2 or not isinstance(row[0], str)
                   or not row[0].strip() or type(row[1]) is not int or row[1] < 0 for row in rows)
            or len(set(rows)) != len(rows) or rows_by_group.setdefault(key[0], rows) != rows
        ):
            return False
    # Context-only insertions can leave gaps. The same proof must still cover
    # exactly its ordered members, with no summary through the middle.
    for proof, positions in spans.values():
        if (positions[0] < boundary_index <= positions[-1]
                or tuple(source_digests[i] for i in positions) != proof.digests):
            return False
    return True


def stamp_persisted_occurrence_identity(
    messages: list[Message] | None,
    coverage_receipts: list[dict[str, object]] | None,
) -> int:
    """Write verified identity immediately for an in-place adoption."""
    if not messages:
        return 0
    stamps = prepare_persisted_occurrence_stamps(messages, coverage_receipts)
    for stamp in stamps:
        stamp.apply(messages)
    return len(stamps)


def prepare_persisted_occurrence_stamps(
    messages: list[Message],
    coverage_receipts: list[dict[str, object]] | None,
) -> tuple[OccurrenceStamp, ...]:
    """Resolve bindings without invalidating a detached bridge's frozen prefix.

    A verified projection coverage receipt aligns every canonical transcript row with
    the chat row that now stores it. A live prompt message that shares a row's
    recursion occurrence identity has therefore been persisted, so it receives the
    same bookkeeping a history reload would give it for 1:1 rows: ``history_message_id``,
    ``history_message_order`` and ``recursion_occurrence_expected_rows``. A later
    compaction then reads the durable order directly instead of re-proving rows whose
    only proof lived inside a previous commit. Receipts that disagree about an
    identity, role mismatches, groups without a persisted expected-row receipt, and
    messages already bound to a different durable identity fail closed and stay
    untouched. Expanded occurrences use an atomic, content-bound span instead of
    pretending a local index is a durable index. Deferred bindings must only be applied
    to this exact, digest-verified source prefix before inserting a summary into it.
    """
    if not isinstance(messages, list) or not messages or not isinstance(coverage_receipts, list):
        return ()

    from kait_os_main.core.common.repositories.message_repository_parts.execution.canonical_turn_reconciliation import (
        require_verified_projection_coverage,
    )

    expanded = _expanded_assistants(messages)
    persisted: dict[tuple[str, int], dict[str, Any]] = {}
    invalid_expansions: set[str] = set()
    identities: dict[tuple[str, int], tuple[str, int, str]] = {}
    conflicted_keys: set[tuple[str, int]] = set()
    expected_rows_by_group: dict[str, tuple[tuple[str, int], ...]] = {}
    conflicted_groups: set[str] = set()

    for receipt in coverage_receipts:
        if not isinstance(receipt, dict):
            continue
        canonical_rows = receipt.get("canonical_turn_transcript")
        persisted_rows = receipt.get("persisted_rows")
        if (
            not isinstance(canonical_rows, list)
            or not isinstance(persisted_rows, list)
            or len(canonical_rows) != len(persisted_rows)
        ):
            continue
        incoming = receipt.get("incoming_row_count")
        verified = False
        if expanded and type(incoming) is int and 0 < incoming <= len(canonical_rows):
            try:
                require_verified_projection_coverage(receipt, require_persisted_rows=True)
            except ValueError:
                verified = False
            else:
                verified = True
        for position, (canonical_row, persisted_row) in enumerate(zip(canonical_rows, persisted_rows, strict=True)):
            if not isinstance(canonical_row, dict) or not isinstance(persisted_row, dict):
                continue
            row_metadata = canonical_row.get("metadata")
            key = _occurrence_identity_key(row_metadata)
            if key is None:
                continue
            message_id = str(persisted_row.get("message_id") or "").strip()
            message_order = persisted_row.get("message_order")
            if not message_id or not isinstance(message_order, int) or isinstance(message_order, bool):
                conflicted_keys.add(key)
                continue
            identity = (message_id, message_order, serialize_compaction_role(canonical_row.get("role")))
            prior = identities.get(key)
            if prior is not None and prior != identity:
                conflicted_keys.add(key)
                continue
            identities[key] = identity

            group = key[0]
            raw_expected_rows = row_metadata.get("recursion_occurrence_expected_rows") if isinstance(row_metadata, dict) else None
            if expanded:
                proof_rows = normalize_occurrence_expected_rows(raw_expected_rows)
                if (
                    not verified or not proof_rows or key[1] >= len(proof_rows)
                    or proof_rows[key[1]] != (message_id, message_order)
                    or not isinstance(persisted_row.get("message_id"), str) or message_order < 0
                    or canonical_row.get("message_id", message_id) != message_id
                    or canonical_row.get("message_order", message_order) != message_order
                    or (("recursion_occurrence_group" in persisted_row or "recursion_occurrence_index" in persisted_row)
                        and _occurrence_identity_key(persisted_row) != key)
                    or (key in persisted and persisted[key] != canonical_row)
                ):
                    invalid_expansions.add(group)
                elif position >= len(canonical_rows) - incoming:
                    persisted[key] = canonical_row
            if raw_expected_rows is None:
                continue
            expected_rows = normalize_occurrence_expected_rows(raw_expected_rows)
            prior_rows = expected_rows_by_group.get(group)
            if expected_rows is None or (prior_rows is not None and prior_rows != expected_rows):
                conflicted_groups.add(group)
                continue
            expected_rows_by_group[group] = expected_rows

    stamps: list[OccurrenceStamp] = []
    spans: dict[int, _CommittedSpan] = {}
    reserved: set[int] = set()
    if expanded:
        invalid_expansions.update(conflicted_groups)
        invalid_expansions.update(group for group, _ in conflicted_keys)
        available = {key: row for key, row in persisted.items() if key[0] not in invalid_expansions}
        try:
            spans, reserved = _resolve_expanded_blocks(messages, expanded, available, expected_rows_by_group)
        except (TypeError, ValueError, AttributeError, KeyError, OverflowError, RecursionError) as exc:
            logger.warning("[SessionCompaction] Cannot bind committed live spans: %s", type(exc).__name__)
            return ()
    for index, message in enumerate(messages):
        if id(message) in spans:
            stamps.append(OccurrenceStamp(index, spans[id(message)]))
            continue
        if id(message) in reserved or getattr(message, _SPAN_ATTRIBUTE, None) is not None:
            continue
        metadata = getattr(message, "metadata", None)
        if not isinstance(metadata, dict):
            continue
        key = _occurrence_identity_key(metadata)
        if key is None or key in conflicted_keys or key[0] in conflicted_groups:
            continue
        identity = identities.get(key)
        expected_rows = expected_rows_by_group.get(key[0])
        if identity is None or expected_rows is None:
            continue
        message_id, message_order, role = identity
        if serialize_compaction_role(getattr(message, "role", None)) != role:
            continue
        current_order = extract_history_order_from_prompt_message(message)
        current_id = str(metadata.get("history_message_id") or "").strip()
        if (current_order is not None and current_order != message_order) or (current_id and current_id != message_id):
            continue
        expected_rows_payload = [
            {"message_id": expected_id, "message_order": expected_order}
            for expected_id, expected_order in expected_rows
        ]
        if (
            current_order == message_order
            and current_id == message_id
            and metadata.get("recursion_occurrence_expected_rows") == expected_rows_payload
        ):
            continue
        stamps.append(OccurrenceStamp(index, (message_id, message_order), expected_rows))
    return tuple(stamps)


def _repair_cutoff_for_recursion_occurrence(
    *,
    working_entries: list[dict[str, Any]],
    cutoff_order: int,
) -> int:
    cutoff_index = next(
        (
            index
            for index, entry in enumerate(working_entries)
            if int(entry["working_order"]) == cutoff_order
        ),
        None,
    )
    if cutoff_index is None:
        return cutoff_order

    cutoff_metadata = getattr(working_entries[cutoff_index]["message"], "metadata", None)
    if not isinstance(cutoff_metadata, dict):
        return cutoff_order
    occurrence_group = str(cutoff_metadata.get("recursion_occurrence_group") or "").strip()
    if not occurrence_group:
        return cutoff_order

    group_indexes = [
        index
        for index, entry in enumerate(working_entries)
        if str(
            (getattr(entry["message"], "metadata", None) or {}).get(
                "recursion_occurrence_group"
            )
            or ""
        ).strip()
        == occurrence_group
    ]
    if not group_indexes:
        return cutoff_order

    safe_pre_group_cutoff = max(
        0,
        int(working_entries[group_indexes[0]]["working_order"]) - 1,
    )
    if group_indexes != list(range(group_indexes[0], group_indexes[-1] + 1)):
        logger.warning(
            "[SessionCompaction] Refused non-contiguous recursion occurrence cutoff repair; "
            "backing off before group: group=%s cutoff=%s safe_cutoff=%s",
            occurrence_group,
            cutoff_order,
            safe_pre_group_cutoff,
        )
        return safe_pre_group_cutoff

    expected_rows: tuple[tuple[str, int], ...] | None = None
    indexed_rows: dict[int, tuple[str, int] | None] = {}
    durable_receipt_rows = 0
    local_unpersisted_rows = 0
    for group_index in group_indexes:
        message = working_entries[group_index]["message"]
        metadata = getattr(message, "metadata", None)
        if not isinstance(metadata, dict):
            return safe_pre_group_cutoff
        raw_expected_rows = metadata.get("recursion_occurrence_expected_rows")
        candidate_expected_rows = normalize_occurrence_expected_rows(raw_expected_rows)
        occurrence_index = metadata.get("recursion_occurrence_index")
        if (
            not isinstance(occurrence_index, int)
            or isinstance(occurrence_index, bool)
            or occurrence_index < 0
            or occurrence_index in indexed_rows
        ):
            return safe_pre_group_cutoff

        if raw_expected_rows is None:
            if _prompt_occurrence_identity(message) is not None:
                return safe_pre_group_cutoff
            local_unpersisted_rows += 1
            identity = None
        else:
            durable_receipt_rows += 1
            identity = _prompt_occurrence_identity(message)
            if candidate_expected_rows is None or identity is None:
                return safe_pre_group_cutoff
            if expected_rows is None:
                expected_rows = candidate_expected_rows
            elif expected_rows != candidate_expected_rows:
                return safe_pre_group_cutoff
        indexed_rows[occurrence_index] = identity

    contiguous_local_indexes = set(indexed_rows) == set(range(len(group_indexes)))
    local_occurrence = local_unpersisted_rows == len(group_indexes)
    durable_occurrence = durable_receipt_rows == len(group_indexes)
    durable_occurrence_matches = bool(
        durable_occurrence
        and expected_rows is not None
        and len(group_indexes) == len(expected_rows)
        and contiguous_local_indexes
        and all(
            indexed_rows[index] == expected_rows[index]
            for index in range(len(expected_rows))
        )
    )
    local_occurrence_matches = bool(
        local_occurrence
        and contiguous_local_indexes
        and working_entries[group_indexes[0]]["role"] == "assistant"
    )
    if not durable_occurrence_matches and not local_occurrence_matches:
        logger.warning(
            "[SessionCompaction] Refused incomplete recursion occurrence cutoff repair; "
            "backing off before group: group=%s cutoff=%s observed_rows=%s expected_rows=%s "
            "durable_receipt_rows=%s local_unpersisted_rows=%s safe_cutoff=%s",
            occurrence_group,
            cutoff_order,
            len(group_indexes),
            len(expected_rows or ()),
            durable_receipt_rows,
            local_unpersisted_rows,
            safe_pre_group_cutoff,
        )
        return safe_pre_group_cutoff

    if group_indexes[-1] <= cutoff_index:
        return cutoff_order

    repaired_cutoff = int(working_entries[group_indexes[-1]]["working_order"])
    logger.info(
        "[SessionCompaction] Repaired auto cutoff for recursion occurrence atomicity: "
        "group=%s %s -> %s",
        occurrence_group,
        cutoff_order,
        repaired_cutoff,
    )
    return repaired_cutoff


def repair_auto_cutoff_for_tool_turn_boundary(
    *,
    history_window: list[Any],
    cutoff_order: int,
) -> int:
    if cutoff_order <= 0 or not history_window:
        return cutoff_order

    working_entries = _compaction_working_entries(history_window)
    if not working_entries:
        return cutoff_order

    cutoff_order = _repair_cutoff_for_recursion_occurrence(
        working_entries=working_entries,
        cutoff_order=cutoff_order,
    )
    if cutoff_order <= 0:
        return cutoff_order

    next_working_index: int | None = None
    for idx, entry in enumerate(working_entries):
        if int(entry["working_order"]) > cutoff_order:
            next_working_index = idx
            break
    if next_working_index is None:
        return cutoff_order

    next_entry = working_entries[next_working_index]
    if next_entry["role"] != "tool":
        return cutoff_order

    assistant_index: int | None = None
    for prev_idx in range(next_working_index - 1, -1, -1):
        prev_entry = working_entries[prev_idx]
        prev_role = str(prev_entry["role"])
        if prev_role == "assistant" and prompt_message_has_tool_calls(prev_entry["message"]):
            assistant_index = prev_idx
            break
        if prev_role == "user":
            break

    if assistant_index is None:
        logger.info(
            "[SessionCompaction] Auto cutoff repair could not recover a matching tool call; disabling compaction for this turn."
        )
        return 0

    assistant_message = working_entries[assistant_index]["message"]
    expected_tool_call_ids = _extract_prompt_tool_call_ids(assistant_message)
    observed_tool_result_ids: set[str] = set()
    tool_block_end_index = assistant_index
    for idx in range(assistant_index + 1, len(working_entries)):
        entry = working_entries[idx]
        if entry["role"] != "tool":
            break
        tool_block_end_index = idx
        tool_result_id = _extract_prompt_tool_result_id(entry["message"])
        if tool_result_id:
            observed_tool_result_ids.add(tool_result_id)

    if expected_tool_call_ids and not expected_tool_call_ids.issubset(observed_tool_result_ids):
        logger.info(
            "[SessionCompaction] Auto cutoff repair found an open tool turn; disabling compaction for this turn: missing_tool_results=%s",
            sorted(expected_tool_call_ids - observed_tool_result_ids),
        )
        return 0

    repaired_cutoff = int(working_entries[tool_block_end_index]["working_order"])
    if repaired_cutoff != cutoff_order:
        logger.info(
            "[SessionCompaction] Repaired auto cutoff for leading tool result: %s -> %s",
            cutoff_order,
            repaired_cutoff,
        )
    return repaired_cutoff


def is_compaction_summary_prompt_message(message: Message) -> bool:
    if not has_runtime_owned_session_compaction_summary_provenance(message):
        return False
    metadata = getattr(message, "metadata", None)
    if not is_compaction_summary_payload(
        metadata=metadata,
        content=getattr(message, "content", None),
    ):
        return False
    if getattr(message, "role", None) != "user":
        message.role = "user"
    return True


def inject_summary_into_prompt_messages(
    *,
    messages: list[Message],
    compacted_messages: list[Message],
    summary_cutoff_order: int,
    summary_for_model: str,
    original_user_prompt: str | None,
    origin_request: CompactionOriginRequest | dict[str, Any] | None = None,
    preserved_state: dict[str, Any] | None = None,
    marker_id: UUID,
    created_at: datetime,
    compaction_mode: str = COMPACTION_MODE_AUTO,
    active_prompt_compaction_count: int | None = None,
) -> int:
    if not messages or not compacted_messages:
        return 0
    compacted_message_ids = {id(message) for message in compacted_messages}
    if not compacted_message_ids:
        return 0

    compacted_count = 0
    insertion_index: int | None = None
    for index, msg in enumerate(messages):
        if is_compaction_summary_prompt_message(msg):
            continue
        should_compact = id(msg) in compacted_message_ids
        if should_compact:
            compacted_count += 1
            insertion_index = index + 1
    if compacted_count <= 0 or insertion_index is None:
        return 0

    summary_message = Message(
        role="user",
        content=build_compaction_summary_content_parts(
            str(summary_for_model or "").strip(),
            original_user_prompt=original_user_prompt,
            origin_request=origin_request,
            preserved_state=preserved_state,
        ),
        metadata=build_compaction_summary_payload_metadata(
            mode=compaction_mode,
            cutoff_order=summary_cutoff_order,
            snapshot_id=str(marker_id),
            active_prompt_compaction_count=active_prompt_compaction_count,
        ),
    )
    summary_message = mark_runtime_owned_session_compaction_summary(summary_message)
    messages.insert(insertion_index, summary_message)
    return compacted_count


__all__ = [
    "absorbed_projection_endpoints",
    "close_retained_projection",
    "committed_span_boundaries",
    "ends_retained_projection",
    "propagate_committed_span",
    "propagate_projection_end",
    "compute_auto_compaction_bounds",
    "extract_history_order_from_prompt_message",
    "inject_summary_into_prompt_messages",
    "is_compaction_summary_prompt_message",
    "prompt_message_has_tool_calls",
    "repair_auto_cutoff_for_tool_turn_boundary",
    "serialize_compaction_role",
    "should_force_full_recovery_compaction",
    "should_refresh_active_summary_compaction",
    "should_require_post_summary_tail_for_active_refresh",
    "OccurrenceStamp",
    "can_apply_occurrence_stamps",
    "prepare_persisted_occurrence_stamps",
    "stamp_persisted_occurrence_identity",
    "summarize_compaction_roles",
]
