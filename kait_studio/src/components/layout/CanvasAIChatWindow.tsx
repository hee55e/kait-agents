import { memo, useCallback, useMemo } from 'react'
import { shallow } from 'zustand/shallow'
import ChatPanel from '../chat/ChatPanel'
import useStore from '../../stores/useStore'
import type { UseChatCoreOptions } from '../chat/core/types'

interface CanvasAIChatWindowProps {
  nodeId: string
  targetAiId?: string
  bindMode?: 'global' | 'pinned'
  aiName?: string
  viewportCanvasNodeId?: string
  viewportBindMode?: 'global' | 'pinned'
  viewportTargetAiId?: string
  viewportTargetAiName?: string
  viewportScopeKey?: string
  sessionId?: string | null
  sessionKey?: string | null
  onSessionSelectionChange?: (
    nodeId: string,
    selection: { sessionId: string | null; sessionKey: string }
  ) => void
  onClose?: (nodeId: string) => void
  onEnsureBoundViewport?: (nodeId: string) => {
    canvasNodeId?: string
    bindMode?: 'global' | 'pinned'
    targetAiId?: string
    targetAiName?: string
    scopeKey?: string
  } | null
}

type AIInstanceShape = {
  ai_instance_id: string
  name?: string
  description?: string
  profile_image_url?: string
  cognitive_pipeline?: unknown
}

type ScopeSessionSelectionChangeHandler = NonNullable<
  NonNullable<UseChatCoreOptions['scope']>['onSessionSelectionChange']
>

const normalizeText = (value: unknown): string => (typeof value === 'string' ? value.trim() : '')

export const CanvasAIChatWindow = memo(function CanvasAIChatWindow({
  nodeId,
  targetAiId,
  bindMode = 'global',
  aiName,
  viewportCanvasNodeId,
  viewportBindMode,
  viewportTargetAiId,
  viewportTargetAiName,
  viewportScopeKey,
  sessionId,
  sessionKey,
  onSessionSelectionChange,
  onClose,
  onEnsureBoundViewport,
}: CanvasAIChatWindowProps) {
  const { aiInstances, currentAI } = useStore(useCallback((state: any) => ({
    aiInstances: state.aiInstances as AIInstanceShape[],
    currentAI: bindMode === "global" ? (state.currentAI as { ai_instance_id?: string; name?: string } | null) : null,
  }), [bindMode]), shallow)

  const resolvedPinnedAI = useMemo(() => {
    const targetId = normalizeText(targetAiId)
    if (targetId) {
      const byId = aiInstances.find((ai) => normalizeText(ai.ai_instance_id) === targetId)
      if (byId) return byId
    }

    const targetName = normalizeText(aiName).toLowerCase()
    if (targetName) {
      const byName = aiInstances.find((ai) => normalizeText(ai.name).toLowerCase() === targetName)
      if (byName) return byName
    }

    return null
  }, [targetAiId, aiInstances, aiName])

  const resolvedGlobalAI = useMemo(() => {
    const currentAiId = normalizeText(currentAI?.ai_instance_id)
    if (!currentAiId) return null
    return aiInstances.find((ai) => normalizeText(ai.ai_instance_id) === currentAiId) || null
  }, [aiInstances, currentAI?.ai_instance_id])

  const scopedAI = useMemo(() => {
    const sourceAI = bindMode === 'global' ? (resolvedGlobalAI || resolvedPinnedAI) : resolvedPinnedAI
    if (sourceAI) {
      return {
        ai_instance_id: sourceAI.ai_instance_id,
        name: normalizeText(sourceAI.name) || 'AI',
        description: normalizeText(sourceAI.description) || undefined,
        profile_image_url: normalizeText(sourceAI.profile_image_url) || undefined,
        cognitive_pipeline: sourceAI.cognitive_pipeline,
      }
    }
    const fallbackId = normalizeText(targetAiId)
    if (!fallbackId) return undefined
    return {
      ai_instance_id: fallbackId,
      name: normalizeText(aiName) || 'AI',
    }
  }, [aiName, bindMode, resolvedGlobalAI, resolvedPinnedAI, targetAiId])

  const handleClose = useCallback(() => {
    onClose?.(nodeId)
  }, [nodeId, onClose])

  const handleSessionSelectionChange = useCallback<ScopeSessionSelectionChangeHandler>((selection) => {
    onSessionSelectionChange?.(nodeId, selection)
  }, [nodeId, onSessionSelectionChange])
  const scopeSessionSelectionHandler = onSessionSelectionChange
    ? handleSessionSelectionChange
    : undefined

  const viewportBinding = useMemo(() => {
    const fallbackTargetAiId = normalizeText(viewportTargetAiId || targetAiId) || undefined
    const fallbackTargetAiName = normalizeText(viewportTargetAiName || aiName) || undefined
    const hasEnsure = typeof onEnsureBoundViewport === 'function'
    const hasScopeSeed = Boolean(viewportCanvasNodeId || viewportScopeKey || fallbackTargetAiId || hasEnsure)
    if (!hasScopeSeed) return undefined
    return {
      canvasNodeId: viewportCanvasNodeId,
      bindMode: viewportBindMode || (bindMode === 'pinned' ? 'pinned' : 'global'),
      targetAiId: fallbackTargetAiId,
      targetAiName: fallbackTargetAiName,
      scopeKey: viewportScopeKey,
      ensureBoundViewport: hasEnsure
        ? () => onEnsureBoundViewport(nodeId)
        : undefined,
    }
  }, [
    aiName,
    bindMode,
    nodeId,
    onEnsureBoundViewport,
    targetAiId,
    viewportBindMode,
    viewportCanvasNodeId,
    viewportScopeKey,
    viewportTargetAiId,
    viewportTargetAiName,
  ])

  const chatScope = useMemo(() => ({
    id: nodeId,
    initialSessionId: sessionId ?? null,
    initialSessionKey: sessionKey || sessionId || `canvas:${nodeId}`,
    currentAI: (scopedAI || null) as { ai_instance_id: string; [key: string]: unknown } | null,
    onSessionSelectionChange: scopeSessionSelectionHandler,
    viewport: viewportBinding,
  }), [
    nodeId,
    scopeSessionSelectionHandler,
    scopedAI,
    sessionId,
    sessionKey,
    viewportBinding,
  ])

  return (
    <ChatPanel
      forceVisible
      mode="canvas"
      onClose={handleClose}
      scope={chatScope}
    />
  )
})

export default CanvasAIChatWindow
