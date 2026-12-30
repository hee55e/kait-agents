from __future__ import annotations

from collections.abc import Mapping
from typing import Any

_ALIAS_CONTEXT_KEYS = ("_env_key_alias_overrides", "env_key_alias_overrides")
_MAX_ALIAS_HOPS = 8


def _normalize_env_key(value: Any) -> str | None:
    text = str(value or "").strip()
    return text or None


def normalize_env_key_alias_overrides(value: Any) -> dict[str, str]:
    """Normalize runtime env-key alias references without resolving secret values.

    The mapping is intentionally key->key only. It lets a runtime composition say
    "when dependency code asks for DEFAULT_KEY, resolve USER_SELECTED_KEY instead"
    while keeping the secret value in the existing encrypted user-env/system-env
    owners.
    """

    if not isinstance(value, Mapping):
        return {}
    normalized: dict[str, str] = {}
    for raw_key, raw_alias in value.items():
        key = _normalize_env_key(raw_key)
        alias = _normalize_env_key(raw_alias)
        if not key or not alias:
            continue
        normalized[key] = alias
    return normalized


def get_env_key_alias_overrides(context: Mapping[str, Any] | None = None) -> dict[str, str]:
    if context is None:
        try:
            from kait_os_main.tools.tool_context import get_tool_execution_context

            context = get_tool_execution_context() or {}
        except Exception:
            context = {}
    if not isinstance(context, Mapping):
        return {}

    merged: dict[str, str] = {}
    for key in _ALIAS_CONTEXT_KEYS:
        merged.update(normalize_env_key_alias_overrides(context.get(key)))
    return merged


def resolve_env_key_alias(key: str, context: Mapping[str, Any] | None = None) -> tuple[str, bool]:
    requested = _normalize_env_key(key) or ""
    if not requested:
        return "", False
    aliases = get_env_key_alias_overrides(context)
    if not aliases:
        return requested, False

    current = requested
    seen = {current}
    for _ in range(_MAX_ALIAS_HOPS):
        next_key = _normalize_env_key(aliases.get(current))
        if not next_key or next_key == current or next_key in seen:
            break
        current = next_key
        seen.add(current)
    return current, current != requested


def is_prefetched_user_env_loaded(
    context: Mapping[str, Any] | None = None,
) -> bool:
    """Return whether the request-scoped UserEnv snapshot is authoritative."""

    if context is None:
        try:
            from kait_os_main.tools.tool_context import get_tool_execution_context

            context = get_tool_execution_context() or {}
        except Exception:
            context = {}
    return bool(
        isinstance(context, Mapping)
        and context.get("_user_env_cache_loaded")
        and isinstance(context.get("_user_env_cache"), Mapping)
    )


def get_prefetched_user_env_value(
    key: str,
    context: Mapping[str, Any] | None = None,
) -> str | None:
    """Read one value from the request-scoped UserEnv snapshot.

    Tool execution deliberately attenuates live DB capability at many handler
    boundaries. The preflight snapshot is therefore the portable credential
    owner after that boundary, and runtime env-key aliases must still apply.
    """

    if context is None:
        try:
            from kait_os_main.tools.tool_context import get_tool_execution_context

            context = get_tool_execution_context() or {}
        except Exception:
            context = {}
    if not isinstance(context, Mapping):
        return None

    cache = context.get("_user_env_cache")
    if not isinstance(cache, Mapping):
        return None
    resolved_key, _ = resolve_env_key_alias(key, context)
    value = cache.get(resolved_key)
    if value in (None, ""):
        return None
    return str(value)


def apply_env_key_alias_overrides(
    env_values: Mapping[str, Any] | None,
    context: Mapping[str, Any] | None = None,
) -> dict[str, str]:
    """Project alias values onto default keys for env-template/preflight code.

    If DEFAULT_KEY is aliased to USER_KEY, DEFAULT_KEY must resolve only through
    USER_KEY for the scoped call. Therefore a missing USER_KEY removes any
    pre-existing DEFAULT_KEY value from the returned overlay.
    """

    result: dict[str, str] = {}
    if isinstance(env_values, Mapping):
        for raw_key, raw_value in env_values.items():
            key = _normalize_env_key(raw_key)
            if not key or raw_value in (None, ""):
                continue
            result[key] = str(raw_value)

    aliases = get_env_key_alias_overrides(context)
    for default_key, alias_key in aliases.items():
        if not default_key or not alias_key or default_key == alias_key:
            continue
        alias_value = result.get(alias_key)
        if alias_value not in (None, ""):
            result[default_key] = str(alias_value)
        else:
            result.pop(default_key, None)
    return result


__all__ = [
    "apply_env_key_alias_overrides",
    "get_env_key_alias_overrides",
    "get_prefetched_user_env_value",
    "is_prefetched_user_env_loaded",
    "normalize_env_key_alias_overrides",
    "resolve_env_key_alias",
]
