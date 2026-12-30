import associations from '../../../kait_desktop/assets/file-associations.json'
import { resolveFilePathViewportOpenTarget } from '../components/viewport/filePathViewportOpenTarget'
import type { ViewportActions, ViewportState } from '../stores/viewportStore'

const extensions = new Set(associations.extensions)
type FileOpenStore = ViewportActions & ViewportState & {
  viewportPanelOpen: boolean
  toggleViewportPanel: () => void
}

const pathKey = (path: string) => path.replace(/\\/g, '/').toLowerCase()

export function routeDesktopOpenFile(request: KaitFileOpenRequest, getState: () => FileOpenStore): boolean {
  // eslint-disable-next-line no-control-regex -- control characters in a path are what this rejects
  if (!request || !/^[a-z]:[\\/]/i.test(request.path) || /[\x00-\x1f\x7f]/.test(request.path)) return false
  if (request.path.slice(2).includes(':') || !extensions.has(request.path.split('.').pop()?.toLowerCase() || '')) return false
  const state = getState()
  const target = resolveFilePathViewportOpenTarget(request)
  // Reuse only ordinary global file surfaces, never an AI/canvas scope or diff snapshot.
  const existing = state.viewportInstances.find(instance => {
    if (instance.type !== target.slotType) return false
    const data = instance.state || {}
    const filePath = data.filePath || data.file_path
    return typeof filePath === 'string' && pathKey(filePath) === pathKey(request.path)
      && !data.canvas_node_id && !data.canvas_scope_key && !data.bound_ai_id
      && !data.diff && !data.diff_view_mode && !data.live_enabled
  })
  const id = existing?.id || state.createViewportInstance(target.slotType, {
    ...target.initialState,
    ...(target.slotType === 'preview' ? { file_open_ingress: true } : {}),
  }, target.title, { deduplicateFile: false })
  if (!id) return false
  if (existing && target.slotType === 'preview' && !existing.state.file_open_ingress) {
    state.updateViewportState(id, { file_open_ingress: true })
  }
  state.activateViewport(id)
  if (!getState().viewportPanelOpen) state.toggleViewportPanel()
  return true
}

// Subscribe before ready; fetch + acknowledge retains cold/warm requests across login,
// renderer loss, and React StrictMode cleanup. Routing is synchronous and idempotent.
export function startDesktopFileOpenConsumer(
  bridge: KaitFileOpenAPI,
  openFile: (request: KaitFileOpenRequest) => boolean,
  onError: (error: unknown) => void = console.error,
): () => void {
  let active = true
  let ready = false
  let running = false
  let requested = false
  async function drain() {
    requested = true
    if (!active || !ready || running) return
    running = true
    try {
      while (active && requested) {
        requested = false
        const response = await bridge.getPending()
        if (!active || !response.success) break
        const consumed: string[] = []
        for (const request of response.files) {
          if (!active) break
          if (openFile(request)) consumed.push(request.id)
        }
        if (active && consumed.length) await bridge.acknowledge(consumed)
      }
    } catch (error) { if (active) onError(error) }
    finally { running = false }
  }
  const unsubscribe = bridge.onAvailable(() => { void drain() })
  void bridge.setReady(true).then(result => {
    if (active && result.success) { ready = true; void drain() }
  }).catch(error => { if (active) onError(error) })
  return () => {
    active = false
    ready = false
    unsubscribe()
    void bridge.setReady(false).catch(onError)
  }
}
