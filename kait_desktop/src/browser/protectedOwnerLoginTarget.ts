import type { EventEmitter } from "node:events";
import type { WebContents } from "electron";
import type { OwnerLoginBinding, OwnerLoginTarget } from "./protectedOwnerLogin";

/** Privileged main composition only. Enrollment and code must be independent of the
 * page, renderer, request body and model. No selector/submit-policy override. */
export interface EnrolledOwnerLoginSite {
  readonly loginUrl: string;
  readonly submit: (
    frame: WebContents["mainFrame"],
    credentials: Parameters<OwnerLoginTarget["submit"]>[0],
    fence: Parameters<OwnerLoginTarget["submit"]>[1],
    guest: WebContents,
  ) => ReturnType<OwnerLoginTarget["submit"]>;
}

const claimedGuests = new WeakSet<WebContents>();

export function pinProtectedOwnerLoginTarget(
  guest: WebContents, binding: Pick<OwnerLoginBinding, "origin" | "loginUrl">, site: EnrolledOwnerLoginSite,
  isExactTarget: () => boolean,
): OwnerLoginTarget | null {
  const loginUrl = site.loginUrl;
  if (binding.loginUrl !== loginUrl || claimedGuests.has(guest)) return null;
  let frame: WebContents["mainFrame"];
  try {
    const url = new URL(loginUrl);
    if (url.href !== loginUrl || url.origin !== binding.origin || url.protocol !== "https:"
        || url.hash || url.username || url.password || guest.isDestroyed() || guest.getType() !== "webview") return null;
    frame = guest.mainFrame;
  } catch { return null; }
  const controller = new AbortController();
  const lifecycle: EventEmitter = guest;
  const events = ["did-start-navigation", "did-frame-navigate", "did-navigate-in-page", "render-process-gone", "destroyed"] as const;
  const submit = site.submit;
  function close() {
    if (controller.signal.aborted) return;
    for (const event of events) lifecycle.removeListener(event, close);
    claimedGuests.delete(guest);
    controller.abort();
  }
  function isCurrent() {
    try {
      return !controller.signal.aborted && !guest.isDestroyed() && isExactTarget() === true
        && !guest.isLoadingMainFrame() && guest.mainFrame === frame && !frame.detached
        && frame.url === loginUrl && guest.getURL() === loginUrl;
    } catch { return false; }
  }
  if (!isCurrent()) return null;
  claimedGuests.add(guest);
  for (const event of events) lifecycle.on(event, close);
  return {
    signal: controller.signal, close, isCurrent,
    async submit(credentials, fence) {
      const current = () => isCurrent() && fence.isCurrent();
      if (!current()) return "aborted";
      // The enrolled operation must recheck the fence at its irreversible write.
      // Navigation revokes this same-document contract. Do not infer verification
      // from redirects; a cross-document success proof needs a separately reviewed adapter.
      const result = await submit(frame, credentials, { signal: fence.signal, isCurrent: current }, guest);
      return current() ? result : "aborted";
    },
  };
}
