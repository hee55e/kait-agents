"""Execution terminalization responsibility package.

The package exports narrow owner modules while ``execution_runner`` keeps the
legacy/public facade functions and monkeypatch locations.
"""

from .completion import (
    AcceptedStopTerminalization,
    CompletionTerminalizationDependencies,
    terminalize_execution_completion,
)
from .managed_restart import commit_managed_restart_execution_terminal_receipt
from .status import StatusTerminalizationDependencies, terminalize_status_update
from .interruption import (
    PipelineInterruptionDependencies,
    dispatch_delegation_queue_after_terminal_if_needed,
    drain_session_continuations_after_terminal_best_effort,
    settle_delegation_after_direct_cancel,
    settle_evidence_cohort_synthesis_terminal_in_transaction,
    terminalize_pipeline_interruption,
)

__all__ = [
    "AcceptedStopTerminalization",
    "CompletionTerminalizationDependencies",
    "PipelineInterruptionDependencies",
    "StatusTerminalizationDependencies",
    "commit_managed_restart_execution_terminal_receipt",
    "terminalize_execution_completion",
    "terminalize_status_update",
    "dispatch_delegation_queue_after_terminal_if_needed",
    "drain_session_continuations_after_terminal_best_effort",
    "settle_delegation_after_direct_cancel",
    "settle_evidence_cohort_synthesis_terminal_in_transaction",
    "terminalize_pipeline_interruption",
]
