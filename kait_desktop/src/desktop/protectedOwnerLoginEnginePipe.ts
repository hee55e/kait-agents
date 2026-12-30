import { randomUUID } from "node:crypto";
import type { ChildProcess } from "node:child_process";
import type { createProtectedOwnerLoginRuntime, OwnedLoginAdmission } from "./protectedOwnerLoginRuntime";

const protocol = "kait-owner-login/1";
const maxFrame = 4096;
const admissionKeys = "browserSessionId,conversationSessionId,executionId,origin,ownerId,requestId,targetGeneration,targetId,viewportId";
const keys = (value: unknown) => value && typeof value === "object" ? Object.keys(value).sort().join(",") : "";

/** stdio belongs exclusively to one regular Desktop-owned Engine child. No public
 * listener or fallback. Engine must reserve stdin/stdout for this protocol and
 * admit only from the authority in its actual issuer/route-serving process.
 */
export function attachProtectedOwnerLoginEnginePipe(
  child: ChildProcess,
  runtime: ReturnType<typeof createProtectedOwnerLoginRuntime>,
) {
  const stdin = child.stdin;
  const stdout = child.stdout;
  const launchId = randomUUID();
  const seen = new Set<string>();
  let ready = false;
  let closed = false;
  let line = Buffer.alloc(0);
  function close() {
    if (closed) return;
    closed = true;
    clearTimeout(timer);
    child.removeListener("exit", close);
    stdout?.removeListener("data", onData);
    stdin?.destroy();
    stdout?.destroy();
    runtime.dispose();
  }
  function write(body: object) {
    if (closed || !stdin) return;
    // Disable on backpressure rather than queue capability-bearing responses.
    if (!stdin.write(JSON.stringify({ protocol, launchId, ...body }) + "\n")) close();
  }
  function onFrame(raw: Buffer) {
    const frame: unknown = JSON.parse(raw.toString("utf8"));
    if (!frame || typeof frame !== "object") return close();
    const message = frame as Record<string, unknown>;
    if (message["protocol"] !== protocol || message["launchId"] !== launchId) return close();
    if (!ready) {
      if (keys(frame) !== "launchId,op,protocol" || message["op"] !== "ready") return close();
      ready = true;
      clearTimeout(timer);
      return;
    }
    if (message["op"] === "revoke" && keys(frame) === "launchId,op,protocol,requestId"
        && typeof message["requestId"] === "string") {
      runtime.revoke(message["requestId"]);
      return;
    }
    if (message["op"] !== "enroll" || keys(frame) !== "admission,launchId,op,protocol"
        || keys(message["admission"]) !== admissionKeys) return close();
    const admission = message["admission"] as OwnedLoginAdmission;
    const { requestId } = admission;
    if (typeof requestId !== "string" || requestId.length !== 36) return close();
    if (seen.has(requestId) || seen.size >= 4096) {
      write({ op: "enrolled", requestId, channel: null });
      return;
    }
    seen.add(requestId);
    void runtime.enroll(admission).then(channel => write({ op: "enrolled", requestId, channel }),
      () => write({ op: "enrolled", requestId, channel: null }));
  }
  function onData(chunk: Buffer) {
    try {
      for (let start = 0; !closed && start < chunk.length;) {
        const newline = chunk.indexOf(10, start);
        const end = newline < 0 ? chunk.length : newline;
        if (line.length + end - start > maxFrame) return close();
        line = Buffer.concat([line, chunk.subarray(start, end)]);
        if (newline < 0) return;
        onFrame(line);
        line = Buffer.alloc(0);
        start = end + 1;
      }
    } catch { close(); }
  }
  const timer = setTimeout(close, 30_000);
  timer.unref();
  child.once("exit", close);
  child.once("error", close);
  stdin?.once("error", close);
  stdin?.once("close", close);
  stdout?.once("error", close);
  stdout?.once("end", close);
  stdout?.once("close", close);
  stdout?.on("data", onData);
  if (!stdin || !stdout) close();
  else write({ op: "hello" });
  return close;
}
