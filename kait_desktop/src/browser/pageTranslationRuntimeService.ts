const { BROWSER_IPC_CHANNELS } = require("./ipcChannels");
const { DEFAULT_PROFILE_NAME, normalizeProfileName } = require("./profileService");

const PAGE_TRANSLATION_EXTENSION_ID = "page_translation";
const PAGE_TRANSLATION_PREFERENCES_VERSION = 1;
const DEFAULT_TARGET_LANGUAGE = "ko";
const AUTO_TRANSLATABLE_PROTOCOLS = new Set(["http:", "https:"]);
const PAGE_TRANSLATION_GUEST_BRIDGE_CHANNEL =
  BROWSER_IPC_CHANNELS.pageTranslationGuestBridge ||
  "browser-page-translation-guest-bridge";
const SUPPORTED_TRANSLATION_ACTIONS = new Set([
  "translateHTML",
  "translateText",
  "translateSingleText",
  "removeTranslationsWithError",
]);

type PageTranslationRuntimeServiceOptions = {
  app: any;
  browserProfileService: any;
  managedExtensionRegistryService: any;
  fs: any;
  path: any;
  env?: Record<string, string | undefined>;
  logger?: any;
  createTranslationBackend?: any;
};

function normalizeText(value: any) {
  return String(value ?? "").trim();
}

function normalizeLanguageCode(value: any, fallback = "") {
  const normalized = normalizeText(value).toLowerCase().replace(/_/g, "-");
  if (!normalized) return fallback;
  const [primary] = normalized.split("-");
  return primary || fallback;
}

function extractTargetLanguage(appInstance: any, env: any) {
  const envTarget = normalizeLanguageCode(
    env?.["KAIT_DESKTOP_TRANSLATION_TARGET_LANG"],
    ""
  );
  if (envTarget) return envTarget;
  try {
    return normalizeLanguageCode(
      appInstance?.getLocale?.(),
      DEFAULT_TARGET_LANGUAGE
    );
  } catch {
    return DEFAULT_TARGET_LANGUAGE;
  }
}

function isGoogleTranslateServiceHostname(hostname: string) {
  const normalized = normalizeText(hostname).toLowerCase().replace(/^www\./, "");
  return (
    normalized === "translate.google.com" ||
    normalized.endsWith(".translate.google.com") ||
    /^translate\.google\.[a-z.]+$/.test(normalized) ||
    normalized === "translate.googleusercontent.com" ||
    normalized.endsWith(".translate.googleusercontent.com")
  );
}

function isTranslationServiceUrl(rawUrl: any) {
  try {
    const parsed = new URL(rawUrl);
    return isGoogleTranslateServiceHostname(parsed.hostname);
  } catch {
    return false;
  }
}

function isTranslatableUrl(rawUrl: any) {
  try {
    const parsed = new URL(rawUrl);
    return AUTO_TRANSLATABLE_PROTOCOLS.has(parsed.protocol) && !isTranslationServiceUrl(rawUrl);
  } catch {
    return false;
  }
}

function inferLanguageFromBodyText(text: any) {
  const sample = normalizeText(text).slice(0, 4000);
  if (!sample) return "";
  if (/[\uac00-\ud7af]/.test(sample)) return "ko";
  if (/[\u3040-\u30ff]/.test(sample)) return "ja";
  if (/[\u4e00-\u9fff]/.test(sample)) return "zh";
  if (/[а-яё]/i.test(sample)) return "ru";
  if (/[a-z]/i.test(sample)) return "en";
  return "";
}

function resolveDetectedLanguage(payload: any) {
  const candidates = [
    payload?.docLang,
    payload?.metaContentLanguage,
    payload?.ogLocale,
  ];
  for (const candidate of candidates) {
    const normalized = normalizeLanguageCode(candidate, "");
    if (normalized) {
      return normalized;
    }
  }
  return inferLanguageFromBodyText(payload?.bodyText);
}

let cachedTranslationBackendFactory: any = null;

function getDefaultTranslationBackendFactory() {
  if (!cachedTranslationBackendFactory) {
    cachedTranslationBackendFactory =
      require("./twpTranslationBackend").createTWPTranslationBackend;
  }
  return cachedTranslationBackendFactory;
}

function createPageTranslationRuntimeService({
  app,
  browserProfileService,
  managedExtensionRegistryService,
  fs,
  path,
  env = process.env,
  logger = console,
  createTranslationBackend = null,
}: PageTranslationRuntimeServiceOptions = {} as PageTranslationRuntimeServiceOptions) {
  if (!app || typeof app.on !== "function") {
    throw new Error("createPageTranslationRuntimeService requires Electron app");
  }
  if (
    !browserProfileService ||
    typeof browserProfileService.resolveProfileNameForSession !== "function"
  ) {
    throw new Error(
      "createPageTranslationRuntimeService requires browserProfileService.resolveProfileNameForSession"
    );
  }
  if (
    !managedExtensionRegistryService ||
    typeof managedExtensionRegistryService.listManagedExtensions !== "function"
  ) {
    throw new Error(
      "createPageTranslationRuntimeService requires managedExtensionRegistryService.listManagedExtensions"
    );
  }
  if (!fs || !fs.promises || !path) {
    throw new Error("createPageTranslationRuntimeService requires fs/path dependencies");
  }

  const profileState = new Map<string, { effectiveEnabled: boolean }>();
  const preferencesCache = new Map<string, any>();
  const targetLanguage = extractTargetLanguage(app, env);
  let translationBackend: any = null;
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

  function getTranslationBackend() {
    if (!translationBackend) {
      const translationBackendFactory =
        typeof createTranslationBackend === "function"
          ? createTranslationBackend
          : getDefaultTranslationBackendFactory();
      translationBackend = translationBackendFactory({
        fs,
        path,
        logger,
        targetLanguage,
      });
    }
    return translationBackend;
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

  function normalizeHostname(rawUrl: any) {
    try {
      return normalizeText(new URL(rawUrl).hostname).toLowerCase();
    } catch {
      return "";
    }
  }

  function getPreferencesFilePath(profileName = DEFAULT_PROFILE_NAME) {
    return path.join(
      browserProfileService.getProfileDir(profileName),
      "page_translation_preferences.json"
    );
  }

  function createDefaultPreferences(profileName = DEFAULT_PROFILE_NAME) {
    return {
      version: PAGE_TRANSLATION_PREFERENCES_VERSION,
      profileName: normalizeProfile(profileName),
      alwaysTranslateHostnames: [],
      neverTranslateHostnames: [],
      updatedAt: new Date().toISOString(),
    };
  }

  function normalizePreferences(rawPreferences: any, profileName = DEFAULT_PROFILE_NAME) {
    const fallback = createDefaultPreferences(profileName);
    const source =
      rawPreferences && typeof rawPreferences === "object" ? rawPreferences : {};
    const normalizeList = (value: any) => {
      if (!Array.isArray(value)) return [];
      return Array.from(
        new Set(
          value
            .map((entry) => normalizeText(entry).toLowerCase())
            .filter(Boolean)
        )
      ).sort();
    };
    return {
      version: PAGE_TRANSLATION_PREFERENCES_VERSION,
      profileName: normalizeProfile(source.profileName || profileName),
      alwaysTranslateHostnames: normalizeList(source.alwaysTranslateHostnames),
      neverTranslateHostnames: normalizeList(source.neverTranslateHostnames),
      updatedAt:
        typeof source.updatedAt === "string" &&
        !Number.isNaN(Date.parse(source.updatedAt))
          ? new Date(source.updatedAt).toISOString()
          : fallback.updatedAt,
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
          `[KAIT Desktop] Failed to load page translation preferences for ${normalizedProfile}.`,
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
    mode = "default"
  ) {
    const normalizedProfile = normalizeProfile(profileName);
    const normalizedHostname = normalizeText(hostname).toLowerCase();
    if (!normalizedHostname) {
      return {
        success: false,
        error: "Hostname is required for page translation site preferences.",
      };
    }
    const preferences = await loadPreferences(normalizedProfile);
    const nextAlways = new Set(preferences.alwaysTranslateHostnames);
    const nextNever = new Set(preferences.neverTranslateHostnames);
    nextAlways.delete(normalizedHostname);
    nextNever.delete(normalizedHostname);
    if (mode === "always") nextAlways.add(normalizedHostname);
    if (mode === "never") nextNever.add(normalizedHostname);
    const updated = await persistPreferences(normalizedProfile, {
      ...preferences,
      alwaysTranslateHostnames: Array.from(nextAlways),
      neverTranslateHostnames: Array.from(nextNever),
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

  function getRuntimeSnapshot(profileName: any, extensionId: any) {
    if (normalizeText(extensionId) !== PAGE_TRANSLATION_EXTENSION_ID) {
      return null;
    }
    const effectiveEnabled = resolveProfileEffectiveEnabled(profileName);
    if (effectiveEnabled) {
      return {
        runtimeStatus: "active",
        runtimeReason: `TWP-based page translation runtime is active (target: ${targetLanguage}).`,
      };
    }
    return {
      runtimeStatus: "installed",
      runtimeReason: `TWP-based page translation runtime is installed (target: ${targetLanguage}).`,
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
    const translationItem = items.find(
      (item: any) => item && item.id === PAGE_TRANSLATION_EXTENSION_ID
    );
    setProfileEffectiveEnabled(
      normalizedProfile,
      translationItem?.effectiveEnabled === true
    );
  }

  async function getPageTranslationState(
    profileName = DEFAULT_PROFILE_NAME,
    currentUrl = ""
  ) {
    const normalizedProfile = normalizeProfile(profileName);
    await refreshProfile(normalizedProfile);
    const effectiveEnabled = resolveProfileEffectiveEnabled(normalizedProfile);
    const preferences = await loadPreferences(normalizedProfile);
    const normalizedUrl = normalizeText(currentUrl);
    const translationServicePage = isTranslationServiceUrl(normalizedUrl);
    const translatable = isTranslatableUrl(normalizedUrl);
    const hostname = normalizeHostname(normalizedUrl);
    const alwaysTranslate = hostname
      ? preferences.alwaysTranslateHostnames.includes(hostname)
      : false;
    const neverTranslate = hostname
      ? preferences.neverTranslateHostnames.includes(hostname)
      : false;
    const canTranslate = effectiveEnabled && translatable && !neverTranslate;
    return {
      success: true,
      profileName: normalizedProfile,
      effectiveEnabled,
      translated: false,
      targetLanguage,
      currentUrl: normalizedUrl,
      originalUrl: null,
      translatedUrl: null,
      hostname,
      alwaysTranslate,
      neverTranslate,
      canTranslate,
      canRestore: false,
      reason: !effectiveEnabled
        ? "Page translation is disabled for this profile."
        : translationServicePage
          ? "This translation service page is already a translation UI and is not injected by the managed runtime."
          : !translatable
            ? "This page cannot be translated by the managed runtime."
            : neverTranslate
              ? "Translation is disabled for this site."
              : alwaysTranslate
                ? `This site is set to always translate to ${targetLanguage}.`
                : `Ready to translate this page to ${targetLanguage}.`,
    };
  }

  async function translatePage(
    profileName = DEFAULT_PROFILE_NAME,
    currentUrl = ""
  ) {
    const state = await getPageTranslationState(profileName, currentUrl);
    if (!state.success) return state;
    if (!state.canTranslate) {
      return {
        success: false,
        error: state.reason || "This page cannot be translated.",
      };
    }
    return {
      success: true,
      profileName: state.profileName,
      url: normalizeText(currentUrl),
      targetLanguage,
      translated: false,
    };
  }

  async function restoreTranslatedPage(
    _profileName = DEFAULT_PROFILE_NAME,
    currentUrl = ""
  ) {
    return {
      success: true,
      url: normalizeText(currentUrl),
      translated: false,
    };
  }

  async function runGuestBridgeRequest(sender: any, request: any) {
    const normalizedRequest =
      request && typeof request === "object" ? request : {};
    const action = normalizeText(normalizedRequest.action);
    if (!SUPPORTED_TRANSLATION_ACTIONS.has(action)) {
      return null;
    }

    const profileName = normalizeProfile(
      browserProfileService.resolveProfileNameForSession(sender?.session)
    );
    await refreshProfile(profileName);
    if (!resolveProfileEffectiveEnabled(profileName)) {
      return null;
    }

    try {
      const response = await getTranslationBackend().dispatch(normalizedRequest, {
        tab: {
          incognito: false,
          url: typeof sender?.getURL === "function" ? sender.getURL() : "",
        },
      });
      return response;
    } catch (error) {
      logWarn("[KAIT Desktop] Page translation guest bridge request failed.", error);
      return null;
    }
  }

  function registerIpcHandlers(ipcMain: any, channels = BROWSER_IPC_CHANNELS) {
    ipcMain.handle(
      channels.getPageTranslationState,
      async (_event: any, profileName = DEFAULT_PROFILE_NAME, currentUrl = "") =>
        getPageTranslationState(profileName, currentUrl)
    );
    ipcMain.handle(
      channels.translatePage,
      async (_event: any, profileName = DEFAULT_PROFILE_NAME, currentUrl = "") =>
        translatePage(profileName, currentUrl)
    );
    ipcMain.handle(
      channels.restoreTranslatedPage,
      async (_event: any, profileName = DEFAULT_PROFILE_NAME, currentUrl = "") =>
        restoreTranslatedPage(profileName, currentUrl)
    );
    ipcMain.handle(
      channels.setPageTranslationSitePreference,
      async (_event: any, profileName = DEFAULT_PROFILE_NAME, hostname = "", mode = "default") =>
        updateSitePreference(profileName, hostname, mode)
    );
    ipcMain.handle(
      channels.pageTranslationGuestBridge || PAGE_TRANSLATION_GUEST_BRIDGE_CHANNEL,
      async (event: any, request: any) => runGuestBridgeRequest(event?.sender, request)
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
              `[KAIT Desktop] Failed to refresh page translation runtime for ${profileName}.`,
              error
            );
          });
        }
      );

    logInfo(
      `[KAIT Desktop] Page translation runtime initialized with TWP backend (target: ${targetLanguage}).`
    );
  }

  function dispose() {
    removeRegistryListener?.();
    removeRegistryListener = null;
    removeRuntimeResolver?.();
    removeRuntimeResolver = null;
    translationBackend?.dispose?.();
    translationBackend = null;
  }

  return {
    DEFAULT_TARGET_LANGUAGE,
    PAGE_TRANSLATION_EXTENSION_ID,
    PAGE_TRANSLATION_GUEST_BRIDGE_CHANNEL,
    PAGE_TRANSLATION_PREFERENCES_VERSION,
    dispose,
    getPageTranslationState,
    getPreferencesFilePath,
    getRuntimeSnapshot,
    refreshProfile,
    registerIpcHandlers,
    resolveDetectedLanguage,
    restoreTranslatedPage,
    runGuestBridgeRequest,
    start,
    translatePage,
    updateSitePreference,
  };
}

module.exports = {
  DEFAULT_TARGET_LANGUAGE,
  PAGE_TRANSLATION_EXTENSION_ID,
  PAGE_TRANSLATION_GUEST_BRIDGE_CHANNEL,
  PAGE_TRANSLATION_PREFERENCES_VERSION,
  createPageTranslationRuntimeService,
  isTranslatableUrl,
  isTranslationServiceUrl,
  resolveDetectedLanguage,
};
