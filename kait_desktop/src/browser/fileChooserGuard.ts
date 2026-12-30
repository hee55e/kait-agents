/** File chooser interception, file drops and file input filling for the visible (Electron) browser.
 *
 * Chromium shows a native "Open" dialog for `<input type=file>` activation and showOpenFilePicker().
 * With Page.setInterceptFileChooserDialog the dialog is not shown; the page session that owns the
 * frame emits Page.fileChooserOpened {frameId, mode, backendNodeId?} instead. backendNodeId is
 * absent for File System Access pickers, whose promise then rejects with AbortError.
 *
 * Invariants (Electron 44 / Chromium 152 and Chromium 151, measured 2026-09-22):
 * - Page.enable reaches a session before interception is turned on there: only Page-enabled
 *   agents receive choosers, and Page.disable clears the interception flag.
 * - A backendNodeId is used only in the CDP session its event came on.
 * - An intercepted chooser stays "open" without a cancel event; the next chooser still opens.
 * - dragCancel sends no dragleave; a dragOver outside the viewport first does.
 *
 * aiControlService owns admission, leases and when interception is on; this module keeps the
 * per-viewport chooser records, the arm/disarm leases (with a grace period so a chooser opened by
 * the tail of an action is still intercepted) and the CDP/DOM steps the upload paths share. */

export type CdpSend = (method: string, params?: Record<string, unknown>, sessionId?: string) => Promise<any>;
export type FileChooserKind = "file_input" | "file_system_access";

export interface FileChooserTarget {
  element_token: string;
  frame_id?: string;
  frame?: Record<string, unknown>;
}

export interface FileChooserRecord {
  seq: number;
  viewportId: string;
  guestId: number | null;
  /** CDP session the event came on; undefined is the page (top) session. */
  sessionId: string | undefined;
  frameId: string | null;
  mode: string;
  backendNodeId: number | null;
  kind: FileChooserKind;
  at: number;
  reported: boolean;
  consumed: boolean;
  target: FileChooserTarget | null;
}

export interface FileChooserLease {
  /** True when interception is on for every session this lease was asked for: the page (top)
   * session and each frame session the input was extended to. A session that armed somewhere
   * else covers nothing - the chooser opens in the session the input reaches. */
  readonly armed: boolean;
  readonly failures: Array<{ session: string | null; error: string }>;
  /** Session names interception is on for; the page (top) session is named "page". */
  readonly armedSessions: string[];
  /** Session names this lease asked for and could not arm. */
  readonly failedSessions: string[];
  /** Arm more sessions (frame chains found later) under the same lease. */
  extend(sessionIds: Array<string | undefined>): Promise<void>;
  /** Interception stays on for the grace period after the last lease is released. */
  release(): void;
}

export const FILE_CHOOSER_LIMITS = Object.freeze({
  graceMs: 500,
  armTimeoutMs: 1500,
  reportWaitMs: 40,
  chooserWaitMs: 3000,
  maxChooserWaitMs: 30000,
  recordsPerViewport: 20,
  maxFrameDepth: 8,
});

// ------------------------------------------------------------------ C3 guard state
/** The words every runtime uses for the guard's own state. The Python owner
 * (kait_os_main/services/browser/runtime_adapters/browser_use_file_chooser.py) holds the
 * identical field name, states, scopes and reasons; a parity test reads both sources,
 * because "the guard was off" only helps the model if every lane spells it alike. */
export const FILE_CHOOSER_GUARD_KEY = "file_chooser_guard";
export const GUARD_STATE_ARMED = "armed";
export const GUARD_STATE_UNAVAILABLE = "unavailable";
export const GUARD_SCOPE_ALWAYS_ON = "always_on";
export const GUARD_SCOPE_ACTION_SCOPED = "action_scoped";
export const GUARD_REASON_ON = "interception_on";
export const GUARD_REASON_UNSUPPORTED = "interception_unsupported";
export const GUARD_REASON_CDP_UNAVAILABLE = "cdp_unavailable";
export const GUARD_REASON_ARM_FAILED = "arm_failed";

export interface FileChooserGuardState {
  state: string;
  reason: string;
  scope: string;
  armed_sessions?: string[];
  failed_sessions?: string[];
}

/** Desktop hosts the owner's own visible tab, so interception is armed for one command and
 *  released: the scope is always action_scoped here (always_on is the disposable browser).
 *
 *  `armed` is about the sessions this command's input reaches, never "something armed": a
 *  page session that refused while a leftover session accepted is exactly how a plain click
 *  opens a real OS "Open" dialog on the owner's screen under an answer that says it could not.
 *  The per-session names ride along only when one of them failed, so the ordinary answer stays
 *  the three fields the Python owner promises too. */
export function fileChooserGuardState(
  armed: boolean,
  reason: string,
  sessions?: { armedSessions?: readonly string[]; failedSessions?: readonly string[] } | null,
  scope: string = GUARD_SCOPE_ACTION_SCOPED,
): FileChooserGuardState {
  const failed = sessions?.failedSessions ?? [];
  return {
    state: armed ? GUARD_STATE_ARMED : GUARD_STATE_UNAVAILABLE,
    reason,
    scope,
    ...(failed.length ? { armed_sessions: [...(sessions?.armedSessions ?? [])], failed_sessions: [...failed] } : {}),
  };
}

export const FILE_DROP_LIMITS = Object.freeze({
  acceptWindowMs: 500,
  stepMs: 50,
  dropWaitMs: 500,
  // Copy | Link | Move, what an OS file drag offers (Chromium DragOperation bits).
  dragOperationsMask: 1 | 2 | 16,
  worldName: "kait_upload_drop",
});

type Timer = ReturnType<typeof setTimeout>;

interface ViewportState {
  records: FileChooserRecord[];
  waiters: Set<() => void>;
  leases: number;
  /** Sessions with interception on, keyed by session id ("" = page session). */
  armed: Map<string, CdpSend>;
  disarmTimer: Timer | null;
}

const sessionKey = (sessionId: string | undefined) => sessionId || "";
const sessionOf = (key: string) => (key ? key : undefined);
const errorText = (error: unknown) => (error instanceof Error ? error.message : String(error));

function withTimeout<T>(work: Promise<T>, ms: number, label: string): Promise<T> {
  let timer: Timer | undefined;
  return Promise.race([
    work,
    new Promise<T>((_, reject) => { timer = setTimeout(() => reject(new Error(`${label} timed out after ${ms}ms`)), ms); }),
  ]).finally(() => { if (timer) clearTimeout(timer); });
}

export function createFileChooserGuard(options: {
  graceMs?: number;
  armTimeoutMs?: number;
  now?: () => number;
  log?: (message: string, detail?: unknown) => void;
} = {}) {
  const graceMs = Math.max(0, Number(options.graceMs ?? FILE_CHOOSER_LIMITS.graceMs));
  const armTimeoutMs = Math.max(1, Number(options.armTimeoutMs ?? FILE_CHOOSER_LIMITS.armTimeoutMs));
  const now = options.now ?? (() => Date.now());
  const log = options.log ?? (() => undefined);
  const states = new Map<string, ViewportState>();
  let seq = 0;

  function stateFor(viewportId: string): ViewportState {
    let state = states.get(viewportId);
    if (!state) {
      state = { records: [], waiters: new Set(), leases: 0, armed: new Map(), disarmTimer: null };
      states.set(viewportId, state);
    }
    return state;
  }

  /** Record Page.fileChooserOpened for a viewport; other methods are ignored. */
  function recordEvent(viewportId: string, guestId: number | null, method: string, params: any, sessionId?: string): FileChooserRecord | null {
    if (method !== "Page.fileChooserOpened" || !viewportId) return null;
    const backendNodeId = Number.isInteger(params?.backendNodeId) && params.backendNodeId > 0 ? Number(params.backendNodeId) : null;
    const record: FileChooserRecord = {
      seq: (seq += 1),
      viewportId,
      guestId,
      sessionId: typeof sessionId === "string" && sessionId ? sessionId : undefined,
      frameId: typeof params?.frameId === "string" && params.frameId ? params.frameId : null,
      mode: typeof params?.mode === "string" && params.mode ? params.mode : "selectSingle",
      backendNodeId,
      kind: backendNodeId ? "file_input" : "file_system_access",
      at: now(),
      reported: false,
      consumed: false,
      target: null,
    };
    const state = stateFor(viewportId);
    state.records.push(record);
    if (state.records.length > FILE_CHOOSER_LIMITS.recordsPerViewport) state.records.splice(0, state.records.length - FILE_CHOOSER_LIMITS.recordsPerViewport);
    for (const wake of Array.from(state.waiters)) wake();
    return record;
  }

  /** The sequence floor: records after it happened after this call. */
  function floor(): number {
    return seq;
  }

  function since(viewportId: string, after: number): FileChooserRecord[] {
    return (states.get(viewportId)?.records || []).filter((record) => record.seq > after);
  }

  /** The newest record the AI has not been told about (it may predate `after`). */
  function latestUnreported(viewportId: string): FileChooserRecord | null {
    const records = states.get(viewportId)?.records || [];
    for (let index = records.length - 1; index >= 0; index -= 1) {
      const record = records[index] as FileChooserRecord;
      if (!record.reported && !record.consumed) return record;
    }
    return null;
  }

  function findByToken(viewportId: string, token: string): FileChooserRecord | null {
    if (!token) return null;
    const records = states.get(viewportId)?.records || [];
    for (let index = records.length - 1; index >= 0; index -= 1) {
      const record = records[index] as FileChooserRecord;
      if (record.target?.element_token === token) return record;
    }
    return null;
  }

  /** First record after `after`, waiting up to timeoutMs for one. */
  function waitFor(viewportId: string, after: number, timeoutMs: number): Promise<FileChooserRecord | null> {
    const first = () => since(viewportId, after)[0] || null;
    const existing = first();
    if (existing || timeoutMs <= 0) return Promise.resolve(existing);
    const state = stateFor(viewportId);
    return new Promise((resolve) => {
      let timer: Timer | null = null;
      const finish = () => {
        state.waiters.delete(wake);
        if (timer) clearTimeout(timer);
        resolve(first());
      };
      const wake = () => { if (first()) finish(); };
      state.waiters.add(wake);
      timer = setTimeout(finish, timeoutMs);
    });
  }

  async function armSession(state: ViewportState, send: CdpSend, sessionId: string | undefined) {
    const key = sessionKey(sessionId);
    if (state.armed.has(key)) return;
    // Page.enable first: a session whose Page agent is off never reports the chooser.
    await withTimeout(send("Page.enable", {}, sessionId), armTimeoutMs, "Page.enable");
    await withTimeout(send("Page.setInterceptFileChooserDialog", { enabled: true }, sessionId), armTimeoutMs, "Page.setInterceptFileChooserDialog");
    state.armed.set(key, send);
  }

  function disarmNow(viewportId: string) {
    const state = states.get(viewportId);
    if (!state) return;
    state.disarmTimer = null;
    if (state.leases > 0) return;
    const armed = Array.from(state.armed.entries());
    state.armed.clear();
    // All sends start synchronously, so a later arm is queued behind them on each session.
    for (const [key, send] of armed) {
      send("Page.setInterceptFileChooserDialog", { enabled: false }, sessionOf(key))
        .catch((error: unknown) => log("[AI Browser] file chooser interception could not be turned off", { viewportId, session: key || null, error: errorText(error) }));
    }
  }

  /**
   * Turn interception on for `sessionIds` (undefined = page session) until the lease is released
   * and the grace period passed. `wait: false` sends the commands without awaiting them (a paused
   * page answers only after its dialog closes, and the page must still be intercepted then).
   */
  async function arm(viewportId: string, send: CdpSend, sessionIds: Array<string | undefined>, armOptions: { wait?: boolean } = {}): Promise<FileChooserLease> {
    const state = stateFor(viewportId);
    state.leases += 1;
    if (state.disarmTimer) {
      clearTimeout(state.disarmTimer);
      state.disarmTimer = null;
    }
    let released = false;
    let topArmed = false;
    const failures: Array<{ session: string | null; error: string }> = [];
    const armedSessions: string[] = [];
    const failedSessions: string[] = [];
    // The page (top) session has no id of its own; it is named so the report can still point at it.
    const sessionName = (sessionId: string | undefined) => sessionId ?? "page";
    const armAll = async (ids: Array<string | undefined>) => {
      for (const sessionId of ids) {
        if (released) return;
        const name = sessionName(sessionId);
        try {
          if (armOptions.wait === false) {
            const key = sessionKey(sessionId);
            if (!state.armed.has(key)) {
              state.armed.set(key, send);
              send("Page.enable", {}, sessionId).catch((error: unknown) => log("[AI Browser] Page.enable for file chooser interception failed", errorText(error)));
              send("Page.setInterceptFileChooserDialog", { enabled: true }, sessionId).catch((error: unknown) => {
                if (state.armed.get(key) === send) state.armed.delete(key);
                log("[AI Browser] file chooser interception could not be turned on", errorText(error));
              });
            }
          } else {
            await armSession(state, send, sessionId);
          }
          if (sessionId === undefined) topArmed = true;
          if (!armedSessions.includes(name)) armedSessions.push(name);
          const recovered = failedSessions.indexOf(name);
          if (recovered >= 0) failedSessions.splice(recovered, 1);
        } catch (error) {
          failures.push({ session: sessionId ?? null, error: errorText(error) });
          if (!failedSessions.includes(name)) failedSessions.push(name);
        }
      }
    };
    await armAll(sessionIds);
    return {
      // A frame session the input needs and could not be armed leaves the click as uncovered
      // as a page session that refused, so it downgrades the lease the same way.
      get armed() { return topArmed && failedSessions.length === 0; },
      failures,
      armedSessions,
      failedSessions,
      extend: (ids: Array<string | undefined>) => armAll(ids),
      release() {
        if (released) return;
        released = true;
        state.leases = Math.max(0, state.leases - 1);
        if (state.leases > 0) return;
        if (state.disarmTimer) clearTimeout(state.disarmTimer);
        const timer = setTimeout(() => disarmNow(viewportId), graceMs);
        (timer as { unref?: () => void }).unref?.();
        state.disarmTimer = timer;
      },
    };
  }

  /** The debugger detached: its sessions and interception are gone. */
  function forgetSessions(viewportId: string) {
    states.get(viewportId)?.armed.clear();
  }

  function clear(viewportId: string) {
    const state = states.get(viewportId);
    if (!state) return;
    if (state.disarmTimer) clearTimeout(state.disarmTimer);
    for (const wake of Array.from(state.waiters)) wake();
    state.waiters.clear();
    states.delete(viewportId);
  }

  function dispose() {
    for (const viewportId of Array.from(states.keys())) clear(viewportId);
  }

  return { recordEvent, floor, since, latestUnreported, findByToken, waitFor, arm, forgetSessions, clear, dispose };
}
export type FileChooserGuard = ReturnType<typeof createFileChooserGuard>;

/** The C2 `file_chooser` result field for one record. */
export function fileChooserReport(record: FileChooserRecord, extra: Record<string, unknown> = {}) {
  return {
    opened: true,
    intercepted: true,
    mode: record.mode,
    kind: record.kind,
    ...(record.frameId ? { frame_id: record.frameId } : {}),
    ...(record.target ? { target: record.target } : {}),
    ...extra,
  };
}

// ------------------------------------------------------------------ frame chains
// Choosers in an out-of-process frame (OOPIF) are reported only by that frame's session, so
// interception must be on there too. Only the frames under the input point (or holding focus)
// are armed, never every OOPIF of the page.

/** Walks same-origin frames from the top document; reports a cross-origin frame under the point/focus.
 * With `returnOwner` the expression evaluates to that frame's owner element instead. */
export function buildFrameWalkScript(where: { point: { x: number; y: number } } | { focus: true }, returnOwner: boolean): string {
  const point = "point" in where ? { x: Number(where.point.x), y: Number(where.point.y) } : null;
  return `(() => {
  const point = ${JSON.stringify(point)};
  let doc = document;
  let x = point ? point.x : 0;
  let y = point ? point.y : 0;
  for (let depth = 0; depth < ${FILE_CHOOSER_LIMITS.maxFrameDepth}; depth += 1) {
    const el = point ? doc.elementFromPoint(x, y) : doc.activeElement;
    if (!el || (el.localName !== 'iframe' && el.localName !== 'frame')) return ${returnOwner ? "null" : "{ cross_origin: false }"};
    const rect = el.getBoundingClientRect();
    const style = doc.defaultView ? doc.defaultView.getComputedStyle(el) : null;
    const left = rect.left + (el.clientLeft || 0) + ((style && parseFloat(style.paddingLeft)) || 0);
    const top = rect.top + (el.clientTop || 0) + ((style && parseFloat(style.paddingTop)) || 0);
    let inner = null;
    try { inner = el.contentDocument; } catch (_error) { inner = null; }
    if (!inner) return ${returnOwner ? "el" : "{ cross_origin: true, local: { x: x - left, y: y - top }, depth }"};
    x -= left;
    y -= top;
    doc = inner;
  }
  return ${returnOwner ? "null" : "{ cross_origin: false }"};
})()`;
}

export interface FrameChainIo {
  /** By-value evaluation in the top document's main world (no user gesture). */
  evaluateTop(expression: string): Promise<any>;
  send: CdpSend;
  /** Make out-of-process frames below `sessionId` known (idempotent). */
  prepare(sessionId: string | undefined): Promise<void>;
  sessionForFrame(frameId: string): string | undefined;
  log?: (message: string, detail?: unknown) => void;
}

/** Sessions of the out-of-process frames under a top-viewport point (or holding focus), outermost first. */
export async function outOfProcessFrameChain(io: FrameChainIo, where: { point: { x: number; y: number } } | { focus: true }): Promise<string[]> {
  const chain: string[] = [];
  let session: string | undefined;
  let current = where;
  for (let depth = 0; depth < FILE_CHOOSER_LIMITS.maxFrameDepth; depth += 1) {
    const probe = buildFrameWalkScript(current, false);
    const found = session === undefined
      ? await io.evaluateTop(probe)
      : (await io.send("Runtime.evaluate", { expression: probe, returnByValue: true }, session))?.result?.value;
    if (!found || typeof found !== "object" || found.cross_origin !== true) break;
    const parent = session;
    const objectGroup = `kait-chooser-chain-${Date.now().toString(36)}-${depth}`;
    let child: string | undefined;
    try {
      const owner = await io.send("Runtime.evaluate", { expression: buildFrameWalkScript(current, true), returnByValue: false, objectGroup }, parent);
      const objectId = owner?.result?.objectId;
      if (typeof objectId === "string" && objectId) {
        const described = await io.send("DOM.describeNode", { objectId }, parent);
        const frameId = typeof described?.node?.frameId === "string" ? described.node.frameId : "";
        if (frameId) {
          await io.prepare(parent);
          child = io.sessionForFrame(frameId);
        }
      }
    } finally {
      await io.send("Runtime.releaseObjectGroup", { objectGroup }, parent)
        .catch((error: unknown) => io.log?.("[AI Browser] frame chain object cleanup failed", { session: parent ?? null, error: errorText(error) }));
    }
    // A frame that is not (yet) attached as its own target cannot be armed; its chooser would not be reported.
    if (!child || child === parent) break;
    chain.push(child);
    session = child;
    if ("point" in current) {
      const local = found.local;
      if (!local || !Number.isFinite(local.x) || !Number.isFinite(local.y)) break;
      current = { point: { x: Number(local.x), y: Number(local.y) } };
    }
  }
  return chain;
}

// ------------------------------------------------------------------ element tokens
/** Runtime.callFunctionOn on an element: register it in the page's element-token registry (the
 * same shape the backend's snapshot script keeps) and return its token and file input facts. */
export const REGISTER_ELEMENT_TOKEN_FUNCTION = `function () {
  const el = this;
  if (!el || el.nodeType !== 1) return null;
  const root = window.__KAIT_BROWSER_ELEMENT_TOKENS__ || (window.__KAIT_BROWSER_ELEMENT_TOKENS__ = {
    document_token: 'kait-doc-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2),
    next: 1, byElement: new WeakMap(), byToken: new Map(),
  });
  if (typeof root.document_token !== 'string' || !root.document_token) root.document_token = 'kait-doc-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2);
  if (!(root.byElement instanceof WeakMap)) root.byElement = new WeakMap();
  if (!(root.byToken instanceof Map)) root.byToken = new Map();
  if (!Number.isInteger(root.next) || root.next < 1) root.next = 1;
  let token = root.byElement.get(el);
  if (!token) {
    token = root.document_token + '-el-' + (root.next++);
    root.byElement.set(el, token);
    root.byToken.set(token, el);
  }
  return { element_token: token, tag: String(el.localName || ''), type: String(el.type || ''), multiple: Boolean(el.multiple), accept: String(el.accept || ''), directory: Boolean(el.webkitdirectory) };
}`;

/** Would activating this element open a file chooser? The three rules are the backend's own
 * upload target resolution (kait_os_main/services/browser/snapshot/dom_upload.py): the element
 * is a file input, it is or sits inside a label whose control is one, or it holds exactly one
 * non-directory file input. Anything else - and any element we cannot find - answers null, so
 * an ordinary click is never refused because this probe had nothing to say.
 *
 * The chooser's input is registered in the page's element-token registry with the same function
 * upload uses, so the refusal can name the input to fill instead of the button to click. */
export function buildUploadChooserTargetScript(token: string | null, point: { x: number; y: number } | null): string {
  return `(() => {
  const fileInputOf = (el) => {
    if (!(el instanceof Element)) return null;
    if (el instanceof HTMLInputElement && el.type === 'file') return el;
    const label = el instanceof HTMLLabelElement ? el : (el.closest ? el.closest('label') : null);
    const control = label && label.control;
    return control instanceof HTMLInputElement && control.type === 'file' ? control : null;
  };
  const soleDescendantFileInput = (el) => {
    if (!(el instanceof Element) || typeof el.querySelectorAll !== 'function') return null;
    const inputs = Array.from(el.querySelectorAll('input[type="file"]'))
      .filter((input) => !(input.webkitdirectory || input.hasAttribute('webkitdirectory')));
    return inputs.length === 1 ? inputs[0] : null;
  };
  const wantedToken = ${JSON.stringify(token)};
  const point = ${JSON.stringify(point)};
  const registry = window.__KAIT_BROWSER_ELEMENT_TOKENS__;
  let el = wantedToken && registry && registry.byToken instanceof Map ? registry.byToken.get(wantedToken) : null;
  if (!(el instanceof Element) && point) el = document.elementFromPoint(point.x, point.y);
  if (!(el instanceof Element)) return null;
  const labelled = fileInputOf(el);
  const input = labelled || soleDescendantFileInput(el);
  if (!input) return null;
  const registered = (${REGISTER_ELEMENT_TOKEN_FUNCTION}).call(input);
  return {
    opens_chooser: true,
    via: labelled ? (input === el ? 'file_input' : 'label_control') : 'descendant_file_input',
    element_token: registered && registered.element_token ? registered.element_token : null,
    multiple: Boolean(input.multiple),
    directory: Boolean(input.webkitdirectory || input.hasAttribute('webkitdirectory')),
    disabled: Boolean(input.disabled),
  };
})()`;
}

// ------------------------------------------------------------------ file input filling
/** Runtime.callFunctionOn on the file input. `token` null skips the registry identity check (a
 * chooser's node comes from its CDP event, not from the registry). */
export const FILE_INPUT_CHECK_FUNCTION = `function(token, count, expectedNames) {
  const registry = window.__KAIT_BROWSER_ELEMENT_TOKENS__;
  if (!this.isConnected || this.ownerDocument !== document) return { ok: false, code: 'browser_snapshot_ref_stale' };
  if (token !== null && (!(registry && registry.byToken instanceof Map) || registry.byToken.get(token) !== this))
    return { ok: false, code: 'browser_snapshot_ref_stale' };
  const view = this.ownerDocument.defaultView;
  const Input = view && view.HTMLInputElement;
  if (!Input || !(this instanceof Input) || this.type !== 'file' || this.webkitdirectory)
    return { ok: false, code: 'browser_upload_target_invalid' };
  if (this.disabled || this.matches(':disabled')) return { ok: false, code: 'browser_upload_target_disabled' };
  for (let el = this; el; el = el.parentElement || (el.getRootNode && el.getRootNode() && el.getRootNode().host)) {
    if (el.inert || (el.getAttribute && el.getAttribute('aria-disabled') === 'true')) return { ok: false, code: 'browser_upload_target_disabled' };
  }
  if (count > 1 && !this.multiple) return { ok: false, code: 'browser_upload_multiple_not_allowed' };
  const names = Array.from(this.files || [], (file) => file.name);
  return { ok: true, names, verified: expectedNames !== null && names.length === expectedNames.length && names.every((name, i) => name === expectedNames[i]) };
}`;

/** Record the file names change/input events carry: pages that clear input.value in their change
 * handler (to allow re-picking the same file) leave an empty FileList behind. */
export const FILE_INPUT_WATCH_FUNCTION = `function(watchKey) {
  const el = this;
  if (typeof el.addEventListener !== 'function') return false;
  const store = window.__KAIT_UPLOAD_WATCHES__ || (window.__KAIT_UPLOAD_WATCHES__ = new Map());
  const watch = { names: null, count: 0, listener: null };
  watch.listener = (event) => {
    if (event.target !== el) return;
    watch.count += 1;
    watch.names = Array.from(el.files || [], (file) => file.name);
  };
  el.addEventListener('change', watch.listener, true);
  el.addEventListener('input', watch.listener, true);
  store.set(watchKey, watch);
  return true;
}`;

export const FILE_INPUT_WATCH_READ_FUNCTION = `function(watchKey) {
  const store = window.__KAIT_UPLOAD_WATCHES__;
  const watch = store && store.get(watchKey);
  if (!watch) return null;
  store.delete(watchKey);
  if (typeof this.removeEventListener === 'function') {
    this.removeEventListener('change', watch.listener, true);
    this.removeEventListener('input', watch.listener, true);
  }
  return { names: watch.names, count: watch.count };
}`;

export type FillOutcome =
  | { ok: true; names: string[]; verification: Record<string, unknown> }
  | { ok: false; code: string; error: string; dispatchState: "not_dispatched" | "unknown" | "complete"; names?: string[]; verification?: Record<string, unknown> };

const sameNames = (actual: unknown, expected: string[]) =>
  Array.isArray(actual) && actual.length === expected.length && actual.every((name, index) => name === expected[index]);

/**
 * Check a resolved file input object, set its files with DOM.setFileInputFiles and verify them.
 * `send` is already bound to the object's session. Success needs the FileList or a change/input
 * event to carry exactly the expected names; nothing else counts.
 */
export async function fillFileInputObject(io: {
  send: (method: string, params: Record<string, unknown>) => Promise<any>;
  objectId: string;
  files: string[];
  expectedNames: string[];
  token: string | null;
  isCurrent: () => boolean;
  changedCode: string;
  staleCode?: string;
  log?: (message: string, detail?: unknown) => void;
}): Promise<FillOutcome> {
  let dispatchState: "not_dispatched" | "unknown" | "complete" = "not_dispatched";
  const staleCode = io.staleCode || "browser_snapshot_ref_stale";
  const call = async (functionDeclaration: string, args: unknown[]) => {
    const result = await io.send("Runtime.callFunctionOn", {
      objectId: io.objectId, functionDeclaration, returnByValue: true, arguments: args.map((value) => ({ value })),
    });
    return result?.exceptionDetails ? null : result?.result?.value;
  };
  try {
    const before = await call(FILE_INPUT_CHECK_FUNCTION, [io.token, io.files.length, null]);
    if (!io.isCurrent()) return { ok: false, code: io.changedCode, error: "Guest registration changed before upload dispatch", dispatchState };
    if (!before?.ok) return { ok: false, code: before?.code || staleCode, error: "Exact upload target failed preflight", dispatchState };
    const watchKey = `kait-upload-${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
    // Without the watcher only the FileList can verify (a page that clears it then fails honestly).
    const watching = await call(FILE_INPUT_WATCH_FUNCTION, [watchKey]).catch((error: unknown) => {
      io.log?.("[AI Browser] upload change watcher unavailable", errorText(error));
      return false;
    });
    if (!io.isCurrent()) return { ok: false, code: io.changedCode, error: "Guest registration changed before upload dispatch", dispatchState };
    dispatchState = "unknown";
    await io.send("DOM.setFileInputFiles", { files: io.files, objectId: io.objectId });
    dispatchState = "complete";
    if (!io.isCurrent()) return { ok: false, code: io.changedCode, error: "Guest changed after upload dispatch; do not replay", dispatchState };
    const after = await call(FILE_INPUT_CHECK_FUNCTION, [io.token, io.files.length, io.expectedNames]);
    const watched = watching ? await call(FILE_INPUT_WATCH_READ_FUNCTION, [watchKey]).catch((error: unknown) => {
      io.log?.("[AI Browser] upload change watcher read failed", errorText(error));
      return null;
    }) : null;
    if (!io.isCurrent()) return { ok: false, code: io.changedCode, error: "Guest changed during upload verification; do not replay", dispatchState };
    const fileListVerified = Boolean(after?.ok && after.verified === true);
    const changeVerified = Boolean(after?.ok && watched && sameNames(watched.names, io.expectedNames));
    const names: string[] = Array.isArray(after?.names) ? after.names : [];
    if (!fileListVerified && !changeVerified) {
      return {
        ok: false, code: "browser_action_verification_failed",
        error: "Upload dispatched but the exact FileList was not verified; do not replay",
        dispatchState, names,
        verification: { verified: false, file_list_names: names, change_event_names: watched?.names ?? null },
      };
    }
    return {
      ok: true,
      names: io.expectedNames,
      verification: {
        verified: true,
        file_count: io.expectedNames.length,
        source: fileListVerified ? "file_list" : "change_event",
        ...(fileListVerified ? {} : { file_list_reset_by_page: true }),
      },
    };
  } catch (error) {
    return { ok: false, code: "browser_upload_transport_failed", error: errorText(error), dispatchState };
  }
}

// ------------------------------------------------------------------ file drops
/** Installs capture listeners for dragenter/dragover/dragleave/drop in the frame under the point and
 * its same-origin ancestors. Event objects are kept so defaultPrevented is read after page handlers
 * ran. A cross-origin frame under the point is reported (its drop cannot be observed). */
export function buildDropProbeInstallScript(token: string, point: { x: number; y: number }): string {
  return `(() => {
  const token = ${JSON.stringify(token)};
  const point = ${JSON.stringify({ x: Number(point.x), y: Number(point.y) })};
  const root = globalThis.__KAIT_UPLOAD_DROP_PROBES__ || (globalThis.__KAIT_UPLOAD_DROP_PROBES__ = {});
  const old = root[token];
  if (old && Array.isArray(old.listeners)) for (const item of old.listeners) item.target.removeEventListener(item.type, item.listener, true);
  const describe = (el) => (el && el.nodeType === 1 ? { tag: String(el.localName || ''), id: el.id || null } : null);
  const windows = [window];
  let doc = document;
  let x = point.x;
  let y = point.y;
  let under = null;
  let crossOrigin = false;
  for (let depth = 0; depth < ${FILE_CHOOSER_LIMITS.maxFrameDepth}; depth += 1) {
    const el = doc.elementFromPoint(x, y);
    under = el;
    if (!el || (el.localName !== 'iframe' && el.localName !== 'frame')) break;
    let inner = null;
    try { inner = el.contentDocument; } catch (_error) { inner = null; }
    if (!inner || !inner.defaultView) { crossOrigin = true; break; }
    const rect = el.getBoundingClientRect();
    const style = doc.defaultView ? doc.defaultView.getComputedStyle(el) : null;
    x -= rect.left + (el.clientLeft || 0) + ((style && parseFloat(style.paddingLeft)) || 0);
    y -= rect.top + (el.clientTop || 0) + ((style && parseFloat(style.paddingTop)) || 0);
    doc = inner;
    windows.push(inner.defaultView);
  }
  const probe = { updates: [], leaves: 0, drop: null, listeners: [] };
  const onUpdate = (event) => {
    probe.updates.push({ type: event.type, event, target: describe(event.target) });
    if (probe.updates.length > 64) probe.updates.shift();
  };
  const onLeave = () => { probe.leaves += 1; };
  const onDrop = (event) => {
    const files = event.dataTransfer && event.dataTransfer.files ? Array.from(event.dataTransfer.files, (file) => file.name) : [];
    probe.drop = { event, names: files, target: describe(event.target) };
  };
  for (const target of windows) {
    for (const [type, listener] of [['dragenter', onUpdate], ['dragover', onUpdate], ['dragleave', onLeave], ['drop', onDrop]]) {
      target.addEventListener(type, listener, true);
      probe.listeners.push({ target, type, listener });
    }
  }
  root[token] = probe;
  return { ok: true, cross_origin_frame: crossOrigin, frame_depth: windows.length - 1, under: describe(under) };
})()`;
}

/** Reads (and with cleanup removes) a drop probe. `accepted` follows Blink: the last dragenter or
 * dragover of an update decides, by whether a page handler canceled it. */
export function buildDropProbeReadScript(token: string, cleanup: boolean): string {
  return `(() => {
  const root = globalThis.__KAIT_UPLOAD_DROP_PROBES__ || {};
  const probe = root[${JSON.stringify(token)}];
  if (!probe) return { ok: false, error: 'probe_not_found' };
  const last = probe.updates.length ? probe.updates[probe.updates.length - 1] : null;
  const result = {
    ok: true,
    update_count: probe.updates.length,
    last_update: last ? { type: last.type, default_prevented: Boolean(last.event.defaultPrevented), target: last.target } : null,
    accepted: Boolean(last && last.event.defaultPrevented),
    leave_count: probe.leaves,
    drop_received: Boolean(probe.drop),
    drop_default_prevented: Boolean(probe.drop && probe.drop.event.defaultPrevented),
    drop_names: probe.drop ? probe.drop.names : [],
    drop_target: probe.drop ? probe.drop.target : null,
  };
  if (${JSON.stringify(cleanup)}) {
    for (const item of probe.listeners) item.target.removeEventListener(item.type, item.listener, true);
    delete root[${JSON.stringify(token)}];
  }
  return result;
})()`;
}

export type DropOutcome =
  | { ok: true; names: string[]; verification: Record<string, unknown> }
  | {
      ok: false; code: string; error: string; sideEffectStarted: boolean | null; safeRetry: boolean; hint: string;
      reason?: string; cleanupDragleave?: boolean; verification?: Record<string, unknown>;
    };

/**
 * Drop files at a top-viewport point with Input.dispatchDragEvent (page session). The page must
 * accept the drag (cancel dragenter/dragover) within the accept window, then receive the drop and
 * claim it (cancel drop) with exactly the expected names.
 */
export async function dropFilesAtPoint(io: {
  send: CdpSend;
  sleep: (ms: number) => Promise<void>;
  point: { x: number; y: number };
  files: string[];
  expectedNames: string[];
  acceptWindowMs?: number;
  stepMs?: number;
  dropWaitMs?: number;
  log?: (message: string, detail?: unknown) => void;
}): Promise<DropOutcome> {
  const token = `kait-drop-${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
  const acceptWindowMs = Math.max(0, Number(io.acceptWindowMs ?? FILE_DROP_LIMITS.acceptWindowMs));
  const stepMs = Math.max(1, Number(io.stepMs ?? FILE_DROP_LIMITS.stepMs));
  const dropWaitMs = Math.max(0, Number(io.dropWaitMs ?? FILE_DROP_LIMITS.dropWaitMs));
  const data = { items: [], files: io.files, dragOperationsMask: FILE_DROP_LIMITS.dragOperationsMask };
  let contextId: number | undefined;
  let started = false;
  const evaluate = async (expression: string) => {
    const response = await io.send("Runtime.evaluate", { expression, contextId, returnByValue: true });
    if (response?.exceptionDetails) throw new Error(String(response.exceptionDetails.exception?.description || response.exceptionDetails.text || "Drop probe threw"));
    return response?.result?.value;
  };
  const drag = (type: string, x: number, y: number) => io.send("Input.dispatchDragEvent", { type, x, y, data });
  // Reading or removing the probe after the outcome is known; a failure only loses cleanup evidence.
  const readQuietly = (cleanup: boolean) => evaluate(buildDropProbeReadScript(token, cleanup)).catch((error: unknown) => {
    io.log?.("[AI Browser] drop probe read failed", { cleanup, error: errorText(error) });
    return null;
  });
  const noEffect = (code: string, error: string, hint: string, extra: { reason?: string } = {}): DropOutcome =>
    ({ ok: false, code, error, sideEffectStarted: false, safeRetry: true, hint, ...extra });
  try {
    const tree = await io.send("Page.getFrameTree", {});
    const frameId = tree?.frameTree?.frame?.id;
    if (typeof frameId !== "string" || !frameId) {
      return noEffect("browser_action_verification_unavailable", "The page frame could not be read, so a drop could not be verified; nothing was dropped", "Retry after the page finished loading.");
    }
    const world = await io.send("Page.createIsolatedWorld", { frameId, worldName: FILE_DROP_LIMITS.worldName, grantUniveralAccess: false });
    contextId = Number.isInteger(world?.executionContextId) ? Number(world.executionContextId) : undefined;
    if (contextId === undefined) {
      return noEffect("browser_action_verification_unavailable", "A drop probe could not be installed; nothing was dropped", "Retry after the page finished loading.");
    }
    const installed = await evaluate(buildDropProbeInstallScript(token, io.point));
    if (!installed?.ok) {
      return noEffect("browser_action_verification_unavailable", "A drop probe could not be installed; nothing was dropped", "Retry after the page finished loading.");
    }
    if (installed.cross_origin_frame) {
      await readQuietly(true);
      return noEffect("browser_upload_drop_frame_unsupported",
        "The point is over a cross-origin frame, where a drop cannot be verified; nothing was dropped",
        "Target the frame's file input or its upload button instead of dropping at x,y.", { reason: "cross_origin_frame" });
    }
    started = true;
    await drag("dragEnter", io.point.x, io.point.y);
    let read = await evaluate(buildDropProbeReadScript(token, false));
    const deadline = Date.now() + acceptWindowMs;
    // Drop zones often draw an overlay on dragenter and accept on the overlay's next dragover,
    // as a real OS drag repeats dragover; keep updating for the accept window.
    while (!read?.accepted && Date.now() < deadline) {
      await io.sleep(stepMs);
      await drag("dragOver", io.point.x, io.point.y);
      read = await evaluate(buildDropProbeReadScript(token, false));
    }
    if (!read?.accepted) {
      // dragCancel alone sends no dragleave; leaving the viewport first lets the page clear its hover state.
      await drag("dragOver", -5, -5);
      await drag("dragCancel", -5, -5);
      await io.sleep(stepMs);
      const final = await readQuietly(true);
      return {
        ok: false, code: "browser_upload_drop_not_accepted",
        error: "The page did not accept a file drag at this point; nothing was dropped",
        sideEffectStarted: true, safeRetry: true, reason: "drag_not_accepted",
        cleanupDragleave: Boolean(final && final.leave_count > 0),
        hint: "The drag reached the page but no drop target accepted files here. Target the file input, its label or its upload button instead.",
        verification: { verified: false, update_count: read?.update_count ?? 0, last_update: read?.last_update ?? null },
      };
    }
    await drag("drop", io.point.x, io.point.y);
    let after = await evaluate(buildDropProbeReadScript(token, false));
    const dropDeadline = Date.now() + dropWaitMs;
    while (!after?.drop_received && Date.now() < dropDeadline) {
      await io.sleep(Math.min(stepMs, 16));
      after = await evaluate(buildDropProbeReadScript(token, false));
    }
    after = (await readQuietly(true)) || after;
    const verification = {
      drop_received: Boolean(after?.drop_received), default_prevented: Boolean(after?.drop_default_prevented),
      names: Array.isArray(after?.drop_names) ? after.drop_names : [], drop_target: after?.drop_target ?? null,
    };
    const stop = { safeRetry: false, sideEffectStarted: true as const };
    if (!verification.drop_received) {
      return { ok: false, code: "browser_action_verification_failed", error: "The drop was sent but the page did not observe it; do not replay", reason: "drop_not_observed", ...stop,
        hint: "Take a snapshot to see whether the page received the files before trying again.", verification: { verified: false, ...verification } };
    }
    if (!verification.default_prevented) {
      return { ok: false, code: "browser_upload_drop_not_claimed", error: "The page received the drop but no handler claimed it, so its effect is unknown; do not replay", reason: "drop_not_claimed", ...stop,
        hint: "Take a snapshot to see what the page did with the drop. Target the file input or its upload button instead.", verification: { verified: false, ...verification } };
    }
    if (!sameNames(verification.names, io.expectedNames)) {
      return { ok: false, code: "browser_action_verification_failed", error: "The page received a drop with other file names than requested; do not replay", reason: "drop_names_mismatch", ...stop,
        hint: "Take a snapshot to see what the page received before trying again.", verification: { verified: false, ...verification } };
    }
    return { ok: true, names: io.expectedNames, verification: { verified: true, file_count: io.expectedNames.length, ...verification } };
  } catch (error) {
    if (contextId !== undefined) await readQuietly(true);
    return {
      ok: false, code: "browser_upload_transport_failed", error: errorText(error),
      sideEffectStarted: started ? null : false, safeRetry: !started,
      hint: started ? "The drag may have reached the page. Take a snapshot before trying again." : "Nothing was dropped. Retry.",
    };
  }
}
