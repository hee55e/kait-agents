import type { ArtifactCaptureState } from './artifactCapture.contract'

export const ARTIFACT_CAPTURE_MESSAGE_VERSION = 1
export const ARTIFACT_CAPTURE_REQUEST_MESSAGE = 'artifact-capture-request'
export const ARTIFACT_CAPTURE_RESULT_MESSAGE = 'artifact-capture-result'

const ARTIFACT_CAPTURE_DOCUMENT_READY_BUDGET_MS = 4_000
const ARTIFACT_CAPTURE_ASSET_SETTLE_BUDGET_MS = 6_000

export interface ArtifactCaptureRequestMessage {
  type: typeof ARTIFACT_CAPTURE_REQUEST_MESSAGE
  version: typeof ARTIFACT_CAPTURE_MESSAGE_VERSION
  previewId: string
  attemptId: string
}

export interface ArtifactCaptureResultMessage {
  type: typeof ARTIFACT_CAPTURE_RESULT_MESSAGE
  version: typeof ARTIFACT_CAPTURE_MESSAGE_VERSION
  previewId: string
  attemptId: string
  state: Extract<ArtifactCaptureState, 'ready' | 'error'>
  error?: string
}

function serializeInlineScriptValue(value: string): string {
  return JSON.stringify(value).replace(/</g, '\\u003c')
}

function hashCaptureAttempt(value: string): string {
  let hash = 0x811c9dc5
  for (let index = 0; index < value.length; index += 1) {
    hash ^= value.charCodeAt(index)
    hash = Math.imul(hash, 0x01000193)
  }
  return (hash >>> 0).toString(36)
}

export function createArtifactCaptureAttemptId(parts: Array<string | number | boolean>): string {
  const serialized = parts.map((part) => {
    const value = String(part)
    return `${value.length}:${value}`
  }).join('|')
  return `capture-${hashCaptureAttempt(serialized)}-${serialized.length.toString(36)}`
}

/**
 * Installs a capture-readiness bridge inside an opaque-origin sandboxed iframe.
 *
 * The child document owns observation of its fonts, images, and paint frames.
 * The parent requests a report after iframe load and validates the response by
 * the iframe WindowProxy, exact preview id, and current render attempt id.
 */
export function buildArtifactCaptureBridgeScript(previewId: string, attemptId: string): string {
  const serializedPreviewId = serializeInlineScriptValue(previewId.trim())
  const serializedAttemptId = serializeInlineScriptValue(attemptId.trim())
  const serializedRequestType = serializeInlineScriptValue(ARTIFACT_CAPTURE_REQUEST_MESSAGE)
  const serializedResultType = serializeInlineScriptValue(ARTIFACT_CAPTURE_RESULT_MESSAGE)

  const documentReadyBudgetMs = ARTIFACT_CAPTURE_DOCUMENT_READY_BUDGET_MS
  const assetSettleBudgetMs = ARTIFACT_CAPTURE_ASSET_SETTLE_BUDGET_MS

  return `<script>
(function () {
  if (typeof window === 'undefined' || typeof document === 'undefined') return;
  if (window.__KAIT_ARTIFACT_CAPTURE_BRIDGE_INSTALLED__) return;
  window.__KAIT_ARTIFACT_CAPTURE_BRIDGE_INSTALLED__ = true;

  const version = ${ARTIFACT_CAPTURE_MESSAGE_VERSION};
  const previewId = ${serializedPreviewId};
  const attemptId = ${serializedAttemptId};
  const requestType = ${serializedRequestType};
  const resultType = ${serializedResultType};
  const documentReadyBudgetMs = ${documentReadyBudgetMs};
  const assetSettleBudgetMs = ${assetSettleBudgetMs};
  let readinessPromise = null;
  let terminalPosted = false;

  function waitForDelay(delay) {
    return new Promise(function (resolve) {
      window.setTimeout(resolve, delay);
    });
  }

  async function waitForDocumentReady() {
    if (document.readyState === 'interactive' || document.readyState === 'complete') return;
    await Promise.race([
      new Promise(function (resolve) {
        document.addEventListener('DOMContentLoaded', resolve, { once: true });
      }),
      waitForDelay(documentReadyBudgetMs)
    ]);
    if (!document.body) {
      throw new Error('Preview document body did not become ready.');
    }
  }

  function waitForImage(image) {
    const waitForTerminalLoad = image.complete
      ? Promise.resolve()
      : new Promise(function (resolve) {
          image.addEventListener('load', resolve, { once: true });
          image.addEventListener('error', resolve, { once: true });
        });

    return waitForTerminalLoad.then(function () {
      if (image.naturalWidth > 0 && typeof image.decode === 'function') {
        return image.decode().catch(function () { return undefined; });
      }
      return undefined;
    });
  }

  function getImageSignature() {
    return Array.from(document.images || []).map(function (image) {
      return image.currentSrc || image.src || '';
    }).join('|');
  }

  async function waitForCurrentImages() {
    const before = getImageSignature();
    await Promise.all(Array.from(document.images || []).map(waitForImage));
    const after = getImageSignature();
    if (after !== before) {
      await Promise.all(Array.from(document.images || []).map(waitForImage));
    }
  }

  async function observeReadiness() {
    await waitForDocumentReady();
    const assetSettled = Promise.all([
      document.fonts && document.fonts.ready ? document.fonts.ready : Promise.resolve(),
      waitForCurrentImages()
    ]);
    await Promise.race([assetSettled, waitForDelay(assetSettleBudgetMs)]);
  }

  function postResult(state, error) {
    if (terminalPosted) return;
    terminalPosted = true;
    window.parent.postMessage({
      type: resultType,
      version: version,
      previewId: previewId,
      attemptId: attemptId,
      state: state,
      error: typeof error === 'string' && error ? error : undefined
    }, '*');
  }

  function reportReadiness() {
    if (!readinessPromise) {
      readinessPromise = observeReadiness();
    }
    readinessPromise
      .then(function () { postResult('ready'); })
      .catch(function (error) {
        postResult('error', error instanceof Error ? error.message : 'Failed to observe iframe readiness.');
      });
  }

  window.addEventListener('message', function (event) {
    if (event.source !== window.parent) return;
    const data = event.data;
    if (!data || data.type !== requestType || data.version !== version) return;
    if (data.previewId !== previewId || data.attemptId !== attemptId) return;
    reportReadiness();
  });
})();
</script>`
}
