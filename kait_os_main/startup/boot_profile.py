from __future__ import annotations

import json
import threading
import time
from collections.abc import Mapping
from typing import Any

_PROCESS_START_PERF = time.perf_counter()
_PROCESS_START_EPOCH = time.time()
_LOCK = threading.Lock()
_CHECKPOINTS: list[dict[str, Any]] = []
_SEEN: set[str] = set()


def _elapsed_ms(now_perf: float | None = None) -> float:
    current = time.perf_counter() if now_perf is None else now_perf
    return round((current - _PROCESS_START_PERF) * 1000, 3)


def _json_safe(value: Any) -> Any:
    try:
        json.dumps(value)
        return value
    except TypeError:
        if isinstance(value, Mapping):
            return {str(key): _json_safe(item) for key, item in value.items()}
        if isinstance(value, (list, tuple, set)):
            return [_json_safe(item) for item in value]
        return repr(value)


def mark_boot_checkpoint(
    name: str,
    detail: Mapping[str, Any] | None = None,
    *,
    once: bool = False,
) -> dict[str, Any] | None:
    """Record a process-local boot/progressive-readiness checkpoint.

    This module is the startup boot-profile SSOT. It intentionally depends only on
    the Python standard library so entrypoints can import it before config, DB,
    FastAPI, registries, or plugin discovery are loaded. The profile is diagnostic
    state only: it must never become execution authority or readiness policy.
    """
    checkpoint_name = str(name or "").strip()
    if not checkpoint_name:
        return None

    now_perf = time.perf_counter()
    now_epoch = time.time()
    sanitized_detail = _json_safe(dict(detail or {}))

    with _LOCK:
        if once and checkpoint_name in _SEEN:
            return None
        previous_ms = _CHECKPOINTS[-1]["t_ms"] if _CHECKPOINTS else 0.0
        checkpoint = {
            "seq": len(_CHECKPOINTS) + 1,
            "name": checkpoint_name,
            "t_ms": _elapsed_ms(now_perf),
            "delta_ms": round(_elapsed_ms(now_perf) - float(previous_ms), 3),
            "epoch": round(now_epoch, 6),
        }
        if sanitized_detail:
            checkpoint["detail"] = sanitized_detail
        _CHECKPOINTS.append(checkpoint)
        _SEEN.add(checkpoint_name)
        return dict(checkpoint)


def snapshot_boot_profile() -> dict[str, Any]:
    """Return a stable, JSON-serializable boot profile snapshot."""
    with _LOCK:
        checkpoints = [dict(item) for item in _CHECKPOINTS]
    first: dict[str, float] = {}
    for item in checkpoints:
        first.setdefault(item["name"], item["t_ms"])
    return {
        "process_start_epoch": round(_PROCESS_START_EPOCH, 6),
        "uptime_ms": _elapsed_ms(),
        "checkpoint_count": len(checkpoints),
        "checkpoints": checkpoints,
        "first": first,
    }


def reset_boot_profile_for_tests() -> None:
    """Reset checkpoint state for focused contract tests only."""
    with _LOCK:
        _CHECKPOINTS.clear()
        _SEEN.clear()
