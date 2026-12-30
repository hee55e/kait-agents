const { randomUUID } = require("crypto");

// Selective data clearing and the download list.
//
// Electron's session.clearData() accepts dataTypes but has no time-range option, and
// Cookie carries no creationDate. So cache/cookies can only be cleared wholesale while
// history can be cleared by period — the UI must state that difference rather than
// offering a range control that silently does nothing.
const DOWNLOADS_VERSION = 1;
const DOWNLOADS_FILENAME = "downloads.json";
const MAX_DOWNLOAD_ENTRIES = 500;

// What the settings surface can actually clear, mapped to Electron dataTypes.
const CLEARABLE_DATA_TYPES = Object.freeze({
  cache: ["cache"],
  cookies: ["cookies"],
  siteData: ["localStorage", "indexedDB", "serviceWorkers", "webSQL", "fileSystems"],
  downloads: [],
  history: [],
});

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

function createDefaultDownloadsState() {
  return { version: DOWNLOADS_VERSION, entries: [], updatedAt: nowIso() };
}

function normalizeDownloadEntry(rawEntry: any) {
  if (!rawEntry || typeof rawEntry !== "object") return null;
  const filename = normalizeText(rawEntry.filename);
  if (!filename) return null;
  const state = ["progressing", "completed", "cancelled", "interrupted"].includes(rawEntry.state)
    ? rawEntry.state
    : "completed";
  return {
    id: normalizeText(rawEntry.id) || randomUUID(),
    filename,
    url: normalizeText(rawEntry.url),
    savePath: normalizeText(rawEntry.savePath),
    state,
    receivedBytes: Number.isFinite(Number(rawEntry.receivedBytes)) ? Number(rawEntry.receivedBytes) : 0,
    totalBytes: Number.isFinite(Number(rawEntry.totalBytes)) ? Number(rawEntry.totalBytes) : 0,
    startedAt: asIsoString(rawEntry.startedAt, nowIso()),
  };
}

function normalizeDownloadsState(rawState: any) {
  if (!rawState || typeof rawState !== "object") return createDefaultDownloadsState();
  const rawEntries = Array.isArray(rawState.entries) ? rawState.entries : [];
  const entries = [];
  for (const rawEntry of rawEntries) {
    const entry = normalizeDownloadEntry(rawEntry);
    if (entry) entries.push(entry);
  }
  entries.sort((a: any, b: any) => Date.parse(b.startedAt) - Date.parse(a.startedAt));
  return {
    version: DOWNLOADS_VERSION,
    entries,
    updatedAt: asIsoString(rawState.updatedAt, nowIso()),
  };
}

async function writeJsonAtomic(fsImpl: any, filePath: any, payload: any) {
  const tempPath = `${filePath}.${process.pid}.${Date.now()}.tmp`;
  await fsImpl.promises.writeFile(tempPath, payload, "utf8");
  await fsImpl.promises.rename(tempPath, filePath);
}

function createBrowserDataService({
  app,
  browserProfileService,
  historyService,
  fs,
  path,
  shell = null,
  logger = console,
  now = Date.now,
}: any) {
  if (!browserProfileService) {
    throw new Error("Browser data service requires a browser profile service");
  }

  const downloadsCache = new Map();
  const downloadsLoadPromises = new Map();
  // will-download is followed immediately by updated/done events, so concurrent upserts
  // would each load an empty state and the last writer would drop the earlier entry.
  const downloadsWriteQueue = new Map();
  const liveDownloads = new Map();
  const attachedSessions = new Set();

  function resolveProfile(profileName: any) {
    if (typeof browserProfileService.resolveProfileName === "function") {
      return browserProfileService.resolveProfileName(profileName);
    }
    return normalizeText(profileName) || "default";
  }

  function getDownloadsFilePath(profileName: any = "default") {
    return path.join(browserProfileService.getProfileDir(resolveProfile(profileName)), DOWNLOADS_FILENAME);
  }

  async function loadDownloadsState(profileName: any = "default") {
    const profile = resolveProfile(profileName);
    if (downloadsCache.has(profile)) return downloadsCache.get(profile);
    if (downloadsLoadPromises.has(profile)) return downloadsLoadPromises.get(profile);

    const loadPromise = (async () => {
      const filePath = getDownloadsFilePath(profile);
      try {
        await fs.promises.mkdir(path.dirname(filePath), { recursive: true });
        const raw = await fs.promises.readFile(filePath, "utf8");
        const state = normalizeDownloadsState(JSON.parse(raw));
        downloadsCache.set(profile, state);
        return state;
      } catch (error) {
        if (error && (error as any).code !== "ENOENT") {
          logger.warn?.("[KAIT Desktop] Failed to read download list, starting empty.", error);
        }
      }
      const empty = createDefaultDownloadsState();
      downloadsCache.set(profile, empty);
      return empty;
    })().finally(() => {
      downloadsLoadPromises.delete(profile);
    });

    downloadsLoadPromises.set(profile, loadPromise);
    return loadPromise;
  }

  async function persistDownloadsState(profileName: any, state: any) {
    const profile = resolveProfile(profileName);
    const filePath = getDownloadsFilePath(profile);
    await fs.promises.mkdir(path.dirname(filePath), { recursive: true });
    await writeJsonAtomic(fs, filePath, `${JSON.stringify(state, null, 2)}\n`);
    downloadsCache.set(profile, state);
    return state;
  }

  // Serialize every download mutation per profile so rapid progress events cannot
  // interleave their read-modify-write cycles.
  function enqueueDownloadsWrite(profileName: any, task: () => Promise<any>) {
    const profile = resolveProfile(profileName);
    const previous = downloadsWriteQueue.get(profile) || Promise.resolve();
    const next = previous.then(task, task);
    downloadsWriteQueue.set(
      profile,
      next.catch(() => {})
    );
    return next;
  }

  async function upsertDownload(profileName: any, patch: any) {
    return enqueueDownloadsWrite(profileName, async () => {
      const profile = resolveProfile(profileName);
      const state = await loadDownloadsState(profile);
      const existing = state.entries.find((entry: any) => entry.id === patch.id);
      if (existing) {
        Object.assign(existing, patch);
      } else {
        state.entries.unshift({ ...patch });
      }
      state.entries.sort((a: any, b: any) => Date.parse(b.startedAt) - Date.parse(a.startedAt));
      if (state.entries.length > MAX_DOWNLOAD_ENTRIES) state.entries.length = MAX_DOWNLOAD_ENTRIES;
      state.updatedAt = nowIso(now);
      return persistDownloadsState(profile, state);
    });
  }

  // Downloads are tracked per session so the list follows the account profile, the
  // same boundary every other browser artifact uses.
  function attachSession(sessionHandle: any, profileName: any) {
    if (!sessionHandle || attachedSessions.has(sessionHandle)) return;
    attachedSessions.add(sessionHandle);
    const profile = resolveProfile(profileName);

    sessionHandle.on?.("will-download", (_event: any, item: any) => {
      const id = randomUUID();
      const startedAt = nowIso(now);
      const snapshot = () => ({
        id,
        filename: normalizeText(item.getFilename?.()) || "download",
        url: normalizeText(item.getURL?.()) || "",
        savePath: normalizeText(item.getSavePath?.()) || "",
        state: item.getState?.() || "progressing",
        receivedBytes: Number(item.getReceivedBytes?.()) || 0,
        totalBytes: Number(item.getTotalBytes?.()) || 0,
        startedAt,
      });

      liveDownloads.set(id, item);
      void upsertDownload(profile, snapshot());

      item.on?.("updated", () => {
        void upsertDownload(profile, snapshot());
      });
      item.once?.("done", (_doneEvent: any, state: any) => {
        liveDownloads.delete(id);
        void upsertDownload(profile, {
          ...snapshot(),
          state: state === "completed" ? "completed" : state === "cancelled" ? "cancelled" : "interrupted",
        });
      });
    });
  }

  async function listDownloads(profileName: any = "default") {
    try {
      const profile = resolveProfile(profileName);
      const state = await loadDownloadsState(profile);
      return { success: true, profileName: profile, entries: state.entries };
    } catch (error) {
      return { success: false, error: (error as Error)?.message || String(error) };
    }
  }

  async function clearDownloads(profileName: any = "default") {
    try {
      return await enqueueDownloadsWrite(profileName, async () => {
        const profile = resolveProfile(profileName);
        const state = await loadDownloadsState(profile);
        const removed = state.entries.length;
        state.entries = [];
        state.updatedAt = nowIso(now);
        await persistDownloadsState(profile, state);
        return { success: true, removed };
      });
    } catch (error) {
      return { success: false, error: (error as Error)?.message || String(error) };
    }
  }

  async function openDownload(profileName: any = "default", downloadId: any) {
    if (!shell) return { success: false, error: "Shell integration is unavailable" };
    try {
      const state = await loadDownloadsState(profileName);
      const entry = state.entries.find((item: any) => item.id === normalizeText(downloadId));
      if (!entry?.savePath) return { success: false, error: "Download has no saved file" };
      const errorMessage = await shell.openPath(entry.savePath);
      if (errorMessage) return { success: false, error: errorMessage };
      return { success: true };
    } catch (error) {
      return { success: false, error: (error as Error)?.message || String(error) };
    }
  }

  async function revealDownload(profileName: any = "default", downloadId: any) {
    if (!shell) return { success: false, error: "Shell integration is unavailable" };
    try {
      const state = await loadDownloadsState(profileName);
      const entry = state.entries.find((item: any) => item.id === normalizeText(downloadId));
      if (!entry?.savePath) return { success: false, error: "Download has no saved file" };
      shell.showItemInFolder(entry.savePath);
      return { success: true };
    } catch (error) {
      return { success: false, error: (error as Error)?.message || String(error) };
    }
  }

  // The one entry point the settings dialog calls. Each requested type is cleared by
  // whatever mechanism can honour it, and the result reports per-type outcomes so the
  // UI can be truthful about what actually happened.
  async function clearBrowsingData(profileName: any = "default", options: any = {}) {
    const profile = resolveProfile(profileName);
    const requested = Array.isArray(options.dataTypes) ? options.dataTypes : [];
    const sinceIso = asIsoString(options.sinceIso, "");
    const results: Record<string, any> = {};

    if (requested.length === 0) {
      return { success: false, error: "At least one data type is required" };
    }

    let sessionHandle = null;
    try {
      sessionHandle = browserProfileService.getSessionForProfile(profile);
    } catch (error) {
      logger.warn?.("[KAIT Desktop] Could not resolve browser session for data clearing.", error);
    }

    for (const dataType of requested) {
      if (dataType === "history") {
        if (!historyService) {
          results["history"] = { success: false, error: "History service is unavailable" };
          continue;
        }
        results["history"] = sinceIso
          ? await historyService.deleteHistoryRange(profile, { sinceIso })
          : await historyService.clearHistory(profile);
        continue;
      }

      if (dataType === "downloads") {
        results["downloads"] = await clearDownloads(profile);
        continue;
      }

      const electronTypes = (CLEARABLE_DATA_TYPES as Record<string, string[]>)[dataType];
      if (!electronTypes) {
        results[dataType] = { success: false, error: `Unsupported data type: ${dataType}` };
        continue;
      }
      if (!sessionHandle) {
        results[dataType] = { success: false, error: "Browser session is unavailable" };
        continue;
      }

      try {
        if (dataType === "cache") {
          await sessionHandle.clearCache();
          results["cache"] = { success: true };
          continue;
        }
        if (typeof sessionHandle.clearData === "function") {
          await sessionHandle.clearData({ dataTypes: electronTypes });
          results[dataType] = { success: true };
          continue;
        }
        await sessionHandle.clearStorageData({ storages: ["cookies", "localstorage", "indexdb", "serviceworkers", "cachestorage", "filesystem"] });
        results[dataType] = { success: true };
      } catch (error) {
        results[dataType] = { success: false, error: (error as Error)?.message || String(error) };
      }
    }

    if (sessionHandle && typeof browserProfileService.flushSession === "function") {
      try {
        await browserProfileService.flushSession(profile);
      } catch {
        // flushing is best effort; the clear already ran
      }
    }

    const failed = Object.entries(results).filter(([, value]: any) => !value?.success);
    return {
      success: failed.length === 0,
      profileName: profile,
      rangeLimitedToHistory: Boolean(sinceIso),
      results,
    };
  }

  function registerSessionBootstrapHandler() {
    const handler = async ({ profileName, session }: any) => {
      attachSession(session, profileName);
    };
    if (typeof browserProfileService.registerSessionBootstrapHandler === "function") {
      browserProfileService.registerSessionBootstrapHandler(handler);
    }
    return handler;
  }

  function registerIpcHandlers(ipcMain: any, channels: any) {
    if (!channels) return;
    if (channels.clearBrowsingData) {
      ipcMain.handle(channels.clearBrowsingData, async (_event: any, profileName: any = "default", options: any = {}) =>
        clearBrowsingData(profileName, options)
      );
    }
    if (channels.getDownloads) {
      ipcMain.handle(channels.getDownloads, async (_event: any, profileName: any = "default") =>
        listDownloads(profileName)
      );
    }
    if (channels.clearDownloads) {
      ipcMain.handle(channels.clearDownloads, async (_event: any, profileName: any = "default") =>
        clearDownloads(profileName)
      );
    }
    if (channels.openDownload) {
      ipcMain.handle(channels.openDownload, async (_event: any, profileName: any = "default", downloadId: any) =>
        openDownload(profileName, downloadId)
      );
    }
    if (channels.revealDownload) {
      ipcMain.handle(channels.revealDownload, async (_event: any, profileName: any = "default", downloadId: any) =>
        revealDownload(profileName, downloadId)
      );
    }
  }

  return {
    attachSession,
    clearBrowsingData,
    clearDownloads,
    getDownloadsFilePath,
    listDownloads,
    loadDownloadsState,
    openDownload,
    registerIpcHandlers,
    registerSessionBootstrapHandler,
    revealDownload,
  };
}

module.exports = {
  CLEARABLE_DATA_TYPES,
  DOWNLOADS_FILENAME,
  DOWNLOADS_VERSION,
  MAX_DOWNLOAD_ENTRIES,
  createBrowserDataService,
  createDefaultDownloadsState,
  normalizeDownloadsState,
};
