const {
  TRACE_IPC_CHANNELS,
  TRACE_PROFILER_STATUS_CHANNEL,
  TRACE_STATUS_CHANNEL,
} = require("./ipcChannels");

const DEFAULT_TRACE_CATEGORIES = [
  "toplevel",
  "blink",
  "blink.user_timing",
  "cc",
  "viz",
  "gpu",
  "input",
  "latencyInfo",
  "devtools.timeline",
  "disabled-by-default-devtools.timeline",
  "disabled-by-default-devtools.timeline.frame",
  "disabled-by-default-devtools.timeline.inputs",
  "disabled-by-default-v8.cpu_profiler",
  "electron",
];
const DEFAULT_PROFILER_SAMPLE_INTERVAL_MS = 15_000;
const DEFAULT_PROFILER_HISTORY_LIMIT = 240;

function nowIsoSafe(nowFn = Date.now) {
  return new Date(nowFn()).toISOString().replace(/[:.]/g, "-");
}

function normalizeText(value: any) {
  const normalized = String(value ?? "").trim();
  return normalized || "";
}

function positiveFiniteOrDefault(value: any, defaultValue: number) {
  const normalized = Number(value);
  if (!Number.isFinite(normalized) || normalized <= 0) {
    return defaultValue;
  }
  return Math.floor(normalized);
}

function numericOrNull(value: any) {
  return Number.isFinite(value) ? Number(value) : null;
}

function sanitizeFileSegment(value: any, fallback = "unknown") {
  const normalized = normalizeText(value)
    .replace(/[<>:"/\\|?*\x00-\x1F]+/g, "-")
    .replace(/\s+/g, "-")
    .replace(/-+/g, "-")
    .replace(/^-+|-+$/g, "");
  return normalized || fallback;
}

function createDesktopTraceService({
  app,
  contentTracing,
  fs,
  getBroadcastWindows = () => [],
  logger = console,
  notifyDesktop = () => {},
  path,
  processRef = process,
  profilerHistoryLimit = DEFAULT_PROFILER_HISTORY_LIMIT,
  profilerSampleIntervalMs = DEFAULT_PROFILER_SAMPLE_INTERVAL_MS,
  memoryBudgetMb = 1800,
  shell,
  now = Date.now,
  traceCategories = DEFAULT_TRACE_CATEGORIES,
}: any = {}) {
  const traceOutputDir = path.join(app.getPath("userData"), "interaction_traces");
  const profilerOutputDir = path.join(app.getPath("userData"), "performance_profiles");
  const profilerHeapSnapshotDir = path.join(profilerOutputDir, "heap_snapshots");
  const resolvedProfilerHistoryLimit = positiveFiniteOrDefault(
    profilerHistoryLimit,
    DEFAULT_PROFILER_HISTORY_LIMIT
  );
  const resolvedProfilerSampleIntervalMs = positiveFiniteOrDefault(
    profilerSampleIntervalMs,
    DEFAULT_PROFILER_SAMPLE_INTERVAL_MS
  );
  const resolvedMemoryBudgetMb = positiveFiniteOrDefault(memoryBudgetMb, 1800);

  let interactionTraceActive = false;
  let interactionTraceStartedAt = 0;
  let interactionTraceStartedBy = "unknown";
  let lastInteractionTracePath: string | null = null;

  let profilerActive = false;
  let profilerStartedAt = 0;
  let profilerStartedBy = "unknown";
  let profilerLogPath: string | null = null;
  let lastProfilerLogPath: string | null = null;
  let lastProfilerHeapSnapshotPath: string | null = null;
  let profilerSamples: any[] = [];
  let profilerTimer: NodeJS.Timeout | null = null;
  let lastProfilerSample: any = null;
  let profilerSampleCount = 0;

  function buildTraceOutputPath() {
    return path.join(traceOutputDir, `interaction-trace-${nowIsoSafe(now)}.json`);
  }

  function buildProfilerOutputPath() {
    return path.join(profilerOutputDir, `performance-profile-${nowIsoSafe(now)}.jsonl`);
  }

  function buildHeapSnapshotPath(targetLabel: any) {
    return path.join(
      profilerHeapSnapshotDir,
      `heap-snapshot-${sanitizeFileSegment(targetLabel)}-${nowIsoSafe(now)}.heapsnapshot`
    );
  }

  function logInfo(message: any, payload?: any) {
    if (!logger) return;
    if (typeof logger.log === "function") {
      logger.log(message, payload);
      return;
    }
    if (typeof logger.info === "function") {
      logger.info(message, payload);
    }
  }

  function logWarn(message: any, payload?: any) {
    if (!logger || typeof logger.warn !== "function") return;
    if (payload === undefined) {
      logger.warn(message);
      return;
    }
    logger.warn(message, payload);
  }

  function logError(message: any, payload?: any) {
    if (!logger || typeof logger.error !== "function") return;
    if (payload === undefined) {
      logger.error(message);
      return;
    }
    logger.error(message, payload);
  }

  function getBroadcastableWindows() {
    return getBroadcastWindows().filter((win: any) => win && !win.isDestroyed?.());
  }

  function broadcastTraceStatus(payload: any) {
    const windows = getBroadcastableWindows();
    for (const win of windows) {
      try {
        win.webContents.send(TRACE_STATUS_CHANNEL, payload);
      } catch {}
    }
  }

  function broadcastProfilerStatus(payload: any) {
    const windows = getBroadcastableWindows();
    for (const win of windows) {
      try {
        win.webContents.send(TRACE_PROFILER_STATUS_CHANNEL, payload);
      } catch {}
    }
  }

  async function appendJsonLine(filePath: any, payload: any) {
    const line = `${JSON.stringify(payload)}\n`;
    if (typeof fs.promises.appendFile === "function") {
      await fs.promises.appendFile(filePath, line, "utf8");
      return;
    }
    await fs.promises.writeFile(filePath, line, { encoding: "utf8", flag: "a" });
  }

  function normalizeCpuUsage(cpu: any) {
    if (!cpu || typeof cpu !== "object") return null;
    return {
      percentCPUUsage: numericOrNull(cpu.percentCPUUsage),
      cumulativeCPUUsage: numericOrNull(cpu.cumulativeCPUUsage),
      idleWakeupsPerSecond: numericOrNull(cpu.idleWakeupsPerSecond),
    };
  }

  function normalizeMemoryInfo(memory: any) {
    if (!memory || typeof memory !== "object") return null;
    return {
      workingSetSize: numericOrNull(memory.workingSetSize),
      peakWorkingSetSize: numericOrNull(memory.peakWorkingSetSize),
      privateBytes: numericOrNull(memory.privateBytes ?? memory.private),
      sharedBytes: numericOrNull(memory.sharedBytes ?? memory.shared),
      residentSet: numericOrNull(memory.residentSet),
    };
  }

  function normalizeHeapStatistics(heap: any) {
    if (!heap || typeof heap !== "object") return null;
    return {
      totalHeapSize: numericOrNull(heap.totalHeapSize),
      totalHeapSizeExecutable: numericOrNull(heap.totalHeapSizeExecutable),
      totalPhysicalSize: numericOrNull(heap.totalPhysicalSize),
      totalAvailableSize: numericOrNull(heap.totalAvailableSize),
      usedHeapSize: numericOrNull(heap.usedHeapSize),
      heapSizeLimit: numericOrNull(heap.heapSizeLimit),
      mallocedMemory: numericOrNull(heap.mallocedMemory),
      peakMallocedMemory: numericOrNull(heap.peakMallocedMemory),
      doesZapGarbage: heap.doesZapGarbage === true,
    };
  }

  function normalizeSystemMemoryInfo(systemMemory: any) {
    if (!systemMemory || typeof systemMemory !== "object") return null;
    return {
      total: numericOrNull(systemMemory.total),
      free: numericOrNull(systemMemory.free),
      fileBacked: numericOrNull(systemMemory.fileBacked),
      purgeable: numericOrNull(systemMemory.purgeable),
      swapTotal: numericOrNull(systemMemory.swapTotal),
      swapFree: numericOrNull(systemMemory.swapFree),
    };
  }

  async function captureMainProcessSnapshot() {
    let memory = null;
    if (typeof processRef.getProcessMemoryInfo === "function") {
      try {
        memory = normalizeMemoryInfo(await processRef.getProcessMemoryInfo());
      } catch (error) {
        logWarn("[KAIT Desktop] Failed to collect main process memory info.", error);
      }
    } else if (typeof processRef.memoryUsage === "function") {
      try {
        const usage = processRef.memoryUsage();
        memory = {
          workingSetSize: numericOrNull(Math.round((usage.rss || 0) / 1024)),
          peakWorkingSetSize: null,
          privateBytes: numericOrNull(Math.round((usage.heapUsed || 0) / 1024)),
          sharedBytes: null,
          residentSet: numericOrNull(Math.round((usage.rss || 0) / 1024)),
        };
      } catch (error) {
        logWarn("[KAIT Desktop] Failed to collect Node memoryUsage fallback.", error);
      }
    }

    return {
      pid: numericOrNull(processRef.pid),
      type: normalizeText(processRef.type || "Browser") || "Browser",
      creationTime: typeof processRef.getCreationTime === "function"
        ? numericOrNull(processRef.getCreationTime())
        : null,
      cpu: typeof processRef.getCPUUsage === "function"
        ? normalizeCpuUsage(processRef.getCPUUsage())
        : null,
      memory,
      heap: typeof processRef.getHeapStatistics === "function"
        ? normalizeHeapStatistics(processRef.getHeapStatistics())
        : null,
      systemMemory: typeof processRef.getSystemMemoryInfo === "function"
        ? normalizeSystemMemoryInfo(processRef.getSystemMemoryInfo())
        : null,
      uptimeSeconds: typeof processRef.uptime === "function"
        ? numericOrNull(processRef.uptime())
        : null,
    };
  }

  function normalizeProcessMetric(metric: any) {
    if (!metric || typeof metric !== "object") return null;
    return {
      pid: numericOrNull(metric.pid),
      type: normalizeText(metric.type) || null,
      serviceName: normalizeText(metric.serviceName) || null,
      name: normalizeText(metric.name) || null,
      creationTime: numericOrNull(metric.creationTime),
      cpu: normalizeCpuUsage(metric.cpu),
      memory: normalizeMemoryInfo(metric.memory),
      sandboxed: typeof metric.sandboxed === "boolean" ? metric.sandboxed : null,
      integrityLevel: normalizeText(metric.integrityLevel) || null,
    };
  }

  async function captureAppProcessMetrics() {
    if (!app || typeof app.getAppMetrics !== "function") {
      return [];
    }
    try {
      const metrics = await Promise.resolve(app.getAppMetrics());
      if (!Array.isArray(metrics)) return [];
      return metrics
        .map((metric: any) => normalizeProcessMetric(metric))
        .filter(Boolean);
    } catch (error) {
      logWarn("[KAIT Desktop] Failed to collect app process metrics.", error);
      return [];
    }
  }

  function captureWindowDescriptors() {
    return getBroadcastableWindows().map((win: any) => {
      const contents = win.webContents;
      const devToolsContents = contents?.devToolsWebContents || null;
      return {
        windowId: numericOrNull(win.id),
        role: normalizeText(win.__kaitRole || "window") || "window",
        visible: typeof win.isVisible === "function" ? win.isVisible() : null,
        focused: typeof win.isFocused === "function" ? win.isFocused() : null,
        minimized: typeof win.isMinimized === "function" ? win.isMinimized() : null,
        title: typeof contents?.getTitle === "function" ? contents.getTitle() : "",
        url: typeof contents?.getURL === "function" ? contents.getURL() : "",
        renderer: {
          osProcessId: typeof contents?.getOSProcessId === "function"
            ? numericOrNull(contents.getOSProcessId())
            : null,
          processId: typeof contents?.getProcessId === "function"
            ? numericOrNull(contents.getProcessId())
            : null,
          backgroundThrottling: typeof contents?.getBackgroundThrottling === "function"
            ? contents.getBackgroundThrottling()
            : null,
        },
        devTools: devToolsContents && !devToolsContents.isDestroyed?.()
          ? {
            osProcessId: typeof devToolsContents.getOSProcessId === "function"
              ? numericOrNull(devToolsContents.getOSProcessId())
              : null,
            processId: typeof devToolsContents.getProcessId === "function"
              ? numericOrNull(devToolsContents.getProcessId())
              : null,
            url: typeof devToolsContents.getURL === "function"
              ? devToolsContents.getURL()
              : "",
          }
          : null,
      };
    });
  }

  function summarizeProfilerSample(sample: any) {
    const processes = Array.isArray(sample.processes) ? sample.processes : [];
    const processCounts: Record<string, number> = {};
    const workingSetByType: Record<string, number> = {};
    let totalWorkingSetSize = 0;
    let totalPrivateBytes = 0;
    for (const metric of processes) {
      const type = normalizeText(metric?.type || "Unknown") || "Unknown";
      const workingSetSize = metric?.memory?.workingSetSize || 0;
      const privateBytes = metric?.memory?.privateBytes || 0;
      processCounts[type] = (processCounts[type] || 0) + 1;
      workingSetByType[type] = (workingSetByType[type] || 0) + workingSetSize;
      totalWorkingSetSize += workingSetSize;
      totalPrivateBytes += privateBytes;
    }

    const totalWorkingSetMb = Math.round(totalWorkingSetSize / 1024);
    const budgetExceeded = totalWorkingSetMb > resolvedMemoryBudgetMb;

    return {
      totalProcessCount: processes.length,
      processCounts,
      workingSetByType,
      totalWorkingSetSize,
      totalWorkingSetMb,
      totalPrivateBytes,
      totalPrivateMb: Math.round(totalPrivateBytes / 1024),
      memoryBudgetMb: resolvedMemoryBudgetMb,
      memoryBudgetExceeded: budgetExceeded,
      memoryBudgetHeadroomMb: resolvedMemoryBudgetMb - totalWorkingSetMb,
      mainUsedHeapSize: sample.main?.heap?.usedHeapSize || null,
      mainUsedHeapMb: sample.main?.heap?.usedHeapSize
        ? Math.round(sample.main.heap.usedHeapSize / 1024 / 1024)
        : null,
      mainPrivateBytes: sample.main?.memory?.privateBytes || null,
      mainPrivateMb: sample.main?.memory?.privateBytes
        ? Math.round(sample.main.memory.privateBytes / 1024)
        : null,
      windowCount: Array.isArray(sample.windows) ? sample.windows.length : 0,
    };
  }

  function getRecentProfilerSamples(limit = 60) {
    const resolvedLimit = positiveFiniteOrDefault(limit, 60);
    return profilerSamples.slice(-Math.min(resolvedLimit, resolvedProfilerHistoryLimit));
  }

  function getProfilerCapabilities() {
    return {
      mainHeapSnapshot: typeof processRef.takeHeapSnapshot === "function",
      rendererHeapSnapshot: getBroadcastableWindows().some(
        (win: any) => typeof win?.webContents?.takeHeapSnapshot === "function"
      ),
      optimizeRuntime: true,
    };
  }

  async function collectProfilerSample(reason = "manual") {
    const sample: any = {
      kind: "sample",
      timestamp: now(),
      isoTime: new Date(now()).toISOString(),
      reason,
      main: await captureMainProcessSnapshot(),
      processes: await captureAppProcessMetrics(),
      windows: captureWindowDescriptors(),
    };
    sample.summary = summarizeProfilerSample(sample);
    lastProfilerSample = sample;
    profilerSamples.push(sample);
    if (profilerSamples.length > resolvedProfilerHistoryLimit) {
      profilerSamples = profilerSamples.slice(-resolvedProfilerHistoryLimit);
    }
    profilerSampleCount += 1;

    if (profilerActive && profilerLogPath) {
      try {
        await appendJsonLine(profilerLogPath, sample);
      } catch (error) {
        logWarn("[KAIT Desktop] Failed to append profiler sample.", error);
      }
    }

    return sample;
  }

  function getProfilerStatePayload() {
    return {
      active: profilerActive,
      startedAt: profilerStartedAt || null,
      startedBy: profilerStartedBy,
      sampleCount: profilerSampleCount,
      sampleIntervalMs: resolvedProfilerSampleIntervalMs,
      historyLimit: resolvedProfilerHistoryLimit,
      memoryBudgetMb: resolvedMemoryBudgetMb,
      latestSample: lastProfilerSample,
      latestSummary: lastProfilerSample?.summary || null,
      recentSamples: getRecentProfilerSamples(),
      capabilities: getProfilerCapabilities(),
      profileOutputDir: profilerOutputDir,
      profilerLogPath: profilerLogPath,
      lastProfilerLogPath,
      lastHeapSnapshotPath: lastProfilerHeapSnapshotPath,
    };
  }

  function scheduleProfilerTimer() {
    if (profilerTimer) {
      clearInterval(profilerTimer);
      profilerTimer = null;
    }
    profilerTimer = setInterval(() => {
      void collectProfilerSample("interval")
        .then(() => {
          broadcastProfilerStatus({
            ...getProfilerStatePayload(),
            event: "sample",
          });
        })
        .catch((error) => {
          logWarn("[KAIT Desktop] Failed to collect interval profiler sample.", error);
        });
    }, resolvedProfilerSampleIntervalMs);
    profilerTimer.unref?.();
  }

  async function start(trigger = "manual") {
    if (interactionTraceActive) {
      return {
        success: true,
        active: true,
        alreadyRunning: true,
        startedAt: interactionTraceStartedAt,
        startedBy: interactionTraceStartedBy,
        lastTracePath: lastInteractionTracePath,
      };
    }

    await fs.promises.mkdir(traceOutputDir, { recursive: true });
    await contentTracing.startRecording({
      included_categories: traceCategories,
      recording_mode: "record-until-full",
      trace_buffer_size_in_kb: 204800,
    });

    interactionTraceActive = true;
    interactionTraceStartedAt = now();
    interactionTraceStartedBy = trigger;

    const payload = {
      active: true,
      startedAt: interactionTraceStartedAt,
      startedBy: interactionTraceStartedBy,
      traceOutputDir,
    };
    logInfo("[KAIT Desktop] Interaction trace started:", payload);
    notifyDesktop("KAIT Interaction Trace", `Started (${trigger})`);
    broadcastTraceStatus(payload);

    return {
      success: true,
      ...payload,
      lastTracePath: lastInteractionTracePath,
    };
  }

  async function stop(trigger = "manual") {
    if (!interactionTraceActive) {
      return {
        success: true,
        active: false,
        alreadyStopped: true,
        lastTracePath: lastInteractionTracePath,
        traceOutputDir,
      };
    }

    await fs.promises.mkdir(traceOutputDir, { recursive: true });
    const outputPath = buildTraceOutputPath();
    const resolvedPath = await contentTracing.stopRecording(outputPath);
    const finalPath = resolvedPath || outputPath;

    const stoppedAt = now();
    const durationMs = stoppedAt - interactionTraceStartedAt;
    interactionTraceActive = false;
    interactionTraceStartedAt = 0;
    interactionTraceStartedBy = "unknown";
    lastInteractionTracePath = finalPath;

    const payload = {
      active: false,
      stoppedAt,
      durationMs,
      stoppedBy: trigger,
      tracePath: finalPath,
      traceOutputDir,
    };
    logInfo("[KAIT Desktop] Interaction trace saved:", payload);
    notifyDesktop("KAIT Interaction Trace", `Saved (${durationMs}ms)\n${path.basename(finalPath)}`);
    broadcastTraceStatus(payload);

    return {
      success: true,
      ...payload,
    };
  }

  async function startProfiler(trigger = "manual") {
    if (profilerActive) {
      return {
        success: true,
        ...getProfilerStatePayload(),
        alreadyRunning: true,
      };
    }

    await fs.promises.mkdir(profilerOutputDir, { recursive: true });
    await fs.promises.mkdir(profilerHeapSnapshotDir, { recursive: true });

    profilerActive = true;
    profilerStartedAt = now();
    profilerStartedBy = trigger;
    profilerLogPath = buildProfilerOutputPath();
    lastProfilerLogPath = profilerLogPath;
    profilerSamples = [];
    profilerSampleCount = 0;
    lastProfilerSample = null;

    await appendJsonLine(profilerLogPath, {
      kind: "header",
      startedAt: profilerStartedAt,
      startedBy: trigger,
      sampleIntervalMs: resolvedProfilerSampleIntervalMs,
      historyLimit: resolvedProfilerHistoryLimit,
      memoryBudgetMb: resolvedMemoryBudgetMb,
      appVersion: typeof app.getVersion === "function" ? app.getVersion() : null,
    });

    await collectProfilerSample("start");
    scheduleProfilerTimer();

    const payload = {
      ...getProfilerStatePayload(),
      event: "started",
    };
    logInfo("[KAIT Desktop] Performance profiler started:", payload);
    notifyDesktop("KAIT Performance Profiler", `Started (${trigger})`);
    broadcastProfilerStatus(payload);
    return { success: true, ...payload };
  }

  async function stopProfiler(trigger = "manual") {
    if (!profilerActive) {
      return {
        success: true,
        ...getProfilerStatePayload(),
        alreadyStopped: true,
      };
    }

    if (profilerTimer) {
      clearInterval(profilerTimer);
      profilerTimer = null;
    }

    await appendJsonLine(profilerLogPath, {
      kind: "footer",
      stoppedAt: now(),
      stoppedBy: trigger,
      sampleCount: profilerSampleCount,
    });

    const stoppedAt = now();
    const durationMs = stoppedAt - profilerStartedAt;
    profilerActive = false;
    profilerStartedAt = 0;
    profilerStartedBy = "unknown";
    profilerLogPath = null;

    const payload = {
      ...getProfilerStatePayload(),
      event: "stopped",
      stoppedAt,
      stoppedBy: trigger,
      durationMs,
    };
    logInfo("[KAIT Desktop] Performance profiler stopped:", payload);
    notifyDesktop("KAIT Performance Profiler", `Saved (${durationMs}ms)`);
    broadcastProfilerStatus(payload);
    return { success: true, ...payload };
  }

  async function snapshotProfiler(reason = "manual") {
    const sample = await collectProfilerSample(reason);
    const payload = {
      success: true,
      sample,
      ...getProfilerStatePayload(),
    };
    broadcastProfilerStatus({
      ...getProfilerStatePayload(),
      event: "snapshot",
    });
    return payload;
  }

  function getStatus() {
    return {
      success: true,
      active: interactionTraceActive,
      startedAt: interactionTraceStartedAt || null,
      startedBy: interactionTraceStartedBy,
      lastTracePath: lastInteractionTracePath,
      traceOutputDir,
    };
  }

  function getProfilerStatus() {
    return {
      success: true,
      ...getProfilerStatePayload(),
    };
  }

  async function openTraceDir() {
    await fs.promises.mkdir(traceOutputDir, { recursive: true });
    await shell.openPath(traceOutputDir);
    return { success: true, path: traceOutputDir };
  }

  async function openProfilerDir() {
    await fs.promises.mkdir(profilerOutputDir, { recursive: true });
    await shell.openPath(profilerOutputDir);
    return { success: true, path: profilerOutputDir };
  }

  async function openLastTrace() {
    if (!lastInteractionTracePath) {
      return { success: false, error: "No trace file captured yet." };
    }
    await shell.showItemInFolder(lastInteractionTracePath);
    return { success: true, path: lastInteractionTracePath };
  }

  function resolveHeapSnapshotTarget(target: any) {
    const normalizedTarget = normalizeText(target || "main").toLowerCase();
    if (!normalizedTarget || normalizedTarget === "main") {
      return {
        label: "main",
        capture(filePath: any) {
          if (typeof processRef.takeHeapSnapshot !== "function") {
            throw new Error("Main process heap snapshots are not supported in this runtime.");
          }
          const created = processRef.takeHeapSnapshot(filePath);
          if (created !== true) {
            throw new Error("Main process heap snapshot capture failed.");
          }
        },
      };
    }

    const targetWindowId = Number(normalizedTarget.replace(/^window:/, ""));
    if (!Number.isInteger(targetWindowId) || targetWindowId <= 0) {
      throw new Error("Heap snapshot target must be 'main' or a numeric window id.");
    }

    const targetWindow = getBroadcastableWindows().find((win: any) => win.id === targetWindowId);
    if (!targetWindow || targetWindow.isDestroyed?.()) {
      throw new Error(`Window ${targetWindowId} is not available.`);
    }

    const targetContents = targetWindow.webContents;
    if (!targetContents || typeof targetContents.takeHeapSnapshot !== "function") {
      throw new Error(`Window ${targetWindowId} does not support renderer heap snapshots.`);
    }

    return {
      label: `window-${targetWindowId}`,
      async capture(filePath: any) {
        await targetContents.takeHeapSnapshot(filePath);
      },
    };
  }

  async function captureHeapSnapshot(target = "main") {
    await fs.promises.mkdir(profilerHeapSnapshotDir, { recursive: true });
    const resolvedTarget = resolveHeapSnapshotTarget(target);
    const filePath = buildHeapSnapshotPath(resolvedTarget.label);
    await Promise.resolve(resolvedTarget.capture(filePath));
    lastProfilerHeapSnapshotPath = filePath;

    const payload = {
      success: true,
      target: resolvedTarget.label,
      path: filePath,
      capturedAt: now(),
    };
    broadcastProfilerStatus({
      ...getProfilerStatePayload(),
      event: "heap-snapshot",
      lastHeapSnapshotPath: filePath,
    });
    return payload;
  }

  async function optimizeRuntime(trigger = "manual") {
    const beforeSample = await collectProfilerSample(`optimize:${trigger}:before`);
    let windowsChecked = 0;
    let devToolsClosed = 0;
    let hiddenWindowsThrottled = 0;

    for (const win of getBroadcastableWindows()) {
      const contents = win?.webContents;
      if (!contents) continue;
      windowsChecked += 1;

      try {
        if (typeof contents.isDevToolsOpened === "function" && contents.isDevToolsOpened()) {
          if (typeof contents.closeDevTools === "function") {
            contents.closeDevTools();
            devToolsClosed += 1;
          }
        }
      } catch (error) {
        logWarn("[KAIT Desktop] Failed to close DevTools during runtime optimization.", error);
      }

      try {
        const hidden = typeof win.isVisible === "function" ? !win.isVisible() : false;
        if (hidden && typeof contents.setBackgroundThrottling === "function") {
          contents.setBackgroundThrottling(true);
          hiddenWindowsThrottled += 1;
        }
      } catch (error) {
        logWarn("[KAIT Desktop] Failed to update background throttling during runtime optimization.", error);
      }
    }

    const afterSample = await collectProfilerSample(`optimize:${trigger}:after`);
    const payload = {
      success: true,
      trigger,
      windowsChecked,
      devToolsClosed,
      hiddenWindowsThrottled,
      beforeSample,
      afterSample,
      memoryBudgetMb: resolvedMemoryBudgetMb,
      memoryBudgetExceededBefore: beforeSample.summary?.memoryBudgetExceeded === true,
      memoryBudgetExceededAfter: afterSample.summary?.memoryBudgetExceeded === true,
      memoryBudgetHeadroomMbAfter: afterSample.summary?.memoryBudgetHeadroomMb ?? null,
      optimizationApplied: devToolsClosed > 0 || hiddenWindowsThrottled > 0,
      notes: [
        devToolsClosed > 0 ? `Closed ${devToolsClosed} open DevTools instance(s).` : null,
        hiddenWindowsThrottled > 0
          ? `Enabled background throttling for ${hiddenWindowsThrottled} hidden window(s).`
          : null,
      ].filter(Boolean),
    };
    broadcastProfilerStatus({
      ...getProfilerStatePayload(),
      event: "optimized",
      optimizationResult: payload,
    });
    return payload;
  }

  function flushOnQuit() {
    if (profilerTimer) {
      clearInterval(profilerTimer);
      profilerTimer = null;
    }

    if (!interactionTraceActive) return null;

    const emergencyPath = path.join(traceOutputDir, `interaction-trace-emergency-${now()}.json`);
    contentTracing.stopRecording(emergencyPath).catch((error: any) => {
      logWarn("[KAIT Desktop] Failed to flush active trace during quit:", error?.message || error);
    });
    interactionTraceActive = false;
    return emergencyPath;
  }

  function registerIpcHandlers(ipcMain: any, channels = TRACE_IPC_CHANNELS) {
    ipcMain.handle(channels.start, async () => {
      try {
        return await start("ipc:start");
      } catch (error) {
        logError("[KAIT Desktop] performance-trace-start failed:", error);
        return { success: false, error: error instanceof Error ? error.message : String(error) };
      }
    });

    ipcMain.handle(channels.stop, async () => {
      try {
        return await stop("ipc:stop");
      } catch (error) {
        logError("[KAIT Desktop] performance-trace-stop failed:", error);
        return { success: false, error: error instanceof Error ? error.message : String(error) };
      }
    });

    ipcMain.handle(channels.toggle, async () => {
      try {
        return await toggle("ipc:toggle");
      } catch (error) {
        logError("[KAIT Desktop] performance-trace-toggle failed:", error);
        return { success: false, error: error instanceof Error ? error.message : String(error) };
      }
    });

    ipcMain.handle(channels.status, async () => getStatus());

    ipcMain.handle(channels.openDir, async () => {
      try {
        return await openTraceDir();
      } catch (error) {
        logError("[KAIT Desktop] performance-trace-open-dir failed:", error);
        return { success: false, error: error instanceof Error ? error.message : String(error) };
      }
    });

    ipcMain.handle(channels.openLast, async () => {
      try {
        return await openLastTrace();
      } catch (error) {
        logError("[KAIT Desktop] performance-trace-open-last failed:", error);
        return { success: false, error: error instanceof Error ? error.message : String(error) };
      }
    });

    ipcMain.handle(channels.profilerStart, async () => {
      try {
        return await startProfiler("ipc:profiler-start");
      } catch (error) {
        logError("[KAIT Desktop] performance-profiler-start failed:", error);
        return { success: false, error: error instanceof Error ? error.message : String(error) };
      }
    });

    ipcMain.handle(channels.profilerStop, async () => {
      try {
        return await stopProfiler("ipc:profiler-stop");
      } catch (error) {
        logError("[KAIT Desktop] performance-profiler-stop failed:", error);
        return { success: false, error: error instanceof Error ? error.message : String(error) };
      }
    });

    ipcMain.handle(channels.profilerStatus, async () => getProfilerStatus());

    ipcMain.handle(channels.profilerSnapshot, async () => {
      try {
        return await snapshotProfiler("ipc:profiler-snapshot");
      } catch (error) {
        logError("[KAIT Desktop] performance-profiler-snapshot failed:", error);
        return { success: false, error: error instanceof Error ? error.message : String(error) };
      }
    });

    ipcMain.handle(channels.profilerOpenDir, async () => {
      try {
        return await openProfilerDir();
      } catch (error) {
        logError("[KAIT Desktop] performance-profiler-open-dir failed:", error);
        return { success: false, error: error instanceof Error ? error.message : String(error) };
      }
    });

    ipcMain.handle(channels.profilerCaptureHeapSnapshot, async (_event: any, target = "main") => {
      try {
        return await captureHeapSnapshot(target);
      } catch (error) {
        logError("[KAIT Desktop] performance-profiler-capture-heap-snapshot failed:", error);
        return { success: false, error: error instanceof Error ? error.message : String(error) };
      }
    });

    ipcMain.handle(channels.profilerOptimizeRuntime, async () => {
      try {
        return await optimizeRuntime("ipc:profiler-optimize-runtime");
      } catch (error) {
        logError("[KAIT Desktop] performance-profiler-optimize-runtime failed:", error);
        return { success: false, error: error instanceof Error ? error.message : String(error) };
      }
    });
  }

  async function toggle(trigger = "shortcut") {
    if (interactionTraceActive) {
      return stop(trigger);
    }
    return start(trigger);
  }

  return {
    captureHeapSnapshot,
    flushOnQuit,
    getOutputDir: () => traceOutputDir,
    getProfilerOutputDir: () => profilerOutputDir,
    getProfilerStatus,
    getStatus,
    openLastTrace,
    openProfilerDir,
    openTraceDir,
    optimizeRuntime,
    registerIpcHandlers,
    snapshotProfiler,
    start,
    startProfiler,
    stop,
    stopProfiler,
    toggle,
  };
}

module.exports = {
  DEFAULT_PROFILER_HISTORY_LIMIT,
  DEFAULT_PROFILER_SAMPLE_INTERVAL_MS,
  DEFAULT_TRACE_CATEGORIES,
  createDesktopTraceService,
  nowIsoSafe,
};
