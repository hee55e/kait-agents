import {
  constants, createDecipheriv, generateKeyPair, privateDecrypt, type KeyObject,
} from "node:crypto";
import { TextDecoder } from "node:util";

export type OwnerLoginVerdict = "verified" | "retry" | "aborted";

/** Minted by the private authenticated broker, never from the card body. */
export interface OwnerLoginBinding {
  readonly challengeId: string;
  readonly origin: string;
  readonly loginUrl: string;
  readonly ownerId: string;
  readonly conversationSessionId: string;
  readonly executionId: string;
  readonly browserSessionId: string;
  readonly targetId: string;
  readonly targetGeneration: number;
  readonly documentId: string;
}

export interface OwnerLoginAdmission {
  readonly binding: OwnerLoginBinding;
  /** Revoked by either the browser owner or execution owner. */
  readonly signal: AbortSignal;
  readonly isCurrent: () => boolean;
}

/** Main-only handle for an independently enrolled site and pinned browser document.
 * The adapter must check current at the write boundary, use no generic IPC/CDP
 * command path, and return verified only on positive target-specific evidence.
 */
export interface OwnerLoginTarget {
  readonly isCurrent: () => boolean;
  readonly signal?: AbortSignal;
  readonly close?: () => void;
  submit(credentials: Readonly<{ identifier: string; password: string }>, fence: {
    readonly signal: AbortSignal;
    readonly isCurrent: () => boolean;
  }): Promise<OwnerLoginVerdict>;
}

const FIELDS = ["challengeId", "origin", "loginUrl", "ownerId", "conversationSessionId", "executionId",
  "browserSessionId", "targetId", "targetGeneration", "documentId"] as const;
const UUID = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const TTL_MS = 90_000;
const MAX_ACTIVE = 16;
const MAX_RECENT = 512;
const MAX_CIPHERTEXT = 8192;
const RSA_BYTES = 256;
const TAG_BYTES = 16;
const decoder = new TextDecoder("utf-8", { fatal: true });

function validBinding(binding: OwnerLoginBinding): boolean {
  try {
    const url = new URL(binding.loginUrl);
    return FIELDS.every(k => k === "targetGeneration" || (typeof binding[k] === "string" && binding[k].length > 0 && binding[k].length <= 2048))
      && UUID.test(binding.challengeId) && Number.isSafeInteger(binding.targetGeneration) && binding.targetGeneration > 0
      && url.protocol === "https:" && url.origin === binding.origin && url.href === binding.loginUrl
      && !url.username && !url.password && !url.hash;
  } catch { return false; }
}

function base64(value: unknown, max: number): Buffer | null {
  if (typeof value !== "string" || value.length === 0 || value.length > Math.ceil(max / 3) * 4) return null;
  const bytes = Buffer.from(value, "base64");
  return bytes.length <= max && bytes.toString("base64") === value ? bytes : null;
}

function decrypt(key: KeyObject, binding: OwnerLoginBinding, envelope: unknown) {
  let aes: Buffer | undefined;
  let head: Buffer | undefined;
  let tail: Buffer | undefined;
  let clear: Buffer | undefined;
  try {
    if (envelope === null || typeof envelope !== "object" || Object.keys(envelope).sort().join(",") !== "ciphertext,iv,wrapped_key") return null;
    const body = envelope as Record<string, unknown>;
    const wrapped = base64(body["wrapped_key"], RSA_BYTES);
    const iv = base64(body["iv"], 12);
    const ciphertext = base64(body["ciphertext"], MAX_CIPHERTEXT);
    if (wrapped?.length !== RSA_BYTES || iv?.length !== 12 || !ciphertext || ciphertext.length <= TAG_BYTES) return null;
    aes = privateDecrypt({ key, padding: constants.RSA_PKCS1_OAEP_PADDING, oaepHash: "sha256" }, wrapped);
    if (aes.length !== 32) return null;
    const decipher = createDecipheriv("aes-256-gcm", aes, iv, { authTagLength: TAG_BYTES });
    decipher.setAAD(Buffer.from(JSON.stringify(["kait-browser-login-v1", binding.challengeId, binding.origin]), "utf8"));
    decipher.setAuthTag(ciphertext.subarray(-TAG_BYTES));
    head = decipher.update(ciphertext.subarray(0, -TAG_BYTES));
    tail = decipher.final();
    clear = Buffer.concat([head, tail]);
    const value = JSON.parse(decoder.decode(clear));
    if (!value || typeof value !== "object" || Object.keys(value).sort().join(",") !== "identifier,password"
        || typeof value.identifier !== "string" || !value.identifier || value.identifier.length > 512
        || typeof value.password !== "string" || !value.password || value.password.length > 1024) return null;
    return { identifier: value.identifier as string, password: value.password as string };
  } catch { return null; }
  finally { aes?.fill(0); head?.fill(0); tail?.fill(0); clear?.fill(0); }
}

interface Pending {
  readonly binding: OwnerLoginBinding;
  readonly close: () => void;
  readonly isCurrent: () => boolean;
  readonly takeKey: () => KeyObject | undefined;
  readonly publicKey: () => string | undefined;
  readonly signal: AbortSignal;
  readonly target: OwnerLoginTarget;
}

/** Private Desktop main recipient. No IPC handler, logging, persistence or fallback. */
export function createProtectedOwnerLogin(resolveTrustedTarget: (binding: OwnerLoginBinding) => OwnerLoginTarget | null) {
  const active = new Map<string, Pending>();
  // The broker must never reissue challenge IDs. Also reject local re-admission
  // throughout the lifetime of the original challenge and in-flight response.
  const recent = new Map<string, number>();
  function find(binding: OwnerLoginBinding) {
    const pending = active.get(binding.challengeId);
    return pending && FIELDS.every(k => pending.binding[k] === binding[k]) ? pending : undefined;
  }
  async function prepare(admission: OwnerLoginAdmission): Promise<boolean> {
    const binding = Object.freeze({ ...admission.binding });
    const now = performance.now();
    for (const [id, end] of recent) if (end <= now) recent.delete(id);
    if (!validBinding(binding) || admission.signal.aborted || active.has(binding.challengeId)
        || recent.has(binding.challengeId) || active.size >= MAX_ACTIVE || recent.size >= MAX_RECENT) return false;
    let target: OwnerLoginTarget | null;
    try { target = resolveTrustedTarget(binding); } catch { return false; }
    if (!target) return false;
    const pinned = target;
    const controller = new AbortController();
    let privateKey: KeyObject | undefined;
    let publicKey: string | undefined;
    let claimed = false;
    let timer: NodeJS.Timeout | undefined;
    const deadline = performance.now() + TTL_MS;
    function close() {
      privateKey = undefined;
      publicKey = undefined;
      if (active.get(binding.challengeId) === pending) active.delete(binding.challengeId);
      if (timer) clearTimeout(timer);
      admission.signal.removeEventListener("abort", close);
      pinned.signal?.removeEventListener("abort", close);
      controller.abort();
      pinned.close?.();
    }
    function isCurrent() {
      try {
        return !controller.signal.aborted && !admission.signal.aborted && !pinned.signal?.aborted && performance.now() < deadline
          && active.get(binding.challengeId) === pending && admission.isCurrent() === true && pinned.isCurrent() === true;
      } catch { return false; }
    }
    const pending: Pending = {
      binding, close, isCurrent, publicKey: () => publicKey, signal: controller.signal, target: pinned,
      takeKey() {
        if (claimed) return undefined;
        claimed = true;
        const key = privateKey;
        privateKey = undefined;
        publicKey = undefined;
        return key;
      },
    };
    recent.set(binding.challengeId, deadline);
    active.set(binding.challengeId, pending);
    admission.signal.addEventListener("abort", close, { once: true });
    pinned.signal?.addEventListener("abort", close, { once: true });
    timer = setTimeout(close, TTL_MS);
    timer.unref();
    if (!isCurrent()) { close(); return false; }
    try {
      const keys = await new Promise<{ secret: KeyObject; spki: string } | null>(resolve => {
        controller.signal.addEventListener("abort", () => resolve(null), { once: true });
        generateKeyPair("rsa", { modulusLength: RSA_BYTES * 8 }, (error, pub, secret) => {
          try { resolve(error ? null : { secret, spki: pub.export({ type: "spki", format: "der" }).toString("base64") }); }
          catch { resolve(null); }
        });
      });
      if (!keys || !isCurrent()) { close(); return false; }
      privateKey = keys.secret;
      publicKey = keys.spki;
      return true;
    } catch { close(); return false; }
  }
  return {
    prepare,
    key(binding: OwnerLoginBinding) {
      const pending = find(binding);
      if (!pending?.isCurrent()) { pending?.close(); return null; }
      const spki = pending.publicKey();
      return spki ? { public_key_spki: spki } : null;
    },
    async submit(binding: OwnerLoginBinding, envelope: unknown): Promise<OwnerLoginVerdict> {
      const pending = find(binding);
      if (!pending?.isCurrent()) { pending?.close(); return "aborted"; }
      const key = pending.takeKey();
      if (!key) return "aborted";
      try {
        const credentials = decrypt(key, pending.binding, envelope);
        if (!credentials || !pending.isCurrent()) return "aborted";
        const verdict = await Promise.race([
          new Promise<"aborted">(resolve => pending.signal.addEventListener("abort", () => resolve("aborted"), { once: true })),
          pending.target.submit(credentials, { signal: pending.signal, isCurrent: pending.isCurrent }),
        ]);
        return pending.isCurrent() && (verdict === "verified" || verdict === "retry") ? verdict : "aborted";
      } catch { return "aborted"; }
      finally { pending.close(); }
    },
    revoke(binding: OwnerLoginBinding) { find(binding)?.close(); },
    dispose() { for (const pending of active.values()) pending.close(); },
  };
}
