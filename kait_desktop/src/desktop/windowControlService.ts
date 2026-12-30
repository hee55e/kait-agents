const { CHAT_WINDOW_IPC_CHANNELS, WINDOW_IPC_CHANNELS } = require("./ipcChannels");
const {
  DESKTOP_WINDOW_ROLES,
  getDesktopWindowRole,
  normalizeDesktopWindowRole,
} = require("./windowRoles");

function createDesktopWindowControlService({
  BrowserWindow,
  createChatWindow,
  ensureWindowLoaded,
  getChatWindows = () => [],
  getMainUrl,
  getMainWindow,
  getMiniWindow,
  logger = console,
  maxChatWindows = 3,
  notifyDesktop = () => {},
}: any = {}) {
  function getActiveWindows() {
    return [getMainWindow(), getMiniWindow(), ...getChatWindows()].filter((win) => win && !win.isDestroyed());
  }

  function getReusableChatWindow() {
    const windows = getChatWindows().filter((win: any) => win && !win.isDestroyed());
    return windows.find((win: any) => isVisibleWindow(win)) || windows[0] || null;
  }

  function shouldReuseChatWindow() {
    const limit = Number(maxChatWindows);
    if (!Number.isFinite(limit) || limit <= 0) return false;
    return getChatWindows().filter((win: any) => win && !win.isDestroyed()).length >= limit;
  }

  function isVisibleWindow(win: any) {
    return Boolean(win && typeof win.isVisible === "function" && win.isVisible());
  }

  function getWindowFromSender(sender: any) {
    if (!sender || typeof BrowserWindow.fromWebContents !== "function") return null;
    const win = BrowserWindow.fromWebContents(sender);
    return win && !win.isDestroyed() ? win : null;
  }

  function getDevToolsTargetWindow(options: any = {}) {
    const hasRequestedWindowId = options?.windowId !== undefined && options?.windowId !== null;
    const requestedWindowId = Number(options?.windowId);
    if (hasRequestedWindowId && Number.isFinite(requestedWindowId) && typeof BrowserWindow.fromId === "function") {
      const win = BrowserWindow.fromId(requestedWindowId);
      if (win && !win.isDestroyed()) return win;
      return null;
    }

    const windows = getActiveWindows();
    const hasRequestedRole = options?.role !== undefined && options?.role !== null;
    if (hasRequestedRole) {
      const requestedRole = normalizeDesktopWindowRole(options?.role || DESKTOP_WINDOW_ROLES.MAIN);
      const exactRoleTarget = windows.find((win: any) => getDesktopWindowRole(win) === requestedRole);
      if (exactRoleTarget) return exactRoleTarget;
      return null;
    }

    const senderWindow = getWindowFromSender(options?.sender);
    if (senderWindow) return senderWindow;

    const requestedRole = DESKTOP_WINDOW_ROLES.MAIN;
    const exactRoleTarget = windows.find((win: any) => getDesktopWindowRole(win) === requestedRole);
    if (exactRoleTarget) return exactRoleTarget;

    const rolePriority = [
      DESKTOP_WINDOW_ROLES.MAIN,
      DESKTOP_WINDOW_ROLES.CHAT_FULL,
      DESKTOP_WINDOW_ROLES.MINI,
      DESKTOP_WINDOW_ROLES.MINI_POPUP,
    ];
    for (const role of rolePriority) {
      const roleWindow = windows.find((win: any) => getDesktopWindowRole(win) === role);
      if (roleWindow) return roleWindow;
    }

    return null;
  }

  function toggleDevToolsForWindow(win: any) {
    if (!win || win.isDestroyed()) return false;
    const wc = win.webContents;
    if (!wc) return false;
    if (wc.isDevToolsOpened()) {
      wc.closeDevTools();
    } else {
      wc.openDevTools({ mode: "detach", activate: true });
    }
    return true;
  }

  function toggleDevTools(options: any = {}) {
    const targetWindow = getDevToolsTargetWindow(options);
    if (!targetWindow) return false;

    const toggled = toggleDevToolsForWindow(targetWindow);
    if (toggled) {
      notifyDesktop(
        "KAIT DevTools",
        `${getDesktopWindowRole(targetWindow)} window DevTools toggled`
      );
    }
    return toggled;
  }

  async function openChatTab(payload: any = {}) {
    const requestedUrl =
      typeof payload?.url === "string" && payload.url.trim() ? payload.url.trim() : getMainUrl();

    let chatWin: any = null;
    let reusedExisting = false;
    try {
      if (shouldReuseChatWindow()) {
        chatWin = getReusableChatWindow();
        reusedExisting = true;
      }
      if (!chatWin) {
        chatWin = createChatWindow();
      }
      await ensureWindowLoaded(chatWin, requestedUrl);
      chatWin.show();
      chatWin.focus();
      return { success: true, windowId: chatWin.id, reusedExisting };
    } catch (error) {
      if (!reusedExisting && chatWin !== null && !chatWin.isDestroyed()) {
        try {
          chatWin.destroy();
        } catch {}
      }
      logger.error("[KAIT Desktop] chat-open-tab failed:", error);
      return { success: false, error: error instanceof Error ? error.message : String(error) };
    }
  }

  async function focusChatWindow(windowId: any) {
    const targetId = Number(windowId);
    if (!Number.isFinite(targetId)) {
      return { success: false, error: "Invalid window id" };
    }

    const win = BrowserWindow.fromId(targetId);
    if (!win || win.isDestroyed()) {
      return { success: false, error: "Window not found" };
    }

    if (win.isMinimized()) {
      win.restore();
    }
    win.show();
    win.focus();
    return { success: true };
  }

  function registerIpcHandlers(ipcMain: any, channels = WINDOW_IPC_CHANNELS, chatChannels = CHAT_WINDOW_IPC_CHANNELS) {
    ipcMain.handle(channels.toggleDevTools, async (event: any, payload: any = {}) => {
      try {
        const ok = toggleDevTools({ ...payload, sender: event.sender });
        return { success: ok };
      } catch (error) {
        logger.error("[KAIT Desktop] desktop-toggle-devtools failed:", error);
        return { success: false, error: error instanceof Error ? error.message : String(error) };
      }
    });

    ipcMain.on(channels.minimize, (event: any) => {
      const win = BrowserWindow.fromWebContents(event.sender);
      if (win) win.minimize();
    });

    ipcMain.on(channels.maximize, (event: any) => {
      const win = BrowserWindow.fromWebContents(event.sender);
      if (!win) return;
      if (win.isMaximized()) {
        win.unmaximize();
      } else {
        win.maximize();
      }
    });

    ipcMain.on(channels.close, (event: any) => {
      const win = BrowserWindow.fromWebContents(event.sender);
      if (!win) return;
      if (win === getMainWindow() || win === getMiniWindow()) {
        win.hide();
        return;
      }
      win.close();
    });

    ipcMain.handle(channels.isMaximized, (event: any) => {
      const win = BrowserWindow.fromWebContents(event.sender);
      return win ? win.isMaximized() : false;
    });

    ipcMain.on(channels.resize, (event: any, width: any, height: any) => {
      logger.log(`[KAIT Desktop] Resize request: ${width}x${height}`);
      const win = BrowserWindow.fromWebContents(event.sender);
      if (!win) {
        logger.log("[KAIT Desktop] No window found for resize");
        return;
      }
      const [x, y] = win.getPosition();
      logger.log(`[KAIT Desktop] Resizing window at (${x}, ${y}) to ${width}x${height}`);
      win.setBounds({ x, y, width, height }, true);
    });

    ipcMain.handle(channels.getSize, (event: any) => {
      const win = BrowserWindow.fromWebContents(event.sender);
      if (!win) return null;
      const [width, height] = win.getSize();
      return { width, height };
    });

    ipcMain.handle(chatChannels.openTab, async (_event: any, payload = {}) => openChatTab(payload));
    ipcMain.handle(chatChannels.focusWindow, async (_event: any, windowId: any) => focusChatWindow(windowId));
  }

  return {
    getActiveWindows,
    getDevToolsTargetWindow,
    openChatTab,
    registerIpcHandlers,
    toggleDevTools,
  };
}

module.exports = {
  createDesktopWindowControlService,
};
