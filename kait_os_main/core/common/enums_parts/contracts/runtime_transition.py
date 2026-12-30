"""Runtime transition reason contract.

This enum is the shared spelling SSOT for why an execution/LLM turn
continues, retries, restarts, yields, terminates, or moves through an
observable lifecycle stage. Layer 0 owns the value contract; Layer 1/2 owners
decide when a reason is emitted or journaled.
"""

from __future__ import annotations

from enum import Enum
from typing import Any


class RuntimeTransitionReason(str, Enum):
    """Canonical runtime transition reason values.

    Values are intentionally stable lowercase strings because they are surfaced
    through stage/debug events and may become journal payload fields. Do not
    introduce ad-hoc sibling strings at call sites; add a member here first.
    """

    # LLM turn lifecycle stages.
    TURN_STARTED = "turn_started"
    LLM_PREPARED = "llm_prepared"
    CONTEXT_BUILD_STARTED = "context_build_started"
    STRATEGY_STARTED = "strategy_started"
    FINALIZATION_STARTED = "finalization_started"

    # Pre-provider context reduction ladder.
    TOOL_RESULT_BUDGET = "tool_result_budget"
    SNIP = "snip"
    MICROCOMPACT = "microcompact"
    COLLAPSE = "collapse"
    AUTOCOMPACT_GATE_CHECK = "autocompact_gate_check"
    AUTOCOMPACT_APPLIED = "autocompact_applied"
    COMPACTION_BOUNDARY_RESTART = "compaction_boundary_restart"

    COMPACTION_SUMMARY_FAILED = "compaction_summary_failed"
    COMPACTION_ADOPTION_FAILED = "compaction_adoption_failed"

    # Provider/model-call lifecycle and retry state machine.
    MODEL_CALL = "model_call"
    OAUTH_REFRESH_RETRY = "oauth_refresh_retry"

    OAUTH_ACCOUNT_FAILOVER_RETRY = "oauth_account_failover_retry"
    FALLBACK_MODEL_RETRY = "fallback_model_retry"
    OVERLOADED_RETRY = "overloaded_retry"
    PROVIDER_SERVER_ERROR_RETRY = "provider_server_error_retry"
    TRANSPORT_RESET_RETRY = "transport_reset_retry"
    NO_FINAL_TOKEN_CONTINUATION_RETRY = "no_final_token_continuation_retry"
    POST_TOOL_FINAL_CONTINUATION_RETRY = "post_tool_final_continuation_retry"
    POST_TOOL_PROVIDER_STREAM_RECOVERY = "post_tool_provider_stream_recovery"
    MAX_ITERATIONS_FINAL_SYNTHESIS = "max_iterations_final_synthesis"

    MAX_ITERATIONS_FINAL_SYNTHESIS_FAILED = "max_iterations_final_synthesis_failed"

    NATIVE_WEB_SEARCH_INTERRUPTION_RETRY = "native_web_search_interruption_retry"
    PERSISTENT_REASONING_DEADLINE_CONTINUATION = "persistent_reasoning_deadline_continuation"
    PROVIDER_PROMPT_OVERFLOW_COMPACTION_RETRY = "provider_prompt_overflow_compaction_retry"
    PROVIDER_PROMPT_OVERFLOW_TRIM_RETRY = "provider_prompt_overflow_trim_retry"

    # Layer 2 graph/runtime wake and idle-resume control.
    PENDING_INPUT_WAKE = "pending_input_wake"
    WORKER_FACT_WAKE = "worker_fact_wake"
    TOOL_RESULT_WAKE = "tool_result_wake"
    JOURNAL_FACT_WAKE = "journal_fact_wake"
    JOURNAL_FACT_IGNORED = "journal_fact_ignored"
    PERCEPTION_UPDATE_PREWARM = "perception_update_prewarm"
    METABOLIC_PULSE_PREWARM = "metabolic_pulse_prewarm"
    METABOLIC_PULSE_RESUME = "metabolic_pulse_resume"
    GOAL_CONTINUE_WAKE = "goal_continue_wake"
    CANCEL_OR_TERMINAL_WAKE = "cancel_or_terminal_wake"
    UNKNOWN_WAKE_IGNORED = "unknown_wake_ignored"

    # Runtime-yield policy reasons.
    YIELD_NO_USEFUL_WORK = "no_useful_work"
    YIELD_WAITING_FOR_USER = "waiting_for_user"
    YIELD_WAITING_FOR_WORKER = "waiting_for_worker"
    YIELD_WAITING_FOR_SCHEDULE = "waiting_for_schedule"
    YIELD_WAITING_FOR_CONNECTOR = "waiting_for_connector"
    YIELD_WAITING_FOR_ENVIRONMENT = "waiting_for_environment"
    YIELD_COST_AWARE_IDLE = "cost_aware_idle"

    # Execution liveness/terminal reconciliation.
    STALE_EXECUTION_TIMEOUT = "stale_execution_timeout"

    # Recursion terminal/re-entry reasons.
    MAX_ITERATIONS_REACHED = "max_iterations_reached"
    DELEGATE_ROUTED = "delegate_routed"
    MISSING_EXECUTABLE_TOOL_CALL = "missing_executable_tool_call"
    POST_TOOL_FINAL_MISSING = "post_tool_final_missing"
    REPEATED_NON_RETRYABLE_TOOL_FAILURE = "repeated_non_retryable_tool_failure"
    SEMANTIC_EVIDENCE_REVIEW = "semantic_evidence_review"
    SEMANTIC_EVIDENCE_REVIEW_EXHAUSTED = "semantic_evidence_review_exhausted"
    CONVERGED = "converged"
    BREAK_RECURSION_REQUESTED = "break_recursion_requested"
    BACKGROUND_TOOL_HANDOFF = "background_tool_handoff"
    COMPLETED = "completed"
    FAILED = "failed"
    INPUT_INJECTION_REIGNITION = "input_injection_reignition"
    JOURNAL_APPEND_REIGNITION = "journal_append_reignition"

    # Streaming/tool lifecycle. Current producers use these as contract anchors
    # without making live rows/history the owner of durable semantics.
    TOOL_BARRIER_COMMITTED = "tool_barrier_committed"
    STREAMING_TOOL_PRESTART = "streaming_tool_prestart"
    STREAMING_TOOL_CANCEL_UNCLAIMED = "streaming_tool_cancel_unclaimed"

    # Stream replacement/tombstone-equivalent contract anchor. The current
    # runtime avoids this by refusing provider retry after visible emission;
    # a future producer must use this reason instead of mutating completed
    # history or replaying stale live snapshots.
    STREAM_EMISSION_INVALIDATED = "stream_emission_invalidated"


def runtime_transition_reason_value(value: Any) -> str | None:
    """Normalize optional transition reason input to the canonical string value."""

    if value is None:
        return None
    if isinstance(value, RuntimeTransitionReason):
        return value.value
    raw_value = getattr(value, "value", value)
    normalized = str(raw_value or "").strip()
    return normalized or None


__all__ = ["RuntimeTransitionReason", "runtime_transition_reason_value"]
