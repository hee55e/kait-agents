import { createHmac, randomBytes, timingSafeEqual } from "node:crypto";
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import type { WebContents } from "electron";
import { createProtectedOwnerLogin, type OwnerLoginBinding } from "./protectedOwnerLogin";
import { pinProtectedOwnerLoginTarget, type EnrolledOwnerLoginSite } from "./protectedOwnerLoginTarget";

const PATH = "/owner-login/v1";
const MAX_BODY = 16_384;
const UUID = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
type Admission = Pick<OwnerLoginBinding, "ownerId" | "conversationSessionId" | "executionId" |
  "browserSessionId" | "targetId" | "targetGeneration" | "documentId">;

/** Private, one bootstrap / one execution / one admitted login. No renderer or IPC entrypoint. */
export async function openProtectedOwnerLoginChannel(config: Readonly<{
  admission: Readonly<Admission>;
  requestId?: string;
  site: Readonly<EnrolledOwnerLoginSite>;
  signal: AbortSignal;
  resolveExactSurface: () => (Pick<Admission, "browserSessionId" | "targetId" | "targetGeneration"> &
    { guest: WebContents; isExactTarget: () => boolean }) | null;
}>) {
  if (config.signal.aborted) throw Error("Admission closed");
  const { signal, resolveExactSurface } = config;
  const site = Object.freeze({ ...config.site });
  const admission = Object.freeze({ ...config.admission });
  const origin = new URL(site.loginUrl).origin;
  const secret = randomBytes(32);
  const seen = new Set<string>();
  const surface = resolveExactSurface();
  if (!surface || surface.browserSessionId !== admission.browserSessionId || surface.targetId !== admission.targetId
      || surface.targetGeneration !== admission.targetGeneration) throw Error("Missing exact login surface");
  // Pin at bootstrap, not at the first request: even same-URL reloads must not retarget.
  const target = pinProtectedOwnerLoginTarget(surface.guest, { origin, loginUrl: site.loginUrl }, site, surface.isExactTarget);
  if (!target) throw Error("Cannot pin enrolled login document");
  const recipient = createProtectedOwnerLogin(binding =>
    binding.origin === origin && binding.loginUrl === site.loginUrl && target.isCurrent() ? target : null,
  );
  let active: { requestId: string; binding: OwnerLoginBinding } | undefined;
  let used = false;
  let closed = false;
  const mac = (direction: string, nonce: string, bytes: Buffer) => createHmac("sha256", secret)
    .update(`${direction}:${nonce}:`).update(bytes).digest();
  const server = createServer({ headersTimeout: 2000, requestTimeout: 3000, keepAliveTimeout: 500,
    maxHeaderSize: 4096 }, async (req, res) => {
    try {
      const nonce = req.headers["x-kait-nonce"];
      const proof = req.headers["x-kait-mac"];
      const length = Number(req.headers["content-length"]);
      if (closed || signal.aborted || req.method !== "POST" || req.url !== PATH
          || req.headers["content-type"] !== "application/json" || req.headers["content-encoding"]
          || !Number.isSafeInteger(length) || length < 1 || length > MAX_BODY
          || typeof nonce !== "string" || !/^[0-9a-f]{32}$/.test(nonce)
          || typeof proof !== "string" || !/^[0-9a-f]{64}$/.test(proof)) {
        res.writeHead(403, { connection: "close" }).end(); return;
      }
      const chunks: Buffer[] = [];
      let size = 0;
      for await (const chunk of req) {
        size += chunk.length;
        if (size > length) { req.destroy(); return; }
        chunks.push(chunk);
      }
      const bytes = Buffer.concat(chunks, size);
      if (closed || signal.aborted || size !== length || seen.has(nonce) || seen.size >= 64
          || !timingSafeEqual(mac("request", nonce, bytes), Buffer.from(proof, "hex"))) {
        res.writeHead(403, { connection: "close" }).end(); return;
      }
      seen.add(nonce);
      const { op, scope, envelope } = JSON.parse(bytes.toString("utf8"));
      let result: object = { status: "aborted" };
      if (scope && Object.keys(scope).sort().join(",") === "challengeId,conversationSessionId,executionId,origin,ownerId,requestId"
          && typeof scope.challengeId === "string" && UUID.test(scope.challengeId)
          && typeof scope.requestId === "string" && UUID.test(scope.requestId) && scope.origin === origin
          && (config.requestId === undefined || scope.requestId === config.requestId)
          && scope.ownerId === admission.ownerId && scope.conversationSessionId === admission.conversationSessionId
          && scope.executionId === admission.executionId) {
        const binding = active?.binding;
        if (op === "prepare" && !used && envelope === undefined && surface.isExactTarget()) {
          const next = Object.freeze({ ...admission, challengeId: scope.challengeId as string, origin, loginUrl: site.loginUrl });
          active = { requestId: scope.requestId, binding: next };
          used = true;
          const onClose = () => { if (!res.writableFinished) recipient.revoke(next); };
          res.once("close", onClose);
          result = { prepared: await recipient.prepare({ binding: next, signal, isCurrent: () => !closed && !signal.aborted }) };
        } else if (binding && active?.requestId === scope.requestId && binding.challengeId === scope.challengeId) {
          if (op === "key" && envelope === undefined) result = recipient.key(binding) ?? result;
          if (op === "abort" && envelope === undefined) { active = undefined; recipient.revoke(binding); }
          if (op === "submit") {
            res.once("close", () => { if (!res.writableFinished) recipient.revoke(binding); });
            result = { status: await recipient.submit(binding, envelope) };
          }
        }
      }
      if (!closed && !res.destroyed) {
        const data = Buffer.from(JSON.stringify(result));
        res.writeHead(200, { "content-type": "application/json", "cache-control": "no-store",
          "x-kait-mac": mac("response", nonce, data).toString("hex"), connection: "close" }).end(data);
      }
    } catch { res.destroy(); }
  });
  server.maxConnections = 8;
  server.setTimeout(7000, socket => socket.destroy());
  function dispose() {
    if (closed) return;
    closed = true;
    signal.removeEventListener("abort", dispose);
    recipient.dispose();
    target?.close?.();
    server.close();
    server.closeAllConnections();
    secret.fill(0);
  }
  try {
    await new Promise<void>((resolve, reject) => {
      server.once("error", reject);
      server.listen(0, "127.0.0.1", resolve);
    });
    if (signal.aborted) throw Error("Admission closed");
    signal.addEventListener("abort", dispose, { once: true });
    return { bootstrap: { port: (server.address() as AddressInfo).port, capability: secret.toString("hex") }, dispose };
  } catch (error) { dispose(); throw error; }
}
