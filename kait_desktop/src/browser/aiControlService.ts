import { createProtectedOwnerOtp, type ProtectedOtpAdmission } from "./protectedOwnerOtp";
const fs = require("fs");
const os = require("os");
const path = require("path");

const { capturePageWhenReady, waitForStableCapture } = require("./captureReadiness");
const { AI_BROWSER_IPC_CHANNELS } = require("./ipcChannels");

const { applyVisibleBrowserPageCompatibility } = require("./pageCompatibility");
const { createAutomationFeatures, dispatchAutomationFeature } = require("./automationFeatures");
const { createFrameContexts, parseFrameSpec, cdpKeyDefinition, cdpModifierMask } = require("./frameContexts");
const {
  FILE_CHOOSER_GUARD_KEY,
  FILE_CHOOSER_LIMITS,
  GUARD_REASON_ARM_FAILED,
  GUARD_REASON_CDP_UNAVAILABLE,
  GUARD_REASON_ON,
  GUARD_STATE_ARMED,
  REGISTER_ELEMENT_TOKEN_FUNCTION,
  buildUploadChooserTargetScript,
  createFileChooserGuard,
  dropFilesAtPoint,
  fileChooserGuardState,
  fileChooserReport,
  fillFileInputObject,
  outOfProcessFrameChain,
} = require("./fileChooserGuard");
const {
  createAiContextMenuClaims,
  contextMenuOpensOnMouseUp,
  keyOpensContextMenu,
  mouseButtonOpensContextMenu,
} = require("./aiContextMenuClaims");
import type { AiContextMenuClaim, AiContextMenuClaims } from "./aiContextMenuClaims";

type LoggerLike = {
  info?: (...args: any[]) => void;
  log?: (...args: any[]) => void;
  debug?: (...args: any[]) => void;
  warn?: (...args: any[]) => void;
  error?: (...args: any[]) => void;
};

type AIBrowserControlOptions = {
  electronWebContents: any;
  capturePageWhenReadyImpl?: typeof capturePageWhenReady;
  waitForStableCaptureImpl?: typeof waitForStableCapture;

  applyVisibleBrowserPageCompatibilityImpl?: typeof applyVisibleBrowserPageCompatibility;
  logger?: LoggerLike;
  aiViewport?: any;
  clipboard?: any;
  ClipboardItem?: any;
  nativeImage?: any;
  /** process.platform by default; decides when a right button opens the menu and middle-click autoscroll. */
  platform?: string;
  /** Shared with webContentsService (main.ts), which must not show a menu AI input asked for. */
  /** Trusted main composition only. Unset: no protected OTP lease can be armed. */
  protectedOwnerOtpOrigin?: string;
  contextMenuClaims?: AiContextMenuClaims;
};

type RegisterHostOptions = {
  guestContentsId?: any;
};

/** What a verified pointer dispatch reports. dispatchVerification is the probe evidence (its shape varies by path). */
type MouseDispatchResult = {
  success: boolean;
  error?: string;
  error_code?: string;
  reason?: string;
  sideEffectStarted?: boolean | null;
  autoscrollSuspected?: boolean;
  recovery?: Record<string, unknown>;
  verificationUnavailable?: boolean;
  dispatchMethod?: string;
  dispatchVerification?: any;
};

type AIBrowserViewportPreset = {
  name: string;
  width: number;
  height: number;
  // Set when a fixed preset could not be honored because the guest rendered at a
  // different CSS size; width/height then carry the size the page actually used.
  requested_width?: number;
  requested_height?: number;
  preset_honored?: boolean;
};
type AIBrowserViewportProfileMode = "fixed" | "responsive";
type AIBrowserViewportProfile = {
  mode: AIBrowserViewportProfileMode;
  preset: string;
  ai_viewport_css_px?: { width: number; height: number };
  page_viewport_css_px?: { width: number; height: number };
};

const DEFAULT_AI_BROWSER_VIEWPORT: AIBrowserViewportPreset = { name: "1280x720", width: 1280, height: 720 };
const AI_BROWSER_VIEWPORT_PRESETS: readonly AIBrowserViewportPreset[] = Object.freeze([
  DEFAULT_AI_BROWSER_VIEWPORT,
  { name: "1024x768", width: 1024, height: 768 },
  { name: "1440x900", width: 1440, height: 900 },
  { name: "1920x1080", width: 1920, height: 1080 },
]);

function positiveInteger(value: any) {
  const numberValue = Number(value);
  return Number.isFinite(numberValue) && numberValue > 0 ? Math.round(numberValue) : null;
}

function viewportPresetName(width: number, height: number) {
  return `${Math.round(width)}x${Math.round(height)}`;
}

function resolveAIBrowserViewport(value: any = process.env["KAIT_AI_BROWSER_VIEWPORT"]) {
  const raw = typeof value === "string" ? value.trim().toLowerCase() : "";
  const objectWidth = value && typeof value === "object" ? Number(value.width) : NaN;
  const objectHeight = value && typeof value === "object" ? Number(value.height) : NaN;
  const objectName = value && typeof value === "object" ? String(value.name || value.preset || "").trim().toLowerCase() : "";

  for (const preset of AI_BROWSER_VIEWPORT_PRESETS) {
    if (raw && (raw === preset.name || raw === `${preset.width}x${preset.height}` || raw === `${preset.width}×${preset.height}`)) {
      return preset;
    }
    if (objectName && objectName === preset.name) {
      return preset;
    }
    if (objectWidth === preset.width && objectHeight === preset.height) {
      return preset;
    }
  }
  const customWidth = positiveInteger(objectWidth);
  const customHeight = positiveInteger(objectHeight);
  if (customWidth && customHeight) {
    return { name: objectName || viewportPresetName(customWidth, customHeight), width: customWidth, height: customHeight };
  }
  return DEFAULT_AI_BROWSER_VIEWPORT;
}

function normalizeAIBrowserViewportProfile(value: any, fallbackViewport = DEFAULT_AI_BROWSER_VIEWPORT): AIBrowserViewportProfile {
  const source = value && typeof value === "object" ? value : {};
  const modeText = normalizeText(source.mode || source.viewport_profile_mode || source.profileMode).toLowerCase();
  const mode: AIBrowserViewportProfileMode = ["responsive", "auto", "dynamic"].includes(modeText) ? "responsive" : "fixed";
  if (mode === "responsive") {
    return { mode: "responsive", preset: normalizeText(source.preset) || "responsive" };
  }
  const aiSource = source.ai_viewport_css_px && typeof source.ai_viewport_css_px === "object" ? source.ai_viewport_css_px : source.aiViewport || {};
  const pageSource = source.page_viewport_css_px && typeof source.page_viewport_css_px === "object" ? source.page_viewport_css_px : source.pageViewport || {};
  const width = positiveInteger(aiSource.width ?? source.width) || fallbackViewport.width;
  const height = positiveInteger(aiSource.height ?? source.height) || fallbackViewport.height;
  const pageWidth = positiveInteger(pageSource.width) || width;
  const pageHeight = positiveInteger(pageSource.height) || height;
  const preset = normalizeText(source.preset) || viewportPresetName(width, height);
  return {
    mode: "fixed",
    preset,
    ai_viewport_css_px: { width, height },
    page_viewport_css_px: { width: pageWidth, height: pageHeight },
  };
}

function resolveViewportForProfile(profile: AIBrowserViewportProfile, inputViewport: any = {}, fallbackViewport = DEFAULT_AI_BROWSER_VIEWPORT): AIBrowserViewportPreset {
  if (profile.mode === "responsive") {
    const width = positiveInteger(inputViewport?.width) || fallbackViewport.width;
    const height = positiveInteger(inputViewport?.height) || fallbackViewport.height;
    return { name: "responsive", width, height };
  }
  const fixed = profile.ai_viewport_css_px || { width: fallbackViewport.width, height: fallbackViewport.height };
  const presetName = profile.preset || viewportPresetName(fixed.width, fixed.height);
  // A configured preset cannot widen a window that actually renders narrower: the page
  // lays out at the guest's real CSS size. Reporting the preset as the AI viewport made
  // screenshot pixels and click coordinates disagree (measured 2026-12-02: the page
  // rendered 836x756 while the preset claimed 1280x720, and a click sent as
  // ai_browser_viewport_css_px (505,658) landed on cell-11-7 instead of cell-10-11 —
  // a 0.653x shift). Report the size the page actually rendered at, so the screenshot
  // is 1:1 and a pixel read from it hits the same element.
  const actualWidth = positiveInteger(inputViewport?.width);
  const actualHeight = positiveInteger(inputViewport?.height);
  if (actualWidth && actualHeight && (actualWidth !== fixed.width || actualHeight !== fixed.height)) {
    return {
      name: presetName,
      width: actualWidth,
      height: actualHeight,
      requested_width: fixed.width,
      requested_height: fixed.height,
      preset_honored: false,
    };
  }
  return { name: presetName, width: fixed.width, height: fixed.height, preset_honored: true };
}

function buildViewportProfilePayload(profile: AIBrowserViewportProfile, inputViewport: any = {}, aiViewport = DEFAULT_AI_BROWSER_VIEWPORT) {
  const inputSize = {
    width: Number(inputViewport?.width) || 0,
    height: Number(inputViewport?.height) || 0,
  };
  const aiSize = { width: aiViewport.width, height: aiViewport.height };
  const pageSize = profile.mode === "fixed" && profile.page_viewport_css_px ? profile.page_viewport_css_px : aiSize;
  const inputMatchesAiViewport = inputSize.width === aiSize.width && inputSize.height === aiSize.height;
  const requestedWidth = positiveInteger(aiViewport.requested_width);
  const requestedHeight = positiveInteger(aiViewport.requested_height);
  return {
    mode: profile.mode,
    preset: profile.mode === "responsive" ? "responsive" : (profile.preset || aiViewport.name),
    // Keep the configured preset visible while reporting the real render size above,
    // so a caller can tell "the preset was honored" from "the window is smaller".
    requested_ai_viewport_css_px: requestedWidth && requestedHeight ? { width: requestedWidth, height: requestedHeight } : aiSize,
    preset_honored: aiViewport.preset_honored !== false,
    ai_viewport_css_px: aiSize,
    page_viewport_css_px: pageSize,
    input_viewport_css_px: inputSize,
    coordinate_system: "ai_browser_viewport_css_px",
    unit: "css_px",
    origin: "top_left",
    device_scale_factor: 1,
    browser_zoom_factor: 1,
    is_1_to_1: inputMatchesAiViewport,
    image_is_1_to_1_with_ai_viewport: true,
    input_matches_ai_viewport: inputMatchesAiViewport,
    image_to_input_scale_x: aiSize.width > 0 ? inputSize.width / aiSize.width : 1,
    image_to_input_scale_y: aiSize.height > 0 ? inputSize.height / aiSize.height : 1,
    available_modes: ["fixed", "responsive"],
    available_presets: AI_BROWSER_VIEWPORT_PRESETS.map((preset) => ({ ...preset })),
  };
}

function aiViewportCoordinateSpace(aiViewport = DEFAULT_AI_BROWSER_VIEWPORT, viewportProfile: any = null) {
  return {
    coordinate_system: "ai_browser_viewport_css_px",
    unit: "css_px",
    origin: "top_left",
    viewport_width: aiViewport.width,
    viewport_height: aiViewport.height,
    width: aiViewport.width,
    height: aiViewport.height,
    device_scale_factor: 1,
    browser_zoom_factor: 1,
    screenshot_width: aiViewport.width,
    screenshot_height: aiViewport.height,
    viewport_profile_mode: viewportProfile?.mode || "fixed",
    viewport_profile_preset: viewportProfile?.preset || aiViewport.name,
    is_1_to_1: true,
    image_is_1_to_1_with_ai_viewport: true,
  };
}

function normalizeText(value: any) {
  return String(value ?? "").trim();
}

function sleep(ms: any) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}


function sanitizeDownloadFilename(value: any, fallback = "download") {
  const normalized = normalizeText(value) || fallback;
  const basename = normalized.replace(/\\/g, "/").split("/").pop() || fallback;
  const safe = basename
    .replace(/[<>:"/\\|?*\x00-\x1F]/g, "_")
    .replace(/[\s.]+$/g, "")
    .slice(0, 180)
    .trim();
  return safe || fallback;
}

function safePathSegment(value: any, fallback = "browser-session") {
  const safe = normalizeText(value)
    .replace(/[^a-zA-Z0-9._-]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 120);
  return safe || fallback;
}

function controlledBrowserDownloadDir(viewportId: any) {
  const root = normalizeText(process.env["KAIT_BROWSER_DOWNLOAD_DIR"])
    || path.join(process.cwd ? process.cwd() : os.tmpdir(), ".kait-runtime", "browser", "downloads");
  const dir = path.join(root, safePathSegment(viewportId));
  fs.mkdirSync(dir, { recursive: true });
  return dir;
}

function filenameWithItemExtension(requestedName: any, itemFilename: any, fallback = "download") {
  const requested = sanitizeDownloadFilename(requestedName, "");
  const itemName = sanitizeDownloadFilename(itemFilename, fallback);
  if (!requested) return itemName;
  if (path.extname(requested)) return requested;
  const itemExt = path.extname(itemName);
  return itemExt ? `${requested}${itemExt}` : requested;
}

function uniqueDownloadPathSync(directory: string, filename: string, overwrite = false) {
  const safeFilename = sanitizeDownloadFilename(filename, "download");
  const initial = path.join(directory, safeFilename);
  if (overwrite || !fs.existsSync(initial)) return initial;
  const ext = path.extname(safeFilename);
  const stem = path.basename(safeFilename, ext);
  for (let index = 1; index < 10000; index += 1) {
    const candidate = path.join(directory, `${stem}-${index}${ext}`);
    if (!fs.existsSync(candidate)) return candidate;
  }
  return path.join(directory, `${stem}-${Date.now()}${ext}`);
}

function readDownloadItemText(item: any, methodName: string) {
  const value = safeInvoke(item, methodName);
  return normalizeText(value);
}

function readDownloadItemNumber(item: any, methodName: string) {
  const value = safeInvoke(item, methodName);
  const numberValue = Number(value);
  return Number.isFinite(numberValue) ? numberValue : null;
}

function isNavigationAbortError(error: any) {
  const code = normalizeText(error?.code).toUpperCase();
  const message = normalizeText(error?.message || error);
  const errno = Number(error?.errno);
  return errno === -3 || code === "ERR_ABORTED" || /ERR_ABORTED|\(-3\)/i.test(message);
}

function isTranslationRuntimeUnavailableError(error: any) {
  const message = normalizeText(error?.message || error);
  return /TWP page runtime did not initialize in time/i.test(message);
}

function encodeCapturedImage(image: any, preferredFormat: string = "") {
  if (!image) {
    return null;
  }
  // A live view sends many frames, so it asks for JPEG explicitly. Honouring the request
  // matters: a full-window PNG every half second is not a stream a phone can carry, and a
  // silently substituted format would look like a working feature that is unusable.
  const wantsJpeg = normalizeText(preferredFormat).toLowerCase() === "jpeg";
  if (wantsJpeg && typeof image.toJPEG === "function") {
    const jpeg = image.toJPEG(55);
    if (jpeg && jpeg.length > 0) {
      return { base64: jpeg.toString("base64"), mimeType: "image/jpeg" };
    }
  }
  if (typeof image.toPNG === "function") {
    const png = image.toPNG();
    if (png && png.length > 0) {
      return { base64: png.toString("base64"), mimeType: "image/png" };
    }
  }
  if (typeof image.toJPEG === "function") {
    const jpeg = image.toJPEG(80);
    if (jpeg && jpeg.length > 0) {
      return { base64: jpeg.toString("base64"), mimeType: "image/jpeg" };
    }
  }
  return null;
}

function imageSize(image: any) {
  if (!image || typeof image.getSize !== "function") {
    return { width: 0, height: 0 };
  }
  const size = image.getSize();
  return {
    width: Number(size?.width) || 0,
    height: Number(size?.height) || 0,
  };
}

function hasNonEmptyCapturedImage(image: any) {
  const size = imageSize(image);
  if (size.width <= 0 || size.height <= 0) {
    return false;
  }
  return Boolean(encodeCapturedImage(image));
}

function resizeImageForAIBrowserViewport(image: any, aiViewport = DEFAULT_AI_BROWSER_VIEWPORT) {
  if (!image || typeof image.resize !== "function") {
    return image;
  }
  try {
    const resized = image.resize({
      width: aiViewport.width,
      height: aiViewport.height,
      quality: "best",
    });
    return hasNonEmptyCapturedImage(resized) ? resized : image;
  } catch {
    return image;
  }
}

function boundedPositiveInteger(value: any, fallback: number, min: number, max: number) {
  const normalized = positiveInteger(value);
  if (!normalized) {
    return fallback;
  }
  return Math.min(max, Math.max(min, normalized));
}

const SCREENSHOT_DEFAULT_TOTAL_TIMEOUT_MS = 10000;
const SCREENSHOT_MAX_TOTAL_TIMEOUT_MS = 60000;
const SCREENSHOT_DEFAULT_MIN_STAGE_TIMEOUT_MS = 1500;
const SCREENSHOT_DEFAULT_MAX_STAGE_TIMEOUT_MS = 5000;
const AI_BROWSER_VIEWPORT_ENVIRONMENT_TIMEOUT_MS = 250;
// A JavaScript dialog pauses its page's thread until it is answered. These commands never
// run on that thread (the dialog answer itself, and state read from the browser process and
// the host), so they keep working while a dialog is open; every other guest command would
// either stall on the paused page or queue input the page replays once the dialog closes.
const AI_BROWSER_COMMANDS_UNAFFECTED_BY_DIALOGS = new Set(["DialogAccept", "DialogDismiss", "GetState", "ListTargets"]);
// An armed dialog answer is spent by the next page action the AI asked for, and only by these commands.
// Everything else is deliberately left alone: the backend reads the page on its own before an action
// (get_state plus an Execute readiness script, and a pointer-aim mousemove before a targeted click), so a
// command it can issue by itself must never spend the answer. Navigation commands are out for a second
// reason as well - they return as soon as the guest accepts the navigation, so the beforeunload they raise
// arrives after the result and the armed answer still has to be there.
const AI_BROWSER_PAGE_ACTIONS_THAT_SPEND_A_DIALOG_ANSWER = new Set(["Click", "ClickAndCollectDownload", "Key", "RawInput", "Scroll", "Type"]);
// Every other guest command runs with file chooser interception on (fileChooserGuard.ts): a page may open a
// chooser from input, from a script with a recent user activation, or when a dialog it waited on is answered.
const FILE_CHOOSER_UNGUARDED_COMMANDS = new Set(["GetState", "ListTargets"]);
// Commands whose input can open a chooser at once: their result waits briefly for its event (raw pointer
// moves and wheels opt out per command; frame scripts report a chooser with the next command instead).
// This is a latency rule only. What the guard *reports* follows what the guard *covers* - every command
// outside FILE_CHOOSER_UNGUARDED_COMMANDS - because a second, narrower list drifts away from it and then
// stays silent about the commands it forgot.
const FILE_CHOOSER_REPORT_WAIT_COMMANDS = new Set(["Click", "ClickAndCollectDownload", "Key", "Type", "RawInput", "DialogAccept", "DialogDismiss"]);
// The isolated world frame element tokens live in (backend BROWSER_FRAME_WORLD_NAME).
const FRAME_TOKEN_WORLD_NAME = "kait_browser_frames";

function firstPresentOption(...values: any[]) {
  for (const value of values) {
    if (value !== undefined && value !== null && value !== "") {
      return value;
    }
  }
  return undefined;
}

function sanitizedScreenshotTimingOptions(options: any = {}) {
  const source = options && typeof options === "object" ? options : {};
  const sanitized: any = {};
  for (const key of [
    "timeout_ms",
    "timeoutMs",
    "total_timeout_ms",
    "totalTimeoutMs",
    "stage_timeout_ms",
    "stageTimeoutMs",
    "max_attempts",
    "maxAttempts",
    "includeDiagnosticCompositorFallbacks",
    "allowSessionImageProjectionFallback",
    "allow_session_image_projection_fallback",
  ]) {
    if (source[key] !== undefined) {
      sanitized[key] = source[key];
    }
  }
  return sanitized;
}

function resolveScreenshotCaptureTiming(options: any = {}) {
  const explicitTotalTimeoutMs = firstPresentOption(
    options?.totalTimeoutMs,
    options?.total_timeout_ms,
    options?.timeout_ms,
    options?.timeoutMs,
    process.env["KAIT_BROWSER_SCREENSHOT_TOTAL_TIMEOUT_MS"]
  );
  const totalTimeoutMs = boundedPositiveInteger(
    explicitTotalTimeoutMs,
    SCREENSHOT_DEFAULT_TOTAL_TIMEOUT_MS,
    1000,
    SCREENSHOT_MAX_TOTAL_TIMEOUT_MS
  );
  const explicitStageTimeoutMs = firstPresentOption(
    options?.stageTimeoutMs,
    options?.stage_timeout_ms,
    process.env["KAIT_BROWSER_SCREENSHOT_STAGE_TIMEOUT_MS"]
  );
  const derivedStageTimeoutMs = Math.min(
    SCREENSHOT_DEFAULT_MAX_STAGE_TIMEOUT_MS,
    Math.max(SCREENSHOT_DEFAULT_MIN_STAGE_TIMEOUT_MS, Math.floor(totalTimeoutMs / 4))
  );
  const stageTimeoutMs = boundedPositiveInteger(
    explicitStageTimeoutMs,
    derivedStageTimeoutMs,
    1,
    Math.max(1, Math.min(10000, totalTimeoutMs))
  );
  return {
    stageTimeoutMs,
    totalTimeoutMs,
    maxAttempts: boundedPositiveInteger(
      firstPresentOption(options?.maxAttempts, options?.max_attempts, process.env["KAIT_BROWSER_SCREENSHOT_MAX_ATTEMPTS"]),
      3,
      1,
      5
    ),
  };
}

function screenshotCaptureDeadlineExpired(deadlineMs: any) {
  const normalizedDeadlineMs = Number(deadlineMs);
  return Number.isFinite(normalizedDeadlineMs) && Date.now() >= normalizedDeadlineMs;
}

function remainingScreenshotStageTimeout(deadlineMs: any, stageTimeoutMs: any) {
  const normalizedStageTimeoutMs = Math.max(1, Number(stageTimeoutMs) || 1);
  const normalizedDeadlineMs = Number(deadlineMs);
  if (!Number.isFinite(normalizedDeadlineMs)) {
    return normalizedStageTimeoutMs;
  }
  return Math.max(1, Math.min(normalizedStageTimeoutMs, Math.floor(normalizedDeadlineMs - Date.now())));
}

async function runCaptureStageWithTimeout(stage: string, run: () => Promise<any>, timeoutMs: any) {
  const resolvedTimeoutMs = Math.max(1, Number(timeoutMs) || 1);
  let timeoutHandle: NodeJS.Timeout | null = null;
  try {
    return await Promise.race([
      Promise.resolve().then(run),
      new Promise<never>((_resolve, reject) => {
        timeoutHandle = setTimeout(
          () => reject(new Error(`${stage} timed out after ${resolvedTimeoutMs}ms`)),
          resolvedTimeoutMs
        );
      }),
    ]);
  } finally {
    if (timeoutHandle) {
      clearTimeout(timeoutHandle);
    }
  }
}

const GUEST_DOM_PROJECTION_MAX_WIDTH = 8192;
const GUEST_DOM_PROJECTION_MAX_HEIGHT = 8192;
const GUEST_DOM_PROJECTION_MAX_PIXELS = 33_554_432;
const GUEST_DOM_PROJECTION_PNG_BYTES_PER_PIXEL = 4;
const GUEST_DOM_PROJECTION_PNG_OVERHEAD_BYTES = 1_048_576;

const GUEST_DOM_PROJECTION_MAX_PNG_BYTES = 67_108_864;
const PNG_DATA_URL_PREFIX = "data:image/png;base64,";

function guestDomProjectionSizeAllowed(width: any, height: any) {
  const normalizedWidth = positiveInteger(width) || 0;
  const normalizedHeight = positiveInteger(height) || 0;
  return Boolean(
    normalizedWidth > 0 &&
    normalizedHeight > 0 &&
    normalizedWidth <= GUEST_DOM_PROJECTION_MAX_WIDTH &&
    normalizedHeight <= GUEST_DOM_PROJECTION_MAX_HEIGHT &&
    normalizedWidth * normalizedHeight <= GUEST_DOM_PROJECTION_MAX_PIXELS
  );
}


function guestDomProjectionPngPayloadLimits(width: any, height: any) {
  const normalizedWidth = positiveInteger(width) || 0;
  const normalizedHeight = positiveInteger(height) || 0;
  if (!guestDomProjectionSizeAllowed(normalizedWidth, normalizedHeight)) {
    return null;
  }
  const maxDecodedBytes = Math.min(
    GUEST_DOM_PROJECTION_MAX_PNG_BYTES,
    normalizedWidth * normalizedHeight * GUEST_DOM_PROJECTION_PNG_BYTES_PER_PIXEL + GUEST_DOM_PROJECTION_PNG_OVERHEAD_BYTES
  );
  const maxEncodedChars = Math.ceil(maxDecodedBytes / 3) * 4;
  return {
    maxDecodedBytes,
    maxEncodedChars,
    maxDataUrlChars: PNG_DATA_URL_PREFIX.length + maxEncodedChars,
  };
}

function pngSizeFromBuffer(buffer: Buffer) {
  if (!Buffer.isBuffer(buffer) || buffer.length < 24) {
    return null;
  }
  const signature = [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a];
  for (let index = 0; index < signature.length; index += 1) {
    if (buffer[index] !== signature[index]) {
      return null;
    }
  }
  const width = buffer.readUInt32BE(16);
  const height = buffer.readUInt32BE(20);
  return width > 0 && height > 0 ? { width, height } : null;
}

function cdpViewportSizeFromMetrics(metrics: any) {
  const candidates = [metrics?.visualViewport, metrics?.layoutViewport, metrics?.contentSize];
  for (const candidate of candidates) {
    const width = positiveInteger(candidate?.clientWidth ?? candidate?.width);
    const height = positiveInteger(candidate?.clientHeight ?? candidate?.height);
    if (width && height) {
      return { width, height };
    }
  }
  return { width: 0, height: 0 };
}

function browserSurfaceRenderability(contents: any, metrics: any) {
  const metricSize = cdpViewportSizeFromMetrics(metrics);
  const bounds = safeInvoke(contents, "getBounds");
  const boundsWidth = positiveInteger(bounds?.width) || 0;
  const boundsHeight = positiveInteger(bounds?.height) || 0;
  if (metricSize.width > 0 && metricSize.height > 0) {
    return { renderable: true, metricSize, bounds: normalizeCaptureRect(bounds) };
  }
  if (boundsWidth <= 0 || boundsHeight <= 0) {
    return {
      renderable: false,
      error: "Visible browser surface has zero-size layout and cannot be captured.",
      details: {
        reason: "zero_size_surface",
        metric_width: metricSize.width,
        metric_height: metricSize.height,
        bounds_width: boundsWidth,
        bounds_height: boundsHeight,
      },
    };
  }
  return { renderable: true, metricSize, bounds: normalizeCaptureRect(bounds) };
}

function recoveredSurfaceMetrics(contents: any, metrics: any) {
  const current = browserSurfaceRenderability(contents, metrics);
  if (current.renderable) return { metrics, renderability: current, recovered: false };
  const bounds = safeInvoke(contents, "getBounds");
  const width = positiveInteger(bounds?.width) || 0;
  const height = positiveInteger(bounds?.height) || 0;
  if (width <= 0 || height <= 0) return { metrics, renderability: current, recovered: false };
  const recoveredMetrics = {
    ...(metrics || {}),
    visualViewport: { ...(metrics?.visualViewport || {}), clientWidth: width, clientHeight: height },
    layoutViewport: { ...(metrics?.layoutViewport || {}), clientWidth: width, clientHeight: height },
  };
  return {
    metrics: recoveredMetrics,
    renderability: browserSurfaceRenderability(contents, recoveredMetrics),
    recovered: true,
  };
}

function runtimeEvaluateValue(result: any) {
  return result?.result?.result?.value ?? result?.result?.value ?? result?.value ?? null;
}

function imageFromPngBuffer(buffer: Buffer, sizeHint: any = null) {
  if (!Buffer.isBuffer(buffer) || buffer.length <= 0) {
    return null;
  }
  const pngSize = pngSizeFromBuffer(buffer);
  const width = positiveInteger(sizeHint?.width) || pngSize?.width || 0;
  const height = positiveInteger(sizeHint?.height) || pngSize?.height || 0;
  return {
    toPNG: () => buffer,
    getSize: () => ({ width, height }),
  };
}


function escapeSvgXml(value: any) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/\"/g, "&quot;")
    .replace(/'/g, "&apos;");
}

function finiteSvgNumber(value: any, fallback = 0) {
  const numeric = Number(value);
  return Number.isFinite(numeric) ? Math.round(numeric * 1000) / 1000 : fallback;
}

function buildGuestDomPrimitiveSvg(result: any) {
  const width = positiveInteger(result?.width);
  const height = positiveInteger(result?.height);
  const commands = Array.isArray(result?.commands) ? result.commands.slice(0, 6000) : [];
  if (!guestDomProjectionSizeAllowed(width, height) || commands.length <= 0) return null;
  const parts = [
    `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}" viewBox="0 0 ${width} ${height}" data-kait-capture-projection="guest_dom_svg_primitives_v1">`,
    `<defs><clipPath id="viewport"><rect x="0" y="0" width="${width}" height="${height}"/></clipPath></defs>`,
    `<g clip-path="url(#viewport)">`,
  ];
  for (const command of commands) {
    if (!command || typeof command !== "object") continue;
    const opacity = Math.max(0, Math.min(1, finiteSvgNumber(command.opacity, 1)));
    if (command.kind === "rect") {
      const rectWidth = Math.max(0, finiteSvgNumber(command.width));
      const rectHeight = Math.max(0, finiteSvgNumber(command.height));
      const fill = normalizeText(command.fill).slice(0, 160);
      if (rectWidth <= 0 || rectHeight <= 0 || !fill) continue;
      const radius = Math.max(0, finiteSvgNumber(command.radius));
      parts.push(
        `<rect x="${finiteSvgNumber(command.x)}" y="${finiteSvgNumber(command.y)}" width="${rectWidth}" height="${rectHeight}" fill="${escapeSvgXml(fill)}" opacity="${opacity}"${radius > 0 ? ` rx="${radius}" ry="${radius}"` : ""}/>`
      );
      continue;
    }
    if (command.kind === "text") {
      const text = String(command.text ?? "").slice(0, 2000);
      const fill = normalizeText(command.fill).slice(0, 160);
      if (!text || !fill) continue;
      const fontSize = Math.max(1, Math.min(512, finiteSvgNumber(command.fontSize, 16)));
      const fontFamily = normalizeText(command.fontFamily).slice(0, 240) || "sans-serif";
      const fontWeight = normalizeText(command.fontWeight).slice(0, 40) || "400";
      const fontStyle = normalizeText(command.fontStyle).slice(0, 40) || "normal";
      parts.push(
        `<text x="${finiteSvgNumber(command.x)}" y="${finiteSvgNumber(command.y)}" fill="${escapeSvgXml(fill)}" opacity="${opacity}" font-family="${escapeSvgXml(fontFamily)}" font-size="${fontSize}" font-weight="${escapeSvgXml(fontWeight)}" font-style="${escapeSvgXml(fontStyle)}" xml:space="preserve">${escapeSvgXml(text)}</text>`
      );
    }
  }
  parts.push("</g></svg>");
  return Buffer.from(parts.join(""), "utf8");
}

function imageFromCdpScreenshot(result: any, metrics: any = null) {
  const data = normalizeText(result?.data);
  if (!data) {
    return null;
  }
  let buffer: Buffer;
  try {
    buffer = Buffer.from(data, "base64");
  } catch {
    return null;
  }
  const metricSize = cdpViewportSizeFromMetrics(metrics);
  return imageFromPngBuffer(buffer, metricSize);
}

async function imageFromDataUrlResult(result: any) {
  const hintedWidth = positiveInteger(result?.width ?? result?.size?.width) || 0;
  const hintedHeight = positiveInteger(result?.height ?? result?.size?.height) || 0;
  const payloadLimits = guestDomProjectionPngPayloadLimits(hintedWidth, hintedHeight);
  if (!payloadLimits) {
    return { image: null, errorCode: "browser_screenshot_projection_too_large" };
  }
  const rawDataUrl = result?.dataUrl ?? result?.dataURL ?? result?.url;
  if (typeof rawDataUrl !== "string") {
    return { image: null };
  }
  if (rawDataUrl.length > payloadLimits.maxDataUrlChars) {
    return { image: null, errorCode: "browser_screenshot_projection_payload_too_large", payloadLimits };
  }
  const prefix = rawDataUrl.slice(0, PNG_DATA_URL_PREFIX.length);
  if (prefix.toLowerCase() !== PNG_DATA_URL_PREFIX) {
    return { image: null };
  }
  const encodedLength = rawDataUrl.length - PNG_DATA_URL_PREFIX.length;
  if (encodedLength <= 0 || encodedLength > payloadLimits.maxEncodedChars) {
    return { image: null, errorCode: encodedLength > payloadLimits.maxEncodedChars ? "browser_screenshot_projection_payload_too_large" : undefined, payloadLimits };
  }
  const encoded = rawDataUrl.slice(PNG_DATA_URL_PREFIX.length);
  if (encoded.length % 4 !== 0 || !/^[A-Za-z0-9+/]*={0,2}$/.test(encoded)) {
    return { image: null };
  }
  let buffer: Buffer;
  try {
    buffer = Buffer.from(encoded, "base64");
  } catch {
    return { image: null };
  }
  if (buffer.length > payloadLimits.maxDecodedBytes) {
    return { image: null, errorCode: "browser_screenshot_projection_payload_too_large", payloadLimits };
  }
  const pngSize = pngSizeFromBuffer(buffer);
  if (!pngSize || pngSize.width !== hintedWidth || pngSize.height !== hintedHeight) {
    return { image: null };
  }
  try {
    const decoded = await require("sharp")(buffer, { limitInputPixels: GUEST_DOM_PROJECTION_MAX_PIXELS }).ensureAlpha().raw().toBuffer({ resolveWithObject: true });
    if (decoded.info.width !== pngSize.width || decoded.info.height !== pngSize.height) {
      return { image: null };
    }
    let hasVisiblePixel = false;
    for (let index = 3; index < decoded.data.length; index += decoded.info.channels) {
      if (decoded.data[index] > 0) {
        hasVisiblePixel = true;
        break;
      }
    }
    return { image: hasVisiblePixel ? imageFromPngBuffer(buffer, pngSize) : null };
  } catch {
    return { image: null };
  }
}

function capturedImageState(image: any) {
  const size = imageSize(image);
  const encoded = encodeCapturedImage(image);
  const hasImageData = Boolean(encoded);
  return {
    width: size.width,
    height: size.height,
    hasImageData,
    mimeType: encoded?.mimeType ?? null,
    empty: !(hasImageData && size.width > 0 && size.height > 0),
  };
}

const OBSERVED_STATE_CAPS = Object.freeze({
  console: 500,
  pageErrors: 200,
  network: 500,
  dialogsRecent: 20,
  fileChoosers: 20,
});

function emptyObservedState() {
  return {
    console: [] as any[],
    page_errors: [] as any[],
    network: [] as any[],
    dialogs: {
      pending: null as any,
      recent: [] as any[],
    },
    file_choosers: [] as any[],
  };
}

function trimObservedList(list: any[], cap: number) {
  return list.length > cap ? list.slice(list.length - cap) : list;
}

function normalizeObservedMessage(value: any) {
  const text = normalizeText(value);
  return text.length > 240 ? `${text.slice(0, 237)}...` : text;
}

function cloneObservedState(value: any) {
  return JSON.parse(JSON.stringify(value || emptyObservedState()));
}

function observedEventBase(kind: string, payload: any = {}) {
  return {
    ...(payload && typeof payload === "object" ? payload : {}),
    kind,
    observed_at: new Date().toISOString(),
  };
}

function consoleLevelName(level: any) {
  if (typeof level === "number") {
    return ["log", "warning", "error", "debug", "info"][level] || String(level);
  }
  return normalizeText(level) || "log";
}

function dialogEventPayload(type: any, message: any, extra: any = {}) {
  return {
    dialog_id: normalizeText(extra.dialog_id) || `dialog-${Date.now()}`,
    type: normalizeText(type) || "dialog",
    message: normalizeObservedMessage(message),
    status: normalizeText(extra.status) || "pending",
    ...extra,
  };
}

function normalizeJavaScriptDialogType(value: any) {
  const normalized = normalizeText(value).toLowerCase();
  return ["alert", "confirm", "prompt", "beforeunload"].includes(normalized) ? normalized : "dialog";
}

function dialogPromptTextFromOptions(options: any) {
  const payload = options && typeof options === "object" ? options : {};
  if (typeof payload.promptText === "string") return payload.promptText;
  if (typeof payload.prompt_text === "string") return payload.prompt_text;
  return null;
}

function javascriptDialogEventPayload(params: any = {}, extra: any = {}) {
  const payload = params && typeof params === "object" ? params : {};
  return dialogEventPayload(normalizeJavaScriptDialogType(payload.type), payload.message, {
    dialog_id: normalizeText(extra.dialog_id) || `javascript-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
    url: normalizeText(payload.url) || null,
    default_prompt: typeof payload.defaultPrompt === "string" ? payload.defaultPrompt : null,
    has_browser_handler: typeof payload.hasBrowserHandler === "boolean" ? payload.hasBrowserHandler : null,
    source: "cdp",
    method: "cdp.Page.javascriptDialogOpening",
    ...extra,
  });
}

function pushCaptureTrace(captureTrace: any, stage: string, image: any, extra: any = {}) {
  if (!Array.isArray(captureTrace)) {
    return;
  }
  captureTrace.push({ stage, ...capturedImageState(image), ...extra });
}

function pushCaptureTraceStage(captureTrace: any, stage: string, extra: any = {}) {
  if (!Array.isArray(captureTrace)) {
    return;
  }
  captureTrace.push({ stage, empty: false, ...extra });
}

function elapsedSince(startedAtMs: any) {
  const started = Number(startedAtMs);
  return Number.isFinite(started) ? Math.max(0, Date.now() - started) : undefined;
}

function captureTimingExtra(startedAtMs: any, extra: any = {}) {
  const durationMs = elapsedSince(startedAtMs);
  return durationMs === undefined ? { ...extra } : { ...extra, duration_ms: durationMs };
}

function pushCaptureTraceError(captureTrace: any, stage: string, error: any, extra: any = {}) {
  if (!Array.isArray(captureTrace)) {
    return;
  }
  const payload: any = {
    stage,
    empty: true,
    error: (error as Error)?.message || String(error),
    ...extra,
  };
  if (!Number.isInteger(payload.duration_ms) && payload.skipped !== true) {
    payload.duration_ms = 0;
  }
  captureTrace.push(payload);
}

function aiBrowserViewportMetadata(inputViewport: any = {}, aiViewport = DEFAULT_AI_BROWSER_VIEWPORT, browserEnvironment: any = null, viewportProfile: AIBrowserViewportProfile = normalizeAIBrowserViewportProfile({})) {
  const profilePayload = buildViewportProfilePayload(viewportProfile, inputViewport, aiViewport);
  const coordinateSpace = aiViewportCoordinateSpace(aiViewport, profilePayload);
  return {
    width: aiViewport.width,
    height: aiViewport.height,
    viewport_profile: profilePayload,
    aiViewport: {
      width: aiViewport.width,
      height: aiViewport.height,
      mode: profilePayload.mode,
      preset: profilePayload.preset,
      availablePresets: AI_BROWSER_VIEWPORT_PRESETS.map((preset) => ({ ...preset })),
      deviceScaleFactor: 1,
      browserZoomFactor: 1,
    },
    coordinateSpace,
    inputViewport: {
      width: Number(inputViewport?.width) || 0,
      height: Number(inputViewport?.height) || 0,
      captureRect: normalizeCaptureRect(inputViewport?.captureRect),
      captureSource: inputViewport?.captureSource && typeof inputViewport.captureSource === "object" ? inputViewport.captureSource : null,
    },
    browserEnvironment: browserEnvironment && typeof browserEnvironment === "object" ? browserEnvironment : null,
  };
}

function parseCoordinate(value: any, fallback = 0) {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : fallback;
}

function inputViewportPoint(inputViewport: any, x: any, y: any) {
  const logicalX = parseCoordinate(x);
  const logicalY = parseCoordinate(y);
  const inputWidth = Number(inputViewport?.width) || 0;
  const inputHeight = Number(inputViewport?.height) || 0;
  const resolvedX = inputWidth > 0 ? Math.max(0, Math.min(inputWidth - 1, Math.round(logicalX))) : logicalX;
  const resolvedY = inputHeight > 0 ? Math.max(0, Math.min(inputHeight - 1, Math.round(logicalY))) : logicalY;
  return {
    x: resolvedX,
    y: resolvedY,
    logicalX,
    logicalY,
    scaled: false,
    coordinateSpace: "dom_client",
    inputCoordinateSpace: "dom_client",
    scaleX: 1,
    scaleY: 1,
  };
}

function normalizedCoordinateSpaceName(value: any) {
  return normalizeText(value).toLowerCase().replace(/[\s-]+/g, "_");
}

function coordinateSpaceOption(value: any) {
  if (!value || typeof value !== "object") {
    return null;
  }
  const direct = value.coordinate_space ?? value.coordinateSpace ?? value.inputCoordinateSpace ?? value.input_coordinate_space;
  if (normalizeText(direct)) {
    return direct;
  }
  const point = value.point && typeof value.point === "object" ? value.point : null;
  return point?.coordinate_space ?? point?.coordinateSpace ?? point?.inputCoordinateSpace ?? point?.input_coordinate_space ?? null;
}

function basisFrameIdOption(value: any) {
  if (!value || typeof value !== "object") {
    return null;
  }
  const direct = value.basis_frame_id ?? value.basisFrameId;
  if (normalizeText(direct)) {
    return normalizeText(direct);
  }
  const point = value.point && typeof value.point === "object" ? value.point : null;
  const nested = point?.basis_frame_id ?? point?.basisFrameId;
  return normalizeText(nested) || null;
}

function requestedCoordinateSpace(value: any) {
  const normalized = normalizedCoordinateSpaceName(value);
  return normalized || "dom_client";
}

function isAIBrowserViewportCoordinateSpace(value: any) {
  const normalized = normalizedCoordinateSpaceName(value);
  return [
    "ai_browser_viewport_css_px",
    "ai_browser_viewport",
    "ai_viewport",
    "browser_screenshot",
    "browser_screenshot_css_px",
    "screenshot",
    "screenshot_css_px",
  ].includes(normalized);
}

function isInputViewportCoordinateSpace(value: any) {
  const normalized = normalizedCoordinateSpaceName(value);
  return ["dom_client", "dom_client_css_px", "input", "input_viewport", "electron_guest", "electron_guest_css_px"].includes(normalized);
}

function hasResolvedDomTargetCoordinates(value: any) {
  if (!value || typeof value !== "object") {
    return false;
  }
  return Number.isFinite(Number(value.x)) && Number.isFinite(Number(value.y));
}

function shouldUseInputViewportCoordinates(options: any) {
  const coordinateSpace = coordinateSpaceOption(options);
  if (isAIBrowserViewportCoordinateSpace(coordinateSpace)) {
    return false;
  }
  if (isInputViewportCoordinateSpace(coordinateSpace)) {
    return true;
  }
  // Public browser pointer coordinates are DOM-client CSS pixels (the same
  // coordinate space as getBoundingClientRect()/elementFromPoint()).  Only
  // callers that explicitly opt into the AI screenshot/browser viewport should
  // be scaled to the Electron input viewport.
  return true;
}

function mapBrowserPointToInputViewport(inputViewport: any, x: any, y: any, options: any = {}, aiViewport = DEFAULT_AI_BROWSER_VIEWPORT) {
  if (shouldUseInputViewportCoordinates(options)) {
    return inputViewportPoint(inputViewport, x, y);
  }
  return mapAIBrowserPointToInputViewport(inputViewport, x, y, aiViewport);
}

function mapAIBrowserPointToInputViewport(inputViewport: any, x: any, y: any, aiViewport = DEFAULT_AI_BROWSER_VIEWPORT) {
  const logicalX = parseCoordinate(x);
  const logicalY = parseCoordinate(y);
  const inputWidth = Number(inputViewport?.width) || 0;
  const inputHeight = Number(inputViewport?.height) || 0;
  if (inputWidth <= 0 || inputHeight <= 0) {
    return {
      x: logicalX,
      y: logicalY,
      logicalX,
      logicalY,
      scaled: false,
      coordinateSpace: "ai_browser_viewport_css_px",
      inputCoordinateSpace: "dom_client",
      scaleX: 1,
      scaleY: 1,
    };
  }
  const scaleX = inputWidth / aiViewport.width;
  const scaleY = inputHeight / aiViewport.height;
  const mappedX = Math.max(0, Math.min(inputWidth - 1, Math.round(logicalX * scaleX)));
  const mappedY = Math.max(0, Math.min(inputHeight - 1, Math.round(logicalY * scaleY)));
  return {
    x: mappedX,
    y: mappedY,
    logicalX,
    logicalY,
    scaled: inputWidth !== aiViewport.width || inputHeight !== aiViewport.height,
    coordinateSpace: "ai_browser_viewport_css_px",
    inputCoordinateSpace: "dom_client",
    scaleX,
    scaleY,
  };
}

function mapAIBrowserDeltaToInputViewport(inputViewport: any, deltaX: any, deltaY: any, aiViewport = DEFAULT_AI_BROWSER_VIEWPORT) {
  const inputWidth = Number(inputViewport?.width) || aiViewport.width;
  const inputHeight = Number(inputViewport?.height) || aiViewport.height;
  return {
    deltaX: parseCoordinate(deltaX) * inputWidth / aiViewport.width,
    deltaY: parseCoordinate(deltaY) * inputHeight / aiViewport.height,
  };
}

function readBooleanMethod(target: any, methodName: any) {
  if (!target || typeof target[methodName] !== "function") {
    return null;
  }
  try {
    const value = target[methodName]();
    return typeof value === "boolean" ? value : null;
  } catch {
    return null;
  }
}

function resolveViewportLoadingState(contents: any) {
  // Prefer top-level navigation readiness when Electron exposes it.
  // Some apps keep long-lived background/network activity alive after the
  // page is already visually ready, and contents.isLoading() can stay true.
  const mainFrameLoading = readBooleanMethod(contents, "isLoadingMainFrame");
  if (typeof mainFrameLoading === "boolean") {
    return mainFrameLoading;
  }

  const generalLoading = readBooleanMethod(contents, "isLoading");
  if (typeof generalLoading === "boolean") {
    return generalLoading;
  }

  return false;
}

function safeInvoke(target: any, methodName: string, ...args: any[]) {
  if (!target || typeof target[methodName] !== "function") {
    return null;
  }
  try {
    return target[methodName](...args);
  } catch {
    return null;
  }
}

function preserveNativeFocusForAiInput(_contents: any) {
  // AI pointer/keyboard actions are a separate AI-owned input seat, not the
  // human user's native focus. Do not call ownerWindow.focus(),
  // hostWebContents.focus(), or webContents.focus() here. If a future runtime
  // cannot inject input without taking native focus, it must fail/degrade behind
  // an explicit policy instead of silently stealing the user's focus.
}

function screenshotDiagnostics(
  viewportId: any,
  contents: any,
  size: any,
  lastError: any,
  options: { captureRect?: any; inputViewport?: any; captureTrace?: any; captureSource?: any } = {}
) {
  const ownerWindow = safeInvoke(contents, "getOwnerBrowserWindow");
  return {
    viewportId: normalizeText(viewportId),
    webContentsId: contents?.id ?? null,
    guestId: contents?.id ?? null,
    hostWebContentsId: contents?.hostWebContents?.id ?? null,
    url: safeInvoke(contents, "getURL"),
    title: safeInvoke(contents, "getTitle"),
    size,
    captureRect: normalizeCaptureRect(options.captureRect),
    inputViewport: normalizeCaptureRect(options.inputViewport),
    captureSource: options.captureSource && typeof options.captureSource === "object" ? options.captureSource : null,
    captureTrace: Array.isArray(options.captureTrace) ? options.captureTrace : [],
    visible: readBooleanMethod(ownerWindow, "isVisible"),
    focused: readBooleanMethod(ownerWindow, "isFocused"),
    destroyed: readBooleanMethod(contents, "isDestroyed"),
    error: String(lastError || "Screenshot capture returned an empty image"),
  };
}

function normalizeCaptureRect(rect: any) {
  if (!rect || typeof rect !== "object") {
    return null;
  }
  const x = Math.max(0, Math.floor(Number(rect.x) || 0));
  const y = Math.max(0, Math.floor(Number(rect.y) || 0));
  const width = Math.ceil(Number(rect.width) || 0);
  const height = Math.ceil(Number(rect.height) || 0);
  if (width <= 0 || height <= 0) {
    return null;
  }
  return { x, y, width, height };
}

function normalizeWebContentsId(value: any) {
  const id = positiveInteger(value);
  return id || null;
}

function webContentsSurfaceId(value: any) {
  const id = normalizeWebContentsId(value);
  return id ? `electron-webcontents:${id}` : null;
}

function normalizeCaptureSourceCandidate(candidate: any) {
  if (!candidate || typeof candidate !== "object") {
    return null;
  }
  const rect = normalizeCaptureRect(candidate.rect || candidate);
  const guestWebContentsId = normalizeWebContentsId(candidate.guestId ?? candidate.guestWebContentsId ?? candidate.guest_webcontents_id);
  return {
    guestWebContentsId,
    surfaceId: webContentsSurfaceId(guestWebContentsId),
    rect,
  };
}

function buildVisibleCaptureSource(options: any = {}) {
  const expectedGuestId = normalizeWebContentsId(options.expectedGuestId ?? options.expected_guest_id);
  const expectedHostId = normalizeWebContentsId(options.expectedHostId ?? options.expected_host_id);
  const actualGuestId = normalizeWebContentsId(options.actualGuestId ?? options.actual_guest_id);
  const actualHostId = normalizeWebContentsId(options.actualHostId ?? options.actual_host_id);
  let status = normalizeText(options.status || options.matchStatus || options.match_status).toLowerCase();
  if (!status) {
    if (expectedGuestId && actualGuestId && expectedGuestId !== actualGuestId) {
      status = "mismatched";
    } else if (expectedHostId && actualHostId && expectedHostId !== actualHostId) {
      status = "mismatched";
    } else if (expectedGuestId && actualGuestId) {
      status = "matched";
    } else {
      status = "unverified";
    }
  }
  const matched = status === "matched";
  const mismatch = status === "mismatched" || status === "ambiguous";
  const rect = normalizeCaptureRect(options.rect);
  const candidates = Array.isArray(options.candidates)
    ? options.candidates.map(normalizeCaptureSourceCandidate).filter(Boolean).slice(0, 10)
    : undefined;
  const candidateCount = Number.isInteger(options.candidateCount) ? Number(options.candidateCount) : (candidates ? candidates.length : undefined);
  const expected = {
    viewportId: normalizeText(options.viewportId),
    guestWebContentsId: expectedGuestId,
    hostWebContentsId: expectedHostId,
    surfaceId: webContentsSurfaceId(expectedGuestId),
  };
  const actual = {
    sourceType: normalizeText(options.sourceType || options.source_type) || "unknown",
    captureTarget: normalizeText(options.captureTarget || options.capture_target) || null,
    guestWebContentsId: actualGuestId,
    hostWebContentsId: actualHostId,
    surfaceId: webContentsSurfaceId(actualGuestId),
    rect,
    url: normalizeText(options.url) || null,
    title: normalizeText(options.title) || null,
  };
  const payload: any = {
    kind: "visible_browser_capture_source",
    method: normalizeText(options.method) || "unknown",
    status,
    verified: matched,
    matched,
    mismatch,
    expected,
    actual,
  };
  if (candidateCount !== undefined) payload.candidateCount = candidateCount;
  if (candidates !== undefined) payload.candidates = candidates;
  if (options.matchedBy || options.matched_by) payload.matchedBy = normalizeText(options.matchedBy || options.matched_by);
  if (options.reason || options.error) payload.reason = normalizeText(options.reason || options.error);
  return payload;
}

function buildDirectGuestCaptureSource(contents: any, options: any = {}, method = "direct_guest") {
  return buildVisibleCaptureSource({
    viewportId: options.viewportId,
    expectedGuestId: options.expectedGuestId ?? contents?.id,
    expectedHostId: options.expectedHostId ?? contents?.hostWebContents?.id,
    actualGuestId: contents?.id,
    actualHostId: contents?.hostWebContents?.id,
    method,
    sourceType: "guest_webcontents",
    captureTarget: "guest_webcontents",
    url: safeInvoke(contents, "getURL"),
    title: safeInvoke(contents, "getTitle"),
  });
}

function buildCdpGuestCaptureSource(contents: any, options: any = {}, method = "guest_cdp_capture_screenshot") {
  return buildVisibleCaptureSource({
    viewportId: options.viewportId,
    expectedGuestId: options.expectedGuestId ?? contents?.id,
    expectedHostId: options.expectedHostId ?? contents?.hostWebContents?.id,
    actualGuestId: contents?.id,
    actualHostId: contents?.hostWebContents?.id,
    method,
    sourceType: "guest_cdp",
    captureTarget: "guest_webcontents_cdp",
    url: safeInvoke(contents, "getURL"),
    title: safeInvoke(contents, "getTitle"),
  });
}

function buildDomCanvasGuestCaptureSource(contents: any, options: any = {}, method = "guest_dom_canvas") {
  return buildVisibleCaptureSource({
    viewportId: options.viewportId,
    expectedGuestId: options.expectedGuestId ?? contents?.id,
    expectedHostId: options.expectedHostId ?? contents?.hostWebContents?.id,
    actualGuestId: contents?.id,
    actualHostId: contents?.hostWebContents?.id,
    method,
    sourceType: "guest_dom_canvas",
    captureTarget: "guest_webcontents_dom_canvas",
    rect: options.rect,
    url: safeInvoke(contents, "getURL"),
    title: safeInvoke(contents, "getTitle"),
  });
}

function buildFallbackVisibleCaptureSource(contents: any, options: any = {}, method = "fallback", sourceType = "fallback", rect: any = null, reason: any = null) {
  return buildVisibleCaptureSource({
    viewportId: options.viewportId,
    expectedGuestId: options.expectedGuestId ?? contents?.id,
    expectedHostId: options.expectedHostId ?? contents?.hostWebContents?.id,
    actualGuestId: sourceType === "guest_bounds" ? contents?.id : null,
    actualHostId: contents?.hostWebContents?.id,
    method,
    sourceType,
    captureTarget: sourceType === "host_content_bounds" ? "host_webcontents" : "owner_window",
    rect,
    status: "unverified",
    reason,
    url: safeInvoke(contents, "getURL"),
    title: safeInvoke(contents, "getTitle"),
  });
}

function captureSourceStatusRequiresFailure(captureSource: any) {
  const status = normalizeText(captureSource?.status).toLowerCase();
  return status === "mismatched" || status === "ambiguous";
}

// Only guest-origin capture mechanisms whose pixels are produced by the
// browser guest process/page itself are safe to expose as model-visible browser
// screenshots. Electron webContents.capturePage() on visible <webview> guests
// is compositor/platform dependent and can return the containing Studio/window
// surface, so the plain "guest_webcontents" direct-capture label is
// diagnostic-only for public screenshot/evidence output.
const TRUSTED_BROWSER_SCREENSHOT_CAPTURE_TARGETS = new Set(["guest_webcontents_cdp", "guest_webcontents_dom_canvas"]);
const TRUSTED_BROWSER_SCREENSHOT_SOURCE_TYPES = new Set(["guest_cdp", "guest_dom_canvas"]);

function captureSourceIsModelVisibleBrowserContent(captureSource: any) {
  if (!captureSource || typeof captureSource !== "object" || captureSourceStatusRequiresFailure(captureSource)) {
    return false;
  }
  const status = normalizeText(captureSource.status).toLowerCase();
  if (status && status !== "matched") {
    return false;
  }
  const actual = captureSource.actual || {};
  const captureTarget = normalizeText(actual.captureTarget || actual.capture_target).toLowerCase();
  const sourceType = normalizeText(actual.sourceType || actual.source_type).toLowerCase();
  return TRUSTED_BROWSER_SCREENSHOT_CAPTURE_TARGETS.has(captureTarget)
    || TRUSTED_BROWSER_SCREENSHOT_SOURCE_TYPES.has(sourceType);
}

function captureSourceUnverifiedMessage(captureSource: any) {
  if (!captureSource || typeof captureSource !== "object") {
    return "Browser screenshot capture source was not verified; refusing to expose screenshot pixels.";
  }
  const actual = captureSource.actual || {};
  const sourceType = normalizeText(actual.sourceType || actual.source_type) || "unknown";
  const captureTarget = normalizeText(actual.captureTarget || actual.capture_target || captureSource.status) || "unknown";
  return `Browser screenshot capture source is not model-visible browser content: source_type=${sourceType}, capture_target=${captureTarget}`;
}

function captureSourceFailureMessage(captureSource: any) {
  const expected = captureSource?.expected || {};
  const actual = captureSource?.actual || {};
  const expectedSurface = expected.surfaceId || expected.guestWebContentsId || "unknown";
  const actualSurface = actual.surfaceId || actual.guestWebContentsId || captureSource?.status || "unknown";
  return `Browser screenshot capture source mismatch: expected ${expectedSurface}, actual ${actualSurface}`;
}

async function resolveVisibleWebviewCaptureSource(contents: any, options: any = {}) {
  const hostContents = contents?.hostWebContents;
  const expectedGuestId = normalizeWebContentsId(options?.expectedGuestId ?? contents?.id);
  const expectedHostId = normalizeWebContentsId(options?.expectedHostId ?? hostContents?.id);
  const viewportId = options?.viewportId;
  if (!hostContents || typeof hostContents.executeJavaScript !== "function" || !expectedGuestId) {
    return {
      rect: null,
      captureSource: buildVisibleCaptureSource({
        viewportId,
        expectedGuestId,
        expectedHostId,
        actualHostId: expectedHostId,
        method: "host_dom_webview_rect",
        sourceType: "host_dom_webview",
        status: "unavailable",
        reason: "Host webContents DOM webview source probe is unavailable",
      }),
    };
  }

  const script = `
(() => {
  const targetGuestId = ${JSON.stringify(expectedGuestId)};
  const viewportWidth = window.innerWidth || document.documentElement.clientWidth || 0;
  const viewportHeight = window.innerHeight || document.documentElement.clientHeight || 0;
  const visibleCandidates = [];
  const normalizedRectFor = (webview, currentGuestId) => {
    const rect = webview.getBoundingClientRect();
    const left = Math.max(0, Math.floor(rect.left));
    const top = Math.max(0, Math.floor(rect.top));
    const right = Math.min(viewportWidth, Math.ceil(rect.right));
    const bottom = Math.min(viewportHeight, Math.ceil(rect.bottom));
    const width = Math.max(0, right - left);
    const height = Math.max(0, bottom - top);
    if (width <= 0 || height <= 0) return null;
    return { x: left, y: top, width, height, guestId: currentGuestId };
  };
  for (const webview of Array.from(document.querySelectorAll('webview'))) {
    let currentGuestId = null;
    try {
      currentGuestId = typeof webview.getWebContentsId === 'function' ? Number(webview.getWebContentsId()) : null;
    } catch {}
    const rect = normalizedRectFor(webview, currentGuestId);
    if (!rect) continue;
    if (currentGuestId === targetGuestId) {
      return { ok: true, rect, actualGuestId: currentGuestId, matchStatus: 'matched', matchedBy: 'guest_id', candidateCount: visibleCandidates.length + 1 };
    }
    visibleCandidates.push(rect);
  }
  if (visibleCandidates.length === 1) {
    const only = visibleCandidates[0];
    if (Number.isFinite(Number(only.guestId)) && Number(only.guestId) !== Number(targetGuestId)) {
      return { ok: false, rect: only, actualGuestId: Number(only.guestId), matchStatus: 'mismatched', error: 'Visible webview guest id does not match the registered browser session guest id', candidateCount: 1, candidates: visibleCandidates };
    }
    return { ok: true, rect: only, actualGuestId: Number.isFinite(Number(only.guestId)) ? Number(only.guestId) : null, matchStatus: 'unverified', matchedBy: 'single_visible_candidate', candidateCount: 1, candidates: visibleCandidates };
  }
  if (visibleCandidates.length > 1) {
    return { ok: false, matchStatus: 'ambiguous', error: 'Multiple visible webview candidates were present but none matched the registered browser session guest id', candidateCount: visibleCandidates.length, candidates: visibleCandidates };
  }
  return { ok: false, matchStatus: 'missing', error: 'No visible webview candidate matched the registered browser session guest id', candidateCount: 0, candidates: [] };
})()
`;

  try {
    const timeoutMs = positiveInteger(options?.timeoutMs);
    const readRect = () => hostContents.executeJavaScript(script, true);
    const result = timeoutMs
      ? await runCaptureStageWithTimeout("visible_webview_rect", readRect, timeoutMs)
      : await readRect();
    const payload = result && typeof result === "object" ? result : {};
    const rect = normalizeCaptureRect((payload as any).rect || payload);
    const actualGuestId = normalizeWebContentsId((payload as any).actualGuestId ?? (payload as any).guestId);
    const status = normalizeText((payload as any).matchStatus || (payload as any).status || (rect ? "" : "missing"));
    const captureSource = buildVisibleCaptureSource({
      viewportId,
      expectedGuestId,
      expectedHostId,
      actualGuestId,
      actualHostId: expectedHostId,
      method: "host_dom_webview_rect",
      sourceType: "host_dom_webview",
      captureTarget: "host_webcontents_dom",
      rect,
      status,
      candidateCount: (payload as any).candidateCount,
      candidates: (payload as any).candidates,
      matchedBy: (payload as any).matchedBy,
      reason: (payload as any).error,
      url: safeInvoke(contents, "getURL"),
      title: safeInvoke(contents, "getTitle"),
    });
    return { rect, captureSource };
  } catch (error) {
    return {
      rect: null,
      captureSource: buildVisibleCaptureSource({
        viewportId,
        expectedGuestId,
        expectedHostId,
        actualHostId: expectedHostId,
        method: "host_dom_webview_rect",
        sourceType: "host_dom_webview",
        status: "unavailable",
        reason: (error as Error)?.message || String(error),
      }),
    };
  }
}

async function resolveVisibleWebviewCaptureRect(contents: any, options: any = {}) {
  const resolved = await resolveVisibleWebviewCaptureSource(contents, options);
  if (captureSourceStatusRequiresFailure(resolved?.captureSource)) {
    return null;
  }
  return resolved?.rect || null;
}


function resolveGuestBoundsCaptureRect(contents: any) {
  return normalizeCaptureRect(safeInvoke(contents, "getBounds"));
}

function resolveOwnerContentCaptureRect(ownerWindow: any) {
  const bounds = normalizeCaptureRect(safeInvoke(ownerWindow, "getContentBounds"));
  if (!bounds) {
    return null;
  }
  return { x: 0, y: 0, width: bounds.width, height: bounds.height };
}

const GUEST_CDP_CAPTURE_STATE = new WeakMap<any, {
  tail: Promise<void>;
  activeLease: symbol | null;
  queuedLeaseCount: number;
  poisonedUntilMs: number;
  rendererReadinessProbed: boolean;
}>();

function guestCdpCaptureState(contents: any) {
  let state = GUEST_CDP_CAPTURE_STATE.get(contents);
  if (!state) {
    state = {
      tail: Promise.resolve(),
      activeLease: null,
      queuedLeaseCount: 0,
      poisonedUntilMs: 0,
      rendererReadinessProbed: false,
    };
    GUEST_CDP_CAPTURE_STATE.set(contents, state);
  }
  return state;
}

async function acquireGuestCdpCaptureLease(
  contents: any,
  captureTrace: any,
  attemptIndex: any,
  captureSource: any,
  deadlineMs: any
) {
  const state = guestCdpCaptureState(contents);
  const predecessor = state.tail.catch(() => undefined);
  const hadQueuedPredecessor = state.queuedLeaseCount > 0;
  state.queuedLeaseCount += 1;
  const lease = Symbol("guest-cdp-capture");
  let resolveLease: () => void = () => {};
  let released = false;
  const leaseCompletion = new Promise<void>((resolve) => {
    resolveLease = resolve;
  });
  const release = () => {
    if (released) return;
    released = true;
    if (state.activeLease === lease) {
      state.activeLease = null;
    }
    state.queuedLeaseCount = Math.max(0, state.queuedLeaseCount - 1);
    resolveLease();
  };
  state.tail = predecessor.then(() => leaseCompletion);

  const waitStartedAt = Date.now();
  const normalizedDeadlineMs = Number(deadlineMs);
  const waitTimeoutMs = Number.isFinite(normalizedDeadlineMs)
    ? Math.max(1, Math.floor(normalizedDeadlineMs - Date.now()))
    : SCREENSHOT_DEFAULT_TOTAL_TIMEOUT_MS;
  try {
    await runCaptureStageWithTimeout("guest_cdp_capture_queue_wait", () => predecessor, waitTimeoutMs);
  } catch (error) {
    release();
    pushCaptureTraceError(captureTrace, "guest_cdp_capture_queue_wait", error, captureTimingExtra(waitStartedAt, {
      attempt: attemptIndex,
      timeout_ms: waitTimeoutMs,
      skipped: true,
      error_code: "browser_capture_queue_timeout",
      captureSource: captureSourceWithMethod(captureSource, "guest_cdp_capture_queue_wait"),
    }));
    return {
      acquired: false,
      release,
      error: "Browser capture deadline expired while waiting for the previous guest CDP capture",
      errorCode: "browser_capture_queue_timeout",
    };
  }
  if (screenshotCaptureDeadlineExpired(deadlineMs)) {
    release();
    const error = "Browser capture deadline expired while waiting for the previous guest CDP capture";
    pushCaptureTraceError(captureTrace, "guest_cdp_capture_queue_wait", error, captureTimingExtra(waitStartedAt, {
      attempt: attemptIndex,
      timeout_ms: waitTimeoutMs,
      skipped: true,
      error_code: "browser_capture_queue_timeout",
      captureSource: captureSourceWithMethod(captureSource, "guest_cdp_capture_queue_wait"),
    }));
    return { acquired: false, release, error, errorCode: "browser_capture_queue_timeout" };
  }

  state.activeLease = lease;
  if (hadQueuedPredecessor) {
    pushCaptureTraceStage(captureTrace, "guest_cdp_capture_queue_wait", captureTimingExtra(waitStartedAt, {
      attempt: attemptIndex,
      timeout_ms: waitTimeoutMs,
      captureSource: captureSourceWithMethod(captureSource, "guest_cdp_capture_queue_wait"),
    }));
  }
  return { acquired: true, release, error: null, errorCode: null };
}

function captureErrorTimedOut(error: any) {
  return /timed out|timeout/i.test((error as Error)?.message || String(error));
}

function markGuestCdpPoisoned(contents: any, deadlineMs: any, timing: any) {
  const state = guestCdpCaptureState(contents);
  const deadline = Number(deadlineMs);
  const fallbackUntil = Date.now() + Math.max(1, Number(timing?.totalTimeoutMs) || SCREENSHOT_DEFAULT_TOTAL_TIMEOUT_MS);
  state.poisonedUntilMs = Math.max(state.poisonedUntilMs || 0, Number.isFinite(deadline) ? deadline : fallbackUntil);
}

function clearGuestCdpPoison(contents: any) {
  const state = guestCdpCaptureState(contents);
  state.poisonedUntilMs = 0;
}

function readDebuggerAttachedState(browserDebugger: any) {
  if (!browserDebugger || typeof browserDebugger.isAttached !== "function") {
    return null;
  }
  try {
    return Boolean(browserDebugger.isAttached());
  } catch {
    return null;
  }
}

async function recoverGuestCdpAfterScreenshotTimeout(
  contents: any,
  browserDebugger: any,
  failedStage: string,
  captureTrace: any,
  attemptIndex: any,
  captureSource: any,
  deadlineMs: any,
  timing: any
) {
  const recoveryStage = `${failedStage}_timeout_recovery`;
  clearGuestCdpPoison(contents);

  if (screenshotCaptureDeadlineExpired(deadlineMs)) {
    markGuestCdpPoisoned(contents, deadlineMs, timing);
    pushCaptureTraceError(captureTrace, recoveryStage, "screenshot capture deadline expired before CDP timeout recovery", {
      attempt: attemptIndex,
      skipped: true,
      captureSource: captureSourceWithMethod(captureSource, recoveryStage),
    });
    return false;
  }

  const attachedBefore = readDebuggerAttachedState(browserDebugger);
  if (typeof browserDebugger?.detach === "function" && attachedBefore !== false) {
    const detachStartedAt = Date.now();
    const detachTimeoutMs = remainingScreenshotStageTimeout(deadlineMs, timing.stageTimeoutMs);
    try {
      await runCaptureStageWithTimeout(
        `${recoveryStage}_detach`,
        () => browserDebugger.detach(),
        detachTimeoutMs
      );
      pushCaptureTraceStage(captureTrace, `${recoveryStage}_detach`, captureTimingExtra(detachStartedAt, {
        attempt: attemptIndex,
        timeout_ms: detachTimeoutMs,
        failed_stage: failedStage,
        captureSource: captureSourceWithMethod(captureSource, `${recoveryStage}_detach`),
      }));
    } catch (detachError) {
      pushCaptureTraceError(captureTrace, `${recoveryStage}_detach`, detachError, captureTimingExtra(detachStartedAt, {
        attempt: attemptIndex,
        timeout_ms: detachTimeoutMs,
        failed_stage: failedStage,
        captureSource: captureSourceWithMethod(captureSource, `${recoveryStage}_detach`),
      }));
      if (captureErrorTimedOut(detachError)) {
        markGuestCdpPoisoned(contents, deadlineMs, timing);
        return false;
      }
    }
  } else {
    pushCaptureTraceStage(captureTrace, `${recoveryStage}_detach`, {
      attempt: attemptIndex,
      skipped: true,
      reason: typeof browserDebugger?.detach === "function" ? "debugger_not_attached" : "debugger_detach_unavailable",
      failed_stage: failedStage,
      captureSource: captureSourceWithMethod(captureSource, `${recoveryStage}_detach`),
    });
  }

  clearGuestCdpPoison(contents);
  if (screenshotCaptureDeadlineExpired(deadlineMs)) {
    markGuestCdpPoisoned(contents, deadlineMs, timing);
    pushCaptureTraceError(captureTrace, recoveryStage, "screenshot capture deadline expired before CDP reattach", {
      attempt: attemptIndex,
      skipped: true,
      captureSource: captureSourceWithMethod(captureSource, recoveryStage),
    });
    return false;
  }

  if (typeof browserDebugger?.attach === "function") {
    const attachStartedAt = Date.now();
    const attachTimeoutMs = remainingScreenshotStageTimeout(deadlineMs, timing.stageTimeoutMs);
    try {
      await runCaptureStageWithTimeout(
        `${recoveryStage}_attach`,
        () => browserDebugger.attach("1.3"),
        attachTimeoutMs
      );
      pushCaptureTraceStage(captureTrace, `${recoveryStage}_attach`, captureTimingExtra(attachStartedAt, {
        attempt: attemptIndex,
        timeout_ms: attachTimeoutMs,
        failed_stage: failedStage,
        captureSource: captureSourceWithMethod(captureSource, `${recoveryStage}_attach`),
      }));
    } catch (attachError) {
      const attachedAfterError = readDebuggerAttachedState(browserDebugger);
      if (attachedAfterError === true && /already\s+attached|attached/i.test((attachError as Error)?.message || String(attachError))) {
        pushCaptureTraceStage(captureTrace, `${recoveryStage}_attach`, captureTimingExtra(attachStartedAt, {
          attempt: attemptIndex,
          timeout_ms: attachTimeoutMs,
          already_attached: true,
          failed_stage: failedStage,
          captureSource: captureSourceWithMethod(captureSource, `${recoveryStage}_attach`),
        }));
      } else {
        pushCaptureTraceError(captureTrace, `${recoveryStage}_attach`, attachError, captureTimingExtra(attachStartedAt, {
          attempt: attemptIndex,
          timeout_ms: attachTimeoutMs,
          failed_stage: failedStage,
          captureSource: captureSourceWithMethod(captureSource, `${recoveryStage}_attach`),
        }));
        markGuestCdpPoisoned(contents, deadlineMs, timing);
        return false;
      }
    }
  } else if (readDebuggerAttachedState(browserDebugger) !== false) {
    pushCaptureTraceStage(captureTrace, `${recoveryStage}_attach`, {
      attempt: attemptIndex,
      skipped: true,
      reason: "debugger_attach_unavailable_but_attached_state_unknown_or_true",
      failed_stage: failedStage,
      captureSource: captureSourceWithMethod(captureSource, `${recoveryStage}_attach`),
    });
  } else {
    markGuestCdpPoisoned(contents, deadlineMs, timing);
    pushCaptureTraceError(captureTrace, `${recoveryStage}_attach`, "Electron debugger attach is unavailable after CDP screenshot timeout", {
      attempt: attemptIndex,
      captureSource: captureSourceWithMethod(captureSource, `${recoveryStage}_attach`),
    });
    return false;
  }

  if (typeof browserDebugger?.sendCommand === "function") {
    const enableStartedAt = Date.now();
    const enableTimeoutMs = remainingScreenshotStageTimeout(deadlineMs, timing.stageTimeoutMs);
    try {
      await runCaptureStageWithTimeout(
        `${recoveryStage}_page_enable`,
        () => browserDebugger.sendCommand("Page.enable", {}),
        enableTimeoutMs
      );
      pushCaptureTraceStage(captureTrace, `${recoveryStage}_page_enable`, captureTimingExtra(enableStartedAt, {
        attempt: attemptIndex,
        timeout_ms: enableTimeoutMs,
        failed_stage: failedStage,
        captureSource: captureSourceWithMethod(captureSource, `${recoveryStage}_page_enable`),
      }));
    } catch (enableError) {
      pushCaptureTraceError(captureTrace, `${recoveryStage}_page_enable`, enableError, captureTimingExtra(enableStartedAt, {
        attempt: attemptIndex,
        timeout_ms: enableTimeoutMs,
        failed_stage: failedStage,
        captureSource: captureSourceWithMethod(captureSource, `${recoveryStage}_page_enable`),
      }));
      if (captureErrorTimedOut(enableError)) {
        markGuestCdpPoisoned(contents, deadlineMs, timing);
        return false;
      }
    }
  }

  clearGuestCdpPoison(contents);
  return true;
}

function captureSourceWithMethod(captureSource: any, method: string) {
  return captureSource && typeof captureSource === "object" ? { ...captureSource, method } : captureSource;
}

function cdpClipFromMetrics(metrics: any) {
  for (const candidate of [metrics?.visualViewport, metrics?.layoutViewport, metrics?.contentSize]) {
    const width = positiveInteger(candidate?.clientWidth ?? candidate?.width);
    const height = positiveInteger(candidate?.clientHeight ?? candidate?.height);
    if (width && height) {
      return {
        x: Number(candidate?.pageX ?? candidate?.x ?? 0) || 0,
        y: Number(candidate?.pageY ?? candidate?.y ?? 0) || 0,
        width,
        height,
        scale: 1,
      };
    }
  }
  return null;
}



function cdpDocumentSizeFromMetrics(metrics: any) {
  const content = metrics?.contentSize || {};
  const width = positiveInteger(content?.width ?? content?.clientWidth)
    || positiveInteger(metrics?.layoutViewport?.clientWidth)
    || positiveInteger(metrics?.visualViewport?.clientWidth)
    || 0;
  const height = positiveInteger(content?.height ?? content?.clientHeight)
    || positiveInteger(metrics?.layoutViewport?.clientHeight)
    || positiveInteger(metrics?.visualViewport?.clientHeight)
    || 0;
  return { width, height };
}

async function runCdpNonImageStage(
  contents: any,
  browserDebugger: any,
  command: string,
  params: any,
  stage: string,
  captureTrace: any,
  attemptIndex: any,
  captureSource: any,
  deadlineMs: any,
  timing: any,
  options: any = {}
) {
  if (screenshotCaptureDeadlineExpired(deadlineMs)) {
    pushCaptureTraceError(captureTrace, stage, "screenshot capture deadline expired before stage", { attempt: attemptIndex, skipped: true, captureSource: captureSourceWithMethod(captureSource, stage) });
    return { ok: false, result: null, error: "screenshot capture deadline expired before CDP stage", timedOut: false };
  }
  const stageStartedAt = Date.now();
  const stageTimeoutMs = remainingScreenshotStageTimeout(deadlineMs, timing.stageTimeoutMs);
  try {
    const result = await runCaptureStageWithTimeout(stage, () => browserDebugger.sendCommand(command, params), stageTimeoutMs);
    pushCaptureTraceStage(captureTrace, stage, captureTimingExtra(stageStartedAt, { attempt: attemptIndex, timeout_ms: stageTimeoutMs, captureSource: captureSourceWithMethod(captureSource, stage) }));
    return { ok: true, result, error: null, timedOut: false };
  } catch (error) {
    const timedOut = captureErrorTimedOut(error);
    if (timedOut) {
      markGuestCdpPoisoned(contents, deadlineMs, timing);
    }
    pushCaptureTraceError(captureTrace, stage, error, captureTimingExtra(stageStartedAt, { attempt: attemptIndex, timeout_ms: stageTimeoutMs, captureSource: captureSourceWithMethod(captureSource, stage), non_blocking: options.required !== true && !timedOut }));
    return { ok: false, result: null, error, timedOut };
  }
}

async function waitForGuestPresentationFrame(
  contents: any,
  captureTrace: any,
  attemptIndex: any,
  captureSource: any,
  deadlineMs: any,
  timing: any
) {
  const stage = "guest_presentation_frame_warmup";
  if (
    !contents
    || typeof contents.beginFrameSubscription !== "function"
    || typeof contents.endFrameSubscription !== "function"
  ) {
    pushCaptureTraceStage(captureTrace, stage, {
      attempt: attemptIndex,
      skipped: true,
      reason: "guest_frame_subscription_unavailable",
      captureSource: captureSourceWithMethod(captureSource, stage),
    });
    return false;
  }
  if (screenshotCaptureDeadlineExpired(deadlineMs)) {
    pushCaptureTraceError(captureTrace, stage, "screenshot capture deadline expired before guest presentation warmup", {
      attempt: attemptIndex,
      skipped: true,
      captureSource: captureSourceWithMethod(captureSource, stage),
    });
    return false;
  }

  const stageStartedAt = Date.now();
  const stageTimeoutMs = remainingScreenshotStageTimeout(
    deadlineMs,
    Math.min(500, Math.max(1, Number(timing?.stageTimeoutMs) || 1))
  );
  let subscribed = false;
  try {
    const frame = await runCaptureStageWithTimeout(
      stage,
      () => new Promise<any>((resolve, reject) => {
        try {
          contents.beginFrameSubscription(false, (image: any, dirtyRect: any) => {
            resolve({ image, dirtyRect });
          });
          subscribed = true;
          safeInvoke(contents, "invalidate");
        } catch (error) {
          reject(error);
        }
      }),
      stageTimeoutMs
    );
    const size = imageSize(frame?.image);
    pushCaptureTraceStage(captureTrace, stage, captureTimingExtra(stageStartedAt, {
      attempt: attemptIndex,
      timeout_ms: stageTimeoutMs,
      observed: true,
      width: size.width,
      height: size.height,
      dirty_rect: frame?.dirtyRect || null,
      captureSource: captureSourceWithMethod(captureSource, stage),
    }));
    return true;
  } catch (error) {
    pushCaptureTraceError(captureTrace, stage, error, captureTimingExtra(stageStartedAt, {
      attempt: attemptIndex,
      timeout_ms: stageTimeoutMs,
      non_blocking: true,
      captureSource: captureSourceWithMethod(captureSource, stage),
    }));
    return false;
  } finally {
    if (subscribed) {
      safeInvoke(contents, "endFrameSubscription");
    }
  }
}

async function runCdpScreenshotVariant(
  contents: any,
  browserDebugger: any,
  variant: any,
  metrics: any,
  captureTrace: any,
  attemptIndex: any,
  captureSource: any,
  deadlineMs: any,
  timing: any
) {
  if (screenshotCaptureDeadlineExpired(deadlineMs)) {
    pushCaptureTraceError(captureTrace, variant.stage, "screenshot capture deadline expired before stage", { attempt: attemptIndex, skipped: true, captureSource: captureSourceWithMethod(captureSource, variant.stage) });
    return { image: null, error: "screenshot capture deadline expired before CDP screenshot", timedOut: false };
  }
  const stageStartedAt = Date.now();
  const stageTimeoutMs = remainingScreenshotStageTimeout(deadlineMs, timing.stageTimeoutMs);
  try {
    const screenshot = await runCaptureStageWithTimeout(
      variant.stage,
      () => browserDebugger.sendCommand("Page.captureScreenshot", variant.params),
      stageTimeoutMs
    );
    const image = imageFromCdpScreenshot(screenshot, metrics);
    pushCaptureTrace(captureTrace, variant.stage, image, captureTimingExtra(stageStartedAt, { attempt: attemptIndex, timeout_ms: stageTimeoutMs, cdp_params: variant.params, captureSource: captureSourceWithMethod(captureSource, variant.stage) }));
    return { image, error: null, timedOut: false };
  } catch (error) {
    const timedOut = captureErrorTimedOut(error);
    pushCaptureTraceError(captureTrace, variant.stage, error, captureTimingExtra(stageStartedAt, { attempt: attemptIndex, timeout_ms: stageTimeoutMs, cdp_params: variant.params, captureSource: captureSourceWithMethod(captureSource, variant.stage) }));
    return { image: null, error, timedOut };
  }
}

async function stabilizeGuestPageForOverview(
  contents: any,
  browserDebugger: any,
  captureTrace: any,
  attemptIndex: any,
  captureSource: any,
  deadlineMs: any,
  timing: any,
  options: any = {}
) {
  const settleMs = boundedPositiveInteger(options?.settleMs ?? options?.settle_ms, 300, 50, 2000);
  const maxSweeps = boundedPositiveInteger(options?.maxSweeps ?? options?.max_sweeps, 2, 1, 4);
  const maxSteps = boundedPositiveInteger(options?.maxScrollSteps ?? options?.max_scroll_steps, 24, 1, 80);
  const evaluate = async (stage: string, expression: string) => {
    const result = await runCdpNonImageStage(
      contents,
      browserDebugger,
      "Runtime.evaluate",
      { expression, awaitPromise: true, returnByValue: true },
      stage,
      captureTrace,
      attemptIndex,
      captureSource,
      deadlineMs,
      timing,
      { required: true }
    );
    if (!result.ok) {
      throw result.error || new Error(`${stage} failed`);
    }
    return runtimeEvaluateValue(result) || {};
  };

  const metricsExpression = "(() => { const root = document.scrollingElement || document.documentElement || document.body; return { x: Math.round(window.scrollX || root?.scrollLeft || 0), y: Math.round(window.scrollY || root?.scrollTop || 0), viewportWidth: Math.round(window.innerWidth || document.documentElement?.clientWidth || 0), viewportHeight: Math.round(window.innerHeight || document.documentElement?.clientHeight || 0), pageWidth: Math.round(Math.max(root?.scrollWidth || 0, document.documentElement?.scrollWidth || 0, document.body?.scrollWidth || 0)), pageHeight: Math.round(Math.max(root?.scrollHeight || 0, document.documentElement?.scrollHeight || 0, document.body?.scrollHeight || 0)), pendingImages: Array.from(document.images || []).filter((image) => !image.complete).length, nestedScrollers: Array.from(document.querySelectorAll('body *')).filter((node) => { const s = getComputedStyle(node); const r = node.getBoundingClientRect(); return r.width > 0 && r.height > 0 && /^(auto|scroll)$/.test(s.overflowY) && node.scrollHeight > node.clientHeight + 2; }).length }; })()";
  const initial = await evaluate("guest_cdp_overview_initial_metrics", metricsExpression);
  const originalX = Number(initial?.x) || 0;
  const originalY = Number(initial?.y) || 0;
  let viewportHeight = positiveInteger(initial?.viewportHeight) || 720;
  let pageHeight = positiveInteger(initial?.pageHeight) || viewportHeight;
  let pageWidth = positiveInteger(initial?.pageWidth) || positiveInteger(initial?.viewportWidth) || 0;
  let pendingImages = Number(initial?.pendingImages) || 0;
  let nestedScrollers = Number(initial?.nestedScrollers) || 0;
  let stableHeightObservations = 0;
  let steps = 0;
  let sweeps = 0;
  let restored = false;
  let restoreError = "";
  try {
    for (let sweep = 0; sweep < maxSweeps && steps < maxSteps; sweep += 1) {
      sweeps = sweep + 1;
      let requestedY = 0;
      while (steps < maxSteps) {
        const scrolled = await evaluate(
          `guest_cdp_overview_scroll_${steps + 1}`,
          `(() => { window.scrollTo({ left: 0, top: ${Math.max(0, Math.round(requestedY))}, behavior: 'instant' }); return true; })()`
        );
        void scrolled;
        await sleep(settleMs);
        const current = await evaluate(`guest_cdp_overview_metrics_${steps + 1}`, metricsExpression);
        steps += 1;
        const currentHeight = positiveInteger(current?.pageHeight) || pageHeight;
        viewportHeight = positiveInteger(current?.viewportHeight) || viewportHeight;
        pageWidth = positiveInteger(current?.pageWidth) || pageWidth;
        pendingImages = Number(current?.pendingImages) || 0;
        nestedScrollers = Math.max(nestedScrollers, Number(current?.nestedScrollers) || 0);
        const currentY = Number(current?.y) || 0;
        const atBottom = currentY + viewportHeight >= currentHeight - 2;
        if (atBottom) {
          stableHeightObservations = currentHeight === pageHeight ? stableHeightObservations + 1 : 0;
          pageHeight = currentHeight;
          break;
        }
        pageHeight = currentHeight;
        requestedY = Math.min(currentHeight, currentY + Math.max(1, Math.round(viewportHeight * 0.85)));
      }
      if (stableHeightObservations >= 1) break;
    }
  } finally {
    try {
      await evaluate(
        "guest_cdp_overview_restore_scroll",
        `(() => { window.scrollTo({ left: ${Math.round(originalX)}, top: ${Math.round(originalY)}, behavior: 'instant' }); return { x: Math.round(window.scrollX || 0), y: Math.round(window.scrollY || 0) }; })()`
      );
      restored = true;
    } catch (error) {
      restoreError = (error as Error)?.message || String(error);
    }
  }
  return {
    performed: true,
    settle_ms: settleMs,
    max_sweeps: maxSweeps,
    max_scroll_steps: maxSteps,
    sweeps,
    steps,
    height_stable: stableHeightObservations >= 1,
    original_scroll: { x: originalX, y: originalY },
    scroll_restored: restored,
    ...(restoreError ? { scroll_restore_error: restoreError } : {}),
    page_width: pageWidth,
    page_height: pageHeight,
    viewport_width: positiveInteger(initial?.viewportWidth) || pageWidth,
    viewport_height: viewportHeight,
    pending_images: pendingImages,
    nested_scroll_container_count: nestedScrollers,
  };
}

async function runCdpFullDocumentCapture(
  contents: any,
  browserDebugger: any,
  metrics: any,
  captureTrace: any,
  attemptIndex: any,
  captureSource: any,
  deadlineMs: any,
  timing: any,
  options: any = {}
) {
  const stage = "guest_cdp_capture_full_document";
  const documentSize = cdpDocumentSizeFromMetrics(metrics);
  const maxHeight = boundedPositiveInteger(
    firstPresentOption(options?.maxHeight, options?.max_height),
    30000,
    256,
    100000
  );
  const captureSize = {
    width: documentSize.width,
    height: Math.min(documentSize.height || 0, maxHeight),
  };
  if (!captureSize.width || !captureSize.height) {
    const error = "CDP full-document capture requires positive contentSize metrics";
    pushCaptureTraceError(captureTrace, stage, error, {
      attempt: attemptIndex,
      skipped: true,
      captureSource: captureSourceWithMethod(captureSource, stage),
    });
    return { image: null, error, timedOut: false, documentSize, captureSize };
  }
  // Electron's embedded guest compositor may repeat its current viewport into a
  // correctly sized beyond-viewport PNG. Dimensions are not coverage evidence.
  // Capture only painted viewport pixels, with measured scroll offsets instead.
  const viewportHeight = positiveInteger(metrics?.cssLayoutViewport?.clientHeight)
    || positiveInteger(metrics?.layoutViewport?.clientHeight);
  if (!viewportHeight) {
    return {image: null, error: "Overview viewport height unavailable", timedOut: false, documentSize, captureSize};
  }
  if (captureSize.height > viewportHeight) {
    const tileStage = "guest_cdp_capture_full_document_tiles";
    const maxTiles = boundedPositiveInteger(firstPresentOption(options?.maxTiles, options?.max_tiles), 24, 1, 50);
    const requestedTileHeight = boundedPositiveInteger(firstPresentOption(options?.tileHeight, options?.tile_height), viewportHeight, 1, 12000);
    const tileHeight = Math.min(viewportHeight, requestedTileHeight);
    const coveredHeight = Math.min(captureSize.height, tileHeight * maxTiles);
    const evaluate = async (expression: string) => {
      const response = await runCaptureStageWithTimeout(tileStage,
        () => browserDebugger.sendCommand("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true }),
        remainingScreenshotStageTimeout(deadlineMs, timing.stageTimeoutMs));
      if (response?.exceptionDetails) throw new Error("Overview scroll evaluation failed");
      return response?.result?.value;
    };
    const original = await evaluate("({x:window.scrollX,y:window.scrollY})");
    let result: any;
    try {
      if (!Number.isFinite(original?.x) || !Number.isFinite(original?.y)) throw new Error("Overview original scroll unavailable");
      const sharp = require("sharp");
      const composites: Array<{input: Buffer; left: number; top: number}> = [];
      for (let y = 0; y < coveredHeight; y += tileHeight) {
        const height = Math.min(tileHeight, coveredHeight - y);
        const position = await evaluate(`(async()=>{window.scrollTo({left:0,top:${y},behavior:'instant'});await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));await new Promise(r=>setTimeout(r,50));return {x:scrollX,y:scrollY,width:innerWidth,height:innerHeight};})()`);
        if (position?.x !== 0 || !Number.isFinite(position?.y) || position.y > y || position.y + viewportHeight < y + height) throw new Error("Overview viewport does not cover requested tile");
        const screenshot = await runCaptureStageWithTimeout(`${tileStage}_${composites.length + 1}`,
          () => browserDebugger.sendCommand("Page.captureScreenshot", {format: "png", fromSurface: true, captureBeyondViewport: false}),
          remainingScreenshotStageTimeout(deadlineMs, timing.stageTimeoutMs));
        const after = await evaluate("({x:window.scrollX,y:window.scrollY})");
        if (after?.x !== position.x || after?.y !== position.y) throw new Error("Overview scroll changed during tile capture");
        const buffer = Buffer.from(normalizeText(screenshot?.data), "base64");
        const metadata = await sharp(buffer).metadata();
        if (metadata.width !== position.width || metadata.height !== position.height || captureSize.width > metadata.width) throw new Error("Overview viewport bitmap dimensions changed");
        const input = await sharp(buffer).extract({left: 0, top: y - position.y, width: captureSize.width, height}).png().toBuffer();
        composites.push({input, left: 0, top: y});
      }
      const buffer = await sharp({create: {width: captureSize.width, height: coveredHeight, channels: 4, background: {r:255,g:255,b:255,alpha:1}}}).composite(composites).png().toBuffer();
      const image = imageFromPngBuffer(buffer, {width: captureSize.width, height: coveredHeight});
      pushCaptureTrace(captureTrace, tileStage, image, {attempt: attemptIndex, tile_count: composites.length, tile_height: tileHeight, captured_height: coveredHeight, captureSource: captureSourceWithMethod(captureSource, tileStage)});
      result = {image, error: null, timedOut: false, documentSize, captureSize: {width: captureSize.width, height: coveredHeight}, captureMethod: "tiles", tileCount: composites.length};
    } catch (error) {
      pushCaptureTraceError(captureTrace, tileStage, error, {attempt: attemptIndex});
      result = {image: null, error, timedOut: captureErrorTimedOut(error), documentSize, captureSize};
    } finally {
      try {
        if (!Number.isFinite(original?.x) || !Number.isFinite(original?.y)) throw new Error("Overview original scroll unavailable");
        const restored = await evaluate(`(async()=>{window.scrollTo({left:${original.x},top:${original.y},behavior:'instant'});await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));return {x:scrollX,y:scrollY};})()`);
        if (restored?.x !== original.x || restored?.y !== original.y) throw new Error("Overview scroll restoration failed");
      } catch (error) {
        result = {image: null, error, timedOut: captureErrorTimedOut(error), documentSize, captureSize};
      }
    }
    return result;
  }
  const captured = await runCdpScreenshotVariant(
    contents,
    browserDebugger,
    {
      stage,
      params: {
        format: "png",
        fromSurface: true,
        captureBeyondViewport: true,
        clip: {
          x: 0,
          y: 0,
          width: captureSize.width,
          height: captureSize.height,
          scale: 1,
        },
      },
    },
    { contentSize: captureSize },
    captureTrace,
    attemptIndex,
    captureSource,
    deadlineMs,
    timing
  );
  if (hasNonEmptyCapturedImage(captured.image)) {
    return { ...captured, documentSize, captureSize, captureMethod: "single" };
  }

  if (captured.timedOut) {
    const recovered = await recoverGuestCdpAfterScreenshotTimeout(
      contents,
      browserDebugger,
      stage,
      captureTrace,
      attemptIndex,
      captureSource,
      deadlineMs,
      timing
    );
    if (!recovered) {
      return { ...captured, documentSize, captureSize };
    }
  }

  const tileStage = "guest_cdp_capture_full_document_tiles";
  const tileHeight = boundedPositiveInteger(
    firstPresentOption(options?.tileHeight, options?.tile_height),
    8000,
    512,
    12000
  );
  const maxTiles = boundedPositiveInteger(
    firstPresentOption(options?.maxTiles, options?.max_tiles),
    24,
    1,
    50
  );
  const tileCount = Math.min(Math.ceil(captureSize.height / tileHeight), maxTiles);
  const coveredHeight = Math.min(captureSize.height, tileCount * tileHeight);
  try {
    const sharp = require("sharp");
    const composites: Array<{ input: Buffer; left: number; top: number }> = [];
    for (let index = 0; index < tileCount; index += 1) {
      const y = index * tileHeight;
      const height = Math.min(tileHeight, coveredHeight - y);
      if (height <= 0) break;
      const tile = await runCaptureStageWithTimeout(
        `${tileStage}_${index + 1}`,
        () => browserDebugger.sendCommand("Page.captureScreenshot", {
          format: "png",
          fromSurface: true,
          captureBeyondViewport: true,
          clip: { x: 0, y, width: captureSize.width, height, scale: 1 },
        }),
        remainingScreenshotStageTimeout(deadlineMs, timing.stageTimeoutMs)
      );
      const data = normalizeText(tile?.data);
      if (!data) {
        throw new Error(`CDP full-document tile ${index + 1} returned empty image data`);
      }
      composites.push({ input: Buffer.from(data, "base64"), left: 0, top: y });
    }
    const buffer = await sharp({
      create: {
        width: captureSize.width,
        height: coveredHeight,
        channels: 4,
        background: { r: 255, g: 255, b: 255, alpha: 1 },
      },
    }).composite(composites).png().toBuffer();
    const image = imageFromPngBuffer(buffer, { width: captureSize.width, height: coveredHeight });
    pushCaptureTrace(captureTrace, tileStage, image, {
      attempt: attemptIndex,
      tile_count: composites.length,
      tile_height: tileHeight,
      captured_height: coveredHeight,
      captureSource: captureSourceWithMethod(captureSource, tileStage),
    });
    return {
      image,
      error: null,
      timedOut: false,
      documentSize,
      captureSize: { width: captureSize.width, height: coveredHeight },
      captureMethod: "tiles",
      tileCount: composites.length,
    };
  } catch (error) {
    pushCaptureTraceError(captureTrace, tileStage, error, {
      attempt: attemptIndex,
      tile_height: tileHeight,
      tile_count: tileCount,
      captureSource: captureSourceWithMethod(captureSource, tileStage),
    });
    return {
      image: null,
      error: captured.error || error,
      timedOut: Boolean(captured.timedOut),
      documentSize,
      captureSize: { width: captureSize.width, height: coveredHeight },
    };
  }
}

async function capturePageFromCdpScreencast(
  contents: any,
  browserDebugger: any,
  metrics: any,
  captureTrace: any,
  attemptIndex: any,
  captureSource: any,
  deadlineMs: any,
  timing: any
) {
  const stage = "guest_cdp_capture_session_screencast";
  if (!browserDebugger || typeof browserDebugger.sendCommand !== "function" || typeof browserDebugger.on !== "function") {
    pushCaptureTraceError(captureTrace, stage, "Electron debugger screencast events are unavailable", { attempt: attemptIndex, captureSource: captureSourceWithMethod(captureSource, stage) });
    return { image: null, error: "Electron debugger screencast events are unavailable", timedOut: false };
  }
  if (screenshotCaptureDeadlineExpired(deadlineMs)) {
    pushCaptureTraceError(captureTrace, stage, "screenshot capture deadline expired before CDP screencast", { attempt: attemptIndex, skipped: true, captureSource: captureSourceWithMethod(captureSource, stage) });
    return { image: null, error: "screenshot capture deadline expired before CDP screencast", timedOut: false };
  }

  const stageStartedAt = Date.now();
  const stageTimeoutMs = remainingScreenshotStageTimeout(deadlineMs, timing.stageTimeoutMs);
  let listener: any = null;
  let started = false;
  const removeListener = () => {
    if (!listener) return;
    if (typeof browserDebugger.removeListener === "function") {
      browserDebugger.removeListener("message", listener);
    } else if (typeof browserDebugger.off === "function") {
      browserDebugger.off("message", listener);
    }
    listener = null;
  };
  try {
    const frame = await runCaptureStageWithTimeout(
      stage,
      () => new Promise<any>(async (resolve, reject) => {
        listener = async (_event: any, method: any, params: any = {}) => {
          if (normalizeText(method) !== "Page.screencastFrame") return;
          removeListener();
          try {
            if (params?.sessionId !== undefined) {
              await browserDebugger.sendCommand("Page.screencastFrameAck", { sessionId: params.sessionId });
            }
          } catch {
            // A frame already carries the guest-origin bytes; ack is cleanup only.
          }
          resolve(params);
        };
        browserDebugger.on("message", listener);
        try {
          await browserDebugger.sendCommand("Page.startScreencast", {
            format: "png",
            quality: 100,
            maxWidth: positiveInteger(metrics?.visualViewport?.clientWidth ?? metrics?.layoutViewport?.clientWidth) || undefined,
            maxHeight: positiveInteger(metrics?.visualViewport?.clientHeight ?? metrics?.layoutViewport?.clientHeight) || undefined,
            everyNthFrame: 1,
          });
          started = true;
        } catch (error) {
          removeListener();
          reject(error);
        }
      }),
      stageTimeoutMs
    );
    const image = imageFromCdpScreenshot(frame, metrics);
    pushCaptureTrace(captureTrace, stage, image, captureTimingExtra(stageStartedAt, { attempt: attemptIndex, timeout_ms: stageTimeoutMs, captureSource: captureSourceWithMethod(captureSource, stage) }));
    return { image, error: null, timedOut: false };
  } catch (error) {
    const timedOut = captureErrorTimedOut(error);
    pushCaptureTraceError(captureTrace, stage, error, captureTimingExtra(stageStartedAt, { attempt: attemptIndex, timeout_ms: stageTimeoutMs, captureSource: captureSourceWithMethod(captureSource, stage) }));
    return { image: null, error, timedOut };
  } finally {
    removeListener();
    if (started) {
      try {
        await browserDebugger.sendCommand("Page.stopScreencast", {});
      } catch {
        // Best-effort cleanup; do not replace the capture outcome.
      }
    }
  }
}

async function capturePageFromCdp(contents: any, captureTrace: any = null, attemptIndex: any = null, options: any = {}) {
  const browserDebugger = contents?.debugger;
  const captureSource = buildCdpGuestCaptureSource(contents, options?.captureSourceOptions || options, "guest_cdp_capture_screenshot");
  if (!browserDebugger || typeof browserDebugger.sendCommand !== "function") {
    pushCaptureTraceError(captureTrace, "guest_cdp_unavailable", "Electron debugger is unavailable for this webContents", { attempt: attemptIndex, captureSource });
    return { image: null, captureSource: null, error: "Electron debugger is unavailable for this webContents" };
  }
  const timing = resolveScreenshotCaptureTiming(options);
  const deadlineMs = Number(options?.deadlineMs);
  const captureLease = await acquireGuestCdpCaptureLease(
    contents,
    captureTrace,
    attemptIndex,
    captureSource,
    deadlineMs
  );
  if (!captureLease.acquired) {
    return {
      image: null,
      captureSource,
      error: captureLease.error,
      errorCode: captureLease.errorCode,
    };
  }
  const state = guestCdpCaptureState(contents);
  let attachedByCapture = false;
  let metrics: any = null;
  let overviewStabilization: any = null;
  let lastError: any = null;
  try {
    if (Date.now() < Number(state.poisonedUntilMs || 0)) {
      pushCaptureTraceError(captureTrace, "guest_cdp_poisoned_skip", "Previous CDP screenshot command timed out; skipping stacked CDP retry until capture deadline/recovery", { attempt: attemptIndex, skipped: true, captureSource, poisoned_until_ms: state.poisonedUntilMs });
      return { image: null, captureSource, error: "Previous CDP screenshot command timed out; skipping stacked CDP retry" };
    }
    if (screenshotCaptureDeadlineExpired(deadlineMs)) {
      pushCaptureTraceError(captureTrace, "guest_cdp_capture_screenshot", "screenshot capture deadline expired before stage", { attempt: attemptIndex, skipped: true, captureSource });
      return { image: null, captureSource, error: "screenshot capture deadline expired before CDP capture" };
    }

    let alreadyAttached = false;
    try {
      alreadyAttached = typeof browserDebugger.isAttached === "function" ? Boolean(browserDebugger.isAttached()) : false;
    } catch {
      alreadyAttached = false;
    }
    if (!alreadyAttached && typeof browserDebugger.attach === "function") {
      const stageStartedAt = Date.now();
      const stageTimeoutMs = remainingScreenshotStageTimeout(deadlineMs, timing.stageTimeoutMs);
      try {
        await runCaptureStageWithTimeout("guest_cdp_attach", async () => browserDebugger.attach("1.3"), stageTimeoutMs);
        attachedByCapture = true;
        pushCaptureTraceStage(captureTrace, "guest_cdp_attach", captureTimingExtra(stageStartedAt, { attempt: attemptIndex, timeout_ms: stageTimeoutMs, captureSource: captureSourceWithMethod(captureSource, "guest_cdp_attach") }));
      } catch (attachError) {
        if (captureErrorTimedOut(attachError)) {
          markGuestCdpPoisoned(contents, deadlineMs, timing);
        }
        pushCaptureTraceError(captureTrace, "guest_cdp_attach", attachError, captureTimingExtra(stageStartedAt, { attempt: attemptIndex, timeout_ms: stageTimeoutMs, captureSource: captureSourceWithMethod(captureSource, "guest_cdp_attach") }));
        return { image: null, captureSource, error: (attachError as Error)?.message || String(attachError) };
      }
    } else {
      pushCaptureTraceStage(captureTrace, "guest_cdp_attach", { attempt: attemptIndex, already_attached: true, captureSource: captureSourceWithMethod(captureSource, "guest_cdp_attach") });
    }

    if (options?.strictSessionSourceOnly !== true) {
      const pageEnable = await runCdpNonImageStage(contents, browserDebugger, "Page.enable", {}, "guest_cdp_page_enable", captureTrace, attemptIndex, captureSource, deadlineMs, timing, { required: false });
      if (pageEnable.timedOut) return { image: null, captureSource, error: (pageEnable.error as Error)?.message || String(pageEnable.error) };

      const bringToFront = await runCdpNonImageStage(contents, browserDebugger, "Page.bringToFront", {}, "guest_cdp_bring_to_front", captureTrace, attemptIndex, captureSource, deadlineMs, timing, { required: false });
      if (bringToFront.timedOut) return { image: null, captureSource, error: (bringToFront.error as Error)?.message || String(bringToFront.error) };

      const paintWarmup = await runCdpNonImageStage(
        contents,
        browserDebugger,
        "Runtime.evaluate",
        {
          // Do not await requestAnimationFrame here. Some Electron webview guests
          // are throttled/unfocused enough that an awaited RAF promise can leave a
          // CDP command pending until the stage timeout, poisoning the capture
          // lane before Page.captureScreenshot gets a chance to run. Schedule a
          // best-effort paint tick and return immediately instead.
          expression: "(() => { try { if (typeof requestAnimationFrame === 'function') requestAnimationFrame(() => requestAnimationFrame(() => {})); } catch (_) {} return true; })()",
          awaitPromise: false,
          returnByValue: true,
        },
        "guest_cdp_paint_warmup",
        captureTrace,
        attemptIndex,
        captureSource,
        deadlineMs,
        timing,
        { required: false }
      );
      if (paintWarmup.timedOut) return { image: null, captureSource, error: (paintWarmup.error as Error)?.message || String(paintWarmup.error) };
    } else if (!state.rendererReadinessProbed) {
      // A newly registered Electron webview guest can expose a complete, visible
      // DOM before its first strict CDP screenshot has a painted compositor frame.
      // A bounded, read-only evaluation on the already verified guest CDP target
      // advances that renderer lane without bringing the page to front, taking
      // native focus, sending input, or admitting any non-guest pixel fallback.
      const rendererReadinessProbe = await runCdpNonImageStage(
        contents,
        browserDebugger,
        "Runtime.evaluate",
        {
          expression: "(() => { const root = document.documentElement; const rect = root?.getBoundingClientRect?.(); return { readyState: document.readyState, visibilityState: document.visibilityState, hidden: Boolean(document.hidden), width: Math.max(0, Number(window.innerWidth) || Number(root?.clientWidth) || Number(rect?.width) || 0), height: Math.max(0, Number(window.innerHeight) || Number(root?.clientHeight) || Number(rect?.height) || 0) }; })()",
          awaitPromise: false,
          returnByValue: true,
        },
        "guest_cdp_renderer_readiness_probe",
        captureTrace,
        attemptIndex,
        captureSource,
        deadlineMs,
        timing,
        { required: false }
      );
      if (rendererReadinessProbe.timedOut) {
        return { image: null, captureSource, error: (rendererReadinessProbe.error as Error)?.message || String(rendererReadinessProbe.error) };
      }
      if (rendererReadinessProbe.ok) {
        await waitForGuestPresentationFrame(
          contents,
          captureTrace,
          attemptIndex,
          captureSource,
          deadlineMs,
          timing
        );
        state.rendererReadinessProbed = true;
      }
    } else {
      pushCaptureTraceStage(captureTrace, "guest_cdp_renderer_readiness_probe", {
        attempt: attemptIndex,
        skipped: true,
        reason: "guest_renderer_already_probed",
        captureSource: captureSourceWithMethod(captureSource, "guest_cdp_renderer_readiness_probe"),
      });
    }

    if (options?.fullDocument === true) {
      try {
        overviewStabilization = await stabilizeGuestPageForOverview(
          contents,
          browserDebugger,
          captureTrace,
          attemptIndex,
          captureSource,
          deadlineMs,
          timing,
          options?.overviewOptions || options
        );
      } catch (error) {
        pushCaptureTraceError(captureTrace, "guest_cdp_overview_stabilization", error, {
          attempt: attemptIndex,
          captureSource: captureSourceWithMethod(captureSource, "guest_cdp_overview_stabilization"),
        });
        return {
          image: null,
          captureSource,
          error: (error as Error)?.message || String(error),
          errorCode: "browser_overview_stabilization_failed",
        };
      }
    }

    const metricsResult = await runCdpNonImageStage(contents, browserDebugger, "Page.getLayoutMetrics", {}, "guest_cdp_layout_metrics", captureTrace, attemptIndex, captureSource, deadlineMs, timing, { required: false });
    if (metricsResult.timedOut) return { image: null, captureSource, error: (metricsResult.error as Error)?.message || String(metricsResult.error) };
    metrics = metricsResult.ok ? metricsResult.result : null;
    if (!browserSurfaceRenderability(contents, metrics).renderable) {
      const domMetricsResult = await runCdpNonImageStage(
        contents,
        browserDebugger,
        "Runtime.evaluate",
        {
          expression: "(() => ({ width: Math.max(0, Number(window.innerWidth) || Number(document.documentElement?.clientWidth) || 0), height: Math.max(0, Number(window.innerHeight) || Number(document.documentElement?.clientHeight) || 0) }))()",
          awaitPromise: false,
          returnByValue: true,
        },
        "guest_cdp_dom_viewport_metrics",
        captureTrace,
        attemptIndex,
        captureSource,
        deadlineMs,
        timing,
        { required: false }
      );
      const domMetrics = domMetricsResult.ok ? runtimeEvaluateValue(domMetricsResult) : null;
      const domWidth = positiveInteger(domMetrics?.width) || 0;
      const domHeight = positiveInteger(domMetrics?.height) || 0;
      if (domWidth > 0 && domHeight > 0) {
        metrics = {
          ...(metrics || {}),
          visualViewport: { ...(metrics?.visualViewport || {}), clientWidth: domWidth, clientHeight: domHeight },
          layoutViewport: { ...(metrics?.layoutViewport || {}), clientWidth: domWidth, clientHeight: domHeight },
        };
      }
    }
    const recoveredSurface = recoveredSurfaceMetrics(contents, metrics);
    metrics = recoveredSurface.metrics;
    const renderability = recoveredSurface.renderability;
    if (recoveredSurface.recovered) {
      pushCaptureTraceStage(captureTrace, "browser_surface_metrics_recovered", {
        attempt: attemptIndex,
        bounds: renderability.bounds,
        metricSize: renderability.metricSize,
        captureSource: captureSourceWithMethod(captureSource, "browser_surface_metrics_recovered"),
      });
    }
    if (!renderability.renderable) {
      pushCaptureTraceError(captureTrace, "browser_surface_renderability", renderability.error, {
        attempt: attemptIndex,
        skipped: true,
        ...(renderability.details || {}),
        captureSource: captureSourceWithMethod(captureSource, "browser_surface_renderability"),
      });
      return {
        image: null,
        captureSource,
        error: renderability.error,
        errorCode: "browser_surface_not_renderable",
        surfaceDetails: renderability.details,
      };
    }

    if (options?.strictSessionSourceOnly === true) {
      // The strict CDP branch keeps every CDP-produced pixel scoped to the
      // registered guest target. It must not collapse the trusted lane to one
      // Chromium parameter set: Electron webview guests can hang on
      // fromSurface=true while default or view-backed Page.captureScreenshot still
      // returns the same guest-origin pixels. A later guest DOM projection remains
      // eligible because it executes inside that same registered guest and never
      // admits owner-window or host-compositor pixels.
      const clip = cdpClipFromMetrics(metrics);
      const inputViewport = clip ? { width: clip.width, height: clip.height, captureRect: null, captureSource } : null;

      if (options?.fullDocument === true) {
        const fullDocumentCapture = await runCdpFullDocumentCapture(
          contents,
          browserDebugger,
          metrics,
          captureTrace,
          attemptIndex,
          captureSource,
          deadlineMs,
          timing,
          options?.overviewOptions || options
        );
        const captureMethod = fullDocumentCapture?.captureMethod === "tiles"
          ? "guest_cdp_capture_full_document_tiles"
          : "guest_cdp_capture_full_document";
        const fullDocumentCaptureSource = captureSourceWithMethod(captureSource, captureMethod);
        if (hasNonEmptyCapturedImage(fullDocumentCapture?.image)) {
          return {
            image: fullDocumentCapture.image,
            captureSource: fullDocumentCaptureSource,
            inputViewport,
            overviewCapture: {
              documentSize: fullDocumentCapture.documentSize || null,
              captureSize: fullDocumentCapture.captureSize || null,
              captureMethod: fullDocumentCapture.captureMethod || "single",
              tileCount: Number(fullDocumentCapture.tileCount) || undefined,
              stabilization: overviewStabilization,
            },
          };
        }
        return {
          image: null,
          captureSource: fullDocumentCaptureSource,
          inputViewport,
          overviewCapture: {
            documentSize: fullDocumentCapture?.documentSize || null,
            captureSize: fullDocumentCapture?.captureSize || null,
            stabilization: overviewStabilization,
          },
          error: fullDocumentCapture?.error
            ? ((fullDocumentCapture.error as Error)?.message || String(fullDocumentCapture.error))
            : "CDP full-document capture returned an empty image",
          errorCode: "browser_overview_capture_failed",
        };
      }

      // Keep enough global deadline for one full trusted screencast stage plus
      // a small cleanup margin. A hanging screenshot variant must not consume
      // the only remaining guest-origin fallback budget.
      const screencastCleanupBudgetMs = Math.max(1, Math.ceil(timing.stageTimeoutMs / 10));
      const screencastReservedBudgetMs = timing.stageTimeoutMs + screencastCleanupBudgetMs;
      const variants: Array<{ stage: string; params: Record<string, any> }> = [
        { stage: "guest_cdp_capture_session_surface", params: { format: "png", fromSurface: true, captureBeyondViewport: false } },
        { stage: "guest_cdp_capture_session_default", params: { format: "png" } },
      ];
      if (clip) {
        variants.push({
          stage: "guest_cdp_capture_session_clip",
          params: { format: "png", fromSurface: true, captureBeyondViewport: false, clip },
        });
      }
      variants.push({
        stage: "guest_cdp_capture_session_view",
        params: { format: "png", fromSurface: false, captureBeyondViewport: false },
      });

      let previousVariantTimedOut = false;
      for (const variant of variants) {
        const remainingBudgetMs = Number(deadlineMs) - Date.now();
        const nextVariantBudgetMs = timing.stageTimeoutMs;
        if (
          previousVariantTimedOut
          && Number.isFinite(remainingBudgetMs)
          && remainingBudgetMs <= nextVariantBudgetMs + screencastReservedBudgetMs
        ) {
          break;
        }
        const captured = await runCdpScreenshotVariant(
          contents,
          browserDebugger,
          variant,
          metrics,
          captureTrace,
          attemptIndex,
          captureSource,
          deadlineMs,
          timing
        );
        if (hasNonEmptyCapturedImage(captured.image)) {
          return { image: captured.image, captureSource, inputViewport };
        }
        if (captured.error) {
          lastError = captured.error;
        }

        previousVariantTimedOut = captured.timedOut;
        if (captured.timedOut) {
          const recovered = await recoverGuestCdpAfterScreenshotTimeout(
            contents,
            browserDebugger,
            variant.stage,
            captureTrace,
            attemptIndex,
            captureSource,
            deadlineMs,
            timing
          );
          if (!recovered) {
            return { image: null, captureSource, inputViewport, error: (captured.error as Error)?.message || String(captured.error) };
          }
        }
      }
      const screencast = await capturePageFromCdpScreencast(
        contents,
        browserDebugger,
        metrics,
        captureTrace,
        attemptIndex,
        captureSource,
        deadlineMs,
        timing
      );
      if (hasNonEmptyCapturedImage(screencast.image)) {
        return { image: screencast.image, captureSource, inputViewport };
      }
      if (screencast.error) {
        lastError = screencast.error;
      }
      return {
        image: null,
        captureSource,
        inputViewport,
        error: lastError ? ((lastError as Error)?.message || String(lastError)) : "CDP session screenshot returned an empty image",
      };
    }

    // Prefer CDP guest-origin capture. Electron webContents.capturePage() on
    // visible <webview> can return Studio/window pixels, but CDP
    // Page.captureScreenshot is still scoped to the guest target. Try the
    // full guest surface before clipped/view-backed variants because some
    // Electron/webview pages hang on clipped/from-view capture while the full
    // surface path can still produce guest pixels.
    const clip = cdpClipFromMetrics(metrics);
    const variants: Array<{ stage: string; params: Record<string, any> }> = [
      { stage: "guest_cdp_capture_default", params: { format: "png" } },
      { stage: "guest_cdp_capture_from_surface", params: { format: "png", fromSurface: true, captureBeyondViewport: false } },
    ];
    if (clip) {
      variants.push({
        stage: "guest_cdp_capture_clip",
        params: { format: "png", fromSurface: true, captureBeyondViewport: false, clip },
      });
    }
    variants.push(
      { stage: "guest_cdp_capture_from_view", params: { format: "png", fromSurface: false, captureBeyondViewport: false } },
    );

    for (const variant of variants) {
      const captured = await runCdpScreenshotVariant(contents, browserDebugger, variant, metrics, captureTrace, attemptIndex, captureSource, deadlineMs, timing);
      if (hasNonEmptyCapturedImage(captured.image)) {
        return { image: captured.image, captureSource };
      }
      if (captured.timedOut) {
        lastError = captured.error;
        const recovered = await recoverGuestCdpAfterScreenshotTimeout(
          contents,
          browserDebugger,
          variant.stage,
          captureTrace,
          attemptIndex,
          captureSource,
          deadlineMs,
          timing
        );
        if (recovered) {
          continue;
        }
        return { image: null, captureSource, error: (captured.error as Error)?.message || String(captured.error) };
      }
      if (captured.error) {
        lastError = captured.error;
      }
    }
    return { image: null, captureSource, error: lastError ? ((lastError as Error)?.message || String(lastError)) : "CDP screenshot returned an empty image" };
  } finally {
    try {
      if (attachedByCapture && options?.strictSessionSourceOnly !== true && options?.detachAfterCapture !== false && typeof browserDebugger.detach === "function") {
        const stageStartedAt = Date.now();
        const stageTimeoutMs = remainingScreenshotStageTimeout(deadlineMs, timing.stageTimeoutMs);
        try {
          await runCaptureStageWithTimeout("guest_cdp_detach", async () => browserDebugger.detach(), stageTimeoutMs);
          pushCaptureTraceStage(captureTrace, "guest_cdp_detach", captureTimingExtra(stageStartedAt, { attempt: attemptIndex, timeout_ms: stageTimeoutMs, captureSource: captureSourceWithMethod(captureSource, "guest_cdp_detach") }));
        } catch (detachError) {
          pushCaptureTraceError(captureTrace, "guest_cdp_detach", detachError, captureTimingExtra(stageStartedAt, { attempt: attemptIndex, timeout_ms: stageTimeoutMs, captureSource: captureSourceWithMethod(captureSource, "guest_cdp_detach") }));
        }
      }
    } finally {
      captureLease.release();
    }
  }
}

function directGuestExplicitCaptureRect(contents: any, options: any = {}) {
  const inputViewport = options?.inputViewport && typeof options.inputViewport === "object" ? options.inputViewport : {};
  const sourceRect = normalizeCaptureRect(inputViewport.captureRect || options?.captureRect);
  const bounds = normalizeCaptureRect(safeInvoke(contents, "getBounds"));
  const width = positiveInteger(inputViewport.width) || sourceRect?.width || bounds?.width;
  const height = positiveInteger(inputViewport.height) || sourceRect?.height || bounds?.height;
  if (!width || !height) {
    return null;
  }
  return { x: 0, y: 0, width, height };
}

async function capturePageFromGuestDomCanvas(contents: any, captureTrace: any = null, attemptIndex: any = null, options: any = {}) {
  const timing = resolveScreenshotCaptureTiming(options);
  const deadlineMs = Number(options?.deadlineMs);
  const captureSource = options?.captureSource || buildDomCanvasGuestCaptureSource(contents, options?.captureSourceOptions || options, "guest_dom_canvas_image_projection");
  if (!contents || typeof contents.executeJavaScript !== "function") {
    pushCaptureTraceError(captureTrace, "guest_dom_canvas_unavailable", "executeJavaScript is unavailable for this guest webContents", { attempt: attemptIndex, captureSource });
    return null;
  }
  if (screenshotCaptureDeadlineExpired(deadlineMs)) {
    pushCaptureTraceError(captureTrace, "guest_dom_canvas_image_projection", "screenshot capture deadline expired before stage", { attempt: attemptIndex, skipped: true, captureSource });
    return null;
  }
  const requestedWidth = positiveInteger(options?.inputViewport?.width) || positiveInteger(options?.aiViewport?.width) || 0;
  const requestedHeight = positiveInteger(options?.inputViewport?.height) || positiveInteger(options?.aiViewport?.height) || 0;

  if ((requestedWidth || requestedHeight) && !guestDomProjectionSizeAllowed(requestedWidth, requestedHeight)) {
    pushCaptureTraceError(captureTrace, "guest_dom_projection_bounds", "guest DOM screenshot projection exceeds the bounded viewport limit", {
      attempt: attemptIndex,
      captureSource,
      error_code: "browser_screenshot_projection_too_large",
      width: requestedWidth,
      height: requestedHeight,
      max_width: GUEST_DOM_PROJECTION_MAX_WIDTH,
      max_height: GUEST_DOM_PROJECTION_MAX_HEIGHT,
      max_pixels: GUEST_DOM_PROJECTION_MAX_PIXELS,
    });
    return null;
  }
  const script = `
(async () => {
  const projectionMarker = 'guest_dom_svg_primitives_v1';
  const viewportWidth = Math.max(1, Math.round(${JSON.stringify(requestedWidth)} || window.innerWidth || document.documentElement.clientWidth || 0));
  const viewportHeight = Math.max(1, Math.round(${JSON.stringify(requestedHeight)} || window.innerHeight || document.documentElement.clientHeight || 0));
  const projectionWithinBounds = viewportWidth <= ${GUEST_DOM_PROJECTION_MAX_WIDTH} && viewportHeight <= ${GUEST_DOM_PROJECTION_MAX_HEIGHT} && viewportWidth * viewportHeight <= ${GUEST_DOM_PROJECTION_MAX_PIXELS};
  if (!projectionWithinBounds) return { ok: false, error: 'guest DOM screenshot projection exceeds the bounded viewport limit', errorCode: 'browser_screenshot_projection_too_large', width: viewportWidth, height: viewportHeight, projection: projectionMarker };
  const projectionPngMaxDecodedBytes = Math.min(${GUEST_DOM_PROJECTION_MAX_PNG_BYTES}, viewportWidth * viewportHeight * ${GUEST_DOM_PROJECTION_PNG_BYTES_PER_PIXEL} + ${GUEST_DOM_PROJECTION_PNG_OVERHEAD_BYTES});
  const projectionPngMaxEncodedChars = Math.ceil(projectionPngMaxDecodedBytes / 3) * 4;
  const projectionPngMaxDataUrlChars = ${JSON.stringify(PNG_DATA_URL_PREFIX)}.length + projectionPngMaxEncodedChars;
  const boundedPngDataUrlResult = (dataUrl, extra = {}) => {
    if (typeof dataUrl !== 'string' || dataUrl.length > projectionPngMaxDataUrlChars) {
      return { ok: false, error: 'guest DOM screenshot PNG payload exceeds the bounded byte limit', errorCode: 'browser_screenshot_projection_payload_too_large', width: viewportWidth, height: viewportHeight, projection: projectionMarker, ...extra };
    }
    return { ok: true, dataUrl, width: viewportWidth, height: viewportHeight, projection: projectionMarker, encoding: 'data_url', ...extra };
  };
  const canvas = document.createElement('canvas');
  canvas.width = viewportWidth;
  canvas.height = viewportHeight;
  const ctx = canvas.getContext('2d');
  if (!ctx) return { ok: false, error: '2d canvas context unavailable', width: viewportWidth, height: viewportHeight, projection: projectionMarker };
  const computedBody = window.getComputedStyle(document.body || document.documentElement);
  ctx.fillStyle = computedBody && computedBody.backgroundColor && computedBody.backgroundColor !== 'rgba(0, 0, 0, 0)' ? computedBody.backgroundColor : '#ffffff';
  ctx.fillRect(0, 0, viewportWidth, viewportHeight);
  const drawn = [];
  const bodyChildren = document.body && document.body.children ? Array.from(document.body.children) : [];
  const visibleImageDocument = document.images && document.images.length === 1 && bodyChildren.length === 1 && bodyChildren[0] === document.images[0];
  const visibleCanvasDocument = bodyChildren.length === 1 && bodyChildren[0] && bodyChildren[0].tagName === 'CANVAS';
  const drawElement = (element, kind) => {
    if (!element || typeof element.getBoundingClientRect !== 'function') return;
    if (kind === 'img' && (!element.complete || !element.naturalWidth || !element.naturalHeight)) return;
    const rect = element.getBoundingClientRect();
    let left = Math.max(0, Math.floor(rect.left));
    let top = Math.max(0, Math.floor(rect.top));
    let right = Math.min(viewportWidth, Math.ceil(rect.right));
    let bottom = Math.min(viewportHeight, Math.ceil(rect.bottom));
    let width = Math.max(0, right - left);
    let height = Math.max(0, bottom - top);
    let placement = 'dom_rect';
    if (kind === 'img' && (width <= 1 || height <= 1) && element.naturalWidth > 0 && element.naturalHeight > 0) {
      const scale = Math.min(1, viewportWidth / element.naturalWidth, viewportHeight / element.naturalHeight);
      width = Math.max(1, Math.round(element.naturalWidth * scale));
      height = Math.max(1, Math.round(element.naturalHeight * scale));
      left = Math.max(0, Math.round((viewportWidth - width) / 2));
      top = Math.max(0, Math.round((viewportHeight - height) / 2));
      right = Math.min(viewportWidth, left + width);
      bottom = Math.min(viewportHeight, top + height);
      width = Math.max(0, right - left);
      height = Math.max(0, bottom - top);
      placement = visibleImageDocument ? 'standalone_image_natural_centered' : 'natural_size_centered';
    }
    if (width <= 0 || height <= 0) return;
    try {
      ctx.drawImage(element, left, top, width, height);
      drawn.push({ kind, x: left, y: top, width, height, naturalWidth: element.naturalWidth || null, naturalHeight: element.naturalHeight || null, placement, currentSrc: element.currentSrc || element.src || null });
    } catch (error) {
      drawn.push({ kind, x: left, y: top, width, height, naturalWidth: element.naturalWidth || null, naturalHeight: element.naturalHeight || null, placement, error: String(error && error.message ? error.message : error) });
    }
  };
  if (visibleImageDocument || visibleCanvasDocument) {
    for (const image of Array.from(document.images || [])) drawElement(image, 'img');
    for (const sourceCanvas of Array.from(document.querySelectorAll('canvas'))) drawElement(sourceCanvas, 'canvas');
    const successfulDraws = drawn.filter((item) => !item.error).length;
    if (successfulDraws <= 0) return { ok: false, error: 'no drawable guest DOM content', width: viewportWidth, height: viewportHeight, drawn, projection: projectionMarker };
    try {
      return boundedPngDataUrlResult(canvas.toDataURL('image/png'), { drawnCount: successfulDraws, drawn });
    } catch (error) {
      return { ok: false, error: String(error && error.message ? error.message : error), width: viewportWidth, height: viewportHeight, drawn, projection: projectionMarker };
    }
  }
  const sourceRoot = document.body || document.documentElement;
  const commands = [];
  const maxCommands = 6000;
  const transparentColor = (value) => !value || value === 'transparent' || value === 'rgba(0, 0, 0, 0)' || value === 'hsla(0, 0%, 0%, 0)';
  const clippedRect = (rect) => {
    const x = Math.max(0, Math.floor(rect.left));
    const y = Math.max(0, Math.floor(rect.top));
    const right = Math.min(viewportWidth, Math.ceil(rect.right));
    const bottom = Math.min(viewportHeight, Math.ceil(rect.bottom));
    return { x, y, width: Math.max(0, right - x), height: Math.max(0, bottom - y) };
  };
  const pushRect = (rect, fill, opacity, radius) => {
    if (commands.length >= maxCommands || transparentColor(fill)) return;
    const clipped = clippedRect(rect);
    if (clipped.width <= 0 || clipped.height <= 0) return;
    commands.push({ kind: 'rect', ...clipped, fill, opacity, radius: Math.max(0, Number.parseFloat(radius) || 0) });
  };
  const backgroundColor = computedBody && !transparentColor(computedBody.backgroundColor) ? computedBody.backgroundColor : '#ffffff';
  commands.push({ kind: 'rect', x: 0, y: 0, width: viewportWidth, height: viewportHeight, fill: backgroundColor, opacity: 1, radius: 0 });
  const excludedProjectionSelector = 'script,noscript,style,iframe,object,embed,link,meta,video,audio,source,img,canvas,svg';
  const projectionStyleFor = (element) => {
    if (!(element instanceof Element) || element.closest(excludedProjectionSelector)) return null;
    let current = element;
    let elementStyle = null;
    while (current instanceof Element) {
      const computed = window.getComputedStyle(current);
      const opacity = Number.parseFloat(computed.opacity || '1');
      if (computed.display === 'none' || computed.visibility === 'hidden' || computed.visibility === 'collapse' || !(opacity > 0)) return null;
      if (current === element) elementStyle = computed;
      current = current.parentElement;
    }
    return elementStyle;
  };
  const elements = [sourceRoot, ...Array.from(sourceRoot.querySelectorAll('*'))].slice(0, 2500);
  for (const element of elements) {
    if (commands.length >= maxCommands) continue;
    const computed = projectionStyleFor(element);
    if (!computed) continue;
    const opacity = Number.parseFloat(computed.opacity || '1');
    const rect = element.getBoundingClientRect();
    if (rect.right <= 0 || rect.bottom <= 0 || rect.left >= viewportWidth || rect.top >= viewportHeight) continue;
    pushRect(rect, computed.backgroundColor, opacity, computed.borderTopLeftRadius);
    const borderTop = Number.parseFloat(computed.borderTopWidth) || 0;
    const borderRight = Number.parseFloat(computed.borderRightWidth) || 0;
    const borderBottom = Number.parseFloat(computed.borderBottomWidth) || 0;
    const borderLeft = Number.parseFloat(computed.borderLeftWidth) || 0;
    if (borderTop > 0) pushRect({ left: rect.left, top: rect.top, right: rect.right, bottom: rect.top + borderTop }, computed.borderTopColor, opacity, 0);
    if (borderRight > 0) pushRect({ left: rect.right - borderRight, top: rect.top, right: rect.right, bottom: rect.bottom }, computed.borderRightColor, opacity, 0);
    if (borderBottom > 0) pushRect({ left: rect.left, top: rect.bottom - borderBottom, right: rect.right, bottom: rect.bottom }, computed.borderBottomColor, opacity, 0);
    if (borderLeft > 0) pushRect({ left: rect.left, top: rect.top, right: rect.left + borderLeft, bottom: rect.bottom }, computed.borderLeftColor, opacity, 0);
  }
  const pushText = (text, rect, computed) => {
    if (commands.length >= maxCommands) return;
    const normalized = String(text || '').replace(/\\s+/g, ' ').trim();
    if (!normalized || rect.right <= 0 || rect.bottom <= 0 || rect.left >= viewportWidth || rect.top >= viewportHeight) return;
    const fontSize = Math.max(1, Number.parseFloat(computed.fontSize) || 16);
    commands.push({
      kind: 'text',
      text: normalized.slice(0, 2000),
      x: Math.max(0, rect.left),
      y: Math.max(0, rect.top) + Math.min(Math.max(fontSize, rect.height * 0.85), Math.max(fontSize, rect.height)),
      fill: computed.color || '#000000',
      opacity: Math.max(0, Math.min(1, Number.parseFloat(computed.opacity || '1'))),
      fontSize,
      fontFamily: computed.fontFamily || 'sans-serif',
      fontWeight: computed.fontWeight || '400',
      fontStyle: computed.fontStyle || 'normal',
    });
  };
  const walker = document.createTreeWalker(sourceRoot, NodeFilter.SHOW_TEXT);
  let textNode = walker.nextNode();
  let textNodeCount = 0;
  while (textNode && commands.length < maxCommands && textNodeCount < 3500) {
    const parent = textNode.parentElement;
    const computed = projectionStyleFor(parent);
    if (computed) {
      const range = document.createRange();
      range.selectNodeContents(textNode);
      pushText(textNode.nodeValue, range.getBoundingClientRect(), computed);
    }
    textNodeCount += 1;
    textNode = walker.nextNode();
  }
  for (const control of Array.from(sourceRoot.querySelectorAll('input,textarea,select')).slice(0, 500)) {
    if (commands.length >= maxCommands) break;
    const computed = projectionStyleFor(control);
    if (!computed) continue;
    const isPassword = control.tagName === 'INPUT' && String(control.type || '').toLowerCase() === 'password';
    const controlValue = control.tagName === 'SELECT' ? control.options && control.selectedIndex >= 0 ? control.options[control.selectedIndex].text : '' : control.value || control.placeholder || '';
    const value = isPassword && control.value ? '•'.repeat(Math.min(String(control.value).length, 128)) : controlValue;
    const rect = control.getBoundingClientRect();
    const paddingLeft = Number.parseFloat(computed.paddingLeft) || 4;
    pushText(value, { left: rect.left + paddingLeft, top: rect.top, right: rect.right, bottom: rect.bottom, height: rect.height }, computed);
  }
  return {
    ok: commands.length > 0,
    error: commands.length > 0 ? undefined : 'no drawable guest DOM primitives',
    commands,
    width: viewportWidth,
    height: viewportHeight,
    drawnCount: commands.length,
    drawn: [{ kind: 'dom_svg_primitives', x: 0, y: 0, width: viewportWidth, height: viewportHeight, placement: 'viewport', elementCount: elements.length, textNodeCount }],
    projection: projectionMarker,
    encoding: 'svg_primitives',
  };
})()
`;
  const stageStartedAt = Date.now();
  const stageTimeoutMs = remainingScreenshotStageTimeout(deadlineMs, timing.stageTimeoutMs);
  try {
    const result = await runCaptureStageWithTimeout(
      "guest_dom_canvas_image_projection",
      () => contents.executeJavaScript(script, true),
      stageTimeoutMs
    );
    const projectionSizeAllowed = guestDomProjectionSizeAllowed(result?.width, result?.height);
    const dataUrlImageResult = result?.ok && projectionSizeAllowed ? await imageFromDataUrlResult(result) : { image: null };
    let image = dataUrlImageResult.image;
    if (!image && result?.ok && projectionSizeAllowed && Array.isArray(result?.commands)) {
      const sharp = require("sharp");
      const svgBuffer = buildGuestDomPrimitiveSvg(result);
      if (svgBuffer) {
        const pngBuffer = await runCaptureStageWithTimeout(
          "guest_dom_projection_rasterize",
          () => sharp(svgBuffer).png().toBuffer(),
          remainingScreenshotStageTimeout(deadlineMs, timing.stageTimeoutMs)
        );
        image = imageFromPngBuffer(pngBuffer, { width: result?.width, height: result?.height });
      }
    }
    pushCaptureTrace(captureTrace, "guest_dom_canvas_image_projection", image, captureTimingExtra(stageStartedAt, {
      attempt: attemptIndex,
      timeout_ms: stageTimeoutMs,
      captureSource,
      projection: result?.projection,
      encoding: result?.encoding || (result?.dataUrl ? "data_url" : undefined),
      drawn_count: result?.drawnCount || 0,
      drawn: Array.isArray(result?.drawn) ? result.drawn.slice(0, 10) : undefined,
      error: !projectionSizeAllowed ? "guest DOM screenshot projection exceeds the bounded viewport limit" : result?.ok ? undefined : result?.error,
      error_code: !projectionSizeAllowed ? "browser_screenshot_projection_too_large" : dataUrlImageResult.errorCode || result?.errorCode,
      max_width: !projectionSizeAllowed ? GUEST_DOM_PROJECTION_MAX_WIDTH : undefined,
      max_height: !projectionSizeAllowed ? GUEST_DOM_PROJECTION_MAX_HEIGHT : undefined,
      max_pixels: !projectionSizeAllowed ? GUEST_DOM_PROJECTION_MAX_PIXELS : undefined,
      max_encoded_chars: dataUrlImageResult.payloadLimits?.maxEncodedChars,
      max_decoded_bytes: dataUrlImageResult.payloadLimits?.maxDecodedBytes,
    }));
    return hasNonEmptyCapturedImage(image) ? image : null;
  } catch (captureError) {
    pushCaptureTraceError(captureTrace, "guest_dom_canvas_image_projection", captureError, captureTimingExtra(stageStartedAt, { attempt: attemptIndex, timeout_ms: stageTimeoutMs, captureSource }));
    return null;
  }
}

async function capturePageDirect(contents: any, captureTrace: any = null, attemptIndex: any = null, options: any = {}) {
  if (!contents || typeof contents.capturePage !== "function") {
    pushCaptureTraceError(captureTrace, "direct_guest_unavailable", "capturePage is unavailable", { attempt: attemptIndex });
    return null;
  }
  const timing = resolveScreenshotCaptureTiming(options);
  const deadlineMs = Number(options?.deadlineMs);
  safeInvoke(contents, "invalidate");
  const explicitRect = directGuestExplicitCaptureRect(contents, options);
  const attempts = [
    { stage: "direct_guest_stay_hidden", run: () => contents.capturePage(undefined, { stayHidden: true, stayAwake: true }) },
    { stage: "direct_guest_default", run: () => contents.capturePage() },
    ...(explicitRect ? [
      { stage: "direct_guest_explicit_rect_stay_hidden", run: () => contents.capturePage(explicitRect, { stayHidden: true, stayAwake: true }) },
      { stage: "direct_guest_explicit_rect_default", run: () => contents.capturePage(explicitRect) },
    ] : []),
  ];
  let lastImage: any = null;
  for (const attempt of attempts) {
    if (screenshotCaptureDeadlineExpired(deadlineMs)) {
      pushCaptureTraceError(captureTrace, attempt.stage, "screenshot capture deadline expired before stage", { attempt: attemptIndex, skipped: true });
      break;
    }
    const stageStartedAt = Date.now();
    const stageTimeoutMs = remainingScreenshotStageTimeout(deadlineMs, timing.stageTimeoutMs);
    try {
      const image = await runCaptureStageWithTimeout(
        attempt.stage,
        attempt.run,
        stageTimeoutMs
      );
      lastImage = image;
      const stageCaptureSource = options?.captureSource ? { ...options.captureSource, method: attempt.stage } : null;
      pushCaptureTrace(captureTrace, attempt.stage, image, captureTimingExtra(stageStartedAt, { attempt: attemptIndex, timeout_ms: stageTimeoutMs, captureSource: stageCaptureSource }));
      if (hasNonEmptyCapturedImage(image)) {
        return image;
      }
    } catch (captureError) {
      pushCaptureTraceError(captureTrace, attempt.stage, captureError, captureTimingExtra(stageStartedAt, { attempt: attemptIndex, timeout_ms: stageTimeoutMs, captureSource: options?.captureSource || null }));
      // Try the next capture variant. Some Electron/OS combinations return
      // empty images instead of throwing when stayHidden capture is unsupported.
    }
  }
  return lastImage;
}

async function captureVisibleWebviewFromOwnerWindow(contents: any, captureTrace: any = null, attemptIndex: any = null, options: any = {}) {
  const timing = resolveScreenshotCaptureTiming(options);
  const deadlineMs = Number(options?.deadlineMs);
  const hostContents = contents?.hostWebContents;
  const ownerWindow =
    safeInvoke(contents, "getOwnerBrowserWindow") || safeInvoke(hostContents, "getOwnerBrowserWindow");
  const captureTarget = ownerWindow && typeof ownerWindow.capturePage === "function"
    ? ownerWindow
    : hostContents && typeof hostContents.capturePage === "function"
      ? hostContents
      : null;
  const captureTargetName = captureTarget === ownerWindow ? "owner_window" : "host_webcontents";
  if (!captureTarget) {
    pushCaptureTraceError(captureTrace, "owner_window_unavailable", "owner-window and host capturePage are unavailable", { attempt: attemptIndex });
    return { image: null, captureSource: null };
  }
  const sourceOptions = options?.captureSourceOptions || {};
  const sourceResolution = await resolveVisibleWebviewCaptureSource(contents, {
    ...sourceOptions,
    timeoutMs: remainingScreenshotStageTimeout(deadlineMs, timing.stageTimeoutMs),
  });
  if (captureSourceStatusRequiresFailure(sourceResolution?.captureSource)) {
    const error = captureSourceFailureMessage(sourceResolution.captureSource);
    pushCaptureTraceError(captureTrace, "owner_window_source_validation", error, {
      attempt: attemptIndex,
      captureSource: sourceResolution.captureSource,
    });
    return {
      image: null,
      captureSource: sourceResolution.captureSource,
      sourceValidationFailed: true,
      error,
    };
  }
  let rect = sourceResolution?.rect || null;
  let captureSource = sourceResolution?.captureSource || null;
  if (!rect) {
    const guestBounds = resolveGuestBoundsCaptureRect(contents);
    if (guestBounds) {
      rect = guestBounds;
      captureSource = buildFallbackVisibleCaptureSource(contents, sourceOptions, "owner_window_guest_bounds", "guest_bounds", rect, "visible webview rect unavailable; using guest bounds");
    }
  }
  if (!rect) {
    const ownerBounds = resolveOwnerContentCaptureRect(ownerWindow);
    if (ownerBounds) {
      rect = ownerBounds;
      captureSource = buildFallbackVisibleCaptureSource(contents, sourceOptions, "owner_window_content_bounds", "owner_content_bounds", rect, "visible webview rect and guest bounds unavailable; using owner content bounds");
    }
  }
  if (!rect) {
    const source = captureSource || buildFallbackVisibleCaptureSource(contents, sourceOptions, "owner_window_rect_unavailable", "unavailable", null, "visible webview capture rect is unavailable");
    pushCaptureTraceError(captureTrace, "owner_window_rect_unavailable", "visible webview capture rect is unavailable", { attempt: attemptIndex, captureSource: source });
    return { image: null, captureSource: source };
  }

  // Owner-window/host pixels are diagnostic-only and are never trusted as
  // model-visible browser content. Do not steal native focus in this public
  // screenshot path just to collect untrusted fallback pixels.

  const attempts = [
    { stage: "owner_window_stay_hidden", run: () => captureTarget.capturePage(rect, { stayHidden: true, stayAwake: true }) },
    { stage: "owner_window_default", run: () => captureTarget.capturePage(rect) },
  ];
  let lastImage: any = null;
  for (const attempt of attempts) {
    if (screenshotCaptureDeadlineExpired(deadlineMs)) {
      pushCaptureTraceError(captureTrace, attempt.stage, "screenshot capture deadline expired before stage", { attempt: attemptIndex, rect, skipped: true, captureSource });
      break;
    }
    const stageStartedAt = Date.now();
    const stageTimeoutMs = remainingScreenshotStageTimeout(deadlineMs, timing.stageTimeoutMs);
    try {
      const image = await runCaptureStageWithTimeout(
        attempt.stage,
        attempt.run,
        stageTimeoutMs
      );
      lastImage = image;
      const stageCaptureSource = captureSource ? {
        ...captureSource,
        method: attempt.stage,
        actual: { ...(captureSource.actual || {}), captureTarget: captureTargetName, rect },
      } : null;
      pushCaptureTrace(captureTrace, attempt.stage, image, captureTimingExtra(stageStartedAt, { attempt: attemptIndex, rect, timeout_ms: stageTimeoutMs, captureSource: stageCaptureSource }));
      if (hasNonEmptyCapturedImage(image)) {
        return { image, captureSource: stageCaptureSource };
      }
    } catch (captureError) {
      pushCaptureTraceError(captureTrace, attempt.stage, captureError, captureTimingExtra(stageStartedAt, { attempt: attemptIndex, rect, timeout_ms: stageTimeoutMs, captureSource }));
      // Try the next capture variant. Some Electron/OS combinations return
      // empty images instead of throwing when stayHidden capture is unsupported.
    }
  }
  return { image: lastImage, captureSource };
}


async function resolveInputViewportSize(contents: any, options: any = {}) {
  const sourceResolution = await resolveVisibleWebviewCaptureSource(contents, options);
  if (sourceResolution?.rect && !captureSourceStatusRequiresFailure(sourceResolution.captureSource)) {
    const captureRect = sourceResolution.rect;
    return { width: captureRect.width, height: captureRect.height, captureRect, captureSource: sourceResolution.captureSource };
  }
  if (captureSourceStatusRequiresFailure(sourceResolution?.captureSource)) {
    return { width: 0, height: 0, captureRect: null, captureSource: sourceResolution.captureSource };
  }

  const bounds = normalizeCaptureRect(safeInvoke(contents, "getBounds"));
  if (bounds) {
    return {
      width: bounds.width,
      height: bounds.height,
      captureRect: bounds,
      captureSource: buildFallbackVisibleCaptureSource(contents, options, "input_viewport_guest_bounds", "guest_bounds", bounds, "visible webview rect unavailable; using guest bounds"),
    };
  }

  const ownerWindow =
    safeInvoke(contents, "getOwnerBrowserWindow") || safeInvoke(contents?.hostWebContents, "getOwnerBrowserWindow");
  const contentBounds = normalizeCaptureRect(safeInvoke(ownerWindow, "getContentBounds"));
  if (contentBounds) {
    return {
      width: contentBounds.width,
      height: contentBounds.height,
      captureRect: contentBounds,
      captureSource: buildFallbackVisibleCaptureSource(contents, options, "input_viewport_owner_content_bounds", "owner_content_bounds", contentBounds, "visible webview rect and guest bounds unavailable; using owner content bounds"),
    };
  }

  return { width: 0, height: 0, captureRect: null, captureSource: sourceResolution?.captureSource || null };
}

function createAIBrowserControlService({
  capturePageWhenReadyImpl = capturePageWhenReady,
  waitForStableCaptureImpl = waitForStableCapture,

  applyVisibleBrowserPageCompatibilityImpl = applyVisibleBrowserPageCompatibility,
  electronWebContents,
  logger = console,
  aiViewport: aiViewportOption = null,
  clipboard = null,
  ClipboardItem = null,
  nativeImage = null,
  platform = process.platform,
  protectedOwnerOtpOrigin,
  contextMenuClaims = createAiContextMenuClaims(),
}: AIBrowserControlOptions = {} as AIBrowserControlOptions) {
  if (!electronWebContents || typeof electronWebContents.fromId !== "function") {
    throw new Error("createAIBrowserControlService requires Electron webContents");
  }

  const defaultAiViewport = resolveAIBrowserViewport(aiViewportOption);
  let currentViewportProfile = normalizeAIBrowserViewportProfile({
    mode: "fixed",
    preset: defaultAiViewport.name,
    ai_viewport_css_px: { width: defaultAiViewport.width, height: defaultAiViewport.height },
    page_viewport_css_px: { width: defaultAiViewport.width, height: defaultAiViewport.height },
  }, defaultAiViewport);
  const aiViewportForInput = (inputViewport: any) => resolveViewportForProfile(currentViewportProfile, inputViewport, defaultAiViewport);
  const registeredWebviews = new Map<string, any>();
  const targetGroups = new Map<string, any>();
  const protectedOwnerOtp = createProtectedOwnerOtp(protectedOwnerOtpOrigin);
  const targetBootId = require("crypto").randomUUID();
  let nextTargetGeneration = 1;
  const rawMouseDownByViewport = new Map<string, { x: number; y: number; button: string }>();
  const contextMenuOnMouseUp = contextMenuOpensOnMouseUp(platform);
  // Chromium on Windows starts middle-click autoscroll on a middle press outside links in a scrollable
  // page; no auxclick follows and the next press is eaten (measured 2026-09-23, Electron 44).
  const middleClickMayAutoscroll = platform === "win32";
  const observedStateByViewport = new Map<string, any>();
  const pendingDialogResponseByViewport = new Map<string, { action: string; promptText?: string | null; armedAt: string }>();
  const activeJavaScriptDialogByViewport = new Map<string, any>();
  const javascriptDialogWaitersByViewport = new Map<string, Set<(dialog: any) => void>>();
  // Intercepted file choosers and interception leases per registration key (fileChooserGuard.ts).
  const fileChooserGuard = createFileChooserGuard({ log: (message: string, detail?: any) => logDebug(message, detail) });
  // The chooser lease of the guest command running on a webContents, for its input paths to extend,
  // with the C3 guard state the command reports and its input paths refuse against.
  const fileChooserContextByContents = new WeakMap<any, { key: string; lease: any; frameSpec: any; guard: any }>();

  function captureSourceOptionsFor(viewportId: any, contents: any) {
    const normalizedViewportId = normalizeText(viewportId);
    const registration = getRegistration(normalizedViewportId);
    return {
      viewportId: normalizedViewportId,
      expectedGuestId: registration?.guestId || contents?.id,
      expectedHostId: registration?.hostId || contents?.hostWebContents?.id,
    };
  }

  function logInfo(message: any) {
    if (logger && typeof logger.info === "function") {
      logger.info(message);
      return;
    }
    if (logger && typeof logger.log === "function") {
      logger.log(message);
    }
  }

  function logDebug(message: any, detail?: any) {
    if (logger && typeof logger.debug === "function") {
      logger.debug(message, detail);
      return;
    }
    if (logger && typeof logger.log === "function") {
      logger.log(message, detail);
    }
  }

  function logError(message: any, error: any) {
    if (logger && typeof logger.error === "function") {
      logger.error(message, error);
    }
  }

  function observedStateForViewport(viewportId: any) {
    const normalizedViewportId = normalizeText(viewportId);
    const current = observedStateByViewport.get(normalizedViewportId) || emptyObservedState();
    observedStateByViewport.set(normalizedViewportId, current);
    return current;
  }

  function clearPendingDialogResponse(viewportId: any) {
    pendingDialogResponseByViewport.delete(normalizeText(viewportId));
  }

  /** The per-tab state key of a viewport id; a tab group keeps its state under the active tab's key. */
  function registrationKeyFor(viewportId: any) {
    const id = normalizeText(viewportId);
    const group = targetGroups.get(id);
    return normalizeText(group?.targets.get(group.activeTargetId)?.key) || id;
  }

  /** An armed dialog answer covers the next page action only. A page action that reached the page and
   * finished without a dialog clears the arm it started with and reports it as unused_dialog_answer, so no
   * later dialog is answered by a stale arm. The arm is left alone when the command never reached the page,
   * when a dialog consumed it or still holds the page, and for every command that is not one of the AI's own
   * page actions - see AI_BROWSER_PAGE_ACTIONS_THAT_SPEND_A_DIALOG_ANSWER. */
  function expireUnusedDialogAnswer(registrationKey: string, armed: any, reachedPage: boolean, result: any) {
    if (!armed || !reachedPage) return result;
    if (pendingDialogResponseByViewport.get(registrationKey) !== armed) return result;
    if (activeJavaScriptDialogByViewport.has(registrationKey)) return result;
    const errorCode = normalizeText(result?.error_code);
    if (errorCode === "browser_dialog_open" || errorCode === "browser_dialog_opened") return result;
    pendingDialogResponseByViewport.delete(registrationKey);
    const unused = {
      armed: false,
      action: armed.action,
      prompt_text: armed.promptText ?? null,
      armed_at: armed.armedAt,
      applies_to: "next_page_action",
      cleared: true,
      reason: "no_dialog_opened",
    };
    if (!result || typeof result !== "object" || Array.isArray(result)) {
      logDebug("[AI Browser] cleared an armed dialog answer that no page action used", { registrationKey, unused });
      return result;
    }
    return { ...result, unused_dialog_answer: unused };
  }

  /** Whether this guest command spends an armed dialog answer. Raw input opts out for pointer moves alone:
   * the backend aims the pointer with its own mousemove before every targeted click. */
  function commandSpendsArmedDialogAnswer(label: any, options: any) {
    if (typeof options?.spendsDialogAnswer === "boolean") return options.spendsDialogAnswer;
    return AI_BROWSER_PAGE_ACTIONS_THAT_SPEND_A_DIALOG_ANSWER.has(normalizeText(label));
  }

  function armDialogResponse(viewportId: any, action: string, options: any = {}) {
    const normalizedViewportId = normalizeText(viewportId);
    const normalizedAction = normalizeText(action);
    if (!normalizedViewportId) {
      return { success: false, error: "Viewport ID is required" };
    }
    if (!["accept", "dismiss"].includes(normalizedAction)) {
      return { success: false, error: "Dialog response action must be accept or dismiss" };
    }
    const armedAnswer = {
      action: normalizedAction,
      promptText: dialogPromptTextFromOptions(options),
      armedAt: new Date().toISOString(),
    };
    pendingDialogResponseByViewport.set(normalizedViewportId, armedAnswer);
    return {
      success: true,
      action: normalizedAction,
      status: "armed",
      armed: true,
      // The answer covers the next page action only; one that opens no dialog hands it back.
      applies_to: "next_page_action",
      // Contract C4: the same four keys the unused report hands back.
      prompt_text: armedAnswer.promptText ?? null,
      armed_at: armedAnswer.armedAt,
      dialog_type: "javascript_or_beforeunload",
      viewportId: normalizedViewportId,
    };
  }

  async function sendDebuggerCommand(contents: any, command: string, params: any = {}) {
    const browserDebugger = contents?.debugger;
    if (!browserDebugger || typeof browserDebugger.sendCommand !== "function") {
      return { ok: false, error: "Electron debugger is unavailable for this webContents" };
    }
    try {
      const result = await browserDebugger.sendCommand(command, params);
      return { ok: true, result };
    } catch (error) {
      return { ok: false, error: (error as Error)?.message || String(error) };
    }
  }

  async function handleJavaScriptDialogResponse(viewportId: any, contents: any, action: string, options: any = {}) {
    const normalizedViewportId = normalizeText(viewportId);
    const normalizedAction = normalizeText(action);
    if (!["accept", "dismiss"].includes(normalizedAction)) {
      return { success: false, error: "Dialog response action must be accept or dismiss" };
    }
    const pendingDialog = activeJavaScriptDialogByViewport.get(normalizedViewportId) || null;
    const accepted = normalizedAction === "accept";
    const promptText = dialogPromptTextFromOptions(options);
    const commandPayload: Record<string, any> = { accept: accepted };
    if (accepted && promptText !== null) {
      commandPayload["promptText"] = promptText;
    }
    const commandResult = await sendDebuggerCommand(contents, "Page.handleJavaScriptDialog", commandPayload);
    if (!commandResult.ok) {
      if (!pendingDialog) {
        return null;
      }
      return {
        success: false,
        error: commandResult.error || "Failed to handle JavaScript dialog",
        error_code: "browser_dialog_control_failed",
        action: normalizedAction,
        status: "failed",
        dialog_type: pendingDialog.type,
        dialog_id: pendingDialog.dialog_id,
        viewportId: normalizedViewportId,
      };
    }
    const handledDialog = pendingDialog || dialogEventPayload("dialog", "Active JavaScript dialog", {
      dialog_id: `javascript-untracked-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
      source: "cdp",
      method: "cdp.Page.handleJavaScriptDialog",
      untracked: true,
    });
    activeJavaScriptDialogByViewport.delete(normalizedViewportId);
    clearPendingDialogResponse(normalizedViewportId);
    const handledPayload = {
      ...handledDialog,
      status: accepted ? "accepted" : "dismissed",
      accepted,
      dismissed: !accepted,
      response_action: normalizedAction,
      response_armed_at: normalizeText(options?.armedAt) || null,
      handled_at: new Date().toISOString(),
      prompt_text: promptText,
      method: "cdp.Page.handleJavaScriptDialog",
    };
    recordObservedEvent(normalizedViewportId, "dialog", handledPayload);
    return {
      success: true,
      action: normalizedAction,
      status: "handled",
      dialog_type: handledDialog.type,
      dialog_id: handledDialog.dialog_id,
      message: handledDialog.message,
      accepted,
      dismissed: !accepted,
      viewportId: normalizedViewportId,
    };
  }

  function waitForJavaScriptDialog(registrationKey: string) {
    let wake: (dialog: any) => void = () => undefined;
    const opened = new Promise<any>((resolve) => { wake = resolve; });
    const waiters = javascriptDialogWaitersByViewport.get(registrationKey) || new Set();
    waiters.add(wake);
    javascriptDialogWaitersByViewport.set(registrationKey, waiters);
    return {
      opened,
      cancel() {
        waiters.delete(wake);
        if (!waiters.size && javascriptDialogWaitersByViewport.get(registrationKey) === waiters) javascriptDialogWaitersByViewport.delete(registrationKey);
      },
    };
  }

  /** Whether one of the AI's own page commands is running on this tab right now.
   * A stalling command registers a dialog waiter for the whole time it is on the
   * page, so the waiter set is the honest answer to "did we cause this dialog?". */
  function kaitPageActionIsRunning(registrationKey: any) {
    return (javascriptDialogWaitersByViewport.get(normalizeText(registrationKey))?.size ?? 0) > 0;
  }

  function javascriptDialogPausedResult(dialog: any, label: string, interrupted: boolean) {
    const type = normalizeText(dialog?.type) || "dialog";
    return {
      success: false,
      error_code: interrupted ? "browser_dialog_opened" : "browser_dialog_open",
      error: interrupted
        ? `A JavaScript ${type} dialog opened during ${label}; the page is paused until the dialog is answered`
        : `A JavaScript ${type} dialog is open; the page is paused until the dialog is answered`,
      side_effect_started: interrupted,
      // Contract C4: the owner's own browser only lets the AI answer what a KAIT
      // action opened, so every runtime has to state which kind this is.
      opened_during_kait_action: typeof dialog?.opened_during_kait_action === "boolean"
        ? dialog.opened_during_kait_action
        : interrupted,
      dialog: {
        dialog_id: dialog?.dialog_id ?? null,
        type,
        message: dialog?.message ?? "",
        default_prompt: dialog?.default_prompt ?? null,
        url: dialog?.url ?? null,
      },
      recovery: {
        next_action: "dialog_accept_or_dialog_dismiss",
        safe_retry: !interrupted,
        hint: interrupted
          ? "The action already reached the page, so do not repeat it. Answer the dialog with dialog_accept or dialog_dismiss."
          : "Nothing was sent to the page. Answer the dialog with dialog_accept or dialog_dismiss, then retry.",
      },
    };
  }

  /** Run guest work, but return as soon as a JavaScript dialog pauses the page it runs on. */
  async function runUntilJavaScriptDialog(registrationKey: string, label: string, work: () => Promise<any>) {
    const dialog = waitForJavaScriptDialog(registrationKey);
    try {
      const pending = Promise.resolve().then(work);
      const outcome: { result?: any; opened?: any } = await Promise.race([
        pending.then((result: any) => ({ result })),
        dialog.opened.then((opened: any) => ({ opened })),
      ]);
      if (!outcome.opened) return outcome.result;
      // The paused page resumes this work once the dialog is answered; its result is stale then.
      pending.catch((error: any) => logDebug(`[AI Browser] ${label} settled after a JavaScript dialog paused it`, error));
      return javascriptDialogPausedResult(outcome.opened, label, true);
    } finally {
      dialog.cancel();
    }
  }

  function recordObservedEvent(viewportId: any, kind: string, payload: any = {}) {
    const normalizedViewportId = normalizeText(viewportId);
    if (!normalizedViewportId) return;
    const state = observedStateForViewport(normalizedViewportId);
    const event = observedEventBase(kind, payload);
    if (kind === "console") {
      state.console.push(event);
      state.console = trimObservedList(state.console, OBSERVED_STATE_CAPS.console);
    } else if (kind === "page_error") {
      state.page_errors.push(event);
      state.page_errors = trimObservedList(state.page_errors, OBSERVED_STATE_CAPS.pageErrors);
    } else if (kind === "network") {
      state.network.push(event);
      state.network = trimObservedList(state.network, OBSERVED_STATE_CAPS.network);
    } else if (kind === "file_chooser") {
      state.file_choosers = trimObservedList([...(Array.isArray(state.file_choosers) ? state.file_choosers : []), event], OBSERVED_STATE_CAPS.fileChoosers);
    } else if (kind === "dialog") {
      if (normalizeText(event.status || "pending") === "pending") {
        state.dialogs.pending = event;
      } else {
        state.dialogs.recent.push(event);
        state.dialogs.recent = trimObservedList(state.dialogs.recent, OBSERVED_STATE_CAPS.dialogsRecent);
        if (state.dialogs.pending && (!state.dialogs.pending.dialog_id || state.dialogs.pending.dialog_id === event.dialog_id)) {
          state.dialogs.pending = null;
        }
      }
    }
    observedStateByViewport.set(normalizedViewportId, state);
  }

  /** Page.fileChooserOpened arrives only while interception is on; the event's session owns its backendNodeId. */
  function recordInterceptedFileChooser(viewportId: string, contents: any, params: any, sessionId: any) {
    const record = fileChooserGuard.recordEvent(viewportId, Number.isInteger(contents?.id) ? contents.id : null,
      "Page.fileChooserOpened", params, typeof sessionId === "string" && sessionId ? sessionId : undefined);
    if (!record) return;
    recordObservedEvent(viewportId, "file_chooser", {
      seq: record.seq, mode: record.mode, kind: record.kind, frame_id: record.frameId,
      out_of_process_frame: record.sessionId !== undefined, intercepted: true, method: "cdp.Page.fileChooserOpened",
    });
  }

  function removeObservedListeners(registration: any) {
    if (!registration || !Array.isArray(registration.observedListeners)) return;
    for (const item of registration.observedListeners) {
      const contents = resolveContentsById(item.contentsId);
      const source = item.target === "debugger" ? contents?.debugger : contents;
      if (source && typeof source.removeListener === "function") {
        source.removeListener(item.event, item.listener);
      }
    }
    if (registration.debuggerAttachedByService && registration.debuggerAttachedContentsId) {
      const contents = resolveContentsById(registration.debuggerAttachedContentsId);
      const browserDebugger = contents?.debugger;
      try {
        if (browserDebugger && typeof browserDebugger.isAttached === "function" && browserDebugger.isAttached() && typeof browserDebugger.detach === "function") {
          browserDebugger.detach();
        }
      } catch {}
    }
    registration.observedListeners = [];
    registration.debuggerAttachedContentsId = null;
    registration.debuggerAttachedByService = false;
  }

  function ensureGuestObservedListeners(viewportId: any, contents: any) {
    const normalizedViewportId = normalizeText(viewportId);
    const registration = getRegistration(normalizedViewportId);
    if (!registration || !contents || typeof contents.on !== "function") return;
    if (registration.observedContentsId === contents.id && Array.isArray(registration.observedListeners) && registration.observedListeners.length > 0) {
      return;
    }
    removeObservedListeners(registration);
    registration.observedContentsId = contents.id;
    registration.observedListeners = [];

    const addObservedListener = (event: string, listener: (...args: any[]) => void) => {
      contents.on(event, listener);
      registration.observedListeners.push({ contentsId: contents.id, event, listener });
    };
    const addDebuggerListener = (event: string, listener: (...args: any[]) => void) => {
      const browserDebugger = contents?.debugger;
      if (!browserDebugger || typeof browserDebugger.on !== "function") return false;
      browserDebugger.on(event, listener);
      registration.observedListeners.push({ contentsId: contents.id, event, listener, target: "debugger" });
      return true;
    };

    addObservedListener("console-message", (event: any, level: any, message: any, line: any, sourceId: any) => {
      // Electron 35+ puts details on Event; positional args support the 31 rollback host.
      if (typeof event?.message === "string") {
        ({ level, message, lineNumber: line, sourceId } = event);
      }
      recordObservedEvent(normalizedViewportId, "console", {
        level: consoleLevelName(level),
        message: normalizeObservedMessage(message),
        line: Number.isFinite(Number(line)) ? Number(line) : null,
        source: normalizeText(sourceId) || null,
      });
    });
    addObservedListener("render-process-gone", (_event: any, details: any = {}) => {
      recordObservedEvent(normalizedViewportId, "page_error", {
        message: normalizeObservedMessage(details?.reason || "render process gone"),
        reason: normalizeText(details?.reason) || null,
        exit_code: Number.isFinite(Number(details?.exitCode)) ? Number(details.exitCode) : null,
      });
    });
    addObservedListener("unresponsive", () => {
      recordObservedEvent(normalizedViewportId, "page_error", { message: "WebContents became unresponsive" });
    });
    addObservedListener("did-fail-load", (_event: any, errorCode: any, errorDescription: any, validatedURL: any, isMainFrame: any) => {
      recordObservedEvent(normalizedViewportId, "network", {
        failed: true,
        status: "failed",
        error_code: errorCode,
        error: normalizeObservedMessage(errorDescription),
        url: normalizeText(validatedURL),
        is_main_frame: Boolean(isMainFrame),
      });
    });
    addObservedListener("did-fail-provisional-load", (_event: any, errorCode: any, errorDescription: any, validatedURL: any, isMainFrame: any) => {
      recordObservedEvent(normalizedViewportId, "network", {
        failed: true,
        status: "failed",
        provisional: true,
        error_code: errorCode,
        error: normalizeObservedMessage(errorDescription),
        url: normalizeText(validatedURL),
        is_main_frame: Boolean(isMainFrame),
      });
    });

    const browserDebugger = contents?.debugger;
    if (browserDebugger && typeof browserDebugger.sendCommand === "function") {
      const debuggerMessageListener = async (_event: any, method: any, params: any = {}, sessionId?: any) => {
        const normalizedMethod = normalizeText(method);
        if (normalizedMethod === "Page.fileChooserOpened") {
          recordInterceptedFileChooser(normalizedViewportId, contents, params, sessionId);
          return;
        }
        if (normalizedMethod === "Page.javascriptDialogOpening") {
          const pendingPayload = javascriptDialogEventPayload(params, {
            opened_during_kait_action: kaitPageActionIsRunning(normalizedViewportId),
          });
          activeJavaScriptDialogByViewport.set(normalizedViewportId, pendingPayload);
          recordObservedEvent(normalizedViewportId, "dialog", pendingPayload);
          const response = pendingDialogResponseByViewport.get(normalizedViewportId) || null;
          if (response) {
            await handleJavaScriptDialogResponse(normalizedViewportId, contents, response.action, {
              promptText: response.promptText,
              armedAt: response.armedAt,
            });
          }
          if (activeJavaScriptDialogByViewport.get(normalizedViewportId) === pendingPayload) {
            for (const wake of javascriptDialogWaitersByViewport.get(normalizedViewportId) || []) wake(pendingPayload);
          }
          return;
        }
        if (normalizedMethod === "Page.javascriptDialogClosed") {
          const pendingDialog = activeJavaScriptDialogByViewport.get(normalizedViewportId);
          if (!pendingDialog) return;
          const accepted = Boolean(params?.result);
          activeJavaScriptDialogByViewport.delete(normalizedViewportId);
          recordObservedEvent(normalizedViewportId, "dialog", {
            ...pendingDialog,
            status: accepted ? "accepted" : "dismissed",
            accepted,
            dismissed: !accepted,
            user_input: typeof params?.userInput === "string" ? params.userInput : null,
            method: "cdp.Page.javascriptDialogClosed",
          });
        }
      };
      let attachedByService = false;
      try {
        if (typeof browserDebugger.isAttached !== "function" || !browserDebugger.isAttached()) {
          if (typeof browserDebugger.attach === "function") {
            browserDebugger.attach("1.3");
            attachedByService = true;
          }
        }
        if (addDebuggerListener("message", debuggerMessageListener)) {
          // A detach ends every CDP session, and with it their file chooser interception.
          addDebuggerListener("detach", () => fileChooserGuard.forgetSessions(normalizedViewportId));
          registration.debuggerAttachedContentsId = contents.id;
          registration.debuggerAttachedByService = attachedByService;
          const enableResult = browserDebugger.sendCommand("Page.enable");
          if (enableResult && typeof enableResult.catch === "function") {
            enableResult.catch((error: any) => logDebug("[AI Browser] Page.enable debugger command failed", error));
          }
        }
      } catch (error) {
        logDebug("[AI Browser] JavaScript dialog debugger observer unavailable", error);
      }
    }

    addObservedListener("will-prevent-unload", (event: any) => {
      const response = pendingDialogResponseByViewport.get(normalizedViewportId) || null;
      if (response) {
        clearPendingDialogResponse(normalizedViewportId);
      }
      const accepted = response?.action === "accept";
      const dialogId = `beforeunload-${Date.now()}`;
      if (accepted && event && typeof event.preventDefault === "function") {
        event.preventDefault();
      }
      const pendingPayload = dialogEventPayload("beforeunload", "Page requested confirmation before unload", {
        dialog_id: dialogId,
        response_action: response?.action || null,
        response_armed_at: response?.armedAt || null,
        source: "electron",
        method: "electron.will-prevent-unload",
      });
      recordObservedEvent(normalizedViewportId, "dialog", pendingPayload);
      // Electron settles this one here and it is never shown, so it can never be answered afterwards:
      // without preventDefault the default keeps the page, exactly what an armed dismiss produces. Recording
      // the outcome at once is what stops get_state from reporting a pending dialog nothing can answer.
      recordObservedEvent(normalizedViewportId, "dialog", {
        ...pendingPayload,
        status: accepted ? "accepted" : "dismissed",
        accepted,
        dismissed: !accepted,
        method: accepted ? "electron.will-prevent-unload.preventDefault" : "electron.will-prevent-unload.default",
      });
    });
  }

  function getRegistration(viewportId: any) {
    const id = normalizeText(viewportId);
    const group = targetGroups.get(id);
    const entry = group?.targets.get(group.activeTargetId);
    return registeredWebviews.get(entry?.key || id);
  }

  function resolveContentsById(contentsId: any) {
    if (!contentsId) return null;
    try {
      const contents = electronWebContents.fromId(contentsId);
      if (!contents || contents.isDestroyed()) return null;
      return contents;
    } catch {
      return null;
    }
  }

  function clearRegistration(viewportId: any) {
    const normalizedViewportId = normalizeText(viewportId);
    const registration = registeredWebviews.get(normalizedViewportId);
    if (!registration) return false;

    const guest = resolveContentsById(registration.guestId);
    if (guest) protectedOwnerOtp.revoke(guest);
    clearPendingDialogResponse(normalizedViewportId);
    activeJavaScriptDialogByViewport.delete(normalizedViewportId);
    fileChooserGuard.clear(normalizedViewportId);

    const hostContents = resolveContentsById(registration.hostId);
    if (hostContents && registration.hostDestroyedListener) {
      hostContents.removeListener("destroyed", registration.hostDestroyedListener);
    }
    removeObservedListeners(registration);

    removeGuestPageCompatibilityListeners(registration);
    observedStateByViewport.delete(normalizedViewportId);

    registeredWebviews.delete(normalizedViewportId);
    return true;
  }

  function pruneDestroyedRegistrations() {
    for (const [viewportId, registration] of Array.from(registeredWebviews.entries())) {
      const hostContents = resolveContentsById(registration.hostId);
      if (!hostContents) {
        clearRegistration(viewportId);
      }
    }
  }

  function ensureGuestBackgroundRendering(viewportId: any, contents: any) {
    if (!contents || typeof contents.setBackgroundThrottling !== "function") {
      return { applied: false, reason: "background_throttling_control_unavailable" };
    }
    try {
      // AI control must remain independent from the human-selected Studio tab.
      // Electron documents that disabling throttling on one WebContents keeps
      // frames drawing/swapping for its BrowserWindow even while backgrounded.
      contents.setBackgroundThrottling(false);
      return { applied: true };
    } catch (error) {
      logError(`[AI Browser] Failed to keep guest rendering in background: ${normalizeText(viewportId)}`, error);
      return {
        applied: false,
        reason: "background_throttling_update_failed",
        error: error instanceof Error ? error.message : String(error),
      };
    }
  }


  function isGuestPageCompatibilityOperationCurrent(
    viewportId: string,
    registration: any,
    contents: any,
    documentEpoch: number,
    operationId: number
  ) {
    return (
      getRegistration(viewportId) === registration &&
      registration.guestId === contents?.id &&
      registration.pageCompatibilityContentsId === contents?.id &&
      registration.pageCompatibilityDocumentEpoch === documentEpoch &&
      registration.pageCompatibilityOperationId === operationId
    );
  }

  function invalidateGuestPageCompatibilityDocument(registration: any) {
    if (!registration) return;
    registration.pageCompatibilityDocumentEpoch = Number(registration.pageCompatibilityDocumentEpoch || 0) + 1;
    registration.pageCompatibilityOperationId = Number(registration.pageCompatibilityOperationId || 0) + 1;
    registration.pageCompatibilityApplied = false;
    registration.pageCompatibilityPending = false;
    registration.pageCompatibilityQueuedPostLoadEpoch = null;
  }

  function applyGuestPageCompatibility(viewportId: any, contents: any, trigger: "registration" | "post_load" = "registration") {
    const normalizedViewportId = normalizeText(viewportId);
    const registration = getRegistration(normalizedViewportId);
    if (
      !registration ||
      registration.guestId !== contents?.id ||
      registration.pageCompatibilityContentsId !== contents?.id ||
      registration.pageCompatibilityApplied
    ) return;
    const documentEpoch = Number(registration.pageCompatibilityDocumentEpoch || 0);
    if (registration.pageCompatibilityPending) {
      if (trigger === "post_load") {
        registration.pageCompatibilityQueuedPostLoadEpoch = documentEpoch;
      }
      return;
    }

    const operationId = Number(registration.pageCompatibilityOperationId || 0) + 1;
    registration.pageCompatibilityOperationId = operationId;
    registration.pageCompatibilityPending = true;
    if (trigger === "post_load" && registration.pageCompatibilityQueuedPostLoadEpoch === documentEpoch) {
      registration.pageCompatibilityQueuedPostLoadEpoch = null;
    }
    const isCurrent = () => isGuestPageCompatibilityOperationCurrent(
      normalizedViewportId,
      registration,
      contents,
      documentEpoch,
      operationId
    );

    Promise.resolve(applyVisibleBrowserPageCompatibilityImpl(contents, { isCurrent })).then((result: any) => {
      if (result?.applied && isCurrent()) {
        registration.pageCompatibilityApplied = true;
        logInfo(`[AI Browser] Applied page compatibility: ${normalizeText(result.compatibility_id)} (${normalizedViewportId})`);
      }
    }).catch((error: any) => {
      if (isCurrent()) {
        logDebug(`[AI Browser] Page compatibility probe failed: ${normalizedViewportId}`, error);
      }
    }).finally(() => {
      if (!isCurrent()) return;
      registration.pageCompatibilityPending = false;
      const shouldRunQueuedPostLoad = (
        !registration.pageCompatibilityApplied &&
        registration.pageCompatibilityQueuedPostLoadEpoch === documentEpoch
      );
      registration.pageCompatibilityQueuedPostLoadEpoch = null;
      if (shouldRunQueuedPostLoad) {
        queueMicrotask(() => {
          if (
            getRegistration(normalizedViewportId) === registration &&
            registration.guestId === contents?.id &&
            registration.pageCompatibilityContentsId === contents?.id &&
            registration.pageCompatibilityDocumentEpoch === documentEpoch &&
            !registration.pageCompatibilityApplied &&
            !registration.pageCompatibilityPending
          ) {
            applyGuestPageCompatibility(normalizedViewportId, contents, "post_load");
          }
        });
      }
    });
  }


  function ensureGuestPageCompatibilityListeners(viewportId: any, contents: any) {
    const normalizedViewportId = normalizeText(viewportId);
    const registration = getRegistration(normalizedViewportId);
    if (!registration || !contents || typeof contents.on !== "function") return;
    if (registration.pageCompatibilityContentsId === contents.id && Array.isArray(registration.pageCompatibilityListeners) && registration.pageCompatibilityListeners.length > 0) {
      return;
    }
    removeGuestPageCompatibilityListeners(registration);
    registration.pageCompatibilityContentsId = contents.id;
    registration.pageCompatibilityListeners = [];
    const addListener = (event: string, listener: (...args: any[]) => void) => {
      contents.on(event, listener);
      registration.pageCompatibilityListeners.push({ contentsId: contents.id, event, listener });
    };
    addListener("did-finish-load", () => applyGuestPageCompatibility(normalizedViewportId, contents, "post_load"));

    addListener("did-start-navigation", (_event: any, _url: any, isInPlace: any, isMainFrame: any) => {
      if (
        isMainFrame !== false &&
        isInPlace !== true &&
        getRegistration(normalizedViewportId) === registration &&
        registration.guestId === contents.id &&
        registration.pageCompatibilityContentsId === contents.id
      ) {
        invalidateGuestPageCompatibilityDocument(registration);
      }
    });
  }

  function removeGuestPageCompatibilityListeners(registration: any) {
    if (!registration) return;
    if (Array.isArray(registration.pageCompatibilityListeners)) {
      for (const item of registration.pageCompatibilityListeners) {
        const contents = resolveContentsById(item.contentsId);
        if (contents && typeof contents.removeListener === "function") {
          contents.removeListener(item.event, item.listener);
        }
      }
    }
    registration.pageCompatibilityListeners = [];
    registration.pageCompatibilityContentsId = null;
    invalidateGuestPageCompatibilityDocument(registration);
  }

  function registerHost(viewportId: any, hostContents: any, options: RegisterHostOptions = {}) {
    const normalizedViewportId = normalizeText(viewportId);
    if (!normalizedViewportId) {
      return { success: false, error: "Viewport ID is required" };
    }
    if (!hostContents || typeof hostContents.id !== "number") {
      return { success: false, error: "Host webContents not available" };
    }

    const preferredGuestContentsId = Number(options.guestContentsId);
    const hasPreferredGuestContentsId =
      Number.isInteger(preferredGuestContentsId) && preferredGuestContentsId > 0;

    let preferredGuestContents: any = null;
    if (hasPreferredGuestContentsId) {
      preferredGuestContents = resolveContentsById(preferredGuestContentsId);
      if (!preferredGuestContents || !isGuestForHost(preferredGuestContents, hostContents.id)) {
        return { success: false, error: "Guest webContents not available" };
      }
    }

    clearRegistration(normalizedViewportId);

    const registration: {
      hostId: number;
      guestId: number | null;
      explicitGuest: boolean;
      hostDestroyedListener: (() => void) | null;
      observedContentsId: number | null;
      observedListeners: any[];
      debuggerAttachedContentsId: number | null;
      debuggerAttachedByService: boolean;

      pageCompatibilityContentsId: number | null;
      pageCompatibilityListeners: any[];

      pageCompatibilityApplied: boolean;
      pageCompatibilityPending: boolean;
      pageCompatibilityDocumentEpoch: number;
      pageCompatibilityOperationId: number;
      pageCompatibilityQueuedPostLoadEpoch: number | null;
    } = {
      hostId: hostContents.id,
      guestId: hasPreferredGuestContentsId ? preferredGuestContentsId : null,
      explicitGuest: hasPreferredGuestContentsId,
      hostDestroyedListener: null,
      observedContentsId: null,
      observedListeners: [],
      debuggerAttachedContentsId: null,
      debuggerAttachedByService: false,

      pageCompatibilityContentsId: null,
      pageCompatibilityListeners: [],

      pageCompatibilityApplied: false,
      pageCompatibilityPending: false,
      pageCompatibilityDocumentEpoch: 0,
      pageCompatibilityOperationId: 0,
      pageCompatibilityQueuedPostLoadEpoch: null,
    };

    registration.hostDestroyedListener = () => {
      clearRegistration(normalizedViewportId);
    };

    hostContents.once("destroyed", registration.hostDestroyedListener);
    registeredWebviews.set(normalizedViewportId, registration);
    if (preferredGuestContents) {
      ensureGuestBackgroundRendering(normalizedViewportId, preferredGuestContents);
    }

    if (preferredGuestContents) {
      ensureGuestPageCompatibilityListeners(normalizedViewportId, preferredGuestContents);
      applyGuestPageCompatibility(normalizedViewportId, preferredGuestContents);
    }
    logInfo(`[AI Browser] Registered viewport: ${normalizedViewportId} -> hostContents: ${hostContents.id}`);
    return { success: true, viewportId: normalizedViewportId };
  }

  function unregisterHost(viewportId: any, expectedGuestContentsId: any = null) {
    const normalizedViewportId = normalizeText(viewportId);
    const registration = getRegistration(normalizedViewportId);
    const expectedGuestId = Number(expectedGuestContentsId);
    if (registration && Number.isInteger(expectedGuestId) && expectedGuestId > 0 && registration.guestId !== expectedGuestId) {
      return { success: true, viewportId: normalizedViewportId, skipped: true, reason: "guest_generation_mismatch" };
    }
    clearRegistration(normalizedViewportId);
    logInfo(`[AI Browser] Unregistered viewport: ${normalizedViewportId}`);
    return { success: true, viewportId: normalizedViewportId };
  }

  function isGuestForHost(contents: any, hostId: any) {
    if (!contents || typeof contents.getType !== "function" || contents.isDestroyed()) return false;
    if (contents.getType() !== "webview") return false;
    return Boolean(contents.hostWebContents && contents.hostWebContents.id === hostId);
  }

  function resolveGuestContents(viewportId: any) {
    const normalizedViewportId = normalizeText(viewportId);
    const registration = getRegistration(normalizedViewportId);
    if (!registration) {
      return { error: "Viewport not registered" };
    }

    if (registration.guestId) {
      const cachedGuest = resolveContentsById(registration.guestId);
      if (cachedGuest && isGuestForHost(cachedGuest, registration.hostId)) {
        ensureGuestBackgroundRendering(normalizedViewportId, cachedGuest);
        ensureGuestObservedListeners(normalizedViewportId, cachedGuest);

        ensureGuestPageCompatibilityListeners(normalizedViewportId, cachedGuest);
        return { contents: cachedGuest };
      }
      removeObservedListeners(registration);
      removeGuestPageCompatibilityListeners(registration);
      if (registration.explicitGuest) {
        return { error: "Registered guest webContents is being replaced" };
      }
      registration.guestId = null;
    }

    const hostContents = resolveContentsById(registration.hostId);
    if (!hostContents) {
      clearRegistration(normalizedViewportId);
      return { error: "Host window is no longer available" };
    }

    const allContents =
      typeof electronWebContents.getAllWebContents === "function" ? electronWebContents.getAllWebContents() : [];
    for (const contents of allContents) {
      if (!isGuestForHost(contents, registration.hostId)) continue;
      registration.guestId = contents.id;
      ensureGuestBackgroundRendering(normalizedViewportId, contents);
      ensureGuestObservedListeners(normalizedViewportId, contents);

      ensureGuestPageCompatibilityListeners(normalizedViewportId, contents);
      registeredWebviews.set(normalizedViewportId, registration);
      return { contents };
    }

    return { error: "Webview not found (yet)" };
  }

  async function resolveGuestContentsWithRetry(viewportId: any, options: any = {}) {
    const timeoutMs = Number.isFinite(options.timeoutMs) ? Number(options.timeoutMs) : 1200;
    const intervalMs = Number.isFinite(options.intervalMs) ? Number(options.intervalMs) : 120;
    const startedAt = Date.now();
    let lastError = "Webview not found (yet)";

    while (Date.now() - startedAt <= timeoutMs) {
      const resolved = resolveGuestContents(viewportId);
      if (resolved.contents) {
        return resolved;
      }
      lastError = normalizeText(resolved.error) || lastError;
      if (lastError && lastError !== "Webview not found (yet)") {
        break;
      }
      await sleep(intervalMs);
    }

    return { error: lastError };
  }

  async function enforceAIBrowserViewportEnvironment(contents: any, options: any = {}) {
    safeInvoke(contents, "setZoomFactor", 1);
    safeInvoke(contents, "setZoomLevel", 0);
    const visualZoomLimit = safeInvoke(contents, "setVisualZoomLevelLimits", 1, 1);
    if (visualZoomLimit && typeof visualZoomLimit.then === "function") {
      const timeoutMs = Math.max(1, Number(options.timeoutMs) || AI_BROWSER_VIEWPORT_ENVIRONMENT_TIMEOUT_MS);
      const stageStartedAt = Date.now();
      try {
        await runCaptureStageWithTimeout(
          "viewport_environment_visual_zoom_limits",
          () => Promise.resolve(visualZoomLimit),
          timeoutMs
        );
        pushCaptureTraceStage(options.captureTrace, "viewport_environment_visual_zoom_limits", captureTimingExtra(stageStartedAt, {
          timeout_ms: timeoutMs,
          ...(options.traceExtra && typeof options.traceExtra === "object" ? options.traceExtra : {}),
        }));
      } catch (zoomLimitError) {
        pushCaptureTraceError(options.captureTrace, "viewport_environment_visual_zoom_limits", zoomLimitError, captureTimingExtra(stageStartedAt, {
          timeout_ms: timeoutMs,
          non_blocking: true,
          ...(options.traceExtra && typeof options.traceExtra === "object" ? options.traceExtra : {}),
        }));
      }
    }
  }

  async function readAIBrowserViewportEnvironment(contents: any) {
    await enforceAIBrowserViewportEnvironment(contents);
    const baseline = {
      devicePixelRatio: 1,
      browserZoomFactor: 1,
      visualViewportScale: 1,
      normalizedDeviceScaleFactor: 1,
    };
    if (!canExecuteDomProbe(contents)) {
      return baseline;
    }
    const script = `
(() => ({
  devicePixelRatio: Number(window.devicePixelRatio || 1),
  browserZoomFactor: 1,
  visualViewportScale: Number(window.visualViewport?.scale || 1),
  innerWidth: Number(window.innerWidth || document.documentElement.clientWidth || 0),
  innerHeight: Number(window.innerHeight || document.documentElement.clientHeight || 0),
  normalizedDeviceScaleFactor: 1
}))()
`;
    try {
      const result = await contents.executeJavaScript(script, true);
      return result && typeof result === "object" ? { ...baseline, ...result } : baseline;
    } catch {
      return baseline;
    }
  }

  async function withGuestContents(viewportId: any, label: any, action: any, options: any = {}) {
    const group = targetGroups.get(normalizeText(viewportId));
    if (group) {
      const entry = group.targets.get(group.activeTargetId);
      if (!entry) return targetFailure("browser_target_ambiguous", "Select a live browser tab first");
      viewportId = entry.key;
    }
    // Per-tab state (dialogs, observed events, held mouse buttons, frame routers) is keyed by
    // this registration key, never by the tab group's viewport id.
    const registrationKey = normalizeText(viewportId);
    const stallsOnDialog = !AI_BROWSER_COMMANDS_UNAFFECTED_BY_DIALOGS.has(label);
    const openDialog = stallsOnDialog ? activeJavaScriptDialogByViewport.get(registrationKey) : null;
    if (openDialog) return javascriptDialogPausedResult(openDialog, label, false);
    // An answer armed before this command belongs to this one page action.
    const armedBeforeAction = stallsOnDialog && commandSpendsArmedDialogAnswer(label, options)
      ? pendingDialogResponseByViewport.get(registrationKey) || null
      : null;
    let reachedPage = false;
    const { contents, error } = await resolveGuestContentsWithRetry(viewportId, options);
    if (error) {
      return { success: false, error };
    }

    const admittedRegistration = getRegistration(viewportId);
    let chooserContext: { key: string; lease: any; frameSpec: any; guard: any } | null = null;
    try {
      await enforceAIBrowserViewportEnvironment(contents);
      if (getRegistration(viewportId) !== admittedRegistration || admittedRegistration?.guestId !== contents.id || contents.isDestroyed()) return targetFailure("browser_target_stale", "Guest registration changed before dispatch");
      // A paused page answers CDP only after its dialog closes, so dialog answers arm without waiting.
      const chooserGuard = FILE_CHOOSER_UNGUARDED_COMMANDS.has(label) ? null : await armFileChooserGuard(registrationKey, contents, stallsOnDialog);
      chooserContext = chooserGuard ? { key: registrationKey, lease: chooserGuard.lease, frameSpec: null, guard: chooserGuard.guard } : null;
      const chooserFloor = fileChooserGuard.floor();
      const run = () => withFileChooserContext(contents, chooserContext, () => action(contents, registrationKey));
      reachedPage = true;
      const result = stallsOnDialog ? await runUntilJavaScriptDialog(registrationKey, label, run) : await run();
      const reportWait = typeof options.fileChooserReportWait === "boolean" ? options.fileChooserReportWait : FILE_CHOOSER_REPORT_WAIT_COMMANDS.has(label);
      // Nothing was intercepted when nothing could be armed: waiting for a report would only
      // add the report wait to every command of a guest whose debugger is not attached.
      const reported = chooserContext?.lease ? await reportFileChooser(chooserContext, contents, chooserFloor, result, reportWait) : result;
      return expireUnusedDialogAnswer(registrationKey, armedBeforeAction, reachedPage,
        withFileChooserGuardState(chooserContext, reported));
    } catch (actionError) {
      const errorMessage = (actionError as Error)?.message || String(actionError);
      if (normalizeText(label).toLowerCase() === "execute" && isTranslationRuntimeUnavailableError(actionError)) {
        logDebug(`[AI Browser] ${label} non-fatal translation runtime unavailable:`, actionError);
        return expireUnusedDialogAnswer(registrationKey, armedBeforeAction, reachedPage, {
          success: false,
          error: errorMessage,
          error_code: "browser_translation_runtime_unavailable",
          nonFatal: true,
          runtimeUnavailable: true,
        });
      }
      logError(`[AI Browser] ${label} error:`, actionError);
      return expireUnusedDialogAnswer(registrationKey, armedBeforeAction, reachedPage, { success: false, error: errorMessage });
    } finally {
      // Interception stays on for a grace period, so a chooser opened by the tail of the action is still caught.
      chooserContext?.lease?.release();
    }
  }

  function fileChooserSendFor(contents: any) {
    return (method: string, params: Record<string, unknown> = {}, sessionId?: string) => contents.debugger.sendCommand(method, params, sessionId);
  }

  /** Turn chooser interception on for the page session, retrying once, and say what state it ended in.
   * Contract C3: the state goes on the result. A guard that failed quietly is how a plain click on an
   * upload button opens a real OS "Open" dialog on the owner's screen with nothing in the answer to say so. */
  async function armFileChooserGuard(registrationKey: string, contents: any, wait: boolean) {
    const browserDebugger = contents?.debugger;
    if (!browserDebugger || typeof browserDebugger.sendCommand !== "function" || readDebuggerAttachedState(browserDebugger) !== true) {
      return { lease: null, guard: fileChooserGuardState(false, GUARD_REASON_CDP_UNAVAILABLE) };
    }
    let lease = await fileChooserGuard.arm(registrationKey, fileChooserSendFor(contents), [undefined], { wait });
    if (wait && !lease.armed) {
      // The usual cause is a session the guest replaced between two commands; one retry re-sends
      // Page.enable on the session this command actually holds.
      logDebug("[AI Browser] file chooser interception did not arm; retrying once", lease.failures);
      lease.release();
      lease = await fileChooserGuard.arm(registrationKey, fileChooserSendFor(contents), [undefined], { wait });
      if (!lease.armed) logDebug("[AI Browser] file chooser interception is unavailable for this command", lease.failures);
    }
    return { lease, guard: leaseGuardState(lease) };
  }

  /** Contract C3: the state is read off the lease, never remembered from arming time. The input's
   * frame chain is armed later (extendFileChooserGuard), and a frame session that refused leaves
   * the click as uncovered as a page session that refused. */
  function leaseGuardState(lease: any) {
    const armed = Boolean(lease?.armed);
    return fileChooserGuardState(armed, armed ? GUARD_REASON_ON : GUARD_REASON_ARM_FAILED, lease);
  }

  /** Contract C3: every command the guard covers reports what interception was doing while it ran.
   * The set is the guard's own - a context exists exactly when the command was guarded - so the
   * report cannot drift away from the coverage the way a second hand-kept list does. */
  function withFileChooserGuardState(context: { guard: any } | null, result: any) {
    if (!context) return result;
    if (!result || typeof result !== "object" || Array.isArray(result)) return result;
    return { ...result, [FILE_CHOOSER_GUARD_KEY]: context.guard };
  }

  /** Contract C3: refuse a click the guard could not cover when that click is one that opens a chooser.
   * Null means "go ahead": interception is on, nothing here opens a chooser, or we could not tell -
   * an ordinary click must never start failing because this probe had nothing to say. */
  async function fileChooserGuardRefusal(contents: any, where: { token?: any; point?: { x: number; y: number } | null }) {
    const context = fileChooserContextByContents.get(contents);
    if (!context || context.guard?.state === GUARD_STATE_ARMED) return null;
    if (!canExecuteDomProbe(contents)) return null;
    const token = typeof where.token === "string" && where.token ? where.token : null;
    let opens: any = null;
    try {
      opens = await runCaptureStageWithTimeout("file chooser target probe",
        () => contents.executeJavaScript(buildUploadChooserTargetScript(token, where.point || null)), 2000);
    } catch (error) {
      logDebug("[AI Browser] file chooser guard could not read the click target", error);
      return null;
    }
    if (!opens || typeof opens !== "object" || opens.opens_chooser !== true) return null;
    const inputToken = typeof opens.element_token === "string" && opens.element_token ? opens.element_token : null;
    return {
      success: false,
      error_code: "browser_upload_chooser_unavailable",
      error: "File chooser interception could not be armed and this target opens a file chooser, so nothing was clicked; "
        + "a system Open dialog would have opened on the owner's screen instead",
      side_effect_started: false,
      sideEffectStarted: false,
      dispatch_state: "not_dispatched",
      [FILE_CHOOSER_GUARD_KEY]: context.guard,
      upload_control: {
        ...(inputToken ? { element_token: inputToken } : {}),
        via: normalizeText(opens.via), multiple: Boolean(opens.multiple), directory: Boolean(opens.directory),
      },
      recovery: {
        safe_retry: true,
        hint: inputToken
          ? `Nothing was clicked. Fill the input directly with upload via=input and target={'element_token': '${inputToken}'}, or retry once this tab's debugger is attached.`
          : "Nothing was clicked. Snapshot and upload to the file input, or retry once this tab's debugger is attached.",
      },
    };
  }

  async function withFileChooserContext(contents: any, context: { key: string; lease: any; frameSpec: any; guard: any } | null, work: () => Promise<any>) {
    if (!context) return work();
    fileChooserContextByContents.set(contents, context);
    try {
      return await work();
    } finally {
      if (fileChooserContextByContents.get(contents) === context) fileChooserContextByContents.delete(contents);
    }
  }

  /** Sessions of the out-of-process frames an input reaches: the named frame chain, or the frames under a
   * top-viewport point or holding focus. Same-process frames are covered by the page session. */
  async function fileChooserFrameSessions(registrationKey: string, contents: any, where: { frame?: any; point?: { x: number; y: number }; focus?: boolean }): Promise<string[]> {
    if (where.frame) {
      const router = frameRouterFor(registrationKey, contents);
      if (!router) throw new Error("Guest CDP transport is unavailable for frame control");
      const resolved = await router.resolve(where.frame);
      if (!resolved || resolved.success === false) throw new Error(resolved?.error || "Frame could not be resolved");
      return Array.from(new Set<string>(resolved.contexts.map((ctx: any) => ctx.sessionId).filter((id: any) => typeof id === "string" && id)));
    }
    if (!where.point && !where.focus) return [];
    let router: any = null;
    return outOfProcessFrameChain({
      evaluateTop: async (expression: string) => (canExecuteDomProbe(contents) ? contents.executeJavaScript(expression) : null),
      send: fileChooserSendFor(contents),
      prepare: async (sessionId: string | undefined) => {
        router = router || frameRouterFor(registrationKey, contents);
        if (router) await router.ensureAutoAttach(sessionId);
      },
      sessionForFrame: (frameId: string) => router?.sessionForFrame(frameId),
      log: logDebug,
    }, where.point ? { point: where.point } : { focus: true });
  }

  /** Input paths call this right before dispatch so a chooser opened inside an out-of-process frame is intercepted too. */
  async function extendFileChooserGuard(contents: any, where: { frame?: any; point?: { x: number; y: number }; focus?: boolean }) {
    const context = fileChooserContextByContents.get(contents);
    if (!context) return;
    if (where.frame) context.frameSpec = where.frame;
    if (!context.lease) return;
    try {
      const sessions = await fileChooserFrameSessions(context.key, contents, where);
      if (sessions.length) await context.lease.extend(sessions);
    } catch (error) {
      logDebug("[AI Browser] file chooser interception could not reach the input's frame", error);
    }
    // The frame chain is part of what this input reaches, so the reported state answers for it too.
    context.guard = leaseGuardState(context.lease);
  }

  /** Register an intercepted chooser's input in the element-token registry of its document (the frame
   * token world for frames) so upload(target=token) fills it directly, without clicking again. */
  async function registerFileChooserTarget(contents: any, record: any, frameSpec: any) {
    const send = fileChooserSendFor(contents);
    const sessionId: string | undefined = record.sessionId;
    const timed = (stage: string, run: () => Promise<any>) => runCaptureStageWithTimeout(`file chooser ${stage}`, run, 2000);
    const objectGroup = makeProbeToken("chooser_target");
    try {
      const tree = sessionId === undefined ? await timed("frame tree", () => send("Page.getFrameTree", {})) : null;
      const inTopDocument = sessionId === undefined && Boolean(record.frameId) && record.frameId === tree?.frameTree?.frame?.id;
      let executionContextId: number | undefined;
      if (!inTopDocument) {
        if (!record.frameId) return null;
        const world = await timed("frame world", () => send("Page.createIsolatedWorld",
          { frameId: record.frameId, worldName: normalizeText(frameSpec?.world_name) || FRAME_TOKEN_WORLD_NAME, grantUniveralAccess: false }, sessionId));
        executionContextId = Number.isInteger(world?.executionContextId) ? Number(world.executionContextId) : undefined;
        if (executionContextId === undefined) return null;
      }
      const resolved = await timed("resolve node", () => send("DOM.resolveNode",
        { backendNodeId: record.backendNodeId, objectGroup, ...(executionContextId === undefined ? {} : { executionContextId }) }, sessionId));
      const objectId = resolved?.object?.objectId;
      if (typeof objectId !== "string" || !objectId) return null;
      const registered = await timed("register", () => send("Runtime.callFunctionOn",
        { objectId, functionDeclaration: REGISTER_ELEMENT_TOKEN_FUNCTION, returnByValue: true }, sessionId));
      const token = registered?.result?.value?.element_token;
      if (typeof token !== "string" || !token) return null;
      return {
        element_token: token,
        ...(inTopDocument ? {} : { frame_id: record.frameId }),
        ...(!inTopDocument && frameSpec ? { frame: { path: frameSpec.path, world_name: frameSpec.world_name } } : {}),
      };
    } catch (error) {
      logDebug("[AI Browser] intercepted file chooser input could not be registered", error);
      return null;
    } finally {
      Promise.resolve(send("Runtime.releaseObjectGroup", { objectGroup }, sessionId))
        .catch((error: any) => logDebug("[AI Browser] file chooser object cleanup unavailable", error));
    }
  }

  /** Contract C2: a command whose input opened a chooser reports it (intercepted, never shown) with the
   * chooser input's element token. A chooser caught after an earlier result is reported once, marked so. */
  async function reportFileChooser(context: { key: string; lease: any; frameSpec: any; guard: any }, contents: any, floor: number, result: any, wait: boolean) {
    let record = fileChooserGuard.latestUnreported(context.key);
    if (!record && wait) {
      await fileChooserGuard.waitFor(context.key, floor, FILE_CHOOSER_LIMITS.reportWaitMs);
      record = fileChooserGuard.latestUnreported(context.key);
    }
    if (!record || !result || typeof result !== "object" || Array.isArray(result)) return result;
    record.reported = true;
    const paused = result.error_code === "browser_dialog_opened" || activeJavaScriptDialogByViewport.has(context.key);
    if (!paused && record.backendNodeId && !record.target) record.target = await registerFileChooserTarget(contents, record, context.frameSpec);
    return {
      ...result,
      file_chooser: fileChooserReport(record, {
        ...(record.seq <= floor ? { opened_before_this_action: true } : {}),
        ...(record.kind === "file_input" && !record.target ? { target_unavailable: true } : {}),
      }),
    };
  }

  function parsePoint(value: any, fallback = 0) {
    const parsed = Number(value);
    return Number.isFinite(parsed) ? parsed : fallback;
  }


  const POINTER_BUTTONS = new Set(["left", "middle", "right"]);

  /** Events that complete one click per button (UI Events: click is primary-only; others fire auxclick). */
  function clickCompletionTypes(button: string) {
    if (button === "right") return ["contextmenu", "auxclick"];
    if (button === "middle") return ["auxclick"];
    return ["click"];
  }

  function clickProbeEventTypes(button: string, clickCount: number) {
    if (button === "left") return ["mousemove", "mousedown", "mouseup", "click", ...(clickCount > 1 ? ["dblclick"] : [])];
    return ["mousemove", "mousedown", "mouseup", ...clickCompletionTypes(button)];
  }

  function mouseButtonCode(button: any) {
    const normalized = normalizeMouseButton(button);
    if (normalized === "middle") return 1;
    if (normalized === "right") return 2;
    return 0;
  }

  /** Held Alt/Control/Meta/Shift for trusted pointer input: Electron names and the CDP bit mask. */
  function pointerModifierInput(value: any) {
    const mask = cdpModifierMask(value);
    const electron = ([[1, "alt"], [2, "control"], [4, "meta"], [8, "shift"]] as const)
      .filter(([bit]) => (mask & bit) !== 0).map(([, name]) => name);
    return { mask, electron, event: electron.length ? { modifiers: electron } : {}, cdp: mask ? { modifiers: mask } : {} };
  }

  function mouseButtonsMask(button: any) {
    const normalized = normalizeMouseButton(button);
    if (normalized === "middle") return 4;
    if (normalized === "right") return 2;
    return 1;
  }

  /** Electron input for a move while `button` is held: Blink drops drag state on a button-less move. */
  function heldMouseMoveInput(button: any, keyboardModifiers: string[] = []) {
    const normalized = normalizeMouseButton(button);
    const held = ["left", "middle", "right"].includes(normalized) ? normalized : "left";
    return { button: held, modifiers: [...keyboardModifiers, `${held}buttondown`] };
  }

  function canExecuteDomProbe(contents: any) {
    return contents && typeof contents.executeJavaScript === "function";
  }

  /** Where a DOM probe runs: the top document's main world, or a frame document's world. */
  type DomEvaluator = ((script: string) => Promise<any>) | null;

  function mainWorldEvaluator(contents: any): DomEvaluator {
    return canExecuteDomProbe(contents) ? (script: string) => contents.executeJavaScript(script, true) : null;
  }

  function buildDomTargetMatcherSource() {
    return `
  const textOf = (node) => {
    const raw = (node ?? '').toString().replace(/\\s+/g, ' ').trim();
    if (!raw) return null;
    return raw.length > 180 ? raw.slice(0, 180) : raw;
  };
  const normalize = (value) => textOf(value)?.toLowerCase() || '';
  const deriveRole = (el) => {
    const explicit = textOf(el?.getAttribute?.('role'));
    if (explicit) return explicit.toLowerCase();
    const tag = String(el?.tagName || '').toLowerCase();
    if (tag === 'button') return 'button';
    if (tag === 'textarea') return 'textbox';
    if (tag === 'select') return 'combobox';
    if (tag === 'a' && el.hasAttribute('href')) return 'link';
    if (tag === 'input') {
      const type = String(el.getAttribute('type') || 'text').toLowerCase();
      if (type === 'checkbox') return 'checkbox';
      if (type === 'radio') return 'radio';
      if (type === 'search') return 'searchbox';
      if (type === 'number') return 'spinbutton';
      if (type === 'button' || type === 'submit' || type === 'reset') return 'button';
      return 'textbox';
    }
    return tag || 'generic';
  };
  const nameOf = (el) => textOf(el?.getAttribute?.('aria-label')) || textOf(el?.innerText || el?.textContent) || null;
  const expectedBox = (expected) => {
    if (!expected || typeof expected !== 'object') return null;
    const left = Number.isFinite(Number(expected.left)) ? Number(expected.left) : (Number.isFinite(Number(expected.x)) && Number.isFinite(Number(expected.width)) ? Number(expected.x) - Number(expected.width) / 2 : NaN);
    const top = Number.isFinite(Number(expected.top)) ? Number(expected.top) : (Number.isFinite(Number(expected.y)) && Number.isFinite(Number(expected.height)) ? Number(expected.y) - Number(expected.height) / 2 : NaN);
    const width = Number.isFinite(Number(expected.width)) ? Number(expected.width) : NaN;
    const height = Number.isFinite(Number(expected.height)) ? Number(expected.height) : NaN;
    const right = Number.isFinite(Number(expected.right)) ? Number(expected.right) : left + width;
    const bottom = Number.isFinite(Number(expected.bottom)) ? Number(expected.bottom) : top + height;
    if (![left, top, right, bottom].every(Number.isFinite)) return null;
    return { left, top, right, bottom, width: Math.max(0, right - left), height: Math.max(0, bottom - top) };
  };
  const boxContainsRect = (box, rect) => {
    if (!box || !rect) return false;
    const tolerance = 4;
    const cx = rect.left + rect.width / 2;
    const cy = rect.top + rect.height / 2;
    const centerInside = cx >= box.left - tolerance && cx <= box.right + tolerance && cy >= box.top - tolerance && cy <= box.bottom + tolerance;
    const notAncestorSized = rect.width <= box.width + tolerance * 2 && rect.height <= box.height + tolerance * 2;
    return centerInside && notAncestorSized;
  };
  const resolveExactExpectedElement = (expected) => {
    const elementToken = textOf(expected?.element_token || expected?.elementToken);
    if (!elementToken) return null;
    const registry = window.__KAIT_BROWSER_ELEMENT_TOKENS__;
    const exact = registry?.byToken instanceof Map ? registry.byToken.get(elementToken) : null;
    return exact instanceof Element && exact.isConnected !== false ? exact : null;
  };
  const resolveExpectedElement = (expected) => {
    if (!expected || typeof expected !== 'object') return null;
    const elementToken = textOf(expected.element_token || expected.elementToken);
    if (elementToken) return resolveExactExpectedElement(expected);
    const selector = textOf(expected.selector || expected.selector_hint || expected.cssSelector);
    if (selector) {
      try {
        const selected = document.querySelector(selector);
        if (selected instanceof Element) return selected;
      } catch (_error) {}
    }
    const role = normalize(expected.role);
    const name = normalize(expected.name || expected.text);
    const box = expectedBox(expected);
    const candidates = Array.from(document.querySelectorAll('button,input,select,textarea,a,[role],[aria-label],[contenteditable="true"]'));
    for (const candidate of candidates) {
      if (!(candidate instanceof Element)) continue;
      const actualRole = normalize(deriveRole(candidate));
      const actualName = normalize(nameOf(candidate));
      if (role && actualRole === role && (!name || actualName === name || actualName.includes(name) || name.includes(actualName))) return candidate;
      if (box && boxContainsRect(box, candidate.getBoundingClientRect())) return candidate;
    }
    return null;
  };
  const elementMatchesExpected = (el, expected) => {
    if (!(el instanceof Element) || !expected || typeof expected !== 'object') return false;
    const elementToken = textOf(expected.element_token || expected.elementToken);
    const resolved = resolveExpectedElement(expected);
    if (elementToken) return resolved instanceof Element && (resolved === el || resolved.contains(el));
    if (resolved instanceof Element && (resolved === el || resolved.contains(el))) return true;
    const role = normalize(expected.role);
    const name = normalize(expected.name || expected.text);
    const actualRole = normalize(deriveRole(el));
    const actualName = normalize(nameOf(el));
    if (role && actualRole === role && (!name || actualName === name || actualName.includes(name) || name.includes(actualName))) return true;
    const box = expectedBox(expected);
    if (box && boxContainsRect(box, el.getBoundingClientRect())) return true;
    return false;
  };
`;
  }

  function normalizeExpectedTarget(value: any) {
    return value && typeof value === "object" ? value : null;
  }

  function makeProbeToken(prefix: string) {
    return `kait_${prefix}_${Date.now()}_${Math.random().toString(36).slice(2)}`;
  }

  async function installMouseDispatchProbe(evaluate: DomEvaluator, token: string, eventTypes: string[], x: number, y: number, expectedTarget: any = null) {
    if (!evaluate) return null;
    const script = `
(() => {
  const token = ${JSON.stringify(token)};
  const eventTypes = ${JSON.stringify(eventTypes)};
  const point = { x: ${JSON.stringify(x)}, y: ${JSON.stringify(y)} };
  const expectedTarget = ${JSON.stringify(normalizeExpectedTarget(expectedTarget))};
  ${buildDomTargetMatcherSource()}
  const describe = (el) => {
    if (!(el instanceof Element)) return null;
    const rect = el.getBoundingClientRect();
    return {
      tag: String(el.tagName || '').toLowerCase(),
      id: el.id || null,
      role: el.getAttribute('role') || null,
      name: el.getAttribute('aria-label') || el.innerText || el.textContent || null,
      x: Math.round(rect.left + rect.width / 2),
      y: Math.round(rect.top + rect.height / 2),
      width: Math.round(rect.width),
      height: Math.round(rect.height),
    };
  };
  const root = window.__KAIT_AI_MOUSE_PROBES__ || (window.__KAIT_AI_MOUSE_PROBES__ = {});
  if (root[token]?.listeners) {
    for (const item of root[token].listeners) {
      (item.onWindow ? window : document).removeEventListener(item.type, item.listener, true);
    }
  }
  const initialElement = document.elementFromPoint(point.x, point.y);
  const exactTargetRequired = Boolean(textOf(expectedTarget?.element_token || expectedTarget?.elementToken));
  const exactTarget = exactTargetRequired ? resolveExactExpectedElement(expectedTarget) : null;
  const probe = {
    token,
    point,
    expectedTarget,
    exactTargetRequired,
    exactTargetResolved: !exactTargetRequired || exactTarget instanceof Element,
    initialTarget: describe(initialElement),
    initialTargetMatched: elementMatchesExpected(initialElement, expectedTarget),
    events: [],
    menus: [],
    listeners: [],
  };
  const listener = (event) => {
    // Only trusted input asks for a native menu. A page handler may call preventDefault after this
    // capture listener, so the flag is read when the probe is read.
    if (event.type === 'contextmenu' && event.isTrusted) probe.menus.push(event);
    probe.events.push({
      type: event.type,
      trusted: event.isTrusted === true,
      clientX: Math.round(Number(event.clientX || 0)),
      clientY: Math.round(Number(event.clientY || 0)),
      button: Number(event.button || 0),
      buttons: Number(event.buttons || 0),
      target: describe(event.target),
      targetMatched: elementMatchesExpected(event.target, expectedTarget),
      defaultPrevented: Boolean(event.defaultPrevented),
    });
  };
  for (const type of eventTypes) {
    // A right/middle click completes with contextmenu/auxclick. Pages that block the menu often stop
    // them at window capture; stopPropagation there does not skip other listeners on window.
    const onWindow = type === 'contextmenu' || type === 'auxclick';
    if (onWindow) window.addEventListener(type, listener, true);
    else document.addEventListener(type, listener, true);
    probe.listeners.push({ type, listener, onWindow });
  }
  root[token] = probe;
  return { ok: true, token, point, expectedTarget, exactTargetRequired: probe.exactTargetRequired, exactTargetResolved: probe.exactTargetResolved, initialTarget: probe.initialTarget, initialTargetMatched: probe.initialTargetMatched };
})()
`;
    try {
      const result = await evaluate(script);
      return result && result.ok ? result : null;
    } catch {
      return null;
    }
  }

  async function readMouseDispatchProbe(evaluate: DomEvaluator, token: string, cleanup = true) {
    if (!evaluate) return null;
    const script = `
(() => {
  const token = ${JSON.stringify(token)};
  const cleanup = ${JSON.stringify(cleanup)};
  const root = window.__KAIT_AI_MOUSE_PROBES__ || {};
  const probe = root[token];
  if (!probe) return { ok: false, error: 'probe_not_found', token };
  const point = probe.point || { x: 0, y: 0 };
  const events = Array.isArray(probe.events) ? probe.events.slice() : [];
  const matchedEvents = events.filter((event) => Math.abs(Number(event.clientX || 0) - point.x) <= 3 && Math.abs(Number(event.clientY || 0) - point.y) <= 3);
  const targetMatchedEvents = events.filter((event) => event && event.targetMatched === true);
  const clickCount = events.filter((event) => event && event.type === 'click').length;
  const dblclickCount = events.filter((event) => event && event.type === 'dblclick').length;
  const clickTargetMatched = events.some((event) => event && event.type === 'click' && event.targetMatched === true);
  const contextmenuDefaultPrevented = Array.isArray(probe.menus) ? probe.menus.map((event) => Boolean(event.defaultPrevented)) : [];
  if (cleanup && Array.isArray(probe.listeners)) {
    for (const item of probe.listeners) {
      (item.onWindow ? window : document).removeEventListener(item.type, item.listener, true);
    }
    delete root[token];
  }
  return {
    ok: true,
    token,
    point,
    expectedTarget: probe.expectedTarget || null,
    initialTarget: probe.initialTarget || null,
    initialTargetMatched: Boolean(probe.initialTargetMatched),
    events,
    eventCount: events.length,
    matchedEventCount: matchedEvents.length,
    targetMatchedEventCount: targetMatchedEvents.length,
    observed: events.length > 0,
    matched: matchedEvents.length > 0,
    targetMatched: targetMatchedEvents.length > 0,
    clickObserved: clickCount > 0,
    clickCount,
    dblclickObserved: dblclickCount > 0,
    dblclickCount,
    clickTargetMatched,
    contextmenuDefaultPrevented,
  };
})()
`;
    try {
      const result = await evaluate(script);
      return result && result.ok ? result : null;
    } catch {
      return null;
    }
  }

  async function dispatchDomMouseFallback(evaluate: DomEvaluator, options: any) {
    if (!evaluate) return null;
    const x = parsePoint(options.x);
    const y = parsePoint(options.y);
    const button = normalizeMouseButton(options.button);
    const buttonCode = mouseButtonCode(button);
    const buttons = mouseButtonsMask(button);
    const eventTypes = Array.isArray(options.eventTypes) ? options.eventTypes : [];
    const expectedTarget = normalizeExpectedTarget(options.expectedTarget ?? options.target);
    const script = `
(() => {
  const x = ${JSON.stringify(x)};
  const y = ${JSON.stringify(y)};
  const button = ${JSON.stringify(buttonCode)};
  const buttons = ${JSON.stringify(buttons)};
  const eventTypes = ${JSON.stringify(eventTypes)};
  const expectedTarget = ${JSON.stringify(expectedTarget)};
  ${buildDomTargetMatcherSource()}
  const describe = (el) => {
    if (!(el instanceof Element)) return null;
    const rect = el.getBoundingClientRect();
    return {
      tag: String(el.tagName || '').toLowerCase(),
      id: el.id || null,
      role: el.getAttribute('role') || null,
      name: el.getAttribute('aria-label') || el.innerText || el.textContent || null,
      x: Math.round(rect.left + rect.width / 2),
      y: Math.round(rect.top + rect.height / 2),
      width: Math.round(rect.width),
      height: Math.round(rect.height),
    };
  };
  const pointTarget = document.elementFromPoint(x, y);
  const expectedElement = resolveExpectedElement(expectedTarget);
  const target = expectedElement instanceof Element ? expectedElement : pointTarget;
  if (!(target instanceof Element)) {
    return { ok: false, error: 'No DOM element at input point or expected target', point: { x, y } };
  }
  const rect = target.getBoundingClientRect();
  const dispatchX = Math.round(rect.left + rect.width / 2);
  const dispatchY = Math.round(rect.top + rect.height / 2);
  const targetMatched = elementMatchesExpected(target, expectedTarget);
  const dispatched = [];
  let clickDetail = 0;
  const fire = (type) => {
    if (type === 'click') clickDetail += 1;
    const detail = type === 'dblclick' ? 2 : clickDetail;
    const init = { bubbles: true, cancelable: true, composed: true, view: window, clientX: dispatchX, clientY: dispatchY, screenX: dispatchX, screenY: dispatchY, button, buttons, detail };
    let event;
    if (type.startsWith('pointer') && typeof PointerEvent === 'function') {
      event = new PointerEvent(type, { ...init, pointerId: 1, pointerType: 'mouse', isPrimary: true });
    } else {
      event = new MouseEvent(type, init);
    }
    if (type === 'pointerdown' || type === 'mousedown') {
      try { target.focus?.({ preventScroll: true }); } catch (_error) { try { target.focus?.(); } catch (_nested) {} }
    }
    target.dispatchEvent(event);
    dispatched.push(type);
  };
  for (const type of eventTypes) fire(type);
  return { ok: true, method: 'dom_fallback', point: { x, y }, dispatchPoint: { x: dispatchX, y: dispatchY }, target: describe(target), targetMatched, dispatched };
})()
`;
    try {
      const result = await evaluate(script);
      if (result && result.ok) return result;
      if (result && result.error) return { ok: false, error: result.error };
      return null;
    } catch (error) {
      return { ok: false, error: (error as Error)?.message || String(error) };
    }
  }

  async function sendVerifiedMouseEvents(contents: any, options: any, sender: () => void | Promise<void>): Promise<MouseDispatchResult> {
    const eventTypes = Array.isArray(options.eventTypes) ? options.eventTypes : [];
    const fallbackEventTypes = Array.isArray(options.fallbackEventTypes) ? options.fallbackEventTypes : [];
    const expectedTarget = normalizeExpectedTarget(options.expectedTarget ?? options.target);
    const requireTargetMatch = Boolean(expectedTarget);
    const token = makeProbeToken(String(options.command || "mouse"));
    // Frame targets probe in their own document at frame-local coordinates.
    const evaluate: DomEvaluator = options.evaluate !== undefined ? options.evaluate : mainWorldEvaluator(contents);
    const probe = await installMouseDispatchProbe(evaluate, token, eventTypes, options.x, options.y, expectedTarget);
    const exactTargetRequired = Boolean(expectedTarget && normalizeText(expectedTarget.element_token ?? expectedTarget.elementToken));
    const clickButton = normalizeMouseButton(options.button);
    // Called right before input is sent (a context-menu claim must not outlive input that was never sent).
    const beforeSend = (): AiContextMenuClaim | null => (typeof options.onBeforeSend === "function" ? options.onBeforeSend() : null);
    if (!probe) {
      if (exactTargetRequired) {
        return {
          success: false,
          error: "Snapshot ref exact element could not be verified before input dispatch",
          error_code: "browser_snapshot_ref_stale",
          sideEffectStarted: false,
          dispatchVerification: { verified: false, preflight: true, exactTargetRequired: true, exactTargetResolved: false },
        };
      }
      if (options.requireClick === true && clickButton !== "left") {
        return {
          success: false,
          error: `The page could not be probed, so a ${clickButton} click could not be verified; nothing was sent`,
          error_code: "browser_action_verification_unavailable",
          sideEffectStarted: false,
          recovery: { safe_retry: true, hint: "Nothing reached the page. Check that the page is loaded and scriptable, then retry." },
          dispatchVerification: { verified: false, preflight: true, probeInstalled: false, button: clickButton },
        };
      }
      beforeSend();
      await sender();
      return { success: true, verificationUnavailable: true };
    }
    if (exactTargetRequired && (!probe.exactTargetResolved || !probe.initialTargetMatched)) {
      await readMouseDispatchProbe(evaluate, token, true);
      return {
        success: false,
        error: "Snapshot ref exact element is stale, replaced, or no longer at the resolved input point",
        error_code: "browser_snapshot_ref_stale",
        sideEffectStarted: false,
        dispatchVerification: {
          verified: false,
          preflight: true,
          exactTargetRequired: true,
          exactTargetResolved: Boolean(probe.exactTargetResolved),
          initialTarget: probe.initialTarget || null,
          initialTargetMatched: Boolean(probe.initialTargetMatched),
        },
      };
    }

    const requiredClickCount = Math.max(1, Number.isInteger(options.requiredClickCount) ? Number(options.requiredClickCount) : 1);
    const nonPrimaryClick = options.requireClick === true && clickButton !== "left";
    // A click that starts a main-frame navigation replaces the document that holds the probe.
    // Reading the probe then finds nothing, which used to read as "the click did nothing" and
    // sent a synthetic DOM fallback into the NEW page - a second click the page never asked for.
    // The navigation is the effect, so watch for it across the dispatch.
    let navigationObserved = false;
    const onNavigationStarted = (_event: any, _url: any, isInPlace: any, isMainFrame: any) => {
      if (isMainFrame !== false && isInPlace !== true) navigationObserved = true;
    };
    const canWatchNavigation = typeof contents?.on === "function" && typeof contents?.removeListener === "function";
    if (canWatchNavigation) contents.on("did-start-navigation", onNavigationStarted);
    const menuClaim = beforeSend();
    let nativeVerification: any = null;
    try {
      await sender();
      await sleep(Number.isFinite(options.settleMs) ? Number(options.settleMs) : 35);
      // A pointer move lands on the guest's next frame; pollMs keeps looking instead of one fixed look.
      // A right/middle click is looked at until its contextmenu/auxclick arrived (bounded).
      const pollMs = Number.isFinite(options.pollMs) ? Math.max(0, Number(options.pollMs)) : nonPrimaryClick ? 250 : 0;
      const pollDeadline = Date.now() + pollMs;
      const pollDone = (read: any) => (nonPrimaryClick
        ? nonPrimaryCompletionCount(clickButton, trustedButtonEvents(read, clickButton)) >= requiredClickCount
        : Boolean(read.matched));
      let polled = await readMouseDispatchProbe(evaluate, token, false);
      while (polled && !pollDone(polled) && Date.now() < pollDeadline) {
        await sleep(16);
        polled = await readMouseDispatchProbe(evaluate, token, false);
      }
      nativeVerification = await readMouseDispatchProbe(evaluate, token, true);
    } finally {
      if (canWatchNavigation) contents.removeListener("did-start-navigation", onNavigationStarted);
    }
    if (!nativeVerification && navigationObserved) {
      // The probe's document was replaced by the navigation this click started. Target match
      // cannot be proven across a document swap; that the input reached the page and changed it
      // can be, and that is what the caller needs in order to stop re-clicking.
      return {
        success: true,
        dispatchMethod: "native_navigation",
        dispatchVerification: {
          verified: true,
          nativeObserved: true,
          navigationObserved: true,
          probeLostToNavigation: true,
          targetMatchUnproven: Boolean(requireTargetMatch),
          expectedTarget: expectedTarget || null,
        },
      };
    }
    if (nonPrimaryClick) {
      return verifyNonPrimaryClick(clickButton, nativeVerification, probe, expectedTarget, requiredClickCount, menuClaim);
    }
    const requireDblclick = options.requireDblclick === true;
    const nativeClickCount = Number.isInteger(nativeVerification?.clickCount)
      ? Number(nativeVerification.clickCount)
      : (nativeVerification?.clickObserved ? 1 : 0);
    const nativeDblclickObserved = Boolean(nativeVerification?.dblclickObserved || nativeVerification?.dblclickCount > 0);
    const nativeClickVerified = nativeClickCount >= requiredClickCount;
    const nativeEventVerified = Boolean(
      nativeVerification &&
      (options.requireClick === true ? nativeClickVerified && (!requireDblclick || nativeDblclickObserved) : nativeVerification.matched)
    );
    const probeEvents: any[] = Array.isArray(nativeVerification?.events) ? nativeVerification.events : [];
    // A click reached its target when its press or the click did. A move that met the target
    // first does not count: the page can shift under the arriving pointer (2026-09-22).
    const pressTargetMatched = probeEvents.some((event) => (event?.type === "mousedown" || event?.type === "click") && event?.targetMatched === true);
    const nativeTargetVerified = !requireTargetMatch || Boolean(
      nativeVerification?.clickTargetMatched || (options.requireClick === true ? pressTargetMatched : nativeVerification?.targetMatched),
    );
    const nativeVerified = Boolean(nativeEventVerified && nativeTargetVerified);
    if (nativeVerified) {
      return {
        success: true,
        dispatchMethod: "native",
        dispatchVerification: {
          verified: true,
          nativeObserved: true,
          fallbackApplied: false,
          expectedTarget: expectedTarget || null,
          targetMatched: Boolean(nativeVerification.targetMatched),
          clickTargetMatched: Boolean(nativeVerification.clickTargetMatched),
          initialTarget: nativeVerification.initialTarget || probe.initialTarget || null,
          initialTargetMatched: Boolean(nativeVerification.initialTargetMatched || probe.initialTargetMatched),
          eventCount: nativeVerification.eventCount || 0,
          matchedEventCount: nativeVerification.matchedEventCount || 0,
          targetMatchedEventCount: nativeVerification.targetMatchedEventCount || 0,
          clickObserved: Boolean(nativeVerification.clickObserved),
          clickCount: nativeClickCount,
          dblclickObserved: nativeDblclickObserved,
          dblclickCount: nativeVerification.dblclickCount || 0,
          events: nativeVerification.events || [],
          contextmenuDefaultPrevented: nativeVerification.contextmenuDefaultPrevented || [],
        },
      };
    }

    // A trusted click on another element already acted there; a synthetic click on the target
    // now would be a second click, not a repair. A click that met only the page root missed.
    const strayClick = options.requireClick === true && requireTargetMatch && !pressTargetMatched
      ? probeEvents.find((event) => event?.type === "click" && event?.targetMatched !== true)
      : null;
    const strayTag = normalizeText(strayClick?.target?.tag).toLowerCase();
    if (strayTag && strayTag !== "html" && strayTag !== "body") {
      return {
        success: false,
        error: `The click landed on another element (${strayTag}) than the target, likely because the page moved under the pointer; it was not repeated on the target`,
        error_code: "browser_target_not_actionable",
        reason: "click_landed_elsewhere",
        sideEffectStarted: true,
        dispatchMethod: "native",
        dispatchVerification: {
          verified: false,
          nativeObserved: true,
          fallbackApplied: false,
          expectedTarget: expectedTarget || null,
          clickTarget: strayClick.target,
          events: probeEvents,
        },
      };
    }

    // Never synthesize a DOM click after a navigation: it would land in a different document.
    const fallback = !navigationObserved && fallbackEventTypes.length
      ? await dispatchDomMouseFallback(evaluate, {
        x: options.x,
        y: options.y,
        button: options.button,
        eventTypes: fallbackEventTypes,
        expectedTarget,
      })
      : null;
    if (fallback && fallback.ok && (!requireTargetMatch || fallback.targetMatched === true)) {
      return {
        success: true,
        dispatchMethod: "dom_fallback",
        dispatchVerification: {
          verified: true,
          nativeObserved: Boolean(nativeVerification?.observed),
          fallbackApplied: true,
          expectedTarget: expectedTarget || null,
          targetMatched: Boolean(nativeVerification?.targetMatched || fallback.targetMatched),
          clickTargetMatched: Boolean(nativeVerification?.clickTargetMatched),
          fallbackTargetMatched: Boolean(fallback.targetMatched),
          initialTarget: nativeVerification?.initialTarget || probe.initialTarget || null,
          initialTargetMatched: Boolean(nativeVerification?.initialTargetMatched || probe.initialTargetMatched),
          fallbackTarget: fallback.target || null,
          eventCount: nativeVerification?.eventCount || 0,
          matchedEventCount: nativeVerification?.matchedEventCount || 0,
          targetMatchedEventCount: nativeVerification?.targetMatchedEventCount || 0,
          clickObserved: Boolean(nativeVerification?.clickObserved),
          clickCount: nativeClickCount,
          dblclickObserved: nativeDblclickObserved,
          dblclickCount: nativeVerification?.dblclickCount || 0,
          events: nativeVerification?.events || [],
          fallbackEvents: fallback.dispatched || [],
        },
      };
    }

    return {
      success: false,
      error: fallback?.error || "Mouse input dispatch verification failed",
      error_code: "browser_action_verification_failed",
      dispatchMethod: "native_unverified",
      dispatchVerification: {
        verified: false,
        nativeObserved: Boolean(nativeVerification?.observed),
        fallbackApplied: Boolean(fallback),
        expectedTarget: expectedTarget || null,
        targetMatched: Boolean(nativeVerification?.targetMatched),
        clickTargetMatched: Boolean(nativeVerification?.clickTargetMatched),
        fallbackTargetMatched: Boolean(fallback?.targetMatched),
        initialTarget: nativeVerification?.initialTarget || probe.initialTarget || null,
        initialTargetMatched: Boolean(nativeVerification?.initialTargetMatched || probe.initialTargetMatched),
        eventCount: nativeVerification?.eventCount || 0,
        matchedEventCount: nativeVerification?.matchedEventCount || 0,
        targetMatchedEventCount: nativeVerification?.targetMatchedEventCount || 0,
        clickObserved: Boolean(nativeVerification?.clickObserved),
        clickCount: nativeClickCount,
        dblclickObserved: nativeDblclickObserved,
        dblclickCount: nativeVerification?.dblclickCount || 0,
        events: nativeVerification?.events || [],
        contextmenuDefaultPrevented: nativeVerification?.contextmenuDefaultPrevented || [],
      },
    };
  }

  /** Trusted probe events of this button (the probe records every button's events). */
  function trustedButtonEvents(read: any, button: string): any[] {
    const code = mouseButtonCode(button);
    const events: any[] = Array.isArray(read?.events) ? read.events : [];
    return events.filter((event) => event && event.trusted === true && Number(event.button) === code);
  }

  /** Completed right/middle clicks: the larger of contextmenu and auxclick counts (right), auxclick (middle). */
  function nonPrimaryCompletionCount(button: string, own: any[]) {
    return Math.max(0, ...clickCompletionTypes(button).map((type) => own.filter((event) => event.type === type).length));
  }

  /**
   * Right and middle clicks complete with contextmenu/auxclick, never click (UI Events; Chromium sends
   * no click or dblclick for them). Nothing synthetic is dispatched: a DOM click would run the element's
   * click handlers (a right click "pressed" the button) and a second middle click on a link opened a
   * second tab (2026-09-23, Electron 44). Only trusted events with this button's code count.
   */
  async function verifyNonPrimaryClick(button: string, nativeVerification: any, probe: any, expectedTarget: any, requiredCount: number, menuClaim: AiContextMenuClaim | null): Promise<MouseDispatchResult> {
    const completionTypes = clickCompletionTypes(button);
    const events: any[] = Array.isArray(nativeVerification?.events) ? nativeVerification.events : [];
    const own = trustedButtonEvents(nativeVerification, button);
    const countOf = (type: string) => own.filter((event) => event.type === type).length;
    let completionCount = nonPrimaryCompletionCount(button, own);
    const pressed = own.some((event) => event.type === "mousedown" || event.type === "mouseup") || completionCount > 0;
    // The strongest evidence that a right click completed is this guest's native menu request for it:
    // a page can stop contextmenu/auxclick before any probe sees them (stopImmediatePropagation).
    if (button === "right" && menuClaim && pressed && completionCount < requiredCount) {
      completionCount = Math.max(completionCount, await contextMenuClaims.waitForSuppressed(menuClaim, requiredCount));
    }
    const requireTargetMatch = Boolean(expectedTarget);
    const onTarget = !requireTargetMatch || own.some((event) =>
      (event.type === "mousedown" || completionTypes.includes(event.type)) && event.targetMatched === true);
    const autoscrollSuspected = button === "middle" && middleClickMayAutoscroll
      && countOf("mousedown") > 0 && countOf("mouseup") > 0 && countOf("auxclick") < requiredCount;
    const dispatchVerification = {
      verified: false,
      nativeObserved: Boolean(nativeVerification?.observed),
      fallbackApplied: false,
      expectedTarget: expectedTarget || null,
      targetMatched: requireTargetMatch ? onTarget : Boolean(nativeVerification?.targetMatched),
      initialTarget: nativeVerification?.initialTarget || probe?.initialTarget || null,
      initialTargetMatched: Boolean(nativeVerification?.initialTargetMatched || probe?.initialTargetMatched),
      button,
      completionTypes,
      completionCount,
      requiredCompletionCount: requiredCount,
      ...(button === "right" ? { nativeMenuRequests: menuClaim ? menuClaim.suppressed : 0 } : {}),
      contextmenuDefaultPrevented: Array.isArray(nativeVerification?.contextmenuDefaultPrevented) ? nativeVerification.contextmenuDefaultPrevented : [],
      events,
    };
    if (completionCount >= requiredCount && onTarget) {
      return { success: true, dispatchMethod: "native", dispatchVerification: { ...dispatchVerification, verified: true } };
    }
    const startedRecovery = { safe_retry: false, next_action: "observe_before_retry", hint: `The ${button} button input reached the page. Take a snapshot or screenshot to see what it did before repeating it.` };
    const stray = requireTargetMatch && !onTarget
      ? own.find((event) => completionTypes.includes(event.type) && event.targetMatched !== true)
      : null;
    const strayTag = normalizeText(stray?.target?.tag).toLowerCase();
    if (strayTag && strayTag !== "html" && strayTag !== "body") {
      return {
        success: false,
        error: `The ${button} click landed on another element (${strayTag}) than the target, likely because the page moved under the pointer; it was not repeated on the target`,
        error_code: "browser_target_not_actionable",
        reason: "click_landed_elsewhere",
        sideEffectStarted: true,
        recovery: startedRecovery,
        dispatchMethod: "native",
        dispatchVerification: { ...dispatchVerification, clickTarget: stray.target },
      };
    }
    if (pressed) {
      const autoscroll = autoscrollSuspected && onTarget;
      return {
        success: false,
        error: autoscroll
          ? "The middle press started the browser's middle-click autoscroll (no auxclick followed); no synthetic click was substituted"
          : onTarget
            ? `The page saw the ${button} button press but not its ${completionTypes.join("/")}; no synthetic click was substituted`
            : `The ${button} button press did not reach the target; no synthetic click was substituted`,
        error_code: "browser_action_verification_failed",
        reason: autoscroll ? "middle_click_autoscroll" : onTarget ? "pointer_click_not_completed" : "pointer_press_missed_target",
        sideEffectStarted: true,
        autoscrollSuspected,
        recovery: startedRecovery,
        dispatchMethod: "native",
        dispatchVerification,
      };
    }
    return {
      success: false,
      error: `The page did not observe the ${button} click; no synthetic click was substituted`,
      error_code: "browser_action_verification_failed",
      reason: "pointer_input_not_observed",
      sideEffectStarted: null,
      recovery: { safe_retry: false, next_action: "observe_before_retry", hint: "Whether the input reached the page is unknown. Take a snapshot or screenshot before repeating it." },
      dispatchMethod: "native_unverified",
      dispatchVerification,
    };
  }

  /**
   * End Chromium's middle-click autoscroll with a bare Shift press on the input path the click used.
   * While autoscroll runs the browser swallows the key down (only the key up reaches the page), which is
   * the evidence it ended; if the page sees the key down, autoscroll was not running. Shift, unlike Escape,
   * has no default action (Escape can close a page modal). Measured 2026-09-23 (Electron 44, Chromium).
   * Returns true (ended, verified), false (was not running) or null (could not tell).
   */
  async function endMiddleClickAutoscroll(contents: any, router: any, frameInput: any): Promise<boolean | null> {
    const shift = cdpKeyDefinition("Shift");
    let keyTarget: any;
    if (router) {
      keyTarget = frameInput?.spec ? await router.inputTarget(frameInput.spec) : undefined;
      if (!shift || (keyTarget && keyTarget.success === false)) return null;
    }
    const evaluate: DomEvaluator = router && frameInput?.spec ? frameEvaluator(router, frameInput.spec) : mainWorldEvaluator(contents);
    const token = makeProbeToken("autoscroll_end");
    const probe = await installMouseDispatchProbe(evaluate, token, ["keydown", "keyup"], 0, 0, null);
    try {
      if (router) {
        await router.key("rawKeyDown", shift, 8, keyTarget);
        await router.key("keyUp", shift, 0, keyTarget);
      } else {
        contents.sendInputEvent({ type: "keyDown", keyCode: "Shift", modifiers: ["shift"] });
        contents.sendInputEvent({ type: "keyUp", keyCode: "Shift" });
      }
    } catch (error) {
      logDebug("[AI Browser] ending middle-click autoscroll failed", error);
      if (probe) await readMouseDispatchProbe(evaluate, token, true);
      return null;
    }
    if (!probe) return null;
    const keyEvents = (read: any): any[] => (Array.isArray(read?.events) ? read.events.filter((event: any) => event?.type === "keydown" || event?.type === "keyup") : []);
    const deadline = Date.now() + 250;
    let read = await readMouseDispatchProbe(evaluate, token, false);
    while (read && !keyEvents(read).some((event) => event.type === "keyup") && Date.now() < deadline) {
      await sleep(16);
      read = await readMouseDispatchProbe(evaluate, token, false);
    }
    const seen = keyEvents(await readMouseDispatchProbe(evaluate, token, true));
    if (seen.some((event) => event.type === "keydown")) return false;
    return seen.some((event) => event.type === "keyup") ? true : null;
  }

  function normalizeElectronKeyCode(key: any) {
    const normalizedKey = String(key ?? "").trim();
    const lowerKey = normalizedKey.toLowerCase();
    const aliases: Record<string, string> = {
      arrowleft: "Left",
      left: "Left",
      arrowright: "Right",
      right: "Right",
      arrowup: "Up",
      up: "Up",
      arrowdown: "Down",
      down: "Down",
      escape: "Escape",
      esc: "Escape",
      enter: "Enter",
      return: "Enter",
      space: "Space",
      spacebar: "Space",
      " ": "Space",
      backspace: "Backspace",
      delete: "Delete",
      del: "Delete",
      tab: "Tab",
      home: "Home",
      end: "End",
      pageup: "PageUp",
      pagedown: "PageDown",
    };
    return aliases[lowerKey] || normalizedKey;
  }


  function printableElectronKeyText(key: any, modifiers: any = []) {
    const requestedKey = String(key ?? "");
    if (requestedKey.length !== 1 || !requestedKey.trim()) return null;
    const normalizedModifiers = Array.isArray(modifiers) ? modifiers.map((item) => String(item).toLowerCase()) : [];
    if (!normalizedModifiers.includes("shift")) return requestedKey;
    if (/^[a-z]$/i.test(requestedKey)) return requestedKey.toUpperCase();
    const shifted: Record<string, string> = {
      "1": "!", "2": "@", "3": "#", "4": "$", "5": "%",
      "6": "^", "7": "&", "8": "*", "9": "(", "0": ")",
      "-": "_", "=": "+", "[": "{", "]": "}", "\\": "|",
      ";": ":", "'": "\"", ",": "<", ".": ">", "/": "?", "`": "~",
    };
    return shifted[requestedKey] || requestedKey;
  }


  function normalizeMouseButton(value: any) {
    const normalized = normalizeText(value).toLowerCase();
    return normalized || "left";
  }

  function parseInputPoint(payload: any, fallbackX = 0, fallbackY = 0) {
    const point = payload && typeof payload === "object" ? payload : {};
    return {
      x: parsePoint(point.x, fallbackX),
      y: parsePoint(point.y, fallbackY),
    };
  }

  async function rawInput(viewportId: any, commandType: any, params: any = {}) {
    const frameInput = parseFrameInput(params?.frame);
    if (frameInput.failure) return frameInput.failure;
    const pointerCommands = ["mousemove", "mousedown", "mouseup", "mousewheel"];
    if (frameInput.spec && pointerCommands.includes(normalizeText(commandType)) && !frameInput.local) {
      return targetFailure("browser_frame_invalid", `A frame ${normalizeText(commandType)} requires frame.point`);
    }
    return withGuestContents(viewportId, "RawInput", async (contents: any, registrationKey: string) => {
      if (!frameInput.spec) {
        // sendInputEvent keys never reach a focused cross-origin frame; follow its focus over CDP.
        if (["keydown", "keyup"].includes(normalizeText(commandType)) && await focusIsInCrossOriginFrame(contents)) {
          return withFrameRouter(registrationKey, contents, (router: any) => rawInputInContents(registrationKey, contents, commandType, params, router, null));
        }
        // Pointer moves are rAF-aligned: a sendInputEvent move waits for the guest's next frame
        // (~2 frames, never while the window is minimized); a CDP move is dispatched at once
        // (measured 2026-09-22, Electron 44). Moves take CDP whenever the guest debugger is attached.
        if (normalizeText(commandType) === "mousemove" && frameRouterFor(registrationKey, contents)) {
          return withFrameRouter(registrationKey, contents, (router: any) => rawInputInContents(registrationKey, contents, commandType, params, router, null));
        }
        return rawInputInContents(registrationKey, contents, commandType, params, null, null);
      }
      return withFrameRouter(registrationKey, contents, (router: any) => rawInputInContents(registrationKey, contents, commandType, params, router, frameInput));
    }, {
      fileChooserReportWait: !["mousemove", "mousewheel"].includes(normalizeText(commandType)),
      // A move is the backend's own pointer aim before a targeted click; only the other raw inputs are
      // page actions the AI asked for by themselves.
      spendsDialogAnswer: normalizeText(commandType) !== "mousemove",
    });
  }

  async function rawInputInContents(viewportId: any, contents: any, commandType: any, params: any, router: any, frameInput: any) {
    {
      const command = normalizeText(commandType);
      const payload = params && typeof params === "object" ? params : {};
      const inputViewport = await resolveInputViewportSize(contents);
      const activeAiViewport = aiViewportForInput(inputViewport);
      const mappedPoint = mapBrowserPointToInputViewport(inputViewport, payload.x, payload.y, payload, activeAiViewport);
      const x = mappedPoint.x;
      const y = mappedPoint.y;
      const button = normalizeMouseButton(payload.button);
      const clickCount = Number.isInteger(payload.clickCount) && payload.clickCount > 0 ? payload.clickCount : 1;
      const repeat = Math.max(1, Number.isInteger(payload.repeat) ? payload.repeat : 1);
      const holdMs = Math.max(0, Number.isInteger(payload.hold_ms ?? payload.holdMs) ? Number(payload.hold_ms ?? payload.holdMs) : 0);
      const modifiers = Array.isArray(payload.modifiers) ? payload.modifiers : [];
      const pointerModifiers = pointerModifierInput(modifiers);

      preserveNativeFocusForAiInput(contents);
      const frameProbe = router && frameInput ? { x: frameInput.local?.x, y: frameInput.local?.y, evaluate: frameEvaluator(router, frameInput.spec) } : {};
      const heldButtons = () => {
        const down = rawMouseDownByViewport.get(normalizeText(viewportId));
        return down ? mouseButtonsMask(down.button) : 0;
      };

      if (command === "mousemove") {
        const held = rawMouseDownByViewport.get(normalizeText(viewportId));
        const event = {
          type: "mouseMove", x, y, movementX: parsePoint(payload.movementX), movementY: parsePoint(payload.movementY), ...pointerModifiers.event,
          ...(held ? heldMouseMoveInput(held.button, pointerModifiers.electron) : {}),
        };
        // A synthetic DOM event carries no trusted modifiers and creates no :hover/mouseenter,
        // so neither a modifier move nor a hover may succeed on one.
        const hover = normalizeText(payload.intent) === "hover";
        const dispatch = await sendVerifiedMouseEvents(contents, {
          command,
          x,
          y,
          ...frameProbe,
          button,
          eventTypes: ["mousemove"],
          fallbackEventTypes: pointerModifiers.mask || hover ? [] : ["mousemove"],
          pollMs: 250,
        }, router
          ? () => router.mouseEvent("mouseMoved", { x, y }, { ...(held ? { button: normalizeMouseButton(held.button) } : {}), buttons: heldButtons(), ...pointerModifiers.cdp })
          : () => contents.sendInputEvent(event));
        if (!dispatch.success) {
          const undelivered = hover && !dispatch.dispatchVerification?.nativeObserved;
          return {
            success: false, command, ...event,
            error: undelivered ? "The page did not observe the hover move (the viewport may not be rendering); no synthetic move was substituted" : dispatch.error,
            error_code: dispatch.error_code,
            ...(undelivered ? { reason: "pointer_move_not_observed", side_effect_started: true } : {}),
            dispatch_verification: dispatch.dispatchVerification,
          };
        }
        if (dispatch.verificationUnavailable) return { success: true, command, ...event, verification_unavailable: true };
        return { success: true, command, ...event, dispatch_method: dispatch.dispatchMethod, dispatch_verification: dispatch.dispatchVerification };
      }
      if (command === "mousedown" || command === "mouseup") {
        const type = command === "mousedown" ? "mouseDown" : "mouseUp";
        const event = { type, x, y, button, clickCount, ...pointerModifiers.event };
        const previousDown = rawMouseDownByViewport.get(normalizeText(viewportId));
        const sameDownTarget = Boolean(previousDown && previousDown.button === button && Math.abs(previousDown.x - x) <= 3 && Math.abs(previousDown.y - y) <= 3);
        // Only the primary button has a DOM stand-in; a synthetic right/middle press would claim input
        // the page never received as trusted.
        const fallbackEventTypes = pointerModifiers.mask || button !== "left" ? [] : command === "mousedown"
          ? ["pointerdown", "mousedown"]
          : ["pointerup", "mouseup", ...(sameDownTarget && button === "left" ? ["click"] : [])];
        const opensMenu = mouseButtonOpensContextMenu(button) && command === (contextMenuOnMouseUp ? "mouseup" : "mousedown");
        const menu: { claim: AiContextMenuClaim | null } = { claim: null };
        await extendFileChooserGuard(contents, router && frameInput?.spec ? { frame: frameInput.spec } : { point: { x, y } });
        try {
          const dispatch = await sendVerifiedMouseEvents(contents, {
            command,
            x,
            y,
            ...frameProbe,
            button,
            eventTypes: [command === "mousedown" ? "mousedown" : "mouseup", ...(opensMenu ? ["contextmenu"] : [])],
            fallbackEventTypes,
            ...(opensMenu ? { onBeforeSend: () => (menu.claim = contextMenuClaims.expect(contents, "mouse", 1)) } : {}),
          }, router
            ? () => router.mouseEvent(command === "mousedown" ? "mousePressed" : "mouseReleased", { x, y },
              { button, clickCount, buttons: command === "mousedown" ? mouseButtonsMask(button) : 0, ...pointerModifiers.cdp })
            : () => contents.sendInputEvent(event));
          if (command === "mousedown" && dispatch.success) {
            rawMouseDownByViewport.set(normalizeText(viewportId), { x, y, button });
          }
          if (command === "mouseup") {
            rawMouseDownByViewport.delete(normalizeText(viewportId));
          }
          const contextMenu = await contextMenuClaims.finish(menu.claim, dispatch.dispatchVerification?.contextmenuDefaultPrevented ?? null, 1);
          const menuField = contextMenu ? { context_menu: contextMenu } : {};
          if (!dispatch.success) {
            const nonPrimaryEffect = button === "left" ? {} : dispatch.dispatchVerification?.nativeObserved
              ? { side_effect_started: true }
              : { side_effect_started: null, dispatch_state: "unknown" };
            return { success: false, command, ...event, error: dispatch.error, error_code: dispatch.error_code, ...nonPrimaryEffect, ...menuField, dispatch_verification: dispatch.dispatchVerification };
          }
          if (dispatch.verificationUnavailable) return { success: true, command, ...event, verification_unavailable: true, ...menuField };
          return { success: true, command, ...event, dispatch_method: dispatch.dispatchMethod, ...menuField, dispatch_verification: dispatch.dispatchVerification };
        } finally {
          contextMenuClaims.settle(menu.claim);
        }
      }
      if (command === "mousewheel") {
        const mappedDelta = mapAIBrowserDeltaToInputViewport(inputViewport, payload.deltaX ?? payload.delta_x, payload.deltaY ?? payload.delta_y, activeAiViewport);
        const resultEvent = {
          type: "mouseWheel",
          x,
          y,
          deltaX: mappedDelta.deltaX,
          deltaY: mappedDelta.deltaY,
          canScroll: true,
        };
        const nativeEvent = {
          ...resultEvent,
          deltaX: -mappedDelta.deltaX,
          deltaY: -mappedDelta.deltaY,
        };
        const dispatch = await sendVerifiedMouseEvents(contents, {
          command,
          x,
          y,
          ...frameProbe,
          button,
          eventTypes: ["wheel", "mousewheel"],
          fallbackEventTypes: ["wheel"],
        }, router
          // CDP wheel deltas use the DOM sign (positive scrolls down), unlike sendInputEvent.
          ? () => router.mouseEvent("mouseWheel", { x, y }, { deltaX: mappedDelta.deltaX, deltaY: mappedDelta.deltaY })
          : () => contents.sendInputEvent(nativeEvent));
        if (!dispatch.success) return { success: false, command, ...resultEvent, error: dispatch.error, error_code: dispatch.error_code, dispatch_verification: dispatch.dispatchVerification };
        if (dispatch.verificationUnavailable) return { success: true, command, ...resultEvent, verification_unavailable: true };
        return { success: true, command, ...resultEvent, dispatch_method: dispatch.dispatchMethod, dispatch_verification: dispatch.dispatchVerification };
      }
      if (command === "keydown" || command === "keyup") {
        const type = command === "keydown" ? "keyDown" : "keyUp";
        const requestedKey = String(payload.key ?? "");
        const keyCode = normalizeElectronKeyCode(requestedKey);
        if (!keyCode) {
          return { success: false, command, error: `${command} requires key` };
        }
        const opensMenu = command === "keydown" && keyOpensContextMenu(requestedKey, modifiers);
        if (router) await extendFileChooserGuard(contents, frameInput?.spec ? { frame: frameInput.spec } : { focus: true });
        if (router) {
          const definition = cdpKeyDefinition(requestedKey, modifiers);
          if (!definition) return targetFailure("browser_key_unsupported", `Key cannot be dispatched into a frame: ${requestedKey}`);
          const target = frameInput?.spec ? await router.inputTarget(frameInput.spec) : undefined;
          if (target && target.success === false) return target;
          const menuClaim = opensMenu ? contextMenuClaims.expect(contents, "keyboard", repeat) : null;
          try {
            for (let index = 0; index < repeat; index += 1) {
              await router.key(command === "keydown" ? "rawKeyDown" : "keyUp", definition, cdpModifierMask(modifiers), target);
            }
          } finally {
            contextMenuClaims.settle(menuClaim);
          }
        } else {
          const menuClaim = opensMenu ? contextMenuClaims.expect(contents, "keyboard", repeat) : null;
          try {
            for (let index = 0; index < repeat; index += 1) {
              contents.sendInputEvent({ type, keyCode, modifiers });
            }
          } finally {
            contextMenuClaims.settle(menuClaim);
          }
        }
        if (command === "keydown" && holdMs > 0) {
          await sleep(holdMs);
        }
        return { success: true, command, type, key: keyCode, requestedKey, modifiers, repeat, hold_ms: holdMs };
      }
      if (command === "drag_and_drop") {
        const logicalSource = parseInputPoint(payload.from ?? payload.source, mappedPoint.logicalX, mappedPoint.logicalY);
        const source = mapBrowserPointToInputViewport(inputViewport, logicalSource.x, logicalSource.y, payload, activeAiViewport);
        const logicalTarget = parseInputPoint(payload.to ?? payload.target, logicalSource.x, logicalSource.y);
        const target = mapBrowserPointToInputViewport(inputViewport, logicalTarget.x, logicalTarget.y, payload, activeAiViewport);
        await extendFileChooserGuard(contents, router && frameInput?.spec ? { frame: frameInput.spec } : { point: { x: target.x, y: target.y } });
        const menuClaim = mouseButtonOpensContextMenu(button) ? contextMenuClaims.expect(contents, "mouse", 1) : null;
        try {
          if (router) {
            await router.mouseEvent("mouseMoved", { x: source.x, y: source.y });
            await router.mouseEvent("mousePressed", { x: source.x, y: source.y }, { button, clickCount: 1, buttons: mouseButtonsMask(button) });
            await router.mouseEvent("mouseMoved", { x: target.x, y: target.y }, { button, buttons: mouseButtonsMask(button) });
            await router.mouseEvent("mouseReleased", { x: target.x, y: target.y }, { button, clickCount: 1 });
            return { success: true, command, from: source, to: target, button, input_route: "cdp_frame" };
          }
          contents.sendInputEvent({ type: "mouseMove", x: source.x, y: source.y });
          contents.sendInputEvent({ type: "mouseDown", x: source.x, y: source.y, button, clickCount: 1 });
          contents.sendInputEvent({ type: "mouseMove", x: target.x, y: target.y, ...heldMouseMoveInput(button) });
          contents.sendInputEvent({ type: "mouseUp", x: target.x, y: target.y, button, clickCount: 1 });
          return { success: true, command, from: source, to: target, button };
        } finally {
          contextMenuClaims.settle(menuClaim);
        }
      }
      return { success: false, error: `Unknown raw input command: ${command}` };
    }
  }

  async function captureBrowserImageForUser(viewportId: any, options: any = {}) {
    const normalizedViewportId = normalizeText(viewportId);
    const { contents, error } = await resolveGuestContentsWithRetry(normalizedViewportId);
    if (error) {
      return { success: false, error };
    }
    const captureRegistration = getRegistration(normalizedViewportId);
    const captureGuestId = contents?.id ?? null;

    const resizeForAiViewport = options?.resizeForAiViewport === true;
    // Frames requested as JPEG are encoded as JPEG at every capture stage below.
    const imageFormat = normalizeText(options?.imageFormat || options?.image_format);
    const encodeImage = (candidate: any) => encodeCapturedImage(candidate, imageFormat);
    const timing = resolveScreenshotCaptureTiming(options);
    const deadlineMs = Date.now() + timing.totalTimeoutMs;
    const captureSourceOptions = captureSourceOptionsFor(viewportId, contents);
    const requireModelVisibleBrowserContent = options?.requireModelVisibleBrowserContent === true;
    const sessionSourceOnly = requireModelVisibleBrowserContent && options?.includeDiagnosticCompositorFallbacks !== true;
    const strictSessionSourceOnly = sessionSourceOnly
      && options?.allowSessionImageProjectionFallback !== true
      && options?.allow_session_image_projection_fallback !== true;
    try {
      let image: any = null;
      let encoded: { base64: string; mimeType: string } | null = null;
      let size = { width: 0, height: 0 };
      let lastCaptureError = "";
      const captureTrace: any[] = [];
      let selectedCaptureSource: any = null;
      let selectedOverviewCapture: any = null;
      let lastSessionCaptureSource: any = null;
      let lastUntrustedCaptureSource: any = null;
      let inputViewport = { width: 0, height: 0, captureRect: null as any, captureSource: null as any };
      await enforceAIBrowserViewportEnvironment(contents, {
        captureTrace,
        timeoutMs: remainingScreenshotStageTimeout(deadlineMs, Math.min(timing.stageTimeoutMs, AI_BROWSER_VIEWPORT_ENVIRONMENT_TIMEOUT_MS)),
      });
      if (!strictSessionSourceOnly) {
        try {
          inputViewport = await resolveInputViewportSize(contents, {
            ...captureSourceOptions,
            timeoutMs: remainingScreenshotStageTimeout(deadlineMs, timing.stageTimeoutMs),
          });
        } catch (captureError) {
          pushCaptureTraceError(captureTrace, "input_viewport", captureError);
        }
      } else {
        pushCaptureTraceStage(captureTrace, "input_viewport", {
          skipped: true,
          reason: "strict_session_source_uses_cdp_target_metrics",
        });
      }
      let browserEnvironment: any = null;
      if (!strictSessionSourceOnly) {
        try {
          browserEnvironment = await readAIBrowserViewportEnvironment(contents);
        } catch (captureError) {
          pushCaptureTraceError(captureTrace, "viewport_environment", captureError);
        }
      } else {
        pushCaptureTraceStage(captureTrace, "viewport_environment", {
          skipped: true,
          reason: "strict_session_source_avoids_frontend_environment_probe",
        });
      }
      const inputViewportCaptureSourceFailed = captureSourceStatusRequiresFailure(inputViewport.captureSource);

      for (let attempt = 0; attempt < timing.maxAttempts; attempt += 1) {
        if (screenshotCaptureDeadlineExpired(deadlineMs)) {
          lastCaptureError = "Screenshot capture timed out before a non-empty image was available";
          break;
        }
        try {
          preserveNativeFocusForAiInput(contents);
          safeInvoke(contents, "invalidate");
          const readinessStageTimeoutMs = remainingScreenshotStageTimeout(deadlineMs, timing.stageTimeoutMs);
          const readinessMaxWaitMs = Math.max(100, Math.min(1500, readinessStageTimeoutMs - 250));
          const activeAiViewport = aiViewportForInput(inputViewport);
          if (!sessionSourceOnly) {
            const readinessStartedAt = Date.now();
            try {
              const readinessState = await runCaptureStageWithTimeout(
                "readiness_wait",
                () => waitForStableCaptureImpl(contents, {
                  maxWaitMs: readinessMaxWaitMs,
                  settleMs: 120,
                }),
                readinessStageTimeoutMs
              );
              captureTrace.push({
                stage: "readiness_wait",
                empty: false,
                ready: Boolean(readinessState),
                ...captureTimingExtra(readinessStartedAt, { attempt: attempt + 1, timeout_ms: readinessStageTimeoutMs, max_wait_ms: readinessMaxWaitMs }),
              });
            } catch (readinessError) {
              lastCaptureError = (readinessError as Error)?.message || String(readinessError);
              pushCaptureTraceError(captureTrace, "readiness_wait", readinessError, captureTimingExtra(readinessStartedAt, { attempt: attempt + 1, timeout_ms: readinessStageTimeoutMs, max_wait_ms: readinessMaxWaitMs, non_blocking: true }));
            }
          }

          let candidateImage: any = null;
          const cdpCapture = await capturePageFromCdp(contents, captureTrace, attempt + 1, {
            stageTimeoutMs: timing.stageTimeoutMs,
            totalTimeoutMs: timing.totalTimeoutMs,
            maxAttempts: timing.maxAttempts,
            deadlineMs,
            captureSourceOptions,
            strictSessionSourceOnly,
            fullDocument: options?.fullDocument === true,
            overviewOptions: options?.overviewOptions || options,
          });
          lastSessionCaptureSource = cdpCapture?.captureSource || lastSessionCaptureSource;

          selectedOverviewCapture = cdpCapture?.overviewCapture || selectedOverviewCapture;
          if (cdpCapture?.error) {
            const cdpError: any = cdpCapture.error;
            lastCaptureError = cdpError?.message || String(cdpError);
          }
          if (cdpCapture?.errorCode === "browser_capture_queue_timeout") {
            const diagnostics = screenshotDiagnostics(viewportId, contents, size, lastCaptureError, {
              captureRect: inputViewport.captureRect,
              inputViewport,
              captureTrace,
              captureSource: cdpCapture?.captureSource || lastSessionCaptureSource,
            });
            return {
              success: false,
              error: lastCaptureError || "Browser capture deadline expired while waiting for the previous guest CDP capture",
              error_code: "browser_capture_queue_timeout",
              diagnostics,
            };
          }
          if (cdpCapture?.errorCode === "browser_surface_not_renderable") {
            const diagnostics = screenshotDiagnostics(viewportId, contents, size, lastCaptureError, {
              captureRect: inputViewport.captureRect,
              inputViewport,
              captureTrace,
              captureSource: cdpCapture?.captureSource || lastSessionCaptureSource,
            });
            return {
              success: false,
              error: lastCaptureError,
              error_code: "browser_surface_not_renderable",
              diagnostics: {
                ...diagnostics,
                reason: cdpCapture?.surfaceDetails?.reason || "surface_not_renderable",
              },
            };
          }
          candidateImage = resizeForAiViewport
            ? resizeImageForAIBrowserViewport(cdpCapture?.image, activeAiViewport)
            : cdpCapture?.image;
          size = imageSize(candidateImage);
          encoded = encodeImage(candidateImage);
          if (encoded && size.width > 0 && size.height > 0) {
            if (strictSessionSourceOnly) {
              inputViewport = cdpCapture?.inputViewport || {
                width: size.width,
                height: size.height,
                captureRect: null,
                captureSource: cdpCapture?.captureSource || null,
              };
            }
            image = candidateImage;
            selectedCaptureSource = cdpCapture?.captureSource;
            break;
          }
          if (options?.fullDocument === true) {
            // A viewport/canvas fallback is not a full-document capture. Keep
            // the producer failure rather than relabeling 720px as a long page.
            return {
              success: false,
              error: lastCaptureError || "Full-document capture returned no document pixels",
              error_code: cdpCapture?.errorCode || "browser_overview_capture_failed",
              diagnostics: screenshotDiagnostics(viewportId, contents, size, lastCaptureError, { captureTrace, captureSource: lastSessionCaptureSource }),
            };
          }
          const domCanvasCaptureSource = buildDomCanvasGuestCaptureSource(contents, { ...captureSourceOptions, rect: inputViewport.captureRect }, "guest_dom_canvas_image_projection");
          lastSessionCaptureSource = domCanvasCaptureSource;
          const domCanvasImage = await capturePageFromGuestDomCanvas(contents, captureTrace, attempt + 1, {
            stageTimeoutMs: timing.stageTimeoutMs,
            totalTimeoutMs: timing.totalTimeoutMs,
            maxAttempts: timing.maxAttempts,
            deadlineMs,
            captureSource: domCanvasCaptureSource,
            inputViewport,
            aiViewport: activeAiViewport,
          });
          candidateImage = resizeForAiViewport
            ? resizeImageForAIBrowserViewport(domCanvasImage, activeAiViewport)
            : domCanvasImage;
          size = imageSize(candidateImage);
          encoded = encodeImage(candidateImage);
          if (encoded && size.width > 0 && size.height > 0) {
            image = candidateImage;
            selectedCaptureSource = domCanvasCaptureSource;
            break;
          }
          if (sessionSourceOnly) {
            lastCaptureError = lastCaptureError || "Browser session capture did not return a model-visible screenshot";
            continue;
          }

          const directCaptureSource = buildDirectGuestCaptureSource(contents, captureSourceOptions, "direct_guest_fallback");
          const readinessDirectStartedAt = Date.now();
          const readinessImage = await capturePageWhenReadyImpl(contents, {
            maxWaitMs: readinessMaxWaitMs,
            settleMs: 120,
          });
          pushCaptureTrace(captureTrace, "readiness_direct_fallback", readinessImage, captureTimingExtra(readinessDirectStartedAt, { attempt: attempt + 1, timeout_ms: readinessMaxWaitMs, max_wait_ms: readinessMaxWaitMs, captureSource: directCaptureSource }));
          candidateImage = resizeForAiViewport
            ? resizeImageForAIBrowserViewport(readinessImage, activeAiViewport)
            : readinessImage;
          size = imageSize(candidateImage);
          encoded = encodeImage(candidateImage);
          if (encoded && size.width > 0 && size.height > 0) {
            if (!requireModelVisibleBrowserContent || captureSourceIsModelVisibleBrowserContent(directCaptureSource)) {
              image = candidateImage;
              selectedCaptureSource = directCaptureSource;
              break;
            }
            lastUntrustedCaptureSource = directCaptureSource;
            lastCaptureError = captureSourceUnverifiedMessage(directCaptureSource);
            pushCaptureTraceError(captureTrace, "readiness_direct_model_visible_rejected", lastCaptureError, {
              attempt: attempt + 1,
              captureSource: directCaptureSource,
            });
          }

          const directImage = await capturePageDirect(contents, captureTrace, attempt + 1, {
            stageTimeoutMs: timing.stageTimeoutMs,
            totalTimeoutMs: timing.totalTimeoutMs,
            maxAttempts: timing.maxAttempts,
            deadlineMs,
            captureSource: directCaptureSource,
            inputViewport,
          });
          candidateImage = resizeForAiViewport
            ? resizeImageForAIBrowserViewport(directImage, activeAiViewport)
            : directImage;
          size = imageSize(candidateImage);
          encoded = encodeImage(candidateImage);
          if (encoded && size.width > 0 && size.height > 0) {
            if (!requireModelVisibleBrowserContent || captureSourceIsModelVisibleBrowserContent(directCaptureSource)) {
              image = candidateImage;
              selectedCaptureSource = directCaptureSource;
              break;
            }
            lastUntrustedCaptureSource = directCaptureSource;
            lastCaptureError = captureSourceUnverifiedMessage(directCaptureSource);
            pushCaptureTraceError(captureTrace, "direct_guest_model_visible_rejected", lastCaptureError, {
              attempt: attempt + 1,
              captureSource: directCaptureSource,
            });
          }


          if (inputViewportCaptureSourceFailed && !sessionSourceOnly) {
            lastCaptureError = captureSourceFailureMessage(inputViewport.captureSource);
            pushCaptureTraceError(captureTrace, "owner_window_capture_skipped_source_mismatch", lastCaptureError, {
              attempt: attempt + 1,
              captureSource: inputViewport.captureSource,
              skipped: true,
            });
            continue;
          }

          const ownerWindowCapture = await captureVisibleWebviewFromOwnerWindow(contents, captureTrace, attempt + 1, {
            stageTimeoutMs: timing.stageTimeoutMs,
            totalTimeoutMs: timing.totalTimeoutMs,
            maxAttempts: timing.maxAttempts,
            deadlineMs,
            captureSourceOptions,
          });
          if (ownerWindowCapture?.sourceValidationFailed) {
            lastCaptureError = ownerWindowCapture.error || captureSourceFailureMessage(ownerWindowCapture.captureSource);
            pushCaptureTraceError(captureTrace, "owner_window_source_validation_failed", lastCaptureError, {
              attempt: attempt + 1,
              captureSource: ownerWindowCapture.captureSource,
              skipped: true,
            });
            continue;
          }
          const ownerWindowImage = ownerWindowCapture?.image ?? ownerWindowCapture;
          candidateImage = resizeForAiViewport
            ? resizeImageForAIBrowserViewport(ownerWindowImage, activeAiViewport)
            : ownerWindowImage;
          size = imageSize(candidateImage);
          encoded = encodeImage(candidateImage);
          if (encoded && size.width > 0 && size.height > 0) {
            const ownerCaptureSource = ownerWindowCapture?.captureSource || null;
            if (captureSourceIsModelVisibleBrowserContent(ownerCaptureSource)) {
              image = candidateImage;
              selectedCaptureSource = ownerCaptureSource;
              break;
            }
            lastUntrustedCaptureSource = ownerCaptureSource;
            lastCaptureError = captureSourceUnverifiedMessage(ownerCaptureSource);
            pushCaptureTraceError(captureTrace, "owner_window_model_visible_rejected", lastCaptureError, {
              attempt: attempt + 1,
              captureSource: ownerCaptureSource,
            });
          }

          lastCaptureError = "Screenshot capture returned an empty image";
        } catch (captureError) {
          lastCaptureError = (captureError as Error)?.message || String(captureError);
          pushCaptureTraceError(captureTrace, "attempt_error", captureError, { attempt: attempt + 1 });
        }
        if (attempt < timing.maxAttempts - 1) {
          await sleep(120 * (attempt + 1));
        }
      }

      if (!image || !encoded || size.width <= 0 || size.height <= 0) {
        const failureCaptureSource = selectedCaptureSource
          || lastUntrustedCaptureSource
          || (inputViewportCaptureSourceFailed && !sessionSourceOnly ? inputViewport.captureSource : null)
          || lastSessionCaptureSource
          || inputViewport.captureSource
          || (sessionSourceOnly ? null : buildDirectGuestCaptureSource(contents, captureSourceOptions, "screenshot_capture"));
        const diagnostics = screenshotDiagnostics(viewportId, contents, size, lastCaptureError, {
          captureRect: inputViewport.captureRect,
          inputViewport,
          captureTrace,
          captureSource: failureCaptureSource,
        });
        if (inputViewportCaptureSourceFailed && !sessionSourceOnly) {
          const errorMessage = captureSourceFailureMessage(inputViewport.captureSource);
          return {
            success: false,
            error: errorMessage,
            error_code: "browser_screenshot_capture_source_mismatch",
            captureSource: inputViewport.captureSource,
            diagnostics,
          };
        }
        if (lastUntrustedCaptureSource && !captureSourceIsModelVisibleBrowserContent(lastUntrustedCaptureSource)) {
          const errorMessage = captureSourceUnverifiedMessage(lastUntrustedCaptureSource);
          return {
            success: false,
            error: errorMessage,
            error_code: "browser_screenshot_capture_source_unverified",
            captureSource: lastUntrustedCaptureSource,
            diagnostics,
          };
        }
        return {
          success: false,
          error: lastCaptureError || "Screenshot capture returned an empty image",
          error_code: "browser_screenshot_empty",
          diagnostics,
        };
      }

      const currentRegistration = getRegistration(normalizedViewportId);
      if (
        !captureRegistration ||
        currentRegistration !== captureRegistration ||
        captureRegistration.guestId !== captureGuestId ||
        contents?.isDestroyed?.()
      ) {
        const errorMessage = "Browser guest registration changed while screenshot capture was in progress";
        pushCaptureTraceError(captureTrace, "capture_registration_commit", errorMessage, {
          error_code: "browser_screenshot_registration_changed",
          expected_guest_id: captureGuestId,
          current_guest_id: currentRegistration?.guestId ?? null,
        });
        return {
          success: false,
          error: errorMessage,
          error_code: "browser_screenshot_registration_changed",
          diagnostics: screenshotDiagnostics(viewportId, contents, size, errorMessage, {
            captureRect: inputViewport.captureRect,
            inputViewport,
            captureTrace,
            captureSource: selectedCaptureSource || inputViewport.captureSource || null,
          }),
        };
      }

      const successCaptureSource = selectedCaptureSource || inputViewport.captureSource || buildDirectGuestCaptureSource(contents, captureSourceOptions, "screenshot_capture");
      return {
        success: true,
        contents,
        image,
        encoded,
        size,
        inputViewport,
        browserEnvironment,
        captureSource: successCaptureSource,
        overviewCapture: selectedOverviewCapture,
        diagnostics: {
          viewportId: normalizeText(viewportId),
          webContentsId: contents?.id ?? null,
          guestId: contents?.id ?? null,
          hostWebContentsId: contents?.hostWebContents?.id ?? null,
          captureTrace,
          captureSource: successCaptureSource,
        },
        url: contents.getURL(),
        title: contents.getTitle(),
      };
    } catch (actionError) {
      logError(`[AI Browser] Screenshot error:`, actionError);
      return { success: false, error: (actionError as Error)?.message || String(actionError) };
    }
  }

  async function screenshot(viewportId: any, options: any = {}) {
    const timingOptions = sanitizedScreenshotTimingOptions(options);
    const capture = await captureBrowserImageForUser(viewportId, {
      totalTimeoutMs: 8000,
      stageTimeoutMs: 2000,
      maxAttempts: 2,
      // Preserve the registered guest's native pixels. A fixed AI action
      // viewport is a coordinate projection, not permission to stretch the
      // screenshot to a different aspect ratio.
      resizeForAiViewport: false,
      requireModelVisibleBrowserContent: true,
      // Carry the caller's requested image format into capture; without this the encoder
      // never sees "jpeg" and every live frame is a full-window PNG.
      imageFormat: normalizeText(options?.format || options?.imageFormat || options?.image_format),
      ...timingOptions,
    });
    if (!capture.success) {
      return capture;
    }
    const encoded = capture.encoded;
    const size = capture.size;
    if (!encoded || !size) {
      return {
        success: false,
        error: "Screenshot capture did not return encoded image metadata",
        error_code: "browser_screenshot_encode_missing",
      };
    }
    const viewportMetadata = aiBrowserViewportMetadata(
      capture.inputViewport,
      aiViewportForInput(capture.inputViewport),
      capture.browserEnvironment,
      currentViewportProfile
    );
    const imageMatchesAiViewport = size.width === viewportMetadata.aiViewport.width
      && size.height === viewportMetadata.aiViewport.height;
    viewportMetadata.viewport_profile = {
      ...viewportMetadata.viewport_profile,
      image_is_1_to_1_with_ai_viewport: imageMatchesAiViewport,
    };
    viewportMetadata.coordinateSpace = {
      ...viewportMetadata.coordinateSpace,
      screenshot_width: size.width,
      screenshot_height: size.height,
      is_1_to_1: imageMatchesAiViewport,
      image_is_1_to_1_with_ai_viewport: imageMatchesAiViewport,
    };
    return {
      success: true,
      screenshot: encoded.base64,
      mimeType: encoded.mimeType,
      ...viewportMetadata,
      capturedWidth: size.width,
      capturedHeight: size.height,
      captureSource: capture.captureSource || null,
      diagnostics: capture.diagnostics || null,
      url: capture.url,
      title: capture.title,
    };
  }


  async function overview(viewportId: any, options: any = {}) {
    const timingOptions = sanitizedScreenshotTimingOptions(options);
    const requestedTotalTimeoutMs = boundedPositiveInteger(
      firstPresentOption(
        options?.totalTimeoutMs,
        options?.total_timeout_ms,
        options?.timeout_ms,
        options?.timeoutMs
      ),
      26000,
      3000,
      60000
    );
    const capture = await captureBrowserImageForUser(viewportId, {
      totalTimeoutMs: requestedTotalTimeoutMs,
      stageTimeoutMs: Math.min(5000, Math.max(1500, Math.round(requestedTotalTimeoutMs / 6))),
      maxAttempts: 1,
      resizeForAiViewport: false,
      requireModelVisibleBrowserContent: true,
      fullDocument: true,
      overviewOptions: options,
      ...timingOptions,
    });
    if (!capture.success) {
      return capture;
    }
    const encoded = capture.encoded;
    const size = capture.size;
    const overviewCapture = capture.overviewCapture && typeof capture.overviewCapture === "object"
      ? capture.overviewCapture
      : {};
    if (!encoded || !size) {
      return {
        success: false,
        error: "Page overview capture did not return encoded image metadata",
        error_code: "browser_overview_encode_missing",
      };
    }
    const documentSize = overviewCapture.documentSize && typeof overviewCapture.documentSize === "object"
      ? overviewCapture.documentSize
      : {};
    const captureSize = overviewCapture.captureSize && typeof overviewCapture.captureSize === "object"
      ? overviewCapture.captureSize
      : {};
    const tileCount = positiveInteger(overviewCapture.tileCount);
    return {
      success: true,
      screenshot: encoded.base64,
      screenshot_b64: encoded.base64,
      mimeType: encoded.mimeType,
      width: size.width,
      height: size.height,
      capturedWidth: size.width,
      capturedHeight: size.height,
      documentWidth: positiveInteger(documentSize.width) || positiveInteger(captureSize.width) || size.width,
      documentHeight: positiveInteger(documentSize.height) || positiveInteger(captureSize.height) || size.height,
      capturedDocumentWidth: positiveInteger(captureSize.width) || size.width,
      capturedDocumentHeight: positiveInteger(captureSize.height) || size.height,
      captureMethod: normalizeText(overviewCapture.captureMethod) || "single",
      ...(tileCount ? { tileCount } : {}),
      stabilization: overviewCapture.stabilization || null,
      captureSource: capture.captureSource || null,
      diagnostics: capture.diagnostics || null,
      url: capture.url,
      title: capture.title,
    };
  }

  // CDP-origin captures are lightweight duck-typed objects that only expose
  // toPNG/getSize (see imageFromPngBuffer). Electron's clipboard.writeImage and
  // NativeImage.crop bindings require a real NativeImage instance, so passing the
  // plain object straight through fails with "Error processing argument at index
  // 0, conversion failure from ...". Reconstruct a genuine NativeImage from the
  // captured PNG buffer before any native clipboard/crop operation.
  function materializeNativeImage(image: any) {
    if (!image) {
      return null;
    }
    // Real Electron NativeImage instances expose native-only methods; pass them
    // through untouched to avoid a needless PNG round-trip.
    if (typeof image.toBitmap === "function" && typeof image.crop === "function") {
      return image;
    }
    // No Electron nativeImage available (e.g. unit tests) — keep the object as-is.
    if (!nativeImage || typeof nativeImage.createFromBuffer !== "function" || typeof image.toPNG !== "function") {
      return image;
    }
    try {
      const png = image.toPNG();
      if (!png || png.length <= 0) {
        return image;
      }
      const materialized = nativeImage.createFromBuffer(png);
      if (!materialized || (typeof materialized.isEmpty === "function" && materialized.isEmpty())) {
        return image;
      }
      return materialized;
    } catch {
      return image;
    }
  }

  async function writeImageToClipboard(image: any) {
    try {
      if (typeof ClipboardItem === "function" && typeof clipboard?.write === "function") {
        const png = image?.toPNG?.();
        if (!png?.length) {
          return { success: false, error: "Screenshot image could not be prepared for the clipboard" };
        }
        // Electron 44 accepts MIME-based ClipboardItems, not NativeImage. Do not
        // report copied=true before the native asynchronous write has committed.
        await clipboard.write([new ClipboardItem({ "image/png": new Blob([new Uint8Array(png)], { type: "image/png" }) })]);
      } else if (typeof clipboard?.writeImage === "function") {
        const clipboardImage = materializeNativeImage(image);
        if (!clipboardImage) {
          return { success: false, error: "Screenshot image could not be prepared for the clipboard" };
        }
        await clipboard.writeImage(clipboardImage);
      } else {
        return { success: false, error: "Clipboard image writing is unavailable in this Electron host" };
      }
      return { success: true };
    } catch (error) {
      return { success: false, error: (error as Error)?.message || String(error) };
    }
  }

  async function copyScreenshotToClipboard(viewportId: any) {
    const capture = await captureBrowserImageForUser(viewportId, { resizeForAiViewport: false });
    if (!capture.success) {
      return capture;
    }
    const encoded = capture.encoded;
    const size = capture.size;
    if (!encoded || !size) {
      return {
        success: false,
        error: "Screenshot capture did not return encoded image metadata",
        error_code: "browser_screenshot_encode_missing",
      };
    }
    const copied = await writeImageToClipboard(capture.image);
    if (!copied.success) {
      return copied;
    }
    return {
      success: true,
      copied: true,
      kind: "screenshot",
      mimeType: encoded.mimeType,
      width: size.width,
      height: size.height,
      url: capture.url,
      title: capture.title,
    };
  }

  function normalizeRegionForCapturedImage(region: any, inputViewport: any, imageSizeValue: any) {
    const rect = normalizeCaptureRect(region);
    if (!rect) return null;
    const inputWidth = Number(inputViewport?.width) || Number(imageSizeValue?.width) || 0;
    const inputHeight = Number(inputViewport?.height) || Number(imageSizeValue?.height) || 0;
    const imageWidth = Number(imageSizeValue?.width) || 0;
    const imageHeight = Number(imageSizeValue?.height) || 0;
    if (inputWidth <= 0 || inputHeight <= 0 || imageWidth <= 0 || imageHeight <= 0) {
      return null;
    }
    const scaleX = imageWidth / inputWidth;
    const scaleY = imageHeight / inputHeight;
    const x = Math.max(0, Math.min(imageWidth - 1, Math.floor(rect.x * scaleX)));
    const y = Math.max(0, Math.min(imageHeight - 1, Math.floor(rect.y * scaleY)));
    const right = Math.max(x + 1, Math.min(imageWidth, Math.ceil((rect.x + rect.width) * scaleX)));
    const bottom = Math.max(y + 1, Math.min(imageHeight, Math.ceil((rect.y + rect.height) * scaleY)));
    const width = right - x;
    const height = bottom - y;
    if (width <= 0 || height <= 0) return null;
    return {
      requested: rect,
      imageRect: { x, y, width, height },
      scaleX,
      scaleY,
    };
  }

  async function captureRegionToClipboard(viewportId: any, region: any, options: any = {}) {
    const capture = await captureBrowserImageForUser(viewportId, { resizeForAiViewport: false });
    if (!capture.success) {
      return capture;
    }
    const regionPayload = region && typeof region === "object" ? region : options?.region;
    const mappedRegion = normalizeRegionForCapturedImage(regionPayload, capture.inputViewport, capture.size);
    if (!mappedRegion) {
      return {
        success: false,
        error: "A non-empty capture region is required",
        error_code: "browser_capture_region_invalid",
      };
    }
    const sourceImage = materializeNativeImage(capture.image);
    if (!sourceImage || typeof sourceImage.crop !== "function") {
      return {
        success: false,
        error: "Native image cropping is unavailable in this Electron host",
        error_code: "browser_capture_crop_unavailable",
      };
    }
    let croppedImage: any = null;
    try {
      croppedImage = sourceImage.crop(mappedRegion.imageRect);
    } catch (error) {
      return {
        success: false,
        error: (error as Error)?.message || String(error),
        error_code: "browser_capture_crop_failed",
      };
    }
    const croppedSize = imageSize(croppedImage);
    const croppedEncoded = encodeCapturedImage(croppedImage);
    if (!croppedEncoded || croppedSize.width <= 0 || croppedSize.height <= 0) {
      return {
        success: false,
        error: "Selected capture region returned an empty image",
        error_code: "browser_capture_region_empty",
        region: mappedRegion.requested,
        imageRegion: mappedRegion.imageRect,
      };
    }
    const copied = await writeImageToClipboard(croppedImage);
    if (!copied.success) {
      return copied;
    }
    return {
      success: true,
      copied: true,
      kind: "region",
      mimeType: croppedEncoded.mimeType,
      width: croppedSize.width,
      height: croppedSize.height,
      region: mappedRegion.requested,
      imageRegion: mappedRegion.imageRect,
      url: capture.url,
      title: capture.title,
    };
  }

  // Frame control: one router per guest over its attached debugger. Pages never see it;
  // frame documents run in the backend-named isolated world (see frameContexts.ts).
  const guestFrameRouters = new WeakMap<any, any>();

  function frameRouterFor(viewportId: any, contents: any) {
    ensureGuestObservedListeners(viewportId, contents);
    const browserDebugger = contents?.debugger;
    if (!browserDebugger || typeof browserDebugger.sendCommand !== "function" || readDebuggerAttachedState(browserDebugger) !== true) {
      return null;
    }
    let router = guestFrameRouters.get(contents);
    if (!router || router.isDisposed()) {
      const created = createFrameContexts({ debugger: browserDebugger });
      guestFrameRouters.set(contents, created);
      contents.once?.("destroyed", () => created.dispose());
      router = created;
    }
    return router;
  }

  /** Hold the guest CDP lease so screenshot recovery cannot detach the debugger mid-walk. */
  async function withFrameRouter(viewportId: any, contents: any, action: (router: any) => Promise<any>) {
    const router = frameRouterFor(viewportId, contents);
    if (!router) return targetFailure("browser_frame_unavailable", "Guest CDP transport is unavailable for frame control");
    const lease = await acquireGuestCdpCaptureLease(contents, [], 1, null, Date.now() + 10000);
    if (!lease.acquired) {
      lease.release();
      return targetFailure("browser_frame_unavailable", lease.error || "Guest CDP transport is busy");
    }
    try {
      return await action(router);
    } finally {
      lease.release();
    }
  }

  function frameEvaluator(router: any, spec: any): DomEvaluator {
    return async (script: string) => {
      const evaluated = await router.evaluateInFrame(spec, script);
      if (!evaluated?.success) throw new Error(evaluated?.error || "Frame probe failed");
      return evaluated.result;
    };
  }

  /** A frame pointer command carries its frame-local point for in-frame verification. */
  function parseFrameInput(frame: any) {
    if (frame === undefined) return { spec: null, local: null, failure: null };
    const spec = parseFrameSpec(frame);
    if (spec.success === false) return { spec: null, local: null, failure: spec };
    const point = frame?.point;
    const local = point && Number.isFinite(point.x) && Number.isFinite(point.y) ? { x: Number(point.x), y: Number(point.y) } : null;
    return { spec, local, failure: null };
  }

  async function frameExecute(viewportId: any, params: any = {}) {
    const spec = parseFrameSpec(params.frame);
    if (spec.success === false) return spec;
    if (typeof params.script !== "string" || !params.script) {
      return targetFailure("browser_frame_invalid", "frame_execute requires a script");
    }
    return withGuestContents(viewportId, "FrameExecute", (contents: any, registrationKey: string) =>
      withFrameRouter(registrationKey, contents, (router: any) =>
        router.execute(spec, params.script, { hitTestPoint: params.hit_test_point === true })));
  }

  // Electron insertText never settles while focus is inside an out-of-process frame, and
  // sendInputEvent keys never reach one; such input must go through CDP.
  const FOCUS_IN_CROSS_ORIGIN_FRAME_SCRIPT = `(() => {
  let doc = document;
  for (let depth = 0; depth < 8; depth += 1) {
    const active = doc.activeElement;
    if (!active || (active.localName !== 'iframe' && active.localName !== 'frame')) return false;
    let inner = null;
    try { inner = active.contentDocument; } catch (_error) { inner = null; }
    if (!inner) return true;
    doc = inner;
  }
  return false;
})()`;

  async function focusIsInCrossOriginFrame(contents: any) {
    if (!canExecuteDomProbe(contents)) return false;
    try {
      return (await contents.executeJavaScript(FOCUS_IN_CROSS_ORIGIN_FRAME_SCRIPT, true)) === true;
    } catch {
      return false;
    }
  }

  async function execute(viewportId: any, script: any) {
    return withGuestContents(viewportId, "Execute", async (contents: any) => {
      const result = await contents.executeJavaScript(String(script ?? ""));
      return { success: true, result };
    });
  }

  async function click(viewportId: any, x: any, y: any, options: any = {}) {
    const frameInput = parseFrameInput(options.frame);
    if (frameInput.failure) return frameInput.failure;
    if (frameInput.spec && !frameInput.local) return targetFailure("browser_frame_invalid", "A frame click requires frame.point");
    return withGuestContents(viewportId, "Click", async (contents: any, registrationKey: string) => {
      if (!frameInput.spec) return clickInContents(contents, x, y, options, null, null);
      return withFrameRouter(registrationKey, contents, (router: any) => clickInContents(contents, x, y, options, router, frameInput));
    });
  }

  async function clickInContents(contents: any, x: any, y: any, options: any, router: any, frameInput: any) {
    {
      const parsedX = parsePoint(x);
      const parsedY = parsePoint(y);
      const inputViewport = await resolveInputViewportSize(contents);
      const activeAiViewport = aiViewportForInput(inputViewport);
      const mappedPoint = mapBrowserPointToInputViewport(inputViewport, parsedX, parsedY, options, activeAiViewport);
      const inputX = mappedPoint.x;
      const inputY = mappedPoint.y;
      const outputCoordinateSpace = requestedCoordinateSpace(coordinateSpaceOption(options));
      const inputCoordinateSpace = mappedPoint.inputCoordinateSpace || "dom_client";
      const basisFrameId = basisFrameIdOption(options);
      const coordinateMapping = {
        requested: { x: parsedX, y: parsedY, coordinate_space: outputCoordinateSpace, ...(basisFrameId ? { basis_frame_id: basisFrameId } : {}) },
        resolved: { x: inputX, y: inputY, coordinate_space: inputCoordinateSpace },
        ai_viewport: { width: activeAiViewport.width, height: activeAiViewport.height, preset: activeAiViewport.name },
        input_viewport: { width: Number(inputViewport?.width) || 0, height: Number(inputViewport?.height) || 0 },
        scaled: Boolean(mappedPoint.scaled),
        scale_x: mappedPoint.scaleX,
        scale_y: mappedPoint.scaleY,
      };
      const coordinatePayload = {
        coordinate_space: outputCoordinateSpace,
        input_coordinate_space: inputCoordinateSpace,
        ...(basisFrameId ? { basis_frame_id: basisFrameId } : {}),
        coordinate_mapping: coordinateMapping,
      };
      const button = normalizeMouseButton(options.button);
      if (!POINTER_BUTTONS.has(button)) {
        return {
          success: false,
          error_code: "browser_invalid_mouse_button",
          error: `Unsupported mouse button: ${normalizeText(options.button)}; use left, right or middle`,
          side_effect_started: false,
          recovery: { safe_retry: true, hint: "Use button left, right or middle." },
        };
      }
      const pointerModifiers = pointerModifierInput(options.modifiers);
      const clickCount = options.click_count ?? options.clickCount ?? 1;
      if (!Number.isInteger(clickCount) || clickCount < 1 || clickCount > 3) return { success: false, error_code: "browser_invalid_click_count", error: "click_count must be an integer from 1 to 3", side_effect_started: false };

      await extendFileChooserGuard(contents, router && frameInput?.spec ? { frame: frameInput.spec } : { point: { x: inputX, y: inputY } });
      const chooserRefusal = await fileChooserGuardRefusal(contents, {
        token: options.target?.element_token ?? options.expectedTarget?.element_token,
        point: router && frameInput?.spec ? null : { x: inputX, y: inputY },
      });
      if (chooserRefusal) return chooserRefusal;
      preserveNativeFocusForAiInput(contents);
      // A right click asks the guest for a native menu; the claim lives from the send to its settle.
      const menu: { claim: AiContextMenuClaim | null } = { claim: null };
      try {
        const dispatch = await sendVerifiedMouseEvents(contents, {
          command: clickCount > 1 ? "double_click" : "click",
          x: inputX,
          y: inputY,
          ...(router ? { x: frameInput.local.x, y: frameInput.local.y, evaluate: frameEvaluator(router, frameInput.spec) } : {}),
          button,
          eventTypes: clickProbeEventTypes(button, clickCount),
          // Only a plain primary click has a DOM stand-in; see verifyNonPrimaryClick.
          fallbackEventTypes: options.domFallback === false || button !== "left" || clickCount === 3 || pointerModifiers.mask ? [] : ["mousemove", "pointerdown", "mousedown", "pointerup", "mouseup", "click", ...(clickCount > 1 ? ["dblclick"] : [])],
          requireClick: true,
          requiredClickCount: clickCount,
          requireDblclick: button === "left" && clickCount > 1,
          expectedTarget: options.target ?? options.expectedTarget,
          ...(mouseButtonOpensContextMenu(button) ? { onBeforeSend: () => (menu.claim = contextMenuClaims.expect(contents, "mouse", clickCount)) } : {}),
        }, router ? async () => {
          const point = { x: inputX, y: inputY };
          await router.mouseEvent("mouseMoved", point, pointerModifiers.cdp);
          for (let clickIndex = 1; clickIndex <= clickCount; clickIndex += 1) {
            await router.mouseEvent("mousePressed", point, { button, clickCount: clickIndex, buttons: mouseButtonsMask(button), ...pointerModifiers.cdp });
            await router.mouseEvent("mouseReleased", point, { button, clickCount: clickIndex, ...pointerModifiers.cdp });
          }
        } : () => {
          contents.sendInputEvent({ type: "mouseMove", x: inputX, y: inputY, ...pointerModifiers.event });
          for (let clickIndex = 1; clickIndex <= clickCount; clickIndex += 1) {
            contents.sendInputEvent({ type: "mouseDown", x: inputX, y: inputY, button, clickCount: clickIndex, ...pointerModifiers.event });
            contents.sendInputEvent({ type: "mouseUp", x: inputX, y: inputY, button, clickCount: clickIndex, ...pointerModifiers.event });
          }
        });

        if (!dispatch.success && dispatch.sideEffectStarted === false) {
          contextMenuClaims.discard(menu.claim);
          menu.claim = null;
        }
        const autoscrollEnded = dispatch.autoscrollSuspected ? await endMiddleClickAutoscroll(contents, router, frameInput) : undefined;
        const contextMenu = await contextMenuClaims.finish(menu.claim, dispatch.dispatchVerification?.contextmenuDefaultPrevented ?? null, clickCount);
        if (!dispatch.success) {
          // A middle press that turned out not to start autoscroll did not complete for another reason.
          const reason = dispatch.reason === "middle_click_autoscroll" && autoscrollEnded === false ? "pointer_click_not_completed" : dispatch.reason;
          return {
            success: false,
            x: parsedX,
            y: parsedY,
            input_x: inputX,
            input_y: inputY,
            ...coordinatePayload,
            button,
            clickCount,
            error: dispatch.error,
            error_code: dispatch.error_code,
            ...(reason ? { reason } : {}),
            ...(typeof dispatch.sideEffectStarted === "boolean" ? { side_effect_started: dispatch.sideEffectStarted } : {}),
            ...(dispatch.sideEffectStarted === null ? { side_effect_started: null, dispatch_state: "unknown" } : {}),
            ...(dispatch.recovery ? { recovery: dispatch.recovery } : {}),
            ...(autoscrollEnded !== undefined ? { autoscroll_ended: autoscrollEnded } : {}),
            ...(contextMenu ? { context_menu: contextMenu } : {}),
            dispatch_verification: dispatch.dispatchVerification,
          };
        }
        if (dispatch.verificationUnavailable) {
          // The page could not be probed: the primary click was sent, but nothing verified it.
          return {
            success: true,
            x: parsedX,
            y: parsedY,
            input_x: inputX,
            input_y: inputY,
            ...coordinatePayload,
            button,
            clickCount,
            verification_unavailable: true,
          };
        }
        return {
          success: true,
          x: parsedX,
          y: parsedY,
          input_x: inputX,
          input_y: inputY,
          ...coordinatePayload,
          button,
          clickCount,
          dispatch_method: dispatch.dispatchMethod,
          dispatch_verification: dispatch.dispatchVerification,
          ...(contextMenu ? { context_menu: contextMenu } : {}),
          ...(router ? { input_route: "cdp_frame" } : {}),
          ...(pointerModifiers.electron.length ? { modifiers: pointerModifiers.electron } : {}),
        };
      } finally {
        contextMenuClaims.settle(menu.claim);
      }
    }
  }

  async function doubleClick(viewportId: any, x: any, y: any, options: any = {}) {
    return click(viewportId, x, y, { ...options, click_count: 2, clickCount: 2 });
  }

  async function resolveDirectDownloadTarget(evaluate: DomEvaluator, x: number, y: number) {
    if (!evaluate) return null;
    const script = `(() => {
      const requestedX = ${JSON.stringify(x)};
      const requestedY = ${JSON.stringify(y)};
      const x = Math.min(Math.max(0, requestedX), Math.max(0, window.innerWidth - 1));
      const y = Math.min(Math.max(0, requestedY), Math.max(0, window.innerHeight - 1));
      const stack = document.elementsFromPoint(x, y);
      const target = stack.find((el) => el instanceof Element && (el.closest?.('a[href], area[href]') || el.getAttribute?.('href'))) || null;
      const anchor = target instanceof Element ? (target.closest?.('a[href], area[href]') || target) : null;
      if (!(anchor instanceof Element)) return null;
      const href = anchor.getAttribute('href') || '';
      if (!href) return null;
      let absoluteHref = href;
      try { absoluteHref = new URL(href, document.baseURI).href; } catch (_error) {}
      return {
        href: absoluteHref,
        download: anchor.getAttribute('download') || null,
        mime_type: anchor.getAttribute('type') || null,
      };
    })()`;
    try {
      const result = await evaluate(script);
      return result && typeof result === "object" ? result : null;
    } catch (_error) {
      return null;
    }
  }

  function materializeDirectDataUrlDownload(viewportId: any, target: any, payload: any) {
    const href = normalizeText(target?.href);
    if (!href || !href.toLowerCase().startsWith("data:") || !href.includes(",")) return null;
    try {
      const separator = href.indexOf(",");
      const header = href.slice(5, separator);
      const encoded = href.slice(separator + 1);
      const mimeType = normalizeText(header.split(";", 1)[0]) || "application/octet-stream";
      const data = header.toLowerCase().includes(";base64")
        ? Buffer.from(encoded, "base64")
        : Buffer.from(decodeURIComponent(encoded), "utf8");
      const requestedName = payload.asset_name ?? payload.filename ?? payload.name ?? target.download;
      const fallbackName = target.download || `download-${Date.now()}`;
      const filename = filenameWithItemExtension(requestedName, fallbackName, "download");
      const downloadDir = controlledBrowserDownloadDir(viewportId);
      const savePath = uniqueDownloadPathSync(downloadDir, filename, Boolean(payload.overwrite));
      fs.writeFileSync(savePath, data);
      return {
        success: true,
        path: savePath,
        local_path: savePath,
        save_path: savePath,
        filename: path.basename(savePath),
        suggested_filename: target.download || path.basename(savePath),
        original_filename: target.download || path.basename(savePath),
        mime_type: mimeType,
        byte_size: data.length,
        state: "completed",
        url: href,
        source: "data_url_anchor",
        download: {
          save_path: savePath,
          filename: path.basename(savePath),
          suggested_filename: target.download || path.basename(savePath),
          original_filename: target.download || path.basename(savePath),
          state: "completed",
          mime_type: mimeType,
          received_bytes: data.length,
          total_bytes: data.length,
          url: href,
          source: "data_url_anchor",
        },
      };
    } catch (_error) {
      return null;
    }
  }

  async function clickAndCollectDownload(viewportId: any, x: any, y: any, options: any = {}) {
    const frameInput = parseFrameInput(options?.frame);
    if (frameInput.failure) return frameInput.failure;
    if (frameInput.spec && !frameInput.local) return targetFailure("browser_frame_invalid", "A frame download click requires frame.point");
    return withGuestContents(viewportId, "ClickAndCollectDownload", async (contents: any, registrationKey: string) => {
      if (!frameInput.spec) return clickAndCollectDownloadInContents(viewportId, contents, x, y, options, null, null);
      return withFrameRouter(registrationKey, contents, (router: any) =>
        clickAndCollectDownloadInContents(viewportId, contents, x, y, options, router, frameInput));
    });
  }

  async function clickAndCollectDownloadInContents(viewportId: any, contents: any, x: any, y: any, options: any, router: any, frameInput: any) {
    {
      const payload = options && typeof options === "object" ? options : {};
      const probeEvaluate = router ? frameEvaluator(router, frameInput.spec) : mainWorldEvaluator(contents);
      const pointPayload = payload.point && typeof payload.point === "object" ? payload.point : {};
      const parsedX = parsePoint(x ?? pointPayload.x);
      const parsedY = parsePoint(y ?? pointPayload.y);
      const timeoutMsRaw = payload.download_timeout_ms ?? payload.timeout_ms ?? payload.timeoutMs ?? 30000;
      const timeoutMs = Math.max(1, Math.min(Number.isFinite(Number(timeoutMsRaw)) ? Number(timeoutMsRaw) : 30000, 300000));
      const inputViewport = await resolveInputViewportSize(contents);
      const activeAiViewport = aiViewportForInput(inputViewport);
      const mappedPoint = mapBrowserPointToInputViewport(inputViewport, parsedX, parsedY, payload, activeAiViewport);
      const inputX = mappedPoint.x;
      const inputY = mappedPoint.y;
      const inputCoordinateSpace = mappedPoint.inputCoordinateSpace || "dom_client";
      const outputCoordinateSpace = requestedCoordinateSpace(coordinateSpaceOption(payload));
      const basisFrameId = basisFrameIdOption(payload);
      const coordinateMapping = {
        requested: { x: parsedX, y: parsedY, coordinate_space: outputCoordinateSpace, ...(basisFrameId ? { basis_frame_id: basisFrameId } : {}) },
        resolved: { x: inputX, y: inputY, coordinate_space: inputCoordinateSpace },
        ai_viewport: { width: activeAiViewport.width, height: activeAiViewport.height, preset: activeAiViewport.name },
        input_viewport: { width: Number(inputViewport?.width) || 0, height: Number(inputViewport?.height) || 0 },
        scaled: Boolean(mappedPoint.scaled),
        scale_x: mappedPoint.scaleX,
        scale_y: mappedPoint.scaleY,
      };
      const coordinatePayload = {
        coordinate_space: outputCoordinateSpace,
        input_coordinate_space: inputCoordinateSpace,
        ...(basisFrameId ? { basis_frame_id: basisFrameId } : {}),
        coordinate_mapping: coordinateMapping,
      };
      if (normalizeMouseButton(payload.button) !== "left") {
        return {
          success: false,
          error_code: "browser_invalid_mouse_button",
          error: "Download collection clicks use the left button",
          side_effect_started: false,
          recovery: { safe_retry: true, hint: "Collect downloads with a left click." },
          x: parsedX,
          y: parsedY,
          ...coordinatePayload,
        };
      }
      const directTarget = router
        ? await resolveDirectDownloadTarget(probeEvaluate, frameInput.local.x, frameInput.local.y)
        : await resolveDirectDownloadTarget(probeEvaluate, inputX, inputY);
      const directDataUrlResult = materializeDirectDataUrlDownload(viewportId, directTarget, payload);
      if (directDataUrlResult) {
        return {
          ...directDataUrlResult,
          x: parsedX,
          y: parsedY,
          input_x: inputX,
          input_y: inputY,
          ...coordinatePayload,
          downloads_dir: controlledBrowserDownloadDir(viewportId),
          title: safeInvoke(contents, "getTitle"),
          page_url: safeInvoke(contents, "getURL"),
          dispatch_method: "direct_data_url",
        };
      }
      const button = normalizeMouseButton(payload.button);
      const clickCount = Number.isInteger(payload.clickCount) && payload.clickCount > 0 ? payload.clickCount : 1;
      const browserSession = contents?.session;
      if (!browserSession || typeof browserSession.on !== "function") {
        return {
          success: false,
          error_code: "browser_download_session_unavailable",
          error: "Browser download session is unavailable for this webContents",
          x: parsedX,
          y: parsedY,
          input_x: inputX,
          input_y: inputY,
          ...coordinatePayload,
        };
      }

      const downloadDir = controlledBrowserDownloadDir(viewportId);
      let settled = false;
      let timeoutHandle: any = null;
      let removeDownloadListener: (() => void) | null = null;

      const cleanup = () => {
        if (timeoutHandle) {
          clearTimeout(timeoutHandle);
          timeoutHandle = null;
        }
        if (removeDownloadListener) {
          removeDownloadListener();
          removeDownloadListener = null;
        }
      };

      const downloadPromise = new Promise((resolve) => {
        const onWillDownload = (_event: any, item: any, downloadWebContents: any) => {
          if (settled) return;
          if (downloadWebContents?.id && contents?.id && downloadWebContents.id !== contents.id) {
            return;
          }
          try {
            const itemFilename = readDownloadItemText(item, "getFilename") || "download";
            const requestedName = payload.asset_name ?? payload.filename ?? payload.name;
            const filename = filenameWithItemExtension(requestedName, itemFilename, "download");
            const savePath = uniqueDownloadPathSync(downloadDir, filename, Boolean(payload.overwrite));
            if (typeof item?.setSavePath === "function") {
              item.setSavePath(savePath);
            }
            const resolveDone = (_doneEvent: any, state: any) => {
              if (settled) return;
              settled = true;
              const normalizedState = normalizeText(state) || "unknown";
              const exists = fs.existsSync(savePath);
              const stat = exists ? fs.statSync(savePath) : null;
              const totalBytes = readDownloadItemNumber(item, "getTotalBytes");
              const receivedBytes = readDownloadItemNumber(item, "getReceivedBytes");
              const mimeType = readDownloadItemText(item, "getMimeType") || undefined;
              const sourceUrl = readDownloadItemText(item, "getURL") || undefined;
              if (normalizedState !== "completed") {
                resolve({
                  success: false,
                  error_code: "browser_asset_download_failed",
                  error: `Browser download ended with state: ${normalizedState}`,
                  state: normalizedState,
                  path: savePath,
                  local_path: savePath,
                  filename: path.basename(savePath),
                  suggested_filename: itemFilename,
                  original_filename: itemFilename,
                  mime_type: mimeType,
                  url: sourceUrl,
                });
                return;
              }
              resolve({
                success: true,
                path: savePath,
                local_path: savePath,
                save_path: savePath,
                filename: path.basename(savePath),
                suggested_filename: itemFilename,
                original_filename: itemFilename,
                mime_type: mimeType,
                byte_size: stat ? stat.size : (receivedBytes ?? totalBytes ?? null),
                state: normalizedState,
                url: sourceUrl,
                download: {
                  save_path: savePath,
                  filename: path.basename(savePath),
                  suggested_filename: itemFilename,
                  original_filename: itemFilename,
                  state: normalizedState,
                  mime_type: mimeType,
                  total_bytes: totalBytes,
                  received_bytes: receivedBytes,
                  url: sourceUrl,
                },
              });
            };
            if (typeof item?.once === "function") {
              item.once("done", resolveDone);
            } else if (typeof item?.on === "function") {
              item.on("done", resolveDone);
            } else {
              resolveDone(null, "completed");
            }
          } catch (downloadError) {
            if (settled) return;
            settled = true;
            resolve({
              success: false,
              error_code: "browser_asset_download_failed",
              error: (downloadError as Error)?.message || String(downloadError),
            });
          }
        };
        browserSession.on("will-download", onWillDownload);
        removeDownloadListener = () => {
          if (typeof browserSession.removeListener === "function") {
            browserSession.removeListener("will-download", onWillDownload);
          } else if (typeof browserSession.off === "function") {
            browserSession.off("will-download", onWillDownload);
          }
        };
        timeoutHandle = setTimeout(() => {
          if (settled) return;
          settled = true;
          resolve({
            success: false,
            error_code: "browser_asset_download_timeout",
            error: `No browser download completed within ${timeoutMs}ms`,
            downloads_dir: downloadDir,
          });
        }, timeoutMs);
      });

      // Everything below runs while the will-download listener and the download timeout are
      // attached, so every exit - a chooser refusal, a failed dispatch, a transport that threw -
      // releases them. A leaked listener renames the next download of this session to this
      // call's path and resolves a promise nobody is waiting on any more.
      try {
        await extendFileChooserGuard(contents, router && frameInput?.spec ? { frame: frameInput.spec } : { point: { x: inputX, y: inputY } });
        const downloadChooserRefusal = await fileChooserGuardRefusal(contents, {
          token: payload.target?.element_token ?? payload.expectedTarget?.element_token,
          point: router && frameInput?.spec ? null : { x: inputX, y: inputY },
        });
        if (downloadChooserRefusal) return downloadChooserRefusal;
        preserveNativeFocusForAiInput(contents);
        const dispatch = await sendVerifiedMouseEvents(contents, {
          command: "click_and_collect_download",
          x: inputX,
          y: inputY,
          ...(router ? { x: frameInput.local.x, y: frameInput.local.y, evaluate: probeEvaluate } : {}),
          button,
          eventTypes: ["mousemove", "mousedown", "mouseup", "click"],
          fallbackEventTypes: ["mousemove", "pointerdown", "mousedown", "pointerup", "mouseup", "click"],
          requireClick: true,
          expectedTarget: payload.target ?? payload.expectedTarget,
        }, router ? async () => {
          const point = { x: inputX, y: inputY };
          await router.mouseEvent("mouseMoved", point);
          await router.mouseEvent("mousePressed", point, { button, clickCount, buttons: mouseButtonsMask(button) });
          await router.mouseEvent("mouseReleased", point, { button, clickCount });
        } : () => {
          contents.sendInputEvent({ type: "mouseMove", x: inputX, y: inputY });
          contents.sendInputEvent({ type: "mouseDown", x: inputX, y: inputY, button, clickCount });
          contents.sendInputEvent({ type: "mouseUp", x: inputX, y: inputY, button, clickCount });
        });

        if (!dispatch.success) {
          return {
            success: false,
            error_code: dispatch.error_code || "browser_action_verification_failed",
            error: dispatch.error,
            x: parsedX,
            y: parsedY,
            input_x: inputX,
            input_y: inputY,
            ...coordinatePayload,
            button,
            dispatch_verification: dispatch.dispatchVerification,
          };
        }

        const downloadResult = await downloadPromise as Record<string, any>;
        if (!downloadResult["success"]) {
          return {
            ...downloadResult,
            x: parsedX,
            y: parsedY,
            input_x: inputX,
            input_y: inputY,
            ...coordinatePayload,
            button,
            dispatch_method: dispatch.dispatchMethod,
            dispatch_verification: dispatch.dispatchVerification,
          };
        }
        return {
          ...downloadResult,
          success: true,
          x: parsedX,
          y: parsedY,
          input_x: inputX,
          input_y: inputY,
          ...coordinatePayload,
          button,
          clickCount,
          downloads_dir: downloadDir,
          title: safeInvoke(contents, "getTitle"),
          page_url: safeInvoke(contents, "getURL"),
          dispatch_method: dispatch.dispatchMethod,
          dispatch_verification: dispatch.dispatchVerification,
          ...(router ? { input_route: "cdp_frame" } : {}),
        };
      } finally {
        cleanup();
      }
    }
  }

  // Files have already passed backend path authorization. This bridge only
  // accepts absolute path syntax; it does not grant arbitrary file-read access.
  // Contract C1 (backend chromium_attached -> aiBrowser.upload): via "input" fills an exact file input
  // token (DOM.setFileInputFiles); "file_chooser" clicks an element with chooser interception on and
  // fills the chooser it opens; "drop" drops the files at a point. The result always echoes upload_via.
  async function upload(viewportId: any, params: any = {}) {
    // Uploads run on the page thread outside withGuestContents, so they expire an unused armed answer too.
    const registrationKey = registrationKeyFor(viewportId);
    const armedBeforeUpload = pendingDialogResponseByViewport.get(registrationKey) || null;
    const result = await uploadFiles(viewportId, params);
    const reachedPage = result?.success === true || result?.side_effect_started === true;
    return expireUnusedDialogAnswer(registrationKey, armedBeforeUpload, reachedPage, result);
  }

  async function uploadFiles(viewportId: any, params: any = {}) {
    const normalizedViewportId = normalizeText(viewportId);
    const via = params?.via === undefined || params?.via === null ? "input" : normalizeText(params.via);
    const method = via === "file_chooser" ? "cdp_file_chooser" : via === "drop" ? "cdp_drag_drop" : "dom_set_file_input_files";
    let dispatchState = "not_dispatched";
    const fail = (code: string, error: string, extra: any = {}) => {
      const started = extra.side_effect_started !== undefined ? extra.side_effect_started : dispatchState !== "not_dispatched";
      return {
        success: false, error_code: code, error, upload_via: via, method,
        sideEffectStarted: started, dispatch_state: dispatchState,
        recovery: { safe_retry: started === false },
        ...extra,
        side_effect_started: started,
      };
    };
    if (!["input", "file_chooser", "drop"].includes(via)) {
      return fail("browser_upload_via_invalid", "upload via must be input, file_chooser or drop");
    }
    const files = Array.isArray(params?.files) ? [...params.files] : [];
    const token = params?.target?.element_token;
    if (via === "input" && (typeof token !== "string" || !token.trim() || token.length > 2048)) {
      return fail("browser_snapshot_ref_stale", "Upload requires an exact resolved element token");
    }
    if (!files.length || files.length > 100 || files.some((file: any) =>
      typeof file !== "string" || !file || file.length > 32767 || file.includes("\0") || !path.isAbsolute(file))) {
      return fail("browser_upload_files_invalid", "Upload requires 1..100 backend-authorized absolute file paths");
    }
    const point = params?.point;
    const requested = { x: parsePoint(point?.x, NaN), y: parsePoint(point?.y, NaN) };
    if (via !== "input" && (!Number.isFinite(requested.x) || !Number.isFinite(requested.y))) {
      return fail("browser_upload_target_invalid", `upload via ${via} requires point {x, y}`);
    }
    const expectedNames = files.map((file: string) => path.basename(file));
    // Do not use legacy guest discovery: it may select the first sibling webview.
    const registration = getRegistration(normalizedViewportId);
    const contents = registration?.explicitGuest && registration.guestId
      ? resolveContentsById(registration.guestId) : null;
    if (!contents || !isGuestForHost(contents, registration.hostId)) {
      return fail("browser_upload_registration_changed", "Upload requires an explicitly registered guest");
    }
    const guestId = contents.id;
    const browserDebugger = contents.debugger;
    if (!browserDebugger || typeof browserDebugger.sendCommand !== "function") {
      return fail("browser_upload_cdp_unavailable", "Exact guest CDP transport is unavailable");
    }
    const frameSpec = via !== "input" || params?.frame === undefined ? null : parseFrameSpec(params.frame);
    if (frameSpec && frameSpec.success === false) return fail(frameSpec.error_code, frameSpec.error);
    const frameInput = via === "file_chooser" ? parseFrameInput(params?.frame) : null;
    if (frameInput?.failure) return fail(frameInput.failure.error_code, frameInput.failure.error);
    if (frameInput?.spec && !frameInput.local) return fail("browser_frame_invalid", "A frame file chooser click requires frame.point");
    // The page is paused by a dialog: nothing can be sent until it is answered.
    const openDialog = activeJavaScriptDialogByViewport.get(normalizedViewportId);
    if (openDialog) return { ...javascriptDialogPausedResult(openDialog, "Upload", false), upload_via: via, method };
    let invalidated = false;
    const onNavigation = (_event: any, _url: any, _inPlace: any, isMainFrame: any) => {
      if (isMainFrame !== false) invalidated = true;
    };
    const invalidate = () => { invalidated = true; };
    contents.on?.("did-start-navigation", onNavigation);
    contents.on?.("render-process-gone", invalidate);
    contents.on?.("destroyed", invalidate);
    browserDebugger.on?.("detach", invalidate);
    const current = () => !invalidated && getRegistration(normalizedViewportId) === registration
      && registration.guestId === guestId && resolveContentsById(guestId) === contents
      && isGuestForHost(contents, registration.hostId);
    const group = makeProbeToken("upload");
    let lease: any = null;
    let chooserLease: any = null;
    // Whether the file chooser click reached the page (a later transport error still has that side effect).
    let chooserClick: "none" | "sending" | "sent" = "none";
    // Object groups to release, per CDP session they were created in.
    const objectSessions = new Set<string | undefined>();
    // A frame file input lives in that frame's world and session; top-level inputs keep the page session.
    let frameContext: any = null;
    const send = (command: string, payload: any) => runCaptureStageWithTimeout(
      `upload ${command}`, () => browserDebugger.sendCommand(command, payload, frameContext?.sessionId), 10000
    );
    const sendIn = (sessionId: string | undefined) => (command: string, payload: any = {}) => runCaptureStageWithTimeout(
      `upload ${command}`, () => browserDebugger.sendCommand(command, payload, sessionId), 10000
    );
    const finishFill = (outcome: any, extra: any = {}) => {
      dispatchState = outcome.ok ? "complete" : outcome.dispatchState;
      if (!outcome.ok) {
        return fail(outcome.code, outcome.error, {
          ...(outcome.verification ? { verification: outcome.verification } : {}),
          ...(Array.isArray(outcome.names) ? { files: outcome.names } : {}),
          ...(dispatchState !== "not_dispatched" ? { recovery: { safe_retry: false, hint: "The files may already be set on the page. Take a snapshot before trying again." } } : {}),
          ...extra,
        });
      }
      return {
        success: true, upload_via: via, method, sideEffectStarted: true, side_effect_started: true, dispatch_state: "complete",
        dispatch_method: "cdp.DOM.setFileInputFiles", files: outcome.names, verification: outcome.verification, ...extra,
      };
    };
    // Fill the input of an intercepted chooser in the session its event came on (its backendNodeId is only valid there).
    const fillChooserRecord = async (record: any, extra: any = {}) => {
      // This result tells the AI about the chooser; a later command must not report it again.
      record.reported = true;
      const chooser = fileChooserReport(record);
      if (record.guestId !== guestId) return fail("browser_snapshot_ref_stale", "The file chooser belongs to a page that was replaced", { file_chooser: chooser, ...extra });
      if (!record.backendNodeId) {
        return fail("browser_upload_chooser_unsupported", "The page opened a File System Access picker, which has no file input to fill; the page received a cancel (AbortError)", {
          file_chooser: chooser, side_effect_started: true,
          recovery: { safe_retry: false, x: requested.x, y: requested.y, hint: "Retrying the click does not help. If the page accepts dropped files, upload with x,y to drop them there." },
          ...extra,
        });
      }
      if (record.mode !== "selectMultiple" && files.length > 1) {
        // The intercepted chooser stays open: name its input so one file can go there without another click.
        if (!record.target) record.target = await registerFileChooserTarget(contents, record, frameInput?.spec || null);
        return fail("browser_upload_multiple_not_allowed", "The page's file chooser accepts one file", {
          file_chooser: fileChooserReport(record),
          recovery: {
            safe_retry: extra.side_effect_started !== true,
            ...(record.target ? { target: record.target } : {}),
            hint: record.target ? "Upload a single file with target set to this element_token; do not click again." : "Upload a single file.",
          },
          ...extra,
        });
      }
      const chooserSend = sendIn(record.sessionId);
      objectSessions.add(record.sessionId);
      const resolved = await chooserSend("DOM.resolveNode", { backendNodeId: record.backendNodeId, objectGroup: group });
      if (!current()) return fail("browser_upload_registration_changed", "Guest registration changed during upload resolution", { file_chooser: chooser, ...extra });
      const objectId = resolved?.object?.objectId;
      if (typeof objectId !== "string" || !objectId) return fail("browser_snapshot_ref_stale", "The file chooser's input is no longer in the page", { file_chooser: chooser, ...extra });
      const outcome = await fillFileInputObject({
        send: chooserSend, objectId, files, expectedNames, token: null, isCurrent: current, changedCode: "browser_upload_registration_changed", log: logDebug,
      });
      if (outcome.ok) record.consumed = true;
      return finishFill(outcome, { file_chooser: fileChooserReport(record), ...extra });
    };

    const toInput = async () => {
      // A token minted for an intercepted chooser names that chooser's node in its own session.
      const chooserRecord = frameSpec ? null : fileChooserGuard.findByToken(normalizedViewportId, token);
      if (chooserRecord) return fillChooserRecord(chooserRecord);
      if (frameSpec) {
        const router = frameRouterFor(normalizedViewportId, contents);
        if (!router) return fail("browser_frame_unavailable", "Guest CDP transport is unavailable for frame control");
        const resolvedFrame = await router.resolve(frameSpec);
        if (resolvedFrame.success === false) return fail(resolvedFrame.error_code, resolvedFrame.error, { reason: resolvedFrame.reason });
        frameContext = resolvedFrame.contexts[resolvedFrame.contexts.length - 1];
        if (!current()) return fail("browser_upload_registration_changed", "Guest registration changed during frame resolution");
      }
      // The optional selector is deliberately never executed, even for a missing
      // token. A CDP object pins the element instead of re-querying a first match.
      objectSessions.add(frameContext?.sessionId);
      const resolved = await send("Runtime.evaluate", {
        expression: `(() => { const registry = window.__KAIT_BROWSER_ELEMENT_TOKENS__; return registry?.byToken instanceof Map ? registry.byToken.get(${JSON.stringify(token)}) || null : null; })()`,
        returnByValue: false, objectGroup: group,
        ...(frameContext?.contextId === undefined ? {} : { contextId: frameContext.contextId }),
      });
      if (!current()) return fail("browser_upload_registration_changed", "Guest registration changed during upload resolution");
      const objectId = resolved?.result?.objectId;
      if (resolved?.exceptionDetails || !objectId || resolved?.result?.subtype !== "node") {
        return fail("browser_snapshot_ref_stale", "Exact file input token is stale or unavailable");
      }
      return finishFill(await fillFileInputObject({
        send, objectId, files, expectedNames, token, isCurrent: current, changedCode: "browser_upload_registration_changed", log: logDebug,
      }));
    };

    const throughChooser = async () => {
      const router = frameInput?.spec ? frameRouterFor(normalizedViewportId, contents) : null;
      if (frameInput?.spec && !router) return fail("browser_frame_unavailable", "Guest CDP transport is unavailable for frame control");
      const inputViewport = await resolveInputViewportSize(contents);
      const mapped = mapBrowserPointToInputViewport(inputViewport, requested.x, requested.y, params, aiViewportForInput(inputViewport));
      const unavailable = (error: string, failures: any = null) => fail("browser_upload_chooser_unavailable", error, {
        side_effect_started: false, ...(failures ? { interception_failures: failures } : {}),
        recovery: { safe_retry: true, hint: "Nothing was clicked. Retry once the page is loaded, or upload with x,y to drop the files if the page accepts drops." },
      });
      // Interception first: without it this click would open the system file dialog in the owner's window.
      chooserLease = await fileChooserGuard.arm(normalizedViewportId, fileChooserSendFor(contents), [undefined]);
      if (!chooserLease.armed) return unavailable("File chooser interception could not be turned on, so nothing was clicked", chooserLease.failures);
      try {
        const sessions = await fileChooserFrameSessions(normalizedViewportId, contents,
          frameInput?.spec ? { frame: frameInput.spec } : { point: { x: mapped.x, y: mapped.y } });
        await chooserLease.extend(sessions);
      } catch (error) {
        return unavailable(`File chooser interception could not reach the target frame, so nothing was clicked: ${(error as Error)?.message || String(error)}`);
      }
      if (chooserLease.failures.length) return unavailable("File chooser interception could not be turned on in the target frame, so nothing was clicked", chooserLease.failures);
      if (!current()) return fail("browser_upload_registration_changed", "Guest registration changed before the file chooser click");
      const floor = fileChooserGuard.floor();
      const timeoutMs = Math.max(100, Math.min(Number(params?.timeout_ms) || FILE_CHOOSER_LIMITS.chooserWaitMs, FILE_CHOOSER_LIMITS.maxChooserWaitMs));
      chooserClick = "sending";
      const clicked: any = await clickInContents(contents, requested.x, requested.y, {
        button: "left", domFallback: false,
        ...(params?.target && typeof params.target === "object" ? { target: params.target } : {}),
        ...(params?.coordinate_space ? { coordinate_space: params.coordinate_space } : {}),
        ...(params?.basis_frame_id ? { basis_frame_id: params.basis_frame_id } : {}),
      }, router, frameInput);
      chooserClick = "sent";
      const click = {
        success: Boolean(clicked?.success), dispatch_method: clicked?.dispatch_method ?? null,
        input_x: clicked?.input_x ?? mapped.x, input_y: clicked?.input_y ?? mapped.y, ...(router ? { input_route: "cdp_frame" } : {}),
      };
      const record = await fileChooserGuard.waitFor(normalizedViewportId, floor, clicked?.success ? timeoutMs : Math.min(timeoutMs, 300));
      if (!record) {
        if (!clicked?.success) {
          return fail(clicked?.error_code || "browser_action_verification_failed", clicked?.error || "The click could not be verified",
            { side_effect_started: clicked?.side_effect_started ?? null, click, dispatch_verification: clicked?.dispatch_verification,
              ...(clicked?.recovery ? { recovery: clicked.recovery } : {}) });
        }
        return fail("browser_upload_no_file_chooser", "The click reached the element but no file chooser opened", {
          side_effect_started: true, click,
          recovery: { safe_retry: false, x: requested.x, y: requested.y, hint: "upload with x,y drops files there (for drop zones that do not open a file chooser)" },
        });
      }
      // The click already reached the page: every outcome from here on has a side effect.
      return fillChooserRecord(record, { click, side_effect_started: true });
    };

    const byDrop = async () => {
      const inputViewport = await resolveInputViewportSize(contents);
      const mapped = mapBrowserPointToInputViewport(inputViewport, requested.x, requested.y, params, aiViewportForInput(inputViewport));
      // A button still held by raw input would turn this drop into a drag of that press.
      const held = rawMouseDownByViewport.get(normalizedViewportId);
      if (held) {
        try {
          await sendIn(undefined)("Input.dispatchMouseEvent", { type: "mouseReleased", x: held.x, y: held.y, button: normalizeMouseButton(held.button), clickCount: 1, buttons: 0 });
          rawMouseDownByViewport.delete(normalizedViewportId);
        } catch (error) {
          return fail("browser_pointer_button_held", `The ${held.button} mouse button is still held and could not be released; nothing was dropped`, {
            side_effect_started: false, recovery: { safe_retry: true, hint: "Release the button with mouseup, then retry." },
          });
        }
      }
      const outcome = await dropFilesAtPoint({
        send: (command: string, payload: Record<string, unknown> = {}, sessionId?: string) => sendIn(sessionId)(command, payload),
        sleep, point: { x: mapped.x, y: mapped.y }, files, expectedNames, log: logDebug,
      });
      const where = { x: requested.x, y: requested.y, input_x: mapped.x, input_y: mapped.y, ...(held ? { released_held_button: held.button } : {}) };
      if (outcome.ok) {
        dispatchState = "complete";
        return {
          success: true, upload_via: via, method, sideEffectStarted: true, side_effect_started: true, dispatch_state: "complete",
          dispatch_method: "cdp.Input.dispatchDragEvent", files: outcome.names, verification: outcome.verification, ...where,
        };
      }
      dispatchState = outcome.sideEffectStarted === null ? "unknown" : outcome.code === "browser_upload_drop_not_accepted" || !outcome.sideEffectStarted ? "not_dispatched" : "complete";
      return fail(outcome.code, outcome.error, {
        side_effect_started: outcome.sideEffectStarted,
        ...(outcome.reason ? { reason: outcome.reason } : {}),
        ...(outcome.cleanupDragleave === undefined ? {} : { cleanup_dragleave: outcome.cleanupDragleave }),
        ...(outcome.verification ? { verification: outcome.verification } : {}),
        recovery: { safe_retry: outcome.safeRetry, hint: outcome.hint },
        ...where,
      });
    };

    try {
      // Share the existing guest CDP lease so screenshot recovery cannot detach
      // our remote object midway through an upload. Never attach a different tab.
      lease = await acquireGuestCdpCaptureLease(contents, [], 1, null, Date.now() + 10000);
      if (!lease.acquired) return fail("browser_upload_cdp_unavailable", lease.error);
      if (!current()) return fail("browser_upload_registration_changed", "Guest registration changed before upload");
      ensureGuestObservedListeners(normalizedViewportId, contents);
      if (!current() || readDebuggerAttachedState(browserDebugger) !== true) {
        return fail("browser_upload_cdp_unavailable", "Exact guest debugger could not be attached");
      }
      const work = via === "file_chooser" ? throughChooser : via === "drop" ? byDrop : toInput;
      const outcome = await runUntilJavaScriptDialog(normalizedViewportId, "Upload", work);
      if (outcome?.error_code === "browser_dialog_opened") return { ...outcome, upload_via: via, method, dispatch_state: dispatchState };
      return outcome;
    } catch (error) {
      // Assigned inside the via closures, so read it as a plain string here.
      const clickState: string = chooserClick;
      const clickEffect = clickState === "sent" ? { side_effect_started: true } : clickState === "sending" ? { side_effect_started: null } : {};
      return fail("browser_upload_transport_failed", (error as Error)?.message || String(error), clickEffect);
    } finally {
      for (const sessionId of objectSessions) {
        try { await sendIn(sessionId)("Runtime.releaseObjectGroup", { objectGroup: group }); }
        catch (error) { logDebug("[AI Browser] Upload object cleanup unavailable", error); }
      }
      chooserLease?.release();
      contents.removeListener?.("did-start-navigation", onNavigation);
      contents.removeListener?.("render-process-gone", invalidate);
      contents.removeListener?.("destroyed", invalidate);
      browserDebugger.removeListener?.("detach", invalidate);
      lease?.release();
    }
  }

  /** CDP key definitions typing `text` one key press per character (Enter for newlines, Tab for tabs). */
  function typingKeyDefinitions(text: string) {
    const definitions: any[] = [];
    for (const character of text.replace(/\r\n?/g, "\n")) {
      const name = character === "\n" ? "Enter" : character === "\t" ? "Tab" : character === " " ? "Space" : character;
      // A character outside one UTF-16 unit (emoji) carries its text with no key code.
      definitions.push(cdpKeyDefinition(name, []) || { key: character, code: "", keyCode: 0, text: character });
    }
    return definitions;
  }

  async function typeKeyEvents(registrationKey: string, contents: any, text: string, frameInput: any) {
    if (frameRouterFor(registrationKey, contents)) {
      return withFrameRouter(registrationKey, contents, async (router: any) => {
        const target = frameInput.spec ? await router.inputTarget(frameInput.spec) : undefined;
        if (target && target.success === false) return target;
        await extendFileChooserGuard(contents, frameInput.spec ? { frame: frameInput.spec } : { focus: true });
        for (const definition of typingKeyDefinitions(text)) {
          await router.key("keyDown", definition, 0, target);
          await router.key("keyUp", definition, 0, target);
        }
        return { success: true, text, method: "cdp.Input.dispatchKeyEvent", typing_route: "key_events", ...(frameInput.spec ? { input_route: "cdp_frame" } : {}) };
      });
    }
    // sendInputEvent keys never reach a cross-origin frame.
    if (frameInput.spec || await focusIsInCrossOriginFrame(contents)) {
      return targetFailure("browser_frame_unavailable", "Guest CDP transport is unavailable for typing into a frame");
    }
    for (const definition of typingKeyDefinitions(text)) {
      const keyCode = normalizeElectronKeyCode(definition.key);
      contents.sendInputEvent({ type: "keyDown", keyCode });
      if (definition.text !== undefined) contents.sendInputEvent({ type: "char", keyCode: definition.text });
      contents.sendInputEvent({ type: "keyUp", keyCode });
    }
    return { success: true, text, method: "sendInputEvent", typing_route: "key_events" };
  }

  // The backend decides where text goes (kait_os_main/services/browser/typing_route.py): route
  // "insert_text" for a text-editable focus, "key_events" (one key press per character) for any
  // other focus. insertText writes into the frame's selection - an earlier text field when a
  // canvas or widget holds focus. A command without a route (legacy host IPC) inserts text.
  async function typeText(viewportId: any, text: any, options: any = {}) {
    const frameInput = parseFrameInput(options?.frame);
    if (frameInput.failure) return frameInput.failure;
    const keyEvents = normalizeText(options?.route) === "key_events";
    const credentialOrigin = options?.kait_credential_origin;
    return withGuestContents(viewportId, "Type", async (contents: any, registrationKey: string) => {
      const normalizedText = String(text ?? "");
      if (credentialOrigin !== undefined) {
        const isSameOrigin = () => {
          try { return typeof credentialOrigin === 'string' && credentialOrigin.startsWith('https://') && new URL(contents.getURL()).origin === credentialOrigin; }
          catch { return false; }
        };
        // The fences below are about identity - same origin, no cross-origin frame, and the
        // exact target the Owner authorized - not about which input mechanism carries the
        // text. A person types a password one key at a time, so key events are the ordinary
        // route here too; insertText stays as the fallback for a runtime that cannot
        // dispatch keys. Rejecting key events outright made a saved sign-in structurally
        // distinguishable from a human typing it.
        const insertable = typeof contents.insertText === 'function';
        if (frameInput.spec || !isSameOrigin() || await focusIsInCrossOriginFrame(contents) ||
            !isSameOrigin() || options.isCredentialTargetCurrent?.() === false || (!keyEvents && !insertable)) {
          return targetFailure('browser_credential_target_changed', 'The authorized credential target is no longer available');
        }
        if (keyEvents) {
          const typed = await typeKeyEvents(registrationKey, contents, normalizedText, frameInput);
          // The credential never travels back in the result, on either route.
          const { text: _omittedText, ...rest } = typed as any;
          return rest;
        }
        await contents.insertText(normalizedText);
        return { success: true, method: 'protected_insertText' };
      }
      preserveNativeFocusForAiInput(contents);
      if (!normalizedText) {
        return { success: true, text: normalizedText, method: "noop" };
      }
      if (keyEvents) return typeKeyEvents(registrationKey, contents, normalizedText, frameInput);
      if (frameInput.spec || await focusIsInCrossOriginFrame(contents)) {
        return withFrameRouter(registrationKey, contents, async (router: any) => {
          const target = frameInput.spec ? await router.inputTarget(frameInput.spec) : undefined;
          if (target && target.success === false) return target;
          await router.insertText(normalizedText, target);
          return { success: true, text: normalizedText, method: "cdp.Input.insertText", input_route: "cdp_frame" };
        });
      }
      if (typeof contents.insertText === "function") {
        await contents.insertText(normalizedText);
        return { success: true, text: normalizedText, method: "insertText" };
      }
      for (const char of normalizedText) {
        contents.sendInputEvent({ type: "char", keyCode: char });
      }
      return { success: true, text: normalizedText, method: "sendInputEvent" };
    });
  }

  async function pressKey(viewportId: any, key: any, modifiers: any = [], repeat: any = 1, options: any = {}) {
    const frameInput = parseFrameInput(options?.frame);
    if (frameInput.failure) return frameInput.failure;
    return withGuestContents(viewportId, "Key", async (contents: any, registrationKey: string) => {
      const requestedKey = String(key ?? "");
      const normalizedKey = normalizeElectronKeyCode(requestedKey);
      const normalizedModifiers = Array.isArray(modifiers) ? modifiers : [];
      const normalizedRepeat = Math.max(1, Number.isInteger(repeat) ? Number(repeat) : 1);
      const printableText = normalizedKey === "Enter" ? "\r" : printableElectronKeyText(requestedKey, normalizedModifiers);
      preserveNativeFocusForAiInput(contents);
      if (frameInput.spec || await focusIsInCrossOriginFrame(contents)) {
        const definition = cdpKeyDefinition(requestedKey, normalizedModifiers);
        if (!definition) return targetFailure("browser_key_unsupported", `Key cannot be dispatched into a frame: ${requestedKey}`);
        const mask = cdpModifierMask(normalizedModifiers);
        return withFrameRouter(registrationKey, contents, async (router: any) => {
          const target = frameInput.spec ? await router.inputTarget(frameInput.spec) : undefined;
          if (target && target.success === false) return target;
          await extendFileChooserGuard(contents, frameInput.spec ? { frame: frameInput.spec } : { focus: true });
          const menuClaim = keyOpensContextMenu(requestedKey, normalizedModifiers) ? contextMenuClaims.expect(contents, "keyboard", normalizedRepeat) : null;
          try {
            for (let index = 0; index < normalizedRepeat; index += 1) {
              await router.key("keyDown", definition, mask, target);
              await router.key("keyUp", definition, mask, target);
            }
          } finally {
            contextMenuClaims.settle(menuClaim);
          }
          const inserted = definition.text !== undefined && (mask & ~8) === 0 ? definition.text.repeat(normalizedRepeat) : "";
          return { success: true, key: normalizedKey, requestedKey, modifiers: normalizedModifiers, repeat: normalizedRepeat,
            insertedText: inserted, method: "cdp.Input.dispatchKeyEvent", input_route: "cdp_frame" };
        });
      }
      const menuClaim = keyOpensContextMenu(requestedKey, normalizedModifiers) ? contextMenuClaims.expect(contents, "keyboard", normalizedRepeat) : null;
      try {
        for (let index = 0; index < normalizedRepeat; index += 1) {
          contents.sendInputEvent({ type: "keyDown", keyCode: normalizedKey, modifiers: normalizedModifiers });
          if (printableText !== null) {
            contents.sendInputEvent({ type: "char", keyCode: printableText, modifiers: normalizedModifiers });
          }
          contents.sendInputEvent({ type: "keyUp", keyCode: normalizedKey, modifiers: normalizedModifiers });
        }
      } finally {
        contextMenuClaims.settle(menuClaim);
      }
      return {
        success: true,
        key: normalizedKey,
        requestedKey,
        modifiers: normalizedModifiers,
        repeat: normalizedRepeat,
        insertedText: printableText === null ? "" : printableText.repeat(normalizedRepeat),
      };
    });
  }

  async function scroll(viewportId: any, deltaX: any, deltaY: any) {
    return withGuestContents(viewportId, "Scroll", async (contents: any) => {
      const parsedDeltaX = parsePoint(deltaX);
      const parsedDeltaY = parsePoint(deltaY);
      preserveNativeFocusForAiInput(contents);
      contents.sendInputEvent({
        type: "mouseWheel",
        x: 0,
        y: 0,
        deltaX: -parsedDeltaX,
        deltaY: -parsedDeltaY,
        canScroll: true,
      });
      return { success: true, deltaX: parsedDeltaX, deltaY: parsedDeltaY };
    });
  }

  async function navigate(viewportId: any, url: any) {
    return withGuestContents(viewportId, "Navigate", async (contents: any) => {
      const targetUrl = normalizeText(url);
      if (!targetUrl) {
        return { success: false, error: "URL is required" };
      }
      try {
        const navigation = contents.loadURL(targetUrl);
        if (navigation && typeof navigation.catch === "function") {
          navigation.catch((error: any) => {
            if (isNavigationAbortError(error)) {
              return;
            }
            logError(`[AI Browser] Deferred navigation error:`, error);
          });
        }
      } catch (error) {
        if (!isNavigationAbortError(error)) {
          throw error;
        }
        return {
          success: true,
          url: targetUrl,
          accepted: true,
          nonFatal: true,
          navigationAborted: true,
          reason: "Navigation was superseded or aborted by the guest view.",
        };
      }
      return { success: true, url: targetUrl, accepted: true };
    });
  }

  async function goBack(viewportId: any) {
    return withGuestContents(viewportId, "GoBack", async (contents: any) => {
      if (!(contents.navigationHistory ?? contents).canGoBack()) {
        return { success: false, error: "Cannot go back" };
      }
      (contents.navigationHistory ?? contents).goBack();
      return { success: true };
    });
  }

  async function goForward(viewportId: any) {
    return withGuestContents(viewportId, "GoForward", async (contents: any) => {
      if (!(contents.navigationHistory ?? contents).canGoForward()) {
        return { success: false, error: "Cannot go forward" };
      }
      (contents.navigationHistory ?? contents).goForward();
      return { success: true };
    });
  }

  async function reload(viewportId: any) {
    return withGuestContents(viewportId, "Reload", async (contents: any) => {
      contents.reload();
      return { success: true };
    });
  }

  async function getState(viewportId: any) {
    return withGuestContents(viewportId, "GetState", async (contents: any, registrationKey: string) => {
      const inputViewport = await resolveInputViewportSize(contents);
      return {
        success: true,
        targetId: `electron-webcontents:${contents.id}`,
        url: contents.getURL(),
        title: contents.getTitle(),
        canGoBack: (contents.navigationHistory ?? contents).canGoBack(),
        canGoForward: (contents.navigationHistory ?? contents).canGoForward(),
        isLoading: resolveViewportLoadingState(contents),
        observed: cloneObservedState(observedStateForViewport(registrationKey)),
        ...aiBrowserViewportMetadata(inputViewport, aiViewportForInput(inputViewport), null, currentViewportProfile),
      };
    });
  }

  async function setViewportProfile(viewportId: any, profile: any = {}) {
    currentViewportProfile = normalizeAIBrowserViewportProfile(profile?.viewport_profile || profile, defaultAiViewport);
    return withGuestContents(viewportId, "SetViewportProfile", async (contents: any) => {
      const inputViewport = await resolveInputViewportSize(contents);
      const browserEnvironment = await readAIBrowserViewportEnvironment(contents);
      return {
        success: true,
        ...aiBrowserViewportMetadata(inputViewport, aiViewportForInput(inputViewport), browserEnvironment, currentViewportProfile),
      };
    });
  }

  async function listTargets(viewportId: any) {
    const group = targetGroups.get(normalizeText(viewportId));
    if (group) return { success: true, targets: Array.from(group.targets.values()).map((entry: any) => targetDescriptor(group, entry)).filter(Boolean), current_target_id: group.activeTargetId, target_control: { contract_version: 1, model: "multi_target", supports_enumeration: true, supports_activation: true, supports_create: true, supports_close: true, supports_explicit_target: true, supports_background_control: true } };
    return withGuestContents(viewportId, "ListTargets", async (contents: any) => ({
      success: true,
      targets: [
        {
          targetId: `electron-webcontents:${contents.id}`,
          active: true,
          url: contents.getURL(),
          title: contents.getTitle(),
        },
      ],
    }));
  }

  async function dialogAccept(viewportId: any, options: any = {}) {
    return withGuestContents(viewportId, "DialogAccept", async (contents: any, registrationKey: string) => {
      const handled = await handleJavaScriptDialogResponse(registrationKey, contents, "accept", options);
      return handled || armDialogResponse(registrationKey, "accept", options);
    });
  }

  async function dialogDismiss(viewportId: any, options: any = {}) {
    return withGuestContents(viewportId, "DialogDismiss", async (contents: any, registrationKey: string) => {
      const handled = await handleJavaScriptDialogResponse(registrationKey, contents, "dismiss", options);
      return handled || armDialogResponse(registrationKey, "dismiss", options);
    });
  }

  function listViewports(hostId?: number) {
    pruneDestroyedRegistrations();
    const viewports = Array.from(registeredWebviews.entries())
      .filter(([viewportId, registration]) => hostId == null || (registration.hostId === hostId && !isTargetRegistrationKey(viewportId)))
      .map(([viewportId]) => viewportId);
    return { success: true, viewports };
  }

  const TARGET_REGISTRATION_KEY_SEPARATOR = "::target::";

  function isTargetRegistrationKey(viewportId: any) {
    return normalizeText(viewportId).includes(TARGET_REGISTRATION_KEY_SEPARATOR);
  }

  // Legacy viewport-keyed IPC predates retained tabs. A tab registration key is
  // internal: tabs are reached only through targetCommand, which enforces generation
  // and background rules. A viewport answers only to the live window that hosts it;
  // an unknown viewport passes through so the operation reports its own "not registered".
  function legacyViewportCallerFailure(senderId: any, viewportId: any) {
    if (isTargetRegistrationKey(viewportId)) {
      return targetFailure("browser_scope_mismatch", "Browser tabs are controlled only through target commands");
    }
    const id = normalizeText(viewportId);
    const hostId = targetGroups.get(id)?.hostId ?? registeredWebviews.get(id)?.hostId;
    if (hostId != null && hostId !== senderId && resolveContentsById(hostId)) {
      return targetFailure("browser_scope_mismatch", "Viewport belongs to another host");
    }
    return null;
  }

  function targetFailure(code: string, error: string) {
    return { success: false, error_code: code, error, side_effect_started: false };
  }

  function targetDescriptor(group: any, entry: any) {
    const contents = resolveContentsById(entry.guestId);
    if (!contents || !isGuestForHost(contents, group.hostId)) return null;
    return { targetId: entry.targetId, target_id: entry.targetId, target_generation: entry.generation, active: group.activeTargetId === entry.targetId, control_active: group.activeTargetId === entry.targetId, surface_active: group.surfaceTargetId === entry.targetId, controllable: true, url: contents.getURL(), title: contents.getTitle() };
  }

  function registerTarget(viewportId: string, hostContents: any, guestId: number, slotId: string) {
    const id = normalizeText(viewportId);
    if (!id || !normalizeText(slotId) || !isGuestForHost(resolveContentsById(guestId), hostContents?.id)) return targetFailure("browser_target_not_found", "An exact host-owned webview is required");
    let group = targetGroups.get(id);
    if (group && group.hostId !== hostContents.id) return targetFailure("browser_scope_mismatch", "Viewport belongs to another host");
    if (!group) {
      group = { hostId: hostContents.id, targets: new Map(), activeTargetId: null, surfaceTargetId: null, protectedLoginSurfaceEpoch: 0 };
      targetGroups.set(id, group);
      hostContents.once("destroyed", () => { if (targetGroups.get(id) === group) { for (const entry of group.targets.values()) { entry.features?.dispose(); clearRegistration(entry.key); } targetGroups.delete(id); } });
    }
    let entry = Array.from(group.targets.values()).find((item: any) => item.slotId === slotId) as any;
    if (entry?.guestId === guestId) return { success: true, ...targetDescriptor(group, entry) };
    if (!entry && group.targets.size >= 16) return targetFailure("browser_tab_limit", "Maximum 16 tabs per browser session");
    const targetId = entry?.targetId || `electron-target:${targetBootId}:${require("crypto").randomUUID()}`;
    const key = `${id}${TARGET_REGISTRATION_KEY_SEPARATOR}${targetId}`;
    entry?.features?.dispose();
    const registered = registerHost(key, hostContents, { guestContentsId: guestId });
    if (!registered.success) return registered;
    entry = { slotId, targetId, key, guestId, generation: nextTargetGeneration++ };
    group.targets.set(targetId, entry);
    const registeredEntry = entry;
    const guest = resolveContentsById(guestId);
    guest?.once?.("destroyed", () => {
      if (group.targets.get(targetId) !== registeredEntry) return;
      registeredEntry.features?.dispose();
      clearRegistration(key);
      rawMouseDownByViewport.delete(key);
      // Keep the slot tombstone so a replacement keeps its opaque ID but advances generation.
      if (group.activeTargetId === targetId) group.activeTargetId = null;
      if (group.surfaceTargetId === targetId) group.surfaceTargetId = null;
    });
    if (!group.activeTargetId && group.targets.size === 1) group.activeTargetId = group.surfaceTargetId = targetId;
    return { success: true, ...targetDescriptor(group, entry) };
  }

  function resolveTargetEntry(viewportId: string, target: any = {}, senderId?: number) {
    const group = targetGroups.get(normalizeText(viewportId));
    if (!group || (senderId != null && senderId !== group.hostId)) return { failure: targetFailure("browser_scope_mismatch", "Unknown browser viewport or host") };
    const targetId = target.target_id || target.targetId || group.activeTargetId;
    const entry = group.targets.get(targetId);
    if (!entry || !targetDescriptor(group, entry)) return { failure: targetFailure("browser_target_not_found", "Browser target is closed or unavailable") };
    const generation = target.target_generation ?? target.targetGeneration;
    if ((target.target_id || target.targetId) && (!Number.isInteger(generation) || generation <= 0)) return { failure: targetFailure("browser_target_generation_required", "Explicit target requires its positive generation") };
    if (generation != null && generation !== entry.generation) return { failure: targetFailure("browser_target_stale", "Browser target generation changed") };
    return { group, entry };
  }

  // This is a private main-process method, never an IPC or targetCommand verb.
  function prepareProtectedOwnerOtp(
    target: Readonly<{ viewportId: string; hostContentsId: number; targetId: string; targetGeneration: number }>,
    admission: ProtectedOtpAdmission,
  ) {
    const { viewportId, hostContentsId, targetId, targetGeneration } = target;
    if (!viewportId || normalizeText(viewportId) !== viewportId || !targetId
        || !Number.isSafeInteger(hostContentsId) || hostContentsId < 1
        || !Number.isSafeInteger(targetGeneration) || targetGeneration < 1) return Promise.resolve(null);
    const group = targetGroups.get(viewportId);
    const entry = group?.targets.get(targetId);
    const guest = resolveContentsById(entry?.guestId);
    const host = resolveContentsById(hostContentsId);
    const registration = registeredWebviews.get(entry?.key);
    if (!host || !guest || !entry || !registration) return Promise.resolve(null);
    return protectedOwnerOtp.prepare(guest, () => targetGroups.get(viewportId) === group
      && group.hostId === hostContentsId && group.surfaceTargetId === targetId
      && group.targets.get(targetId) === entry && entry.generation === targetGeneration
      && registeredWebviews.get(entry.key) === registration && registration.guestId === guest.id
      && resolveContentsById(hostContentsId) === host && resolveContentsById(entry.guestId) === guest
      && guest.hostWebContents === host && isGuestForHost(guest, hostContentsId), admission);
  }
  function pinProtectedOwnerLoginSurface(
    target: Readonly<{ viewportId: string; hostContentsId: number; targetId: string; targetGeneration: number }>,
  ) {
    const { viewportId, hostContentsId, targetId, targetGeneration } = target;
    if (!viewportId || normalizeText(viewportId) !== viewportId || !targetId
        || !Number.isSafeInteger(hostContentsId) || hostContentsId < 1
        || !Number.isSafeInteger(targetGeneration) || targetGeneration < 1) return null;
    const group = targetGroups.get(viewportId);
    const entry = group?.targets.get(targetId);
    const epoch = group?.protectedLoginSurfaceEpoch;
    const guest = resolveContentsById(entry?.guestId);
    const host = resolveContentsById(hostContentsId);
    const registration = registeredWebviews.get(entry?.key);
    if (!host || !guest || !entry || !registration) return null;
    const isExactTarget = () => targetGroups.get(viewportId) === group
      && group?.protectedLoginSurfaceEpoch === epoch
      && group?.hostId === hostContentsId && group.surfaceTargetId === targetId
      && group.targets.get(targetId) === entry && entry.generation === targetGeneration
      && registeredWebviews.get(entry.key) === registration && registration.guestId === guest.id
      && resolveContentsById(hostContentsId) === host && resolveContentsById(entry.guestId) === guest
      && guest.hostWebContents === host && isGuestForHost(guest, hostContentsId);
    return isExactTarget() ? { guest, isExactTarget, browserSessionId: viewportId, targetId, targetGeneration } : null;
  }
  function selectTarget(viewportId: string, target: any, senderId?: number) {
    const resolved = resolveTargetEntry(viewportId, target, senderId);
    if (resolved.failure) return resolved.failure;
    const previous = resolved.group.targets.get(resolved.group.activeTargetId);
    if (previous && previous !== resolved.entry) {
      const down = rawMouseDownByViewport.get(previous.key);
      const contents = resolveContentsById(previous.guestId);
      if (down && contents) contents.sendInputEvent({ type: "mouseUp", x: down.x, y: down.y, button: down.button });
      rawMouseDownByViewport.delete(previous.key);
    }
    const previousSurface = resolved.group.targets.get(resolved.group.surfaceTargetId);
    if (previousSurface && previousSurface !== resolved.entry) {
      const guest = resolveContentsById(previousSurface.guestId);
      if (guest) protectedOwnerOtp.revoke(guest);
    }
    if (resolved.group.surfaceTargetId !== resolved.entry.targetId) resolved.group.protectedLoginSurfaceEpoch++;
    resolved.group.activeTargetId = resolved.group.surfaceTargetId = resolved.entry.targetId;
    return { success: true, ...targetDescriptor(resolved.group, resolved.entry) };
  }

  function unregisterTarget(viewportId: string, target: any, senderId?: number) {
    const resolved = resolveTargetEntry(viewportId, target, senderId);
    if (resolved.failure) return resolved.failure;
    resolved.entry.features?.dispose();
    clearRegistration(resolved.entry.key);
    rawMouseDownByViewport.delete(resolved.entry.key);
    resolved.group.targets.delete(resolved.entry.targetId);
    if (resolved.group.activeTargetId === resolved.entry.targetId) resolved.group.activeTargetId = null;
    if (resolved.group.surfaceTargetId === resolved.entry.targetId) resolved.group.surfaceTargetId = null;
    return { success: true, closed: true, target_id: resolved.entry.targetId, target_generation: resolved.entry.generation };
  }

  // The viewport profile is one shared surface setting, not a per-guest property.
  const BACKGROUND_UNSUPPORTED_TARGET_COMMANDS = new Set(["set_viewport_profile"]);

  async function targetCommand(viewportId: string, command: string, params: any = {}, senderId?: number) {
    if (command === "list_targets") {
      const group = targetGroups.get(normalizeText(viewportId));
      if (senderId != null && group?.hostId !== senderId) return targetFailure("browser_scope_mismatch", "Browser host mismatch");
      return listTargets(viewportId);
    }
    const resolved = resolveTargetEntry(viewportId, params, senderId);
    if (resolved.failure) return resolved.failure;
    const { group, entry } = resolved;
    // An implicit command always means the selected tab. An explicit target_id with its
    // generation (checked by resolveTargetEntry) may name a background tab: retained
    // guests stay mounted and unthrottled, so the exact guest is controlled without
    // changing what the user is looking at.
    const explicitTarget = Boolean(normalizeText(params.target_id ?? params.targetId));
    const background = group.activeTargetId !== entry.targetId || group.surfaceTargetId !== entry.targetId;
    if (background && !explicitTarget) return targetFailure("browser_target_ambiguous", "Select the requested tab before control");
    if (params.kait_credential_origin !== undefined && (command !== 'type' || !explicitTarget || background)) {
      return targetFailure('browser_credential_target_changed', 'Credential fill requires the exact visible target');
    }
    if (background && BACKGROUND_UNSUPPORTED_TARGET_COMMANDS.has(command)) {
      return targetFailure("browser_background_target_unsupported", `${command} applies to the visible tab only; select the tab first`);
    }
    const key = entry.key;
    if (command === "automation_features") {
      const contents = resolveContentsById(entry.guestId);
      ensureGuestObservedListeners(key, contents);
      if (!contents?.debugger?.isAttached?.()) return targetFailure("browser_feature_unavailable", "Guest debugger is unavailable");
      // The baseline is the guest's real user agent and the Chrome version names the Android
      // user agent a caller can opt into (C5). Reset clears the user-agent override instead of
      // re-applying this string: a re-applied override loses navigator.userAgentData, which
      // only travels with an override that also supplies userAgentMetadata.
      const baselineUserAgent = typeof contents.getUserAgent === "function" ? String(contents.getUserAgent() ?? "") : "";
      entry.features ||= createAutomationFeatures({ targetId: entry.targetId, debugger: contents.debugger, contents, isCurrent: () => group.targets.get(entry.targetId) === entry && !contents.isDestroyed(), baseline: baselineUserAgent ? { user_agent: baselineUserAgent } : {}, chromeVersion: process.versions["chrome"] });
      const { feature, target_id: _id, targetId: _camelId, target_generation: _generation, targetGeneration: _camelGeneration, ...featureParams } = params;
      if (feature === "network" && featureParams.kind === "status") featureParams.kind = "list";
      const result = await dispatchAutomationFeature(entry.features, feature, featureParams);
      // Without the flag the backend would adopt this tab as the selected one (its state cache).
      return { ...result, target_id: entry.targetId, target_generation: entry.generation, ...(background ? { background_target: true } : {}) };
    }
    const operations: Record<string, () => Promise<any>> = {
      get_state: () => getState(key), execute: () => execute(key, params.script),
      screenshot: () => screenshot(key, params), overview: () => overview(key, params),
      navigate: () => navigate(key, params.url), go_back: () => goBack(key), go_forward: () => goForward(key), reload: () => reload(key),
      click: () => click(key, params.x, params.y, params), double_click: () => doubleClick(key, params.x, params.y, params),
      type: () => typeText(key, params.text, params.kait_credential_origin === undefined ? params : {
        ...params, isCredentialTargetCurrent: () => targetGroups.get(normalizeText(viewportId)) === group &&
          group.targets.get(entry.targetId) === entry && group.activeTargetId === entry.targetId && group.surfaceTargetId === entry.targetId,
      }), key: () => pressKey(key, params.key, params.modifiers || [], params.repeat || 1, params),
      frame_execute: () => frameExecute(key, params),
      scroll: () => scroll(key, params.deltaX || 0, params.deltaY || 0), upload: () => upload(key, params),
      dialog_accept: () => dialogAccept(key, params), dialog_dismiss: () => dialogDismiss(key, params),
      click_and_collect_download: () => clickAndCollectDownload(key, params.x, params.y, params),
      set_viewport_profile: () => setViewportProfile(key, params.viewport_profile || params),
    };
    const rawCommands = ["mousemove", "mousedown", "mouseup", "mousewheel", "keydown", "keyup", "drag_and_drop"];
    const operation = operations[command] || (rawCommands.includes(command) ? () => rawInput(key, command, params) : null);
    if (!operation) return targetFailure("browser_action_unsupported", `Unsupported target command: ${command}`);
    const result = await operation();
    if (command === "get_state") result.protected_credential_fill = true;
    if (command === "get_state") result.target_control = { contract_version: 1, model: "multi_target", supports_enumeration: true, supports_activation: true, supports_create: true, supports_close: true, supports_explicit_target: true, supports_background_control: true };
    if (group.targets.get(entry.targetId) !== entry) return { ...targetFailure("browser_target_stale", "Target changed while command was running"), side_effect_started: null, dispatch_state: "unknown" };
    return { ...result, target_id: entry.targetId, targetId: entry.targetId, target_generation: entry.generation, ...(background ? { background_target: true } : {}) };
  }

  // Browser dispositions that open a tab; downloads and unknown requests keep the default handling.
  const TAB_OPEN_DISPOSITIONS = new Set(["foreground-tab", "background-tab", "new-window", "default"]);

  /** Route a retained guest's new-window request to a new tab of the same browser session.
   * Returns false when the guest is not a retained target, so the caller keeps its fallback. */
  function openTargetFromGuest(guestContents: any, url: string, disposition = "default") {
    const guestId = guestContents?.id;
    if (!Number.isInteger(guestId) || !/^https?:\/\//i.test(String(url || "")) || !TAB_OPEN_DISPOSITIONS.has(disposition)) return false;
    for (const [viewportId, group] of targetGroups) {
      if (!Array.from(group.targets.values()).some((entry: any) => entry.guestId === guestId)) continue;
      const host = resolveContentsById(group.hostId);
      if (!host || host.isDestroyed?.() || typeof host.send !== "function") return false;
      host.send(AI_BROWSER_IPC_CHANNELS.openTarget, { viewport_id: viewportId, url, foreground: disposition !== "background-tab" });
      return true;
    }
    return false;
  }

  function registerIpcHandlers(ipcMain: any, channels = AI_BROWSER_IPC_CHANNELS) {
    ipcMain.handle(channels.registerTarget, (event: any, viewportId: string, guestId: number, slotId: string) => registerTarget(viewportId, event.sender, guestId, slotId));
    ipcMain.handle(channels.selectTarget, (event: any, viewportId: string, target: any) => selectTarget(viewportId, target, event.sender.id));
    ipcMain.handle(channels.unregisterTarget, (event: any, viewportId: string, target: any) => unregisterTarget(viewportId, target, event.sender.id));
    ipcMain.handle(channels.targetCommand, (event: any, viewportId: string, command: string, params: any) => targetCommand(viewportId, command, params, event.sender.id));
    ipcMain.handle(channels.list, async (event: any) => listViewports(event.sender?.id));

    // Every legacy channel below is keyed by viewport id and admitted by its host.
    const handleHostOwned = (channel: string | undefined, handler: (event: any, viewportId: any, ...args: any[]) => any) => {
      if (!channel) return;
      ipcMain.handle(channel, (event: any, viewportId: any, ...args: any[]) =>
        legacyViewportCallerFailure(event.sender?.id, viewportId) || handler(event, viewportId, ...args)
      );
    };
    handleHostOwned(channels.register, (event, viewportId, guestContentsId) => registerHost(viewportId, event.sender, { guestContentsId }));
    handleHostOwned(channels.unregister, (_event, viewportId, expectedGuestContentsId) => unregisterHost(viewportId, expectedGuestContentsId));
    handleHostOwned(channels.screenshot, (_event, viewportId, options = {}) => screenshot(viewportId, options));
    handleHostOwned(channels.overview, (_event, viewportId, options = {}) => overview(viewportId, options));
    handleHostOwned(channels.copyScreenshotToClipboard, (_event, viewportId) => copyScreenshotToClipboard(viewportId));
    handleHostOwned(channels.captureRegionToClipboard, (_event, viewportId, region, options = {}) => captureRegionToClipboard(viewportId, region, options));
    handleHostOwned(channels.execute, (_event, viewportId, script) => execute(viewportId, script));
    handleHostOwned(channels.rawInput, (_event, viewportId, commandType, params = {}) => rawInput(viewportId, commandType, params));
    handleHostOwned(channels.click, (_event, viewportId, x, y, options = {}) => click(viewportId, x, y, options));
    handleHostOwned(channels.doubleClick, (_event, viewportId, x, y, options = {}) => doubleClick(viewportId, x, y, options));
    handleHostOwned(channels.upload, (_event, viewportId, params = {}) => upload(viewportId, params));
    handleHostOwned(channels.type, (_event, viewportId, text) => typeText(viewportId, text));
    handleHostOwned(channels.key, (_event, viewportId, key, modifiers = [], repeat = 1) => pressKey(viewportId, key, modifiers, repeat));
    handleHostOwned(channels.scroll, (_event, viewportId, deltaX, deltaY) => scroll(viewportId, deltaX, deltaY));
    handleHostOwned(channels.navigate, (_event, viewportId, url) => navigate(viewportId, url));
    handleHostOwned(channels.goBack, (_event, viewportId) => goBack(viewportId));
    handleHostOwned(channels.goForward, (_event, viewportId) => goForward(viewportId));
    handleHostOwned(channels.reload, (_event, viewportId) => reload(viewportId));
    handleHostOwned(channels.getState, (_event, viewportId) => getState(viewportId));
    handleHostOwned(channels.setViewportProfile, (_event, viewportId, profile = {}) => setViewportProfile(viewportId, profile));
    handleHostOwned(channels.listTargets, (_event, viewportId) => listTargets(viewportId));
    handleHostOwned(channels.dialogAccept, (_event, viewportId, options = {}) => dialogAccept(viewportId, options));
    handleHostOwned(channels.dialogDismiss, (_event, viewportId, options = {}) => dialogDismiss(viewportId, options));
    handleHostOwned(channels.clickAndCollectDownload, (_event, viewportId, x, y, options = {}) => clickAndCollectDownload(viewportId, x, y, options));
  }

  function dispose() {
    for (const group of targetGroups.values()) for (const entry of group.targets.values()) entry.features?.dispose();
    protectedOwnerOtp.dispose();
    targetGroups.clear();
    contextMenuClaims.clear();
    fileChooserGuard.dispose();
    for (const viewportId of Array.from(registeredWebviews.keys())) {
      clearRegistration(viewportId);
    }
  }

  return {
    click,
    clickAndCollectDownload,
    openTargetFromGuest,
    dialogAccept,
    prepareProtectedOwnerOtp,
    pinProtectedOwnerLoginSurface,
    dialogDismiss,
    dispose,
    copyScreenshotToClipboard,
    captureRegionToClipboard,
    doubleClick,
    execute,
    getState,
    listTargets,
    listViewports,
    navigate,
    pressKey,

    overview,
    rawInput,
    registerHost,
    registerTarget,
    selectTarget,
    unregisterTarget,
    targetCommand,
    registerIpcHandlers,
    reload,
    screenshot,
    scroll,
    setViewportProfile,
    typeText,
    upload,
    unregisterHost,
  };
}

module.exports = {
  createAIBrowserControlService,
};
