from __future__ import annotations

import os
from typing import overload


TRUTHY_ENV_VALUES = frozenset({"1", "true", "yes", "y", "on"})
FALSE_ENV_VALUES = frozenset({"0", "false", "no", "n", "off", ""})
TRUTHY_BOOL_VALUES = frozenset({"1", "true", "yes", "y", "on", "t", "enabled"})
FALSE_BOOL_VALUES = frozenset({"0", "false", "no", "n", "off", "f", "disabled", ""})


def is_truthy_env_value(value: str | None, *, default: str = "false") -> bool:
    """Parse environment-style truthy value with explicit defaults.

    Supported values: 1, true, yes, y, on (case-insensitive), ignoring whitespace.
    """
    raw = str(value).strip().lower() if value is not None else str(default).strip().lower()
    return raw in TRUTHY_ENV_VALUES


def is_truthy_env_var(env_var: str, *, default: str = "false") -> bool:
    """Read and parse an env var through a shared truthy contract."""
    return is_truthy_env_value(os.getenv(env_var), default=default)


@overload
def coerce_bool_value(value: object, *, default: bool = False) -> bool: ...


@overload
def coerce_bool_value(value: object, *, default: None) -> bool | None: ...


def coerce_bool_value(value: object, *, default: bool | None = False) -> bool | None:
    """Parse a loose boolean-like value with explicit false set fallback."""
    if isinstance(value, bool):
        return value

    if value is None:
        return default

    if isinstance(value, (int, float)):
        return bool(value)

    normalized = str(value).strip().lower()
    if normalized in TRUTHY_BOOL_VALUES:
        return True
    if normalized in FALSE_BOOL_VALUES:
        return False

    return default


def coerce_optional_bool_flag(value: object) -> bool | None:
    """Parse optional provider flags without widening their historical vocabulary."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "1", "yes", "on", "enabled"}:
            return True
        if normalized in {"false", "0", "no", "off", "disabled", ""}:
            return False
    return None


def env_int(env_name: str, default: int, *, minimum: int = 1) -> int:
    """Read an integer env var; blank, non-integer, or below-``minimum`` values yield ``default``."""
    raw = os.getenv(env_name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value >= minimum else default


def env_float(env_name: str, default: float, *, minimum: float = 0.0) -> float:
    """Read a float env var; blank, non-numeric, or below-``minimum`` values yield ``default``."""
    raw = os.getenv(env_name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value >= minimum else default


__all__ = [
    "TRUTHY_ENV_VALUES",
    "FALSE_ENV_VALUES",
    "coerce_bool_value",
    "coerce_optional_bool_flag",
    "TRUTHY_BOOL_VALUES",
    "FALSE_BOOL_VALUES",
    "is_truthy_env_value",
    "is_truthy_env_var",
    "env_int",
    "env_float",
]
