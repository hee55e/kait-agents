from __future__ import annotations

from typing import Any, NotRequired, TypedDict


class ExpressionResolverContext(TypedDict, total=False):
    """Context passed to expression resolver."""

    current_input: Any  # Output from previous node
    user_input: Any  # Original user input
    step: int  # Current execution step
    nodes: dict[str, Any]  # Map of node_id -> output
    run_cache: NotRequired[dict[str, Any]]  # Execution cache


__all__ = [
    "ExpressionResolverContext",
]

