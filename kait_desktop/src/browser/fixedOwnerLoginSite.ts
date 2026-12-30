import type { WebContents } from "electron";
import type { EnrolledOwnerLoginSite } from "./protectedOwnerLoginTarget";

/** Fixed first-party contract. Compose only from reviewed main-source constants,
 * never from a page, renderer, setting, or Engine request. The site must implement
 * `/protected-sign-in` (POST JSON, 204 only after setting the browser session) and
 * `/authenticated` (GET 401 before login, 204 only for that authenticated session).
 * Neither route may redirect. The adapter has no page-script or renderer bridge.
 */
export function fixedOwnerLoginSite(loginUrl: string): EnrolledOwnerLoginSite {
  const login = new URL(loginUrl);
  if (login.protocol !== "https:" || login.href !== loginUrl || login.hash || login.search
      || login.username || login.password || login.pathname !== "/login") throw Error("Invalid enrolled login URL");
  const submitUrl = new URL("/protected-sign-in", login).href;
  const stateUrl = new URL("/authenticated", login).href;
  return Object.freeze<EnrolledOwnerLoginSite>({
    loginUrl,
    async submit(frame, credentials, fence, guest: WebContents) {
      const targetSession = guest.session;
      const current = () => fence.isCurrent() && !fence.signal.aborted && guest.mainFrame === frame
        && guest.session === targetSession;
      if (!current()) return "aborted";
      const options = { signal: fence.signal, redirect: "error", credentials: "include", cache: "no-store",
        bypassCustomProtocolHandlers: true } as const;
      // Electron Session.fetch may return an empty Response.url. Enforce the
      // destination at request time with a fixed HTTPS URL and redirect:error.
      const direct = (response: { url: string; redirected: boolean }, url: string) =>
        !response.redirected && (response.url === "" || response.url === url);
      const probe = async () => {
        const response = await targetSession.fetch(stateUrl, options);
        if (response.body) void response.body.cancel().catch(() => {});
        return direct(response, stateUrl) ? response.status : 0;
      };
      if (await probe() !== 401 || !current()) return "aborted";
      const response = await targetSession.fetch(submitUrl, { ...options, method: "POST",
        headers: { "content-type": "application/json" }, body: JSON.stringify(credentials) });
      if (response.body) void response.body.cancel().catch(() => {});
      if (!direct(response, submitUrl) || response.status !== 204 || !current()) return "aborted";
      return await probe() === 204 && current() ? "verified" : "aborted";
    },
  });
}
