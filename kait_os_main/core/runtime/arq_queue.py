from __future__ import annotations

from datetime import UTC, datetime, timedelta


def build_arq_queue_ready_at(*, defer_by_seconds: float | int | None = None, now: datetime | None = None) -> str:
    base = now or datetime.now(UTC)
    if base.tzinfo is None:
        base = base.replace(tzinfo=UTC)
    delay_seconds = max(0.0, float(defer_by_seconds or 0.0))
    return (base.astimezone(UTC) + timedelta(seconds=delay_seconds)).isoformat()
