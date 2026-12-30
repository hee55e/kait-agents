const CAPTURE_READINESS_SCRIPT = `
(function() {
  try {
    return {
      url: window.location.href,
      documentReadyState: document.readyState || "",
      pendingImageCount: Array.from(document.images || []).filter((image) => !image.complete).length,
      scrollX: window.scrollX || window.pageXOffset || document.documentElement.scrollLeft || 0,
      scrollY: window.scrollY || window.pageYOffset || document.documentElement.scrollTop || 0,
    };
  } catch (error) {
    return {
      error: String(error),
      url: window.location.href,
    };
  }
})()
`;

type CaptureReadinessSample = {
  url: string;
  documentReadyState: string;
  pendingImageCount: number;
  scrollX: number;
  scrollY: number;
};

type CaptureWaitOptions = {
  maxWaitMs?: number;
  settleMs?: number;
  sleep?: (ms: number) => Promise<void>;
};

function toNumber(value: any, fallback = 0) {
  const normalized = Number(value);
  return Number.isFinite(normalized) ? normalized : fallback;
}

function toText(value: any) {
  if (typeof value === "string") return value;
  if (value == null) return "";
  return String(value);
}

function defaultSleep(ms: any) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function extractCaptureReadinessSample(state: any): CaptureReadinessSample | null {
  if (!state || typeof state !== "object") return null;

  return {
    url: toText(state.url).trim(),
    documentReadyState: toText(state.documentReadyState).trim().toLowerCase(),
    pendingImageCount: Math.max(0, toNumber(state.pendingImageCount)),
    scrollX: toNumber(state.scrollX),
    scrollY: toNumber(state.scrollY),
  };
}

function isCaptureReadinessReady(sample: CaptureReadinessSample | null | undefined): boolean {
  if (!sample) return false;
  if (!sample.url) return false;
  if (sample.documentReadyState === "loading") return false;
  return sample.pendingImageCount === 0;
}

function isCaptureReadinessStable(
  previous: CaptureReadinessSample | null | undefined,
  next: CaptureReadinessSample | null | undefined
): boolean {
  if (!previous || !next) return false;
  return (
    previous.url === next.url &&
    previous.documentReadyState === next.documentReadyState &&
    previous.pendingImageCount === next.pendingImageCount &&
    previous.scrollX === next.scrollX &&
    previous.scrollY === next.scrollY
  );
}

async function readContentsCaptureState(contents: any) {
  if (!contents || typeof contents.executeJavaScript !== "function") return null;
  try {
    return await contents.executeJavaScript(CAPTURE_READINESS_SCRIPT, true);
  } catch {
    return null;
  }
}

async function waitForStableCapture(contents: any, options: CaptureWaitOptions = {}) {
  if (!contents || typeof contents.executeJavaScript !== "function") return null;

  const maxWaitMs = Number.isFinite(options.maxWaitMs) ? Number(options.maxWaitMs) : 900;
  const settleMs = Number.isFinite(options.settleMs) ? Number(options.settleMs) : 80;
  const sleep = typeof options.sleep === "function" ? options.sleep : defaultSleep;
  const startedAt = Date.now();

  let latestState = await readContentsCaptureState(contents);
  let latestSample = extractCaptureReadinessSample(latestState);

  while (Date.now() - startedAt < maxWaitMs) {
    if (isCaptureReadinessReady(latestSample)) {
      await sleep(settleMs);
      const nextState = await readContentsCaptureState(contents);
      const nextSample = extractCaptureReadinessSample(nextState);
      if (isCaptureReadinessReady(nextSample) && isCaptureReadinessStable(latestSample, nextSample)) {
        return nextState;
      }
      latestState = nextState;
      latestSample = nextSample;
      continue;
    }

    await sleep(settleMs);
    latestState = await readContentsCaptureState(contents);
    latestSample = extractCaptureReadinessSample(latestState);
  }

  return latestState;
}

async function capturePageWhenReady(contents: any, options: CaptureWaitOptions = {}) {
  if (!contents || typeof contents.capturePage !== "function") {
    throw new Error("capturePage is not available");
  }

  if (typeof contents.executeJavaScript === "function") {
    try {
      await waitForStableCapture(contents, options);
    } catch {}
  }

  return contents.capturePage();
}

module.exports = {
  CAPTURE_READINESS_SCRIPT,
  capturePageWhenReady,
  extractCaptureReadinessSample,
  isCaptureReadinessReady,
  isCaptureReadinessStable,
  waitForStableCapture,
};
