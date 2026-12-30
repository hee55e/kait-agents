# Persistent desktop code runtime — source integration contract

2026-11-07 / Talos. This is implemented backend code, not a deployed-tool or GUI acceptance claim.

## Engine / installation

- Node 22.23.2 was used for real-child tests. Node is **transport/supervision only**; user JavaScript never executes in Node `eval`, REPL, `vm`, or a host callback's realm.
- `quickjs-emscripten` **0.31.0**, compiled QuickJS in WebAssembly, executes user source in a separate interpreter heap. MIT license retained in `QUICKJS-EMSCRIPTEN-LICENSE`. The QuickJS API supplies memory (64 MiB), stack (512 KiB), module-loader denial and deadline interrupt controls. No Node process, filesystem, network, std/os modules, subprocess, timers, native addon, provider or raw Win32 API is exposed to user code. This is a capability boundary, not a Windows VM or a claim that Wasm/Node has no vulnerabilities.
- Top-level-await / declaration lifting is the **Node v22.23.2 upstream REPL transform**, not a new parser. `repl_await.cjs` retains its original transformer and changes only primordial/import adapters to pinned Acorn/acorn-walk. Full Node license is in `NODE-LICENSE`. This does NOT evaluate source in Node.
- Production packaging must run `npm ci --ignore-scripts --no-audit --no-fund` in this directory and retain the lockfile and dependency notices. No global package install is needed. Missing dependencies fail closed; there is no fallback to `node:vm` or the old one-shot JSSandbox.

## Python integration (public handler / owner routing belongs to Parent + Caliber)

```python
from kait_os_main.services.computer_use.code_runtime import get_desktop_code_runtime

# Low-level factory API requires an already active local CU session.
# The module-level public entry below bootstraps/routs through the shared gate.
# First route to the exact local active CU owner. Never hold the authority's
# user lock around run/reset: nested native executions take that lock themselves.
runtime = get_desktop_code_runtime(
    authority,
    context=trusted_context,
    dispatch=shared_gate_dispatch,
)
result = await runtime.run(code, context=trusted_context, timeout_ms=30_000)
# For public reset, resolve the runtime through this same authenticated factory.
await runtime.reset()
```

`dispatch(payload, *, context)` MUST execute the existing shared Tool Gate, including nested `request_access` ASK and sequence-child policy, then the existing authority. There is deliberately no default host dispatcher. A callback that merely calls `authority.execute` without the gate is NOT a correct production integration. The outer run approval does not approve nested operations. Preserve trusted caller/policy context; do not synthesize a public executable request from model strings.

`create_desktop_code_runtime(authority, dispatch=...)` is the low-level construction/test factory. Reuse `get_desktop_code_runtime` in production; a second independent live kernel for an already attached session is rejected.

Binding: authenticated user + KAIT session + AI + CU public session + owner generation + session generation. Each operation revalidates that binding; native identity/grants/tier/desktop/focus/input checks run inside the existing authority. An inactive/nonlocal/other-AI session cannot create a kernel. The low-level evaluator never starts a CU session. The module-level handler entry performs the bounded ordinary-gated bootstrap described below.

`ComputerUseSession.code_runtime` is closed by existing graceful cleanup and physical-Esc/force-close/owner-loss cleanup. Windows starts the child suspended and assigns it to the existing `WindowsJobOwnership` KILL_ON_JOB_CLOSE owner before resuming it. Job admission failure has no unowned-process fallback. EOF also terminates the child. Cleanup failure retains the kernel/process obligation and causes native cleanup to remain unverified.

## JavaScript API

All methods below are Promise-returning. `desktop` and `console` are lexical capabilities for this execution, not ambient Node globals.

```javascript
let apps = await desktop.apps('Notepad');
await desktop.requestAccess([apps[0]], '작업 문서 편집');
let windows = await desktop.windows(apps[0]);
await desktop.use(windows[0]);
await desktop.observe();
await desktop.click({x: 100, y: 80});
await desktop.type('첫째 줄\n둘째 줄');
await desktop.key('ENTER');
```

```javascript
await desktop.screen();                // full display, current policy-filtered pixels
await desktop.clickScreen({x:640,y:360}); // image coordinates; frame/window refs stay internal
await desktop.type('선택한 프로그램에 입력');
await desktop.moveRelative({dx:20,dy:-5}); // pointer-lock counts, verify the camera response
```

Acquire the intended app's normal access grant first. A screen with no visible authorized surface is an explicit refusal. After any mutation, use a new `screen()` before another screen-coordinate click. No app/grant is inferred from a pixel.


Concurrent same-PC operation: reading or invoking an app control does not inherently need `use()`/foreground activation. Discover a current window, then `desktop.call({action:'observe',window_ref:w.window_ref})` for a background read. For observed UIA controls while the Owner uses the PC, explicitly request `delivery:'background'`; this fails if unsupported instead of taking the foreground fallback. Do not infer every app/control/game is background-capable, or that provider-side focus behavior is universally absent. Global pointer/keyboard, foreground selection and pointer-locked gameplay still share input with the Owner and retain physical-interference fences. Public acceptance demonstrated Calc0→2 by explicit background click without an activate command; only a sampled post-action foreground was checked, not a continuous no-focus-steal guarantee.


After `launch`, use the automatically selected target (`observe()`), or reacquire a current app ref before `windows(app)`; native catalog refresh deliberately revokes old raw app refs. A modal gesture with completed dispatch and unavailable observation must not be replayed: use fresh `windows()` and its exact returned handle before further input. Large cold app catalogs can exceed30s; the caller may set a bounded longer execution deadline. These recovery/budget cases occurred in public acceptance, not only fixtures.

- Observation/UIA: `observe(options={})`, `screenshot(options={})`, `zoom(options)`.
- Input: `click`, `doubleClick`, `rightClick`, `scroll`, `drag`, `move`, `setValue`: existing typed action options. `moveRelative({dx,dy})` uses signed relative mouse counts (not absolute pixels) through `mouse_move_relative`, full tier and guarded visible input; it is also a sequence child. `type(text, options={})`, `key(key, options={})`, `hotkey(keys, options={})`.
- Lifecycle-scoped held input: `keyDown(key)`, `keyUp(key)`, `hold(key, duration_ms)`, `mouseDown(options)`, `mouseUp(options)`, `mouseHold(options)`, `release()`, `wait({duration_ms})`.
- Apps/windows: `apps(query)`, `requestAccess(apps, reason)`, `windows(app?)`, `use(window)`, `activate(window?)`, `launch({app_ref})` (or existing explicit portable executable proposal flow).
- `sequence(steps)` uses the existing bounded native sequence and its per-child shared-gate policy. It is useful for key+mouse held simultaneously and short gameplay bursts without capturing after every primitive:

```javascript
await desktop.sequence([
  {action:'key_down', key:'w'},
  {action:'mouse_down', mouse_button:'left'},
  {action:'wait', duration_ms:150},
  {action:'mouse_up', mouse_button:'left'},
  {action:'key_up', key:'w'}
]);
await desktop.observe();
```

- `call({action, ...typedArguments})` is typed compatibility, through the SAME bridge/gate. It returns a result object, unlike `apps/windows` helpers which return arrays. It rejects nested `start/end/cancel/run/reset/workspace`; use those lifecycle/public actions outside code. Helper options cannot override their admitted action.
- Window array entries add a session-private `sdk_handle`. `use(window)` and `{window}` target options resolve it internally after catalog changes by exact PID + process creation + HWND + measured package/hosted-process identity. At most one read-only gated discovery occurs if needed. Missing, replaced or ambiguous identity refuses; no name/title matching and no input replay. Raw explicit native stale refs remain stale. App access proposals remain exact approval entries: the helper projects ONLY the established access subset and never auto-grants. Elements remain native observation-scoped refs; explicit stale elements are not silently replaced.
- Native automatic modal feedback updates the SDK's current target. Every next native operation still preflights fresh identity. This inherits native modal limitations; it does not invent a dialog by title or silently activate unrelated windows.

State persists across successful calls (`let`, `var`, classes, pure functions), using upstream Node REPL declaration semantics. Script lexical `desktop`/`console` capabilities expire at the receipt. For reusable desktop-aware helpers, **pass the current API explicitly**, e.g. `function clickAt(d,x,y){ return d.click({x,y}); }`, then `await clickAt(desktop,10,20)` in a later execution. A helper that captures an earlier execution's desktop capability intentionally fails as expired. Do not store live input holds between calls.

## Receipts / stop semantics

- Default timeout 30 seconds; accepted range 100..300000 ms. Code <=65536 UTF-8 bytes. Up to 1000 bridge calls per script. Console <=50 records/2000 chars each; final value is bounded, with an explicit preview if truncated. Diagnostics retain the first 100 action receipts. Actual latest four `image_url` media segments are returned unchanged as `output_segments`, not merely text asset references.
- `code_result` includes `{value, console, actions, kernel_reset, input_cleanup}` and, after HITL, a `partial_progress` checkpoint. `actions` carries bounded audit/dispatch/input/effect/observation and selected verification/error diagnostics, not repeated screenshots/frame aliases. Success means script evaluation/dispatch finished, NOT that the application achieved the requested effect.
- Unawaited SDK calls are tracked and drained before success. No host timers are provided. A delayed old Promise cannot reuse its captured desktop capability; waking it later reports `expired_code_execution` and resets the kernel. User-created unresolved local Promises may remain as inert heap state until explicitly resolved by later code; they have no ambient timer/network wakeup.
- Every script scope releases all lease-owned held keys/buttons in `finally`, including success. Runtime error, denied operation, timeout or cancellation revokes the run token and kills/reaps the exact kernel. Even a JS catch cannot continue host effects after an SDK policy failure. No effects are replayed. Preserve diagnostics and independently reconcile the app.
- Public `reset` must be outside the authority user lock. It cancels an active run and waits for its input cleanup, drops heap/state and kills the kernel. If cancellation lands inside an active native action, that action's existing task-cancellation contract can also end the CU session; reset is **not** a guarantee that grants/lease survive every interrupted native action. Idle reset itself changes no app/grant/host lease.

## Capability status / unfinished production acceptance (NOT overall completion)

1. **Desktop/coordinate source support is connected; production GUI acceptance remains pending (Parent extension).** `await desktop.screen({monitor_id?})` returns a real Pillow/Win32 display frame and model-visible media, not a window collage. Current session policy and app-read grants reveal only measured visible opaque regions; protected/ungranted/unknown/layered surfaces and virtual-monitor gaps stay masked. Only the current session indicator's exactly verified translucent status overlay is excluded, including its generic runtime-self `agent_control` classification; the classifier and all other app grants remain unchanged. Display-protected, secure-input, elevated, unresolved, opaque and other mandatory-protected surfaces are never excluded. This is not a backing-pixel grant, and revocation invalidates the frame. Native Z order lets an allowed opaque foreground remain visible over a denied background; DWM visible bounds and conservative corner clipping exclude backing pixels. An empty authorized scope refuses before raw capture instead of returning a misleading black success. `await desktop.clickScreen({x,y})` uses the last frame automatically, hit-tests the exact root/process/package instance, checks current grants/tier, obtains a fresh native window observation, converts physical coordinates to that observation and calls the existing guarded click. One mutation consumes the desktop frame; observe again before another screen-coordinate gesture. SDK `coordinate_space:'physical_screen_px'` normalizes through that same frame origin; the typed actuator receives image coordinates. Watch/TTL/topology/occlusion/identity and cleanup checks remain mandatory. Source tests are not proof of live multi-monitor/UI/game operation.
2. **Pointer-lock camera acceptance remains pending; relative input is implemented in source (Parent extension).** `moveRelative({dx,dy})` now crosses the same typed/shared gate to `mouse_move_relative`, with signed integer deltas -32768..32767 (not both zero), full tier, visible-only dispatch and the existing exact foreground/capture/interference/cancel guards. A `RelativeMove` compiler operation calls RGX's checked SendInput with MOUSEEVENTF_MOVE rather than ABSOLUTE/VIRTUALDESK conversion. It also works in bounded sequences; zero insertion remains not-dispatched. The first source gate reproduced six missing-capability failures and seven invalid-input controls, then all13 passed; actual QuickJS direct/sequence routing was added. This is not raw hardware/anti-cheat bypass, pixel-precise movement or proof that a game consumed the event. Real pointer-lock camera response still requires GUI acceptance; key movement alone is not full gameplay.
3. Public run/reset schemas, the shared nested gate adapter and cross-worker exact-owner routing are connected in source by Caliber/Talos and independently tested by Parent; production rollout and real GUI/game/public ToolGate acceptance remain pending. This backend provides no parallel transport/approval bypass and does not start/restart managed KAIT processes.

## Source verification

`tests/test_computer_use_code_runtime.py` uses actual owned Node/QuickJS children and fake authority only: persistent TLA/state, media, Korean text/modal target, gate/consent, native sequences, simultaneous key/mouse scope, timeout/cancel/reset, old async continuations, wrong owner/generation, exact window-handle refresh/replacement, typed-call lifecycle/action injection negatives, process exit and heap isolation. Host escape negatives include function constructors, eval, process/require/fs/net/child_process and dynamic file imports. No GUI, app/game launch, managed server restart/kill or policy change was performed by this implementation task.


## Final public-entry / HITL integration (2026-11-07)

- `await code_runtime.run(code, context=trusted_context, dispatch_action=callback, timeout_ms=None)` and `await code_runtime.reset(context=trusted_context)` match Caliber's existing manager entrypoints. The supplied callback takes ONE payload; the service adapts it to the context-bound low-level dispatcher. No changes to Caliber's handler files were needed.
- Public `run` obtains a fresh connector snapshot using the same loader as native calls. Only an authoritative absent or verified-ended owner record permits one nested, normally gated `start`. Unknown or active records are never replaced. If another worker owns the active native session, the existing signed owner RPC routes code to that exact owner/generation; only that process creates the JS kernel. The native authority intercepts run/reset **before** its user lock, so nested gated native calls cannot recurse on that lock. `_forward_wait_seconds` now honors the bounded code timeout (+60 seconds, capped360); no new transport was added.
- RPC context contains authenticated string identities, policy snapshot and exact approved-action fingerprints only; no DB/UoW handles, skip-HITL, broad approved-tool names or arbitrary authorization objects. The owner opens a fresh ordinary DB session for each nested ToolExecutor gate operation. Owner-side gate commit failure preserves the native dispatch receipt as outcome-unknown and never replays it. Production DB/ToolGate behavior still requires Parent acceptance; the cross-owner source tests use owned fake coordination/providers.
- `HITLInterrupt` is control flow. Locally the SAME exception object is re-raised after kernel termination and input release, with skeleton args/reason/risk/resume/node fields unchanged. The existing signed RPC transports these exact fields as a bounded JSON approval DTO and reconstructs the same exception type at the caller. The runtime adds scoped partial-progress metadata to pending_output, not broad authorization.
- **No original-script replay after nested ASK:** a real Node regression first reproduced prefix effect count1→2 on ordinary outer-run replay. The repair keeps a per-session receipt checkpoint, discards the interrupted JS heap and retains the exact undispatched native payload. An approved re-call of the same script may execute ONLY that pending operation once, through the ordinary exact-payload gate. It returns `ok=false`, `code_partial_requires_remaining_commands`, and `code_result.partial_progress` including receipts/pending state. Original prefix and tail are NOT evaluated. The model must submit separate remaining code; it must not assume interrupted JS variables survived. Repeating the same original script again does not repeat the pending effect.
- Checkpoints survive code reset within that native session and are never evicted into replay permission. Capacity is32; once full, new scripts fail closed until session end. A nested native approval replay after lost session/process checkpoint refuses `code_approval_checkpoint_missing`, before evaluating code or bootstrapping a replacement session. A changed or unavailable native target is still refused by the original native policy/freshness rules, not rebound/retried from old arguments.
- If input release itself fails, the checkpoint records input_cleanup_pending and cannot execute its pending action on approval replay. Native cleanup/release remains separately necessary. This is intentionally partial-progress recovery, not arbitrary JS snapshot/continuation or durable replay of prior desktop effects.

Added source seams: `authority.execute` code interception and existing cleanup hooks, `session_state.ComputerUseSession.code_runtime`, and four lines in the existing owner RPC timeout helper. `journal_writer.py`, portable-proposal source, public schemas/manifests and handler files were not edited by Talos.


Final source gate (2026-11-07): `venv/Scripts/python.exe -m pytest tests/test_computer_use_code_runtime.py tests/test_computer_use_code_public_contract.py tests/test_windows_computer_use_authority_contract.py tests/test_computer_use_local_coordination_contract.py tests/test_computer_use_access_grant_contract.py -q --tb=short` -> **438 passed / one existing pytest-asyncio deprecation warning**, 89.28s. Dedicated runtime file contributes50 cases with real owned Node/QuickJS children; the public/owner/desktop providers are fixtures, not live GUI or production DB acceptance. Final gate shell epoch1794019792.8805451–1794019886.8401973, exit0, tool history. No separate gate log file is claimed.
