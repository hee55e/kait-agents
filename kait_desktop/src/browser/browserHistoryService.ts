const { randomUUID } = require("crypto");

// Browsing history did not exist before this service: nothing recorded visits, so
// "clear the last 7 days" had no target. Electron's session.clearData() also has no
// time-range option and Cookie carries no creationDate, so the only honest way to
// offer a period filter is to own the timestamps ourselves.
const HISTORY_VERSION = 1;
const HISTORY_FILENAME = "history.json";
const MAX_HISTORY_ENTRIES = 10000;

const HOUR_MS = 60 * 60 * 1000;

function normalizeText(value: any) {
  return typeof value === "string" ? value.trim() : "";
}

function nowIso(nowFn = Date.now) {
  return new Date(nowFn()).toISOString();
}

function asIsoString(value: any, fallback: any) {
  const raw = normalizeText(value);
  if (!raw) return fallback;
  const parsed = Date.parse(raw);
  if (Number.isNaN(parsed)) return fallback;
  return new Date(parsed).toISOString();
}

// Only real web pages belong in history. Internal pages, about:blank, file:// and
// data: URLs are noise the user never expects to see or search in a history list.
function isRecordableUrl(url: any) {
  const value = normalizeText(url);
  if (!value) return false;
  if (!/^https?:\/\//i.test(value)) return false;
  return true;
}

function createDefaultHistoryState() {
  return {
    version: HISTORY_VERSION,
    entries: [],
    updatedAt: nowIso(),
  };
}

function normalizeHistoryEntry(rawEntry: any, nowFn = Date.now) {
  if (!rawEntry || typeof rawEntry !== "object") return null;
  const url = normalizeText(rawEntry.url);
  if (!isRecordableUrl(url)) return null;
  const visitedAt = asIsoString(rawEntry.visitedAt, nowIso(nowFn));
  const visitCount = Number.isFinite(Number(rawEntry.visitCount)) && Number(rawEntry.visitCount) > 0
    ? Math.floor(Number(rawEntry.visitCount))
    : 1;
  return {
    id: normalizeText(rawEntry.id) || randomUUID(),
    url,
    title: normalizeText(rawEntry.title),
    visitedAt,
    visitCount,
  };
}

function normalizeHistoryState(rawState: any, nowFn = Date.now) {
  const fallback = createDefaultHistoryState();
  if (!rawState || typeof rawState !== "object") return fallback;
  const rawEntries = Array.isArray(rawState.entries) ? rawState.entries : [];
  const entries = [];
  for (const rawEntry of rawEntries) {
    const entry = normalizeHistoryEntry(rawEntry, nowFn);
    if (entry) entries.push(entry);
  }
  // Newest first is the only order the UI and the range deletion both rely on.
  entries.sort((a, b) => Date.parse(b.visitedAt) - Date.parse(a.visitedAt));
  return {
    version: HISTORY_VERSION,
    entries,
    updatedAt: asIsoString(rawState.updatedAt, nowIso(nowFn)),
  };
}

function hostnameOf(url: any) {
  const value = normalizeText(url);
  if (!value) return "";
  try {
    return new URL(value).hostname || "";
  } catch {
    return "";
  }
}

async function writeJsonAtomic(fsImpl: any, filePath: any, payload: any) {
  const tempPath = `${filePath}.${process.pid}.${Date.now()}.tmp`;
  await fsImpl.promises.writeFile(tempPath, payload, "utf8");
  await fsImpl.promises.rename(tempPath, filePath);
}

function createBrowserHistoryService({
  app,
  browserProfileService,
  fs,
  path,
  logger = console,
  now = Date.now,
  maxEntries = MAX_HISTORY_ENTRIES,
}: any) {
  if (!browserProfileService) {
    throw new Error("Browser history service requires a browser profile service");
  }

  const stateCache = new Map();
  const loadPromises = new Map();
  const pendingWrites = new Map();

  function resolveProfile(profileName: any) {
    if (typeof browserProfileService.resolveProfileName === "function") {
      return browserProfileService.resolveProfileName(profileName);
    }
    return normalizeText(profileName) || "default";
  }

  function getHistoryFilePath(profileName: any = "default") {
    return path.join(browserProfileService.getProfileDir(resolveProfile(profileName)), HISTORY_FILENAME);
  }

  async function loadHistoryState(profileName: any = "default") {
    const profile = resolveProfile(profileName);
    if (stateCache.has(profile)) return stateCache.get(profile);
    if (loadPromises.has(profile)) return loadPromises.get(profile);

    const loadPromise = (async () => {
      const filePath = getHistoryFilePath(profile);
      await fs.promises.mkdir(path.dirname(filePath), { recursive: true });
      try {
        const raw = await fs.promises.readFile(filePath, "utf8");
        const state = normalizeHistoryState(JSON.parse(raw), now);
        stateCache.set(profile, state);
        return state;
      } catch (error) {
        if (error && (error as any).code !== "ENOENT") {
          logger.warn?.("[KAIT Desktop] Failed to read browsing history, starting empty.", error);
        }
      }
      const emptyState = createDefaultHistoryState();
      stateCache.set(profile, emptyState);
      return emptyState;
    })().finally(() => {
      loadPromises.delete(profile);
    });

    loadPromises.set(profile, loadPromise);
    return loadPromise;
  }

  function schedulePersist(profileName: any) {
    const profile = resolveProfile(profileName);
    if (pendingWrites.has(profile)) return pendingWrites.get(profile);
    // Visits arrive in bursts (redirects, in-page navigations), so coalesce writes
    // instead of rewriting the whole file for every single navigation.
    const writePromise = new Promise<void>((resolve) => {
      const timer = setTimeout(async () => {
        pendingWrites.delete(profile);
        try {
          const state = stateCache.get(profile);
          if (!state) {
            resolve();
            return;
          }
          const filePath = getHistoryFilePath(profile);
          await fs.promises.mkdir(path.dirname(filePath), { recursive: true });
          await writeJsonAtomic(fs, filePath, `${JSON.stringify(state, null, 2)}\n`);
        } catch (error) {
          logger.warn?.("[KAIT Desktop] Failed to write browsing history.", error);
        }
        resolve();
      }, 250);
      // Deliberately not unref'd: flushHistory awaits this promise, so an unref'd timer
      // would let the loop drain and leave the flush pending forever.
    });
    pendingWrites.set(profile, writePromise);
    return writePromise;
  }

  async function flushHistory(profileName: any = "default") {
    const profile = resolveProfile(profileName);
    const pending = pendingWrites.get(profile);
    if (pending) await pending;
    const state = stateCache.get(profile);
    if (!state) return { success: true };
    try {
      const filePath = getHistoryFilePath(profile);
      await fs.promises.mkdir(path.dirname(filePath), { recursive: true });
      await writeJsonAtomic(fs, filePath, `${JSON.stringify(state, null, 2)}\n`);
      return { success: true };
    } catch (error) {
      return { success: false, error: (error as Error)?.message || String(error) };
    }
  }

  async function recordVisit(profileName: any, payload: any = {}) {
    const url = normalizeText(payload.url);
    if (!isRecordableUrl(url)) return { success: false, skipped: true };
    try {
      const profile = resolveProfile(profileName);
      const state = await loadHistoryState(profile);
      const stamp = nowIso(now);
      const title = normalizeText(payload.title);
      const existing = state.entries.find((entry: any) => entry.url === url);
      if (existing) {
        existing.visitedAt = stamp;
        existing.visitCount = (existing.visitCount || 1) + 1;
        if (title) existing.title = title;
      } else {
        state.entries.unshift({
          id: randomUUID(),
          url,
          title,
          visitedAt: stamp,
          visitCount: 1,
        });
      }
      state.entries.sort((a: any, b: any) => Date.parse(b.visitedAt) - Date.parse(a.visitedAt));
      if (state.entries.length > maxEntries) {
        state.entries.length = maxEntries;
      }
      state.updatedAt = stamp;
      schedulePersist(profile);
      return { success: true };
    } catch (error) {
      return { success: false, error: (error as Error)?.message || String(error) };
    }
  }

  // The title arrives after the navigation commits, so patch the entry we just wrote
  // instead of creating a second visit for the same page.
  async function updateVisitTitle(profileName: any, payload: any = {}) {
    const url = normalizeText(payload.url);
    const title = normalizeText(payload.title);
    if (!isRecordableUrl(url) || !title) return { success: false, skipped: true };
    try {
      const profile = resolveProfile(profileName);
      const state = await loadHistoryState(profile);
      const entry = state.entries.find((item: any) => item.url === url);
      if (!entry || entry.title === title) return { success: true, changed: false };
      entry.title = title;
      state.updatedAt = nowIso(now);
      schedulePersist(profile);
      return { success: true, changed: true };
    } catch (error) {
      return { success: false, error: (error as Error)?.message || String(error) };
    }
  }

  async function listHistory(profileName: any = "default", options: any = {}) {
    try {
      const profile = resolveProfile(profileName);
      const state = await loadHistoryState(profile);
      const query = normalizeText(options.query).toLowerCase();
      const limit = Number.isFinite(Number(options.limit)) && Number(options.limit) > 0
        ? Math.min(Math.floor(Number(options.limit)), 2000)
        : 500;
      const offset = Number.isFinite(Number(options.offset)) && Number(options.offset) > 0
        ? Math.floor(Number(options.offset))
        : 0;

      let entries = state.entries;
      if (query) {
        entries = entries.filter((entry: any) =>
          entry.url.toLowerCase().includes(query) || (entry.title || "").toLowerCase().includes(query)
        );
      }
      return {
        success: true,
        profileName: profile,
        total: entries.length,
        entries: entries.slice(offset, offset + limit),
      };
    } catch (error) {
      return { success: false, error: (error as Error)?.message || String(error) };
    }
  }

  async function deleteHistoryEntry(profileName: any = "default", entryId: any) {
    try {
      const profile = resolveProfile(profileName);
      const state = await loadHistoryState(profile);
      const targetId = normalizeText(entryId);
      const before = state.entries.length;
      state.entries = state.entries.filter((entry: any) => entry.id !== targetId);
      const removed = before - state.entries.length;
      if (removed > 0) {
        state.updatedAt = nowIso(now);
        await flushHistory(profile);
      }
      return { success: true, removed };
    } catch (error) {
      return { success: false, error: (error as Error)?.message || String(error) };
    }
  }

  // Range deletion is expressed as "everything newer than sinceIso", which is exactly
  // what Chrome's "Last hour / 24 hours / 7 days / 4 weeks" options mean.
  async function deleteHistoryRange(profileName: any = "default", options: any = {}) {
    try {
      const profile = resolveProfile(profileName);
      const state = await loadHistoryState(profile);
      const sinceIso = asIsoString(options.sinceIso, "");
      const untilIso = asIsoString(options.untilIso, "");
      const sinceMs = sinceIso ? Date.parse(sinceIso) : -Infinity;
      const untilMs = untilIso ? Date.parse(untilIso) : Infinity;
      const before = state.entries.length;
      state.entries = state.entries.filter((entry: any) => {
        const visitedMs = Date.parse(entry.visitedAt);
        if (Number.isNaN(visitedMs)) return true;
        return !(visitedMs >= sinceMs && visitedMs <= untilMs);
      });
      const removed = before - state.entries.length;
      state.updatedAt = nowIso(now);
      await flushHistory(profile);
      return { success: true, removed };
    } catch (error) {
      return { success: false, error: (error as Error)?.message || String(error) };
    }
  }

  async function deleteHistoryForDays(profileName: any = "default", days: any) {
    const numericDays = Number(days);
    if (!Number.isFinite(numericDays) || numericDays <= 0) {
      return { success: false, error: "A positive day count is required" };
    }
    const sinceIso = new Date(now() - numericDays * 24 * HOUR_MS).toISOString();
    return deleteHistoryRange(profileName, { sinceIso });
  }

  async function clearHistory(profileName: any = "default") {
    try {
      const profile = resolveProfile(profileName);
      const state = await loadHistoryState(profile);
      const removed = state.entries.length;
      state.entries = [];
      state.updatedAt = nowIso(now);
      await flushHistory(profile);
      return { success: true, removed };
    } catch (error) {
      return { success: false, error: (error as Error)?.message || String(error) };
    }
  }

  function resolveProfileForContents(contents: any) {
    try {
      const sessionHandle = contents?.session;
      if (!sessionHandle) return resolveProfile("default");
      if (typeof browserProfileService.resolveProfileNameForSession === "function") {
        return browserProfileService.resolveProfileNameForSession(sessionHandle);
      }
    } catch {
      // fall through to the active account profile
    }
    return resolveProfile("default");
  }

  function attachNavigationRecorder() {
    if (!app?.on) return () => {};
    const onWebContentsCreated = (_event: any, contents: any) => {
      try {
        if (contents?.getType?.() !== "webview") return;
      } catch {
        return;
      }
      const profileName = resolveProfileForContents(contents);

      const onDidNavigate = (_navEvent: any, url: any) => {
        void recordVisit(profileName, { url });
      };
      const onDidNavigateInPage = (_navEvent: any, url: any, isMainFrame: any) => {
        if (isMainFrame === false) return;
        void recordVisit(profileName, { url });
      };
      const onPageTitleUpdated = (_titleEvent: any, title: any) => {
        let url = "";
        try {
          url = contents.getURL?.() || "";
        } catch {
          return;
        }
        void updateVisitTitle(profileName, { url, title });
      };

      contents.on?.("did-navigate", onDidNavigate);
      contents.on?.("did-navigate-in-page", onDidNavigateInPage);
      contents.on?.("page-title-updated", onPageTitleUpdated);
    };

    app.on("web-contents-created", onWebContentsCreated);
    return () => {
      app.removeListener?.("web-contents-created", onWebContentsCreated);
    };
  }

  function registerIpcHandlers(ipcMain: any, channels: any) {
    if (!channels) return;
    if (channels.getHistory) {
      ipcMain.handle(channels.getHistory, async (_event: any, profileName: any = "default", options: any = {}) =>
        listHistory(profileName, options)
      );
    }
    if (channels.deleteHistoryEntry) {
      ipcMain.handle(channels.deleteHistoryEntry, async (_event: any, profileName: any = "default", entryId: any) =>
        deleteHistoryEntry(profileName, entryId)
      );
    }
    if (channels.deleteHistory) {
      ipcMain.handle(channels.deleteHistory, async (_event: any, profileName: any = "default", options: any = {}) =>
        deleteHistoryRange(profileName, options)
      );
    }
    if (channels.clearHistory) {
      ipcMain.handle(channels.clearHistory, async (_event: any, profileName: any = "default") =>
        clearHistory(profileName)
      );
    }
  }

  function dispose() {
    detachRecorder?.();
  }

  const detachRecorder = attachNavigationRecorder();

  return {
    clearHistory,
    deleteHistoryEntry,
    deleteHistoryForDays,
    deleteHistoryRange,
    dispose,
    flushHistory,
    getHistoryFilePath,
    listHistory,
    loadHistoryState,
    recordVisit,
    registerIpcHandlers,
    updateVisitTitle,
  };
}

module.exports = {
  HISTORY_FILENAME,
  HISTORY_VERSION,
  MAX_HISTORY_ENTRIES,
  createBrowserHistoryService,
  createDefaultHistoryState,
  hostnameOf,
  isRecordableUrl,
  normalizeHistoryState,
};
