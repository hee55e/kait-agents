/**
 * Save a managed URL to the Owner's machine under a chosen file name.
 *
 * One owner for this so the timing is wrong in one place at most. The naming stays with the caller
 * (an attachment card already knows the file's own name), and the save does not, because a second
 * copy of the anchor/activation sequence is a second place for the transient-activation and revoke
 * timing to be wrong.
 *
 * Two routes, chosen by origin rather than by guesswork:
 *
 *  - Same origin: click an anchor at the *real* URL, synchronously. This is the route that actually
 *    works on a phone. Android WebView drops a `blob:` download silently — the host only accepts
 *    hierarchical trusted-host URLs, so nothing happens and nothing is reported — and a 25MB fetch
 *    into memory only to hand the browser a blob it refuses is wasted work. A same-origin URL also
 *    honours the `download` attribute, so the file keeps its name without any fetch at all.
 *
 *  - Cross origin: the `download` attribute is ignored there, so the bytes have to be fetched to
 *    force the name. The fallback window is opened *before* the first `await`, while the tap's
 *    activation is still live. Opening it afterwards is the classic silent failure: browsers have
 *    already consumed the gesture, the popup is blocked, and the human sees nothing at all.
 *
 * Failure is reported, never swallowed. A download that does nothing and says nothing is
 * indistinguishable from a broken button.
 */

/** Raised when no route could start a download, so the caller can say so on screen. */
export class DownloadFailedError extends Error {
  constructor(message: string, readonly cause?: unknown) {
    super(message)
    this.name = 'DownloadFailedError'
  }
}

function resolveAbsoluteUrl(url: string): URL | null {
  if (typeof window === 'undefined' || !url) return null
  try {
    return new URL(url, window.location.href)
  } catch {
    return null
  }
}

/**
 * Whether the browser will save this URL directly under our chosen name.
 *
 * `blob:` and `data:` are already in-memory and carry no origin of their own, so they behave like
 * same-origin for the `download` attribute.
 */
function canSaveDirectly(url: string): boolean {
  const parsed = resolveAbsoluteUrl(url)
  if (!parsed) return false
  if (parsed.protocol === 'blob:' || parsed.protocol === 'data:') return true
  return parsed.origin === window.location.origin
}

function clickDownloadAnchor(href: string, fileName: string): void {
  const anchor = document.createElement('a')
  anchor.href = href
  anchor.download = fileName
  anchor.rel = 'noopener'
  anchor.style.display = 'none'
  document.body.appendChild(anchor)
  try {
    anchor.click()
  } finally {
    anchor.remove()
  }
}

export async function downloadUrlAsFile(url: string, fileName: string): Promise<void> {
  if (typeof document === 'undefined') {
    throw new DownloadFailedError('download requires a document')
  }
  if (!url) {
    throw new DownloadFailedError('download has no source url')
  }

  // Everything here runs before the first `await`, so the anchor click stays inside the tap's own
  // task and the browser still counts it as a user activation.
  if (canSaveDirectly(url)) {
    clickDownloadAnchor(url, fileName)
    return
  }

  // Cross-origin: reserve the window now, while the activation is live.
  const fallbackWindow = typeof window !== 'undefined' ? window.open('', '_blank') : null

  try {
    const response = await fetch(url)
    if (!response.ok) throw new DownloadFailedError(`download failed: ${response.status}`)
    const blob = await response.blob()
    const objectUrl = URL.createObjectURL(blob)
    try {
      clickDownloadAnchor(objectUrl, fileName)
    } finally {
      window.setTimeout(() => URL.revokeObjectURL(objectUrl), 60_000)
    }
    fallbackWindow?.close()
  } catch (error) {
    // The reserved window is a real, visible route to the file — not a silent one.
    if (fallbackWindow && !fallbackWindow.closed) {
      fallbackWindow.location.href = url
      return
    }
    throw error instanceof DownloadFailedError
      ? error
      : new DownloadFailedError(`download failed: ${String(error)}`, error)
  }
}
