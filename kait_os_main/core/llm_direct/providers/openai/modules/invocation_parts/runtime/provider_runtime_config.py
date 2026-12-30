"""Resolution mechanics for provider-scoped runtime knobs (config + env cascade).

SSOT for *how* a provider-scoped runtime budget is looked up — provider-name
canonicalization, nested config sections, and the ``KAIT_LLM_*`` env-name
cascade — so every budget owner reads its knob the same way.

This module deliberately owns no default and no policy. Each budget owner keeps
its own config keys, env suffix, and default, and asks here only for the lookup.
Adding a knob means adding keys at the owner, never re-implementing the cascade.

Precedence is config-then-env, matching ``provider_concurrency``: provider config
is the more specific per-AI surface, env is the deployment-wide setting.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable, Sequence
from typing import Any, TypeVar

T = TypeVar("T")

_ALWAYS_SEARCHED_CONFIG_SECTIONS = ("config",)


def canonicalize_provider_name(raw_value: Any) -> str | None:
    if not isinstance(raw_value, str) or not raw_value.strip():
        return None
    return raw_value.strip().lower().replace("_", "-")


def normalize_provider_name(provider: Any) -> str:
    """Resolve a stable, lowercase provider token for env-name construction."""
    getter = getattr(provider, "get_provider_name", None)
    if callable(getter):
        try:
            value = getter()
        except Exception:
            value = None
        canonical = canonicalize_provider_name(value)
        if canonical:
            return canonical

    override = getattr(provider, "_provider_name_override", None)
    canonical = canonicalize_provider_name(override)
    if canonical:
        return canonical

    return canonicalize_provider_name(type(provider).__name__.replace("Provider", "")) or "unknown"


def provider_config_scopes(
    provider: Any,
    *,
    sections: Sequence[str] = (),
) -> list[dict[str, Any]]:
    """Return provider config dicts to search, outermost first."""
    config = getattr(provider, "config", None)
    scopes: list[dict[str, Any]] = []
    if isinstance(config, dict):
        scopes.append(config)
        for key in (*_ALWAYS_SEARCHED_CONFIG_SECTIONS, *sections):
            nested = config.get(key)
            if isinstance(nested, dict):
                scopes.append(nested)
    return scopes


def provider_env_names(provider: Any, *suffixes: str) -> list[str]:
    """Build the ``KAIT_LLM`` env cascade: provider-scoped first, generic last."""
    provider_token = normalize_provider_name(provider).replace("-", "_").upper()
    names: list[str] = []
    for suffix in suffixes:
        normalized = suffix.strip().strip("_").upper()
        if not normalized:
            continue
        for candidate in (
            f"KAIT_LLM_{provider_token}_{normalized}",
            f"KAIT_LLM_PROVIDER_{normalized}",
        ):
            if candidate not in names:
                names.append(candidate)
    return names


def resolve_provider_setting(
    provider: Any,
    *,
    config_keys: Iterable[str],
    env_suffixes: Iterable[str],
    coerce: Callable[[Any], T | None],
    default: T,
    sections: Sequence[str] = (),
) -> T:
    """Resolve one provider knob: provider config, then env, then the owner default.

    ``coerce`` returning ``None`` means "not a usable value here" and moves on to
    the next source, so a malformed override degrades to the default instead of
    failing the stream.
    """
    keys = tuple(config_keys)
    for scope in provider_config_scopes(provider, sections=sections):
        for key in keys:
            if key not in scope:
                continue
            resolved = coerce(scope.get(key))
            if resolved is not None:
                return resolved

    for name in provider_env_names(provider, *env_suffixes):
        resolved = coerce(os.getenv(name))
        if resolved is not None:
            return resolved

    return default


def coerce_non_negative_int(value: Any) -> int | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        parsed = int(str(value).replace(",", "").replace("_", "").strip())
    except (TypeError, ValueError):
        return None
    return parsed if parsed >= 0 else None


def coerce_positive_float(value: Any) -> float | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        parsed = float(str(value).replace(",", "").replace("_", "").strip())
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


__all__ = [
    "canonicalize_provider_name",
    "coerce_non_negative_int",
    "coerce_positive_float",
    "normalize_provider_name",
    "provider_config_scopes",
    "provider_env_names",
    "resolve_provider_setting",
]
