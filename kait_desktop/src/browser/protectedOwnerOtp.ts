import { randomUUID } from "node:crypto";
import type { EventEmitter } from "node:events";
import { request } from "node:https";
import type { WebContents } from "electron";

export type OtpVerdict = "verified" | "retry" | "aborted";
export interface ProtectedOtpDocument {
  readonly challengeId: string;
  readonly documentId: string;
  readonly origin: string;
}
export interface ProtectedOtpAdmission {
  readonly challengeId: string;
  /** Synchronous private execution/connection fence. It must revoke via signal too. */
  readonly isExecutionCurrent: () => boolean;
  readonly signal: AbortSignal;
  /** Private first-party grant bound by the verifier to this exact challenge and document. */
  readonly claimGrant: (document: ProtectedOtpDocument, signal: AbortSignal) => Promise<string | null>;
}
export interface ProtectedOtpLease extends ProtectedOtpDocument {
  readonly isCurrent: () => boolean;
  readonly verify: (code: string) => Promise<OtpVerdict>;
  readonly close: () => void;
}

const PATH = "/.well-known/kait-owner-otp/v1/verify";
const VERSION_HEADER = "x-kait-owner-otp";
const LEASE_MS = 180_000;
const ATTEMPT_MS = 10_000;
const MAX_ATTEMPTS = 3;
const UUID = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const GRANT = /^[a-zA-Z0-9_-]{43,256}$/;
const CODE = /^[0-9]{4,12}$/;

function sameHttpsOrigin(raw: string, origin: string) {
  const url = new URL(raw);
  return url.protocol === "https:" && url.origin === origin && !url.username && !url.password;
}

// Deliberately outside Electron's guest/network instrumentation, cookies, service
// workers, renderer IPC, and CDP. The grant is the endpoint's only auth input.
// Native HTTPS does not follow redirects. The verifier returns a versioned,
// bodyless 204 (verified) or 422 Content-Length: 0 (retry); nothing else is read.
function send(
  document: ProtectedOtpDocument, grant: string, code: string,
  signal: AbortSignal, isCurrent: () => boolean,
): Promise<OtpVerdict> {
  return new Promise((resolve) => {
    if (signal.aborted || !isCurrent()) { resolve("aborted"); return; }
    const payload = Buffer.from(JSON.stringify({
      challenge_id: document.challengeId, document_id: document.documentId, grant, code,
    }));
    try {
      const req = request(new URL(PATH, document.origin), {
        method: "POST", agent: false, rejectUnauthorized: true, signal,
        headers: { "content-type": "application/json", "content-length": payload.length, "cache-control": "no-store" },
      }, (res) => {
        let verdict: OtpVerdict = "aborted";
        if (res.headers[VERSION_HEADER] === "1" && res.headers["transfer-encoding"] === undefined) {
          if (res.statusCode === 204 && res.headers["content-length"] === undefined) verdict = "verified";
          if (res.statusCode === 422 && res.headers["content-length"] === "0") verdict = "retry";
        }
        // Do not collect or expose any upstream body or error text.
        resolve(isCurrent() ? verdict : "aborted");
        res.destroy();
      });
      const timeout = setTimeout(() => req.destroy(), ATTEMPT_MS);
      timeout.unref();
      req.once("close", () => { clearTimeout(timeout); payload.fill(0); resolve("aborted"); });
      req.once("error", () => resolve("aborted"));
      if (!isCurrent()) { req.destroy(); return; }
      req.end(payload, () => payload.fill(0));
    } catch {
      payload.fill(0);
      resolve("aborted");
    }
  });
}

export function createProtectedOwnerOtp(allowedOrigin: string | undefined) {
  const active = new Map<WebContents, () => void>();
  let configured: string | null = null;
  try {
    const url = new URL(allowedOrigin ?? "");
    if (url.protocol === "https:" && url.origin === allowedOrigin) configured = url.origin;
  } catch { /* No default and no non-HTTPS origin. */ }

  async function prepare(
    guest: WebContents, isExactTarget: () => boolean, admission: ProtectedOtpAdmission,
  ): Promise<ProtectedOtpLease | null> {
    const origin = configured;
    if (!origin || !UUID.test(admission.challengeId) || admission.signal.aborted || active.has(guest) || active.size >= 32) return null;
    const controller = new AbortController();
    const events = guest as EventEmitter;
    // Invalidate on starts and commits, including same-document changes. Deny on
    // any observed navigation rather than rely on its classification across versions.
    const invalidations = ["did-start-navigation", "did-frame-navigate", "did-navigate-in-page", "render-process-gone", "destroyed"] as const;
    let frame: WebContents["mainFrame"];
    try {
      if (guest.isDestroyed() || guest.getType() !== "webview") return null;
      frame = guest.mainFrame;
    } catch { return null; }
    if (!frame) return null;
    const document: ProtectedOtpDocument = Object.freeze({ challengeId: admission.challengeId, documentId: randomUUID(), origin });
    let expiry: ReturnType<typeof setTimeout> | undefined;
    let grant: string | null = null;
    function close() {
      if (controller.signal.aborted) return;
      controller.abort();
      grant = null;
      if (expiry) clearTimeout(expiry);
      active.delete(guest);
      admission.signal.removeEventListener("abort", close);
      for (const event of invalidations) events.removeListener(event, close);
    }
    function isCurrent() {
      try {
        return !controller.signal.aborted && !admission.signal.aborted && !guest.isDestroyed()
          && admission.isExecutionCurrent() === true && isExactTarget() === true
          && !guest.isLoadingMainFrame() && guest.mainFrame === frame && !frame.detached
          && sameHttpsOrigin(frame.url, document.origin) && sameHttpsOrigin(guest.getURL(), document.origin);
      } catch { return false; }
    }
    if (!isCurrent()) return null;
    active.set(guest, close);
    for (const event of invalidations) events.on(event, close);
    admission.signal.addEventListener("abort", close, { once: true });
    expiry = setTimeout(close, LEASE_MS);
    expiry.unref();
    try {
      // A stalled grant producer must not make prepare wait past revocation.
      const ended = new Promise<null>((resolve) => controller.signal.addEventListener("abort", () => resolve(null), { once: true }));
      const claimed = await Promise.race([admission.claimGrant(document, controller.signal), ended]);
      if (typeof claimed !== "string" || !GRANT.test(claimed) || !isCurrent()) { close(); return null; }
      grant = claimed;
    } catch { close(); return null; }

    let inflight = false;
    let attempts = 0;
    return Object.freeze({ ...document, close, isCurrent, async verify(code: string): Promise<OtpVerdict> {
      if (inflight) return "aborted";
      if (!grant || !isCurrent()) { close(); return "aborted"; }
      if (typeof code !== "string" || !CODE.test(code)) return "retry";
      inflight = true;
      attempts++;
      try {
        const verdict = await send(document, grant, code, controller.signal, isCurrent);
        if (!isCurrent()) { close(); return "aborted"; }
        if (verdict === "retry" && attempts < MAX_ATTEMPTS) return "retry";
        close();
        return verdict === "retry" ? "aborted" : verdict;
      } catch { close(); return "aborted"; }
      finally { inflight = false; }
    } });
  }

  return { prepare, revoke(guest: WebContents) { active.get(guest)?.(); }, dispose() { for (const close of active.values()) close(); } };
}
