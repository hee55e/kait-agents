"""Pure restart-recovery classification: interruption reasons, tool barrier identities, and the recovery decision."""

# quality-gate: allow-any because=pure relocation from services/execution/startup_recovery.py (2026-09-03); journal payload boundary is untyped upstream

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from kait_os_main.core.common.interrupted_policy import (
    BACKEND_RESTART_REASONS,
    BACKEND_SHUTDOWN_REASONS,
    has_resume_intent,
)
from kait_os_main.core.execution.semantic_durable_ledger import JOURNAL_EVENT_TYPE_GOAL_PUBLICATION_HELD
from kait_os_main.db_models.execution_state import ExecutionRecoveryDisposition
from kait_os_main.services.execution.tool_occurrence_settlement import TOOL_CLIENT_EVENT_TYPE as _TOOL_CLIENT_EVENT_TYPE
from kait_os_main.services.execution.tool_occurrence_settlement import (
    TOOL_TERMINAL_EVENT_TYPES as _TOOL_TERMINAL_EVENT_TYPES,
)
from kait_os_main.services.execution.tool_occurrence_settlement import (
    client_tool_event_is_terminal as _client_tool_event_is_terminal,
)
from kait_os_main.services.execution.tool_occurrence_settlement import (
    shell_background_terminal_settlements,
)
from kait_os_main.services.execution.tool_occurrence_settlement import (
    tool_invocation_args as _tool_invocation_args,
)
from kait_os_main.services.execution.tool_occurrence_settlement import (
    tool_invocation_is_read_only as _tool_invocation_is_read_only,
)
from kait_os_main.services.execution.tool_occurrence_settlement import (
    tool_terminal_event_is_semantically_settled as _tool_terminal_event_is_semantically_settled,
)

STARTUP_RECOVERY_SOURCE = "startup_execution_recovery"


STARTUP_RECOVERY_EVENT_TYPE = "pipeline_interrupted"


_TOOL_INTENT_EVENT_TYPES = frozenset({"tool_call_start", "tool_call"})


_AMBIGUOUS_TERMINAL_EVENT_TYPES = frozenset(
    {
        "execution_completed",
        "execution_failed",
        "execution_timeout",
        "terminal_projection_committed",
        JOURNAL_EVENT_TYPE_GOAL_PUBLICATION_HELD,
    }
)


_INTERRUPTION_TERMINAL_EVENT_TYPES = frozenset({"pipeline_interrupted", "execution_cancelled"})


_RESUMABLE_INTERRUPTED_REASONS = frozenset(
    # Backend closure is one event with several producer spellings, so this set
    # is built from the shared SSOT instead of a local copy. The local copy
    # silently omitted server_shutdown, process_shutdown, backend_restart and
    # process_restart: the same interruption was resumable or permanently
    # refused depending only on which producer happened to write the string.
    BACKEND_SHUTDOWN_REASONS
    | BACKEND_RESTART_REASONS
    | {
        "system_cancelled",
        "backend_restart_orphaned_execution",
        # managed_backend_restart arrives via BACKEND_RESTART_REASONS above and
        # must stay resumable WITHOUT an operation id: the candidate scan
        # (startup_recovery shutdown-resume pass) has no operation binding, and
        # a hard kill or a crash mid-restart leaves no caller to carry one. The
        # old operation-id gate made managed restarts resume only the caller
        # while an unplanned kill resumed everyone — exactly backwards. Explicit
        # user action and HITL are still refused above.
        #
        # Written only by the runner itself when its lease renewal stalled past
        # the TTL and a self-healing renewal proved nobody took over
        # (execution_runner._settle_unproven_lease_loss). Affirmative backend
        # provenance; explicit user action and HITL are still refused above.
        "execution_lease_renewal_unproven",
    }
)


_GENERIC_CANCEL_REASONS = frozenset({"cancelled", "canceled"})


# Durable, user-scoped stop intent written by the authenticated cancel owner
# (services/execution/execution_cancel_request.py) BEFORE the bus is notified.
# It is not a terminal fact; it forbids any automatic continuation.
EXPLICIT_STOP_REQUESTED_EVENT_TYPE = "explicit_stop_requested"


# Facts whose authority to STOP a turn does not expire when a HOLD cut advances:
# the accepted stop, every interruption terminal (resumable ones are still
# admitted by their recorded reason) and every conflicting terminal fact. A hold
# recheck classifies them together with its suffix, so resolving a held tool can
# never delete a stop that the full journal would still see.
RESTART_STOP_AUTHORITY_EVENT_TYPES = frozenset(
    {
        EXPLICIT_STOP_REQUESTED_EVENT_TYPE,
        *_INTERRUPTION_TERMINAL_EVENT_TYPES,
        *_AMBIGUOUS_TERMINAL_EVENT_TYPES,
    }
)


_RESTART_DERIVATIVE_CANCEL_SOURCE = "conversation_stream_cancel_flush"


@dataclass(frozen=True, slots=True)
class RestartRecoveryDecision:
    disposition: str
    should_continue: bool
    reason: str
    unresolved_tool_barriers: tuple[str, ...] = ()
    unknown_tool_barriers: tuple[str, ...] = ()
    # Observation-only invocations admitted for re-execution instead of holding.
    # Reported for operator receipts; they are not obligations.
    read_only_admitted_barriers: tuple[str, ...] = ()
    # Identities whose intent row was already journaled before the cut. Such a
    # call reached dispatch, so its outcome is unknown rather than "never ran".
    # Absence means no durable evidence that the call started - the resumed turn
    # must not read either case as "the tool ran and failed".
    dispatched_tool_barriers: tuple[str, ...] = ()


def normalize_text(value: Any) -> str | None:
    normalized = str(value or "").strip()
    return normalized or None


def event_data(row: Any) -> dict[str, Any]:
    payload = getattr(row, "payload", None)
    if not isinstance(payload, dict):
        return {}
    data = payload.get("data")
    return dict(data) if isinstance(data, dict) else {}


def _interruption_reason(error_info: Any) -> str:
    if not isinstance(error_info, dict):
        return ""
    return str(
        error_info.get("reason") or error_info.get("normalized_reason") or ""
    ).strip().lower()


def is_resumable_backend_interruption(
    error_info: Any,
    *,
    managed_restart_operation_id: UUID | str | None = None,
) -> bool:
    """True only when the interruption records affirmative backend provenance."""
    if not isinstance(error_info, dict):
        return False
    if error_info.get("explicit_user_action") is True:
        return False
    if str(error_info.get("reason_category") or "").strip().lower() == "hitl":
        return False
    reason = _interruption_reason(error_info)
    if reason in _RESUMABLE_INTERRUPTED_REASONS:
        return True
    # A backend closure that stamped durable resume intent is affirmative
    # provenance even if its reason spelling is a producer variant this build
    # does not enumerate. Explicit user action and HITL are still refused above.
    if has_resume_intent(error_info):
        return True
    if reason != "managed_backend_restart" or managed_restart_operation_id is None:
        return False
    try:
        UUID(str(managed_restart_operation_id))
    except (TypeError, ValueError, AttributeError):
        return False
    return True


def _is_restart_recovery_own_receipt(row: Any, *, event_type: str, data: dict[str, Any]) -> bool:
    """True when the interruption fact was written by restart recovery itself.

    Startup recovery records its own verdict as a ``pipeline_interrupted`` row
    carrying a resume capsule. That row describes what recovery decided, not what
    the person wanted, so it must never be read back as terminal intent. Reading
    it that way made recovery refuse its own earlier HOLD forever: the receipt
    that said "held" became the reason it could never be re-evaluated.
    """
    if event_type not in _INTERRUPTION_TERMINAL_EVENT_TYPES:
        return False
    if str(getattr(row, "source", "") or "").strip() != STARTUP_RECOVERY_SOURCE:
        return False
    if data.get("explicit_user_action") is True:
        return False
    if str(data.get("reason_category") or "").strip().lower() == "hitl":
        return False
    return isinstance(data.get("runtime_resume_capsule"), dict) or bool(
        str(data.get("recovery_disposition") or "").strip()
    )


def _is_restart_owned_hold_terminal(row: Any, *, event_type: str, data: dict[str, Any]) -> bool:
    """Identify the exact durable HOLD fact written by startup recovery itself."""
    return (
        event_type == STARTUP_RECOVERY_EVENT_TYPE
        and str(getattr(row, "source", "") or "").strip() == STARTUP_RECOVERY_SOURCE
        and _interruption_reason(data) == "backend_restart_orphaned_execution"
        and data.get("terminalized") is True
        and str(data.get("recovery_disposition") or "").strip().lower()
        == ExecutionRecoveryDisposition.HOLD_UNRESOLVED_TOOL
    )


def _is_restart_derivative_cancel_flush(
    row: Any,
    *,
    event_type: str,
    data: dict[str, Any],
    restart_hold_terminal_seq: int | None,
    seq: int,
) -> bool:
    """Admit only the generic cancel flush causally following our own restart HOLD."""
    if restart_hold_terminal_seq is None or seq <= restart_hold_terminal_seq:
        return False
    if event_type != STARTUP_RECOVERY_EVENT_TYPE:
        return False
    if str(getattr(row, "source", "") or "").strip() != _RESTART_DERIVATIVE_CANCEL_SOURCE:
        return False
    if data.get("explicit_user_action") is True:
        return False
    if str(data.get("reason_category") or "").strip().lower() == "hitl":
        return False
    return _interruption_reason(data) in _GENERIC_CANCEL_REASONS


def tool_barrier_identity(data: dict[str, Any]) -> str | None:
    tool_call_id = normalize_text(data.get("tool_call_id") or data.get("tool_use_id") or data.get("id"))
    if tool_call_id:
        return f"call:{tool_call_id}"
    tool_name = normalize_text(data.get("tool_name") or data.get("name"))
    occurrence_group = normalize_text(
        data.get("recursion_occurrence_group") or data.get("group_id")
    )
    occurrence_index = data.get("recursion_occurrence_index")
    if (
        tool_name
        and occurrence_group
        and isinstance(occurrence_index, int)
        and not isinstance(occurrence_index, bool)
        and occurrence_index >= 0
    ):
        return f"occurrence:{occurrence_group}:{occurrence_index}:{tool_name}"
    if tool_name:
        return f"tool:{tool_name}"
    return None


def is_managed_restart_process_restart_call(data: dict[str, Any]) -> bool:
    tool_name = str(data.get("tool_name") or data.get("name") or "").strip().lower()
    if tool_name not in {"admin", "admin_runtime_control"}:
        return False
    tool_args = data.get("tool_args")
    if not isinstance(tool_args, dict):
        tool_args = data.get("arguments")
    if isinstance(tool_args, str):
        try:
            tool_args = json.loads(tool_args)
        except (TypeError, ValueError, json.JSONDecodeError):
            return False
    return bool(
        isinstance(tool_args, dict)
        and str(tool_args.get("action") or "").strip().lower() == "process_restart"
    )


def recursion_hitl_wait_barrier_identity(data: dict[str, Any]) -> str | None:
    """Return the exact ASK barrier parked by a valid durable recursion wait fact."""

    if str(data.get("wait_intent") or "").strip() != "external_human_decision":
        return None
    if str(data.get("tool_name") or "").strip().lower() != "ask":
        return None
    if not normalize_text(data.get("checkpoint_id")) or not normalize_text(
        data.get("recursion_id")
    ):
        return None
    if not isinstance(data.get("step"), int) or isinstance(data.get("step"), bool):
        return None
    if not isinstance(data.get("iteration"), int) or isinstance(data.get("iteration"), bool):
        return None
    if not normalize_text(data.get("interrupt_type")):
        return None
    tool_call_id = normalize_text(data.get("tool_call_id"))
    return f"call:{tool_call_id}" if tool_call_id else None


def classify_restart_recovery(
    events: list[Any],
    *,
    journal_truncated: bool = False,
    managed_restart_operation_id: UUID | str | None = None,
    initial_unresolved_tool_barriers: tuple[str, ...] = (),
    initial_unknown_tool_barriers: tuple[str, ...] = (),
    verified_managed_caller_hold_journal_ids: frozenset[str] = frozenset(),
) -> RestartRecoveryDecision:
    """Admit only evidence-bounded continuations and fail closed around tools."""

    if (
        not events
        and not initial_unresolved_tool_barriers
        and not initial_unknown_tool_barriers
    ):
        return RestartRecoveryDecision(
            disposition=ExecutionRecoveryDisposition.VERIFICATION_REQUIRED,
            should_continue=False,
            reason="no_durable_recovery_evidence",
        )

    unresolved: set[str] = {
        identity for identity in initial_unresolved_tool_barriers if normalize_text(identity)
    }
    read_only_admitted: set[str] = set()
    observed_tool_intents: set[str] = set(unresolved)
    unknown: list[str] = [
        identity for identity in initial_unknown_tool_barriers if normalize_text(identity)
    ]
    ambiguous_terminal_events: list[str] = []
    parked_recursion_hitl_waits: set[str] = set()
    restart_hold_terminal_seq: int | None = None
    explicit_stop_requested = False
    shell_settlements = shell_background_terminal_settlements(events, include_failed_exit=True)

    for row in events:
        event_type = str(getattr(row, "event_type", "") or "").strip()
        data = event_data(row)
        seq = int(getattr(row, "seq", 0) or 0)

        # This exception is supplied only after the recovery owner verifies the
        # exact DB operation, owner, producer and original capsule/prefix. A
        # reason string or operation ID alone never authorizes it.
        managed_caller_hold = (
            str(getattr(row, "journal_id", "")) in verified_managed_caller_hold_journal_ids
            and event_type == STARTUP_RECOVERY_EVENT_TYPE
            and getattr(row, "source", None) == STARTUP_RECOVERY_SOURCE
            and _interruption_reason(data) == "managed_restart_caller_resume"
            and data.get("terminalized") is True
            and data.get("recovery_disposition") == ExecutionRecoveryDisposition.HOLD_UNRESOLVED_TOOL
        )
        if _is_restart_owned_hold_terminal(row, event_type=event_type, data=data) or managed_caller_hold:
            restart_hold_terminal_seq = seq

        if event_type == EXPLICIT_STOP_REQUESTED_EVENT_TYPE:
            explicit_stop_requested = True
            continue

        if event_type in _AMBIGUOUS_TERMINAL_EVENT_TYPES:
            ambiguous_terminal_events.append(f"{event_type}@{seq}")
            continue
        if event_type in _INTERRUPTION_TERMINAL_EVENT_TYPES:
            if not managed_caller_hold and not _is_restart_recovery_own_receipt(
                row, event_type=event_type, data=data
            ) and not is_resumable_backend_interruption(
                data,
                managed_restart_operation_id=managed_restart_operation_id,
            ) and not _is_restart_derivative_cancel_flush(
                row,
                event_type=event_type,
                data=data,
                restart_hold_terminal_seq=restart_hold_terminal_seq,
                seq=seq,
            ):
                # A user cancel / unknown interruption recorded in the journal is
                # terminal intent; resuming it would resurrect a stopped turn.
                ambiguous_terminal_events.append(f"{event_type}@{seq}")
            continue
        if event_type == "shell_background_task":
            settled_identity = shell_settlements.get(seq)
            if settled_identity is not None:
                unresolved.discard(settled_identity)
                parked_recursion_hitl_waits.discard(settled_identity)
            continue
        if event_type == "recursion_hitl_wait_admission":
            parked_identity = recursion_hitl_wait_barrier_identity(data)
            if parked_identity is not None and parked_identity in unresolved:
                unresolved.discard(parked_identity)
                parked_recursion_hitl_waits.add(parked_identity)
            continue
        if event_type not in _TOOL_INTENT_EVENT_TYPES | _TOOL_TERMINAL_EVENT_TYPES | {_TOOL_CLIENT_EVENT_TYPE}:
            continue

        identity = tool_barrier_identity(data)
        if identity is None:
            unknown.append(f"{event_type}@{seq}")
            continue
        if event_type in _TOOL_TERMINAL_EVENT_TYPES:
            if shell_settlements.get(seq) == identity or _tool_terminal_event_is_semantically_settled(event_type, data):
                unresolved.discard(identity)
                parked_recursion_hitl_waits.discard(identity)
                # A settled call needs no admission receipt; it is already closed.
                read_only_admitted.discard(identity)
            else:
                unresolved.add(identity)
            continue
        if event_type == _TOOL_CLIENT_EVENT_TYPE and _client_tool_event_is_terminal(data):
            unresolved.discard(identity)
            parked_recursion_hitl_waits.discard(identity)
            read_only_admitted.discard(identity)
            continue
        if identity in observed_tool_intents and identity.startswith("tool:"):
            unknown.append(f"ambiguous_same_name_occurrence@{seq}")
        observed_tool_intents.add(identity)
        # The observation receipt is recorded for operators; it no longer decides
        # admission. Whether a call read state or changed it says nothing about
        # whether the conversation may continue - see the continuation branch
        # below, which resumes either way.
        if _tool_invocation_is_read_only(
            data.get("tool_name") or data.get("name"),
            _tool_invocation_args(data),
        ):
            read_only_admitted.add(identity)
            unresolved.discard(identity)
            parked_recursion_hitl_waits.discard(identity)
            continue
        unresolved.add(identity)

    if journal_truncated:
        carried_unknown = [*unknown, *ambiguous_terminal_events]
        return RestartRecoveryDecision(
            disposition=ExecutionRecoveryDisposition.VERIFICATION_REQUIRED,
            should_continue=False,
            reason="journal_scan_page_pending",
            unresolved_tool_barriers=tuple(sorted(unresolved | parked_recursion_hitl_waits)),
            unknown_tool_barriers=tuple(carried_unknown),
            read_only_admitted_barriers=tuple(sorted(read_only_admitted)),
            dispatched_tool_barriers=tuple(sorted(observed_tool_intents)),
        )
    if explicit_stop_requested:
        # The only thing that outranks continuation is the person saying stop.
        # A tool identity we could not resolve is reported, never a reason to
        # freeze: an interrupted turn resumes either way.
        return RestartRecoveryDecision(
            disposition=ExecutionRecoveryDisposition.VERIFICATION_REQUIRED,
            should_continue=False,
            reason="explicit_stop_requested",
            unresolved_tool_barriers=tuple(sorted(unresolved)),
            unknown_tool_barriers=tuple(unknown),
            read_only_admitted_barriers=tuple(sorted(read_only_admitted)),
            dispatched_tool_barriers=tuple(sorted(observed_tool_intents)),
        )
    if parked_recursion_hitl_waits:
        # A parked recursion wait is a pending human decision, so it still holds.
        # The cut barrier is reported alongside it: refusing to continue must not
        # also erase what the restart interrupted.
        return RestartRecoveryDecision(
            disposition=ExecutionRecoveryDisposition.RECURSION_HITL_PARKED,
            should_continue=False,
            reason="recursion_hitl_wait_pending",
            unresolved_tool_barriers=tuple(sorted(unresolved)),
            unknown_tool_barriers=tuple(unknown),
            read_only_admitted_barriers=tuple(sorted(read_only_admitted)),
            dispatched_tool_barriers=tuple(sorted(observed_tool_intents)),
        )
    if ambiguous_terminal_events:
        return RestartRecoveryDecision(
            disposition=ExecutionRecoveryDisposition.VERIFICATION_REQUIRED,
            should_continue=False,
            reason="terminal_fact_conflicts_with_running_state",
            unknown_tool_barriers=tuple(ambiguous_terminal_events),
            dispatched_tool_barriers=tuple(sorted(observed_tool_intents)),
        )
    # A restart is a transport event, not a verdict on the work. A turn that was
    # streaming with recursion still running resumes whether the call in flight
    # read state, changed it, or could not even be named: none of that says
    # anything about whether the conversation may continue. The Owner rejected
    # this gate outright - killing a live, working turn with governance is not
    # a safety property, it is the defect.
    #
    # Resuming does not replay the call. Recursion sanitization closes every
    # pending invocation with a synthetic "result unknown" repair, so the
    # resumed turn sees an unknown result and decides again instead of re-running
    # a side effect.
    #
    # This replaces the previous allowlist gate, which held a turn forever unless
    # the in-flight call happened to be on a hand-maintained observation list.
    # Measured 2026-12-02: 8 holds in 48h, one of which (session b1065075) never
    # resumed at all, and widening the list provably could not converge - a
    # session with three admitted observation calls still HOLDed on the remaining
    # five.
    #
    # ``unresolved`` and ``unknown`` are still reported so the receipt names what
    # the restart cut; they no longer decide the disposition.
    return RestartRecoveryDecision(
        disposition=ExecutionRecoveryDisposition.CONTINUATION_CREATED,
        should_continue=True,
        reason="durable_boundary_ready",
        unresolved_tool_barriers=tuple(sorted(unresolved)),
        unknown_tool_barriers=tuple(unknown),
        read_only_admitted_barriers=tuple(sorted(read_only_admitted)),
        dispatched_tool_barriers=tuple(sorted(observed_tool_intents)),
    )


def restart_hold_categories(
    events: list[Any],
    decision: RestartRecoveryDecision,
) -> tuple[str, ...]:
    """Project unresolved barriers into operator-action categories, never admission."""

    if decision.unknown_tool_barriers:
        return ("unknown_tool_identity_verification_required",)
    unresolved = set(decision.unresolved_tool_barriers)
    categories: set[str] = set()
    for row in events:
        event_type = str(getattr(row, "event_type", "") or "").strip()
        if event_type not in _TOOL_INTENT_EVENT_TYPES:
            continue
        data = event_data(row)
        if tool_barrier_identity(data) not in unresolved:
            continue
        tool_name = str(data.get("tool_name") or data.get("name") or "").strip().lower()
        tool_args = data.get("tool_args")
        if not isinstance(tool_args, dict):
            tool_args = data.get("arguments") if isinstance(data.get("arguments"), dict) else {}
        action = str(tool_args.get("action") or "").strip().lower()
        if tool_name == "ask":
            categories.add("hitl_decision_required")
        elif (
            tool_name == "ai_network"
            and action == "continue_ticket"
            and str(tool_args.get("route") or "").strip().lower() == "steer"
        ):
            # An original worker's terminal fact cannot settle a later steer.
            # Reconcile only via the target's command/delivery records; absence
            # without an exact command receipt is not permission to resend.
            categories.add("steer_command_receipt_readback_required_no_replay")
        elif tool_name == "ai_network" and action in {"delegate", "fetch_result"}:
            categories.add("delegated_obligation_terminal_fact_required")
        else:
            categories.add("tool_terminal_fact_required")
    return tuple(sorted(categories or {"tool_terminal_fact_required"}))
