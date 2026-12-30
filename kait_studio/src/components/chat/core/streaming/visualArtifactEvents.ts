import type { ChatBlock } from '../../utils/messageHelpers'
import type { SSEEventData } from '../types'

interface ViewportStoreActions {
  findArtifactByViewportId: (viewportId: string) => unknown
  updateArtifactContent: (
    viewportId: string,
    patch: {
      content?: string
      append?: boolean
      title?: string
      styles?: string
      isStreaming?: boolean
    }
  ) => void
  createViewportInstance: (
    type: string,
    state: Record<string, unknown>,
    title: string
  ) => void
}

interface HandleVisualArtifactEventParams {
  eventType: string | null | undefined
  data: SSEEventData | undefined
  resolvedSessionKey: string
  getViewportActions: () => ViewportStoreActions
  patchCurrentTurnAssistantBlocks: (
    sessionKey: string | null | undefined,
    updater: (blocks: ChatBlock[]) => ChatBlock[],
    options?: { allowCreate?: boolean; allowReuseCompletedCurrentTurnOwner?: boolean; eventType?: string | null }
  ) => void
}

function appendVisualBlock(
  patchCurrentTurnAssistantBlocks: HandleVisualArtifactEventParams['patchCurrentTurnAssistantBlocks'],
  resolvedSessionKey: string,
  block: Record<string, unknown>,
  eventType: string | null | undefined
): void {
  patchCurrentTurnAssistantBlocks(
    resolvedSessionKey,
    (blocks) => ([
      ...blocks,
      {
        ...block,
        timestamp: new Date().toISOString(),
      } as unknown as ChatBlock,
    ]),
    {
      allowCreate: false,
      allowReuseCompletedCurrentTurnOwner: true,
      eventType: eventType || null,
    }
  )
}

function upsertViewportArtifact(
  actions: ViewportStoreActions,
  artifactData: Record<string, unknown>,
  options: { isUpdateOnly?: boolean } = {}
): void {
  const viewportId = (artifactData?.viewport_id as string) || ''
  if (!viewportId && options.isUpdateOnly) return

  const artifactState = {
    viewport_id: String(artifactData?.viewport_id || ''),
    content: (artifactData?.content as string) || '',
    artifactType:
      (artifactData?.artifactType as string) ||
      (artifactData?.artifact_type as string) ||
      (artifactData?.type as string) ||
      'html',
    title: (artifactData?.title as string) || 'Artifact',
    styles: (artifactData?.styles as string) || '',
    language: (artifactData?.language as string) || 'javascript',
    isStreaming:
      (artifactData?.isStreaming as boolean) ||
      (artifactData?.is_streaming as boolean) ||
      false,
  }

  if (viewportId) {
    const existing = actions.findArtifactByViewportId(viewportId)
    if (existing) {
      actions.updateArtifactContent(viewportId, {
        content: artifactData?.content as string,
        append: (artifactData?.append as boolean) || false,
        title: artifactData?.title as string,
        styles: artifactData?.styles as string,
        isStreaming:
          (artifactData?.isStreaming as boolean) ||
          (artifactData?.is_streaming as boolean),
      })
      return
    }
    if (options.isUpdateOnly) {
      console.warn('[useChatCore] Artifact not found for update:', viewportId)
      return
    }
  }

  actions.createViewportInstance(
    'app',
    artifactState,
    (artifactData?.title as string) || 'Artifact'
  )
}

function handleVisualBlockEvent(params: HandleVisualArtifactEventParams): boolean {
  const visualBlock = (params.data?.visual_block || params.data) as Record<string, unknown>
  const blockType = visualBlock?.type as string
  const componentType = visualBlock?.component as string
  const isArtifact = blockType === 'viewport_artifact' || componentType === 'artifact'

  if (isArtifact) {
    const artifactData = (visualBlock?.data || visualBlock) as Record<string, unknown>
    const actions = params.getViewportActions()
    const action = (visualBlock?.action as string) || 'create'
    if (action === 'update' && artifactData?.viewport_id) {
      upsertViewportArtifact(actions, artifactData, { isUpdateOnly: true })
    } else {
      upsertViewportArtifact(actions, artifactData)
    }

    appendVisualBlock(params.patchCurrentTurnAssistantBlocks, params.resolvedSessionKey, {
      type: 'visual_block',
      component: 'artifact',
      data: artifactData,
      title: (artifactData?.title as string) || 'Artifact',
      viewportId: (artifactData?.viewport_id as string) || (visualBlock?.viewport_id as string),
      toolCallId: params.data?.tool_call_id,
    }, params.eventType)
    return true
  }

  appendVisualBlock(params.patchCurrentTurnAssistantBlocks, params.resolvedSessionKey, {
    type: 'visual_block',
    component: componentType,
    data: visualBlock?.data,
    title: visualBlock?.title,
    toolCallId: params.data?.tool_call_id,
  }, params.eventType)
  return true
}

function handleViewportArtifactEvent(params: HandleVisualArtifactEventParams): boolean {
  const artifactData = (params.data?.artifact || params.data) as Record<string, unknown>
  const actions = params.getViewportActions()
  upsertViewportArtifact(actions, artifactData)
  return true
}

function handleViewportArtifactUpdateEvent(
  params: HandleVisualArtifactEventParams
): boolean {
  const updateData = (params.data?.artifact || params.data) as Record<string, unknown>
  const actions = params.getViewportActions()
  upsertViewportArtifact(actions, updateData, { isUpdateOnly: true })
  return true
}

export function handleVisualArtifactStreamEvent(
  params: HandleVisualArtifactEventParams
): boolean {
  switch (params.eventType) {
    case 'visual_block':
      return handleVisualBlockEvent(params)
    case 'viewport_artifact':
      return handleViewportArtifactEvent(params)
    case 'viewport_artifact_update':
      return handleViewportArtifactUpdateEvent(params)
    default:
      return false
  }
}
