const TRACE_STATUS_CHANNEL = "kait:performance-trace-status";
const TRACE_PROFILER_STATUS_CHANNEL = "kait:performance-profiler-status";

const TRACE_IPC_CHANNELS = Object.freeze({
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
});

const WINDOW_IPC_CHANNELS = Object.freeze({
  minimize: "window-minimize",
  maximize: "window-maximize",
  close: "window-close",
  isMaximized: "window-is-maximized",
  resize: "window-resize",
  getSize: "window-get-size",
  toggleDevTools: "desktop-toggle-devtools",
  getHostWindowInfo: "desktop-get-host-window-info",
});

const DISPLAY_HOST_IPC_CHANNELS = Object.freeze({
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
});

const CHAT_WINDOW_IPC_CHANNELS = Object.freeze({
  openTab: "chat-open-tab",
  focusWindow: "chat-focus-window",
});

const SYSTEM_DIALOG_IPC_CHANNELS = Object.freeze({
  confirmSync: "system-dialog-confirm-sync",
  alertSync: "system-dialog-alert-sync",
  releaseInputModifiers: "system-dialog-release-input-modifiers",
});

const FILE_OPEN_IPC_CHANNELS = Object.freeze({
  setReady: "file-open-set-ready",
  getPending: "file-open-get-pending",
  acknowledge: "file-open-acknowledge",
  available: "kait:file-open-available",
});

const SHELL_PATH_IPC_CHANNELS = Object.freeze({
  revealPath: "shell-path-reveal",
});

const INSTALLED_APP_IPC_CHANNELS = Object.freeze({
  list: "installed-app-list",
  isInstalled: "installed-app-is-installed",
  install: "installed-app-install",
  uninstall: "installed-app-uninstall",
  open: "installed-app-open",
});

const MOTION_AVATAR_OVERLAY_IPC_CHANNELS = Object.freeze({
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
});

module.exports = {
  CHAT_WINDOW_IPC_CHANNELS,
  DISPLAY_HOST_IPC_CHANNELS,
  MOTION_AVATAR_OVERLAY_IPC_CHANNELS,
  SHELL_PATH_IPC_CHANNELS,
  FILE_OPEN_IPC_CHANNELS,
  INSTALLED_APP_IPC_CHANNELS,
  SYSTEM_DIALOG_IPC_CHANNELS,
  TRACE_IPC_CHANNELS,
  TRACE_PROFILER_STATUS_CHANNEL,
  TRACE_STATUS_CHANNEL,
  WINDOW_IPC_CHANNELS,
};
