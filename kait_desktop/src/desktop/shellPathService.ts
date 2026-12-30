const VIRTUAL_WORKSPACE_PREFIX = "/workspace";
const MAX_PATH_LENGTH = 4096;

function normalizePathInput(value: any): string | null {
  if (typeof value !== "string") return null;
  const normalized = value.trim();
  if (!normalized || normalized.length > MAX_PATH_LENGTH) return null;
  if (/\u0000|[\u0001-\u001f\u007f]/.test(normalized)) return null;
  return normalized;
}

function isAbsolutePath(pathModule: any, value: string, platform = process.platform): boolean {
  if (platform === "win32") return Boolean(pathModule?.win32?.isAbsolute?.(value));
  return Boolean(pathModule?.posix?.isAbsolute?.(value));
}

function isVirtualWorkspacePath(value: string): boolean {
  return value === VIRTUAL_WORKSPACE_PREFIX || value.startsWith(`${VIRTUAL_WORKSPACE_PREFIX}/`);
}

function toFailure(reason: string, error?: any) {
  return {
    success: false,
    reason,
    error: error instanceof Error ? error.message : typeof error === "string" ? error : undefined,
  };
}

function createShellPathService({
  fs,
  path,
  shell,
  platform = process.platform,
  logger = console,
}: any = {}) {
  if (!fs?.promises || !path || !shell) {
    throw new Error("createShellPathService requires fs, path, and shell dependencies");
  }

  async function revealPath(payload: any = {}) {
    const requestedPath = normalizePathInput(payload?.path);
    if (!requestedPath) return toFailure("invalid_input");
    if (isVirtualWorkspacePath(requestedPath)) return toFailure("virtual_path_unmapped");
    if (!isAbsolutePath(path, requestedPath, platform)) return toFailure("not_absolute");

    let resolvedPath: string;
    let stats: any;
    try {
      resolvedPath = await fs.promises.realpath(requestedPath);
      stats = await fs.promises.stat(resolvedPath);
    } catch (error) {
      return toFailure("not_found", error);
    }

    try {
      if (stats.isDirectory()) {
        const error = await shell.openPath(resolvedPath);
        if (typeof error === "string" && error.trim()) return toFailure("shell_error", error);
        return { success: true, action: "open_directory", resolvedPath };
      }

      shell.showItemInFolder(resolvedPath);
      return { success: true, action: "reveal_file", resolvedPath };
    } catch (error) {
      logger?.warn?.("[KAIT Desktop] Failed to reveal filesystem path.", error);
      return toFailure("shell_error", error);
    }
  }

  function registerIpcHandlers(ipcMain: any, channels: any) {
    if (!ipcMain || typeof ipcMain.handle !== "function") {
      throw new Error("registerIpcHandlers requires ipcMain.handle");
    }
    ipcMain.handle(channels.revealPath, (_event: any, payload: any = {}) => revealPath(payload));
  }

  return { revealPath, registerIpcHandlers };
}

module.exports = {
  createShellPathService,
  isAbsolutePath,
  normalizePathInput,
};
