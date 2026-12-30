import { useCallback, useEffect, type Dispatch, type SetStateAction } from 'react'

import apiClient from '../../../../../api/client'
import type {
  ChatMessage as StoreChatMessage,
  ChatSubscription,
} from '../../../../../stores/chatStore'
import useStore from '../../../../../stores/useStore'
import { selectAIOptimistically } from '../../../../../utils/selectAIOptimistically'
import {
  extractLatestTokenGridFromMessages,
  normalizeTokenGridFromEvent,
  normalizeTokenGridFromUsageEvent,
  type TokenGridState,
} from '../../../utils/tokenGrid'
import {
  normalizeTokenSessionFromLedgerHistory,
  type TokenSessionState,
} from '../../../utils/tokenSession'
import { cancelExecution } from '../../../utils/streamChat'
import {
  beginChatSessionOpenTrace,
  completeChatSessionOpenTrace,
  markChatSessionSelectionCommitted,
  recordChatSessionHistoryLoad,
  recordChatSessionMessagesApplied,
  recordChatSessionPreload,
  recordChatSessionTokenRecovery,
} from '../../../performance/sessionOpenTrace'
import { buildGoalLifecycleProjectionOverrideFromSyncState, type GoalLifecycleProjectionOverride } from '../../../goalLifecycleProjection'
import { toCoreChatMessages } from '../../helpers/checkpointStoreBridge'
import {
  selectStoreLoadingBySessionKey,
  selectStoreMessagesBySessionKey,
  selectStoreSessionMessages,
} from '../../helpers/chatStoreSessionSelectors'
import { isCancelledRequestError } from '../../helpers/constants'
import {
  doesSessionSelectionBelongToAI,
  isSameSessionSelection,
  type SessionSelectionSnapshot,
} from '../../session/sessionSelectionOwnership'
import {
  isHydratableSessionHistoryKey,
  isSyntheticSubscriptionSessionKey,
} from '../../session/sessionKeyIdentity'
import { normalizeSessionIdText } from '../../session/sessionTextNormalization'
import { mergeRecoveredHistoryWithLiveTurn } from '../../session/sessionRecoveredHistoryLiveMerge'
import { hasUncommittedFinalizingProjection } from '../../session/sessionRuntimeDiagnostics'
import {
  extractSessions,
  filterSessionsForAI,
  mergeFetchedSessionsWithCurrent,
  mergeSessionPages,
  sortSessionsPinnedFirst,
  trimFetchedSessionsPage,
} from '../../session/sessionList'
import { collectSessionDeleteAliasScope } from '../../session/sessionDeleteAliasScope'
import { runSessionSelectionFlow } from '../../session/sessionSelectionFlow'
import { scheduleSessionPlanningProjectionRefreshOnLifecycle } from '../../session/sessionPlanningProjectionRefresh'
import { extractGoalContinuationSyncState } from '../../sessionSyncPolicy'
import type {
  Attachment,
  ChatMessage,
  HistoryMessage,
  Session,
  SessionListLoadOptions,
  StreamingPhase,
} from '../../types'

interface SessionControllerAI {
  ai_instance_id?: string
  name?: string
  profile_image_url?: string | null
  cognitive_pipeline?: unknown
  [key: string]: unknown
}

type SessionActivationSource =
  | 'user_select'
  | 'reconcile'
  | 'restore'
  | 'draft_reset'
  | 'seed_reconcile'

interface SessionOpenRequest {
  requestId: number
  sessionKey?: string | null
  sessionId?: string | null
  aiInstanceId?: string | null
  aiName?: string | null
  profileImageUrl?: string | null
}

interface SessionRuntimeState {
  sessionId: string
  activeCount: number
  activeExecutionIds: string[]
  executionSource: 'chat' | 'trigger' | 'delegation' | null
  pendingInputCount: number
  pendingInputRevision: number
  pendingInputInjections: Array<Record<string, unknown>>
  hitlActionability: Record<string, unknown> | null
  hitlResidue: Record<string, unknown> | null
  aiInstanceId?: string
  aiName?: string
  profileImageUrl?: string
}

interface SessionListBridge {
  enableSessionSelector: boolean
  currentAI: SessionControllerAI | null
  sessions: Session[]
  setSessions: Dispatch<SetStateAction<Session[]>>
  loadingState: {
    hasMoreSessions: boolean
    setHasMoreSessions: Dispatch<SetStateAction<boolean>>
    setLoadingSessions: Dispatch<SetStateAction<boolean>>
    setLoadingMoreSessions: Dispatch<SetStateAction<boolean>>
    setRefreshingSessions: Dispatch<SetStateAction<boolean>>
  }
  requestRefs: {
    loadSessionsRequestVersionRef: { current: number }
    visibleSessionsLoadRequestVersionRef: { current: number }
    sessionListRequestsByAiRef: { current: Map<string, Promise<Session[]>> }
    sessionListLoadedCountByAiRef: { current: Map<string, number> }
    sessionListHasMoreByAiRef: { current: Map<string, boolean> }
    loadingMoreSessionsRef: { current: boolean }
    refreshingSessionsRef: { current: boolean }
  }
  sessionListPageSize: number
  sessionListRequestLimit: number
  getSessionListCache: () => Map<string, Session[]>
  readLiveCurrentAIId: () => string | undefined
  syncRuntimeSubscriptionsFromSessionSummaries: (
    sessions: Session[],
    options?: { aiInstanceId?: string | null; preserveExistingStreamingSubscriptions?: boolean }
  ) => void
}

interface SessionHistoryBridge {
  activeSessionKeyRef: { current: string }
  sessionIdRef: { current: string | null }
  historyLoadingBySessionRef: { current: Set<string> }
  coreMessageCacheRef: { current: WeakMap<object, ChatMessage> }
  executionIdBySessionRef: { current: Map<string, string> }
  resolveSessionKey: (sessionKey?: string | null) => string
  isSessionStreamInFlight: (sessionKey?: string | null) => boolean
  hydrateSessionMessagesIfNeeded: (
    sessionId: string,
    options: { targetSessionKey?: string | null; sourceLabel: string; activeExecutionId?: string | null }
  ) => Promise<ChatMessage[] | null>
  invalidateSessionHistoryCache: (sessionKey: string) => void
  loadSessionHistoryMessages: (
    sessionId: string,
    options?: {
      onDiagnostics?: (diagnostics: import('../../../performance/sessionOpenTrace').SessionHistoryLoadDiagnostics) => void
    }
  ) => Promise<ChatMessage[] | null>
  flushPendingStreamBlocksForSession: (sessionKey: string) => void
  shouldPreserveSessionLiveProjection: (sessionKey?: string | null) => boolean
  applySessionMessages: (messages: ChatMessage[], sessionKey: string) => Promise<void>
  pruneEmptyAssistantTail: (sessionKey?: string | null) => void
  writeSessionHistoryCache: (sessionKey: string, messages: ChatMessage[]) => void
  buildChatMessagesFromHistory: (history: HistoryMessage[]) => ChatMessage[]
  recoverSessionHistoryIfMoreComplete: (
    sessionKey: string,
    options?: { allowStreamingLocalAssistant?: boolean }
  ) => Promise<unknown>
  shouldDeferPreloadUntilAfterApply: (sessionKey: string) => boolean
  shouldSkipApplySessionMessages: (sessionKey: string, messages: ChatMessage[]) => boolean
}

interface SessionSelectionBridge {
  enableAutoCloseSidebar: boolean
  isScopedRuntime: boolean
  sessionId: string | null
  chatSubscriptionsRecord: Record<string, ChatSubscription>
  setSessionsOpen: (open: boolean) => void
  setChatLoading: (loading: boolean, sessionKey?: string | null) => void
  setChatMessages: (messages: StoreChatMessage[], sessionKey?: string | null) => void
  clearChat: (sessionKey?: string | null) => void
  setAttachments: Dispatch<SetStateAction<Attachment[]>>
  setSessionId: (sessionId: string | null) => void
  setActiveSessionKey: (sessionKey: string) => void
  sessionSelectionVersionRef: { current: number }
  pendingSelectionAutoScrollRef: { current: string | null }
  abortSessionHistoryRequests: (exceptSessionKey?: string | null) => void
  resetSessionRuntimeState: (sessionKey?: string | null) => void
  closeVoiceSessionBoundary: () => void
  clearVoiceTurnBindings: (sessionKey?: string | null) => void
  activateSession: (params: {
    sessionKey: string
    sessionId: string | null
    source: SessionActivationSource
  }) => void
  createDraftSessionKey: () => string
  tokenSessionBySessionRef: { current: Record<string, TokenSessionState | null> }
  setTokenGridForSession: (sessionKey: string, next: TokenGridState | null) => void
  setTokenSessionForSession: (sessionKey: string, next: TokenSessionState | null) => void
  preloadSegmentTypesIfNeeded: (types: string[]) => void
  unsubscribeChatSession?: (sessionKey: string) => void
  sessionAliasRef: { current: Map<string, string> }
  abortControllersRef: { current: Map<string, AbortController> }
}

interface SessionLifecycleBridge {
  lastSessionSyncEventType: string | null
  lastSessionSyncEventData: unknown
  visibleActiveSessionKey: string
  setGoalLifecycleOverride: Dispatch<SetStateAction<GoalLifecycleProjectionOverride | null>>
  activeGoalContinuationBySessionRef: { current: Record<string, boolean> }
  lastRuntimeActiveCountBySessionRef: { current: Record<string, number> }
  streamingPhaseBySessionRef: { current: Record<string, StreamingPhase> }
  getPlanningProjectionRefreshTimers: () => Record<string, ReturnType<typeof setTimeout>>
  setStreamingPhaseForSession: (sessionKey: string, phase: StreamingPhase) => void
  reconcileSelectedSessionRuntimeState: (
    runtimeState: SessionRuntimeState,
    options: { previousActiveCount?: number; sourceLabel: string }
  ) => Promise<boolean>
}

interface SessionOpenBridge {
  chatSessionOpenRequest: SessionOpenRequest | null
  handledChatSessionOpenRequestIdRef: { current: number }
  aiInstances: SessionControllerAI[]
  applyRequestedSessionOpenAIContext: (ai: SessionControllerAI) => void
}

export interface UseChatSessionControllerParams {
  list: SessionListBridge
  history: SessionHistoryBridge
  selection: SessionSelectionBridge
  lifecycle: SessionLifecycleBridge
  open: SessionOpenBridge
}

export interface UseChatSessionControllerReturn {
  loadSessions: (options?: SessionListLoadOptions) => Promise<void>
  loadMoreSessions: () => Promise<void>
  refreshSessions: () => Promise<void>
  handleSelectSession: (session: Session, options?: { actionLabel?: string | null }) => Promise<void>
  handleNewSession: () => void
  handleDeleteSession: (sessionId: string) => Promise<void>
  handleRenameSession: (sessionId: string, name: string) => Promise<Session | null>
  handleTogglePinSession: (sessionId: string, pinned: boolean) => Promise<Session | null>
}

export function useChatSessionController({
  list,
  history,
  selection,
  lifecycle,
  open,
}: UseChatSessionControllerParams): UseChatSessionControllerReturn {
  const {
    enableSessionSelector,
    currentAI,
    sessions,
    setSessions,
    loadingState: {
      hasMoreSessions,
      setHasMoreSessions,
      setLoadingSessions,
      setLoadingMoreSessions,
      setRefreshingSessions,
    },
    requestRefs: {
      loadSessionsRequestVersionRef,
      visibleSessionsLoadRequestVersionRef,
      sessionListRequestsByAiRef,
      sessionListLoadedCountByAiRef,
      sessionListHasMoreByAiRef,
      loadingMoreSessionsRef,
      refreshingSessionsRef,
    },
    sessionListPageSize,
    sessionListRequestLimit,
    getSessionListCache,
    readLiveCurrentAIId,
    syncRuntimeSubscriptionsFromSessionSummaries,
  } = list
  const {
    activeSessionKeyRef,
    sessionIdRef,
    historyLoadingBySessionRef,
    coreMessageCacheRef,
    executionIdBySessionRef,
    resolveSessionKey,
    isSessionStreamInFlight,
    hydrateSessionMessagesIfNeeded,
    invalidateSessionHistoryCache,
    loadSessionHistoryMessages,
    flushPendingStreamBlocksForSession,
    shouldPreserveSessionLiveProjection,
    applySessionMessages,
    pruneEmptyAssistantTail,
    writeSessionHistoryCache,
    buildChatMessagesFromHistory,
    recoverSessionHistoryIfMoreComplete,
    shouldDeferPreloadUntilAfterApply,
    shouldSkipApplySessionMessages,
  } = history
  const {
    enableAutoCloseSidebar,
    isScopedRuntime,
    sessionId,
    chatSubscriptionsRecord,
    setSessionsOpen,
    setChatLoading,
    setChatMessages,
    clearChat,
    setAttachments,
    setSessionId,
    setActiveSessionKey,
    sessionSelectionVersionRef,
    pendingSelectionAutoScrollRef,
    abortSessionHistoryRequests,
    resetSessionRuntimeState,
    closeVoiceSessionBoundary,
    clearVoiceTurnBindings,
    activateSession,
    createDraftSessionKey,
    tokenSessionBySessionRef,
    setTokenGridForSession,
    setTokenSessionForSession,
    preloadSegmentTypesIfNeeded,
    unsubscribeChatSession,
    sessionAliasRef,
    abortControllersRef,
  } = selection
  const {
    lastSessionSyncEventType,
    lastSessionSyncEventData,
    visibleActiveSessionKey,
    setGoalLifecycleOverride,
    activeGoalContinuationBySessionRef,
    lastRuntimeActiveCountBySessionRef,
    streamingPhaseBySessionRef,
    getPlanningProjectionRefreshTimers,
    setStreamingPhaseForSession,
    reconcileSelectedSessionRuntimeState,
  } = lifecycle
  const {
    chatSessionOpenRequest,
    handledChatSessionOpenRequestIdRef,
    aiInstances,
    applyRequestedSessionOpenAIContext,
  } = open

  const loadSessions = useCallback(async (options: SessionListLoadOptions = {}): Promise<void> => {
    if (!enableSessionSelector) return
    const requestAiInstanceId = currentAI?.ai_instance_id
    if (!requestAiInstanceId) return

    const cachedSessions = filterSessionsForAI(
      getSessionListCache().get(requestAiInstanceId) || [],
      requestAiInstanceId
    )
    const showLoading = options.background !== true && cachedSessions.length === 0
    loadSessionsRequestVersionRef.current += 1
    const requestVersion = loadSessionsRequestVersionRef.current
    if (showLoading) {
      visibleSessionsLoadRequestVersionRef.current = requestVersion
      setLoadingSessions(true)
    }

    let requestPromise = sessionListRequestsByAiRef.current.get(requestAiInstanceId)
    if (!requestPromise) {
      requestPromise = Promise.resolve(
        apiClient.listSessions(requestAiInstanceId, {
          limit: sessionListRequestLimit,
          offset: 0,
          includeDisplayMessageCounts: false,
          includeRuntimeSummary: true,
        })
      ).then((result) => extractSessions(result) as Session[])
      sessionListRequestsByAiRef.current.set(requestAiInstanceId, requestPromise)
    }

    try {
      const fetchedResult = filterSessionsForAI(await requestPromise, requestAiInstanceId)
      const { page: fetched, hasMore } = trimFetchedSessionsPage(
        fetchedResult,
        sessionListPageSize
      )
      const activeAiInstanceId = readLiveCurrentAIId()
      const isLatestRequest = requestVersion === loadSessionsRequestVersionRef.current
      if (!isLatestRequest || activeAiInstanceId !== requestAiInstanceId) return

      sessionListLoadedCountByAiRef.current.set(requestAiInstanceId, fetched.length)
      sessionListHasMoreByAiRef.current.set(requestAiInstanceId, hasMore)
      setHasMoreSessions(hasMore)

      let mergedSessions: Session[] = fetched
      setSessions((prev) => {
        const liveStoreState = useStore.getState() as SessionSelectionSnapshot
        const currentSelectionSnapshot: SessionSelectionSnapshot = isScopedRuntime
          ? {
              activeSessionKey: activeSessionKeyRef.current,
              sessionId: sessionIdRef.current,
              chatSubscriptions: chatSubscriptionsRecord,
            }
          : {
              activeSessionKey: liveStoreState.activeSessionKey,
              sessionId: liveStoreState.sessionId,
              chatSubscriptions: liveStoreState.chatSubscriptions || {},
            }
        const currentId = isScopedRuntime ? (sessionIdRef.current || null) : (liveStoreState.sessionId || null)
        const shouldPreserveCurrentSession =
          isScopedRuntime ||
          doesSessionSelectionBelongToAI(currentSelectionSnapshot, requestAiInstanceId)
        const merged = sortSessionsPinnedFirst(mergeFetchedSessionsWithCurrent(prev, fetched, currentId, {
          preserveCurrentSession: shouldPreserveCurrentSession,
        }))
        getSessionListCache().set(requestAiInstanceId, merged)
        mergedSessions = merged
        return merged
      })
      syncRuntimeSubscriptionsFromSessionSummaries(mergedSessions, {
        aiInstanceId: requestAiInstanceId,
      })
    } catch (error) {
      console.error('Failed to load sessions:', error)
      const activeAiInstanceId = readLiveCurrentAIId()
      const isLatestRequest = requestVersion === loadSessionsRequestVersionRef.current
      if (!isLatestRequest || activeAiInstanceId !== requestAiInstanceId) return
      if (showLoading) {
        setSessions([])
        setHasMoreSessions(false)
        sessionListLoadedCountByAiRef.current.set(requestAiInstanceId, 0)
        sessionListHasMoreByAiRef.current.set(requestAiInstanceId, false)
      }
    } finally {
      if (sessionListRequestsByAiRef.current.get(requestAiInstanceId) === requestPromise) {
        sessionListRequestsByAiRef.current.delete(requestAiInstanceId)
      }
      if (showLoading && visibleSessionsLoadRequestVersionRef.current === requestVersion) {
        setLoadingSessions(false)
      }
    }
  }, [
    currentAI?.ai_instance_id,
    enableSessionSelector,
    isScopedRuntime,
    readLiveCurrentAIId,
    syncRuntimeSubscriptionsFromSessionSummaries,
  ])

  const refreshCurrentSessionHistory = useCallback(async (): Promise<void> => {
    const targetSessionKey = resolveSessionKey(activeSessionKeyRef.current || sessionIdRef.current || '')
    if (!targetSessionKey || !isHydratableSessionHistoryKey(targetSessionKey)) return
    if (isSessionStreamInFlight(targetSessionKey)) {
      // Route through the hydrate gate/merge so completed turns still refresh
      // while the live turn projection stays owned by the active stream.
      await hydrateSessionMessagesIfNeeded(targetSessionKey, {
        targetSessionKey,
        sourceLabel: 'current session history refresh during live stream',
      })
      return
    }
    if (historyLoadingBySessionRef.current.has(targetSessionKey)) return

    historyLoadingBySessionRef.current.add(targetSessionKey)
    try {
      invalidateSessionHistoryCache(targetSessionKey)
      const processedMessages = await loadSessionHistoryMessages(targetSessionKey)
      if (!processedMessages) return

      // A live assistant can begin after this refresh chose the non-streaming path
      // but before durable history resolves. Re-read the store after the await and
      // converge through the same live-tail owner merge instead of applying the
      // stale fetched snapshot over newly streamed tokens.
      const preserveLiveProjectionAfterLoad = shouldPreserveSessionLiveProjection(targetSessionKey)
      let messagesToApply = processedMessages
      let mergedLiveProjection = false
      if (preserveLiveProjectionAfterLoad) {
        flushPendingStreamBlocksForSession(targetSessionKey)
        const latestLocalMessages = toCoreChatMessages(
          selectStoreSessionMessages(useStore.getState(), targetSessionKey),
          coreMessageCacheRef.current
        )
        const mergedMessages = mergeRecoveredHistoryWithLiveTurn(
          latestLocalMessages,
          processedMessages,
          executionIdBySessionRef.current.get(targetSessionKey) || ''
        )
        if (mergedMessages) {
          messagesToApply = mergedMessages
          mergedLiveProjection = true
          if (hasUncommittedFinalizingProjection(mergedMessages)) {
            writeSessionHistoryCache(targetSessionKey, mergedMessages)
          }
        }
      }

      await applySessionMessages(messagesToApply, targetSessionKey)
      if (!mergedLiveProjection) {
        pruneEmptyAssistantTail(targetSessionKey)
      }
    } catch (error) {
      if (!isCancelledRequestError(error)) {
        console.error('[ChatCore] Failed to refresh current session history:', error)
      }
    } finally {
      historyLoadingBySessionRef.current.delete(targetSessionKey)
    }
  }, [
    applySessionMessages,
    flushPendingStreamBlocksForSession,
    hydrateSessionMessagesIfNeeded,
    invalidateSessionHistoryCache,
    isSessionStreamInFlight,
    loadSessionHistoryMessages,
    pruneEmptyAssistantTail,
    resolveSessionKey,
    shouldPreserveSessionLiveProjection,
    writeSessionHistoryCache,
  ])

  const refreshSessions = useCallback(async (): Promise<void> => {
    if (refreshingSessionsRef.current) return
    refreshingSessionsRef.current = true
    setRefreshingSessions(true)
    try {
      await Promise.all([
        loadSessions({ background: true }),
        refreshCurrentSessionHistory(),
      ])
    } finally {
      refreshingSessionsRef.current = false
      setRefreshingSessions(false)
    }
  }, [loadSessions, refreshCurrentSessionHistory])

  const loadMoreSessions = useCallback(async (): Promise<void> => {
    if (!enableSessionSelector) return
    const requestAiInstanceId = currentAI?.ai_instance_id
    if (!requestAiInstanceId || !hasMoreSessions || loadingMoreSessionsRef.current) return

    loadingMoreSessionsRef.current = true
    setLoadingMoreSessions(true)

    const offset = sessionListLoadedCountByAiRef.current.get(requestAiInstanceId)
      ?? filterSessionsForAI(
        getSessionListCache().get(requestAiInstanceId) || [],
        requestAiInstanceId
      ).length

    try {
      const result = await apiClient.listSessions(requestAiInstanceId, {
        limit: sessionListRequestLimit,
        offset,
        includeDisplayMessageCounts: false,
        includeRuntimeSummary: true,
      })
      const fetchedResult = filterSessionsForAI(extractSessions(result) as Session[], requestAiInstanceId)
      const { page: nextPage, hasMore } = trimFetchedSessionsPage(
        fetchedResult,
        sessionListPageSize
      )
      const activeAiInstanceId = readLiveCurrentAIId()
      if (activeAiInstanceId !== requestAiInstanceId) return

      sessionListLoadedCountByAiRef.current.set(requestAiInstanceId, offset + nextPage.length)
      sessionListHasMoreByAiRef.current.set(requestAiInstanceId, hasMore)
      setHasMoreSessions(hasMore)

      let mergedSessions: Session[] = []
      setSessions((prev) => {
        const merged = sortSessionsPinnedFirst(mergeSessionPages(prev, nextPage))
        getSessionListCache().set(requestAiInstanceId, merged)
        mergedSessions = merged
        return merged
      })
      syncRuntimeSubscriptionsFromSessionSummaries(mergedSessions, {
        aiInstanceId: requestAiInstanceId,
      })
    } catch (error) {
      console.error('Failed to load more sessions:', error)
    } finally {
      loadingMoreSessionsRef.current = false
      setLoadingMoreSessions(false)
    }
  }, [
    currentAI?.ai_instance_id,
    enableSessionSelector,
    hasMoreSessions,
    readLiveCurrentAIId,
    syncRuntimeSubscriptionsFromSessionSummaries,
  ])

  const handleSelectSession = useCallback(
    async (session: Session, options?: { actionLabel?: string | null }): Promise<void> => {
      const traceSessionKey = typeof session?.session_id === 'string' ? session.session_id.trim() : ''
      if (
        isSameSessionSelection(
          {
            sessionKey: activeSessionKeyRef.current,
            sessionId: useStore.getState().sessionId,
          },
          { sessionKey: traceSessionKey, sessionId: traceSessionKey }
        ) &&
        isSessionStreamInFlight(traceSessionKey)
      ) {
        if (enableAutoCloseSidebar) setSessionsOpen(false)
        return
      }
      const traceActionLabel = typeof options?.actionLabel === 'string' ? options.actionLabel : null
      if (traceSessionKey) {
        beginChatSessionOpenTrace(traceSessionKey, traceActionLabel || 'session_select')
      }
      try {
        await runSessionSelectionFlow({
          session,
          enableAutoCloseSidebar,
          setSessionsOpen,
          historyLoadingBySession: historyLoadingBySessionRef.current,
          bumpSelectionVersion: () => {
            sessionSelectionVersionRef.current += 1
          },
          abortSessionHistoryRequests,
          shouldPreserveSessionLiveProjection,
          hasSessionBucketState: (sessionKey) => {
            const state = useStore.getState()
            return (
              selectStoreMessagesBySessionKey(state, sessionKey).length > 0 ||
              selectStoreLoadingBySessionKey(state, sessionKey) ||
              (state.pendingMessagesBySession?.[sessionKey] || []).length > 0
            )
          },
          setChatLoading,
          pruneEmptyAssistantTail,
          getActiveSessionKey: () => activeSessionKeyRef.current,
          resetSessionRuntimeState,
          cancelVoiceSessionSwitch: closeVoiceSessionBoundary,
          clearVoiceTurnBindings,
          activateSession,
          getStoreMessagesBySessionKey: (sessionKey) =>
            toCoreChatMessages(
              selectStoreSessionMessages(useStore.getState(), sessionKey),
              coreMessageCacheRef.current
            ),
          extractLatestTokenGridFromMessages,
          tokenSessionBySession: tokenSessionBySessionRef.current,
          setTokenGridForSession,
          setTokenSessionForSession,
          loadSessionHistoryMessages,
          fetchSessionHistory: async (sessionId) =>
            (await apiClient.getSessionHistory(sessionId)) as unknown as HistoryMessage[],
          buildChatMessagesFromHistory,
          writeSessionHistoryCache,
          preloadSegmentTypes: preloadSegmentTypesIfNeeded,
          applySessionMessages,
          fetchSessionTokenLedger: (sessionId) => apiClient.getSessionTokenLedger(sessionId, 1),
          normalizeTokenGridFromEvent,
          normalizeTokenGridFromUsageEvent,
          normalizeTokenSessionFromLedgerHistory,
          isCancelledRequestError,
          onSelectionCommitted: (sessionKey) => {
            markChatSessionSelectionCommitted(sessionKey)
          },
          onHistoryResolved: (sessionKey, diagnostics) => {
            recordChatSessionHistoryLoad(sessionKey, diagnostics)
          },
          onPreloadComplete: (sessionKey, durationMs) => {
            recordChatSessionPreload(sessionKey, durationMs)
          },
          onMessagesApplied: (sessionKey, params) => {
            recordChatSessionMessagesApplied(sessionKey, params)
          },
          onTokenRecoveryComplete: (sessionKey, durationMs) => {
            recordChatSessionTokenRecovery(sessionKey, durationMs)
          },
          shouldDeferPreloadUntilAfterApply,
          shouldSkipApplySessionMessages,
          shouldApplyRecoveredTokens: (sessionKey) => {
            return resolveSessionKey(activeSessionKeyRef.current || '') === resolveSessionKey(sessionKey)
          },
          onComplete: (sessionKey) => {
            completeChatSessionOpenTrace(sessionKey, 'ready')
          },
          onCancelled: (sessionKey) => {
            completeChatSessionOpenTrace(sessionKey, 'cancelled')
          },
          onError: (sessionKey, error) => {
            const message = error instanceof Error ? error.message : String(error)
            completeChatSessionOpenTrace(sessionKey, 'error', message)
          },
        })
        // The selection flow keeps live-stream sessions on their local live
        // projection without fetching durable history. Recover completed turns
        // in the background; the hydrate gate/merge protects the live turn.
        const streamingSelectedSessionKey = resolveSessionKey(session.session_id)
        if (
          streamingSelectedSessionKey &&
          isHydratableSessionHistoryKey(streamingSelectedSessionKey) &&
          shouldPreserveSessionLiveProjection(streamingSelectedSessionKey)
        ) {
          void hydrateSessionMessagesIfNeeded(session.session_id, {
            targetSessionKey: streamingSelectedSessionKey,
            sourceLabel: 'streaming session select durable history',
          })
        }
      } catch (error) {
        if (traceSessionKey) {
          const message = error instanceof Error ? error.message : String(error)
          completeChatSessionOpenTrace(traceSessionKey, 'error', message)
        }
        throw error
      } finally {
        const pendingSelectionKey = pendingSelectionAutoScrollRef.current
        if (pendingSelectionKey === session.session_id) {
          const resolvedPendingSelectionKey = resolveSessionKey(pendingSelectionKey)
          const resolvedActiveSessionKey = resolveSessionKey(activeSessionKeyRef.current || '')
          if (resolvedPendingSelectionKey !== resolvedActiveSessionKey) {
            pendingSelectionAutoScrollRef.current = null
          }
        }
      }
    },
    [
      abortSessionHistoryRequests,
      buildChatMessagesFromHistory,
      closeVoiceSessionBoundary,
      clearVoiceTurnBindings,
      hydrateSessionMessagesIfNeeded,
      loadSessionHistoryMessages,
      pruneEmptyAssistantTail,
      shouldPreserveSessionLiveProjection,
      resetSessionRuntimeState,
      setChatLoading,
      setChatMessages,
      activateSession,
      setTokenSessionForSession,
      setTokenGridForSession,
      shouldDeferPreloadUntilAfterApply,
      shouldSkipApplySessionMessages,
      applySessionMessages,
      writeSessionHistoryCache,
      enableAutoCloseSidebar,
      setSessionsOpen,
      resolveSessionKey,
    ]
  )

  useEffect(() => {
    const goalState = extractGoalContinuationSyncState(lastSessionSyncEventType, lastSessionSyncEventData)
    if (!goalState) return undefined
    const targetSessionKey = resolveSessionKey(goalState.sessionId)
    const currentSessionKey = resolveSessionKey(sessionId || activeSessionKeyRef.current || '')
    if (!targetSessionKey || !currentSessionKey || targetSessionKey !== currentSessionKey) return undefined

    setGoalLifecycleOverride(buildGoalLifecycleProjectionOverrideFromSyncState({
      status: goalState.status,
      active: goalState.active,
      goalId: goalState.goalId,
      reason: goalState.reason,
    }))

    scheduleSessionPlanningProjectionRefreshOnLifecycle({
      sessionKey: targetSessionKey,
      timers: getPlanningProjectionRefreshTimers(),
      resolveSessionKey,
      getSessionPlanningProjection: (key) => apiClient.getSessionPlanningProjection(key),
      setSessionPlanningProjection: (key, projection) => {
        useStore.getState().setSessionPlanningProjection?.(key, projection)
      },
      onError: (error) => {
        if (process.env.NODE_ENV === 'development') {
          console.debug('[ChatCore] Failed to refresh planning projection on goal lifecycle:', error)
        }
      },
    })

    if (goalState.active) {
      activeGoalContinuationBySessionRef.current[targetSessionKey] = true
      const applyActiveGoalContinuationProjection = (): void => {
        if (!activeGoalContinuationBySessionRef.current[targetSessionKey]) return
        setChatLoading(true, targetSessionKey)
        const currentPhase = streamingPhaseBySessionRef.current[targetSessionKey]
        if (!currentPhase || currentPhase.phase === 'idle') {
          setStreamingPhaseForSession(targetSessionKey, {
            phase: 'connecting',
            toolName: null,
            processorName: goalState.cycleIndex !== null
              ? `Goal continuation cycle ${goalState.cycleIndex}`
              : 'Goal continuation',
            step: null,
            startTime: Date.now(),
          })
        }
      }
      applyActiveGoalContinuationProjection()
      const reassertTimer = window.setTimeout(applyActiveGoalContinuationProjection, 75)
      if (goalState.executionId) {
        void reconcileSelectedSessionRuntimeState(
          {
            sessionId: goalState.sessionId,
            activeCount: 1,
            activeExecutionIds: [goalState.executionId],
            executionSource: 'chat',
            pendingInputCount: 0,
            pendingInputRevision: 0,
            pendingInputInjections: [],
            hitlActionability: null,
            hitlResidue: null,
            ...(goalState.aiInstanceId ? { aiInstanceId: goalState.aiInstanceId } : {}),
            ...(goalState.aiName ? { aiName: goalState.aiName } : {}),
            ...(goalState.profileImageUrl ? { profileImageUrl: goalState.profileImageUrl } : {}),
          },
          {
            sourceLabel: 'goal_continuation_state_update',
          }
        )
      }
      // Goal continuation turns are opened by the backend after terminal persistence.
      // Pull persisted turn-start evidence on scheduled/running lifecycle updates so
      // the continuation request is visible even before token stream attachment starts.
      void recoverSessionHistoryIfMoreComplete(targetSessionKey, {
        allowStreamingLocalAssistant: true,
      })
      return () => {
        window.clearTimeout(reassertTimer)
      }
    }

    activeGoalContinuationBySessionRef.current[targetSessionKey] = false
    void (async () => {
      await recoverSessionHistoryIfMoreComplete(targetSessionKey, {
        allowStreamingLocalAssistant: true,
      })
      if ((lastRuntimeActiveCountBySessionRef.current[targetSessionKey] || 0) <= 0) {
        setChatLoading(false, targetSessionKey)
        const currentPhase = streamingPhaseBySessionRef.current[targetSessionKey]
        if (currentPhase && currentPhase.phase !== 'idle') {
          setStreamingPhaseForSession(targetSessionKey, {
            phase: 'idle',
            toolName: null,
            processorName: null,
            step: null,
            startTime: null,
          })
        }
      }
    })()
    return undefined
  }, [
    lastSessionSyncEventType,
    lastSessionSyncEventData,
    recoverSessionHistoryIfMoreComplete,
    reconcileSelectedSessionRuntimeState,
    resolveSessionKey,
    sessionId,
    setChatLoading,
    setStreamingPhaseForSession,
  ])

  useEffect(() => {
    setGoalLifecycleOverride(null)
  }, [visibleActiveSessionKey])

  useEffect(() => {
    if (!enableSessionSelector) return
    if (isScopedRuntime) return
    if (!chatSessionOpenRequest) return
    if (handledChatSessionOpenRequestIdRef.current === chatSessionOpenRequest.requestId) return
    handledChatSessionOpenRequestIdRef.current = chatSessionOpenRequest.requestId

    const requestedSessionKey = typeof chatSessionOpenRequest.sessionKey === 'string'
      ? chatSessionOpenRequest.sessionKey.trim()
      : ''
    const requestedSessionId = normalizeSessionIdText(chatSessionOpenRequest.sessionId)
    const requestedAiInstanceId = typeof chatSessionOpenRequest.aiInstanceId === 'string'
      ? chatSessionOpenRequest.aiInstanceId.trim()
      : ''
    const requestedAiName = typeof chatSessionOpenRequest.aiName === 'string'
      ? chatSessionOpenRequest.aiName.trim()
      : ''
    const requestedProfileImageUrl = typeof chatSessionOpenRequest.profileImageUrl === 'string'
      ? chatSessionOpenRequest.profileImageUrl.trim()
      : ''
    const resolvedRequestedSessionKey =
      requestedSessionId && isSyntheticSubscriptionSessionKey(requestedSessionKey)
        ? requestedSessionId
        : requestedSessionKey
    if (!resolvedRequestedSessionKey) return

    if (
      isSameSessionSelection(
        {
          sessionKey: activeSessionKeyRef.current,
          sessionId: useStore.getState().sessionId,
        },
        {
          sessionKey: resolvedRequestedSessionKey,
          sessionId: requestedSessionId,
        }
      ) &&
      isSessionStreamInFlight(activeSessionKeyRef.current || resolvedRequestedSessionKey)
    ) {
      return
    }

    if (requestedAiInstanceId) {
      void selectAIOptimistically({
        currentAIId: currentAI?.ai_instance_id ?? null,
        targetAI: {
          ...(Array.isArray(aiInstances)
            ? (aiInstances.find((ai) => ai?.ai_instance_id === requestedAiInstanceId) || {})
            : {}),
          ai_instance_id: requestedAiInstanceId,
          name: requestedAiName || undefined,
          profile_image_url: requestedProfileImageUrl || undefined,
        },
        applyAI: applyRequestedSessionOpenAIContext,
        hydrateAI: (aiInstanceId) => apiClient.getAIInstance(aiInstanceId),
        readCurrentAIId: () => (useStore.getState().currentAI as { ai_instance_id?: string | null } | null)?.ai_instance_id ?? null,
      })
    }

    const matchedPersistedSession =
      requestedSessionId && resolvedRequestedSessionKey === requestedSessionId
        ? sessions.find((session) => session.session_id === requestedSessionId) || null
        : null

    if (matchedPersistedSession) {
      void handleSelectSession(matchedPersistedSession, { actionLabel: 'persisted_session_match' })
      return
    }

    activateSession({
      sessionKey: resolvedRequestedSessionKey,
      sessionId: requestedSessionId,
      source: 'restore',
    })

    if (
      requestedSessionId &&
      isHydratableSessionHistoryKey(requestedSessionId)
    ) {
      // Hydrate even while a live stream is attached: the hydrate gate/merge
      // recovers completed turns without disturbing the live turn projection.
      void hydrateSessionMessagesIfNeeded(requestedSessionId, {
        targetSessionKey: resolvedRequestedSessionKey,
        sourceLabel: 'externally requested session open',
      })
    }
  }, [
    activateSession,
    chatSessionOpenRequest,
    enableSessionSelector,
    handleSelectSession,
    hydrateSessionMessagesIfNeeded,
    isScopedRuntime,
    isSessionStreamInFlight,
    sessions,
    aiInstances,
    applyRequestedSessionOpenAIContext,
    currentAI?.ai_instance_id,
  ])

  const handleNewSession = useCallback((): void => {
    if (enableAutoCloseSidebar) {
      setSessionsOpen(false)
    }
    sessionSelectionVersionRef.current += 1
    abortSessionHistoryRequests()
    clearVoiceTurnBindings()
    const previousSessionKey = activeSessionKeyRef.current || resolveSessionKey()
    if (previousSessionKey) {
      if (!isSessionStreamInFlight(previousSessionKey)) {
        resetSessionRuntimeState(previousSessionKey)
      }
    }
    closeVoiceSessionBoundary()

    const draftKey = createDraftSessionKey()
    activateSession({
      sessionKey: draftKey,
      sessionId: null,
      source: 'draft_reset',
    })
    clearChat(draftKey)
    resetSessionRuntimeState(draftKey)
    setAttachments([])
  }, [
    clearChat,
    setSessionId,
    setActiveSessionKey,
    createDraftSessionKey,
    enableAutoCloseSidebar,
    abortSessionHistoryRequests,
    clearVoiceTurnBindings,
    resolveSessionKey,
    isSessionStreamInFlight,
    resetSessionRuntimeState,
    closeVoiceSessionBoundary,
  ])

  const handleDeleteSession = useCallback(
    async (targetSessionId: string): Promise<void> => {
      const normalizedTargetSessionId =
        typeof targetSessionId === 'string' ? targetSessionId.trim() : ''
      if (!normalizedTargetSessionId) return

      const targetSessionKey = resolveSessionKey(normalizedTargetSessionId)
      const { runtimeKeys, aliasKeysToDelete } = collectSessionDeleteAliasScope(
        sessionAliasRef.current,
        normalizedTargetSessionId,
        targetSessionKey,
      )

      const executionIdsToCancel = new Set<string>()
      runtimeKeys.forEach((key) => {
        const executionId = executionIdBySessionRef.current.get(key)
        if (executionId) executionIdsToCancel.add(executionId)
      })

      if (executionIdsToCancel.size > 0) {
        await Promise.allSettled(
          Array.from(executionIdsToCancel).map((executionId) => cancelExecution(executionId))
        )
      }

      runtimeKeys.forEach((key) => {
        const controller = abortControllersRef.current.get(key)
        if (!controller) return
        try {
          controller.abort()
        } catch {
          // Ignore abort errors
        }
      })

      runtimeKeys.forEach((key) => {
        resetSessionRuntimeState(key)
        clearChat(key)
        unsubscribeChatSession?.(key)
      })

      aliasKeysToDelete.forEach((aliasKey) => {
        sessionAliasRef.current.delete(aliasKey)
      })

      try {
        await apiClient.deleteSession(normalizedTargetSessionId)
        setSessions((prev) => {
          const next = prev.filter((session) => session.session_id !== normalizedTargetSessionId)
          const liveAiInstanceId = readLiveCurrentAIId()
          if (liveAiInstanceId) {
            getSessionListCache().set(liveAiInstanceId, next)
          }
          return next
        })
        if (normalizedTargetSessionId === sessionId) {
          sessionSelectionVersionRef.current += 1
          abortSessionHistoryRequests()
          closeVoiceSessionBoundary()
          clearVoiceTurnBindings()
          const draftKey = createDraftSessionKey()
          activateSession({
            sessionKey: draftKey,
            sessionId: null,
            source: 'draft_reset',
          })
        }
        loadSessions({ background: true })
      } catch (error) {
        console.error('Session delete failed:', error)
      }
    },
    [
      sessionId,
      unsubscribeChatSession,
      abortSessionHistoryRequests,
      closeVoiceSessionBoundary,
      clearVoiceTurnBindings,
      clearChat,
      loadSessions,
      setSessionId,
      setActiveSessionKey,
      createDraftSessionKey,
      resolveSessionKey,
      resetSessionRuntimeState,
    ]
  )

  const handleRenameSession = useCallback(
    async (targetSessionId: string, nextName: string): Promise<Session | null> => {
      const normalizedTargetSessionId =
        typeof targetSessionId === 'string' ? targetSessionId.trim() : ''
      const trimmedName = typeof nextName === 'string' ? nextName.trim() : ''

      if (!normalizedTargetSessionId || !trimmedName) return null

      const updated = await apiClient.updateSession(normalizedTargetSessionId, { name: trimmedName })
      const normalizedUpdated = updated as Session

      setSessions((prev) => {
        const next = prev.map((session) => {
          if (session.session_id !== normalizedTargetSessionId) return session
          return {
            ...session,
            ...normalizedUpdated,
            name: typeof normalizedUpdated.name === 'string' ? normalizedUpdated.name : trimmedName,
          }
        })
        const targetAiInstanceId =
          (typeof normalizedUpdated.ai_instance_id === 'string' ? normalizedUpdated.ai_instance_id : '') || readLiveCurrentAIId()
        if (targetAiInstanceId) {
          getSessionListCache().set(targetAiInstanceId, next)
        }
        return next
      })

      return normalizedUpdated
    },
    [setSessions]
  )

  const handleTogglePinSession = useCallback(
    async (targetSessionId: string, pinned: boolean): Promise<Session | null> => {
      const normalizedTargetSessionId =
        typeof targetSessionId === 'string' ? targetSessionId.trim() : ''
      if (!normalizedTargetSessionId) return null

      const updated = await apiClient.updateSession(normalizedTargetSessionId, { is_pinned: pinned })
      const normalizedUpdated = updated as Session

      setSessions((prev) => {
        const next = sortSessionsPinnedFirst(prev.map((session) => {
          if (session.session_id !== normalizedTargetSessionId) return session
          return {
            ...session,
            ...normalizedUpdated,
            is_pinned: typeof normalizedUpdated.is_pinned === 'boolean' ? normalizedUpdated.is_pinned : pinned,
          }
        }))
        const targetAiInstanceId =
          (typeof normalizedUpdated.ai_instance_id === 'string' ? normalizedUpdated.ai_instance_id : '') || readLiveCurrentAIId()
        if (targetAiInstanceId) {
          getSessionListCache().set(targetAiInstanceId, next)
        }
        return next
      })

      return normalizedUpdated
    },
    [setSessions]
  )

  return {
    loadSessions,
    loadMoreSessions,
    refreshSessions,
    handleSelectSession,
    handleNewSession,
    handleDeleteSession,
    handleRenameSession,
    handleTogglePinSession,
  }
}

export default useChatSessionController
