// Site permissions.
//
// No permission handler existed before this service, so every site silently got
// Electron's default behaviour with nothing the user could inspect or change. This
// adds the handler pair plus a per-profile allow/block store so the settings surface
// can show and edit real state instead of a decorative list.
const PERMISSIONS_VERSION = 1;
const PERMISSIONS_FILENAME = "site_permissions.json";

// The permissions worth exposing: they are the ones users actually look for in
// Chrome and Edge settings. Anything not listed keeps Electron's default behaviour.
const PERMISSION_CATALOG = Object.freeze([
  {
    id: "notifications",
    electronPermissions: ["notifications"],
    label: "Notifications",
    description: "Sites can send desktop notifications",
  },
  {
    id: "geolocation",
    electronPermissions: ["geolocation"],
    label: "Location",
    description: "Sites can ask for your location",
  },
  {
    id: "camera",
    electronPermissions: ["media"],
    mediaType: "video",
    label: "Camera",
    description: "Sites can use your camera",
  },
  {
    id: "microphone",
    electronPermissions: ["media"],
    mediaType: "audio",
    label: "Microphone",
    description: "Sites can use your microphone",
  },
  {
    id: "clipboard",
    electronPermissions: ["clipboard-read", "clipboard-sanitized-write"],
    label: "Clipboard",
    description: "Sites can read what you copy",
  },
  {
    id: "midi",
    electronPermissions: ["midi", "midiSysex"],
    label: "MIDI devices",
    description: "Sites can use MIDI instruments",
  },
  {
    id: "fullscreen",
    electronPermissions: ["fullscreen"],
    label: "Fullscreen",
    description: "Sites can enter fullscreen",
  },
  {
    id: "pointerLock",
    electronPermissions: ["pointerLock"],
    label: "Pointer lock",
    description: "Sites can capture your mouse pointer",
  },
]);

const PERMISSION_DECISIONS = Object.freeze(["ask", "allow", "block"]);

function normalizeText(value: any) {
  return typeof value === "string" ? value.trim() : "";
}

function nowIso(nowFn = Date.now) {
  return new Date(nowFn()).toISOString();
}

function normalizeOrigin(value: any) {
  const raw = normalizeText(value);
  if (!raw) return "";
  try {
    const parsed = new URL(raw);
    if (!/^https?:$/.test(parsed.protocol)) return "";
    return parsed.origin;
  } catch {
    return "";
  }
}

function normalizeDecision(value: any, fallback = "ask") {
  const raw = normalizeText(value);
  return PERMISSION_DECISIONS.includes(raw) ? raw : fallback;
}

function createDefaultPermissionsState() {
  const defaults: Record<string, string> = {};
  for (const entry of PERMISSION_CATALOG) defaults[entry.id] = "ask";
  return { version: PERMISSIONS_VERSION, defaults, sites: {} as Record<string, Record<string, string>>, updatedAt: nowIso() };
}

function normalizePermissionsState(rawState: any) {
  const fallback = createDefaultPermissionsState();
  if (!rawState || typeof rawState !== "object") return fallback;

  const defaults = { ...fallback.defaults };
  if (rawState.defaults && typeof rawState.defaults === "object") {
    for (const entry of PERMISSION_CATALOG) {
      if (entry.id in rawState.defaults) {
        defaults[entry.id] = normalizeDecision(rawState.defaults[entry.id], defaults[entry.id]);
      }
    }
  }

  const sites: Record<string, Record<string, string>> = {};
  const rawSites = rawState.sites && typeof rawState.sites === "object" ? rawState.sites : {};
  for (const [rawOrigin, rawPermissions] of Object.entries(rawSites)) {
    const origin = normalizeOrigin(rawOrigin);
    if (!origin || !rawPermissions || typeof rawPermissions !== "object") continue;
    const permissions: Record<string, string> = {};
    for (const entry of PERMISSION_CATALOG) {
      if ((rawPermissions as any)[entry.id]) {
        permissions[entry.id] = normalizeDecision((rawPermissions as any)[entry.id], "ask");
      }
    }
    if (Object.keys(permissions).length > 0) sites[origin] = permissions;
  }

  return {
    version: PERMISSIONS_VERSION,
    defaults,
    sites,
    updatedAt: normalizeText(rawState.updatedAt) || nowIso(),
  };
}

async function writeJsonAtomic(fsImpl: any, filePath: any, payload: any) {
  const tempPath = `${filePath}.${process.pid}.${Date.now()}.tmp`;
  await fsImpl.promises.writeFile(tempPath, payload, "utf8");
  await fsImpl.promises.rename(tempPath, filePath);
}

function createBrowserPermissionsService({
  browserProfileService,
  fs,
  path,
  logger = console,
  now = Date.now,
}: any) {
  if (!browserProfileService) {
    throw new Error("Browser permissions service requires a browser profile service");
  }

  const stateCache = new Map();
  const attachedSessions = new Set();

  function resolveProfile(profileName: any) {
    if (typeof browserProfileService.resolveProfileName === "function") {
      return browserProfileService.resolveProfileName(profileName);
    }
    return normalizeText(profileName) || "default";
  }

  function getPermissionsFilePath(profileName: any = "default") {
    return path.join(browserProfileService.getProfileDir(resolveProfile(profileName)), PERMISSIONS_FILENAME);
  }

  async function loadPermissionsState(profileName: any = "default") {
    const profile = resolveProfile(profileName);
    if (stateCache.has(profile)) return stateCache.get(profile);
    const filePath = getPermissionsFilePath(profile);
    try {
      await fs.promises.mkdir(path.dirname(filePath), { recursive: true });
      const raw = await fs.promises.readFile(filePath, "utf8");
      const state = normalizePermissionsState(JSON.parse(raw));
      stateCache.set(profile, state);
      return state;
    } catch (error) {
      if (error && (error as any).code !== "ENOENT") {
        logger.warn?.("[KAIT Desktop] Failed to read site permissions, starting from defaults.", error);
      }
    }
    const empty = createDefaultPermissionsState();
    stateCache.set(profile, empty);
    return empty;
  }

  async function persistPermissionsState(profileName: any, state: any) {
    const profile = resolveProfile(profileName);
    const filePath = getPermissionsFilePath(profile);
    await fs.promises.mkdir(path.dirname(filePath), { recursive: true });
    await writeJsonAtomic(fs, filePath, `${JSON.stringify(state, null, 2)}\n`);
    stateCache.set(profile, state);
    return state;
  }

  function decisionFor(state: any, origin: any, permissionId: any) {
    const sitePermissions = state.sites[origin];
    if (sitePermissions && sitePermissions[permissionId]) {
      const siteDecision = sitePermissions[permissionId];
      if (siteDecision !== "ask") return siteDecision;
    }
    return normalizeDecision(state.defaults?.[permissionId], "ask");
  }

  // Electron reports one permission name for both camera and microphone, so the
  // media type in details decides which catalog entry applies.
  function catalogEntryFor(electronPermission: any, details: any) {
    for (const entry of PERMISSION_CATALOG) {
      if (!entry.electronPermissions.includes(electronPermission)) continue;
      if (entry.mediaType) {
        const requested = normalizeText(details?.mediaTypes?.[0]);
        if (requested && requested !== entry.mediaType) continue;
      }
      return entry;
    }
    return null;
  }

  function attachSession(sessionHandle: any, profileName: any) {
    if (!sessionHandle || attachedSessions.has(sessionHandle)) return;
    attachedSessions.add(sessionHandle);
    const profile = resolveProfile(profileName);

    const resolveDecision = async (electronPermission: any, details: any, requestingOrigin: any) => {
      const entry = catalogEntryFor(electronPermission, details);
      if (!entry) return null;
      const origin = normalizeOrigin(requestingOrigin) || normalizeOrigin(details?.requestingUrl);
      if (!origin) return null;
      const state = await loadPermissionsState(profile);
      return decisionFor(state, origin, entry.id);
    };

    sessionHandle.setPermissionRequestHandler?.((contents: any, permission: any, callback: any, details: any) => {
      const requestingOrigin = details?.requestingUrl || details?.requestingOrigin || contents?.getURL?.() || "";
      void resolveDecision(permission, details, requestingOrigin)
        .then((decision) => {
          // "ask" has no UI prompt here, so it defers to Electron's own default rather
          // than silently granting: deny and let the site surface its own error.
          callback(decision === "allow");
        })
        .catch(() => callback(false));
    });

    sessionHandle.setPermissionCheckHandler?.((_contents: any, permission: any, requestingOrigin: any, details: any) => {
      // Synchronous by contract, so only the cached state can be consulted.
      const entry = catalogEntryFor(permission, details);
      if (!entry) return true;
      const origin = normalizeOrigin(requestingOrigin);
      if (!origin) return true;
      const state = stateCache.get(profile);
      if (!state) return true;
      return decisionFor(state, origin, entry.id) === "allow";
    });
  }

  async function getPermissionsState(profileName: any = "default") {
    try {
      const profile = resolveProfile(profileName);
      const state = await loadPermissionsState(profile);
      return {
        success: true,
        profileName: profile,
        catalog: PERMISSION_CATALOG,
        defaults: state.defaults,
        sites: state.sites,
      };
    } catch (error) {
      return { success: false, error: (error as Error)?.message || String(error) };
    }
  }

  async function setDefaultDecision(profileName: any = "default", permissionId: any, decision: any) {
    try {
      const profile = resolveProfile(profileName);
      const state = await loadPermissionsState(profile);
      const entry = PERMISSION_CATALOG.find((item) => item.id === normalizeText(permissionId));
      if (!entry) return { success: false, error: `Unknown permission: ${permissionId}` };
      state.defaults[entry.id] = normalizeDecision(decision, state.defaults[entry.id]);
      state.updatedAt = nowIso(now);
      await persistPermissionsState(profile, state);
      return { success: true, defaults: state.defaults };
    } catch (error) {
      return { success: false, error: (error as Error)?.message || String(error) };
    }
  }

  async function setSiteDecision(profileName: any = "default", origin: any, permissionId: any, decision: any) {
    try {
      const profile = resolveProfile(profileName);
      const state = await loadPermissionsState(profile);
      const normalizedOrigin = normalizeOrigin(origin);
      if (!normalizedOrigin) return { success: false, error: "A valid http(s) origin is required" };
      const entry = PERMISSION_CATALOG.find((item) => item.id === normalizeText(permissionId));
      if (!entry) return { success: false, error: `Unknown permission: ${permissionId}` };

      const nextDecision = normalizeDecision(decision, "ask");
      const sitePermissions = { ...(state.sites[normalizedOrigin] || {}) };
      if (nextDecision === "ask") {
        delete sitePermissions[entry.id];
      } else {
        sitePermissions[entry.id] = nextDecision;
      }
      if (Object.keys(sitePermissions).length === 0) {
        delete state.sites[normalizedOrigin];
      } else {
        state.sites[normalizedOrigin] = sitePermissions;
      }
      state.updatedAt = nowIso(now);
      await persistPermissionsState(profile, state);
      return { success: true, sites: state.sites };
    } catch (error) {
      return { success: false, error: (error as Error)?.message || String(error) };
    }
  }

  async function clearSitePermissions(profileName: any = "default", origin: any) {
    try {
      const profile = resolveProfile(profileName);
      const state = await loadPermissionsState(profile);
      const normalizedOrigin = normalizeOrigin(origin);
      if (!normalizedOrigin) return { success: false, error: "A valid http(s) origin is required" };
      const existed = Boolean(state.sites[normalizedOrigin]);
      delete state.sites[normalizedOrigin];
      state.updatedAt = nowIso(now);
      await persistPermissionsState(profile, state);
      return { success: true, removed: existed ? 1 : 0, sites: state.sites };
    } catch (error) {
      return { success: false, error: (error as Error)?.message || String(error) };
    }
  }

  async function clearAllSitePermissions(profileName: any = "default") {
    try {
      const profile = resolveProfile(profileName);
      const state = await loadPermissionsState(profile);
      const removed = Object.keys(state.sites).length;
      state.sites = {};
      state.updatedAt = nowIso(now);
      await persistPermissionsState(profile, state);
      return { success: true, removed };
    } catch (error) {
      return { success: false, error: (error as Error)?.message || String(error) };
    }
  }

  function registerSessionBootstrapHandler() {
    const handler = async ({ profileName, session }: any) => {
      // Warm the cache before the synchronous check handler can be consulted.
      await loadPermissionsState(profileName);
      attachSession(session, profileName);
    };
    if (typeof browserProfileService.registerSessionBootstrapHandler === "function") {
      browserProfileService.registerSessionBootstrapHandler(handler);
    }
    return handler;
  }

  function registerIpcHandlers(ipcMain: any, channels: any) {
    if (!channels) return;
    if (channels.getSitePermissions) {
      ipcMain.handle(channels.getSitePermissions, async (_event: any, profileName: any = "default") =>
        getPermissionsState(profileName)
      );
    }
    if (channels.setSitePermissionDefault) {
      ipcMain.handle(channels.setSitePermissionDefault, async (_event: any, profileName: any = "default", permissionId: any, decision: any) =>
        setDefaultDecision(profileName, permissionId, decision)
      );
    }
    if (channels.setSitePermission) {
      ipcMain.handle(channels.setSitePermission, async (_event: any, profileName: any = "default", origin: any, permissionId: any, decision: any) =>
        setSiteDecision(profileName, origin, permissionId, decision)
      );
    }
    if (channels.clearSitePermission) {
      ipcMain.handle(channels.clearSitePermission, async (_event: any, profileName: any = "default", origin: any) =>
        clearSitePermissions(profileName, origin)
      );
    }
    if (channels.clearAllSitePermissions) {
      ipcMain.handle(channels.clearAllSitePermissions, async (_event: any, profileName: any = "default") =>
        clearAllSitePermissions(profileName)
      );
    }
  }

  return {
    attachSession,
    clearAllSitePermissions,
    clearSitePermissions,
    getPermissionsFilePath,
    getPermissionsState,
    loadPermissionsState,
    registerIpcHandlers,
    registerSessionBootstrapHandler,
    setDefaultDecision,
    setSiteDecision,
  };
}

module.exports = {
  PERMISSIONS_FILENAME,
  PERMISSIONS_VERSION,
  PERMISSION_CATALOG,
  PERMISSION_DECISIONS,
  createBrowserPermissionsService,
  createDefaultPermissionsState,
  normalizeOrigin,
  normalizePermissionsState,
};
