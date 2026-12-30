"""Shared category-prefix policy helpers for native connector config enforcement.

This module owns only pure prefix matching semantics. It does not own the
connector-specific authorities of AI_NETWORK_CONFIG, AI_MANAGER_CONFIG, or
TOOL_MANAGER_CONFIG.
"""

from __future__ import annotations

from typing import Any


def _normalize_category_text(value: Any, *, normalize_separators: bool) -> str:
    text = str(value or "").strip()
    if normalize_separators:
        return text.replace("/", ".")
    return text


def category_allowed_by_prefixes(
    category: Any,
    prefixes: list[str],
    *,
    normalize_separators: bool = False,
) -> bool:
    """Return whether a category is allowed by exact/prefix match.

    `normalize_separators` is explicit so connector-specific policy surfaces can
    preserve their current contracts while sharing the core matching algorithm.
    """
    normalized_prefixes = [
        _normalize_category_text(prefix, normalize_separators=normalize_separators)
        for prefix in prefixes
        if str(prefix).strip()
    ]
    if not normalized_prefixes:
        return True

    normalized_category = _normalize_category_text(
        category,
        normalize_separators=normalize_separators,
    )
    if not normalized_category:
        return False

    return any(
        normalized_category == prefix or normalized_category.startswith(f"{prefix}.")
        for prefix in normalized_prefixes
    )
