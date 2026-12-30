type DesktopRuntimePolicy = {
  keepBackgroundActive: boolean;
  backgroundThrottling: boolean;
  disableBackgroundTimerThrottling: boolean;
  disableRendererBackgrounding: boolean;
  disableNativeWindowOcclusion: boolean;
  openDevToolsInDev: boolean;
  autoStartProfiler: boolean;
  lowMemoryMode: boolean;
  memoryBudgetMb: number;
  profilerSampleIntervalMs: number;
  maxChatWindows: number;
  startContentBlockingRuntime: boolean;
  startPageTranslationRuntime: boolean;
};

function envFlagEnabled(value: any, defaultValue = false) {
  if (value === undefined || value === null || value === "") return defaultValue;
  const normalized = String(value).trim().toLowerCase();
  return ["1", "true", "yes", "y", "on"].includes(normalized);
}

function envPositiveInt(value: any, defaultValue: number) {
  const parsed = Number.parseInt(String(value ?? ""), 10);
  if (!Number.isFinite(parsed) || parsed <= 0) return defaultValue;
  return parsed;
}

function resolveDesktopRuntimePolicy(
  env: Record<string, string | undefined> = process.env
): DesktopRuntimePolicy {
  const keepBackgroundActive = envFlagEnabled(
    env["KAIT_DESKTOP_KEEP_BACKGROUND_ACTIVE"],
    false
  );

  const lowMemoryMode = envFlagEnabled(env["KAIT_DESKTOP_LOW_MEMORY_MODE"], false);

  return {
    keepBackgroundActive,
    backgroundThrottling: !keepBackgroundActive,
    disableBackgroundTimerThrottling: keepBackgroundActive,
    disableRendererBackgrounding: keepBackgroundActive,
    disableNativeWindowOcclusion: keepBackgroundActive,
    openDevToolsInDev: envFlagEnabled(env["KAIT_DESKTOP_DEVTOOLS"], false),
    autoStartProfiler: envFlagEnabled(env["KAIT_DESKTOP_AUTO_START_PROFILER"], false),
    lowMemoryMode,
    memoryBudgetMb: envPositiveInt(env["KAIT_DESKTOP_MEMORY_BUDGET_MB"], lowMemoryMode ? 1200 : 1800),
    profilerSampleIntervalMs: envPositiveInt(env["KAIT_DESKTOP_PROFILER_SAMPLE_INTERVAL_MS"], lowMemoryMode ? 10_000 : 15_000),
    maxChatWindows: envPositiveInt(env["KAIT_DESKTOP_MAX_CHAT_WINDOWS"], lowMemoryMode ? 1 : 3),
    startContentBlockingRuntime: envFlagEnabled(env["KAIT_DESKTOP_CONTENT_BLOCKING_RUNTIME"], !lowMemoryMode),
    startPageTranslationRuntime: envFlagEnabled(env["KAIT_DESKTOP_PAGE_TRANSLATION_RUNTIME"], !lowMemoryMode),
  };
}

module.exports = {
  envFlagEnabled,
  envPositiveInt,
  resolveDesktopRuntimePolicy,
};
