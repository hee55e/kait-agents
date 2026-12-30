import { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { shallow } from 'zustand/shallow'
import useStore from '../../../stores/useStore'
import apiClient from '../../../api/client'
import { loadAIInstancesCached } from '../../../resources/aiCatalogResource'
import { isElectron } from '../../../utils/platform'
import { selectAIOptimistically } from '../../../utils/selectAIOptimistically'
import {
  buildMainStudioUrl,
  getChatTabContextFromUrl,
  isChatFullMode,
  postChatTabMessage,
  subscribeChatTabMessages,
} from '../../../services/chatTabBridge'

const ChatFull = lazy(() => import('./ChatFull'))

interface AIInstanceLike {
  ai_instance_id?: string
  cognitive_pipeline?: unknown
  [key: string]: unknown
}

function ChatFullStandalone() {
  const tabContext = useMemo(() => getChatTabContextFromUrl(), [])
  const [bootstrapping, setBootstrapping] = useState(true)
  const [targetSessionId, setTargetSessionId] = useState<string | null>(tabContext.sessionId)
  const initialStoreAIIdRef = useRef<string | null>(null)
  const latestContextRef = useRef<{ aiInstanceId: string | null; sessionId: string | null }>({
    aiInstanceId: null,
    sessionId: null,
  })

  const {
    currentAI,
    sessionId,
    setCurrentAI,
    setAiInstances,
    loadGraph,
  } = useStore((state) => ({
    currentAI: state.currentAI as AIInstanceLike | null,
    sessionId: state.sessionId,
    setCurrentAI: state.setCurrentAI,
    setAiInstances: state.setAiInstances,
    loadGraph: state.loadGraph,
  }), shallow)

  useEffect(() => {
    if (!currentAI?.ai_instance_id) return
    if (initialStoreAIIdRef.current) return
    initialStoreAIIdRef.current = currentAI.ai_instance_id
  }, [currentAI?.ai_instance_id])

  useEffect(() => {
    latestContextRef.current = {
      aiInstanceId: currentAI?.ai_instance_id || null,
      sessionId: sessionId || null,
    }
  }, [currentAI?.ai_instance_id, sessionId])

  const applySelectedAIContext = useCallback((selectedAI: AIInstanceLike): void => {
    setCurrentAI(selectedAI as any)
    loadGraph((selectedAI.cognitive_pipeline ?? null) as any)
  }, [loadGraph, setCurrentAI])

  const applyAIContext = useCallback(async (aiInstanceId: string | null | undefined) => {
    if (!aiInstanceId) return
    await selectAIOptimistically({
      currentAIId: (useStore.getState().currentAI as AIInstanceLike | null)?.ai_instance_id ?? null,
      targetAI: { ai_instance_id: aiInstanceId },
      applyAI: applySelectedAIContext,
      hydrateAI: (targetAIId) => apiClient.getAIInstance(targetAIId),
      readCurrentAIId: () => (useStore.getState().currentAI as AIInstanceLike | null)?.ai_instance_id ?? null,
    })
  }, [applySelectedAIContext])

  useEffect(() => {
    let cancelled = false

    const bootstrap = async () => {
      setBootstrapping(true)
      try {
        const listResult = await loadAIInstancesCached().catch(() => [])
        if (cancelled) return

        const aiList = Array.isArray(listResult) ? listResult : []
        setAiInstances(aiList as any)

        const preferredAIId =
          tabContext.aiInstanceId ||
          initialStoreAIIdRef.current ||
          aiList[0]?.ai_instance_id ||
          null

        if (!preferredAIId) {
          setCurrentAI(null)
          loadGraph(null)
          return
        }

        const fallbackAI = aiList.find((ai) => ai.ai_instance_id === preferredAIId) || aiList[0]
        if (!fallbackAI?.ai_instance_id) {
          setCurrentAI(null)
          loadGraph(null)
          return
        }

        void selectAIOptimistically({
          currentAIId: (useStore.getState().currentAI as AIInstanceLike | null)?.ai_instance_id ?? null,
          targetAI: fallbackAI as AIInstanceLike,
          applyAI: applySelectedAIContext,
          hydrateAI: (aiInstanceId) => apiClient.getAIInstance(aiInstanceId),
          readCurrentAIId: () => (useStore.getState().currentAI as AIInstanceLike | null)?.ai_instance_id ?? null,
        })
      } finally {
        if (!cancelled) {
          setBootstrapping(false)
        }
      }
    }

    void bootstrap()
    return () => {
      cancelled = true
    }
  }, [applySelectedAIContext, tabContext.aiInstanceId, setAiInstances, setCurrentAI, loadGraph])

  useEffect(() => {
    if (!isChatFullMode()) return
    if (!tabContext.tabId) return

    postChatTabMessage({
      type: 'chat_full_ready',
      tabId: tabContext.tabId ?? undefined,
      openerWindowId: tabContext.openerWindowId || undefined,
      aiInstanceId: latestContextRef.current.aiInstanceId,
      sessionId: latestContextRef.current.sessionId,
    })

    const unsubscribe = subscribeChatTabMessages((message) => {
      if (message.type !== 'chat_full_sync_context') return
      if (!message.tabId || message.tabId !== tabContext.tabId) return

      if (message.aiInstanceId && message.aiInstanceId !== currentAI?.ai_instance_id) {
        void applyAIContext(message.aiInstanceId)
      }

      if (message.sessionId !== undefined) {
        setTargetSessionId(message.sessionId || null)
      }
    })

    return () => {
      postChatTabMessage({
        type: 'chat_full_closing',
        tabId: tabContext.tabId ?? undefined,
        openerWindowId: tabContext.openerWindowId || undefined,
        aiInstanceId: latestContextRef.current.aiInstanceId,
        sessionId: latestContextRef.current.sessionId,
      })
      unsubscribe()
    }
  }, [tabContext.tabId, tabContext.openerWindowId, applyAIContext])

  useEffect(() => {
    if (!tabContext.tabId) return
    postChatTabMessage({
      type: 'chat_full_context_changed',
      tabId: tabContext.tabId ?? undefined,
      openerWindowId: tabContext.openerWindowId || undefined,
      aiInstanceId: currentAI?.ai_instance_id || null,
      sessionId: sessionId || null,
    })
  }, [tabContext.tabId, tabContext.openerWindowId, currentAI?.ai_instance_id, sessionId])

  const handleClose = useCallback(() => {
    postChatTabMessage({
      type: 'chat_full_closing',
      tabId: tabContext.tabId || undefined,
      openerWindowId: tabContext.openerWindowId || undefined,
      aiInstanceId: currentAI?.ai_instance_id || null,
      sessionId: sessionId || null,
    })

    if (isElectron() && window.kaitDesktop?.windowControls?.close) {
      window.kaitDesktop.windowControls.close()
      return
    }

    window.close()

    setTimeout(() => {
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return
      window.location.href = buildMainStudioUrl()
    }, 120)
  }, [tabContext.tabId, tabContext.openerWindowId, currentAI?.ai_instance_id, sessionId])

  if (bootstrapping) {
    return (
      <div className="flex h-full min-h-0 w-full items-center justify-center bg-ide-bg text-ide-muted">
        Preparing AI Chat workspace...
      </div>
    )
  }

  return (
    <div className="h-full min-h-0 w-full">
      <Suspense
        fallback={
          <div className="flex h-full min-h-0 w-full items-center justify-center bg-ide-bg text-ide-muted">
            Loading AI Chat mode...
          </div>
        }
      >
        <ChatFull onClose={handleClose} initialSessionId={targetSessionId} />
      </Suspense>
    </div>
  )
}

export default ChatFullStandalone
