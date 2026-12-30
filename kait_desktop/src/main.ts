const {
  app,
  BrowserWindow,
  Menu,
  Tray,
  nativeImage,
  dialog,
  shell,
  screen,
  ipcMain,
  clipboard,
  ClipboardItem,
  globalShortcut,
  contentTracing,
  Notification,
  session,
  webContents,
} = require("electron");
const { spawn } = require("child_process");
const fs = require("fs");
const http = require("http");
const net = require("net");
const path = require("path");

// A folder install must not join a developer or NSIS session. Establish this
// before Electron's single-instance lock, including direct launches of KAIT.exe.
const folderClient = app.isPackaged && process.platform === "win32" &&
  require("../package.json").kaitFolderClient === true;
const {
  launchTicket, reportPresentation, waitForPresentation,
  parseFrontIntentArgv, resolveSecondInstanceTarget, resolveStartupWindowTarget,
} = require("./desktop/launchIntent") as typeof import("./desktop/launchIntent");
const presentationId = folderClient ? launchTicket(process.env["KAIT_LAUNCH_TICKET"]) : null;
if (folderClient) {
  const local = process.env["LOCALAPPDATA"];
  if (!local || !path.isAbsolute(local)) throw new Error("Local application data is unavailable");
  const home = path.join(local, "KAIT", "LauncherClient");
  const userData = path.join(home, "desktop");
  fs.mkdirSync(userData, { recursive: true });
  app.setPath("userData", userData);
  app.setPath("sessionData", userData);
  // A launcher opened by a developer shell must not pass a worker role, storage
  // path or another runtime's keys on to a newly installed engine.
  for (const key of Object.keys(process.env)) {
    if (/^(KAIT_|DB_|DATABASE_URL$|REDIS_|SECRET_KEY$|PYTHONPATH$|PYTHONHOME$)/i.test(key)) delete process.env[key];
  }
  process.env["KAIT_DATA_DIR"] = path.join(home, "workspace");
  process.env["KAIT_DESKTOP_DISABLE_AUTO_UPDATE"] = "true";
}

const { createAIBrowserControlService } = require("./browser/aiControlService");
const { createAiContextMenuClaims } = require("./browser/aiContextMenuClaims");
const { createProtectedOwnerLoginRuntime } = require("./desktop/protectedOwnerLoginRuntime") as typeof import("./desktop/protectedOwnerLoginRuntime");
const { attachProtectedOwnerLoginEnginePipe } = require("./desktop/protectedOwnerLoginEnginePipe") as typeof import("./desktop/protectedOwnerLoginEnginePipe");
const { protectedOwnerLoginSites } = require("./desktop/protectedOwnerLoginSites") as typeof import("./desktop/protectedOwnerLoginSites");
const { createManagedExtensionRegistryService } = require("./browser/extensionRegistryService");
const { createContentBlockingRuntimeService } = require("./browser/contentBlockingRuntimeService");
const { createPageTranslationRuntimeService } = require("./browser/pageTranslationRuntimeService");
const { createExtensionWebStoreService } = require("./browser/extensionWebStoreService");
const { createBrowserHistoryService } = require("./browser/browserHistoryService");
const { createBrowserDataService } = require("./browser/browserDataService");
const { createBrowserPermissionsService } = require("./browser/browserPermissionsService");
const { createSecureNetworkRuntimeService } = require("./browser/secureNetworkRuntimeService");
const { BROWSER_IPC_CHANNELS, AI_BROWSER_IPC_CHANNELS } = require("./browser/ipcChannels");
const { createBrowserProfileService } = require("./browser/profileService");
const {
  CHAT_WINDOW_IPC_CHANNELS,
  DISPLAY_HOST_IPC_CHANNELS,
  SYSTEM_DIALOG_IPC_CHANNELS,
  SHELL_PATH_IPC_CHANNELS,
  FILE_OPEN_IPC_CHANNELS,
  INSTALLED_APP_IPC_CHANNELS,
  MOTION_AVATAR_OVERLAY_IPC_CHANNELS,
  TRACE_IPC_CHANNELS,
  TRACE_PROFILER_STATUS_CHANNEL,
  TRACE_STATUS_CHANNEL,
  WINDOW_IPC_CHANNELS,
} = require("./desktop/ipcChannels");
const { createDesktopNotifier } = require("./desktop/notifications");
const { createDesktopTraceService } = require("./desktop/traceService");
const { createDesktopSystemDialogService } = require("./desktop/systemDialogService");
const { createDesktopDisplayHostService } = require("./desktop/displayHostService");
const { createFileOpenIngress, parseFileOpenArgv, secondInstanceFilePaths } = require("./desktop/fileOpenIngress") as typeof import("./desktop/fileOpenIngress");
const { createShellPathService } = require("./desktop/shellPathService");
const {
  createInstalledAppService,
  parseInstalledAppArgv,
  secondInstanceInstalledApp,
} = require("./desktop/installedAppService") as typeof import("./desktop/installedAppService");
const { createDesktopTrayService } = require("./desktop/trayService");
const { createDesktopWebContentsService } = require("./desktop/webContentsService");
const { createDesktopWindowControlService } = require("./desktop/windowControlService");
const {
  DESKTOP_WINDOW_ROLES,
  buildHostWindowInfoArg,
  describeHostWindow,
  setDesktopWindowRole,
} = require("./desktop/windowRoles");
const {
  envFlagEnabled,
  resolveDesktopRuntimePolicy,
} = require("./desktop/runtimePerformancePolicy");
const { createDesktopStartupTiming } = require("./desktop/startupTiming");
const { applyRendererLowMemoryUrlHint } = require("./desktop/rendererMemoryUrl");
const { createDesktopUpdateService } = require("./desktop/updateService");

const { resolveDesktopGpuRuntimePolicy } = require("./desktop/gpuRuntimePolicy");
const { createDesktopGpuRecoveryService } = require("./desktop/gpuRecoveryService");

// The app-level process owner must be claimed before any ready-time boot work.
// Waiting until after engine probing lets rapid startup/shortcut launches run
// concurrent Electron instances long enough to create tray/window churn.
const launchOpenFiles = parseFileOpenArgv(process.argv, Boolean(process.defaultApp), process.cwd());
// Launching an installed app is a distinct intent from opening the main Studio window.
const launchInstalledApp = parseInstalledAppArgv(process.argv);
// The Windows launcher may name one front surface with a fixed switch. Absent or
// unrecognized values mean "no opinion", which keeps the default Studio launch.
const launchFrontIntent = parseFrontIntentArgv(process.argv);
const gotSingleInstanceLock = app.requestSingleInstanceLock({
  openFiles: { version: 1, paths: launchOpenFiles },
  installedApp: launchInstalledApp ? { version: 1, appId: launchInstalledApp } : null,
  front: launchFrontIntent ? { version: 1, target: launchFrontIntent } : null,
  presentationId,
});
if (!gotSingleInstanceLock) {
  app.quit();
}

function envPositiveInt(value: any, defaultValue: any) {
  const parsed = Number.parseInt(String(value ?? ""), 10);
  if (!Number.isFinite(parsed) || parsed <= 0) return defaultValue;
  return parsed;
}

// ==================== Window References ====================
// mainWin과 miniWin은 아래에서 선언됨

let mainWin: import("electron").BrowserWindow | null = null;

const fileOpenIngress = createFileOpenIngress({
  getMainWindow: () => mainWin,
  getMainUrl,
  availableChannel: FILE_OPEN_IPC_CHANNELS.available,
});
// Validate only in the primary process; secondaries transfer the exact parsed paths.
const coldFileOpen = gotSingleInstanceLock ? fileOpenIngress.enqueue(launchOpenFiles) : { accepted: 0, rejected: 0 };
let miniWin: import("electron").BrowserWindow | null = null;
const chatWindows = new Map<number, import("electron").BrowserWindow>();
let motionAvatarOverlayWin: import("electron").BrowserWindow | null = null;
let latestMotionAvatarOverlayState: any = null;
let lastMotionAvatarOverlayBounds: { x: number; y: number; width: number; height: number } | null = null;
let engineProc: ReturnType<typeof spawn> | null = null;
let engineLaunch: { proc: ReturnType<typeof spawn>; cmd: string; args: string[]; env: NodeJS.ProcessEnv; cwd: string; host: string; port: string; closeProtectedLogin?: () => void } | null = null;
let engineStartInFlight: Promise<boolean> | null = null;
let engineStopInFlight: Promise<void> | null = null;
let engineRestartInFlight: Promise<boolean> | null = null;
let engineStopCommand: ReturnType<typeof spawn> | null = null;
let quitInFlight: Promise<boolean> | null = null;
let quitRequested = false;
let quitReady = false;
// Native CLI allows 60s cooperative shutdown plus its bounded fallback. This is
// an observation deadline, never permission for Desktop to force-kill a process.
const ENGINE_STOP_TIMEOUT_MS = 90000;

// ==================== Performance & GPU Optimization ====================
const desktopGpuRuntimePolicy = resolveDesktopGpuRuntimePolicy(process.env);
const openExternalOnDevFailure = envFlagEnabled(process.env["KAIT_DESKTOP_OPEN_EXTERNAL_ON_DEV_FAILURE"], false);

if (desktopGpuRuntimePolicy.disableHardwareAcceleration) {
  app.disableHardwareAcceleration();
  console.warn("[KAIT Desktop] GPU acceleration disabled by KAIT_DESKTOP_DISABLE_GPU");
} else {
  // Chromium's normal GPU policy is the stable default. Forced rasterization is
  // retained only as an explicit diagnostic/benchmark opt-in.
  if (desktopGpuRuntimePolicy.forceGpuRasterization) {
    app.commandLine.appendSwitch("enable-gpu-rasterization");
    console.warn("[KAIT Desktop] Forced GPU rasterization enabled by KAIT_DESKTOP_FORCE_GPU_RASTERIZATION");
  }
  if (desktopGpuRuntimePolicy.unsafeGpuMode) {
    app.commandLine.appendSwitch("ignore-gpu-blocklist");
    app.commandLine.appendSwitch("disable-gpu-process-crash-limit");
    console.warn("[KAIT Desktop] Unsafe GPU mode enabled. This may reduce stability.");
  }
}

// Remove frame rate cap for high-refresh rate monitors (makes UI feel smoother)
const uncapDesktopFrameRate = envFlagEnabled(process.env["KAIT_DESKTOP_UNCAP_FPS"], false);
if (uncapDesktopFrameRate) {
  app.commandLine.appendSwitch("disable-frame-rate-limit");
}

const forceAIBrowserDprOne = envFlagEnabled(process.env["KAIT_AI_BROWSER_FORCE_DPR_1"], true);
if (forceAIBrowserDprOne) {
  app.commandLine.appendSwitch("force-device-scale-factor", "1");
}

// Lift Chromium's 6-connections-per-host cap for the local KAIT engine so
// concurrent session streams are bounded by engine worker capacity
// (graph workers x GRAPH_WORKER_MAX_JOBS), not the HTTP/1.1 connection pool.
const ignoreLocalConnectionLimit = envFlagEnabled(process.env["KAIT_DESKTOP_IGNORE_LOCAL_CONNECTION_LIMIT"], true);
if (ignoreLocalConnectionLimit) {
  app.commandLine.appendSwitch("ignore-connections-limit", "localhost,127.0.0.1");
}

const desktopRuntimePolicy = resolveDesktopRuntimePolicy(process.env);
if (desktopRuntimePolicy.disableBackgroundTimerThrottling) {
  app.commandLine.appendSwitch("disable-background-timer-throttling");
}
if (desktopRuntimePolicy.disableRendererBackgrounding) {
  app.commandLine.appendSwitch("disable-renderer-backgrounding");
}
if (desktopRuntimePolicy.disableNativeWindowOcclusion) {
  app.commandLine.appendSwitch("disable-features", "CalculateNativeWinOcclusion");
}

// ==================== 개발/프로덕션 모드 설정 ====================
const isDev = !folderClient && (process.env["KAIT_DEV_MODE"] === "true" || process.argv.includes("--dev"));
const VITE_DEV_URL = process.env["VITE_DEV_URL"] || "http://127.0.0.1:3001";
const openDevToolsInDev = desktopRuntimePolicy.openDevToolsInDev;

const DEFAULT_ENGINE_HOST = process.env["KAIT_ENGINE_HOST"] || "127.0.0.1";
const ALLOW_PORT_8000 = ["1", "true", "yes", "y", "on"].includes(
  String(process.env["KAIT_ALLOW_PORT_8000"] || "").trim().toLowerCase()
);
const ENV_ENGINE_PORT = Number(process.env["KAIT_ENGINE_PORT"] || "");
const HAS_ENV_ENGINE_PORT =
  Number.isFinite(ENV_ENGINE_PORT) &&
  ENV_ENGINE_PORT > 0 &&
  (ENV_ENGINE_PORT !== 8000 || ALLOW_PORT_8000);

const ENGINE_CONFIG_FILENAME = "engine_config.json";
const DEFAULT_PORT_CANDIDATES = folderClient ? [17810, 17811, 17812] : [17800, 17801, 17802, 17803, 17804, 17805];
const RANDOM_PORT_RANGE = { min: 49152, max: 65535 };
const LOOPBACK_HEALTH_PROBE_TIMEOUT_MS = 1500;
const PACKAGED_ENGINE_READY_TIMEOUT_MS = 120000;

let engineHost = DEFAULT_ENGINE_HOST;
let enginePort = HAS_ENV_ENGINE_PORT ? ENV_ENGINE_PORT : null;
let enginePortResolved = false;
const AUTO_RECOVER_ON_RENDERER_HANG = envFlagEnabled(process.env["KAIT_DESKTOP_AUTO_RECOVER_ON_HANG"], true);
const MAX_RENDERER_RECOVERY_ATTEMPTS = envPositiveInt(process.env["KAIT_DESKTOP_MAX_RENDERER_RECOVERY_ATTEMPTS"], 2);
const RENDERER_RECOVERY_DELAY_MS = envPositiveInt(process.env["KAIT_DESKTOP_RENDERER_RECOVERY_DELAY_MS"], 250);
const rendererRecoveryState = new Map();
const APP_VERSION = (() => {
  try {
    return app.getVersion();
  } catch {
    return "dev";
  }
})();
const startupTiming = createDesktopStartupTiming(console);
startupTiming.mark("process:module-loaded", { isDev, appVersion: APP_VERSION });

const gpuRecoveryService = createDesktopGpuRecoveryService({
  app,
  getWindows: () => BrowserWindow.getAllWindows(),
  logger: console,
  recordEvent: (label: string, details?: Record<string, unknown>) => startupTiming.mark(label, details),
});
gpuRecoveryService.register();
const CACHE_BUST = encodeURIComponent(APP_VERSION);
const PRELOAD_CHANNEL_ARG_PREFIX = "--kait-ipc-channels=";
const PAGE_TRANSLATION_GUEST_PRELOAD_ARG_PREFIX = "--kait-page-translation-guest-preload=";
const PROCESS_RESOURCES_PATH = (process as NodeJS.Process & { resourcesPath?: string }).resourcesPath || "";

// ==================== Browser Domain Services ====================
const browserProfileService = createBrowserProfileService({
  app,
  electronSession: session,
  fs,
  path,
  logger: console,
});
const managedExtensionRegistryService = createManagedExtensionRegistryService({
  browserProfileService,
  fs,
  path,
  logger: console,
});
const contentBlockingRuntimeService = createContentBlockingRuntimeService({
  browserProfileService,
  managedExtensionRegistryService,
  fs,
  path,
  logger: console,
});
const pageTranslationRuntimeService = createPageTranslationRuntimeService({
  app,
  browserProfileService,
  managedExtensionRegistryService,
  fs,
  path,
  env: process.env,
  logger: console,
});
// Chrome Web Store installs per account profile, so extensions follow the signed-in account.
const extensionWebStoreService = createExtensionWebStoreService({
  app,
  browserProfileService,
  fs,
  path,
  logger: console,
});
// VPN-style secure network. The endpoint is the owner's tunnel (local VPN client,
// corporate proxy, or a commercial VPN agent); we own the proxy control, not a tunnel.
const secureNetworkRuntimeService = createSecureNetworkRuntimeService({
  browserProfileService,
  fs,
  path,
  logger: console,
});
// Browsing history is owned here because Electron has no persisted history and
// session.clearData() cannot express a time range.
const browserHistoryService = createBrowserHistoryService({
  app,
  browserProfileService,
  fs,
  path,
  logger: console,
});
// Selective data clearing plus the download list, both profile-scoped.
const browserDataService = createBrowserDataService({
  app,
  browserProfileService,
  historyService: browserHistoryService,
  fs,
  path,
  shell,
  logger: console,
});
// Site permission handlers and their per-profile allow/block store.
const browserPermissionsService = createBrowserPermissionsService({
  browserProfileService,
  fs,
  path,
  logger: console,
});
browserDataService.registerSessionBootstrapHandler();
browserPermissionsService.registerSessionBootstrapHandler();
// AI input registers the context menus it asks for; the guest context-menu handler skips those.
const aiContextMenuClaims = createAiContextMenuClaims();
const aiBrowserControlService = createAIBrowserControlService({
  electronWebContents: webContents,
  clipboard,
  ClipboardItem,
  nativeImage,
  logger: console,
  contextMenuClaims: aiContextMenuClaims,
});
const notifyDesktop = createDesktopNotifier({
  Notification,
  logger: console,
});
const traceService = createDesktopTraceService({
  app,
  contentTracing,
  fs,
  getBroadcastWindows: () => [mainWin, miniWin, ...chatWindows.values()],
  logger: console,
  memoryBudgetMb: desktopRuntimePolicy.memoryBudgetMb,
  notifyDesktop,
  path,
  profilerSampleIntervalMs: desktopRuntimePolicy.profilerSampleIntervalMs,
  shell,
});
const displayHostService = createDesktopDisplayHostService({
  app,
  BrowserWindow,
  fs,
  logger: console,
  path,
  screen,
});
const shellPathService = createShellPathService({
  fs,
  path,
  shell,
  platform: process.platform,
  logger: console,
});
const installedAppService = createInstalledAppService({
  app,
  shell,
  logger: console,
  platform: process.platform,
  defaultApp: Boolean(process.defaultApp),
  execPath: process.execPath,
  appPath: process.argv[1],
  openAppWindow: (appId: string) => openInstalledAppWindow(appId),
  isTrustedSender: (event: any) => isTrustedDesktopSender(event),
});
const updateService = createDesktopUpdateService({
  autoUpdater: (() => {
    try {
      return require("electron-updater").autoUpdater;
    } catch (error: unknown) {
      console.warn("[KAIT Desktop] electron-updater unavailable:", error instanceof Error ? error.message : String(error));
      return null;
    }
  })(),
  app,
  notifyDesktop,
  logger: console,
  isDev,
  env: process.env,
});

function buildPreloadChannelPayload() {
  return encodeURIComponent(JSON.stringify({
    browser: BROWSER_IPC_CHANNELS,
    aiBrowser: AI_BROWSER_IPC_CHANNELS,
    desktop: {
      chatWindow: CHAT_WINDOW_IPC_CHANNELS,
      systemDialog: SYSTEM_DIALOG_IPC_CHANNELS,
      motionAvatarOverlay: MOTION_AVATAR_OVERLAY_IPC_CHANNELS,
      trace: TRACE_IPC_CHANNELS,
      traceStatus: TRACE_STATUS_CHANNEL,
      traceProfilerStatus: TRACE_PROFILER_STATUS_CHANNEL,
      window: WINDOW_IPC_CHANNELS,
      displayHost: DISPLAY_HOST_IPC_CHANNELS,
      shellPath: SHELL_PATH_IPC_CHANNELS,
      fileOpen: FILE_OPEN_IPC_CHANNELS,
      installedApp: INSTALLED_APP_IPC_CHANNELS,
    },
  }));
}

function getRendererAdditionalArguments(role: any = DESKTOP_WINDOW_ROLES.UNKNOWN) {
  return [
    `${PRELOAD_CHANNEL_ARG_PREFIX}${buildPreloadChannelPayload()}`,
    `${PAGE_TRANSLATION_GUEST_PRELOAD_ARG_PREFIX}${encodeURIComponent(getPageTranslationGuestPreloadPath())}`,
    buildHostWindowInfoArg(role),
  ];
}

function getSharedWindowWebPreferences(role: any = DESKTOP_WINDOW_ROLES.UNKNOWN) {
  return {
    nodeIntegration: false,
    contextIsolation: true,
    preload: getPreloadPath(),
    webviewTag: true,
    webSecurity: isDev ? false : true,
    backgroundThrottling: desktopRuntimePolicy.backgroundThrottling,
    additionalArguments: getRendererAdditionalArguments(role),
  };
}

// ==================== Interaction Trace (Perf) ====================
const TRACE_TOGGLE_SHORTCUT = process.platform === "darwin" ? "Command+Shift+9" : "Control+Shift+9";
const DEVTOOLS_TOGGLE_SHORTCUT = process.platform === "darwin" ? "Command+Shift+8" : "Control+Shift+8";

// ==================== URL 생성 ====================
function getEngineUrl() {
  return `http://${engineHost}:${enginePort}`;
}

function getAdvertisedEngineUrl() {
  if (enginePort) {
    return getEngineUrl();
  }

  if (folderClient) return "";
  const config = loadEngineConfig();
  const configPort = normalizePort(config?.engine?.port ?? config?.engine_port ?? config?.port);
  const configHostCandidate = config?.engine?.host ?? config?.engine_host ?? config?.host;
  const advertisedHost =
    typeof configHostCandidate === "string" && configHostCandidate.trim()
      ? configHostCandidate.trim()
      : engineHost;

  if (configPort) {
    return `http://${advertisedHost}:${configPort}`;
  }

  if (HAS_ENV_ENGINE_PORT) {
    return `http://${engineHost}:${ENV_ENGINE_PORT}`;
  }

  if (isDev) {
    return `http://${engineHost}:17801`;
  }

  return "";
}

function getHealthUrl() {
  return `${getEngineUrl()}/health`;
}

function getMainUrl() {
  const rawUrl = isDev
    ? `${VITE_DEV_URL}/?app=desktop&v=${CACHE_BUST}`
    : `${getEngineUrl()}/?app=desktop&v=${CACHE_BUST}`;
  return applyRendererLowMemoryUrlHint(rawUrl, desktopRuntimePolicy.lowMemoryMode);
}

function getLoadingUrl() {
  if (isDev) {
    const rawUrl = `${VITE_DEV_URL}/?app=desktop&v=${CACHE_BUST}`;
    return applyRendererLowMemoryUrlHint(rawUrl, desktopRuntimePolicy.lowMemoryMode);
  }
  const nextUrl = applyRendererLowMemoryUrlHint(
    `/?app=desktop&v=${CACHE_BUST}`,
    desktopRuntimePolicy.lowMemoryMode,
  );
  const next = encodeURIComponent(nextUrl);
  return `${getEngineUrl()}/loading?next=${next}`;
}

function getMiniUrl() {
  const rawUrl = isDev
    ? `${VITE_DEV_URL}/?mode=mini&app=desktop&v=${CACHE_BUST}`
    : `${getEngineUrl()}/?mode=mini&app=desktop&v=${CACHE_BUST}`;
  return applyRendererLowMemoryUrlHint(rawUrl, desktopRuntimePolicy.lowMemoryMode);
}

function getMotionAvatarOverlayUrl() {
  const rawUrl = isDev
    ? `${VITE_DEV_URL}/motion-avatar-overlay.html?win=motion-avatar-overlay&app=desktop&v=${CACHE_BUST}`
    : `${getEngineUrl()}/motion-avatar-overlay.html?win=motion-avatar-overlay&app=desktop&v=${CACHE_BUST}`;
  return applyRendererLowMemoryUrlHint(rawUrl, desktopRuntimePolicy.lowMemoryMode);
}

function normalizeUrlOrigin(rawUrl: any) {
  if (!rawUrl || typeof rawUrl !== "string") return "";
  try {
    return new URL(rawUrl).origin;
  } catch {
    return "";
  }
}

function getTrustedDesktopAppOrigins() {
  const origins = new Set<string>();
  const addOrigin = (rawUrl: any) => {
    const origin = normalizeUrlOrigin(rawUrl);
    if (origin) origins.add(origin);
  };
  addOrigin(getMainUrl());
  addOrigin(getMiniUrl());
  addOrigin(getEngineUrl());
  if (isDev) addOrigin(VITE_DEV_URL);
  return origins;
}

// Installed-app IPC mutates OS state (shortcuts, registry), so only a KAIT-hosted
// renderer frame may call it. Remote pages never qualify.
function isTrustedDesktopSender(event: any) {
  try {
    const frameUrl = event?.senderFrame?.url;
    if (typeof frameUrl !== "string" || !frameUrl) return false;
    return getTrustedDesktopAppOrigins().has(new URL(frameUrl).origin);
  } catch {
    return false;
  }
}

function isMiniModeUrl(rawUrl: any) {
  if (!rawUrl || typeof rawUrl !== "string") return false;
  try {
    const parsed = new URL(rawUrl);
    if (parsed.searchParams.get("mode") !== "mini") return false;
    return getTrustedDesktopAppOrigins().has(parsed.origin);
  } catch {
    return false;
  }
}

const MINI_POPUP_MARGIN = 16;
const MINI_POPUP_CASCADE_STEP = 28;
const MINI_POPUP_CASCADE_MAX = 8;
const miniPopupSequenceBySourceWindowId = new Map();

function clampToRange(value: any, min: any, max: any) {
  if (!Number.isFinite(value)) return min;
  if (min > max) return min;
  return Math.min(Math.max(value, min), max);
}

function getMiniPopupSequence(sourceWindowId: any) {
  const prev = miniPopupSequenceBySourceWindowId.get(sourceWindowId) || 0;
  const next = prev + 1;
  miniPopupSequenceBySourceWindowId.set(sourceWindowId, next);
  return prev % MINI_POPUP_CASCADE_MAX;
}

function resolveMiniPopupBounds(sourceWindow: any) {
  const width = 360;
  const height = 640;
  const fallbackDisplay = screen.getPrimaryDisplay();
  const fallbackArea = fallbackDisplay.workArea;
  const sourceBounds = sourceWindow && !sourceWindow.isDestroyed()
    ? sourceWindow.getBounds()
    : fallbackArea;
  const display = screen.getDisplayMatching(sourceBounds);
  const workArea = display?.workArea || fallbackArea;

  const cascadeIndex = getMiniPopupSequence(sourceWindow ? sourceWindow.id : "global");
  const preferredX = sourceBounds.x + sourceBounds.width - width - MINI_POPUP_MARGIN;
  const preferredY =
    sourceBounds.y + sourceBounds.height - height - MINI_POPUP_MARGIN - (cascadeIndex * MINI_POPUP_CASCADE_STEP);

  const minX = workArea.x + MINI_POPUP_MARGIN;
  const maxX = workArea.x + workArea.width - width - MINI_POPUP_MARGIN;
  const minY = workArea.y + MINI_POPUP_MARGIN;
  const maxY = workArea.y + workArea.height - height - MINI_POPUP_MARGIN;

  const x = Math.round(clampToRange(preferredX, minX, maxX));
  const y = Math.round(clampToRange(preferredY, minY, maxY));
  return { x, y, width, height };
}

function getMiniPopupOverrideOptions(sourceWindow: any) {
  const { x, y, width, height } = resolveMiniPopupBounds(sourceWindow);
  return {
    x,
    y,
    width,
    height,
    resizable: true,
    minimizable: false,
    maximizable: false,
    // KAIT Desktop windows must participate in normal OS z-order.
    // Topmost mode makes Chrome/DevTools/taskbar windows unable to rise above Electron.
    alwaysOnTop: false,
    // Keep every KAIT BrowserWindow in normal OS/taskbar z-order.
    // Hidden tool-window taskbar mode can make Electron appear to beat Chrome/taskbar activation.
    skipTaskbar: false,
    frame: false,
    transparent: false,
    backgroundColor: "#18181b",
    autoHideMenuBar: true,
    icon: getAppIcon(),
    webPreferences: getSharedWindowWebPreferences(DESKTOP_WINDOW_ROLES.MINI_POPUP),
  };
}

function getAuthPopupOverrideOptions() {
  return {
    width: 520,
    height: 720,
    autoHideMenuBar: true,
  };
}

// 트레이 아이콘: 32x32 크기 사용 (HiDPI에서 자동 @2x 적용)
const DEV_TRAY_ICON = path.join(
  __dirname,
  "..",
  "assets",
  "tray.png"
);

// 앱 아이콘: 256x256 크기 (Windows 타이틀바/태스크바용)
const DEV_APP_ICON = path.join(
  __dirname,
  "..",
  "assets",
  "icon-256.png"
);
const DEV_APP_ICON_SVG = path.join(
  __dirname,
  "..",
  "assets",
  "icon.svg"
);

function getTrayIcon() {
  const candidates: string[] = [];
  if (isPackaged()) {
    candidates.push(path.join(PROCESS_RESOURCES_PATH, "assets", "tray.png"));
  }
  candidates.push(DEV_TRAY_ICON);

  for (const p of candidates) {
    try {
      const img = nativeImage.createFromPath(p);
      if (!img.isEmpty()) return img;
    } catch { }
  }
  return nativeImage.createEmpty();
}

function getAppIcon() {
  const candidates: string[] = [];
  if (isPackaged()) {
    candidates.push(path.join(PROCESS_RESOURCES_PATH, "assets", "icon.svg"));
    candidates.push(path.join(PROCESS_RESOURCES_PATH, "assets", "icon-256.png"));
  }
  candidates.push(DEV_APP_ICON_SVG);
  candidates.push(DEV_APP_ICON);

  for (const p of candidates) {
    try {
      const img = nativeImage.createFromPath(p);
      if (!img.isEmpty()) return img;
    } catch { }
  }
  // Fallback to tray icon if app icon not found
  return getTrayIcon();
}

function isPackaged() {
  return app.isPackaged;
}

function getEngineConfigPath() {
  return path.join(app.getPath("userData"), ENGINE_CONFIG_FILENAME);
}

function loadEngineConfig() {
  try {
    const configPath = getEngineConfigPath();
    if (!fs.existsSync(configPath)) return null;
    const raw = fs.readFileSync(configPath, "utf-8");
    return JSON.parse(raw);
  } catch (err) {
    console.warn("[KAIT Desktop] Failed to load engine config:", err instanceof Error ? err.message : String(err));
    return null;
  }
}

function saveEngineConfig(config: any) {
  try {
    const configPath = getEngineConfigPath();
    fs.writeFileSync(configPath, JSON.stringify(config, null, 2), "utf-8");
  } catch (err) {
    console.warn("[KAIT Desktop] Failed to save engine config:", err instanceof Error ? err.message : String(err));
  }
}

function normalizePort(value: any) {
  const num = Number(value);
  if (!Number.isFinite(num)) return null;
  if (num <= 0 || num > 65535) return null;
  if (num === 8000 && !ALLOW_PORT_8000) return null;
  return Math.floor(num);
}

async function isPortAvailable(port: any, host: any) {
  return new Promise((resolve) => {
    const server = net.createServer();
    server.unref();
    server.once("error", () => resolve(false));
    server.once("listening", () => {
      server.close(() => resolve(true));
    });
    server.listen(port, host);
  });
}

async function findAvailablePort(host: string, preferredPorts: number[] = []) {
  const seen = new Set();
  for (const port of preferredPorts) {
    if (!port || seen.has(port)) continue;
    seen.add(port);
    if (await isPortAvailable(port, host)) return port;
  }

  for (let i = 0; i < 50; i += 1) {
    const candidate =
      RANDOM_PORT_RANGE.min +
      Math.floor(Math.random() * (RANDOM_PORT_RANGE.max - RANDOM_PORT_RANGE.min + 1));
    if (seen.has(candidate)) continue;
    if (await isPortAvailable(candidate, host)) return candidate;
  }

  return null;
}

async function resolveEnginePort() {
  if (enginePortResolved) return;

  const initialPort = enginePort;

  if (!HAS_ENV_ENGINE_PORT) {
    const config = loadEngineConfig();
    const configPort = normalizePort(config?.engine?.port ?? config?.engine_port ?? config?.port);
    const configHost = config?.engine?.host ?? config?.engine_host ?? config?.host;
    if (!folderClient && typeof configHost === "string" && configHost.trim()) {
      engineHost = configHost.trim();
    }
    if (configPort) {
      enginePort = configPort;
    }
  }

  if (!folderClient && enginePort) {
    const healthUrl = `http://${engineHost}:${enginePort}/health`;
    if (await isHttpReachable(healthUrl, LOOPBACK_HEALTH_PROBE_TIMEOUT_MS)) {
      enginePortResolved = true;
      return;
    }
  }

  if (HAS_ENV_ENGINE_PORT) {
    enginePortResolved = true;
    return;
  }

  if (isDev && !enginePort) {
    enginePort = 17801;
  }

  // In Dev mode, we expect the port to be occupied by the separate backend process.
  // In Production, we need a free port to spawn the engine.
  if (!isDev && enginePort && !(await isPortAvailable(enginePort, engineHost))) {
    enginePort = null;
  }

  if (!enginePort) {
    const candidate = await findAvailablePort(engineHost, DEFAULT_PORT_CANDIDATES);
    if (!candidate) {
      throw new Error("No available port found for engine");
    }
    enginePort = candidate;
  }

  saveEngineConfig({ engine: { host: engineHost, port: enginePort } });
  if (enginePort !== initialPort) {
    console.log(`[KAIT Desktop] Selected engine port: ${enginePort}`);
  }
  enginePortResolved = true;
}

function getEngineCommand() {
  // 1) Explicit override
  const explicitEnginePath = process.env["KAIT_ENGINE_PATH"];
  if (explicitEnginePath) {
    return { cmd: explicitEnginePath, args: [] };
  }

  // 2) Packaged desktop app: engine is bundled in resources/engine
  if (isPackaged()) {
    const engineExe = path.join(PROCESS_RESOURCES_PATH, "engine", "kait_engine.exe");
    return { cmd: engineExe, args: [] };
  }

  // 3) Dev fallback: use repo-built engine if present
  const devEngine = path.join(__dirname, "..", "..", "dist", "kait_engine.exe");
  return { cmd: devEngine, args: [] };
}

function hasEngineExited(proc: ReturnType<typeof spawn>) {
  return proc.exitCode !== null || proc.signalCode !== null;
}

function stopOwnedEngine(): Promise<void> {
  if (engineStopInFlight) return engineStopInFlight;
  engineStopInFlight = (async () => {
    // A readiness failure does not surrender ownership of the spawned process.
    if (engineStartInFlight) await engineStartInFlight.catch(() => false);
    if (engineStopCommand) throw new Error("Previous engine stop command has not closed; stop outcome is unverified");
    const proc = engineProc;
    if (!proc) return; // Reused external engines are not Desktop-owned.
    const launch = engineLaunch;
    if (!launch || launch.proc !== proc || !proc.pid) throw new Error("Owned engine launch identity is unavailable");
    launch.closeProtectedLogin?.();
    if (hasEngineExited(proc)) return;

    await new Promise<void>((resolve, reject) => {
      let command: ReturnType<typeof spawn> | null = null;
      let commandComplete = false;
      let engineExited = false;
      let settled = false;
      const finish = (error?: Error) => {
        if (settled || (!error && !(commandComplete && engineExited))) return;
        settled = true;
        clearTimeout(timer);
        proc.removeListener("exit", onEngineExit);
        if (error) reject(error); else resolve();
      };
      const onEngineExit = () => { engineExited = true; finish(); };
      const timer = setTimeout(() => finish(new Error("Engine stop deadline exceeded; command/process exit unverified")), ENGINE_STOP_TIMEOUT_MS);
      proc.once("exit", onEngineExit);
      try {
        // Use the exact command/environment/endpoint captured at owned spawn, not
        // subsequently changed process.env or the currently configured endpoint.
        command = spawn(launch.cmd, [...launch.args, "--stop", "--host", launch.host, "--port", launch.port], {
          env: launch.env, cwd: launch.cwd, windowsHide: true, stdio: "ignore",
        });
        engineStopCommand = command;
        command.once("error", (error: Error) => finish(error));
        command.once("close", (code: number | null, signal: NodeJS.Signals | null) => {
          if (engineStopCommand === command) engineStopCommand = null;
          if (code !== 0 || signal) {
            finish(new Error(`Engine --stop failed (code=${code}, signal=${signal})`));
            return;
          }
          commandComplete = true;
          finish();
        });
      } catch (error) {
        finish(error instanceof Error ? error : new Error(String(error)));
      }
    });
    // Exit + CLI0 verifies stopped, NOT graceful lifespan cleanup: native CLI
    // can use its own force fallback. Packaged-runtime evidence must distinguish it.
  })().finally(() => { engineStopInFlight = null; });
  return engineStopInFlight;
}

function restartEngine(): Promise<boolean> {
  if (quitRequested) return Promise.reject(new Error("Desktop quit is pending"));
  if (engineRestartInFlight) return engineRestartInFlight;
  engineRestartInFlight = (async () => {
    if (engineStartInFlight) await engineStartInFlight.catch(() => false);
    if (!engineProc) throw new Error("Cannot restart an engine not owned by this Desktop");
    await stopOwnedEngine();
    if (quitRequested) return false; // Verified stop; quit intentionally cancels only the restart.
    return beginEngineStart();
  })().finally(() => { engineRestartInFlight = null; });
  return engineRestartInFlight;
}

function requestDesktopQuit(): Promise<boolean> {
  if (quitReady) return Promise.resolve(true);
  if (quitInFlight) return quitInFlight;
  quitRequested = true;
  quitInFlight = (async () => {
    if (engineRestartInFlight) await engineRestartInFlight;
    await stopOwnedEngine();
    await browserProfileService.flushKnownSessions().catch((error: unknown) => {
      console.warn("[KAIT Desktop] Failed to flush browser profile sessions before quit:", error);
    });
    closeMotionAvatarOverlayWindow();
    globalShortcut.unregisterAll();
    gpuRecoveryService.dispose();
    aiBrowserControlService.dispose();
    contentBlockingRuntimeService.dispose();
    pageTranslationRuntimeService.dispose();
    traceService.flushOnQuit();
    quitReady = true;
    app.isQuiting = true;
    app.quit();
    return true;
  })().catch((error: unknown) => {
    quitRequested = false;
    app.isQuiting = false;
    console.error("[KAIT Desktop] Quit aborted; engine stop was not verified:", error);
    notifyDesktop("KAIT Desktop", "Quit aborted: engine shutdown could not be verified. Retry after checking the engine.");
    return false;
  }).finally(() => { quitInFlight = null; });
  return quitInFlight;
}

function waitForHttpReady(url: any, timeoutMs = 30000) {
  const deadline = Date.now() + timeoutMs;
  return new Promise((resolve, reject) => {
    let completed = false;
    const tick = () => {
      if (completed) return;
      if (Date.now() > deadline) {
        completed = true;
        reject(new Error("engine readiness timeout"));
        return;
      }
      let settled = false;
      const retry = () => {
        if (settled || completed) return;
        settled = true;
        setTimeout(tick, 250);
      };
      const req = http.get(url, (res: any) => {
        const ok = Boolean(res.statusCode && res.statusCode >= 200 && res.statusCode < 300);
        res.resume();
        res.on("end", () => {
          if (settled || completed) return;
          settled = true;
          if (ok) {
            completed = true;
            resolve(true);
            return;
          }
          setTimeout(tick, 250);
        });
        res.on("error", retry);
      });
      req.on("error", retry);
      req.setTimeout(LOOPBACK_HEALTH_PROBE_TIMEOUT_MS, () => {
        if (settled || completed) return;
        settled = true;
        req.destroy();
        setTimeout(tick, 250);
      });
    };
    tick();
  });
}

function isHttpReachable(url: any, timeoutMs = LOOPBACK_HEALTH_PROBE_TIMEOUT_MS) {
  return new Promise((resolve) => {
    let settled = false;
    const finish = (value: boolean) => {
      if (settled) return;
      settled = true;
      resolve(value);
    };
    const req = http.get(url, (res: any) => {
      const ok = Boolean(res.statusCode && res.statusCode >= 200 && res.statusCode < 300);
      res.resume();
      res.on("end", () => finish(ok));
      res.on("error", () => finish(false));
    });
    req.on("error", () => finish(false));
    req.setTimeout(timeoutMs, () => {
      if (settled) return;
      req.destroy();
      finish(false);
    });
  });
}

function startEngineIfNeeded(): Promise<boolean> {
  if (quitRequested) return Promise.reject(new Error("Desktop quit is pending"));
  if (engineRestartInFlight) return engineRestartInFlight;
  if (engineStopInFlight || engineStopCommand) return Promise.reject(new Error("Engine stop is pending or unverified"));
  return beginEngineStart();
}

function beginEngineStart(): Promise<boolean> {
  if (!engineStartInFlight) {
    engineStartInFlight = startEngine().finally(() => { engineStartInFlight = null; });
  }
  return engineStartInFlight;
}

async function startEngine() {
  startupTiming.mark("engine:start-if-needed:start", { isDev });
  const engineStartMs = Date.now();
  await resolveEnginePort();
  const engineUrl = getEngineUrl();
  const healthUrl = getHealthUrl();

  // 개발 모드에서는 백엔드가 이미 실행 중이라고 가정
  if (isDev) {
    console.log("[KAIT Desktop] Dev mode: assuming backend is already running at", engineUrl);
    // 백엔드 접속 대기 (최대 60초)
    try {
      await waitForHttpReady(healthUrl, 60000);
      startupTiming.mark("engine:dev-backend-ready", { durationMs: Date.now() - engineStartMs, engineUrl });
      console.log("[KAIT Desktop] Backend is ready");
      return true;
    } catch (e) {
      startupTiming.mark("engine:dev-backend-not-ready", { durationMs: Date.now() - engineStartMs, error: e instanceof Error ? e.message : String(e) });
      console.warn("[KAIT Desktop] Backend not ready, will retry:", e instanceof Error ? e.message : String(e));
      return false;
    }
  }

  if (engineProc && !hasEngineExited(engineProc)) {
    await waitForHttpReady(healthUrl, PACKAGED_ENGINE_READY_TIMEOUT_MS);
    startupTiming.mark("engine:existing-process-ready", { durationMs: Date.now() - engineStartMs, engineUrl });
    return true;
  }

  // If an engine is already running (e.g., started manually), reuse it.
  if (!folderClient && await isHttpReachable(healthUrl)) {
    startupTiming.mark("engine:reuse-existing", { durationMs: Date.now() - engineStartMs, engineUrl });
    return true;
  }

  if (folderClient && !(await isPortAvailable(enginePort, engineHost))) {
    throw new Error("KAIT engine port is no longer free. Restart KAIT Desktop.");
  }
  const { cmd, args } = getEngineCommand();
  if (!fs.existsSync(cmd)) {
    throw new Error(`Engine executable not found: ${cmd}`);
  }
  const engineLogPath = path.join(path.dirname(cmd), "KAIT.log");

  const env = {
    ...process.env,
    HOST: engineHost,
    PORT: String(enginePort),
    ENVIRONMENT: "production",
    KAIT_AUTO_OPEN_UI: "false"
  };

  const cwd = process.cwd();
  // Only a fresh, bundled, loopback Engine can own the login broker pipe. No
  // config/environment can add a site or opt a reused Engine into the broker.
  const protectedLogin = protectedOwnerLoginSites.length > 0 && engineHost === "127.0.0.1"
    && isPackaged() && !process.env["KAIT_ENGINE_PATH"];
  const spawnedProc = spawn(cmd, [...args, "--host", engineHost, "--port", String(enginePort),
    ...(protectedLogin ? ["--desktop-owner-login-pipe"] : [])], {
    env, cwd, windowsHide: true, stdio: protectedLogin ? ["pipe", "pipe", "ignore"] : "ignore"
  });
  engineProc = spawnedProc;
  engineLaunch = { proc: spawnedProc, cmd, args: [...args], env, cwd, host: engineHost, port: String(enginePort) };
  spawnedProc.on("exit", () => {
    if (engineProc === spawnedProc) engineProc = null;
    if (engineLaunch?.proc === spawnedProc) engineLaunch = null;
  });
  spawnedProc.on("error", (error: Error) => {
    console.error("[KAIT Desktop] Owned engine process error:", error);
    // A failed spawn with no PID owns no running engine. Other errors do not
    // authorize discarding the live handle or launching a successor.
    if (!spawnedProc.pid) {
      if (engineProc === spawnedProc) engineProc = null;
      if (engineLaunch?.proc === spawnedProc) engineLaunch = null;
    }
  });

  if (protectedLogin) {
    const generation = new AbortController();
    const studioUrl = getMainUrl();
    const loginRuntime = createProtectedOwnerLoginRuntime({
      engineSignal: generation.signal,
      sites: protectedOwnerLoginSites,
      trustedHost: () => {
        const win = mainWin;
        if (!win || win.isDestroyed() || !win.isVisible() || win.isMinimized()) return null;
        const contents = win.webContents;
        return contents.getURL() === studioUrl ? contents : null;
      },
      pinSurface: aiBrowserControlService.pinProtectedOwnerLoginSurface,
    });
    const closePipe = attachProtectedOwnerLoginEnginePipe(spawnedProc, loginRuntime);
    engineLaunch.closeProtectedLogin = () => { generation.abort(); closePipe(); };
  }
  try {
    await waitForHttpReady(healthUrl, PACKAGED_ENGINE_READY_TIMEOUT_MS);
    if (folderClient && (engineProc !== spawnedProc || hasEngineExited(spawnedProc))) {
      throw new Error("The installed engine exited during startup");
    }
    startupTiming.mark("engine:spawned-ready", { durationMs: Date.now() - engineStartMs, engineUrl });
    return true;
  } catch (err) {
    startupTiming.mark("engine:spawned-timeout", { durationMs: Date.now() - engineStartMs, engineUrl });
    throw new Error(`engine readiness timeout (log: ${engineLogPath})`);
  }
}

// ==================== Preload 스크립트 경로 ====================
function getPreloadPath() {
  return path.join(__dirname, "preload.js");
}

function getPageTranslationGuestPreloadPath() {
  return path.join(__dirname, "browser", "pageTranslationGuestPreload.js");
}

function getChatFullUrl() {
  const url = new URL(getMainUrl());
  url.searchParams.set("mode", "chat-full");
  return url.toString();
}

function getRecoveryFallbackUrl(role: any) {
  if (role === DESKTOP_WINDOW_ROLES.MINI || role === DESKTOP_WINDOW_ROLES.MINI_POPUP) return getMiniUrl();
  if (role === DESKTOP_WINDOW_ROLES.CHAT_FULL) return getChatFullUrl();
  return getMainUrl();
}

function beginRendererRecovery(win: any, reason: any) {
  if (!AUTO_RECOVER_ON_RENDERER_HANG) return;
  if (!win || win.isDestroyed()) return;

  const state = rendererRecoveryState.get(win.id) || { attempts: 0, recovering: false };
  if (state.recovering) return;

  if (state.attempts >= MAX_RENDERER_RECOVERY_ATTEMPTS) {
    console.error(
      `[KAIT Desktop] Renderer recovery exhausted for window ${win.id} (${win.__kaitRole || "unknown"}) reason=${reason}`
    );
    try {
      win.hide();
    } catch { }
    return;
  }

  state.attempts += 1;
  state.recovering = true;
  rendererRecoveryState.set(win.id, state);

  const role = win.__kaitRole || "main";
  const currentUrl = win.webContents.getURL();
  // Recovery must never reload a URL the renderer was navigated to outside the app shell:
  // reloading it re-creates the same broken window forever, which is the persistent black screen.
  const targetUrl = currentUrl && currentUrl.trim() && isAllowedRendererNavigationUrl(currentUrl)
    ? currentUrl
    : getRecoveryFallbackUrl(role);

  console.warn(
    `[KAIT Desktop] Renderer issue detected: window=${win.id} role=${role} reason=${reason} attempt=${state.attempts}/${MAX_RENDERER_RECOVERY_ATTEMPTS}`
  );

  setTimeout(async () => {
    try {
      if (!win || win.isDestroyed()) return;
      try {
        win.webContents.stop();
      } catch { }

      await ensureWindowLoaded(win, targetUrl, 6);
      if (!win.isVisible() && role !== DESKTOP_WINDOW_ROLES.CHAT_FULL) {
        if (typeof win.showInactive === "function") {
          win.showInactive();
        } else {
          win.show();
        }
      }
      console.warn(`[KAIT Desktop] Renderer recovery succeeded: window=${win.id} role=${role}`);
    } catch (err) {
      console.error(`[KAIT Desktop] Renderer recovery failed: window=${win?.id} role=${role}`, err);
      try {
        if (win && !win.isDestroyed()) {
          win.webContents.reloadIgnoringCache();
        }
      } catch { }
    } finally {
      const latest = rendererRecoveryState.get(win.id);
      if (latest) {
        latest.recovering = false;
        rendererRecoveryState.set(win.id, latest);
      }
    }
  }, RENDERER_RECOVERY_DELAY_MS);
}

async function logRendererBridgeStatus(win: any, role: any) {
  if (!win || win.isDestroyed()) return;
  try {
    const status = await win.webContents.executeJavaScript(
      `(() => ({
        hasBridge: Boolean(window.kaitDesktop && window.kaitDesktop.isElectron === true),
        href: window.location.href
      }))()`,
      true
    );
    if (status?.hasBridge) {
      console.log(`[KAIT Desktop] Preload bridge ready: window=${win.id} role=${role} url=${status.href}`);
      return;
    }
    console.error(`[KAIT Desktop] Preload bridge missing: window=${win.id} role=${role} url=${status?.href || win.webContents.getURL()}`);
  } catch (error) {
    console.error(`[KAIT Desktop] Failed to inspect preload bridge: window=${win?.id} role=${role}`, error);
  }
}

// ==================== Navigation Guard ====================
// A raw anchor such as <a href="file:///E:/some/dir/"> navigates the whole window away from the
// app shell. The renderer is then replaced by a directory listing (or a failed load), the preload
// bridge is gone, and nothing in the UI can navigate back — the owner sees a permanently black or
// blank Studio. The renderer must never be able to leave the application origin.
//
// `will-navigate` fires for page-initiated navigation only (link clicks, window.location), not for
// programmatic webContents.loadURL, so startup and recovery loads are unaffected.
function resolveAllowedRendererOrigins() {
  const origins = new Set();
  for (const candidate of [VITE_DEV_URL, getEngineUrl()]) {
    try {
      const origin = new URL(String(candidate || "")).origin;
      if (origin && origin !== "null") origins.add(origin);
    } catch { }
  }
  return origins;
}

function isAllowedRendererNavigationUrl(rawUrl: any) {
  const url = String(rawUrl || "").trim();
  if (!url) return true;
  if (url === "about:blank") return true;
  try {
    const parsed = new URL(url);
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return false;
    return resolveAllowedRendererOrigins().has(parsed.origin);
  } catch {
    return false;
  }
}

function isAppOriginPopupUrl(rawUrl: any) {
  // Deliberately stricter than isAllowedRendererNavigationUrl: an empty or about:blank child is a
  // reserved window (downloadFile.ts opens one and later navigates it to a cross-origin file url),
  // so it must NOT be treated as an app-origin popup and must not receive the navigation guard.
  const url = String(rawUrl || "").trim();
  if (!url || url === "about:blank") return false;
  try {
    const parsed = new URL(url);
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return false;
    return resolveAllowedRendererOrigins().has(parsed.origin);
  } catch {
    return false;
  }
}

function attachNavigationGuard(win: any, role: any) {
  if (!win || win.isDestroyed()) return;
  win.webContents.on("will-navigate", (event: any, url: any, isInPlace: any, isMainFrame: any) => {
    if (isMainFrame === false) return;
    if (isAllowedRendererNavigationUrl(url)) return;
    event.preventDefault();
    console.warn(
      `[KAIT Desktop] Blocked renderer navigation: window=${win.id} role=${role} url=${String(url || "").slice(0, 400)}`
    );
  });
}

function attachRendererRecovery(win: any, role: any) {
  if (!win || win.isDestroyed()) return;
  setDesktopWindowRole(win, role);
  attachNavigationGuard(win, role);

  win.on("unresponsive", () => {
    startupTiming.mark("window:unresponsive", { windowId: win.id, role });
    beginRendererRecovery(win, "unresponsive");
  });

  win.on("responsive", () => {
    startupTiming.mark("window:responsive", { windowId: win.id, role });
    const state = rendererRecoveryState.get(win.id);
    if (!state) return;
    state.recovering = false;
    rendererRecoveryState.set(win.id, state);
  });

  win.webContents.on("render-process-gone", (_event: any, details: any) => {
    startupTiming.mark("window:render-process-gone", { windowId: win.id, role, reason: details?.reason || "render-process-gone" });
    const reason = details?.reason || "render-process-gone";
    beginRendererRecovery(win, reason);
  });

  // A main-frame load that fails leaves an empty renderer with no UI to recover from.
  // ERR_ABORTED (-3) is normal during redirects and superseded navigations, so it is not a failure.
  win.webContents.on("did-fail-load", (_event: any, errorCode: any, errorDescription: any, validatedURL: any, isMainFrame: any) => {
    if (isMainFrame === false) return;
    if (Number(errorCode) === -3) return;
    startupTiming.mark("window:did-fail-load", { windowId: win.id, role, errorCode, validatedURL });
    console.warn(
      `[KAIT Desktop] Main-frame load failed: window=${win.id} role=${role} code=${errorCode} desc=${errorDescription} url=${String(validatedURL || "").slice(0, 400)}`
    );
    beginRendererRecovery(win, `did-fail-load:${errorCode}`);
  });

  win.webContents.on("did-finish-load", () => {
    startupTiming.mark("window:did-finish-load", { windowId: win.id, role, url: win.webContents.getURL() });
    logRendererBridgeStatus(win, role).catch((error) => {
      console.error(`[KAIT Desktop] Bridge diagnostic failed: window=${win?.id} role=${role}`, error);
    });
  });

  win.webContents.on("console-message", (event: any, _level: any, message: any, line: any, sourceId: any) => {
    if (typeof event?.message === "string") {
      ({ message, lineNumber: line, sourceId } = event);
    }
    const text = String(message || "");
    if (!text.includes("[StartupTiming]")) return;
    console.log(`[KAIT Desktop][RendererConsole] window=${win.id} role=${role} ${text}`, { sourceId, line });
  });

  win.on("closed", () => {
    rendererRecoveryState.delete(win.id);
  });
}

// ==================== Motion Avatar Desktop Overlay ====================
const MOTION_AVATAR_OVERLAY_DEFAULT_BOUNDS = Object.freeze({ x: 48, y: 220, width: 190, height: 208 });

// The motion avatar overlay is a desktop *pet/companion* surface, NOT a floating tool-window.
// Tool-windows (Main/Mini/mini-popup/chat) must stay in normal OS z-order — topmost or
// taskbar-hidden modes let Electron beat Chrome/DevTools/taskbar activation. The pet is the one
// deliberate exception: it must float above other apps and stay off the taskbar, otherwise it
// looks like it "only lives inside Studio." Keeping that carve-out in named, owned policy
// constants (never a bare literal on a window config) is what lets the engineHealthProbe
// "tool-window z-order" contract still forbid hard-coded topmost/taskbar-hidden everywhere else.
const MOTION_AVATAR_OVERLAY_ALWAYS_ON_TOP = true;
const MOTION_AVATAR_OVERLAY_SKIP_TASKBAR = true;

function normalizeOverlayBounds(input: any = {}) {
  const fallback = MOTION_AVATAR_OVERLAY_DEFAULT_BOUNDS;
  const width = Math.max(96, Math.min(720, Math.round(Number(input.width ?? fallback.width) || fallback.width)));
  const height = Math.max(112, Math.min(820, Math.round(Number(input.height ?? fallback.height) || fallback.height)));
  const display = screen.getDisplayNearestPoint({
    x: Math.round(Number(input.x ?? fallback.x) || fallback.x),
    y: Math.round(Number(input.y ?? fallback.y) || fallback.y),
  }) || screen.getPrimaryDisplay();
  const area = display?.workArea || screen.getPrimaryDisplay().workArea;
  const minX = area.x;
  const maxX = area.x + area.width - width;
  const minY = area.y;
  const maxY = area.y + area.height - height;
  return {
    x: Math.round(clampToRange(Number(input.x ?? fallback.x), minX, Math.max(minX, maxX))),
    y: Math.round(clampToRange(Number(input.y ?? fallback.y), minY, Math.max(minY, maxY))),
    width,
    height,
  };
}

function describeMotionAvatarOverlayWindow(win: any = motionAvatarOverlayWin) {
  if (!win || win.isDestroyed()) {
    return { success: true, windowId: null, bounds: null };
  }
  return { success: true, windowId: win.id, bounds: win.getBounds() };
}

function sendMotionAvatarOverlayState(payload: any = latestMotionAvatarOverlayState) {
  if (!motionAvatarOverlayWin || motionAvatarOverlayWin.isDestroyed() || !payload) return;
  motionAvatarOverlayWin.webContents.send(MOTION_AVATAR_OVERLAY_IPC_CHANNELS.stateEvent, payload);
}

function sameWindowBounds(left: any, right: any) {
  return Boolean(left && right)
    && left.x === right.x
    && left.y === right.y
    && left.width === right.width
    && left.height === right.height;
}

function rehomeMotionAvatarOverlay() {
  const win = motionAvatarOverlayWin;
  const current = win && !win.isDestroyed() ? win.getBounds() : lastMotionAvatarOverlayBounds;
  if (!current) return;
  const normalized = normalizeOverlayBounds(current);
  lastMotionAvatarOverlayBounds = normalized;
  if (win && !win.isDestroyed() && !sameWindowBounds(current, normalized)) {
    win.setBounds(normalized, false);
  }
}

async function ensureMotionAvatarOverlayWindow(boundsInput: any = MOTION_AVATAR_OVERLAY_DEFAULT_BOUNDS) {
  const requestedBounds = normalizeOverlayBounds(boundsInput);
  if (motionAvatarOverlayWin && !motionAvatarOverlayWin.isDestroyed()) {
    const current = motionAvatarOverlayWin.getBounds();
    const normalized = normalizeOverlayBounds({
      ...current,
      width: requestedBounds.width,
      height: requestedBounds.height,
    });
    lastMotionAvatarOverlayBounds = normalized;
    if (!sameWindowBounds(current, normalized)) motionAvatarOverlayWin.setBounds(normalized, false);
    if (!motionAvatarOverlayWin.isVisible()) motionAvatarOverlayWin.showInactive();
    sendMotionAvatarOverlayState();
    return describeMotionAvatarOverlayWindow(motionAvatarOverlayWin);
  }

  const bounds = normalizeOverlayBounds(lastMotionAvatarOverlayBounds
    ? {
      ...lastMotionAvatarOverlayBounds,
      width: requestedBounds.width,
      height: requestedBounds.height,
    }
    : requestedBounds);
  lastMotionAvatarOverlayBounds = bounds;
  const overlayWin = new BrowserWindow({
    ...bounds,
    show: false,
    frame: false,
    transparent: true,
    backgroundColor: "#00000000",
    hasShadow: false,
    resizable: false,
    movable: false,
    minimizable: false,
    maximizable: false,
    focusable: false,
    // A desktop pet must float above other apps and survive the main window being
    // minimized/hidden. Without alwaysOnTop the overlay sank behind whatever the
    // user focused, so it looked like it "only lived inside Studio." Owned policy:
    // MOTION_AVATAR_OVERLAY_ALWAYS_ON_TOP (the sole tool-window-z-order carve-out).
    alwaysOnTop: MOTION_AVATAR_OVERLAY_ALWAYS_ON_TOP,
    // Pure companion surface: no taskbar entry, never a fullscreen target.
    skipTaskbar: MOTION_AVATAR_OVERLAY_SKIP_TASKBAR,
    fullscreenable: false,
    autoHideMenuBar: true,
    webPreferences: {
      ...getSharedWindowWebPreferences(DESKTOP_WINDOW_ROLES.MOTION_AVATAR_OVERLAY),
      // Keep the sprite animating even while the pet is unfocused/occluded.
      backgroundThrottling: false,
    },
  });
  setDesktopWindowRole(overlayWin, DESKTOP_WINDOW_ROLES.MOTION_AVATAR_OVERLAY);
  motionAvatarOverlayWin = overlayWin;
  overlayWin.setMenuBarVisibility(false);
  overlayWin.setAutoHideMenuBar(true);
  overlayWin.setMenu(null);
  // "screen-saver" is the strongest floating band, so the pet stays reachable on
  // top of normal application windows regardless of Studio's own z-order.
  if (typeof overlayWin.setAlwaysOnTop === "function") {
    overlayWin.setAlwaysOnTop(MOTION_AVATAR_OVERLAY_ALWAYS_ON_TOP, "screen-saver");
  }
  if (typeof overlayWin.setVisibleOnAllWorkspaces === "function") {
    overlayWin.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true });
  }
  if (typeof overlayWin.setIgnoreMouseEvents === "function") {
    overlayWin.setIgnoreMouseEvents(false);
  }

  overlayWin.on("closed", () => {
    if (motionAvatarOverlayWin === overlayWin) motionAvatarOverlayWin = null;
  });
  overlayWin.webContents.on("did-finish-load", () => {
    sendMotionAvatarOverlayState();
  });

  attachRendererRecovery(overlayWin, DESKTOP_WINDOW_ROLES.MOTION_AVATAR_OVERLAY);
  await ensureWindowLoaded(overlayWin, getMotionAvatarOverlayUrl());
  if (!overlayWin.isDestroyed()) overlayWin.showInactive();
  return describeMotionAvatarOverlayWindow(overlayWin);
}

function closeMotionAvatarOverlayWindow() {
  const win = motionAvatarOverlayWin;
  motionAvatarOverlayWin = null;
  if (win && !win.isDestroyed()) win.close();
  return { success: true, windowId: null, bounds: null };
}

function broadcastMotionAvatarOverlayControl(sender: any, payload: any) {
  const windows = [mainWin, miniWin, ...chatWindows.values(), motionAvatarOverlayWin].filter(Boolean);
  for (const win of windows) {
    if (!win || win.isDestroyed() || win.webContents === sender) continue;
    win.webContents.send(MOTION_AVATAR_OVERLAY_IPC_CHANNELS.controlEvent, payload);
  }
}

// ==================== 윈도우 생성 ====================
function createMainWindow() {
  startupTiming.mark("window:create-main:start");
  const mainBounds = displayHostService.resolveInitialWindowBounds(DESKTOP_WINDOW_ROLES.MAIN, {
    x: 0,
    y: 0,
    width: 1400,
    height: 900,
  });
  const win = new BrowserWindow({
    ...mainBounds,
    show: false,
    icon: getAppIcon(),
    // ✨ Frameless Window - OS 기본 타이틀바 제거
    frame: false,
    // Windows 11 스타일 둥근 모서리 (선택적)
    transparent: false,
    backgroundColor: "#09090b", // zinc-950
    autoHideMenuBar: true,
    webPreferences: getSharedWindowWebPreferences(DESKTOP_WINDOW_ROLES.MAIN)
  });
  setDesktopWindowRole(win, DESKTOP_WINDOW_ROLES.MAIN);
  mainWin = win;
  fileOpenIngress.invalidateReady();
  win.webContents.on("did-start-navigation", (_event: unknown, _url: string, isInPlace: boolean, isMainFrame: boolean) => {
    if (isMainFrame && !isInPlace) fileOpenIngress.invalidateReady();
  });
  win.webContents.on("render-process-gone", () => fileOpenIngress.invalidateReady());
  displayHostService.attachWindowPersistence(win, DESKTOP_WINDOW_ROLES.MAIN);
  win.setMenuBarVisibility(false);
  win.setAutoHideMenuBar(true);
  win.setMenu(null);

  // 개발 모드에서는 DevTools 열기
  if (isDev && openDevToolsInDev) {
    win.webContents.openDevTools({ mode: "detach" });
  }

  // "X" should minimize to tray, not quit.
  win.on("close", (e: any) => {
    if (!app.isQuiting) {
      e.preventDefault();
      win.hide();
    }
  });

  win.on("closed", () => {
    fileOpenIngress.invalidateReady();
    mainWin = null;
  });

  attachRendererRecovery(win, DESKTOP_WINDOW_ROLES.MAIN);
  startupTiming.mark("window:create-main:end", { windowId: win.id });
}

function createMiniWindow() {
  const { workArea } = screen.getPrimaryDisplay();
  // Standard 프리셋 크기 (패딩 없음)
  const width = 360;
  const height = 640;
  const margin = 16;
  const x = Math.max(workArea.x, workArea.x + workArea.width - width - margin);
  const y = Math.max(workArea.y, workArea.y + workArea.height - height - margin);

  const miniBounds = displayHostService.resolveInitialWindowBounds(DESKTOP_WINDOW_ROLES.MINI, {
    x,
    y,
    width,
    height,
  });
  const mWin = new BrowserWindow({
    ...miniBounds,
    show: false,
    resizable: true,
    minimizable: false,
    maximizable: false,
    // KAIT Desktop windows must participate in normal OS z-order.
    // Topmost mode makes Chrome/DevTools/taskbar windows unable to rise above Electron.
    alwaysOnTop: false,
    // Keep Mini as a normal OS-managed window; do not make it a taskbar-hidden tool window.
    skipTaskbar: false,
    icon: getAppIcon(),
    // Frameless - Windows 11 기본 둥근 모서리 (Sony 스타일)
    frame: false,
    transparent: false,
    backgroundColor: "#18181b",
    autoHideMenuBar: true,
    webPreferences: getSharedWindowWebPreferences(DESKTOP_WINDOW_ROLES.MINI)
  });
  setDesktopWindowRole(mWin, DESKTOP_WINDOW_ROLES.MINI);
  miniWin = mWin;
  displayHostService.attachWindowPersistence(mWin, DESKTOP_WINDOW_ROLES.MINI);
  mWin.setMenuBarVisibility(false);
  mWin.setAutoHideMenuBar(true);
  mWin.setMenu(null);

  mWin.on("close", (e: any) => {
    if (!app.isQuiting) {
      e.preventDefault();
      mWin.hide();
    }
  });

  mWin.on("closed", () => {
    miniWin = null;
  });

  attachRendererRecovery(mWin, DESKTOP_WINDOW_ROLES.MINI);
  startupTiming.mark("window:create-mini:end", { windowId: mWin.id });
}

function createChatFullWindow() {
  const chatBounds = displayHostService.resolveInitialWindowBounds(DESKTOP_WINDOW_ROLES.CHAT_FULL, {
    x: 0,
    y: 0,
    width: 1440,
    height: 920,
  });
  const chatWin = new BrowserWindow({
    ...chatBounds,
    show: false,
    icon: getAppIcon(),
    frame: false,
    transparent: false,
    backgroundColor: "#09090b",
    autoHideMenuBar: true,
    webPreferences: getSharedWindowWebPreferences(DESKTOP_WINDOW_ROLES.CHAT_FULL)
  });
  setDesktopWindowRole(chatWin, DESKTOP_WINDOW_ROLES.CHAT_FULL);

  displayHostService.attachWindowPersistence(chatWin, DESKTOP_WINDOW_ROLES.CHAT_FULL);
  chatWin.setMenuBarVisibility(false);
  chatWin.setAutoHideMenuBar(true);
  chatWin.setMenu(null);

  chatWin.on("closed", () => {
    chatWindows.delete(chatWin.id);
  });

  attachRendererRecovery(chatWin, DESKTOP_WINDOW_ROLES.CHAT_FULL);
  startupTiming.mark("window:create-chat-full:end", { windowId: chatWin.id });
  chatWindows.set(chatWin.id, chatWin);

  return chatWin;
}

// ==================== Installed App Windows ====================
// A ui_app promoted to an OS application opens in its own window. This window is a
// plain OS-managed program window (real title bar, taskbar entry) because the entire
// point is that the app no longer looks like a panel embedded inside Studio.
const installedAppWindows = new Map<string, any>();

function getInstalledAppUrl(appId: any) {
  const base = isDev ? VITE_DEV_URL : getEngineUrl();
  const rawUrl = `${base}/?app=desktop&installed_app=${encodeURIComponent(String(appId))}&v=${CACHE_BUST}`;
  return applyRendererLowMemoryUrlHint(rawUrl, desktopRuntimePolicy.lowMemoryMode);
}

function resolveInstalledAppTitle(appId: any) {
  try {
    const match = installedAppService.list().apps.find((entry: any) => entry.appId === appId);
    if (match?.title) return match.title;
  } catch { }
  return `KAIT · ${appId}`;
}

async function openInstalledAppWindow(appId: any) {
  const normalized = String(appId || "").trim();
  if (!normalized) return null;

  const existing = installedAppWindows.get(normalized);
  if (existing && !existing.isDestroyed()) {
    if (existing.isMinimized()) existing.restore();
    existing.show();
    existing.focus();
    return existing;
  }

  const bounds = displayHostService.resolveInitialWindowBounds(DESKTOP_WINDOW_ROLES.INSTALLED_APP, {
    x: 0,
    y: 0,
    width: 1100,
    height: 820,
  });
  const win = new BrowserWindow({
    ...bounds,
    show: false,
    icon: getAppIcon(),
    frame: true,
    transparent: false,
    autoHideMenuBar: true,
    title: resolveInstalledAppTitle(normalized),
    webPreferences: getSharedWindowWebPreferences(DESKTOP_WINDOW_ROLES.INSTALLED_APP),
  });
  setDesktopWindowRole(win, DESKTOP_WINDOW_ROLES.INSTALLED_APP);
  installedAppWindows.set(normalized, win);
  displayHostService.attachWindowPersistence(win, DESKTOP_WINDOW_ROLES.INSTALLED_APP);
  win.setMenuBarVisibility(false);
  win.setAutoHideMenuBar(true);

  // Closing an installed app must actually close it. The tray keeps KAIT resident, but
  // hiding this window would leave an invisible, unclosable ghost process.
  win.on("closed", () => {
    installedAppWindows.delete(normalized);
  });

  attachRendererRecovery(win, DESKTOP_WINDOW_ROLES.INSTALLED_APP);
  win.once("ready-to-show", () => {
    if (!win.isDestroyed()) win.show();
  });

  try {
    await ensureWindowLoaded(win, getInstalledAppUrl(normalized));
    if (!win.isDestroyed() && !win.isVisible()) win.show();
  } catch (error) {
    console.warn(`[KAIT Desktop] Failed to open installed app window: ${normalized}`, error);
  }
  return win;
}

function sleep(ms: any) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function ensureWindowLoaded(win: any, url: any, attempts = 120) {
  if (!win || win.isDestroyed()) throw new Error("window destroyed");

  const current = win.webContents.getURL();
  startupTiming.mark("window:load-url:requested", { windowId: win.id, role: win.__kaitRole || "unknown", url, current, attempts });
  if (current === url) {
    startupTiming.mark("window:load-url:skipped-current", { windowId: win.id, role: win.__kaitRole || "unknown", url });
    return;
  }

  // Keep retrying to avoid the "blank until manual reload" problem when the engine/UI
  // is not yet ready even though the process is running.
  let lastErr: unknown = null;
  for (let i = 0; i < attempts; i += 1) {
    try {
      await win.loadURL(url);
      startupTiming.mark("window:load-url:success", { windowId: win.id, role: win.__kaitRole || "unknown", url, attempt: i + 1 });
      console.log(`[KAIT Desktop] Loaded URL: ${url}`);
      return;
    } catch (e) {
      lastErr = e;
      console.log(`[KAIT Desktop] Retry ${i + 1}/${attempts}: ${e instanceof Error ? e.message : String(e)}`);
      await sleep(500);
    }
  }

  startupTiming.mark("window:load-url:failed", { windowId: win.id, role: win.__kaitRole || "unknown", url, attempts });
  throw lastErr || new Error("failed to load URL");
}

const windowControlService = createDesktopWindowControlService({
  BrowserWindow,
  createChatWindow: () => createChatFullWindow(),
  ensureWindowLoaded,
  getChatWindows: () => Array.from(chatWindows.values()),
  getMainUrl: getChatFullUrl,
  getMainWindow: () => mainWin,
  getMiniWindow: () => miniWin,
  logger: console,
  maxChatWindows: desktopRuntimePolicy.maxChatWindows,
  notifyDesktop,
});
const systemDialogService = createDesktopSystemDialogService({
  BrowserWindow,
  dialog,
  getMainWindow: () => mainWin,
});
const webContentsService = createDesktopWebContentsService({
  app,
  BrowserWindow,
  clipboard,
  dialog,
  fs,
  getAuthPopupOverrideOptions,
  getMiniPopupOverrideOptions,
  // A same-origin window.open() child must inherit the shared webPreferences, otherwise it has
  // no preload and renders the app shell with every viewport stuck on the bridge gate.
  getAppPopupOverrideOptions: () => ({
    webPreferences: getSharedWindowWebPreferences(DESKTOP_WINDOW_ROLES.POPUP),
  }),
  isAppOriginUrl: (url: string) => isAppOriginPopupUrl(url),
  prepareAppPopupWindow: (childWindow: any) => attachRendererRecovery(childWindow, DESKTOP_WINDOW_ROLES.POPUP),
  isMiniModeUrl,
  isDev,
  logger: console,
  openDesktopTab: (payload: any) => windowControlService.openChatTab(payload),
  openRetainedBrowserTab: (contents: any, url: string, disposition: string) => aiBrowserControlService.openTargetFromGuest(contents, url, disposition),
  claimAiContextMenu: (contents: any, params: any) => aiContextMenuClaims.claim(contents, params),
  path,
  shell,
});
const trayService = createDesktopTrayService({
  Menu,
  Tray,
  app,
  createMainWindow,
  createMiniWindow,
  dialog,
  ensureWindowLoaded,
  getLoadingUrl,
  getMainUrl,
  getMainWindow: () => mainWin,
  getMiniUrl,
  getMiniWindow: () => miniWin,
  getTrayIcon,
  isDev,
  isPackaged,
  requestQuit: requestDesktopQuit,
  manageLauncherProfile: process.platform === 'win32' && !isPackaged() ? manageLauncherProfile : null,
  restartEngine,
  logger: console,
  notifyDesktop,
  openDevToolsShortcut: DEVTOOLS_TOGGLE_SHORTCUT,
  shell,
  startEngineIfNeeded,
  toggleTraceShortcut: TRACE_TOGGLE_SHORTCUT,
  traceService,
  waitForHttpReady,
  windowControlService,
  openExternalOnDevFailure,
  startupTiming,
});

// Identity-only launcher projection. Only the canonical main Studio top frame may publish.
// Credentials remain inside the existing renderer API client; this IPC accepts no auth material.
let launcherProfilePublisher: any = null;
let launcherProfileAccount: { id: string; connected: boolean } | null = null;
let launcherProfileDialogOpen = false;

async function manageLauncherProfile() {
  if (launcherProfileDialogOpen) return;
  const account = launcherProfileAccount;
  const win = mainWin;
  if (!account || !win || win.isDestroyed()) {
    notifyDesktop('KAIT Launcher profile', 'Open Studio and sign in before connecting your profile.');
    return;
  }
  launcherProfileDialogOpen = true;
  try {
    const { response } = await dialog.showMessageBox(win, {
      type: 'question', title: 'KAIT Launcher profile',
      message: account.connected ? 'Hide your KAIT name in the launcher?' : 'Show your KAIT name in the launcher for this Desktop session?',
      detail: account.connected ? 'This does not sign you out of Studio.' : 'Only your account ID and name are shared locally. No email, password, token or avatar is shared.',
      buttons: ['Cancel', account.connected ? 'Disconnect profile' : 'Connect profile'], defaultId: 0, cancelId: 0,
    });
    if (response !== 1 || launcherProfileAccount !== account) return;
    account.connected = !account.connected;
    if (!account.connected) launcherProfilePublisher?.clear();
  } finally {
    launcherProfileDialogOpen = false;
  }
}

function clearLauncherProfile() {
  launcherProfileAccount = null;
  // Signing out must also leave the account's browser profile, otherwise the next account
  // would inherit the previous account's cookies, bookmarks and installed extensions.
  try {
    browserProfileService.setActiveAccount(null);
  } catch {
    // The profile service is best-effort here: never block the launcher profile clear.
  }
  return launcherProfilePublisher?.clear() ?? true;
}
ipcMain.handle('launcher-profile-publish', (event: any, user: any) => {
  const win = BrowserWindow.fromWebContents(event.sender);
  const info = describeHostWindow(win);
  if (info?.role !== 'main' || event.senderFrame !== event.sender.mainFrame) return false;
  try {
    const studioOrigin = new URL(isDev ? VITE_DEV_URL : event.sender.getURL()).origin;
    if (new URL(event.sender.getURL()).origin !== studioOrigin) return false;
    if (!launcherProfilePublisher) {
      const root = path.resolve(__dirname, '../..');
      const provider = require(path.join(root, 'kait_os_main/platforms/launcher/native_windows/ProfilePublisher.cjs'));
      launcherProfilePublisher = provider.createPublisher({ root, studioOrigin, engineOrigin: new URL(getAdvertisedEngineUrl()).origin, localAppData: process.env['LOCALAPPDATA'] });
      event.sender.once('destroyed', () => { clearLauncherProfile(); launcherProfilePublisher = null; });
    }
    if (!user) return clearLauncherProfile();
    if (typeof user.user_id !== 'string' || !user.user_id || user.user_id.length > 128 || user.is_active !== true) {
      clearLauncherProfile();
      return false;
    }
    if (launcherProfileAccount?.id !== user.user_id) {
      clearLauncherProfile();
      launcherProfileAccount = { id: user.user_id, connected: false };
    }
    // The browser profile follows the signed-in KAIT account, not a fixed shared folder.
    // The account id keys storage; name and avatar are display-only and never affect it.
    browserProfileService.setActiveAccount(user.user_id, {
      displayName: user.full_name || user.username,
      username: user.username,
      avatarUrl: user.profile_image_url,
    });
    return launcherProfileAccount?.connected === true && launcherProfilePublisher.publish(user);
  } catch { clearLauncherProfile(); return false; }
});
app.on('before-quit', clearLauncherProfile);

// ==================== IPC 핸들러 ====================
ipcMain.handle("get-app-info", () => {
  void resolveEnginePort().catch((err) => {
    console.warn("[KAIT Desktop] Failed to resolve engine port for app info:", err.message);
  });
  return {
    isDev,
    version: APP_VERSION,
    engineUrl: getAdvertisedEngineUrl(),
    viteUrl: isDev ? VITE_DEV_URL : null,
  };
});

ipcMain.handle(WINDOW_IPC_CHANNELS.getHostWindowInfo, (event: any) => {
  const win = BrowserWindow.fromWebContents(event.sender);
  return describeHostWindow(win);
});

traceService.registerIpcHandlers(ipcMain, TRACE_IPC_CHANNELS);

ipcMain.handle(MOTION_AVATAR_OVERLAY_IPC_CHANNELS.getCursorPoint, () => {
  const point = screen.getCursorScreenPoint();
  const x = Number(point?.x);
  const y = Number(point?.y);
  return {
    x: Number.isFinite(x) ? Math.round(x) : 0,
    y: Number.isFinite(y) ? Math.round(y) : 0,
  };
});

ipcMain.handle(MOTION_AVATAR_OVERLAY_IPC_CHANNELS.open, async (_event: any, payload: any = {}) => {
  try {
    return await ensureMotionAvatarOverlayWindow(payload?.bounds ?? payload);
  } catch (error) {
    return { success: false, error: error instanceof Error ? error.message : String(error) };
  }
});

ipcMain.handle(MOTION_AVATAR_OVERLAY_IPC_CHANNELS.close, () => closeMotionAvatarOverlayWindow());

ipcMain.handle(MOTION_AVATAR_OVERLAY_IPC_CHANNELS.setBounds, (_event: any, payload: any = {}) => {
  if (!motionAvatarOverlayWin || motionAvatarOverlayWin.isDestroyed()) return { success: false, error: "Motion avatar overlay is not open" };
  const bounds = normalizeOverlayBounds(payload?.bounds ?? payload);
  lastMotionAvatarOverlayBounds = bounds;
  motionAvatarOverlayWin.setBounds(bounds, false);
  return describeMotionAvatarOverlayWindow(motionAvatarOverlayWin);
});

ipcMain.handle(MOTION_AVATAR_OVERLAY_IPC_CHANNELS.pushState, (_event: any, payload: any = {}) => {
  latestMotionAvatarOverlayState = payload;
  sendMotionAvatarOverlayState(payload);
  return describeMotionAvatarOverlayWindow();
});

ipcMain.handle(MOTION_AVATAR_OVERLAY_IPC_CHANNELS.control, (event: any, payload: any = {}) => {
  broadcastMotionAvatarOverlayControl(event.sender, payload);
  return describeMotionAvatarOverlayWindow();
});

ipcMain.handle(MOTION_AVATAR_OVERLAY_IPC_CHANNELS.setIgnoreMouse, (_event: any, payload: any = {}) => {
  if (!motionAvatarOverlayWin || motionAvatarOverlayWin.isDestroyed()) return { success: false, error: "Motion avatar overlay is not open" };
  const ignore = typeof payload === "boolean" ? payload : Boolean(payload?.ignore);
  const forward = typeof payload === "object" && Boolean(payload?.forward);
  motionAvatarOverlayWin.setIgnoreMouseEvents(ignore, { forward });
  return describeMotionAvatarOverlayWindow(motionAvatarOverlayWin);
});

ipcMain.handle(MOTION_AVATAR_OVERLAY_IPC_CHANNELS.setFocusable, (_event: any, payload: any = {}) => {
  if (!motionAvatarOverlayWin || motionAvatarOverlayWin.isDestroyed()) return { success: false, error: "Motion avatar overlay is not open" };
  const focusable = typeof payload === "boolean" ? payload : Boolean(payload?.focusable);
  motionAvatarOverlayWin.setFocusable(focusable);
  return describeMotionAvatarOverlayWindow(motionAvatarOverlayWin);
});

displayHostService.registerIpcHandlers(ipcMain, DISPLAY_HOST_IPC_CHANNELS);
fileOpenIngress.registerIpcHandlers(ipcMain, FILE_OPEN_IPC_CHANNELS);
shellPathService.registerIpcHandlers(ipcMain, SHELL_PATH_IPC_CHANNELS);
installedAppService.registerIpcHandlers(ipcMain, INSTALLED_APP_IPC_CHANNELS);
windowControlService.registerIpcHandlers(ipcMain, WINDOW_IPC_CHANNELS, CHAT_WINDOW_IPC_CHANNELS);
systemDialogService.registerIpcHandlers(ipcMain, SYSTEM_DIALOG_IPC_CHANNELS);

// ==================== Browser Session Persistence ====================
// 브라우저 프로필 자산, 관리형 확장 레지스트리, AI webview 제어는 kait_desktop 내부 서비스가 소유한다.
browserProfileService.registerIpcHandlers(ipcMain, BROWSER_IPC_CHANNELS);
managedExtensionRegistryService.registerIpcHandlers(ipcMain, BROWSER_IPC_CHANNELS);
contentBlockingRuntimeService.registerIpcHandlers(ipcMain, BROWSER_IPC_CHANNELS);
pageTranslationRuntimeService.registerIpcHandlers(ipcMain, BROWSER_IPC_CHANNELS);
extensionWebStoreService.registerIpcHandlers(ipcMain, BROWSER_IPC_CHANNELS);
browserHistoryService.registerIpcHandlers(ipcMain, BROWSER_IPC_CHANNELS);
browserDataService.registerIpcHandlers(ipcMain, BROWSER_IPC_CHANNELS);
browserPermissionsService.registerIpcHandlers(ipcMain, BROWSER_IPC_CHANNELS);
secureNetworkRuntimeService.registerIpcHandlers(ipcMain, BROWSER_IPC_CHANNELS);
aiBrowserControlService.registerIpcHandlers(ipcMain, AI_BROWSER_IPC_CHANNELS);

// A visible window is a handoff, not proof of authentication or onboarding.
async function presentDesktopWindow(target: "main" | "mini", id: unknown, warm: boolean) {
  const ticket = folderClient ? launchTicket(id) : null;
  let shown = false;
  try {
    let win: Electron.BrowserWindow | null;
    if (warm && target === "main" && mainWin && !mainWin.isDestroyed()) {
      // Focus the current Studio session without navigating or resetting it.
      win = mainWin;
      if (win.isMinimized()) win.restore();
      win.show();
      win.focus();
    } else {
      win = await (target === "mini" ? trayService.openMiniWindow() : trayService.openMainWindow());
    }
    if (ticket && win) {
      shown = await waitForPresentation(win, getEngineUrl(), target) && win === (target === "main" ? mainWin : miniWin);
    }
  } catch (error) {
    console.warn("[KAIT Desktop] Window activation failed:", error);
  } finally {
    if (ticket) reportPresentation(path.dirname(app.getPath("userData")), ticket, shown);
  }
}

// ==================== 앱 이벤트 ====================
app.on("ready", async () => {
  startupTiming.mark("app:ready", { isDev });
  if (!gotSingleInstanceLock) return;

  // Re-clamp the resident companion whenever monitor topology/work areas move.
  // This preserves the user's position when possible and prevents an old saved
  // point from reopening the transparent pet window off-screen.
  screen.on("display-added", rehomeMotionAvatarOverlay);
  screen.on("display-removed", rehomeMotionAvatarOverlay);
  screen.on("display-metrics-changed", rehomeMotionAvatarOverlay);

  if (desktopRuntimePolicy.startContentBlockingRuntime) {
    void contentBlockingRuntimeService.start().catch((error: any) => {
      console.warn("[KAIT Desktop] Failed to start content blocking runtime:", error.message);
    });
  } else {
    console.log("[KAIT Desktop] Content blocking runtime disabled by memory policy.");
  }
  if (desktopRuntimePolicy.startPageTranslationRuntime) {
    void pageTranslationRuntimeService.start().catch((error: any) => {
      console.warn("[KAIT Desktop] Failed to start page translation runtime:", error.message);
    });
  } else {
    console.log("[KAIT Desktop] Page translation runtime disabled by memory policy.");
  }
  // Secure network is a proxy control, not an extension runtime: it costs nothing
  // until a session bootstraps, so it always starts.
  void secureNetworkRuntimeService.start().catch((error: any) => {
    console.warn("[KAIT Desktop] Failed to start secure network runtime:", error.message);
  });
  console.log(`[KAIT Desktop] Starting in ${isDev ? "DEVELOPMENT" : "PRODUCTION"} mode`);
  if (isDev) {
    console.log(`[KAIT Desktop] DevTools: ${openDevToolsInDev ? "enabled" : "disabled"}`);
    console.log(`[KAIT Desktop] Uncapped FPS: ${uncapDesktopFrameRate ? "enabled" : "disabled"}`);
  }
  try {
    await resolveEnginePort();
  } catch (err) {
    console.warn("[KAIT Desktop] Failed to resolve engine port:", err instanceof Error ? err.message : String(err));
  }

  if (isDev) {
    console.log(`[KAIT Desktop] Vite URL: ${VITE_DEV_URL}`);
  }
  console.log(`[KAIT Desktop] Backend URL: ${getEngineUrl()}`);
  console.log(`[KAIT Desktop] Engine config path: ${getEngineConfigPath()}`);
  try {
    console.log(`[KAIT Desktop] Engine executable: ${getEngineCommand().cmd}`);
  } catch { }

  // Remove the default application menu (File/Edit/View/Window/Help) for a more app-like feel.
  Menu.setApplicationMenu(null);

  webContentsService.registerAppHandlers();

  trayService.createTray();

  const startupTarget = resolveStartupWindowTarget({
    argv: process.argv,
    installedApp: launchInstalledApp,
    acceptedFileCount: coldFileOpen.accepted,
    isDev,
  });
  if (startupTarget === "installed-app" && launchInstalledApp) {
    // A shortcut launch targets one installed app, not the Studio shell.
    console.log(`[KAIT Desktop] Opening installed app for startup: ${launchInstalledApp}`);
    void openInstalledAppWindow(launchInstalledApp);
  } else if (startupTarget === "main" || startupTarget === "mini") {
    console.log(`[KAIT Desktop] Opening ${startupTarget} window for startup...`);
    setTimeout(() => { void presentDesktopWindow(startupTarget, presentationId, false); }, 500);
  }
  const shortcutRegistered = globalShortcut.register(TRACE_TOGGLE_SHORTCUT, () => {
    traceService.toggle("shortcut").catch((error: any) => {
      console.error("[KAIT Desktop] Trace shortcut toggle failed:", error);
    });
  });
  if (shortcutRegistered) {
    console.log(`[KAIT Desktop] Interaction trace shortcut registered: ${TRACE_TOGGLE_SHORTCUT}`);
  } else {
    console.warn(`[KAIT Desktop] Failed to register trace shortcut: ${TRACE_TOGGLE_SHORTCUT}`);
  }

  const devtoolsShortcutRegistered = globalShortcut.register(DEVTOOLS_TOGGLE_SHORTCUT, () => {
    const ok = windowControlService.toggleDevTools({ role: DESKTOP_WINDOW_ROLES.MAIN });
    if (!ok) {
      notifyDesktop("KAIT DevTools", "No active window found");
    }
  });
  if (devtoolsShortcutRegistered) {
    console.log(`[KAIT Desktop] DevTools shortcut registered: ${DEVTOOLS_TOGGLE_SHORTCUT}`);
  } else {
    console.warn(`[KAIT Desktop] Failed to register DevTools shortcut: ${DEVTOOLS_TOGGLE_SHORTCUT}`);
  }

  if (desktopRuntimePolicy.autoStartProfiler) {
    void traceService.startProfiler("env:auto-start").catch((error: any) => {
      console.error("[KAIT Desktop] Failed to auto-start performance profiler:", error);
    });
  }

  // Auto-update runs after boot, non-blocking. No-op in dev / when disabled.
  try {
    updateService.start();
  } catch (error: unknown) {
    console.warn("[KAIT Desktop] Failed to start auto-update service:", error instanceof Error ? error.message : String(error));
  }
});

app.on("second-instance", async (_event: unknown, argv: string[], cwd: string, additionalData: unknown) => {
  const requestedInstalledApp = secondInstanceInstalledApp(additionalData, argv);
  if (requestedInstalledApp) {
    // Re-launching a shortcut focuses that app's window instead of hijacking Studio.
    await openInstalledAppWindow(requestedInstalledApp);
    return;
  }
  const result = fileOpenIngress.enqueue(secondInstanceFilePaths(argv, additionalData, cwd));
  if (result.rejected) console.warn(`[KAIT Desktop] Rejected ${result.rejected} unsupported/unavailable Open With file(s).`);
  const ticket = (additionalData as { presentationId?: unknown } | null)?.presentationId;
  const secondInstanceTarget = resolveSecondInstanceTarget({ argv, additionalData, acceptedFileCount: result.accepted });
  await presentDesktopWindow(secondInstanceTarget, ticket, true);
});

app.on("before-quit", (event: any) => {
  if (quitReady) return;
  event.preventDefault();
  void requestDesktopQuit();
});

app.on("window-all-closed", () => {
  // Keep tray app running even when window is closed.
});
