/**
 * Clipboard shortcut ownership guards.
 *
 * A surface that binds Mod+C / Mod+V on document or window must yield to the
 * browser's native text clipboard whenever the user has actually selected text.
 * Checking only the event target's editability is not enough: dragging over
 * rendered prose in a div selects text without making anything editable, so an
 * app-level handler that calls preventDefault() silently kills ordinary copy.
 *
 * Keep this as the single owner of that decision. Per-component copies of the
 * rule are how the graph and canvas handlers drifted into stealing copy from
 * every other surface in the shell.
 */

export function isEditableTarget(target: EventTarget | null): boolean {
  const element = target instanceof HTMLElement ? target : null
  if (!element) return false
  if (element.tagName === 'INPUT' || element.tagName === 'TEXTAREA' || element.tagName === 'SELECT') {
    return true
  }
  if (element.isContentEditable === true) return true
  // jsdom does not implement isContentEditable, and some embedded editors only set the
  // attribute. Treat an explicit editable attribute as editable too.
  const editableAttribute = element.getAttribute('contenteditable')
  return editableAttribute === '' || editableAttribute === 'true' || editableAttribute === 'plaintext-only'
}

/**
 * True when the user currently has a non-empty text selection.
 *
 * That selection belongs to the native clipboard. Any app shortcut that would
 * replace it must step aside so Ctrl/Cmd+C copies the selected text.
 */
export function hasActiveTextSelection(): boolean {
  if (typeof window === 'undefined' || typeof window.getSelection !== 'function') return false
  const selection = window.getSelection()
  if (!selection || selection.rangeCount === 0 || selection.isCollapsed) return false
  return selection.toString().trim().length > 0
}

/**
 * True when a copy/cut shortcut must be left to the browser.
 *
 * Combine with an editable-target check: an editable field owns its own
 * clipboard even when the selection happens to be empty.
 */
export function shouldDeferClipboardShortcutToNative(event: KeyboardEvent): boolean {
  if (isEditableTarget(event.target)) return true
  return hasActiveTextSelection()
}
