from __future__ import annotations

from collections import Counter
from threading import Lock

_lock = Lock()
_hits: Counter[tuple[str, str, str]] = Counter()


def record_path_usage(target: str, surface: str, *, detail: str | None = None) -> None:
    normalized_target = str(target or "").strip() or "unknown"
    normalized_surface = str(surface or "").strip() or "unknown"
    normalized_detail = str(detail or "").strip() or "_default"
    with _lock:
        _hits[(normalized_target, normalized_surface, normalized_detail)] += 1



def snapshot_path_usage() -> dict[str, dict[str, dict[str, int]]]:
    with _lock:
        items = list(_hits.items())

    snapshot: dict[str, dict[str, dict[str, int]]] = {}
    for (target, surface, detail), count in items:
        target_bucket = snapshot.setdefault(target, {})
        surface_bucket = target_bucket.setdefault(surface, {})
        surface_bucket[detail] = count
    return snapshot



def reset_path_usage() -> None:
    with _lock:
        _hits.clear()
