/**
 * AI context-menu claims (2026-09-23, Electron 44).
 *
 * AI input that opens a context menu on a browser guest (a right click, Shift+F10) makes Electron
 * emit `context-menu` for that guest once the page's own contextmenu event ran unprevented. The host
 * would then pop KAIT's native menu at the owner's cursor although the owner did nothing.
 *
 * This module owns the claim state. aiControlService registers a claim right before it sends such
 * input and settles it when the input is done; webContentsService asks `claim()` first and does not
 * show a claimed menu. A human's menu is never claimed: a claim matches only its own guest and menu
 * source, is used once per requested menu, and ends one grace period after its input was sent.
 */
const { cdpModifierMask } = require("./frameContexts");

export type AiContextMenuSource = "mouse" | "keyboard";

export type AiContextMenuClaim = {
  guestId: number;
  source: AiContextMenuSource;
  remaining: number;
  expiresAt: number;
  suppressed: number;
};

export type AiContextMenuReport = {
  page_event_count: number;
  page_default_prevented: boolean;
  browser_menu: "suppressed" | "not_requested" | "not_observed";
};

type GuestLike = { id?: unknown; once?: (event: string, listener: () => void) => unknown };
type ClaimOptions = { now?: () => number; sleep?: (ms: number) => Promise<unknown> };

/** Safety cap only: a claim normally ends at settle plus the grace period. A JavaScript dialog can
 * hold the input's work (and so its settle) for as long as the dialog stays open. */
export const AI_CONTEXT_MENU_CLAIM_MAX_MS = 60000;
/** How long a settled claim still waits for a menu request that arrives after its input. */
export const AI_CONTEXT_MENU_CLAIM_GRACE_MS = 1000;
/** How long a result waits for the menu requests its input caused (measured 2-17 ms). */
export const AI_CONTEXT_MENU_REPORT_WAIT_MS = 250;

/** The right button opens the mouse context menu. (macOS Control+primary click is not handled: Desktop ships for Windows.) */
export function mouseButtonOpensContextMenu(button: unknown): boolean {
  return String(button ?? "").trim().toLowerCase() === "right";
}

/** Chromium opens the mouse context menu on the right button's release on Windows, on its press elsewhere. */
export function contextMenuOpensOnMouseUp(platform: string): boolean {
  return platform === "win32";
}

/** Chromium opens the keyboard context menu for F10 with exactly Shift held. (The Menu key is not in
 * the KAIT key grammar, and on Windows it opens the menu on its release.) */
export function keyOpensContextMenu(key: unknown, modifiers: unknown): boolean {
  return String(key ?? "").trim().toLowerCase() === "f10" && cdpModifierMask(modifiers) === 8;
}

function defaultSleep(ms: number) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

export function createAiContextMenuClaims(options: ClaimOptions = {}) {
  const now = options.now || Date.now;
  const sleep = options.sleep || defaultSleep;
  const claims = new Set<AiContextMenuClaim>();
  const watchedGuests = new WeakSet<object>();

  function clearGuest(guestId: unknown) {
    for (const entry of claims) if (entry.guestId === guestId) claims.delete(entry);
  }

  function watchGuest(contents: GuestLike) {
    if (watchedGuests.has(contents) || typeof contents.once !== "function") return;
    watchedGuests.add(contents);
    const guestId = contents.id;
    contents.once("destroyed", () => clearGuest(guestId));
  }

  /** Register a claim for `count` menus right before the input that asks for them is sent. */
  function expect(contents: GuestLike | null | undefined, source: AiContextMenuSource, count = 1): AiContextMenuClaim | null {
    const guestId = contents?.id;
    if (!contents || typeof guestId !== "number" || !Number.isInteger(guestId) || !Number.isInteger(count) || count < 1) return null;
    watchGuest(contents);
    const entry: AiContextMenuClaim = { guestId, source, remaining: count, expiresAt: now() + AI_CONTEXT_MENU_CLAIM_MAX_MS, suppressed: 0 };
    claims.add(entry);
    return entry;
  }

  /** The claim's input is done: keep it one grace period, or end it now when the page prevented every menu. */
  function settle(entry: AiContextMenuClaim | null | undefined, pagePrevented = false) {
    if (!entry) return;
    if (pagePrevented) entry.remaining = 0;
    entry.expiresAt = Math.min(entry.expiresAt, now() + AI_CONTEXT_MENU_CLAIM_GRACE_MS);
    if (entry.remaining <= 0) claims.delete(entry);
  }

  /** Nothing was sent for this claim: drop it at once. */
  function discard(entry: AiContextMenuClaim | null | undefined) {
    if (entry) claims.delete(entry);
  }

  /** True once per menu that AI input on this guest asked for; the caller must not show that menu. */
  function claim(contents: GuestLike | null | undefined, params: unknown = {}): boolean {
    const at = now();
    const rawSource = params && typeof params === "object" ? (params as { menuSourceType?: unknown }).menuSourceType : undefined;
    const source = String(rawSource ?? "").trim().toLowerCase();
    for (const entry of claims) {
      if (entry.remaining <= 0 || entry.expiresAt <= at) {
        claims.delete(entry);
        continue;
      }
      if (entry.guestId !== contents?.id || entry.source !== source) continue;
      entry.remaining -= 1;
      entry.suppressed += 1;
      if (entry.remaining <= 0) claims.delete(entry);
      return true;
    }
    return false;
  }

  /** Wait (bounded) until `count` menu requests of this claim were claimed; returns how many were. */
  async function waitForSuppressed(entry: AiContextMenuClaim | null | undefined, count: number, timeoutMs = AI_CONTEXT_MENU_REPORT_WAIT_MS) {
    if (!entry) return 0;
    const deadline = now() + timeoutMs;
    while (entry.suppressed < count && now() < deadline) await sleep(10);
    return entry.suppressed;
  }

  /** What became of the menus the input asked for, given the page's final defaultPrevented flag of each
   * trusted contextmenu it saw. Settles the claim. */
  async function finish(entry: AiContextMenuClaim | null | undefined, prevented: unknown, expected: number): Promise<AiContextMenuReport | null> {
    if (!entry) return null;
    const flags = Array.isArray(prevented) ? prevented.map((value) => value === true) : [];
    const requested = flags.filter((value) => !value).length;
    await waitForSuppressed(entry, requested);
    const allPrevented = flags.length >= expected && requested === 0;
    settle(entry, allPrevented);
    return {
      page_event_count: flags.length,
      page_default_prevented: flags.length > 0 && requested === 0,
      browser_menu: entry.suppressed > 0 ? "suppressed" : allPrevented ? "not_requested" : "not_observed",
    };
  }

  /** Live claims (expired ones are dropped first). */
  function pendingCount() {
    const at = now();
    for (const entry of claims) if (entry.remaining <= 0 || entry.expiresAt <= at) claims.delete(entry);
    return claims.size;
  }

  function clear() {
    claims.clear();
  }

  return { expect, settle, discard, claim, waitForSuppressed, finish, clearGuest, pendingCount, clear };
}

export type AiContextMenuClaims = ReturnType<typeof createAiContextMenuClaims>;
