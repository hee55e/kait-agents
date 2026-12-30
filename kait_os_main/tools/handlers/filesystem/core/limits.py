"""Filesystem output/time/size guardrails (SSOT)."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import Any

from .params import coerce_int

DEFAULT_LIMITS: dict[str, int] = {
    "max_nodes": 2000,
    "max_total_bytes": 2 * 1024 * 1024,
    "time_budget_ms": 4000,
    "max_results": 200,
}

DEFAULT_LIMIT_PROFILE = "balanced"
LIMIT_PROFILE_MULTIPLIERS: dict[str, dict[str, float]] = {
    "quick": {
        "max_nodes": 0.5,
        "max_total_bytes": 0.5,
        "time_budget_ms": 0.6,
        "max_results": 0.5,
    },
    "balanced": {
        "max_nodes": 1.0,
        "max_total_bytes": 1.0,
        "time_budget_ms": 1.0,
        "max_results": 1.0,
    },
    "deep": {
        "max_nodes": 2.0,
        "max_total_bytes": 2.0,
        "time_budget_ms": 2.0,
        "max_results": 2.0,
    },
}
LIMIT_PROFILE_ALIASES: dict[str, str] = {
    "fast": "quick",
    "default": "balanced",
    "full": "deep",
    "large": "deep",
    "enterprise": "deep",
}
LIMIT_PROFILE_ENV = "KAIT_FS_LIMIT_PROFILE"

TOOL_LIMIT_OVERRIDES: dict[str, dict[str, int]] = {
    "read_file": {
        "max_nodes": 4000,
        "max_total_bytes": 3 * 1024 * 1024,
        "time_budget_ms": 3000,
        "max_results": 4000,
    },
    "read_multiple_files": {
        "max_nodes": 6000,
        "max_total_bytes": 4 * 1024 * 1024,
        "time_budget_ms": 4500,
        "max_results": 30,
    },
    "directory_tree": {
        "max_nodes": 3000,
        "max_total_bytes": 16 * 1024 * 1024,
        "time_budget_ms": 3500,
        "max_results": 3000,
    },
    "search_files": {
        "max_nodes": 8000,
        "max_total_bytes": 6 * 1024 * 1024,
        "time_budget_ms": 10000,
        "max_results": 300,
    },
    "grep": {
        "max_nodes": 8000,
        "max_total_bytes": 6 * 1024 * 1024,
        "time_budget_ms": 10000,
        "max_results": 300,
    },
}


@dataclass(slots=True)
class LimitGuard:
    """Tracks and enforces common filesystem limits."""

    max_nodes: int
    max_total_bytes: int
    time_budget_ms: int
    max_results: int
    started_at: float = field(default_factory=time.perf_counter)
    used_nodes: int = 0
    used_total_bytes: int = 0
    used_results: int = 0
    profile: str = DEFAULT_LIMIT_PROFILE
    truncated: bool = False
    warnings: list[str] = field(default_factory=list)

    def _warn_once(self, warning: str) -> None:
        if warning not in self.warnings:
            self.warnings.append(warning)

    def add_warning(self, warning: str) -> None:
        if warning:
            self._warn_once(str(warning))

    def mark_truncated(self, warning: str) -> None:
        self.truncated = True
        self._warn_once(warning)

    def elapsed_ms(self) -> int:
        return max(0, int((time.perf_counter() - self.started_at) * 1000))

    def can_continue(self) -> bool:
        if self.time_budget_ms > 0 and self.elapsed_ms() >= self.time_budget_ms:
            self.mark_truncated(
                f"time_budget_ms exceeded ({self.time_budget_ms}ms). Partial result returned.",
            )
            return False
        return True

    def try_consume(
        self,
        *,
        add_nodes: int = 0,
        add_bytes: int = 0,
        add_results: int = 0,
    ) -> bool:
        if not self.can_continue():
            return False

        next_nodes = self.used_nodes + max(0, add_nodes)
        if self.max_nodes > 0 and next_nodes > self.max_nodes:
            self.mark_truncated(
                f"max_nodes exceeded ({self.max_nodes}). Partial result returned.",
            )
            return False

        next_bytes = self.used_total_bytes + max(0, add_bytes)
        if self.max_total_bytes > 0 and next_bytes > self.max_total_bytes:
            self.mark_truncated(
                f"max_total_bytes exceeded ({self.max_total_bytes}). Partial result returned.",
            )
            return False

        next_results = self.used_results + max(0, add_results)
        if self.max_results > 0 and next_results > self.max_results:
            self.mark_truncated(
                f"max_results exceeded ({self.max_results}). Partial result returned.",
            )
            return False

        self.used_nodes = next_nodes
        self.used_total_bytes = next_bytes
        self.used_results = next_results
        return True

    def limits_payload(self) -> dict[str, Any]:
        return {
            "max_nodes": self.max_nodes,
            "max_total_bytes": self.max_total_bytes,
            "time_budget_ms": self.time_budget_ms,
            "max_results": self.max_results,
            "used_nodes": self.used_nodes,
            "used_total_bytes": self.used_total_bytes,
            "used_results": self.used_results,
            "profile": self.profile,
        }


def normalize_limit_profile(raw_profile: Any, *, default: str = DEFAULT_LIMIT_PROFILE) -> str:
    profile = str(raw_profile or default).strip().lower()
    profile = LIMIT_PROFILE_ALIASES.get(profile, profile)
    if profile not in LIMIT_PROFILE_MULTIPLIERS:
        return default
    return profile


def resolve_runtime_limit_profile(*, default: str = DEFAULT_LIMIT_PROFILE) -> str:
    raw_profile = os.getenv(LIMIT_PROFILE_ENV, "")
    return normalize_limit_profile(raw_profile, default=default)


def apply_limit_profile(
    base_limits: dict[str, int],
    *,
    profile: str,
) -> dict[str, int]:
    multipliers = LIMIT_PROFILE_MULTIPLIERS.get(profile, LIMIT_PROFILE_MULTIPLIERS[DEFAULT_LIMIT_PROFILE])
    profiled = dict(base_limits)
    for key in ("max_nodes", "max_total_bytes", "time_budget_ms", "max_results"):
        base_value = int(base_limits.get(key, 0))
        factor = float(multipliers.get(key, 1.0))
        scaled = int(round(base_value * factor))
        profiled[key] = max(1, scaled)
    return profiled


def build_limit_guard(
    params: dict[str, Any] | None,
    *,
    tool_name: str | None = None,
    defaults: dict[str, int] | None = None,
    apply_profile: bool = True,
) -> LimitGuard:
    """Build a guard from common defaults + per-tool overrides + user params."""
    merged = dict(DEFAULT_LIMITS)
    if tool_name and tool_name in TOOL_LIMIT_OVERRIDES:
        merged.update(TOOL_LIMIT_OVERRIDES[tool_name])
    if defaults:
        merged.update(defaults)

    raw = dict(params or {})
    runtime_default_profile = resolve_runtime_limit_profile(default=DEFAULT_LIMIT_PROFILE)
    raw_profile = raw.get("profile", runtime_default_profile)
    profile = normalize_limit_profile(raw_profile, default=runtime_default_profile)
    if apply_profile:
        merged = apply_limit_profile(merged, profile=profile)

    guard = LimitGuard(
        max_nodes=coerce_int(raw.get("max_nodes"), merged["max_nodes"], minimum=1),
        max_total_bytes=coerce_int(raw.get("max_total_bytes"), merged["max_total_bytes"], minimum=1),
        time_budget_ms=coerce_int(raw.get("time_budget_ms"), merged["time_budget_ms"], minimum=1),
        max_results=coerce_int(raw.get("max_results"), merged["max_results"], minimum=1),
        profile=profile,
    )
    if raw_profile not in (None, ""):
        normalized_raw = str(raw_profile).strip().lower()
        if LIMIT_PROFILE_ALIASES.get(normalized_raw, normalized_raw) not in LIMIT_PROFILE_MULTIPLIERS:
            guard.add_warning(f"Unknown profile '{raw_profile}', fallback to '{profile}'.")
    return guard


__all__ = [
    "DEFAULT_LIMITS",
    "DEFAULT_LIMIT_PROFILE",
    "LIMIT_PROFILE_MULTIPLIERS",
    "LIMIT_PROFILE_ALIASES",
    "LIMIT_PROFILE_ENV",
    "TOOL_LIMIT_OVERRIDES",
    "LimitGuard",
    "apply_limit_profile",
    "build_limit_guard",
    "normalize_limit_profile",
    "resolve_runtime_limit_profile",
]
