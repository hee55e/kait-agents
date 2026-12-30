/**
 * Preload Script for KAIT Desktop
 *
 * contextIsolation이 활성화된 상태에서 렌더러 프로세스에
 * 안전하게 API를 노출합니다.
 */

const { contextBridge, ipcRenderer } = require("electron");
const PRELOAD_CHANNEL_ARG_PREFIX = "--kait-ipc-channels=";
const PAGE_TRANSLATION_GUEST_PRELOAD_ARG_PREFIX = "--kait-page-translation-guest-preload=";
const HOST_WINDOW_INFO_ARG_PREFIX = "--kait-host-window-info=";

// Sandboxed preload scripts in modern Electron cannot reliably require arbitrary local modules.
// main.js injects the channel map through additionalArguments so preload stays sandbox-safe.
const DEFAULT_PRELOAD_CHANNELS = Object.freeze({
  browser: Object.freeze({
    getPartition: "browser-get-partition",
    getAccountProfile: "browser-get-account-profile",
    clearSession: "browser-clear-session",
    flushSession: "browser-flush-session",
    getCookies: "browser-get-cookies",
    setUserAgent: "browser-set-user-agent",
    listManagedExtensions: "browser-managed-extensions-list",
    setManagedExtensionProfileCategory: "browser-managed-extensions-set-profile-category",
    updateManagedExtension: "browser-managed-extensions-update",
    getPageTranslationState: "browser-page-translation-state",
    translatePage: "browser-page-translate",
    restoreTranslatedPage: "browser-page-restore-translated",
    setPageTranslationSitePreference: "browser-page-translation-site-preference-set",
    pageTranslationGuestBridge: "browser-page-translation-guest-bridge",
    getContentBlockingState: "browser-content-blocking-state",
    setContentBlockingSitePreference: "browser-content-blocking-site-preference-set",
    listBookmarks: "browser-list-bookmarks",
    createBookmark: "browser-create-bookmark",
    createFolder: "browser-create-folder",
    updateBookmark: "browser-update-bookmark",
    deleteBookmark: "browser-delete-bookmark",
    moveBookmark: "browser-move-bookmark",
    getExtensionWebStoreState: "browser-extension-web-store-state",
    getHistory: "browser-history-list",
    deleteHistoryEntry: "browser-history-delete-entry",
    deleteHistory: "browser-history-delete-range",
    clearHistory: "browser-history-clear",
    clearBrowsingData: "browser-clear-browsing-data",
    getDownloads: "browser-downloads-list",
    clearDownloads: "browser-downloads-clear",
    openDownload: "browser-downloads-open",
    revealDownload: "browser-downloads-reveal",
    // VPN-style secure network: real proxy control (always-on / per-site).
    // These keys must exist here as well as in browser/ipcChannels.ts, because
    // mergeChannelDefaults only walks keys present in this defaults map — an
    // injected payload cannot introduce a new key, and a missing key makes
    // invokeChannel() call ipcRenderer.invoke(undefined, ...).
    getSecureNetworkState: "browser-secure-network-state",
    setSecureNetworkEnabled: "browser-secure-network-set-enabled",
    setSecureNetworkMode: "browser-secure-network-set-mode",
    setSecureNetworkEndpoint: "browser-secure-network-set-endpoint",
    setSecureNetworkSitePreference: "browser-secure-network-set-site-preference",
    getSitePermissions: "browser-site-permissions-state",
    setSitePermissionDefault: "browser-site-permissions-set-default",
    setSitePermission: "browser-site-permissions-set-site",
    clearSitePermission: "browser-site-permissions-clear-site",
    clearAllSitePermissions: "browser-site-permissions-clear-all",
    listStoreExtensions: "browser-store-extensions-list",
    setStoreExtensionEnabled: "browser-store-extensions-set-enabled",
    setStoreExtensionPinned: "browser-store-extensions-set-pinned",
    uninstallStoreExtension: "browser-store-extensions-uninstall",
    openStoreExtensionPopup: "browser-store-extensions-open-popup",
  }),
  aiBrowser: Object.freeze({
    register: "ai-browser-register",
    unregister: "ai-browser-unregister",
    list: "ai-browser-list",
    screenshot: "ai-browser-screenshot",

    overview: "ai-browser-overview",
    copyScreenshotToClipboard: "ai-browser-copy-screenshot-to-clipboard",
    captureRegionToClipboard: "ai-browser-capture-region-to-clipboard",
    execute: "ai-browser-execute",
    upload: "ai-browser-upload",
    rawInput: "ai-browser-raw-input",
    click: "ai-browser-click",
    doubleClick: "ai-browser-double-click",
    type: "ai-browser-type",
    key: "ai-browser-key",
    scroll: "ai-browser-scroll",
    navigate: "ai-browser-navigate",
    goBack: "ai-browser-go-back",
    goForward: "ai-browser-go-forward",
    reload: "ai-browser-reload",
    getState: "ai-browser-get-state",
    setViewportProfile: "ai-browser-set-viewport-profile",
    listTargets: "ai-browser-list-targets",
    registerTarget: "ai-browser-register-target",
    unregisterTarget: "ai-browser-unregister-target",
    selectTarget: "ai-browser-select-target",
    targetCommand: "ai-browser-target-command",
    openTarget: "ai-browser-open-target",
    dialogAccept: "ai-browser-dialog-accept",
    dialogDismiss: "ai-browser-dialog-dismiss",
    clickAndCollectDownload: "ai-browser-click-and-collect-download",
  }),
  desktop: Object.freeze({
    chatWindow: Object.freeze({
      openTab: "chat-open-tab",
      focusWindow: "chat-focus-window",
    }),
    systemDialog: Object.freeze({
      confirmSync: "system-dialog-confirm-sync",
      alertSync: "system-dialog-alert-sync",
      releaseInputModifiers: "system-dialog-release-input-modifiers",
    }),
    trace: Object.freeze({
      start: "performance-trace-start",
      stop: "performance-trace-stop",
      toggle: "performance-trace-toggle",
      status: "performance-trace-status",
      openDir: "performance-trace-open-dir",
      openLast: "performance-trace-open-last",
      profilerStart: "performance-profiler-start",
      profilerStop: "performance-profiler-stop",
      profilerStatus: "performance-profiler-status",
      profilerSnapshot: "performance-profiler-snapshot",
      profilerOpenDir: "performance-profiler-open-dir",
      profilerCaptureHeapSnapshot: "performance-profiler-capture-heap-snapshot",
      profilerOptimizeRuntime: "performance-profiler-optimize-runtime",
    }),
    traceStatus: "kait:performance-trace-status",
    traceProfilerStatus: "kait:performance-profiler-status",
    window: Object.freeze({
      minimize: "window-minimize",
      maximize: "window-maximize",
      close: "window-close",
      isMaximized: "window-is-maximized",
      resize: "window-resize",
      getSize: "window-get-size",
      toggleDevTools: "desktop-toggle-devtools",
      getHostWindowInfo: "desktop-get-host-window-info",
    }),
    displayHost: Object.freeze({
      getEnvironment: "display-host-get-environment",
      getWindowState: "display-host-get-window-state",
      listDisplays: "display-host-list-displays",
      getPrimaryDisplay: "display-host-get-primary-display",
      isFullScreen: "display-host-is-full-screen",
      setFullScreen: "display-host-set-full-screen",
      getWindowBounds: "display-host-get-window-bounds",
      setWindowBounds: "display-host-set-window-bounds",
      moveToDisplay: "display-host-move-to-display",
      setPresentationMode: "display-host-set-presentation-mode",
      setZoomFactor: "display-host-set-zoom-factor",
      getPolicy: "display-host-get-policy",
      requestOrientationChange: "display-host-request-orientation-change",
      requestResolutionChange: "display-host-request-resolution-change",
      metricsChanged: "kait:display-host-metrics-changed",
    }),
    fileOpen: Object.freeze({
      setReady: "file-open-set-ready",
      getPending: "file-open-get-pending",
      acknowledge: "file-open-acknowledge",
      available: "kait:file-open-available",
    }),
    shellPath: Object.freeze({
      revealPath: "shell-path-reveal",
    }),
    installedApp: Object.freeze({
      list: "installed-app-list",
      isInstalled: "installed-app-is-installed",
      install: "installed-app-install",
      uninstall: "installed-app-uninstall",
      open: "installed-app-open",
    }),
    motionAvatarOverlay: Object.freeze({
      open: "motion-avatar-overlay-open",
      close: "motion-avatar-overlay-close",
      setBounds: "motion-avatar-overlay-set-bounds",
      pushState: "motion-avatar-overlay-push-state",
      control: "motion-avatar-overlay-control",
      getCursorPoint: "motion-avatar-overlay-get-cursor-point",
      setIgnoreMouse: "motion-avatar-overlay-set-ignore-mouse",
      setFocusable: "motion-avatar-overlay-set-focusable",
      stateEvent: "kait:motion-avatar-overlay-state",
      controlEvent: "kait:motion-avatar-overlay-control",
    }),
  }),
});

function resolvePreloadChannels(argv = process.argv) {

  const mergeChannelDefaults = (defaults: any, candidate: any): any => {
    if (!defaults || typeof defaults !== "object" || Array.isArray(defaults)) {
      return typeof candidate === "string" && candidate ? candidate : defaults;
    }
    const source = candidate && typeof candidate === "object" && !Array.isArray(candidate) ? candidate : {};
    const merged: Record<string, any> = Array.isArray(defaults) ? [] : {};
    for (const key of Object.keys(defaults)) {
      merged[key] = mergeChannelDefaults((defaults as any)[key], source[key]);
    }
    return Object.freeze(merged);
  };
  const arg = Array.isArray(argv)
    ? argv.find((entry) => typeof entry === "string" && entry.startsWith(PRELOAD_CHANNEL_ARG_PREFIX))
    : null;
  if (!arg) return DEFAULT_PRELOAD_CHANNELS;

  try {
    const payload = decodeURIComponent(arg.slice(PRELOAD_CHANNEL_ARG_PREFIX.length));
    const parsed = JSON.parse(payload);
    if (!parsed || typeof parsed !== "object") return DEFAULT_PRELOAD_CHANNELS;
    return mergeChannelDefaults(DEFAULT_PRELOAD_CHANNELS, parsed);
  } catch (error) {
    console.error("[KAIT Preload] Failed to parse channel payload:", error);
    return DEFAULT_PRELOAD_CHANNELS;
  }
}

function resolveGuestPreloadPath(argv = process.argv) {
  const arg = Array.isArray(argv)
    ? argv.find((entry) => typeof entry === "string" && entry.startsWith(PAGE_TRANSLATION_GUEST_PRELOAD_ARG_PREFIX))
    : null;
  if (!arg) return "";

  try {
    return decodeURIComponent(arg.slice(PAGE_TRANSLATION_GUEST_PRELOAD_ARG_PREFIX.length));
  } catch (error) {
    console.error("[KAIT Preload] Failed to parse page translation guest preload path:", error);
    return "";
  }
}

function resolveHostWindowInfo(argv = process.argv) {
  const arg = Array.isArray(argv)
    ? argv.find((entry) => typeof entry === "string" && entry.startsWith(HOST_WINDOW_INFO_ARG_PREFIX))
    : null;
  if (!arg) return { role: "unknown" };

  try {
    const payload = decodeURIComponent(arg.slice(HOST_WINDOW_INFO_ARG_PREFIX.length));
    const parsed = JSON.parse(payload);
    return { role: typeof parsed?.role === "string" ? parsed.role : "unknown" };
  } catch (error) {
    console.error("[KAIT Preload] Failed to parse host window info:", error);
    return { role: "unknown" };
  }
}

const PRELOAD_CHANNELS = resolvePreloadChannels();
const PAGE_TRANSLATION_GUEST_PRELOAD_PATH = resolveGuestPreloadPath();
const HOST_WINDOW_INFO = Object.freeze(resolveHostWindowInfo());
const BROWSER_IPC_CHANNELS = PRELOAD_CHANNELS.browser;
const AI_BROWSER_IPC_CHANNELS = PRELOAD_CHANNELS.aiBrowser;
const CHAT_WINDOW_IPC_CHANNELS = PRELOAD_CHANNELS.desktop.chatWindow;
const SYSTEM_DIALOG_IPC_CHANNELS = PRELOAD_CHANNELS.desktop.systemDialog;
const TRACE_IPC_CHANNELS = PRELOAD_CHANNELS.desktop.trace;
const TRACE_STATUS_CHANNEL = PRELOAD_CHANNELS.desktop.traceStatus;
const TRACE_PROFILER_STATUS_CHANNEL =
  PRELOAD_CHANNELS.desktop.traceProfilerStatus || "kait:performance-profiler-status";
const WINDOW_IPC_CHANNELS = PRELOAD_CHANNELS.desktop.window;
const DISPLAY_HOST_IPC_CHANNELS = PRELOAD_CHANNELS.desktop.displayHost;
const SHELL_PATH_IPC_CHANNELS = PRELOAD_CHANNELS.desktop.shellPath;
const INSTALLED_APP_IPC_CHANNELS = PRELOAD_CHANNELS.desktop.installedApp;

const FILE_OPEN_IPC_CHANNELS = PRELOAD_CHANNELS.desktop.fileOpen;
const MOTION_AVATAR_OVERLAY_IPC_CHANNELS = PRELOAD_CHANNELS.desktop.motionAvatarOverlay;

const invokeChannel = (channel: any) => (...args: any[]) => ipcRenderer.invoke(channel, ...args);
const sendChannel = (channel: any) => (...args: any[]) => ipcRenderer.send(channel, ...args);
const sendSyncChannel = (channel: any) => (...args: any[]) => ipcRenderer.sendSync(channel, ...args);
const subscribeChannel = (channel: any) => (callback: any) => {
  const listener = (_event: any, data: any) => callback(data);
  ipcRenderer.on(channel, listener);
  return () => ipcRenderer.removeListener(channel, listener);
};

// ==================== Electron API 노출 ====================
contextBridge.exposeInMainWorld("kaitDesktop", {
  // Electron 환경 여부 플래그
  isElectron: true,

  // 플랫폼 정보
  platform: process.platform,

  // 앱 정보 가져오기
  getAppInfo: invokeChannel("get-app-info"),

  // Only identity fields; main enforces canonical host/origin and user consent.
  launcherProfile: { publish: invokeChannel('launcher-profile-publish') },

  // Host window role/lifecycle identity; injected synchronously by the Electron host.
  hostWindow: HOST_WINDOW_INFO,
  getHostWindowInfo: invokeChannel(WINDOW_IPC_CHANNELS.getHostWindowInfo),

  // Interaction Trace (브라우저/컴포지터/GPU 병목 추적)
  performanceTrace: {
    start: invokeChannel(TRACE_IPC_CHANNELS.start),
    stop: invokeChannel(TRACE_IPC_CHANNELS.stop),
    toggle: invokeChannel(TRACE_IPC_CHANNELS.toggle),
    status: invokeChannel(TRACE_IPC_CHANNELS.status),
    openTraceDir: invokeChannel(TRACE_IPC_CHANNELS.openDir),
    openLastTrace: invokeChannel(TRACE_IPC_CHANNELS.openLast),
    onStatus: subscribeChannel(TRACE_STATUS_CHANNEL),
    profilerStart: invokeChannel(TRACE_IPC_CHANNELS.profilerStart),
    profilerStop: invokeChannel(TRACE_IPC_CHANNELS.profilerStop),
    profilerStatus: invokeChannel(TRACE_IPC_CHANNELS.profilerStatus),
    profilerSnapshot: invokeChannel(TRACE_IPC_CHANNELS.profilerSnapshot),
    openProfilerDir: invokeChannel(TRACE_IPC_CHANNELS.profilerOpenDir),
    captureHeapSnapshot: invokeChannel(TRACE_IPC_CHANNELS.profilerCaptureHeapSnapshot),
    optimizeRuntime: invokeChannel(TRACE_IPC_CHANNELS.profilerOptimizeRuntime),
    onProfilerStatus: subscribeChannel(TRACE_PROFILER_STATUS_CHANNEL),
  },

  // 버전 정보
  versions: {
    node: process.versions.node,
    chrome: process.versions.chrome,
    electron: process.versions.electron,
  },

  // ✨ Window Control API (Frameless Window용)
  windowControls: {
    minimize: sendChannel(WINDOW_IPC_CHANNELS.minimize),
    maximize: sendChannel(WINDOW_IPC_CHANNELS.maximize),
    close: sendChannel(WINDOW_IPC_CHANNELS.close),
    isMaximized: invokeChannel(WINDOW_IPC_CHANNELS.isMaximized),
    toggleDevTools: invokeChannel(WINDOW_IPC_CHANNELS.toggleDevTools),
    getHostWindowInfo: invokeChannel(WINDOW_IPC_CHANNELS.getHostWindowInfo),
    // Mini 창 크기 조절
    resize: sendChannel(WINDOW_IPC_CHANNELS.resize),
    getSize: invokeChannel(WINDOW_IPC_CHANNELS.getSize),
  },

  // Display Host API: OS/window/display environment authority owned by Electron main.
  displayHost: {
    getEnvironment: invokeChannel(DISPLAY_HOST_IPC_CHANNELS.getEnvironment),
    getWindowState: invokeChannel(DISPLAY_HOST_IPC_CHANNELS.getWindowState),
    listDisplays: invokeChannel(DISPLAY_HOST_IPC_CHANNELS.listDisplays),
    getPrimaryDisplay: invokeChannel(DISPLAY_HOST_IPC_CHANNELS.getPrimaryDisplay),
    isFullScreen: invokeChannel(DISPLAY_HOST_IPC_CHANNELS.isFullScreen),
    setFullScreen: (enabled: any) => ipcRenderer.invoke(DISPLAY_HOST_IPC_CHANNELS.setFullScreen, { enabled }),
    getWindowBounds: invokeChannel(DISPLAY_HOST_IPC_CHANNELS.getWindowBounds),
    setWindowBounds: (bounds: any, options: any = {}) => ipcRenderer.invoke(DISPLAY_HOST_IPC_CHANNELS.setWindowBounds, { ...options, bounds }),
    moveToDisplay: (displayId: any, options: any = {}) => ipcRenderer.invoke(DISPLAY_HOST_IPC_CHANNELS.moveToDisplay, { ...options, displayId }),
    setPresentationMode: (enabled: any, options: any = {}) => ipcRenderer.invoke(DISPLAY_HOST_IPC_CHANNELS.setPresentationMode, { ...options, enabled }),
    setZoomFactor: (zoomFactor: any) => ipcRenderer.invoke(DISPLAY_HOST_IPC_CHANNELS.setZoomFactor, { zoomFactor }),
    getPolicy: invokeChannel(DISPLAY_HOST_IPC_CHANNELS.getPolicy),
    requestOrientationChange: (payload: any = {}) => ipcRenderer.invoke(DISPLAY_HOST_IPC_CHANNELS.requestOrientationChange, payload),
    requestResolutionChange: (payload: any = {}) => ipcRenderer.invoke(DISPLAY_HOST_IPC_CHANNELS.requestResolutionChange, payload),
    onMetricsChanged: subscribeChannel(DISPLAY_HOST_IPC_CHANNELS.metricsChanged),
  },

  fileOpen: {
    setReady: (ready: boolean) => ipcRenderer.invoke(FILE_OPEN_IPC_CHANNELS.setReady, ready),
    getPending: invokeChannel(FILE_OPEN_IPC_CHANNELS.getPending),
    acknowledge: (ids: string[]) => ipcRenderer.invoke(FILE_OPEN_IPC_CHANNELS.acknowledge, ids),
    onAvailable: subscribeChannel(FILE_OPEN_IPC_CHANNELS.available),
  },

  shellPath: {
    revealPath: (path: any) => ipcRenderer.invoke(SHELL_PATH_IPC_CHANNELS.revealPath, { path }),
  },

  // Installed apps: a ui_app promoted to a first-class OS application.
  // Registry and shortcuts are owned by the Electron main process, not the renderer.
  installedApps: {
    list: invokeChannel(INSTALLED_APP_IPC_CHANNELS.list),
    isInstalled: (appId: any) => ipcRenderer.invoke(INSTALLED_APP_IPC_CHANNELS.isInstalled, { appId }),
    install: (payload: any = {}) => ipcRenderer.invoke(INSTALLED_APP_IPC_CHANNELS.install, payload),
    uninstall: (appId: any) => ipcRenderer.invoke(INSTALLED_APP_IPC_CHANNELS.uninstall, { appId }),
    open: (appId: any) => ipcRenderer.invoke(INSTALLED_APP_IPC_CHANNELS.open, { appId }),
  },

  // Motion Avatar Companion overlay: transparent desktop-level pet window bridge.
  motionAvatarOverlay: {
    open: (bounds: any) => ipcRenderer.invoke(MOTION_AVATAR_OVERLAY_IPC_CHANNELS.open, { bounds }),
    close: invokeChannel(MOTION_AVATAR_OVERLAY_IPC_CHANNELS.close),
    setBounds: (bounds: any) => ipcRenderer.invoke(MOTION_AVATAR_OVERLAY_IPC_CHANNELS.setBounds, { bounds }),
    pushState: (payload: any) => ipcRenderer.invoke(MOTION_AVATAR_OVERLAY_IPC_CHANNELS.pushState, payload),
    control: (payload: any) => ipcRenderer.invoke(MOTION_AVATAR_OVERLAY_IPC_CHANNELS.control, payload),
    getCursorPoint: invokeChannel(MOTION_AVATAR_OVERLAY_IPC_CHANNELS.getCursorPoint),
    setIgnoreMouse: (ignore: any, options: any = {}) => ipcRenderer.invoke(MOTION_AVATAR_OVERLAY_IPC_CHANNELS.setIgnoreMouse, { ...options, ignore }),
    setFocusable: (focusable: any) => ipcRenderer.invoke(MOTION_AVATAR_OVERLAY_IPC_CHANNELS.setFocusable, { focusable }),
    onState: subscribeChannel(MOTION_AVATAR_OVERLAY_IPC_CHANNELS.stateEvent),
    onControl: subscribeChannel(MOTION_AVATAR_OVERLAY_IPC_CHANNELS.controlEvent),
  },

  // Electron-safe blocking dialogs
  systemDialog: {
    confirmSync: sendSyncChannel(SYSTEM_DIALOG_IPC_CHANNELS.confirmSync),
    alertSync: sendSyncChannel(SYSTEM_DIALOG_IPC_CHANNELS.alertSync),
    releaseInputModifiers: invokeChannel(SYSTEM_DIALOG_IPC_CHANNELS.releaseInputModifiers),
  },

  // Chat Full 전용 탭/윈도우 제어
  chat: {
    openTab: (url: any) => ipcRenderer.invoke(CHAT_WINDOW_IPC_CHANNELS.openTab, { url }),
    focusWindow: invokeChannel(CHAT_WINDOW_IPC_CHANNELS.focusWindow),
  },

  // ✨ Browser Session API (webview 로그인 상태 유지)
  browser: {
    // 세션 파티션 가져오기 (persist:kait-browser-{profileName})
    getPartition: invokeChannel(BROWSER_IPC_CHANNELS.getPartition),

    // 로그인한 KAIT 계정의 표시 정보(이름·아바타). 파티션 키와는 별개다.
    getAccountProfile: invokeChannel(BROWSER_IPC_CHANNELS.getAccountProfile),

    // 세션 클리어 (로그아웃)
    clearSession: invokeChannel(BROWSER_IPC_CHANNELS.clearSession),

    // 최신 쿠키/스토리지 상태를 디스크에 확정 저장
    flushSession: invokeChannel(BROWSER_IPC_CHANNELS.flushSession),

    // 쿠키 조회 (디버깅용)
    getCookies: invokeChannel(BROWSER_IPC_CHANNELS.getCookies),

    // User-Agent 설정
    setUserAgent: invokeChannel(BROWSER_IPC_CHANNELS.setUserAgent),

    // 프로필별 관리형 확장 레지스트리
    extensions: {
      list: invokeChannel(BROWSER_IPC_CHANNELS.listManagedExtensions),
      setProfileCategory: invokeChannel(BROWSER_IPC_CHANNELS.setManagedExtensionProfileCategory),
      update: invokeChannel(BROWSER_IPC_CHANNELS.updateManagedExtension),
    },

    translation: {
      guestPreloadPath: PAGE_TRANSLATION_GUEST_PRELOAD_PATH,
      getState: invokeChannel(BROWSER_IPC_CHANNELS.getPageTranslationState),
      translatePage: invokeChannel(BROWSER_IPC_CHANNELS.translatePage),
      restorePage: invokeChannel(BROWSER_IPC_CHANNELS.restoreTranslatedPage),
      setSitePreference: invokeChannel(BROWSER_IPC_CHANNELS.setPageTranslationSitePreference),
    },

    contentBlocking: {
      getState: invokeChannel(BROWSER_IPC_CHANNELS.getContentBlockingState),
      setSitePreference: invokeChannel(BROWSER_IPC_CHANNELS.setContentBlockingSitePreference),
    },

    // VPN-style secure network: real proxy control (always-on / per-site)
    secureNetwork: {
      getState: invokeChannel(BROWSER_IPC_CHANNELS.getSecureNetworkState),
      setEnabled: invokeChannel(BROWSER_IPC_CHANNELS.setSecureNetworkEnabled),
      setMode: invokeChannel(BROWSER_IPC_CHANNELS.setSecureNetworkMode),
      setEndpoint: invokeChannel(BROWSER_IPC_CHANNELS.setSecureNetworkEndpoint),
      setSitePreference: invokeChannel(BROWSER_IPC_CHANNELS.setSecureNetworkSitePreference),
    },

    // 프로필별 북마크/폴더 관리
    listBookmarks: invokeChannel(BROWSER_IPC_CHANNELS.listBookmarks),
    createBookmark: invokeChannel(BROWSER_IPC_CHANNELS.createBookmark),
    createFolder: invokeChannel(BROWSER_IPC_CHANNELS.createFolder),
    updateBookmark: invokeChannel(BROWSER_IPC_CHANNELS.updateBookmark),
    deleteBookmark: invokeChannel(BROWSER_IPC_CHANNELS.deleteBookmark),
    moveBookmark: invokeChannel(BROWSER_IPC_CHANNELS.moveBookmark),

    // Browsing history. KAIT owns these timestamps, so period deletion is real.
    history: {
      list: invokeChannel(BROWSER_IPC_CHANNELS.getHistory),
      deleteEntry: invokeChannel(BROWSER_IPC_CHANNELS.deleteHistoryEntry),
      deleteRange: invokeChannel(BROWSER_IPC_CHANNELS.deleteHistory),
      clear: invokeChannel(BROWSER_IPC_CHANNELS.clearHistory),
    },

    // Selective clearing. Cache/cookies have no time range in Electron; history does.
    data: {
      clear: invokeChannel(BROWSER_IPC_CHANNELS.clearBrowsingData),
    },

    downloads: {
      list: invokeChannel(BROWSER_IPC_CHANNELS.getDownloads),
      clear: invokeChannel(BROWSER_IPC_CHANNELS.clearDownloads),
      open: invokeChannel(BROWSER_IPC_CHANNELS.openDownload),
      reveal: invokeChannel(BROWSER_IPC_CHANNELS.revealDownload),
    },

    permissions: {
      getState: invokeChannel(BROWSER_IPC_CHANNELS.getSitePermissions),
      setDefault: invokeChannel(BROWSER_IPC_CHANNELS.setSitePermissionDefault),
      setSite: invokeChannel(BROWSER_IPC_CHANNELS.setSitePermission),
      clearSite: invokeChannel(BROWSER_IPC_CHANNELS.clearSitePermission),
      clearAll: invokeChannel(BROWSER_IPC_CHANNELS.clearAllSitePermissions),
    },

    // Extensions installed from the Chrome Web Store, with pin and enable/disable.
    storeExtensions: {
      list: invokeChannel(BROWSER_IPC_CHANNELS.listStoreExtensions),
      setEnabled: invokeChannel(BROWSER_IPC_CHANNELS.setStoreExtensionEnabled),
      setPinned: invokeChannel(BROWSER_IPC_CHANNELS.setStoreExtensionPinned),
      uninstall: invokeChannel(BROWSER_IPC_CHANNELS.uninstallStoreExtension),
      openPopup: invokeChannel(BROWSER_IPC_CHANNELS.openStoreExtensionPopup),
    },
  },

  // ✨ AI Browser Control API (AI가 webview 직접 제어)
  aiBrowser: {
    // Webview 등록 (AI 제어 대상으로)
    register: invokeChannel(AI_BROWSER_IPC_CHANNELS.register),

    // Webview 등록 해제
    unregister: invokeChannel(AI_BROWSER_IPC_CHANNELS.unregister),

    // 등록된 viewport 목록
    list: invokeChannel(AI_BROWSER_IPC_CHANNELS.list),

    // 스크린샷 캡처 (AI 비전용)
    screenshot: invokeChannel(AI_BROWSER_IPC_CHANNELS.screenshot),


    // Focus-safe full-document page overview capture
    overview: invokeChannel(AI_BROWSER_IPC_CHANNELS.overview),

    // 사용자용 전체 스크린샷을 클립보드 이미지로 저장
    copyScreenshotToClipboard: invokeChannel(AI_BROWSER_IPC_CHANNELS.copyScreenshotToClipboard),

    // 사용자 지정 영역을 캡처해서 클립보드 이미지로 저장
    captureRegionToClipboard: invokeChannel(AI_BROWSER_IPC_CHANNELS.captureRegionToClipboard),

    // JavaScript 실행 (DOM 조작)
    execute: invokeChannel(AI_BROWSER_IPC_CHANNELS.execute),
    upload: invokeChannel(AI_BROWSER_IPC_CHANNELS.upload),

    // Raw input event forwarding for advanced browser.act hardware actions
    rawInput: invokeChannel(AI_BROWSER_IPC_CHANNELS.rawInput),

    // 클릭 (좌표 기반)
    click: invokeChannel(AI_BROWSER_IPC_CHANNELS.click),

    // 더블클릭
    doubleClick: invokeChannel(AI_BROWSER_IPC_CHANNELS.doubleClick),

    // 텍스트 입력
    type: invokeChannel(AI_BROWSER_IPC_CHANNELS.type),

    // 키 입력 (특수키)
    key: invokeChannel(AI_BROWSER_IPC_CHANNELS.key),

    // 스크롤
    scroll: invokeChannel(AI_BROWSER_IPC_CHANNELS.scroll),

    // URL 이동
    navigate: invokeChannel(AI_BROWSER_IPC_CHANNELS.navigate),

    // 뒤로
    goBack: invokeChannel(AI_BROWSER_IPC_CHANNELS.goBack),

    // 앞으로
    goForward: invokeChannel(AI_BROWSER_IPC_CHANNELS.goForward),

    // 새로고침
    reload: invokeChannel(AI_BROWSER_IPC_CHANNELS.reload),

    // 현재 상태 조회
    getState: invokeChannel(AI_BROWSER_IPC_CHANNELS.getState),

    // AI-facing viewport profile 설정 (fixed/responsive)
    setViewportProfile: invokeChannel(AI_BROWSER_IPC_CHANNELS.setViewportProfile),

    // 현재 런타임 target 목록 조회 (현재는 singleton projection)
    listTargets: invokeChannel(AI_BROWSER_IPC_CHANNELS.listTargets),
    registerTarget: invokeChannel(AI_BROWSER_IPC_CHANNELS.registerTarget),
    unregisterTarget: invokeChannel(AI_BROWSER_IPC_CHANNELS.unregisterTarget),
    selectTarget: invokeChannel(AI_BROWSER_IPC_CHANNELS.selectTarget),
    targetCommand: invokeChannel(AI_BROWSER_IPC_CHANNELS.targetCommand),
    // A retained guest's new-window request (Control+click, target=_blank) for its own session.
    onOpenTarget: subscribeChannel(AI_BROWSER_IPC_CHANNELS.openTarget),

    // Browser dialog response controls (currently beforeunload-oriented)
    dialogAccept: invokeChannel(AI_BROWSER_IPC_CHANNELS.dialogAccept),
    dialogDismiss: invokeChannel(AI_BROWSER_IPC_CHANNELS.dialogDismiss),

    // Click a point and collect a browser download into a controlled local path
    clickAndCollectDownload: invokeChannel(AI_BROWSER_IPC_CHANNELS.clickAndCollectDownload),
  },

  // ✨ Binding AI API (컨텍스트 메뉴 -> 렌더러 이벤트)
  bindingAI: {
    // "Ask AI to Fill" 이벤트 구독
    onFill: subscribeChannel("binding-ai-fill"),

    // "Ask AI about..." 이벤트 구독
    onAsk: subscribeChannel("binding-ai-ask"),

    // Browser link context menu 이벤트 구독
    onOpenLink: subscribeChannel("browser-open-link"),
  },
});

console.log("[KAIT Preload] Loaded successfully");
console.log("[KAIT Preload] Platform:", process.platform);
console.log("[KAIT Preload] Electron version:", process.versions.electron);
