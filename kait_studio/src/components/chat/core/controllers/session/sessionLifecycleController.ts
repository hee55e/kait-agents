import useStore from '../../../../../stores/useStore'
import { normalizeSessionId, type AiSessionCacheEntry } from '../../helpers/sessionRuntime'
import { filterSessionsForAI } from '../../session/sessionList'
import {
  resolvePinnedSessionSelection,
  type SessionSelectionSnapshot,
} from '../../session/sessionSelectionOwnership'
import {
  normalizeSessionIdText,
  normalizeViewportText,
} from '../../session/sessionTextNormalization'
import type {
  Attachment,
  Session,
  SessionListLoadOptions,
} from '../../types'

interface ActivateSessionParams {
  sessionKey: string
  sessionId: string | null
  source: 'user_select' | 'reconcile' | 'restore' | 'draft_reset' | 'seed_reconcile'
}

export interface AIChangeSessionReconciliationParams {
  state: {
    currentAIId?: string
    isScopedRuntime: boolean
    aiSessionCacheStore: Map<string, AiSessionCacheEntry>
  }
  refs: {
    prevAIIdRef: { current?: string }
    voiceSessionSeedRef: { current: string | null }
    voiceSessionSeedPromiseRef: { current: Promise<string | null> | null }
    sessionSelectionVersionRef: { current: number }
    sessionListCacheByAiRef: { current: Map<string, Session[]> }
    sessionListHasMoreByAiRef: { current: Map<string, boolean> }
    activeSessionKeyRef: { current: string }
  }
  actions: {
    abortSessionHistoryRequests: () => void
    clearVoiceTurnBindings: (sessionKey?: string | null) => void
    setSessions: (sessions: Session[]) => void
    setHasMoreSessions: (hasMore: boolean) => void
    setAttachments: (attachments: Attachment[]) => void
    loadSessions: (options?: SessionListLoadOptions) => Promise<void>
    closeVoiceSessionBoundary: () => void
    activateSession: (params: ActivateSessionParams) => void
    isSessionStreamInFlight: (sessionKey: string) => boolean
    resetSessionRuntimeState: (sessionKey: string) => void
    pruneEmptyAssistantTail: (sessionKey: string) => void
    createDraftSessionKey: () => string
    clearChat: (sessionKey?: string | null) => void
  }
}

/**
 * Reconciles the shared/scoped chat surface when the selected AI changes.
 * Selection, cache, and stream-ownership policy remain in their existing leaf
 * owners; this executor only sequences the already-established transitions.
 */
export function executeAIChangeSessionReconciliation({
  state: { currentAIId, isScopedRuntime, aiSessionCacheStore },
  refs: {
    prevAIIdRef,
    voiceSessionSeedRef,
    voiceSessionSeedPromiseRef,
    sessionSelectionVersionRef,
    sessionListCacheByAiRef,
    sessionListHasMoreByAiRef,
    activeSessionKeyRef,
  },
  actions: {
    abortSessionHistoryRequests,
    clearVoiceTurnBindings,
    setSessions,
    setHasMoreSessions,
    setAttachments,
    loadSessions,
    closeVoiceSessionBoundary,
    activateSession,
    isSessionStreamInFlight,
    resetSessionRuntimeState,
    pruneEmptyAssistantTail,
    createDraftSessionKey,
    clearChat,
  },
}: AIChangeSessionReconciliationParams): void {
  const prevAIId = prevAIIdRef.current

  if (isScopedRuntime) {
    if (currentAIId && currentAIId !== prevAIId) {
      voiceSessionSeedRef.current = null
      voiceSessionSeedPromiseRef.current = null
      sessionSelectionVersionRef.current += 1
      abortSessionHistoryRequests()
      clearVoiceTurnBindings()
      const cachedSessionsForAi = filterSessionsForAI(
        sessionListCacheByAiRef.current.get(currentAIId) || [],
        currentAIId
      )
      setSessions(cachedSessionsForAi)
      setHasMoreSessions(sessionListHasMoreByAiRef.current.get(currentAIId) || false)
      setAttachments([])
    }
    if (currentAIId) {
      const cachedSessionsForAi = filterSessionsForAI(
        sessionListCacheByAiRef.current.get(currentAIId) || [],
        currentAIId
      )
      void loadSessions({ background: cachedSessionsForAi.length > 0 })
    }
    prevAIIdRef.current = currentAIId
    return
  }

  if (!currentAIId && !prevAIId) {
    prevAIIdRef.current = currentAIId
    return
  }

  if (currentAIId) {
    if (currentAIId !== prevAIId) {
      voiceSessionSeedRef.current = null
      voiceSessionSeedPromiseRef.current = null
      sessionSelectionVersionRef.current += 1
      abortSessionHistoryRequests()
      clearVoiceTurnBindings()
      if (prevAIId) {
        const prevSessionKey = activeSessionKeyRef.current
        if (prevSessionKey) {
          const liveStoreState = useStore.getState() as {
            sessionId?: string | null
            chatSubscriptions?: Record<string, { aiInstanceId?: string | null }>
          }
          const prevSessionId = liveStoreState.sessionId ?? null
          const normalizedPrevSessionId = normalizeSessionId(prevSessionKey, prevSessionId)
          const currentAiCachedSelection = aiSessionCacheStore.get(currentAIId)
          const currentAiCachedSessionId = normalizeSessionIdText(
            currentAiCachedSelection?.sessionId
          )
          const activeSubscriptionOwner = normalizeViewportText(
            liveStoreState.chatSubscriptions?.[prevSessionKey]?.aiInstanceId
          )
          const activeSessionAlreadyClaimedByCurrentAI = Boolean(
            normalizeViewportText(currentAiCachedSelection?.sessionKey) === prevSessionKey ||
            (
              Boolean(normalizedPrevSessionId) &&
              currentAiCachedSessionId === normalizedPrevSessionId
            ) ||
            activeSubscriptionOwner === currentAIId
          )
          if (!activeSessionAlreadyClaimedByCurrentAI) {
            closeVoiceSessionBoundary()
            aiSessionCacheStore.set(prevAIId, {
              sessionKey: prevSessionKey,
              sessionId: normalizedPrevSessionId,
            })
          }
        }
      }

      const pinnedSelection = resolvePinnedSessionSelection(
        useStore.getState() as SessionSelectionSnapshot,
        currentAIId
      )

      if (pinnedSelection?.sessionKey) {
        activateSession({
          sessionKey: pinnedSelection.sessionKey,
          sessionId: pinnedSelection.sessionId,
          source: 'restore',
        })
        aiSessionCacheStore.set(currentAIId, {
          sessionKey: pinnedSelection.sessionKey,
          sessionId: pinnedSelection.sessionId,
        })
        if (
          !pinnedSelection.sessionId &&
          !isSessionStreamInFlight(pinnedSelection.sessionKey)
        ) {
          resetSessionRuntimeState(pinnedSelection.sessionKey)
          pruneEmptyAssistantTail(pinnedSelection.sessionKey)
        }
      } else {
        const cached = aiSessionCacheStore.get(currentAIId)
        if (cached?.sessionKey) {
          const targetSessionId = normalizeSessionId(cached.sessionKey, cached.sessionId)
          activateSession({
            sessionKey: cached.sessionKey,
            sessionId: targetSessionId,
            source: 'restore',
          })
          if (!targetSessionId && !isSessionStreamInFlight(cached.sessionKey)) {
            resetSessionRuntimeState(cached.sessionKey)
            pruneEmptyAssistantTail(cached.sessionKey)
          }
        } else {
          const draftKey = createDraftSessionKey()
          activateSession({
            sessionKey: draftKey,
            sessionId: null,
            source: 'draft_reset',
          })
          clearChat(draftKey)
          resetSessionRuntimeState(draftKey)
          aiSessionCacheStore.set(currentAIId, { sessionKey: draftKey, sessionId: null })
        }
      }

      const cachedSessionsForAi = filterSessionsForAI(
        sessionListCacheByAiRef.current.get(currentAIId) || [],
        currentAIId
      )
      setSessions(cachedSessionsForAi)
      setHasMoreSessions(sessionListHasMoreByAiRef.current.get(currentAIId) || false)
      setAttachments([])
    }
    const cachedSessionsForAi = filterSessionsForAI(
      sessionListCacheByAiRef.current.get(currentAIId) || [],
      currentAIId
    )
    void loadSessions({ background: cachedSessionsForAi.length > 0 })
  } else {
    voiceSessionSeedRef.current = null
    voiceSessionSeedPromiseRef.current = null
    sessionSelectionVersionRef.current += 1
    abortSessionHistoryRequests()
    closeVoiceSessionBoundary()
    clearVoiceTurnBindings()
    setSessions([])
    setHasMoreSessions(false)
    const draftKey = createDraftSessionKey()
    activateSession({
      sessionKey: draftKey,
      sessionId: null,
      source: 'draft_reset',
    })
    clearChat(draftKey)
    resetSessionRuntimeState(draftKey)
    setAttachments([])
  }

  prevAIIdRef.current = currentAIId
}
