/** Frame-scoped DOM execution and frame-reaching input for one guest page.
 *
 * The backend owns what a frame path means (kait_os_main/services/browser/frames.py):
 * it sends the owner lookup/geometry functions and the isolated world name. This module
 * only routes them over the guest's attached debugger: owner lookup in the parent
 * document -> DOM.describeNode frameId -> in-process frame or out-of-process (OOPIF)
 * session -> the named isolated world. Input goes through CDP Input, never
 * webContents.sendInputEvent/insertText (they do not reach OOPIFs, and insertText with focus
 * inside an OOPIF never settles). Pointer input uses the page session at top-viewport points.
 * Keyboard input for a named frame goes to the session that owns that frame document: a
 * script focus() inside an OOPIF does not move the browser's focused frame, so page-session
 * keys would miss it (measured on Electron 31, single and nested OOPIFs).
 *
 * Admission, debugger attachment and leases belong to aiControlService. This module never
 * attaches, detaches, navigates or evaluates anything outside the requested frame chain. */

export interface FrameEventSource {
  on(event: string, listener: (...args: any[]) => void): unknown;
  removeListener(event: string, listener: (...args: any[]) => void): unknown;
}
export interface FrameDebugger extends FrameEventSource {
  sendCommand(method: string, params?: Record<string, unknown>, sessionId?: string): Promise<any>;
}
export interface FrameHop { token?: string; selector?: string }
export interface FrameSpec { path: FrameHop[]; world_name: string; lookup: string; geometry?: string }
export interface FrameContext { sessionId?: string | undefined; contextId?: number | undefined; frameId?: string | undefined }
export interface FrameFailure {
  success: false; error_code: string; error: string; reason?: string; hop_index?: number;
  side_effect_started: false; [key: string]: unknown;
}
export type FramePoint = { x: number; y: number };

export const FRAME_LIMITS = Object.freeze({ maxDepth: 8, maxSourceChars: 32768, maxHopChars: 2048, commandMs: 5000, attachWaitMs: 300 });

const failure = (error_code: string, error: string, extra: Record<string, unknown> = {}): FrameFailure =>
  ({ success: false, error_code, error, side_effect_started: false, ...extra });
const isFailure = (value: any): value is FrameFailure => Boolean(value && value.success === false);
const sleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

/** Validate an untrusted-shape frame request before any CDP call. */
export function parseFrameSpec(value: unknown): FrameSpec | FrameFailure {
  const spec: any = value;
  if (!spec || typeof spec !== "object" || Array.isArray(spec)) return failure("browser_frame_invalid", "frame must be an object");
  if (!Array.isArray(spec.path) || spec.path.length < 1 || spec.path.length > FRAME_LIMITS.maxDepth) {
    return failure("browser_frame_invalid", `frame.path must name 1..${FRAME_LIMITS.maxDepth} owners`);
  }
  const path: FrameHop[] = [];
  for (const hop of spec.path) {
    const token = typeof hop?.token === "string" ? hop.token.trim() : "";
    const selector = typeof hop?.selector === "string" ? hop.selector.trim() : "";
    const keys = hop && typeof hop === "object" ? Object.keys(hop) : [];
    if (Boolean(token) === Boolean(selector) || keys.length !== 1 || (token || selector).length > FRAME_LIMITS.maxHopChars) {
      return failure("browser_frame_invalid", "each frame.path hop needs exactly one of token or selector");
    }
    path.push(token ? { token } : { selector });
  }
  if (typeof spec.world_name !== "string" || !/^[a-z][a-z0-9_]{0,63}$/.test(spec.world_name)) {
    return failure("browser_frame_invalid", "frame.world_name is invalid");
  }
  for (const key of ["lookup", "geometry"]) {
    const source = spec[key];
    if (source === undefined && key === "geometry") continue;
    if (typeof source !== "string" || !source.trim().startsWith("function") || source.length > FRAME_LIMITS.maxSourceChars) {
      return failure("browser_frame_invalid", `frame.${key} must be a function source`);
    }
  }
  return { path, world_name: spec.world_name, lookup: spec.lookup, ...(spec.geometry ? { geometry: spec.geometry } : {}) };
}

const MODIFIER_BITS: Record<string, number> = { alt: 1, control: 2, ctrl: 2, meta: 4, command: 4, cmd: 4, super: 4, shift: 8 };
export function cdpModifierMask(modifiers: unknown): number {
  const list = Array.isArray(modifiers) ? modifiers : [];
  return list.reduce((mask: number, item) => mask | (MODIFIER_BITS[String(item).trim().toLowerCase()] || 0), 0);
}

type KeyDefinition = { key: string; code: string; keyCode: number; text?: string };
const NAMED_KEYS: Record<string, KeyDefinition> = {
  enter: { key: "Enter", code: "Enter", keyCode: 13, text: "\r" }, tab: { key: "Tab", code: "Tab", keyCode: 9 },
  backspace: { key: "Backspace", code: "Backspace", keyCode: 8 }, delete: { key: "Delete", code: "Delete", keyCode: 46 },
  escape: { key: "Escape", code: "Escape", keyCode: 27 }, space: { key: " ", code: "Space", keyCode: 32, text: " " },
  left: { key: "ArrowLeft", code: "ArrowLeft", keyCode: 37 }, up: { key: "ArrowUp", code: "ArrowUp", keyCode: 38 },
  right: { key: "ArrowRight", code: "ArrowRight", keyCode: 39 }, down: { key: "ArrowDown", code: "ArrowDown", keyCode: 40 },
  home: { key: "Home", code: "Home", keyCode: 36 }, end: { key: "End", code: "End", keyCode: 35 },
  pageup: { key: "PageUp", code: "PageUp", keyCode: 33 }, pagedown: { key: "PageDown", code: "PageDown", keyCode: 34 },
  insert: { key: "Insert", code: "Insert", keyCode: 45 },
  shift: { key: "Shift", code: "ShiftLeft", keyCode: 16 }, control: { key: "Control", code: "ControlLeft", keyCode: 17 },
  alt: { key: "Alt", code: "AltLeft", keyCode: 18 }, meta: { key: "Meta", code: "MetaLeft", keyCode: 91 },
};
const KEY_ALIASES: Record<string, string> = {
  return: "enter", esc: "escape", del: "delete", spacebar: "space", " ": "space", arrowleft: "left", arrowright: "right",
  arrowup: "up", arrowdown: "down", ctrl: "control", command: "meta", cmd: "meta",
};
const SHIFTED: Record<string, string> = {
  "1": "!", "2": "@", "3": "#", "4": "$", "5": "%", "6": "^", "7": "&", "8": "*", "9": "(", "0": ")",
  "-": "_", "=": "+", "[": "{", "]": "}", "\\": "|", ";": ":", "'": "\"", ",": "<", ".": ">", "/": "?", "`": "~",
};
const PUNCTUATION_CODES: Record<string, [string, number]> = {
  "-": ["Minus", 189], "=": ["Equal", 187], "[": ["BracketLeft", 219], "]": ["BracketRight", 221], "\\": ["Backslash", 220],
  ";": ["Semicolon", 186], "'": ["Quote", 222], ",": ["Comma", 188], ".": ["Period", 190], "/": ["Slash", 191], "`": ["Backquote", 192],
};

/** CDP key definition for a KAIT key name; null when the key cannot be expressed. */
export function cdpKeyDefinition(name: unknown, modifiers: unknown = []): KeyDefinition | null {
  const raw = String(name ?? "");
  const lower = raw.trim().toLowerCase();
  const named = NAMED_KEYS[KEY_ALIASES[lower] || lower];
  if (named) return named;
  const fn = /^f([1-9]|1[0-2])$/.exec(lower);
  if (fn) return { key: `F${fn[1]}`, code: `F${fn[1]}`, keyCode: 111 + Number(fn[1]) };
  if (raw.length !== 1) return null;
  const shift = (cdpModifierMask(modifiers) & 8) !== 0;
  if (/^[a-z]$/i.test(raw)) {
    const text = shift ? raw.toUpperCase() : raw;
    return { key: text, code: `Key${raw.toUpperCase()}`, keyCode: raw.toUpperCase().charCodeAt(0), text };
  }
  if (/^[0-9]$/.test(raw)) {
    const text = shift ? SHIFTED[raw] ?? raw : raw;
    return { key: text, code: `Digit${raw}`, keyCode: raw.charCodeAt(0), text };
  }
  const punctuation = PUNCTUATION_CODES[raw];
  if (punctuation) {
    const text = shift ? SHIFTED[raw] || raw : raw;
    return { key: text, code: punctuation[0], keyCode: punctuation[1], text };
  }
  return { key: raw, code: "", keyCode: 0, text: raw };
}

export function createFrameContexts(options: { debugger: FrameDebugger; commandTimeoutMs?: number }) {
  const transport = options.debugger;
  const commandMs = Math.max(1, Number(options.commandTimeoutMs) || FRAME_LIMITS.commandMs);
  const oopifSessions = new Map<string, string>();
  const autoAttached = new Set<string>();
  let disposed = false;

  const send = async (method: string, params: Record<string, unknown> = {}, sessionId?: string) => {
    let timer: NodeJS.Timeout | undefined;
    try {
      return await Promise.race([
        transport.sendCommand(method, params, sessionId),
        new Promise((_, reject) => { timer = setTimeout(() => reject(new Error(`${method} timed out after ${commandMs}ms`)), commandMs); }),
      ]);
    } finally { if (timer) clearTimeout(timer); }
  };
  const onMessage = (_event: unknown, method: string, params: any = {}, sessionId?: string) => {
    if (method === "Target.attachedToTarget" && params?.targetInfo?.type === "iframe" && params.sessionId) {
      oopifSessions.set(String(params.targetInfo.targetId), String(params.sessionId));
      if (autoAttached.has(sessionId || "")) {
        // Nested OOPIFs attach through their parent frame's session.
        void enableAutoAttach(String(params.sessionId)).catch(() => undefined);
      }
    } else if (method === "Target.detachedFromTarget") {
      const detached = String(params?.sessionId || "");
      for (const [frameId, owned] of oopifSessions) if (owned === detached) oopifSessions.delete(frameId);
      autoAttached.delete(detached);
    }
  };
  const onDetach = () => { oopifSessions.clear(); autoAttached.clear(); };
  transport.on("message", onMessage);
  transport.on("detach", onDetach);

  async function enableAutoAttach(sessionId?: string) {
    const key = sessionId || "";
    if (autoAttached.has(key)) return;
    await send("Target.setAutoAttach", { autoAttach: true, waitForDebuggerOnStart: false, flatten: true }, sessionId);
    autoAttached.add(key);
  }

  /** Chromium reports already-attached frames only when auto-attach is first enabled. If another
   * user of this debugger enabled it before us, re-enable it so every live OOPIF is reported again. */
  async function refreshAutoAttach(sessionId?: string) {
    await send("Target.setAutoAttach", { autoAttach: false, waitForDebuggerOnStart: false, flatten: true }, sessionId);
    autoAttached.delete(sessionId || "");
    await enableAutoAttach(sessionId);
  }

  const contextParams = (ctx: FrameContext) => (ctx.contextId === undefined ? {} : { contextId: ctx.contextId });

  async function evaluate(ctx: FrameContext, expression: string, flags: { returnByValue?: boolean; awaitPromise?: boolean; userGesture?: boolean; objectGroup?: string } = {}) {
    try {
      const response = await send("Runtime.evaluate", {
        expression, returnByValue: flags.returnByValue ?? true, awaitPromise: flags.awaitPromise ?? true,
        userGesture: flags.userGesture ?? false, ...(flags.objectGroup ? { objectGroup: flags.objectGroup } : {}), ...contextParams(ctx),
      }, ctx.sessionId);
      if (response?.exceptionDetails) {
        const details = response.exceptionDetails;
        return { ok: false as const, error: String(details.exception?.description || details.text || "Frame script threw") };
      }
      return { ok: true as const, value: flags.returnByValue === false ? response?.result : response?.result?.value };
    } catch (error) {
      const message = (error as Error)?.message || String(error);
      return { ok: false as const, error: message, contextLost: /context with specified id|session with given id|target closed|detached/i.test(message) };
    }
  }

  async function worldFor(frameId: string, sessionId: string | undefined, worldName: string) {
    const created = await send("Page.createIsolatedWorld", { frameId, worldName, grantUniveralAccess: false }, sessionId);
    const contextId = Number(created?.executionContextId);
    if (!Number.isInteger(contextId)) throw new Error("Page.createIsolatedWorld returned no context");
    return contextId;
  }

  async function diagnoseHop(spec: FrameSpec, ctx: FrameContext, index: number): Promise<FrameFailure> {
    const hop = spec.path[index] as FrameHop;
    if (spec.geometry) {
      const diagnosis = await evaluate(ctx, `(${spec.geometry})(${JSON.stringify(hop)}, null)`);
      if (diagnosis.ok && diagnosis.value && diagnosis.value.ok === false) {
        return failure(String(diagnosis.value.error_code || "browser_frame_unavailable"), `Frame owner ${index} is not usable: ${diagnosis.value.reason || "unknown"}`,
          { reason: diagnosis.value.reason, hop_index: index, ...(Number.isInteger(diagnosis.value.frame_match_count) ? { frame_match_count: diagnosis.value.frame_match_count } : {}) });
      }
    }
    return hop.token
      ? failure("browser_snapshot_ref_stale", "Frame owner element is stale or was replaced; take a new snapshot", { reason: "frame_owner_stale", hop_index: index })
      : failure("browser_frame_unavailable", "Frame owner selector did not match exactly one frame", { reason: "frame_not_found", hop_index: index });
  }

  /** Walk the owner chain. contexts[0] is the top document's main world; contexts[i+1] is hop i's frame world. */
  async function resolve(spec: FrameSpec): Promise<{ contexts: FrameContext[] } | FrameFailure> {
    if (disposed) return failure("browser_frame_unavailable", "Frame routing was disposed", { reason: "frame_router_disposed" });
    const objectGroup = `kait-frame-${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
    const touchedSessions = new Set<string | undefined>([undefined]);
    try {
      await enableAutoAttach();
      const contexts: FrameContext[] = [{}];
      for (let index = 0; index < spec.path.length; index += 1) {
        const ctx = contexts[index] as FrameContext;
        const owner = await evaluate(ctx, `(${spec.lookup})(${JSON.stringify(spec.path[index])})`, { returnByValue: false, awaitPromise: false, objectGroup });
        if (!owner.ok || owner.value?.subtype !== "node" || !owner.value?.objectId) {
          if (!owner.ok && (owner as any).contextLost) {
            return failure("browser_frame_unavailable", "Frame document changed during the frame walk", { reason: "frame_context_lost", hop_index: index });
          }
          return await diagnoseHop(spec, ctx, index);
        }
        const described = await send("DOM.describeNode", { objectId: owner.value.objectId }, ctx.sessionId);
        const frameId = typeof described?.node?.frameId === "string" ? described.node.frameId : "";
        if (!frameId) return failure("browser_frame_unavailable", "Frame owner has no loaded frame document", { reason: "frame_not_loaded", hop_index: index });
        let sessionId = oopifSessions.get(frameId) ?? ctx.sessionId;
        let contextId: number | undefined;
        let refreshed = false;
        for (let attempt = 0; attempt < 3 && contextId === undefined; attempt += 1) {
          try {
            contextId = await worldFor(frameId, sessionId, spec.world_name);
          } catch (error) {
            if (!refreshed && !oopifSessions.has(frameId)) {
              refreshed = true;
              await refreshAutoAttach(ctx.sessionId);
            } else {
              // A frame that just swapped into its own process attaches asynchronously.
              await sleep(FRAME_LIMITS.attachWaitMs / 3);
            }
            sessionId = oopifSessions.get(frameId) ?? ctx.sessionId;
            if (attempt === 2) {
              return failure("browser_frame_unavailable", `Frame document is not reachable: ${(error as Error)?.message || String(error)}`,
                { reason: "frame_context_unavailable", hop_index: index });
            }
          }
        }
        if (sessionId !== ctx.sessionId) {
          touchedSessions.add(sessionId);
          await enableAutoAttach(sessionId);
        }
        contexts.push({ sessionId, contextId, frameId });
      }
      return { contexts };
    } catch (error) {
      return failure("browser_frame_unavailable", `Frame walk failed: ${(error as Error)?.message || String(error)}`, { reason: "frame_walk_failed" });
    } finally {
      for (const sessionId of touchedSessions) void send("Runtime.releaseObjectGroup", { objectGroup }, sessionId).catch(() => undefined);
    }
  }

  /** Measure owners innermost -> outermost so a hit-test point climbs through each parent. */
  async function measure(spec: FrameSpec, contexts: FrameContext[], point: FramePoint | null): Promise<any[] | FrameFailure> {
    if (!spec.geometry) return failure("browser_frame_invalid", "frame.geometry is required to measure frames");
    const frames: any[] = new Array(spec.path.length);
    let current: FramePoint | null = point;
    for (let index = spec.path.length - 1; index >= 0; index -= 1) {
      const parentContext = contexts[index] as FrameContext;
      const frameContext = contexts[index + 1] as FrameContext;
      const measured = await evaluate(parentContext, `(${spec.geometry})(${JSON.stringify(spec.path[index])}, ${JSON.stringify(current)})`);
      if (!measured.ok || !measured.value || typeof measured.value !== "object") {
        return failure("browser_frame_unavailable", `Frame owner ${index} could not be measured: ${measured.ok ? "invalid geometry" : measured.error}`,
          { reason: "frame_geometry_unavailable", hop_index: index });
      }
      frames[index] = { ...measured.value, frame_id: frameContext.frameId, out_of_process: frameContext.sessionId !== parentContext.sessionId };
      const parentPoint = measured.value.parent_point;
      current = parentPoint && Number.isFinite(parentPoint.x) && Number.isFinite(parentPoint.y) ? { x: parentPoint.x, y: parentPoint.y } : null;
    }
    return frames;
  }

  /** Run a DOM script in the frame document and measure every owner afterwards. */
  async function execute(spec: FrameSpec, script: string, flags: { hitTestPoint?: boolean; userGesture?: boolean } = {}) {
    const resolved = await resolve(spec);
    if (isFailure(resolved)) return resolved;
    const target = resolved.contexts[resolved.contexts.length - 1] as FrameContext;
    const evaluated = await evaluate(target, script, { userGesture: flags.userGesture ?? true });
    if (!evaluated.ok) {
      return (evaluated as any).contextLost
        ? failure("browser_frame_unavailable", "Frame document changed while the script ran", { reason: "frame_context_lost" })
        : { success: false as const, error: evaluated.error, error_code: "browser_frame_script_failed" };
    }
    const value = evaluated.value;
    const point = flags.hitTestPoint && value && Number.isFinite(value.x) && Number.isFinite(value.y) ? { x: Number(value.x), y: Number(value.y) } : null;
    const frames = await measure(spec, resolved.contexts, point);
    // The script ran; its effect may exist even though an owner could not be measured.
    if (isFailure(frames)) return { ...frames, side_effect_started: null, script_completed: true, result: value };
    return { success: true as const, result: value, frames };
  }

  /** Evaluate a probe script in the frame document (no measurement). */
  async function evaluateInFrame(spec: FrameSpec, script: string) {
    const resolved = await resolve(spec);
    if (isFailure(resolved)) return resolved;
    const evaluated = await evaluate(resolved.contexts[resolved.contexts.length - 1] as FrameContext, script, { userGesture: true });
    return evaluated.ok ? { success: true as const, result: evaluated.value } : { success: false as const, error: evaluated.error, error_code: "browser_frame_script_failed" };
  }

  // Pointer input on the page session; Chromium's input router hit-tests it into OOPIFs.
  async function mouseEvent(type: "mouseMoved" | "mousePressed" | "mouseReleased" | "mouseWheel", point: FramePoint, extra: Record<string, unknown> = {}) {
    await send("Input.dispatchMouseEvent", { type, x: point.x, y: point.y, ...extra });
  }

  /** The session keyboard input for the frame document must use (resolved once per command). */
  async function inputTarget(spec: FrameSpec): Promise<{ success: true; sessionId: string | undefined } | FrameFailure> {
    const resolved = await resolve(spec);
    if (isFailure(resolved)) return resolved;
    return { success: true, sessionId: (resolved.contexts[resolved.contexts.length - 1] as FrameContext).sessionId };
  }
  // Without a target, keys follow the browser's focused frame (the page session reaches an OOPIF focused by a click).
  async function insertText(text: string, target?: { sessionId: string | undefined }) {
    await send("Input.insertText", { text }, target?.sessionId);
  }
  async function key(type: "keyDown" | "keyUp" | "rawKeyDown", definition: KeyDefinition, modifiers: number, target?: { sessionId: string | undefined }) {
    const printable = type === "keyDown" && definition.text !== undefined && (modifiers & ~8) === 0;
    await send("Input.dispatchKeyEvent", {
      type: type === "keyDown" && !printable ? "rawKeyDown" : type, modifiers, key: definition.key, code: definition.code,
      windowsVirtualKeyCode: definition.keyCode, nativeVirtualKeyCode: definition.keyCode,
      ...(printable ? { text: definition.text, unmodifiedText: definition.text } : {}),
    }, target?.sessionId);
  }

  /** Sessions of the out-of-process frames attached so far (file chooser interception arms some of them). */
  function oopifSessionIds(): string[] {
    return Array.from(new Set(oopifSessions.values()));
  }
  /** The session that owns an out-of-process frame; undefined for a frame of the page's own process. */
  function sessionForFrame(frameId: string): string | undefined {
    return oopifSessions.get(frameId);
  }
  /** Have out-of-process frames below `sessionId` reported (idempotent: never re-toggles auto-attach). */
  async function ensureAutoAttach(sessionId?: string) {
    if (disposed) return;
    await enableAutoAttach(sessionId);
  }

  function dispose() {
    if (disposed) return;
    disposed = true;
    transport.removeListener("message", onMessage);
    transport.removeListener("detach", onDetach);
    oopifSessions.clear();
    autoAttached.clear();
  }

  return {
    resolve, measure, execute, evaluateInFrame, mouseEvent, inputTarget, insertText, key,
    oopifSessionIds, sessionForFrame, ensureAutoAttach, dispose, isDisposed: () => disposed,
  };
}
export type FrameContexts = ReturnType<typeof createFrameContexts>;
