// KAIT Desktop auto-update service.
//
// Wraps electron-updater's autoUpdater behind the same injected-dependency
// factory used by the other desktop services (see notifications.ts / traceService.ts).
// It is a no-op in dev mode, when the updater module is unavailable, or when
// KAIT_DESKTOP_DISABLE_AUTO_UPDATE is set, so it can never block or crash boot.
//
// Owner contract: "KAIT DOCS/0. 아키텍처/CLIENT_BUILD_RELEASE_CONTRACT.md" §11 (update policy):
//   signed feed check -> download signed artifact + metadata -> validate
//   version/channel/hash/signature -> apply through installer -> preserve user data.
//   Rules enforced here: downgrade blocked, stable-from-stable (channel bound by the
//   packaged app-update.yml), failed update must not corrupt user session/config.

const updateSemver = require("semver");

const DEFAULT_CHECK_INTERVAL_MS = 6 * 60 * 60 * 1000; // 6 hours
const MIN_CHECK_INTERVAL_MS = 15 * 60 * 1000; // 15 minute floor

function updateEnvFlagEnabled(value: any, defaultValue: boolean): boolean {
  if (value === undefined || value === null || value === "") return defaultValue;
  return ["1", "true", "yes", "y", "on"].includes(String(value).trim().toLowerCase());
}

// electron-updater's default verifier skips validation when its PATH-based
// PowerShell invocation fails. Use its supported verifier hook, but fail closed.
async function verifyWindowsUpdateSignature(publishers: string[], file: string): Promise<string | null> {
  try {
    const path = require("node:path");
    const systemRoot = process.env["SystemRoot"] || process.env["SYSTEMROOT"] || process.env["WINDIR"];
    if (!systemRoot || !path.isAbsolute(systemRoot) || !path.isAbsolute(file)) return "Signature verification requires absolute Windows paths";
    if (!publishers.length || publishers.some(name => typeof name !== "string" || !name.trim())) return "Signature publisher trust missing";
    const executable = path.join(systemRoot, "System32", "WindowsPowerShell", "v1.0", "powershell.exe");
    const literal = file.replace(/'/g, "''");
    const script = `$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'; [Console]::OutputEncoding=[System.Text.UTF8Encoding]::new(); ` +
      `$s=Get-AuthenticodeSignature -LiteralPath '${literal}'; ` +
      `@{Status=[int]$s.Status;Path=$s.Path;Subject=$s.SignerCertificate.Subject}|ConvertTo-Json -Compress`;
    const data: any = await new Promise((resolve, reject) => {
      require("node:child_process").execFile(executable,
        ["-NoProfile", "-NonInteractive", "-EncodedCommand", Buffer.from(script, "utf16le").toString("base64")],
        { shell: false, windowsHide: true, timeout: 20000, maxBuffer: 65536, encoding: "utf8", env: { ...process.env, PSModulePath: "" } },
        (error: any, stdout: string, stderr: string) => {
          if (error || stderr.trim()) { reject(new Error("Authenticode command failed")); return; }
          try { resolve(JSON.parse(stdout.replace(/^\uFEFF/, ""))); } catch { reject(new Error("Invalid Authenticode result")); }
        });
    });
    if (data?.Status !== 0 || typeof data.Path !== "string" || typeof data.Subject !== "string") return "Authenticode signature is absent or invalid";
    if (path.normalize(data.Path).toLowerCase() !== path.normalize(file).toLowerCase()) return "Authenticode result path mismatch";
    // Resolve the updater's existing DN parser from its own dependency scope.
    const { parseDn } = require(require.resolve("builder-util-runtime", { paths: [require.resolve("electron-updater")] }));
    const subject: Map<string, string> = parseDn(data.Subject);
    for (const publisher of publishers) {
      const expected: Map<string, string> = parseDn(publisher);
      if (expected.size ? [...expected].every(([key, value]) => subject.get(key) === value) : subject.get("CN") === publisher) return null;
    }
    return "Authenticode publisher mismatch";
  } catch {
    return "Authenticode verification unavailable or failed";
  }
}

function createDesktopUpdateService({
  autoUpdater,
  app,
  notifyDesktop,
  logger = console,
  isDev = false,
  env = process.env,
}: {
  autoUpdater: any;
  app: any;
  notifyDesktop?: any;
  logger?: any;
  isDev?: boolean;
  env?: any;
}) {
  let started = false;
  let startGeneration = 0;
  let listenersRegistered = false;
  let intervalTimer: ReturnType<typeof setInterval> | null = null;
  let downloadedVersion: string | null = null;
  // Capture once: service restart must not wrap its own policy recursively.
  const upstreamSupports = typeof autoUpdater?.isUpdateSupported === "function"
    ? autoUpdater.isUpdateSupported.bind(autoUpdater) : null;

  const state = {
    enabled: false,
    checking: false,
    available: false,
    downloaded: false,
    currentVersion: "",
    latestVersion: "",
    lastError: "",
  };

  function log(message: string): void {
    try {
      logger.log(`[KAIT Desktop][update] ${message}`);
    } catch {}
  }

  function readError(err: unknown): string {
    return err instanceof Error ? err.message : String(err);
  }

  function notifyDownloaded(version: string | null): void {
    const label = version ? `v${version}` : "새 버전";
    try {
      if (typeof notifyDesktop === "function") {
        notifyDesktop("KAIT 업데이트 준비됨", `${label} 다운로드 완료 — 앱을 재시작하면 적용됩니다.`);
      }
    } catch {}
  }

  function configure(): void {
    // Safety policy (contract §11).
    autoUpdater.autoDownload = true; // delta blockmap keeps transfers small
    autoUpdater.autoInstallOnAppQuit = true; // apply on normal quit; user session preserved
    autoUpdater.allowPrerelease = false; // stable-from-stable; channel bound via app-update.yml
    try {
      if (logger) autoUpdater.logger = logger;
    } catch {}

    // Optional channel override for internal/beta testers.
    const channelOverride = String((env && env["KAIT_UPDATE_CHANNEL"]) || "").trim();
    if (channelOverride) {
      autoUpdater.channel = channelOverride;
    }
    // electron-updater's channel setter enables downgrades; enforce policy last.
    autoUpdater.allowDowngrade = false;

    // GenericProvider does not enforce allowPrerelease, and upstream treats an
    // invalid minimumSystemVersion as supported. Reject both before download.
    autoUpdater.isUpdateSupported = async (info: any): Promise<boolean> => {
      if (!info || typeof info.version !== "string" || !updateSemver.valid(info.version)) return false;
      if (Object.prototype.hasOwnProperty.call(info, "minimumSystemVersion") &&
          (typeof info.minimumSystemVersion !== "string" || !updateSemver.valid(info.minimumSystemVersion))) return false;
      const prerelease = updateSemver.prerelease(info.version);
      if (prerelease) {
        let channel = channelOverride;
        if (!channel) {
          try {
            const packaged = await autoUpdater.configOnDisk?.value;
            channel = String(packaged?.channel || "").trim();
          } catch { return false; }
        }
        if (!channel) {
          const current = updateSemver.prerelease(state.currentVersion);
          channel = current ? String(current[0]) : "latest";
        }
        if (channel === "latest" || channel === "stable" || String(prerelease[0]) !== channel) return false;
      }
      return upstreamSupports ? Boolean(await upstreamSupports(info)) : true;
    };

    if (listenersRegistered) return;
    listenersRegistered = true;
    autoUpdater.on("checking-for-update", () => {
      state.checking = true;
      log("checking for update");
    });
    autoUpdater.on("update-available", (info: any) => {
      state.checking = false;
      state.available = true;
      state.latestVersion = (info && info.version) || "";
      log(`update available: ${state.latestVersion}`);
    });
    autoUpdater.on("update-not-available", () => {
      state.checking = false;
      state.available = false;
      log("no update available");
    });
    autoUpdater.on("download-progress", (progress: any) => {
      const percent = progress && Number.isFinite(progress.percent) ? Math.round(progress.percent) : 0;
      log(`downloading update: ${percent}%`);
    });
    autoUpdater.on("update-downloaded", (info: any) => {
      state.downloaded = true;
      downloadedVersion = (info && info.version) || "";
      log(`update downloaded: ${downloadedVersion}`);
      notifyDownloaded(downloadedVersion);
    });
    autoUpdater.on("error", (err: unknown) => {
      state.checking = false;
      state.lastError = readError(err);
      log(`updater error: ${state.lastError}`);
    });
  }

  async function checkNow(): Promise<void> {
    if (!state.enabled || !autoUpdater) return;
    try {
      await autoUpdater.checkForUpdates();
    } catch (err: unknown) {
      state.lastError = readError(err);
      log(`checkForUpdates failed: ${state.lastError}`);
    }
  }

  async function start(intervalMs: number = DEFAULT_CHECK_INTERVAL_MS): Promise<void> {
    if (started) return;
    if (isDev) {
      log("auto-update disabled in dev mode");
      return;
    }
    if (!autoUpdater) {
      log("auto-update disabled: electron-updater not available");
      return;
    }
    if (updateEnvFlagEnabled(env && env["KAIT_DESKTOP_DISABLE_AUTO_UPDATE"], false)) {
      log("auto-update disabled by KAIT_DESKTOP_DISABLE_AUTO_UPDATE");
      return;
    }

    try {
      state.currentVersion = app.getVersion();
    } catch {}

    started = true;
    const generation = ++startGeneration;
    try {
      // NSIS treats absent publisherName as permission to skip signature checks.
      // Keep every effect disarmed until the packaged trust configuration is read.
      autoUpdater.autoDownload = false;
      autoUpdater.autoInstallOnAppQuit = false;
      if (process.platform === "win32") {
        const config = await autoUpdater.configOnDisk?.value;
        if (generation !== startGeneration) return;
        const publisher = config?.publisherName;
        const publishers = Array.isArray(publisher) ? publisher : [publisher];
        if (!publishers.length || publishers.some((name: unknown) => typeof name !== "string" || !name.trim())) {
          throw new Error("Windows update trust unavailable: packaged publisherName is required");
        }
        autoUpdater.verifyUpdateCodeSignature = verifyWindowsUpdateSignature;
      }
      if (generation !== startGeneration) return;
      configure();
    } catch (err: unknown) {
      if (generation !== startGeneration) return;
      started = false;
      state.enabled = false;
      state.lastError = `Update trust/configuration unavailable: ${readError(err)}`;
      log(`auto-update inactive: ${state.lastError}`);
      return;
    }

    state.lastError = "";
    state.enabled = true;
    void checkNow();

    const requested = Number.isFinite(intervalMs) ? intervalMs : DEFAULT_CHECK_INTERVAL_MS;
    const safeInterval = Math.max(MIN_CHECK_INTERVAL_MS, requested);
    intervalTimer = setInterval(() => {
      void checkNow();
    }, safeInterval);
    if (intervalTimer && typeof intervalTimer.unref === "function") {
      intervalTimer.unref();
    }
    log(`auto-update started (channel=${autoUpdater.channel || "default"}, interval=${Math.round(safeInterval / 60000)}m)`);
  }

  function installNow(): boolean {
    if (!state.enabled || !state.downloaded || !autoUpdater) return false;
    try {
      autoUpdater.quitAndInstall();
      return true;
    } catch (err: unknown) {
      log(`quitAndInstall failed: ${readError(err)}`);
      return false;
    }
  }

  function stop(): void {
    ++startGeneration; // A pending config read must not re-enable a stopped service.
    state.enabled = false;
    if (intervalTimer) {
      clearInterval(intervalTimer);
      intervalTimer = null;
    }
    started = false;
  }

  function getState() {
    return { ...state, downloadedVersion };
  }

  return { start, stop, checkNow, installNow, getState };
}

module.exports = {
  createDesktopUpdateService,
};
