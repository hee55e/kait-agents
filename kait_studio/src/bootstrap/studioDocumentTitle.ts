/**
 * KAIT Studio's window-title marker for Computer Use self-approval protection.
 *
 * Computer Use refuses every window whose caption carries this marker: a
 * browser (or any app) showing KAIT Studio is KAIT's own control UI, where the
 * AI could otherwise press its own approval buttons. The backend reads the
 * same constant (kait_os_main/contracts/computer_use/categories.py
 * KAIT_CONTROL_TITLE_MARKER; a contract test keeps the two equal) and measures
 * the caption at bind, at every preflight and before every input event.
 *
 * The marker is the same on every boot, so the backend needs nothing from
 * Studio at runtime. Forging it elsewhere only makes that window refuse
 * control. index.html already carries it; this bootstrap keeps it in every
 * later document.title as well.
 */

// U+25C6 BLACK DIAMOND, a space, then KAIT.
export const KAIT_CONTROL_TITLE_MARKER = '◆ KAIT'

const DEFAULT_TITLE = 'Studio'

/** `title` with the marker: unchanged when it already carries it, else prefixed. */
export function withStudioTitleMarker(title: unknown): string {
  const text = typeof title === 'string' ? title : ''
  if (text.includes(KAIT_CONTROL_TITLE_MARKER)) return text
  const trimmed = text.trim()
  return `${KAIT_CONTROL_TITLE_MARKER} ${trimmed || DEFAULT_TITLE}`
}

/**
 * Put the marker into the current title and keep it there when anything later
 * replaces document.title or the <title> element. Returns a disposer.
 */
export function installStudioTitleMarker(doc: Document = document): () => void {
  const apply = () => {
    const next = withStudioTitleMarker(doc.title)
    if (doc.title !== next) doc.title = next
  }
  apply()
  if (typeof MutationObserver === 'undefined' || !doc.head) return () => {}
  const observer = new MutationObserver(apply)
  observer.observe(doc.head, { childList: true, subtree: true, characterData: true })
  return () => observer.disconnect()
}
