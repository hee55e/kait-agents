const { createHash, randomUUID } = require("crypto");

const { BROWSER_IPC_CHANNELS } = require("./ipcChannels");

type BrowserProfileServiceOptions = {
  app: any;
  electronSession: any;
  fs: any;
  path: any;
  env?: Record<string, string | undefined>;
  now?: () => number;
  logger?: any;
};

const DEFAULT_PROFILE_NAME = "default";
const DEFAULT_BROWSER_PROXY_MODE = "direct";
const BOOKMARKS_VERSION = 1;
const ROOT_FOLDER_ID = "root";
const TOOLBAR_FOLDER_ID = "toolbar";
const OTHER_FOLDER_ID = "other";
const SYSTEM_FOLDER_IDS = new Set([ROOT_FOLDER_ID, TOOLBAR_FOLDER_ID, OTHER_FOLDER_ID]);

function normalizeText(value: any) {
  return String(value ?? "").trim();
}

function shouldLogBrowserRequestFailure(details: any) {
  const error = normalizeText(details?.error || "unknown");
  const url = normalizeText(details?.url || "");
  if (!url) return false;
  if (/ERR_ABORTED/i.test(error)) {
    return false;
  }
  return true;
}

function nowIso(nowFn = Date.now) {
  return new Date(nowFn()).toISOString();
}

function asIsoString(value: any, fallback: any) {
  if (typeof value === "string") {
    const parsed = Date.parse(value);
    if (!Number.isNaN(parsed)) {
      return new Date(parsed).toISOString();
    }
  }
  return fallback;
}

function normalizeProfileName(profileName: any, fallback = DEFAULT_PROFILE_NAME) {
  const sanitized = normalizeText(profileName)
    .replace(/[\\/]+/g, "-")
    .replace(/[^a-zA-Z0-9._-]/g, "-")
    .replace(/-+/g, "-")
    .replace(/^-+|-+$/g, "");
  return sanitized || fallback;
}

// A browser profile is a storage boundary: its name is the Electron partition key
// (``persist:kait-browser-<name>``), so it decides which cookies, bookmarks and extensions
// a session can see. Display names are not usable as that key -- normalizeProfileName strips
// every non-ASCII character, so "\uD64D\uAE38\uB3D9" and "\uAE40\uCCA0\uC218" both collapse to "default" and two
// different KAIT accounts would share one profile. Account profiles are therefore keyed by
// the account id and never fall back to the shared default.
const ACCOUNT_PROFILE_PREFIX = "account-";
const ACCOUNT_ID_PATTERN = /^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$/;

function accountProfileName(accountId: any) {
  const raw = normalizeText(accountId);
  if (!raw) return null;
  if (ACCOUNT_ID_PATTERN.test(raw)) {
    return `${ACCOUNT_PROFILE_PREFIX}${raw.toLowerCase()}`;
  }
  // A non-UUID account id still needs a stable, filesystem-safe, collision-free key.
  const digest = createHash("sha256").update(raw).digest("hex").slice(0, 32);
  return `${ACCOUNT_PROFILE_PREFIX}${digest}`;
}

function coerceBookmarkUrl(url: any) {
  const trimmed = normalizeText(url);
  if (!trimmed) return "";
  const candidate = /^[a-zA-Z][a-zA-Z\d+.-]*:/.test(trimmed) ? trimmed : `https://${trimmed}`;
  try {
    return new URL(candidate).toString();
  } catch {
    return candidate;
  }
}

function validateBookmarkTitle(title: any, fallback = "") {
  const normalized = normalizeText(title);
  if (normalized) return normalized;
  if (fallback) return fallback;
  throw new Error("Bookmark title is required");
}

function validateBookmarkUrl(url: any) {
  const normalized = coerceBookmarkUrl(url);
  if (!normalized) {
    throw new Error("Bookmark URL is required");
  }
  try {
    return new URL(normalized).toString();
  } catch {
    throw new Error("Bookmark URL is invalid");
  }
}

function normalizeBookmarkFaviconUrl(value: any) {
  const trimmed = normalizeText(value);
  if (!trimmed) return null;
  try {
    return new URL(trimmed).toString();
  } catch {
    return trimmed;
  }
}

function createFolderNode(input: any = {}, nowFn = Date.now) {
  const { id, title, children = [], createdAt, updatedAt } = input || {};
  const stamp = nowIso(nowFn);
  return {
    id: normalizeText(id) || randomUUID(),
    type: "folder",
    title: validateBookmarkTitle(title, "Untitled Folder"),
    children: Array.isArray(children) ? children : [],
    createdAt: asIsoString(createdAt, stamp),
    updatedAt: asIsoString(updatedAt, stamp),
  };
}

function createBookmarkNode(input: any = {}, nowFn = Date.now) {
  const { id, title, url, faviconUrl, createdAt, updatedAt } = input || {};
  const stamp = nowIso(nowFn);
  const normalizedUrl = coerceBookmarkUrl(url);
  return {
    id: normalizeText(id) || randomUUID(),
    type: "bookmark",
    title: validateBookmarkTitle(title, normalizedUrl || "Untitled Bookmark"),
    url: normalizedUrl,
    faviconUrl: normalizeBookmarkFaviconUrl(faviconUrl),
    createdAt: asIsoString(createdAt, stamp),
    updatedAt: asIsoString(updatedAt, stamp),
  };
}

function createDefaultBookmarkState(nowFn = Date.now) {
  const stamp = nowIso(nowFn);
  return {
    version: BOOKMARKS_VERSION,
    updatedAt: stamp,
    root: {
      id: ROOT_FOLDER_ID,
      type: "folder",
      title: "root",
      createdAt: stamp,
      updatedAt: stamp,
      children: [
        createFolderNode({ id: TOOLBAR_FOLDER_ID, title: "Bookmarks Bar", createdAt: stamp, updatedAt: stamp }, nowFn),
        createFolderNode({ id: OTHER_FOLDER_ID, title: "Other Bookmarks", createdAt: stamp, updatedAt: stamp }, nowFn),
      ],
    },
  };
}

function normalizeBookmarkNode(rawNode: any, nowFn = Date.now) {
  const stamp = nowIso(nowFn);
  const source: any = rawNode && typeof rawNode === "object" ? rawNode : {};
  const inferredType =
    normalizeText(source.type).toLowerCase() || (Array.isArray(source.children) ? "folder" : "bookmark");

  if (inferredType === "bookmark") {
    return createBookmarkNode(
      {
        id: source.id,
        title: source.title || source.name,
        url: source.url || source.href,
        faviconUrl: source.faviconUrl,
        createdAt: source.createdAt,
        updatedAt: source.updatedAt,
      },
      nowFn
    );
  }

  return createFolderNode(
    {
      id: source.id,
      title: source.title || source.name,
      children: Array.isArray(source.children) ? source.children.map((child: any) => normalizeBookmarkNode(child, nowFn)) : [],
      createdAt: source.createdAt || stamp,
      updatedAt: source.updatedAt || stamp,
    },
    nowFn
  );
}

function ensureSystemFolders(rootNode: any, nowFn = Date.now) {
  const stamp = nowIso(nowFn);
  const children = Array.isArray(rootNode.children) ? rootNode.children : [];
  const toolbar = children.find((child: any) => child.id === TOOLBAR_FOLDER_ID && child.type === "folder");
  const other = children.find((child: any) => child.id === OTHER_FOLDER_ID && child.type === "folder");

  const normalizedToolbar = toolbar
    ? normalizeBookmarkNode(toolbar, nowFn)
    : createFolderNode({ id: TOOLBAR_FOLDER_ID, title: "Bookmarks Bar", createdAt: stamp, updatedAt: stamp }, nowFn);
  normalizedToolbar.id = TOOLBAR_FOLDER_ID;
  normalizedToolbar.type = "folder";
  normalizedToolbar.title = "Bookmarks Bar";

  const normalizedOther = other
    ? normalizeBookmarkNode(other, nowFn)
    : createFolderNode({ id: OTHER_FOLDER_ID, title: "Other Bookmarks", createdAt: stamp, updatedAt: stamp }, nowFn);
  normalizedOther.id = OTHER_FOLDER_ID;
  normalizedOther.type = "folder";
  normalizedOther.title = "Other Bookmarks";

  const rest = children
    .filter((child: any) => !SYSTEM_FOLDER_IDS.has(child.id))
    .map((child: any) => normalizeBookmarkNode(child, nowFn));

  rootNode.id = ROOT_FOLDER_ID;
  rootNode.type = "folder";
  rootNode.title = "root";
  rootNode.children = [normalizedToolbar, normalizedOther, ...rest];
  return rootNode;
}

function normalizeBookmarkState(rawState: any, nowFn = Date.now) {
  if (!rawState || typeof rawState !== "object") {
    return createDefaultBookmarkState(nowFn);
  }

  const stamp = nowIso(nowFn);
  let root = normalizeBookmarkNode(rawState.root || rawState, nowFn);
  if (root.type !== "folder") {
    root = createDefaultBookmarkState(nowFn).root;
  }
  root.createdAt = asIsoString(root.createdAt, stamp);
  root.updatedAt = asIsoString(root.updatedAt, stamp);
  ensureSystemFolders(root, nowFn);

  return {
    version: BOOKMARKS_VERSION,
    updatedAt: asIsoString(rawState.updatedAt, stamp),
    root,
  };
}

function cloneJson(value: any) {
  return JSON.parse(JSON.stringify(value));
}

function isFolderNode(node: any) {
  return Boolean(node && node.type === "folder" && Array.isArray(node.children));
}

function isSystemFolderId(itemId: any) {
  return SYSTEM_FOLDER_IDS.has(normalizeText(itemId));
}

function findBookmarkEntry(node: any, targetId: any, ancestors: any[] = []): any {
  if (!node || typeof node !== "object") return null;
  if (node.id === targetId) {
    return {
      node,
      parent: ancestors[ancestors.length - 1] || null,
      index: -1,
      ancestors,
    };
  }
  if (!isFolderNode(node)) return null;

  for (let index = 0; index < node.children.length; index += 1) {
    const child = node.children[index];
    if (child.id === targetId) {
      return {
        node: child,
        parent: node,
        index,
        ancestors: [...ancestors, node],
      };
    }
    const nested = findBookmarkEntry(child, targetId, [...ancestors, node]);
    if (nested) return nested;
  }
  return null;
}

function nodeContainsId(node: any, targetId: any) {
  if (!node || typeof node !== "object") return false;
  if (node.id === targetId) return true;
  if (!isFolderNode(node)) return false;
  return node.children.some((child: any) => nodeContainsId(child, targetId));
}

function clampIndex(value: any, length: any) {
  if (!Number.isInteger(value)) return length;
  if (value < 0) return 0;
  if (value > length) return length;
  return value;
}

function touchNodes(nodes: any[], stamp: any) {
  const seen = new Set();
  for (const node of nodes) {
    if (!node || typeof node !== "object") continue;
    if (seen.has(node.id)) continue;
    node.updatedAt = stamp;
    seen.add(node.id);
  }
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

function createBrowserProfileService({
  app,
  electronSession,
  fs,
  path,
  env = process.env,
  now = Date.now,
  logger = console,
}: BrowserProfileServiceOptions = {} as BrowserProfileServiceOptions) {
  if (!app || typeof app.getPath !== "function") {
    throw new Error("createBrowserProfileService requires an Electron app instance");
  }
  if (!electronSession || typeof electronSession.fromPartition !== "function") {
    throw new Error("createBrowserProfileService requires electron.session");
  }
  if (!fs || !fs.promises || !path) {
    throw new Error("createBrowserProfileService requires fs/path dependencies");
  }

  const browserProfilesDir = path.join(app.getPath("userData"), "browser_profiles");
  const configuredSessions = new Map<string, Promise<any>>();
  const diagnosedSessions = new WeakSet<any>();
  const sessionProfileNames = new WeakMap<any, string>();
  const sessionBootstrapHandlers = new Set<any>();
  const bookmarkStateCache = new Map<string, any>();
  const bookmarkStateLoadPromises = new Map<string, Promise<any>>();
  const knownProfileNames = new Set<string>();

  function logWarn(message: any, error?: any) {
    if (!logger || typeof logger.warn !== "function") return;
    if (error) {
      logger.warn(message, error);
      return;
    }
    logger.warn(message);
  }

  async function ensureProfileDir() {
    await fs.promises.mkdir(browserProfilesDir, { recursive: true });
    return browserProfilesDir;
  }

  // These three functions define the storage boundary itself, so they must resolve the
  // account profile too. Fixing only the IPC handlers would leave cookies on the account
  // partition while content-blocking preferences, bookmarks and extension state stayed in
  // the shared ``default`` folder -- two accounts would still see each other's data.
  function getProfileDir(profileName = DEFAULT_PROFILE_NAME) {
    return path.join(browserProfilesDir, normalizeProfileName(resolveProfileName(profileName)));
  }

  function getBookmarksFilePath(profileName = DEFAULT_PROFILE_NAME) {
    return path.join(getProfileDir(profileName), "bookmarks.json");
  }

  function rememberProfileName(profileName = DEFAULT_PROFILE_NAME) {
    const normalizedProfile = normalizeProfileName(profileName, DEFAULT_PROFILE_NAME);
    knownProfileNames.add(normalizedProfile);
    return normalizedProfile;
  }

  function rememberSessionForProfile(sessionHandle: any, profileName = DEFAULT_PROFILE_NAME) {
    const normalizedProfile = rememberProfileName(profileName);
    if (sessionHandle) {
      sessionProfileNames.set(sessionHandle, normalizedProfile);
    }
    return normalizedProfile;
  }

  function getBrowserPartition(profileName = DEFAULT_PROFILE_NAME) {
    return `persist:kait-browser-${rememberProfileName(resolveProfileName(profileName))}`;
  }

  function getProfileNameForPartition(partition: any) {
    const normalizedPartition = normalizeText(partition);
    const prefix = "persist:kait-browser-";
    if (!normalizedPartition.startsWith(prefix)) {
      return DEFAULT_PROFILE_NAME;
    }
    return normalizeProfileName(normalizedPartition.slice(prefix.length), DEFAULT_PROFILE_NAME);
  }

  function resolveBrowserProxyMode() {
    const rawMode = normalizeText(env?.["KAIT_DESKTOP_BROWSER_PROXY_MODE"] || DEFAULT_BROWSER_PROXY_MODE).toLowerCase();
    if (rawMode === "system") return "system";
    return "direct";
  }

  function installSessionDiagnostics(sessionHandle: any, partition: any) {
    if (!sessionHandle || diagnosedSessions.has(sessionHandle)) return;
    diagnosedSessions.add(sessionHandle);

    const webRequest = sessionHandle.webRequest;
    if (webRequest && typeof webRequest.onErrorOccurred === "function") {
      webRequest.onErrorOccurred((details: any) => {
        if (!shouldLogBrowserRequestFailure(details)) {
          return;
        }
        const resourceType = normalizeText(details.resourceType || "unknown");
        const error = normalizeText(details.error || "unknown");
        const url = normalizeText(details.url || "");
        logWarn(`[KAIT Desktop] Browser request failed: partition=${partition} type=${resourceType} error=${error} url=${url}`);
      });
    }
  }

  async function runSessionBootstrapHandlers(profileName: any, sessionHandle: any, partition: any) {
    for (const handler of sessionBootstrapHandlers) {
      await handler({
        profileName,
        partition,
        session: sessionHandle,
      });
    }
  }

  async function configureSessionForPartition(partition: any) {
    const normalizedPartition = normalizeText(partition);
    if (!normalizedPartition) {
      throw new Error("Browser session partition is required");
    }

    const existing = configuredSessions.get(normalizedPartition);
    if (existing) {
      return existing;
    }

    const setupPromise = (async () => {
      const profileName = getProfileNameForPartition(normalizedPartition);
      const sessionHandle = electronSession.fromPartition(normalizedPartition);
      rememberSessionForProfile(sessionHandle, profileName);
      installSessionDiagnostics(sessionHandle, normalizedPartition);
      await runSessionBootstrapHandlers(profileName, sessionHandle, normalizedPartition);

      const proxyMode = resolveBrowserProxyMode();
      if (typeof sessionHandle.setProxy === "function") {
        if (proxyMode === "direct") {
          await sessionHandle.setProxy({ mode: "direct" });
        } else {
          await sessionHandle.setProxy({ mode: "system" });
        }
      }
      if (typeof sessionHandle.forceReloadProxyConfig === "function") {
        await sessionHandle.forceReloadProxyConfig();
      }
      if (typeof sessionHandle.closeAllConnections === "function") {
        await sessionHandle.closeAllConnections();
      }
      return sessionHandle;
    })().catch((error) => {
      configuredSessions.delete(normalizedPartition);
      throw error;
    });

    configuredSessions.set(normalizedPartition, setupPromise);
    return setupPromise;
  }

  function getSessionForProfile(profileName = DEFAULT_PROFILE_NAME) {
    const normalizedProfile = rememberProfileName(profileName);
    const sessionHandle = electronSession.fromPartition(getBrowserPartition(normalizedProfile));
    rememberSessionForProfile(sessionHandle, normalizedProfile);
    return sessionHandle;
  }

  function resolveProfileNameForSession(sessionHandle: any) {
    return sessionProfileNames.get(sessionHandle) || DEFAULT_PROFILE_NAME;
  }

  async function ensureSessionForProfile(profileName = DEFAULT_PROFILE_NAME) {
    const partition = getBrowserPartition(profileName);
    return configureSessionForPartition(partition);
  }

  function warmSessionForProfile(profileName = DEFAULT_PROFILE_NAME) {
    const partition = getBrowserPartition(profileName);
    void configureSessionForPartition(partition).catch((error) => {
      logWarn(
        `[KAIT Desktop] Failed to warm browser session for ${normalizeProfileName(profileName, DEFAULT_PROFILE_NAME)}.`,
        error
      );
    });
    return partition;
  }

  // The KAIT account this desktop session is signed in as. Set from the Studio auth
  // projection and cleared on sign-out, so the browser profile follows the account
  // rather than a fixed shared folder.
  let activeAccountId: string | null = null;
  // Display-only identity. The partition key stays the account id; these fields never
  // influence storage, they only let the browser chrome show the owner's real name and avatar.
  let activeAccountDisplayName: string | null = null;
  let activeAccountAvatarUrl: string | null = null;

  function setActiveAccount(accountId: any, identity: any = null) {
    const next = normalizeText(accountId) || null;
    const changed = next !== activeAccountId;
    activeAccountId = next;
    if (!next) {
      activeAccountDisplayName = null;
      activeAccountAvatarUrl = null;
      return changed;
    }
    const displayName = normalizeText(identity?.displayName || identity?.fullName || identity?.username);
    const avatarUrl = normalizeText(identity?.avatarUrl || identity?.profileImageUrl);
    if (displayName) activeAccountDisplayName = displayName;
    if (avatarUrl) activeAccountAvatarUrl = avatarUrl;
    return changed;
  }

  function getActiveAccount() {
    return activeAccountId;
  }

  // What the browser chrome should render for the current account.
  function getActiveAccountProfile() {
    return {
      accountId: activeAccountId,
      profileName: resolveProfileName(DEFAULT_PROFILE_NAME),
      displayName: activeAccountDisplayName,
      avatarUrl: activeAccountAvatarUrl,
    };
  }

  // Explicit profile names stay honoured; the shared default is replaced by the account
  // profile whenever an account is signed in, so two accounts never share storage.
  function resolveProfileName(profileName: any) {
    const requested = normalizeText(profileName);
    if (requested && requested !== DEFAULT_PROFILE_NAME) {
      return normalizeProfileName(requested, DEFAULT_PROFILE_NAME);
    }
    const accountProfile = accountProfileName(activeAccountId);
    return accountProfile || DEFAULT_PROFILE_NAME;
  }

  async function getPartition(profileName = DEFAULT_PROFILE_NAME) {
    await ensureProfileDir();
    const partition = getBrowserPartition(resolveProfileName(profileName));
    // The renderer creates its <webview> as soon as it has this partition, and Electron
    // applies a preload only to frames created after registration. Returning before the
    // session is set up therefore leaves the first guest of every session with no chrome.*
    // API at all -- popups render but cannot reach their own background page. Awaiting the
    // setup here is what makes the returned partition safe to attach a guest to.
    try {
      await configureSessionForPartition(partition);
    } catch (error) {
      // A browser that cannot set up extensions must still browse: report and continue.
      logWarn(`[KAIT Desktop] Failed to prepare browser session ${partition}.`, error);
    }
    return partition;
  }

  function registerSessionBootstrapHandler(handler: any) {
    if (typeof handler !== "function") {
      throw new Error("Browser profile session bootstrap handler must be a function");
    }
    sessionBootstrapHandlers.add(handler);
    return () => {
      sessionBootstrapHandlers.delete(handler);
    };
  }

  async function flushSessionHandle(sessionHandle: any) {
    const storageFlushAvailable = typeof sessionHandle?.flushStorageData === "function";
    const cookieFlushAvailable = typeof sessionHandle?.cookies?.flushStore === "function";
    const errors: string[] = [];

    if (storageFlushAvailable) {
      try {
        await Promise.resolve(sessionHandle.flushStorageData());
      } catch (error) {
        errors.push(`storage: ${(error as Error)?.message || String(error)}`);
      }
    }
    if (cookieFlushAvailable) {
      try {
        await sessionHandle.cookies.flushStore();
      } catch (error) {
        errors.push(`cookies: ${(error as Error)?.message || String(error)}`);
      }
    }

    if (errors.length > 0) {
      throw new Error(`Browser session flush failed (${errors.join("; ")})`);
    }

    return {
      storageFlushed: storageFlushAvailable,
      cookiesFlushed: cookieFlushAvailable,
    };
  }

  async function flushSession(profileName = DEFAULT_PROFILE_NAME) {
    const normalizedProfile = rememberProfileName(profileName);
    try {
      const sessionHandle = await ensureSessionForProfile(normalizedProfile);
      const result = await flushSessionHandle(sessionHandle);
      return { success: true, profileName: normalizedProfile, ...result };
    } catch (error) {
      return { success: false, profileName: normalizedProfile, error: (error as Error)?.message || String(error) };
    }
  }

  async function flushKnownSessions() {
    const profileNames = new Set<string>(knownProfileNames);
    for (const partition of configuredSessions.keys()) {
      profileNames.add(getProfileNameForPartition(partition));
    }

    const results = [];
    for (const profileName of profileNames) {
      results.push(await flushSession(profileName));
    }

    return {
      success: results.every((result) => result.success === true),
      results,
    };
  }

  async function clearSession(profileName = DEFAULT_PROFILE_NAME) {
    try {
      const sessionHandle = await ensureSessionForProfile(profileName);
      await sessionHandle.clearStorageData();
      await sessionHandle.clearCache();
      await flushSessionHandle(sessionHandle);
      return { success: true };
    } catch (error) {
      return { success: false, error: (error as Error)?.message || String(error) };
    }
  }

  async function getCookies(profileName = DEFAULT_PROFILE_NAME, url: string | null = null) {
    try {
      const sessionHandle = await ensureSessionForProfile(profileName);
      const cookies = url ? await sessionHandle.cookies.get({ url }) : await sessionHandle.cookies.get({});
      return { success: true, cookies };
    } catch (error) {
      return { success: false, error: (error as Error)?.message || String(error) };
    }
  }

  async function setUserAgent(profileName = DEFAULT_PROFILE_NAME, userAgent: any) {
    try {
      const sessionHandle = await ensureSessionForProfile(profileName);
      sessionHandle.setUserAgent(userAgent);
      return { success: true };
    } catch (error) {
      return { success: false, error: (error as Error)?.message || String(error) };
    }
  }

  async function loadBookmarksState(profileName = DEFAULT_PROFILE_NAME) {
    const normalizedProfile = normalizeProfileName(profileName);
    if (bookmarkStateCache.has(normalizedProfile)) {
      return bookmarkStateCache.get(normalizedProfile);
    }
    if (bookmarkStateLoadPromises.has(normalizedProfile)) {
      return bookmarkStateLoadPromises.get(normalizedProfile);
    }

    const loadPromise = (async () => {
      const filePath = getBookmarksFilePath(normalizedProfile);
      await fs.promises.mkdir(path.dirname(filePath), { recursive: true });
      try {
        const raw = await fs.promises.readFile(filePath, "utf8");
        const parsed = JSON.parse(raw);
        const state = normalizeBookmarkState(parsed, now);
        bookmarkStateCache.set(normalizedProfile, state);
        return state;
      } catch (error) {
        if (error && (error as NodeJS.ErrnoException).code !== "ENOENT") {
          logWarn("[KAIT Desktop] Failed to read bookmarks file, recreating default state.", error);
        }
      }

      const defaultState = createDefaultBookmarkState(now);
      await writeJsonAtomic(fs, filePath, `${JSON.stringify(defaultState, null, 2)}\n`);
      bookmarkStateCache.set(normalizedProfile, defaultState);
      return defaultState;
    })().finally(() => {
      bookmarkStateLoadPromises.delete(normalizedProfile);
    });

    bookmarkStateLoadPromises.set(normalizedProfile, loadPromise);
    return loadPromise;
  }

  async function persistBookmarksState(profileName = DEFAULT_PROFILE_NAME, nextState: any) {
    const normalizedProfile = normalizeProfileName(profileName);
    const normalizedState = normalizeBookmarkState(nextState, now);
    const filePath = getBookmarksFilePath(normalizedProfile);
    await fs.promises.mkdir(path.dirname(filePath), { recursive: true });
    await writeJsonAtomic(fs, filePath, `${JSON.stringify(normalizedState, null, 2)}\n`);
    bookmarkStateCache.set(normalizedProfile, normalizedState);
    return normalizedState;
  }

  async function listBookmarks(profileName = DEFAULT_PROFILE_NAME) {
    try {
      const state = await loadBookmarksState(profileName);
      return {
        success: true,
        profileName: normalizeProfileName(profileName),
        state,
      };
    } catch (error) {
      return { success: false, error: (error as Error)?.message || String(error) };
    }
  }

  async function mutateBookmarks(profileName: any, mutator: (draft: any) => Promise<any>) {
    const normalizedProfile = normalizeProfileName(profileName);
    const draft = cloneJson(await loadBookmarksState(normalizedProfile));
    const result = await mutator(draft);
    draft.updatedAt = nowIso(now);
    const state = await persistBookmarksState(normalizedProfile, draft);
    return {
      success: true,
      profileName: normalizedProfile,
      state,
      ...result,
    };
  }

  async function createFolder(profileName = DEFAULT_PROFILE_NAME, payload: any = {}) {
    try {
      return await mutateBookmarks(profileName, async (draft) => {
        const parentId = normalizeText(payload.parentId) || TOOLBAR_FOLDER_ID;
        const parentEntry = findBookmarkEntry(draft.root, parentId);
        if (!parentEntry || !isFolderNode(parentEntry.node)) {
          throw new Error("Bookmark parent folder not found");
        }

        const stamp = nowIso(now);
        const item = createFolderNode(
          {
            title: payload.title,
            createdAt: stamp,
            updatedAt: stamp,
          },
          now
        );
        const insertIndex = clampIndex(payload.index, parentEntry.node.children.length);
        parentEntry.node.children.splice(insertIndex, 0, item);
        touchNodes([...parentEntry.ancestors, parentEntry.node, item], stamp);
        return { item };
      });
    } catch (error) {
      return { success: false, error: (error as Error)?.message || String(error) };
    }
  }

  async function createBookmark(profileName = DEFAULT_PROFILE_NAME, payload: any = {}) {
    try {
      return await mutateBookmarks(profileName, async (draft) => {
        const parentId = normalizeText(payload.parentId) || TOOLBAR_FOLDER_ID;
        const parentEntry = findBookmarkEntry(draft.root, parentId);
        if (!parentEntry || !isFolderNode(parentEntry.node)) {
          throw new Error("Bookmark parent folder not found");
        }

        const stamp = nowIso(now);
        const item = createBookmarkNode(
          {
            title: payload.title,
            url: validateBookmarkUrl(payload.url),
            faviconUrl: payload.faviconUrl,
            createdAt: stamp,
            updatedAt: stamp,
          },
          now
        );
        const insertIndex = clampIndex(payload.index, parentEntry.node.children.length);
        parentEntry.node.children.splice(insertIndex, 0, item);
        touchNodes([...parentEntry.ancestors, parentEntry.node, item], stamp);
        return { item };
      });
    } catch (error) {
      return { success: false, error: (error as Error)?.message || String(error) };
    }
  }

  async function updateBookmark(profileName = DEFAULT_PROFILE_NAME, payload: any = {}) {
    try {
      return await mutateBookmarks(profileName, async (draft) => {
        const itemId = normalizeText(payload.itemId || payload.id);
        if (!itemId) throw new Error("Bookmark itemId is required");
        const entry = findBookmarkEntry(draft.root, itemId);
        if (!entry) throw new Error("Bookmark item not found");
        if (isSystemFolderId(entry.node.id)) {
          throw new Error("System bookmark folders cannot be updated");
        }

        const patch = payload.patch && typeof payload.patch === "object" ? payload.patch : payload;
        const stamp = nowIso(now);

        if (Object.prototype.hasOwnProperty.call(patch, "title")) {
          entry.node.title = validateBookmarkTitle(patch.title);
        }
        if (entry.node.type === "bookmark" && Object.prototype.hasOwnProperty.call(patch, "url")) {
          entry.node.url = validateBookmarkUrl(patch.url);
        }
        if (entry.node.type === "bookmark" && Object.prototype.hasOwnProperty.call(patch, "faviconUrl")) {
          entry.node.faviconUrl = normalizeBookmarkFaviconUrl(patch.faviconUrl);
        }
        if (entry.node.type !== "bookmark" && Object.prototype.hasOwnProperty.call(patch, "url")) {
          throw new Error("Folder items do not support URLs");
        }
        if (entry.node.type !== "bookmark" && Object.prototype.hasOwnProperty.call(patch, "faviconUrl")) {
          throw new Error("Folder items do not support favicon URLs");
        }

        touchNodes([...entry.ancestors, entry.parent, entry.node], stamp);
        return { item: entry.node };
      });
    } catch (error) {
      return { success: false, error: (error as Error)?.message || String(error) };
    }
  }

  async function deleteBookmark(profileName = DEFAULT_PROFILE_NAME, payload: any = {}) {
    try {
      return await mutateBookmarks(profileName, async (draft) => {
        const itemId = normalizeText(payload.itemId || payload.id);
        if (!itemId) throw new Error("Bookmark itemId is required");
        if (isSystemFolderId(itemId)) {
          throw new Error("System bookmark folders cannot be deleted");
        }

        const entry = findBookmarkEntry(draft.root, itemId);
        if (!entry || !entry.parent || entry.index < 0) {
          throw new Error("Bookmark item not found");
        }

        const stamp = nowIso(now);
        const [removed] = entry.parent.children.splice(entry.index, 1);
        touchNodes([...entry.ancestors, entry.parent], stamp);
        return { item: removed };
      });
    } catch (error) {
      return { success: false, error: (error as Error)?.message || String(error) };
    }
  }

  async function moveBookmark(profileName = DEFAULT_PROFILE_NAME, payload: any = {}) {
    try {
      return await mutateBookmarks(profileName, async (draft) => {
        const itemId = normalizeText(payload.itemId || payload.id);
        const targetParentId = normalizeText(payload.targetParentId || payload.parentId) || TOOLBAR_FOLDER_ID;
        if (!itemId) throw new Error("Bookmark itemId is required");
        if (isSystemFolderId(itemId)) {
          throw new Error("System bookmark folders cannot be moved");
        }

        const sourceEntry = findBookmarkEntry(draft.root, itemId);
        if (!sourceEntry || !sourceEntry.parent || sourceEntry.index < 0) {
          throw new Error("Bookmark item not found");
        }

        const targetEntry = findBookmarkEntry(draft.root, targetParentId);
        if (!targetEntry || !isFolderNode(targetEntry.node)) {
          throw new Error("Target bookmark folder not found");
        }

        if (nodeContainsId(sourceEntry.node, targetParentId)) {
          throw new Error("Cannot move a folder into its own descendant");
        }

        const stamp = nowIso(now);
        const isSameParentMove = sourceEntry.parent.id === targetEntry.node.id;
        let requestedIndex = clampIndex(payload.index, targetEntry.node.children.length);
        const [movedItem] = sourceEntry.parent.children.splice(sourceEntry.index, 1);
        if (isSameParentMove && sourceEntry.index < requestedIndex) {
          requestedIndex -= 1;
        }
        const insertIndex = clampIndex(requestedIndex, targetEntry.node.children.length);
        targetEntry.node.children.splice(insertIndex, 0, movedItem);
        touchNodes(
          [...sourceEntry.ancestors, sourceEntry.parent, ...targetEntry.ancestors, targetEntry.node, movedItem],
          stamp
        );
        return { item: movedItem };
      });
    } catch (error) {
      return { success: false, error: (error as Error)?.message || String(error) };
    }
  }

  function registerIpcHandlers(ipcMain: any, channels = BROWSER_IPC_CHANNELS) {
    // Every profile-scoped IPC resolves through resolveProfileName, so cookies, bookmarks,
    // user agent and session clearing all land on the same account profile. Resolving only
    // in getPartition would leave bookmarks on the shared default while cookies moved.
    ipcMain.handle(channels.getPartition, async (_event: any, profileName = DEFAULT_PROFILE_NAME) =>
      getPartition(profileName)
    );
    if (channels.getAccountProfile) {
      ipcMain.handle(channels.getAccountProfile, async () => getActiveAccountProfile());
    }
    ipcMain.handle(channels.clearSession, async (_event: any, profileName = DEFAULT_PROFILE_NAME) =>
      clearSession(resolveProfileName(profileName))
    );
    if (channels.flushSession) {
      ipcMain.handle(channels.flushSession, async (_event: any, profileName = DEFAULT_PROFILE_NAME) =>
        flushSession(resolveProfileName(profileName))
      );
    }
    ipcMain.handle(channels.getCookies, async (_event: any, profileName = DEFAULT_PROFILE_NAME, url = null) =>
      getCookies(resolveProfileName(profileName), url)
    );
    ipcMain.handle(channels.setUserAgent, (_event: any, profileName = DEFAULT_PROFILE_NAME, userAgent: any) =>
      setUserAgent(resolveProfileName(profileName), userAgent)
    );
    ipcMain.handle(channels.listBookmarks, async (_event: any, profileName = DEFAULT_PROFILE_NAME) =>
      listBookmarks(resolveProfileName(profileName))
    );
    ipcMain.handle(channels.createBookmark, async (_event: any, profileName = DEFAULT_PROFILE_NAME, payload = {}) =>
      createBookmark(resolveProfileName(profileName), payload)
    );
    ipcMain.handle(channels.createFolder, async (_event: any, profileName = DEFAULT_PROFILE_NAME, payload = {}) =>
      createFolder(resolveProfileName(profileName), payload)
    );
    ipcMain.handle(channels.updateBookmark, async (_event: any, profileName = DEFAULT_PROFILE_NAME, payload = {}) =>
      updateBookmark(resolveProfileName(profileName), payload)
    );
    ipcMain.handle(channels.deleteBookmark, async (_event: any, profileName = DEFAULT_PROFILE_NAME, payload = {}) =>
      deleteBookmark(resolveProfileName(profileName), payload)
    );
    ipcMain.handle(channels.moveBookmark, async (_event: any, profileName = DEFAULT_PROFILE_NAME, payload = {}) =>
      moveBookmark(resolveProfileName(profileName), payload)
    );
  }

  return {
    clearSession,
    createBookmark,
    createFolder,
    deleteBookmark,
    ensureProfileDir,
    getActiveAccount,
    getActiveAccountProfile,
    getBookmarksFilePath,
    getBrowserPartition,
    flushKnownSessions,
    flushSession,
    getCookies,
    getPartition,
    getProfileDir,
    getSessionForProfile,
    listBookmarks,
    registerSessionBootstrapHandler,
    resolveProfileName,
    resolveProfileNameForSession,
    loadBookmarksState,
    moveBookmark,
    persistBookmarksState,
    registerIpcHandlers,
    setActiveAccount,
    setUserAgent,
    updateBookmark,
  };
}

module.exports = {
  ACCOUNT_PROFILE_PREFIX,
  BOOKMARKS_VERSION,
  DEFAULT_PROFILE_NAME,
  accountProfileName,
  OTHER_FOLDER_ID,
  ROOT_FOLDER_ID,
  TOOLBAR_FOLDER_ID,
  coerceBookmarkUrl,
  createBookmarkNode,
  createBrowserProfileService,
  createDefaultBookmarkState,
  createFolderNode,
  normalizeBookmarkState,
  normalizeProfileName,
  shouldLogBrowserRequestFailure,
};
