"""Low-cardinality observation of calls, not a billing or permission authority."""
from __future__ import annotations

import hashlib
import hmac
import logging
import math
import os
import re
import secrets
import time
from typing import Any
from uuid import UUID

from kait_os_main.core.common.observability.execution_trace import emit_execution_trace
from kait_os_main.core.common.terminal_finality import provider_response_successful_terminal
from kait_os_main.core.common.token_billing_parts.contracts.constants import ADDITIVE_CACHE_PROVIDERS
from kait_os_main.core.common.token_usage import reported_token_count
from kait_os_main.core.common.token_usage_parts.contracts.constants import _USAGE_ALIASES

logger = logging.getLogger(__name__)
CALL = "llm.cache.invocation"
CHANGE = "llm.cache.binding"
WIRE = "provider.openai.responses_websocket.prompt_continuity"
# Calls outside the main recursion loop. They own a different prompt and cache
# namespace, so their receipts must not be compared with the main wire prefix.
CALL_SCOPES = frozenset({"compaction_summary"})
# A run-scoped correlation domain. Never store a credential, affinity key,
# prompt, tool argument or reusable content digest in the read model.
_RUN_KEY = hmac.digest((os.environ.get("SECRET_KEY") or secrets.token_hex(32)).encode(),
                       b"kait.cache.observe.v1\0" + (os.environ.get("KAIT_RUN_ID") or secrets.token_hex(16)).encode(),
                       "sha256")


def tag(domain: str, value: Any) -> str | None:
    if not value:
        return None
    data = value if isinstance(value, bytes) else str(value).encode("utf-8", "replace")
    return hashlib.blake2b(domain.encode() + b"\0" + data, key=_RUN_KEY, digest_size=12).hexdigest()


def label(value):
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][-A-Za-z0-9_.:/]{0,95}", value) else "unknown"


def uuid_text(value):
    try:
        return str(UUID(str(value))) if value else None
    except (TypeError, ValueError):
        return None


def binding(operation, target, *, count=1):
    """Call only after commit. The emitter's execution and the target are independent."""
    try:
        _observe_binding(operation, target, count)
    except Exception as exc:  # noqa: BLE001 — a diagnostic cannot roll back or retry an already committed tool.
        logger.warning("Cache binding observation failed: %s", type(exc).__name__)


def _observe_binding(operation, target, count):
    from kait_os_main.tools.tool_context import get_current_processor, get_tool_execution_context

    ctx = get_tool_execution_context() or {}
    actor = uuid_text(getattr(get_current_processor(), "processor_id", None))
    context_actor = uuid_text(ctx.get("processor_id"))
    if context_actor and context_actor != actor:
        actor = None
    target_id = uuid_text(target)
    if not target_id:
        return
    group = ctx.get("_cache_graph_group")
    emit_execution_trace(CHANGE, change=operation, target=target_id, actor=actor,
                         graph_group=tag("group", group), branch=tag("branch", ctx.get("node_id")) if group else None,
                         occurrence=tag("occurrence", ctx.get("tool_call_id")),
                         recursion=tag("loop", ctx.get("recursion_id")),
                         iteration=reported_token_count(ctx.get("iteration")),
                         own_target=None if not actor else actor == target_id, count=count)


def quota_windows(event):
    """Accept only observed numeric % / duration / reset. No plan, balance or raw envelope."""
    limits = event.get("rate_limits") if isinstance(event, dict) else None
    result = []
    if isinstance(limits, dict):
        for slot in ("primary", "secondary"):
            window = limits.get(slot)
            if not isinstance(window, dict):
                continue
            used = window.get("used_percent")
            minutes = reported_token_count(window.get("window_minutes"))
            reset = reported_token_count(window.get("reset_at"))
            if (type(used) not in (int, float) or not 0 <= used <= 100 or not math.isfinite(used)
                    or not minutes or minutes > 525600):
                continue
            result.append({"slot": slot, "used": used, "minutes": minutes,
                           "reset": reset if reset and reset < 253402300800 else None})
    return result


def _count(usage, field):
    for alias in _USAGE_ALIASES[field]:
        if alias in usage:
            return reported_token_count(usage[alias])
    return None


def invocation(messages, processor, provider, model, iteration, metadata, *, started, completed, mode, call_scope=None):
    """One handler receipt. An observed transport attempt replaces, never adds to, it.

    ``call_scope`` names a call that is not part of the main recursion loop (for
    example the compaction summary call). Such a call owns a different prompt and
    cache namespace, so a receipt must not compare its prefix with the main wire.
    """
    try:
        tail = getattr(messages[-1], "_invocation_tail", None) if messages else None
        metadata = metadata if isinstance(metadata, dict) else {}
        usage = metadata.get("usage")
        usage = usage if isinstance(usage, dict) else {}
        reporting = metadata.get("usage_reporting")
        fields = reporting.get("reported_fields") if isinstance(reporting, dict) and reporting.get("scope") == "provider_call" else None
        total = _count(usage, "input_tokens")
        cached = _count(usage, "cached_tokens")
        written = _count(usage, "cache_creation_tokens")
        if isinstance(fields, list):
            total = total if "input_tokens" in fields else None
            cached = cached if "cached_tokens" in fields else None
            written = written if "cache_write_tokens" in fields or "cache_creation_tokens" in fields else None
        else:
            # A provider adapter may have materialized an absent field as zero.
            cached = cached or None
            written = written or None
        additive = str(provider or "").lower() in ADDITIVE_CACHE_PROVIDERS
        if additive:
            total = total + cached + written if None not in (total, cached, written) else None
        emit_execution_trace(
            CALL, receipt=getattr(tail, "receipt", None), provider=label(provider), model=label(model),
            processor_id=uuid_text(getattr(processor, "processor_id", None)), iteration=iteration,
            attempt=getattr(tail, "attempt", 1), recursion=getattr(tail, "recursion", None),
            graph_group=getattr(tail, "graph_group", None), branch=getattr(tail, "branch", None),
            rebind=getattr(tail, "rebind", None), activated=getattr(tail, "activated", None),
            start_ms=started, duration_ms=max(0, time.time_ns() // 1_000_000 - started),
            terminal="completed" if (completed and not metadata.get("stream_error")
                                     and provider_response_successful_terminal(metadata.get("response_status"))) else "partial",
            reported_input=total, reported_read=cached, reported_write=written, mode=mode,
            reported_output=_count(usage, "output_tokens"), additive=additive,
            tools_returned=sum(getattr(m, "role", None) == "tool" for m in messages or ()),
            call_scope=call_scope,
        )
    except Exception as exc:  # noqa: BLE001 — observation runs on the original response/exception path.
        logger.warning("Cache observation rejected invocation metadata: %s", type(exc).__name__)


_NUMBERS = ("attempt", "iteration", "transport_attempt", "input_items", "previous_input_items", "equal_input_items",
            "start_ms", "duration_ms", "idle_ms", "observed_ms", "reported_input", "reported_output", "reported_read",
            "reported_write", "previous_reported_read", "previous_reported_input", "tool_count", "before_count",
            "tool_added", "tool_removed", "activated", "count", "tools_returned", "new_tool_results")
_FLAGS = ("large_read_drop", "read_comparable", "previous_completed", "overlap", "own_target", "recursive_step",
          "controls_changed", "instructions_changed", "adjacent_user_boundary", "additive")
_ENUMS = {
    "terminal": {"completed", "partial", "noncompleted"}, "mode": {"invoke", "stream", "structured"},
    "transition": {"initial", "internal", "new_execution", "new_turn", "new_user", "retry", "compaction_change",
                   "boundary_removed", "unknown"},
    "change": {"bind", "unbind", "fold"}, "tool_delta": {"same", "replace", "order", "schema", "add", "remove"},
    "rebind": {"binding", "policy"},
    "wire_change": {"developer", "system", "user", "assistant", "item_kind", "reasoning", "function_call",
                    "function_call_output", "repeat", "append", "truncate", "runtime_tail", "no_baseline", "tools",
                    "instructions", "controls", "other"},
}
_ENUMS["input_change"] = _ENUMS["wire_change"]


def index_record(event):
    """Project only typed facts; neither the whole trace nor an upstream envelope is an index row."""
    if not isinstance(event, dict) or event.get("phase") not in (CALL, WIRE, CHANGE):
        return None
    execution = uuid_text(event.get("execution_id"))
    stamp = event.get("timestamp")
    if not execution or not isinstance(stamp, str) or len(stamp) > 40:
        return None
    row = {"phase": event["phase"], "execution_id": execution, "timestamp": stamp,
           "model": label(event.get("model")), "provider": label(event.get("provider"))}
    for key in _NUMBERS:
        if (number := reported_token_count(event.get(key))) is not None:
            row[key] = number
    for key in _FLAGS:
        if type(event.get(key)) is bool:
            row[key] = event[key]
    for key, options in _ENUMS.items():
        if isinstance(event.get(key), str) and event[key] in options:
            row[key] = event[key]
    for key in ("processor_id", "target", "actor", "turn_id", "receipt"):
        if value := uuid_text(event.get(key)):
            row[key] = value
    if isinstance(event.get("call_scope"), str) and event["call_scope"] in CALL_SCOPES:
        row["call_scope"] = event["call_scope"]
    for key in ("recursion", "branch", "graph_group", "account_scope", "route_scope"):
        if isinstance(event.get(key), str) and re.fullmatch("[0-9a-f]{24}", event[key]):
            row[key] = event[key]
    samples = event.get("prefix")
    if isinstance(samples, list):
        row["prefix"] = [p for p in samples[:16] if isinstance(p, list) and len(p) == 2
                         and type(p[0]) is int and 0 < p[0] <= 4096 and isinstance(p[1], str)
                         and re.fullmatch("[0-9a-f]{24}", p[1])]
    windows = event.get("windows")
    if isinstance(windows, list) and row.get("account_scope"):
        row["windows"] = quota_windows({"rate_limits": {
            w["slot"]: {"used_percent": w.get("used"), "window_minutes": w.get("minutes"), "reset_at": w.get("reset")}
            for w in windows[:2] if isinstance(w, dict) and w.get("slot") in ("primary", "secondary")
        }})
    return row
