from __future__ import annotations

from datetime import UTC, datetime
from typing import Any


def utc_now_iso() -> str:
    """Return timezone-aware ISO-8601 timestamp in UTC."""
    return datetime.now(UTC).isoformat()


def normalize_iso_timestamp(value: Any) -> Any:
    """Normalize ISO-like timestamp strings to timezone-aware UTC form when possible."""
    if not isinstance(value, str):
        return value

    candidate = value.strip()
    if not candidate:
        return value

    parsed: datetime | None = None
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError:
        if candidate.endswith("Z"):
            try:
                parsed = datetime.fromisoformat(candidate[:-1] + "+00:00")
            except ValueError:
                return value
        else:
            return value

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.isoformat()
