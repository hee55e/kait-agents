"""Codex subscription Persistent, not the public Responses hosted-clock beta.

OpenAI Codex rust-v0.179.0: protocol/src/openai_models/reasoning_effort.rs,
core/src/session/time_reminder.rs and core/src/tools/handlers/current_time.rs.
The Astra catalog gives a 24h turn budget refreshed after 12h. The clock is a
client-owned namespace. No server-side storage, background job or key fallback.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from kait_os_main.core.common.events import get_event_trace_context
from kait_os_main.core.context.message_timestamps import MESSAGE_TIMING

from ..openai.modules.invocation_parts.runtime.client_video import _sum_usage
from ..openai.persistent_reasoning import (
    TIMING_ITEM_TYPES,
    parse_utc_deadline,
    request_uses_persistent_reasoning,
    validate_persistent_reasoning_request,
)

_BUDGET = timedelta(hours=24)
_REFRESH = timedelta(hours=12)
_MAX_CLOCK_CALLS = 12
_Item = dict[str, Any]


def _turn_id() -> str | None:
    ctx = get_event_trace_context()
    return ctx.get("turn_id") or ctx.get("execution_id")


def _stamp(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")


def _current_messages(messages: list[Any]):
    """An untimed user is still a boundary. Internal ledger tails are not."""
    for message in reversed(messages):
        role = getattr(message, "role", None)
        meta = getattr(message, "metadata", None)
        meta = meta if isinstance(meta, dict) else {}
        if role == "user":
            if meta.get("runtime_internal") is True or meta.get("visibility") == "model_context":
                continue
            yield role, meta
            break
        if role == "assistant":
            yield role, meta


def resolve_turn_deadline(messages: list[Any], *, now: datetime | None = None) -> str:
    """Reuse only this turn's receipt, never a previous user turn's deadline."""
    now = (now or datetime.now(UTC)).replace(microsecond=0)
    turn = _turn_id()
    start = now
    for role, meta in _current_messages(messages):
        if turn and role == "assistant":
            prior = meta.get("persistent_reasoning")
            if isinstance(prior, dict) and prior.get("transport") == "codex" and prior.get("turn_id") == turn:
                deadline = parse_utc_deadline(prior.get("deadline"))
                if deadline and now < deadline <= now + _BUDGET and deadline - now > _BUDGET - _REFRESH:
                    return deadline.isoformat()
                break
        if role == "user":
            received = parse_utc_deadline(meta.get(MESSAGE_TIMING))
            if received and now - _REFRESH < received <= now:
                start = received
            break
    return (start + _BUDGET).isoformat()


def _clock_namespace() -> _Item:
    return {
        "type": "namespace",
        "name": "clock",
        "description": "Read the current time.",
        "tools": [
            {
                "type": "function",
                "name": "curr_time",
                "description": "Read the current UTC time.",
                "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
                "strict": False,
            }
        ],
    }


def _developer(text: str) -> _Item:
    return {"role": "developer", "content": [{"type": "input_text", "text": text}]}


def _public_timing(item: Any) -> bool:
    return isinstance(item, dict) and (
        item.get("type") in TIMING_ITEM_TYPES
        or (item.get("type") == "configuration_update" and request_uses_persistent_reasoning(item))
    )


def turn_context(messages: list[Any]) -> _Item:
    """Carry only this turn's mixed receipts across metadata-free formatting."""
    context: _Item = {"_persistent_previous_deadline": resolve_turn_deadline(messages)}
    turn = _turn_id()
    if turn:
        receipts = []
        for role, meta in _current_messages(messages):
            prior = meta.get("persistent_reasoning")
            if (
                role == "assistant"
                and isinstance(prior, dict)
                and prior.get("transport") == "codex"
                and prior.get("turn_id") == turn
                and prior.get("mixed_call_ids")
            ):
                receipts.append(prior)
        if receipts:
            context["_persistent_mixed_receipts"] = receipts
    return context


def _restore_mixed(items: list[_Item], receipts: list[_Item]) -> list[_Item]:
    """Rebuild clock pairs only beside their exact, already answered app calls.

    No arbitrary input items, tool names, arguments or free text come from metadata.
    Do not manufacture a handoff when trimming took away either side of the batch.
    """
    if not receipts:
        return items
    calls: dict[str, list[int]] = {}
    outputs: dict[str, list[int]] = {}
    for index, item in enumerate(items):
        if not isinstance(item, dict) or not isinstance(item.get("call_id"), str):
            continue
        kind = item.get("type")
        if kind in {"function_call", "custom_tool_call"}:
            calls.setdefault(item["call_id"], []).append(index)
        elif kind in {"function_call_output", "custom_tool_call_output"}:
            outputs.setdefault(item["call_id"], []).append(index)
    inserts: dict[int, list[_Item]] = {}
    seen = set(calls) | set(outputs)
    for receipt in receipts:
        order, checks = receipt.get("mixed_call_ids"), receipt.get("clock_checks")
        if not isinstance(order, list) or not isinstance(checks, list) or len(checks) > _MAX_CLOCK_CALLS:
            continue
        if not all(isinstance(key, str) and key.strip() for key in order) or len(set(order)) != len(order):
            continue
        times = {}
        for check in checks:
            if not isinstance(check, dict) or not isinstance(check.get("call_id"), str):
                continue
            text = check.get("output")
            try:
                stamp = datetime.strptime(text, "It is %Y-%m-%d %H:%M:%S UTC.").replace(tzinfo=UTC)
            except (ValueError, TypeError):
                continue
            times[check["call_id"]] = f"It is {_stamp(stamp)}."
        app = [key for key in order if key not in times]
        clocks = [key for key in order if key in times]
        if not app or not clocks or seen.intersection(clocks):
            continue
        if any(len(calls.get(k, [])) != 1 or len(outputs.get(k, [])) != 1 for k in app):
            continue
        positions = [calls[k][0] for k in app]
        if positions != sorted(positions) or min(outputs[k][0] for k in app) <= positions[-1]:
            continue
        if any(i.get("role") == "user" for i in items[positions[0] : max(outputs[k][0] for k in app)]):
            continue
        seen.update(clocks)
        cursor = positions[0]
        for key in order:
            if key not in times:
                cursor = calls[key][0] + 1
                continue
            inserts.setdefault(cursor, []).append(
                {"type": "function_call", "namespace": "clock", "name": "curr_time", "arguments": "{}", "call_id": key}
            )
        for key in clocks:
            inserts.setdefault(positions[-1] + 1, []).append(
                {"type": "function_call_output", "call_id": key, "output": times[key]}
            )
    if not inserts:
        return items
    return [part for index, item in enumerate(items) for part in (*inserts.get(index, ()), item)]


class _ClockGuidance(dict):
    """Identify our own interstitial item; neither text nor role proves origin."""

    def __init__(self, text: str):
        super().__init__(_developer(text))
        self._text = text


def is_clock_guidance(item: object) -> bool:
    return isinstance(item, _ClockGuidance) and item == _developer(item._text)


def _guidance(deadline: datetime, clock: bool) -> _Item:
    guidance = (
        "<persistent_mode>Carry the requested task through completion and verify the result. "
        "If a further in-scope step would materially improve it, take that step before finishing. "
        "Respect user stops, permissions and explicit limits. Finish when done; do not wait out the budget."
        "</persistent_mode>\nThe task deadline is " + _stamp(deadline) + "."
    )
    if clock:
        guidance += " Use clock.curr_time when you need an updated time."
    return _ClockGuidance(guidance)


def _reminder(now: datetime) -> _Item:
    return _developer(f"<current_time_reminder>It is {_stamp(now)}.</current_time_reminder>")


def apply_request(
    request: _Item, *, model: str, suppress_tools: bool = False, keep_clock: bool = False,
) -> None:
    """Translate at the physical provider, before public clock/background defaults.

    ``keep_clock`` keeps the clock namespace even when ``tool_choice`` is not
    None/auto. A prefix-preserving summary clone blocks tool *selection* but must
    send the same tool list as the main request, or the cached prefix breaks.
    """
    previous = request.pop("_persistent_previous_deadline", None)
    receipts = request.pop("_persistent_mixed_receipts", None)
    extra = dict(request.get("extra_body") or {})
    items = extra.get("input", request.get("input"))
    if isinstance(items, list) and any(_public_timing(i) for i in items):
        items = [i for i in items if not _public_timing(i)]
        (extra if "input" in extra else request)["input"] = items
        if extra:
            request["extra_body"] = extra
    if not request_uses_persistent_reasoning(request):
        return
    validate_persistent_reasoning_request(request, model_name=model)
    if "reasoning" in extra or "input" in extra:
        raise ValueError("Codex Persistent cannot be shadowed by extra_body.input or extra_body.reasoning")
    if not isinstance(items, list):
        if not isinstance(items, str):
            raise ValueError("Codex Persistent requires Responses input")
        items = [{"role": "user", "content": items}]
    # This is Codex's wire alias for disabling the *fixed* effort budget, not 'none'.
    request["reasoning"] = {"effort": "disabled"}
    for target in (request, extra):
        target.pop("background", None)
        target.pop("background_options", None)
    tools = [tool for tool in extra.get("tools", request.pop("tools", [])) or [] if tool.get("type") != "clock"]
    choice = extra.get("tool_choice", request.get("tool_choice"))
    clock = keep_clock or (not suppress_tools and choice in (None, "auto"))
    if clock:
        if isinstance(receipts, list):
            items = _restore_mixed(items, receipts)
        if any(tool.get("type") == "namespace" and tool.get("name") == "clock" for tool in tools):
            raise ValueError("Codex Persistent reserves the clock namespace")
        tools.append(_clock_namespace())
    if tools or "tools" in extra:
        extra["tools"] = tools
    if extra or "extra_body" in request:
        request["extra_body"] = extra
    now = datetime.now(UTC)
    deadline = parse_utc_deadline(previous) or now + _BUDGET
    # Leave the stable system/history prefix alone. Only the tail reminder changes.
    anchor = next(
        (i for i in range(len(items) - 1, -1, -1) if isinstance(items[i], dict) and items[i].get("role") == "user"),
        len(items),
    )
    request["input"] = [
        *items[:anchor],
        _guidance(deadline, clock),
        *items[anchor:],
        _reminder(now),
        {"type": "configuration_update", "reasoning": dict(request["reasoning"])},
    ]


def _is_clock(item: _Item) -> bool:
    return item.get("type") == "function_call" and item.get("namespace") == "clock" and item.get("name") == "curr_time"


class CodexClock:
    """One invocation. Clock calls never become user-installed tool calls."""

    def __init__(self, deadline: str, request: _Item) -> None:
        self.deadline = deadline
        self.enabled = _clock_namespace() in (request.get("extra_body") or {}).get("tools", [])
        self.checks: dict[str, str] = {}
        self.item_ids: set[str] = set()
        self.usage: _Item = {}
        self.mixed_call_ids: list[str] = []
        self._media_input: list[_Item] | None = None
        self._media_sources: list[Any] | None = None

    def media_sources(self, items: object, sources: list[Any] | None) -> list[Any] | None:
        """Only a stateless clock expansion of this exact list inherits the initial join."""
        if not isinstance(items, list):
            return None
        if sources:
            self._media_input, self._media_sources = items, sources
        return self._media_sources if items is self._media_input else None

    def matches_invocation_tail(self, items: list[_Item], ledger: _Item) -> bool:
        """Diagnostics only: recognize the complete wrapper of this invocation."""
        if len(items) < 4 or items[-3] != ledger:
            return False
        deadline = parse_utc_deadline(self.deadline)
        if not deadline or items[-4] != _guidance(deadline, self.enabled):
            return False
        try:
            text = items[-2]["content"][0]["text"]
            now = datetime.strptime(text, "<current_time_reminder>It is %Y-%m-%d %H:%M:%S UTC.</current_time_reminder>")
        except (IndexError, KeyError, TypeError, ValueError):
            return False
        return items[-2] == _reminder(now.replace(tzinfo=UTC)) and items[-1] == {
            "type": "configuration_update", "reasoning": {"effort": "disabled"},
        }

    def consumes(self, event: Any, event_type: str, get: Any) -> bool:
        if event_type in {"response.output_item.added", "response.output_item.done"}:
            item = get(event, "item")
            if get(item, "type") != "function_call" or get(item, "namespace") != "clock":
                return False
            if not self.enabled or get(item, "name") != "curr_time":
                raise ValueError("Unrecognized Codex clock call")
            item_id = get(item, "id")
            if isinstance(item_id, str) and item_id:
                self.item_ids.add(item_id)
            return True
        return event_type.startswith("response.function_call_arguments.") and get(event, "item_id") in self.item_ids

    def metadata(self) -> _Item:
        return {
            "transport": "codex",
            "turn_id": _turn_id(),
            "deadline": self.deadline,
            **({"mixed_call_ids": self.mixed_call_ids} if self.mixed_call_ids else {}),
            "clock_checks": [{"call_id": key, "output": text} for key, text in self.checks.items()],
        }

    def advance(self, request: _Item, response: Any) -> tuple[_Item | None, Any]:
        raw = response if isinstance(response, dict) else response.model_dump(mode="json", exclude_unset=True)
        output = raw.get("output") or []
        calls = [item for item in output if item.get("type") == "function_call" and item.get("namespace") == "clock"]
        if not calls and not self.usage:
            return None, response
        usage = _sum_usage(self.usage, raw.get("usage") or {})
        if calls:
            if not self.enabled or raw.get("status") != "completed" or len(self.checks) + len(calls) > _MAX_CLOCK_CALLS:
                raise ValueError("Codex clock unavailable, unfinished or over the per-request limit")
            order = [i.get("call_id") for i in output if i.get("type") in {"function_call", "custom_tool_call"}]
            if (
                not all(isinstance(k, str) and k.strip() for k in order)
                or len(set(order)) != len(order)
                or self.checks.keys() & set(order)
            ):
                raise ValueError("Missing or repeated Codex call identity")
            for call in calls:
                args = call.get("arguments")
                if (
                    not _is_clock(call)
                    or call.get("status", "completed") != "completed"
                    or not isinstance(args, str)
                    or json.loads(args) != {}
                ):
                    raise ValueError("Invalid clock.curr_time call")
            now = datetime.now(UTC).replace(microsecond=0)
            text = f"It is {_stamp(now)}."
            results = []
            for call in calls:
                key = call["call_id"]
                self.checks[key] = text
                results.append({"type": "function_call_output", "call_id": key, "output": text})
            if len(order) == len(calls):
                self.usage = usage
                history = [*request["input"], *output, *results]
                deadline = parse_utc_deadline(self.deadline)
                if not deadline or deadline - now <= _BUDGET - _REFRESH:
                    deadline = now + _BUDGET
                    self.deadline = deadline.isoformat()
                    history.append(
                        _developer(
                            f"The task deadline is {_stamp(deadline)}. This replaces the previous task deadline."
                        )
                    )
                history.extend(
                    [_reminder(now), {"type": "configuration_update", "reasoning": dict(request["reasoning"])}]
                )
                # The clock carries the identical local prefix. Never extend
                # media authority to arbitrary response-supplied roles/results.
                if self._media_input is request["input"] and all(
                    (_is_clock(item) or item.get("type") == "reasoning"
                     or (item.get("type") == "message" and item.get("role") == "assistant"))
                    and item.get("role") in (None, "assistant") for item in output
                ):
                    self._media_input = history
                else:
                    self._media_input = self._media_sources = None
                return {**request, "input": history}, None
            # Only the application loop may dispatch the other calls. Keep the
            # exact relative order so its next stateless request can answer both.
            self.mixed_call_ids = order
        return None, {**raw, "usage": usage, "output": [i for i in output if not _is_clock(i)]}
