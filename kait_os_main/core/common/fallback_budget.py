"""Fallback/legacy path-usage budget contracts.

Fallbacks are allowed as compatibility or repair surfaces only when explicitly
budgeted.  This module does not record usage itself; it evaluates snapshots from
``path_usage_observability`` so tests and diagnostics can prove normal paths do
not silently consume fallback/legacy branches.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

PathUsageSnapshot = dict[str, dict[str, dict[str, int]]]


@dataclass(frozen=True, slots=True)
class PathUsageBudget:
    target: str
    surface: str
    detail: str
    max_hits: int = 0

    def observed_hits(self, snapshot: PathUsageSnapshot) -> int:
        return int(snapshot.get(self.target, {}).get(self.surface, {}).get(self.detail, 0) or 0)


@dataclass(frozen=True, slots=True)
class PathUsageBudgetViolation:
    budget: PathUsageBudget
    observed_hits: int

    def describe(self) -> str:
        return (
            f"{self.budget.target}:{self.budget.surface}:{self.budget.detail} "
            f"observed={self.observed_hits} max={self.budget.max_hits}"
        )


NORMAL_PATH_ZERO_FALLBACK_BUDGETS: tuple[PathUsageBudget, ...] = (
    PathUsageBudget(
        target="interrupted_repair_path_usage",
        surface="interrupted_ops.try_complete_existing_interrupted_turn",
        detail="nearest_previous_user_fallback",
        max_hits=0,
    ),
    PathUsageBudget(
        target="dispatcher_probe",
        surface="tool_executor.dispatcher",
        detail="fallback_triggered",
        max_hits=0,
    ),
    PathUsageBudget(
        target="execution_lock_policy",
        surface="tool_execution_lock",
        detail="fallback_serial_guard",
        max_hits=0,
    ),
    PathUsageBudget(
        target="graph_legacy_migration",
        surface="GraphLoader._migrate_legacy_script_processor_nodes",
        detail="legacy_script_processor_auto_migrated",
        max_hits=0,
    ),
    PathUsageBudget(
        target="tool_logs_compat_usage",
        surface="terminal_processors.merge_tool_log_results_into_segments",
        detail="compat_backfill",
        max_hits=0,
    ),
    PathUsageBudget(
        target="session_history_model_context_fallback",
        surface="chat_history_filter._load_durable_history",
        detail="legacy_full_history_facade_fallback",
        max_hits=0,
    ),
    PathUsageBudget(
        target="session_history_model_context_fallback",
        surface="chat_history_filter._load_durable_history",
        detail="legacy_full_history_read_model_fallback",
        max_hits=0,
    ),
    PathUsageBudget(
        target="session_history_model_context_fallback",
        surface="session_history_read_model.load_model_context_history_window",
        detail="fallback_full_history_optimized_window_failure",
        max_hits=0,
    ),
)


def collect_path_usage_budget_violations(
    snapshot: PathUsageSnapshot,
    budgets: tuple[PathUsageBudget, ...] = NORMAL_PATH_ZERO_FALLBACK_BUDGETS,
) -> list[PathUsageBudgetViolation]:
    violations: list[PathUsageBudgetViolation] = []
    for budget in budgets:
        observed = budget.observed_hits(snapshot)
        if observed > budget.max_hits:
            violations.append(PathUsageBudgetViolation(budget=budget, observed_hits=observed))
    return violations


def assert_path_usage_budgets(
    snapshot: PathUsageSnapshot,
    budgets: tuple[PathUsageBudget, ...] = NORMAL_PATH_ZERO_FALLBACK_BUDGETS,
) -> None:
    violations = collect_path_usage_budget_violations(snapshot, budgets)
    if violations:
        details = "; ".join(violation.describe() for violation in violations)
        raise AssertionError(f"Fallback/legacy path usage budget exceeded: {details}")


def path_usage_budget_snapshot_payload(
    snapshot: PathUsageSnapshot,
    budgets: tuple[PathUsageBudget, ...] = NORMAL_PATH_ZERO_FALLBACK_BUDGETS,
) -> dict[str, Any]:
    return {
        "budgets": [
            {
                "target": budget.target,
                "surface": budget.surface,
                "detail": budget.detail,
                "max_hits": budget.max_hits,
                "observed_hits": budget.observed_hits(snapshot),
            }
            for budget in budgets
        ],
        "violations": [violation.describe() for violation in collect_path_usage_budget_violations(snapshot, budgets)],
    }
