"""``http_json`` as the first :class:`ParkWatchSource` implementation.

This is a pure move, not a redesign: the URL/JSON-path validation and the
``changed_from``/``equals`` comparison were previously inlined in
``ParkWatchSpec.journal_binding`` and ``park_watcher.evaluate_condition``. They
now live here because they are properties of *this* source, not of the watch
contract -- which is exactly why the contract could not admit a second source.

Nothing about the on-disk shape changes. ``kind``/``target``/``interval_seconds``
keep their names and their values, so a park admitted by an earlier release stays
readable, and the wire behavior of an existing watch is byte-identical.

``changed_from`` and ``equals`` are mutually exclusive: the first says "wake me
when this is no longer the value I saw", the second says "wake me when this
becomes true". Both are expressed against one JSON path so the condition stays
checkable by a single fetch.
"""
from __future__ import annotations

import json
from collections.abc import Mapping

from kait_os_main.core.execution.park_wait import (
    PARK_WATCH_HTTP_JSON,
    ParkObservation,
    ParkVerificationRequired,
    ParkWatchContext,
    ParkWatchSpec,
    opaque_identifier,
    register_watch_source,
)

# The keys this source understands. An unknown key is refused rather than
# ignored: a condition the author wrote but this source silently dropped would
# report "not met" forever while looking well-formed.
_TARGET_KEYS = frozenset({"url", "json_path", "changed_from", "equals"})

_MISSING = object()


def _json_path_value(payload: object, json_path: str) -> object:
    """Resolve a dotted path, returning ``_MISSING`` when it does not resolve.

    ``_MISSING`` is distinct from ``None`` on purpose: a path that is absent must
    never be mistaken for a value that changed, or every unreachable watch would
    report ``condition_met`` on its first poll.
    """
    current: object = payload
    for part in json_path.split("."):
        if not part:
            return _MISSING
        if isinstance(current, Mapping):
            if part not in current:
                return _MISSING
            current = current[part]
        elif isinstance(current, list):
            try:
                index = int(part)
            except ValueError:
                return _MISSING
            if index < 0 or index >= len(current):
                return _MISSING
            current = current[index]
        else:
            return _MISSING
    return current


def _condition_text(value: object) -> str:
    """Render a JSON value the way the condition's author wrote it.

    ``str(True)`` is ``"True"``, so a condition written as ``equals: "true"``
    would never match a real JSON boolean and the park would silently wait out
    its whole deadline. JSON scalars are therefore rendered in JSON spelling.
    """
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, (int, float)):
        return json.dumps(value)
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def evaluate_condition(spec: ParkWatchSpec, payload: object) -> ParkObservation:
    """Whether the watched state now satisfies the park's condition.

    ``changed_from`` asks "is it no longer what I saw"; ``equals`` asks "is it now
    this". Both are compared as text because the journal stores the target as
    opaque strings, so the value is rendered in JSON spelling rather than by
    Python's ``str``.
    """
    target = spec.target
    json_path = str(target.get("json_path"))
    value = _json_path_value(payload, json_path)
    if value is _MISSING:
        return ParkObservation(False, f"path_missing:{json_path}")
    current = _condition_text(value)
    if "changed_from" in target:
        expected = str(target["changed_from"])
        return ParkObservation(
            current != expected, f"changed_from:{expected}->{current}"
        )
    expected = str(target["equals"])
    return ParkObservation(current == expected, f"equals:{expected}=={current}")


class HttpJsonWatchSource:
    """Polls one http(s) URL and compares one JSON path against the condition."""

    kind = PARK_WATCH_HTTP_JSON

    def normalize_target(self, target: Mapping) -> dict[str, str]:
        if not isinstance(target, Mapping):
            raise ParkVerificationRequired("park watch target must be a mapping")
        unknown = set(target) - _TARGET_KEYS
        if unknown:
            raise ParkVerificationRequired("park watch target has unknown keys")
        url = target.get("url")
        json_path = target.get("json_path")
        if not isinstance(url, str) or not url.startswith(("http://", "https://")) or len(url) > 2000:
            raise ParkVerificationRequired("park watch url must be an http(s) url")
        if not isinstance(json_path, str) or not opaque_identifier(json_path):
            raise ParkVerificationRequired("park watch json_path must be an opaque path")
        has_from = "changed_from" in target
        has_equals = "equals" in target
        if has_from == has_equals:
            raise ParkVerificationRequired(
                "park watch needs exactly one of changed_from or equals"
            )
        return {key: str(value) for key, value in target.items()}

    async def observe(self, spec: ParkWatchSpec, context: ParkWatchContext) -> ParkObservation:
        """Fetch once and compare. Transport errors propagate to the caller.

        A failed fetch is not evidence of anything, so it must not be reported as
        an observation: the watcher turns the exception into a ``fetch_failed``
        detail and leaves the deadline to decide the outcome.
        """
        fetch = context.fetch_json
        if fetch is None:
            # Without a fetcher this source cannot see anything. Saying so is the
            # only honest answer; reporting "not met" would look like a condition
            # that simply had not moved yet.
            return ParkObservation(False, "capability_missing:fetch_json")
        payload = await fetch(str(spec.target.get("url")))
        return evaluate_condition(spec, payload)


HTTP_JSON_WATCH_SOURCE = register_watch_source(HttpJsonWatchSource())
