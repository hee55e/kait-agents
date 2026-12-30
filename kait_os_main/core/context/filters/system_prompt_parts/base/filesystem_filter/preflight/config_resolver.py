from __future__ import annotations

import time
from typing import Any

from ..contracts.constants import DEFAULT_EXCLUDED_DIRS
from kait_os_main.core.common.env_flags import coerce_bool_value

_DEFAULT_CONFIG: dict[str, Any] = {
    "enabled": True,
    "output_level": "compact",
    "hide_empty_fields": True,
    "emit_delta": True,
    "include_health_probe": True,
    "health_probe_timeout_seconds": 0.08,
    "min_budget_for_health_probe_ms": 15,
    "include_recent_files": True,
    "recent_files_prioritize_viewport": True,
    "recent_files_limit": 20,
    "max_scan_depth": 3,
    "max_scan_files_per_root": 300,
    "max_scan_dirs_per_root": 160,
    "max_recent_scan_roots": 1,
    "recent_scan_timeout_seconds": 0.12,
    "recent_files_fallback_scan": False,
    "max_viewport_activity_files": 12,
    "max_viewports": 12,
    "viewport_timeout_seconds": 0.35,
    "include_work_coordination": True,
    "max_coordination_claims": 6,
    "max_coordination_conflicts": 4,
    "max_coordination_focus_files": 6,
    "include_guidelines": False,
    "guidelines_once_per_session": True,
    "include_git_context": True,
    "include_query_search_context": True,
    "query_search_max_results": 6,
    "query_search_max_terms": 2,
    "query_search_timeout_seconds": 1.0,
    "query_search_max_per_term": 3,
    "query_search_rg_fallback": False,
    "git_status_timeout_seconds": 0.35,
    "git_query_related_only": True,
    "git_include_worktree_summary": True,
    "git_worktree_max_entries": 12,
    "git_worktree_include_paths": True,
    "max_total_budget_ms": 180,
    "min_budget_for_git_ms": 20,
    "min_budget_for_dynamic_search_ms": 60,
    "min_budget_for_recent_files_ms": 70,
    "cache_ttl_seconds": 3.0,
    "resolve_tool_manuals": False,
    "max_tool_manual_resolutions": 8,
    "excluded_dirs": list(DEFAULT_EXCLUDED_DIRS),
}


def safe_int(value: Any, *, default: int, min_value: int, max_value: int) -> int:
    try:
        parsed = int(value)
    except Exception:
        parsed = default
    return max(min_value, min(max_value, parsed))


def has_budget(*, started_at: float, max_total_budget_ms: int, min_required_ms: int) -> bool:
    elapsed_ms = int((time.perf_counter() - started_at) * 1000)
    return (max_total_budget_ms - elapsed_ms) >= min_required_ms


def _clamp_float(value: Any, *, default: float, min_value: float, max_value: float) -> float:
    try:
        parsed = float(value)
    except Exception:
        parsed = default
    return max(min_value, min(max_value, parsed))


def _merge_raw_config(processor: Any, config: dict[str, Any] | None) -> dict[str, Any]:
    merged = dict(_DEFAULT_CONFIG)
    if isinstance(config, dict):
        merged.update(config)

    processor_cfg = getattr(processor, "config", {}) if processor is not None else {}
    if isinstance(processor_cfg, dict):
        nested = processor_cfg.get("filesystem_filter")
        if isinstance(nested, dict):
            merged.update(nested)
    return merged


def _normalize_flags_and_limits(merged: dict[str, Any]) -> None:
    int_fields = {
        "recent_files_limit": (0, 200),
        "max_scan_depth": (1, 8),
        "max_scan_files_per_root": (50, 2000),
        "max_scan_dirs_per_root": (10, 5000),
        "max_viewports": (1, 50),
        "max_viewport_activity_files": (0, 100),
        "max_coordination_claims": (0, 50),
        "max_coordination_conflicts": (0, 20),
        "max_coordination_focus_files": (0, 30),
        "query_search_max_results": (0, 50),
        "query_search_max_terms": (1, 8),
        "query_search_max_per_term": (1, 20),
        "max_recent_scan_roots": (1, 5),
        "max_total_budget_ms": (40, 2000),
        "min_budget_for_git_ms": (5, 1000),
        "min_budget_for_dynamic_search_ms": (10, 1200),
        "min_budget_for_recent_files_ms": (10, 1200),
        "max_tool_manual_resolutions": (0, 100),
        "min_budget_for_health_probe_ms": (5, 800),
        "git_worktree_max_entries": (0, 200),
    }
    for field, (min_value, max_value) in int_fields.items():
        default = int(_DEFAULT_CONFIG.get(field, 0))
        merged[field] = safe_int(merged.get(field), default=default, min_value=min_value, max_value=max_value)

    bool_fields = (
        "enabled",
        "include_recent_files",
        "recent_files_prioritize_viewport",
        "include_guidelines",
        "guidelines_once_per_session",
        "hide_empty_fields",
        "emit_delta",
        "include_health_probe",
        "include_work_coordination",
        "include_git_context",
        "include_query_search_context",
        "query_search_rg_fallback",
        "recent_files_fallback_scan",
        "git_query_related_only",
        "git_include_worktree_summary",
        "git_worktree_include_paths",
        "resolve_tool_manuals",
    )
    for field in bool_fields:
        merged[field] = coerce_bool_value(merged.get(field), default=bool(_DEFAULT_CONFIG.get(field, False)))

    raw_output_level = str(merged.get("output_level", _DEFAULT_CONFIG["output_level"])).strip().lower()
    if raw_output_level not in {"compact", "standard", "debug"}:
        raw_output_level = str(_DEFAULT_CONFIG["output_level"])
    merged["output_level"] = raw_output_level


def _normalize_timeout_and_cache(merged: dict[str, Any]) -> None:
    merged["recent_scan_timeout_seconds"] = _clamp_float(
        merged.get("recent_scan_timeout_seconds"),
        default=float(_DEFAULT_CONFIG["recent_scan_timeout_seconds"]),
        min_value=0.03,
        max_value=2.0,
    )
    merged["viewport_timeout_seconds"] = _clamp_float(
        merged.get("viewport_timeout_seconds"),
        default=float(_DEFAULT_CONFIG["viewport_timeout_seconds"]),
        min_value=0.05,
        max_value=2.0,
    )
    merged["query_search_timeout_seconds"] = _clamp_float(
        merged.get("query_search_timeout_seconds"),
        default=float(_DEFAULT_CONFIG["query_search_timeout_seconds"]),
        min_value=0.5,
        max_value=10.0,
    )
    merged["git_status_timeout_seconds"] = _clamp_float(
        merged.get("git_status_timeout_seconds"),
        default=float(_DEFAULT_CONFIG["git_status_timeout_seconds"]),
        min_value=0.1,
        max_value=5.0,
    )
    merged["cache_ttl_seconds"] = _clamp_float(
        merged.get("cache_ttl_seconds"),
        default=float(_DEFAULT_CONFIG["cache_ttl_seconds"]),
        min_value=0.5,
        max_value=30.0,
    )
    merged["health_probe_timeout_seconds"] = _clamp_float(
        merged.get("health_probe_timeout_seconds"),
        default=float(_DEFAULT_CONFIG["health_probe_timeout_seconds"]),
        min_value=0.02,
        max_value=1.0,
    )


def _normalize_excluded_dirs(merged: dict[str, Any]) -> None:
    excluded_dirs = merged.get("excluded_dirs", [])
    if not isinstance(excluded_dirs, list):
        excluded_dirs = list(DEFAULT_EXCLUDED_DIRS)
    merged["excluded_dirs"] = [str(item).strip() for item in excluded_dirs if str(item).strip()]


def resolve_config(processor: Any, config: dict[str, Any] | None) -> dict[str, Any]:
    merged = _merge_raw_config(processor, config)
    _normalize_flags_and_limits(merged)
    _normalize_timeout_and_cache(merged)
    _normalize_excluded_dirs(merged)
    return merged
