import { spawn } from "node:child_process";
import { createHash } from "node:crypto";
import { access, mkdir, readFile, rm, stat } from "node:fs/promises";
import { constants } from "node:fs";
import { createRequire } from "node:module";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const desktopRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const projectRoot = resolve(desktopRoot, "..");
const defaultOutputRoot = resolve(
  projectRoot,
  ".kait-runtime/checkpoints/kait-client-checkpoint3-20260724",
);
const receiptPath = resolve(
  process.env.KAIT_CORE_DESKTOP_SMOKE_RECEIPT ||
    resolve(defaultOutputRoot, "electron-smoke.json"),
);
const screenshotPath = resolve(
  process.env.KAIT_CORE_DESKTOP_SMOKE_SCREENSHOT ||
    resolve(defaultOutputRoot, "electron-smoke.png"),
);
const require = createRequire(import.meta.url);

function fail(message) {
  throw new Error(`[kait-core-desktop smoke] ${message}`);
}

async function assertReadable(path, label) {
  try {
    await access(path, constants.R_OK);
  } catch {
    fail(`${label} is missing or unreadable: ${path}`);
  }
}

function resolveElectronExecutable() {
  try {
    const executable = require("electron");
    if (typeof executable !== "string" || executable.length === 0) {
      fail("the electron package did not resolve to an executable path");
    }
    return executable;
  } catch (error) {
    fail(
      `electron dependency is unavailable; run npm ci in ${desktopRoot} before smoke (${error.message})`,
    );
  }
}

async function runElectron(executable) {
  const timeoutMilliseconds = 30000;
  await mkdir(dirname(receiptPath), { recursive: true });
  await mkdir(dirname(screenshotPath), { recursive: true });
  await Promise.all([
    rm(receiptPath, { force: true }),
    rm(screenshotPath, { force: true }),
  ]);

  return await new Promise((resolveRun, rejectRun) => {
    const child = spawn(executable, [desktopRoot], {
      cwd: desktopRoot,
      env: {
        ...process.env,
        KAIT_CORE_DESKTOP_SMOKE: "1",
        KAIT_CORE_DESKTOP_SMOKE_RECEIPT: receiptPath,
        KAIT_CORE_DESKTOP_SMOKE_SCREENSHOT: screenshotPath,
      },
      stdio: ["ignore", "pipe", "pipe"],
      windowsHide: true,
    });
    let stdout = "";
    let stderr = "";
    let timedOut = false;
    const timeout = setTimeout(() => {
      timedOut = true;
      child.kill();
    }, timeoutMilliseconds);

    child.stdout.setEncoding("utf8");
    child.stderr.setEncoding("utf8");
    child.stdout.on("data", (chunk) => {
      stdout += chunk;
      process.stdout.write(chunk);
    });
    child.stderr.on("data", (chunk) => {
      stderr += chunk;
      process.stderr.write(chunk);
    });
    child.once("error", (error) => {
      clearTimeout(timeout);
      rejectRun(
        new Error(`Electron could not start: ${error.message}`),
      );
    });
    child.once("close", (code, signal) => {
      clearTimeout(timeout);
      if (timedOut) {
        rejectRun(new Error(`Electron exceeded ${timeoutMilliseconds}ms smoke timeout`));
        return;
      }
      if (code !== 0) {
        rejectRun(
          new Error(
            `Electron exited with code ${code} signal ${signal || "none"}\n${stdout}${stderr}`,
          ),
        );
        return;
      }
      resolveRun();
    });
  });
}

function assertEqual(actual, expected, label) {
  if (actual !== expected) {
    fail(`${label} expected ${JSON.stringify(expected)}, received ${JSON.stringify(actual)}`);
  }
}

function assertEmptyArray(value, label) {
  if (!Array.isArray(value) || value.length !== 0) {
    fail(`${label} must be an empty array: ${JSON.stringify(value)}`);
  }
}


function assertCatalogState(receipt, state, expected) {
  const observed = receipt.renderer?.catalog_states?.[state];
  if (!observed) fail(`catalog state receipt is missing: ${state}`);
  assertEqual(observed.catalog_state, state, `${state} catalog_state`);
  assertEqual(observed.select_value, state, `${state} select_value`);
  for (const [field, value] of Object.entries(expected)) {
    assertEqual(observed[field], value, `${state} ${field}`);
  }
}

async function validateArtifacts() {
  await assertReadable(receiptPath, "smoke receipt");
  await assertReadable(screenshotPath, "smoke screenshot");

  const receipt = JSON.parse(await readFile(receiptPath, "utf8"));
  assertEqual(receipt.schema_version, "1.0.0", "receipt schema_version");
  assertEqual(receipt.host, "electron", "receipt host");
  if (typeof receipt.electron_version !== "string" || receipt.electron_version.length === 0) {
    fail("receipt electron_version is missing");
  }
  if (typeof receipt.chrome_version !== "string" || receipt.chrome_version.length === 0) {
    fail("receipt chrome_version is missing");
  }
  if (typeof receipt.renderer_url !== "string" || !receipt.renderer_url.startsWith("file://")) {
    fail(`renderer_url must be a file URL: ${JSON.stringify(receipt.renderer_url)}`);
  }

  assertEqual(receipt.web_preferences?.nodeIntegration, false, "nodeIntegration");
  assertEqual(receipt.web_preferences?.contextIsolation, true, "contextIsolation");
  assertEqual(receipt.web_preferences?.sandbox, true, "sandbox");
  assertEqual(receipt.renderer?.renderer_version, 3, "renderer version");
  assertEqual(receipt.renderer?.ready_state, "complete", "renderer ready_state");
  assertEqual(receipt.renderer?.surface_state, "ready", "renderer surface_state");
  assertEqual(receipt.renderer?.catalog_state, "ready", "renderer catalog_state");
  assertEqual(receipt.renderer?.connectivity, "online", "renderer connectivity");
  assertEqual(receipt.renderer?.host, "electron", "renderer host");
  assertEqual(receipt.renderer?.aria_busy, "false", "renderer aria_busy");
  assertEqual(receipt.renderer?.inert, false, "renderer inert");

  assertEqual(receipt.renderer?.media?.reduced_motion, true, "reduced-motion media projection");
  assertEqual(receipt.renderer?.media?.forced_colors, true, "forced-colors media projection");

  const expectedCatalogStates = {
    loading: {
      aria_busy: "true",
      panel_hidden: false,
      grid_hidden: true,
      empty_hidden: true,
      retry_hidden: true,
      offline_banner_hidden: true,
      result_count: "Catalog loading",
    },
    empty: {
      aria_busy: "false",
      panel_hidden: true,
      grid_hidden: true,
      empty_hidden: false,
      retry_hidden: true,
      offline_banner_hidden: true,
      result_count: "0개 demo 항목",
    },
    offline: {
      connectivity: "offline",
      aria_busy: "false",
      panel_hidden: false,
      grid_hidden: false,
      empty_hidden: true,
      retry_hidden: true,
      offline_banner_hidden: false,
      result_count: "3개 local demo 항목 · offline",
    },
    error: {
      aria_busy: "false",
      panel_hidden: false,
      grid_hidden: true,
      empty_hidden: true,
      retry_hidden: false,
      offline_banner_hidden: true,
      result_count: "Catalog unavailable",
    },
    ready: {
      connectivity: "online",
      aria_busy: "false",
      panel_hidden: true,
      grid_hidden: false,
      empty_hidden: true,
      retry_hidden: true,
      offline_banner_hidden: true,
      result_count: "3개 demo 항목",
    },
  };
  for (const [state, expected] of Object.entries(expectedCatalogStates)) {
    assertCatalogState(receipt, state, expected);
  }
  assertEqual(receipt.renderer?.offline_banner_hidden, true, "ready offline banner");
  assertEqual(receipt.renderer?.preload?.present, true, "preload presence");
  assertEqual(receipt.renderer?.preload?.host, "electron", "preload host");
  if (
    typeof receipt.renderer?.preload?.platform !== "string" ||
    receipt.renderer.preload.platform.length === 0
  ) {
    fail("preload platform is missing");
  }
  for (const control of ["minimize", "maximize", "close"]) {
    assertEqual(receipt.renderer?.preload?.controls?.[control], true, `${control} control`);
  }
  assertEmptyArray(receipt.events?.console_errors, "console errors");
  assertEmptyArray(receipt.events?.preload_errors, "preload errors");
  assertEmptyArray(receipt.events?.render_process_gone, "render process failures");

  for (const control of ["minimize", "maximize", "close"]) {
    assertEqual(receipt.events?.window_controls_received?.[control], 1, `${control} IPC receipt`);
  }

  assertEqual(receipt.events?.window_closed, true, "close IPC BrowserWindow destruction");

  const screenshot = await readFile(screenshotPath);
  const screenshotStats = await stat(screenshotPath);
  const screenshotSha256 = createHash("sha256").update(screenshot).digest("hex");
  if (screenshotStats.size <= 0) fail("smoke screenshot is empty");
  assertEqual(receipt.screenshot?.path, screenshotPath, "screenshot path");
  assertEqual(receipt.screenshot?.bytes, screenshotStats.size, "screenshot bytes");
  assertEqual(receipt.screenshot?.sha256, screenshotSha256, "screenshot sha256");

  assertEqual(
    receipt.screenshot?.capture_owner,
    "electron.webContents.debugger/Page.captureScreenshot",
    "screenshot capture owner",
  );


  console.log(
    `[kait-core-desktop smoke] PASS renderer=${receipt.renderer.surface_state} ` +
      `electron=${receipt.electron_version} receipt=${receiptPath}`,
  );
}

const electronExecutable = resolveElectronExecutable();
await assertReadable(electronExecutable, "Electron executable");
await runElectron(electronExecutable);
await validateArtifacts();
