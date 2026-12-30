export type EditorMode = 'stable' | 'vscode'

const EDITOR_MODE_STORAGE_KEY = 'kait-file-editor-mode'
const EDITOR_MODE_CHANGED_EVENT = 'kait:editor-mode-changed'

// VSCode editor runtime is temporarily disabled. Keep the type value so older
// persisted settings and callers compile, but normalize every runtime read/write
// back to the stable direct-file Monaco path.
export const VSCODE_EDITOR_MODE_ENABLED = false

function normalizeEditorMode(_value: unknown): EditorMode {
  return 'stable'
}

export function readEditorMode(): EditorMode {
  return 'stable'
}

export function persistEditorMode(mode: EditorMode): void {
  if (typeof window === 'undefined') return

  const normalized = normalizeEditorMode(mode)
  try {
    window.localStorage.setItem(EDITOR_MODE_STORAGE_KEY, normalized)
  } catch {
    // Ignore localStorage failures in restricted environments.
  }

  window.dispatchEvent(
    new CustomEvent(EDITOR_MODE_CHANGED_EVENT, {
      detail: { mode: normalized },
    })
  )
}

export function subscribeEditorMode(listener: (mode: EditorMode) => void): () => void {
  if (typeof window === 'undefined') {
    return () => {}
  }

  const emitCurrentMode = () => {
    listener(readEditorMode())
  }

  const handleChanged = () => {
    emitCurrentMode()
  }

  const handleStorage = (event: StorageEvent) => {
    if (event.key && event.key !== EDITOR_MODE_STORAGE_KEY) return
    emitCurrentMode()
  }

  window.addEventListener(EDITOR_MODE_CHANGED_EVENT, handleChanged as EventListener)
  window.addEventListener('storage', handleStorage)

  return () => {
    window.removeEventListener(EDITOR_MODE_CHANGED_EVENT, handleChanged as EventListener)
    window.removeEventListener('storage', handleStorage)
  }
}
