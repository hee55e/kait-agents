// Windows launcher (WPF) first-run boundary.
//
// The launcher uses the same Desktop executable for every surface. The only
// thing the launcher may add is one fixed switch naming the front surface it
// wants; the default (no switch) keeps the historical behavior of opening
// Studio, which owns onboarding. Nothing here resolves a program, URL or path:
// the result is a closed enum, so an unexpected argv value can never become an
// execution target.

export const FRONT_INTENT_ARG_PREFIX = "--kait-front=";
export const FRONT_INTENT_MINI = "mini";
export const OPEN_MAIN_ARG = "--open-main";

export type FrontIntent = typeof FRONT_INTENT_MINI;
export type StartupWindowTarget = "installed-app" | "main" | "mini" | "none";
export type SecondInstanceTarget = "main" | "mini";

// Presentation feedback only, not a credential, an executable path or an
// engine-control channel. Only a pending request from WPF may be completed.
export function launchTicket(value: unknown): string | null {
  return typeof value === "string" && value.length === 32 && /^[a-f0-9]+$/.test(value) ? value : null;
}

export function reportPresentation(home: string, id: unknown, shown: boolean): void {
  const ticket = launchTicket(id);
  if (!ticket) return;
  const base = require("node:path").join(home, `launch-${ticket}`);
  try {
    require("node:fs").renameSync(`${base}.pending`, base + (shown ? ".shown" : ".failed"));
  } catch (error) {
    // The launcher can close independently while Desktop is starting.
    if ((error as NodeJS.ErrnoException).code !== "ENOENT") console.warn("[KAIT] Could not acknowledge window presentation");
  }
}

// Read only a boolean from our own shell, never account values or page text.
// Electron can complete the document while React still has only its loading
// fallback (including a title bar). A control inside that fallback is not ready.
const SURFACE_READY = `(() => {
  const root = document.getElementById('root');
  if (!root || root.querySelector('.studio-loading-screen')) return false;
  const controls = root.querySelectorAll('button,input,textarea,[role="button"],[contenteditable="true"]');
  return Array.from(controls).some(el => !el.closest('.top-chrome-shell,[hidden],[inert]') &&
    el.getClientRects().length > 0 && getComputedStyle(el).visibility === 'visible');
})()`;
// loadURL can resolve before Electron clears isLoadingMainFrame(). Observe that
// same window until its document settles; a splash or another surface is not it.
export function waitForPresentation(
  win: Electron.BrowserWindow, engineOrigin: string, target: SecondInstanceTarget, timeoutMs = 15_000,
): Promise<boolean> {
  if (win.isDestroyed()) return Promise.resolve(false);
  const contents = win.webContents;
  if (contents.isDestroyed()) return Promise.resolve(false);
  // A newly created second window can be occluded while the first is active.
  // Let the shell finish its first render without changing the resident policy.
  const throttled = contents.getBackgroundThrottling();
  if (throttled) contents.setBackgroundThrottling(false);
  return new Promise<boolean>((resolve) => {
    let finished = false;
    let inspecting = false;
    let retry: ReturnType<typeof setTimeout> | undefined;
    function finish(shown: boolean) {
      if (finished) return;
      finished = true;
      clearTimeout(deadline);
      clearTimeout(retry);
      win.off("closed", fail);
      win.off("hide", fail);
      win.off("minimize", fail);
      contents.off("destroyed", fail);
      contents.off("render-process-gone", fail);
      contents.off("did-fail-load", onFailure);
      contents.off("did-stop-loading", check);
      if (throttled && !contents.isDestroyed()) contents.setBackgroundThrottling(true);
      resolve(shown);
    }
    function fail() { finish(false); }
    function onFailure(_event: unknown, _code: number, _reason: string, _url: string, mainFrame: boolean) {
      if (mainFrame) fail();
    }
    function visible() {
      return !win.isDestroyed() && !contents.isDestroyed() && !contents.isCrashed() && win.isVisible() && !win.isMinimized();
    }
    function check() {
      if (finished || inspecting) return;
      clearTimeout(retry);
      if (!visible()) return fail();
      if (contents.isLoadingMainFrame()) return;
      let url: URL;
      try { url = new URL(contents.getURL()); } catch { return fail(); }
      if (url.origin !== engineOrigin || url.username || url.password) return fail();
      if (url.pathname === "/loading" && target === "main") return; // awaiting the splash redirect
      const mode = url.searchParams.getAll("mode");
      const app = url.searchParams.getAll("app");
      const matches = url.pathname === "/" && app.length === 1 && app[0] === "desktop" &&
        (target === "mini" ? mode.length === 1 && mode[0] === "mini" : mode.length === 0);
      if (!matches) return fail();
      inspecting = true;
      void contents.executeJavaScriptInIsolatedWorld(1004, [{ code: SURFACE_READY }]).then((ready) => {
        inspecting = false;
        if (finished) return;
        if (!visible()) return fail();
        if (ready === true && !contents.isLoadingMainFrame() && contents.getURL() === url.href) return finish(true);
        retry = setTimeout(check, 150);
      }, fail);
    }
    const deadline = setTimeout(fail, timeoutMs);
    win.on("closed", fail);
    win.on("hide", fail);
    win.on("minimize", fail);
    contents.on("destroyed", fail);
    contents.on("render-process-gone", fail);
    contents.on("did-fail-load", onFailure);
    contents.on("did-stop-loading", check);
    check(); // warm launches may already be settled
  });
}
function argvList(argv: unknown): string[] {
  if (!Array.isArray(argv)) return [];
  return argv.filter((entry): entry is string => typeof entry === "string");
}

/**
 * Cold-start switch. Unknown values and conflicting repeats resolve to null, so
 * the caller falls back to the default Studio launch instead of guessing a
 * surface from a malformed command line.
 */
export function parseFrontIntentArgv(argv: unknown): FrontIntent | null {
  const seen = new Set<string>();
  for (const entry of argvList(argv)) {
    if (!entry.startsWith(FRONT_INTENT_ARG_PREFIX)) continue;
    seen.add(entry.slice(FRONT_INTENT_ARG_PREFIX.length).trim());
  }
  // Zero switches, or two different values: no trustworthy intent.
  if (seen.size !== 1) return null;
  return seen.has(FRONT_INTENT_MINI) ? FRONT_INTENT_MINI : null;
}

/**
 * Second launch while the tray app is already running. The structured payload is
 * authoritative; argv is only a fallback for foreign/older generations, matching
 * the installed-app boundary. A payload that names a different surface is
 * respected rather than overridden by argv.
 */
export function secondInstanceFrontIntent(additionalData: unknown, argv: unknown): FrontIntent | null {
  const data = additionalData as { front?: { version?: unknown; target?: unknown } } | null;
  if (data?.front?.version === 1 && typeof data.front.target === "string") {
    return data.front.target.trim() === FRONT_INTENT_MINI ? FRONT_INTENT_MINI : null;
  }
  return parseFrontIntentArgv(argv);
}

export function hasOpenMainArg(argv: unknown): boolean {
  return argvList(argv).includes(OPEN_MAIN_ARG);
}

/**
 * Cold start. Installed-app shortcuts and the explicit --open-main switch keep
 * their existing precedence over everything else. Mini is chosen only when the
 * launcher asked for it by name; otherwise the previous condition
 * (`!isDev || accepted files`) decides, unchanged.
 *
 * Only Studio consumes the Open With queue. Never leave accepted files waiting
 * behind a Mini-only startup.
 */
export function resolveStartupWindowTarget(input: {
  argv: unknown;
  installedApp: string | null;
  acceptedFileCount: number;
  isDev: boolean;
}): StartupWindowTarget {
  if (input.installedApp) return "installed-app";
  if (input.acceptedFileCount > 0 || hasOpenMainArg(input.argv)) return "main";
  if (parseFrontIntentArgv(input.argv) === FRONT_INTENT_MINI) return "mini";
  return input.isDev ? "none" : "main";
}

/**
 * Warm launch. --open-main still wins over a mini request, and an installed-app
 * shortcut stays the most specific intent.
 */
export function resolveSecondInstanceTarget(input: {
  argv: unknown;
  additionalData: unknown;
  acceptedFileCount?: number;
}): SecondInstanceTarget {
  if ((input.acceptedFileCount ?? 0) > 0 || hasOpenMainArg(input.argv)) return "main";
  if (secondInstanceFrontIntent(input.additionalData, input.argv) === FRONT_INTENT_MINI) return "mini";
  return "main";
}
