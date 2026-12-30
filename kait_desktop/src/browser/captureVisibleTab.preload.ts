// Fills the one chrome.* API that electron-chrome-extensions 4.10.0 does not implement:
// chrome.tabs.captureVisibleTab.
//
// The package injects `chrome` into the MAIN world of extension frames and freezes only the
// root object (`Object.freeze(chrome)`), so `chrome.tabs` stays extensible. A second preload
// registered on the same session can therefore add the missing method. Verified on Electron
// 44.4.3: the augmented method returns a real PNG data URL in both callback and promise form.
//
// The capture itself runs in the main process (WebContents.capturePage) because a preload
// cannot read another WebContents' pixels. The IPC channel name is duplicated in
// extensionWebStoreService.ts on purpose: a preload cannot import a sibling module.

const { contextBridge, ipcRenderer } = require("electron");

const CAPTURE_VISIBLE_TAB_CHANNEL = "kait-crx-capture-visible-tab";
const MAIN_WORLD_BRIDGE_KEY = "__kaitCaptureVisibleTab";

function isExtensionContext(): boolean {
  if ((process as any).type === "service-worker") return true;
  const href = String(((globalThis as any).location || {}).href || "");
  return href.startsWith("chrome-extension://");
}

// Serialized across the world boundary by contextBridge.executeInMainWorld, so it must be
// self-contained: nothing from this module's scope survives the crossing.
function installCaptureVisibleTabInMainWorld(): void {
  const bridgeKey = "__kaitCaptureVisibleTab";
  const install = (): void => {
    const bridge = (globalThis as any)[bridgeKey];
    const chromeApi = (globalThis as any).chrome;
    const tabs = chromeApi && chromeApi.tabs;
    if (!bridge || !tabs) {
      // The package's own preload may not have injected chrome yet.
      setTimeout(install, 5);
      return;
    }
    if (typeof tabs.captureVisibleTab === "function") return;
    tabs.captureVisibleTab = function captureVisibleTab(arg1?: any, arg2?: any, arg3?: any): any {
      let windowId: number | null = null;
      let options: any = {};
      let callback: any = null;
      for (const candidate of [arg1, arg2, arg3]) {
        if (typeof candidate === "function") callback = candidate;
        else if (typeof candidate === "number") windowId = candidate;
        else if (candidate && typeof candidate === "object") options = candidate;
      }
      const pending = bridge.capture({ windowId, options });
      if (typeof callback !== "function") return pending;
      // Chrome's callback form reports failures through chrome.runtime.lastError.
      pending.then(
        (dataUrl: string) => callback(dataUrl),
        (error: any) => {
          try {
            chromeApi.runtime.lastError = { message: String((error && error.message) || error) };
          } catch {
            /* lastError is read-only on some paths */
          }
          callback(undefined);
        }
      );
      return undefined;
    };
  };
  install();
}

if (isExtensionContext()) {
  const capture = (request: any) => ipcRenderer.invoke(CAPTURE_VISIBLE_TAB_CHANNEL, request || {});
  if (!(process as any).contextIsolated) {
    // Service workers run without context isolation; the main world is this world.
    (globalThis as any)[MAIN_WORLD_BRIDGE_KEY] = { capture };
    installCaptureVisibleTabInMainWorld();
  } else {
    contextBridge.exposeInMainWorld(MAIN_WORLD_BRIDGE_KEY, { capture });
    contextBridge.executeInMainWorld({ func: installCaptureVisibleTabInMainWorld });
  }
}
