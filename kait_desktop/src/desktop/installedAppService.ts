import * as fs from "node:fs";
import * as path from "node:path";

// A ui_app becomes a first-class OS application here. The engine registry stays the
// content/version SSOT; this module owns only the OS-side fact "this app is installed
// for this machine" plus the shortcuts that make it launchable outside Studio.
export const INSTALLED_APP_ARG_PREFIX = "--kait-installed-app=";
export const INSTALLED_APPS_STORE_FILENAME = "installed-apps.json";
export const INSTALLED_APPS_STORE_VERSION = 1;
export const MAX_INSTALLED_APPS = 200;
const MAX_APP_ID_LENGTH = 80;
const MAX_TITLE_LENGTH = 200;
const MAX_STORE_BYTES = 1024 * 1024;
// app_id is an engine-owned key, never a path fragment or shell word.
const APP_ID_PATTERN = /^[A-Za-z0-9][A-Za-z0-9._:-]*$/;

export interface InstalledAppRecord {
  appId: string;
  title: string;
  installedAt: string;
  desktopShortcutPath: string | null;
  startMenuShortcutPath: string | null;
}

interface InstalledAppStore {
  version: number;
  apps: Record<string, InstalledAppRecord>;
}

function emptyStore(): InstalledAppStore {
  return { version: INSTALLED_APPS_STORE_VERSION, apps: {} };
}

export function normalizeInstalledAppId(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  if (!trimmed || trimmed.length > MAX_APP_ID_LENGTH) return null;
  if (!APP_ID_PATTERN.test(trimmed)) return null;
  return trimmed;
}

export function normalizeInstalledAppTitle(value: unknown, fallback: string): string {
  if (typeof value !== "string") return fallback;
  const trimmed = value.trim().replace(/\s+/g, " ");
  if (!trimmed) return fallback;
  return trimmed.slice(0, MAX_TITLE_LENGTH);
}

/** Cold-start launch: the shortcut passes the app identity as one explicit switch. */
export function parseInstalledAppArgv(argv: unknown): string | null {
  if (!Array.isArray(argv)) return null;
  for (const entry of argv) {
    if (typeof entry !== "string" || !entry.startsWith(INSTALLED_APP_ARG_PREFIX)) continue;
    return normalizeInstalledAppId(entry.slice(INSTALLED_APP_ARG_PREFIX.length));
  }
  return null;
}

/**
 * Second launch while the tray app is already running. The structured payload is
 * authoritative; argv is only a fallback for foreign/older generations.
 */
export function secondInstanceInstalledApp(additionalData: unknown, argv: unknown): string | null {
  const data = additionalData as { installedApp?: { version?: unknown; appId?: unknown } } | null;
  if (data?.installedApp?.version === 1) {
    const fromPayload = normalizeInstalledAppId(data.installedApp.appId);
    if (fromPayload) return fromPayload;
  }
  return parseInstalledAppArgv(argv);
}

function quoteShortcutArg(value: string): string {
  return /[\s"]/.test(value) ? `"${value.replace(/"/g, '\\"')}"` : value;
}

/**
 * In development the executable is electron.exe and the app directory is a separate
 * argument; only packaged builds can point straight at KAIT.exe. Getting this wrong
 * produces a shortcut that opens nothing, so it is derived, never hard-coded.
 */
export function buildInstalledAppLaunchArgs(
  appId: string,
  defaultApp: boolean,
  appPath: string | undefined,
): string {
  const parts: string[] = [];
  if (defaultApp && appPath) parts.push(quoteShortcutArg(appPath));
  parts.push(`${INSTALLED_APP_ARG_PREFIX}${appId}`);
  return parts.join(" ");
}

function sanitizeRecord(value: unknown): InstalledAppRecord | null {
  if (!value || typeof value !== "object") return null;
  const raw = value as Record<string, unknown>;
  const appId = normalizeInstalledAppId(raw["appId"]);
  if (!appId) return null;
  const title = normalizeInstalledAppTitle(raw["title"], appId);
  const installedAt = typeof raw["installedAt"] === "string" ? raw["installedAt"] : new Date(0).toISOString();
  const desktopShortcutPath = typeof raw["desktopShortcutPath"] === "string" ? raw["desktopShortcutPath"] : null;
  const startMenuShortcutPath = typeof raw["startMenuShortcutPath"] === "string" ? raw["startMenuShortcutPath"] : null;
  return { appId, title, installedAt, desktopShortcutPath, startMenuShortcutPath };
}

function readStore(storePath: string, logger: any): InstalledAppStore {
  try {
    if (!fs.existsSync(storePath)) return emptyStore();
    const stats = fs.statSync(storePath);
    if (!stats.isFile() || stats.size > MAX_STORE_BYTES) return emptyStore();
    const parsed = JSON.parse(fs.readFileSync(storePath, "utf-8")) as Record<string, unknown>;
    const store = emptyStore();
    const apps = parsed?.["apps"];
    if (!apps || typeof apps !== "object") return store;
    for (const value of Object.values(apps as Record<string, unknown>)) {
      const record = sanitizeRecord(value);
      if (record) store.apps[record.appId] = record;
    }
    return store;
  } catch (error) {
    logger?.warn?.("[KAIT Desktop] Failed to read installed app registry; starting empty.", error);
    return emptyStore();
  }
}

function writeStore(storePath: string, store: InstalledAppStore): void {
  const directory = path.dirname(storePath);
  fs.mkdirSync(directory, { recursive: true });
  // Write-then-rename so a crash mid-write cannot leave a truncated registry.
  const temporaryPath = `${storePath}.tmp`;
  fs.writeFileSync(temporaryPath, JSON.stringify(store, null, 2), "utf-8");
  fs.renameSync(temporaryPath, storePath);
}

function toPublicRecord(record: InstalledAppRecord): InstalledAppRecord {
  return { ...record };
}

function failure(reason: string, error?: unknown) {
  return {
    success: false as const,
    reason,
    error: error instanceof Error ? error.message : typeof error === "string" ? error : undefined,
  };
}

export function createInstalledAppService({
  app,
  shell,
  logger = console,
  platform = process.platform,
  defaultApp = Boolean(process.defaultApp),
  execPath = process.execPath,
  appPath = process.argv[1],
  openAppWindow,
  isTrustedSender,
}: any = {}) {
  if (!app || !shell) {
    throw new Error("createInstalledAppService requires app and shell dependencies");
  }

  const storePath = path.join(app.getPath("userData"), INSTALLED_APPS_STORE_FILENAME);

  function shortcutsSupported(): boolean {
    return platform === "win32" && typeof shell.writeShortcutLink === "function";
  }

  function startMenuProgramsDirectory(): string | null {
    try {
      return path.join(app.getPath("appData"), "Microsoft", "Windows", "Start Menu", "Programs");
    } catch {
      return null;
    }
  }

  function shortcutFileName(appId: string): string {
    // Windows forbids these characters in file names; app_id may legitimately contain ':'.
    const safe = appId.replace(/[<>:"/\\|?*\u0000-\u001f]/g, "-").slice(0, 120);
    return `KAIT ${safe}.lnk`;
  }

  function writeShortcut(destination: string, appId: string, title: string): string | null {
    try {
      fs.mkdirSync(path.dirname(destination), { recursive: true });
      const created = shell.writeShortcutLink(destination, "create", {
        target: execPath,
        args: buildInstalledAppLaunchArgs(appId, defaultApp, appPath),
        description: title,
        // The executable carries the product icon; a per-app icon asset does not exist yet.
        icon: execPath,
        iconIndex: 0,
        appUserModelId: "com.kait.desktop",
      });
      return created ? destination : null;
    } catch (error) {
      logger?.warn?.(`[KAIT Desktop] Failed to write shortcut for ${appId}.`, error);
      return null;
    }
  }

  function removeShortcut(shortcutPath: string | null): void {
    if (!shortcutPath) return;
    try {
      if (fs.existsSync(shortcutPath)) fs.unlinkSync(shortcutPath);
    } catch (error) {
      logger?.warn?.("[KAIT Desktop] Failed to remove shortcut.", error);
    }
  }

  function list() {
    const store = readStore(storePath, logger);
    const apps = Object.values(store.apps).sort((left, right) => left.title.localeCompare(right.title));
    return { success: true as const, apps: apps.map(toPublicRecord), count: apps.length };
  }

  function isInstalled(payload: any = {}) {
    const appId = normalizeInstalledAppId(payload?.appId);
    if (!appId) return failure("invalid_app_id");
    const store = readStore(storePath, logger);
    return { success: true as const, appId, installed: Boolean(store.apps[appId]) };
  }

  function install(payload: any = {}) {
    const appId = normalizeInstalledAppId(payload?.appId);
    if (!appId) return failure("invalid_app_id");
    const title = normalizeInstalledAppTitle(payload?.title, appId);

    const store = readStore(storePath, logger);
    const existing = store.apps[appId];
    if (!existing && Object.keys(store.apps).length >= MAX_INSTALLED_APPS) {
      return failure("too_many_installed_apps");
    }

    const fileName = shortcutFileName(appId);
    let desktopShortcutPath: string | null = null;
    let startMenuShortcutPath: string | null = null;
    if (shortcutsSupported()) {
      try {
        desktopShortcutPath = writeShortcut(path.join(app.getPath("desktop"), fileName), appId, title);
      } catch (error) {
        logger?.warn?.("[KAIT Desktop] Desktop shortcut unavailable.", error);
      }
      const programsDirectory = startMenuProgramsDirectory();
      if (programsDirectory) {
        startMenuShortcutPath = writeShortcut(path.join(programsDirectory, fileName), appId, title);
      }
    }

    // Reinstalling refreshes the title and shortcut paths but keeps the original install time.
    store.apps[appId] = {
      appId,
      title,
      installedAt: existing?.installedAt ?? new Date().toISOString(),
      desktopShortcutPath,
      startMenuShortcutPath,
    };
    writeStore(storePath, store);

    return {
      success: true as const,
      app: toPublicRecord(store.apps[appId] as InstalledAppRecord),
      shortcutsSupported: shortcutsSupported(),
    };
  }

  function uninstall(payload: any = {}) {
    const appId = normalizeInstalledAppId(payload?.appId);
    if (!appId) return failure("invalid_app_id");

    const store = readStore(storePath, logger);
    const existing = store.apps[appId];
    if (!existing) return { success: true as const, appId, removed: false };

    removeShortcut(existing.desktopShortcutPath);
    removeShortcut(existing.startMenuShortcutPath);
    delete store.apps[appId];
    writeStore(storePath, store);

    return { success: true as const, appId, removed: true };
  }

  function open(payload: any = {}) {
    const appId = normalizeInstalledAppId(payload?.appId);
    if (!appId) return failure("invalid_app_id");
    const store = readStore(storePath, logger);
    if (!store.apps[appId]) return failure("not_installed");
    if (typeof openAppWindow !== "function") return failure("window_host_unavailable");
    void openAppWindow(appId);
    return { success: true as const, appId };
  }

  function registerIpcHandlers(ipcMain: any, channels: any) {
    if (!ipcMain || typeof ipcMain.handle !== "function") {
      throw new Error("registerIpcHandlers requires ipcMain.handle");
    }
    const trusted = (event: any) => (typeof isTrustedSender === "function" ? isTrustedSender(event) : true);
    const guard = (handler: (payload: any) => unknown) => (event: any, payload: any = {}) => {
      if (!trusted(event)) return failure("denied_sender");
      return handler(payload);
    };

    ipcMain.handle(channels.list, guard(() => list()));
    ipcMain.handle(channels.isInstalled, guard((payload) => isInstalled(payload)));
    ipcMain.handle(channels.install, guard((payload) => install(payload)));
    ipcMain.handle(channels.uninstall, guard((payload) => uninstall(payload)));
    ipcMain.handle(channels.open, guard((payload) => open(payload)));
  }

  return { install, uninstall, list, isInstalled, open, registerIpcHandlers, storePath };
}

module.exports = {
  INSTALLED_APP_ARG_PREFIX,
  INSTALLED_APPS_STORE_FILENAME,
  INSTALLED_APPS_STORE_VERSION,
  MAX_INSTALLED_APPS,
  buildInstalledAppLaunchArgs,
  createInstalledAppService,
  normalizeInstalledAppId,
  normalizeInstalledAppTitle,
  parseInstalledAppArgv,
  secondInstanceInstalledApp,
};
