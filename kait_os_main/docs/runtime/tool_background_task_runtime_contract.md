# Tool Background Task Runtime Contract

This document defines the SSOT/SRP boundary for making long-running or detachable UTCP tool calls background-capable without adding per-tool public schema noise.

## Status

- Contract version: `tool_background_task.v1`
- Code SSOT: `kait_os_main/core/execution/tool_background_task_contract.py`
- First concrete adapter: shell `command_id` background task + terminal auto-wake
- Concrete adapter/wake implementation: `kait_os_main/services/execution/shell_background_task_continuation_scheduler.py`
- Shell lifecycle owner: `kait_os_main/tools/handlers/terminal/command_runner.py`
- Runtime wake classifier: `kait_os_main/core/runtime/wake_facts.py`
- Actor identity owner: `kait_os_main/core/common/message_actor.py`, `kait_os_main/core/execution/identity_invariants.py`
- Manifest metadata examples: `utcp/categories/native_connector/Console/Shell/shell.json`, `utcp/categories/native_connector/Console/Command/run_command.json`
- Regression tests: `tests/test_tool_background_task_contract.py`, `tests/test_shell_background_task_autowake_contract.py`, `tests/test_runtime_wake_facts_contract.py`

## Principle

A background-capable tool call has two different results:

1. **Immediate ack result**: a compact receipt that the runtime accepted a background task. It must not pretend to be the terminal tool result.
2. **Terminal semantic result**: the real tool result, stored as an execution journal fact and delivered back to the parent execution through a non-visible `tool_result` actor wake/continuation.

Polling/status APIs are retained for manual inspection, UI live-tail, recovery, final-output detail, and control. They are not the default waiting mechanism.

## SRP ownership

| Responsibility | Owner |
|---|---|
| Generic vocabulary, ack shape, SSOT descriptor, cache boundary | `core/execution/tool_background_task_contract.py` |
| Actual provider/process/session work | Concrete handler/adapter |
| Durable terminal result SSOT | Execution event journal fact |
| Running parent resume | Runtime journal wake classification |
| Terminal parent continuation | Tool-result actor continuation scheduler |
| Manual inspection/control | Tool-specific status/logs/get/cancel/input APIs |
| Public compatibility declaration | `metadata.background_task`, not new top-level public fields |
| Destructive mutation safety | Tool adapter + idempotency/control policy |

## Canonical lifecycle

```text
model/tool caller
  -> tool execution runtime detects explicit background or auto-detach
  -> concrete adapter starts durable/background work
  -> immediate ack result returned with tool_task_id + concrete handle
  -> background worker/monitor reaches terminal state
  -> execution journal append with result_ssot
  -> parent running: journal wake resumes parent execution
  -> parent terminal: deterministic same-session continuation is created
  -> model receives non-visible tool_result actor input containing terminal result
```

## Immediate ack shape

The generic ack is produced by `build_tool_background_task_ack(...)` and has fixed semantics:

```json
{
  "success": true,
  "ok": true,
  "status": "background_running",
  "result_pending": true,
  "tool_task_id": "...",
  "tool_name": "...",
  "handle": {"field": "command_id|task_id|ticket_id|session_id|...", "id": "..."},
  "tool_background_task": {
    "contract_version": "tool_background_task.v1",
    "ack": true,
    "terminal_result_delivery": "execution_journal_tool_result_actor_wake"
  }
}
```

Concrete tools may keep legacy result fields such as `command_id`, `task_id`, or `ticket_id`, but generic consumers should be able to read `tool_task_id` and `handle` once adapters migrate.

## Terminal journal fact

Terminal results must include a `result_ssot` descriptor from `build_tool_background_result_ssot(...)`:

```json
{
  "owner": "execution_event_journal.<event_type>",
  "scope": "parent_execution",
  "contract_version": "tool_background_task.v1",
  "parent_execution_id": "...",
  "tool_task_id": "...",
  "tool_name": "...",
  "tool_call_id": "...",
  "terminal_actor_kind": "tool_result",
  "terminal_result_delivery": "execution_journal_tool_result_actor_wake",
  "idempotency_key": "..."
}
```

Shell currently preserves `command_id` beside `tool_task_id` for compatibility.

## Cache and idempotency boundary

Do not mix these two keys:

1. **Terminal notification idempotency**: prevents duplicate journal/continuation delivery for the same terminal task.
2. **Semantic result cache**: identifies the actual result of the inner tool operation.

Runtime delivery controls must be excluded from the semantic result cache basis:

- `background`
- `execution_mode`
- `wait_timeout_seconds`
- `poll_interval_seconds`
- `wait_ms_before_async`
- `track_task`
- `idempotency_key`

The foreground result and the background terminal result should be semantically equivalent when the normalized tool inputs and environment fingerprint are equivalent.

## Existing handle mapping

| Tool family | Existing handle | Adapter | Current/future terminal event | Control / recovery surface |
|---|---|---|---|---|
| shell / run_command | `command_id` | `shell_background_task` | `shell_background_task` | `status`, `logs`, `input`, `kill`, command status/read/input |
| generate | `task_id` | `generate_task` | `tool_background_task` target | `get_task`, `wait_task`, `cancel_task`, `retry_task`, `list_tasks` |
| ai_network | `ticket_id` | `ai_network_ticket` | currently `worker_fact` (notify; a parent-linked `wait` whose observer timeout expires is promoted to the same ticket's `worker_fact` auto-wake) | `fetch_result`, `continue_ticket`, open/list tickets |
| browser | `session_id` plus action refs | `browser_session_action` | `tool_background_task` target for long ops | `snapshot`, `extract`, `download`, `get_state`, session actions |
| assets | asset/operation refs | `assets_long_operation` | `tool_background_task` target for long ops | `analyze`, `materialize`, `provision`, `perceive` refs |

Shell is the only adapter with a non-terminal wake: `shell(action=run, notify_pattern=...)` appends `shell_output_match` facts (one per coalesced batch of matching output lines, capped by `notify_limit`) before the terminal `shell_background_task` fact. They share the terminal fact's delivery path (running parent: live settle; terminal parent: deterministic continuation) but never count as terminal results.

This map is not a command to rename public handles immediately. It is the normalization layer for runtime-owned background semantics.

## Manifest metadata

Background compatibility belongs in manifest metadata rather than proliferating public fields:

```json
"metadata": {
  "background_task": {
    "compatible": true,
    "contract_version": "tool_background_task.v1",
    "adapter": "shell_background_task",
    "task_handle": "command_id",
    "immediate_ack_result_kind": "background_start",
    "terminal_journal_event": "shell_background_task",
    "terminal_actor_kind": "tool_result",
    "terminal_result_delivery": "execution_journal_tool_result_actor_wake",
    "polling_role": "manual_inspection_live_tail_recovery_control",
    "semantic_cache_boundary": "background_mode_excluded"
  }
}
```

Only tools whose user-level semantics require explicit detach should expose a public background/execution-mode field. Generic background compatibility should not cause every UTCP tool schema to grow extra top-level options.

## Test requirements

Every adapter that adopts this contract should cover:

- foreground result vs background terminal result semantic equivalence
- immediate ack fixed shape
- parent running journal wake
- parent terminal deterministic continuation
- cache-key separation between runtime delivery controls and semantic result inputs
- no response-delay regression for explicit background
- destructive mutation idempotency/replay guard
- control/recovery surfaces remain available but are not the default wait loop
