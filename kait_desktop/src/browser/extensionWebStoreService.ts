const { BROWSER_IPC_CHANNELS } = require("./ipcChannels");

const DEFAULT_PROFILE_NAME = "default";
const EXTENSION_STATE_FILENAME = "extension_state.json";
// Shared with captureVisibleTab.preload.ts. Duplicated on purpose: a preload cannot import a
// sibling module, and a drifting pair would break the API silently.
const CAPTURE_VISIBLE_TAB_CHANNEL = "kait-crx-capture-visible-tab";
const CAPTURE_VISIBLE_TAB_PRELOAD_ID = "kait-capture-visible-tab-preload";

type ExtensionWebStoreServiceOptions = {
  app: any;
  browserProfileService: any;
  fs: any;
  path: any;
  logger?: any;
  installChromeWebStore?: any;
  ElectronChromeExtensions?: any;
};

// Chrome Web Store support plus the management surface for what it installs.
//
// Two packages cooperate here:
//  - electron-chrome-web-store makes the store's "Add to Chrome" button actually install
//    into an Electron session (it registers its own preload per session).
//  - electron-chrome-extensions gives extensions the tab/window APIs they expect.
//
// Both are attached per session at bootstrap time, so the extensions a user installs live
// inside that profile's directory. Because the profile is keyed by the signed-in account,
// two KAIT accounts never share installed extensions.
//
// Enabling/disabling is implemented here rather than delegated: the store package registers
// `chrome.management.setEnabled` as a no-op that returns true, so leaving it to the package
// would report success while changing nothing.
function createExtensionWebStoreService({
  app,
  browserProfileService,
  fs,
  path,
  logger = console,
  installChromeWebStore = null,
  ElectronChromeExtensions = null,
}: ExtensionWebStoreServiceOptions = {} as ExtensionWebStoreServiceOptions) {
  if (!app || typeof app.on !== "function") {
    throw new Error("createExtensionWebStoreService requires Electron app");
  }
  if (!browserProfileService || typeof browserProfileService.registerSessionBootstrapHandler !== "function") {
    throw new Error(
      "createExtensionWebStoreService requires browserProfileService.registerSessionBootstrapHandler"
    );
  }
  if (!browserProfileService || typeof browserProfileService.getProfileDir !== "function") {
    throw new Error("createExtensionWebStoreService requires browserProfileService.getProfileDir");
  }
  if (!fs || !fs.promises || !path) {
    throw new Error("createExtensionWebStoreService requires fs/path dependencies");
  }

  // Resolved lazily so a missing optional dependency degrades to "extensions unavailable"
  // instead of crashing desktop startup.
  let webStoreModule: any = installChromeWebStore;
  let extensionsModule: any = ElectronChromeExtensions;

  function resolveWebStoreModule() {
    if (webStoreModule) return webStoreModule;
    try {
      webStoreModule = require("electron-chrome-web-store");
    } catch (error) {
      logWarn("[KAIT Desktop] Chrome Web Store support is unavailable.", error);
      webStoreModule = null;
    }
    return webStoreModule;
  }

  function resolveExtensionsModule() {
    if (extensionsModule) return extensionsModule;
    try {
      extensionsModule = require("electron-chrome-extensions");
    } catch (error) {
      logWarn("[KAIT Desktop] Chrome extension API support is unavailable.", error);
      extensionsModule = null;
    }
    return extensionsModule;
  }

  function logWarn(message: any, error?: any) {
    if (!logger || typeof logger.warn !== "function") return;
    if (error) {
      logger.warn(message, error);
      return;
    }
    logger.warn(message);
  }

  // partition -> prepared extension runtime
  const preparedSessions = new Map<string, Promise<any>>();
  // partition -> guests that arrived before their session finished preparing
  const pendingGuests = new Map<string, Set<any>>();
  // partition -> resolved runtime, needed by the management calls
  const liveRuntimes = new Map<string, any>();
  // icon file path -> data URL, so the manager does not re-read PNGs on every open
  const iconCache = new Map<string, string>();
  const stateCache = new Map<string, any>();

  function getExtensionsPath(profileName: any) {
    // Store-installed extensions belong to this profile, so they follow the account.
    return path.join(browserProfileService.getProfileDir(profileName), "store_extensions");
  }

  function getStateFilePath(profileName: any) {
    return path.join(browserProfileService.getProfileDir(profileName), EXTENSION_STATE_FILENAME);
  }

  function normalizeIdList(value: any) {
    if (!Array.isArray(value)) return [];
    const seen = new Set<string>();
    const ids: string[] = [];
    for (const entry of value) {
      if (typeof entry !== "string") continue;
      const id = entry.trim();
      if (!id || seen.has(id)) continue;
      seen.add(id);
      ids.push(id);
    }
    return ids;
  }

  async function readExtensionState(profileName: any) {
    const profile = browserProfileService.resolveProfileName(profileName);
    if (stateCache.has(profile)) return stateCache.get(profile);
    const filePath = getStateFilePath(profile);
    let state = { pinned: [] as string[], disabled: [] as string[] };
    try {
      const raw = await fs.promises.readFile(filePath, "utf8");
      const parsed = JSON.parse(raw);
      state = {
        pinned: normalizeIdList(parsed?.pinned),
        disabled: normalizeIdList(parsed?.disabled),
      };
    } catch (error) {
      if (error && (error as any).code !== "ENOENT") {
        logWarn("[KAIT Desktop] Failed to read extension state, starting empty.", error);
      }
    }
    stateCache.set(profile, state);
    return state;
  }

  async function writeExtensionState(profileName: any, state: any) {
    const profile = browserProfileService.resolveProfileName(profileName);
    const filePath = getStateFilePath(profile);
    await fs.promises.mkdir(path.dirname(filePath), { recursive: true });
    const payload = {
      pinned: normalizeIdList(state.pinned),
      disabled: normalizeIdList(state.disabled),
    };
    const tempPath = `${filePath}.${process.pid}.${Date.now()}.tmp`;
    await fs.promises.writeFile(tempPath, `${JSON.stringify(payload, null, 2)}\n`, "utf8");
    await fs.promises.rename(tempPath, filePath);
    stateCache.set(profile, payload);
    return payload;
  }

  // Extensions ship localized names as `__MSG_name__`, so the raw manifest string is not
  // what the user should see. Resolve against the packaged locales, preferring Korean.
  function resolveLocalizedMessage(extensionDir: any, manifest: any, value: any) {
    const raw = typeof value === "string" ? value.trim() : "";
    const match = /^__MSG_(.+)__$/.exec(raw);
    if (!match) return raw;
    const key = match[1] || "";
    if (!key) return raw;
    const localesDir = path.join(extensionDir, "_locales");
    const candidates = ["ko", manifest?.default_locale, "en", "en_US"].filter(Boolean);
    for (const locale of candidates) {
      try {
        const messagesPath = path.join(localesDir, locale, "messages.json");
        const messages = JSON.parse(fs.readFileSync(messagesPath, "utf8"));
        const entry = messages?.[key];
        if (entry && typeof entry.message === "string" && entry.message.trim()) {
          return entry.message.trim();
        }
      } catch {
        // try the next locale
      }
    }
    return key;
  }

  function pickIconPath(manifest: any) {
    const icons = manifest?.icons;
    if (icons && typeof icons === "object") {
      const sizes = Object.keys(icons)
        .map((size) => Number(size))
        .filter((size) => Number.isFinite(size) && size > 0)
        .sort((a, b) => a - b);
      // 48 is sharp at toolbar size without shipping a 128px blob over IPC.
      const preferred = sizes.find((size) => size >= 48) ?? sizes[sizes.length - 1];
      if (preferred && typeof icons[String(preferred)] === "string") return icons[String(preferred)];
    }
    const actionIcon = manifest?.action?.default_icon || manifest?.browser_action?.default_icon;
    if (typeof actionIcon === "string") return actionIcon;
    if (actionIcon && typeof actionIcon === "object") {
      const first = Object.values(actionIcon).find((value) => typeof value === "string");
      if (typeof first === "string") return first;
    }
    return null;
  }

  function readIconDataUrl(extensionDir: any, manifest: any) {
    const relativePath = pickIconPath(manifest);
    if (!relativePath) return null;
    const absolutePath = path.join(extensionDir, relativePath);
    if (iconCache.has(absolutePath)) return iconCache.get(absolutePath);
    try {
      const buffer = fs.readFileSync(absolutePath);
      const extension = path.extname(absolutePath).toLowerCase();
      const mime = extension === ".svg" ? "image/svg+xml" : extension === ".jpg" || extension === ".jpeg" ? "image/jpeg" : "image/png";
      const dataUrl = `data:${mime};base64,${buffer.toString("base64")}`;
      iconCache.set(absolutePath, dataUrl);
      return dataUrl;
    } catch {
      return null;
    }
  }

  // Installed extensions are discovered from disk, not from the live session, so a
  // disabled extension still appears in the manager with its switch off.
  async function discoverInstalled(extensionsPath: any) {
    const installed: any[] = [];
    let idDirs: string[] = [];
    try {
      idDirs = await fs.promises.readdir(extensionsPath);
    } catch {
      return installed;
    }
    for (const id of idDirs) {
      const idDir = path.join(extensionsPath, id);
      try {
        const stat = await fs.promises.stat(idDir);
        if (!stat.isDirectory()) continue;
      } catch {
        continue;
      }
      let versionDirs: string[] = [];
      try {
        versionDirs = await fs.promises.readdir(idDir);
      } catch {
        continue;
      }
      // Versioned layout: <id>/<version>_0/manifest.json. Pick the highest version.
      const candidates: Array<{ dir: any; manifest: any; version: string }> = [];
      for (const versionDir of versionDirs) {
        const dir = path.join(idDir, versionDir);
        try {
          const manifestPath = path.join(dir, "manifest.json");
          const manifest = JSON.parse(await fs.promises.readFile(manifestPath, "utf8"));
          candidates.push({ dir, manifest, version: String(manifest.version || versionDir) });
        } catch {
          continue;
        }
      }
      if (candidates.length === 0) continue;
      candidates.sort((a, b) => a.version.localeCompare(b.version, undefined, { numeric: true }));
      const chosen = candidates[candidates.length - 1];
      if (!chosen) continue;
      const manifest = chosen.manifest;
      installed.push({
        id,
        dir: chosen.dir,
        version: chosen.version,
        name: resolveLocalizedMessage(chosen.dir, manifest, manifest.name) || id,
        description: resolveLocalizedMessage(chosen.dir, manifest, manifest.description) || "",
        iconDataUrl: readIconDataUrl(chosen.dir, manifest),
        optionsPath: manifest?.options_page || manifest?.options_ui?.page || null,
        manifestVersion: manifest?.manifest_version || null,
      });
    }
    installed.sort((a, b) => a.name.localeCompare(b.name));
    return installed;
  }

  // Registers the chrome.* preload for frames and service workers. This must happen before
  // the frame that needs it exists: Electron applies a preload only to frames created after
  // registration, so a guest attached earlier never gains the API retroactively.
  function createExtensionBridge(sessionHandle: any) {
    const extensionsApi = resolveExtensionsModule();
    if (!extensionsApi || typeof extensionsApi.ElectronChromeExtensions !== "function") {
      return null;
    }
    const bridge = new extensionsApi.ElectronChromeExtensions({ session: sessionHandle });
    guardRouterListenerRegistration(bridge);
    // Registered after the package's own preloads so it can augment what they injected.
    registerCaptureVisibleTabPreload(sessionHandle);
    return bridge;
  }

  // electron-chrome-extensions throws from ExtensionRouter.addListener when the extension id
  // is not registered in the session, and that call runs inside the package's
  // ipcMain.on("crx-add-listener") handler. An uncaught throw there is not a rejected promise:
  // Electron shows "A JavaScript error occurred in the main process" and the whole desktop
  // shell is compromised. A frame or service worker that outlives its extension (just
  // disabled, just uninstalled, or unloaded while its popup was open) is enough to trigger it.
  // The router belongs to the bridge instance we construct, so the instance method is
  // shadowed instead of mutating the shared prototype: a listener for an extension that is no
  // longer registered is dropped, not fatal.
  function guardRouterListenerRegistration(bridge: any) {
    const router = bridge?.ctx?.router;
    if (!router || typeof router.addListener !== "function") return;
    if (router.__kaitListenerGuard) return;
    const original = router.addListener.bind(router);
    router.addListener = (listener: any, extensionId: any, eventName: any) => {
      try {
        return original(listener, extensionId, eventName);
      } catch (error) {
        logWarn(
          `[KAIT Desktop] Dropped a '${eventName}' listener from an unregistered extension (${extensionId}).`,
          error
        );
        return undefined;
      }
    };
    router.__kaitListenerGuard = true;
  }

  // electron-chrome-extensions 4.10.0 implements no chrome.tabs.captureVisibleTab, so
  // extensions that screenshot the page fail with "is not a function". The package injects
  // `chrome` into the main world and freezes only the root object, leaving chrome.tabs
  // extensible, so this second preload can add the method. Registration must happen before
  // the extension frame exists: Electron only applies a preload to frames created after it.
  function registerCaptureVisibleTabPreload(sessionHandle: any) {
    try {
      if (!sessionHandle || typeof sessionHandle.registerPreloadScript !== "function") return;
      const filePath = path.join(__dirname, "captureVisibleTab.preload.js");
      if (!fs.existsSync(filePath)) {
        logWarn(`[KAIT Desktop] captureVisibleTab preload missing at ${filePath}.`);
        return;
      }
      sessionHandle.registerPreloadScript({ id: CAPTURE_VISIBLE_TAB_PRELOAD_ID, type: "frame", filePath });
      sessionHandle.registerPreloadScript({
        id: `${CAPTURE_VISIBLE_TAB_PRELOAD_ID}-worker`,
        type: "service-worker",
        filePath,
      });
    } catch (error) {
      logWarn("[KAIT Desktop] Failed to register the captureVisibleTab preload.", error);
    }
  }

  // Loading is owned here rather than delegated to the store package, because the disabled set
  // is ours and the package has no skip list. Asking it to load starts the service worker of
  // every installed extension and only unloads the disabled ones afterwards; a worker that
  // outlives its extension then registers chrome.* listeners for an id the extension router no
  // longer knows. Loading only what the user enabled removes that source instead of racing it.
  async function loadEnabledExtensions(profileName: any, sessionHandle: any, disabledIds: string[]) {
    const extensionsPath = getExtensionsPath(profileName);
    const installed = await discoverInstalled(extensionsPath);
    const sessionExtensions = sessionHandle.extensions || sessionHandle;
    const disabled = new Set(disabledIds);
    for (const entry of installed) {
      if (disabled.has(entry.id)) continue;
      try {
        if (sessionExtensions.getExtension?.(entry.id)) continue;
        const extension = await sessionExtensions.loadExtension(entry.dir);
        // Same eager worker start the store package performs, so a freshly enabled extension
        // answers its first message instead of waiting for the next navigation to wake it.
        if (extension?.manifest?.manifest_version === 3 && extension.manifest.background?.service_worker) {
          const scope = `chrome-extension://${extension.id}`;
          await sessionHandle.serviceWorkers?.startWorkerForScope?.(scope)?.catch?.(() => undefined);
        }
      } catch (error) {
        logWarn(`[KAIT Desktop] Failed to load extension ${entry.id} for ${profileName}.`, error);
      }
    }
  }

  // Everything that can take time: disk, network, and loading the installed extensions.
  // The caller creates the bridge first so preload registration never waits on any of it.
  async function prepareSession(
    profileName: any,
    partition: any,
    sessionHandle: any,
    chromeExtensions: any
  ) {
    const extensionsPath = getExtensionsPath(profileName);
    await fs.promises.mkdir(extensionsPath, { recursive: true });

    // The store package is optional: without it the user cannot install anything new, but the
    // management surface must still work on whatever is already on disk.
    const webStore = resolveWebStoreModule();
    if (webStore && typeof webStore.installChromeWebStore === "function") {
      // Enables the store's install path for this session without letting it load extensions:
      // loading is ours so a disabled extension never starts at all. A failure here must not
      // take the management surface down with it: the user can still list, pin, and switch off
      // whatever is already on disk.
      try {
        await webStore.installChromeWebStore({
          session: sessionHandle,
          extensionsPath,
          autoUpdate: true,
          loadExtensions: false,
        });
      } catch (error) {
        logWarn(`[KAIT Desktop] Chrome Web Store install path failed for ${profileName}.`, error);
      }
    }

    const state = await readExtensionState(profileName);
    await loadEnabledExtensions(profileName, sessionHandle, state.disabled);

    // Defence in depth: if anything else in the chain loaded a disabled extension anyway,
    // unload it here. Electron has no disable-without-unload, so this is the only option.
    const sessionExtensions = sessionHandle.extensions || sessionHandle;
    for (const disabledId of state.disabled) {
      try {
        if (sessionExtensions.getExtension?.(disabledId)) {
          sessionExtensions.removeExtension(disabledId);
        }
      } catch (error) {
        logWarn(`[KAIT Desktop] Failed to unload disabled extension ${disabledId}.`, error);
      }
    }

    const runtime = { extensionsPath, chromeExtensions, sessionHandle, profileName };
    liveRuntimes.set(partition, runtime);
    return runtime;
  }

  // Guests are tracked per partition so chrome.tabs.captureVisibleTab can find the tab the
  // user is actually looking at. The extension popup that calls it is a separate window.
  const trackedGuests = new Map<string, any[]>();

  function registerGuest(partition: any, guest: any) {
    const prepared = preparedSessions.get(partition);
    if (!prepared) {
      // The guest can attach before bootstrap finishes; hold it until the runtime is ready.
      if (!pendingGuests.has(partition)) pendingGuests.set(partition, new Set());
      pendingGuests.get(partition)!.add(guest);
      return;
    }
    void prepared
      .then((runtime) => {
        if (!runtime?.chromeExtensions) return;
        const ownerWindow = typeof guest.getOwnerBrowserWindow === "function" ? guest.getOwnerBrowserWindow() : null;
        if (!ownerWindow) return;
        runtime.chromeExtensions.addTab(guest, ownerWindow);
        if (typeof runtime.chromeExtensions.selectTab === "function") {
          runtime.chromeExtensions.selectTab(guest);
        }
        const tracked = trackedGuests.get(partition) || [];
        if (!tracked.includes(guest)) tracked.push(guest);
        trackedGuests.set(partition, tracked);
      })
      .catch((error) => {
        logWarn(`[KAIT Desktop] Failed to register browser guest as an extension tab (${partition}).`, error);
      });
  }

  function flushPendingGuests(partition: any) {
    const guests = pendingGuests.get(partition);
    if (!guests || guests.size === 0) return;
    pendingGuests.delete(partition);
    for (const guest of guests) {
      registerGuest(partition, guest);
    }
  }

  const removeBootstrapHandler = browserProfileService.registerSessionBootstrapHandler(
    ({ profileName, partition, session: sessionHandle }: any) => {
      if (!partition || !sessionHandle) return;
      if (preparedSessions.has(partition)) return;

      // Register the preload synchronously, before this handler returns. getPartition()
      // awaits the bootstrap handlers and the renderer creates its <webview> as soon as
      // that resolves, so anything deferred past this point would leave the session's first
      // guest without chrome.* until it happened to navigate again.
      const chromeExtensions = createExtensionBridge(sessionHandle);

      const preparation = prepareSession(profileName, partition, sessionHandle, chromeExtensions).catch(
        (error) => {
          logWarn(`[KAIT Desktop] Failed to prepare Chrome extension support for ${profileName}.`, error);
          return null;
        }
      );
      preparedSessions.set(partition, preparation);
      void preparation.then(() => flushPendingGuests(partition));
    }
  );

  function onWebContentsCreated(_event: any, contents: any) {
    try {
      if (!contents || typeof contents.getType !== "function") return;
      if (contents.getType() !== "webview") return;
      const guestSession = contents.session;
      if (!guestSession) return;
      // Reuse the profile service's own session->profile mapping so the partition key here
      // is exactly the one bootstrap used, instead of a second, drifting derivation.
      const profileName = browserProfileService.resolveProfileNameForSession(guestSession);
      if (!profileName) return;
      const partition = browserProfileService.getBrowserPartition(profileName);
      registerGuest(partition, contents);
    } catch (error) {
      logWarn("[KAIT Desktop] Failed to inspect a new browser guest for extension support.", error);
    }
  }

  app.on("web-contents-created", onWebContentsCreated);

  function resolveRuntime(profileName: any) {
    const profile = browserProfileService.resolveProfileName(profileName);
    const partition = browserProfileService.getBrowserPartition(profile);
    return { profile, partition, runtime: liveRuntimes.get(partition) || null };
  }

  async function waitForRuntime(profileName: any) {
    const { profile, partition } = resolveRuntime(profileName);
    const existing = liveRuntimes.get(partition);
    if (existing) return { profile, partition, runtime: existing };
    const preparation = preparedSessions.get(partition);
    if (!preparation) return { profile, partition, runtime: null };
    try {
      const runtime = await preparation;
      return { profile, partition, runtime };
    } catch {
      return { profile, partition, runtime: null };
    }
  }

  async function listInstalledExtensions(profileName: any = DEFAULT_PROFILE_NAME) {
    try {
      const { profile, runtime } = await waitForRuntime(profileName);
      const extensionsPath = getExtensionsPath(profile);
      const installed = await discoverInstalled(extensionsPath);
      const state = await readExtensionState(profile);
      const sessionExtensions = runtime?.sessionHandle
        ? runtime.sessionHandle.extensions || runtime.sessionHandle
        : null;

      const items = installed.map((entry) => {
        const loaded = Boolean(sessionExtensions?.getExtension?.(entry.id));
        // Without a live session nothing can be observed, so fall back to the persisted
        // intent instead of reporting every extension as off. The store package loads all
        // extensions that are not in the disabled set, so this is what the user will get.
        const enabled = runtime?.sessionHandle ? loaded : !state.disabled.includes(entry.id);
        return {
          id: entry.id,
          name: entry.name,
          description: entry.description,
          version: entry.version,
          iconDataUrl: entry.iconDataUrl,
          manifestVersion: entry.manifestVersion,
          enabled,
          pinned: state.pinned.includes(entry.id),
          optionsUrl: entry.optionsPath ? `chrome-extension://${entry.id}/${entry.optionsPath}` : null,
        };
      });

      // Pinned order is the user's, not alphabetical.
      const pinnedOrder = state.pinned;
      items.sort((a, b) => {
        const aIndex = pinnedOrder.indexOf(a.id);
        const bIndex = pinnedOrder.indexOf(b.id);
        if (aIndex !== -1 && bIndex !== -1) return aIndex - bIndex;
        if (aIndex !== -1) return -1;
        if (bIndex !== -1) return 1;
        return a.name.localeCompare(b.name);
      });

      return {
        success: true,
        profileName: profile,
        runtimeReady: Boolean(runtime),
        extensionsPath,
        items,
      };
    } catch (error) {
      return { success: false, error: (error as Error)?.message || String(error) };
    }
  }

  async function setExtensionEnabled(profileName: any, extensionId: any, enabled: any) {
    const id = typeof extensionId === "string" ? extensionId.trim() : "";
    if (!id) return { success: false, error: "An extension id is required" };
    try {
      const { profile, runtime } = await waitForRuntime(profileName);
      if (!runtime?.sessionHandle) {
        return { success: false, error: "The browser session is not ready yet" };
      }
      const sessionExtensions = runtime.sessionHandle.extensions || runtime.sessionHandle;
      const state = await readExtensionState(profile);
      const disabled = new Set(state.disabled);

      if (enabled) {
        if (!sessionExtensions.getExtension?.(id)) {
          const installed = await discoverInstalled(getExtensionsPath(profile));
          const target = installed.find((entry) => entry.id === id);
          if (!target) return { success: false, error: "That extension is not installed" };
          await sessionExtensions.loadExtension(target.dir);
        }
        disabled.delete(id);
      } else {
        if (sessionExtensions.getExtension?.(id)) {
          sessionExtensions.removeExtension(id);
        }
        disabled.add(id);
      }

      await writeExtensionState(profile, { ...state, disabled: Array.from(disabled) });
      return { success: true, enabled: Boolean(enabled) };
    } catch (error) {
      return { success: false, error: (error as Error)?.message || String(error) };
    }
  }

  async function setExtensionPinned(profileName: any, extensionId: any, pinned: any) {
    const id = typeof extensionId === "string" ? extensionId.trim() : "";
    if (!id) return { success: false, error: "An extension id is required" };
    try {
      const profile = browserProfileService.resolveProfileName(profileName);
      const state = await readExtensionState(profile);
      const next = new Set(state.pinned);
      if (pinned) next.add(id);
      else next.delete(id);
      const saved = await writeExtensionState(profile, { ...state, pinned: Array.from(next) });
      return { success: true, pinned: saved.pinned };
    } catch (error) {
      return { success: false, error: (error as Error)?.message || String(error) };
    }
  }

  async function uninstallExtension(profileName: any, extensionId: any) {
    const id = typeof extensionId === "string" ? extensionId.trim() : "";
    if (!id) return { success: false, error: "An extension id is required" };
    try {
      const { profile, runtime } = await waitForRuntime(profileName);
      const webStore = resolveWebStoreModule();
      const extensionsPath = getExtensionsPath(profile);

      if (webStore && typeof webStore.uninstallExtension === "function") {
        // Removes it from the session and deletes the installed directory.
        await webStore.uninstallExtension(id, {
          session: runtime?.sessionHandle,
          extensionsPath,
        });
      } else {
        const sessionExtensions = runtime?.sessionHandle
          ? runtime.sessionHandle.extensions || runtime.sessionHandle
          : null;
        try {
          sessionExtensions?.removeExtension?.(id);
        } catch {
          // already unloaded
        }
        await fs.promises.rm(path.join(extensionsPath, id), { recursive: true, force: true });
      }

      const state = await readExtensionState(profile);
      await writeExtensionState(profile, {
        pinned: state.pinned.filter((entry: string) => entry !== id),
        disabled: state.disabled.filter((entry: string) => entry !== id),
      });
      return { success: true };
    } catch (error) {
      return { success: false, error: (error as Error)?.message || String(error) };
    }
  }

  // Clicking a pinned icon must behave like Chrome: open the extension's popup when it has
  // one, otherwise dispatch its click handler.
  async function openExtensionPopup(profileName: any, extensionId: any, anchorRect: any) {
    const id = typeof extensionId === "string" ? extensionId.trim() : "";
    if (!id) return { success: false, error: "An extension id is required" };
    try {
      const { runtime } = await waitForRuntime(profileName);
      const browserAction = runtime?.chromeExtensions?.api?.browserAction;
      if (!browserAction || typeof browserAction.activate !== "function") {
        return { success: false, error: "The extension runtime is not ready yet" };
      }
      const rect = anchorRect && typeof anchorRect === "object" ? anchorRect : { x: 0, y: 0, width: 0, height: 0 };
      browserAction.activate(
        { type: "frame", sender: null },
        {
          eventType: "click",
          extensionId: id,
          tabId: -1,
          anchorRect: {
            x: Number(rect.x) || 0,
            y: Number(rect.y) || 0,
            width: Number(rect.width) || 0,
            height: Number(rect.height) || 0,
          },
          alignment: "bottom right",
        }
      );
      return { success: true };
    } catch (error) {
      return { success: false, error: (error as Error)?.message || String(error) };
    }
  }

  // Resolves the tab a captureVisibleTab call should photograph. The caller is an extension
  // popup or service worker, never the page itself, so the target comes from what this profile
  // has tracked as a browser guest rather than from the IPC sender.
  function resolveCaptureTarget(partition: any, request: any) {
    const tracked = trackedGuests.get(partition) || [];
    const live = tracked.filter((guest: any) => guest && !guest.isDestroyed());
    if (live.length === 0) return null;
    const requestedWindowId = request && typeof request.windowId === "number" ? request.windowId : null;
    if (requestedWindowId !== null) {
      const inWindow = live.filter((guest: any) => {
        const owner = typeof guest.getOwnerBrowserWindow === "function" ? guest.getOwnerBrowserWindow() : null;
        return owner && !owner.isDestroyed() && owner.id === requestedWindowId;
      });
      if (inWindow.length > 0) return inWindow[inWindow.length - 1];
    }
    const focused = live.find((guest: any) => {
      try {
        return typeof guest.isFocused === "function" && guest.isFocused();
      } catch {
        return false;
      }
    });
    return focused || live[live.length - 1];
  }

  // chrome.tabs.captureVisibleTab: photograph the visible area of the active tab.
  async function captureVisibleTab(partition: any, request: any) {
    const target = resolveCaptureTarget(partition, request);
    if (!target) {
      throw new Error("No visible browser tab is available to capture");
    }
    const image = await target.capturePage();
    if (!image || (typeof image.isEmpty === "function" && image.isEmpty())) {
      throw new Error("The captured image was empty");
    }
    const options = (request && request.options) || {};
    if (String(options.format || "png").toLowerCase() === "jpeg") {
      const quality = Number.isFinite(Number(options.quality)) ? Number(options.quality) : 90;
      return `data:image/jpeg;base64,${image.toJPEG(Math.min(100, Math.max(1, quality))).toString("base64")}`;
    }
    return image.toDataURL();
  }

  function registerCaptureVisibleTabHandler(ipcMain: any) {
    if (!ipcMain || typeof ipcMain.handle !== "function") return;
    ipcMain.handle(CAPTURE_VISIBLE_TAB_CHANNEL, async (event: any, request: any) => {
      // The sender is the extension frame; its session identifies the profile whose tab we
      // photograph. Without this the capture could cross profiles.
      const senderSession = event && event.sender ? event.sender.session : null;
      const profileName = senderSession
        ? browserProfileService.resolveProfileNameForSession(senderSession)
        : null;
      if (!profileName) {
        throw new Error("captureVisibleTab was called from an unknown browser profile");
      }
      const partition = browserProfileService.getBrowserPartition(profileName);
      return captureVisibleTab(partition, request);
    });
  }

  function dispose() {
    removeBootstrapHandler?.();
    app.removeListener?.("web-contents-created", onWebContentsCreated);
    preparedSessions.clear();
    pendingGuests.clear();
    liveRuntimes.clear();
    iconCache.clear();
    stateCache.clear();
  }

  function getState() {
    return {
      success: true,
      preparedProfiles: preparedSessions.size,
    };
  }

  return {
    dispose,
    getExtensionsPath,
    getState,
    listInstalledExtensions,
    openExtensionPopup,
    registerIpcHandlers(ipcMain: any, channels = BROWSER_IPC_CHANNELS) {
      registerCaptureVisibleTabHandler(ipcMain);
      if (channels.getExtensionWebStoreState) {
        ipcMain.handle(channels.getExtensionWebStoreState, async () => getState());
      }
      if (channels.listStoreExtensions) {
        ipcMain.handle(channels.listStoreExtensions, async (_event: any, profileName: any = DEFAULT_PROFILE_NAME) =>
          listInstalledExtensions(profileName)
        );
      }
      if (channels.setStoreExtensionEnabled) {
        ipcMain.handle(
          channels.setStoreExtensionEnabled,
          async (_event: any, profileName: any = DEFAULT_PROFILE_NAME, extensionId: any, enabled: any) =>
            setExtensionEnabled(profileName, extensionId, enabled)
        );
      }
      if (channels.setStoreExtensionPinned) {
        ipcMain.handle(
          channels.setStoreExtensionPinned,
          async (_event: any, profileName: any = DEFAULT_PROFILE_NAME, extensionId: any, pinned: any) =>
            setExtensionPinned(profileName, extensionId, pinned)
        );
      }
      if (channels.uninstallStoreExtension) {
        ipcMain.handle(
          channels.uninstallStoreExtension,
          async (_event: any, profileName: any = DEFAULT_PROFILE_NAME, extensionId: any) =>
            uninstallExtension(profileName, extensionId)
        );
      }
      if (channels.openStoreExtensionPopup) {
        ipcMain.handle(
          channels.openStoreExtensionPopup,
          async (_event: any, profileName: any = DEFAULT_PROFILE_NAME, extensionId: any, anchorRect: any) =>
            openExtensionPopup(profileName, extensionId, anchorRect)
        );
      }
    },
    setExtensionEnabled,
    setExtensionPinned,
    uninstallExtension,
  };
}

module.exports = {
  EXTENSION_STATE_FILENAME,
  createExtensionWebStoreService,
};
