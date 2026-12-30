from __future__ import annotations

import json
import logging
import time
from inspect import Parameter, signature
from typing import Any, Mapping
from uuid import UUID

from sqlalchemy import select

from kait_os_main.core.common.content import ensure_ucf, has_visible_content, to_content_parts
from kait_os_main.core.common.history_compaction import (
    extract_message_order,
    extract_session_compaction_cutoff_order,
    is_completed_session_compaction_summary_entry,
)
from kait_os_main.core.common.message_actor import (
    DIRECT_CALLING_AI_DELEGATE_SOURCE,
    DIRECT_CALLING_AI_STEERING_SOURCE,
    derive_sender_name_from_actor,
    is_inline_background_task_fact,
    is_non_final_actor_boundary_metadata,
    resolve_trusted_direct_calling_ai_actor,
)
from kait_os_main.core.common.metadata_persistence import dedupe_transcript_authoritative_metadata
from kait_os_main.core.common.observability import emit_execution_trace
from kait_os_main.core.common.path_usage_observability import record_path_usage
from kait_os_main.core.common.session_compaction_provenance import (
    has_canonical_persisted_compaction_summary_identity,
    mark_runtime_owned_session_compaction_summary,
    propagate_runtime_owned_session_compaction_summary_provenance,
)
from kait_os_main.core.common.session_compaction_summary_prompt import (
    CompactionOriginRequest,
    build_compaction_summary_content_parts,
    extract_compaction_origin_request_from_summary_content,
    is_compaction_summary_payload,
    is_eligible_preserved_compaction_origin_request,
    normalize_compaction_summary_body_text,
    normalize_compaction_summary_content_parts,
    normalize_compaction_summary_payload_metadata,
)
from kait_os_main.core.common.session_history_render_segments import build_ordered_history_render_segments
from kait_os_main.core.common.tool_content_authority import metadata_has_model_projection_tool_content_authority
from kait_os_main.core.common.tool_turn_repair import tool_call_semantic_signature
from kait_os_main.core.runtime.service_ports import augment_session_history_with_journal_recovery
from kait_os_main.crud.execution import crud_execution_event_journal
from kait_os_main.db_models.models import ChatMessage, ExecutionState
from kait_os_main.utils.json_utils import clone_json_value, safe_json_dumps

logger = logging.getLogger(__name__)
observability_logger = logging.getLogger("kait_os_main.history.read_model.observability")

_HISTORY_READ_WARN_MS = 150.0
_TURN_BOUNDARY_EXPANSION_BATCH_SIZE = 128
_MODEL_CONTEXT_HISTORY_SAFE_FALLBACK_LIMIT = 256
_TERMINAL_PARENT_WORKER_FACT_CONTINUATION_SOURCE = "worker_fact_terminal_parent_continuation"
_TERMINAL_PARENT_WORKER_FACT_CONTINUATION_METADATA_KEY = "worker_fact_terminal_parent_continuation"
_LEGACY_CONTINUATION_EXECUTION_IDENTITY_SOURCES = frozenset(
    {
        "goal_continuation",
        _TERMINAL_PARENT_WORKER_FACT_CONTINUATION_SOURCE,
    }
)

_COMPACTION_SUMMARY_LINEAGE_CANDIDATE_LIMIT = 32
_COMPACTION_SUMMARY_LINEAGE_ROW_LIMIT = 256

_PROVISIONAL_ASSISTANT_STREAM_PROGRESS_CHECKPOINT_KIND = (
    "provisional_assistant_stream_progress_checkpoint"
)
_CONVERSATION_STREAM_PROGRESS_CHECKPOINT_SOURCE = (
    "conversation_stream_progress_checkpoint"
)
_ASSISTANT_RESPONSE_FINALITY_KEY = "assistant_response_finality"


def _normalize_model_context_fallback_limit(value: int | None) -> int:
    if isinstance(value, bool):
        return _MODEL_CONTEXT_HISTORY_SAFE_FALLBACK_LIMIT
    try:
        parsed = int(value) if value is not None else _MODEL_CONTEXT_HISTORY_SAFE_FALLBACK_LIMIT
    except (TypeError, ValueError):
        return _MODEL_CONTEXT_HISTORY_SAFE_FALLBACK_LIMIT
    return max(1, min(parsed, 1000))


def _callable_supports_keyword(callable_obj: Any, keyword: str) -> bool:
    try:
        parameters = signature(callable_obj).parameters
    except (TypeError, ValueError):
        return False
    if any(parameter.kind == Parameter.VAR_KEYWORD for parameter in parameters.values()):
        return True
    return keyword in parameters


def _exclude_durable_message_occurrence(
    messages: list[Any],
    exclude_message_id: UUID | str | None,
) -> list[Any]:
    if exclude_message_id in (None, ""):
        return messages
    excluded = str(exclude_message_id)
    return [
        message
        for message in messages
        if str(
            message.get("message_id")
            if isinstance(message, dict)
            else getattr(message, "message_id", "")
        )
        != excluded
    ]


# Session history read-model owner.
# Repository remains persistence/query owner; turn-boundary shaping, read recovery,
# and display-count semantics live here.
# quality-gate: srp-review because=history render tape projection is delegated to session_history_render_segments.py; this file only wires the read-model field for /conversation/history compatibility.


def has_canonical_turn_transcript(metadata: dict[str, Any] | None) -> bool:
    if not isinstance(metadata, dict):
        return False
    transcript = metadata.get("canonical_turn_transcript")
    return isinstance(transcript, list) and len(transcript) > 0


def normalize_history_trace_value(value: Any) -> str | None:
    if value in (None, ""):
        return None
    normalized = str(value).strip()
    return normalized or None


def is_terminal_parent_worker_fact_continuation_metadata(metadata: dict[str, Any] | None) -> bool:
    if not isinstance(metadata, dict):
        return False
    source = str(metadata.get("source") or "").strip()
    if source == _TERMINAL_PARENT_WORKER_FACT_CONTINUATION_SOURCE:
        return True
    continuation = metadata.get(_TERMINAL_PARENT_WORKER_FACT_CONTINUATION_METADATA_KEY)
    if isinstance(continuation, dict):
        return True
    actor = metadata.get("actor")
    if isinstance(actor, dict):
        origin = str(actor.get("origin") or "").strip()
        if origin == _TERMINAL_PARENT_WORKER_FACT_CONTINUATION_SOURCE:
            return True
    return False


def extract_terminal_parent_worker_fact_continuation_execution_id(metadata: dict[str, Any] | None) -> str | None:
    if not isinstance(metadata, dict):
        return None
    continuation = metadata.get(_TERMINAL_PARENT_WORKER_FACT_CONTINUATION_METADATA_KEY)
    if not isinstance(continuation, dict):
        return None
    return (
        normalize_history_trace_value(continuation.get("continuation_execution_id"))
        or normalize_history_trace_value(continuation.get("execution_id"))
    )


def extract_history_row_metadata(row: Any) -> dict[str, Any]:
    if isinstance(row, dict):
        metadata = row.get("message_metadata")
        if isinstance(metadata, dict):
            return metadata
        metadata = row.get("metadata")
        return metadata if isinstance(metadata, dict) else {}
    metadata = getattr(row, "message_metadata", None)
    return metadata if isinstance(metadata, dict) else {}


def extract_history_row_role(row: Any) -> str:
    if isinstance(row, dict):
        role = str(row.get("role") or "").strip().lower()
        sender_type = str(row.get("sender_type") or "").strip().lower()
    else:
        role = str(getattr(row, "role", "") or "").strip().lower()
        sender_type = str(getattr(row, "sender_type", "") or "").strip().lower()
    if role:
        return role
    if sender_type in {"assistant", "ai"}:
        return "assistant"
    if sender_type in {"tool", "function"}:
        return "tool"
    if sender_type == "system":
        return "system"
    if sender_type == "user":
        return "user"
    return sender_type or "unknown"


def is_synthetic_schedule_trigger_wake_history_row(row: Any) -> bool:
    """Classify prior scheduled self-wake input that must not consume model history.

    Durable storage remains untouched. The explicit producer provenance keeps this
    boundary narrow: legacy owner rows and non-schedule trigger source data remain.
    """

    if extract_history_row_role(row) != "user":
        return False
    metadata = extract_history_row_metadata(row)
    actor = metadata.get("actor") if isinstance(metadata.get("actor"), dict) else {}
    return bool(
        str(metadata.get("source") or "").strip().lower() in {"trigger", "trigger_runtime_wake"}
        and str(metadata.get("trigger_type") or "").strip().lower() == "schedule"
        and metadata.get("synthetic") is True
        and str(actor.get("kind") or "").strip().lower() == "resident_ai"
        and str(actor.get("origin") or "").strip().lower() == "trigger_input"
    )


def exclude_synthetic_schedule_trigger_wakes_from_model_history(
    history_rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    if not history_rows:
        return history_rows
    filtered = [
        row
        for row in history_rows
        if not is_synthetic_schedule_trigger_wake_history_row(row)
    ]
    return history_rows if len(filtered) == len(history_rows) else filtered


def build_history_turn_selector_from_metadata(metadata: dict[str, Any] | None) -> dict[str, str] | None:
    if not isinstance(metadata, dict):
        return None
    selector: dict[str, str] = {}
    for key in ("execution_id", "trace_key"):
        normalized = normalize_history_trace_value(metadata.get(key))
        if normalized:
            selector[key] = normalized
    continuation_execution_id = extract_terminal_parent_worker_fact_continuation_execution_id(metadata)
    if continuation_execution_id and not selector.get("execution_id"):
        selector["execution_id"] = continuation_execution_id
    return selector or None


def build_history_turn_selector(row: Any) -> dict[str, str] | None:
    metadata = extract_history_row_metadata(row)
    return build_history_turn_selector_from_metadata(metadata)


def _extract_history_row_exact_text(row: dict[str, Any]) -> str:
    text_parts: list[str] = []
    for part in to_content_parts(ensure_ucf(row.get("content"))):
        if not isinstance(part, dict):
            continue
        if str(part.get("type") or "").strip().lower() != "text":
            continue
        text = part.get("text")
        if isinstance(text, str):
            text_parts.append(text)
    return "".join(text_parts)


def _extract_legacy_continuation_anchor_key(row: dict[str, Any]) -> tuple[str, str] | None:
    if extract_history_row_role(row) != "user":
        return None
    if build_history_turn_selector(row):
        return None
    metadata = extract_history_row_metadata(row)
    source = str(metadata.get("request_source") or metadata.get("source") or "").strip()
    if source not in _LEGACY_CONTINUATION_EXECUTION_IDENTITY_SOURCES:
        return None
    exact_text = _extract_history_row_exact_text(row)
    if not exact_text:
        return None
    return source, exact_text


async def repair_legacy_continuation_user_execution_identity(
    repo: Any,
    *,
    session_id: UUID,
    history_rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Attach execution identity only when durable legacy evidence is unique.

    Pre-identity continuation user rows retained their canonical request source and
    exact user text, while ExecutionState retained the same source/text pair. This
    compatibility repair admits only a same-session one-to-one exact match. It does
    not use timestamp proximity, FIFO order, or neighboring assistant rows.
    """

    if not history_rows:
        return history_rows

    key_rows: dict[tuple[str, str], list[int]] = {}
    for index, row in enumerate(history_rows):
        if not isinstance(row, dict):
            continue
        key = _extract_legacy_continuation_anchor_key(row)
        if key is not None:
            key_rows.setdefault(key, []).append(index)

    unique_row_keys = {key for key, indexes in key_rows.items() if len(indexes) == 1}
    if not unique_row_keys:
        return history_rows

    db = getattr(repo, "db", None)
    if db is None or not callable(getattr(db, "execute", None)):
        return history_rows

    try:
        result = await db.execute(
            select(ExecutionState.execution_id, ExecutionState.input_data).where(
                ExecutionState.session_id == session_id,
                ExecutionState.input_data["source"].as_string().in_(
                    sorted(_LEGACY_CONTINUATION_EXECUTION_IDENTITY_SOURCES)
                ),
            )
        )
    except Exception as exc:
        logger.warning(
            "[SessionHistoryReadModel] Legacy continuation identity lookup skipped "
            "(session=%s error=%s)",
            session_id,
            type(exc).__name__,
        )
        return history_rows

    matched_execution_ids: dict[tuple[str, str], list[str]] = {}
    for execution_id, input_data in result.all():
        if not isinstance(input_data, dict):
            continue
        source = str(input_data.get("source") or "").strip()
        user_message = input_data.get("user_message")
        if source not in _LEGACY_CONTINUATION_EXECUTION_IDENTITY_SOURCES or not isinstance(user_message, str):
            continue
        key = (source, user_message)
        if key in unique_row_keys:
            matched_execution_ids.setdefault(key, []).append(str(execution_id))

    repairs = {
        key: execution_ids[0]
        for key, execution_ids in matched_execution_ids.items()
        if len(execution_ids) == 1
    }
    if not repairs:
        return history_rows

    repaired_rows = list(history_rows)
    changed = False
    for key, execution_id in repairs.items():
        row_index = key_rows[key][0]
        row = clone_json_value(history_rows[row_index])
        metadata_key = "message_metadata" if isinstance(row.get("message_metadata"), dict) else "metadata"
        metadata = dict(row.get(metadata_key) or {})
        metadata["execution_id"] = execution_id
        row[metadata_key] = metadata
        repaired_rows[row_index] = row
        changed = True

    if not changed:
        return history_rows
    record_path_usage(
        "session_history_legacy_execution_identity_repair",
        "session_history_read_model.repair_legacy_continuation_user_execution_identity",
        detail="same_session_exact_source_text_unique",
    )
    return repaired_rows



def _execution_history_block_is_terminal(block: list[dict[str, Any]]) -> bool:
    if not block:
        return False
    terminal_row = block[-1]
    return (
        extract_history_row_role(terminal_row) == "assistant"
        and not _history_row_has_tool_call_request(terminal_row)
    )


def repair_interleaved_execution_history_blocks(
    history_rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Reassemble causally complete execution blocks after concurrent durable commits.

    A repair is admitted only for a run of at least two consecutive user anchors
    with distinct explicit execution identities, followed by one complete contiguous
    assistant/tool block for every anchored execution. A later explicit execution is
    a boundary only after every anchored block closes on a non-tool-calling assistant.
    Rows are neither synthesized nor dropped; uncertain or partial shapes remain in
    durable order.
    """

    if len(history_rows) < 4:
        return history_rows

    repaired: list[dict[str, Any]] = []
    changed = False
    index = 0
    while index < len(history_rows):
        if extract_history_row_role(history_rows[index]) != "user":
            repaired.append(history_rows[index])
            index += 1
            continue

        anchors: list[tuple[str, dict[str, Any]]] = []
        seen_anchor_execution_ids: set[str] = set()
        anchor_end = index
        while anchor_end < len(history_rows):
            row = history_rows[anchor_end]
            if extract_history_row_role(row) != "user":
                break
            selector = build_history_turn_selector(row)
            execution_id = selector.get("execution_id") if selector else None
            if not execution_id or execution_id in seen_anchor_execution_ids:
                break
            seen_anchor_execution_ids.add(execution_id)
            anchors.append((execution_id, row))
            anchor_end += 1

        if len(anchors) < 2:
            repaired.append(history_rows[index])
            index += 1
            continue

        blocks: dict[str, list[dict[str, Any]]] = {
            execution_id: [] for execution_id, _row in anchors
        }
        observed_block_order: list[str] = []
        suffix_end = anchor_end
        repair_is_certain = True
        while suffix_end < len(history_rows):
            row = history_rows[suffix_end]
            role = extract_history_row_role(row)
            if role not in {"assistant", "tool"}:
                break
            selector = build_history_turn_selector(row)
            execution_id = selector.get("execution_id") if selector else None
            if execution_id not in blocks:
                all_anchored_blocks_closed = (
                    bool(execution_id)
                    and len(observed_block_order) == len(anchors)
                    and all(
                        _execution_history_block_is_terminal(blocks[anchor_execution_id])
                        for anchor_execution_id, _row in anchors
                    )
                )
                if all_anchored_blocks_closed:
                    break
                repair_is_certain = False
                break
            if not observed_block_order or observed_block_order[-1] != execution_id:
                if execution_id in observed_block_order:
                    repair_is_certain = False
                    break
                observed_block_order.append(execution_id)
            blocks[execution_id].append(row)
            suffix_end += 1

        if (
            not repair_is_certain
            or any(
                not _execution_history_block_is_terminal(blocks[execution_id])
                for execution_id, _row in anchors
            )
            or len(observed_block_order) != len(anchors)
        ):
            repaired.append(history_rows[index])
            index += 1
            continue

        for execution_id, anchor in anchors:
            repaired.append(anchor)
            repaired.extend(blocks[execution_id])
        changed = True
        index = suffix_end

    if not changed:
        return history_rows
    record_path_usage(
        "session_history_execution_block_repair",
        "session_history_read_model.repair_interleaved_execution_history_blocks",
        detail="explicit_execution_identity",
    )
    return repaired


def _selector_execution_trace_key(selector: dict[str, str] | None) -> str | None:
    if not selector:
        return None
    execution_id = selector.get("execution_id")
    if execution_id:
        return f"execution_id:{execution_id}"
    trace_key = selector.get("trace_key")
    if trace_key:
        return trace_key
    return None


def selectors_have_compatible_execution_identity(
    older_selector: dict[str, str] | None,
    newer_selector: dict[str, str] | None,
) -> bool:
    if not older_selector or not newer_selector:
        return False

    older_execution_id = older_selector.get("execution_id")
    newer_execution_id = newer_selector.get("execution_id")
    if older_execution_id and newer_execution_id:
        return older_execution_id == newer_execution_id

    older_execution_trace = _selector_execution_trace_key(older_selector)
    newer_execution_trace = _selector_execution_trace_key(newer_selector)
    if older_execution_trace and newer_execution_trace:
        return older_execution_trace == newer_execution_trace

    return False


def extract_history_execution_ids(history_rows: list[dict[str, Any]]) -> set[str]:
    execution_ids: set[str] = set()
    for row in history_rows:
        role = extract_history_row_role(row)
        if role not in {"assistant", "tool"}:
            continue
        metadata = extract_history_row_metadata(row)
        execution_id = normalize_history_trace_value(metadata.get("execution_id"))
        if execution_id:
            execution_ids.add(execution_id)
    return execution_ids


def _history_limit_role(row: Any) -> str:
    """Classify only for turn expansion; the durable and model roles stay unchanged."""
    role = extract_history_row_role(row)
    if role == "user":
        metadata = extract_history_row_metadata(row)
        if is_inline_background_task_fact(metadata) and not is_terminal_parent_worker_fact_continuation_metadata(metadata):
            return "inline_fact"
    return role


def rows_belong_to_same_turn(older_row: Any, newer_row: Any) -> bool:
    older_role = _history_limit_role(older_row)
    newer_role = _history_limit_role(newer_row)
    within_turn = {"assistant", "tool", "inline_fact"}
    if older_role not in within_turn or newer_role not in within_turn:
        return False

    older_metadata = extract_history_row_metadata(older_row)
    newer_metadata = extract_history_row_metadata(newer_row)
    if is_terminal_parent_worker_fact_continuation_metadata(
        older_metadata
    ) != is_terminal_parent_worker_fact_continuation_metadata(newer_metadata):
        return False

    older_selector = build_history_turn_selector_from_metadata(older_metadata)
    newer_selector = build_history_turn_selector_from_metadata(newer_metadata)
    if older_selector and newer_selector:
        return selectors_have_compatible_execution_identity(older_selector, newer_selector)
    # A notification may connect two parts of one execution only with proof.
    # Preserve legacy adjacency for untagged assistant/tool rows alone.
    return not (older_selector or newer_selector or "inline_fact" in (older_role, newer_role))


def should_include_preceding_user_boundary(previous_row: Any, current_row: Any) -> bool:
    if _history_limit_role(previous_row) != "user":
        return False
    current_role = _history_limit_role(current_row)
    if current_role == "inline_fact":
        return selectors_have_compatible_execution_identity(
            build_history_turn_selector(previous_row), build_history_turn_selector(current_row)
        )
    return current_role in {"assistant", "tool"}


def expand_history_start_to_complete_turn_boundary(
    rows: list[Any],
    *,
    start_index: int,
) -> int:
    if start_index <= 0 or start_index >= len(rows):
        return max(0, min(start_index, len(rows)))

    while start_index > 0 and rows_belong_to_same_turn(rows[start_index - 1], rows[start_index]):
        start_index -= 1

    if start_index > 0 and should_include_preceding_user_boundary(
        rows[start_index - 1],
        rows[start_index],
    ):
        start_index -= 1

    return start_index


def apply_turn_aware_history_limit(history_rows: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    if limit <= 0 or len(history_rows) <= limit:
        return history_rows

    start_index = expand_history_start_to_complete_turn_boundary(
        history_rows,
        start_index=len(history_rows) - limit,
    )
    return history_rows[start_index:]


def is_empty_non_marker_assistant_row(row: dict[str, Any]) -> bool:
    sender_type = str(row.get("sender_type") or "").strip().lower()
    role = str(row.get("role") or "").strip().lower()
    if sender_type not in {"ai", "assistant"} and role != "assistant":
        return False
    metadata = row.get("message_metadata") if isinstance(row.get("message_metadata"), dict) else {}
    if is_compaction_summary_payload(metadata=metadata, content=row.get("content")):
        return False
    if has_visible_content(row.get("content")):
        return False
    if has_canonical_turn_transcript(metadata):
        return False
    tool_calls = row.get("tool_calls")
    if isinstance(tool_calls, list) and len(tool_calls) > 0:
        return False
    return True


def drop_empty_non_marker_assistant_rows(history_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not history_rows:
        return history_rows
    return [row for row in history_rows if not is_empty_non_marker_assistant_row(row)]


def is_model_context_only_user_row(row: Any) -> bool:
    """Return whether a durable user row should stay hidden from display history.

    Terminal parent worker-fact continuation input is deliberately excluded here:
    Studio must receive that durable row at its real ``message_order`` instead of
    deleting it and projecting its payload onto the following assistant message.
    """
    if extract_history_row_role(row) != "user":
        return False
    metadata = extract_history_row_metadata(row)
    if is_terminal_parent_worker_fact_continuation_metadata(metadata):
        return False
    visibility = str(metadata.get("visibility") or "").strip().lower()
    request_source = str(metadata.get("request_source") or "").strip().lower()
    return (
        visibility == "model_context"
        or metadata.get("user_visible_projection") is False
        # Compatibility for cohort rows persisted before model-context projection
        # identity was allowlisted. The canonical request source survived even
        # though visibility/user_visible_projection did not.
        or request_source == "delegation_evidence_cohort_synthesis"
    )


def drop_model_context_only_user_rows(history_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not history_rows:
        return history_rows
    return [row for row in history_rows if not is_model_context_only_user_row(row)]


def _normalize_history_tool_call_id(value: Any) -> str:
    return str(value or "").strip()


def _normalize_history_tool_use_input(tool_args: Any) -> dict[str, Any]:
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


def _canonical_history_tool_use_signature(*, tool_name: Any, tool_args: Any) -> str:
    normalized_name = str(tool_name or "").strip()
    normalized_args = _normalize_history_tool_use_input(tool_args)
    try:
        args_signature = json.dumps(normalized_args, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        args_signature = "{}"
    return f"{normalized_name}:{args_signature}"


def _collect_history_row_tool_use_signatures(row: dict[str, Any]) -> dict[str, set[str]]:
    signatures_by_id: dict[str, set[str]] = {}

    def remember(tool_call_id: Any, *, tool_name: Any, tool_args: Any) -> None:
        normalized_id = _normalize_history_tool_call_id(tool_call_id)
        if not normalized_id:
            return
        signatures_by_id.setdefault(normalized_id, set()).add(
            _canonical_history_tool_use_signature(tool_name=tool_name, tool_args=tool_args)
        )

    tool_calls = row.get("tool_calls")
    if isinstance(tool_calls, list):
        for tool_call in tool_calls:
            if not isinstance(tool_call, dict):
                continue
            function_payload = tool_call.get("function") if isinstance(tool_call.get("function"), dict) else {}
            tool_name = function_payload.get("name") or tool_call.get("name")
            tool_args = function_payload.get("arguments") if function_payload else tool_call.get("args") or tool_call.get("input")
            remember(tool_call.get("id") or tool_call.get("tool_call_id"), tool_name=tool_name, tool_args=tool_args)

    for part in to_content_parts(row.get("content")):
        if not isinstance(part, dict):
            continue
        if str(part.get("type") or "").strip().lower() != "tool_use":
            continue
        remember(
            part.get("id") or part.get("tool_use_id") or part.get("tool_call_id"),
            tool_name=part.get("name"),
            tool_args=part.get("input"),
        )

    return signatures_by_id


def _extract_history_row_tool_call_ids(row: dict[str, Any]) -> list[str]:
    tool_call_ids: list[str] = []
    seen_ids: set[str] = set()

    tool_calls = row.get("tool_calls")
    if isinstance(tool_calls, list):
        for tool_call in tool_calls:
            if not isinstance(tool_call, dict):
                continue
            tool_call_id = _normalize_history_tool_call_id(tool_call.get("id") or tool_call.get("tool_call_id"))
            if not tool_call_id or tool_call_id in seen_ids:
                continue
            seen_ids.add(tool_call_id)
            tool_call_ids.append(tool_call_id)

    for part in to_content_parts(row.get("content")):
        if not isinstance(part, dict):
            continue
        if str(part.get("type") or "").strip().lower() != "tool_use":
            continue
        tool_call_id = _normalize_history_tool_call_id(part.get("id") or part.get("tool_use_id") or part.get("tool_call_id"))
        if not tool_call_id or tool_call_id in seen_ids:
            continue
        seen_ids.add(tool_call_id)
        tool_call_ids.append(tool_call_id)

    return tool_call_ids


def _history_assistant_row_has_only_tool_use_content(row: dict[str, Any]) -> bool:
    parts = to_content_parts(row.get("content"))
    if not parts:
        return False

    has_tool_use = False
    for part in parts:
        if not isinstance(part, dict):
            if str(part or "").strip():
                return False
            continue
        part_type = str(part.get("type") or "").strip().lower()
        if part_type == "tool_use":
            has_tool_use = True
            continue
        if part_type == "text" and not str(part.get("text") or "").strip():
            continue
        return False
    return has_tool_use


def suppress_replayed_closed_tool_turn_rows(history_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Read-side repair for legacy rows that duplicated a closed tool turn.

    The durable writer now normalizes provider replay before persistence. This
    read-model guard keeps previously persisted duplicate assistant/tool pairs from
    reappearing in fetched history without rewriting stored rows. The guard is
    scoped to one assistant/tool turn identity so later turns can legitimately reuse
    low-entropy provider ids in old data without being pruned.
    """
    if not history_rows:
        return history_rows

    repaired: list[dict[str, Any]] = []
    closed_tool_call_ids: set[str] = set()
    seen_tool_use_signatures_by_id: dict[str, set[str]] = {}
    skip_duplicate_tool_rows_for_ids: set[str] = set()
    active_selector: dict[str, str] | None = None

    def reset_turn_scope(selector: dict[str, str] | None = None) -> None:
        nonlocal active_selector
        active_selector = selector
        closed_tool_call_ids.clear()
        seen_tool_use_signatures_by_id.clear()
        skip_duplicate_tool_rows_for_ids.clear()

    def remove_precanonical_orphan_tool_rows(tool_call_ids: list[str]) -> None:
        if not tool_call_ids:
            return
        orphan_ids = {
            tool_call_id
            for tool_call_id in tool_call_ids
            if tool_call_id in closed_tool_call_ids
            and not seen_tool_use_signatures_by_id.get(tool_call_id)
        }
        if not orphan_ids:
            return
        repaired[:] = [
            existing_row
            for existing_row in repaired
            if not (
                extract_history_row_role(existing_row) == "tool"
                and _normalize_history_tool_call_id(existing_row.get("tool_call_id")) in orphan_ids
            )
        ]
        for tool_call_id in orphan_ids:
            closed_tool_call_ids.discard(tool_call_id)
            skip_duplicate_tool_rows_for_ids.discard(tool_call_id)

    for row in history_rows:
        role = extract_history_row_role(row)
        if role not in {"assistant", "tool"}:
            reset_turn_scope(None)
            repaired.append(row)
            continue

        row_selector = build_history_turn_selector(row)
        if active_selector is None:
            active_selector = row_selector
        elif row_selector is None:
            if active_selector is not None:
                reset_turn_scope(None)
        elif not selectors_have_compatible_execution_identity(active_selector, row_selector):
            reset_turn_scope(row_selector)

        if role == "assistant":
            tool_call_ids = _extract_history_row_tool_call_ids(row)
            current_signatures = _collect_history_row_tool_use_signatures(row)
            remove_precanonical_orphan_tool_rows(tool_call_ids)
            is_replayed_closed_tool_turn = (
                bool(tool_call_ids)
                and set(tool_call_ids).issubset(closed_tool_call_ids)
                and _history_assistant_row_has_only_tool_use_content(row)
            )
            if is_replayed_closed_tool_turn:
                for tool_call_id in tool_call_ids:
                    current_for_id = current_signatures.get(tool_call_id) or set()
                    seen_for_id = seen_tool_use_signatures_by_id.get(tool_call_id) or set()
                    if not current_for_id or not seen_for_id or not current_for_id.issubset(seen_for_id):
                        is_replayed_closed_tool_turn = False
                        break
            if is_replayed_closed_tool_turn:
                skip_duplicate_tool_rows_for_ids.update(tool_call_ids)
                continue
            repaired.append(row)
            for tool_call_id, signatures in current_signatures.items():
                seen_tool_use_signatures_by_id.setdefault(tool_call_id, set()).update(signatures)
            continue

        tool_call_id = _normalize_history_tool_call_id(row.get("tool_call_id"))
        if tool_call_id and tool_call_id in skip_duplicate_tool_rows_for_ids and tool_call_id in closed_tool_call_ids:
            skip_duplicate_tool_rows_for_ids.discard(tool_call_id)
            continue
        repaired.append(row)
        if tool_call_id:
            closed_tool_call_ids.add(tool_call_id)

    return repaired


def _should_merge_display_turn(
    active_metadata: dict[str, Any] | None,
    incoming_metadata: dict[str, Any] | None,
) -> bool:
    if is_terminal_parent_worker_fact_continuation_metadata(
        active_metadata
    ) != is_terminal_parent_worker_fact_continuation_metadata(incoming_metadata):
        return False
    active_selector = build_history_turn_selector_from_metadata(active_metadata)
    incoming_selector = build_history_turn_selector_from_metadata(incoming_metadata)
    if active_selector and incoming_selector:
        return selectors_have_compatible_execution_identity(active_selector, incoming_selector)
    if active_selector or incoming_selector:
        return False
    return True


def _merge_display_turn_metadata(
    active_metadata: dict[str, Any] | None,
    incoming_metadata: dict[str, Any] | None,
) -> dict[str, Any] | None:
    base = dict(active_metadata) if isinstance(active_metadata, dict) else {}
    incoming = dict(incoming_metadata) if isinstance(incoming_metadata, dict) else {}
    merged = {
        **base,
        **incoming,
    }
    return merged or None


def count_display_messages_from_history_rows(history_rows: list[dict[str, Any]]) -> int:
    if not history_rows:
        return 0

    visible_rows = suppress_replayed_closed_tool_turn_rows(
        drop_empty_non_marker_assistant_rows(drop_model_context_only_user_rows(history_rows))
    )
    count = 0
    active_non_user_metadata: dict[str, Any] | None = None
    has_active_non_user_turn = False

    for row in visible_rows:
        role = extract_history_row_role(row)
        is_user = role == "user"
        is_tool = role in {"tool", "function"}

        if is_user:
            count += 1
            has_active_non_user_turn = False
            active_non_user_metadata = None
            continue

        incoming_metadata = extract_history_row_metadata(row)

        if is_tool:
            if not has_active_non_user_turn:
                continue
            if _should_merge_display_turn(active_non_user_metadata, incoming_metadata):
                active_non_user_metadata = _merge_display_turn_metadata(
                    active_non_user_metadata,
                    incoming_metadata,
                )
            else:
                has_active_non_user_turn = False
                active_non_user_metadata = None
            continue

        if has_active_non_user_turn and _should_merge_display_turn(
            active_non_user_metadata,
            incoming_metadata,
        ):
            active_non_user_metadata = _merge_display_turn_metadata(
                active_non_user_metadata,
                incoming_metadata,
            )
            continue

        count += 1
        has_active_non_user_turn = True
        active_non_user_metadata = _merge_display_turn_metadata(None, incoming_metadata)

    return count


def build_display_count_history_row(row: Mapping[str, Any]) -> dict[str, Any]:
    message_metadata = row.get("message_metadata")
    tool_calls = row.get("tool_calls")
    return {
        "sender_type": row.get("sender_type"),
        "content": row.get("content"),
        "message_metadata": message_metadata if isinstance(message_metadata, dict) else {},
        "tool_calls": tool_calls,
    }


def is_provisional_assistant_stream_progress_metadata(
    metadata: dict[str, Any] | None,
) -> bool:
    """Decode metadata written by the retired routine checkpoint producer."""

    if not isinstance(metadata, dict):
        return False
    return bool(
        str(metadata.get("projection_kind") or "").strip()
        == _PROVISIONAL_ASSISTANT_STREAM_PROGRESS_CHECKPOINT_KIND
        or str(metadata.get("projection_source") or "").strip()
        == _CONVERSATION_STREAM_PROGRESS_CHECKPOINT_SOURCE
    )


def has_explicit_terminal_assistant_finality(
    metadata: dict[str, Any] | None,
) -> bool:
    if not isinstance(metadata, dict):
        return False
    finality = metadata.get(_ASSISTANT_RESPONSE_FINALITY_KEY)
    if not isinstance(finality, dict):
        return False
    return bool(
        str(finality.get("schema") or "").strip()
        == "kait.assistant_response_finality.v1"
        and str(finality.get("state") or "").strip().lower() == "final"
        and finality.get("terminal") is True
        and finality.get("semantic_final") is True
        and finality.get("durable_checkpoint") is True
    )


def project_assistant_response_finality(
    metadata: dict[str, Any] | None,
) -> dict[str, Any]:
    """Expose legacy provisional state without rewriting durable row metadata."""

    projected = clone_json_value(metadata) if isinstance(metadata, dict) else {}
    if not isinstance(projected, dict):
        projected = {}
    if (
        not has_explicit_terminal_assistant_finality(projected)
        and is_provisional_assistant_stream_progress_metadata(projected)
    ):
        projected[_ASSISTANT_RESPONSE_FINALITY_KEY] = {
            "schema": "kait.assistant_response_finality.v1",
            "state": "provisional",
            "terminal": False,
            "semantic_final": False,
            "durable_checkpoint": True,
            "reason": "stream_progress_checkpoint",
        }
    return projected


def extract_attachments_from_metadata(metadata: dict[str, Any]) -> list[dict[str, Any]]:
    attachments: list[dict[str, Any]] = []
    raw_attachments = metadata.get("attachments") or []
    for item in raw_attachments:
        if isinstance(item, dict):
            attachments.append(clone_json_value(item))
    return attachments


def build_history_row(repo: Any, msg: ChatMessage) -> dict[str, Any]:
    metadata: dict[str, Any] = {}
    if isinstance(msg.message_metadata, dict):
        metadata = dedupe_transcript_authoritative_metadata(clone_json_value(msg.message_metadata))
    metadata = project_assistant_response_finality(metadata)

    attachments = extract_attachments_from_metadata(metadata)
    raw_content = msg.content
    if msg.sender_type == "tool":
        raw_content = repo._materialize_tool_content_for_storage(raw_content)
    content_parts = to_content_parts(ensure_ucf(raw_content))
    original_content_parts = clone_json_value(content_parts)

    final_content_parts = repo._normalize_content_parts(content_parts)
    is_compaction_summary = is_compaction_summary_payload(
        metadata=metadata,
        content=final_content_parts,
    )
    if is_compaction_summary:
        metadata = normalize_compaction_summary_payload_metadata(metadata)
        final_content_parts = normalize_compaction_summary_content_parts(final_content_parts)
    row_sender_type = "user" if is_compaction_summary else msg.sender_type
    if row_sender_type == "user" and not is_compaction_summary and not metadata.get("user_input_segments"):
        user_input_segments = repo._build_user_input_segments(original_content_parts, attachments)
        if user_input_segments:
            metadata["user_input_segments"] = user_input_segments

    sender_name = None
    if not is_compaction_summary:
        sender_name = derive_sender_name_from_actor(
            metadata=metadata,
            sender_type=row_sender_type,
        )

    history_row = {
        "message_id": str(msg.message_id),
        "sender_type": row_sender_type,
        "role": "user" if is_compaction_summary else ("assistant" if row_sender_type == "ai" else row_sender_type),
        "sender_id": str(msg.user_id if row_sender_type == "user" else msg.ai_instance_id),
        "sender_name": sender_name,
        "content": final_content_parts,
        "timestamp": msg.timestamp.isoformat(),
        "message_order": msg.message_order,
        "processing_time_ms": msg.processing_time_ms,
        "message_metadata": metadata,
        "tool_calls": msg.tool_calls,
        "tool_call_id": msg.tool_call_id,
    }
    if is_compaction_summary and has_canonical_persisted_compaction_summary_identity(
        session_id=getattr(msg, "session_id", None),
        message_id=getattr(msg, "message_id", None),
        snapshot_id=metadata.get("session_compaction_snapshot_id"),
    ):
        history_row = mark_runtime_owned_session_compaction_summary(history_row)
    history_row["segments"] = build_ordered_history_render_segments(history_row)
    return history_row


async def expand_messages_to_turn_boundary(
    repo: Any,
    *,
    session_id: UUID,
    messages: list[ChatMessage],
    min_message_order: int | None = None,
) -> list[ChatMessage]:
    expanded_messages = list(messages)
    batch_loader = getattr(repo, "list_session_messages_before", None)

    if callable(batch_loader):
        while expanded_messages:
            oldest = expanded_messages[0]
            oldest_order = getattr(oldest, "message_order", None)
            if not isinstance(oldest_order, int):
                break

            preceding_messages = await batch_loader(
                session_id=session_id,
                before_message_order=oldest_order,
                limit=_TURN_BOUNDARY_EXPANSION_BATCH_SIZE,
                min_message_order=min_message_order,
            )
            if not preceding_messages:
                break

            combined_messages = [*preceding_messages, *expanded_messages]
            start_index = expand_history_start_to_complete_turn_boundary(
                combined_messages,
                start_index=len(preceding_messages),
            )
            expanded_messages = combined_messages[start_index:]

            if start_index > 0:
                break
            first_role = _history_limit_role(expanded_messages[0])
            if first_role == "user" or len(preceding_messages) < _TURN_BOUNDARY_EXPANSION_BATCH_SIZE:
                break

        return expanded_messages

    while expanded_messages:
        oldest = expanded_messages[0]
        oldest_order = getattr(oldest, "message_order", None)
        if not isinstance(oldest_order, int):
            break
        previous = await repo._get_immediately_previous_session_row(
            session_id=session_id,
            before_message_order=oldest_order,
            min_message_order=min_message_order,
        )
        if previous is None:
            break
        if rows_belong_to_same_turn(previous, oldest):
            expanded_messages.insert(0, previous)
            continue

        if should_include_preceding_user_boundary(previous, oldest):
            expanded_messages.insert(0, previous)
        break
    return expanded_messages


async def augment_history_rows_with_journal_recovery(
    repo: Any,
    *,
    session_id: UUID,
    history_rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    try:
        recent_execution_ids = await crud_execution_event_journal.list_recent_execution_ids_for_session(
            repo.db,
            session_id=session_id,
            limit=3,
            require_personal_binding=True,
        )
        durable_execution_ids = extract_history_execution_ids(history_rows)
        incomplete_execution_ids = _find_incomplete_occurrence_execution_ids(history_rows)
        # Incomplete occurrences already present in the fetched durable window must
        # enter recovery even when their execution is older than the small recent-tail
        # lookup.  The window itself bounds this list; journal recovery still enforces
        # the same personal session/execution ownership checks.
        missing_execution_ids: list[str] = sorted(incomplete_execution_ids)
        for execution_id in recent_execution_ids:
            normalized_execution_id = normalize_history_trace_value(execution_id)
            if (
                not normalized_execution_id
                or (
                    normalized_execution_id in durable_execution_ids
                    and normalized_execution_id not in incomplete_execution_ids
                )
                or normalized_execution_id in missing_execution_ids
            ):
                continue
            missing_execution_ids.append(normalized_execution_id)
        if not missing_execution_ids:
            return history_rows
        return await augment_session_history_with_journal_recovery(
            repo.db,
            session_id=session_id,
            history_rows=history_rows,
            execution_ids=missing_execution_ids,
            require_personal_binding=True,
        )
    except Exception as recovery_exc:
        logger.warning(
            "[SessionHistoryReadModel] Journal history recovery skipped (session=%s): %s",
            session_id,
            recovery_exc,
        )
        return history_rows


def _normalize_occurrence_expected_rows(value: Any) -> tuple[tuple[str, int], ...] | None:
    if not isinstance(value, list) or not value:
        return None
    normalized: list[tuple[str, int]] = []
    seen: set[tuple[str, int]] = set()
    for item in value:
        if not isinstance(item, dict):
            return None
        message_id = normalize_history_trace_value(item.get("message_id"))
        message_order = item.get("message_order")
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


def _is_receipted_provider_row(row: dict[str, Any]) -> bool:
    """A provider-only fragment can be a required member of a persisted batch."""
    content = row.get("content")
    if not isinstance(content, list) or not content or not all(
        isinstance(part, dict) and part.get("type") in ("thinking", "reasoning") for part in content
    ):
        return False
    metadata = extract_history_row_metadata(row)
    index = metadata.get("recursion_occurrence_index")
    expected = _normalize_occurrence_expected_rows(metadata.get("recursion_occurrence_expected_rows"))
    return bool(
        normalize_history_trace_value(metadata.get("recursion_occurrence_group"))
        and expected and type(index) is int and 0 <= index < len(expected)
        and type(row.get("message_order")) is int
        and expected[index] == (row.get("message_id"), row.get("message_order"))
    )


def _find_incomplete_occurrence_execution_ids(
    history_rows: list[dict[str, Any]],
) -> set[str]:
    rows_by_group: dict[str, list[dict[str, Any]]] = {}
    for row in history_rows:
        metadata = extract_history_row_metadata(row)
        group = normalize_history_trace_value(metadata.get("recursion_occurrence_group"))
        if group:
            rows_by_group.setdefault(group, []).append(row)

    incomplete_execution_ids: set[str] = set()
    for group_rows in rows_by_group.values():
        receipts = {
            receipt
            for row in group_rows
            if (
                receipt := _normalize_occurrence_expected_rows(
                    extract_history_row_metadata(row).get(
                        "recursion_occurrence_expected_rows"
                    )
                )
            )
            is not None
        }
        complete = len(receipts) == 1
        receipt = next(iter(receipts)) if complete else None
        if receipt is not None:
            complete = all(
                _normalize_occurrence_expected_rows(
                    extract_history_row_metadata(row).get(
                        "recursion_occurrence_expected_rows"
                    )
                )
                == receipt
                for row in group_rows
            )
        indexed_rows: dict[int, tuple[str, int]] = {}
        if receipt is not None:
            for row in group_rows:
                metadata = extract_history_row_metadata(row)
                occurrence_index = metadata.get("recursion_occurrence_index")
                message_id = normalize_history_trace_value(
                    row.get("message_id") or metadata.get("history_message_id")
                )
                message_order = row.get("message_order")
                if not isinstance(message_order, int):
                    message_order = metadata.get("history_message_order")
                if (
                    not isinstance(occurrence_index, int)
                    or isinstance(occurrence_index, bool)
                    or occurrence_index < 0
                    or not message_id
                    or not isinstance(message_order, int)
                    or isinstance(message_order, bool)
                    or occurrence_index in indexed_rows
                ):
                    complete = False
                    break
                indexed_rows[occurrence_index] = (message_id, message_order)
            complete = complete and len(indexed_rows) == len(receipt) and all(
                indexed_rows.get(index) == expected
                for index, expected in enumerate(receipt)
            )
        if complete:
            continue
        for row in group_rows:
            metadata = extract_history_row_metadata(row)
            execution_id = normalize_history_trace_value(
                metadata.get("execution_id") or row.get("execution_id")
            )
            if execution_id:
                incomplete_execution_ids.add(execution_id)
    return incomplete_execution_ids


def _matches_persisted_transcript(rows: list[dict[str, Any]]) -> bool:
    if not rows:
        return False
    transcript = extract_history_row_metadata(rows[-1]).get("canonical_turn_transcript")
    if not isinstance(transcript, list) or len(transcript) != len(rows):
        return False
    keys = ("message_id", "message_order", "role", "content", "tool_calls", "tool_call_id")
    return all(
        isinstance(item, dict) and row.get("message_id") and type(row.get("message_order")) is int
        and all(row.get(key) == item.get(key) for key in keys)
        for row, item in zip(rows, transcript)
    )


def _native_search_covers_replay(item: dict[str, Any], use: dict[str, Any], content: list) -> bool:
    # Recovery can flatten a provider-hosted search into a synthetic function
    # pair. The native item must already own the entire action and its sources.
    identity = item.get("id")
    action = item.get("action")
    if (not identity or not isinstance(action, dict) or item.get("status") != "completed"
            or use.get("name") != "web_search" or use.get("input") != {"item_id": identity, "status": "in_progress"}
            or len(content) != 1):
        return False
    try:
        result = json.loads(content[0].get("text"))
    except (TypeError, ValueError, RecursionError):
        return False
    if not isinstance(result, dict):
        return False
    expected = {"item_id": identity, "status": "completed", "action": action}
    for key in ("queries", "sources"):
        if key in result and key in action:
            expected[key] = action[key]
    if "source_count" in result and isinstance(action.get("sources"), list):
        expected["source_count"] = len(action["sources"])
    return result == expected


def _interrupted_transcript_is_covered(primary: list[dict[str, Any]], replay: list[dict[str, Any]]) -> bool:
    """Check the full fallback block, not individual IDs from unrelated turns."""
    if not primary or not _matches_persisted_transcript(replay):
        return False
    # A summary can retain the suffix of a previous projection in this turn.
    # Only the immediately preceding seal identifies the live block. Match it
    # in full, never search for a convenient subset of individual call IDs.
    seal = extract_history_row_metadata(primary[-1]).get("canonical_turn_transcript")
    if not isinstance(seal, list) or not seal or len(seal) > len(primary):
        return False
    primary = primary[-len(seal):]
    if not _matches_persisted_transcript(primary) or _find_incomplete_occurrence_execution_ids(primary):
        return False
    authoritative = {}
    authoritative_results = {}
    native = {}
    visible = []
    replay_visible = []
    last_text = None
    for block, is_replay in ((primary, False), (replay, True)):
        uses = {}
        results = {}
        previous_group = last_text_group = None
        for row in block:
            metadata = extract_history_row_metadata(row)
            group = metadata.get("recursion_occurrence_group")
            content = row.get("content")
            if not isinstance(content, list) or not all(isinstance(part, dict) for part in content):
                return False
            if not is_replay and not group:
                # An independently journaled partial may echo the exact text
                # already owned by the preceding batch. Keep the original row;
                # count the text only once when comparing the fallback copy.
                if not (
                    row.get("role") == "assistant" and not row.get("tool_calls")
                    and metadata.get("interrupted") is True and metadata.get("synthetic_interrupted") is True
                    and metadata.get("synthetic_interrupted_source") == "partial_content"
                    and metadata.get("interrupt_reason") == "input_injection"
                    and previous_group and previous_group == last_text_group and last_text
                    and content == [{"type": "text", "text": last_text}]
                ):
                    return False
                previous_group = None
                continue
            if is_replay and group:
                return False
            previous_group = group
            if row.get("role") == "tool":
                call_id = row.get("tool_call_id")
                if not isinstance(call_id, str) or call_id not in uses or call_id in results:
                    return False
                # A raw fallback result may differ from its canonical model
                # representation. A new projection or unowned original is not a replay.
                if metadata_has_model_projection_tool_content_authority(metadata) == is_replay:
                    return False
                if not content:
                    return False
                if is_replay:
                    original = authoritative_results.get(call_id, [])
                    if any(part.get("type") != "text" for parts in (original, content) for part in parts):
                        if content != original:
                            return False
                results[call_id] = content
                continue
            if row.get("role") != "assistant" or len(uses) != len(results):
                return False
            calls = row.get("tool_calls") or []
            embedded = [part for part in content if part.get("type") == "tool_use"]
            if not isinstance(calls, list) or len(calls) != len(embedded):
                return False
            for call, part in zip(calls, embedded):
                signature = tool_call_semantic_signature(call)
                if not signature or signature != tool_call_semantic_signature(part) or signature[0] in uses:
                    return False
                uses[signature[0]] = (signature, part)
            for part in content:
                kind = part.get("type")
                if kind == "text":
                    if not isinstance(part.get("text"), str):
                        return False
                    last_text = part["text"]
                    (replay_visible if is_replay else visible).append(("text", last_text))
                    last_text_group = group
                elif kind == "tool_use":
                    # Do not compare calls and text independently: a moved
                    # preamble is not the same output. Hosted searches have
                    # separate proof below, not a second local tool invocation.
                    call_id = part.get("id")
                    if not isinstance(call_id, str) or call_id not in uses:
                        return False
                    if not is_replay or call_id in authoritative:
                        (replay_visible if is_replay else visible).append(("call", call_id))
                elif not is_replay and kind == "web_search_call":
                    item_id = part.get("id")
                    if not isinstance(item_id, str) or native.setdefault(item_id, part) != part:
                        return False
                elif is_replay:
                    return False
        if list(uses) != list(results):
            return False
        if not is_replay:
            authoritative = uses
            authoritative_results = results
            continue
        for call_id, (signature, part) in uses.items():
            if call_id in authoritative:
                if authoritative[call_id][0] != signature:
                    return False
            elif call_id not in native or not _native_search_covers_replay(native[call_id], part, results[call_id]):
                return False
    return bool(authoritative) and visible == replay_visible


def suppress_interrupted_background_replay_for_model(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Omit a proven cumulative interruption copy, never mutate durable or display history."""
    kept = []
    cursor = 0
    for end, row in enumerate(rows, 1):
        metadata = extract_history_row_metadata(row)
        if metadata.get("interrupted") is not True or metadata.get("interrupt_reason") != "error":
            continue
        transcript = metadata.get("canonical_turn_transcript")
        if not isinstance(transcript, list) or not transcript or row.get("role") != "tool":
            continue
        start = end - len(transcript)
        if start <= cursor or _history_limit_role(rows[start - 1]) != "inline_fact":
            continue
        identity = (metadata.get("execution_id"), metadata.get("turn_id"))
        if not all(identity):
            continue
        first = start
        while first > cursor and _history_limit_role(rows[first - 1]) in {"assistant", "tool", "inline_fact"}:
            first -= 1
        if any((m.get("execution_id"), m.get("turn_id")) != identity
               for m in map(extract_history_row_metadata, rows[first:end])):
            continue
        primary = [entry for entry in rows[first:start] if extract_history_row_role(entry) != "user"]
        if _interrupted_transcript_is_covered(primary, rows[start:end]):
            kept.extend(rows[cursor:start])
            cursor = end
    return [*kept, *rows[cursor:]] if cursor else rows


def _rebuild_compaction_summary_row_with_cutoff(
    summary_row: dict[str, Any],
    cutoff_order: int,
) -> dict[str, Any]:
    repaired = summary_row.__class__(summary_row)
    metadata_key = (
        "message_metadata"
        if isinstance(summary_row.get("message_metadata"), dict)
        else "metadata"
    )
    metadata = dict(summary_row.get(metadata_key) or {})
    metadata["session_compaction_cutoff_order"] = cutoff_order
    repaired[metadata_key] = metadata
    repaired["segments"] = build_ordered_history_render_segments(repaired)
    return propagate_runtime_owned_session_compaction_summary_provenance(
        summary_row,
        repaired,
    )


def _occurrence_safe_cutoff_from_first_tail_row(
    row: dict[str, Any],
    *,
    summary_cutoff_order: int,
) -> tuple[int, str | None]:
    """Back off a legacy summary cutoff when its first tail row proves a mid-occurrence cut."""

    metadata = extract_history_row_metadata(row)
    occurrence_group = normalize_history_trace_value(
        metadata.get("recursion_occurrence_group")
    )
    expected_rows = _normalize_occurrence_expected_rows(
        metadata.get("recursion_occurrence_expected_rows")
    )
    if not occurrence_group or expected_rows is None:
        return summary_cutoff_order, None

    expected_orders = [message_order for _message_id, message_order in expected_rows]
    if not expected_orders:
        return summary_cutoff_order, None
    occurrence_start = min(expected_orders)
    occurrence_end = max(expected_orders)
    if not (occurrence_start <= summary_cutoff_order < occurrence_end):
        return summary_cutoff_order, None

    first_tail_order = extract_message_order(row)
    if not isinstance(first_tail_order, int) or first_tail_order <= summary_cutoff_order:
        return summary_cutoff_order, None
    if first_tail_order not in expected_orders:
        return summary_cutoff_order, None

    return max(0, occurrence_start - 1), occurrence_group


def _history_row_identity(row: dict[str, Any]) -> tuple[Any, ...]:
    message_id = row.get("message_id")
    if message_id:
        return ("message_id", str(message_id))
    metadata = extract_history_row_metadata(row)
    snapshot_id = str(metadata.get("session_compaction_snapshot_id") or "").strip()
    order = extract_message_order(row)
    if snapshot_id and isinstance(order, int):
        return ("summary", order, snapshot_id)
    return (
        "row",
        order,
        extract_history_row_role(row),
        safe_json_dumps(row.get("content"), ensure_ascii=False, sort_keys=True),
    )


def _history_row_starts_fresh_compaction_authority(row: dict[str, Any]) -> bool:
    if extract_history_row_role(row) != "user":
        return False
    if is_completed_session_compaction_summary_entry(row):
        return False
    metadata = extract_history_row_metadata(row)
    source = str(metadata.get("request_source") or metadata.get("source") or "").strip().lower()
    if source in {DIRECT_CALLING_AI_DELEGATE_SOURCE, DIRECT_CALLING_AI_STEERING_SOURCE} and (
        "actor" in metadata or "ingress_actor" in metadata
    ):
        return resolve_trusted_direct_calling_ai_actor(metadata) is not None
    from kait_os_main.core.common.session_compaction_manager_parts.core.actor_metadata import HistoryActorMetadataMixin

    return not HistoryActorMetadataMixin._is_runtime_internal_metadata(metadata)


async def _load_latest_compaction_authority_anchor(
    repo: Any,
    *,
    session_id: UUID,
    before_message_order: int,
    min_message_order: int | None,
    exclude_message_id: UUID | None = None,
) -> dict[str, Any] | None:
    """Recover one exact ingress, never an inferred objective from summary prose."""
    loader = getattr(repo, "list_session_compaction_authority_rows_before", None)
    body_loader = getattr(repo, "_get_message_row_by_id", None)
    if not callable(loader) or not callable(body_loader):
        return None
    lower = max(0, min_message_order or 0)
    cursor = before_message_order
    for _page in range(32):
        try:
            rows = await loader(session_id=session_id, before_message_order=cursor,
                                min_message_order=lower, limit=_COMPACTION_SUMMARY_LINEAGE_ROW_LIMIT)
        except Exception as exc:
            logger.warning("[SessionHistoryReadModel] Origin anchor page unavailable: %s", exc)
            return None
        orders = [extract_message_order(row) for row in rows]
        if len(rows) > _COMPACTION_SUMMARY_LINEAGE_ROW_LIMIT or any(
            not isinstance(order, int) or not lower <= order < cursor for order in orders
        ) or len(set(orders)) != len(orders):
            return None
        for row in sorted(rows, key=extract_message_order, reverse=True):
            if str(row.get("session_id")) != str(session_id):
                return None
            if exclude_message_id is not None and str(row.get("message_id")) == str(exclude_message_id):
                # Exclusion is not permission to revive an older objective.
                return None
            metadata = extract_history_row_metadata(row)
            if has_canonical_persisted_compaction_summary_identity(
                session_id=session_id, message_id=row.get("message_id"),
                snapshot_id=metadata.get("session_compaction_snapshot_id"),
            ):
                continue
            if metadata.get("session_compaction_snapshot_id"):
                # A forged/unverified summary is a barrier, never raw ingress.
                return None
            if not _history_row_starts_fresh_compaction_authority(row):
                continue
            try:
                message = await body_loader(row["message_id"])
                if message is None or str(message.session_id) != str(session_id):
                    return None
                anchor = repo._build_history_row(message)
            except Exception as exc:
                logger.warning("[SessionHistoryReadModel] Origin anchor unavailable: %s", exc)
                return None
            if extract_message_order(anchor) != extract_message_order(row):
                return None
            if is_compaction_summary_payload(metadata=extract_history_row_metadata(anchor), content=anchor.get("content")):
                return None
            actor = extract_history_row_metadata(anchor).get("actor")
            # Repairing a lost origin requires explicit durable ingress identity;
            # metadata-free legacy text may be context, not an active request.
            if not isinstance(actor, dict) or str(actor.get("kind") or "").lower() not in {"owner_user", "external_user", "resident_ai"}:
                return None
            # The latest boundary is definitive even if its text is empty or
            # invalid. Never skip it and resurrect an older owner's objective.
            return anchor if _history_row_starts_fresh_compaction_authority(anchor) else None
        if len(rows) < _COMPACTION_SUMMARY_LINEAGE_ROW_LIMIT:
            return None
        cursor = min(orders)
    return None


def _rebuild_compaction_summary_row_with_origin(
    summary_row: dict[str, Any],
    origin_request: CompactionOriginRequest,
) -> dict[str, Any]:
    summary_body = ""
    for item in to_content_parts(summary_row.get("content")):
        if not isinstance(item, dict):
            continue
        if str(item.get("kind") or "").strip().lower() != "session_compaction_summary":
            continue
        summary_body = normalize_compaction_summary_body_text(item.get("text"))
        break
    if not summary_body:
        return summary_row

    repaired = summary_row.__class__(summary_row)
    repaired["content"] = build_compaction_summary_content_parts(
        summary_body,
        origin_request=origin_request,
    )
    # Generic ingress segments can still contain the pre-repair originless
    # wrapper. Remove that stale duplicate from the in-memory projection only;
    # rebuild render segments from the corrected canonical content.
    for metadata_key in ("message_metadata", "metadata"):
        if isinstance(repaired.get(metadata_key), dict):
            repaired[metadata_key] = dict(repaired[metadata_key])
            repaired[metadata_key].pop("user_input_segments", None)
    repaired["segments"] = build_ordered_history_render_segments(repaired)
    return propagate_runtime_owned_session_compaction_summary_provenance(summary_row, repaired)


def _select_missing_latest_summary_origin_from_canonical_lineage(
    candidate_rows: list[dict[str, Any]],
) -> tuple[CompactionOriginRequest, list[int]] | None:
    if not candidate_rows:
        return None
    latest_row = candidate_rows[0]
    if extract_compaction_origin_request_from_summary_content(latest_row.get("content")) is not None:
        return None

    selected_origin: CompactionOriginRequest | None = None
    selected_index: int | None = None
    for index, row in enumerate(candidate_rows[1:], start=1):
        origin = extract_compaction_origin_request_from_summary_content(row.get("content"))
        if origin is None:
            continue
        if not is_eligible_preserved_compaction_origin_request(origin):
            continue
        selected_origin = origin
        selected_index = index
        break
    if selected_origin is None or selected_index is None:
        return None

    lineage_rows = candidate_rows[: selected_index + 1]
    if any(not is_completed_session_compaction_summary_entry(row) for row in lineage_rows):
        return None
    newest_to_oldest_orders = [
        extract_message_order(row)
        for row in lineage_rows
    ]
    if any(not isinstance(order, int) for order in newest_to_oldest_orders):
        return None
    if any(
        newer_order <= older_order
        for newer_order, older_order in zip(
            newest_to_oldest_orders,
            newest_to_oldest_orders[1:],
            strict=False,
        )
    ):
        return None
    return selected_origin, list(reversed(newest_to_oldest_orders))


async def _load_compaction_summary_lineage_intermediate_rows(
    repo: Any,
    *,
    session_id: UUID,
    boundary_orders: list[int],
) -> list[dict[str, Any]] | None:
    if len(boundary_orders) < 2 or any(
        older_order >= newer_order
        for older_order, newer_order in zip(
            boundary_orders,
            boundary_orders[1:],
            strict=False,
        )
    ):
        return None
    authority_loader = getattr(repo, "list_session_compaction_authority_rows_before", None)
    if callable(authority_loader):
        # Tool volume is not an authority boundary. A partial scan never proves
        # continuity: every page must advance the exact durable-order cursor.
        for older_order, newer_order in zip(boundary_orders, boundary_orders[1:], strict=False):
            cursor = newer_order
            for _page in range(32):
                try:
                    rows = await authority_loader(
                        session_id=session_id, before_message_order=cursor,
                        min_message_order=older_order + 1,
                        limit=_COMPACTION_SUMMARY_LINEAGE_ROW_LIMIT,
                    )
                except Exception as exc:
                    logger.warning("[SessionHistoryReadModel] Authority lineage page unavailable: %s", exc)
                    return None
                if len(rows) > _COMPACTION_SUMMARY_LINEAGE_ROW_LIMIT:
                    return None
                orders = [extract_message_order(row) for row in rows]
                if any(not isinstance(order, int) or not older_order < order < cursor for order in orders):
                    return None
                if len(set(orders)) != len(orders):
                    return None
                if any(_history_row_starts_fresh_compaction_authority(row) for row in rows):
                    return None
                if len(rows) < _COMPACTION_SUMMARY_LINEAGE_ROW_LIMIT:
                    break
                cursor = min(orders)
            else:
                return None
        return []

    loader = getattr(repo, "list_session_messages_before", None)
    if not callable(loader):
        return None

    bounded_rows: list[dict[str, Any]] = []
    for older_order, newer_order in zip(
        boundary_orders,
        boundary_orders[1:],
        strict=False,
    ):
        try:
            messages = await loader(
                session_id=session_id,
                before_message_order=newer_order,
                limit=_COMPACTION_SUMMARY_LINEAGE_ROW_LIMIT + 1,
                min_message_order=older_order + 1,
            )
        except Exception as exc:
            logger.warning(
                "[SessionHistoryReadModel] Compaction summary lineage scan skipped (session=%s): %s",
                session_id,
                exc,
            )
            return None
        if len(messages) > _COMPACTION_SUMMARY_LINEAGE_ROW_LIMIT:
            return None

        edge_rows = [repo._build_history_row(message) for message in messages]
        for row in edge_rows:
            order = extract_message_order(row)
            if not isinstance(order, int) or order <= older_order or order >= newer_order:
                return None
        bounded_rows.extend(edge_rows)
    return bounded_rows


async def _load_completed_compaction_summary_candidate_rows(
    repo: Any,
    *,
    session_id: UUID,
    min_message_order: int | None = None,
) -> list[dict[str, Any]]:
    loader = getattr(repo, "list_session_compaction_summary_candidate_messages", None)
    if not callable(loader):
        return []
    try:
        candidate_messages = await loader(
            session_id=session_id,
            limit=_COMPACTION_SUMMARY_LINEAGE_CANDIDATE_LIMIT,
            min_message_order=min_message_order,
        )
    except Exception as exc:
        logger.warning(
            "[SessionHistoryReadModel] Compaction summary candidate query skipped (session=%s): %s",
            session_id,
            exc,
        )
        return []

    candidate_rows = [
        propagate_runtime_owned_session_compaction_summary_provenance(
            message,
            repo._build_history_row(message),
        )
        for message in candidate_messages
    ]
    candidate_rows.sort(
        key=lambda row: extract_message_order(row) if isinstance(extract_message_order(row), int) else -1,
        reverse=True,
    )
    return [
        row
        for row in candidate_rows
        if is_completed_session_compaction_summary_entry(row)
    ]


def _history_row_has_tool_call_request(row: dict[str, Any]) -> bool:
    tool_calls = row.get("tool_calls")
    if isinstance(tool_calls, list) and len(tool_calls) > 0:
        return True
    for part in to_content_parts(row.get("content")):
        if isinstance(part, dict) and str(part.get("type") or "").strip().lower() == "tool_use":
            return True
    return False


async def _load_compaction_projection_repair_anchor_row(
    repo: Any,
    *,
    session_id: UUID,
    before_message_order: int,
    min_message_order: int | None = None,
) -> dict[str, Any] | None:
    """Load the pre-boundary assistant tool-call row needed by projection repair.

    `project_history_for_model()` can preserve a pre-compaction assistant tool
    call when the first post-boundary row is a tool result.  A DB window that
    starts at the summary must therefore fetch that single semantic repair anchor
    when it exists; otherwise the optimized window would synthesize a different
    assistant anchor and change model-visible context.
    """
    loader = getattr(repo, "_get_immediately_previous_session_row", None)
    if not callable(loader):
        return None

    cursor = before_message_order
    while True:
        previous = await loader(
            session_id=session_id,
            before_message_order=cursor,
            min_message_order=min_message_order,
        )
        if previous is None:
            return None

        row = repo._build_history_row(previous)
        if not is_completed_session_compaction_summary_entry(row):
            role = extract_history_row_role(row)
            if role == "assistant" and _history_row_has_tool_call_request(row):
                return row
            if role == "user":
                return None

        previous_order = extract_message_order(row)
        if not isinstance(previous_order, int) or previous_order >= cursor:
            return None
        cursor = previous_order


async def load_model_context_history_window(
    repo: Any,
    session_id: UUID,
    *,
    include_multimodal: bool = True,
    min_message_order: int | None = None,
    exclude_message_id: UUID | str | None = None,
    allow_full_history_fallback: bool = True,
    fallback_message_limit: int | None = _MODEL_CONTEXT_HISTORY_SAFE_FALLBACK_LIMIT,
) -> list[dict[str, Any]]:
    """Load a projection-equivalent durable window for model-visible history.

    Safety rule: this function must not impose an arbitrary model-history tail
    cap in compatibility mode.  It may skip only the durable rows that the
    canonical compaction projector would already remove from the model prompt.
    Hot context-builder callers set ``allow_full_history_fallback=False`` so
    projection failures degrade to a bounded recent durable window instead of
    escalating to an unbounded full-history read.
    """
    total_started_at = time.perf_counter()
    timings: dict[str, float] = {}
    status = "ok"
    error_type: str | None = None
    summary_found = False
    summary_order: int | None = None
    tail_min_message_order: int | None = None
    first_tail_role: str | None = None
    repair_anchor_loaded = False
    fallback_to_full_history = False
    fallback_reason: str | None = None
    final_rows: list[dict[str, Any]] = []
    bounded_fallback_limit = _normalize_model_context_fallback_limit(fallback_message_limit)

    def _mark_timing(name: str, started_at: float) -> None:
        timings[name] = round((time.perf_counter() - started_at) * 1000, 3)

    try:
        phase_started = time.perf_counter()
        summary_candidate_rows = await _load_completed_compaction_summary_candidate_rows(
            repo,
            session_id=session_id,
            min_message_order=min_message_order,
        )
        summary_row = summary_candidate_rows[0] if summary_candidate_rows else None
        _mark_timing("load_compaction_summary_ms", phase_started)
        summary_found = summary_row is not None
        summary_order = extract_message_order(summary_row) if summary_row else None
        if summary_row is None or not isinstance(summary_order, int):
            fallback_reason = "no_completed_summary_boundary"
            phase_started = time.perf_counter()
            if allow_full_history_fallback:
                fallback_to_full_history = True
                final_rows = await load_session_history(
                    repo,
                    session_id=session_id,
                    limit=None,
                    include_multimodal=include_multimodal,
                    min_message_order=min_message_order,
                    display_projection=False,
                    exclude_message_id=exclude_message_id,
                )
                _mark_timing("fallback_full_history_ms", phase_started)
            else:
                record_path_usage(
                    "session_history_model_context_fallback",
                    "session_history_read_model.load_model_context_history_window",
                    detail="bounded_no_summary_fallback",
                )
                final_rows = await load_session_history(
                    repo,
                    session_id=session_id,
                    limit=bounded_fallback_limit,
                    include_multimodal=include_multimodal,
                    min_message_order=min_message_order,
                    display_projection=False,
                    exclude_message_id=exclude_message_id,
                )
                _mark_timing("bounded_no_summary_fallback_ms", phase_started)
                if final_rows and not any(_history_row_starts_fresh_compaction_authority(row) for row in final_rows):
                    first_order = extract_message_order(final_rows[0])
                    if isinstance(first_order, int):
                        anchor = await _load_latest_compaction_authority_anchor(
                            repo, session_id=session_id, before_message_order=first_order,
                            min_message_order=min_message_order, exclude_message_id=exclude_message_id,
                        )
                        if anchor is not None:
                            final_rows = [anchor, *final_rows]
            return final_rows

        try:
            summary_cutoff_order = extract_session_compaction_cutoff_order(summary_row)
            if not isinstance(summary_cutoff_order, int):
                summary_cutoff_order = summary_order

            tail_min_message_order = summary_cutoff_order + 1
            if isinstance(min_message_order, int) and min_message_order >= 0:
                tail_min_message_order = max(tail_min_message_order, min_message_order)

            phase_started = time.perf_counter()
            history_rows = await load_session_history(
                repo,
                session_id=session_id,
                limit=None,
                include_multimodal=include_multimodal,
                min_message_order=tail_min_message_order,
                display_projection=False,
                exclude_message_id=exclude_message_id,
            )
            _mark_timing("load_tail_history_ms", phase_started)

            first_loaded_tail_row = next(
                (
                    row
                    for row in history_rows
                    if isinstance(row, dict)
                    and not is_completed_session_compaction_summary_entry(row)
                ),
                None,
            )
            if first_loaded_tail_row is not None:
                repaired_cutoff, repaired_occurrence_group = (
                    _occurrence_safe_cutoff_from_first_tail_row(
                        first_loaded_tail_row,
                        summary_cutoff_order=summary_cutoff_order,
                    )
                )
                if repaired_cutoff < summary_cutoff_order:
                    logger.warning(
                        "[SessionHistoryReadModel] Repaired legacy compaction cutoff in model-context window: "
                        "session=%s occurrence_group=%s cutoff=%s->%s",
                        session_id,
                        repaired_occurrence_group,
                        summary_cutoff_order,
                        repaired_cutoff,
                    )
                    summary_row = _rebuild_compaction_summary_row_with_cutoff(
                        summary_row,
                        repaired_cutoff,
                    )
                    summary_cutoff_order = repaired_cutoff
                    tail_min_message_order = summary_cutoff_order + 1
                    if isinstance(min_message_order, int) and min_message_order >= 0:
                        tail_min_message_order = max(
                            tail_min_message_order,
                            min_message_order,
                        )
                    phase_started = time.perf_counter()
                    history_rows = await load_session_history(
                        repo,
                        session_id=session_id,
                        limit=None,
                        include_multimodal=include_multimodal,
                        min_message_order=tail_min_message_order,
                        display_projection=False,
                        exclude_message_id=exclude_message_id,
                    )
                    _mark_timing(
                        "load_occurrence_repaired_tail_history_ms",
                        phase_started,
                    )

            phase_started = time.perf_counter()
            lineage_selection = _select_missing_latest_summary_origin_from_canonical_lineage(
                summary_candidate_rows,
            )
            if lineage_selection is not None:
                selected_origin, lineage_boundary_orders = lineage_selection
                inter_summary_rows = await _load_compaction_summary_lineage_intermediate_rows(
                    repo,
                    session_id=session_id,
                    boundary_orders=lineage_boundary_orders,
                )
                if inter_summary_rows is not None and not any(
                    _history_row_starts_fresh_compaction_authority(row)
                    for row in [*inter_summary_rows, *history_rows]
                ):
                    summary_row = _rebuild_compaction_summary_row_with_origin(
                        summary_row,
                        selected_origin,
                    )
            if (
                extract_compaction_origin_request_from_summary_content(summary_row.get("content")) is None
                and not any(_history_row_starts_fresh_compaction_authority(row) for row in history_rows)
            ):
                # A rejected older-summary lineage may contain a NEW owner.
                # Verify that ingress independently, but never cross back into
                # the rejected summary's objective on an unavailable/empty scan.
                anchor_min_order = min_message_order
                if lineage_selection is not None:
                    anchor_min_order = max(min_message_order or 0, lineage_selection[1][0] + 1)
                anchor = await _load_latest_compaction_authority_anchor(
                    repo, session_id=session_id, before_message_order=summary_order,
                    min_message_order=anchor_min_order, exclude_message_id=exclude_message_id,
                )
                if anchor is not None:
                    from kait_os_main.core.common.session_compaction_manager import SessionCompactionManager

                    origin = SessionCompactionManager._extract_latest_origin_request([], candidate_items=[{
                        "role": extract_history_row_role(anchor), "content": anchor.get("content"),
                        "metadata": extract_history_row_metadata(anchor),
                    }])
                    if origin is not None:
                        summary_row = _rebuild_compaction_summary_row_with_origin(summary_row, origin)
            _mark_timing("repair_compaction_summary_lineage_ms", phase_started)

            summary_identity = _history_row_identity(summary_row)
            suffix_rows: list[dict[str, Any]] = []
            for row in history_rows:
                if not isinstance(row, dict):
                    continue
                if _history_row_identity(row) == summary_identity:
                    continue
                if is_completed_session_compaction_summary_entry(row):
                    continue
                order = extract_message_order(row)
                if isinstance(order, int) and order <= summary_cutoff_order:
                    continue
                suffix_rows.append(row)

            repair_anchor_row: dict[str, Any] | None = None
            phase_started = time.perf_counter()
            for row in suffix_rows:
                first_tail_role = extract_history_row_role(row)
                break
            _mark_timing("first_tail_role_resolve_ms", phase_started)

            if first_tail_role == "tool":
                first_tail_order = extract_message_order(suffix_rows[0])
                phase_started = time.perf_counter()
                repair_anchor_row = await _load_compaction_projection_repair_anchor_row(
                    repo,
                    session_id=session_id,
                    before_message_order=(
                        first_tail_order
                        if isinstance(first_tail_order, int)
                        else summary_order
                    ),
                    min_message_order=min_message_order,
                )
                _mark_timing("load_repair_anchor_ms", phase_started)

            repair_anchor_loaded = repair_anchor_row is not None
            final_rows = [repair_anchor_row, summary_row, *suffix_rows] if repair_anchor_row is not None else [summary_row, *suffix_rows]
            return final_rows
        except Exception as exc:
            fallback_reason = type(exc).__name__
            if allow_full_history_fallback:
                fallback_to_full_history = True
                record_path_usage(
                    "session_history_model_context_fallback",
                    "session_history_read_model.load_model_context_history_window",
                    detail="fallback_full_history_optimized_window_failure",
                )
                logger.warning(
                    "[SessionHistoryReadModel] Model-context compaction window skipped; falling back to full durable history (session=%s): %s",
                    session_id,
                    exc,
                )
                phase_started = time.perf_counter()
                final_rows = await load_session_history(
                    repo,
                    session_id=session_id,
                    limit=None,
                    include_multimodal=include_multimodal,
                    min_message_order=min_message_order,
                    display_projection=False,
                    exclude_message_id=exclude_message_id,
                )
                _mark_timing("fallback_full_history_ms", phase_started)
            else:
                record_path_usage(
                    "session_history_model_context_fallback",
                    "session_history_read_model.load_model_context_history_window",
                    detail="bounded_optimized_window_failure_fallback",
                )
                logger.warning(
                    "[SessionHistoryReadModel] Model-context compaction window skipped; falling back to bounded durable history (session=%s limit=%s): %s",
                    session_id,
                    bounded_fallback_limit,
                    exc,
                )
                phase_started = time.perf_counter()
                final_rows = await load_session_history(
                    repo,
                    session_id=session_id,
                    limit=bounded_fallback_limit,
                    include_multimodal=include_multimodal,
                    min_message_order=min_message_order,
                    display_projection=False,
                    exclude_message_id=exclude_message_id,
                )
                _mark_timing("bounded_optimized_window_failure_fallback_ms", phase_started)
            return final_rows
    except Exception as exc:
        status = "error"
        error_type = type(exc).__name__
        raise
    finally:
        emit_execution_trace(
            "session_history.model_context_window_timing",
            status=status,
            session_id=str(session_id),
            min_message_order=min_message_order,
            allow_full_history_fallback=allow_full_history_fallback,
            exclude_message_id=str(exclude_message_id) if exclude_message_id is not None else None,
            fallback_message_limit=bounded_fallback_limit,
            summary_found=summary_found,
            summary_order=summary_order,
            tail_min_message_order=tail_min_message_order,
            first_tail_role=first_tail_role,
            repair_anchor_loaded=repair_anchor_loaded,
            fallback_to_full_history=fallback_to_full_history,
            fallback_reason=fallback_reason,
            final_rows=len(final_rows),
            total_ms=round((time.perf_counter() - total_started_at) * 1000, 3),
            error_type=error_type,
            **timings,
        )


async def load_session_history(
    repo: Any,
    session_id: UUID,
    limit: int | None = 50,
    include_multimodal: bool = True,
    min_message_order: int | None = None,
    *,
    display_projection: bool = True,
    exclude_message_id: UUID | str | None = None,
) -> list[dict[str, Any]]:
    """Load durable session history through the session-history read model."""
    _ = include_multimodal
    total_started_at = time.perf_counter()

    query_started_at = time.perf_counter()
    list_kwargs: dict[str, Any] = {
        "session_id": session_id,
        "limit": limit,
        "min_message_order": min_message_order,
    }
    if exclude_message_id is not None and _callable_supports_keyword(
        repo.list_session_messages,
        "exclude_message_id",
    ):
        list_kwargs["exclude_message_id"] = exclude_message_id
    messages = await repo.list_session_messages(**list_kwargs)
    messages = _exclude_durable_message_occurrence(list(messages), exclude_message_id)
    query_ms = (time.perf_counter() - query_started_at) * 1000

    expand_ms = 0.0
    if limit:
        expand_started_at = time.perf_counter()
        messages = await repo._expand_messages_to_turn_boundary(
            session_id=session_id,
            messages=messages,
            min_message_order=min_message_order,
        )

        messages = _exclude_durable_message_occurrence(list(messages), exclude_message_id)
        expand_ms = (time.perf_counter() - expand_started_at) * 1000

    build_started_at = time.perf_counter()
    history_rows = [repo._build_history_row(msg) for msg in messages]
    build_ms = (time.perf_counter() - build_started_at) * 1000

    prune_started_at = time.perf_counter()
    if display_projection:
        history_rows = drop_model_context_only_user_rows(history_rows)
        history_rows = drop_empty_non_marker_assistant_rows(history_rows)
    else:
        # Applying display visibility here breaks otherwise complete receipts
        # before recovery and startup admission can validate their identities.
        history_rows = [row for row in history_rows
                        if not is_empty_non_marker_assistant_row(row) or _is_receipted_provider_row(row)]
    history_rows = suppress_replayed_closed_tool_turn_rows(history_rows)
    prune_ms = (time.perf_counter() - prune_started_at) * 1000

    if not display_projection:
        history_rows = await repair_legacy_continuation_user_execution_identity(
            repo,
            session_id=session_id,
            history_rows=history_rows,
        )

    limit_ms = 0.0
    if limit and len(history_rows) > limit:
        limit_started_at = time.perf_counter()
        history_rows = apply_turn_aware_history_limit(history_rows, limit)
        limit_ms = (time.perf_counter() - limit_started_at) * 1000

    total_ms = (time.perf_counter() - total_started_at) * 1000
    emit_execution_trace(
        "session_history.load_session_history_timing",
        session_id=str(session_id),
        limit=limit,
        include_multimodal=include_multimodal,
        min_message_order=min_message_order,
        display_projection=display_projection,
        exclude_message_id=str(exclude_message_id) if exclude_message_id is not None else None,
        raw_messages=len(messages),
        final_rows=len(history_rows),
        total_ms=round(total_ms, 3),
        query_ms=round(query_ms, 3),
        expand_ms=round(expand_ms, 3),
        build_ms=round(build_ms, 3),
        prune_ms=round(prune_ms, 3),
        limit_ms=round(limit_ms, 3),
    )
    if total_ms >= _HISTORY_READ_WARN_MS:
        observability_logger.warning(
            "[SessionHistoryReadModel][Perf] session=%s total_ms=%.2f query_ms=%.2f expand_ms=%.2f build_ms=%.2f prune_ms=%.2f limit_ms=%.2f raw_messages=%s final_rows=%s limit=%s min_message_order=%s",
            session_id,
            total_ms,
            query_ms,
            expand_ms,
            build_ms,
            prune_ms,
            limit_ms,
            len(messages),
            len(history_rows),
            limit,
            min_message_order,
        )
    elif observability_logger.isEnabledFor(logging.DEBUG):
        observability_logger.debug(
            "[SessionHistoryReadModel][Perf] session=%s total_ms=%.2f query_ms=%.2f expand_ms=%.2f build_ms=%.2f prune_ms=%.2f limit_ms=%.2f raw_messages=%s final_rows=%s limit=%s min_message_order=%s",
            session_id,
            total_ms,
            query_ms,
            expand_ms,
            build_ms,
            prune_ms,
            limit_ms,
            len(messages),
            len(history_rows),
            limit,
            min_message_order,
        )
    return history_rows


def _durable_message_order(message: Any) -> int | None:
    raw_order = getattr(message, "message_order", None)
    if isinstance(raw_order, bool):
        return None
    if isinstance(raw_order, int):
        return raw_order
    try:
        return int(raw_order) if raw_order is not None else None
    except (TypeError, ValueError):
        return None


async def _load_non_empty_display_history_page_before(
    repo: Any,
    session_id: UUID,
    *,
    before_message_order: int,
    limit: int,
    include_multimodal: bool,
    min_message_order: int | None,
) -> dict[str, Any]:
    """Load the next non-empty display page before a durable cursor.

    Durable storage can contain legacy rows that the read model deliberately hides
    from Studio display history (empty assistant placeholders, replayed closed
    tool-turn rows, etc.).  Scroll pagination must skip those hidden windows
    inside the read model instead of returning an empty page that makes the UI
    believe the session start was reached.
    """
    _ = include_multimodal
    cursor = int(before_message_order)
    visited_cursors: set[int] = set()
    skipped_empty_windows = 0
    raw_messages_scanned = 0
    query_ms = 0.0
    expand_ms = 0.0
    build_ms = 0.0
    prune_ms = 0.0
    limit_ms = 0.0

    while cursor > 0 and cursor not in visited_cursors:
        visited_cursors.add(cursor)

        query_started_at = time.perf_counter()
        messages = await repo.list_session_messages_before(
            session_id=session_id,
            before_message_order=cursor,
            limit=limit,
            min_message_order=min_message_order,
        )
        query_ms += (time.perf_counter() - query_started_at) * 1000
        raw_messages_scanned += len(messages)

        if not messages:
            break

        raw_orders = [
            order for order in (_durable_message_order(message) for message in messages)
            if order is not None
        ]
        raw_oldest_message_order = min(raw_orders) if raw_orders else None

        expanded_messages = messages
        expand_started_at = time.perf_counter()
        expanded_messages = await repo._expand_messages_to_turn_boundary(
            session_id=session_id,
            messages=expanded_messages,
            min_message_order=min_message_order,
        )
        expand_ms += (time.perf_counter() - expand_started_at) * 1000

        build_started_at = time.perf_counter()
        history_rows = [repo._build_history_row(msg) for msg in expanded_messages]
        build_ms += (time.perf_counter() - build_started_at) * 1000

        prune_started_at = time.perf_counter()
        history_rows = drop_model_context_only_user_rows(history_rows)
        history_rows = suppress_replayed_closed_tool_turn_rows(drop_empty_non_marker_assistant_rows(history_rows))
        prune_ms += (time.perf_counter() - prune_started_at) * 1000

        if len(history_rows) > limit:
            limit_started_at = time.perf_counter()
            history_rows = apply_turn_aware_history_limit(history_rows, limit)
            limit_ms += (time.perf_counter() - limit_started_at) * 1000

        orders = [order for order in (extract_message_order(row) for row in history_rows) if order is not None]
        if orders:
            return {
                "items": history_rows,
                "oldest_message_order": min(orders),
                "newest_message_order": max(orders),
                "raw_messages_scanned": raw_messages_scanned,
                "skipped_empty_windows": skipped_empty_windows,
                "query_ms": query_ms,
                "expand_ms": expand_ms,
                "build_ms": build_ms,
                "prune_ms": prune_ms,
                "limit_ms": limit_ms,
            }

        skipped_empty_windows += 1
        if raw_oldest_message_order is None or raw_oldest_message_order >= cursor:
            break
        cursor = raw_oldest_message_order

    return {
        "items": [],
        "oldest_message_order": None,
        "newest_message_order": None,
        "raw_messages_scanned": raw_messages_scanned,
        "skipped_empty_windows": skipped_empty_windows,
        "query_ms": query_ms,
        "expand_ms": expand_ms,
        "build_ms": build_ms,
        "prune_ms": prune_ms,
        "limit_ms": limit_ms,
    }


async def load_session_history_page_before(
    repo: Any,
    session_id: UUID,
    *,
    before_message_order: int,
    limit: int = 50,
    include_multimodal: bool = True,
    min_message_order: int | None = None,
) -> dict[str, Any]:
    """Load one bounded display-history page older than ``before_message_order``.

    This is a scroll pagination read-model, not a full-history fallback.  It uses
    ``message_order`` as the durable cursor, expands the page to a safe turn
    boundary, then reports whether any older durable row still exists.
    """
    _ = include_multimodal
    total_started_at = time.perf_counter()
    normalized_limit = max(1, int(limit or 1))
    normalized_before = int(before_message_order)

    if normalized_before <= 0:
        return {
            "items": [],
            "limit": normalized_limit,
            "before_message_order": normalized_before,
            "oldest_message_order": None,
            "newest_message_order": None,
            "next_before_message_order": None,
            "has_more": False,
        }

    page = await _load_non_empty_display_history_page_before(
        repo,
        session_id,
        before_message_order=normalized_before,
        limit=normalized_limit,
        include_multimodal=include_multimodal,
        min_message_order=min_message_order,
    )
    history_rows = page["items"]
    oldest_message_order = page["oldest_message_order"]
    newest_message_order = page["newest_message_order"]
    raw_messages_scanned = page["raw_messages_scanned"]
    skipped_empty_windows = page["skipped_empty_windows"]
    query_ms = page["query_ms"]
    expand_ms = page["expand_ms"]
    build_ms = page["build_ms"]
    prune_ms = page["prune_ms"]
    limit_ms = page["limit_ms"]

    has_more = False
    if oldest_message_order is not None:
        checker = getattr(repo, "session_has_message_before", None)
        if callable(checker):
            has_more = bool(await checker(
                session_id=session_id,
                before_message_order=oldest_message_order,
                min_message_order=min_message_order,
            ))

    total_ms = (time.perf_counter() - total_started_at) * 1000
    emit_execution_trace(
        "session_history.load_session_history_page_before_timing",
        session_id=str(session_id),
        limit=normalized_limit,
        before_message_order=normalized_before,
        min_message_order=min_message_order,
        raw_messages=raw_messages_scanned,
        skipped_empty_windows=skipped_empty_windows,
        final_rows=len(history_rows),
        oldest_message_order=oldest_message_order,
        newest_message_order=newest_message_order,
        has_more=has_more,
        total_ms=round(total_ms, 3),
        query_ms=round(query_ms, 3),
        expand_ms=round(expand_ms, 3),
        build_ms=round(build_ms, 3),
        prune_ms=round(prune_ms, 3),
        limit_ms=round(limit_ms, 3),
    )

    return {
        "items": history_rows,
        "limit": normalized_limit,
        "before_message_order": normalized_before,
        "oldest_message_order": oldest_message_order,
        "newest_message_order": newest_message_order,
        "next_before_message_order": oldest_message_order,
        "has_more": has_more,
    }


async def get_session_display_message_counts(
    repo: Any,
    *,
    session_ids: list[UUID],
    user_id: UUID | None = None,
) -> dict[UUID, int]:
    if not session_ids:
        return {}

    rows = await repo.list_session_display_count_rows(
        session_ids=session_ids,
        user_id=user_id,
    )

    counts: dict[UUID, int] = {session_id: 0 for session_id in session_ids}
    current_session_id: UUID | None = None
    current_history_rows: list[dict[str, Any]] = []

    for row in rows:
        session_id = row.get("session_id")
        if not isinstance(session_id, UUID):
            continue
        if current_session_id is None:
            current_session_id = session_id
        elif session_id != current_session_id:
            counts[current_session_id] = count_display_messages_from_history_rows(current_history_rows)
            current_session_id = session_id
            current_history_rows = []
        current_history_rows.append(build_display_count_history_row(row))

    if current_session_id is not None:
        counts[current_session_id] = count_display_messages_from_history_rows(current_history_rows)

    return counts


__all__ = [
    "apply_turn_aware_history_limit",
    "augment_history_rows_with_journal_recovery",
    "build_display_count_history_row",
    "build_history_row",
    "count_display_messages_from_history_rows",
    "drop_empty_non_marker_assistant_rows",
    "drop_model_context_only_user_rows",
    "expand_messages_to_turn_boundary",
    "get_session_display_message_counts",
    "has_explicit_terminal_assistant_finality",
    "is_empty_non_marker_assistant_row",
    "is_model_context_only_user_row",
    "is_provisional_assistant_stream_progress_metadata",
    "load_model_context_history_window",
    "load_session_history",
    "project_assistant_response_finality",
    "repair_interleaved_execution_history_blocks",
    "rows_belong_to_same_turn",
    "suppress_interrupted_background_replay_for_model",
    "suppress_replayed_closed_tool_turn_rows",
]
