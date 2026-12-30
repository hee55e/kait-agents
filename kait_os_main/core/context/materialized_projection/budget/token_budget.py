from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from kait_os_main.core.common.token_usage import estimate_content_tokens
from kait_os_main.core.context.materialized_projection.contracts import ProjectionBudget
from kait_os_main.utils.text_truncation import truncate_text_middle


@dataclass(frozen=True, slots=True)
class BudgetedContent:
    content: Any
    estimated_tokens: int
    truncated: bool
    max_tokens: int | None
    overflow: str

    def metadata(self) -> dict[str, Any]:
        return {
            "estimated_tokens": self.estimated_tokens,
            "max_tokens": self.max_tokens,
            "truncated": self.truncated,
            "overflow": self.overflow,
        }


def _estimate_max_chars_for_budget(budget: ProjectionBudget) -> int | None:
    return budget.max_chars


def apply_projection_budget(content: Any, budget: ProjectionBudget) -> BudgetedContent:
    """Apply deterministic local token-budget projection.

    Non-string payloads are measured but not structurally rewritten in this first
    substrate slice. Filter-specific materializers may later own structured UCF
    trimming, but this generic helper must not invent semantic rewrites.
    """

    estimated_tokens = estimate_content_tokens(content)
    if budget.max_tokens is None or estimated_tokens <= budget.max_tokens:
        return BudgetedContent(
            content=content,
            estimated_tokens=estimated_tokens,
            truncated=False,
            max_tokens=budget.max_tokens,
            overflow=budget.overflow,
        )

    if budget.overflow == "error":
        raise ValueError(
            f"materialized projection exceeds token budget: estimated={estimated_tokens} max={budget.max_tokens}"
        )

    if budget.overflow == "none" or not isinstance(content, str):
        return BudgetedContent(
            content=content,
            estimated_tokens=estimated_tokens,
            truncated=False,
            max_tokens=budget.max_tokens,
            overflow=budget.overflow,
        )

    max_chars = _estimate_max_chars_for_budget(budget)
    if max_chars is None:
        return BudgetedContent(
            content=content,
            estimated_tokens=estimated_tokens,
            truncated=False,
            max_tokens=budget.max_tokens,
            overflow=budget.overflow,
        )

    truncated_content = truncate_text_middle(content, max_chars=max_chars)
    return BudgetedContent(
        content=truncated_content,
        estimated_tokens=estimate_content_tokens(truncated_content),
        truncated=truncated_content != content,
        max_tokens=budget.max_tokens,
        overflow=budget.overflow,
    )


__all__ = ["BudgetedContent", "apply_projection_budget"]
