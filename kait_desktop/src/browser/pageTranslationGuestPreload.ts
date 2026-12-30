const { contextBridge, ipcRenderer } = require("electron");

const PAGE_TRANSLATION_GUEST_BRIDGE_CHANNEL = "browser-page-translation-guest-bridge";

const bridge = Object.freeze({
  invoke: (request: any) => ipcRenderer.invoke(PAGE_TRANSLATION_GUEST_BRIDGE_CHANNEL, request),
});

try {
  contextBridge.exposeInMainWorld("__KAIT_TWP_HOST__", bridge);
} catch {
  // Ignore contextBridge failures when isolation is disabled.
}

try {
  (globalThis as any).__KAIT_TWP_HOST__ = bridge;
} catch {
  // Ignore if the page is not ready yet.
}
