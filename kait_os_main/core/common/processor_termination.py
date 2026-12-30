"""Typed processor termination/retry taxonomy contract.

Layer 0 owns the stable spelling and payload shape.  Producing subsystems keep
execution ownership: this module describes what a termination/retry/wake class
means and who is allowed to emit it, but it does not perform retries, journal
writes, trigger admission, or worker delegation.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Any, Mapping

from kait_os_main.core.common.enums import RuntimeTransitionReason, runtime_transition_reason_value
from kait_os_main.core.common.error_taxonomy import ErrorCategory


class ProcessorTerminationOwner(str, Enum):
    """Subsystem owner allowed to decide/emit a termination class."""

    RETRY_SERVICE = "retry_service"
    EXECUTION_PIPELINE = "execution_pipeline"
    RECURSION_JOURNAL = "recursion_journal"
    TRIGGER_ADMISSION = "trigger_admission"
    WORKER_DELEGATION = "worker_delegation"


class ProcessorTerminationClass(str, Enum):
    """Stable processor termination/retry/wake classes.

    Values are diagnostic and contract keys.  They intentionally do not reuse
    lower-level exception names so Rust-like exhaustive matching can eventually
    switch on this enum without parsing provider strings.
    """

    NO_FINAL_OUTPUT = "no_final_output"
    POST_TOOL_FINAL_MISSING = "post_tool_final_missing"

    MAX_ITERATIONS_FINAL_SYNTHESIS_FAILED = "max_iterations_final_synthesis_failed"

    PROVIDER_TRANSPORT_RESET_PRE_OUTPUT = "provider_transport_reset_pre_output"
    PROVIDER_TRANSPORT_RESET_POST_OUTPUT = "provider_transport_reset_post_output"
    PROMPT_OVERFLOW_COMPACTION_RETRY = "prompt_overflow_compaction_retry"

    COMPACTION_SUMMARY_FAILED = "compaction_summary_failed"
    COMPACTION_ADOPTION_FAILED = "compaction_adoption_failed"
    TRIM_RETRY = "trim_retry"
    USER_INTERRUPT = "user_interrupt"
    STEERING_REENTRY = "steering_reentry"
    WORKER_FACT_WAKE = "worker_fact_wake"
    TRIGGER_WAKE = "trigger_wake"
    QUEUE_APPEND = "queue_append"


@dataclass(frozen=True, slots=True)
class ProcessorTerminationSpec:
    """Static metadata for one processor termination class."""

    termination_class: ProcessorTerminationClass
    owner: ProcessorTerminationOwner
    transition_reason: RuntimeTransitionReason
    error_category: ErrorCategory
    recoverable: bool
    current_runtime: bool = True
    description: str = ""


_PROCESSOR_TERMINATION_SPECS: Mapping[ProcessorTerminationClass, ProcessorTerminationSpec] = MappingProxyType(
    {
        ProcessorTerminationClass.NO_FINAL_OUTPUT: ProcessorTerminationSpec(
            termination_class=ProcessorTerminationClass.NO_FINAL_OUTPUT,
            owner=ProcessorTerminationOwner.EXECUTION_PIPELINE,
            transition_reason=RuntimeTransitionReason.NO_FINAL_TOKEN_CONTINUATION_RETRY,
            error_category=ErrorCategory.PROVIDER,
            recoverable=True,
            description="Final LLM step ended with no final assistant output token and needs request-local continuation.",
        ),
        ProcessorTerminationClass.POST_TOOL_FINAL_MISSING: ProcessorTerminationSpec(
            termination_class=ProcessorTerminationClass.POST_TOOL_FINAL_MISSING,
            owner=ProcessorTerminationOwner.RECURSION_JOURNAL,
            transition_reason=RuntimeTransitionReason.POST_TOOL_FINAL_MISSING,
            error_category=ErrorCategory.PROVIDER,
            recoverable=True,
            description="Tool results were observed but the post-tool assistant final answer was not produced after bounded continuation retry.",
        ),

        ProcessorTerminationClass.MAX_ITERATIONS_FINAL_SYNTHESIS_FAILED: ProcessorTerminationSpec(
            termination_class=ProcessorTerminationClass.MAX_ITERATIONS_FINAL_SYNTHESIS_FAILED,
            owner=ProcessorTerminationOwner.RECURSION_JOURNAL,
            transition_reason=RuntimeTransitionReason.MAX_ITERATIONS_FINAL_SYNTHESIS_FAILED,
            error_category=ErrorCategory.PROVIDER,
            recoverable=False,
            description="The single maximum-iteration tools-disabled final synthesis failed and must not be continued or retried as a normal no-final-output request.",
        ),

        ProcessorTerminationClass.PROVIDER_TRANSPORT_RESET_PRE_OUTPUT: ProcessorTerminationSpec(
            termination_class=ProcessorTerminationClass.PROVIDER_TRANSPORT_RESET_PRE_OUTPUT,
            owner=ProcessorTerminationOwner.RETRY_SERVICE,
            transition_reason=RuntimeTransitionReason.TRANSPORT_RESET_RETRY,
            error_category=ErrorCategory.NETWORK,
            recoverable=True,
            description="Provider transport reset occurred before user-visible output; retry_service may rebuild/retry.",
        ),
        ProcessorTerminationClass.PROVIDER_TRANSPORT_RESET_POST_OUTPUT: ProcessorTerminationSpec(
            termination_class=ProcessorTerminationClass.PROVIDER_TRANSPORT_RESET_POST_OUTPUT,
            owner=ProcessorTerminationOwner.EXECUTION_PIPELINE,
            transition_reason=RuntimeTransitionReason.STREAM_EMISSION_INVALIDATED,
            error_category=ErrorCategory.NETWORK,
            recoverable=False,
            current_runtime=False,
            description="Provider transport reset occurred after visible output; blind retry is forbidden without stream invalidation/tombstone owner.",
        ),
        ProcessorTerminationClass.PROMPT_OVERFLOW_COMPACTION_RETRY: ProcessorTerminationSpec(
            termination_class=ProcessorTerminationClass.PROMPT_OVERFLOW_COMPACTION_RETRY,
            owner=ProcessorTerminationOwner.EXECUTION_PIPELINE,
            transition_reason=RuntimeTransitionReason.PROVIDER_PROMPT_OVERFLOW_COMPACTION_RETRY,
            error_category=ErrorCategory.PROVIDER,
            recoverable=True,
            description="Provider prompt overflow recovered by summary-compaction retry path.",
        ),

        ProcessorTerminationClass.COMPACTION_SUMMARY_FAILED: ProcessorTerminationSpec(
            termination_class=ProcessorTerminationClass.COMPACTION_SUMMARY_FAILED,
            owner=ProcessorTerminationOwner.EXECUTION_PIPELINE,
            transition_reason=RuntimeTransitionReason.COMPACTION_SUMMARY_FAILED,
            error_category=ErrorCategory.PROVIDER,
            recoverable=False,
            description="Bounded compaction-summary generation exhausted before the main provider call; blind main-prompt replay is forbidden.",
        ),
        ProcessorTerminationClass.COMPACTION_ADOPTION_FAILED: ProcessorTerminationSpec(
            termination_class=ProcessorTerminationClass.COMPACTION_ADOPTION_FAILED,
            owner=ProcessorTerminationOwner.EXECUTION_PIPELINE,
            transition_reason=RuntimeTransitionReason.COMPACTION_ADOPTION_FAILED,
            error_category=ErrorCategory.DATABASE,
            recoverable=False,
            description="A generated compaction summary could not be durably adopted after bounded adoption-only retry; source replay and summary regeneration are forbidden.",
        ),
        ProcessorTerminationClass.TRIM_RETRY: ProcessorTerminationSpec(
            termination_class=ProcessorTerminationClass.TRIM_RETRY,
            owner=ProcessorTerminationOwner.EXECUTION_PIPELINE,
            transition_reason=RuntimeTransitionReason.PROVIDER_PROMPT_OVERFLOW_TRIM_RETRY,
            error_category=ErrorCategory.PROVIDER,
            recoverable=True,
            description="Provider prompt overflow recovered by trim retry path.",
        ),
        ProcessorTerminationClass.USER_INTERRUPT: ProcessorTerminationSpec(
            termination_class=ProcessorTerminationClass.USER_INTERRUPT,
            owner=ProcessorTerminationOwner.RECURSION_JOURNAL,
            transition_reason=RuntimeTransitionReason.INPUT_INJECTION_REIGNITION,
            error_category=ErrorCategory.CANCELLATION,
            recoverable=True,
            description="User interruption/steering boundary must be ordered through recursion journal facts.",
        ),
        ProcessorTerminationClass.STEERING_REENTRY: ProcessorTerminationSpec(
            termination_class=ProcessorTerminationClass.STEERING_REENTRY,
            owner=ProcessorTerminationOwner.RECURSION_JOURNAL,
            transition_reason=RuntimeTransitionReason.INPUT_INJECTION_REIGNITION,
            error_category=ErrorCategory.CANCELLATION,
            recoverable=True,
            description="Steering re-entry resumes from journal-backed assistant/tool/user ordering.",
        ),
        ProcessorTerminationClass.WORKER_FACT_WAKE: ProcessorTerminationSpec(
            termination_class=ProcessorTerminationClass.WORKER_FACT_WAKE,
            owner=ProcessorTerminationOwner.WORKER_DELEGATION,
            transition_reason=RuntimeTransitionReason.WORKER_FACT_WAKE,
            error_category=ErrorCategory.CONCURRENCY,
            recoverable=True,
            description="Delegated worker fact woke the parent execution/session obligation path.",
        ),
        ProcessorTerminationClass.TRIGGER_WAKE: ProcessorTerminationSpec(
            termination_class=ProcessorTerminationClass.TRIGGER_WAKE,
            owner=ProcessorTerminationOwner.TRIGGER_ADMISSION,
            transition_reason=RuntimeTransitionReason.PENDING_INPUT_WAKE,
            error_category=ErrorCategory.CONCURRENCY,
            recoverable=True,
            description="Trigger admission accepted a wake/ingress boundary for execution routing.",
        ),
        ProcessorTerminationClass.QUEUE_APPEND: ProcessorTerminationSpec(
            termination_class=ProcessorTerminationClass.QUEUE_APPEND,
            owner=ProcessorTerminationOwner.RECURSION_JOURNAL,
            transition_reason=RuntimeTransitionReason.PENDING_INPUT_WAKE,
            error_category=ErrorCategory.CONCURRENCY,
            recoverable=True,
            current_runtime=False,
            description="Future queue append must materialize as ordered runtime/journal input, not an ad-hoc side channel.",
        ),
    }
)


REQUIRED_PROCESSOR_TERMINATION_CLASSES = frozenset(_PROCESSOR_TERMINATION_SPECS.keys())


def get_processor_termination_spec(
    termination_class: ProcessorTerminationClass | str,
) -> ProcessorTerminationSpec:
    """Return the static spec for a termination class, failing closed."""

    normalized = ProcessorTerminationClass(str(getattr(termination_class, "value", termination_class)))
    return _PROCESSOR_TERMINATION_SPECS[normalized]


def build_processor_termination_payload(
    termination_class: ProcessorTerminationClass | str,
    *,
    details: Mapping[str, Any] | None = None,
    transition_reason: RuntimeTransitionReason | str | None = None,
) -> dict[str, Any]:
    """Build the typed diagnostic payload shared by trace/stage/log emitters."""

    spec = get_processor_termination_spec(termination_class)
    reason = runtime_transition_reason_value(transition_reason) or spec.transition_reason.value
    payload: dict[str, Any] = {
        "termination_class": spec.termination_class.value,
        "termination_owner": spec.owner.value,
        "transition_reason": reason,
        "error_category": spec.error_category.value,
        "recoverable": spec.recoverable,
        "current_runtime": spec.current_runtime,
    }
    if details:
        payload["details"] = dict(details)
    return payload


__all__ = [
    "ProcessorTerminationClass",
    "ProcessorTerminationOwner",
    "ProcessorTerminationSpec",
    "REQUIRED_PROCESSOR_TERMINATION_CLASSES",
    "build_processor_termination_payload",
    "get_processor_termination_spec",
]
