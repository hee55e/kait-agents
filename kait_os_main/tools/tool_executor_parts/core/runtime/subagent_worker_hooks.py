"""Tool lifecycle hooks (Claude Code ``hooks:`` parity, KAIT owners only).

Two hook sources share this runner: a subagent worker's agent type (worker
scope) and the Owner's ``ProcessorUnit.config["hooks"]`` policy
(``core/agents/processor_hooks.py``, every tool call of the processor, run
before worker hooks, occurrence keys prefixed ``processor:``). The worker
wording below applies to both.

A hook is a *registered tool* declared on the worker's agent type. It runs
synchronously at a tool lifecycle point of the worker's own tool calls:

    PreToolUse   before the call is dispatched; a failing hook VETOES the call
    PostToolUse  after the call returned; observes, never alters the result
    Stop         when the worker turn finalizes; observes (see worker_adapter)

Every hook runs through the SAME Tool Execution Gate as the worker's own
calls, under the same authorization operation (Owner document, ancestor
documents, worker narrowing, permission mode): a hook can only reach a tool
the worker itself may execute (validated at spawn against the frozen
narrowing) and creates no privilege. Hook calls carry ``subagent_hook_active``
so hooks never trigger hooks (no recursion), and each (event, tool_call_id,
hook index) runs at most once per execution (idempotent on retry).

Hook ``args`` are the declared literal args with ``{{placeholder}}`` string
substitution: tool_name, tool_input, tool_response, event, worker_id,
agent_type, final_output. Structured inputs are JSON-encoded and truncated to
``HOOK_PAYLOAD_MAX_CHARS`` so a hook can never smuggle unbounded content.

Approval and denial of the HOOK's own call stay the gate's: a PreToolUse hook
whose tool needs Owner approval raises the real ``HITLInterrupt`` (before any
effect of the observed call) and a denied hook tool raises the real
permission error; neither is converted into a synthetic veto. PostToolUse and
Stop hooks run after an effect, so they can never pause or retry the turn:
an approval demand there is recorded as ``hook_requires_approval``.

Exactly-once
------------
Every hook occurrence is ``(event, tool_call_id, index, hook tool)``. An
occurrence may need several ATTEMPTS (the hook's own gate can demand Owner
approval before it dispatches), so ownership is per attempt generation and
lives in the execution event journal (``subagent_hook`` facts, isolated
committed session, idempotency keys):

    ``subagent_hook:<key>:attempt:<g>``  taken BEFORE the hook tool runs;
                                        exactly one holder per generation
    ``subagent_hook:<key>:pending:<g>``  attempt g ended BEFORE dispatch (the
                                        gate raised: approval wait / denial),
                                        so no effect happened and generation
                                        g+1 may be attempted
    ``subagent_hook:<key>:verdict``      terminal outcome of the occurrence

Consequences, all fail-closed on doubt:

* a journaled verdict is replayed without re-running the hook;
* an attempt claimed with neither a pending nor a verdict means the hook may
  already have had its effect (crash, cancellation, lost verdict write): the
  occurrence is never re-run, for ANY event, and a PreToolUse hook vetoes;
* a pending fact authorizes exactly ONE further attempt, not perpetual
  re-execution: the retry after approval takes generation g+1 and its own
  claim, so two concurrent retries cannot both execute;
* attempts are bounded by ``HOOK_MAX_ATTEMPTS``.

The gate remains the approval owner: a retry re-enters it, so the CURRENT
Owner decision governs the attempt. Every run is bounded by
``HOOK_TIMEOUT_SECONDS``; a timeout is an unknown effect (terminal, fail
closed) and cancellation is propagated, never swallowed. Without an execution
id there is no durable occurrence and the receipt says so (``durable: False``).
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

logger = logging.getLogger(__name__)

HOOK_PAYLOAD_MAX_CHARS = 8_000
HOOK_ACTIVE_CONTEXT_KEY = "subagent_hook_active"
HOOK_RECEIPTS_CACHE_KEY = "_subagent_hook_receipts"
HOOK_VETO_ERROR_CODE = "subagent_hook_vetoed"
HOOK_JOURNAL_EVENT_TYPE = "subagent_hook"
HOOK_JOURNAL_SOURCE = "subagent_worker_hooks"
HOOK_TIMEOUT_SECONDS = 60.0
# Attempts per occurrence (each further attempt needs a `pending` fact proving
# the previous one ended before dispatch).
HOOK_MAX_ATTEMPTS = 4
_PLACEHOLDER = re.compile(r"\{\{\s*([a-z_]+)\s*\}\}")
# Keys a hook call must never inherit from the call it observes: approvals are
# per exact action, and the observed call's snapshot is not the hook's.
_STRIPPED_CONTEXT_KEYS = (
    "approved_actions",
    "approved_tool_names",
    "skip_hitl",
    "authorization_snapshot",
    "_active_authorization_decision",
    "tool_authorization",
    "authorization_document",
    "trusted_authorization_document",
)


def _bounded_json(value: Any) -> str:
    try:
        text = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    except Exception:  # noqa: BLE001 - representation only
        text = str(value)
    if len(text) > HOOK_PAYLOAD_MAX_CHARS:
        return text[:HOOK_PAYLOAD_MAX_CHARS] + f"...[truncated {len(text) - HOOK_PAYLOAD_MAX_CHARS} chars]"
    return text


def render_hook_args(declared: dict[str, Any], variables: dict[str, str]) -> dict[str, Any]:
    """Substitute ``{{name}}`` placeholders in string values (recursively)."""

    def _render(value: Any) -> Any:
        if isinstance(value, str):
            return _PLACEHOLDER.sub(lambda match: variables.get(match.group(1), match.group(0)), value)
        if isinstance(value, dict):
            return {str(key): _render(item) for key, item in value.items()}
        if isinstance(value, list):
            return [_render(item) for item in value]
        return value

    return _render(dict(declared or {}))


def hook_variables(
    *,
    event: str,
    contract: Any,
    tool_name: str | None,
    tool_input: Any = None,
    tool_response: Any = None,
    final_output: str | None = None,
) -> dict[str, str]:
    return {
        "event": event,
        "worker_id": str(getattr(contract, "worker_id", "") or ""),
        "agent_type": str(getattr(contract, "agent_type", "") or ""),
        "tool_name": str(tool_name or ""),
        "tool_input": _bounded_json(tool_input if tool_input is not None else {}),
        "tool_response": _bounded_json(tool_response if tool_response is not None else None),
        "final_output": (final_output or "")[:HOOK_PAYLOAD_MAX_CHARS],
    }


def hook_vetoed(result: Any) -> tuple[bool, str | None]:
    """A PreToolUse hook vetoes when its tool result is a failure or says deny/block."""
    if isinstance(result, dict):
        if result.get("success") is False or str(result.get("status") or "").lower() in {"error", "denied", "failed"}:
            error = result.get("error")
            message = error.get("message") if isinstance(error, dict) else error
            return True, str(message or result.get("error_code") or "hook_failed")
        decision = str(result.get("decision") or result.get("permissionDecision") or "").strip().lower()
        if decision in {"deny", "block"}:
            return True, str(result.get("reason") or result.get("permissionDecisionReason") or decision)
        return False, None
    if result is None or result is False:
        return True, "hook_returned_nothing"
    return False, None


def build_hook_context(execution_context: dict[str, Any], *, event: str, index: int, tool_call_id: str | None) -> dict[str, Any]:
    context = {key: value for key, value in execution_context.items() if key not in _STRIPPED_CONTEXT_KEYS}
    run_cache = execution_context.get("run_cache")
    if isinstance(run_cache, dict):
        context["run_cache"] = {
            key: value for key, value in run_cache.items() if key not in {"_approved_actions", "_approved_tool_names"}
        }
    context[HOOK_ACTIVE_CONTEXT_KEY] = True
    context["subagent_hook_event"] = event
    context["tool_call_id"] = f"{tool_call_id or 'call'}:hook:{event}:{index}"
    return context


def _gate_exception_types() -> tuple[type[BaseException], ...]:
    """The gate's own approval/denial exceptions (never converted into hook verdicts)."""
    types: list[type[BaseException]] = []
    try:
        from kait_os_main.core.permissions.approval_policy import HITLInterrupt

        types.append(HITLInterrupt)
    except Exception:  # noqa: BLE001
        pass
    try:
        from kait_os_main.core.runtime import service_ports

        types.append(service_ports.get_tool_permission_error_type())
    except Exception:  # noqa: BLE001
        pass
    return tuple(types) or (KeyboardInterrupt,)


def _execution_id(execution_context: dict[str, Any]) -> str | None:
    from uuid import UUID

    raw = execution_context.get("execution_id")
    if raw in (None, ""):
        return None
    try:
        return str(UUID(str(raw)))
    except (TypeError, ValueError):
        return None


def _row_data(row: Any) -> dict[str, Any]:
    """Canonical journal payload reader (payload.version/data), never a DTO attribute."""
    from kait_os_main.services.execution.restart_recovery_classification import event_data

    data = event_data(row)
    return dict(data) if isinstance(data, dict) else {}


def _validate_hook_fact(
    data: dict[str, Any], *, key: str, phase: str, generation: int | None = None
) -> dict[str, Any] | None:
    """A hook fact is trusted only when it names this key/phase/generation."""
    if str(data.get("key") or "") != key or str(data.get("phase") or "") != phase:
        return None
    if phase == "verdict" and not isinstance(data.get("vetoed"), bool):
        return None
    if generation is not None:
        stored = data.get("generation")
        if isinstance(stored, bool) or not isinstance(stored, int) or stored != generation:
            return None
    if phase == "attempt" and not str(data.get("claim_token") or "").strip():
        return None
    return data


def _is_duplicate_attempt_error(exc: BaseException) -> bool:
    """Canonical journal predicate for 'this idempotency key is already taken'."""
    try:
        from kait_os_main.services.execution.journal_writer import _is_unique_violation

        if _is_unique_violation(exc):
            return True
    except Exception:  # noqa: BLE001 - fall back to the message below
        pass
    text = f"{type(exc).__name__}: {exc}".lower()
    return "integrityerror" in text or "unique constraint" in text or "duplicate key" in text


def _hook_fact_key(key: str, phase: str, generation: int | None = None) -> str:
    if generation is None:
        return f"{HOOK_JOURNAL_EVENT_TYPE}:{key}:{phase}"
    return f"{HOOK_JOURNAL_EVENT_TYPE}:{key}:{phase}:{generation}"


async def _journal_lookup(execution_id: str, idempotency_key: str) -> dict[str, Any] | None:
    from kait_os_main.crud.execution import crud_execution_event_journal
    from kait_os_main.db_models import database as db_runtime

    async with db_runtime.AsyncSessionLocal() as db:
        row = await crud_execution_event_journal.get_execution_event_by_idempotency_key(
            db, execution_id=execution_id, idempotency_key=idempotency_key
        )
        if row is None:
            return None
        return _row_data(row)


async def _journal_append(execution_id: str, idempotency_key: str, data: dict[str, Any]) -> dict[str, Any] | None:
    """Append (or return the existing idempotent fact); the CANONICAL row data is returned."""
    from kait_os_main.services.execution.journal_writer import append_execution_event_isolated

    row = await append_execution_event_isolated(
        execution_id=execution_id,
        event_type=HOOK_JOURNAL_EVENT_TYPE,
        data=data,
        source=HOOK_JOURNAL_SOURCE,
        idempotency_key=idempotency_key,
    )
    if row is None:
        return None
    return _row_data(row)


async def durable_hook_acquire(
    execution_context: dict[str, Any], key: str, data: dict[str, Any]
) -> tuple[str, dict[str, Any]]:
    """Decide, durably, whether THIS process may run this hook occurrence now.

    Returns one of:
      ``('verdict', fact)``      terminal outcome exists; replay it
      ``('owned', {generation})`` this process owns attempt ``generation``
      ``('in_flight', {...})``   an attempt is claimed with no pending/verdict:
                                 the effect is unknown, never re-run
      ``('exhausted', {...})``   attempt budget spent
      ``('malformed'|'unavailable', {...})`` the journal cannot vouch for it
      ``('local', {generation: 0})`` no durable occurrence (no execution id)
    """
    import uuid

    execution_id = _execution_id(execution_context)
    if execution_id is None:
        return "local", {"generation": 0}
    try:
        verdict = await _journal_lookup(execution_id, _hook_fact_key(key, "verdict"))
        if verdict is not None:
            valid = _validate_hook_fact(verdict, key=key, phase="verdict")
            return ("verdict", valid) if valid is not None else ("malformed", verdict)

        # Attempt generation = how many attempts ended BEFORE dispatch.
        generation = 0
        while generation < HOOK_MAX_ATTEMPTS:
            pending = await _journal_lookup(execution_id, _hook_fact_key(key, "pending", generation))
            if pending is None:
                break
            if _validate_hook_fact(pending, key=key, phase="pending", generation=generation) is None:
                return "malformed", pending
            generation += 1
        else:
            return "exhausted", {"generation": generation}

        attempt_key = _hook_fact_key(key, "attempt", generation)
        token = uuid.uuid4().hex
        payload = {"key": key, "phase": "attempt", "generation": generation, "claim_token": token, **data}
        try:
            stored = await _journal_append(execution_id, attempt_key, payload)
        except Exception as exc:  # noqa: BLE001 - a same-key append IS another holder
            # A duplicate-key violation is definitive: someone else owns this
            # attempt even if their transaction has not become visible to this
            # session yet. Only a different failure is "cannot be proven".
            if _is_duplicate_attempt_error(exc):
                existing = await _journal_lookup(execution_id, attempt_key)
                return "in_flight", {"generation": generation, "holder": (existing or {}).get("claim_token")}
            existing = await _journal_lookup(execution_id, attempt_key)
            if existing is not None:
                return "in_flight", {"generation": generation, "holder": existing.get("claim_token")}
            logger.warning("[SubagentWorker] hook attempt claim failed for %s: %s", key, exc)
            return "unavailable", {"error": str(exc), "generation": generation}
        if stored is None or str(stored.get("claim_token") or "") != token:
            # The idempotent writer returned an EXISTING attempt: someone else
            # owns this generation (concurrent retry) or owned it and crashed.
            return "in_flight", {"generation": generation, "holder": (stored or {}).get("claim_token")}
        return "owned", {"generation": generation}
    except Exception as exc:  # noqa: BLE001 - journal unavailable is reported, not hidden
        logger.warning("[SubagentWorker] hook journal lookup failed for %s: %s", key, exc)
        return "unavailable", {"error": str(exc)}


async def durable_hook_pending(
    execution_context: dict[str, Any], key: str, generation: int, data: dict[str, Any]
) -> bool:
    """Record that attempt ``generation`` ended BEFORE dispatch (gate wait / denial, no effect)."""
    execution_id = _execution_id(execution_context)
    if execution_id is None:
        return False
    try:
        await _journal_append(
            execution_id,
            _hook_fact_key(key, "pending", generation),
            {"key": key, "phase": "pending", "generation": generation, **data},
        )
        return True
    except Exception as exc:  # noqa: BLE001 - without this fact the retry fails closed, which is safe
        logger.warning("[SubagentWorker] hook journal pending mark failed for %s: %s", key, exc)
        return False


async def durable_hook_verdict(execution_context: dict[str, Any], key: str, receipt: dict[str, Any]) -> bool:
    execution_id = _execution_id(execution_context)
    if execution_id is None:
        return False
    try:
        await _journal_append(
            execution_id,
            _hook_fact_key(key, "verdict"),
            {
                "key": key,
                "phase": "verdict",
                **{k: v for k, v in receipt.items() if k not in {"replayed", "phase", "key"}},
            },
        )
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("[SubagentWorker] hook journal verdict failed for %s: %s", key, exc)
        return False


def _receipt_store(execution_context: dict[str, Any]) -> dict[str, Any] | None:
    run_cache = execution_context.get("run_cache")
    if not isinstance(run_cache, dict):
        return None
    store = run_cache.get(HOOK_RECEIPTS_CACHE_KEY)
    if not isinstance(store, dict):
        store = {}
        run_cache[HOOK_RECEIPTS_CACHE_KEY] = store
    return store


async def run_worker_tool_hooks(
    executor: Any,
    *,
    event: str,
    contract: Any,
    tool_name: str,
    tool_args: dict[str, Any],
    execution_context: dict[str, Any],
    authorization_operation_id: object | None,
    tool_response: Any = None,
) -> list[dict[str, Any]]:
    """Run the worker's ``event`` hooks matching ``tool_name``; return receipts.

    Raises ``PermissionError`` (subclass-free, caller maps to the gate's
    permission error) when a PreToolUse hook vetoes. Hook failures on other
    events are recorded, never raised.
    """
    if execution_context.get(HOOK_ACTIVE_CONTEXT_KEY):
        return []  # a hook call never triggers hooks
    hooks = contract.hooks_for(event, tool_name)
    if not hooks:
        return []
    from kait_os_main.tools.tool_registry import get_utcp_manual

    receipts: list[dict[str, Any]] = []
    store = _receipt_store(execution_context)
    tool_call_id = str(execution_context.get("tool_call_id") or "").strip() or None
    variables = hook_variables(
        event=event, contract=contract, tool_name=tool_name, tool_input=tool_args, tool_response=tool_response
    )
    for index, hook in enumerate(hooks):
        hook_tool = str(hook.get("tool") or "")
        key_prefix = str(getattr(contract, "hook_key_prefix", "") or "")
        key = f"{key_prefix}{event}:{tool_call_id}:{index}:{hook_tool}" if tool_call_id else None
        # Durable occurrence (journal) wins over the in-process cache: the
        # attempt is acquired BEFORE anything is executed.
        acquisition, acquired = (
            await durable_hook_acquire(
                execution_context, key, {"event": event, "hook_tool": hook_tool, "tool_name": tool_name, "index": index}
            )
            if key
            else ("local", {"generation": 0})
        )
        if acquisition == "verdict" and isinstance(acquired, dict):
            receipt = {k: v for k, v in acquired.items() if k not in {"key", "phase", "claim_token", "generation"}}
            receipt.update({"replayed": True, "durable": True})
            if store is not None and key:
                store[key] = dict(receipt)
            receipts.append(receipt)
            if event == "PreToolUse" and receipt.get("vetoed"):
                raise PermissionError(receipt.get("reason") or "vetoed by hook")
            continue
        if acquisition in {"in_flight", "exhausted", "malformed", "unavailable"}:
            # in_flight: an attempt is claimed with no pending/verdict, so the
            # hook tool may already have had its effect (crash, cancellation,
            # lost verdict write) or another process is running it right now.
            # exhausted/malformed/unavailable: the journal cannot vouch for a
            # new attempt. All fail closed: PreToolUse vetoes the observed
            # call, observe-only hooks are skipped. Never a second effect.
            reason = {
                "in_flight": "another attempt of this hook occurrence is unresolved; effect unknown, not re-run",
                "exhausted": f"hook occurrence exceeded {HOOK_MAX_ATTEMPTS} attempts",
                "malformed": "journaled hook fact does not validate for this occurrence",
                "unavailable": "hook journal unavailable; occurrence cannot be proven",
            }[acquisition]
            receipt = {"event": event, "hook_tool": hook_tool, "tool_name": tool_name, "vetoed": event == "PreToolUse",
                       "ok": False, "error": f"reconciled_{acquisition}", "reason": reason, "durable": False}
            if store is not None and key:
                store[key] = dict(receipt)
            receipts.append(receipt)
            if receipt["vetoed"]:
                raise PermissionError(reason)
            continue
        if key and store is not None and key in store:
            receipt = dict(store[key])
            receipt["replayed"] = True
            receipts.append(receipt)
            if event == "PreToolUse" and receipt.get("vetoed"):
                raise PermissionError(receipt.get("reason") or "vetoed by hook")
            continue
        generation = int(acquired.get("generation") or 0) if isinstance(acquired, dict) else 0
        receipt: dict[str, Any] = {
            "event": event,
            "hook_tool": hook_tool,
            "tool_name": tool_name,
            "vetoed": False,
            "durable": acquisition == "owned",
            "attempt": generation,
        }
        if generation:
            # This attempt exists because the gate stopped a previous one
            # before dispatch; the gate re-decides it now.
            receipt["approval_retry"] = True
        manual = None
        if hook_tool.strip().lower() == str(tool_name or "").strip().lower():
            # A hook implemented by the very tool it observes would re-enter
            # that tool's execution lock from inside it: a configuration
            # error, refused explicitly (veto for PreToolUse) instead of a hang.
            receipt["error"] = "hook_tool_equals_observed_tool"
            receipt["vetoed"] = event == "PreToolUse"
            receipt["ok"] = False
            receipt["reason"] = f"hook tool '{hook_tool}' cannot observe itself"
            if key and store is not None:
                store[key] = dict(receipt)
            receipts.append(receipt)
            if receipt["vetoed"]:
                raise PermissionError(receipt["reason"])
            continue
        try:
            manual = get_utcp_manual(hook_tool)
        except Exception as exc:  # noqa: BLE001 - explicit receipt below
            receipt["error"] = f"hook_manual_lookup_failed:{exc}"
        if manual is None:
            receipt.setdefault("error", "hook_tool_not_registered")
            receipt["vetoed"] = event == "PreToolUse"
            receipt["reason"] = f"hook tool '{hook_tool}' is not a registered tool"
        else:
            hook_args = render_hook_args(hook.get("args") or {}, variables)
            hook_context = build_hook_context(execution_context, event=event, index=index, tool_call_id=tool_call_id)
            gate_exceptions = _gate_exception_types()
            try:
                import asyncio

                if authorization_operation_id is not None and hasattr(executor, "_execute_authorization_operation"):
                    # Same authorization operation as the observed call: the
                    # already-hydrated Owner/ancestor documents govern the hook.
                    result = await asyncio.wait_for(
                        executor._execute_authorization_operation(
                            manual, hook_args, context=hook_context, authorization_operation_id=authorization_operation_id
                        ),
                        timeout=HOOK_TIMEOUT_SECONDS,
                    )
                else:
                    result = await asyncio.wait_for(executor.execute(manual, hook_args, hook_context), timeout=HOOK_TIMEOUT_SECONDS)
                vetoed, reason = hook_vetoed(result) if event == "PreToolUse" else (False, None)
                receipt["vetoed"] = vetoed
                receipt["reason"] = reason
                receipt["ok"] = not vetoed and not (isinstance(result, dict) and result.get("success") is False)
            except asyncio.CancelledError:
                raise
            except asyncio.TimeoutError:
                # Ambiguous: the hook may have run. Truthful terminal verdict,
                # fail closed for PreToolUse; never re-run.
                receipt.update({"ok": False, "vetoed": event == "PreToolUse", "error": "hook_timed_out",
                                "reason": f"hook '{hook_tool}' exceeded {HOOK_TIMEOUT_SECONDS:.0f}s; effect unknown"})
            except gate_exceptions as gate_exc:
                if event == "PreToolUse":
                    # Real Owner approval / denial of the hook call, raised
                    # BEFORE dispatch (no effect). Journaled as pending for
                    # THIS attempt, which authorizes exactly one further
                    # attempt (generation + 1) with its own claim.
                    if key and receipt.get("durable"):
                        await durable_hook_pending(
                            execution_context,
                            key,
                            generation,
                            {"gate": type(gate_exc).__name__, "hook_tool": hook_tool, "event": event},
                        )
                    raise
                receipt["error"] = f"hook_requires_approval:{type(gate_exc).__name__}"
                receipt["ok"] = False
                receipt["reason"] = "observe-only hook cannot pause the turn for approval"
            except Exception as exc:  # noqa: BLE001 - a failing hook is a veto only for PreToolUse
                receipt["error"] = f"{type(exc).__name__}: {exc}"
                receipt["ok"] = False
                receipt["vetoed"] = event == "PreToolUse"
                receipt["reason"] = f"hook '{hook_tool}' failed: {exc}"
        if key and store is not None:
            store[key] = dict(receipt)
        if key and receipt.get("durable"):
            await durable_hook_verdict(execution_context, key, receipt)
        receipts.append(receipt)
        logger.info(
            "[SubagentWorker] hook %s tool=%s hook_tool=%s vetoed=%s ok=%s durable=%s",
            event, tool_name, hook_tool, receipt.get("vetoed"), receipt.get("ok"), receipt.get("durable"),
        )
        if event == "PreToolUse" and receipt.get("vetoed"):
            raise PermissionError(receipt.get("reason") or f"vetoed by hook '{hook_tool}'")
    return receipts


async def _run_stop_hook_entries(
    *,
    executor: Any,
    source: Any,
    base_context: dict[str, Any],
    final_output: str | None,
    occurrence_id: str | None,
) -> list[dict[str, Any]]:
    """Observe-only ``Stop`` hooks of one hook source (worker contract or processor policy)."""
    receipts: list[dict[str, Any]] = []
    variables = hook_variables(event="Stop", contract=source, tool_name=None, final_output=final_output)
    from kait_os_main.tools.tool_registry import get_utcp_manual

    for index, hook in enumerate(source.hooks_for("Stop")):
        hook_tool = str(hook.get("tool") or "")
        receipt: dict[str, Any] = {"event": "Stop", "hook_tool": hook_tool, "vetoed": False}
        manual = None
        try:
            manual = get_utcp_manual(hook_tool)
        except Exception as exc:  # noqa: BLE001
            receipt["error"] = f"hook_manual_lookup_failed:{exc}"
        if manual is None:
            receipt.setdefault("error", "hook_tool_not_registered")
            receipt["ok"] = False
        else:
            hook_context = build_hook_context(base_context, event="Stop", index=index, tool_call_id=occurrence_id)
            try:
                result = await executor.execute(manual, render_hook_args(hook.get("args") or {}, variables), hook_context)
                receipt["ok"] = not (isinstance(result, dict) and result.get("success") is False)
            except _gate_exception_types() as gate_exc:
                receipt["ok"] = False
                receipt["error"] = f"hook_requires_approval:{type(gate_exc).__name__}"
            except Exception as exc:  # noqa: BLE001 - observe-only
                receipt["ok"] = False
                receipt["error"] = f"{type(exc).__name__}: {exc}"
        receipts.append(receipt)
        logger.info("[ToolHooks] Stop hook hook_tool=%s ok=%s", hook_tool, receipt.get("ok"))
    return receipts


def _stop_hook_base_context() -> dict[str, Any]:
    from kait_os_main.tools.tool_context import get_tool_execution_context

    base_context = get_tool_execution_context()
    base_context = dict(base_context) if isinstance(base_context, dict) else {}
    base_context.pop("tool_call_id", None)
    return base_context


async def run_worker_stop_hooks(
    *,
    executor: Any,
    pipeline_state: Any,
    final_output: str | None,
) -> list[dict[str, Any]]:
    """Run the worker's ``Stop`` hooks once the turn's final output is known.

    Observe-only (a Stop hook can neither veto the turn nor force another
    iteration: no loop is created). Runs through the worker's own tool
    executor with the live tool execution context (server-owned contract,
    narrowing, permission mode), so a Stop hook is exactly as authorized as
    the worker's own calls.
    """
    if not isinstance(pipeline_state, dict) or pipeline_state.get("subagent_worker") is None or executor is None:
        return []  # plain turn: no worker module is touched
    from kait_os_main.core.agents.worker_contract import extract_worker_contract_from_pipeline_state

    contract = extract_worker_contract_from_pipeline_state(pipeline_state)
    if contract is None or not getattr(contract, "hooks", None) or not contract.hooks_for("Stop"):
        return []
    base_context = _stop_hook_base_context()
    base_context.setdefault("subagent_worker", contract.to_payload())
    return await _run_stop_hook_entries(
        executor=executor,
        source=contract,
        base_context=base_context,
        final_output=final_output,
        occurrence_id=contract.worker_id,
    )


async def run_processor_stop_hooks(*, executor: Any, final_output: str | None) -> list[dict[str, Any]]:
    """Run the Owner processor policy's ``Stop`` hooks for any turn (worker or not).

    Observe-only like worker Stop hooks. The source is the server-owned
    ``processor_hooks`` projection in the live tool execution context; a
    malformed policy runs nothing here (its PreToolUse veto already blocked
    every tool call of the turn).
    """
    if executor is None:
        return []
    from kait_os_main.core.agents.processor_hooks import processor_hook_source_from_context

    base_context = _stop_hook_base_context()
    source = processor_hook_source_from_context(base_context)
    if source is None or source.invalid_reason or not source.hooks_for("Stop"):
        return []
    return await _run_stop_hook_entries(
        executor=executor,
        source=source,
        base_context=base_context,
        final_output=final_output,
        occurrence_id=str(base_context.get("execution_id") or "") or None,
    )


__all__ = [
    "HOOK_ACTIVE_CONTEXT_KEY",
    "HOOK_PAYLOAD_MAX_CHARS",
    "HOOK_RECEIPTS_CACHE_KEY",
    "HOOK_VETO_ERROR_CODE",
    "HOOK_MAX_ATTEMPTS",
    "build_hook_context",
    "durable_hook_acquire",
    "durable_hook_pending",
    "durable_hook_verdict",
    "hook_variables",
    "hook_vetoed",
    "render_hook_args",
    "run_processor_stop_hooks",
    "run_worker_stop_hooks",
    "run_worker_tool_hooks",
]
