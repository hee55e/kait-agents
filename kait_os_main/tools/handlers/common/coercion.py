"""Primitive coercion helpers shared by handler modules."""

from __future__ import annotations

from typing import Any

from kait_os_main.core.common.env_flags import coerce_bool_value as _coerce_bool_value
from kait_os_main.core.common.uuid_utils import normalize_uuid_str


def coerce_bool(value: Any, default: bool = False) -> bool:
    return _coerce_bool_value(value, default=default)


def coerce_int(
    value: Any,
    default: int,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    try:
        parsed = int(value)
    except Exception:
        parsed = default
    if minimum is not None:
        parsed = max(minimum, parsed)
    if maximum is not None:
        parsed = min(maximum, parsed)
    return parsed


def coerce_float(
    value: Any,
    default: float,
    *,
    minimum: float | None = None,
    maximum: float | None = None,
) -> float:
    try:
        parsed = float(value)
    except Exception:
        parsed = default
    if minimum is not None:
        parsed = max(minimum, parsed)
    if maximum is not None:
        parsed = min(maximum, parsed)
    return parsed


__all__ = [
    "coerce_bool",
    "coerce_bounded_int",
    "coerce_float",
    "coerce_int",
    "normalize_uuid_str",
]


def coerce_bounded_int(value: object, *, default: int, minimum: int, maximum: int, field: str) -> int:
    """Parse an integer field with an inclusive range; blank means ``default``, anything else must be a real integer."""
    if value in (None, ""):
        return default
    if isinstance(value, bool):
        raise ValueError(f"{field} must be an integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be an integer") from exc
    if parsed < minimum or parsed > maximum:
        raise ValueError(f"{field} must be between {minimum} and {maximum}")
    return parsed
