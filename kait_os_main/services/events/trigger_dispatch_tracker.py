"""Shared runtime tracker for in-flight trigger dispatch tasks.

This tracker exists to give trigger on/off mutations a single place to cancel
already-spawned dispatch work before or during execution admission.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from typing import Any
from uuid import UUID

TriggerDispatchKey = tuple[str, str]

_dispatch_tasks_by_key: dict[TriggerDispatchKey, set[asyncio.Task[Any]]] = defaultdict(set)


def _make_key(ai_instance_id: UUID | str, trigger_id: str) -> TriggerDispatchKey:
    return str(ai_instance_id), str(trigger_id or "").strip()


def track_trigger_dispatch_task(
    task: asyncio.Task[Any],
    *,
    ai_instance_id: UUID | str,
    trigger_id: str,
) -> asyncio.Task[Any]:
    """Register a dispatch task so trigger mutations can cancel it later."""

    key = _make_key(ai_instance_id, trigger_id)
    if not key[1]:
        return task

    _dispatch_tasks_by_key[key].add(task)

    def _cleanup(done: asyncio.Task[Any]) -> None:
        tasks = _dispatch_tasks_by_key.get(key)
        if tasks is None:
            return
        tasks.discard(done)
        if not tasks:
            _dispatch_tasks_by_key.pop(key, None)

    task.add_done_callback(_cleanup)
    return task


def track_current_trigger_dispatch(
    *,
    ai_instance_id: UUID | str,
    trigger_id: str,
) -> asyncio.Task[Any] | None:
    """Register the current asyncio task as an in-flight trigger dispatch."""

    task = asyncio.current_task()
    if task is None:
        return None
    return track_trigger_dispatch_task(task, ai_instance_id=ai_instance_id, trigger_id=trigger_id)


def get_trigger_dispatch_tasks(
    *,
    ai_instance_id: UUID | str,
    trigger_id: str,
) -> list[asyncio.Task[Any]]:
    """Return live dispatch tasks for the specified trigger."""

    key = _make_key(ai_instance_id, trigger_id)
    tasks = _dispatch_tasks_by_key.get(key) or set()
    live_tasks = [task for task in tasks if not task.done()]
    if len(live_tasks) != len(tasks):
        if live_tasks:
            _dispatch_tasks_by_key[key] = set(live_tasks)
        else:
            _dispatch_tasks_by_key.pop(key, None)
    return live_tasks


def cancel_trigger_dispatch_tasks(
    *,
    ai_instance_id: UUID | str,
    trigger_id: str,
    exclude_task: asyncio.Task[Any] | None = None,
) -> list[str]:
    """Cancel all tracked dispatch tasks for the specified trigger.

    Returns a list of task identifiers/names that received cancel requests.
    """

    cancelled: list[str] = []
    for task in get_trigger_dispatch_tasks(ai_instance_id=ai_instance_id, trigger_id=trigger_id):
        if exclude_task is not None and task is exclude_task:
            continue
        task.cancel()
        cancelled.append(_describe_task(task))
    return cancelled


def _describe_task(task: asyncio.Task[Any]) -> str:
    name = task.get_name()
    if isinstance(name, str) and name.strip():
        return name
    return f"task:{id(task)}"


def clear_trigger_dispatch_tracker() -> None:
    """Clear the tracker (tests only)."""

    _dispatch_tasks_by_key.clear()


def snapshot_trigger_dispatch_tracker() -> dict[str, list[str]]:
    """Expose a lightweight snapshot for diagnostics/tests."""

    snapshot: dict[str, list[str]] = {}
    for (ai_instance_id, trigger_id), tasks in _dispatch_tasks_by_key.items():
        live_descriptions = [_describe_task(task) for task in tasks if not task.done()]
        if not live_descriptions:
            continue
        snapshot[f"{ai_instance_id}:{trigger_id}"] = sorted(live_descriptions)
    return snapshot
