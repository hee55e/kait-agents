"""Durable continuation policy for provider turns cut off before tool dispatch.

This owner never replays provider payloads or partial function-call drafts.  It
uses a bounded recursion marker only to enter the policy, then re-checks the
source execution journal under the runner's existing session-scope lock.  Row
creation and admission stay in the source terminal transaction; queue publish
remains owned by the post-commit session-continuation drain.
"""

from __future__ import annotations

import copy
import logging
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

from kait_os_main.services.execution.journal_writer import append_execution_event

logger = logging.getLogger(__name__)

GENERIC_PRE_DISPATCH_CONTINUATION_MARKER_KEY = "generic_pre_dispatch_continuation_candidate"
GENERIC_PRE_DISPATCH_CONTINUATION_MARKER_SCHEMA = (
    "kait.generic_pre_dispatch_continuation_candidate.v1"
)
GENERIC_PRE_DISPATCH_RENDERABLE_CODEX_MARKER_SCHEMA = (
    "kait.generic_pre_dispatch_continuation_candidate.renderable_codex_cutoff.v2"
)
GENERIC_PRE_DISPATCH_CONTINUATION_SOURCE = "provider_incomplete_turn_continuation"
GENERIC_PRE_DISPATCH_DECISION_SOURCE = "execution_runner_generic_pre_dispatch_continuation"
GENERIC_PRE_DISPATCH_DECISION_EVENT_TYPE = "generic_pre_dispatch_continuation_decision"
GENERIC_PRE_DISPATCH_MAX_JOURNAL_EVENTS = 5000

_TOOL_INTENT_EVENT_TYPE = "tool_call"
_TOOL_TERMINAL_EVENT_TYPES = frozenset({"tool_result", "tool_error"})
_TOOL_CLIENT_EVENT_TYPE = "tool_execute_on_client"
_NATIVE_ACTIVITY_TYPES = frozenset(
    {
        "native_tool_call",
        "native_tool_result",
        "native_tool_update",
        "image_generation",
        "audio_generation",
        "video_generation",
    }
)
_CONFLICTING_TERMINAL_EVENT_TYPES = frozenset(
    {
        "execution_completed",
        "execution_failed",
        "execution_timeout",
        "terminal_projection_committed",
        "goal_publication_held",
        "pipeline_interrupted",
        "execution_cancelled",
    }
)


@dataclass(frozen=True, slots=True)
class GenericPreDispatchJournalDecision:
    disposition: str
    should_continue: bool
    reason: str
    journal_event_count: int
    settled_tool_pair_count: int = 0
    unresolved_tool_barriers: tuple[str, ...] = ()
    unknown_tool_barriers: tuple[str, ...] = ()
    conflicting_facts: tuple[str, ...] = ()
    native_activity_facts: tuple[str, ...] = ()


def _normalize_text(value: Any) -> str | None:
    normalized = str(value or "").strip()
    return normalized or None


def extract_generic_pre_dispatch_candidate_marker(
    stream_error_info: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Admit only the fixed bounded marker; diagnostics and draft data are forbidden."""

    if not isinstance(stream_error_info, dict):
        return None
    marker = stream_error_info.get(GENERIC_PRE_DISPATCH_CONTINUATION_MARKER_KEY)
    if not isinstance(marker, dict):
        return None
    expected_by_schema = {
        GENERIC_PRE_DISPATCH_CONTINUATION_MARKER_SCHEMA: {
            "schema": GENERIC_PRE_DISPATCH_CONTINUATION_MARKER_SCHEMA,
            "provider_stream_error_observed": True,
            "no_renderable_output": True,
            "generic_function_activity_observed": True,
            "executable_tool_call_count": 0,
            "native_activity_observed": False,
            "journal_verification_required": True,
        },
        GENERIC_PRE_DISPATCH_RENDERABLE_CODEX_MARKER_SCHEMA: {
            "schema": GENERIC_PRE_DISPATCH_RENDERABLE_CODEX_MARKER_SCHEMA,
            "provider_stream_error_observed": True,
            "no_renderable_output": False,
            "renderable_output_preserved": True,
            "generic_function_activity_observed": True,
            "executable_tool_call_count": 0,
            "native_activity_observed": False,
            "journal_verification_required": True,
            "codex_transport_cutoff_verified": True,
            "fresh_provider_response_required": True,
            "request_local_http_sse_required": True,
        },
    }
    expected = expected_by_schema.get(marker.get("schema"))
    if expected is None:
        logger.warning("[GenericPreDispatchContinuation] Ignoring marker with unknown schema")
        return None
    if set(marker) != set(expected):
        logger.warning(
            "[GenericPreDispatchContinuation] Ignoring marker with noncanonical keys: %s",
            sorted(set(marker) - set(expected)),
        )
        return None
    if any(marker.get(key) != value for key, value in expected.items()):
        logger.warning("[GenericPreDispatchContinuation] Ignoring invalid marker")
        return None
    return copy.deepcopy(marker)


def _event_data(row: Any) -> dict[str, Any]:
    payload = getattr(row, "payload", None)
    data = payload.get("data") if isinstance(payload, dict) else None
    return dict(data) if isinstance(data, dict) else {}


def _event_seq(row: Any) -> int:
    try:
        return int(getattr(row, "seq", 0) or 0)
    except (TypeError, ValueError):
        return 0


def _tool_identity(data: dict[str, Any]) -> str | None:
    return _normalize_text(data.get("tool_call_id") or data.get("tool_use_id") or data.get("id"))


def _tool_name(data: dict[str, Any]) -> str | None:
    return _normalize_text(data.get("tool_name") or data.get("name"))


def _client_event_is_terminal(data: dict[str, Any]) -> bool:
    status = str(data.get("status") or "").strip().lower()
    if status in {"completed", "complete", "success", "succeeded", "error", "failed"}:
        return True
    return any(key in data for key in ("result", "output", "error", "error_code"))


def _native_type(value: Any) -> str | None:
    normalized = str(value or "").strip().lower()
    if normalized.startswith("native_tool_"):
        return normalized
    if normalized.startswith(("image_generation", "audio_generation", "video_generation")):
        return normalized
    return normalized if normalized in _NATIVE_ACTIVITY_TYPES else None


def _scan_native_activity(value: Any, *, max_nodes: int = 2000) -> tuple[str | None, bool]:
    pending = [value]
    visited = 0
    typed_keys = {"event", "event_type", "type", "segment_type"}
    while pending:
        current = pending.pop()
        visited += 1
        if visited > max_nodes:
            return None, True
        if isinstance(current, dict):
            for key, child in current.items():
                if str(key).strip().lower() in typed_keys:
                    native_type = _native_type(child)
                    if native_type:
                        return native_type, False
                if isinstance(child, (dict, list, tuple)):
                    pending.append(child)
        elif isinstance(current, (list, tuple)):
            pending.extend(current)
    return None, False


def classify_generic_pre_dispatch_journal(
    events: list[Any],
    *,
    journal_truncated: bool = False,
) -> GenericPreDispatchJournalDecision:
    """Allow only no-dispatch or exact settled generic barriers; otherwise fail closed."""

    from kait_os_main.db_models.execution_state import ExecutionRecoveryDisposition

    if journal_truncated:
        return GenericPreDispatchJournalDecision(
            disposition=ExecutionRecoveryDisposition.VERIFICATION_REQUIRED,
            should_continue=False,
            reason="journal_scan_limit_exceeded",
            journal_event_count=len(events),
        )

    intents: dict[str, tuple[str | None, int]] = {}
    terminal_facts: dict[str, list[tuple[str, str | None, int]]] = {}
    client_terminal_facts: dict[str, list[int]] = {}
    unresolved_client_dispatches: set[str] = set()
    unknown: list[str] = []
    conflicts: list[str] = []
    native_facts: list[str] = []

    for row in events:
        event_type = str(getattr(row, "event_type", "") or "").strip().lower()
        seq = _event_seq(row)
        data = _event_data(row)

        native_type = _native_type(event_type)
        scan_truncated = False
        if native_type is None:
            native_type, scan_truncated = _scan_native_activity(data)
        if scan_truncated:
            conflicts.append(f"journal_payload_scan_limit@{seq}")
        if native_type:
            native_facts.append(f"{native_type}@{seq}")

        if event_type == "tool_call_start":
            # A start/partial event is progress-only. A committed tool_call row is
            # the minimum durable dispatch authority for this recovery policy.
            continue
        if event_type in _CONFLICTING_TERMINAL_EVENT_TYPES:
            conflicts.append(f"{event_type}@{seq}")
            continue
        if event_type == _TOOL_INTENT_EVENT_TYPE:
            identity = _tool_identity(data)
            if identity is None:
                unknown.append(f"{event_type}@{seq}")
            elif identity in intents:
                conflicts.append(f"duplicate_tool_intent:{identity}@{seq}")
            else:
                intents[identity] = (_tool_name(data), seq)
            continue
        if event_type in _TOOL_TERMINAL_EVENT_TYPES:
            identity = _tool_identity(data)
            if identity is None:
                unknown.append(f"{event_type}@{seq}")
            else:
                terminal_facts.setdefault(identity, []).append((event_type, _tool_name(data), seq))
            continue
        if event_type == _TOOL_CLIENT_EVENT_TYPE:
            identity = _tool_identity(data)
            if identity is None:
                unknown.append(f"{event_type}@{seq}")
            elif _client_event_is_terminal(data):
                client_terminal_facts.setdefault(identity, []).append(seq)
                unresolved_client_dispatches.discard(identity)
            else:
                unresolved_client_dispatches.add(identity)

    for identity in sorted(set(terminal_facts) - set(intents)):
        conflicts.append(f"terminal_without_intent:{identity}")

    settled_tool_pair_count = 0
    for identity, (intent_name, intent_seq) in intents.items():
        facts = terminal_facts.get(identity, [])
        client_facts = client_terminal_facts.get(identity, [])
        if facts and client_facts:
            conflicts.append(f"conflicting_terminal_owners:{identity}")
            continue
        if facts:
            if len(facts) != 1:
                conflicts.append(f"duplicate_tool_terminal:{identity}")
                continue
            event_type, terminal_name, terminal_seq = facts[0]
            if terminal_seq <= intent_seq:
                conflicts.append(f"tool_terminal_precedes_intent:{identity}")
            if intent_name and terminal_name and intent_name != terminal_name:
                conflicts.append(f"tool_identity_name_conflict:{identity}")
            if event_type not in _TOOL_TERMINAL_EVENT_TYPES:
                conflicts.append(f"unknown_terminal_type:{identity}")
            if not any(item.endswith(f":{identity}") for item in conflicts):
                settled_tool_pair_count += 1
        elif client_facts:
            if len(client_facts) != 1 or client_facts[0] <= intent_seq:
                conflicts.append(f"ambiguous_client_terminal:{identity}")
            else:
                settled_tool_pair_count += 1

    for identity, seqs in client_terminal_facts.items():
        if identity not in intents:
            conflicts.append(f"client_terminal_without_intent:{identity}")
        elif len(seqs) != 1:
            conflicts.append(f"duplicate_client_terminal:{identity}")

    unresolved = sorted(
        (set(intents) - set(terminal_facts) - set(client_terminal_facts))
        | unresolved_client_dispatches
    )
    if conflicts:
        return GenericPreDispatchJournalDecision(
            disposition=ExecutionRecoveryDisposition.VERIFICATION_REQUIRED,
            should_continue=False,
            reason="conflicting_durable_tool_or_terminal_fact",
            journal_event_count=len(events),
            settled_tool_pair_count=settled_tool_pair_count,
            unresolved_tool_barriers=tuple(unresolved),
            unknown_tool_barriers=tuple(unknown),
            conflicting_facts=tuple(conflicts),
            native_activity_facts=tuple(native_facts),
        )
    if native_facts:
        return GenericPreDispatchJournalDecision(
            disposition=ExecutionRecoveryDisposition.HOLD_UNRESOLVED_TOOL,
            should_continue=False,
            reason="native_or_media_activity_requires_verification",
            journal_event_count=len(events),
            settled_tool_pair_count=settled_tool_pair_count,
            unresolved_tool_barriers=tuple(unresolved),
            unknown_tool_barriers=tuple(unknown),
            native_activity_facts=tuple(native_facts),
        )
    if unknown:
        return GenericPreDispatchJournalDecision(
            disposition=ExecutionRecoveryDisposition.HOLD_UNRESOLVED_TOOL,
            should_continue=False,
            reason="unknown_tool_barrier_identity",
            journal_event_count=len(events),
            settled_tool_pair_count=settled_tool_pair_count,
            unresolved_tool_barriers=tuple(unresolved),
            unknown_tool_barriers=tuple(unknown),
        )
    if unresolved:
        return GenericPreDispatchJournalDecision(
            disposition=ExecutionRecoveryDisposition.HOLD_UNRESOLVED_TOOL,
            should_continue=False,
            reason="unresolved_tool_barrier",
            journal_event_count=len(events),
            settled_tool_pair_count=settled_tool_pair_count,
            unresolved_tool_barriers=tuple(unresolved),
        )
    return GenericPreDispatchJournalDecision(
        disposition=ExecutionRecoveryDisposition.CONTINUATION_CREATED,
        should_continue=True,
        reason="durable_pre_dispatch_boundary_ready",
        journal_event_count=len(events),
        settled_tool_pair_count=settled_tool_pair_count,
    )


def _marker_requires_fresh_http_sse(marker: dict[str, Any]) -> bool:
    return marker.get("schema") == GENERIC_PRE_DISPATCH_RENDERABLE_CODEX_MARKER_SCHEMA


def _build_continuation_input(
    *,
    source_state: Any,
    continuation_execution_id: UUID,
    decision: GenericPreDispatchJournalDecision,
    marker: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from kait_os_main.services.execution.session_continuation_admission import (
        mark_session_continuation_candidate,
    )

    source_execution_id = str(getattr(source_state, "execution_id", "") or "")
    ai_instance_id = str(getattr(source_state, "ai_instance_id", "") or "")
    user_id = str(getattr(source_state, "user_id", "") or "")
    session_id = str(getattr(source_state, "session_id", "") or "")
    marker_schema = (
        str(marker.get("schema") or "")
        if isinstance(marker, dict)
        else GENERIC_PRE_DISPATCH_CONTINUATION_MARKER_SCHEMA
    )
    fresh_http_sse = bool(isinstance(marker, dict) and _marker_requires_fresh_http_sse(marker))
    return mark_session_continuation_candidate(
        {
            "source": GENERIC_PRE_DISPATCH_CONTINUATION_SOURCE,
            "ai_instance_id": ai_instance_id,
            "session_id": session_id,
            "user_message": (
                "A predecessor provider turn ended before it produced a complete assistant response. "
                "Continue the unfinished response from the durable session context. Do not replay or reconstruct "
                "any partial function-call draft, provider request, request body, or provider response chain. "
                "Do not infer a tool request from transient provider progress. Use a tool only if the current durable "
                "session context independently requires new work, then produce the pending response."
            ),
            "input_type": "text",
            "attachments": [],
            "metadata": {
                "source": GENERIC_PRE_DISPATCH_CONTINUATION_SOURCE,
                "actor": {
                    "kind": "resident_ai",
                    "origin": "supervisor_injection",
                    "id": ai_instance_id,
                    "account_id": user_id,
                    "name": "ProviderTurnContinuation",
                },
                "generic_pre_dispatch_continuation": {
                    "schema": "kait.generic_pre_dispatch_continuation.v1",
                    "continuation_execution_id": str(continuation_execution_id),
                    "source_execution_id": source_execution_id,
                    "marker_schema": marker_schema,
                    "recovery_mode": (
                        "fresh_provider_response" if fresh_http_sse else "durable_session_continuation"
                    ),
                    "previous_response_chain_disabled": fresh_http_sse,
                    "request_local_http_sse_required": fresh_http_sse,
                    "journal_event_count": decision.journal_event_count,
                    "settled_tool_pair_count": decision.settled_tool_pair_count,
                    "idempotency_owner": "recovery_source_execution_id",
                },
                "is_meta": True,
                "visibility": "model_context",
                "user_visible_projection": False,
                "exclude_from_compaction_original_user_prompt": True,
                **(
                    {
                        "disable_previous_response_id": True,
                        "disable_codex_websocket_for_request": True,
                    }
                    if fresh_http_sse
                    else {}
                ),
            },
            "interrupt_mode": "save",
        },
        source=GENERIC_PRE_DISPATCH_CONTINUATION_SOURCE,
    )


def _existing_link_matches(
    state: Any,
    *,
    source_state: Any,
    marker: dict[str, Any] | None = None,
) -> bool:
    if str(getattr(state, "status", "") or "").strip().lower() != "pending":
        return False
    if any(
        getattr(state, field, None) != getattr(source_state, field, None)
        for field in ("session_id", "ai_instance_id", "user_id")
    ):
        return False
    input_data = getattr(state, "input_data", None)
    metadata = input_data.get("metadata") if isinstance(input_data, dict) else None
    linkage = metadata.get("generic_pre_dispatch_continuation") if isinstance(metadata, dict) else None
    marker_schema = (
        str(marker.get("schema") or "")
        if isinstance(marker, dict)
        else GENERIC_PRE_DISPATCH_CONTINUATION_MARKER_SCHEMA
    )
    fresh_http_sse = bool(isinstance(marker, dict) and _marker_requires_fresh_http_sse(marker))
    base_match = bool(
        isinstance(input_data, dict)
        and input_data.get("source") == GENERIC_PRE_DISPATCH_CONTINUATION_SOURCE
        and isinstance(linkage, dict)
        and linkage.get("source_execution_id") == str(getattr(source_state, "execution_id", "") or "")
        and linkage.get("continuation_execution_id") == str(getattr(state, "execution_id", "") or "")
        and linkage.get("marker_schema") == marker_schema
    )
    if not base_match or not fresh_http_sse:
        return base_match
    return bool(
        linkage.get("recovery_mode") == "fresh_provider_response"
        and linkage.get("previous_response_chain_disabled") is True
        and linkage.get("request_local_http_sse_required") is True
        and metadata.get("disable_previous_response_id") is True
        and metadata.get("disable_codex_websocket_for_request") is True
    )


def _build_decision_receipt(
    *,
    marker: dict[str, Any],
    decision: GenericPreDispatchJournalDecision,
    continuation_execution_id: UUID | None,
    admission_state: str | None,
    blocking_execution_id: UUID | None,
) -> dict[str, Any]:
    return {
        "schema": "kait.generic_pre_dispatch_continuation_decision.v1",
        "marker_schema": marker.get("schema"),
        "recovery_mode": (
            "fresh_provider_response"
            if _marker_requires_fresh_http_sse(marker)
            else "durable_session_continuation"
        ),
        "previous_response_chain_disabled": _marker_requires_fresh_http_sse(marker),
        "request_local_http_sse_requested": _marker_requires_fresh_http_sse(marker),
        "recovery_disposition": decision.disposition,
        "reason": decision.reason,
        "automatic_continuation_admitted": decision.should_continue,
        "continuation_execution_id": str(continuation_execution_id) if continuation_execution_id else None,
        "admission_state": admission_state,
        "blocking_execution_id": str(blocking_execution_id) if blocking_execution_id else None,
        "journal_event_count": decision.journal_event_count,
        "settled_tool_pair_count": decision.settled_tool_pair_count,
        "unresolved_tool_barrier_count": len(decision.unresolved_tool_barriers),
        "unknown_tool_barrier_count": len(decision.unknown_tool_barriers),
        "conflicting_fact_count": len(decision.conflicting_facts),
        "native_activity_fact_count": len(decision.native_activity_facts),
        "partial_provider_draft_reused": False,
        "provider_request_replayed": False,
        "queue_published_in_transaction": False,
    }


async def materialize_generic_pre_dispatch_continuation_in_transaction(
    *,
    db: Any,
    state: Any,
    execution_id: str,
    stream_error_info: dict[str, Any] | None,
    turn_id: str | None,
) -> dict[str, Any] | None:
    """Create/admit one linked successor before source terminal journals are appended."""

    marker = extract_generic_pre_dispatch_candidate_marker(stream_error_info)
    if marker is None:
        return None

    from kait_os_main.crud.execution import crud_execution_event_journal, crud_execution_state
    from kait_os_main.services.execution import execution_recovery_continuations
    from kait_os_main.db_models.execution_state import ExecutionRecoveryDisposition
    from kait_os_main.services.execution.session_continuation_admission import (
        ADMISSION_STATE_DEFERRED,
        admit_session_continuation,
        get_session_continuation_admission,
        mark_session_continuation_candidate,
    )

    source_execution_id = UUID(execution_id)
    journal_rows = await crud_execution_event_journal.list_execution_events(
        db,
        execution_id=source_execution_id,
        limit=GENERIC_PRE_DISPATCH_MAX_JOURNAL_EVENTS + 2,
    )
    barrier_rows = [
        row
        for row in journal_rows
        if str(getattr(row, "event_type", "") or "").strip().lower()
        != GENERIC_PRE_DISPATCH_DECISION_EVENT_TYPE
    ]
    events = barrier_rows[:GENERIC_PRE_DISPATCH_MAX_JOURNAL_EVENTS]
    decision = classify_generic_pre_dispatch_journal(
        events,
        journal_truncated=len(barrier_rows) > GENERIC_PRE_DISPATCH_MAX_JOURNAL_EVENTS,
    )

    continuation_execution_id: UUID | None = None
    admission_state: str | None = None
    blocking_execution_id: UUID | None = None
    if not all(
        (getattr(state, "user_id", None), getattr(state, "session_id", None), getattr(state, "ai_instance_id", None))
    ):
        decision = GenericPreDispatchJournalDecision(
            disposition=ExecutionRecoveryDisposition.VERIFICATION_REQUIRED,
            should_continue=False,
            reason="session_continuation_scope_missing",
            journal_event_count=decision.journal_event_count,
            settled_tool_pair_count=decision.settled_tool_pair_count,
            unresolved_tool_barriers=decision.unresolved_tool_barriers,
            unknown_tool_barriers=decision.unknown_tool_barriers,
            conflicting_facts=decision.conflicting_facts,
            native_activity_facts=decision.native_activity_facts,
        )
    elif decision.should_continue:
        existing = await execution_recovery_continuations.get_recovery_continuation_for_source(
            db,
            source_execution_id=source_execution_id,
        )
        if existing is not None and not _existing_link_matches(
            existing,
            source_state=state,
            marker=marker,
        ):
            decision = GenericPreDispatchJournalDecision(
                disposition=ExecutionRecoveryDisposition.VERIFICATION_REQUIRED,
                should_continue=False,
                reason="existing_linked_continuation_conflicts_with_generic_owner",
                journal_event_count=decision.journal_event_count,
                settled_tool_pair_count=decision.settled_tool_pair_count,
            )
        else:
            continuation_execution_id = UUID(str(existing.execution_id)) if existing is not None else uuid4()
            if existing is None:
                continuation_state = await crud_execution_state.create_execution_state(
                    db=db,
                    execution_id=continuation_execution_id,
                    session_id=state.session_id,
                    ai_instance_id=state.ai_instance_id,
                    user_id=state.user_id,
                    input_data=_build_continuation_input(
                        source_state=state,
                        continuation_execution_id=continuation_execution_id,
                        decision=decision,
                        marker=marker,
                    ),
                    recovery_source_execution_id=source_execution_id,
                )
            else:
                continuation_state = existing
                if not get_session_continuation_admission(continuation_state):
                    continuation_state.input_data = mark_session_continuation_candidate(
                        continuation_state.input_data,
                        source=GENERIC_PRE_DISPATCH_CONTINUATION_SOURCE,
                    )
            admission = await admit_session_continuation(db, state=continuation_state)
            admission_state = admission.state
            blocking_execution_id = admission.blocking_execution_id
            if (
                admission.state != ADMISSION_STATE_DEFERRED
                or admission.should_enqueue
                or admission.blocking_execution_id != source_execution_id
            ):
                raise RuntimeError(
                    "generic pre-dispatch continuation must remain deferred behind its active source"
                )

    receipt = _build_decision_receipt(
        marker=marker,
        decision=decision,
        continuation_execution_id=continuation_execution_id,
        admission_state=admission_state,
        blocking_execution_id=blocking_execution_id,
    )
    state.recovery_disposition = decision.disposition
    await append_execution_event(
        db,
        execution_id=source_execution_id,
        event_type=GENERIC_PRE_DISPATCH_DECISION_EVENT_TYPE,
        data=copy.deepcopy(receipt),
        session_id=getattr(state, "session_id", None),
        ai_instance_id=getattr(state, "ai_instance_id", None),
        user_id=getattr(state, "user_id", None),
        turn_id=turn_id,
        source=GENERIC_PRE_DISPATCH_DECISION_SOURCE,
        idempotency_key=f"generic_pre_dispatch_continuation:{source_execution_id}",
    )
    return receipt


__all__ = [
    "GENERIC_PRE_DISPATCH_CONTINUATION_MARKER_KEY",
    "GENERIC_PRE_DISPATCH_CONTINUATION_MARKER_SCHEMA",
    "GENERIC_PRE_DISPATCH_CONTINUATION_SOURCE",
    "GenericPreDispatchJournalDecision",
    "classify_generic_pre_dispatch_journal",
    "extract_generic_pre_dispatch_candidate_marker",
    "materialize_generic_pre_dispatch_continuation_in_transaction",
]
