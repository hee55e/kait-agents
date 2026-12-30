type GpuProcessGoneDetails = {
  type?: string;
  reason?: string;
  exitCode?: number | null;
  serviceName?: string | null;
  name?: string | null;
};

type TimerHandle = ReturnType<typeof setTimeout>;

type GpuRecoveryServiceOptions = {
  app: any;
  getWindows: () => any[];
  logger?: Pick<Console, "log" | "warn" | "error">;
  now?: () => number;
  recordEvent?: (label: string, details?: Record<string, unknown>) => void;
  repaintDelayMs?: number;
  duplicateCooldownMs?: number;
  schedule?: (callback: () => void, delayMs: number) => TimerHandle;
  cancelSchedule?: (handle: TimerHandle) => void;
};

function createDesktopGpuRecoveryService({
  app,
  getWindows,
  logger = console,
  now = Date.now,
  recordEvent = () => {},
  repaintDelayMs = 250,
  duplicateCooldownMs = 1500,
  schedule = (callback, delayMs) => setTimeout(callback, delayMs),
  cancelSchedule = (handle) => clearTimeout(handle),
}: GpuRecoveryServiceOptions) {
  let registered = false;
  let pendingGpuIssue = false;
  let lastGpuIssueAt = 0;
  let repaintTimer: TimerHandle | null = null;

  const clearRepaintTimer = (): void => {
    if (repaintTimer === null) return;
    cancelSchedule(repaintTimer);
    repaintTimer = null;
  };

  const invalidateWindows = (trigger: string): number => {
    let invalidated = 0;
    const windows = Array.isArray(getWindows()) ? getWindows() : [];

    for (const win of windows) {
      if (!win || (typeof win.isDestroyed === "function" && win.isDestroyed())) continue;
      const contents = win.webContents;
      if (!contents || (typeof contents.isDestroyed === "function" && contents.isDestroyed())) continue;
      if (typeof contents.invalidate !== "function") continue;
      try {
        contents.invalidate();
        invalidated += 1;
      } catch (error) {
        logger.warn("[KAIT Desktop] Failed to invalidate a window after GPU recovery.", error);
      }
    }

    recordEvent("gpu-recovery:invalidate", { trigger, invalidated });
    logger.warn(`[KAIT Desktop] GPU recovery repaint: trigger=${trigger} windows=${invalidated}`);
    return invalidated;
  };

  const scheduleRepaint = (trigger: string): void => {
    clearRepaintTimer();
    repaintTimer = schedule(() => {
      repaintTimer = null;
      invalidateWindows(trigger);
    }, Math.max(0, repaintDelayMs));
  };

  const collectDiagnostics = async (details: GpuProcessGoneDetails): Promise<void> => {
    let featureStatus: unknown = null;
    let gpuInfo: unknown = null;
    try {
      if (typeof app.getGPUFeatureStatus === "function") {
        featureStatus = app.getGPUFeatureStatus();
      }
    } catch (error) {
      featureStatus = { error: error instanceof Error ? error.message : String(error) };
    }
    try {
      if (typeof app.getGPUInfo === "function") {
        gpuInfo = await app.getGPUInfo("basic");
      }
    } catch (error) {
      gpuInfo = { error: error instanceof Error ? error.message : String(error) };
    }
    logger.error("[KAIT Desktop] GPU process failure diagnostics", {
      details,
      featureStatus,
      gpuInfo,
    });
  };

  const handleChildProcessGone = (_event: unknown, rawDetails: GpuProcessGoneDetails = {}): void => {
    if (String(rawDetails.type || "").trim().toUpperCase() !== "GPU") return;
    const reason = String(rawDetails.reason || "unknown").trim().toLowerCase();
    if (reason === "clean-exit") return;

    const eventTime = now();
    if (pendingGpuIssue && eventTime - lastGpuIssueAt < duplicateCooldownMs) {
      logger.warn(`[KAIT Desktop] Coalesced duplicate GPU process failure: reason=${reason}`);
      return;
    }

    pendingGpuIssue = true;
    lastGpuIssueAt = eventTime;
    const details = {
      type: rawDetails.type || "GPU",
      reason,
      exitCode: Number.isFinite(Number(rawDetails.exitCode)) ? Number(rawDetails.exitCode) : null,
      serviceName: rawDetails.serviceName || null,
      name: rawDetails.name || null,
    };
    recordEvent("gpu-recovery:process-gone", details);
    logger.error("[KAIT Desktop] GPU process exited abnormally.", details);
    void collectDiagnostics(details);

    // Chromium normally restarts the GPU process itself. Request a non-destructive
    // repaint after a short delay; never reload windows or discard unsaved state.
    scheduleRepaint("gpu-process-gone");
  };

  const handleGpuInfoUpdate = (): void => {
    if (!pendingGpuIssue) return;
    pendingGpuIssue = false;
    recordEvent("gpu-recovery:info-update");
    invalidateWindows("gpu-info-update");
    scheduleRepaint("gpu-info-update-followup");
  };

  const register = (): void => {
    if (registered) return;
    registered = true;
    app.on("child-process-gone", handleChildProcessGone);
    app.on("gpu-info-update", handleGpuInfoUpdate);
  };

  const dispose = (): void => {
    clearRepaintTimer();
    if (!registered) return;
    registered = false;
    app.removeListener?.("child-process-gone", handleChildProcessGone);
    app.removeListener?.("gpu-info-update", handleGpuInfoUpdate);
  };

  return {
    dispose,
    handleChildProcessGone,
    handleGpuInfoUpdate,
    invalidateWindows,
    register,
  };
}

module.exports = {
  createDesktopGpuRecoveryService,
};
