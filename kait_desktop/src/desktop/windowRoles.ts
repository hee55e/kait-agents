const DESKTOP_WINDOW_ROLES = Object.freeze({
  MAIN: "main",
  MINI: "mini",
  CHAT_FULL: "chatFull",
  MINI_POPUP: "miniPopup",
  MOTION_AVATAR_OVERLAY: "motionAvatarOverlay",
  INSTALLED_APP: "installedApp",
  AUTH_POPUP: "authPopup",
  DEVTOOLS: "devtools",
  POPUP: "popup",
  UNKNOWN: "unknown",
});

const KNOWN_DESKTOP_WINDOW_ROLES = new Set<string>(Object.values(DESKTOP_WINDOW_ROLES));
const HOST_WINDOW_INFO_ARG_PREFIX = "--kait-host-window-info=";

type DesktopWindowRole = typeof DESKTOP_WINDOW_ROLES[keyof typeof DESKTOP_WINDOW_ROLES];

function normalizeDesktopWindowRole(role: any): DesktopWindowRole {
  const normalized = typeof role === "string" ? role.trim() : "";
  if (normalized === "chat") return DESKTOP_WINDOW_ROLES.CHAT_FULL;
  if (KNOWN_DESKTOP_WINDOW_ROLES.has(normalized)) return normalized as DesktopWindowRole;
  return DESKTOP_WINDOW_ROLES.UNKNOWN;
}

function setDesktopWindowRole(win: any, role: any): any {
  if (!win) return win;
  win.__kaitRole = normalizeDesktopWindowRole(role);
  return win;
}

function getDesktopWindowRole(win: any): DesktopWindowRole {
  if (!win || (typeof win.isDestroyed === "function" && win.isDestroyed())) {
    return DESKTOP_WINDOW_ROLES.UNKNOWN;
  }
  return normalizeDesktopWindowRole(win.__kaitRole);
}

function isDesktopWindowRole(win: any, role: any): boolean {
  return getDesktopWindowRole(win) === normalizeDesktopWindowRole(role);
}

function describeHostWindow(win: any) {
  const role = getDesktopWindowRole(win);
  const isDestroyed = Boolean(!win || (typeof win.isDestroyed === "function" && win.isDestroyed()));
  const windowId = !isDestroyed && typeof win?.id === "number" ? win.id : null;
  return {
    role,
    windowId,
    isDestroyed,
    isMain: role === DESKTOP_WINDOW_ROLES.MAIN,
    isMini: role === DESKTOP_WINDOW_ROLES.MINI || role === DESKTOP_WINDOW_ROLES.MINI_POPUP,
    isChatFull: role === DESKTOP_WINDOW_ROLES.CHAT_FULL,
    isMotionAvatarOverlay: role === DESKTOP_WINDOW_ROLES.MOTION_AVATAR_OVERLAY,
    isInstalledApp: role === DESKTOP_WINDOW_ROLES.INSTALLED_APP,
  };
}

function buildHostWindowInfoArg(role: any): string {
  const payload = encodeURIComponent(JSON.stringify({
    role: normalizeDesktopWindowRole(role),
  }));
  return `${HOST_WINDOW_INFO_ARG_PREFIX}${payload}`;
}

function parseHostWindowInfoArg(argv: any = process.argv) {
  const arg = Array.isArray(argv)
    ? argv.find((entry) => typeof entry === "string" && entry.startsWith(HOST_WINDOW_INFO_ARG_PREFIX))
    : null;
  if (!arg) {
    return { role: DESKTOP_WINDOW_ROLES.UNKNOWN };
  }

  try {
    const raw = decodeURIComponent(arg.slice(HOST_WINDOW_INFO_ARG_PREFIX.length));
    const parsed = JSON.parse(raw);
    return {
      role: normalizeDesktopWindowRole(parsed?.role),
    };
  } catch {
    return { role: DESKTOP_WINDOW_ROLES.UNKNOWN };
  }
}

function getAuthPopupOverrideOptions() {
  return {
    width: 520,
    height: 720,
    autoHideMenuBar: true,
  };
}

function resolveDesktopWindowOpenPolicy(input: any = {}) {
  const contentsType = String(input.contentsType || "");
  const url = String(input.url || "");
  const isAuthPopupUrl = typeof input.isAuthPopupUrl === "function" ? input.isAuthPopupUrl : () => false;
  const isMiniModeUrl = typeof input.isMiniModeUrl === "function" ? input.isMiniModeUrl : () => false;

  if (contentsType === "webview") {
    if (isAuthPopupUrl(url)) {
      return {
        action: "allow",
        role: DESKTOP_WINDOW_ROLES.AUTH_POPUP,
        reason: "auth_popup",
      };
    }
    return {
      action: "deny_to_source",
      role: DESKTOP_WINDOW_ROLES.POPUP,
      reason: "webview_regular_popup_rerouted",
    };
  }

  if (contentsType === "window") {
    // Only trusted KAIT app origins may opt into mini-popup chrome/preload.
    // Remote pages with ?mode=mini must remain standard popups.
    if (isMiniModeUrl(url)) {
      return {
        action: "allow",
        role: DESKTOP_WINDOW_ROLES.MINI_POPUP,
        reason: "mini_mode_popup",
      };
    }
    return {
      action: "allow",
      role: DESKTOP_WINDOW_ROLES.POPUP,
      reason: "standard_window_popup",
    };
  }

  return {
    action: "allow",
    role: DESKTOP_WINDOW_ROLES.POPUP,
    reason: "unmanaged_contents_type",
  };
}

module.exports = {
  DESKTOP_WINDOW_ROLES,
  HOST_WINDOW_INFO_ARG_PREFIX,
  buildHostWindowInfoArg,
  describeHostWindow,
  getAuthPopupOverrideOptions,
  getDesktopWindowRole,
  isDesktopWindowRole,
  normalizeDesktopWindowRole,
  parseHostWindowInfoArg,
  resolveDesktopWindowOpenPolicy,
  setDesktopWindowRole,
};
