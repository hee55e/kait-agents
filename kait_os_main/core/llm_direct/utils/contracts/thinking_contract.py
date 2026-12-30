"""SSOT thinking conversion helpers aligned with CLIProxy rules.

Level/Budget mapping:
- none -> 0
- auto -> -1
- minimal -> 512
- low -> 1024
- medium -> 8192
- high -> 24576
- xhigh -> 32768
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

STANDARD_LEVEL_ORDER: tuple[str, ...] = ("minimal", "low", "medium", "high", "xhigh")

LEVEL_TO_BUDGET: dict[str, int] = {
    "none": 0,
    "auto": -1,
    "minimal": 512,
    "low": 1024,
    "medium": 8192,
    "high": 24576,
    "xhigh": 32768,
}

KNOWN_THINKING_EFFORTS: set[str] = set(LEVEL_TO_BUDGET.keys())


def normalize_thinking_effort(effort: Any, default: str = "medium") -> str:
    """Normalize effort token to a supported lower-case keyword."""
    if effort is None:
        return default
    normalized = str(effort).strip().lower()
    if normalized == "max":
        return "xhigh"
    return normalized or default


def level_to_budget(level: str) -> int | None:
    """Convert a thinking level to budget. Returns None for unknown values."""
    return LEVEL_TO_BUDGET.get(str(level).strip().lower())


def budget_to_level(budget: int) -> str | None:
    """Convert budget to the nearest standard level token."""
    if budget < -1:
        return None
    if budget == -1:
        return "auto"
    if budget == 0:
        return "none"
    if budget <= 512:
        return "minimal"
    if budget <= 1024:
        return "low"
    if budget <= 8192:
        return "medium"
    if budget <= 24576:
        return "high"
    return "xhigh"


def clamp_level_to_supported(level: str, supported_levels: Iterable[str]) -> str:
    """Clamp level to nearest supported level (tie -> lower level)."""
    supported = [str(item).strip().lower() for item in supported_levels if str(item).strip()]
    if not supported:
        return normalize_thinking_effort(level, default="medium")

    normalized = normalize_thinking_effort(level, default=supported[0])
    if normalized in supported:
        return normalized

    if normalized in {"none", "auto"}:
        return supported[0]

    order_pos = {token: idx for idx, token in enumerate(STANDARD_LEVEL_ORDER)}
    if normalized not in order_pos:
        return supported[0]

    src_idx = order_pos[normalized]
    best_level = None
    best_dist = len(STANDARD_LEVEL_ORDER) + 1
    best_idx = len(STANDARD_LEVEL_ORDER) + 1
    for candidate in supported:
        cand_idx = order_pos.get(candidate)
        if cand_idx is None:
            continue
        dist = abs(src_idx - cand_idx)
        if dist < best_dist or (dist == best_dist and cand_idx < best_idx):
            best_dist = dist
            best_idx = cand_idx
            best_level = candidate

    return best_level or supported[0]


def resolve_budget_from_effort(
    effort: Any,
    *,
    min_budget: int = 0,
    max_budget: int = 0,
    dynamic_allowed: bool = True,
    zero_allowed: bool = True,
    default_effort: str = "medium",
) -> int:
    """Resolve effort token into a budget with provider constraints."""
    normalized = normalize_thinking_effort(effort, default=default_effort)
    budget = level_to_budget(normalized)
    if budget is None:
        budget = level_to_budget(default_effort)
    if budget is None:
        budget = 8192

    if budget == -1 and not dynamic_allowed:
        if max_budget > 0:
            floor = min_budget if min_budget > 0 else 0
            budget = max((floor + max_budget) // 2, floor)
        else:
            budget = level_to_budget(default_effort) or 8192

    if budget == 0 and not zero_allowed and min_budget > 0:
        budget = min_budget

    if budget > 0 and min_budget > 0 and budget < min_budget:
        budget = min_budget

    if max_budget > 0 and budget > max_budget:
        budget = max_budget

    return budget
