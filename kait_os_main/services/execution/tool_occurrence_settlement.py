from __future__ import annotations

from collections.abc import Mapping
from typing import Any

# Version only the bounded recovery projection, not tool/result storage truth.
# v3 adds read-only invocation admission: an observation-only call cut by backend
# teardown has no durable effect, so it must not strand the turn at a barrier that
# can never settle. Bumping the version also gives already-held capsules one
# bounded re-evaluation pass under the new policy.
# v4 admits a timed-out background command as terminal when the heartbeat proves
# the process is gone. "timeout" is neither "done" nor "failed", so v3 left the
# barrier permanently unsettled and held the turn forever across a normal restart.
# v5 closes two holes the Owner found in one incident generation:
#   1. shell observation actions (info/status/logs) were missing from the
#      allowlist, so an interrupted `shell status` readback held the turn forever
#      even though it is exactly the observation-only shape this allowlist exists
#      for. shell is split by ACTION, never by tool name: run/run_and_wait/
#      input/kill mutate a process and stay out.
#   2. Every identity-resolved barrier that is not observation-only was held
#      forever. That is not required for safety: the resumed turn never replays
#      an effect-bearing call - recursion sanitization closes it with a synthetic
#      "result unknown" repair - so the turn can continue and decide again.
#      Only an UNRESOLVED IDENTITY still fails closed, because nothing can be
#      reported about a call we cannot name.
# v6 extends the same action-split allowlist to file_ops. read/stat only inspect
# the filesystem, so an interrupted readback must not strand the turn; write,
# edit, batch_edit, move, copy, delete and mkdir change state and stay out. The
# version moves so capsules already stamped v5 get one bounded pass under the
# widened allowlist instead of staying refused forever.
# v7 settles an ai_network delegate in async mode on its own ticket receipt: the
# nested status describes the delegated worker, not this invocation, so a
# completed fire-and-forget delegate used to hold the parent turn forever.
# v8 adds the browser observation actions. browser was absent from this allowlist
# entirely, and it is the fleet's most-used tool, so every interrupted browser
# readback froze its session with no continuation and no operator exit. Measured
# 2026-12-02 on execution 9cc503bb (session b1065075): a managed restart cut a
# browser call in flight and the turn never resumed. Only state-reading actions
# are admitted; page-mutating and operation-dependent actions stay out.
# v10 admits the two receipt shapes the shell producer actually emits and the
# terminal state it actually records. Measured 2026-12-22 on execution
# 7dac80c5 (session 885777cd): a `run_and_wait` call auto-switched to
# background, its journaled receipt carried `auto_background=true` and no
# `success`/`ok`/`command_pending` (the public projection removes those
# aliases), and the model's own `shell kill` recorded the fact as `terminated`.
# The fold recognized neither, so the barrier stayed unresolved forever and
# every startup re-tried the parked decision as an unexpected occurrence.
TOOL_SETTLEMENT_POLICY = "observation_invocation_admission.v10"

_SHELL_OBSERVATION_RECEIPTS = {
    "logs": ("background_logs", "background_command_logs"),
    "status": ("background_status", "background_command_status"),
}

TOOL_TERMINAL_EVENT_TYPES = frozenset({"tool_result", "tool_error"})
TOOL_CLIENT_EVENT_TYPE = "tool_execute_on_client"
TERMINAL_TOOL_STATUSES = frozenset(
    {"completed", "complete", "success", "succeeded", "error", "failed"}
)


def client_tool_event_is_terminal(data: Mapping[str, Any]) -> bool:
    status = str(data.get("status") or "").strip().lower()
    if status in TERMINAL_TOOL_STATUSES:
        return True
    return any(key in data for key in ("result", "output", "error", "error_code"))


# Observation-only tool actions: they create no durable effect, so an invocation
# interrupted by backend teardown can be re-run by restart recovery instead of
# holding the turn forever. This is an ALLOWLIST on purpose — an unknown tool or
# action must keep failing closed, because admitting a mutating invocation would
# replay a side effect. Actions that write (corpus.write/context_projection,
# discovery.index build/refresh) are deliberately absent.
_READ_ONLY_TOOL_ACTIONS: dict[str, frozenset[str]] = {
    "corpus": frozenset({"search", "list", "read", "audit"}),
    "discovery": frozenset(
        {"roots", "list", "names", "content", "regex", "tree", "relations", "job_status"}
    ),
    # shell is one tool with both observation and mutation actions, so it is
    # admitted per action. info/status/logs only read the command ledger;
    # run/run_and_wait/input/kill spawn or steer a process and stay excluded.
    "shell": frozenset({"info", "status", "logs"}),
    # file_ops is likewise mixed. read/stat only inspect the filesystem; write,
    # edit, batch_edit, move, copy, delete and mkdir all change it and stay out.
    "file_ops": frozenset({"read", "stat"}),
    # browser is the fleet's most-used tool and was missing from this allowlist
    # entirely, so EVERY interrupted browser readback held its turn forever.
    # Measured 2026-12-02 on execution 9cc503bb (session b1065075): a managed
    # restart cut a browser call in flight and the session never resumed. Only
    # actions that read browser state are listed. open/navigate attach or move a
    # viewport, click/type/fill/press/evaluate/upload/select/drag mutate the page,
    # tab_new/tab_select/tab_close/reload/close/resize change the target, and
    # console/network/record/sequence/emulate are operation-dependent (their
    # start/clear/stop forms mutate the recorder), so all of those stay out.
    "browser": frozenset(
        {"snapshot", "screenshot", "get_state", "extract", "overview", "find", "discover", "tabs"}
    ),
}

# Actions that spawn a process. They are admitted only when the command text
# itself is positively identified as observation-only; see
# ``tool_invocation_is_read_only``.
_SHELL_COMMAND_ACTIONS: frozenset[str] = frozenset({"run", "run_and_wait"})


def tool_invocation_args(data: Mapping[str, Any]) -> Mapping[str, Any]:
    """Return the invocation arguments a journal tool event carries."""
    tool_args = data.get("tool_args")
    if isinstance(tool_args, Mapping):
        return tool_args
    arguments = data.get("arguments")
    if isinstance(arguments, Mapping):
        return arguments
    return {}


def tool_invocation_is_read_only(
    tool_name: Any,
    tool_args: Mapping[str, Any] | None,
) -> bool:
    """True only for a positively identified observation-only invocation."""
    name = str(tool_name or "").strip().lower()
    args = tool_args if isinstance(tool_args, Mapping) else {}
    action = str(args.get("action") or "").strip().lower()

    allowed_actions = _READ_ONLY_TOOL_ACTIONS.get(name)
    if allowed_actions and action in allowed_actions:
        return True

    # ``shell run``/``run_and_wait`` cannot be admitted by action alone: the same
    # action carries both ``Get-Content x.log`` and ``rm -rf x``. The command
    # itself has to decide, so ask the classifier that already owns shell effect
    # judgement instead of keeping a second allowlist here. An invocation with
    # no command text still fails closed, which is why the action stays out of
    # ``_READ_ONLY_TOOL_ACTIONS``.
    if name == "shell" and action in _SHELL_COMMAND_ACTIONS:
        command = args.get("command")
        if not isinstance(command, str) or not command.strip():
            return False
        from kait_os_main.tools.handlers.terminal.shell_effect_classifier import (
            _READ_ONLY_EFFECT_CLASSES,
            classify_shell_execution,
        )

        classification = classify_shell_execution(
            command, action=action, tool_name=name, args=dict(args)
        )
        # ``scope_confidence`` must be high: a low-confidence guess is not a
        # positive identification, and this gate only admits what is certain.
        return (
            classification.effect_class in _READ_ONLY_EFFECT_CLASSES
            and classification.scope_confidence == "high"
        )

    return False


def tool_terminal_event_is_semantically_settled(
    event_type: str,
    data: Mapping[str, Any],
) -> bool:
    """Return true only when a terminal-named event proves terminal tool state.

    A background shell start is journaled as an outer ``tool_result`` so the
    caller can receive its command handle, but the nested command is still
    running. Treating that receipt as settlement lets restart recovery or HITL
    resolution advance past an in-flight side effect.
    """

    if event_type == "tool_error":
        return True

    result = data.get("result")
    result_payload = result if isinstance(result, Mapping) else {}
    if result_payload.get("command_pending") is True:
        return False

    shell_result_kind = str(result_payload.get("shell_result_kind") or "").strip().lower()
    if shell_result_kind == "background_start":
        return False

    execution_contract = str(result_payload.get("execution_contract") or "").strip().lower()
    if execution_contract == "background_command_start":
        return False

    # Nested status can describe a worker, not the parent invocation. Admit
    # only exact observation/delivery receipts below; background-shell markers
    # above still own unfinished side effects. Worker terminal callbacks remain
    # with their existing background-task lifecycle, never this classifier.
    tool_name = str(data.get("tool_name") or data.get("name") or "").strip().lower()
    tool_args = data.get("tool_args")
    if not isinstance(tool_args, Mapping):
        arguments = data.get("arguments")
        tool_args = arguments if isinstance(arguments, Mapping) else {}
    action = str(tool_args.get("action") or "").strip().lower()
    # A readback is never completion of the command it observed.
    if (tool_name == "shell" and action in _SHELL_OBSERVATION_RECEIPTS) or any(
        shell_result_kind == kind or execution_contract == contract
        for kind, contract in _SHELL_OBSERVATION_RECEIPTS.values()
    ):
        # The result's echoed arguments are not original-intent evidence.
        # Recovery consumers must use the scope/occurrence-bound fold below.
        return False
    nested_status = str(result_payload.get("status") or "").strip().lower()
    if nested_status in {"running", "pending", "queued", "started", "in_progress"}:
        # message_worker returns this ACK only after durable input dispatch was
        # accepted for an existing running turn. It creates no worker turn and
        # does not settle (or re-parent) that worker's background obligation.
        worker_id = tool_args.get("worker_id")
        execution_id = result_payload.get("execution_id")
        pending_count = result_payload.get("pending_count")
        if (
            event_type == "tool_result"
            and str(data.get("status") or "").strip().lower() == "completed"
            and tool_name == "subagent"
            and action == "message"
            and nested_status == "running"
            and result_payload.get("action") == "message"
            and result_payload.get("success") is True
            and result_payload.get("delivery") == "steered"
            and isinstance(worker_id, str)
            and bool(worker_id.strip())
            and result_payload.get("worker_id") == worker_id
            and isinstance(execution_id, str)
            and bool(execution_id.strip())
            and isinstance(pending_count, int)
            and not isinstance(pending_count, bool)
            and pending_count >= 0
        ):
            return True
        # ai_network delegate in async mode: the nested status describes the
        # delegated worker, not this invocation. The parent call already
        # returned a durable ticket receipt and the tool itself reports the
        # ticket as fire-and-forget ("will not appear in open_tickets/
        # list_tickets obligations"), so the worker's pending state belongs to
        # a separate lifecycle. Holding the parent turn on it strands the turn
        # permanently: measured on execution cf1f2eaa, both barriers had a
        # complete tool_call+tool_result pair (seq 38/39, 120/121) yet restart
        # recovery kept the turn at hold_unresolved_tool forever.
        if (
            event_type == "tool_result"
            and str(data.get("status") or "").strip().lower() == "completed"
            and tool_name == "ai_network"
            and action == "delegate"
            and str(result_payload.get("execution_mode") or "").strip().lower() == "async"
            and result_payload.get("success") is True
            and isinstance(result_payload.get("ticket_id"), str)
            and bool(result_payload.get("ticket_id").strip())
        ):
            return True
        return bool(
            tool_name == "ai_network"
            and action == "fetch_result"
            and result_payload.get("is_terminal") is False
            and result_payload.get("wait_completed") is False
        )

    return True


def _shell_observation_proves_process_gone(result: Mapping[str, Any]) -> bool:
    """True only when a shell observation shows the observed process is gone.

    A timed-out readback is terminal for the invocation that observed it only
    when the heartbeat says the process is no longer running and the process
    tree reports it missing. Without that proof a timeout can still describe a
    live command, so it must keep failing closed.
    """

    heartbeat = result.get("heartbeat")
    if not isinstance(heartbeat, Mapping):
        return False
    if heartbeat.get("running") is not False:
        return False
    return str(heartbeat.get("process_tree_reason") or "").strip() == "process_not_found"


def _background_task_proves_process_gone(
    data: Mapping[str, Any],
    snapshot: Mapping[str, Any],
) -> bool:
    """True only when a background task fact proves its process is gone.

    ``timeout`` is a terminal status that is neither a clean exit nor a failed
    exit. Admitting it needs positive evidence that nothing is still running,
    otherwise restart recovery would advance past a live side effect.
    """

    heartbeat = snapshot.get("heartbeat")
    if not isinstance(heartbeat, Mapping):
        return False
    if heartbeat.get("running") is not False:
        return False
    for value in (heartbeat.get("completed_at"), snapshot.get("completed_at")):
        if type(value) not in (int, float) or not (0 < value < float("inf")):
            return False
    process_tree = heartbeat.get("process_tree")
    if not isinstance(process_tree, Mapping):
        return False
    return str(process_tree.get("reason") or "").strip() == "process_not_found"


def _bound_shell_observation(call_id: str, rows: list[Any]) -> int | None:
    calls = [row for row in rows if row.event_type in {"tool_call_start", "tool_call"}]
    results = [row for row in rows if row.event_type in TOOL_TERMINAL_EVENT_TYPES]
    if not calls or len(calls) > 2 or len(results) != 1 or len(calls) + len(results) != len(rows):
        return None
    if len({row.event_type for row in calls}) != len(calls):
        return None
    terminal = results[0]
    if terminal.event_type != "tool_result" or max(row.seq for row in calls) >= terminal.seq:
        return None
    scope_keys = ("execution_id", "user_id", "session_id", "ai_instance_id")
    scope = tuple(str(getattr(terminal, key, "") or "") for key in scope_keys)
    if not all(scope) or any(
        row.source != "recursion_tool_barrier"
        or tuple(str(getattr(row, key, "") or "") for key in scope_keys) != scope
        for row in rows
    ):
        return None
    data = terminal.payload["data"]
    result = data.get("result")
    args = data.get("tool_args", data.get("arguments"))
    if not isinstance(result, Mapping) or not isinstance(args, Mapping):
        return None
    command, action = args.get("command_id"), args.get("action")
    if not isinstance(action, str) or action not in _SHELL_OBSERVATION_RECEIPTS:
        return None
    if not isinstance(command, str) or not command.strip():
        return None
    for row in rows:
        item = row.payload["data"]
        intent = item.get("tool_args", item.get("arguments"))
        if not (
            item.get("tool_call_id") == call_id
            and item.get("tool_name") == "shell"
            and item.get("execution_id", scope[0]) == scope[0]
            and isinstance(intent, Mapping)
            and intent.get("action") == action
            and intent.get("command_id") == command
        ):
            return None
    kind, contract = _SHELL_OBSERVATION_RECEIPTS[action]
    if not (
        result.get("action") == action
        and result.get("command_id") == command
        and result.get("shell_result_kind") == kind
        and result.get("execution_contract") == contract
        and result.get("command_pending") is not True
    ):
        return None
    completed_read = data.get("status") == "completed" and not data.get("error_code")
    if action == "status":
        # Status projection can omit generic ok/success. Its own producer marks
        # a background observation even when the command hasn't finished yet.
        if not (
            result.get("background_polling") is True
            and result.get("model_visible_append") is False
            and result.get("ok") is not False and result.get("success") is not False
            and not result.get("error_code")
        ):
            return None
        observed_status = result.get("status")
        exit_code = result.get("exit_code")
        completed_at = result.get("completed_at")
        failed_exit_evidence = (
            observed_status == "failed"
            and type(exit_code) is int and exit_code > 0
            and type(completed_at) in (int, float) and 0 < completed_at < float("inf")
        )
        # The producer attaches a generic {"message": "Tool error"} to the result
        # whenever the observed command exits non-zero, even though the readback
        # itself succeeded (measured: 59 of 64 error-bearing status readbacks).
        # Only complete failed-exit evidence makes that placeholder terminal; a
        # readback that itself failed keeps failing closed.
        if result.get("error") and not failed_exit_evidence:
            return None
        if completed_read and observed_status in (
            "running", "pending", "queued", "started", "in_progress", "done",
        ):
            return terminal.seq
        if (
            failed_exit_evidence
            and (completed_read or (data.get("status") == "error"
                                    and data.get("error_code") == "tool_execution_error"))
        ):
            return terminal.seq
        if (
            observed_status == "timeout"
            and result.get("timeout") is True
            and type(completed_at) in (int, float) and 0 < completed_at < float("inf")
            and _shell_observation_proves_process_gone(result)
        ):
            return terminal.seq
        return None
    if result.get("success") is not True or result.get("ok") is not True:
        return None
    if completed_read:
        return terminal.seq
    # An observed nonzero process exit can make the generic dispatcher label
    # the enclosing readback as an error. Require agreement from the result's
    # read and process-outcome contracts, never the outer error code alone.
    outcome = result.get("process_outcome")
    exit_code = result.get("exit_code")
    if (
        data.get("status") == "error" and data.get("error_code") == "tool_execution_error"
        and result.get("ok") is True and result.get("success") is True
        and result.get("command_success") is False and result.get("status") == "failed"
        and type(exit_code) is int and exit_code > 0
        and isinstance(outcome, Mapping) and outcome.get("status") == "failed"
        and type(outcome.get("exit_code")) is int and outcome["exit_code"] == exit_code
    ):
        return terminal.seq
    return None


def _shell_background_start_ack_matches(
    result: Mapping[str, Any],
    action: str,
    command: str,
) -> bool:
    """True only for the exact background-start receipt of this shell action.

    ``run`` returns the private handler result, which still carries the generic
    ``success``/``ok``/``command_pending`` aliases. ``run_and_wait`` switches to
    background after its wait window and returns that same receipt already
    projected for the model, where those three aliases are removed. Both shapes
    must name the same command, the same action the caller asked for, and the
    background-start contract; nothing weaker proves the command is running.
    """

    if not (
        result.get("action") == action
        and result.get("status") == "running"
        and result.get("command_id") == command
        and result.get("shell_result_kind") == "background_start"
        and result.get("execution_contract") == "background_command_start"
    ):
        return False
    if action == "run":
        return (
            result.get("success") is True
            and result.get("ok") is True
            and result.get("command_pending") is True
        )
    # run_and_wait auto-background: the public projection removed the generic
    # aliases, so the producer's own switch marker is the positive evidence.
    wait_ms = result.get("wait_ms_before_async")
    return (
        result.get("auto_background") is True
        and type(wait_ms) is int
        and wait_ms > 0
        and result.get("success") in (None, True)
        and result.get("ok") in (None, True)
        and result.get("command_pending") in (None, True)
    )


def shell_background_terminal_settlements(events: list[Any], *, include_failed_exit: bool = False) -> dict[int, str]:
    """Fold bounded shell facts/observations into occurrence settlement, never rows.

    Only restart observation opts into a matching, normally exited failure or a
    proven-gone termination. Unknown, partial, duplicate or cross-owner evidence
    remains pending for verification. The call's script may be a live preview: it
    is NOT treated as a complete command envelope or a durable transition receipt.
    """
    if len(events) > 5000:
        return {}
    previous_seq = 0
    by_call: dict[str, list[Any]] = {}
    command_facts: dict[str, int] = {}
    command_acks: dict[str, int] = {}
    for row in events:
        seq = getattr(row, "seq", None)
        if isinstance(seq, bool) or not isinstance(seq, int) or seq <= previous_seq:
            return {}
        previous_seq = seq
        kind = getattr(row, "event_type", None)
        if kind not in {"tool_call_start", "tool_call", "tool_result", "tool_error", "shell_background_task"}:
            continue
        payload = getattr(row, "payload", None)
        data = payload.get("data") if isinstance(payload, Mapping) else None
        if not isinstance(data, Mapping):
            continue
        call_id = data.get("tool_call_id")
        if isinstance(call_id, str) and call_id.strip():
            by_call.setdefault(call_id, []).append(row)
        result = data.get("result")
        if kind == "tool_result" and isinstance(result, Mapping):
            # Both background-start receipts count as this command's single ack:
            # `run` carries command_pending=True, while `run_and_wait`'s
            # auto-background receipt is projected before journaling and keeps
            # only the background_start contract.
            if result.get("command_pending") is True or result.get("shell_result_kind") == "background_start":
                command = result.get("command_id")
                if isinstance(command, str):
                    command_acks[command] = command_acks.get(command, 0) + 1
        if kind == "shell_background_task":
            command = data.get("command_id")
            if isinstance(command, str):
                command_facts[command] = command_facts.get(command, 0) + 1

    settled: dict[int, str] = {}
    for call_id, rows in by_call.items():
        observation_seq = _bound_shell_observation(call_id, rows)
        if observation_seq is not None:
            settled[observation_seq] = f"call:{call_id}"
            continue
        facts = [r for r in rows if r.event_type == "shell_background_task"]
        calls = [r for r in rows if r.event_type in {"tool_call_start", "tool_call"}]
        results = [r for r in rows if r.event_type in TOOL_TERMINAL_EVENT_TYPES]
        if len(facts) != 1 or len(results) != 1 or not calls:
            continue
        # A start + call pair is valid; repeated call IDs are not occurrences.
        if len(calls) > 2 or len({r.event_type for r in calls}) != len(calls):
            continue
        fact, ack = facts[0], results[0]
        if not (max(r.seq for r in calls) < ack.seq < fact.seq):
            continue
        scope = tuple(
            str(getattr(fact, key, "") or "") for key in ("execution_id", "user_id", "session_id", "ai_instance_id")
        )
        if not all(scope) or any(
            tuple(
                str(getattr(row, key, "") or "") for key in ("execution_id", "user_id", "session_id", "ai_instance_id")
            )
            != scope
            for row in rows
        ):
            continue
        parent = scope[0]
        if any(getattr(r, "source", None) != "recursion_tool_barrier" for r in [*calls, ack]):
            continue
        if fact.source != "shell_background_task" or ack.event_type != "tool_result":
            continue
        data = fact.payload["data"]
        ack_data = ack.payload["data"]
        result = ack_data.get("result")
        snapshot, ssot = data.get("snapshot"), data.get("result_ssot")
        if not all(isinstance(v, Mapping) for v in (result, snapshot, ssot)):
            continue
        command = data.get("command_id")
        if (
            not isinstance(command, str)
            or not command.strip()
            or command_facts.get(command) != 1
            or command_acks.get(command) != 1
        ):
            continue
        if any(r.payload["data"].get("execution_id", parent) != parent for r in rows):
            continue
        valid_calls = True
        call_actions: set[str] = set()
        for row in [*calls, ack]:
            item = row.payload["data"]
            args = item.get("tool_args", item.get("arguments"))
            if not isinstance(args, Mapping) or item.get("tool_name") != "shell":
                valid_calls = False
                continue
            action = args.get("action")
            if action not in {"run", "run_and_wait"}:
                valid_calls = False
                continue
            call_actions.add(action)
        if not valid_calls or len(call_actions) != 1:
            continue
        call_action = next(iter(call_actions))
        if not (
            ack_data.get("status") == "completed"
            and _shell_background_start_ack_matches(result, call_action, command)
        ):
            continue
        status = data.get("status")
        ok_exit = status == "done"
        timed_out_terminal = (
            include_failed_exit
            and status == "timeout"
            and _background_task_proves_process_gone(data, snapshot)
        )
        terminated_terminal = (
            include_failed_exit
            and status == "terminated"
            and _background_task_proves_process_gone(data, snapshot)
        )
        if (
            not ok_exit
            and not (include_failed_exit and status == "failed")
            and not timed_out_terminal
            and not terminated_terminal
        ):
            continue
        key = f"shell_background_task:{command}:{status}"
        expected_ssot = {
            "owner": "execution_event_journal.shell_background_task",
            "scope": "parent_execution",
            "contract_version": "tool_background_task.v1",
            "parent_execution_id": parent,
            "tool_task_id": command,
            "command_id": command,
            "tool_name": "shell",
            "tool_call_id": call_id,
            "idempotency_key": key,
            "terminal_actor_kind": "tool_result",
            "terminal_result_delivery": "execution_journal_tool_result_actor_wake",
        }
        if any(ssot.get(k) != v for k, v in expected_ssot.items()):
            continue
        exit_code = data.get("exit_code")
        snapshot_exit_code = snapshot.get("exit_code")
        if timed_out_terminal:
            # A timed-out command has no exit code. Its termination is proven by
            # the process-gone evidence instead, and it must not claim success.
            exit_contract_ok = (
                exit_code is None
                and snapshot_exit_code is None
                and data.get("command_success") is False
                and snapshot.get("command_success") is False
                and data.get("terminated_by_user") is False
                and snapshot.get("terminated_by_user") in (None, False)
            )
        elif terminated_terminal:
            # A command the model stopped with `shell kill` is a real terminal
            # state, not a clean exit. The ledger snapshot carries `terminated`
            # and `exit_reason=user_terminate`; the fact's `terminated_by_user`
            # is a bool coercion of a key the snapshot does not have, so the
            # snapshot's own termination markers are the evidence here.
            exit_contract_ok = (
                data.get("command_success") is False
                and snapshot.get("command_success") is False
                and data.get("timed_out") is False
                and snapshot.get("timed_out") in (None, False)
                and snapshot.get("terminated") is True
                and str(snapshot.get("exit_reason") or "") == "user_terminate"
                and (exit_code is None or (type(exit_code) is int and exit_code > 0))
                and snapshot_exit_code == exit_code
            )
        else:
            exit_contract_ok = (
                data.get("command_success") is ok_exit
                and snapshot.get("command_success") is ok_exit
                and data.get("timed_out") is False
                and snapshot.get("timed_out", False) is False
                and data.get("terminated_by_user") is False
                and snapshot.get("terminated_by_user", False) is False
                and type(exit_code) is int
                and (exit_code == 0 if ok_exit else exit_code > 0)
                and type(snapshot_exit_code) is int
                and snapshot_exit_code == exit_code
            )
        if not (
            getattr(fact, "idempotency_key", None) == key
            and data.get("parent_execution_id") == parent
            and data.get("tool_name") == "shell"
            and data.get("event_type") == "shell_background_terminal"
            and snapshot.get("status") == status
            and snapshot.get("command_id") == command
            and snapshot.get("success") is True
            and snapshot.get("ok") is True
            and exit_contract_ok
        ):
            continue
        settled[fact.seq] = f"call:{call_id}"
    return settled


__all__ = [
    "TERMINAL_TOOL_STATUSES",
    "TOOL_CLIENT_EVENT_TYPE",
    "TOOL_TERMINAL_EVENT_TYPES",
    "client_tool_event_is_terminal",
    "shell_background_terminal_settlements",
    "tool_invocation_args",
    "tool_invocation_is_read_only",
    "tool_terminal_event_is_semantically_settled",
]
