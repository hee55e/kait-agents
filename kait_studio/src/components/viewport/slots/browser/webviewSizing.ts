interface RectLike {
  width: number
  height: number
}

export interface WebviewHostSize {
  width: number
  height: number
}

export const WEBVIEW_GUEST_SURFACE_BACKGROUND = 'white'
export const WEBVIEW_GUEST_SURFACE_COLOR_SCHEME = 'normal'

interface WebviewStyleLike {
  style: {
    width: string
    height: string
    display?: string
    transform?: string
    transformOrigin?: string
    backgroundColor?: string
    colorScheme?: string
  }
}

function normalizeDimension(value: number): number {
  if (!Number.isFinite(value)) return 0
  return Math.max(0, Math.round(value))
}

function isZeroOrMissingCssDimension(value: string | undefined): boolean {
  const normalized = String(value || '').trim().toLowerCase()
  return !normalized || normalized === '0' || normalized === '0px' || normalized === '0%'
}

function hasBrowserCanvasBackground(value: string | undefined): boolean {
  const normalized = String(value || '').trim().toLowerCase()
  return (
    normalized === WEBVIEW_GUEST_SURFACE_BACKGROUND ||
    normalized === '#fff' ||
    normalized === '#ffffff' ||
    normalized === 'rgb(255, 255, 255)'
  )
}

function hasNeutralColorScheme(value: string | undefined): boolean {
  return String(value || '').trim().toLowerCase() === WEBVIEW_GUEST_SURFACE_COLOR_SCHEME
}

function hasIsolatedBrowserAppearance(webview: WebviewStyleLike): boolean {
  return (
    hasBrowserCanvasBackground(webview.style.backgroundColor) &&
    hasNeutralColorScheme(webview.style.colorScheme)
  )
}

function isolateWebviewBrowserAppearance(webview: WebviewStyleLike): void {
  // The Studio shell owns its data-theme and root color-scheme, but an attached
  // browser guest surface should look like a normal browser canvas, not like a
  // themed Studio panel. This only isolates the host/backing element; the guest
  // document inside Electron webContents still controls its own CSS and media.
  webview.style.backgroundColor = WEBVIEW_GUEST_SURFACE_BACKGROUND
  webview.style.colorScheme = WEBVIEW_GUEST_SURFACE_COLOR_SCHEME
}

export function resetAttachedWebviewElementToFillHost(
  webview: WebviewStyleLike | null | undefined
): boolean {
  if (!webview) return false

  const changed =
    isZeroOrMissingCssDimension(webview.style.width) ||
    isZeroOrMissingCssDimension(webview.style.height) ||
    webview.style.display !== 'flex' ||
    !hasIsolatedBrowserAppearance(webview) ||
    Boolean(webview.style.transform) ||
    Boolean(webview.style.transformOrigin)

  if (!changed) return false

  webview.style.width = '100%'
  webview.style.height = '100%'
  webview.style.display = 'flex'
  isolateWebviewBrowserAppearance(webview)
  webview.style.transform = ''
  webview.style.transformOrigin = ''
  return true
}

export function resolveWebviewHostSize(rect: RectLike | null | undefined): WebviewHostSize | null {
  if (!rect) return null
  const width = normalizeDimension(rect.width)
  const height = normalizeDimension(rect.height)
  if (width <= 0 || height <= 0) return null
  return { width, height }
}

export function syncAttachedWebviewElementSize(
  webview: WebviewStyleLike | null | undefined,
  rect: RectLike | null | undefined
): boolean {
  if (!webview) return false
  const size = resolveWebviewHostSize(rect)
  if (!size) {
    return resetAttachedWebviewElementToFillHost(webview)
  }

  // Electron <webview> is a native guest surface, not a purely normal DOM child.
  // Keep explicit pixel projection once the host has a nonzero layout box; using
  // only CSS percentage/absolute fill can leave the guest viewport stuck at a
  // small initial height even when the React host visually has more space.
  // Electron's webview tag relies on display:flex internally so its guest iframe
  // fills the container; display:block can leave the guest viewport at the
  // default 150px height even when the host element itself is taller.
  const nextWidth = `${size.width}px`
  const nextHeight = `${size.height}px`
  const changed =
    webview.style.width !== nextWidth ||
    webview.style.height !== nextHeight ||
    webview.style.display !== 'flex' ||
    !hasIsolatedBrowserAppearance(webview) ||
    Boolean(webview.style.transform) ||
    Boolean(webview.style.transformOrigin)

  if (!changed) return false

  webview.style.width = nextWidth
  webview.style.height = nextHeight
  webview.style.display = 'flex'
  isolateWebviewBrowserAppearance(webview)
  webview.style.transform = ''
  webview.style.transformOrigin = ''
  return true
}
