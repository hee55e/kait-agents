import * as fs from "node:fs";
import * as path from "node:path";

// Kept outside src so packaging and Windows registration consume the same file.
const manifest = require("../../assets/file-associations.json") as { extensions: string[] };
export const SUPPORTED_FILE_EXTENSIONS = new Set(manifest.extensions);
export const MAX_OPEN_FILES = 32;
export const MAX_PENDING_FILES = 64;
export const MAX_OPEN_FILE_BYTES = 64 * 1024 * 1024;

function localPath(value: unknown): string | null {
  if (typeof value !== "string" || value.length > 4096 || /[\x00-\x1f\x7f]/.test(value)) return null;
  // No URLs, UNC/network/device paths, drive-relative paths, or NTFS streams.
  if (!/^[a-z]:[\\/]/i.test(value) || value.slice(2).includes(":")) return null;
  return path.win32.normalize(value);
}

export function parseFileOpenArgv(argv: string[], defaultApp: boolean, cwd: string): string[] {
  const args = argv.slice(defaultApp ? 2 : 1);
  const marker = args.indexOf("--open-file");
  const candidates: string[] = [];
  if (marker >= 0) {
    for (const arg of args.slice(marker + 1)) {
      if (arg.startsWith("-")) break; // Chromium may append switches; never consume their values.
      if (candidates.length === MAX_OPEN_FILES) break;
      const resolved = localPath(arg) || (!/^[a-z]+:|^[\\/]/i.test(arg) && localPath(cwd)
        ? localPath(path.win32.resolve(cwd, arg)) : null);
      if (resolved) candidates.push(resolved);
    }
  } else {
    for (let i = 0; i < args.length && candidates.length < MAX_OPEN_FILES; i += 1) {
      const arg = args[i]!;
      if (arg.startsWith("-")) {
        // Unknown switch + separate value is ambiguous, so fail closed for that value.
        if (arg !== "--dev" && !arg.includes("=") && !args[i + 1]?.startsWith("-")) i += 1;
        continue;
      }
      const resolved = localPath(arg); // Unmarked positional files must be absolute.
      if (resolved) candidates.push(resolved);
    }
  }
  return candidates;
}

export function secondInstanceFilePaths(argv: string[], additionalData: unknown, cwd: string): string[] {
  const data = additionalData as { openFiles?: { version?: unknown; paths?: unknown } } | null;
  if (data?.openFiles?.version === 1 && Array.isArray(data.openFiles.paths)
    && data.openFiles.paths.length <= MAX_OPEN_FILES && data.openFiles.paths.every(value => localPath(value))) {
    return data.openFiles.paths.map(value => localPath(value)!);
  }
  // Old/foreign generations may supply reordered argv: only the explicit marker is safe.
  return argv.includes("--open-file") ? parseFileOpenArgv(argv, false, cwd) : [];
}

export interface OpenFileRequest {
  id: string;
  path: string;
  fileName: string;
  fileSize: number;
}

type MainWindow = import("electron").BrowserWindow;
type SenderEvent = Pick<import("electron").IpcMainInvokeEvent, "sender" | "senderFrame">;

export function isMainStudioFileSender(event: SenderEvent, win: MainWindow | null, mainUrl: string): boolean {
  if (!win || win.isDestroyed() || event.sender !== win.webContents || event.sender.isDestroyed()) return false;
  if (!event.senderFrame || event.senderFrame !== win.webContents.mainFrame) return false;
  try {
    const expected = new URL(mainUrl);
    const actual = new URL(event.senderFrame.url);
    return ["http:", "https:"].includes(expected.protocol)
      && ["127.0.0.1", "localhost", "[::1]"].includes(expected.hostname)
      && actual.origin === expected.origin && actual.pathname === expected.pathname
      && actual.searchParams.get("app") === "desktop"
      && !actual.searchParams.has("mode") && !actual.searchParams.has("win");
  } catch { return false; }
}

export function createFileOpenIngress({
  getMainWindow, getMainUrl, availableChannel,
  fileSystem = fs,
}: {
  getMainWindow: () => MainWindow | null;
  getMainUrl: () => string;
  availableChannel: string;
  fileSystem?: Pick<typeof fs, "realpathSync" | "statSync">;
}) {
  const pending = new Map<string, OpenFileRequest>();
  let sequence = 0;
  let ready = false;
  const allowed = (event: SenderEvent) => isMainStudioFileSender(event, getMainWindow(), getMainUrl());
  function invalidateReady() { ready = false; }
  function signal() {
    const win = getMainWindow();
    if (!ready || !pending.size || !win || win.isDestroyed()) return;
    if (!allowed({ sender: win.webContents, senderFrame: win.webContents.mainFrame })) {
      invalidateReady();
      return;
    }
    try { win.webContents.send(availableChannel); } catch { invalidateReady(); }
  }
  function enqueue(values: string[]) {
    let accepted = 0;
    let rejected = Math.max(0, values.length - MAX_OPEN_FILES);
    for (const value of values.slice(0, MAX_OPEN_FILES)) {
      const requested = localPath(value);
      if (!requested || !SUPPORTED_FILE_EXTENSIONS.has(path.win32.extname(requested).slice(1).toLowerCase())) { rejected += 1; continue; }
      try {
        const resolved = localPath(fileSystem.realpathSync(requested));
        if (!resolved || !SUPPORTED_FILE_EXTENSIONS.has(path.win32.extname(resolved).slice(1).toLowerCase())) { rejected += 1; continue; }
        const stats = fileSystem.statSync(resolved);
        if (!stats.isFile() || stats.size > MAX_OPEN_FILE_BYTES) { rejected += 1; continue; }
        const key = resolved.toLowerCase();
        if (!pending.has(key)) {
          if (pending.size >= MAX_PENDING_FILES) { rejected += 1; continue; }
          pending.set(key, { id: String(++sequence), path: resolved, fileName: path.win32.basename(resolved), fileSize: stats.size });
        }
        accepted += 1;
      } catch { rejected += 1; }
    }
    signal();
    return { accepted, rejected };
  }
  function registerIpcHandlers(ipcMain: Pick<import("electron").IpcMain, "handle">, channels: { setReady: string; getPending: string; acknowledge: string }) {
    ipcMain.handle(channels.setReady, (event, value: unknown) => {
      if (!allowed(event)) return { success: false, reason: "denied_sender" };
      ready = value === true;
      signal();
      return { success: true };
    });
    ipcMain.handle(channels.getPending, (event) => {
      if (!allowed(event) || !ready) return { success: false, files: [] };
      return { success: true, files: [...pending.values()] };
    });
    ipcMain.handle(channels.acknowledge, (event, ids: unknown) => {
      if (!allowed(event) || !ready) return { success: false };
      if (!Array.isArray(ids) || ids.length > MAX_PENDING_FILES || !ids.every(id => typeof id === "string")) return { success: false };
      for (const [key, request] of pending) if (ids.includes(request.id)) pending.delete(key);
      return { success: true };
    });
  }
  return { enqueue, invalidateReady, registerIpcHandlers };
}
