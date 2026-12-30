"""Processor type normalization helpers.

Single source of truth:
- Canonical tool execution processor type is always ``utcp``.
- Removed aliases (``tool``, ``api``) are always rejected.
- Removed persisted processor types (currently ``script``) are rejected only on strict write paths.
"""

from __future__ import annotations

_REMOVED_ALIASES: set[str] = {"tool", "api"}
_REMOVED_PROCESSOR_TYPES: set[str] = {"script"}

# Processor types that delegate the agent loop to an external harness. They own
# their own context, tools and compaction, so KAIT's context builder, perception
# filters and UTCP tool mirroring do not run for them.
HARNESS_PROCESSOR_TYPES: frozenset[str] = frozenset({"claude_harness", "codex_harness"})

# Processor types that consume the current graph value directly and never build
# an LLM context (state evaluators plus external harnesses).
CONTEXT_FREE_PROCESSOR_TYPES: frozenset[str] = HARNESS_PROCESSOR_TYPES | {"system_one"}


REMOVED_PROCESSOR_TYPE_ALIAS_ERROR = "processor_type alias 'tool/api'는 제거되었습니다. 'utcp'를 사용하세요."
REMOVED_SCRIPT_PROCESSOR_TYPE_ERROR = "processor_type 'script'는 제거되었습니다. 그래프의 'script_node'를 사용하세요."


class ProcessorTypeNormalizationError(ValueError):
    """Raised when a processor_type value violates normalization policy."""


def normalize_processor_type(
    value: object | None,
    *,
    fallback: str | None = None,
) -> str:
    """Normalize processor_type into canonical value.

    Args:
        value: raw processor_type value (enum-like/string/unknown)
        fallback: optional fallback when value is empty
    """
    raw = ""
    if value is not None:
        raw_value: object = getattr(value, "value", value)
        raw = str(raw_value).strip().lower()

    if not raw:
        return fallback or ""

    if raw in _REMOVED_ALIASES:
        raise ProcessorTypeNormalizationError(REMOVED_PROCESSOR_TYPE_ALIAS_ERROR)

    return raw


def reject_removed_processor_type(
    value: object | None,
    *,
    fallback: str | None = None,
) -> str:
    """Normalize processor_type and reject removed persisted types on write paths."""
    normalized = normalize_processor_type(value, fallback=fallback)
    if normalized in _REMOVED_PROCESSOR_TYPES:
        raise ProcessorTypeNormalizationError(REMOVED_SCRIPT_PROCESSOR_TYPE_ERROR)
    return normalized


__all__ = [
    "REMOVED_PROCESSOR_TYPE_ALIAS_ERROR",
    "REMOVED_SCRIPT_PROCESSOR_TYPE_ERROR",
    "ProcessorTypeNormalizationError",
    "normalize_processor_type",
    "reject_removed_processor_type",
]
