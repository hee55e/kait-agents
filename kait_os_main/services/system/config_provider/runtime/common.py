"""Shared helpers for runtime system config providers.

This module is intentionally scoped to config_provider.runtime so repeated
runtime-provider normalization stays single-owned without creating a generic
utils bucket or changing public facade surface.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from kait_os_main.core.common.env_flags import coerce_bool_value

from ..core import parse_json_value


def merge_tool_execution_context(context: dict[str, Any] | None) -> dict[str, Any]:
    """Fill missing request scope from the current tool execution context."""
    merged: dict[str, Any] = dict(context or {})
    has_explicit_scope = bool(
        isinstance(context, dict)
        and (
            context.get("db") is not None
            or context.get("user_id") is not None
        )
    )
    try:
        from kait_os_main.tools.tool_context import get_tool_execution_context

        tool_context = get_tool_execution_context() or {}
    except Exception:
        tool_context = {}

    if not isinstance(tool_context, dict) or not tool_context:
        return merged

    if not merged.get("db") and tool_context.get("db") is not None:
        merged["db"] = tool_context.get("db")
    if not merged.get("user_id") and tool_context.get("user_id") is not None:
        merged["user_id"] = tool_context.get("user_id")
    if (
        "_user_env_cache" not in merged
        and not has_explicit_scope
        and isinstance(tool_context.get("_user_env_cache"), dict)
    ):
        merged["_user_env_cache"] = dict(tool_context["_user_env_cache"])
    return merged


class RuntimePolicyConfigError(ValueError):
    """A present runtime policy is not a valid object; never substitute defaults."""

    def __init__(self) -> None:
        super().__init__("runtime policy config must be a valid JSON object")


def as_mapping(value: Any) -> dict[str, Any]:
    """Parse absent policy or an object; reject present-invalid policy without its payload."""
    if value is None:
        return {}
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return {}
        try:
            value = parse_json_value(raw)
        except ValueError:
            raise RuntimePolicyConfigError() from None
    if not isinstance(value, dict):
        raise RuntimePolicyConfigError()
    return value


def coerce_int(value: Any, *, default: int, minimum: int, maximum: int) -> int:
    """Coerce an int and clamp it to the supplied inclusive bounds."""
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    return max(minimum, min(parsed, maximum))


def coerce_optional_bool(value: Any) -> bool | None:
    """Return None for absent values, otherwise use the shared bool coercion."""
    if value in (None, ""):
        return None
    return coerce_bool_value(value, default=False)


def coerce_str_list(value: Any, *, split_strings: bool = False) -> list[str]:
    """Normalize a list of non-empty unique strings.

    split_strings preserves provider-specific legacy behavior: AI network treats
    a string as one item, while AI/tool manager providers historically accepted
    comma/newline-delimited strings.
    """
    if isinstance(value, str):
        if split_strings:
            raw_items = [
                item
                for item in value.replace("\r", "\n").replace(",", "\n").split("\n")
            ]
        else:
            raw_items = [value]
    elif isinstance(value, list):
        raw_items = value
    else:
        return []
    normalized: list[str] = []
    for item in raw_items:
        if not isinstance(item, str):
            continue
        text = item.strip()
        if not text or text in normalized:
            continue
        normalized.append(text)
    return normalized


def coerce_delimited_str_list(value: Any) -> list[str]:
    """Normalize comma/newline-delimited strings or list values."""
    return coerce_str_list(value, split_strings=True)


def coerce_enum_value(value: Any, *, allowed: Iterable[str], default: str | None) -> str | None:
    """Normalize a single enum value against an allowed set."""
    if value in (None, ""):
        return default
    text = str(value).strip().lower()
    return text if text in set(allowed) else default


def coerce_enum_list(
    value: Any,
    *,
    allowed: Iterable[str],
    default: list[str],
    lower: bool = True,
    split_strings: bool = False,
) -> list[str]:
    """Normalize an enum list while preserving caller-specific string splitting."""
    allowed_set = set(allowed)
    raw_items = coerce_str_list(value, split_strings=split_strings)
    if value is None:
        raw_items = list(default)
    normalized: list[str] = []
    for item in raw_items:
        text = item.strip().lower() if lower else item.strip()
        if text not in allowed_set or text in normalized:
            continue
        normalized.append(text)
    return normalized


def coerce_delimited_enum_list(
    value: Any,
    *,
    allowed: Iterable[str],
    default: list[str],
    lower: bool = True,
) -> list[str]:
    """Normalize enum list values with comma/newline string splitting enabled."""
    return coerce_enum_list(
        value,
        allowed=allowed,
        default=default,
        lower=lower,
        split_strings=True,
    )
