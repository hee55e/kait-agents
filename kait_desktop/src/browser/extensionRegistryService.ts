const { BROWSER_IPC_CHANNELS } = require("./ipcChannels");
const { DEFAULT_PROFILE_NAME, normalizeProfileName } = require("./profileService");

type RegistryServiceOptions = {
  browserProfileService: any;
  fs: any;
  path: any;
  now?: () => number;
  logger?: any;
};

const MANAGED_EXTENSION_REGISTRY_VERSION = 1;
const PROFILE_CATEGORY_AUTHENTICATED = "authenticated";
const PROFILE_CATEGORY_RESEARCH = "research";

const MANAGED_EXTENSION_CATALOG = Object.freeze([
  Object.freeze({
    id: "content_blocking",
    title: "Content Blocking",
    description: "Reduce ads and distractions once a managed blocker runtime is installed.",
    capability: "content_blocking",
    runtimeStatus: "planned",
  }),
  Object.freeze({
    id: "page_translation",
    title: "Page Translation",
    description: "Translate foreign-language pages once a managed translation runtime is installed.",
    capability: "translation",
    runtimeStatus: "planned",
  }),
]);

const MANAGED_EXTENSION_IDS: Set<string> = new Set(MANAGED_EXTENSION_CATALOG.map((entry) => entry.id));

function nowIso(nowFn = Date.now) {
  return new Date(nowFn()).toISOString();
}

function normalizeText(value: any) {
  return String(value ?? "").trim();
}

function normalizeProfileCategory(value: any, fallback = PROFILE_CATEGORY_AUTHENTICATED) {
  const normalized = normalizeText(value).toLowerCase();
  if (normalized === PROFILE_CATEGORY_AUTHENTICATED) return PROFILE_CATEGORY_AUTHENTICATED;
  if (normalized === PROFILE_CATEGORY_RESEARCH) return PROFILE_CATEGORY_RESEARCH;
  return fallback;
}

function createDefaultRegistryEntry(id: any, nowFn = Date.now) {
  const stamp = nowIso(nowFn);
  return {
    id,
    requestedEnabled: false,
    updatedAt: stamp,
  };
}

function createDefaultRegistryState(profileName = DEFAULT_PROFILE_NAME, nowFn = Date.now) {
  const stamp = nowIso(nowFn);
  const normalizedProfile = normalizeProfileName(profileName);
  const entries: Record<string, any> = {};
  for (const extension of MANAGED_EXTENSION_CATALOG) {
    entries[extension.id] = createDefaultRegistryEntry(extension.id, nowFn);
  }

  return {
    version: MANAGED_EXTENSION_REGISTRY_VERSION,
    updatedAt: stamp,
    profileName: normalizedProfile,
    profileCategory: PROFILE_CATEGORY_AUTHENTICATED,
    entries,
  };
}

function normalizeRegistryState(rawState: any, profileName = DEFAULT_PROFILE_NAME, nowFn = Date.now) {
  const defaultState = createDefaultRegistryState(profileName, nowFn);
  if (!rawState || typeof rawState !== "object") return defaultState;

  const sourceEntries =
    rawState.entries && typeof rawState.entries === "object" ? rawState.entries : {};
  const entries: Record<string, any> = {};
  for (const extension of MANAGED_EXTENSION_CATALOG) {
    const rawEntry = sourceEntries[extension.id];
    entries[extension.id] = {
      id: extension.id,
      requestedEnabled: Boolean(rawEntry && rawEntry.requestedEnabled === true),
      updatedAt:
        rawEntry && typeof rawEntry.updatedAt === "string" && !Number.isNaN(Date.parse(rawEntry.updatedAt))
          ? new Date(rawEntry.updatedAt).toISOString()
          : defaultState.updatedAt,
    };
  }

  return {
    version: MANAGED_EXTENSION_REGISTRY_VERSION,
    updatedAt:
      typeof rawState.updatedAt === "string" && !Number.isNaN(Date.parse(rawState.updatedAt))
        ? new Date(rawState.updatedAt).toISOString()
        : defaultState.updatedAt,
    profileName: normalizeProfileName(rawState.profileName || profileName),
    profileCategory: normalizeProfileCategory(rawState.profileCategory, defaultState.profileCategory),
    entries,
  };
}

async function writeJsonAtomic(fsImpl: any, filePath: any, payload: any) {
  const tempPath = `${filePath}.${process.pid}.${Date.now()}.tmp`;
  await fsImpl.promises.writeFile(tempPath, payload, "utf8");
  try {
    await fsImpl.promises.rename(tempPath, filePath);
  } catch (renameError) {
    await fsImpl.promises.copyFile(tempPath, filePath);
    await fsImpl.promises.unlink(tempPath).catch(() => {});
    if (renameError && (renameError as NodeJS.ErrnoException).code && (renameError as NodeJS.ErrnoException).code !== "EXDEV") {
      return;
    }
  }
}

function createManagedExtensionRegistryService({
  browserProfileService,
  fs,
  path,
  now = Date.now,
  logger = console,
}: RegistryServiceOptions = {} as RegistryServiceOptions) {
  if (!browserProfileService || typeof browserProfileService.getProfileDir !== "function") {
    throw new Error("createManagedExtensionRegistryService requires browserProfileService.getProfileDir");
  }
  if (!fs || !fs.promises || !path) {
    throw new Error("createManagedExtensionRegistryService requires fs/path dependencies");
  }

  const runtimeStateResolvers = new Set<any>();
  const registryStateListeners = new Set<any>();
  const registryStateCache = new Map<string, any>();
  const registryStateLoadPromises = new Map<string, Promise<any>>();

  function logWarn(message: any, error: any) {
    if (!logger || typeof logger.warn !== "function") return;
    if (error) {
      logger.warn(message, error);
      return;
    }
    logger.warn(message);
  }

  function getExtensionsFilePath(profileName = DEFAULT_PROFILE_NAME) {
    return path.join(browserProfileService.getProfileDir(profileName), "extensions.json");
  }

  function getNormalizedProfileKey(profileName = DEFAULT_PROFILE_NAME) {
    // The registry cache key must match the extensions.json directory on disk, which follows
    // the signed-in account. Otherwise a cached registry from the previous account would
    // answer for the newly signed-in one.
    if (typeof browserProfileService.resolveProfileName === "function") {
      return browserProfileService.resolveProfileName(profileName);
    }
    return normalizeProfileName(profileName);
  }

  function resolveRuntimeSnapshot(profileName: any, extensionId: any) {
    for (const resolver of runtimeStateResolvers) {
      try {
        const result = resolver(profileName, extensionId);
        if (result && typeof result === "object") {
          return result;
        }
      } catch (error) {
        logWarn(`[KAIT Desktop] Managed extension runtime resolver failed for ${extensionId}.`, error);
      }
    }
    return null;
  }

  function buildRegistrySnapshot(profileName: any, state: any) {
    const normalizedProfile = normalizeProfileName(profileName);
    const profileCategory = normalizeProfileCategory(state.profileCategory);
    const policyLocked = false;

    return {
      version: MANAGED_EXTENSION_REGISTRY_VERSION,
      updatedAt: state.updatedAt,
      profileName: normalizedProfile,
      profileCategory,
      policy: {
        managedExtensionsAllowed: true,
        defaultDisabled: true,
        summary:
          profileCategory === PROFILE_CATEGORY_AUTHENTICATED
            ? "Managed runtimes can run in authenticated profiles."
            : "Managed runtimes can run in this profile.",
      },
      items: MANAGED_EXTENSION_CATALOG.map((extension) => {
        const entry = state.entries[extension.id] || createDefaultRegistryEntry(extension.id, now);
        const requestedEnabled = Boolean(entry.requestedEnabled);
        const runtimeSnapshot = resolveRuntimeSnapshot(normalizedProfile, extension.id);
        const rawRuntimeStatus = normalizeText(runtimeSnapshot?.runtimeStatus) || extension.runtimeStatus;
        const runtimeAvailable = rawRuntimeStatus !== "planned" && rawRuntimeStatus !== "unavailable";
        const effectiveEnabled = requestedEnabled && !policyLocked && runtimeAvailable;
        const runtimeStatus = effectiveEnabled && rawRuntimeStatus === "installed" ? "active" : rawRuntimeStatus;
        const runtimeReason =
          runtimeSnapshot && Object.prototype.hasOwnProperty.call(runtimeSnapshot, "runtimeReason")
            ? runtimeSnapshot.runtimeReason
            : runtimeStatus === "planned"
              ? "Registry only. Runtime integration has not been installed yet."
              : effectiveEnabled
                ? "Runtime is enabled for this profile."
                : null;
        return {
          id: extension.id,
          title: extension.title,
          description: extension.description,
          capability: extension.capability,
          runtimeStatus,
          requestedEnabled,
          effectiveEnabled,
          policyLocked,
          policyReason: null,
          runtimeReason,
          updatedAt: entry.updatedAt,
        };
      }),
    };
  }

  async function loadRegistryState(profileName = DEFAULT_PROFILE_NAME) {
    const normalizedProfile = getNormalizedProfileKey(profileName);
    if (registryStateCache.has(normalizedProfile)) {
      return registryStateCache.get(normalizedProfile);
    }
    if (registryStateLoadPromises.has(normalizedProfile)) {
      return registryStateLoadPromises.get(normalizedProfile);
    }

    const loadPromise = (async () => {
      const filePath = getExtensionsFilePath(normalizedProfile);
      await fs.promises.mkdir(path.dirname(filePath), { recursive: true });

      try {
        const raw = await fs.promises.readFile(filePath, "utf8");
        const state = normalizeRegistryState(JSON.parse(raw), normalizedProfile, now);
        registryStateCache.set(normalizedProfile, state);
        return state;
      } catch (error) {
        if (error && (error as NodeJS.ErrnoException).code !== "ENOENT") {
          logWarn("[KAIT Desktop] Failed to read managed extensions registry. Recreating default state.", error);
        }
      }

      const defaultState = createDefaultRegistryState(normalizedProfile, now);
      await writeJsonAtomic(fs, filePath, `${JSON.stringify(defaultState, null, 2)}\n`);
      registryStateCache.set(normalizedProfile, defaultState);
      return defaultState;
    })().finally(() => {
      registryStateLoadPromises.delete(normalizedProfile);
    });

    registryStateLoadPromises.set(normalizedProfile, loadPromise);
    return loadPromise;
  }

  async function persistRegistryState(profileName = DEFAULT_PROFILE_NAME, nextState: any) {
    const normalizedProfile = getNormalizedProfileKey(profileName);
    const normalizedState = normalizeRegistryState(nextState, normalizedProfile, now);
    normalizedState.updatedAt = nowIso(now);
    const filePath = getExtensionsFilePath(normalizedProfile);
    await fs.promises.mkdir(path.dirname(filePath), { recursive: true });
    await writeJsonAtomic(fs, filePath, `${JSON.stringify(normalizedState, null, 2)}\n`);
    registryStateCache.set(normalizedProfile, normalizedState);
    return normalizedState;
  }

  async function listManagedExtensions(profileName = DEFAULT_PROFILE_NAME) {
    try {
      const state = await loadRegistryState(profileName);
      return {
        success: true,
        profileName: normalizeProfileName(profileName),
        state: buildRegistrySnapshot(profileName, state),
      };
    } catch (error) {
      return { success: false, error: (error as Error)?.message || String(error) };
    }
  }

  function notifyRegistryStateChanged(profileName: any, snapshot: any) {
    for (const listener of registryStateListeners) {
      try {
        listener(profileName, snapshot);
      } catch (error) {
        logWarn(`[KAIT Desktop] Managed extension registry listener failed for ${profileName}.`, error);
      }
    }
  }

  async function mutateRegistry(profileName: any, mutator: (draft: any) => Promise<any>) {
    const normalizedProfile = normalizeProfileName(profileName);
    const draft = await loadRegistryState(normalizedProfile);
    const result = await mutator(draft);
    const state = await persistRegistryState(normalizedProfile, draft);
    const snapshot = buildRegistrySnapshot(normalizedProfile, state);
    notifyRegistryStateChanged(normalizedProfile, snapshot);
    return {
      success: true,
      profileName: normalizedProfile,
      state: snapshot,
      ...result,
    };
  }

  async function setProfileCategory(profileName = DEFAULT_PROFILE_NAME, nextCategory: any) {
    try {
      return await mutateRegistry(profileName, async (draft) => {
        draft.profileCategory = normalizeProfileCategory(nextCategory, draft.profileCategory);
        return { profileCategory: draft.profileCategory };
      });
    } catch (error) {
      return { success: false, error: (error as Error)?.message || String(error) };
    }
  }

  async function updateManagedExtension(profileName = DEFAULT_PROFILE_NAME, extensionId: any, patch: any = {}) {
    try {
      return await mutateRegistry(profileName, async (draft) => {
        const normalizedId = normalizeText(extensionId || patch.extensionId || patch.id);
        if (!normalizedId) throw new Error("Managed extension id is required");
        if (!MANAGED_EXTENSION_IDS.has(normalizedId)) {
          throw new Error(`Unknown managed extension: ${normalizedId}`);
        }

        const current = draft.entries[normalizedId] || createDefaultRegistryEntry(normalizedId, now);
        if (Object.prototype.hasOwnProperty.call(patch, "requestedEnabled")) {
          current.requestedEnabled = patch.requestedEnabled === true;
        }
        current.updatedAt = nowIso(now);
        draft.entries[normalizedId] = current;
        return { item: current };
      });
    } catch (error) {
      return { success: false, error: (error as Error)?.message || String(error) };
    }
  }

  function registerIpcHandlers(ipcMain: any, channels = BROWSER_IPC_CHANNELS) {
    ipcMain.handle(channels.listManagedExtensions, async (_event: any, profileName = DEFAULT_PROFILE_NAME) =>
      listManagedExtensions(profileName)
    );
    ipcMain.handle(channels.setManagedExtensionProfileCategory, async (_event: any, profileName = DEFAULT_PROFILE_NAME, nextCategory: any) =>
      setProfileCategory(profileName, nextCategory)
    );
    ipcMain.handle(channels.updateManagedExtension, async (_event: any, profileName = DEFAULT_PROFILE_NAME, extensionId: any, patch = {}) =>
      updateManagedExtension(profileName, extensionId, patch)
    );
  }

  function onRegistryStateChanged(listener: any) {
    if (typeof listener !== "function") {
      throw new Error("Managed extension registry listener must be a function");
    }
    registryStateListeners.add(listener);
    return () => {
      registryStateListeners.delete(listener);
    };
  }

  function setRuntimeStateResolver(resolver: any) {
    if (typeof resolver !== "function") {
      throw new Error("Managed extension runtime resolver must be a function");
    }
    runtimeStateResolvers.add(resolver);
    return () => {
      runtimeStateResolvers.delete(resolver);
    };
  }

  return {
    getExtensionsFilePath,
    listManagedExtensions,
    loadRegistryState,
    onRegistryStateChanged,
    persistRegistryState,
    registerIpcHandlers,
    setProfileCategory,
    setRuntimeStateResolver,
    updateManagedExtension,
  };
}

module.exports = {
  MANAGED_EXTENSION_CATALOG,
  MANAGED_EXTENSION_REGISTRY_VERSION,
  PROFILE_CATEGORY_AUTHENTICATED,
  PROFILE_CATEGORY_RESEARCH,
  createDefaultRegistryState,
  createManagedExtensionRegistryService,
  normalizeProfileCategory,
  normalizeRegistryState,
};
