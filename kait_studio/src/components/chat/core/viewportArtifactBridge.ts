import {
  applyViewportScopeState,
  isStateInViewportScope,
  type NormalizedViewportScope,
} from './viewportScope'

// Owner: this module owns the chat-to-viewport artifact bridge policy; viewportScope remains scope authority and the viewport store actions remain state authority.

export interface ViewportArtifactInstance {
  id: string
  type: string
  state?: Record<string, unknown>
}

export interface ViewportArtifactUpdate {
  content?: string
  append?: boolean
  title?: string
  styles?: string
  isStreaming?: boolean
}

export interface ViewportArtifactStoreSnapshot {
  viewportInstances?: Array<ViewportArtifactInstance | null | undefined>
  findArtifactByViewportId?: (viewportId: string) => unknown
  updateArtifactContent?: (viewportId: string, patch: ViewportArtifactUpdate) => boolean
  createViewportInstance: (
    type: string,
    state?: Record<string, unknown>,
    title?: string | null
  ) => string | null
  updateViewportState: (id: string, state: Record<string, unknown>) => void
}

export interface ViewportArtifactActions {
  findArtifactByViewportId: (viewportId: string) => unknown
  updateArtifactContent: (viewportId: string, patch: ViewportArtifactUpdate) => boolean
  createViewportInstance: (
    type: string,
    state: Record<string, unknown>,
    title: string
  ) => string | null
}

export type ToolResultArtifactApplication =
  | { status: 'ignored' }
  | { status: 'updated' | 'created'; viewportId: string; action: string }

export function resolveScopedViewportArtifactActions({
  snapshot,
  scope,
}: {
  snapshot: ViewportArtifactStoreSnapshot
  scope: NormalizedViewportScope | null
}): ViewportArtifactActions {
  const findArtifactByViewportId = (viewportId: string): unknown => {
    const instances = Array.isArray(snapshot.viewportInstances) ? snapshot.viewportInstances : []
    const scopedMatch = instances.find((instance) => (
      instance?.type === 'app'
      && instance.state?.viewport_id === viewportId
      && isStateInViewportScope(instance.state || {}, scope)
    )) || null
    if (scopedMatch) return scopedMatch
    if (scope) return null
    return snapshot.findArtifactByViewportId?.(viewportId) || null
  }

  const updateArtifactContent = (
    viewportId: string,
    patch: ViewportArtifactUpdate
  ): boolean => {
    const target = findArtifactByViewportId(viewportId) as ViewportArtifactInstance | null
    if (!target?.id) {
      if (scope) return false
      return snapshot.updateArtifactContent?.(viewportId, patch) ?? false
    }

    const nextState: Record<string, unknown> = { ...(target.state || {}) }
    if (patch.content !== undefined) {
      if (patch.append && typeof nextState.content === 'string') {
        nextState.content = `${nextState.content}${patch.content}`
      } else {
        nextState.content = patch.content
      }
    }
    if (patch.title !== undefined) nextState.title = patch.title
    if (patch.styles !== undefined) nextState.styles = patch.styles
    if (patch.isStreaming !== undefined) nextState.isStreaming = patch.isStreaming
    snapshot.updateViewportState(target.id, nextState)
    return true
  }

  const createViewportInstance = (
    type: string,
    state: Record<string, unknown>,
    title: string
  ): string | null => snapshot.createViewportInstance(
    type,
    applyViewportScopeState(state || {}, scope),
    title
  )

  return {
    findArtifactByViewportId,
    updateArtifactContent,
    createViewportInstance,
  }
}

export function applyToolResultArtifactToViewport(
  actions: ViewportArtifactActions,
  artifactData: Record<string, unknown>
): ToolResultArtifactApplication {
  const artifactContent = typeof artifactData.content === 'string' ? artifactData.content : ''
  if (!artifactData?.viewport_id || !artifactContent) return { status: 'ignored' }

  const viewportId = artifactData.viewport_id as string
  const action = (artifactData.action as string) || 'unknown'
  const artifactState = {
    viewport_id: viewportId || '',
    content: artifactContent,
    artifactType: (artifactData.artifact_type as string) || 'react',
    title: (artifactData.title as string) || 'Artifact',
    styles: (artifactData.styles as string) || '',
    language: (artifactData.language as string) || 'javascript',
    isStreaming: false,
  }

  const existingViewport = viewportId ? actions.findArtifactByViewportId(viewportId) : null
  if (existingViewport) {
    actions.updateArtifactContent(viewportId, {
      content: artifactContent,
      title: artifactData.title as string,
      styles: artifactData.styles as string,
      isStreaming: false,
    })
    return { status: 'updated', viewportId, action }
  }

  actions.createViewportInstance('app', artifactState, artifactState.title)
  return { status: 'created', viewportId, action }
}
