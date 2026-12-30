"use strict";

const crypto = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");
const { app, BrowserWindow, ipcMain } = require("electron");

const smokeMode = process.env.KAIT_CORE_DESKTOP_SMOKE === "1";
const smokeReceiptPath = process.env.KAIT_CORE_DESKTOP_SMOKE_RECEIPT || "";
const smokeScreenshotPath = process.env.KAIT_CORE_DESKTOP_SMOKE_SCREENSHOT || "";
const smokeEvents = {
  console_errors: [],
  preload_errors: [],
  render_process_gone: [],
  window_controls_received: { minimize: 0, maximize: 0, close: 0 },
  window_closed: false,
};
let mainWindow = null;
let smokeTimeout = null;

let smokeArtifactsComplete = false;

function logSmokeStage(stage) {
  if (smokeMode) process.stdout.write(`[kait-core-desktop smoke] ${stage}\n`);
}

function getRendererPath() {
  if (app.isPackaged) {
    return path.join(process.resourcesPath, "renderer", "index.html");
  }
  return path.resolve(__dirname, "../../kait_core/dist/index.html");
}

function isTrustedSender(event) {
  return mainWindow !== null && event.sender === mainWindow.webContents;
}

function registerWindowControls() {
  ipcMain.on("kait-core:minimize", (event) => {
    if (!isTrustedSender(event)) return;
    if (smokeMode) {
      smokeEvents.window_controls_received.minimize += 1;
      return;
    }
    mainWindow.minimize();
  });
  ipcMain.on("kait-core:maximize", (event) => {
    if (!isTrustedSender(event)) return;
    if (smokeMode) {
      smokeEvents.window_controls_received.maximize += 1;
      return;
    }
    if (mainWindow.isMaximized()) mainWindow.unmaximize();
    else mainWindow.maximize();
  });
  ipcMain.on("kait-core:close", (event) => {
    if (!isTrustedSender(event)) return;
    if (smokeMode) smokeEvents.window_controls_received.close += 1;
    mainWindow.close();
  });
}

function wait(milliseconds) {
  return new Promise((resolve) => setTimeout(resolve, milliseconds));
}

async function waitForRendererReady(window) {
  const deadline = Date.now() + 10000;
  while (Date.now() < deadline) {
    const state = await window.webContents.executeJavaScript(
      "document.body?.dataset?.surfaceState || null",
      true,
    );
    if (state === "ready") return;
    if (state === "error") throw new Error("renderer entered error state");
    await wait(50);
  }
  throw new Error("renderer did not reach ready state within 10 seconds");
}


async function waitForWindowControl(control) {
  const deadline = Date.now() + 3000;
  while (Date.now() < deadline) {
    if (smokeEvents.window_controls_received[control] > 0) return;
    await wait(40);
  }
  throw new Error(`preload window control did not reach trusted IPC: ${control}`);
}

async function exerciseWindowControls(window, controls) {
  for (const control of controls) {
    await window.webContents.executeJavaScript(
      `window.kaitCore.windowControls.${control}(); true`,
      true,
    );
    await waitForWindowControl(control);
  }
}

async function waitForWindowClosed(window) {
  const deadline = Date.now() + 3000;
  while (Date.now() < deadline) {
    if (window.isDestroyed()) return;
    await wait(40);
  }
  throw new Error("preload close IPC did not close the BrowserWindow");
}

async function attachSmokeDebugger(window) {
  if (!window.webContents.debugger.isAttached()) {
    window.webContents.debugger.attach("1.3");
  }
  await window.webContents.debugger.sendCommand("Page.enable");
  await window.webContents.debugger.sendCommand("Runtime.enable");
  await window.webContents.debugger.sendCommand("Emulation.setEmulatedMedia", {
    media: "",
    features: [
      { name: "prefers-reduced-motion", value: "reduce" },
      { name: "forced-colors", value: "active" },
    ],
  });
}

async function evaluateThroughCdp(window, expression) {
  const response = await window.webContents.debugger.sendCommand("Runtime.evaluate", {
    expression,
    returnByValue: true,
    awaitPromise: true,
  });
  if (response.exceptionDetails) {
    throw new Error(response.exceptionDetails.text || "CDP Runtime.evaluate failed");
  }
  return response.result?.value;
}

async function observeCatalogState(window, state) {
  await evaluateThroughCdp(
    window,
    `window.kaitClientPreview.setCatalogState(${JSON.stringify(state)}); true`,
  );
  await wait(80);
  return await evaluateThroughCdp(
    window,
    `(() => ({
      catalog_state: document.body.dataset.catalogState || null,
      connectivity: document.body.dataset.connectivity || null,
      aria_busy: document.querySelector("#page-store")?.getAttribute("aria-busy") || null,
      panel_hidden: Boolean(document.querySelector("#catalogStatePanel")?.hidden),
      grid_hidden: Boolean(document.querySelector("#productGrid")?.hidden),
      empty_hidden: Boolean(document.querySelector("#catalogEmpty")?.hidden),
      retry_hidden: Boolean(document.querySelector("#catalogRetryButton")?.hidden),
      offline_banner_hidden: Boolean(document.querySelector("#offlineBanner")?.hidden),
      result_count: document.querySelector("#catalogResultCount")?.textContent?.trim() || null,
      select_value: document.querySelector("#catalogStateSelect")?.value || null
    }))()`,
  );
}

async function materializeSmokeCaptureSurface(window) {
  if (!window.isVisible()) window.showInactive();
  window.webContents.invalidate();
  await wait(250);
}

async function writeSmokeArtifacts(window) {
  logSmokeStage("renderer load observed");
  if (!smokeReceiptPath || !smokeScreenshotPath) {
    throw new Error("smoke receipt and screenshot paths are required");
  }
  logSmokeStage("waiting for renderer ready");
  await waitForRendererReady(window);
  logSmokeStage("renderer ready");
  await attachSmokeDebugger(window);
  logSmokeStage("CDP attached and media emulation active");

  const catalogStates = {};
  for (const state of ["loading", "empty", "offline", "error", "ready"]) {
    catalogStates[state] = await observeCatalogState(window, state);
  }
  logSmokeStage("catalog states observed");
  await exerciseWindowControls(window, ["minimize", "maximize"]);
  logSmokeStage("non-destructive window control IPC observed");

  const renderer = await evaluateThroughCdp(
    window,
    `(() => {
      const shell = document.querySelector("#appShell");
      const controls = window.kaitCore?.windowControls;
      return {
        title: document.title,
        renderer_version: Number(document.body.dataset.rendererVersion || 0),
        ready_state: document.readyState,
        surface_state: document.body.dataset.surfaceState || null,
        catalog_state: document.body.dataset.catalogState || null,
        connectivity: document.body.dataset.connectivity || null,
        host: document.body.dataset.host || null,
        host_mode: document.querySelector("#hostMode")?.textContent?.trim() || null,
        active_page: document.querySelector(".page.active")?.id || null,
        aria_busy: shell?.getAttribute("aria-busy") || null,
        inert: Boolean(shell?.inert),
        offline_banner_hidden: Boolean(document.querySelector("#offlineBanner")?.hidden),
        media: {
          reduced_motion: window.matchMedia("(prefers-reduced-motion: reduce)").matches,
          forced_colors: window.matchMedia("(forced-colors: active)").matches,
        },
        preload: {
          present: Boolean(window.kaitCore),
          host: window.kaitCore?.environment?.host || null,
          platform: window.kaitCore?.environment?.platform || null,
          controls: {
            minimize: typeof controls?.minimize === "function",
            maximize: typeof controls?.maximize === "function",
            close: typeof controls?.close === "function",
          },
        },
      };
    })()`,
  );
  logSmokeStage("renderer snapshot observed; presenting capture surface");
  await materializeSmokeCaptureSurface(window);
  logSmokeStage("visible capture surface materialized");
  const preferences = window.webContents.getLastWebPreferences();
  const rendererUrl = window.webContents.getURL();
  const bounds = window.getBounds();
  const screenshot = await window.webContents.debugger.sendCommand("Page.captureScreenshot", {
    format: "png",
    fromSurface: true,
    captureBeyondViewport: false,
  });
  const png = Buffer.from(screenshot.data, "base64");
  logSmokeStage("screenshot captured");
  if (window.webContents.debugger.isAttached()) window.webContents.debugger.detach();

  await exerciseWindowControls(window, ["close"]);
  await waitForWindowClosed(window);

  smokeEvents.window_closed = true;
  logSmokeStage("close IPC closed BrowserWindow");

  fs.mkdirSync(path.dirname(smokeReceiptPath), { recursive: true });
  fs.mkdirSync(path.dirname(smokeScreenshotPath), { recursive: true });
  fs.writeFileSync(smokeScreenshotPath, png);
  const receipt = {
    schema_version: "1.0.0",
    host: "electron",
    app_version: app.getVersion(),
    electron_version: process.versions.electron,
    chrome_version: process.versions.chrome,
    renderer_url: rendererUrl,
    bounds,
    web_preferences: {
      nodeIntegration: preferences.nodeIntegration === true,
      contextIsolation: preferences.contextIsolation !== false,
      sandbox: preferences.sandbox === true,
    },
    renderer: { ...renderer, catalog_states: catalogStates },
    events: smokeEvents,
    screenshot: {
      path: smokeScreenshotPath,
      bytes: png.length,
      sha256: crypto.createHash("sha256").update(png).digest("hex"),
      capture_owner: "electron.webContents.debugger/Page.captureScreenshot",
    },
  };
  fs.writeFileSync(smokeReceiptPath, `${JSON.stringify(receipt, null, 2)}\n`, "utf8");

  smokeArtifactsComplete = true;
  logSmokeStage("artifacts written");
  process.stdout.write(`KAIT Core Desktop smoke wrote ${smokeReceiptPath}\n`);
}

function failSmoke(error) {
  console.error("KAIT Core Desktop smoke failed", error);
  process.exitCode = 1;
  app.quit();
}

function createWindow() {
  mainWindow = new BrowserWindow({
    width: 1440,
    height: 900,
    minWidth: 760,
    minHeight: 560,
    show: false,
    frame: false,
    backgroundColor: "#eeece7",
    webPreferences: {
      preload: path.join(__dirname, "preload.cjs"),
      nodeIntegration: false,
      contextIsolation: true,
      sandbox: true,
    },
  });

  mainWindow.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
  mainWindow.webContents.on("will-navigate", (event) => event.preventDefault());
  mainWindow.webContents.on("console-message", (_event, level, message, line, sourceId) => {
    if (smokeMode && level >= 2) smokeEvents.console_errors.push({ level, message, line, source_id: sourceId });
  });
  mainWindow.webContents.on("preload-error", (_event, preloadPath, error) => {
    if (smokeMode) smokeEvents.preload_errors.push({ preload_path: preloadPath, message: String(error?.message || error) });
  });
  mainWindow.webContents.on("render-process-gone", (_event, details) => {
    if (smokeMode) smokeEvents.render_process_gone.push(details);
  });
  mainWindow.webContents.on("did-fail-load", (_event, code, description, url, isMainFrame) => {
    if (smokeMode && isMainFrame !== false) failSmoke(new Error(`${code} ${description}: ${url}`));
  });
  if (smokeMode) {
    mainWindow.webContents.once("did-finish-load", () => {
      void writeSmokeArtifacts(mainWindow)
        .then(() => {
          if (smokeTimeout) clearTimeout(smokeTimeout);
          app.quit();
        })
        .catch(failSmoke);
    });
  } else {
    mainWindow.once("ready-to-show", () => mainWindow?.show());
  }
  mainWindow.on("closed", () => {
    mainWindow = null;
  });
  void mainWindow.loadFile(getRendererPath());
}

app.whenReady().then(() => {
  registerWindowControls();
  if (smokeMode) {
    smokeTimeout = setTimeout(() => failSmoke(new Error("desktop smoke timed out")), 20000);
  }
  createWindow();
  app.on("activate", () => {
    if (!smokeMode && BrowserWindow.getAllWindows().length === 0) createWindow();
  });
});

app.on("window-all-closed", () => {
  if (smokeMode && !smokeArtifactsComplete) return;
  if (process.platform !== "darwin" || smokeMode) app.quit();
});
