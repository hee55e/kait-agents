"""Terminal finality contract helpers.

This module is the shared semantic owner for the small but critical question:
"may a turn be finalized as visible assistant output after tool activity?"

It intentionally does not own journal durability, transcript persistence, or UI
rendering.  Those owners stay in Layer 2/session/frontend paths.  The contract
here only normalizes terminal-finality predicates so GraphExecutor,
ExecutionFinalizer, StreamHandler, and conversation persistence do not each
re-invent slightly different answers for text-only, media-only, tool-only, and
provider-non-terminal cases.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any
from uuid import UUID

from kait_os_main.core.common.cognitive_segment import (
    is_control_only_segment_type,
    is_non_renderable_segment_type,
    is_non_tool_render_signal_segment_type,
    is_tool_call_segment_type,
    is_tool_result_segment_type,
    materialize_cognitive_segments_from_metadata,
)
from kait_os_main.core.common.content import extract_text, has_visible_content
from kait_os_main.core.common.enums import RuntimeTransitionReason, SegmentType

from kait_os_main.core.common.persistable_processors import resolve_persistable_processors
from kait_os_main.core.common.segment_registry import normalize_segment_type
from kait_os_main.core.security.secret_key import resolve_explicit_shared_secret_key
from kait_os_main.utils.json_utils import clone_json_value

POST_TOOL_FINAL_MISSING_REASON = RuntimeTransitionReason.POST_TOOL_FINAL_MISSING.value
POST_TOOL_FINAL_MISSING_DIAGNOSTIC = "terminal_tool_activity_without_resolved_post_tool_final"
PROVIDER_RESPONSE_STILL_IN_PROGRESS_REASON = "provider_response_still_in_progress"
PROVIDER_RESPONSE_NON_TERMINAL_REASON = "provider_response_non_terminal"

PROVIDER_RESPONSE_INCOMPLETE_REASON = "provider_response_incomplete"
OPEN_TOOL_CALL_IDS_PENDING_REASON = "open_tool_call_ids_pending"

POST_TOOL_FINAL_MISSING_REASONS = frozenset(
    {
        POST_TOOL_FINAL_MISSING_REASON,
        POST_TOOL_FINAL_MISSING_DIAGNOSTIC,
    }
)
POST_TOOL_FINALIZATION_INTERRUPT_REASONS = frozenset(
    {
        POST_TOOL_FINAL_MISSING_REASON,
        POST_TOOL_FINAL_MISSING_DIAGNOSTIC,
        PROVIDER_RESPONSE_STILL_IN_PROGRESS_REASON,
        PROVIDER_RESPONSE_NON_TERMINAL_REASON,
        OPEN_TOOL_CALL_IDS_PENDING_REASON,
    }
)
PROVIDER_RESPONSE_SUCCESS_TERMINAL_STATUSES = frozenset(
    {"completed", "complete", "succeeded", "success", "done"}
)
# OpenAI Responses can terminate with status="incomplete" after producing
# visible output, for example due to provider-side output limits. That status
# is a partial terminal state, not success or an in-flight lifecycle state.
# This shared predicate preserves that distinction; the Conversation owner
# retains produced output and raw metadata while projecting the turn as
# pipeline_interrupted with a PARTIAL warning.
PROVIDER_RESPONSE_PARTIAL_TERMINAL_STATUSES = frozenset({"incomplete"})
PROVIDER_RESPONSE_IN_PROGRESS_STATUSES = frozenset(
    {"in_progress", "running", "queued", "pending", "requires_action"}
)
TOOL_ACTIVITY_TERMINAL_STATUSES = frozenset(
    {"completed", "complete", "success", "succeeded", "done", "error", "failed", "interrupted", "cancelled"}
)
TOOL_ACTIVITY_OPEN_STATUSES = frozenset({"running", "in_progress", "pending", "queued", "requires_action"})
TOOL_ACTIVITY_PROGRESS_ONLY_STATUSES = frozenset({"started", "partial", "delta", "streaming", "arguments_delta"})


WORKER_WAIT_RUNTIME_YIELD_METADATA_KEY = "_runtime_yield"

WORKER_WAIT_RUNTIME_YIELD_AUTHORIZATION_METADATA_KEY = "_runtime_yield_authorization"
WORKER_WAIT_RUNTIME_YIELD_GRAPH_AUTHORITY = "graph_finalization"
WORKER_WAIT_RUNTIME_YIELD_AUTHORIZATION_VERSION = "kait.worker_wait_terminal.v2"
WORKER_WAIT_TERMINAL_AUTHORITY_RECEIPT_KEY = "worker_wait_terminal_authority"
WORKER_WAIT_TERMINAL_AUTHORITY_RECEIPT_VERSION = "kait.pending_worker_wake_authority.v2"
WORKER_WAIT_RUNTIME_YIELD_REASON = RuntimeTransitionReason.YIELD_WAITING_FOR_WORKER.value
WORKER_WAIT_RUNTIME_YIELD_PROGRESS_STATE = "waiting_worker_result"
WORKER_WAIT_RUNTIME_YIELD_RECEIPT = {
    "reason": WORKER_WAIT_RUNTIME_YIELD_REASON,
    "wake_on": ["worker_fact"],
    "visibility": "silent",
}
WORKER_WAIT_TRUSTED_ACK_EVIDENCE_KEY = "worker_wait_trusted_ack_evidence"
WORKER_WAIT_TRUSTED_ACK_EVIDENCE_VERSION = "kait.worker_wait_ack_evidence.v1"


# Delegate arguments are untrusted provider evidence.  Authorization must bind
# the complete value, never a truncated surrogate, but malformed/deep/cyclic
# structures must be rejected before recursive JSON helpers can escape the
# fail-closed finality boundary.
_WORKER_WAIT_ARGUMENT_MAX_DEPTH = 64
_WORKER_WAIT_ARGUMENT_MAX_ITEMS = 10_000
_WORKER_WAIT_ARGUMENT_MAX_STRING_CHARS = 4 * 1024 * 1024
_WORKER_WAIT_ARGUMENT_MAX_JSON_TEXT_CHARS = 4 * 1024 * 1024
_WORKER_WAIT_ARGUMENT_MAX_CANONICAL_BYTES = 4 * 1024 * 1024


def build_worker_wait_runtime_yield_receipt(recursion_state: Any) -> dict[str, Any] | None:
    """Project verified recursion worker-wait state into terminal runtime metadata."""
    if not isinstance(recursion_state, dict):
        return None
    terminal_reason = recursion_state.get("terminal_reason")
    semantic_progress_state = recursion_state.get("semantic_progress_state")
    if not isinstance(terminal_reason, str) or terminal_reason != WORKER_WAIT_RUNTIME_YIELD_REASON:
        return None
    if (
        not isinstance(semantic_progress_state, str)
        or semantic_progress_state != WORKER_WAIT_RUNTIME_YIELD_PROGRESS_STATE
    ):
        return None
    return clone_json_value(WORKER_WAIT_RUNTIME_YIELD_RECEIPT)


def is_verified_worker_wait_runtime_yield(metadata: dict[str, Any] | None) -> bool:
    """Accept only the exact wake-backed worker-wait terminal receipt."""
    if not isinstance(metadata, dict):
        return False
    marker = metadata.get(WORKER_WAIT_RUNTIME_YIELD_METADATA_KEY)
    if not isinstance(marker, dict):
        return False
    return marker == WORKER_WAIT_RUNTIME_YIELD_RECEIPT


def is_progress_only_tool_activity_segment(segment: dict[str, Any]) -> bool:
    """Return true for live provider progress that is not an executable tool turn.

    OpenAI Responses ``output_item.added`` / argument delta and Anthropic
    ``content_block_start`` / ``input_json_delta`` style events are useful UI
    progress, but they are not committed tool calls.  They must not create
    unresolved canonical-turn blockers unless a complete provider item is later
    admitted as a real tool call.
    """
    if not isinstance(segment, dict):
        return False
    if bool(segment.get("live_progress_only")):
        return True
    status = str(segment.get("status") or "").strip().lower()
    return status in TOOL_ACTIVITY_PROGRESS_ONLY_STATUSES


def is_terminal_tool_activity_status(value: Any) -> bool:
    return str(value or "").strip().lower() in TOOL_ACTIVITY_TERMINAL_STATUSES


def is_open_tool_call_segment(segment: dict[str, Any]) -> bool:
    """Return true only for a live/open tool-call segment.

    This is a projection helper, not a persistence owner.  It is shared so
    terminal stream emission does not independently redefine which completed
    tool calls should *not* be closed with synthetic interrupted results.
    """
    if not isinstance(segment, dict) or not is_tool_call_segment_type(segment.get("type")):
        return False
    status = str(segment.get("status") or "").strip().lower()
    if is_terminal_tool_activity_status(status):
        return False
    if is_progress_only_tool_activity_segment(segment):
        return False
    if bool(segment.get("isExecuting")):
        return True
    if segment.get("completed") is False:
        return True
    return status in TOOL_ACTIVITY_OPEN_STATUSES


def is_resolved_tool_activity_segment(segment: dict[str, Any]) -> bool:
    """Return true when a cognitive tool segment already has terminal result semantics."""
    if not isinstance(segment, dict):
        return False
    segment_type = segment.get("type")
    if is_tool_result_segment_type(segment_type):
        return True
    if not is_tool_call_segment_type(segment_type):
        return False
    status = str(segment.get("status") or "").strip().lower()
    if is_progress_only_tool_activity_segment(segment):
        return False
    if is_terminal_tool_activity_status(status):
        return True
    if segment.get("completed") is True and not segment.get("isExecuting"):
        return True
    return any(segment.get(key) not in (None, "", []) for key in ("result", "output", "error"))


def is_post_tool_final_missing_reason(value: Any) -> bool:
    """Return true for all spellings that mean post-tool final output is missing."""
    return str(value or "").strip().lower() in POST_TOOL_FINAL_MISSING_REASONS


def is_post_tool_final_missing_stream_error(stream_error: dict[str, Any] | None) -> bool:
    """Inspect a stream_error envelope for the post-tool-final-missing contract."""
    if not isinstance(stream_error, dict):
        return False
    for key in ("reason", "normalized_reason", "diagnostic", "stream_cutoff_kind", "transition_reason"):
        if is_post_tool_final_missing_reason(stream_error.get(key)):
            return True
    return False


def is_terminal_finalization_interrupt_reason(value: Any) -> bool:
    """Return true for terminal-finalization reasons that preserve interrupted truth."""
    return str(value or "").strip().lower() in POST_TOOL_FINALIZATION_INTERRUPT_REASONS


def normalize_provider_response_status(value: Any) -> str:
    return str(value or "").strip().lower()


def provider_response_terminal(response_status: Any) -> bool:
    """Return true when the provider lifecycle is no longer pending.

    Unknown/missing status is treated as terminal for backward compatibility.
    ``incomplete`` is terminal-but-partial: it may still carry visible final
    output and must not be treated like ``in_progress``.
    """
    normalized = normalize_provider_response_status(response_status)
    if not normalized:
        return True
    return normalized in PROVIDER_RESPONSE_SUCCESS_TERMINAL_STATUSES.union(
        PROVIDER_RESPONSE_PARTIAL_TERMINAL_STATUSES
    )



def provider_response_successful_terminal(response_status: Any) -> bool:
    """Return true for successful terminal states under the legacy shared contract.

    Missing status remains accepted for backward-compatible goal silent-close
    classification. Security-sensitive worker-wait finality uses the stricter
    ``worker_provider_response_successful_terminal`` predicate instead.
    """
    normalized = normalize_provider_response_status(response_status)
    if not normalized:
        return True
    return normalized in PROVIDER_RESPONSE_SUCCESS_TERMINAL_STATUSES


def worker_provider_response_successful_terminal(response_status: Any) -> bool:
    """Require an exact lowercase provider success string for worker-wait finality."""
    return (
        isinstance(response_status, str)
        and response_status in PROVIDER_RESPONSE_SUCCESS_TERMINAL_STATUSES
    )


def _exact_nonempty_text(value: Any) -> str | None:
    if not isinstance(value, str) or not value or value.strip() != value:
        return None
    return value



def _canonical_worker_wait_ai_id(value: Any) -> str | None:
    """Return one exact canonical UUID string for signed worker identity."""

    normalized = _exact_nonempty_text(value)
    if normalized is None:
        return None
    try:
        parsed = UUID(normalized)
    except (TypeError, ValueError):
        return None
    canonical = str(parsed)
    return canonical if normalized == canonical else None


def _bounded_worker_wait_json_object(value: Any) -> dict[str, Any] | None:
    """Clone one complete JSON object within explicit authorization bounds."""
    if type(value) is not dict:
        return None

    root_holder: list[Any] = [None]
    active_container_ids: set[int] = set()
    item_count = 0
    string_char_count = 0
    # operation, source/id, target parent, target key/index, depth
    stack: list[tuple[str, Any, Any, Any, int]] = [
        ("visit", value, root_holder, 0, 0)
    ]

    while stack:
        operation, source, target, target_key, depth = stack.pop()
        if operation == "leave":
            active_container_ids.discard(int(source))
            continue

        item_count += 1
        if item_count > _WORKER_WAIT_ARGUMENT_MAX_ITEMS:
            return None
        if depth > _WORKER_WAIT_ARGUMENT_MAX_DEPTH:
            return None

        if source is None or type(source) in {bool, int}:
            target[target_key] = source
            continue
        if type(source) is float:
            if source != source or source in {float("inf"), float("-inf")}:
                return None
            target[target_key] = source
            continue
        if type(source) is str:
            string_char_count += len(source)
            if string_char_count > _WORKER_WAIT_ARGUMENT_MAX_STRING_CHARS:
                return None
            target[target_key] = source
            continue

        if type(source) is dict:
            if item_count + len(source) > _WORKER_WAIT_ARGUMENT_MAX_ITEMS:
                return None
            source_id = id(source)
            if source_id in active_container_ids:
                return None
            cloned_dict: dict[str, Any] = {}
            target[target_key] = cloned_dict
            active_container_ids.add(source_id)
            stack.append(("leave", source_id, None, None, depth))
            for key, child in reversed(list(source.items())):
                if type(key) is not str:
                    return None
                string_char_count += len(key)
                if string_char_count > _WORKER_WAIT_ARGUMENT_MAX_STRING_CHARS:
                    return None
                stack.append(("visit", child, cloned_dict, key, depth + 1))
            continue

        if type(source) is list:
            if item_count + len(source) > _WORKER_WAIT_ARGUMENT_MAX_ITEMS:
                return None
            source_id = id(source)
            if source_id in active_container_ids:
                return None
            cloned_list: list[Any] = [None] * len(source)
            target[target_key] = cloned_list
            active_container_ids.add(source_id)
            stack.append(("leave", source_id, None, None, depth))
            for index in range(len(source) - 1, -1, -1):
                stack.append(("visit", source[index], cloned_list, index, depth + 1))
            continue

        return None

    cloned = root_holder[0]
    return cloned if type(cloned) is dict else None


def _decode_worker_wait_tool_payload(value: Any) -> dict[str, Any] | None:
    if type(value) is dict:
        return _bounded_worker_wait_json_object(value)
    if not isinstance(value, str):
        try:
            value = extract_text(value)
        except (TypeError, ValueError, OverflowError, RecursionError):
            return None
    if not value.strip() or len(value) > _WORKER_WAIT_ARGUMENT_MAX_JSON_TEXT_CHARS:
        return None
    try:
        decoded = json.loads(value)
    except (TypeError, ValueError, json.JSONDecodeError, RecursionError):
        return None
    return _bounded_worker_wait_json_object(decoded)


def _canonical_worker_wait_delegate_arguments_sha256(
    arguments: dict[str, Any],
) -> str | None:
    """Bind the complete decoded delegate arguments without copying plaintext."""
    bounded_arguments = _bounded_worker_wait_json_object(arguments)
    if bounded_arguments is None:
        return None
    try:
        canonical_arguments = json.dumps(
            bounded_arguments,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError, OverflowError, RecursionError):
        return None
    if len(canonical_arguments) > _WORKER_WAIT_ARGUMENT_MAX_CANONICAL_BYTES:
        return None
    return hashlib.sha256(canonical_arguments).hexdigest()


def _canonical_worker_wait_tool_calls(row: dict[str, Any]) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    tool_calls = row.get("tool_calls")
    if isinstance(tool_calls, list):
        for tool_call in tool_calls:
            if not isinstance(tool_call, dict):
                continue
            function = tool_call.get("function") if isinstance(tool_call.get("function"), dict) else {}
            calls.append(
                {
                    "tool_call_id": tool_call.get("id") or tool_call.get("tool_call_id"),
                    "tool_name": function.get("name") or tool_call.get("name"),
                    "arguments": function.get("arguments") if "arguments" in function else tool_call.get("arguments"),
                }
            )

    content = row.get("content")
    if isinstance(content, list):
        for part in content:
            if not isinstance(part, dict) or str(part.get("type") or "").strip().lower() != "tool_use":
                continue
            calls.append(
                {
                    "tool_call_id": part.get("id") or part.get("tool_use_id") or part.get("tool_call_id"),
                    "tool_name": part.get("name"),
                    "arguments": part.get("input"),
                }
            )
    return calls


def resolve_canonical_worker_wait_ack_evidence(
    canonical_turn_transcript: Any,
) -> dict[str, Any] | None:
    """Resolve one exact ai_network yield ACK from the canonical turn transcript."""
    if not isinstance(canonical_turn_transcript, list):
        return None

    yield_calls: dict[str, dict[str, Any]] = {}
    call_representations: dict[str, tuple[str, str, str]] = {}
    ambiguous_call_ids: set[str] = set()
    for row in canonical_turn_transcript:
        if not isinstance(row, dict) or str(row.get("role") or "").strip().lower() != "assistant":
            continue
        for call in _canonical_worker_wait_tool_calls(row):
            call_id = _exact_nonempty_text(call.get("tool_call_id"))
            if not call_id:
                continue
            tool_name = _exact_nonempty_text(call.get("tool_name"))
            arguments = _decode_worker_wait_tool_payload(call.get("arguments"))
            if not tool_name or arguments is None:
                ambiguous_call_ids.add(call_id)
                continue
            normalized_tool_name = tool_name.lower()
            arguments_sha256 = _canonical_worker_wait_delegate_arguments_sha256(arguments)
            target_ai_id = _canonical_worker_wait_ai_id(arguments.get("target_ai_id"))
            if arguments_sha256 is None or target_ai_id is None:
                ambiguous_call_ids.add(call_id)
                continue

            representation = (normalized_tool_name, arguments_sha256, target_ai_id)
            existing_representation = call_representations.get(call_id)
            if (
                existing_representation is not None
                and existing_representation != representation
            ):
                ambiguous_call_ids.add(call_id)
                continue
            call_representations[call_id] = representation

            if normalized_tool_name != "ai_network":
                continue
            if (
                arguments.get("action") != "delegate"
                or arguments.get("result_policy") != "notify"
                or arguments.get("parent_disposition") != "yield_until_result"
            ):
                continue
            normalized_call = {
                "tool_name": normalized_tool_name,
                "tool_call_id": call_id,
                "action": "delegate",
                "result_policy": "notify",
                "parent_disposition": "yield_until_result",
                "delegate_arguments_sha256": arguments_sha256,
                "target_ai_id": target_ai_id,
            }
            existing = yield_calls.get(call_id)
            if existing is not None and existing != normalized_call:
                ambiguous_call_ids.add(call_id)
                continue
            yield_calls[call_id] = normalized_call

    for call_id in ambiguous_call_ids:
        yield_calls.pop(call_id, None)
    if len(yield_calls) != 1:
        return None

    call_id, call_evidence = next(iter(yield_calls.items()))
    matched_ack: dict[str, Any] | None = None
    for row in canonical_turn_transcript:
        if not isinstance(row, dict) or str(row.get("role") or "").strip().lower() != "tool":
            continue
        result_call_id = _exact_nonempty_text(row.get("tool_call_id") or row.get("id"))
        if result_call_id != call_id:
            continue
        result_tool_name = _exact_nonempty_text(row.get("name"))
        if not result_tool_name or result_tool_name.lower() != call_evidence["tool_name"]:
            return None
        payload = _decode_worker_wait_tool_payload(row.get("content"))
        if payload is None or payload.get("success") is not True:
            return None
        if (
            payload.get("event_type") != "delegate_registered"
            or payload.get("result_policy") != "notify"
            or payload.get("parent_disposition") != "yield_until_result"
            or payload.get("status") != "auto_wake_registered"
        ):
            return None

        ticket_id = _exact_nonempty_text(payload.get("ticket_id"))
        ack_target_ai_id = _canonical_worker_wait_ai_id(payload.get("target_ai_id"))
        if not ticket_id or ack_target_ai_id != call_evidence["target_ai_id"]:
            return None
        try:
            UUID(ticket_id)
        except (TypeError, ValueError):
            return None

        delivery = payload.get("delivery")
        coordination = payload.get("coordination")
        if not isinstance(delivery, dict) or not isinstance(coordination, dict):
            return None
        if (
            delivery.get("registered") is not True
            or delivery.get("fetch_required") is not False
            or coordination.get("may_yield_current_turn") is not True
            or coordination.get("parent_disposition") != "yield_until_result"
        ):
            return None

        continuation = delivery.get("continuation")
        normalized_delivery = {
            "mode": delivery.get("mode"),
            "registered": True,
            "result_owner": delivery.get("result_owner"),
            "continuation": continuation,
            "fetch_required": False,
        }
        if continuation == "worker_fact_terminal_parent_continuation":
            if (
                delivery.get("mode") != "auto_wake"
                or delivery.get("result_owner") != "execution_event_journal.worker_fact"
            ):
                return None
        elif continuation == "delegation_evidence_cohort_synthesis":
            evidence_cohort = payload.get("evidence_cohort")
            if not isinstance(evidence_cohort, dict):
                return None
            cohort_id = _exact_nonempty_text(evidence_cohort.get("cohort_id"))
            try:
                UUID(cohort_id or "")
            except (TypeError, ValueError):
                return None
            slot_id = _exact_nonempty_text(evidence_cohort.get("slot_id"))
            if (
                delivery.get("mode") != "cohort_barrier"
                or delivery.get("result_owner") != "execution_event_journal.worker_fact"
                or delivery.get("per_worker_parent_wake") is not False
                or not slot_id
                or len(slot_id) > 120
                or not isinstance(evidence_cohort.get("required"), bool)
                or evidence_cohort.get("registration") != "durable"
                or evidence_cohort.get("completion_barrier")
                != "all_required_slots_terminal_then_exactly_once_synthesis"
                or evidence_cohort.get("per_worker_parent_wake") is not False
            ):
                return None
            normalized_delivery["per_worker_parent_wake"] = False
        else:
            return None

        normalized_ack = {
            **call_evidence,
            "success": True,
            "event_type": "delegate_registered",
            "ticket_id": ticket_id,
            "status": "auto_wake_registered",
            "delivery": normalized_delivery,
            "coordination": {
                "parent_disposition": "yield_until_result",
                "may_yield_current_turn": True,
            },
        }
        if continuation == "delegation_evidence_cohort_synthesis":
            normalized_ack["evidence_cohort"] = {
                "cohort_id": cohort_id,
                "slot_id": slot_id,
                "required": evidence_cohort.get("required"),
                "registration": "durable",
                "completion_barrier": "all_required_slots_terminal_then_exactly_once_synthesis",
                "per_worker_parent_wake": False,
            }
        if matched_ack is not None:
            return None
        matched_ack = normalized_ack

    return matched_ack


def build_worker_wait_trusted_ack_evidence(
    canonical_turn_transcript: Any,
) -> dict[str, Any] | None:
    """Wrap one recursion-resolved ACK as versioned trusted internal evidence."""
    normalized_ack = resolve_canonical_worker_wait_ack_evidence(canonical_turn_transcript)
    if normalized_ack is None:
        return None
    return {
        "version": WORKER_WAIT_TRUSTED_ACK_EVIDENCE_VERSION,
        "worker_wait_ack": clone_json_value(normalized_ack),
    }


def validate_worker_wait_trusted_ack_evidence(evidence: Any) -> dict[str, Any] | None:
    """Fail closed unless internal evidence is the exact normalized v1 shape."""
    if not isinstance(evidence, dict) or set(evidence) != {"version", "worker_wait_ack"}:
        return None
    if evidence.get("version") != WORKER_WAIT_TRUSTED_ACK_EVIDENCE_VERSION:
        return None
    worker_wait_ack = evidence.get("worker_wait_ack")
    if not isinstance(worker_wait_ack, dict):
        return None
    allowed_keys = {
        "tool_name",
        "tool_call_id",
        "action",
        "success",
        "event_type",
        "result_policy",
        "parent_disposition",
        "delegate_arguments_sha256",
        "target_ai_id",
        "ticket_id",
        "status",
        "delivery",
        "coordination",
        "evidence_cohort",
    }
    if not set(worker_wait_ack).issubset(allowed_keys):
        return None
    if set(worker_wait_ack) - {"evidence_cohort"} != allowed_keys - {"evidence_cohort"}:
        return None
    tool_call_id = _exact_nonempty_text(worker_wait_ack.get("tool_call_id"))
    target_ai_id = _canonical_worker_wait_ai_id(worker_wait_ack.get("target_ai_id"))
    ticket_id = _exact_nonempty_text(worker_wait_ack.get("ticket_id"))
    supplied_digest = _exact_nonempty_text(worker_wait_ack.get("delegate_arguments_sha256"))
    if not tool_call_id or target_ai_id is None or not ticket_id or supplied_digest is None:
        return None
    try:
        UUID(ticket_id)
        if len(supplied_digest) != 64:
            return None
        int(supplied_digest, 16)
    except (TypeError, ValueError):
        return None
    if (
        worker_wait_ack.get("tool_name") != "ai_network"
        or worker_wait_ack.get("action") != "delegate"
        or worker_wait_ack.get("success") is not True
        or worker_wait_ack.get("event_type") != "delegate_registered"
        or worker_wait_ack.get("result_policy") != "notify"
        or worker_wait_ack.get("parent_disposition") != "yield_until_result"
        or worker_wait_ack.get("status") != "auto_wake_registered"
        or worker_wait_ack.get("target_ai_id") != target_ai_id
    ):
        return None
    delivery = worker_wait_ack.get("delivery")
    coordination = worker_wait_ack.get("coordination")
    if not isinstance(delivery, dict) or not isinstance(coordination, dict):
        return None
    if coordination != {
        "parent_disposition": "yield_until_result",
        "may_yield_current_turn": True,
    }:
        return None
    continuation = delivery.get("continuation")
    if continuation == "worker_fact_terminal_parent_continuation":
        if set(delivery) != {
            "mode",
            "registered",
            "result_owner",
            "continuation",
            "fetch_required",
        }:
            return None
        if (
            delivery.get("mode") != "auto_wake"
            or delivery.get("registered") is not True
            or delivery.get("result_owner") != "execution_event_journal.worker_fact"
            or delivery.get("fetch_required") is not False
            or "evidence_cohort" in worker_wait_ack
        ):
            return None
    elif continuation == "delegation_evidence_cohort_synthesis":
        if set(delivery) != {
            "mode",
            "registered",
            "result_owner",
            "continuation",
            "fetch_required",
            "per_worker_parent_wake",
        }:
            return None
        evidence_cohort = worker_wait_ack.get("evidence_cohort")
        if not isinstance(evidence_cohort, dict):
            return None
        cohort_id = _exact_nonempty_text(evidence_cohort.get("cohort_id"))
        slot_id = _exact_nonempty_text(evidence_cohort.get("slot_id"))
        try:
            UUID(cohort_id or "")
        except (TypeError, ValueError):
            return None
        if (
            delivery.get("mode") != "cohort_barrier"
            or delivery.get("registered") is not True
            or delivery.get("result_owner") != "execution_event_journal.worker_fact"
            or delivery.get("fetch_required") is not False
            or delivery.get("per_worker_parent_wake") is not False
            or set(evidence_cohort) != {
                "cohort_id",
                "slot_id",
                "required",
                "registration",
                "completion_barrier",
                "per_worker_parent_wake",
            }
            or not slot_id
            or len(slot_id) > 120
            or not isinstance(evidence_cohort.get("required"), bool)
            or evidence_cohort.get("registration") != "durable"
            or evidence_cohort.get("completion_barrier")
            != "all_required_slots_terminal_then_exactly_once_synthesis"
            or evidence_cohort.get("per_worker_parent_wake") is not False
        ):
            return None
    else:
        return None
    return clone_json_value(worker_wait_ack)


def resolve_worker_wait_ack_authorization_evidence(
    *,
    canonical_turn_transcript: Any,
    trusted_ack_evidence: Any = None,
) -> dict[str, Any] | None:
    """Prefer canonical structured ACKs and use trusted evidence only if absent."""
    canonical_ack = resolve_canonical_worker_wait_ack_evidence(canonical_turn_transcript)
    if trusted_ack_evidence is None:
        return canonical_ack

    trusted_ack = validate_worker_wait_trusted_ack_evidence(trusted_ack_evidence)
    if trusted_ack is None:
        return None
    if canonical_ack is not None and trusted_ack != canonical_ack:
        return None
    return canonical_ack if canonical_ack is not None else trusted_ack


def _canonical_worker_wait_authorization_bytes(
    payload: dict[str, Any],
) -> bytes | None:
    unsigned_envelope = {
        "version": WORKER_WAIT_RUNTIME_YIELD_AUTHORIZATION_VERSION,
        "payload": payload,
    }
    try:
        return json.dumps(
            unsigned_envelope,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError, OverflowError, RecursionError):
        return None


def build_graph_worker_wait_runtime_yield_authorization(
    *,
    execution_id: Any,
    turn_id: Any,
    processor_id: Any,
    step: Any,
    receipt: Any,
    response_status: Any,
    canonical_tool_activity_resolved: Any,
    visible_output: Any,
    canonical_turn_transcript: Any,
    trusted_ack_evidence: Any = None,
) -> dict[str, Any] | None:
    """Build a versioned HMAC envelope after contextual Graph finality validation."""
    shared_secret = resolve_explicit_shared_secret_key()
    normalized_execution_id = _exact_nonempty_text(execution_id)
    normalized_turn_id = _exact_nonempty_text(turn_id)
    normalized_processor_id = _exact_nonempty_text(processor_id)
    if not shared_secret or not normalized_execution_id or not normalized_turn_id or not normalized_processor_id:
        return None
    if isinstance(step, bool) or not isinstance(step, (int, str)):
        return None
    if isinstance(step, str) and (not step or step.strip() != step):
        return None
    if receipt != WORKER_WAIT_RUNTIME_YIELD_RECEIPT:
        return None
    if not worker_provider_response_successful_terminal(response_status):
        return None
    if canonical_tool_activity_resolved is not True or visible_output is not False:
        return None
    normalized_worker_wait_ack = resolve_worker_wait_ack_authorization_evidence(
        canonical_turn_transcript=canonical_turn_transcript,
        trusted_ack_evidence=trusted_ack_evidence,
    )
    if normalized_worker_wait_ack is None:
        return None

    payload = {
        "canonical_tool_activity_resolved": True,
        "execution_id": normalized_execution_id,
        "processor_id": normalized_processor_id,
        "provider_response_status": response_status,
        "receipt": clone_json_value(receipt),
        "step": clone_json_value(step),
        "turn_id": normalized_turn_id,
        "visible_output": False,
        "worker_wait_ack": clone_json_value(normalized_worker_wait_ack),
    }
    canonical_authorization = _canonical_worker_wait_authorization_bytes(payload)
    if canonical_authorization is None:
        return None
    try:
        signature = hmac.new(
            shared_secret.encode("utf-8"),
            canonical_authorization,
            hashlib.sha256,
        ).hexdigest()
    except (TypeError, ValueError, OverflowError, RecursionError):
        return None
    return {
        "version": WORKER_WAIT_RUNTIME_YIELD_AUTHORIZATION_VERSION,
        "payload": payload,
        "signature": signature,
    }


def is_graph_authorized_worker_wait_silent_close_event(
    event_type: Any,
    event_data: dict[str, Any] | None,
) -> bool:
    """Verify Graph-projected worker-wait authority at a downstream event boundary."""
    if event_type not in {"pipeline_end", "pipeline_status_update"} or not isinstance(event_data, dict):
        return False
    if event_data.get("interrupted") is True or has_visible_content(event_data.get("final_response")):
        return False

    event_metadata = event_data.get("metadata")
    if not isinstance(event_metadata, dict) or not is_verified_worker_wait_runtime_yield(event_metadata):
        return False
    if isinstance(event_metadata.get("stream_error"), dict):
        return False
    authorization = event_metadata.get(WORKER_WAIT_RUNTIME_YIELD_AUTHORIZATION_METADATA_KEY)
    if not isinstance(authorization, dict):
        return False
    if set(authorization) != {"version", "payload", "signature"}:
        return False

    execution_id = _exact_nonempty_text(event_data.get("execution_id"))
    turn_id = _exact_nonempty_text(event_data.get("turn_id"))
    if not execution_id or not turn_id:
        return False

    authorized_count = 0
    for processor in resolve_persistable_processors(event_data, dict_only=True):
        processor_metadata = processor.get("metadata")
        if not isinstance(processor_metadata, dict):
            continue
        if has_visible_content(processor.get("output")):
            continue
        if isinstance(processor_metadata.get("stream_error"), dict):
            continue
        if not is_verified_worker_wait_runtime_yield(processor_metadata):
            continue
        receipt = processor_metadata.get(WORKER_WAIT_RUNTIME_YIELD_METADATA_KEY)
        canonical_turn_transcript = processor_metadata.get("canonical_turn_transcript")
        trusted_ack_evidence = processor_metadata.get(WORKER_WAIT_TRUSTED_ACK_EVIDENCE_KEY)
        expected = build_graph_worker_wait_runtime_yield_authorization(
            execution_id=execution_id,
            turn_id=turn_id,
            processor_id=processor.get("processor_id"),
            step=processor.get("step"),
            receipt=receipt,
            response_status=processor_metadata.get("response_status"),
            canonical_tool_activity_resolved=True,
            visible_output=False,
            canonical_turn_transcript=canonical_turn_transcript,
            trusted_ack_evidence=trusted_ack_evidence,
        )
        if expected is None:
            continue
        if authorization.get("version") != expected["version"]:
            continue
        if authorization.get("payload") != expected["payload"]:
            continue
        supplied_signature = authorization.get("signature")
        if not isinstance(supplied_signature, str) or not hmac.compare_digest(
            supplied_signature,
            expected["signature"],
        ):
            continue
        if processor_metadata.get(WORKER_WAIT_RUNTIME_YIELD_AUTHORIZATION_METADATA_KEY) != authorization:
            continue
        if event_metadata.get("response_status") != expected["payload"]["provider_response_status"]:
            continue
        if event_metadata.get(WORKER_WAIT_RUNTIME_YIELD_METADATA_KEY) != receipt:
            continue
        authorized_count += 1

    return authorized_count == 1


def _verify_worker_wait_authorization_envelope(
    authorization: Any,
) -> dict[str, Any] | None:
    if not isinstance(authorization, dict) or set(authorization) != {
        "version",
        "payload",
        "signature",
    }:
        return None
    if authorization.get("version") != WORKER_WAIT_RUNTIME_YIELD_AUTHORIZATION_VERSION:
        return None
    payload = authorization.get("payload")
    signature = authorization.get("signature")
    if not isinstance(payload, dict) or not isinstance(signature, str):
        return None
    shared_secret = resolve_explicit_shared_secret_key()
    canonical_authorization = _canonical_worker_wait_authorization_bytes(payload)
    if not shared_secret or canonical_authorization is None:
        return None
    expected_signature = hmac.new(
        shared_secret.encode("utf-8"),
        canonical_authorization,
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(signature, expected_signature):
        return None
    return payload


def resolve_graph_authorized_worker_wait_terminal_authority(
    event_type: Any,
    event_data: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Project one verified signed worker wait into a durable terminal receipt.

    The receipt intentionally retains the signed authorization but not plaintext
    delegate arguments. Its ACK evidence is bound to the exact ticket/tool call
    and only the single-worker terminal-parent continuation is admitted here;
    evidence cohorts and independent notifications keep their existing owners.
    """

    if not is_graph_authorized_worker_wait_silent_close_event(event_type, event_data):
        return None
    if not isinstance(event_data, dict):
        return None
    event_metadata = event_data.get("metadata")
    authorization = (
        event_metadata.get(WORKER_WAIT_RUNTIME_YIELD_AUTHORIZATION_METADATA_KEY)
        if isinstance(event_metadata, dict)
        else None
    )
    payload = _verify_worker_wait_authorization_envelope(authorization)
    if payload is None:
        return None
    ack = payload.get("worker_wait_ack")
    delivery = ack.get("delivery") if isinstance(ack, dict) else None
    if (
        not isinstance(ack, dict)
        or not isinstance(delivery, dict)
        or delivery.get("continuation") != "worker_fact_terminal_parent_continuation"
        or delivery.get("mode") != "auto_wake"
        or delivery.get("result_owner") != "execution_event_journal.worker_fact"
        or delivery.get("registered") is not True
        or delivery.get("fetch_required") is not False
        or "evidence_cohort" in ack
    ):
        return None
    ticket_id = _exact_nonempty_text(ack.get("ticket_id"))
    tool_call_id = _exact_nonempty_text(ack.get("tool_call_id"))
    target_ai_id = _canonical_worker_wait_ai_id(ack.get("target_ai_id"))
    execution_id = _exact_nonempty_text(payload.get("execution_id"))
    turn_id = _exact_nonempty_text(payload.get("turn_id"))
    if not ticket_id or not tool_call_id or not target_ai_id or not execution_id or not turn_id:
        return None
    try:
        UUID(ticket_id)
    except (TypeError, ValueError):
        return None
    canonical_authorization = _canonical_worker_wait_authorization_bytes(payload)
    if canonical_authorization is None:
        return None
    return {
        "version": WORKER_WAIT_TERMINAL_AUTHORITY_RECEIPT_VERSION,
        "execution_id": execution_id,
        "turn_id": turn_id,
        "ticket_id": ticket_id,
        "tool_call_id": tool_call_id,
        "target_ai_id": target_ai_id,
        "continuation": "worker_fact_terminal_parent_continuation",
        "result_owner": "execution_event_journal.worker_fact",
        "authorization_sha256": hashlib.sha256(canonical_authorization).hexdigest(),
        "authorization": clone_json_value(authorization),
    }


def validate_worker_wait_terminal_authority_receipt(
    authority: Any,
    *,
    execution_id: Any,
    turn_id: Any,
) -> dict[str, Any] | None:
    """Revalidate a persisted authority receipt before durable reservation install."""

    if not isinstance(authority, dict) or set(authority) != {
        "version",
        "execution_id",
        "turn_id",
        "ticket_id",
        "tool_call_id",
        "target_ai_id",
        "continuation",
        "result_owner",
        "authorization_sha256",
        "authorization",
    }:
        return None
    normalized_execution_id = _exact_nonempty_text(execution_id)
    normalized_turn_id = _exact_nonempty_text(turn_id)
    if (
        authority.get("version") != WORKER_WAIT_TERMINAL_AUTHORITY_RECEIPT_VERSION
        or authority.get("execution_id") != normalized_execution_id
        or authority.get("turn_id") != normalized_turn_id
        or authority.get("continuation") != "worker_fact_terminal_parent_continuation"
        or authority.get("result_owner") != "execution_event_journal.worker_fact"
    ):
        return None
    authorization = authority.get("authorization")
    payload = _verify_worker_wait_authorization_envelope(authorization)
    if payload is None:
        return None
    if (
        payload.get("execution_id") != normalized_execution_id
        or payload.get("turn_id") != normalized_turn_id
    ):
        return None
    ack = payload.get("worker_wait_ack")
    delivery = ack.get("delivery") if isinstance(ack, dict) else None
    ticket_id = _exact_nonempty_text(authority.get("ticket_id"))
    tool_call_id = _exact_nonempty_text(authority.get("tool_call_id"))
    target_ai_id = _canonical_worker_wait_ai_id(authority.get("target_ai_id"))
    if (
        not ticket_id
        or not tool_call_id
        or not target_ai_id
        or not isinstance(ack, dict)
        or not isinstance(delivery, dict)
        or ack.get("ticket_id") != ticket_id
        or ack.get("tool_call_id") != tool_call_id
        or ack.get("target_ai_id") != target_ai_id
        or delivery.get("continuation") != authority.get("continuation")
        or delivery.get("result_owner") != authority.get("result_owner")
        or delivery.get("mode") != "auto_wake"
        or delivery.get("registered") is not True
        or delivery.get("fetch_required") is not False
        or "evidence_cohort" in ack
    ):
        return None
    try:
        UUID(ticket_id)
    except (TypeError, ValueError):
        return None
    canonical_authorization = _canonical_worker_wait_authorization_bytes(payload)
    supplied_digest = _exact_nonempty_text(authority.get("authorization_sha256"))
    if (
        canonical_authorization is None
        or supplied_digest is None
        or not hmac.compare_digest(
            supplied_digest,
            hashlib.sha256(canonical_authorization).hexdigest(),
        )
    ):
        return None
    return clone_json_value(authority)


def provider_response_partial_terminal(response_status: Any) -> bool:
    """Return true for terminal provider states that preserve only partial output."""
    return normalize_provider_response_status(response_status) in PROVIDER_RESPONSE_PARTIAL_TERMINAL_STATUSES


def provider_response_partial_terminal_reason(response_status: Any) -> str | None:
    """Map explicit terminal-but-partial lifecycle state to conversation finality."""
    if provider_response_partial_terminal(response_status):
        return PROVIDER_RESPONSE_INCOMPLETE_REASON
    return None


def provider_response_blocked_reason(response_status: Any) -> str | None:
    normalized = normalize_provider_response_status(response_status)
    if (
        not normalized
        or normalized in PROVIDER_RESPONSE_SUCCESS_TERMINAL_STATUSES
        or normalized in PROVIDER_RESPONSE_PARTIAL_TERMINAL_STATUSES
    ):
        return None
    if normalized in PROVIDER_RESPONSE_IN_PROGRESS_STATUSES:
        return PROVIDER_RESPONSE_STILL_IN_PROGRESS_REASON
    return PROVIDER_RESPONSE_NON_TERMINAL_REASON


def terminal_blocked_reason_from_diagnostics(diagnostics: dict[str, Any]) -> str | None:
    provider_blocked_reason_value = diagnostics.get("provider_response_blocked_reason")
    if provider_blocked_reason_value:
        return str(provider_blocked_reason_value)
    open_tool_call_ids = diagnostics.get("open_tool_call_ids")
    if isinstance(open_tool_call_ids, list) and open_tool_call_ids:
        return OPEN_TOOL_CALL_IDS_PENDING_REASON
    if (
        diagnostics.get("has_tool_activity")
        and not diagnostics.get("has_post_tool_assistant_tail")
        and not diagnostics.get("verified_worker_wait_runtime_yield")
    ):
        return POST_TOOL_FINAL_MISSING_DIAGNOSTIC
    return None


def stream_error_reason_for_terminal_block(blocked_reason: str | None) -> str:
    normalized = str(blocked_reason or "").strip().lower()
    if normalized in {PROVIDER_RESPONSE_STILL_IN_PROGRESS_REASON, PROVIDER_RESPONSE_NON_TERMINAL_REASON}:
        return normalized
    return POST_TOOL_FINAL_MISSING_REASON


def has_non_text_terminal_output(output: Any) -> bool:
    """Return True when terminal output is a visible non-text UCF/artifact part.

    Text-only output can still be a pre-tool stub and therefore does not satisfy
    the post-tool-finality contract by itself.  Non-text UCF output (for example
    image_url from native image generation) is already a final assistant artifact
    and must not be suppressed just because extracted text length is zero.
    """
    if isinstance(output, dict):
        parts = [output]
    elif isinstance(output, list):
        parts = output
    else:
        return False
    for part in parts:
        if not isinstance(part, dict):
            continue
        part_type = str(part.get("type") or "").strip().lower()
        if part_type and part_type != "text" and has_visible_content(part):
            return True
    return False


def renderable_segment_to_ucf_part(segment: dict[str, Any]) -> dict[str, Any] | None:
    """Convert a renderable live segment into terminal UCF when possible."""
    segment_type = normalize_segment_type(segment.get("type"))
    if segment_type == SegmentType.IMAGE_GENERATION.value:
        image = segment.get("image")
        if not isinstance(image, dict):
            image = segment.get("result") if isinstance(segment.get("result"), dict) else {}
        if not isinstance(image, dict):
            return None
        url = image.get("url") or image.get("reference") or image.get("file_url")
        nested_image_url = image.get("image_url")
        if not url and isinstance(nested_image_url, dict):
            url = nested_image_url.get("url")
        elif not url and isinstance(nested_image_url, str):
            url = nested_image_url
        if not url:
            return None
        return {
            "type": "image_url",
            "image_url": {"url": url, "detail": image.get("detail") or "auto"},
        }

    if segment_type == SegmentType.AUDIO_GENERATION.value:
        audio = segment.get("audio")
        if isinstance(audio, dict) and (audio.get("url") or audio.get("data")):
            return {"type": "audio", "audio": clone_json_value(audio)}
        return None

    if segment_type == SegmentType.VIDEO_GENERATION.value:
        video = segment.get("video")
        if isinstance(video, dict) and (video.get("url") or video.get("data")):
            return {"type": "video", "video": clone_json_value(video)}
        return None

    if segment_type == SegmentType.VISUAL_BLOCK.value:
        visual_block = segment.get("visual_block")
        if isinstance(visual_block, dict) and visual_block:
            return {"type": "visual_block", "visual_block": clone_json_value(visual_block)}
        return None

    return None


def synthesize_terminal_output_from_segments(
    metadata: dict[str, Any],
    *,
    after_tool_activity_only: bool = False,
) -> list[dict[str, Any]] | None:
    """Restore terminal UCF when renderable media segments are the final response."""
    segments = materialize_cognitive_segments_from_metadata(metadata)
    if not isinstance(segments, list):
        return None

    start_index = 0
    if after_tool_activity_only:
        last_tool_index = -1
        for idx, segment in enumerate(segments):
            if not isinstance(segment, dict):
                continue
            segment_type = segment.get("type")
            if is_tool_call_segment_type(segment_type) or is_tool_result_segment_type(segment_type):
                last_tool_index = idx
        if last_tool_index < 0:
            return None
        start_index = last_tool_index + 1

    parts: list[dict[str, Any]] = []
    for segment in segments[start_index:]:
        if not isinstance(segment, dict):
            continue
        part = renderable_segment_to_ucf_part(segment)
        if part is not None:
            parts.append(part)

    return parts or None


def has_renderable_metadata_segments(segments: Any) -> bool:
    """Return true when metadata segments contain user-visible runtime progress."""
    if not isinstance(segments, list) or not segments:
        return False

    payload_keys = ("content", "output", "result", "message", "text")
    for segment in segments:
        if not isinstance(segment, dict):
            continue
        segment_type = segment.get("type")

        has_payload = any(has_visible_content(segment.get(key)) for key in payload_keys)

        if renderable_segment_to_ucf_part(segment) is not None:
            return True
        if is_tool_call_segment_type(segment_type):
            return True
        if is_tool_result_segment_type(segment_type):
            if has_payload:
                return True
            continue
        if is_non_tool_render_signal_segment_type(segment_type):
            return True
        if is_control_only_segment_type(segment_type) or is_non_renderable_segment_type(segment_type):
            continue
        if has_payload:
            return True
    return False


def has_final_metadata_renderable_progress(final_metadata: dict[str, Any] | None) -> bool:
    if not isinstance(final_metadata, dict):
        return False
    if has_visible_content(final_metadata.get("canonical_turn_transcript")):
        return True
    for key in ("cognitiveSegments", "cognitive_segments"):
        if has_renderable_metadata_segments(final_metadata.get(key)):
            return True
    return False


def has_terminal_renderable_progress(
    *,
    final_response: Any,
    terminal_processors: list[dict[str, Any]],
    final_metadata: dict[str, Any] | None = None,
) -> bool:
    if has_visible_content(final_response):
        return True

    if has_final_metadata_renderable_progress(final_metadata):
        return True

    for terminal_processor in terminal_processors:
        if not isinstance(terminal_processor, dict):
            continue
        if has_visible_content(terminal_processor.get("output")):
            return True
        metadata = terminal_processor.get("metadata")
        if not isinstance(metadata, dict):
            continue
        if has_visible_content(metadata.get("canonical_turn_transcript")):
            return True
        for key in ("cognitiveSegments", "cognitive_segments"):
            if has_renderable_metadata_segments(metadata.get(key)):
                return True
    return False
