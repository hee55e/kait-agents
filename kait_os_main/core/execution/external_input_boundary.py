"""External-input boundary propagation for ``run_cache``.

The ToolExecutor records that a run has observed a trust-unworthy source
(browser, web, and similar) by setting ``context['run_cache']
['_external_input_seen'] = True``. That single write is only useful if the
marker survives the three ways a run continues past its first turn:

1. **recursion / checkpoint / resume** -- the marker must be persisted into the
   checkpoint and restored on resume, and a resumed execution whose checkpoint
   carries no record must not silently downgrade to "nothing was seen".
2. **derived work** (``ai_network`` / subagent) -- a child execution builds a
   fresh ``run_cache``; it must inherit the boundary rather than restart clean.
3. **history re-projection** -- when only the re-projected transcript remains,
   the marker may be recovered from *structured tool-result signals* only.

Design constraints honoured here:

* **Monotonic within a run.** Nothing in this module ever clears the marker.
  ``mark_external_input_seen`` is the only writer and it only strengthens.
* **Strict JSON bool.** Only a real ``False`` can attest a clean cache.
  Malformed values, missing lineage on a derived run, and legacy checkpoints
  restrict rather than quietly clearing the boundary.
* **No text inference.** History recovery reads ``external_content.untrusted``
  from structured payloads. It never scans message text, so a transcript that
  merely *talks about* untrusted content cannot raise the flag.
* **False positives stay rare.** A fresh, non-derived run with no evidence is
  left unflagged; only runs whose provenance is genuinely unknown (derived
  work, or a resume from a checkpoint that predates this marker) are seeded
  conservatively to ``True``.

This module is deliberately dependency-free (stdlib ``typing`` only) so it can
be imported from orchestration, execution and tests without an import cycle.
"""

from __future__ import annotations

from collections.abc import Mapping, MutableMapping
from typing import Any

#: The run_cache marker written by the ToolExecutor.
EXTERNAL_INPUT_SEEN_KEY = "_external_input_seen"

# Canonical server-owned channels. These literals mirror their owners
# (``core.orchestration.graph.execution.context_keys`` and
# ``core.agents.worker_contract``); importing those here would create a cycle,
# so ``tests/test_external_input_boundary_contract.py`` asserts equality
# instead of trusting the copy.
SERVER_OWNED_PIPELINE_STATE_KEY = "_server_owned_pipeline_state"
SUBAGENT_WORKER_PIPELINE_KEY = "subagent_worker"
SUBAGENT_WORKER_EXECUTION_SOURCE = "subagent_worker"
SUBAGENT_FORK_SNAPSHOT_INPUT_KEY = "parent_session_snapshot"

#: Structured marker emitted by world/browser tool results.
EXTERNAL_CONTENT_KEY = "external_content"

#: Fields on a re-projected history row that may carry a tool result payload.
_RESULT_BEARING_FIELDS = ("metadata", "result", "tool_result", "payload", "response")


def external_input_seen(run_cache: Any) -> bool:
    """Missing in a fresh cache is clean. A present non-boolean is not."""
    return isinstance(run_cache, Mapping) and run_cache.get(EXTERNAL_INPUT_SEEN_KEY, False) is not False


def mark_external_input_seen(run_cache: Any) -> bool:
    """Strengthen the marker. Never clears it; returns whether it changed."""
    if not isinstance(run_cache, MutableMapping):
        return False
    if run_cache.get(EXTERNAL_INPUT_SEEN_KEY) is True:
        return False
    run_cache[EXTERNAL_INPUT_SEEN_KEY] = True
    return True


def propagate_external_input_seen(source_run_cache: Any, target_run_cache: Any) -> bool:
    """Carry a seen marker from a parent run into a derived run's cache."""
    if not external_input_seen(source_run_cache):
        return False
    return mark_external_input_seen(target_run_cache)


def _server_owned_state(execution_input: Any) -> Mapping[str, Any]:
    """The server-owned slice of an execution input (never caller filter params)."""
    if not isinstance(execution_input, Mapping):
        return {}
    state = execution_input.get(SERVER_OWNED_PIPELINE_STATE_KEY)
    return state if isinstance(state, Mapping) else {}


def is_derived_execution_input(execution_input: Any) -> bool:
    """True when this execution input belongs to a derived (subagent) run."""
    if not isinstance(execution_input, Mapping):
        return False
    metadata = execution_input.get('metadata')
    for envelope in (execution_input, metadata):
        if isinstance(envelope, Mapping) and str(envelope.get('source') or '') in {
            SUBAGENT_WORKER_EXECUTION_SOURCE, 'agent_delegate_tool',
            'worker_fact_terminal_parent_continuation', 'worker_fact', 'messenger',
        }:
            return True
    return SUBAGENT_WORKER_PIPELINE_KEY in _server_owned_state(execution_input)


def external_input_seen_from_execution_input(execution_input: Any) -> bool:
    """A derived run may carry the marker in its server-owned pipeline state."""
    return recorded_external_input_seen_from_execution_input(execution_input) is True


def recorded_external_input_seen_from_execution_input(execution_input: Any) -> bool | None:
    """The explicitly recorded marker in server-owned state, or ``None`` if absent.

    ``None`` and ``False`` are different facts: absent means the parent never
    recorded a boundary (unknown), while ``False`` is a trusted statement that
    no external input was observed.
    """
    state = _server_owned_state(execution_input)
    if EXTERNAL_INPUT_SEEN_KEY not in state:
        return None
    return external_input_seen(state)


def bind_child_boundary(child: dict, tool_context: Any) -> None:
    """Copy only the restriction bit into the server-owned envelope, never grants."""
    cache = tool_context.get('run_cache') if isinstance(tool_context, Mapping) else None
    state = dict(_server_owned_state(child))
    if (not isinstance(cache, Mapping) or external_input_seen(cache) or external_input_seen(state)
            or child.get('attachments')):
        state[EXTERNAL_INPUT_SEEN_KEY] = True
    else:
        state[EXTERNAL_INPUT_SEEN_KEY] = False
    child[SERVER_OWNED_PIPELINE_STATE_KEY] = state


def _declares_untrusted(payload: Any) -> bool:
    """Structured ``external_content.untrusted is True`` on a payload, if any."""
    if not isinstance(payload, Mapping):
        return False
    marker = payload.get(EXTERNAL_CONTENT_KEY)
    return isinstance(marker, Mapping) and marker.get("untrusted") is True


def _external_tool_row(row: Mapping[str, Any]) -> bool:
    name = str(row.get('name') or row.get('tool_name') or '').lower()
    return name in {'browser', 'world', 'messenger', 'skill_search', 'fetch_delegation_result'} or any(
        _declares_untrusted(row.get(key)) for key in ('content', 'result', 'output', 'tool_result')
    )


def snapshot_entries_declare_external_input(entries: Any) -> bool:
    """Recover the boundary from re-projected rows using tool-result signals only.

    Only the structured ``external_content`` marker counts. Message text is
    never inspected, so prose that mentions untrusted content cannot raise it.
    """
    if not isinstance(entries, (list, tuple)):
        return False
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        if _declares_untrusted(entry):
            return True
        role = str(entry.get('role') or entry.get('sender_type') or '').lower()
        if role in {'tool', 'function'} and _external_tool_row(entry):
            return True
        content = entry.get('content')
        if isinstance(content, (list, tuple)):
            for part in content:
                if not isinstance(part, Mapping):
                    continue
                if part.get('type') in {'tool_result', 'function_call_output', 'web_search_call'}:
                    if part.get('type') == 'web_search_call' or _external_tool_row(part):
                        return True
        for field in _RESULT_BEARING_FIELDS:
            if _declares_untrusted(entry.get(field)):
                return True
    return False


def _snapshot_entries(execution_input: Any) -> list[Any]:
    """The parent-snapshot rows a forked worker inherited, if present."""
    if not isinstance(execution_input, Mapping):
        return []
    envelope = execution_input.get(SUBAGENT_FORK_SNAPSHOT_INPUT_KEY)
    if not isinstance(envelope, Mapping):
        return []
    body = envelope.get("body")
    entries = body.get("entries") if isinstance(body, Mapping) else None
    return entries if isinstance(entries, list) else []


def seed_derived_run_cache_external_input_seen(
    run_cache: Any,
    *,
    execution_input: Any,
) -> bool:
    """Seed a derived run's ``run_cache`` from the boundary it inherited.

    Order of evidence, strongest first:

    1. the marker already present in ``run_cache`` (monotonic, untouched);
    2. any structured external observation in the inherited snapshot;
    3. the explicitly recorded boundary in the server-owned pipeline state;
    4. otherwise, a derived run is seeded ``True`` -- it was spawned from a
       parent turn whose observations were never recorded, so the conservative
       choice is to keep the restriction.

    A non-derived run with no evidence is left unflagged (fewest false
    positives for ordinary conversation and internal-tool-only turns).
    """
    if not isinstance(run_cache, MutableMapping):
        return False
    if external_input_seen(run_cache) or snapshot_entries_declare_external_input(_snapshot_entries(execution_input)):
        return mark_external_input_seen(run_cache)
    recorded = recorded_external_input_seen_from_execution_input(execution_input)
    if recorded is not None:
        return mark_external_input_seen(run_cache) if recorded else False
    if is_derived_execution_input(execution_input):
        return mark_external_input_seen(run_cache)
    return False


def seed_resumed_run_cache_external_input_seen(run_cache: Any) -> bool:
    """Seed a resumed run whose checkpoint carries no boundary record.

    A checkpoint written by this code always records the marker explicitly
    (``True`` or ``False``), so a present key is trustworthy evidence and is
    left exactly as-is. An absent key means the checkpoint predates the marker:
    the run's observations are unknown, so resume conservatively to ``True``.
    """
    if not isinstance(run_cache, MutableMapping):
        return False
    if isinstance(run_cache.get(EXTERNAL_INPUT_SEEN_KEY), bool):
        return False
    return mark_external_input_seen(run_cache)
