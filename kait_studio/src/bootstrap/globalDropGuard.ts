// Dropping anything the app does not explicitly handle must never reach Chromium's default
// drag-and-drop action. The default action for a URL or image payload is *navigation*: the whole
// renderer is replaced by the dropped resource, the preload bridge is gone, and nothing in the UI
// can return to Studio. That is the same failure class as a raw `file://` anchor click
// (2026-12-11), except a drag needs no click target at all — an attachment thumbnail whose `src`
// is a `blob:` URL is enough.
//
// The guard runs in the bubble phase on `document`, deliberately *after* every real drop owner
// (viewport file drop, sidebar view drag) has had its chance. Those owners call
// `preventDefault()` themselves, so `defaultPrevented` is the discriminator: an owned drop is left
// untouched, an unowned drop is cancelled before the browser can navigate.
//
// Only navigable payloads are cancelled. A drag whose payload is plain text carries no URL, so
// moving selected text between inputs keeps working — the guard must not buy safety by removing an
// unrelated capability.
const GUARD_FLAG = '__kait_global_drop_guard_installed__'

// `text/uri-list` is the URL payload a browser navigates to. `Files` means a dropped file, which
// the browser also turns into a `file://` navigation. `text/html` is carried alongside every
// dragged image and link, which is how an `<img src="blob:">` reaches the navigation path.
const NAVIGABLE_DRAG_TYPES = ['text/uri-list', 'Files', 'text/html']

type GuardHost = Document & { [GUARD_FLAG]?: boolean }

function isOwnedDragEvent(event: DragEvent): boolean {
  return event.defaultPrevented === true
}

function carriesNavigablePayload(event: DragEvent): boolean {
  const types = event.dataTransfer?.types
  // With no readable payload there is no way to prove the drag is harmless, so it is treated as
  // navigable. This is the fail-closed branch: an unrecoverable blank window is the cost of
  // guessing wrong in the other direction.
  if (!types || types.length === 0) return true
  return NAVIGABLE_DRAG_TYPES.some((type) => Array.prototype.includes.call(types, type))
}

function handleUnownedDragOver(event: DragEvent): void {
  if (isOwnedDragEvent(event)) return
  if (!carriesNavigablePayload(event)) return
  // Without this the browser refuses to fire `drop` at all; cancelling here only keeps the drop
  // event reachable so the drop handler below can cancel the default action itself.
  event.preventDefault()
}

function handleUnownedDrop(event: DragEvent): void {
  if (isOwnedDragEvent(event)) return
  if (!carriesNavigablePayload(event)) return
  event.preventDefault()
}

export function installGlobalDropGuard(target?: Document | null): () => void {
  const doc = target ?? (typeof document === 'undefined' ? null : document)
  if (!doc) return () => {}

  const host = doc as GuardHost
  if (host[GUARD_FLAG]) return () => {}

  doc.addEventListener('dragover', handleUnownedDragOver, false)
  doc.addEventListener('drop', handleUnownedDrop, false)
  host[GUARD_FLAG] = true

  return () => {
    doc.removeEventListener('dragover', handleUnownedDragOver, false)
    doc.removeEventListener('drop', handleUnownedDrop, false)
    delete host[GUARD_FLAG]
  }
}

installGlobalDropGuard()

export {}
