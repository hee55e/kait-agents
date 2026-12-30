const { DISPLAY_HOST_IPC_CHANNELS } = require("./ipcChannels");
const { describeHostWindow, getDesktopWindowRole, normalizeDesktopWindowRole } = require("./windowRoles");

const DISPLAY_HOST_STATE_FILENAME = "display_host_state.json";
const DISPLAY_HOST_STATE_VERSION = 1;
const MIN_WINDOW_WIDTH = 320;
const MIN_WINDOW_HEIGHT = 240;
const MIN_ZOOM_FACTOR = 0.25;
const MAX_ZOOM_FACTOR = 3;

function nowIso() {
  return new Date().toISOString();
}

function toFiniteNumber(value: any, fallback: number | null = null): number | null {
  const parsed = typeof value === "number" ? value : Number(value);
  return Number.isFinite(parsed) ? parsed : fallback;
}

function roundNumber(value: any, fallback = 0): number {
  const parsed = toFiniteNumber(value, fallback);
  return Math.round(parsed === null ? fallback : parsed);
}

function clampNumber(value: any, min: number, max: number): number {
  const parsed = toFiniteNumber(value, min);
  const next = parsed === null ? min : parsed;
  return Math.min(Math.max(next, min), max);
}

function normalizeRect(input: any) {
  if (!input || typeof input !== "object") return null;
  const x = toFiniteNumber(input.x);
  const y = toFiniteNumber(input.y);
  const width = toFiniteNumber(input.width);
  const height = toFiniteNumber(input.height);
  if (x === null || y === null || width === null || height === null) return null;
  if (width <= 0 || height <= 0) return null;
  return {
    x: Math.round(x),
    y: Math.round(y),
    width: Math.round(width),
    height: Math.round(height),
  };
}

function normalizeSize(input: any) {
  if (!input || typeof input !== "object") return null;
  const width = toFiniteNumber(input.width);
  const height = toFiniteNumber(input.height);
  if (width === null || height === null || width <= 0 || height <= 0) return null;
  return { width: Math.round(width), height: Math.round(height) };
}

function sanitizeWindowBounds(input: any) {
  const rect = normalizeRect(input);
  if (!rect) return null;
  return {
    x: rect.x,
    y: rect.y,
    width: Math.max(MIN_WINDOW_WIDTH, rect.width),
    height: Math.max(MIN_WINDOW_HEIGHT, rect.height),
  };
}

function rectIntersects(a: any, b: any): boolean {
  const left = Math.max(a.x, b.x);
  const right = Math.min(a.x + a.width, b.x + b.width);
  const top = Math.max(a.y, b.y);
  const bottom = Math.min(a.y + a.height, b.y + b.height);
  return right > left && bottom > top;
}

function clampRectToWorkArea(rect: any, workArea: any) {
  const safeRect = sanitizeWindowBounds(rect);
  const safeWorkArea = normalizeRect(workArea);
  if (!safeRect || !safeWorkArea) return safeRect;

  const width = Math.min(Math.max(MIN_WINDOW_WIDTH, safeRect.width), Math.max(MIN_WINDOW_WIDTH, safeWorkArea.width));
  const height = Math.min(Math.max(MIN_WINDOW_HEIGHT, safeRect.height), Math.max(MIN_WINDOW_HEIGHT, safeWorkArea.height));
  const minX = safeWorkArea.x;
  const maxX = safeWorkArea.x + safeWorkArea.width - width;
  const minY = safeWorkArea.y;
  const maxY = safeWorkArea.y + safeWorkArea.height - height;

  return {
    x: roundNumber(clampNumber(safeRect.x, minX, Math.max(minX, maxX))),
    y: roundNumber(clampNumber(safeRect.y, minY, Math.max(minY, maxY))),
    width,
    height,
  };
}

function readDisplayRect(display: any, key: "bounds" | "workArea" | "size") {
  if (key === "size") {
    return normalizeSize(display?.size);
  }
  return normalizeRect(display?.[key]);
}

function normalizeDisplay(display: any, primaryDisplayId: any = null) {
  if (!display || typeof display !== "object") return null;
  const bounds = readDisplayRect(display, "bounds");
  const workArea = readDisplayRect(display, "workArea");
  if (!bounds || !workArea) return null;
  const id = typeof display.id === "number" || typeof display.id === "string" ? display.id : null;
  const scaleFactor = toFiniteNumber(display.scaleFactor, 1) ?? 1;
  return {
    id,
    label: typeof display.label === "string" && display.label.trim() ? display.label.trim() : `Display ${id ?? "unknown"}`,
    bounds,
    workArea,
    size: readDisplayRect(display, "size"),
    scaleFactor,
    rotation: toFiniteNumber(display.rotation, 0) ?? 0,
    colorDepth: toFiniteNumber(display.colorDepth, null),
    colorSpace: typeof display.colorSpace === "string" ? display.colorSpace : null,
    depthPerComponent: toFiniteNumber(display.depthPerComponent, null),
    monochrome: Boolean(display.monochrome),
    internal: Boolean(display.internal),
    touchSupport: typeof display.touchSupport === "string" ? display.touchSupport : null,
    accelerometerSupport: typeof display.accelerometerSupport === "string" ? display.accelerometerSupport : null,
    isPrimary: primaryDisplayId != null && id === primaryDisplayId,
  };
}

function resolveDisplayId(value: any) {
  if (typeof value === "number" || typeof value === "string") return value;
  return null;
}

function createUnsupportedPolicy(operation: string) {
  return Object.freeze({
    supported: false,
    operation,
    owner: "operating-system",
    reason: "KAIT observes OS display state but does not mutate monitor orientation or resolution.",
  });
}

function createDesktopDisplayHostService({
  app,
  BrowserWindow,
  screen,
  fs,
  path,
  logger = console,
}: any = {}) {
  if (!BrowserWindow || !screen) {
    throw new Error("createDesktopDisplayHostService requires BrowserWindow and screen dependencies");
  }

  const persistenceTimers = new WeakMap<any, ReturnType<typeof setTimeout>>();
  let screenListenersRegistered = false;
  let screenListenerRegistrationDeferred = false;

  function logWarn(message: string, error?: any) {
    if (logger && typeof logger.warn === "function") {
      logger.warn(message, error);
      return;
    }
    if (logger && typeof logger.log === "function") {
      logger.log(message, error);
    }
  }

  function isAppReadyForScreenAccess() {
    return !app || typeof app.isReady !== "function" || app.isReady();
  }

  function deferScreenListenerRegistrationUntilReady() {
    if (screenListenerRegistrationDeferred || screenListenersRegistered) return;
    screenListenerRegistrationDeferred = true;
    const onReady = () => {
      screenListenerRegistrationDeferred = false;
      registerScreenListeners();
    };

    if (app && typeof app.once === "function") {
      app.once("ready", onReady);
      return;
    }
    if (app && typeof app.whenReady === "function") {
      app.whenReady()
        .then(onReady)
        .catch((error: any) => {
          screenListenerRegistrationDeferred = false;
          logWarn("[KAIT Desktop] Failed to defer display host screen listeners until app ready.", error);
        });
    }
  }

  function getStatePath() {
    if (!app || typeof app.getPath !== "function" || !path || typeof path.join !== "function") return null;
    return path.join(app.getPath("userData"), DISPLAY_HOST_STATE_FILENAME);
  }

  function readState() {
    const fallback = { version: DISPLAY_HOST_STATE_VERSION, windows: {} };
    const statePath = getStatePath();
    if (!statePath || !fs || typeof fs.existsSync !== "function" || !fs.existsSync(statePath)) return fallback;
    try {
      const parsed = JSON.parse(fs.readFileSync(statePath, "utf-8"));
      if (!parsed || typeof parsed !== "object") return fallback;
      return {
        version: DISPLAY_HOST_STATE_VERSION,
        windows: parsed.windows && typeof parsed.windows === "object" ? parsed.windows : {},
      };
    } catch (error) {
      logWarn("[KAIT Desktop] Failed to read display host state.", error);
      return fallback;
    }
  }

  function writeState(state: any) {
    const statePath = getStatePath();
    if (!statePath || !fs || typeof fs.writeFileSync !== "function") return false;
    try {
      if (path && typeof path.dirname === "function" && typeof fs.mkdirSync === "function") {
        fs.mkdirSync(path.dirname(statePath), { recursive: true });
      }
      fs.writeFileSync(statePath, JSON.stringify(state, null, 2), "utf-8");
      return true;
    } catch (error) {
      logWarn("[KAIT Desktop] Failed to write display host state.", error);
      return false;
    }
  }

  function updatePersistedWindow(role: any, updates: any) {
    const normalizedRole = normalizeDesktopWindowRole(role);
    const state = readState();
    state.windows[normalizedRole] = {
      ...(state.windows[normalizedRole] || {}),
      ...updates,
      updatedAt: nowIso(),
    };
    return writeState(state);
  }

  function getPersistedWindowState(role: any) {
    const normalizedRole = normalizeDesktopWindowRole(role);
    const state = readState();
    const entry = state.windows?.[normalizedRole];
    if (!entry || typeof entry !== "object") return null;
    const bounds = sanitizeWindowBounds(entry.bounds);
    const zoomFactor = toFiniteNumber(entry.zoomFactor, null);
    return {
      role: normalizedRole,
      bounds,
      zoomFactor: zoomFactor === null ? null : clampNumber(zoomFactor, MIN_ZOOM_FACTOR, MAX_ZOOM_FACTOR),
      updatedAt: typeof entry.updatedAt === "string" ? entry.updatedAt : null,
    };
  }

  function getAllDisplays() {
    const primary = screen.getPrimaryDisplay?.();
    const primaryId = primary?.id ?? null;
    const displays = typeof screen.getAllDisplays === "function" ? screen.getAllDisplays() : [primary];
    return (Array.isArray(displays) ? displays : [])
      .map((display) => normalizeDisplay(display, primaryId))
      .filter(Boolean);
  }

  function getPrimaryDisplayInfo() {
    const primary = screen.getPrimaryDisplay?.();
    return normalizeDisplay(primary, primary?.id ?? null);
  }

  function findDisplayById(displayId: any) {
    const targetId = resolveDisplayId(displayId);
    if (targetId === null) return null;
    return getAllDisplays().find((display: any) => display.id === targetId) || null;
  }

  function getDisplayMatchingRect(rect: any) {
    const safeRect = normalizeRect(rect) || getPrimaryDisplayInfo()?.workArea;
    if (!safeRect) return getPrimaryDisplayInfo();
    const display = typeof screen.getDisplayMatching === "function" ? screen.getDisplayMatching(safeRect) : null;
    return normalizeDisplay(display, screen.getPrimaryDisplay?.()?.id ?? null) || getPrimaryDisplayInfo();
  }

  function getSenderWindow(event: any) {
    try {
      return BrowserWindow.fromWebContents(event?.sender) || null;
    } catch {
      return null;
    }
  }

  function safeInvoke(target: any, method: string, fallback: any = null) {
    try {
      if (!target || typeof target[method] !== "function") return fallback;
      return target[method]();
    } catch {
      return fallback;
    }
  }

  function getWindowBounds(win: any) {
    return normalizeRect(safeInvoke(win, "getBounds"));
  }

  function getWindowContentBounds(win: any) {
    return normalizeRect(safeInvoke(win, "getContentBounds"));
  }

  function getWindowNormalBounds(win: any) {
    return normalizeRect(safeInvoke(win, "getNormalBounds"));
  }

  function getWindowZoomFactor(win: any) {
    const factor = toFiniteNumber(safeInvoke(win?.webContents, "getZoomFactor", 1), 1) ?? 1;
    return clampNumber(factor, MIN_ZOOM_FACTOR, MAX_ZOOM_FACTOR);
  }

  function describeWindow(win: any) {
    if (!win || (typeof win.isDestroyed === "function" && win.isDestroyed())) return null;
    const bounds = getWindowBounds(win);
    const display = getDisplayMatchingRect(bounds || getPrimaryDisplayInfo()?.workArea);
    const role = getDesktopWindowRole(win);
    return {
      role,
      windowId: typeof win.id === "number" ? win.id : null,
      bounds,
      contentBounds: getWindowContentBounds(win),
      normalBounds: getWindowNormalBounds(win),
      position: bounds ? { x: bounds.x, y: bounds.y } : null,
      size: bounds ? { width: bounds.width, height: bounds.height } : null,
      isFullScreen: Boolean(safeInvoke(win, "isFullScreen", false)),
      isMaximized: Boolean(safeInvoke(win, "isMaximized", false)),
      isMinimized: Boolean(safeInvoke(win, "isMinimized", false)),
      isVisible: Boolean(safeInvoke(win, "isVisible", false)),
      zoomFactor: getWindowZoomFactor(win),
      display,
      persisted: getPersistedWindowState(role),
    };
  }

  function getPolicy() {
    return {
      orientationChange: createUnsupportedPolicy("os-display-orientation-change"),
      resolutionChange: createUnsupportedPolicy("os-resolution-change"),
    };
  }

  function buildEnvironment(win: any) {
    const primary = getPrimaryDisplayInfo();
    const displays = getAllDisplays();
    const windowState = describeWindow(win);
    const current = windowState?.display || primary;
    return {
      success: true,
      updatedAt: nowIso(),
      hostWindow: describeHostWindow(win),
      displays,
      primaryDisplay: primary,
      currentDisplay: current,
      window: windowState,
      policy: getPolicy(),
    };
  }

  function resolveInitialWindowBounds(role: any, fallbackBounds: any) {
    const fallback = sanitizeWindowBounds({ x: fallbackBounds?.x ?? 0, y: fallbackBounds?.y ?? 0, width: fallbackBounds?.width, height: fallbackBounds?.height });
    const persisted = getPersistedWindowState(role)?.bounds;
    if (!persisted) return fallbackBounds;

    const displays = getAllDisplays();
    const visibleOnAnyDisplay = displays.some((display: any) => rectIntersects(persisted, display.workArea || display.bounds));
    const display = visibleOnAnyDisplay ? getDisplayMatchingRect(persisted) : getPrimaryDisplayInfo();
    const clamped = clampRectToWorkArea(persisted, display?.workArea || display?.bounds);
    return clamped || fallback || fallbackBounds;
  }

  function persistWindowState(win: any, reason = "manual") {
    if (!win || (typeof win.isDestroyed === "function" && win.isDestroyed())) return false;
    const role = getDesktopWindowRole(win);
    const isFullScreen = Boolean(safeInvoke(win, "isFullScreen", false));
    const bounds = isFullScreen ? getWindowNormalBounds(win) || getWindowBounds(win) : getWindowBounds(win);
    return updatePersistedWindow(role, {
      bounds: sanitizeWindowBounds(bounds),
      zoomFactor: getWindowZoomFactor(win),
      reason,
    });
  }

  function scheduleWindowPersistence(win: any, reason: string) {
    if (!win || (typeof win.isDestroyed === "function" && win.isDestroyed())) return;
    const prev = persistenceTimers.get(win);
    if (prev) clearTimeout(prev);
    const timer = setTimeout(() => {
      persistenceTimers.delete(win);
      persistWindowState(win, reason);
    }, 350);
    persistenceTimers.set(win, timer);
  }

  function attachWindowPersistence(win: any, role: any) {
    if (!win || typeof win.on !== "function") return () => {};
    const normalizedRole = normalizeDesktopWindowRole(role);
    const handler = () => scheduleWindowPersistence(win, "window-event");
    const events = ["move", "moved", "resize", "resized", "leave-full-screen", "maximize", "unmaximize"];
    for (const eventName of events) {
      try {
        win.on(eventName, handler);
      } catch {}
    }

    const persistedZoom = getPersistedWindowState(normalizedRole)?.zoomFactor;
    if (persistedZoom !== null && persistedZoom !== undefined && win.webContents && typeof win.webContents.setZoomFactor === "function") {
      try {
        win.webContents.setZoomFactor(persistedZoom);
      } catch (error) {
        logWarn("[KAIT Desktop] Failed to restore persisted zoom factor.", error);
      }
    }

    return () => {
      for (const eventName of events) {
        try {
          win.removeListener?.(eventName, handler);
        } catch {}
      }
    };
  }

  function setWindowBounds(win: any, bounds: any, options: any = {}) {
    const safeBounds = sanitizeWindowBounds(bounds);
    if (!safeBounds) {
      return { success: false, error: "Invalid window bounds" };
    }
    if (!win || (typeof win.isDestroyed === "function" && win.isDestroyed())) {
      return { success: false, error: "Window not found" };
    }
    const display = getDisplayMatchingRect(safeBounds) || getPrimaryDisplayInfo();
    const nextBounds = clampRectToWorkArea(safeBounds, display?.workArea || display?.bounds) || safeBounds;

    if (Boolean(safeInvoke(win, "isFullScreen", false)) && typeof win.setFullScreen === "function") {
      win.setFullScreen(false);
    }
    win.setBounds(nextBounds, options.animate !== false);
    if (options.persist !== false) persistWindowState(win, "set-bounds");
    return { success: true, window: describeWindow(win) };
  }

  function resolvePlacementBounds(win: any, display: any, payload: any = {}) {
    const workArea = display?.workArea || display?.bounds;
    const currentBounds = getWindowBounds(win) || { width: 1400, height: 900, x: workArea.x, y: workArea.y };
    const requestedSize = normalizeSize(payload.size);
    const width = Math.min(Math.max(requestedSize?.width ?? currentBounds.width, MIN_WINDOW_WIDTH), workArea.width);
    const height = Math.min(Math.max(requestedSize?.height ?? currentBounds.height, MIN_WINDOW_HEIGHT), workArea.height);
    const margin = Math.max(0, roundNumber(payload.margin, 24));
    const placement = typeof payload.placement === "string" ? payload.placement : "center";

    let x = workArea.x + Math.round((workArea.width - width) / 2);
    let y = workArea.y + Math.round((workArea.height - height) / 2);
    if (placement === "top-left") {
      x = workArea.x + margin;
      y = workArea.y + margin;
    } else if (placement === "top-right") {
      x = workArea.x + workArea.width - width - margin;
      y = workArea.y + margin;
    } else if (placement === "bottom-left") {
      x = workArea.x + margin;
      y = workArea.y + workArea.height - height - margin;
    } else if (placement === "bottom-right") {
      x = workArea.x + workArea.width - width - margin;
      y = workArea.y + workArea.height - height - margin;
    } else if (placement === "fill-work-area") {
      return { x: workArea.x, y: workArea.y, width: workArea.width, height: workArea.height };
    }

    return clampRectToWorkArea({ x, y, width, height }, workArea);
  }

  function withWindowResult(event: any, operation: (win: any) => any) {
    try {
      const win = getSenderWindow(event);
      if (!win) return { success: false, error: "Window not found" };
      return operation(win);
    } catch (error) {
      return { success: false, error: error instanceof Error ? error.message : String(error) };
    }
  }

  function broadcastDisplayEnvironmentChanged(reason: string, detail: any = {}) {
    const channel = DISPLAY_HOST_IPC_CHANNELS.metricsChanged;
    if (!channel || typeof BrowserWindow.getAllWindows !== "function") return;
    const windows = BrowserWindow.getAllWindows();
    for (const win of Array.isArray(windows) ? windows : []) {
      try {
        if (!win || win.isDestroyed?.()) continue;
        win.webContents?.send?.(channel, {
          reason,
          detail,
          environment: buildEnvironment(win),
        });
      } catch (error) {
        logWarn("[KAIT Desktop] Failed to broadcast display environment change.", error);
      }
    }
  }

  function registerScreenListeners() {
    if (screenListenersRegistered) return;
    if (!isAppReadyForScreenAccess()) {
      deferScreenListenerRegistrationUntilReady();
      return;
    }
    if (!screen || typeof screen.on !== "function") return;
    screenListenersRegistered = true;
    screen.on("display-added", (_event: any, display: any) => broadcastDisplayEnvironmentChanged("display-added", { display: normalizeDisplay(display, screen.getPrimaryDisplay?.()?.id ?? null) }));
    screen.on("display-removed", (_event: any, display: any) => broadcastDisplayEnvironmentChanged("display-removed", { display: normalizeDisplay(display, screen.getPrimaryDisplay?.()?.id ?? null) }));
    screen.on("display-metrics-changed", (_event: any, display: any, changedMetrics: any) => broadcastDisplayEnvironmentChanged("display-metrics-changed", {
      display: normalizeDisplay(display, screen.getPrimaryDisplay?.()?.id ?? null),
      changedMetrics: Array.isArray(changedMetrics) ? changedMetrics : [],
    }));
  }

  function registerIpcHandlers(ipcMain: any, channels = DISPLAY_HOST_IPC_CHANNELS) {
    ipcMain.handle(channels.getEnvironment, (event: any) => buildEnvironment(getSenderWindow(event)));
    ipcMain.handle(channels.getWindowState, (event: any) => withWindowResult(event, (win: any) => ({ success: true, hostWindow: describeHostWindow(win), window: describeWindow(win), policy: getPolicy() })));
    ipcMain.handle(channels.listDisplays, () => ({ success: true, displays: getAllDisplays(), primaryDisplay: getPrimaryDisplayInfo(), policy: getPolicy() }));
    ipcMain.handle(channels.getPrimaryDisplay, () => ({ success: true, primaryDisplay: getPrimaryDisplayInfo() }));
    ipcMain.handle(channels.isFullScreen, (event: any) => withWindowResult(event, (win: any) => ({ success: true, isFullScreen: Boolean(safeInvoke(win, "isFullScreen", false)) })));
    ipcMain.handle(channels.setFullScreen, (event: any, payload: any = {}) => withWindowResult(event, (win: any) => {
      const enabled = typeof payload === "boolean" ? payload : Boolean(payload?.enabled);
      if (typeof win.setFullScreen !== "function") return { success: false, error: "Window does not support fullscreen" };
      win.setFullScreen(enabled);
      persistWindowState(win, enabled ? "enter-full-screen" : "leave-full-screen");
      return { success: true, isFullScreen: enabled, window: describeWindow(win) };
    }));
    ipcMain.handle(channels.getWindowBounds, (event: any) => withWindowResult(event, (win: any) => ({ success: true, bounds: getWindowBounds(win), window: describeWindow(win) })));
    ipcMain.handle(channels.setWindowBounds, (event: any, payload: any = {}) => withWindowResult(event, (win: any) => setWindowBounds(win, payload.bounds ?? payload, payload)));
    ipcMain.handle(channels.moveToDisplay, (event: any, payload: any = {}) => withWindowResult(event, (win: any) => {
      const display = findDisplayById(payload.displayId) || getPrimaryDisplayInfo();
      if (!display) return { success: false, error: "Display not found" };
      const nextBounds = resolvePlacementBounds(win, display, payload);
      return setWindowBounds(win, nextBounds, { persist: payload.persist !== false, animate: payload.animate });
    }));
    ipcMain.handle(channels.setPresentationMode, (event: any, payload: any = {}) => withWindowResult(event, (win: any) => {
      const enabled = Boolean(payload.enabled);
      if (enabled) {
        const display = findDisplayById(payload.displayId) || describeWindow(win)?.display || getPrimaryDisplayInfo();
        const workArea = display?.workArea || display?.bounds;
        if (workArea) {
          setWindowBounds(win, workArea, { persist: payload.persist !== false, animate: false });
        }
      }
      if (typeof win.setFullScreen === "function") win.setFullScreen(enabled);
      persistWindowState(win, enabled ? "presentation-mode-on" : "presentation-mode-off");
      return { success: true, presentationMode: enabled, window: describeWindow(win) };
    }));
    ipcMain.handle(channels.setZoomFactor, (event: any, payload: any = {}) => withWindowResult(event, (win: any) => {
      const zoomFactor = clampNumber(payload.zoomFactor ?? payload, MIN_ZOOM_FACTOR, MAX_ZOOM_FACTOR);
      if (!win.webContents || typeof win.webContents.setZoomFactor !== "function") {
        return { success: false, error: "Window does not support zoomFactor" };
      }
      win.webContents.setZoomFactor(zoomFactor);
      persistWindowState(win, "set-zoom-factor");
      return { success: true, zoomFactor, window: describeWindow(win) };
    }));
    ipcMain.handle(channels.getPolicy, () => ({ success: true, policy: getPolicy() }));
    ipcMain.handle(channels.requestOrientationChange, () => ({ success: false, ...getPolicy().orientationChange }));
    ipcMain.handle(channels.requestResolutionChange, () => ({ success: false, ...getPolicy().resolutionChange }));
    registerScreenListeners();
  }

  return {
    attachWindowPersistence,
    buildEnvironment,
    getAllDisplays,
    getPersistedWindowState,
    getPrimaryDisplayInfo,
    persistWindowState,
    registerIpcHandlers,
    resolveInitialWindowBounds,
  };
}

module.exports = {
  createDesktopDisplayHostService,
};
