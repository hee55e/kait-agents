# KAIT Native Exec Core Minimal Contract

> Status: target contract / pre-implementation
> Owner: KAIT Rust native boundary, consumed by Python UTCP handlers
> Reference patterns: `External sources/Opensorce/repos/codex-main/codex-rs/utils/pty`, `exec`, `execpolicy`, `sandboxing`

## 1. Purpose

`native-exec-core` exists to move only the unstable OS execution boundary from Python to Rust.
It is **not** a rewrite of KAIT orchestration, ToolExecutor, approval policy, graph execution, or conversation persistence.

The first goal is to harden the surfaces currently represented in Python by:

- `kait_os_main/tools/handlers/terminal/command_runner.py`
- `kait_os_main/tools/handlers/terminal/terminal_handler.py`
- `kait_os_main/services/terminal/session.py`
- `kait_os_main/services/terminal/runtime_service.py`
- future local sandbox / stdio process supervision paths

## 2. Core judgment: why this boundary is the minimum useful Rust migration

This is the right first Rust target because it contains the highest-risk non-AI physical runtime invariants:

1. long-lived child processes
2. pipe/PTY streaming
3. stdin/stdout/stderr backpressure
4. timeout and cancellation
5. process-group termination and orphan prevention
6. Windows ConPTY / POSIX PTY divergence
7. cwd/env normalization
8. output caps and log buffering
9. local-machine execution risk
10. sandbox materialization hooks

Python remains excellent for flexible AI orchestration. Rust is introduced only where KAIT needs strict, repeatable, low-level execution behavior.

## 3. Non-goals

Do **not** implement the following in `native-exec-core`:

- KAIT `ToolExecutorService` ownership
- approval/HITL policy ownership
- graph execution / `GraphExecutor`
- journal append / `canonical_turn_transcript`
- prompt/context assembly
- LLM/tool recursion
- full Codex architecture clone
- new policy language that replaces KAIT approval policy
- frontend/studio rendering behavior
- generic filesystem tool rewrite

## 4. Ownership split

```text
Python / KAIT OS main owns:
  - UTCP tool schema and public handler grammar
  - user/session/AI identity
  - allowed tool selection
  - approval policy / HITL / capability profile
  - connector policy
  - execution journal and conversation projection
  - response envelope/hints/presentation
  - high-level action compatibility

Rust native-exec-core owns:
  - process spawn
  - pipe/PTY backend
  - stdin write and close
  - output event capture
  - timeout and cancellation primitive
  - process-group/session termination
  - exit status normalization
  - bounded output storage
  - OS-specific sandbox launch adapter hooks
  - structured low-level error codes
```

Python must treat Rust output as execution evidence, not as conversation history authority.
Rust must treat Python request data as untrusted and still enforce low-level invariants.

## 5. Reference mapping from Codex

| KAIT need | Codex reference | What to reuse conceptually |
|---|---|---|
| PTY/pipe process abstraction | `codex-rs/utils/pty` | unified `SpawnedProcess` / `ProcessHandle` shape, PTY vs pipe backend switch, output receivers, resize, terminate |
| one-shot and JSON/stream execution | `codex-rs/exec` | JSONL-style event processing, deterministic exit payloads, tests around sandbox/patch/resume flows |
| command preflight/policy helper | `codex-rs/execpolicy` | tokenized command evaluation, `allow/prompt/forbidden` result shape, executable basename/path resolution ideas |
| OS sandbox adapters | `codex-rs/sandboxing` | separate OS-specific sandbox materialization from high-level policy |
| safe patch/write later | `codex-rs/apply-patch` | patch grammar and atomicity inspiration; not part of v0 native exec |
| fast file search later | `codex-rs/file-search` | ignore-aware traversal/fuzzy search; not part of v0 native exec |

## 6. Minimal crate boundary

The target crate should expose a Rust library first, with a thin CLI adapter later.

```text
crates/native-exec-core/
  CONTRACT.md
  Cargo.toml                 # added only when implementation starts
  src/lib.rs
  src/request.rs
  src/events.rs
  src/process.rs
  src/pipe.rs
  src/pty.rs
  src/output_buffer.rs
  src/termination.rs
  src/sandbox.rs             # adapter trait; no full policy engine in v0
  src/errors.rs
  tests/
```

A separate CLI crate may be introduced when Python integration starts:

```text
crates/native-exec-cli/
  stdin JSON request -> stdout JSON/NDJSON response
```

## 7. Public Rust API target

### 7.1 Core types

```rust
pub struct ExecRequest { /* typed request parsed from JSON or Python adapter */ }
pub struct SpawnedExec { /* process handle + channels */ }
pub struct ExecHandle { /* send/resize/status/terminate */ }
pub struct TerminalSize { pub rows: u16, pub cols: u16 }
pub enum ExecMode { Pipe, Pty }
pub enum TerminationMode { Graceful, Force, KillTree }
pub enum SandboxMode { None, Profile(String) }
```

### 7.2 Required operations

```rust
spawn(request) -> SpawnedExec
send_stdin(handle, bytes)
close_stdin(handle)
resize_pty(handle, TerminalSize)
status(handle) -> ExecStatus
terminate(handle, TerminationMode) -> TerminationResult
collect_until_exit(handle, limits) -> FinalExecResult
stream_events(handle) -> EventStream
```

## 8. JSON request contract for Python integration

### 8.1 One-shot pipe run, first gold path

```json
{
  "schema_version": "native_exec.v0",
  "request_id": "uuid-or-trace-id",
  "action": "run",
  "mode": "pipe",
  "program": "python",
  "args": ["--version"],
  "cwd": "D:/workspace/kait",
  "env": {},
  "stdin": null,
  "timeout_ms": 30000,
  "output_limits": {
    "stdout_bytes": 1048576,
    "stderr_bytes": 1048576,
    "combined_bytes": 2097152
  },
  "termination": {
    "on_timeout": "kill_tree",
    "grace_ms": 2000
  },
  "sandbox": {
    "mode": "none"
  }
}
```

### 8.2 Final response shape

```json
{
  "schema_version": "native_exec.v0",
  "request_id": "uuid-or-trace-id",
  "status": "completed",
  "exit_code": 0,
  "signal": null,
  "stdout": "Python 3.x.x\n",
  "stderr": "",
  "stdout_truncated": false,
  "stderr_truncated": false,
  "combined_truncated": false,
  "timed_out": false,
  "elapsed_ms": 123,
  "pid": 12345,
  "process_group_id": "platform-specific-or-null",
  "cwd": "resolved cwd used for execution",
  "error": null
}
```

### 8.3 Streaming event shape

When used in streaming mode, stdout is NDJSON event frames:

```json
{"type":"started","pid":12345,"timestamp_ms":0}
{"type":"stdout","seq":1,"data_base64":"...","offset":0,"truncated":false}
{"type":"stderr","seq":2,"data_base64":"...","offset":0,"truncated":false}
{"type":"exit","exit_code":0,"signal":null,"elapsed_ms":123}
```

Rules:

- binary bytes are emitted as base64 in event mode
- Python decides how to decode/present text
- event `seq` is monotonic per execution
- output truncation must be explicit, never silent

## 9. Action set by implementation phase

### Phase 0: one-shot pipe only

Required:

- `run` with `mode=pipe`
- explicit `program` + `args` only
- cwd resolution
- env overlay
- stdin optional bytes/text
- timeout
- collect stdout/stderr
- terminate on timeout
- structured error code

Forbidden in Phase 0:

- shell string parsing inside Rust
- persistent sessions
- PTY
- sandbox enforcement beyond no-op hooks
- approval/policy decisions

### Phase 1: background pipe process

Add:

- `spawn`
- `status`
- `input`
- `logs`
- `kill`
- bounded ring buffer
- command id issued by Python or Rust adapter

### Phase 2: PTY session

Add:

- `mode=pty`
- resize
- raw input
- close stdin
- interactive event stream
- Windows ConPTY capability detection
- POSIX PTY backend

### Phase 3: sandbox launch adapter

Add:

- sandbox trait + OS-specific adapter
- process launch under sandbox profile
- no new high-level policy language yet
- Python passes resolved profile; Rust materializes low-level launch constraints

## 10. Security invariants

1. No shell interpretation in Rust v0. Python may choose shell profile, but Rust receives `program` + `args`.
2. Never inherit full environment by default. Explicit inherit must be represented in request.
3. `PATH` reset or empty `PATH` must be explicit and visible.
4. cwd must be resolved before spawn and included in result.
5. timeout must always have bounded kill escalation.
6. child process cleanup must not depend on Python garbage collection.
7. stdout/stderr/output buffers must be capped.
8. truncation is explicit in every result/event.
9. process-group kill must be preferred where supported.
10. PTY resize/input failures must return typed errors, not silent success.
11. Rust must not persist secrets in logs.
12. Rust must never become conversation-history authority.

## 11. Error code contract

Rust returns stable machine-readable error codes:

```text
NATIVE_EXEC_INVALID_REQUEST
NATIVE_EXEC_PROGRAM_NOT_FOUND
NATIVE_EXEC_CWD_NOT_FOUND
NATIVE_EXEC_CWD_NOT_ALLOWED
NATIVE_EXEC_ENV_INVALID
NATIVE_EXEC_SPAWN_FAILED
NATIVE_EXEC_STDIN_CLOSED
NATIVE_EXEC_WRITE_FAILED
NATIVE_EXEC_RESIZE_UNSUPPORTED
NATIVE_EXEC_PROCESS_NOT_FOUND
NATIVE_EXEC_TIMEOUT
NATIVE_EXEC_TERMINATION_FAILED
NATIVE_EXEC_OUTPUT_LIMIT_EXCEEDED
NATIVE_EXEC_SANDBOX_UNSUPPORTED
NATIVE_EXEC_SANDBOX_DENIED
NATIVE_EXEC_INTERNAL_ERROR
```

Error envelope:

```json
{
  "error_code": "NATIVE_EXEC_SPAWN_FAILED",
  "message": "human readable summary",
  "detail": {
    "program": "...",
    "cwd": "..."
  },
  "retriable": false
}
```

## 12. Python adapter contract

Python handlers should call Rust behind a feature/config switch first.

Suggested gate:

```text
KAIT_NATIVE_EXEC_BACKEND=python|rust|auto
```

Initial call sites:

1. `shell.run_and_wait` for simple non-background pipe execution
2. `shell.run` background mode
3. `terminal.spawn/read/send/resize/close`

Python must preserve the existing UTCP response contract. The Rust result is an internal execution backend result.

## 13. Acceptance tests before replacing Python behavior

Phase 0 must prove:

- `python --version` succeeds
- stdout/stderr captured separately
- non-zero exit code preserved
- missing program returns `NATIVE_EXEC_PROGRAM_NOT_FOUND` or spawn failure consistently
- timeout kills child process
- large stdout is truncated with explicit flag
- cwd not found fails before spawn
- env overlay works
- stdin roundtrip works
- no shell interpretation occurs when args contain shell metacharacters

Phase 1 adds:

- background process status/logs/kill
- kill removes process within bounded time
- logs cursor offsets are monotonic
- output ring buffer truncation is explicit

Phase 2 adds:

- PTY spawn works on current platform
- raw input reaches process
- resize returns success or `NATIVE_EXEC_RESIZE_UNSUPPORTED`
- process exit wakes readers
- Windows ConPTY availability is reported explicitly

## 14. Migration gate

A Python path can be retired only when the corresponding Rust path passes:

1. existing KAIT terminal/shell contract tests, or Rust-equivalent adapter tests
2. parity result shape at the Python UTCP boundary
3. failure mode parity for timeout/missing cwd/missing command/non-zero exit
4. owner-boundary review: no approval/journal/orchestration logic moved into Rust
5. rollback switch remains available for at least one release window

## 15. Minimal optimization stance

This contract is intentionally minimal.

It optimizes for necessary hardening, not feature expansion:

- one-shot pipe first
- no daemon first
- no policy language first
- no full filesystem rewrite first
- no graph/runtime rewrite
- no UI changes

The high-value Rust conversion is the physical execution substrate. Everything above it remains Python until the lower substrate is proven.
