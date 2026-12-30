from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from kait_os_main.core.common.enums import RuntimeTransitionReason, runtime_transition_reason_value
from kait_os_main.core.common.events import EventType
from kait_os_main.core.context.sensor_events import (
    JOURNAL_EVENT_TYPE_METABOLIC_PULSE,
    JOURNAL_EVENT_TYPE_PERCEPTION_UPDATE,
)
from kait_os_main.core.execution.semantic_durable_ledger import (
    JOURNAL_EVENT_TYPE_ACTOR_INPUT_COMMAND,
    JOURNAL_EVENT_TYPE_GOAL_PUBLICATION_HELD,
)


class RuntimeWakeSource(str, Enum):
    """Layer 2 normalized wake source categories."""

    PENDING_INPUT = "pending_input"
    WORKER_FACT = "worker_fact"
    TOOL_RESULT = "tool_result"
    SHELL_BACKGROUND_TASK = "shell_background_task"
    SHELL_OUTPUT_MATCH = "shell_output_match"
    TOOL_BACKGROUND_TASK = "tool_background_task"
    PERCEPTION_UPDATE = "perception_update"
    METABOLIC_PULSE = "metabolic_pulse"
    GOAL_CONTINUE = "goal_continue"
    JOURNAL_FACT = "journal_fact"
    CANCEL_OR_TERMINAL = "cancel_or_terminal"
    UNKNOWN = "unknown"


class RuntimeWakeHandling(str, Enum):
    """Layer 2 runtime wake handling policy."""

    RESUME = "resume"
    PREWARM_ONLY = "prewarm_only"
    COMPACT_ONLY = "compact_only"
    IGNORE = "ignore"
    TERMINATE = "terminate"


TERMINAL_RUNTIME_EVENT_TYPES = frozenset(
    {
        "complete",
        "error",
        "timeout",
        EventType.EXECUTION_COMPLETE.value,
        EventType.EXECUTION_ERROR.value,
        EventType.EXECUTION_TIMEOUT.value,
        EventType.PIPELINE_END.value,
        EventType.PIPELINE_INTERRUPTED.value,
        "pipeline_complete",
    }
)

IGNORED_JOURNAL_EVENT_TYPES = frozenset(
    {
        "assistant_stream_progress",
        "thinking",
        "compaction_fact",
        "execution_status_changed",
        "execution_started",
        "execution_completed",
        "execution_complete",
        "pipeline_status_update",
        "runtime_continuity_checkpoint",
        JOURNAL_EVENT_TYPE_ACTOR_INPUT_COMMAND,

        "parallel_group_start",
        "parallel_branch_terminal",
        "parallel_group_terminal",
        "terminal_projection_committed",
        JOURNAL_EVENT_TYPE_GOAL_PUBLICATION_HELD,
        "canonical_turn_projection_reconciled",
    }
)

TOOL_RESULT_JOURNAL_EVENT_TYPES = frozenset(
    {
        "tool_result",
        "tool_error",
        "native_tool_result",
    }
)

JOURNAL_EVENT_TYPE_GOAL_CONTINUE = "goal_continue"


def normalize_runtime_event_name(event: Any) -> str:
    if not isinstance(event, dict):
        return ""
    return str(event.get("event") or "").strip().lower()


def extract_runtime_event_data(event: Any) -> dict[str, Any]:
    if not isinstance(event, dict):
        return {}
    data = event.get("data")
    return data if isinstance(data, dict) else {}


def normalize_journal_event_seq(value: Any, *, default: int = 0) -> int:
    if isinstance(value, (int, float)):
        return max(default, int(value))
    return default


def event_type_from_journal_signal(signal_data: dict[str, Any]) -> str:
    return str(signal_data.get("event_type") or "").strip().lower()


def is_terminal_runtime_event(event_type: str | None) -> bool:
    if not event_type:
        return False
    return event_type.lower() in TERMINAL_RUNTIME_EVENT_TYPES


@dataclass(frozen=True)
class RuntimeWakeFact:
    """Normalized Layer 2 runtime-control wake fact.

    This is a consumer-side envelope over existing bus/journal signals. It is not
    a separate storage owner and does not imply chat-history projection.
    """

    source_type: RuntimeWakeSource
    handling: RuntimeWakeHandling
    event_name: str = ""
    journal_event_type: str = ""
    journal_seq: int = 0
    payload: dict[str, Any] = field(default_factory=dict)
    source_ref: dict[str, Any] = field(default_factory=dict)
    transition_reason: str = ""

    @property
    def is_journal_fact(self) -> bool:
        return self.event_name == EventType.EXECUTION_JOURNAL_APPEND.value

    @property
    def should_resume(self) -> bool:
        return self.handling == RuntimeWakeHandling.RESUME

    @property
    def should_terminate(self) -> bool:
        return self.handling == RuntimeWakeHandling.TERMINATE


def _classify_journal_source(event_type: str) -> RuntimeWakeSource:
    if event_type == "worker_fact":
        return RuntimeWakeSource.WORKER_FACT
    if event_type == "shell_background_task":
        return RuntimeWakeSource.SHELL_BACKGROUND_TASK
    if event_type == "shell_output_match":
        return RuntimeWakeSource.SHELL_OUTPUT_MATCH
    if event_type == "tool_background_task":
        return RuntimeWakeSource.TOOL_BACKGROUND_TASK
    if event_type in TOOL_RESULT_JOURNAL_EVENT_TYPES:
        return RuntimeWakeSource.TOOL_RESULT
    if event_type == JOURNAL_EVENT_TYPE_PERCEPTION_UPDATE:
        return RuntimeWakeSource.PERCEPTION_UPDATE
    if event_type == JOURNAL_EVENT_TYPE_METABOLIC_PULSE:
        return RuntimeWakeSource.METABOLIC_PULSE
    if event_type == JOURNAL_EVENT_TYPE_GOAL_CONTINUE:
        return RuntimeWakeSource.GOAL_CONTINUE
    if event_type:
        return RuntimeWakeSource.JOURNAL_FACT
    return RuntimeWakeSource.UNKNOWN


def _worker_fact_cohort_suppresses_parent_resume(payload: dict[str, Any]) -> bool:
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    if not isinstance(data, dict):
        return False
    cohort = data.get("evidence_cohort")
    return isinstance(cohort, dict) and bool(str(cohort.get("cohort_id") or "").strip())


def _worker_fact_caller_cancel_suppresses_parent_resume(payload: dict[str, Any]) -> bool:
    """The parent stopped this worker itself (ai_network cancel): record, never re-ignite."""

    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    if not isinstance(data, dict):
        return False
    caller_cancel = data.get("caller_cancel")
    return isinstance(caller_cancel, dict) and caller_cancel.get("acknowledged") is True


def _classify_journal_handling(
    event_type: str,
    *,
    had_dirty_filters: bool = False,
    payload: dict[str, Any] | None = None,
) -> RuntimeWakeHandling:
    if event_type in IGNORED_JOURNAL_EVENT_TYPES:
        return RuntimeWakeHandling.IGNORE
    if event_type == "worker_fact" and _worker_fact_cohort_suppresses_parent_resume(payload or {}):
        return RuntimeWakeHandling.IGNORE
    if event_type == "worker_fact" and _worker_fact_caller_cancel_suppresses_parent_resume(payload or {}):
        return RuntimeWakeHandling.IGNORE
    if event_type == JOURNAL_EVENT_TYPE_PERCEPTION_UPDATE:
        return RuntimeWakeHandling.PREWARM_ONLY
    if event_type == JOURNAL_EVENT_TYPE_METABOLIC_PULSE:
        return RuntimeWakeHandling.RESUME if had_dirty_filters else RuntimeWakeHandling.PREWARM_ONLY
    if event_type == JOURNAL_EVENT_TYPE_GOAL_CONTINUE:
        return RuntimeWakeHandling.RESUME
    if event_type:
        return RuntimeWakeHandling.RESUME
    return RuntimeWakeHandling.IGNORE


def _transition_reason_from_journal_signal(
    *,
    event_type: str,
    handling: RuntimeWakeHandling,
    source_type: RuntimeWakeSource,
    signal_data: dict[str, Any],
) -> str:
    explicit = runtime_transition_reason_value(signal_data.get("transition_reason"))
    if explicit:
        return explicit
    if handling == RuntimeWakeHandling.IGNORE:
        return RuntimeTransitionReason.JOURNAL_FACT_IGNORED.value
    if source_type == RuntimeWakeSource.WORKER_FACT:
        return RuntimeTransitionReason.WORKER_FACT_WAKE.value
    if source_type in {
        RuntimeWakeSource.TOOL_RESULT,
        RuntimeWakeSource.SHELL_BACKGROUND_TASK,
        RuntimeWakeSource.SHELL_OUTPUT_MATCH,
        RuntimeWakeSource.TOOL_BACKGROUND_TASK,
    }:
        return RuntimeTransitionReason.TOOL_RESULT_WAKE.value
    if source_type == RuntimeWakeSource.PERCEPTION_UPDATE:
        return RuntimeTransitionReason.PERCEPTION_UPDATE_PREWARM.value
    if source_type == RuntimeWakeSource.METABOLIC_PULSE:
        return (
            RuntimeTransitionReason.METABOLIC_PULSE_RESUME.value
            if handling == RuntimeWakeHandling.RESUME
            else RuntimeTransitionReason.METABOLIC_PULSE_PREWARM.value
        )
    if source_type == RuntimeWakeSource.GOAL_CONTINUE:
        return RuntimeTransitionReason.GOAL_CONTINUE_WAKE.value
    if event_type:
        return RuntimeTransitionReason.JOURNAL_FACT_WAKE.value
    return RuntimeTransitionReason.JOURNAL_FACT_IGNORED.value


def normalize_runtime_wake_event(
    event: Any,
    *,
    had_dirty_filters: bool = False,
) -> RuntimeWakeFact:
    """Normalize a raw runtime bus event into the Layer 2 wake envelope."""

    event_name = normalize_runtime_event_name(event)
    data = extract_runtime_event_data(event)

    if event_name == EventType.EXECUTION_PENDING_INPUT_APPENDED.value:
        return RuntimeWakeFact(
            source_type=RuntimeWakeSource.PENDING_INPUT,
            handling=RuntimeWakeHandling.RESUME,
            event_name=event_name,
            payload=data,
            source_ref={
                "pending_count": data.get("pending_count"),
                "source": data.get("source"),
            },
            transition_reason=(
                runtime_transition_reason_value(data.get("transition_reason"))
                or RuntimeTransitionReason.PENDING_INPUT_WAKE.value
            ),
        )

    if event_name == EventType.EXECUTION_JOURNAL_APPEND.value:
        event_type = event_type_from_journal_signal(data)
        seq = normalize_journal_event_seq(data.get("seq"), default=0)
        payload = data.get("payload") if isinstance(data.get("payload"), dict) else {}
        source_type = _classify_journal_source(event_type)
        handling = _classify_journal_handling(
            event_type,
            had_dirty_filters=had_dirty_filters,
            payload=payload,
        )
        return RuntimeWakeFact(
            source_type=source_type,
            handling=handling,
            event_name=event_name,
            journal_event_type=event_type,
            journal_seq=seq,
            payload=payload,
            source_ref={
                "journal_id": data.get("journal_id"),
                "seq": seq,
                "event_type": event_type,
                "source": data.get("source"),
                "projected_message_id": data.get("projected_message_id"),
            },
            transition_reason=_transition_reason_from_journal_signal(
                event_type=event_type,
                handling=handling,
                source_type=source_type,
                signal_data=data,
            ),
        )

    if event_name == "cancel_requested" or is_terminal_runtime_event(event_name):
        return RuntimeWakeFact(
            source_type=RuntimeWakeSource.CANCEL_OR_TERMINAL,
            handling=RuntimeWakeHandling.TERMINATE,
            event_name=event_name,
            payload=data,
            source_ref={"event_name": event_name},
            transition_reason=(
                runtime_transition_reason_value(data.get("transition_reason"))
                or RuntimeTransitionReason.CANCEL_OR_TERMINAL_WAKE.value
            ),
        )

    return RuntimeWakeFact(
        source_type=RuntimeWakeSource.UNKNOWN,
        handling=RuntimeWakeHandling.IGNORE,
        event_name=event_name,
        payload=data,
        transition_reason=(
            runtime_transition_reason_value(data.get("transition_reason"))
            or RuntimeTransitionReason.UNKNOWN_WAKE_IGNORED.value
        ),
    )


def is_stale_journal_wake(fact: RuntimeWakeFact, *, baseline_journal_seq: int) -> bool:
    return fact.is_journal_fact and fact.journal_seq <= int(baseline_journal_seq)


def is_stale_pending_input_wake(
    *,
    pending_revision: int,
    baseline_pending_revision: int,
    has_pending_input: bool,
) -> bool:
    return int(pending_revision) <= int(baseline_pending_revision) or not has_pending_input


__all__ = [
    "IGNORED_JOURNAL_EVENT_TYPES",
    "JOURNAL_EVENT_TYPE_GOAL_CONTINUE",
    "RuntimeWakeFact",
    "RuntimeWakeHandling",
    "RuntimeWakeSource",
    "TERMINAL_RUNTIME_EVENT_TYPES",
    "TOOL_RESULT_JOURNAL_EVENT_TYPES",
    "event_type_from_journal_signal",
    "extract_runtime_event_data",
    "is_stale_journal_wake",
    "is_stale_pending_input_wake",
    "is_terminal_runtime_event",
    "normalize_journal_event_seq",
    "normalize_runtime_event_name",
    "normalize_runtime_wake_event",
]
