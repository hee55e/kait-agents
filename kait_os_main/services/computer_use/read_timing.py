"""Bounded, content-free Computer Use read producer spans.

Uses the existing run trace writer; no sampling, RPCs, policy or deadlines change.
A dynamic handler and a retained native authority can be different generations:
missing inner spans are unknown, not proof that a producer took zero time.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
import time
from uuid import uuid4

from kait_os_main.core.common.observability.execution_trace import emit_execution_trace

_READ_STAGES = frozenset({
    "handler", "policy_load", "authority", "owner_registration", "user_lock",
    "owner_admission", "native_list_apps", "app_classification",
    "native_list_windows", "window_classification", "package_scoping",
    "artifact_validation", "native_ipc",
})
_read_trace: ContextVar[str | None] = ContextVar("computer_use_read_trace", default=None)


@contextmanager
def read_trace():
    token = _read_trace.set(uuid4().hex)
    try:
        yield
    finally:
        _read_trace.reset(token)


@contextmanager
def read_stage(stage: str):
    if stage not in _READ_STAGES:
        raise ValueError("Unknown Computer Use read timing stage")
    trace = _read_trace.get()
    if trace is None:
        yield
        return
    fields = {"operation": stage, "read_trace_id": trace, "tool_action": "list_apps"}
    emit_execution_trace("computer_use_read", status="started", **fields)
    started = time.monotonic()
    outcome = "complete"
    try:
        yield
    except asyncio.CancelledError:
        outcome = "cancelled"
        raise
    except BaseException:
        outcome = "failed"
        raise
    finally:
        emit_execution_trace("computer_use_read", status=outcome,
                             duration_ms=round((time.monotonic() - started) * 1000, 3), **fields)


def trace_read_call(function):
    @wraps(function)
    async def traced(action, *args, **kwargs):
        if action != "list_apps":
            return await function(action, *args, **kwargs)
        with read_trace(), read_stage("handler"):
            return await function(action, *args, **kwargs)
    return traced
