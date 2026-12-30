"""SSOT for pipeline_interrupted reason policy and UX contract."""

from __future__ import annotations

from typing import Any, Literal, TypedDict

from kait_os_main.core.common.error_taxonomy import exception_chain

InterruptedReasonCategory = Literal["cancel", "hitl", "continuation", "error", "unknown"]
PersistMode = Literal["always", "never", "unless_save_mode"]


class InterruptedReasonMatrixRow(TypedDict):
    persist_mode: PersistMode
    trigger_status: str | None
    ux_state: str
    ux_severity: str
    user_action: str
    frontend_save_expected: bool


CANCEL_REASONS = {
    "cancelled",
    "canceled",
    "user_cancelled",
    "user_canceled",
    "client_cancelled",
    "client_canceled",
    "client_abort",
    "backend_shutdown",
    "server_shutdown",
    "process_shutdown",
}

USER_ACTION_CANCEL_REASONS = {
    "user_cancelled",
    "user_canceled",
    "client_cancelled",
    "client_canceled",
    "client_abort",
}

SYSTEM_CANCEL_REASONS = {
    "cancelled",
    "canceled",
    "backend_shutdown",
    "server_shutdown",
    "process_shutdown",
}

# Backend lifecycle interruptions: the backend closed or restarted while an
# execution was in flight. Closing the backend is ONE event, so admission must
# not depend on which producer wrote the string. Producers stamp different
# spellings for the same fact (a shutdown signal, a supervisor kill, a managed
# restart precommit), and each consumer used to carry its own copy of these
# aliases. A reason added to one copy was invisible to the others, which is how
# a correctly-interrupted execution could stay permanently unresumable.
#
# Measured 2026-12-01 in execution_states.error_info.reason: only
# backend_restart_orphaned_execution (604) and managed_backend_restart (29)
# actually occur. The remaining spellings are accepted aliases kept for
# producer compatibility, not observed values.
BACKEND_SHUTDOWN_REASONS = frozenset(
    {
        "backend_shutdown",
        "server_shutdown",
        "process_shutdown",
    }
)

BACKEND_RESTART_REASONS = frozenset(
    {
        "backend_restart",
        "managed_backend_restart",
        "process_restart",
    }
)

BACKEND_LIFECYCLE_REASONS = BACKEND_SHUTDOWN_REASONS | BACKEND_RESTART_REASONS

# Durable resume intent: the interruption itself declares that this execution
# belongs to a backend closure and must be picked up when the backend returns.
#
# Startup recovery used to decide admission purely by *recency* — a 30-minute
# window on ``updated_at``. A restart that took longer than the window, or a
# successor that came up late, therefore left a correctly-interrupted streaming
# turn permanently unresumable even though nothing had gone wrong with it. The
# window stays as the heuristic for rows that never declared intent; a row that
# declares it is admitted regardless of age.
#
# Written only when the reason is a backend lifecycle reason, so user cancels,
# HITL pauses and explicit stop requests never carry it, and the ordinary
# refusal paths keep their authority.
RESUME_INTENT_KEY = "resume_intent"
RESUME_INTENT_BACKEND_LIFECYCLE = "backend_lifecycle"
RESUME_INTENT_REASON_KEY = "resume_intent_reason"

HITL_REASONS = {
    "hitl",
    "approval",
    "await_input",
    "await_choice",
    "interrupt",
}

CONTINUATION_REASONS = {
    "goal_publication_held",
}

ERROR_REASON_KEYWORDS = (
    "error",
    "timeout",
    "failed",
    "failure",
    "exception",
    "rate_limit",
    "token_limit",
    "token_error",
    "resource_exhausted",
)

RECOVERABLE_RUNTIME_ERROR_REASONS = {
    "post_tool_final_missing",
    "terminal_tool_activity_without_resolved_post_tool_final",
    "provider_response_still_in_progress",
    "provider_response_non_terminal",
    "open_tool_call_ids_pending",
}


PROVIDER_PARTIAL_RESPONSE_REASONS = {
    "provider_response_incomplete",
    "llm_stream_transport_cutoff",
}


PROVIDER_OVERLOAD_REASONS = {
    "server_is_overloaded",
    "provider_api_retry_exhausted",
}

# A provider that rejected the request because the account's usage limit or
# quota was reached is not an unexplained cut and not a manual interrupt. The
# reported failure (2026-11-30) persisted the generic "[응답이 중단되었습니다]" with
# category unknown while the same execution's backend records named a provider
# usage limit, so the owner could not tell a rejection from a broken stream.
# These codes are the provider spellings observed across the direct providers;
# membership is what makes the reason classify as an error instead of unknown.
PROVIDER_USAGE_LIMIT_REASONS = {
    "error_usage_limit",
    "usage_limit",
    "usage_limit_reached",
    "usage_limit_exceeded",
    "insufficient_quota",
    "quota_exceeded",
    "subscription_sharing_usage_limit_exceeded",
    "billing_hard_limit_reached",
}

INTERRUPTED_REASON_POLICY_MATRIX: dict[InterruptedReasonCategory, InterruptedReasonMatrixRow] = {
    "cancel": {
        "persist_mode": "never",
        "trigger_status": "completed",
        "ux_state": "cancelled",
        "ux_severity": "info",
        "user_action": "none",
        "frontend_save_expected": False,
    },
    "hitl": {
        "persist_mode": "never",
        "trigger_status": "hitl",
        "ux_state": "awaiting_human",
        "ux_severity": "warning",
        "user_action": "resolve_hitl",
        "frontend_save_expected": False,
    },
    "continuation": {
        "persist_mode": "never",
        "trigger_status": None,
        "ux_state": "publication_held",
        "ux_severity": "warning",
        "user_action": "wait_or_retry",
        "frontend_save_expected": False,
    },
    "error": {
        "persist_mode": "always",
        "trigger_status": "error",
        "ux_state": "interrupted_error",
        "ux_severity": "error",
        "user_action": "retry_or_wait",
        "frontend_save_expected": False,
    },
    "unknown": {
        "persist_mode": "unless_save_mode",
        "trigger_status": None,
        "ux_state": "interrupted_unknown",
        "ux_severity": "warning",
        "user_action": "review",
        "frontend_save_expected": False,
    },
}


def normalize_interrupted_reason(event_reason: str | None) -> str:
    return str(event_reason or "").strip().lower()


def derive_interrupted_reason_from_exception(error: Exception, fallback: str = "error") -> str:
    # openai SDK는 스트림 중단을 APIConnectionError("Connection error.")로 감싸고
    # 실제 원인(h11/httpcore2/httpx2 RemoteProtocolError, "incomplete chunked read")은
    # __cause__ 체인에만 남긴다. 최상위 타입명/문구만 보면 이 실패가 fallback("error")로
    # 떨어져 사용자에게 일반 오류로 보인다 (2026-12-21 12:31Z 실행 3건 실측).
    chain = exception_chain(error)
    error_types = {type(item).__name__.lower() for item in chain}
    error_type = type(error).__name__.lower()
    chain_text = " | ".join(f"{type(item).__name__}: {item}" for item in chain)
    error_text = f"{chain_text}".lower()

    if (
        error_type in {"apierror", "apistatuserror", "internalservererror"}
        or error_types & {"apierror", "apistatuserror", "internalservererror"}
        or "an error occurred while processing your request" in error_text
        or ("help.openai.com" in error_text and "request id" in error_text)
    ):
        return "error_provider"
    if (
        "resource_exhausted" in error_text
        or "rate_limit" in error_text
        or "rate limit" in error_text
        or "too many requests" in error_text
        or ("429" in error_text and ("rate" in error_text or "resource_exhausted" in error_text))
    ):
        return "error_rate_limit"
    if "token" in error_text and ("limit" in error_text or "exceed" in error_text or "length" in error_text):
        return "error_token_limit"
    if (
        "usage limit" in error_text
        or "usage_limit" in error_text
        or "insufficient_quota" in error_text
        or "quota" in error_text
        or "billing hard limit" in error_text
    ):
        return "error_usage_limit"
    if "timeout" in error_text or "timed out" in error_text:
        return "error_timeout"
    if (
        error_types
        & {
            "remoteprotocolerror",
            "transporterror",
            "networkerror",
            "protocolerror",
            "connecterror",
            "readerror",
            "writeerror",
            "connectionerror",
            "connectionreseterror",
            "connectionrefusederror",
            "connectionabortederror",
            "brokenpipeerror",
        }
        or "incomplete chunked read" in error_text
        or "peer closed connection" in error_text
    ):
        return "error_transport"

    return fallback


def derive_interrupted_reason_from_stream_error(
    stream_error: dict[str, Any] | None,
    *,
    has_renderable_progress: bool = False,
    fallback: str = "error_stream",
) -> str:
    """Derive the terminal interrupted reason for a provider stream_error payload."""
    payload = stream_error if isinstance(stream_error, dict) else {}
    for key in ("reason", "normalized_reason", "code", "error_code"):
        raw_reason = payload.get(key)
        if raw_reason in (None, ""):
            continue
        # Explicit upstream/provider/runtime reason is diagnostic truth.  Do not
        # rewrite it to KAIT's generic partial-stream bucket just because some
        # renderable progress was preserved; that hides the owner/cause needed
        # for postmortem debugging.
        normalized_reason = normalize_interrupted_reason(str(raw_reason))
        return normalized_reason

    if bool(has_renderable_progress) or bool(payload.get("partial_output_preserved")):
        return "error_partial_stream"

    error_text = str(payload.get("error") or payload.get("message") or "").strip().lower()
    if not error_text:
        return fallback
    if "timeout" in error_text or "timed out" in error_text:
        return "error_timeout"
    if (
        "incomplete chunked read" in error_text
        or "peer closed connection" in error_text
        or "remote protocol error" in error_text
        or "server disconnected without sending a response" in error_text
    ):
        return "error_transport"
    if (
        "resource_exhausted" in error_text
        or "rate_limit" in error_text
        or "rate limit" in error_text
        or "too many requests" in error_text
    ):
        return "error_rate_limit"
    if "token" in error_text and ("limit" in error_text or "exceed" in error_text or "length" in error_text):
        return "error_token_limit"
    if (
        "usage limit" in error_text
        or "usage_limit" in error_text
        or "insufficient_quota" in error_text
        or "quota" in error_text
        or "billing hard limit" in error_text
    ):
        return "error_usage_limit"
    if (
        "an error occurred while processing your request" in error_text
        or "help.openai.com" in error_text
        or "overloaded" in error_text
        or "try again later" in error_text
    ):
        return "error_provider"
    return fallback


def classify_interrupted_reason(event_reason: str | None) -> InterruptedReasonCategory:
    reason = normalize_interrupted_reason(event_reason)
    if reason in CANCEL_REASONS:
        return "cancel"
    if reason in HITL_REASONS:
        return "hitl"
    if reason in CONTINUATION_REASONS:
        return "continuation"
    if (
        reason in RECOVERABLE_RUNTIME_ERROR_REASONS
        or reason in PROVIDER_PARTIAL_RESPONSE_REASONS
        or reason in PROVIDER_OVERLOAD_REASONS
        or reason in PROVIDER_USAGE_LIMIT_REASONS
        or reason == "request_byte_budget_exceeded"
    ):
        return "error"
    if any(keyword in reason for keyword in ERROR_REASON_KEYWORDS):
        return "error"
    return "unknown"


def is_explicit_user_action_cancel_reason(event_reason: str | None) -> bool:
    return normalize_interrupted_reason(event_reason) in USER_ACTION_CANCEL_REASONS


def is_system_cancel_reason(event_reason: str | None) -> bool:
    return normalize_interrupted_reason(event_reason) in SYSTEM_CANCEL_REASONS


def is_backend_shutdown_reason(event_reason: str | None) -> bool:
    """True when the backend closed (or announced closure) mid-execution."""
    return normalize_interrupted_reason(event_reason) in BACKEND_SHUTDOWN_REASONS


def is_backend_restart_reason(event_reason: str | None) -> bool:
    """True when a backend restart, not a plain shutdown, interrupted work."""
    return normalize_interrupted_reason(event_reason) in BACKEND_RESTART_REASONS


def is_backend_lifecycle_reason(event_reason: str | None) -> bool:
    """True for any backend closure reason, shutdown or restart."""
    return normalize_interrupted_reason(event_reason) in BACKEND_LIFECYCLE_REASONS


def build_resume_intent(event_reason: str | None) -> dict[str, str]:
    """Durable resume-intent fields for a backend closure, empty otherwise.

    Producers stamp this at interruption time so recovery reads an explicit
    declaration instead of inferring intent from how recently the row changed.
    """

    if not is_backend_lifecycle_reason(event_reason):
        return {}
    return {
        RESUME_INTENT_KEY: RESUME_INTENT_BACKEND_LIFECYCLE,
        RESUME_INTENT_REASON_KEY: normalize_interrupted_reason(event_reason),
    }


def has_resume_intent(error_info: Any) -> bool:
    """True when the interruption durably declared itself resumable."""

    if not isinstance(error_info, dict):
        return False
    return (
        str(error_info.get(RESUME_INTENT_KEY) or "").strip()
        == RESUME_INTENT_BACKEND_LIFECYCLE
    )


def _should_persist_from_mode(*, persist_mode: PersistMode, interrupt_mode: str) -> bool:
    normalized_interrupt_mode = str(interrupt_mode or "").strip().lower()
    if persist_mode == "always":
        return True
    if persist_mode == "never":
        return False
    return normalized_interrupt_mode != "save"


def _build_provider_overload_ux(*, has_renderable_progress: bool) -> dict[str, Any]:
    if has_renderable_progress:
        return {
            "ux_state": "interrupted_post_response_warning",
            "ux_severity": "warning",
            "user_action": "review_or_retry",
            "ui_title": "Response saved, provider temporarily overloaded",
            "ui_badge": "SAVED",
            "ui_message": (
                "The provider is temporarily overloaded. The visible partial response was saved; "
                "review it and retry or continue if needed."
            ),
        }
    return {
        "ux_state": "interrupted_error",
        "ux_severity": "error",
        "user_action": "retry_or_wait",
        "ui_title": "Provider temporarily overloaded",
        "ui_badge": "ERROR",
        "ui_message": "The provider is temporarily overloaded. Wait briefly, then retry.",
    }


def _build_provider_usage_limit_ux(*, has_renderable_progress: bool) -> dict[str, Any]:
    if has_renderable_progress:
        return {
            "ux_state": "interrupted_post_response_warning",
            "ux_severity": "warning",
            "user_action": "review_or_retry",
            "ui_title": "Response saved, provider usage limit reached",
            "ui_badge": "SAVED",
            "ui_message": (
                "The provider rejected the request because the account's usage limit was reached. "
                "The visible partial response was saved; review it, then raise the limit or switch "
                "provider before retrying."
            ),
        }
    return {
        "ux_state": "interrupted_error",
        "ux_severity": "error",
        "user_action": "retry_or_wait",
        "ui_title": "Provider usage limit reached",
        "ui_badge": "USAGE LIMIT",
        "ui_message": (
            "The provider rejected the request because the account's usage limit or quota was "
            "reached. This is not a manual interrupt. Raise the limit, wait for the quota window "
            "to reset, or switch provider, then retry."
        ),
    }


def _build_post_response_error_ux(*, event_reason: str | None) -> dict[str, Any]:
    normalized_reason = normalize_interrupted_reason(event_reason)
    reason_suffix = f" (reason: {normalized_reason})" if normalized_reason else ""
    if normalized_reason in {"error_partial_stream", "provider_response_incomplete"}:
        if normalized_reason == "provider_response_incomplete":
            title = "Partial response saved, provider output incomplete"
            message = (
                "The provider ended the response before successful completion. The visible partial response "
                "was saved; review it and retry or continue if needed."
            )
        else:
            title = "Partial response saved, stream interrupted"
            message = (
                "The visible assistant response was saved, but the provider stream ended before "
                "a completed terminal response was confirmed. Review the saved response and retry if needed."
            )
        return {
            "ux_state": "interrupted_post_response_warning",
            "ux_severity": "warning",
            "user_action": "review_or_retry",
            "ui_title": title,
            "ui_badge": "PARTIAL",
            "ui_message": f"{message}{reason_suffix}",
        }
    return {
        "ux_state": "interrupted_post_response_warning",
        "ux_severity": "warning",
        "user_action": "review_or_retry",
        "ui_title": "Response saved, stream ended with an error",
        "ui_badge": "SAVED",
        "ui_message": (
            "The visible assistant response was saved, but the provider reported an error before terminal confirmation. "
            "You can review the saved response and retry if needed."
            f"{reason_suffix}"
        ),
    }


def resolve_interrupted_reason_policy(
    *,
    interrupt_mode: str,
    event_reason: str | None,
    has_renderable_progress: bool = False,
    stream_error: dict[str, Any] | None = None,
) -> dict[str, Any]:
    category = classify_interrupted_reason(event_reason)
    row = INTERRUPTED_REASON_POLICY_MATRIX[category]
    normalized_interrupt_mode = str(interrupt_mode or "").strip().lower()
    reason_only_should_persist_backend = _should_persist_from_mode(
        persist_mode=row["persist_mode"],
        interrupt_mode=normalized_interrupt_mode,
    )
    frontend_save_expected = bool(row["frontend_save_expected"])
    should_persist_backend = reason_only_should_persist_backend
    # Only `hitl` may decline backend retention outright: its answer is not a
    # candidate response at all, it is a request for the human. `continuation`
    # (goal publication hold) is different — the assistant turn already rendered
    # to the user, so exempting it here destroyed text the Owner had read and
    # left no assistant row behind (observed: session 54119af8, execution
    # b6763bd0 — the answer survived only inside the private hold journal).
    # A held publication still has to survive a refresh; a later continuation
    # may supersede it, but it may not erase it.
    if category == "hitl":
        should_persist_backend = False
    elif has_renderable_progress and not frontend_save_expected:
        should_persist_backend = True

    resolved: dict[str, Any] = dict(row)
    diagnostic = stream_error if isinstance(stream_error, dict) else {}
    termination = diagnostic.get("processor_termination")
    summary_terminal = (
        isinstance(termination, dict)
        and termination.get("termination_class") == "compaction_summary_failed"
        and termination.get("termination_owner") == "execution_pipeline"
        and termination.get("recoverable") is False
        and termination.get("current_runtime") is True
    )
    if category == "error" and summary_terminal:
        too_large = diagnostic.get("codex_websocket_close_code") == 1009
        resolved.update({
            "ux_state": "interrupted_error",
            "ux_severity": "error",
            "user_action": "review",
            "ui_title": "Context summary failed; task unfinished",
            "ui_badge": "ERROR",
            "ui_message": (
                "The context summary request was too large for the provider. "
                "The task is not complete. Review the saved progress and repair the summary request projection "
                "before continuing; do not retry the unchanged request."
                if too_large else
                "Context summarization failed before the next response could start. "
                "The task is not complete. Review the saved progress and resolve the summary failure before continuing."
            ),
        })
    elif normalize_interrupted_reason(event_reason) == "request_byte_budget_exceeded":
        # Earlier tool activity may be renderable. It is not a partial response
        # to this request: the local preflight never opened the socket.
        resolved.update({
            "user_action": "review",
            "ui_title": "Request too large to send",
            "ui_badge": "TOO LARGE",
            "ui_message": (
                "The request was not sent. Its full context exceeds the local outgoing size limit. "
                "Reduce the request size before retrying."
            ),
        })
    elif normalize_interrupted_reason(event_reason) in PROVIDER_OVERLOAD_REASONS:
        resolved.update(
            _build_provider_overload_ux(
                has_renderable_progress=bool(has_renderable_progress),
            )
        )
    elif normalize_interrupted_reason(event_reason) in PROVIDER_USAGE_LIMIT_REASONS:
        resolved.update(
            _build_provider_usage_limit_ux(
                has_renderable_progress=bool(has_renderable_progress),
            )
        )
    elif category == "error" and has_renderable_progress:
        resolved.update(_build_post_response_error_ux(event_reason=event_reason))
    resolved.update(
        {
            "category": category,
            "reason": event_reason,
            "normalized_reason": normalize_interrupted_reason(event_reason),
            "has_renderable_progress": bool(has_renderable_progress),
            "frontend_save_expected": frontend_save_expected,
            "reason_only_should_persist_backend": reason_only_should_persist_backend,
            "should_persist_backend": should_persist_backend,
            "should_emit_session_updated": should_persist_backend,
        }
    )
    return resolved


def should_persist_interrupted_reason(
    *,
    interrupt_mode: str,
    event_reason: str | None,
    has_renderable_progress: bool = False,
) -> bool:
    return bool(
        resolve_interrupted_reason_policy(
            interrupt_mode=interrupt_mode,
            event_reason=event_reason,
            has_renderable_progress=has_renderable_progress,
        )["should_persist_backend"]
    )


def derive_trigger_status_from_interrupted_reason(event_reason: str | None) -> str | None:
    category = classify_interrupted_reason(event_reason)
    return INTERRUPTED_REASON_POLICY_MATRIX[category]["trigger_status"]
