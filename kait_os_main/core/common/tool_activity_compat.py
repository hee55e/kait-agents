"""Deprecated tool-activity compatibility helpers.

Canonical completed-history/tool activity owners are canonical_turn_transcript,
explicit tool rows, and current-turn cognitive segments.  This module exists only
to quarantine legacy ``tool_logs`` reads used to backfill volatile projections
when the canonical segment is missing a result.
"""

from __future__ import annotations

from types import MappingProxyType
from typing import Any

from kait_os_main.core.common.path_usage_observability import record_path_usage
from kait_os_main.core.common.tool_activity import get_tool_result

_TOOL_LOGS_COMPAT_TARGET = "tool_logs_compat_usage"
_TOOL_LOGS_COMPAT_SURFACE = "terminal_processors.merge_tool_log_results_into_segments"
_TOOL_LOGS_COMPAT_DETAIL = "compat_backfill"
_TOOL_LOGS_COMPAT_RETIREMENT_PLAN: MappingProxyType[str, object] = MappingProxyType(
    {
        "owner": "core.common.tool_activity_compat",
        "canonical_owners": (
            "canonical_turn_transcript",
            "persisted_tool_rows",
            "current_turn_cognitive_segments",
        ),
        "compat_target": _TOOL_LOGS_COMPAT_TARGET,
        "compat_surface": _TOOL_LOGS_COMPAT_SURFACE,
        "compat_detail": _TOOL_LOGS_COMPAT_DETAIL,
        "normal_path_budget": 0,
        "removal_gates": (
            "path_usage_budget_snapshot shows zero compat_backfill hits on normal-path suites",
            "terminal processor tests prove existing tool_call segment result hydration without metadata.tool_logs",
            "history rebuild tests prove no completed tool block is minted from metadata.tool_logs",
        ),
    }
)


def tool_logs_compat_retirement_plan() -> MappingProxyType[str, object]:
    """Return the SSOT retirement plan for quarantined ``tool_logs`` backfill."""
    return _TOOL_LOGS_COMPAT_RETIREMENT_PLAN


def get_tool_logs_compat_backfill_result(tool_log: dict[str, Any] | None) -> Any:
    """Return a legacy tool_logs result and record the quarantined compat hit.

    The caller must use this only as a patch for an existing tool-call segment;
    it must never create a completed tool block or persistence owner.
    """
    if not isinstance(tool_log, dict):
        return None
    result = get_tool_result(tool_log)
    if result in (None, ""):
        return None
    record_path_usage(
        _TOOL_LOGS_COMPAT_TARGET,
        _TOOL_LOGS_COMPAT_SURFACE,
        detail=_TOOL_LOGS_COMPAT_DETAIL,
    )
    return result
