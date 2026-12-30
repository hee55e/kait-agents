import { randomUUID } from "node:crypto";
import { androidMobileUserAgent, EMULATION_OBSERVED_ONLY_FACTS, EMULATION_VERIFIED_FACTS, MOBILE_DEFAULT } from "./emulationContract";

/** Exact-target diagnostics/emulation. Admission, debugger attachment/lease and IPC
 * authorization belong to aiControlService. Never attaches, detaches, navigates,
 * changes focus, evaluates caller code, or disables shared CDP domains. The
 * emulation probe is this module's own fixed expression, never a caller's. */
export type FeatureCommand =
  | { command: "console"; operation?: "start" | "list" | "clear" | "status"; cursor?: number; limit?: number; contains?: string; errors_only?: boolean }
  | { command: "network"; kind?: "list" | "response_body"; cursor?: number; limit?: number; request_id?: string; offset?: number; max_chars?: number; contains?: string; errors_only?: boolean }
  | { command: "emulate"; color_scheme?: "light" | "dark" | "no-preference"; width?: number; height?: number;
      device_scale_factor?: number; mobile?: boolean; touch?: boolean; user_agent?: string | null; reset?: boolean };
export interface FeatureResult { success: boolean; error_code?: string; error?: string; [key: string]: any }
export interface FeatureEventSource {
  on(event: string, listener: (...args: any[]) => void): unknown;
  removeListener(event: string, listener: (...args: any[]) => void): unknown;
}
export interface FeatureDebugger extends FeatureEventSource {
  sendCommand(method: string, params?: Record<string, unknown>, sessionId?: string): Promise<any>;
}
export interface FeatureBaseline {
  viewport?: { width: number; height: number; device_scale_factor: number; mobile: boolean };
  color_scheme?: "light" | "dark" | "no-preference";
  touch?: boolean;
  user_agent?: string;
}
export interface FeatureContext {
  targetId: string;
  /** Omit for the admitted Electron main target. Never accept this from the model. */
  sessionId?: string;
  debugger: FeatureDebugger;
  isCurrent: () => boolean;
  contents?: FeatureEventSource;
  /** Pass the runtime's owned pre-existing overrides if reset must restore them.
   *  ``user_agent`` is no longer restored on reset: reset clears the override so the
   *  native identity, including navigator.userAgentData, comes back intact. */
  baseline?: FeatureBaseline;
  /** process.versions.chrome; names the Android user agent a caller can opt into. */
  chromeVersion?: string | undefined;
}
export const FEATURE_LIMITS = Object.freeze({ entries: 500, consoleBytes: 2 * 1024 * 1024,
  networkBytes: 4 * 1024 * 1024, messageChars: 65536, pageBytes: 256 * 1024,
  bodyBytes: 1024 * 1024, commandMs: 5000, totalNetworkBytes: 8 * 1024 * 1024 });
const METHODS = new Set(["Runtime.consoleAPICalled", "Runtime.exceptionThrown", "Network.requestWillBeSent",
  "Network.responseReceived", "Network.loadingFinished", "Network.loadingFailed"]);
const SECRET_HEADER = /^(authorization|proxy-authorization|cookie|cookie2|set-cookie|set-cookie2|x-api-key)$/i;
/** This module's own fixed probe: what the page itself reports after an emulation override. */
const EMULATION_PROBE = "(function(){"
  + "var media=function(query){try{return typeof matchMedia==='function'?matchMedia(query).matches:null;}catch(e){return null;}};"
  + "var num=function(value){return typeof value==='number'&&isFinite(value)?value:null;};"
  + "return{device_pixel_ratio:num(window.devicePixelRatio),screen_width:num(window.screen&&window.screen.width),"
  + "user_agent:typeof navigator.userAgent==='string'?navigator.userAgent:null,max_touch_points:num(navigator.maxTouchPoints),"
  + "inner_width:num(window.innerWidth),pointer_coarse:media('(pointer: coarse)')};})()";
const OBSERVED_FACTS = [...EMULATION_VERIFIED_FACTS, ...EMULATION_OBSERVED_ONLY_FACTS];
/** Device pixel ratio is fractional (2.625), so numbers compare within a tolerance. */
const factMatches = (want: unknown, got: unknown): boolean =>
  typeof want === "number" ? typeof got === "number" && Math.abs(got - want) <= 0.01 : got === want;
const sizeOf = (value: any): number => Buffer.byteLength(JSON.stringify(value), "utf8");
const clip = (value: unknown, n = 4096): string => String(value ?? "").slice(0, n);
const error = (code: string, message: string, extra: Record<string, unknown> = {}): FeatureResult =>
  ({ success: false, error_code: code, error: message, ...extra });
function headers(value: any): { values: Record<string, string>; truncated: boolean } {
  const values: Record<string, string> = Object.create(null);
  let count = 0, bytes = 0, truncated = false;
  for (const [key, val] of Object.entries(value && typeof value === "object" ? value : {})) {
    const text = SECRET_HEADER.test(key) ? "[REDACTED]" : clip(val, 2048);
    bytes += key.length + text.length;
    if (++count > 64 || bytes > 8192) { truncated = true; break; }
    values[clip(key, 256)] = text;
    truncated ||= String(val ?? "").length > 2048 && !SECRET_HEADER.test(key);
  }
  return { values, truncated };
}
function integer(value: unknown, min: number, max: number): boolean {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= min && value <= max;
}
/** Shared console/network list filter; keep identical to Python browser_use_features._row_matches. */
function rowMatches(row: any, c: any): boolean {
  const isConsole = "message" in row;
  if (c.errors_only) {
    if (isConsole ? row.kind !== "page_error" && row.level !== "error" && row.level !== "assert"
      : row.state !== "failed" && !(Number.isSafeInteger(row.status) && row.status >= 400)) return false;
  }
  if (c.contains) {
    const needle = String(c.contains).toLowerCase();
    const haystacks = isConsole ? [row.message, row.source] : [row.url];
    if (!haystacks.some(text => typeof text === "string" && text.toLowerCase().includes(needle))) return false;
  }
  return true;
}
function validate(input: unknown): FeatureResult | null {
  if (!input || typeof input !== "object" || Array.isArray(input)) return error("browser_feature_invalid", "Command must be an object");
  const c: any = input;
  const fields: Record<string, string[]> = { console: ["command", "operation", "cursor", "limit", "contains", "errors_only"],
    network: ["command", "kind", "cursor", "limit", "request_id", "offset", "max_chars", "contains", "errors_only"],
    emulate: ["command", "color_scheme", "width", "height", "device_scale_factor", "mobile", "touch", "user_agent", "reset"] };
  const allowed = typeof c.command === "string" ? fields[c.command] : undefined;
  if (!Array.isArray(allowed) || Object.keys(c).some(k => !allowed.includes(k))) return error("browser_feature_invalid", "Unknown command or field");
  if (c.command !== "emulate") {
    if (c.cursor !== undefined && !integer(c.cursor, 0, Number.MAX_SAFE_INTEGER)) return error("browser_feature_invalid", "cursor must be a nonnegative integer");
    if (c.command === "console" && c.operation !== undefined && !["start", "list", "clear", "status"].includes(c.operation)) return error("browser_feature_invalid", "Invalid console operation");
    if (c.contains !== undefined || c.errors_only !== undefined) {
      if ((c.command === "console" ? (c.operation ?? "list") : (c.kind ?? "list")) !== "list") return error("browser_feature_invalid", "contains/errors_only apply only to list");
      if (c.contains !== undefined && (typeof c.contains !== "string" || c.contains.length < 1 || c.contains.length > 200 || !c.contains.trim())) return error("browser_feature_invalid", "contains must be a non-blank string of at most 200 characters");
      if (c.errors_only !== undefined && typeof c.errors_only !== "boolean") return error("browser_feature_invalid", "errors_only must be boolean");
    }
    if (c.command === "network" && c.kind !== undefined && !["list", "response_body"].includes(c.kind)) return error("browser_feature_invalid", "Invalid network kind");
    if (c.limit !== undefined && !integer(c.limit, 1, 100)) return error("browser_feature_invalid", "limit must be 1..100");
    if (c.request_id !== undefined && (typeof c.request_id !== "string" || !c.request_id || c.request_id.length > 160)) return error("browser_feature_invalid", "Invalid request_id");
    if (c.command === "network") {
      if (c.kind === "response_body" && !c.request_id) return error("browser_feature_invalid", "response_body requires request_id");
      if (c.kind !== "response_body" && ["request_id", "offset", "max_chars"].some(k => c[k] !== undefined)) return error("browser_feature_invalid", "Body fields require kind=response_body");
      if (c.offset !== undefined && !integer(c.offset, 0, FEATURE_LIMITS.bodyBytes * 2)) return error("browser_feature_invalid", "Invalid body offset");
      if (c.max_chars !== undefined && !integer(c.max_chars, 1, 65536)) return error("browser_feature_invalid", "max_chars must be 1..65536");
      if (c.request_id && (c.cursor !== undefined || c.limit !== undefined)) return error("browser_feature_invalid", "Body retrieval cannot be combined with list pagination");
    }
  } else {
    if (c.color_scheme !== undefined && !["light", "dark", "no-preference"].includes(c.color_scheme)) return error("browser_feature_invalid", "Invalid color_scheme");
    for (const k of ["mobile", "touch", "reset"]) if (c[k] !== undefined && typeof c[k] !== "boolean") return error("browser_feature_invalid", `${k} must be boolean`);
    if ((c.width === undefined) !== (c.height === undefined)) return error("browser_feature_invalid", "width and height are required together");
    if (c.width !== undefined && (!integer(c.width, 1, 8192) || !integer(c.height, 1, 8192))) return error("browser_feature_invalid", "Viewport dimensions must be 1..8192");
    if (c.device_scale_factor !== undefined && (typeof c.device_scale_factor !== "number" || !Number.isFinite(c.device_scale_factor) || c.device_scale_factor < 0.5 || c.device_scale_factor > 3)) return error("browser_feature_invalid", "device_scale_factor must be 0.5..3");
    if (c.user_agent !== undefined && c.user_agent !== null && (typeof c.user_agent !== "string" || c.user_agent.length > 2048 || /[\r\n\0]/.test(c.user_agent))) return error("browser_feature_invalid", "Invalid user_agent");
    if (c.reset && Object.keys(c).length !== 2) return error("browser_feature_invalid", "reset cannot be combined with overrides");
    if (!c.reset && !Object.keys(c).some(k => !["command", "reset"].includes(k))) return error("browser_feature_invalid", "Provide an override or reset=true");
  }
  return null;
}

export function createAutomationFeatures(context: FeatureContext) {
  if (!context.targetId || typeof context.isCurrent !== "function") throw new Error("An admitted exact target is required");
  const observationId = randomUUID();
  let observingSince: string | null = null;
  const baseline: FeatureBaseline = JSON.parse(JSON.stringify(context.baseline || {}));
  const androidUserAgent = androidMobileUserAgent(context.chromeVersion);
  let metrics = baseline.viewport ? { ...baseline.viewport } : undefined;
  const consoleRows: any[] = [];
  const requests = new Map<string, any>(), nativeIds = new Map<string, string>();
  let sequence = 0, consoleBytes = 0, consoleDropped = 0, networkDropped = 0;
  let disposed = false, started = false, busy = false, poisoned = false;
  let startup: Promise<FeatureResult> | null = null;
  const current = () => !disposed && !poisoned && context.isCurrent();
  const metadata = () => ({ target_id: context.targetId, observation_id: observationId,
    observing_since: observingSince, historical_complete: false, history_note: "Only events delivered since observation attached; pre-attachment history is unavailable", scope: "exact_target" });
  function dispose() {
    if (disposed) return;
    disposed = true;
    context.debugger.removeListener("message", onMessage);
    context.debugger.removeListener("detach", dispose);
    context.contents?.removeListener("destroyed", dispose);
    consoleRows.length = 0; requests.clear(); nativeIds.clear(); consoleBytes = 0;
    // Do not detach or disable domains shared with screenshots, dialogs or uploads.
  }
  async function send(method: string, params: Record<string, unknown> = {}): Promise<any> {
    if (!current()) throw new Error("Exact target is no longer current");
    let timer: ReturnType<typeof setTimeout> | undefined;
    try {
      const result = await Promise.race([context.debugger.sendCommand(method, params, context.sessionId),
        new Promise<never>((_, reject) => { timer = setTimeout(() => { poisoned = true; dispose(); reject(new Error("CDP deadline expired; native completion is unknown")); }, FEATURE_LIMITS.commandMs); })]);
      if (!current()) throw new Error("Exact target changed during native command");
      return result;
    } finally { if (timer) clearTimeout(timer); }
  }
  function trimNetwork() {
    let bytes = [...requests.values()].reduce((total, row) => total + sizeOf(row), 0);
    while (requests.size > FEATURE_LIMITS.entries || bytes > FEATURE_LIMITS.networkBytes) {
      const id = requests.keys().next().value as string | undefined;
      if (!id) break;
      const row = requests.get(id); bytes -= sizeOf(row); requests.delete(id);
      if (nativeIds.get(row.native_id) === id) nativeIds.delete(row.native_id);
      networkDropped++;
    }
  }
  function onMessage(_event: unknown, method: string, p: any = {}, sessionId?: string) {
    if (!current()) { dispose(); return; }
    if (method === "Target.detachedFromTarget" && p.sessionId === context.sessionId && context.sessionId) { dispose(); return; }
    if (method === "Target.targetDestroyed" && p.targetId === context.targetId) { dispose(); return; }
    if ((sessionId || "") !== (context.sessionId || "")) return;
    if (method === "Inspector.detached") { dispose(); return; }
    if (!METHODS.has(method)) return;
    if (method.startsWith("Runtime.")) {
      const args = Array.isArray(p.args) ? p.args.slice(0, 100) : [];
      const raw = method === "Runtime.exceptionThrown" ? String(p.exceptionDetails?.exception?.description || p.exceptionDetails?.text || "JavaScript exception")
        : args.map((a: any) => a.value !== undefined ? typeof a.value === "string" ? a.value : JSON.stringify(a.value) : a.unserializableValue ?? a.description ?? a.type ?? "").join(" ");
      let message = raw.slice(0, FEATURE_LIMITS.messageChars);
      // JSON control-character escaping can expand a string sixfold. Bound the
      // serialized entry as well as characters, without silent summary clipping.
      while (sizeOf(message) > 96 * 1024) message = message.slice(0, Math.floor(message.length * 0.75));
      const row = { seq: ++sequence, kind: method === "Runtime.exceptionThrown" ? "page_error" : "console", level: p.type || "error",
        message, truncated: message.length < raw.length || (p.args?.length || 0) > 100,
        timestamp: p.timestamp ?? Date.now(), source: clip(p.stackTrace?.callFrames?.[0]?.url || p.exceptionDetails?.url),
        line: p.stackTrace?.callFrames?.[0]?.lineNumber ?? p.exceptionDetails?.lineNumber ?? null };
      consoleRows.push(row); consoleBytes += sizeOf(row);
      while (consoleRows.length > FEATURE_LIMITS.entries || consoleBytes > FEATURE_LIMITS.consoleBytes) { consoleBytes -= sizeOf(consoleRows.shift()); consoleDropped++; }
      return;
    }
    const rawId = typeof p.requestId === "string" ? p.requestId : "";
    if (!rawId || rawId.length > 512) return;
    let row = requests.get(nativeIds.get(rawId) || "");
    if (method === "Network.requestWillBeSent") {
      if (row) {
        row.state = "redirected"; row.seq = ++sequence;
        if (p.redirectResponse) { row.status = p.redirectResponse.status; row.response_headers = headers(p.redirectResponse.headers).values; }
      }
      const requestHeaders = headers(p.request?.headers);
      const id = `${observationId}:${++sequence}`;
      row = { request_id: id, native_id: rawId, seq: sequence, url: clip(p.request?.url, 8192), method: clip(p.request?.method, 32),
        resource_type: clip(p.type, 64), state: "pending", request_headers: requestHeaders.values, headers_truncated: requestHeaders.truncated,
        timestamp: p.timestamp ?? null };
      requests.set(id, row); nativeIds.set(rawId, id);
    } else if (row) {
      row.seq = ++sequence;
      if (method === "Network.responseReceived") {
        const responseHeaders = headers(p.response?.headers);
        Object.assign(row, { status: p.response?.status, mime_type: clip(p.response?.mimeType, 256), response_headers: responseHeaders.values,
          headers_truncated: row.headers_truncated || responseHeaders.truncated, from_disk_cache: !!p.response?.fromDiskCache });
      } else if (method === "Network.loadingFinished") { row.state = "finished"; row.encoded_bytes = p.encodedDataLength; }
      else { row.state = "failed"; row.error = clip(p.errorText); }
    }
    trimNetwork();
  }
  async function start(): Promise<FeatureResult> {
    if (!current()) return error("browser_feature_target_stale", "Exact target is no longer current");
    if (started) return { success: true, ...metadata() };
    if (startup) return startup;
    startup = (async () => {
      observingSince = new Date().toISOString();
      context.debugger.on("message", onMessage); context.debugger.on("detach", dispose); context.contents?.on("destroyed", dispose);
      try {
        await send("Runtime.enable");
        await send("Network.enable", { maxTotalBufferSize: FEATURE_LIMITS.totalNetworkBytes, maxResourceBufferSize: FEATURE_LIMITS.bodyBytes, maxPostDataSize: 0 });
        started = true; return { success: true, ...metadata() };
      } catch (cause) { dispose(); return error("browser_feature_unavailable", clip(cause), { ...metadata() }); }
    })();
    return startup;
  }
  function page(rows: any[], c: any, dropped: number): FeatureResult {
    const after = c.cursor || 0;
    // Filter before limit/byte cut so has_more and next_cursor describe matches.
    const candidates = rows.filter(row => row.seq > after && rowMatches(row, c)).sort((a, b) => a.seq - b.seq);
    const items: any[] = []; let bytes = 0;
    for (const row of candidates) {
      const { native_id: _native, ...safe } = row;
      const n = sizeOf(safe);
      if (items.length >= (c.limit || 50) || (items.length > 0 && bytes + n > FEATURE_LIMITS.pageBytes)) break;
      items.push(JSON.parse(JSON.stringify(safe))); bytes += n;
    }
    return { success: true, ...metadata(), items, next_cursor: items.at(-1)?.seq ?? after,
      has_more: items.length < candidates.length, dropped, oldest_cursor: rows.length ? Math.min(...rows.map(r => r.seq)) : null };
  }
  async function body(c: any): Promise<FeatureResult> {
    const row = requests.get(c.request_id);
    if (!row) return error("browser_network_request_unknown", "Unknown, expired or cross-target request_id");
    if (row.state !== "finished") return error("browser_network_body_unavailable", `Response body is ${row.state}`);
    try {
      const result = await send("Network.getResponseBody", { requestId: row.native_id });
      if (requests.get(c.request_id) !== row || nativeIds.get(row.native_id) !== c.request_id) return error("browser_network_request_expired", "Request changed during body retrieval");
      if (typeof result?.body !== "string") return error("browser_network_body_unavailable", "CDP returned an invalid body");
      const value: string = result.body;
      if (value.length > FEATURE_LIMITS.bodyBytes * 2) return error("browser_network_body_too_large", "Response exceeds the 1 MiB body budget");
      if (result?.base64Encoded && !/^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$/.test(value)) return error("browser_network_body_unavailable", "CDP returned invalid base64");
      const bytes = result?.base64Encoded ? Buffer.byteLength(value, "base64") : Buffer.byteLength(value, "utf8");
      if (bytes > FEATURE_LIMITS.bodyBytes || value.length > FEATURE_LIMITS.bodyBytes * 2) return error("browser_network_body_too_large", "Response exceeds the 1 MiB body budget", { byte_length: bytes });
      const chars = Array.from(value), offset = c.offset || 0;
      if (offset > chars.length) return error("browser_feature_invalid", "offset exceeds response length");
      const part = chars.slice(offset, offset + (c.max_chars || 16384));
      return { success: true, ...metadata(), request_id: c.request_id, body: part.join(""), base64_encoded: !!result?.base64Encoded,
        byte_length: bytes, total_chars: chars.length, offset, next_offset: offset + part.length, has_more: offset + part.length < chars.length,
        offset_unit: "unicode_code_points_of_returned_encoding" };
    } catch (cause) { return error(poisoned ? "browser_feature_timeout" : "browser_network_body_unavailable", clip(cause)); }
  }
  async function observeEmulation(): Promise<{ values: Record<string, unknown> | null; reason: string }> {
    try {
      const result = await send("Runtime.evaluate", { expression: EMULATION_PROBE, returnByValue: true, awaitPromise: false, userGesture: false });
      if (result?.exceptionDetails) return { values: null, reason: clip(result.exceptionDetails?.text || "Emulation probe raised", 200) };
      const value = result?.result?.value;
      if (!value || typeof value !== "object") return { values: null, reason: "Emulation probe returned no value" };
      return { values: value as Record<string, unknown>, reason: "" };
    } catch (cause) { return { values: null, reason: clip(cause, 200) }; }
  }
  function observedFacts(values: Record<string, unknown> | null): Record<string, unknown> {
    const report: Record<string, unknown> = {};
    // A fact we could not read is named, never guessed; page-reported strings stay bounded.
    for (const fact of OBSERVED_FACTS) {
      const value = values?.[fact] ?? "unobservable";
      report[fact] = typeof value === "string" ? clip(value) : value;
    }
    return report;
  }
  async function emulate(c: any): Promise<FeatureResult> {
    // D7: this is the owner's own visible tab, so mobile:true applies the phone
    // metrics only. The user agent and touch emulation change only when the
    // caller names them, and every change is reported in side_effects.
    const mobileMetrics = c.mobile === true && !c.reset;
    const next = c.reset ? baseline.viewport : c.width !== undefined ? { width: c.width, height: c.height,
      device_scale_factor: c.device_scale_factor ?? metrics?.device_scale_factor ?? (mobileMetrics ? MOBILE_DEFAULT.device_scale_factor : 1), mobile: c.mobile ?? metrics?.mobile ?? false }
      : metrics ? { ...metrics, device_scale_factor: c.device_scale_factor ?? metrics.device_scale_factor, mobile: c.mobile ?? metrics.mobile }
      : mobileMetrics ? { width: MOBILE_DEFAULT.width, height: MOBILE_DEFAULT.height,
        device_scale_factor: c.device_scale_factor ?? MOBILE_DEFAULT.device_scale_factor, mobile: true } : undefined;
    const changeMetrics = c.reset || c.width !== undefined || c.mobile !== undefined || c.device_scale_factor !== undefined;
    if (changeMetrics && !c.reset && !next) return error("browser_feature_invalid", "width and height are required before device_scale_factor or mobile=false");
    if (next && next.width * next.height * next.device_scale_factor ** 2 > 33554432) return error("browser_feature_invalid", "Viewport exceeds 32-megapixel budget");
    const applied: string[] = [], expected: Record<string, unknown> = {};
    const touchPoints = (next ?? metrics)?.mobile ? MOBILE_DEFAULT.max_touch_points : 1;
    let touchEnabled = false, userAgent = "", scheme: string | undefined;
    const sideEffects = () => ({ scope: "owner_visible_tab",
      device_metrics: applied.includes("viewport") ? (metrics ? "overridden" : "cleared") : "unchanged",
      user_agent: applied.includes("user_agent") ? (userAgent ? "overridden" : "cleared") : "unchanged",
      touch_emulation: applied.includes("touch") ? (touchEnabled ? "enabled" : "disabled") : "unchanged",
      color_scheme: applied.includes("color_scheme") ? (scheme || "cleared") : "unchanged",
      ...(applied.includes("user_agent") && userAgent ? { server_user_agent_applies_after_reload: true } : {}) });
    // The owner's own tab never gets an identity it was not asked for, and the
    // result says which half of the identity stayed behind.
    const mobileNotice = mobileMetrics ? { mobile_bundle: "metrics_only",
      ...(c.user_agent === undefined
        ? { ...(androidUserAgent ? { mobile_user_agent_available: androidUserAgent } : {}),
            hint: "A visible tab keeps the owner's user agent and touch settings; pass user_agent/touch to change them." }
        : { hint: "navigator.userAgentData still reports this desktop; only the user agent string changed." }) } : {};
    try {
      if (c.reset || c.color_scheme !== undefined) {
        scheme = c.reset ? baseline.color_scheme : c.color_scheme;
        await send("Emulation.setEmulatedMedia", { features: scheme ? [{ name: "prefers-color-scheme", value: scheme }] : [] }); applied.push("color_scheme");
      }
      if (changeMetrics) {
        if (next) {
          // Chromium applies width/height to the page viewport but leaves window.screen at the
          // host monitor unless the emulated screen is named too (measured 2026-12-18: mobile:false
          // 900x600 gave innerWidth 900 and screen.width 1920, so the verification below failed on
          // a working override). Naming the screen makes the emulated device coherent.
          await send("Emulation.setDeviceMetricsOverride", { width: next.width, height: next.height, deviceScaleFactor: next.device_scale_factor, mobile: next.mobile, screenWidth: next.width, screenHeight: next.height });
          expected["device_pixel_ratio"] = next.device_scale_factor; expected["screen_width"] = next.width;
        } else await send("Emulation.clearDeviceMetricsOverride");
        metrics = next ? { ...next } : undefined; applied.push("viewport");
      }
      if (c.reset || c.touch !== undefined) {
        touchEnabled = c.reset ? !!baseline.touch : c.touch === true;
        await send("Emulation.setTouchEmulationEnabled", { enabled: touchEnabled, maxTouchPoints: touchEnabled ? touchPoints : 1 }); applied.push("touch");
        // Disabling hands the device's own count back; that number is not ours to predict.
        if (touchEnabled) expected["max_touch_points"] = touchPoints;
      }
      if (c.reset || c.user_agent !== undefined) {
        // Reset stops the override rather than re-applying the baseline string. Setting an
        // override to the native value still strips navigator.userAgentData, because UA-CH
        // only travels with an override that also supplies userAgentMetadata - so restoring
        // the string that way leaves the tab in a combination real Chrome never has. An
        // empty string is how CDP clears the override and hands the native identity back.
        userAgent = c.reset || c.user_agent === null ? "" : c.user_agent;
        await send("Emulation.setUserAgentOverride", { userAgent }); applied.push("user_agent");
        // An empty string stops the override; the native string is not ours to predict.
        if (userAgent) expected["user_agent"] = userAgent;
      }
    } catch (cause) { return error(poisoned ? "browser_feature_timeout" : "browser_emulation_failed", clip(cause),
      { ...metadata(), applied, viewport: metrics || null, side_effects: sideEffects(), sideEffectStarted: true, side_effect_started: true,
        dispatch_state: poisoned ? "unknown" : "partially_applied",
        recovery: { safe_retry: true, hint: "Observe exact target before retry; reset restores supplied baseline, otherwise clears overrides" } }); }
    // Verification is a re-read, never the protocol acknowledgement alone. A probe we
    // could not read only fails a call that had something to prove: clearing an
    // override hands the device's own values back, and those are not ours to predict.
    const probe = await observeEmulation();
    const observed = observedFacts(probe.values);
    const wanted = Object.keys(expected);
    const unverified = probe.values ? wanted.filter(fact => !factMatches(expected[fact], probe.values![fact])) : wanted;
    if (unverified.length) return error(poisoned ? "browser_feature_timeout" : "browser_emulation_unverified",
      probe.values ? `Emulation was applied but the page does not report ${unverified.join(", ")}` : `Emulation was applied but could not be re-read: ${probe.reason}`,
      { ...metadata(), applied, reset: !!c.reset, viewport: metrics || null, observed, expected, unverified,
        verified: wanted.filter(fact => !unverified.includes(fact)), ...mobileNotice,
        side_effects: sideEffects(), sideEffectStarted: true, side_effect_started: true, dispatch_state: poisoned ? "unknown" : "applied_unverified",
        recovery: { safe_retry: true, hint: "The overrides were sent; re-read the page or repeat the command. A page may need a reload before it reports them." } });
    return { success: true, ...metadata(), applied, reset: !!c.reset,
      verification: probe.values ? "observed" : "unobservable", verified: wanted, unverified: [],
      viewport: metrics || null, observed, side_effects: sideEffects(), ...mobileNotice };
  }
  async function dispatch(command: FeatureCommand): Promise<FeatureResult> {
    const invalid = validate(command); if (invalid) return invalid;
    if (!current()) { dispose(); return error("browser_feature_target_stale", "Exact target is no longer current"); }
    if (busy) return error("browser_feature_busy", "One feature command is already in flight");
    // Reject forged IDs before any native call, including initialization.
    if (command.command === "network" && command.request_id && !requests.has(command.request_id)) return error("browser_network_request_unknown", "Unknown, expired or cross-target request_id");
    busy = true;
    try {
      const ready = await start(); if (!ready.success) return ready;
      if (command.command === "console") {
        const operation = command.operation || "list";
        if (operation === "clear") { consoleRows.length = 0; consoleBytes = 0; consoleDropped = 0; }
        if (operation !== "list") return { success: true, ...metadata(), operation, observing: started, count: consoleRows.length, cursor: sequence, dropped: consoleDropped };
        return page(consoleRows, command, consoleDropped);
      }
      if (command.command === "network") return command.request_id ? await body(command) : page([...requests.values()], command, networkDropped);
      return await emulate(command);
    } finally { busy = false; }
  }
  return { start, dispatch, dispose };
}

export type AutomationFeatures = ReturnType<typeof createAutomationFeatures>;

/** Strict adapter convenience: only the three typed operations are admissible. */
export function dispatchAutomationFeature(features: AutomationFeatures, command: FeatureCommand["command"], params: Record<string, unknown> = {}): Promise<FeatureResult> {
  return features.dispatch({ ...params, command } as FeatureCommand);
}
