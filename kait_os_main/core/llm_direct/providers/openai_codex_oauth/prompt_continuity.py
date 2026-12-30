"""Codex WS only: bounded, content-free observations of the unmodified prompt.

A comparison is not a provider lease. It must never rotate a pin, change an
account's routing key or manufacture a cache read from an input estimate.
"""
from __future__ import annotations

import hashlib
import json
import secrets
import threading
import time
from collections import Counter, OrderedDict
from dataclasses import dataclass, field

from kait_os_main.core.common.history_compaction import extract_session_compaction_snapshot_id
from kait_os_main.core.common.observability.cache_events import WIRE, label, quota_windows, tag, uuid_text
from kait_os_main.core.common.session_compaction_provenance import (
    has_runtime_owned_session_compaction_summary_provenance,
)
from kait_os_main.core.common.token_usage import reported_token_count
from kait_os_main.core.context.user_prompt_boundary import InvocationTail, UserPromptBoundary

from .persistent import CodexClock

_PHASE = WIRE
_KEY = secrets.token_bytes(32)
_MAX_STREAMS = 128
_MAX_ITEMS = 4096
_LOCK = threading.Lock()


def _digest(value):
    encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.blake2b(encoded, key=_KEY, digest_size=16).digest()


def invocation_tail_size(body, tail, clock):
    """Verify the exact runtime envelope, independently of image preparation."""
    items = body.get("input")
    if not isinstance(items, list) or not items:
        return 0
    ledger = {"role": "user", "content": [{"type": "input_text", "text": tail.ledger}]}
    if clock is None:
        return 1 if items[-1] == ledger else 0
    if (isinstance(clock, CodexClock) and body.get("reasoning") == {"effort": "disabled"}
            and clock.matches_invocation_tail(items, ledger)):
        return 4
    return 0


def completed_response(event):
    """A terminal frame alone is not proof of a completed projection."""
    return (isinstance(event, dict) and event.get("type") in ("response.completed", "response.done")
            and isinstance(event.get("response"), dict) and event["response"].get("status") == "completed")


@dataclass(frozen=True, slots=True)
class _Wire:
    controls: tuple[bytes, ...]
    items: tuple[tuple[bytes, str], ...]
    turn: bytes | None
    execution: bytes | None
    boundary: bytes | None
    user: bytes | None
    iteration: int | None
    attempt: int
    adjacent: bool
    tools: tuple[tuple[bytes, bytes], ...]
    tail_size: int
    result_ids: tuple[bytes, ...]
    info: dict


def _kind(item):
    if isinstance(item, dict):
        role = item.get("role")
        if role in ("user", "assistant", "developer", "system"):
            return role
        if item.get("type") in ("function_call", "function_call_output", "reasoning"):
            return item["type"]
    return "other"


@dataclass(slots=True)
class _Entry:
    wire: _Wire
    completed: bool = False
    cached: int | None = None
    total: int | None = None
    started: int = 0
    finished: int = 0
    windows: list = field(default_factory=list)
    observed_ms: int | None = None


# Keyed digests only. One previous send per namespace, bounded across pooled
# clients. A late terminal can never replace a newer send or cross principals.
_recent: OrderedDict[bytes, _Entry] = OrderedDict()


def _tool_digests(tools):
    result = []
    for tool in tools or ():
        if not isinstance(tool, dict):
            return ()
        function = tool.get("function")
        name = function.get("name") if isinstance(function, dict) else tool.get("name")
        result.append((_digest([tool.get("type"), name]), _digest(tool)))
    return tuple(result)


def _tool_delta(old, new):
    if old.controls[0] == new.controls[0]:
        return "same", 0, 0
    left, right = {k for k, _ in old.tools}, {k for k, _ in new.tools}
    added, removed = len(right - left), len(left - right)
    if added or removed:
        return ("replace" if added and removed else "add" if added else "remove"), added, removed
    return ("order" if sorted(old.tools) == sorted(new.tools) and new.tools else "schema"), 0, 0


def _prefix_samples(items, controls, domain):
    # Bounded running-MAC checkpoints are equality tests, not a token count.
    # Use the same run key for sibling workers but a different domain per owner/account/model.
    if not domain:
        return []
    digest = hashlib.sha256(json.dumps(controls, ensure_ascii=False, separators=(",", ":")).encode())
    result = []
    for i, item in enumerate(items, 1):
        digest.update(b"\0")
        digest.update(json.dumps(item, ensure_ascii=False, separators=(",", ":")).encode())
        if i & (i - 1) == 0 or i == len(items):
            result.append([i, tag("prefix:" + domain, digest.digest())])
    return result


def inspect_wire(wire, sources, key, *, adjacent, account=None, principal=None, request_attempt=1, clock=None):
    """Inspect the serialized, post-media request off the event loop."""
    tail = getattr(sources[-1], "_invocation_tail", None) if sources else None
    if not key or not isinstance(tail, InvocationTail) or not tail.attempt:
        return None
    body = json.loads(wire)
    items = body.get("input")
    if body.get("prompt_cache_key") != key or not isinstance(items, list) or len(items) > _MAX_ITEMS:
        return None
    controls = {k: v for k, v in body.items() if k not in ("input", "prompt_cache_key", "model", "instructions", "tools")}
    summary = next((extract_session_compaction_snapshot_id(m.metadata) for m in reversed(sources)
                    if has_runtime_owned_session_compaction_summary_provenance(m)), None)
    current = next((m._user_prompt_boundary for m in reversed(sources)
                    if isinstance(getattr(m, "_user_prompt_boundary", None), UserPromptBoundary)), None)
    tools = _tool_digests(body.get("tools"))
    domain = tag("account", [principal, account]) if principal and account else None
    # Never infer runtime provenance from a count or a developer-looking tag.
    tail_size = invocation_tail_size(body, tail, clock)
    result_ids = tuple(_digest(["call", item["call_id"]] if item.get("call_id") else ["item", item])
                       for item in items if _kind(item) == "function_call_output")
    info = {
        "receipt": tail.receipt, "processor_id": uuid_text(tail.processor), "recursion": tail.recursion,
        "activated": tail.activated, "rebind": tail.rebind, "graph_group": tail.graph_group,
        "branch": tail.branch, "model": label(body.get("model")), "provider": "codex_ws",
        "tools_returned": len(result_ids),
        "tool_count": len(tools), "account_scope": domain, "route_scope": tag("route", key),
        "prefix": _prefix_samples(items, [body.get("model"), body.get("tools"), body.get("instructions"), controls], domain),
        "transport_attempt": request_attempt,
    }
    snapshot = _Wire(
        (_digest(body.get("tools")), _digest(body.get("instructions")), _digest(controls)),
        tuple((_digest(item), _kind(item)) for item in items),
        _digest(tail.turn) if tail.turn else None, _digest(tail.execution) if tail.execution else None,
        _digest(summary) if summary else None, _digest(current.message_id) if current else None,
        tail.iteration, max(tail.attempt, request_attempt), adjacent, tools, tail_size, result_ids, info,
    )
    return _digest([key, body.get("model"), tail.processor, tail.graph_group, tail.branch]), _Entry(snapshot)


def _compare(previous, now):
    fields = {**now.info, "input_items": len(now.items), "adjacent_user_boundary": now.adjacent,
              "iteration": now.iteration, "attempt": now.attempt}
    if not previous:
        return {**fields, "transition": "retry" if now.attempt > 1 else "initial", "wire_change": "no_baseline"}
    prior = previous.wire
    if now.attempt > 1:
        transition = "retry"
    elif now.boundary != prior.boundary:
        transition = "compaction_change" if now.boundary else "boundary_removed"
    elif now.user and prior.user and now.user != prior.user:
        transition = "new_user"
    elif now.turn and prior.turn and prior.turn != now.turn:
        transition = "new_turn"
    elif now.execution and prior.execution and now.execution != prior.execution:
        transition = "new_execution"
    elif (now.turn and now.turn == prior.turn) or (now.execution and now.execution == prior.execution):
        transition = "internal"
    else:
        transition = "unknown"
    common = 0
    for before, after in zip(prior.items, now.items, strict=False):
        if before != after:
            break
        common += 1
    change = "repeat" if prior.items == now.items else "append" if common == len(prior.items) else "truncate"
    if common < min(len(prior.items), len(now.items)):
        change = prior.items[common][1] if prior.items[common][1] == now.items[common][1] else "item_kind"
    if (prior.tail_size and prior.tail_size == now.tail_size and len(now.items) >= len(prior.items)
            and len(prior.items) - prior.tail_size <= common < len(prior.items)):
        change = "runtime_tail"
    delta, added, removed = _tool_delta(prior, now)
    fields.update(tool_delta=delta, tool_added=added, tool_removed=removed, input_change=change,
                  controls_changed=prior.controls[2] != now.controls[2],
                  instructions_changed=prior.controls[1] != now.controls[1])
    if transition == "internal" and now.iteration is not None and prior.iteration is not None:
        fields["recursive_step"] = now.iteration > prior.iteration
        # A changed instruction or media item makes old results part of the
        # differing suffix. Count new occurrences, not the length of that suffix.
        if now.info["recursion"] == prior.info["recursion"] and fields["recursive_step"]:
            fields["new_tool_results"] = sum((Counter(now.result_ids) - Counter(prior.result_ids)).values())
    for name, old, new in zip(("tools", "instructions", "controls"), prior.controls, now.controls, strict=True):
        if old != new:
            change = name
            break
    return {**fields, "transition": transition, "wire_change": change, "equal_input_items": common,
            "previous_input_items": len(prior.items), "previous_completed": previous.completed}


class Observation:
    def __init__(self, sample):
        self.scope, self.entry = sample
        self.entry.started = time.time_ns() // 1_000_000
        self.finished = False
        with _LOCK:
            previous = _recent.pop(self.scope, None)
            _recent[self.scope] = self.entry
            if len(_recent) > _MAX_STREAMS:
                _recent.popitem(last=False)
            baseline = previous if previous and previous.completed and previous.wire.attempt == 1 else None
            self.previous_cached = baseline.cached if baseline else None
            self.previous_total = baseline.total if baseline else None
            # A terminal arriving after this send is not a sequential baseline.
            self.fields = _compare(previous, self.entry.wire)
            if baseline and 0 < baseline.finished <= self.entry.started:
                self.fields["idle_ms"] = self.entry.started - baseline.finished
                self.fields["before_count"] = baseline.wire.info["tool_count"]
            if previous and not previous.finished:
                self.fields["overlap"] = True

    def quota(self, event):
        windows = quota_windows(event)
        if windows and not self.finished and self.entry.observed_ms is None:
            self.entry.windows = windows
            self.entry.observed_ms = time.time_ns() // 1_000_000

    def finish(self, emit, provider, event=None):
        if self.finished:
            return
        self.finished = True
        response = event.get("response") if event else None
        response = response if isinstance(response, dict) else {}
        complete = completed_response(event)
        raw = provider._extract_response_usage_raw(response.get("usage")) if isinstance(response.get("usage"), dict) else {}
        cached = reported_token_count(raw.get("cached_tokens"))
        total = reported_token_count(raw.get("input_tokens"))
        written = reported_token_count(raw.get("cache_write_tokens"))
        valid = cached is not None and total is not None and 0 <= cached <= total and total > 0
        with _LOCK:
            self.entry.finished = time.time_ns() // 1_000_000
            self.entry.completed = complete
            if complete and valid:
                self.entry.cached, self.entry.total = cached, total
        # A drop is a measured change in reported reads, never proof of expiry.
        # Exclude retries, context shrinkage and projection/compaction resets.
        comparable = (complete and valid and self.previous_total is not None and self.previous_cached is not None
                      and self.fields["transition"] in ("internal", "new_user", "new_turn", "new_execution")
                      and total * 10 >= self.previous_total * 9)
        large = bool(comparable and self.previous_cached - cached >= 4096 and cached * 2 <= self.previous_cached)
        evidence = ("confirmed_read_drop" if large else "wire_changed"
                    if self.fields["wire_change"] not in ("repeat", "append", "no_baseline", "runtime_tail")
                    else "reported" if complete and valid else "unknown")
        emit(_PHASE, **self.fields, terminal="completed" if complete else "partial" if not event else "noncompleted",
             evidence=evidence, large_read_drop=large, read_comparable=bool(comparable),
             reported_input=total, reported_read=cached, reported_write=written,
             reported_output=reported_token_count(raw.get("output_tokens")),
             start_ms=self.entry.started, duration_ms=max(0, self.entry.finished - self.entry.started),
             windows=self.entry.windows, observed_ms=self.entry.observed_ms,
             previous_reported_read=self.previous_cached, previous_reported_input=self.previous_total)
