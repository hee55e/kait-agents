from __future__ import annotations

import logging
from typing import Any

from kait_os_main.core.common.session_compaction_provenance import (
    has_runtime_owned_session_compaction_summary_provenance,
    propagate_runtime_owned_session_compaction_summary_provenance,
)
from kait_os_main.core.common.session_compaction_summary_prompt import (
    is_compaction_summary_payload,
)
from kait_os_main.core.common.tool_turn_repair import repair_canonical_tool_turn_transcript
from kait_os_main.utils.json_utils import clone_json_value

logger = logging.getLogger(__name__)

def _extract_metadata(entry: dict[str, Any]) -> dict[str, Any]:
    metadata = entry.get("message_metadata")
    if not isinstance(metadata, dict):
        metadata = entry.get("metadata")
    return metadata if isinstance(metadata, dict) else {}


def extract_message_order(entry: dict[str, Any]) -> int | None:
    raw_value = entry.get("message_order")
    if isinstance(raw_value, bool):
        return None
    if isinstance(raw_value, int):
        return raw_value
    try:
        return int(raw_value)
    except (TypeError, ValueError):
        return None


def _extract_entry_role(entry: dict[str, Any]) -> str:
    role = str(entry.get("role") or entry.get("sender_type") or "").strip().lower()
    if role in {"assistant", "ai"}:
        return "assistant"
    if role == "tool":
        return "tool"
    if role == "system":
        return "system"
    return "user"


def _entry_has_tool_calls(entry: dict[str, Any]) -> bool:
    tool_calls = entry.get("tool_calls")
    if isinstance(tool_calls, list) and len(tool_calls) > 0:
        return True
    # Also check content array for embedded tool_use parts (Anthropic content-block format)
    content = entry.get("content")
    if isinstance(content, list):
        for part in content:
            if isinstance(part, dict) and str(part.get("type") or "").strip().lower() == "tool_use":
                return True
    return False


def _extract_tool_call_ids(entry: dict[str, Any]) -> set[str]:
    tool_call_ids: set[str] = set()
    raw_tool_calls = entry.get("tool_calls")
    if isinstance(raw_tool_calls, list):
        for tool_call in raw_tool_calls:
            if not isinstance(tool_call, dict):
                continue
            tool_call_id = tool_call.get("id") or tool_call.get("tool_call_id") or tool_call.get("tool_use_id")
            if isinstance(tool_call_id, str) and tool_call_id.strip():
                tool_call_ids.add(tool_call_id.strip())
    # Also extract IDs from embedded tool_use content parts
    content = entry.get("content")
    if isinstance(content, list):
        for part in content:
            if not isinstance(part, dict):
                continue
            if str(part.get("type") or "").strip().lower() != "tool_use":
                continue
            tool_call_id = part.get("id") or part.get("tool_call_id") or part.get("tool_use_id")
            if isinstance(tool_call_id, str) and tool_call_id.strip():
                tool_call_ids.add(tool_call_id.strip())
    return tool_call_ids


def _extract_tool_result_id(entry: dict[str, Any]) -> str | None:
    tool_call_id = entry.get("tool_call_id")
    if isinstance(tool_call_id, str) and tool_call_id.strip():
        return tool_call_id.strip()
    return None


def _normalize_tool_call_id(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    return text[5:] if text.startswith("call_") else text


def extract_session_compaction_snapshot_id(metadata: Any) -> str | None:
    if not isinstance(metadata, dict):
        return None
    snapshot_id = str(metadata.get("session_compaction_snapshot_id") or "").strip()
    return snapshot_id or None


def is_completed_session_compaction_summary_entry(entry: dict[str, Any]) -> bool:
    if not has_runtime_owned_session_compaction_summary_provenance(entry):
        return False
    metadata = _extract_metadata(entry)
    if not is_compaction_summary_payload(
        metadata=metadata,
        content=entry.get("content"),
    ):
        return False

    snapshot_id = str(extract_session_compaction_snapshot_id(metadata) or "").strip()
    if not snapshot_id:
        return False
    return True


def find_latest_completed_session_compaction_summary(
    history: list[dict[str, Any]],
) -> tuple[int, dict[str, Any] | None]:
    boundary_index = -1
    boundary_entry: dict[str, Any] | None = None
    for idx, entry in enumerate(history):
        if not isinstance(entry, dict):
            continue
        if not is_completed_session_compaction_summary_entry(entry):
            continue
        boundary_index = idx
        boundary_entry = entry
    return boundary_index, boundary_entry


def has_completed_session_compaction_boundary(history: list[dict[str, Any]]) -> bool:
    boundary_index, _ = find_latest_completed_session_compaction_summary(history)
    return boundary_index >= 0


def has_completed_session_compaction_boundary_before_index(
    history: list[dict[str, Any]],
    *,
    before_index: int,
) -> bool:
    if before_index <= 0:
        return False
    return has_completed_session_compaction_boundary(history[:before_index])


def _resolve_projection_repair_tool_call_entry(
    history: list[dict[str, Any]],
    *,
    before_index: int,
) -> dict[str, Any] | None:
    for idx in range(before_index, -1, -1):
        entry = history[idx]
        if not isinstance(entry, dict):
            continue
        if is_completed_session_compaction_summary_entry(entry):
            continue
        role = _extract_entry_role(entry)
        if role == "assistant" and _entry_has_tool_calls(entry):
            return clone_json_value(entry)
        if role == "user":
            break
    return None


def _resolve_model_projection_repair(
    history: list[dict[str, Any]],
    *,
    tail_entries: list[tuple[int, dict[str, Any]]],
) -> list[dict[str, Any]]:
    if not tail_entries:
        return []

    first_tail_index, first_tail_entry = tail_entries[0]
    first_tail_role = _extract_entry_role(first_tail_entry)
    if first_tail_role == "assistant" and _entry_has_tool_calls(first_tail_entry):
        expected_tool_call_ids = _extract_tool_call_ids(first_tail_entry)
        matched_tool_call_ids: set[str] = set()
        safe_start = len(history)
        for idx, entry in tail_entries[1:]:
            role = _extract_entry_role(entry)
            if role == "tool":
                tool_call_id = _extract_tool_result_id(entry)
                if tool_call_id:
                    matched_tool_call_ids.add(tool_call_id)
                continue
            safe_start = idx
            break

        if not expected_tool_call_ids or expected_tool_call_ids.issubset(matched_tool_call_ids):
            return []

        logger.info(
            "[HistoryCompaction] Repairing dangling assistant tool turn at boundary: missing_tool_results=%s next_safe_role_index=%s",
            sorted(expected_tool_call_ids - matched_tool_call_ids),
            safe_start,
        )
        return []

    if first_tail_role != "tool":
        return []

    tool_call_entry = _resolve_projection_repair_tool_call_entry(
        history,
        before_index=first_tail_index - 1,
    )
    if tool_call_entry is not None:
        return [tool_call_entry]

    logger.info(
        "[HistoryCompaction] Repairing leading orphan tool result at boundary with synthetic assistant anchor: index=%s",
        first_tail_index,
    )
    return []


def extract_session_compaction_cutoff_order(entry: dict[str, Any]) -> int | None:
    metadata = _extract_metadata(entry)
    raw = metadata.get("session_compaction_cutoff_order")
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def project_history_for_model(history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not history:
        return []
    boundary_index, boundary_entry = find_latest_completed_session_compaction_summary(history)
    if boundary_index < 0 or boundary_entry is None:
        return list(history)

    cutoff_order = extract_session_compaction_cutoff_order(boundary_entry)
    tail_entries: list[tuple[int, dict[str, Any]]] = []
    if isinstance(cutoff_order, int):
        for index, entry in enumerate(history):
            if index == boundary_index or not isinstance(entry, dict):
                continue
            if is_completed_session_compaction_summary_entry(entry):
                continue

            order = extract_message_order(entry)
            if isinstance(order, int):
                if order <= cutoff_order:
                    if index > boundary_index:
                        logger.info(
                            "[HistoryCompaction] Expelled pre-compaction entry from projected window: "
                            "message_order=%s cutoff_order=%s role=%s",
                            order,
                            cutoff_order,
                            _extract_entry_role(entry),
                        )
                    continue
                tail_entries.append((index, entry))
                continue

            # Missing-order rows that were physically appended after the summary keep their
            # established behavior. Pre-summary recovery is intentionally limited to explicit
            # durable orders above the logical cutoff.
            if index > boundary_index:
                tail_entries.append((index, entry))
    else:
        tail_entries = [
            (index, entry)
            for index, entry in enumerate(history[boundary_index + 1 :], start=boundary_index + 1)
            if isinstance(entry, dict)
        ]

    repair_rows = _resolve_model_projection_repair(
        history,
        tail_entries=tail_entries,
    )
    projected = [entry for _index, entry in tail_entries]

    # Repair-row coherence guard: if the cutoff expulsion removed all the tool results that the
    # repair_row was anchoring (e.g. journal-recovered tool results carried stale message_orders
    # that fell inside the compaction window), the repair_row has nothing to anchor and would
    # produce a dangling assistant+tool_calls with no following tool results.  Drop it.
    if repair_rows:
        first_live_role: str | None = None
        for entry in projected:
            if isinstance(entry, dict):
                first_live_role = _extract_entry_role(entry)
                break
        if first_live_role != "tool":
            logger.info(
                "[HistoryCompaction] Dropping repair_rows: projected window no longer starts "
                "with tool results after cutoff expulsion (first_live_role=%s)",
                first_live_role,
            )
            repair_rows = []

    # Do not drop dangling assistant/tool segments here. Model-visible repair is
    # contract-preserving: missing tool results become synthetic error tool rows,
    # and orphan tool rows receive synthetic assistant anchors.
    projected = list(projected)

    repaired_tail = repair_canonical_tool_turn_transcript(
        [*repair_rows, *projected],
        reason="history_compaction_model_projection_tool_turn_repaired",
    )
    result = [boundary_entry, *repaired_tail]

    # Invariant check: after projection, no raw tool message whose order is at or below the
    # cutoff should survive (repair_rows that resurrect a pre-cutoff assistant call for an
    # orphaned tool result are intentionally exempt — they carry tool_calls, not tool results).
    if isinstance(cutoff_order, int):
        for entry in result:
            if entry is boundary_entry:
                continue
            order = extract_message_order(entry)
            if isinstance(order, int) and order <= cutoff_order and _extract_entry_role(entry) == "tool":
                logger.warning(
                    "[HistoryCompaction] INVARIANT VIOLATION: pre-compaction tool message survived "
                    "projection: message_order=%s cutoff_order=%s",
                    order,
                    cutoff_order,
                )

    return result


def _extract_prompt_message_metadata(message: Any) -> dict[str, Any]:
    metadata = getattr(message, "metadata", None)
    return dict(metadata) if isinstance(metadata, dict) else {}


def _normalize_prompt_message_metadata_for_projection(message: Any, *, index: int) -> dict[str, Any]:
    metadata = _extract_prompt_message_metadata(message)
    if not is_compaction_summary_payload(metadata=metadata, content=getattr(message, "content", None)):
        return metadata
    _ = index
    return metadata


def extract_prompt_message_role(message: Any) -> str:
    role = str(getattr(message, "role", "") or "").strip().lower()
    if role in {"assistant", "ai"}:
        return "assistant"
    if role == "tool":
        return "tool"
    if role == "system":
        return "system"
    return "user"


def _derive_prompt_message_order_from_occurrence(metadata: dict[str, Any]) -> int | None:
    """Recover a row's durable order from its own persisted occurrence receipt.

    A live prompt message can lose ``history_message_order`` while its occurrence
    receipt (``recursion_occurrence_expected_rows``) still names the row's durable
    ``(message_id, message_order)`` at ``recursion_occurrence_index``. Without this
    derivation the projection treats such a row as an orderless live tail and keeps
    it past the cutoff, while the durable re-render expels it — the two windows then
    diverge at the summary row and the provider cache prefix is cut there.
    """
    index = metadata.get("recursion_occurrence_index")
    if not isinstance(index, int) or isinstance(index, bool) or index < 0:
        return None
    group = str(metadata.get("recursion_occurrence_group") or "").strip()
    if not group:
        return None
    expected_rows = metadata.get("recursion_occurrence_expected_rows")
    if not isinstance(expected_rows, list) or index >= len(expected_rows):
        return None
    row = expected_rows[index]
    if not isinstance(row, dict):
        return None
    row_id = str(row.get("message_id") or "").strip()
    order = row.get("message_order")
    if not row_id or not isinstance(order, int) or isinstance(order, bool):
        return None
    current_id = str(metadata.get("history_message_id") or "").strip()
    if current_id and current_id != row_id:
        return None
    return order


def _extract_prompt_message_order(message: Any) -> int | None:
    metadata = _extract_prompt_message_metadata(message)
    raw_value = metadata.get("history_message_order")
    if raw_value is None:
        raw_value = metadata.get("message_order")
    if isinstance(raw_value, bool):
        return None
    if isinstance(raw_value, int):
        return raw_value
    try:
        return int(raw_value)
    except (TypeError, ValueError):
        return _derive_prompt_message_order_from_occurrence(metadata)


def _is_synthetic_tool_result_repair_row(row: dict[str, Any]) -> bool:
    if _extract_entry_role(row) != "tool":
        return False
    metadata = row.get("metadata") if isinstance(row.get("metadata"), dict) else row.get("message_metadata")
    if not isinstance(metadata, dict):
        return False
    return bool(metadata.get("synthetic_tool_result"))


def _collect_prompt_projection_drop_ref_indices(projected_rows: list[dict[str, Any]]) -> set[int]:
    """Return prompt message indexes that row-level repair proved dangling.

    Row projection is a history/recovery owner and may synthesize tool results to
    keep the durable transcript provider-valid. Prompt projection is a raw
    Message-list owner: it must not materialize those synthetic closures as if
    the model had observed a real tool turn. When row projection inserts a
    synthetic tool result for an original assistant tool call, drop that
    assistant from the prompt projection and leave any real tool rows to the
    final sanitizer/repair owner.
    """
    drop_ref_indices: set[int] = set()
    pending_assistant_ref: int | None = None
    for row in projected_rows:
        if not isinstance(row, dict):
            continue
        role = _extract_entry_role(row)
        if role == "assistant":
            raw_index = row.get("__prompt_ref_index")
            pending_assistant_ref = raw_index if isinstance(raw_index, int) and _entry_has_tool_calls(row) else None
            continue
        if role == "tool":
            if pending_assistant_ref is not None and _is_synthetic_tool_result_repair_row(row):
                drop_ref_indices.add(pending_assistant_ref)
            continue
        pending_assistant_ref = None
    return drop_ref_indices


def project_prompt_messages_for_model(messages: list[Any]) -> list[Any]:
    if not messages:
        return []

    leading_system_messages: list[Any] = []
    body_start = 0
    while body_start < len(messages) and extract_prompt_message_role(messages[body_start]) == "system":
        leading_system_messages.append(messages[body_start])
        body_start += 1

    prompt_rows: list[dict[str, Any]] = []
    for index, message in enumerate(messages[body_start:], start=body_start):
        role = extract_prompt_message_role(message)
        normalized_metadata = _normalize_prompt_message_metadata_for_projection(message, index=index)
        prompt_row = {
            "role": role,
            "sender_type": role,
            "content": getattr(message, "content", None),
            "message_metadata": normalized_metadata,
            "tool_calls": getattr(message, "tool_calls", None),
            "tool_call_id": getattr(message, "tool_call_id", None),
            "message_order": _extract_prompt_message_order(message),
            "__prompt_ref_index": index,
        }
        prompt_rows.append(
            propagate_runtime_owned_session_compaction_summary_provenance(
                message,
                prompt_row,
            )
        )

    projected_rows = project_history_for_model(prompt_rows)
    drop_ref_indices = _collect_prompt_projection_drop_ref_indices(projected_rows)
    projected_messages: list[Any] = list(leading_system_messages)
    seen_indices: set[int] = set()
    for row in projected_rows:
        if not isinstance(row, dict):
            continue
        raw_index = row.get("__prompt_ref_index")
        if isinstance(raw_index, int):
            if raw_index < 0 or raw_index >= len(messages) or raw_index in seen_indices or raw_index in drop_ref_indices:
                continue
            projected_messages.append(messages[raw_index])
            seen_indices.add(raw_index)
            continue
        # Prompt projection intentionally does not materialize row-level synthetic
        # repair rows.  Durable history projection owns synthetic closure; the
        # provider-call path runs sanitize_message_history after prompt projection
        # and can repair any preserved orphan tool result from actual facts.
        continue
    return projected_messages


def _strip_projection_ref_keys(entry: dict[str, Any]) -> dict[str, Any]:
    cleaned = clone_json_value(entry)
    if not isinstance(cleaned, dict):
        return entry
    cleaned.pop("__local_ref_index", None)
    cleaned.pop("__global_ref_index", None)
    return propagate_runtime_owned_session_compaction_summary_provenance(entry, cleaned)


def project_history_for_model_by_session(history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not history:
        return []

    per_session_entries: dict[str, list[tuple[int, dict[str, Any]]]] = {}
    for global_index, entry in enumerate(history):
        if not isinstance(entry, dict):
            continue
        session_id = str(entry.get("session_id") or "").strip()
        if not session_id:
            continue
        per_session_entries.setdefault(session_id, []).append((global_index, entry))

    if not per_session_entries:
        return list(history)

    boundary_insertions: dict[int, dict[str, Any]] = {}
    repair_insertions: dict[int, list[dict[str, Any]]] = {}
    removed_indices: set[int] = set()
    for session_entries in per_session_entries.values():
        local_history: list[dict[str, Any]] = []
        for local_index, (global_index, entry) in enumerate(session_entries):
            decorated_entry = clone_json_value(entry)
            if not isinstance(decorated_entry, dict):
                continue
            decorated_entry = propagate_runtime_owned_session_compaction_summary_provenance(
                entry,
                decorated_entry,
            )
            decorated_entry["__local_ref_index"] = local_index
            decorated_entry["__global_ref_index"] = global_index
            local_history.append(decorated_entry)

        if not local_history:
            continue

        boundary_index, boundary_entry = find_latest_completed_session_compaction_summary(local_history)
        if boundary_index < 0 or boundary_entry is None:
            continue

        boundary_local_ref = boundary_entry.get("__local_ref_index")
        if not isinstance(boundary_local_ref, int):
            continue
        boundary_global_index = session_entries[boundary_local_ref][0]
        projected_local = project_history_for_model(local_history)

        boundary_output: dict[str, Any] | None = None
        repair_rows: list[dict[str, Any]] = []
        surviving_post_boundary_local_refs: set[int] = set()
        for row in projected_local:
            if not isinstance(row, dict):
                continue
            local_ref = row.get("__local_ref_index")
            if not isinstance(local_ref, int):
                continue
            stripped_row = _strip_projection_ref_keys(row)
            if local_ref == boundary_local_ref and is_completed_session_compaction_summary_entry(row):
                boundary_output = stripped_row
                continue
            if local_ref < boundary_local_ref:
                repair_rows.append(stripped_row)
                continue
            surviving_post_boundary_local_refs.add(local_ref)

        if boundary_output is None:
            boundary_output = _strip_projection_ref_keys(boundary_entry)
        boundary_insertions[boundary_global_index] = boundary_output
        if repair_rows:
            repair_insertions[boundary_global_index] = repair_rows

        removed_indices.update(global_index for global_index, _ in session_entries[:boundary_local_ref])
        for local_ref, (global_index, _entry) in enumerate(session_entries):
            if local_ref <= boundary_local_ref:
                continue
            if local_ref not in surviving_post_boundary_local_refs:
                removed_indices.add(global_index)

    if not boundary_insertions and not removed_indices and not repair_insertions:
        return list(history)

    projected: list[dict[str, Any]] = []
    for global_index, entry in enumerate(history):
        boundary_entry = boundary_insertions.get(global_index)
        if boundary_entry is not None:
            projected.append(boundary_entry)
            projected.extend(clone_json_value(repair_insertions.get(global_index, [])))
            continue
        if global_index in removed_indices:
            continue
        projected.append(entry)
    return projected


def resolve_compaction_cutoff_order(history: list[dict[str, Any]]) -> int | None:
    visible_history = project_history_for_model(history)
    orders = [
        order
        for order in (extract_message_order(entry) for entry in visible_history)
        if isinstance(order, int)
    ]
    if not orders:
        return None
    return max(orders)


__all__ = [
    "extract_session_compaction_cutoff_order",
    "extract_session_compaction_snapshot_id",
    "find_latest_completed_session_compaction_summary",
    "has_completed_session_compaction_boundary",
    "has_completed_session_compaction_boundary_before_index",
    "is_completed_session_compaction_summary_entry",
    "project_history_for_model",
    "project_prompt_messages_for_model",
    "project_history_for_model_by_session",
    "resolve_compaction_cutoff_order",
]
