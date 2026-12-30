const { BROWSER_IPC_CHANNELS } = require("./ipcChannels");
const { DEFAULT_PROFILE_NAME, normalizeProfileName } = require("./profileService");

const CONTENT_BLOCKING_EXTENSION_ID = "content_blocking";
const CONTENT_BLOCKING_PREFERENCES_VERSION = 1;
const DEFAULT_BLOCKED_COUNT_RETENTION_MS = 15 * 60 * 1000;
const DEFAULT_MAX_TRACKED_HOSTNAMES_PER_PROFILE = 256;
const BLOCKABLE_RESOURCE_TYPES = new Set([
  "subFrame",
  "script",
  "image",
  "stylesheet",
  "font",
  "xhr",
  "fetch",
  "ping",
  "media",
  "websocket",
  "cspReport",
  "object",
  "other",
]);

type BlockedCountEntry = {
  count: number;
  lastMatchedAt: number;
};

type ContentBlockingRuntimeServiceOptions = {
  browserProfileService: any;
  managedExtensionRegistryService: any;
  fs: any;
  path: any;
  logger?: any;
  createBlocker?: any;
  fetchImpl?: any;
  now?: () => number;
  blockedCountRetentionMs?: number;
  maxTrackedHostnamesPerProfile?: number;
};

function normalizeText(value: any) {
  return String(value ?? "").trim();
}

function normalizeHostnameFromUrl(rawUrl: any) {
  try {
    return normalizeText(new URL(rawUrl).hostname).toLowerCase();
  } catch {
    return "";
  }
}

function positiveFiniteOrDefault(value: any, defaultValue: number) {
  const normalized = Number(value);
  if (!Number.isFinite(normalized) || normalized <= 0) {
    return defaultValue;
  }
  return Math.floor(normalized);
}

let cachedAdblockerModule: any = null;
let cachedFetchImpl: any = null;

function getAdblockerModule() {
  if (!cachedAdblockerModule) {
    cachedAdblockerModule = require("@ghostery/adblocker-electron");
  }
  return cachedAdblockerModule;
}

function getDefaultFetchImpl() {
  if (!cachedFetchImpl) {
    cachedFetchImpl = require("cross-fetch");
  }
  return cachedFetchImpl;
}

function createContentBlockingRuntimeService({
  browserProfileService,
  managedExtensionRegistryService,
  fs,
  path,
  logger = console,
  createBlocker = null,
  fetchImpl = null,
  now = Date.now,
  blockedCountRetentionMs = DEFAULT_BLOCKED_COUNT_RETENTION_MS,
  maxTrackedHostnamesPerProfile = DEFAULT_MAX_TRACKED_HOSTNAMES_PER_PROFILE,
}: ContentBlockingRuntimeServiceOptions = {} as ContentBlockingRuntimeServiceOptions) {
  if (
    !browserProfileService ||
    typeof browserProfileService.registerSessionBootstrapHandler !== "function"
  ) {
    throw new Error(
      "createContentBlockingRuntimeService requires browserProfileService.registerSessionBootstrapHandler"
    );
  }
  if (
    !managedExtensionRegistryService ||
    typeof managedExtensionRegistryService.listManagedExtensions !== "function"
  ) {
    throw new Error(
      "createContentBlockingRuntimeService requires managedExtensionRegistryService.listManagedExtensions"
    );
  }
  if (!fs || !fs.promises || !path) {
    throw new Error("createContentBlockingRuntimeService requires fs/path dependencies");
  }

  const profileState = new Map<string, { effectiveEnabled: boolean }>();
  const attachedSessions = new WeakSet<any>();
  const preferencesCache = new Map<string, any>();
  const blockedCounts = new Map<string, Map<string, BlockedCountEntry>>();
  const resolvedBlockedCountRetentionMs = positiveFiniteOrDefault(
    blockedCountRetentionMs,
    DEFAULT_BLOCKED_COUNT_RETENTION_MS
  );
  const resolvedMaxTrackedHostnamesPerProfile = positiveFiniteOrDefault(
    maxTrackedHostnamesPerProfile,
    DEFAULT_MAX_TRACKED_HOSTNAMES_PER_PROFILE
  );
  let blockerPromise: Promise<any> | null = null;
  let removeBootstrapHandler: (() => void) | null = null;
  let removeRegistryListener: (() => void) | null = null;
  let removeRuntimeResolver: (() => void) | null = null;

  function logInfo(message: any) {
    if (logger && typeof logger.info === "function") {
      logger.info(message);
      return;
    }
    if (logger && typeof logger.log === "function") {
      logger.log(message);
    }
  }

  function logWarn(message: any, error?: any) {
    if (!logger || typeof logger.warn !== "function") return;
    if (error) {
      logger.warn(message, error);
      return;
    }
    logger.warn(message);
  }

  function normalizeProfile(profileName: any) {
    const requested = profileName || DEFAULT_PROFILE_NAME;
    // The cache key must match the profile directory on disk, which follows the signed-in
    // account. Resolving only the path would let a cached entry from the previous account
    // answer for the newly signed-in one.
    if (browserProfileService && typeof browserProfileService.resolveProfileName === "function") {
      return browserProfileService.resolveProfileName(requested);
    }
    return normalizeProfileName(requested, DEFAULT_PROFILE_NAME);
  }

  function getPreferencesFilePath(profileName = DEFAULT_PROFILE_NAME) {
    return path.join(
      browserProfileService.getProfileDir(profileName),
      "content_blocking_preferences.json"
    );
  }

  function getBlockerCacheFilePath() {
    const profilesRootDir = path.dirname(
      browserProfileService.getProfileDir(DEFAULT_PROFILE_NAME)
    );
    return path.join(profilesRootDir, ".runtime", "content_blocking_engine.bin");
  }

  function createDefaultPreferences(profileName = DEFAULT_PROFILE_NAME) {
    return {
      version: CONTENT_BLOCKING_PREFERENCES_VERSION,
      profileName: normalizeProfile(profileName),
      pausedHostnames: [],
      updatedAt: new Date().toISOString(),
    };
  }

  function normalizePreferences(rawPreferences: any, profileName = DEFAULT_PROFILE_NAME) {
    const source =
      rawPreferences && typeof rawPreferences === "object" ? rawPreferences : {};
    return {
      version: CONTENT_BLOCKING_PREFERENCES_VERSION,
      profileName: normalizeProfile(source.profileName || profileName),
      pausedHostnames: Array.from(
        new Set(
          (Array.isArray(source.pausedHostnames) ? source.pausedHostnames : [])
            .map((entry: any) => normalizeText(entry).toLowerCase())
            .filter(Boolean)
        )
      ).sort(),
      updatedAt:
        typeof source.updatedAt === "string"
          ? source.updatedAt
          : new Date().toISOString(),
    };
  }

  async function writeJsonAtomic(filePath: any, payload: any) {
    const tempPath = `${filePath}.${process.pid}.${Date.now()}.tmp`;
    await fs.promises.writeFile(tempPath, payload, "utf8");
    try {
      await fs.promises.rename(tempPath, filePath);
    } catch {
      await fs.promises.copyFile(tempPath, filePath);
      await fs.promises.unlink(tempPath).catch(() => {});
    }
  }

  async function loadPreferences(profileName = DEFAULT_PROFILE_NAME) {
    const normalizedProfile = normalizeProfile(profileName);
    if (preferencesCache.has(normalizedProfile)) {
      return preferencesCache.get(normalizedProfile);
    }
    const filePath = getPreferencesFilePath(normalizedProfile);
    await fs.promises.mkdir(path.dirname(filePath), { recursive: true });
    try {
      const raw = await fs.promises.readFile(filePath, "utf8");
      const preferences = normalizePreferences(
        JSON.parse(raw),
        normalizedProfile
      );
      preferencesCache.set(normalizedProfile, preferences);
      return preferences;
    } catch (error) {
      if (!error || (error as NodeJS.ErrnoException).code !== "ENOENT") {
        logWarn(
          `[KAIT Desktop] Failed to load content blocking preferences for ${normalizedProfile}.`,
          error
        );
      }
    }
    const fallback = createDefaultPreferences(normalizedProfile);
    await writeJsonAtomic(filePath, `${JSON.stringify(fallback, null, 2)}\n`);
    preferencesCache.set(normalizedProfile, fallback);
    return fallback;
  }

  async function persistPreferences(profileName = DEFAULT_PROFILE_NAME, nextPreferences: any) {
    const normalizedProfile = normalizeProfile(profileName);
    const normalized = normalizePreferences(nextPreferences, normalizedProfile);
    normalized.updatedAt = new Date().toISOString();
    const filePath = getPreferencesFilePath(normalizedProfile);
    await fs.promises.mkdir(path.dirname(filePath), { recursive: true });
    await writeJsonAtomic(filePath, `${JSON.stringify(normalized, null, 2)}\n`);
    preferencesCache.set(normalizedProfile, normalized);
    return normalized;
  }

  async function updateSitePreference(
    profileName = DEFAULT_PROFILE_NAME,
    hostname = "",
    mode = "resume"
  ) {
    const normalizedProfile = normalizeProfile(profileName);
    const normalizedHostname = normalizeText(hostname).toLowerCase();
    if (!normalizedHostname) {
      return {
        success: false,
        error: "Hostname is required for content blocking site preferences.",
      };
    }
    const preferences = await loadPreferences(normalizedProfile);
    const paused = new Set(preferences.pausedHostnames);
    paused.delete(normalizedHostname);
    if (mode === "pause") paused.add(normalizedHostname);
    const updated = await persistPreferences(normalizedProfile, {
      ...preferences,
      pausedHostnames: Array.from(paused),
    });
    return { success: true, profileName: normalizedProfile, preferences: updated };
  }

  function setProfileEffectiveEnabled(profileName: any, effectiveEnabled: any) {
    profileState.set(normalizeProfile(profileName), {
      effectiveEnabled: effectiveEnabled === true,
    });
  }

  function resolveProfileEffectiveEnabled(profileName: any) {
    return profileState.get(normalizeProfile(profileName))?.effectiveEnabled === true;
  }

  async function ensureProfileEffectiveEnabled(profileName: any) {
    const normalizedProfile = normalizeProfile(profileName);
    if (!profileState.has(normalizedProfile)) {
      await refreshProfile(normalizedProfile);
    }
    return resolveProfileEffectiveEnabled(normalizedProfile);
  }

  function getRuntimeSnapshot(profileName: any, extensionId: any) {
    if (normalizeText(extensionId) !== CONTENT_BLOCKING_EXTENSION_ID) {
      return null;
    }
    const effectiveEnabled = resolveProfileEffectiveEnabled(profileName);
    if (effectiveEnabled) {
      return {
        runtimeStatus: "active",
        runtimeReason:
          "Ghostery/EasyList content blocking runtime is active for this profile.",
      };
    }
    return {
      runtimeStatus: "installed",
      runtimeReason:
        "Ghostery/EasyList content blocking runtime is installed for this profile.",
    };
  }

  async function refreshProfile(profileName: any, snapshot = null) {
    const normalizedProfile = normalizeProfile(profileName);
    let sourceSnapshot = snapshot;
    if (!sourceSnapshot) {
      const result =
        await managedExtensionRegistryService.listManagedExtensions(
          normalizedProfile
        );
      if (!result || result.success !== true) {
        throw new Error(
          result?.error ||
            `Failed to load managed extensions for ${normalizedProfile}`
        );
      }
      sourceSnapshot = result.state;
    }
    const items = Array.isArray((sourceSnapshot as any)?.items) ? (sourceSnapshot as any).items : [];
    const blocker = items.find(
      (item: any) => item && item.id === CONTENT_BLOCKING_EXTENSION_ID
    );
    const effectiveEnabled = blocker?.effectiveEnabled === true;
    setProfileEffectiveEnabled(normalizedProfile, effectiveEnabled);
    if (!effectiveEnabled) {
      clearBlockedCountsForProfile(normalizedProfile);
    }
  }

  function pruneBlockedCounts(profileName: any, currentTimeMs = now()) {
    const normalizedProfile = normalizeProfile(profileName);
    const counts = blockedCounts.get(normalizedProfile);
    if (!counts) return;

    const cutoff = currentTimeMs - resolvedBlockedCountRetentionMs;
    for (const [hostname, entry] of counts.entries()) {
      if (!entry || entry.lastMatchedAt < cutoff) {
        counts.delete(hostname);
      }
    }

    while (counts.size > resolvedMaxTrackedHostnamesPerProfile) {
      let oldestHostname = "";
      let oldestMatchedAt = Number.POSITIVE_INFINITY;
      for (const [hostname, entry] of counts.entries()) {
        const lastMatchedAt = Number.isFinite(entry?.lastMatchedAt)
          ? entry.lastMatchedAt
          : 0;
        if (lastMatchedAt < oldestMatchedAt) {
          oldestMatchedAt = lastMatchedAt;
          oldestHostname = hostname;
        }
      }
      if (!oldestHostname) break;
      counts.delete(oldestHostname);
    }

    if (counts.size === 0) {
      blockedCounts.delete(normalizedProfile);
    }
  }

  function clearBlockedCountsForProfile(profileName: any) {
    blockedCounts.delete(normalizeProfile(profileName));
  }

  function incrementBlockedCount(profileName: any, siteHostname: any) {
    if (!siteHostname) return;
    const normalizedProfile = normalizeProfile(profileName);
    const currentTimeMs = now();
    pruneBlockedCounts(normalizedProfile, currentTimeMs);

    let counts = blockedCounts.get(normalizedProfile);
    if (!counts) {
      counts = new Map();
      blockedCounts.set(normalizedProfile, counts);
    }

    const previousEntry = counts.get(siteHostname);
    counts.set(siteHostname, {
      count: (previousEntry?.count || 0) + 1,
      lastMatchedAt: currentTimeMs,
    });
    pruneBlockedCounts(normalizedProfile, currentTimeMs);
  }

  function getBlockedCount(profileName: any, siteHostname: any) {
    if (!siteHostname) return 0;
    const normalizedProfile = normalizeProfile(profileName);
    pruneBlockedCounts(normalizedProfile);
    return blockedCounts.get(normalizedProfile)?.get(siteHostname)?.count || 0;
  }

  function resolveContextHostname(details: any) {
    return (
      normalizeHostnameFromUrl(
        details?.initiator || details?.referrer || details?.firstPartyURL || ""
      ) || normalizeHostnameFromUrl(details?.url || "")
    );
  }

  async function getBlocker() {
    if (blockerPromise) {
      return blockerPromise;
    }

    blockerPromise = (async () => {
      if (typeof createBlocker === "function") {
        return createBlocker();
      }

      const { ElectronBlocker } = getAdblockerModule();
      const cachePath = getBlockerCacheFilePath();
      await fs.promises.mkdir(path.dirname(cachePath), { recursive: true });
      return ElectronBlocker.fromPrebuiltAdsAndTracking(fetchImpl || getDefaultFetchImpl(), {
        path: cachePath,
        read: (filePath: any) => fs.promises.readFile(filePath),
        write: (filePath: any, payload: any) => fs.promises.writeFile(filePath, payload),
      });
    })().catch((error) => {
      blockerPromise = null;
      throw error;
    });

    return blockerPromise;
  }

  async function getContentBlockingState(
    profileName = DEFAULT_PROFILE_NAME,
    currentUrl = ""
  ) {
    const normalizedProfile = normalizeProfile(profileName);
    await refreshProfile(normalizedProfile);
    const preferences = await loadPreferences(normalizedProfile);
    const hostname = normalizeHostnameFromUrl(currentUrl);
    const effectiveEnabled = resolveProfileEffectiveEnabled(normalizedProfile);
    const pausedForSite = hostname
      ? preferences.pausedHostnames.includes(hostname)
      : false;
    const siteBlockedRequestCount = getBlockedCount(normalizedProfile, hostname);
    return {
      success: true,
      profileName: normalizedProfile,
      hostname,
      effectiveEnabled,
      pausedForSite,
      activeOnSite: effectiveEnabled && !pausedForSite,
      siteBlockedRequestCount,
      reason: !effectiveEnabled
        ? "Content blocking is disabled for this profile."
        : pausedForSite
          ? "Content blocking is paused for this site."
          : "Content blocking is active for this site.",
    };
  }

  async function resolveBlockDecision(profileName: any, details: any) {
    if (!(await ensureProfileEffectiveEnabled(profileName))) {
      return { cancel: false };
    }

    const resourceType = normalizeText(details?.resourceType || "");
    if (resourceType && !BLOCKABLE_RESOURCE_TYPES.has(resourceType)) {
      return { cancel: false };
    }

    const contextHostname = resolveContextHostname(details);
    if (contextHostname) {
      const preferences = await loadPreferences(profileName);
      if (preferences.pausedHostnames.includes(contextHostname)) {
        return { cancel: false };
      }
    }

    const targetUrl = normalizeText(details?.url);
    if (!targetUrl || !/^https?:/i.test(targetUrl)) {
      return { cancel: false };
    }

    const blocker = await getBlocker();
    const { fromElectronDetails } = getAdblockerModule();
    const request = fromElectronDetails(details);
    if (
      blocker?.config?.guessRequestTypeFromUrl === true &&
      request?.type === "other" &&
      typeof request?.guessTypeOfRequest === "function"
    ) {
      request.guessTypeOfRequest();
    }
    if (typeof request?.isMainFrame === "function" && request.isMainFrame()) {
      return { cancel: false };
    }

    const { match, redirect } = blocker.match(request);
    if (!match && !redirect) {
      return { cancel: false };
    }

    incrementBlockedCount(profileName, contextHostname);
    if (redirect?.dataUrl) {
      return {
        cancel: false,
        redirectURL: redirect.dataUrl,
        matched: true,
      };
    }
    return { cancel: true, matched: true };
  }

  function attachSession(profileName: any, sessionHandle: any) {
    if (!sessionHandle || attachedSessions.has(sessionHandle)) {
      return;
    }
    attachedSessions.add(sessionHandle);

    const webRequest = sessionHandle.webRequest;
    if (!webRequest || typeof webRequest.onBeforeRequest !== "function") {
      logWarn(
        `[KAIT Desktop] Content blocking runtime skipped: session has no webRequest.onBeforeRequest for ${profileName}`
      );
      return;
    }

    webRequest.onBeforeRequest({ urls: ["<all_urls>"] }, (details: any, callback: any) => {
      Promise.resolve(resolveBlockDecision(profileName, details))
        .then((decision) => {
          if (decision.matched) {
            logInfo(
              `[KAIT Desktop] Content blocking matched ${details.resourceType || "request"}: ${details.url || ""}`
            );
          }
          callback(
            decision.redirectURL
              ? { cancel: false, redirectURL: decision.redirectURL }
              : { cancel: decision.cancel === true }
          );
        })
        .catch((error) => {
          logWarn("[KAIT Desktop] Content blocking request evaluation failed.", error);
          callback({ cancel: false });
        });
    });
  }

  function registerIpcHandlers(ipcMain: any, channels = BROWSER_IPC_CHANNELS) {
    ipcMain.handle(
      channels.getContentBlockingState,
      async (_event: any, profileName = DEFAULT_PROFILE_NAME, currentUrl = "") =>
        getContentBlockingState(profileName, currentUrl)
    );
    ipcMain.handle(
      channels.setContentBlockingSitePreference,
      async (_event: any, profileName = DEFAULT_PROFILE_NAME, hostname = "", mode = "resume") =>
        updateSitePreference(profileName, hostname, mode)
    );
  }

  async function start() {
    removeRuntimeResolver =
      managedExtensionRegistryService.setRuntimeStateResolver(getRuntimeSnapshot);
    removeRegistryListener =
      managedExtensionRegistryService.onRegistryStateChanged(
        (profileName: any, snapshot: any) => {
          void refreshProfile(profileName, snapshot).catch((error) => {
            logWarn(
              `[KAIT Desktop] Failed to refresh content blocking runtime for ${profileName}.`,
              error
            );
          });
        }
      );
    removeBootstrapHandler =
      browserProfileService.registerSessionBootstrapHandler(
        async ({ profileName, session }: { profileName: any; session: any }) => {
          attachSession(profileName, session);
          void refreshProfile(profileName).catch((error) => {
            logWarn(
              `[KAIT Desktop] Failed to refresh content blocking runtime for ${profileName}.`,
              error
            );
          });
        }
      );
  }

  function dispose() {
    removeBootstrapHandler?.();
    removeBootstrapHandler = null;
    removeRegistryListener?.();
    removeRegistryListener = null;
    removeRuntimeResolver?.();
    removeRuntimeResolver = null;
    profileState.clear();
    preferencesCache.clear();
    blockedCounts.clear();
    blockerPromise = null;
  }

  return {
    BLOCKABLE_RESOURCE_TYPES,
    CONTENT_BLOCKING_EXTENSION_ID,
    CONTENT_BLOCKING_PREFERENCES_VERSION,
    dispose,
    getBlockerCacheFilePath,
    getContentBlockingState,
    getPreferencesFilePath,
    getRuntimeSnapshot,
    refreshProfile,
    registerIpcHandlers,
    resolveBlockDecision,
    start,
    updateSitePreference,
  };
}

module.exports = {
  BLOCKABLE_RESOURCE_TYPES,
  CONTENT_BLOCKING_EXTENSION_ID,
  CONTENT_BLOCKING_PREFERENCES_VERSION,
  createContentBlockingRuntimeService,
};
