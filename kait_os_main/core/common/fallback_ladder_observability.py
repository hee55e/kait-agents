from __future__ import annotations

from collections import Counter
from threading import Lock

_lock = Lock()
_hits: Counter[tuple[str, str, str]] = Counter()


def record_fallback_ladder_hit(surface: str, rung: str, *, detail: str | None = None) -> None:
    normalized_surface = str(surface or "").strip() or "unknown"
    normalized_rung = str(rung or "").strip() or "unknown"
    normalized_detail = str(detail or "").strip() or "_default"
    with _lock:
        _hits[(normalized_surface, normalized_rung, normalized_detail)] += 1

def snapshot_fallback_ladder_hits() -> dict[str, dict[str, dict[str, int]]]:
    with _lock:
        items = list(_hits.items())

    snapshot: dict[str, dict[str, dict[str, int]]] = {}
    for (surface, rung, detail), count in items:
        surface_bucket = snapshot.setdefault(surface, {})
        rung_bucket = surface_bucket.setdefault(rung, {})
        rung_bucket[detail] = count
    return snapshot

def reset_fallback_ladder_hits() -> None:
    with _lock:
        _hits.clear()
