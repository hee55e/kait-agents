type BrowserPageCompatibilityProbe = {
  apply?: boolean;
  compatibility_id?: string;
  reason?: string;
  hostname?: string;
  container_type?: string;
  main_client_height?: number;
  main_scroll_height?: number;
  root_client_height?: number;
  root_scroll_height?: number;
};

const CHATGPT_SCROLL_COMPATIBILITY_ID = "chatgpt_container_query_scroll_chromium126";
const CHATGPT_SCROLL_COMPATIBILITY_CSS = [
  "/* KAIT compatibility: ChatGPT container-query overflow propagation on Chromium 126. */",
  "main#main { container-type: normal !important; }",
].join("\n");

const CHATGPT_SCROLL_COMPATIBILITY_MAX_PROBE_ATTEMPTS = 4;
const CHATGPT_SCROLL_COMPATIBILITY_RETRY_DELAY_MS = 200;

function delay(ms: number) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}


function isEligibleChatGPTHostUrl(value: any) {
  try {
    const hostname = new URL(String(value || "")).hostname.toLowerCase();
    return {
      eligible: hostname === "chatgpt.com" || hostname.endsWith(".chatgpt.com"),
      hostname,
    };
  } catch {
    return { eligible: false, hostname: "" };
  }
}

function isCompatibilityOperationCurrent(options: any) {
  if (typeof options?.isCurrent !== "function") return true;
  try {
    return options.isCurrent() !== false;
  } catch {
    return false;
  }
}

function invalidatedCompatibilityResult() {
  return { applied: false, reason: "page_lifecycle_invalidated" };
}

const CHATGPT_SCROLL_COMPATIBILITY_PROBE = String.raw`(() => {
  try {
    const hostname = String(globalThis.location?.hostname || "").toLowerCase();
    const isChatGPT = hostname === "chatgpt.com" || hostname.endsWith(".chatgpt.com");
    if (!isChatGPT) {
      return { apply: false, compatibility_id: "${CHATGPT_SCROLL_COMPATIBILITY_ID}", reason: "host_not_eligible", hostname };
    }

    const main = globalThis.document?.querySelector?.("main#main");
    if (!main) {
      return { apply: false, compatibility_id: "${CHATGPT_SCROLL_COMPATIBILITY_ID}", reason: "main_not_found", hostname };
    }

    const mainStyle = globalThis.getComputedStyle(main);
    const containerType = String(mainStyle?.containerType || "").toLowerCase();
    if (containerType !== "inline-size") {
      return {
        apply: false,
        compatibility_id: "${CHATGPT_SCROLL_COMPATIBILITY_ID}",
        reason: "container_type_not_affected",
        hostname,
        container_type: containerType,
      };
    }

    let scrollRoot = main.parentElement;
    while (scrollRoot) {
      const overflowY = String(globalThis.getComputedStyle(scrollRoot)?.overflowY || "").toLowerCase();
      if (overflowY === "auto" || overflowY === "scroll" || overflowY === "overlay") break;
      scrollRoot = scrollRoot.parentElement;
    }
    if (!scrollRoot) {
      return {
        apply: false,
        compatibility_id: "${CHATGPT_SCROLL_COMPATIBILITY_ID}",
        reason: "scroll_root_not_found",
        hostname,
        container_type: containerType,
      };
    }

    const mainClientHeight = Math.max(0, Math.round(Number(main.clientHeight) || 0));
    const mainScrollHeight = Math.max(0, Math.round(Number(main.scrollHeight) || 0));
    const rootClientHeight = Math.max(0, Math.round(Number(scrollRoot.clientHeight) || 0));
    const rootScrollHeight = Math.max(0, Math.round(Number(scrollRoot.scrollHeight) || 0));
    const rootIsCollapsed = rootClientHeight > 0 && rootScrollHeight <= rootClientHeight + 2;
    const mainHasOverflowingContent = mainScrollHeight > mainClientHeight + 32;
    const contentIsMissingFromRoot = mainScrollHeight > rootScrollHeight + 32;
    const apply = rootIsCollapsed && mainHasOverflowingContent && contentIsMissingFromRoot;

    return {
      apply,
      compatibility_id: "${CHATGPT_SCROLL_COMPATIBILITY_ID}",
      reason: apply ? "affected_layout_detected" : "layout_not_affected",
      hostname,
      container_type: containerType,
      main_client_height: mainClientHeight,
      main_scroll_height: mainScrollHeight,
      root_client_height: rootClientHeight,
      root_scroll_height: rootScrollHeight,
    };
  } catch (error) {
    return {
      apply: false,
      compatibility_id: "${CHATGPT_SCROLL_COMPATIBILITY_ID}",
      reason: "probe_failed",
      error: error instanceof Error ? error.message : String(error),
    };
  }
})()`;

async function applyVisibleBrowserPageCompatibility(contents: any, options: any = {}) {
  if (!contents || typeof contents.executeJavaScript !== "function") {
    return { applied: false, reason: "page_probe_unavailable" };
  }

  if (typeof contents.getURL !== "function") {
    return { applied: false, reason: "page_url_unavailable" };
  }
  if (!isCompatibilityOperationCurrent(options)) {
    return invalidatedCompatibilityResult();
  }
  const initialHost = isEligibleChatGPTHostUrl(contents.getURL());
  if (!initialHost.eligible) {
    return { applied: false, reason: "host_not_eligible", hostname: initialHost.hostname };
  }

  const requestedMaxAttempts = Number(options.maxAttempts);
  const maxAttempts = Number.isFinite(requestedMaxAttempts)
    ? Math.max(1, Math.floor(requestedMaxAttempts))
    : CHATGPT_SCROLL_COMPATIBILITY_MAX_PROBE_ATTEMPTS;
  const requestedRetryDelayMs = Number(options.retryDelayMs);
  const retryDelayMs = Number.isFinite(requestedRetryDelayMs)
    ? Math.max(0, requestedRetryDelayMs)
    : CHATGPT_SCROLL_COMPATIBILITY_RETRY_DELAY_MS;
  let normalizedProbe: BrowserPageCompatibilityProbe = {};
  let probeAttempts = 0;
  for (let attempt = 1; attempt <= maxAttempts; attempt += 1) {
    if (!isCompatibilityOperationCurrent(options)) {
      return invalidatedCompatibilityResult();
    }
    const probe = await contents.executeJavaScript(CHATGPT_SCROLL_COMPATIBILITY_PROBE);
    probeAttempts = attempt;
    if (!isCompatibilityOperationCurrent(options)) {
      return invalidatedCompatibilityResult();
    }
    normalizedProbe = probe && typeof probe === "object" ? probe : {};
    if (normalizedProbe.apply) break;
    if (normalizedProbe.reason !== "main_not_found" || attempt >= maxAttempts) {
      return { applied: false, ...normalizedProbe, probe_attempts: attempt };
    }
    await delay(retryDelayMs);
  }
  if (!normalizedProbe.apply) {
    return { applied: false, ...normalizedProbe, probe_attempts: maxAttempts };
  }
  if (typeof contents.insertCSS !== "function") {
    return { applied: false, ...normalizedProbe, reason: "css_injection_unavailable" };
  }

  // Re-admit the current document immediately before mutation. The first
  // successful probe may have resolved before a navigation/replacement event.
  if (!isCompatibilityOperationCurrent(options)) {
    return invalidatedCompatibilityResult();
  }
  const finalProbeValue = await contents.executeJavaScript(CHATGPT_SCROLL_COMPATIBILITY_PROBE);
  if (!isCompatibilityOperationCurrent(options)) {
    return invalidatedCompatibilityResult();
  }
  const finalProbe: BrowserPageCompatibilityProbe = finalProbeValue && typeof finalProbeValue === "object"
    ? finalProbeValue
    : {};
  if (!finalProbe.apply) {
    return { applied: false, ...finalProbe, probe_attempts: probeAttempts, final_probe: true };
  }
  const finalHost = isEligibleChatGPTHostUrl(contents.getURL());
  if (!finalHost.eligible) {
    return { applied: false, reason: "host_not_eligible", hostname: finalHost.hostname, final_probe: true };
  }
  if (!isCompatibilityOperationCurrent(options)) {
    return invalidatedCompatibilityResult();
  }

  // Validation and insertCSS invocation are intentionally adjacent: no event
  // callback can advance the captured document epoch between them.
  const cssPromise = contents.insertCSS(CHATGPT_SCROLL_COMPATIBILITY_CSS, { cssOrigin: "user" });
  const cssKey = await cssPromise;
  if (!isCompatibilityOperationCurrent(options)) {
    return invalidatedCompatibilityResult();
  }
  return {
    applied: true,
    ...finalProbe,
    probe_attempts: probeAttempts,
    css_key: String(cssKey || ""),
  };
}

module.exports = {
  CHATGPT_SCROLL_COMPATIBILITY_CSS,
  CHATGPT_SCROLL_COMPATIBILITY_ID,
  CHATGPT_SCROLL_COMPATIBILITY_PROBE,
  applyVisibleBrowserPageCompatibility,
};
