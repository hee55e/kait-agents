"""Shared public/runtime execution-limit contracts."""

from __future__ import annotations

from typing import Any


TOOL_RECURSION_CONFIG_MAX_ITERATIONS = 10_000
TOOL_RECURSION_UNLIMITED_SENTINEL_ITERATIONS = 10_000


def clamp_configured_tool_iteration_limit(value: Any) -> Any:
    """Clamp legacy public config rows while preserving the stored zero sentinel.

    This is a schema/storage compatibility bound, not the runtime owner for a
    processor's positive ``max_iterations`` value. Runtime must not silently
    reduce a configured value such as 500 to a smaller hidden constant.
    """
    if value is None:
        return value
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return value
    if parsed > TOOL_RECURSION_CONFIG_MAX_ITERATIONS:
        return TOOL_RECURSION_CONFIG_MAX_ITERATIONS
    return parsed


def resolve_effective_tool_iteration_limit(value: Any) -> int:
    """Resolve the loop budget without clamping positive processor settings.

    ``0`` retains the historical unlimited sentinel behavior. Positive values
    are authoritative and pass through unchanged; public user config validation
    owns its separate 10,000 maximum.
    """
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = 0
    if parsed <= 0:
        return TOOL_RECURSION_UNLIMITED_SENTINEL_ITERATIONS
    return parsed
