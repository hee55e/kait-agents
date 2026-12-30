function createDesktopTrayService({
  Menu,
  Tray,
  app,
  createMainWindow,
  createMiniWindow,
  dialog,
  ensureWindowLoaded,
  getLoadingUrl,
  getMainUrl,
  getMainWindow,
  getMiniUrl,
  getMiniWindow,
  getTrayIcon,
  isDev,
  isPackaged,
  requestQuit,
  logger = console,
  notifyDesktop = () => {},
  manageLauncherProfile,
  openDevToolsShortcut,
  restartEngine,
  shell,
  startEngineIfNeeded,
  toggleTraceShortcut,
  traceService,
  waitForHttpReady,
  windowControlService,
  openExternalOnDevFailure = false,
  startupTiming = null,
}: any = {}) {
  let tray: Electron.Tray | null = null;
  let openMainInFlight: Promise<Electron.BrowserWindow | null> | null = null;
  let pendingMainFocusIntent = false;
  let openMainRetryTimer: ReturnType<typeof setTimeout> | null = null;
  let openMiniInFlight: Promise<Electron.BrowserWindow | null> | null = null;
  let lastMiniPresentAtMs = 0;
  let restartInFlight: Promise<void> | null = null;

  const MINI_PRESENT_COALESCE_MS = 500;

  function scheduleOpenMainRetry() {
    if (openMainRetryTimer) return;
    openMainRetryTimer = setTimeout(() => {
      openMainRetryTimer = null;
      // Automatic readiness retry must never steal focus from the app the user chose meanwhile.
      void openMainWindow({ stealFocus: false });
    }, 3000);
  }

  function isVisibleWindow(win: any) {
    return Boolean(win && typeof win.isVisible === "function" && win.isVisible());
  }

  function isFocusedWindow(win: any) {
    return Boolean(win && typeof win.isFocused === "function" && win.isFocused());
  }

  function ensureNormalZOrder(win: any) {
    try {
      win?.setAlwaysOnTop?.(false);
    } catch {}
  }

  function presentWindow(win: any, options: { stealFocus?: boolean } = {}) {
    ensureNormalZOrder(win);
    const stealFocus = options.stealFocus !== false;
    if (!isVisibleWindow(win)) {
      if (!stealFocus && typeof win.showInactive === "function") {
        win.showInactive();
      } else {
        win.show();
      }
    }
    if (stealFocus && !isFocusedWindow(win)) {
      win.focus();
    }
  }

  function presentMiniWindow(miniWindow: any, options: { stealFocus?: boolean } = {}) {
    ensureNormalZOrder(miniWindow);
    const stealFocus = options.stealFocus !== false;
    const visible = isVisibleWindow(miniWindow);
    const now = Date.now();

    if (visible && now - lastMiniPresentAtMs < MINI_PRESENT_COALESCE_MS) {
      return;
    }

    lastMiniPresentAtMs = now;

    if (typeof miniWindow.isMinimized === "function" && miniWindow.isMinimized()) {
      if (stealFocus) {
        miniWindow.restore?.();
      } else if (typeof miniWindow.showInactive === "function") {
        miniWindow.showInactive();
      } else {
        miniWindow.restore?.();
      }
    }

    if (!isVisibleWindow(miniWindow)) {
      if (!stealFocus && typeof miniWindow.showInactive === "function") {
        miniWindow.showInactive();
      } else {
        miniWindow.show();
      }
    }

    if (stealFocus && !isFocusedWindow(miniWindow)) {
      miniWindow.focus();
    }
  }

  async function openMainWindow(options: { stealFocus?: boolean } = {}) {
    const stealFocus = options.stealFocus !== false;
    startupTiming?.mark?.("tray:open-main:start", { stealFocus });
    const openMainStartMs = Date.now();
    if (openMainInFlight) {
      startupTiming?.mark?.("tray:open-main:join-inflight", { stealFocus });
      if (stealFocus) {
        pendingMainFocusIntent = true;
      }
      return openMainInFlight;
    }
    pendingMainFocusIntent = stealFocus;
    openMainInFlight = (async () => {
      try {
        startupTiming?.mark?.("tray:open-main:engine-check:start");
        const backendReady = await startEngineIfNeeded();
        startupTiming?.mark?.("tray:open-main:engine-check:end", { durationMs: Date.now() - openMainStartMs, backendReady });
        if (isDev && !backendReady) {
          logger.warn("[KAIT Desktop] Backend not ready yet. Retrying open in 3s...");
          scheduleOpenMainRetry();
          return null;
        }

        if (isDev) {
          const frontendUrl = getMainUrl();
          startupTiming?.mark?.("tray:open-main:frontend-wait:start", { frontendUrl });
          logger.log(`[KAIT Desktop] Waiting for frontend: ${frontendUrl}`);
          try {
            await waitForHttpReady(frontendUrl, 60000);
            startupTiming?.mark?.("tray:open-main:frontend-wait:end", { durationMs: Date.now() - openMainStartMs, frontendUrl });
            logger.log("[KAIT Desktop] Frontend is ready");
          } catch (error) {
            startupTiming?.mark?.("tray:open-main:frontend-wait:error", { durationMs: Date.now() - openMainStartMs, frontendUrl, error: error instanceof Error ? error.message : String(error) });
            logger.warn("[KAIT Desktop] Frontend not ready yet. Retrying open in 3s...", error instanceof Error ? error.message : error);
            scheduleOpenMainRetry();
            return null;
          }
        }

        let mainWindow = getMainWindow();
        if (!mainWindow) {
          startupTiming?.mark?.("tray:open-main:create-window");
          createMainWindow();
          mainWindow = getMainWindow();
        }
        if (!mainWindow) {
          throw new Error("Main window is unavailable");
        }

        const url = getMainUrl();
        if (!isDev) {
          const loadingUrl = getLoadingUrl();
          startupTiming?.mark?.("tray:open-main:load-splash:start", { loadingUrl });
          logger.log(`[KAIT Desktop] Opening loading splash: ${loadingUrl}`);
          await ensureWindowLoaded(mainWindow, loadingUrl, 10);
          startupTiming?.mark?.("tray:open-main:load-splash:end", { durationMs: Date.now() - openMainStartMs, loadingUrl });
        }

        startupTiming?.mark?.("tray:open-main:load-main:start", { url });
        logger.log(`[KAIT Desktop] Opening main window: ${url}`);
        await ensureWindowLoaded(mainWindow, url);
        startupTiming?.mark?.("tray:open-main:load-main:end", { durationMs: Date.now() - openMainStartMs, url });
        const shouldStealFocus = pendingMainFocusIntent;
        pendingMainFocusIntent = false;
        presentWindow(mainWindow, { stealFocus: shouldStealFocus });
        startupTiming?.mark?.("tray:open-main:presented", { durationMs: Date.now() - openMainStartMs, stealFocus: shouldStealFocus });
        return mainWindow;
      } catch (error) {
        startupTiming?.mark?.("tray:open-main:error", { durationMs: Date.now() - openMainStartMs, error: error instanceof Error ? error.message : String(error) });
        logger.error("[KAIT Desktop] Error opening main:", error);
        if (isPackaged()) {
          dialog.showErrorBox("KAIT", `Failed to open Studio.\n\n${String(error instanceof Error ? error.message : error)}`);
        } else {
          notifyDesktop("KAIT Desktop", `Failed to open Electron Studio: ${String(error instanceof Error ? error.message : error)}`);
          if (openExternalOnDevFailure) {
            shell.openExternal(getMainUrl());
          }
        }
        return null;
      } finally {
        openMainInFlight = null;
        pendingMainFocusIntent = false;
      }
    })();

    return openMainInFlight;
  }

  async function openMiniWindow() {
    if (openMiniInFlight) return openMiniInFlight;
    openMiniInFlight = (async () => {
      try {
        const backendReady = await startEngineIfNeeded();
        if (isDev && !backendReady) {
          logger.warn("[KAIT Desktop] Backend not ready yet. Mini open skipped.");
          return null;
        }

        let miniWindow = getMiniWindow();
        if (!miniWindow) {
          createMiniWindow();
          miniWindow = getMiniWindow();
        }
        if (!miniWindow) {
          throw new Error("Mini window is unavailable");
        }

        if (isVisibleWindow(miniWindow)) {
          presentMiniWindow(miniWindow, { stealFocus: true });
          return miniWindow;
        }

        await ensureWindowLoaded(miniWindow, getMiniUrl());
        presentMiniWindow(miniWindow, { stealFocus: true });
        return miniWindow;
      } catch (error) {
        logger.error("[KAIT Desktop] Error opening mini:", error);
        if (isPackaged()) {
          dialog.showErrorBox("KAIT", `Failed to open Mini Chat.\n\n${String(error instanceof Error ? error.message : error)}`);
        } else {
          notifyDesktop("KAIT Desktop", `Failed to open Electron Mini Chat: ${String(error instanceof Error ? error.message : error)}`);
          if (openExternalOnDevFailure) {
            shell.openExternal(getMiniUrl());
          }
        }
        return null;
      } finally {
        openMiniInFlight = null;
      }
    })();

    return openMiniInFlight;
  }

  async function toggleMiniWindow() {
    return openMiniWindow();
  }

  function restartFromTray(): Promise<void> {
    if (restartInFlight) return restartInFlight;
    restartInFlight = (async () => {
      try {
        const ready = await restartEngine();
        if (ready !== true) throw new Error("Engine restart was not verified");
        await openMainWindow();
      } catch (error) {
        logger.error("[KAIT Desktop] Engine restart aborted:", error);
        notifyDesktop("KAIT Desktop", "Engine restart aborted: shutdown/startup could not be verified.");
      }
    })().finally(() => { restartInFlight = null; });
    return restartInFlight;
  }

  function createTray() {
    const icon = getTrayIcon();
    const newTray = new Tray(icon);
    tray = newTray;
    newTray.setToolTip(`KAIT${isDev ? " (Dev)" : ""}`);

    const menuItems: any[] = [
      { label: "Open Mini Chat", click: () => void openMiniWindow() },
      { label: "Open Studio", click: () => void openMainWindow() },
    ];
    if (manageLauncherProfile) {
      menuItems.push({
        label: "Launcher profile…",
        click: async () => {
          try { await manageLauncherProfile(); }
          catch (error) { logger.error("[KAIT Desktop] Launcher profile dialog failed:", error); }
        },
      });
    }
    menuItems.push({ type: "separator" });

    if (isDev) {
      menuItems.push({ label: "🔧 Dev Mode", enabled: false });
      menuItems.push({
        label: "Reload",
        click: () => {
          getMainWindow()?.webContents.reload();
          getMiniWindow()?.webContents.reload();
        },
      });
      menuItems.push({ type: "separator" });
    }

    menuItems.push(
      {
        label: `Toggle DevTools (${openDevToolsShortcut})`,
        click: () => {
          const ok = windowControlService.toggleDevTools();
          if (!ok) {
            notifyDesktop("KAIT DevTools", "No active window found");
          }
        },
      },
      { type: "separator" },
      {
        label: `Toggle Interaction Trace (${toggleTraceShortcut})`,
        click: async () => {
          try {
            const result = await traceService.toggle("tray");
            const status = result?.active ? "started" : "stopped";
            logger.log(`[KAIT Desktop] Tray trace toggle: ${status}`);
          } catch (error) {
            logger.error("[KAIT Desktop] Tray trace toggle failed:", error);
          }
        },
      },
      {
        label: "Open Trace Folder",
        click: async () => {
          try {
            await traceService.openTraceDir();
          } catch (error) {
            logger.error("[KAIT Desktop] Failed to open trace folder:", error);
          }
        },
      },
      { type: "separator" },
      {
        label: "Start with Windows",
        type: "checkbox",
        checked: app.getLoginItemSettings().openAtLogin,
        click: (item: any) => {
          app.setLoginItemSettings({ openAtLogin: !!item.checked });
        },
      },
      {
        label: "Restart Engine",
        click: () => restartFromTray(),
      },
      { label: "Quit", click: () => requestQuit() }
    );

    const menu = Menu.buildFromTemplate(menuItems);
    newTray.setContextMenu(menu);
    // Do not bind heavy window presentation to tray icon activation itself.
    // On Windows the notification-area flyout/context-menu path can emit click
    // or double-click noise around menu actions; explicit menu items are the only
    // window-presentation owners, so Studio and Mini can coexist without a hidden
    // auto-open fighting the selected menu action.

    if (isDev) {
      logger.log("[KAIT Desktop] Dev mode detected, opening main window automatically...");
      setTimeout(() => {
        void openMainWindow({ stealFocus: false });
      }, 500);
    }

    return newTray;
  }

  return {
    createTray,
    openMainWindow,
    openMiniWindow,
    toggleMiniWindow,
  };
}

module.exports = {
  createDesktopTrayService,
};
