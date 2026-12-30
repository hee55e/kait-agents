from __future__ import annotations

import json
from typing import Any
from uuid import UUID

_WORKER_FACT_RESULT_OWNER = "execution_event_journal.worker_fact"
_WORKER_FACT_CONTINUATION = "worker_fact_terminal_parent_continuation"
_EXPLICIT_NOTIFY_POLICIES = {"default", "notify"}
_PUBLIC_DEFAULT_NOTIFY_POLICIES = {"", "default", "notify"}
_AI_NETWORK_TOOL_NAMES = {"ai_network"}
_DELEGATE_TOOL_NAMES = {"delegate_task"}

_PARENT_DISPOSITION_CONTINUE = "continue_independent"
_PARENT_DISPOSITION_YIELD = "yield_until_result"
_PARENT_DISPOSITIONS = {_PARENT_DISPOSITION_CONTINUE, _PARENT_DISPOSITION_YIELD}


def _copy_non_empty(payload: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    copied: dict[str, Any] = {}
    for key in keys:
        value = payload.get(key)
        if value not in (None, "", []):
            copied[key] = value
    return copied


def _coerce_dict(value: Any) -> dict[str, Any] | None:
    if isinstance(value, dict):
        return dict(value)

    current = value
    # Provider/tool-call transports may JSON-encode arguments once more than the
    # public schema. Recover only the bounded object envelope; never keep
    # recursively decoding arbitrary strings.
    for _ in range(2):
        if not isinstance(current, str):
            return None
        text = current.strip()
        if not text:
            return {}
        try:
            current = json.loads(text)
        except (TypeError, ValueError, json.JSONDecodeError):
            return None
        if isinstance(current, dict):
            return dict(current)
    return None


def _extract_public_request(tool_args: Any) -> dict[str, Any] | None:
    args = _coerce_dict(tool_args)
    if args is None:
        return None
    if "request" not in args:
        return args
    # Once a request envelope exists it is authoritative. A malformed envelope
    # must not silently fall back to sibling fields with different semantics.
    return _coerce_dict(args.get("request"))


def _normalize_tool_name(tool_name: Any) -> str:
    return str(tool_name or "").strip().lower()


def _normalize_policy(value: Any) -> str:
    return str(value or "").strip().lower()



def _normalize_parent_disposition(value: Any) -> str:
    normalized = str(value or "").strip().lower()
    if normalized in _PARENT_DISPOSITIONS:
        return normalized
    return _PARENT_DISPOSITION_CONTINUE


def _is_durable_evidence_cohort_receipt(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    try:
        UUID(str(value.get("cohort_id") or "").strip())
    except (TypeError, ValueError):
        return False
    slot_id = str(value.get("slot_id") or "").strip()
    return (
        bool(slot_id)
        and len(slot_id) <= 120
        and isinstance(value.get("required"), bool)
        and value.get("registration") == "durable"
        and value.get("completion_barrier")
        == "all_required_slots_terminal_then_exactly_once_synthesis"
        and value.get("per_worker_parent_wake") is False
    )


def _is_ai_network_notify_delegate_call(*, tool_name: Any, tool_args: Any) -> bool:
    normalized_tool_name = _normalize_tool_name(tool_name)
    request = _extract_public_request(tool_args)
    if request is None:
        return False

    if normalized_tool_name in _AI_NETWORK_TOOL_NAMES:
        if str(request.get("action") or "").strip().lower() != "delegate":
            return False
        return _normalize_policy(request.get("result_policy")) in _PUBLIC_DEFAULT_NOTIFY_POLICIES

    if normalized_tool_name in _DELEGATE_TOOL_NAMES:
        action = str(request.get("action") or "").strip().lower()
        if action and action != "delegate":
            return False
        if "result_policy" in request:
            return _normalize_policy(request.get("result_policy")) in _PUBLIC_DEFAULT_NOTIFY_POLICIES
        return bool(request.get("await_notification"))

    return False


def _worker_fact_uses_parent_worker_fact_surface(worker_fact_data: dict[str, Any] | None) -> bool:
    if not isinstance(worker_fact_data, dict):
        return False
    delivery = worker_fact_data.get("result_delivery")
    if not isinstance(delivery, dict):
        return False
    surface = str(delivery.get("expected_primary_surface") or "").strip().lower()
    return surface in {"parent_worker_fact", "parent_completion_report"}


def _looks_like_terminal_worker_result(result: Any) -> bool:
    if not isinstance(result, dict):
        return False
    if result.get("is_terminal") is True:
        return True
    status = str(result.get("status") or "").strip().lower()
    if status in {"completed", "failed", "cancelled", "timeout", "timed_out"}:
        return True
    return any(key in result for key in ("final_output", "output_text", "error"))


def _build_notify_message(*, wake_registered: bool) -> str:
    if wake_registered:
        return (
            "Auto-wake registered. The worker exclusively owns the delegated workstream until its "
            "terminal result arrives or the Parent explicitly declares the ticket irrelevant. "
            "Ending this turn now is a correct and complete action: worker_fact will wake the Parent once, "
            "so yielding the turn is waiting, not abandoning. You may instead continue independent Parent "
            "work in this turn. Do not poll or fetch_result; redelegation and duplicating the delegated work "
            "are forbidden. If the final answer depends on this result, report only a brief pending status and "
            "keep that conclusion nonterminal — nonterminal means the conclusion stays open, not that the turn "
            "must stay open."
        )
    return (
        "Delegated task launched without auto-wake registration. The worker owns the delegated workstream; "
        "do not duplicate or redelegate it. If its result is required, use one intentional long fetch wait "
        "rather than repeated short polls. No wake is registered for this ticket, so ending this turn leaves "
        "the result unretrieved until a later fetch."
    )



def _build_cohort_notify_message() -> str:
    return (
        "Evidence slot registered durably. This worker result is one evidence fragment, not a conclusion. "
        "Do not poll, duplicate, or synthesize from this slot alone. Required cohort slots are collected "
        "without per-worker Parent continuation; only the cohort's exactly-once synthesis continuation may "
        "resume dependent judgment after the completeness barrier closes."
    )


def _build_wait_timeout_auto_wake_message() -> str:
    return (
        "Wait timed out and the worker is still running; it keeps sole ownership of the delegated "
        "workstream. Auto-wake is now registered for this same ticket: its terminal result arrives once "
        "as worker_fact, so ending this turn now is correct waiting, not abandoning. You may instead "
        "continue independent Parent work. Do not poll or fetch_result this ticket, and do not redelegate "
        "or duplicate the work. If the final answer depends on this result, report only a brief pending "
        "status and keep that conclusion nonterminal."
    )


def _build_notify_delivery(*, wake_registered: bool, cohort_registered: bool) -> dict[str, Any]:
    continuation_registered = wake_registered or cohort_registered
    delivery: dict[str, Any] = {
        "mode": (
            "cohort_barrier"
            if cohort_registered
            else ("auto_wake" if wake_registered else "manual_recovery")
        ),
        "registered": continuation_registered,
        "result_owner": (
            _WORKER_FACT_RESULT_OWNER
            if continuation_registered
            else "ai_network.fetch_result"
        ),
        "continuation": (
            "delegation_evidence_cohort_synthesis"
            if cohort_registered
            else (_WORKER_FACT_CONTINUATION if wake_registered else None)
        ),
        "fetch_required": not continuation_registered,
    }
    if cohort_registered:
        delivery["per_worker_parent_wake"] = False
    return delivery


def _build_notify_coordination(
    *,
    wake_registered: bool,
    cohort_registered: bool,
    parent_disposition: str,
) -> dict[str, Any]:
    continuation_registered = wake_registered or cohort_registered
    return {
        "work_owner": "delegated_worker",
        "parent_disposition": parent_disposition,
        # Yielding is only safe when an exact wake receipt or durable cohort
        # registration proves which continuation will resume the Parent.
        "may_yield_current_turn": continuation_registered,
        "may_continue_independent_work": True,
        "must_not_poll_merely_to_wait": continuation_registered,
        "poll_role": ["inspection", "recovery", "control"],
        "parent_scope": (
            "independent_work_only_until_cohort_synthesis"
            if cohort_registered
            else "independent_work_only_until_terminal"
        ),
        "dependent_finality": (
            "hold_until_required_cohort_synthesis_integrated"
            if cohort_registered
            else "hold_until_worker_result_integrated_or_ticket_declared_irrelevant"
        ),
        "wait_strategy": (
            "cohort_barrier_no_poll"
            if cohort_registered
            else ("auto_wake_no_poll" if wake_registered else "single_long_fetch_if_required")
        ),
        "duplicate_work_allowed": False,
    }


def _is_projected_notify_delegate_ack(payload: Any) -> bool:
    if not isinstance(payload, dict):
        return False
    if str(payload.get("event_type") or "").strip().lower() != "delegate_registered":
        return False
    if _normalize_policy(payload.get("result_policy")) not in _EXPLICIT_NOTIFY_POLICIES:
        return False
    delivery = payload.get("delivery")
    coordination = payload.get("coordination")
    if not isinstance(delivery, dict) or not isinstance(coordination, dict):
        return False
    return isinstance(delivery.get("registered"), bool) and isinstance(delivery.get("fetch_required"), bool)


def project_notify_delegate_ack(
    payload: dict[str, Any],
    *,
    parent_disposition: Any = None,
) -> dict[str, Any]:
    """Project an async notify delegate response as an ack, not worker output."""

    if not isinstance(payload, dict) or payload.get("success") is False:
        return payload
    if _is_projected_notify_delegate_ack(payload):
        # Handler, live-result, stored-result, and worker_fact surfaces may all
        # traverse this projector. A canonical ack is already the evidence-bearing
        # public owner; reinterpreting it as a raw launch payload would discard the
        # consumed wake_registered fact and incorrectly downgrade auto-wake to
        # manual recovery.
        return dict(payload)

    # Wake authority is evidence, not a truthy hint. Missing, encoded, numeric,
    # or object-shaped values must fail closed.
    wake_registered = payload.get("wake_registered") is True
    resolved_parent_disposition = _normalize_parent_disposition(
        parent_disposition if parent_disposition is not None else payload.get("parent_disposition")
    )

    evidence_cohort = payload.get("evidence_cohort") if isinstance(payload.get("evidence_cohort"), dict) else None
    cohort_registered = _is_durable_evidence_cohort_receipt(evidence_cohort)
    continuation_registered = wake_registered or cohort_registered
    ack: dict[str, Any] = {
        "success": True,
        "event_type": "delegate_registered",
        "result_policy": "notify",
        "parent_disposition": resolved_parent_disposition,
        "status": "auto_wake_registered" if continuation_registered else "delegation_launched",
        "summary": (
            "auto_wake_registered"
            if continuation_registered
            else "delegation_launched_without_auto_wake"
        ),
        "delivery": _build_notify_delivery(
            wake_registered=wake_registered,
            cohort_registered=cohort_registered,
        ),
        "coordination": _build_notify_coordination(
            wake_registered=wake_registered,
            cohort_registered=cohort_registered,
            parent_disposition=resolved_parent_disposition,
        ),
        "message": (
            _build_cohort_notify_message()
            if cohort_registered
            else _build_notify_message(wake_registered=wake_registered)
        ),
    }

    ack.update(
        _copy_non_empty(
            payload,
            (
                "ticket_id",
                "target_ai_id",
                "target_ai_name",
                "session_id",
                "resolved_session_mode",
                "request_id",
                "skipped_attachments",
            ),
        )
    )

    if evidence_cohort is not None:
        ack["evidence_cohort"] = dict(evidence_cohort)
    return ack


def project_ai_network_notify_delegate_result(
    payload: dict[str, Any],
    *,
    result_policy: str | None = None,
    parent_disposition: Any = None,
) -> dict[str, Any]:
    """Apply the notify ack projection when the public result policy requires it."""

    if _normalize_policy(result_policy) in _EXPLICIT_NOTIFY_POLICIES:
        return project_notify_delegate_ack(
            payload,
            parent_disposition=parent_disposition,
        )
    return payload


def project_wait_timeout_auto_wake_notice(payload: Any) -> Any:
    """Project a timed-out foreground wait whose ticket was promoted to auto-wake.

    The wait-timeout fallback keeps its observation fields (status,
    wait_completed, wait_observation, ticket_id, input_receipt); this only adds
    the same notify delivery/coordination contract and replaces the fetch
    guidance. Wake authority is evidence: anything but ``wake_registered is
    True`` on a successful payload is returned unchanged (fail closed).
    """

    if not isinstance(payload, dict) or payload.get("success") is not True:
        return payload
    if payload.get("wake_registered") is not True:
        return payload
    projected = dict(payload)
    delivery = _build_notify_delivery(wake_registered=True, cohort_registered=False)
    delivery["promoted_from"] = "wait_timeout"
    projected["delivery"] = delivery
    projected["coordination"] = _build_notify_coordination(
        wake_registered=True,
        cohort_registered=False,
        parent_disposition=_PARENT_DISPOSITION_CONTINUE,
    )
    projected["message"] = _build_wait_timeout_auto_wake_message()
    return projected


def project_ai_network_live_tool_result(
    *,
    tool_name: Any,
    tool_args: Any,
    result: Any,
) -> Any:
    """Project live/public tool result rows for ai_network notify delegation."""

    if not isinstance(result, dict):
        return result
    if not _is_ai_network_notify_delegate_call(tool_name=tool_name, tool_args=tool_args):
        return result
    # Live/public notify delegate rows are launch ACKs even if a raw terminal
    # worker payload leaks into the tool-result path; the terminal full result
    # owner remains execution_event_journal(worker_fact).
    request = _extract_public_request(tool_args)
    parent_disposition = request.get("parent_disposition") if isinstance(request, dict) else None
    return project_notify_delegate_ack(
        result,
        parent_disposition=parent_disposition,
    )


def _extract_tool_call_id(tool_call: dict[str, Any]) -> str:
    return str(
        tool_call.get("id")
        or tool_call.get("tool_call_id")
        or tool_call.get("tool_use_id")
        or ""
    ).strip()


def _extract_tool_call_context(tool_call: dict[str, Any]) -> tuple[str | None, Any]:
    function_payload = tool_call.get("function") if isinstance(tool_call.get("function"), dict) else {}
    tool_name = str(
        function_payload.get("name")
        or tool_call.get("name")
        or tool_call.get("tool_name")
        or ""
    ).strip() or None
    raw_args = (
        function_payload.get("arguments")
        if "arguments" in function_payload
        else tool_call.get("arguments")
    )
    if raw_args is None:
        raw_args = tool_call.get("tool_args") if "tool_args" in tool_call else tool_call.get("args")
    return tool_name, raw_args


def project_ai_network_tool_result_from_tool_calls(
    *,
    tool_calls: Any,
    tool_call_id: Any,
    result: Any,
) -> Any:
    """Project stored tool results using their paired assistant tool call."""

    if not isinstance(tool_calls, list):
        return result
    target_id = str(tool_call_id or "").strip()
    matched_call: dict[str, Any] | None = None
    for tool_call in tool_calls:
        if not isinstance(tool_call, dict):
            continue
        if target_id and _extract_tool_call_id(tool_call) != target_id:
            continue
        matched_call = tool_call
        break
    if matched_call is None:
        return result
    paired_tool_name, paired_tool_args = _extract_tool_call_context(matched_call)
    projected_result = result
    if (
        isinstance(result, dict)
        and _looks_like_terminal_worker_result(result)
        and _is_ai_network_notify_delegate_call(
            tool_name=paired_tool_name,
            tool_args=paired_tool_args,
        )
    ):
        # A terminal payload routed back through the stored row belongs to the
        # paired notify lifecycle.  The terminal payload may omit the launch-only
        # wake receipt, but downgrading that row to manual recovery would erase the
        # already-established notify contract.  Restore only the receipt bit; the
        # worker body is still redacted by the public ACK projector and remains
        # owned by execution_event_journal.worker_fact.
        projected_result = dict(result)
        projected_result.setdefault("wake_registered", True)
    return project_ai_network_live_tool_result(
        tool_name=paired_tool_name,
        tool_args=paired_tool_args,
        result=projected_result,
    )


def project_worker_fact_live_tool_result(
    *,
    worker_fact_data: dict[str, Any],
    tool_name: Any,
    tool_args: Any,
    result: Any,
) -> tuple[Any, bool]:
    """Project worker_fact for the live/current-turn public tool row.

    This is intentionally separate from stored refresh projection. During an
    active parent turn, a notify delegate's original tool row remains a launch
    ACK and the worker terminal payload is delivered separately as worker_fact
    model-context recovery. Refresh/history storage may preserve the terminal
    worker result elsewhere; this function must not own that stored surface.
    """

    should_project = _is_ai_network_notify_delegate_call(tool_name=tool_name, tool_args=tool_args)
    if not should_project and _worker_fact_uses_parent_worker_fact_surface(worker_fact_data):
        should_project = True
    if not should_project:
        return result, False

    ack_source: dict[str, Any] = dict(result) if isinstance(result, dict) else {}
    if isinstance(worker_fact_data, dict):
        worker_execution_id = worker_fact_data.get("worker_execution_id")
        if worker_execution_id not in (None, "", []) and not ack_source.get("ticket_id"):
            ack_source["ticket_id"] = worker_execution_id
        for key in ("target_ai_id", "target_ai_name", "session_id"):
            if ack_source.get(key) in (None, "", []) and worker_fact_data.get(key) not in (None, "", []):
                ack_source[key] = worker_fact_data.get(key)
        ack_source.setdefault("wake_registered", True)
    return project_notify_delegate_ack(ack_source), True


__all__ = [
    "project_ai_network_live_tool_result",
    "project_ai_network_notify_delegate_result",
    "project_ai_network_tool_result_from_tool_calls",
    "project_notify_delegate_ack",
    "project_wait_timeout_auto_wake_notice",
    "project_worker_fact_live_tool_result",
]
