import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import { useTranslation } from '../../../../locales'
import { resolveMediaUrlForRender } from '../../../../utils/mediaUrl'
import {
  MAX_UI_PAYLOAD_BYTES,
  UI_SURFACE_ASSET_ATTRIBUTE,
  UI_SURFACE_ASSET_DELIVER_TYPE,
  UI_SURFACE_ASSET_FAILED_TYPE,
  UI_SURFACE_ASSET_MAX_BYTES,
  UI_SURFACE_ASSET_MAX_COUNT,
  UI_SURFACE_ASSET_PREFIXES,
  UI_SURFACE_ASSET_REQUEST_TYPE,
  UI_SURFACE_ASSET_SCHEMES,
  UI_SURFACE_CSP,
  UI_SURFACE_FRAME,
  UI_SURFACE_GLOBAL_NAME,
  UI_SURFACE_MAX_SENDS,
  UI_SURFACE_RESIZE_TYPE,
  UI_SURFACE_SANDBOX,
  UI_SURFACE_SEND_METHOD,
  UI_SURFACE_SEND_TEXT_MAX_LENGTH,
  UI_SURFACE_SEND_TYPE,
  UI_SURFACE_SPENT_TYPE,
  UI_SURFACE_STATE,
  UI_SURFACE_STATE_RESTORE_TYPE,
  UI_SURFACE_STATE_TYPE,
  UI_SURFACE_THEME,
  UI_SURFACE_WIRE_VERSION,
} from '../uiSurfaceContract'
import type { SurfaceComponentProps } from './surfaceContract'
import SurfaceSourceFallback from './SurfaceSourceFallback'

/**
 * `kait-ui` surface: a small HTML card the model writes, rendered live in the conversation.
 *
 * This is the dynamic counterpart to `kait-choice`. Choice is a fixed card shape with declared
 * options; this one lets the model compose the control itself — a picker, a slider, a tiny preview —
 * while keeping the same meaning for a press: **the pressed value becomes a message the Owner sent**.
 * Nothing here issues a request, calls a tool, or navigates. The card's only power is `ctx.submit`,
 * the same channel a choice card uses.
 *
 * Three boundaries hold that promise:
 *
 *  1. The fragment is model-authored, so it runs in an opaque-origin sandbox with no host DOM,
 *     storage or network. The contract owns the sandbox list and rejects `allow-same-origin`.
 *  2. The parent accepts a message only from *this* frame's `contentWindow`, checked against the
 *     live ref. A `postMessage` from anywhere else — another frame, an opener, a stray listener —
 *     is dropped before its payload is read.
 *  3. A card sends a bounded number of times. After the declared last send the frame is told it is
 *     spent and further sends are ignored, because an unbounded stream of presses from an old turn
 *     would type stale answers into a conversation that moved on. The bound is read from the
 *     contract, so the prompt and this renderer quote the same number.
 *
 * `kait.send(text)` is injected rather than left to the model to implement: the prompt promises that
 * name, and a card that had to hand-roll `postMessage` glue would fail silently whenever it got the
 * message shape slightly wrong.
 */

/** The bridge shim, injected before the fragment so model code can call it on first paint. */
const BRIDGE_SCRIPT = `<script>
(function () {
  var SEND = ${JSON.stringify(UI_SURFACE_SEND_TYPE)};
  var RESIZE = ${JSON.stringify(UI_SURFACE_RESIZE_TYPE)};
  var SPENT = ${JSON.stringify(UI_SURFACE_SPENT_TYPE)};
  var MAX = ${JSON.stringify(UI_SURFACE_SEND_TEXT_MAX_LENGTH)};
  var spent = false;
  function post(message) {
    try { window.parent.postMessage(message, '*'); } catch (error) { /* host gone */ }
  }
  // Measured: scrollHeight is floored at the viewport, so a short card inside a tall frame
  // reported the FRAME height and the frame could only ever grow. A 227px card in a 320px frame
  // reported 320 forever, leaving 93px of dead space before the next message. The body box is the
  // content height and does shrink, so it is the measurement this bridge reports.
  function contentHeight() {
    var body = document.body;
    if (!body) return 0;
    var rect = body.getBoundingClientRect();
    var style = window.getComputedStyle(body);
    var marginTop = parseFloat(style.marginTop) || 0;
    var marginBottom = parseFloat(style.marginBottom) || 0;
    return Math.ceil(rect.height + marginTop + marginBottom);
  }
  function reportHeight() {
    var height = contentHeight();
    if (height > 0) post({ type: RESIZE, height: height });
  }
  var ASSET_REQUEST = ${JSON.stringify(UI_SURFACE_ASSET_REQUEST_TYPE)};
  var ASSET_DELIVER = ${JSON.stringify(UI_SURFACE_ASSET_DELIVER_TYPE)};
  var ASSET_FAILED = ${JSON.stringify(UI_SURFACE_ASSET_FAILED_TYPE)};
  var ASSET_ATTR = ${JSON.stringify(UI_SURFACE_ASSET_ATTRIBUTE)};
  var STATE = ${JSON.stringify(UI_SURFACE_STATE_TYPE)};
  var STATE_RESTORE = ${JSON.stringify(UI_SURFACE_STATE_RESTORE_TYPE)};
  var STATE_MAX_ENTRIES = ${JSON.stringify(UI_SURFACE_STATE.maxEntries)};
  var STATE_MAX_VALUE = ${JSON.stringify(UI_SURFACE_STATE.maxValueLength)};
  var pendingAssets = {};
  var assetSeq = 0;
  function requestAsset(src) {
    return new Promise(function (resolve, reject) {
      if (typeof src !== 'string' || !src) { reject(new Error('bad src')); return; }
      var id = 'a' + (++assetSeq);
      pendingAssets[id] = { resolve: resolve, reject: reject };
      post({ type: ASSET_REQUEST, id: id, src: src });
    });
  }
  function applyAsset(node, url) {
    var tag = node.tagName;
    if (tag === 'IMG' || tag === 'VIDEO' || tag === 'AUDIO' || tag === 'SOURCE') {
      node.setAttribute('src', url);
    } else {
      node.style.backgroundImage = 'url("' + url + '")';
    }
  }
  function resolveAssets(scope) {
    var root = scope || document;
    if (!root.querySelectorAll) return;
    var nodes = root.querySelectorAll('[' + ASSET_ATTR + ']');
    for (var i = 0; i < nodes.length; i++) {
      (function (node) {
        if (node.getAttribute('data-kait-asset-state')) return;
        var src = node.getAttribute(ASSET_ATTR);
        if (!src) return;
        node.setAttribute('data-kait-asset-state', 'loading');
        requestAsset(src).then(function (url) {
          node.setAttribute('data-kait-asset-state', 'ready');
          applyAsset(node, url);
          reportHeight();
        }, function () {
          node.setAttribute('data-kait-asset-state', 'failed');
        });
      })(nodes[i]);
    }
  }
  // The host rebuilds this document whenever the reply grows, which reloads the frame and resets
  // every control to its markup default. The Owner's own input must outlive that rebuild: the
  // bridge reports control values to the host on every edit and re-applies what the host hands
  // back, so a slider they moved stays where they left it while the rest of the card streams in.
  function controlKey(node, index) {
    var id = node.getAttribute && node.getAttribute('id');
    if (id) return '#' + id;
    var name = node.getAttribute && node.getAttribute('name');
    var tag = (node.tagName || '').toLowerCase();
    if (name) return 'n:' + tag + ':' + name + ':' + index;
    return 'i:' + tag + ':' + index;
  }
  function isStateControl(node) {
    var tag = (node.tagName || '').toLowerCase();
    if (tag !== 'input' && tag !== 'select' && tag !== 'textarea') return false;
    var type = ((node.getAttribute && node.getAttribute('type')) || '').toLowerCase();
    // A password or file input is not carried into host memory: the card owns that value and the
    // host has no reason to keep a copy of it across rebuilds.
    if (type === 'password' || type === 'file') return false;
    return true;
  }
  function collectState() {
    var nodes = document.querySelectorAll('input, select, textarea');
    var state = {};
    var count = 0;
    for (var i = 0; i < nodes.length && count < STATE_MAX_ENTRIES; i++) {
      var node = nodes[i];
      if (!isStateControl(node)) continue;
      var type = ((node.getAttribute('type')) || '').toLowerCase();
      var key = controlKey(node, i);
      if (type === 'checkbox' || type === 'radio') {
        state[key] = { checked: !!node.checked };
      } else {
        var value = typeof node.value === 'string' ? node.value : '';
        if (value.length > STATE_MAX_VALUE) value = value.slice(0, STATE_MAX_VALUE);
        state[key] = { value: value };
      }
      count += 1;
    }
    return state;
  }
  function reportState() {
    try { post({ type: STATE, state: collectState() }); } catch (error) { /* host gone */ }
  }
  function applyState(state) {
    if (!state || typeof state !== 'object') return;
    var nodes = document.querySelectorAll('input, select, textarea');
    var applied = 0;
    for (var i = 0; i < nodes.length && applied < STATE_MAX_ENTRIES; i++) {
      var node = nodes[i];
      if (!isStateControl(node)) continue;
      var key = controlKey(node, i);
      var entry = state[key];
      if (!entry || typeof entry !== 'object') continue;
      var type = ((node.getAttribute('type')) || '').toLowerCase();
      if (type === 'checkbox' || type === 'radio') {
        if (typeof entry.checked === 'boolean' && node.checked !== entry.checked) node.checked = entry.checked;
      } else if (typeof entry.value === 'string' && node.value !== entry.value) {
        node.value = entry.value;
      }
      applied += 1;
    }
    if (applied > 0) reportHeight();
  }
  function startStateTracking() {
    document.addEventListener('input', reportState, true);
    document.addEventListener('change', reportState, true);
  }
  var api = {
    send: function (text) {
      if (spent) return false;
      if (typeof text !== 'string') return false;
      var trimmed = text.trim();
      if (!trimmed || trimmed.length > MAX) return false;
      post({ type: SEND, text: trimmed });
      return true;
    },
    resize: reportHeight,
    asset: requestAsset,
    resolveAssets: resolveAssets
  };
  window.${UI_SURFACE_GLOBAL_NAME} = api;
  window.addEventListener('message', function (event) {
    var data = event && event.data;
    if (!data) return;
    if (data.type === STATE_RESTORE) {
      applyState(data.state);
      return;
    }
    if (data.type === SPENT) {
      spent = true;
      try { document.documentElement.setAttribute('data-kait-spent', 'true'); } catch (error) {}
      return;
    }
    if (data.type === ASSET_DELIVER) {
      var deliver = pendingAssets[data.id];
      if (!deliver) return;
      delete pendingAssets[data.id];
      try {
        deliver.resolve(URL.createObjectURL(new Blob([data.bytes], { type: data.mime || 'application/octet-stream' })));
      } catch (error) { deliver.reject(error); }
      return;
    }
    if (data.type === ASSET_FAILED) {
      var failed = pendingAssets[data.id];
      if (!failed) return;
      delete pendingAssets[data.id];
      failed.reject(new Error(data.reason || 'asset failed'));
    }
  });
  // The body element does not exist yet: this shim runs in the head so kait.send is available
  // before the fragment paints. The observer therefore attaches on DOMContentLoaded, and it watches
  // body rather than documentElement because the document box is the viewport, which never shrinks.
  function startHeightObserver() {
    if (typeof ResizeObserver !== 'function' || !document.body) return;
    try { new ResizeObserver(reportHeight).observe(document.body); } catch (error) {}
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', function () { reportHeight(); startHeightObserver(); startStateTracking(); });
  } else {
    reportHeight();
    startHeightObserver();
    startStateTracking();
  }
  window.addEventListener('load', function () { reportHeight(); resolveAssets(); });
})();
</script>`

/**
 * Base styling so a fragment without CSS still reads as part of the conversation.
 *
 * The frame is opaque-origin, so it inherits nothing from the host page: not the font, not the
 * colours, not the theme. A single hardcoded palette therefore breaks in the other theme — measured
 * at 1.24 contrast for near-white text on a light host, which is unreadable. The tokens below are
 * declared for both themes and resolve from `[data-theme]`, so a card written against them follows
 * whatever the conversation is using.
 */
const BASE_STYLE = `<style>
:root { color-scheme: light dark; }
html[data-theme="dark"] {
  color-scheme: dark;
  --kait-fg: #e5e7eb;
  --kait-muted: #9ca3af;
  --kait-surface: #1f2937;
  --kait-border: #374151;
  --kait-accent: #818cf8;
}
html[data-theme="light"] {
  color-scheme: light;
  --kait-fg: #111827;
  --kait-muted: #6b7280;
  --kait-surface: #ffffff;
  --kait-border: #e5e7eb;
  --kait-accent: #4f46e5;
}
html, body { margin: 0; padding: 0; background: transparent; }
body {
  font: 14px/1.5 ui-sans-serif, system-ui, -apple-system, "Segoe UI", sans-serif;
  color: var(--kait-fg);
  padding: 12px;
  overflow: hidden;
  word-break: break-word;
}
input, select, textarea, button { font: inherit; color: inherit; }
/* Measured: a real /files image rendered at its natural size and overflowed the card, so the
   asset bridge delivered a picture the Owner could not see whole. Media is bounded to the card
   width by default; a fragment that wants another size can still set its own. */
img, video, canvas, svg { max-width: 100%; height: auto; }
img, video { display: block; }
</style>`

interface ParsedUiPayload {
  readonly html: string
  readonly version: number
}

/**
 * Read the fenced body.
 *
 * The optional `version: N` first line is a declaration, not markup, so it is removed before the
 * fragment is rendered. An unrecognized version is refused rather than rendered optimistically:
 * a future wire change that this build cannot honour should show its source, not a broken card.
 */
function parseUiPayload(code: string): ParsedUiPayload | null {
  if (!code) return null
  if (code.length > MAX_UI_PAYLOAD_BYTES) return null
  if (new TextEncoder().encode(code).byteLength > MAX_UI_PAYLOAD_BYTES) return null

  let body = code
  let version = UI_SURFACE_WIRE_VERSION
  const firstLineBreak = body.indexOf('\n')
  const firstLine = (firstLineBreak === -1 ? body : body.slice(0, firstLineBreak)).trim()
  const declared = /^version\s*:\s*(\d+)$/i.exec(firstLine)
  if (declared) {
    version = Number(declared[1])
    if (version !== UI_SURFACE_WIRE_VERSION) return null
    body = firstLineBreak === -1 ? '' : body.slice(firstLineBreak + 1)
  }

  const html = body.trim()
  if (!html) return null
  return { html, version }
}

/**
 * Read the theme the conversation is currently using.
 *
 * The frame cannot inherit it: an opaque-origin frame has no access to the host document, so the
 * theme has to be handed over as an attribute. Reading the same `data-theme` the app already sets
 * keeps one source of truth instead of a second theme state that could disagree with the UI.
 */
function readHostTheme(): string {
  if (typeof document === 'undefined') return UI_SURFACE_THEME.default
  const value = document.documentElement.getAttribute(UI_SURFACE_THEME.attribute)
  return value && UI_SURFACE_THEME.values.includes(value) ? value : UI_SURFACE_THEME.default
}

/** Track the host theme so a card repaints when the conversation switches theme. */
function useHostTheme(): string {
  const [theme, setTheme] = useState<string>(readHostTheme)

  useEffect(() => {
    if (typeof document === 'undefined') return undefined
    const root = document.documentElement
    const sync = () => setTheme(readHostTheme())
    sync()
    const observer = new MutationObserver(sync)
    observer.observe(root, { attributes: true, attributeFilter: [UI_SURFACE_THEME.attribute] })
    return () => observer.disconnect()
  }, [])

  return theme
}

/**
 * Compose the sandboxed document. The shim goes first so `kait.send` exists before the fragment runs.
 *
 * The CSP meta is the first element in `<head>` because a policy declared after content has already
 * begun is not applied to what came before it. The sandbox alone does not deny network access — a
 * sandboxed `srcdoc` frame still reached a local server via `fetch`, `no-cors` fetch and an image
 * beacon during measurement — so this policy is what actually keeps card content inside the
 * conversation instead of letting a model-authored fragment post it somewhere.
 */
function buildDocument(html: string, theme: string): string {
  return (
    `<!doctype html><html ${UI_SURFACE_THEME.attribute}="${theme}"><head><meta charset="utf-8">`
    + `<meta http-equiv="Content-Security-Policy" content="${UI_SURFACE_CSP}">`
    + '<meta name="viewport" content="width=device-width, initial-scale=1">'
    + BASE_STYLE
    + BRIDGE_SCRIPT
    + '</head><body>'
    + html
    + '</body></html>'
  )
}

function clampHeight(value: unknown): number | null {
  if (typeof value !== 'number' || !Number.isFinite(value)) return null
  return Math.min(UI_SURFACE_FRAME.maxHeightPx, Math.max(UI_SURFACE_FRAME.minHeightPx, Math.round(value)))
}

/**
 * Resolve a model-declared asset reference to a URL this host may read.
 *
 * The frame is untrusted, so the `src` it asks for is untrusted input. Without this allow-list the
 * parent would fetch whatever URL the fragment named and hand the bytes back — an SSRF channel
 * opened by content the model wrote, using the host's network position and cookies. Only the
 * declared prefixes and schemes pass; everything else is refused before a request is made.
 */
function resolveDeclaredAssetUrl(src: unknown): string | null {
  if (typeof src !== 'string') return null
  const trimmed = src.trim()
  if (!trimmed) return null
  const allowedScheme = UI_SURFACE_ASSET_SCHEMES.some(
    (scheme) => trimmed.toLowerCase().startsWith(scheme.toLowerCase()),
  )
  const allowedPrefix = UI_SURFACE_ASSET_PREFIXES.some((prefix) => trimmed.startsWith(prefix))
  if (!allowedScheme && !allowedPrefix) return null
  return resolveMediaUrlForRender(trimmed)
}

/**
 * Guess a media type from the path when the response did not declare one.
 *
 * A blob URL carries the type it was created with, and an image served without a content type
 * would otherwise be handed over as `application/octet-stream`. Static file serving normally
 * declares the type, so this is the fallback rather than the rule.
 */
function guessAssetMime(url: string): string {
  const path = url.split('?')[0].split('#')[0].toLowerCase()
  const ext = path.slice(path.lastIndexOf('.') + 1)
  const known: Record<string, string> = {
    png: 'image/png',
    jpg: 'image/jpeg',
    jpeg: 'image/jpeg',
    gif: 'image/gif',
    webp: 'image/webp',
    avif: 'image/avif',
    svg: 'image/svg+xml',
    mp4: 'video/mp4',
    webm: 'video/webm',
    mp3: 'audio/mpeg',
    wav: 'audio/wav',
    ogg: 'audio/ogg',
  }
  return known[ext] || 'application/octet-stream'
}

/**
 * Read one declared asset and hand the bytes to the frame.
 *
 * The bytes travel as an `ArrayBuffer` and the frame mints its own blob URL. Measured: a
 * parent-created `blob:` URL is bound to the parent origin, so an opaque-origin sandboxed frame
 * could not load it (`naturalWidth` stayed 0), while bytes delivered over `postMessage` and turned
 * into a blob inside the frame loaded correctly. The frame therefore never gains network access —
 * `connect-src 'none'` stays — and this host stays the only party that fetches.
 *
 * The body is read with `response.arrayBuffer()` rather than through a `Blob`: the bytes are what
 * gets posted, so materializing a Blob first was a step that added no capability and depended on
 * `Blob.arrayBuffer()`, which the test environment does not provide.
 */
async function deliverAsset(frameWindow: Window, id: string, url: string): Promise<void> {
  const fail = (reason: string) => {
    try {
      frameWindow.postMessage({ type: UI_SURFACE_ASSET_FAILED_TYPE, id, reason }, '*')
    } catch {
      // The frame may already be gone; nothing is left to tell.
    }
  }
  try {
    const response = await fetch(url)
    if (!response.ok) {
      fail(`status ${response.status}`)
      return
    }
    const bytes = await response.arrayBuffer()
    if (bytes.byteLength > UI_SURFACE_ASSET_MAX_BYTES) {
      fail('asset exceeds the declared byte bound')
      return
    }
    const declared = response.headers?.get?.('content-type') || ''
    frameWindow.postMessage(
      {
        type: UI_SURFACE_ASSET_DELIVER_TYPE,
        id,
        bytes,
        mime: declared || guessAssetMime(url),
      },
      '*',
    )
  } catch (error) {
    fail(error instanceof Error ? error.message : 'asset read failed')
  }
}

type UiSurfaceControlState = Record<string, { value?: string; checked?: boolean }>

/**
 * Bound the control state a model-authored frame reports back to the host.
 *
 * The frame is untrusted, so what it sends is untrusted input: a card could post a megabyte of
 * keys. Only plain entries with a string value or a boolean checked flag survive, each bounded by
 * the contract, and the entry count is capped. Anything else is dropped rather than stored.
 */
function sanitizeReportedState(value: unknown): UiSurfaceControlState | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  const entries = Object.entries(value as Record<string, unknown>)
  if (entries.length > UI_SURFACE_STATE.maxEntries) return null
  // An empty report is a card with no controls left; a report with entries but nothing usable is a
  // malformed frame, and letting it through would wipe the Owner's stored values with an empty map.
  if (entries.length === 0) return {}
  const out: UiSurfaceControlState = {}
  for (const [key, entry] of entries) {
    if (!key || key.length > 200) continue
    if (!entry || typeof entry !== 'object' || Array.isArray(entry)) continue
    const record = entry as { value?: unknown; checked?: unknown }
    const next: { value?: string; checked?: boolean } = {}
    if (typeof record.value === 'string') {
      next.value = record.value.length > UI_SURFACE_STATE.maxValueLength
        ? record.value.slice(0, UI_SURFACE_STATE.maxValueLength)
        : record.value
    }
    if (typeof record.checked === 'boolean') next.checked = record.checked
    if (next.value === undefined && next.checked === undefined) continue
    out[key] = next
  }
  return Object.keys(out).length > 0 ? out : null
}

function UiSurface({ code, ctx }: SurfaceComponentProps) {
  const payload = useMemo(() => parseUiPayload(code), [code])
  const hasPayload = payload !== null
  const { locale } = useTranslation()
  const frameRef = useRef<HTMLIFrameElement | null>(null)
  const assetRequestCountRef = useRef(0)
  const [height, setHeight] = useState<number>(UI_SURFACE_FRAME.defaultHeightPx)
  const [sendCount, setSendCount] = useState(0)
  // The bound is enforced against a ref, not the rendered state: a stale state read would let a
  // fast second press through before React re-rendered the first one.
  const sendCountRef = useRef(0)
  // The Owner's own control values, as last reported by the frame. They belong to the card, not to
  // the frame document: a streaming reply rebuilds that document on every token, and without this
  // the slider the Owner just moved would snap back to its markup default on the next token.
  const controlStateRef = useRef<UiSurfaceControlState>({})
  const hasControlStateRef = useRef(false)
  const submit = ctx.submit
  const theme = useHostTheme()

  const document = useMemo(() => (payload ? buildDocument(payload.html, theme) : ''), [payload, theme])

  useEffect(() => {
    // A rebuilt document is a fresh document: it re-requests its assets, so the per-document
    // request budget starts over. The send budget and the Owner's control state belong to the card
    // and must survive the rebuild — resetting them here is what let a streaming card hand back a
    // fresh send budget and lose the Owner's selection on every token.
    assetRequestCountRef.current = 0
  }, [document])

  // Re-apply the Owner's control values to a freshly loaded frame document. The bridge shim is
  // registered in the frame's head, so its message listener is live before `load` fires.
  const restoreFrameState = useCallback(() => {
    if (!hasControlStateRef.current) return
    const frameWindow = frameRef.current?.contentWindow
    if (!frameWindow) return
    try {
      frameWindow.postMessage(
        { type: UI_SURFACE_STATE_RESTORE_TYPE, state: controlStateRef.current },
        '*',
      )
    } catch {
      // Frame gone; nothing to restore to.
    }
  }, [])

  useEffect(() => {
    if (!hasPayload) return undefined

    const handleMessage = (event: MessageEvent) => {
      // Only this frame may speak for this card. Without the identity check any frame on the page,
      // or anything holding a reference to this window, could type into the Owner's composer.
      const frameWindow = frameRef.current?.contentWindow
      if (!frameWindow || event.source !== frameWindow) return

      const data = event.data
      if (!data || typeof data !== 'object') return
      const message = data as {
        type?: unknown
        text?: unknown
        height?: unknown
        id?: unknown
        src?: unknown
        state?: unknown
      }

      if (message.type === UI_SURFACE_STATE_TYPE) {
        const next = sanitizeReportedState(message.state)
        if (!next) return
        controlStateRef.current = next
        hasControlStateRef.current = true
        return
      }

      if (message.type === UI_SURFACE_RESIZE_TYPE) {
        const next = clampHeight(message.height)
        if (next !== null) setHeight(next)
        return
      }

      if (message.type === UI_SURFACE_ASSET_REQUEST_TYPE) {
        const id = typeof message.id === 'string' ? message.id : null
        if (!id) return
        // A card that asks for more than the declared count is not a card this host serves.
        assetRequestCountRef.current += 1
        if (assetRequestCountRef.current > UI_SURFACE_ASSET_MAX_COUNT) {
          try {
            frameWindow.postMessage(
              { type: UI_SURFACE_ASSET_FAILED_TYPE, id, reason: 'asset request count exceeded' },
              '*',
            )
          } catch {
            // Frame gone; nothing to report to.
          }
          return
        }
        const url = resolveDeclaredAssetUrl(message.src)
        if (!url) {
          try {
            frameWindow.postMessage(
              { type: UI_SURFACE_ASSET_FAILED_TYPE, id, reason: 'asset source not allowed' },
              '*',
            )
          } catch {
            // Frame gone; nothing to report to.
          }
          return
        }
        void deliverAsset(frameWindow, id, url)
        return
      }

      if (message.type !== UI_SURFACE_SEND_TYPE) return
      if (!submit) return
      const text = message.text
      if (typeof text !== 'string') return
      const trimmed = text.trim()
      if (!trimmed || trimmed.length > UI_SURFACE_SEND_TEXT_MAX_LENGTH) return

      if (sendCountRef.current >= UI_SURFACE_MAX_SENDS) return
      sendCountRef.current += 1
      const used = sendCountRef.current
      setSendCount(used)
      void submit(trimmed)
      // Only the last permitted send spends the card: an earlier press must leave the frame's
      // controls usable, which is the whole point of allowing more than one.
      if (used >= UI_SURFACE_MAX_SENDS) {
        try {
          frameWindow.postMessage({ type: UI_SURFACE_SPENT_TYPE }, '*')
        } catch {
          // The frame may already be gone; the card is spent either way.
        }
      }
    }

    window.addEventListener('message', handleMessage)
    return () => window.removeEventListener('message', handleMessage)
  }, [hasPayload, submit])

  const ko = locale === 'ko'

  if (!payload) {
    // An unreadable card stays inspectable as text. Guessing at a broken payload would render a
    // control whose press means something other than what the model wrote.
    return (
      <SurfaceSourceFallback
        marker="data-kait-ui-invalid"
        label={ko ? '동적 UI 원문 보기' : 'Show dynamic UI source'}
        code={code}
        maxChars={MAX_UI_PAYLOAD_BYTES}
      />
    )
  }

  return (
    // No host chrome around the card. The fragment is model-authored and draws its own surface;
    // wrapping it in a bordered, tinted box produced a second frame around the card's own one —
    // a white slab in the light theme, since `bg-ide-bg/40` resolves to 40% of `--bg-primary`.
    // The host owns only layout containment here (margin and max width). Do not restore a border,
    // background or radius on this element: the card is the surface, not a picture inside a frame.
    <section
      className="my-3 max-w-full"
      data-kait-ui="true"
      data-kait-ui-spent={sendCount >= UI_SURFACE_MAX_SENDS ? 'true' : 'false'}
      data-kait-ui-sends={sendCount}
      aria-busy={sendCount > 0 || undefined}
    >
      <iframe
        ref={frameRef}
        title={ko ? '동적 UI 카드' : 'Dynamic UI card'}
        srcDoc={document}
        onLoad={restoreFrameState}
        sandbox={UI_SURFACE_SANDBOX}
        // `allow` with no features keeps the frame from requesting camera, microphone, clipboard or
        // payment access even if the fragment asks; the sandbox alone does not cover those.
        allow=""
        referrerPolicy="no-referrer"
        className="block w-full border-0 bg-transparent"
        style={{ height: `${height}px` }}
        data-kait-ui-frame="true"
      />
      {sendCount > 0 ? (
        <p className="px-3 pt-1.5 text-2xs text-ide-muted" data-kait-ui-sent={sendCount}>
          {sendCount >= UI_SURFACE_MAX_SENDS
            ? (ko ? '더 보낼 수 없어요' : 'No sends left')
            : (ko
              ? `${sendCount}/${UI_SURFACE_MAX_SENDS}회 보냈어요`
              : `Sent ${sendCount} of ${UI_SURFACE_MAX_SENDS}`)}
        </p>
      ) : null}
    </section>
  )
}

export default UiSurface
