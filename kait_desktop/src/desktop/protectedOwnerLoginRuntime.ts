import { randomUUID } from "node:crypto";
import type { EventEmitter } from "node:events";
import type { WebContents } from "electron";
import { openProtectedOwnerLoginChannel } from "../browser/protectedOwnerLoginChannel";
import type { EnrolledOwnerLoginSite } from "../browser/protectedOwnerLoginTarget";

export interface OwnedLoginAdmission {
  readonly ownerId: string;
  readonly conversationSessionId: string;
  readonly executionId: string;
  readonly requestId: string;
  readonly origin: string;
  readonly browserSessionId: string;
  readonly viewportId: string;
  readonly targetId: string;
  readonly targetGeneration: number;
}

interface Surface {
  readonly guest: WebContents;
  readonly isExactTarget: () => boolean;
  readonly targetId: string;
  readonly targetGeneration: number;
}

const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const id = (value: unknown) => typeof value === "string" && uuid.test(value) && value !== "00000000-0000-0000-0000-000000000000";
const bounded = (value: unknown) => typeof value === "string" && value.length > 0 && value.length <= 256 && value.trim() === value;

/** One admission at a time per owned Engine generation. Privileged composition only.
 * The transport gives us the authenticated Engine request, never submit data.
 */
export function createProtectedOwnerLoginRuntime(options: Readonly<{
  engineSignal: AbortSignal;
  sites: readonly EnrolledOwnerLoginSite[];
  trustedHost: () => WebContents | null;
  pinSurface: (target: Pick<OwnedLoginAdmission, "viewportId" | "targetId" | "targetGeneration"> &
    { hostContentsId: number }) => Surface | null;
}>) {
  const { engineSignal, trustedHost, pinSurface } = options;
  // Snapshot reviewed adapters at generation start; no dynamic enrollment API.
  const sites = new Map<string, EnrolledOwnerLoginSite>();
  for (const site of options.sites) {
    const url = new URL(site.loginUrl);
    if (url.protocol !== "https:" || url.href !== site.loginUrl || url.username || url.password || url.hash
        || sites.has(url.origin)) throw Error("Invalid or duplicate Owner login enrollment");
    sites.set(url.origin, Object.freeze({ ...site }));
  }
  let active: { requestId: string; close: () => void } | undefined;
  let disposed = false;
  return {
    async enroll(value: OwnedLoginAdmission) {
      const input = Object.freeze({ ...value });
      if (disposed || engineSignal.aborted || active || !id(input.ownerId) || !id(input.conversationSessionId)
          || !id(input.executionId) || !id(input.requestId) || !bounded(input.viewportId)
          || !bounded(input.browserSessionId) || !bounded(input.targetId)
          || !Number.isSafeInteger(input.targetGeneration) || input.targetGeneration < 1) return null;
      const site = sites.get(input.origin);
      const host = site && trustedHost();
      if (!site || !host || host.isDestroyed() || host.isLoadingMainFrame()) return null;
      const hostFrame = host.mainFrame;
      const surface = pinSurface({ viewportId: input.viewportId, hostContentsId: host.id,
        targetId: input.targetId, targetGeneration: input.targetGeneration });
      if (!surface || surface.targetId !== input.targetId || surface.targetGeneration !== input.targetGeneration
          || surface.guest.hostWebContents !== host) return null;
      const controller = new AbortController();
      const events = ["did-start-navigation", "did-navigate-in-page", "render-process-gone", "destroyed"] as const;
      const admission = { requestId: input.requestId, close };
      const lifecycle: readonly EventEmitter[] = [host, surface.guest];
      function close() {
        if (controller.signal.aborted) return;
        for (const contents of lifecycle) {
          for (const event of events) contents.removeListener(event, close);
        }
        clearTimeout(timer);
        engineSignal.removeEventListener("abort", close);
        if (active === admission) active = undefined;
        controller.abort();
      }
      active = admission;
      const timer = setTimeout(close, 95_000);
      timer.unref();
      for (const contents of lifecycle) {
        for (const event of events) contents.on(event, close);
      }
      engineSignal.addEventListener("abort", close, { once: true });
      const documentId = randomUUID();
      try {
        const channel = await openProtectedOwnerLoginChannel({
          admission: { ownerId: input.ownerId, conversationSessionId: input.conversationSessionId,
            executionId: input.executionId, browserSessionId: input.browserSessionId,
            targetId: input.targetId, targetGeneration: input.targetGeneration, documentId },
          requestId: input.requestId, site, signal: controller.signal,
          resolveExactSurface: () => ({ ...surface, browserSessionId: input.browserSessionId,
            isExactTarget: () => !engineSignal.aborted && trustedHost() === host && !host.isDestroyed()
              && !host.isLoadingMainFrame() && host.mainFrame === hostFrame && !hostFrame.detached
              && surface.isExactTarget() }),
        });
        if (controller.signal.aborted) return null;
        return channel.bootstrap;
      } catch { close(); return null; }
    },
    revoke(requestId: string) { if (active?.requestId === requestId) active.close(); },
    dispose() { disposed = true; active?.close(); },
  };
}
