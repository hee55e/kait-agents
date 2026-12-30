const { SYSTEM_DIALOG_IPC_CHANNELS } = require("./ipcChannels");

function createDesktopSystemDialogService({
  BrowserWindow,
  dialog,
  getMainWindow,
  logger = console,
}: any = {}) {
  function logWarn(message: any, error?: any) {
    if (logger && typeof logger.warn === "function") {
      logger.warn(message, error);
      return;
    }
    if (logger && typeof logger.log === "function") {
      logger.log(message, error);
    }
  }

  function resolveOwner(sender: any) {
    try {
      return BrowserWindow.fromWebContents(sender) || getMainWindow() || undefined;
    } catch (error) {
      logWarn("[KAIT Desktop] Failed to resolve dialog owner window; falling back to main window.", error);
      return getMainWindow() || undefined;
    }
  }

  function trySetReturnValue(event: any, payload: any) {
    if (!event) return false;
    try {
      event.returnValue = payload;
      return true;
    } catch (error) {
      logWarn("[KAIT Desktop] Sync dialog response dropped because the renderer frame was already disposed.", error);
      return false;
    }
  }

  function showMessageBoxSyncWithOptionalOwner(owner: any, options: any) {
    // Electron has two overloads:
    //   showMessageBoxSync(options)
    //   showMessageBoxSync(browserWindow, options)
    // Passing `undefined` as the first argument selects the BrowserWindow overload
    // and can surface as a native "Error processing argument at index 0" dialog.
    if (owner && !owner.isDestroyed?.()) {
      return dialog.showMessageBoxSync(owner, options);
    }
    return dialog.showMessageBoxSync(options);
  }

  function collectReleaseTargets(sender: any) {
    const targets: any[] = [];
    if (sender && !sender.isDestroyed?.() && typeof sender.sendInputEvent === "function") targets.push(sender);
    const owner = resolveOwner(sender);
    const ownerContents = owner && !owner.isDestroyed?.() ? owner.webContents : null;
    if (ownerContents && !ownerContents.isDestroyed?.() && ownerContents !== sender && typeof ownerContents.sendInputEvent === "function") {
      targets.push(ownerContents);
    }
    const mainWindow = getMainWindow?.();
    const mainContents = mainWindow && !mainWindow.isDestroyed?.() ? mainWindow.webContents : null;
    if (mainContents && !mainContents.isDestroyed?.() && !targets.includes(mainContents) && typeof mainContents.sendInputEvent === "function") {
      targets.push(mainContents);
    }
    return targets;
  }

  function releaseRendererInputModifiers(sender: any, detail: any = {}) {
    const modifierKeys = ["Meta", "Super", "Control", "Alt", "Shift"];
    let released = 0;
    for (const target of collectReleaseTargets(sender)) {
      try {
        target.focus?.();
      } catch { }
      for (const keyCode of modifierKeys) {
        try {
          target.sendInputEvent({ type: "keyUp", keyCode, modifiers: [] });
          released += 1;
        } catch (error) {
          logWarn(`[KAIT Desktop] Failed to release modifier key ${keyCode}`, error);
        }
      }
    }
    return {
      success: true,
      released,
      source: typeof detail?.source === "string" ? detail.source : undefined,
      phase: typeof detail?.phase === "string" ? detail.phase : undefined,
    };
  }

  function handleReleaseInputModifiers(event: any, detail: any = {}) {
    try {
      return releaseRendererInputModifiers(event?.sender, detail);
    } catch (error) {
      return {
        success: false,
        released: 0,
        error: error instanceof Error ? error.message : String(error),
      };
    }
  }

  function handleConfirmSync(event: any, options: any = {}) {
    try {
      const owner = resolveOwner(event.sender);
      const title = typeof options.title === "string" && options.title.trim() ? options.title.trim() : "KAIT";
      const message = typeof options.message === "string" ? options.message : "";
      const detail = typeof options.detail === "string" ? options.detail : "";
      const confirmText =
        typeof options.confirmText === "string" && options.confirmText.trim() ? options.confirmText.trim() : "Confirm";
      const cancelText =
        typeof options.cancelText === "string" && options.cancelText.trim() ? options.cancelText.trim() : "Cancel";

      const response = showMessageBoxSyncWithOptionalOwner(owner, {
        type: "question",
        title,
        message,
        detail,
        buttons: [confirmText, cancelText],
        defaultId: 0,
        cancelId: 1,
        noLink: options.noLink !== false,
      });

      releaseRendererInputModifiers(event.sender, { source: "system-dialog-confirm-sync", phase: "after-close" });
      trySetReturnValue(event, { success: true, confirmed: response === 0, response });
    } catch (error) {
      trySetReturnValue(event, {
        success: false,
        confirmed: false,
        response: 1,
        error: error instanceof Error ? error.message : String(error),
      });
    }
  }

  function handleAlertSync(event: any, options: any = {}) {
    try {
      const owner = resolveOwner(event.sender);
      const title = typeof options.title === "string" && options.title.trim() ? options.title.trim() : "KAIT";
      const message = typeof options.message === "string" ? options.message : "";
      const detail = typeof options.detail === "string" ? options.detail : "";
      const buttonText =
        typeof options.buttonText === "string" && options.buttonText.trim() ? options.buttonText.trim() : "OK";

      const response = showMessageBoxSyncWithOptionalOwner(owner, {
        type: "info",
        title,
        message,
        detail,
        buttons: [buttonText],
        defaultId: 0,
        cancelId: 0,
        noLink: options.noLink !== false,
      });

      releaseRendererInputModifiers(event.sender, { source: "system-dialog-alert-sync", phase: "after-close" });
      trySetReturnValue(event, { success: true, acknowledged: true, response });
    } catch (error) {
      trySetReturnValue(event, {
        success: false,
        acknowledged: false,
        response: 0,
        error: error instanceof Error ? error.message : String(error),
      });
    }
  }

  function registerIpcHandlers(ipcMain: any, channels = SYSTEM_DIALOG_IPC_CHANNELS) {
    ipcMain.on(channels.confirmSync, handleConfirmSync);
    ipcMain.on(channels.alertSync, handleAlertSync);
    ipcMain.handle(channels.releaseInputModifiers, handleReleaseInputModifiers);
  }

  return {
    registerIpcHandlers,
  };
}

module.exports = {
  createDesktopSystemDialogService,
};
