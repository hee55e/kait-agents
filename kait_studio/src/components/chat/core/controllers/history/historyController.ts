import apiClient from '../../../../../api/client'
import { DEFAULT_SESSION_HISTORY_PAGE_LIMIT } from '../../../../../api/conversationCorpus.contract'
import type { ChatStore } from '../../../../../stores/chatStore'
import { usePerformanceStore } from '../../../../../stores/performanceStore'
import useStore from '../../../../../stores/useStore'
import type { SessionHistoryLoadDiagnostics } from '../../../performance/sessionOpenTrace'
import { isCancelledRequestError } from '../../helpers/constants'
import {
  toCoreChatMessages,
  toStoreChatMessages,
} from '../../helpers/checkpointStoreBridge'
import {
  selectStoreMessagesBySessionKey,
  selectStoreSessionMessages,
} from '../../helpers/chatStoreSessionSelectors'
import { resolvePrependScrollRestoration } from '../../helpers/scrollStability'
import { isHydratableSessionHistoryKey } from '../../session/sessionKeyIdentity'
import { loadSessionHistoryMessages as loadSessionHistoryMessagesRaw } from '../../session/sessionHistoryLoader'
import {
  mergeOlderSessionHistoryMessages,
  resolveOldestSessionHistoryMessageOrder,
} from '../../session/sessionHistoryMerge'
import {
  hasMoreOlderHistoryFromPageState,
  markOlderHistoryLoadingComplete,
  markOlderHistoryRequestStarted,
  resolveOlderHistoryLoadState,
  resolveOlderHistoryPageResultStateFromPage,
  type SessionHistoryOlderPageStateStore,
} from '../../session/sessionOlderHistoryPageState'
import {
  shouldDeferSessionPreloadUntilAfterApply,
  shouldSkipSessionMessagesApply,
} from '../../session/sessionMessageApplyPolicy'
import { shouldApplyRecoveredHistory } from '../../session/sessionRecoveredHistoryApplyGate'
import { mergeRecoveredHistoryWithLiveTurn } from '../../session/sessionRecoveredHistoryLiveMerge'
import {
  hasIncompleteTerminalProjectionWithEqualRecoveredText,
  hasUncommittedFinalizingProjection,
  hasUnstableLocalHistoryProjection,
  mergeLocalRuntimeErrorsIntoRecoveredHistory,
} from '../../session/sessionRuntimeDiagnostics'
import { getSteeringAttemptId } from '../../streaming/inputInjectionPayload'
import type { ChatMessage, HistoryMessage } from '../../types'

interface SharedHistoryRefs {
  coreMessageCacheRef: { current: WeakMap<object, ChatMessage> }
}

export interface LoadSessionHistoryMessagesParams {
  sessionKey: string
  options?: {
    onDiagnostics?: (diagnostics: SessionHistoryLoadDiagnostics) => void
  }
  refs: SharedHistoryRefs & {
    historyAbortControllerBySessionRef: { current: Map<string, AbortController> }
  }
  actions: {
    readSessionHistoryCache: (sessionKey: string) => ChatMessage[] | null
    writeSessionHistoryCache: (sessionKey: string, messages: ChatMessage[]) => void
    abortSessionHistoryRequest: (sessionKey: string) => void
    buildChatMessagesFromHistory: (history: HistoryMessage[]) => ChatMessage[]
    markOlderHistoryExhaustedIfInitialWindowStartsAtFirstMessage: (
      sessionKey: string,
      messages: ChatMessage[]
    ) => void
  }
}

export async function executeLoadSessionHistoryMessages({
  sessionKey,
  options,
  refs: { historyAbortControllerBySessionRef, coreMessageCacheRef },
  actions: {
    readSessionHistoryCache,
    writeSessionHistoryCache,
    abortSessionHistoryRequest,
    buildChatMessagesFromHistory,
    markOlderHistoryExhaustedIfInitialWindowStartsAtFirstMessage,
  },
}: LoadSessionHistoryMessagesParams): Promise<ChatMessage[] | null> {
  const messages = await loadSessionHistoryMessagesRaw({
    sessionKey,
    readSessionHistoryCache,
    writeSessionHistoryCache,
    abortSessionHistoryRequest,
    historyAbortControllers: historyAbortControllerBySessionRef.current,
    fetchSessionHistory: async (key: string, signal?: AbortSignal) => {
      const history = await apiClient.getSessionHistory(key, signal)
      if (!signal?.aborted) {
        void apiClient.getSessionPlanningProjection(key)
          .then((response) => {
            useStore.getState().setSessionPlanningProjection?.(key, response.planning_projection)
          })
          .catch((error) => {
            if (process.env.NODE_ENV === 'development') {
              console.debug('[ChatCore] Failed to hydrate session planning projection:', error)
            }
          })
      }
      return history as unknown as HistoryMessage[]
    },
    getLocalMessages: (key: string) => toCoreChatMessages(
      selectStoreMessagesBySessionKey(useStore.getState(), key),
      coreMessageCacheRef.current
    ),
    buildChatMessagesFromHistory,
    isCancelledRequestError,
    onDiagnostics: options?.onDiagnostics,
  })
  if (messages) {
    markOlderHistoryExhaustedIfInitialWindowStartsAtFirstMessage(sessionKey, messages)
  }
  return messages
}

export interface RestoreOlderHistoryScrollParams {
  container: HTMLDivElement
  previousScrollHeight: number
  previousScrollTop: number
  sessionKey: string
  refs: {
    scrollContainerRef: { current: HTMLDivElement | null }
    activeSessionKeyRef: { current: string }
    lastObservedScrollTopRef: { current: number | null }
  }
  actions: {
    beginOlderHistoryScrollPreservation: (sessionKey: string, holdMs?: number) => void
    resolveSessionKey: (sessionKey?: string | null) => string
    syncScrollToLatestVisibility: (container: HTMLDivElement) => void
    markProgrammaticScroll: (holdMs?: number) => void
  }
}

export function executeRestoreOlderHistoryScroll({
  container,
  previousScrollHeight,
  previousScrollTop,
  sessionKey,
  refs: { scrollContainerRef, activeSessionKeyRef, lastObservedScrollTopRef },
  actions: {
    beginOlderHistoryScrollPreservation,
    resolveSessionKey,
    syncScrollToLatestVisibility,
    markProgrammaticScroll,
  },
}: RestoreOlderHistoryScrollParams): void {
  beginOlderHistoryScrollPreservation(sessionKey, 1600)
  requestAnimationFrame(() => {
    requestAnimationFrame(() => {
      if (scrollContainerRef.current !== container) return
      const activeKey = resolveSessionKey(activeSessionKeyRef.current || '')
      if (activeKey && activeKey !== resolveSessionKey(sessionKey)) return
      beginOlderHistoryScrollPreservation(sessionKey, 900)
      const scrollRestoration = resolvePrependScrollRestoration({
        nextScrollHeight: container.scrollHeight,
        previousScrollHeight,
        previousScrollTop,
      })
      if (scrollRestoration.restoredScrollTop === null) {
        syncScrollToLatestVisibility(container)
        return
      }
      const { restoredScrollTop } = scrollRestoration
      markProgrammaticScroll(240)
      lastObservedScrollTopRef.current = restoredScrollTop
      container.scrollTop = restoredScrollTop
      syncScrollToLatestVisibility(container)
    })
  })
}

export interface LoadOlderSessionHistoryParams {
  container?: HTMLDivElement | null
  state: {
    activeSessionKey: string
    sessionId: string | null
  }
  refs: SharedHistoryRefs & {
    scrollContainerRef: { current: HTMLDivElement | null }
    activeSessionKeyRef: { current: string }
    olderHistoryPageStateBySessionRef: { current: SessionHistoryOlderPageStateStore }
    olderHistoryAbortControllerBySessionRef: { current: Map<string, AbortController> }
  }
  actions: {
    resolveSessionKey: (sessionKey?: string | null) => string
    beginOlderHistoryScrollPreservation: (sessionKey: string, holdMs?: number) => void
    syncScrollToLatestVisibility: (container: HTMLDivElement) => void
    bumpOlderHistoryAvailabilityVersion: () => void
    abortOlderSessionHistoryRequest: (sessionKey: string) => void
    setLoadingOlderSessionHistory: (loading: boolean) => void
    buildChatMessagesFromHistory: (history: HistoryMessage[]) => ChatMessage[]
    setScrollToLatestVisibility: (visible: boolean) => void
    writeSessionHistoryCache: (sessionKey: string, messages: ChatMessage[]) => void
    setChatMessages: ChatStore['setChatMessages']
    restoreScrollPositionAfterOlderHistoryPrepend: (
      container: HTMLDivElement,
      previousScrollHeight: number,
      previousScrollTop: number,
      sessionKey: string
    ) => void
  }
}

export async function executeLoadOlderSessionHistory({
  container,
  state: { activeSessionKey, sessionId },
  refs: {
    scrollContainerRef,
    activeSessionKeyRef,
    coreMessageCacheRef,
    olderHistoryPageStateBySessionRef,
    olderHistoryAbortControllerBySessionRef,
  },
  actions: {
    resolveSessionKey,
    beginOlderHistoryScrollPreservation,
    syncScrollToLatestVisibility,
    bumpOlderHistoryAvailabilityVersion,
    abortOlderSessionHistoryRequest,
    setLoadingOlderSessionHistory,
    buildChatMessagesFromHistory,
    setScrollToLatestVisibility,
    writeSessionHistoryCache,
    setChatMessages,
    restoreScrollPositionAfterOlderHistoryPrepend,
  },
}: LoadOlderSessionHistoryParams): Promise<void> {
  const targetContainer = container || scrollContainerRef.current
  if (!targetContainer) return

  const targetSessionKey = resolveSessionKey(activeSessionKeyRef.current || activeSessionKey || sessionId || '')
  if (!targetSessionKey || !isHydratableSessionHistoryKey(targetSessionKey)) return

  const localMessages = toCoreChatMessages(
    selectStoreMessagesBySessionKey(useStore.getState(), targetSessionKey),
    coreMessageCacheRef.current
  )
  if (localMessages.length === 0) return

  const localOldestMessageOrder = resolveOldestSessionHistoryMessageOrder(localMessages)
  if (localOldestMessageOrder === null) return

  const loadState = resolveOlderHistoryLoadState(
    olderHistoryPageStateBySessionRef.current,
    targetSessionKey,
    localOldestMessageOrder,
  )
  if (loadState.status === 'blocked') return

  const { beforeMessageOrder } = loadState
  beginOlderHistoryScrollPreservation(targetSessionKey, 1800)
  syncScrollToLatestVisibility(targetContainer)
  if (loadState.status === 'exhausted') {
    olderHistoryPageStateBySessionRef.current.set(targetSessionKey, loadState.pageState)
    bumpOlderHistoryAvailabilityVersion()
    return
  }

  abortOlderSessionHistoryRequest(targetSessionKey)
  const controller = new AbortController()
  olderHistoryAbortControllerBySessionRef.current.set(targetSessionKey, controller)
  markOlderHistoryRequestStarted(
    olderHistoryPageStateBySessionRef.current,
    targetSessionKey,
    loadState.pageState,
    beforeMessageOrder,
  )
  bumpOlderHistoryAvailabilityVersion()
  setLoadingOlderSessionHistory(true)

  try {
    const page = await apiClient.getSessionHistoryPageBefore(targetSessionKey, {
      beforeMessageOrder,
      limit: DEFAULT_SESSION_HISTORY_PAGE_LIMIT,
      signal: controller.signal,
    })
    if (olderHistoryAbortControllerBySessionRef.current.get(targetSessionKey) !== controller) {
      return
    }
    if (resolveSessionKey(activeSessionKeyRef.current) !== targetSessionKey) return

    const olderMessages = buildChatMessagesFromHistory(
      (Array.isArray(page.items) ? page.items : []) as unknown as HistoryMessage[]
    )
    const latestLocalMessages = toCoreChatMessages(
      selectStoreMessagesBySessionKey(useStore.getState(), targetSessionKey),
      coreMessageCacheRef.current
    )
    const mergedMessages = mergeOlderSessionHistoryMessages(olderMessages, latestLocalMessages)
    const hasNewOlderMessages = mergedMessages.length > latestLocalMessages.length
    const mergedOldestMessageOrder = resolveOldestSessionHistoryMessageOrder(mergedMessages)
    olderHistoryPageStateBySessionRef.current.set(targetSessionKey, resolveOlderHistoryPageResultStateFromPage({
      beforeMessageOrder,
      hasMore: page.has_more,
      hasNewOlderMessages,
      nextBeforeMessageOrder: page.next_before_message_order,
      oldestMessageOrder: page.oldest_message_order,
      mergedOldestMessageOrder,
    }))
    bumpOlderHistoryAvailabilityVersion()

    if (!hasNewOlderMessages) {
      if (mergedMessages.some((message, index) => message !== latestLocalMessages[index])) {
        writeSessionHistoryCache(targetSessionKey, mergedMessages)
        setChatMessages(toStoreChatMessages(mergedMessages), targetSessionKey)
      }
      return
    }

    const previousScrollHeight = targetContainer.scrollHeight
    const previousScrollTop = targetContainer.scrollTop
    beginOlderHistoryScrollPreservation(targetSessionKey, 2000)
    setScrollToLatestVisibility(true)
    writeSessionHistoryCache(targetSessionKey, mergedMessages)
    setChatMessages(toStoreChatMessages(mergedMessages), targetSessionKey)
    restoreScrollPositionAfterOlderHistoryPrepend(
      targetContainer,
      previousScrollHeight,
      previousScrollTop,
      targetSessionKey
    )
  } catch (error) {
    if (isCancelledRequestError(error)) return
    console.error('[ChatCore] Failed to load older session history page:', error)
  } finally {
    if (olderHistoryAbortControllerBySessionRef.current.get(targetSessionKey) === controller) {
      olderHistoryAbortControllerBySessionRef.current.delete(targetSessionKey)
    }
    const activeKey = resolveSessionKey(activeSessionKeyRef.current || '')
    if (!activeKey || activeKey === targetSessionKey) {
      setLoadingOlderSessionHistory(false)
    }
    if (markOlderHistoryLoadingComplete(olderHistoryPageStateBySessionRef.current, targetSessionKey)) {
      bumpOlderHistoryAvailabilityVersion()
    }
  }
}

export interface ResolveHasMoreOlderSessionHistoryParams {
  state: {
    activeSessionKey: string
    sessionId: string | null
  }
  refs: SharedHistoryRefs & {
    activeSessionKeyRef: { current: string }
    olderHistoryPageStateBySessionRef: { current: SessionHistoryOlderPageStateStore }
  }
  actions: {
    resolveSessionKey: (sessionKey?: string | null) => string
  }
}

export function resolveHasMoreOlderSessionHistory({
  state: { activeSessionKey, sessionId },
  refs: { activeSessionKeyRef, olderHistoryPageStateBySessionRef, coreMessageCacheRef },
  actions: { resolveSessionKey },
}: ResolveHasMoreOlderSessionHistoryParams): boolean {
  const targetSessionKey = resolveSessionKey(activeSessionKey || sessionId || activeSessionKeyRef.current || '')
  if (!targetSessionKey || !isHydratableSessionHistoryKey(targetSessionKey)) return false

  const pageState = olderHistoryPageStateBySessionRef.current.get(targetSessionKey)
  const localMessages = pageState ? [] : toCoreChatMessages(
    selectStoreMessagesBySessionKey(useStore.getState(), targetSessionKey),
    coreMessageCacheRef.current
  )
  const localOldestMessageOrder = pageState
    ? null
    : resolveOldestSessionHistoryMessageOrder(localMessages)
  return hasMoreOlderHistoryFromPageState(pageState, localOldestMessageOrder)
}

export interface RecoverSessionHistoryParams {
  sessionKey: string
  options?: {
    allowStreamingLocalAssistant?: boolean
    allowRuntimeFinalityConvergence?: boolean
    deferEqualIncompleteTerminalProjection?: boolean
  }
  refs: SharedHistoryRefs & {
    executionIdBySessionRef: { current: Map<string, string> }
  }
  actions: {
    resolveSessionKey: (sessionKey?: string | null) => string
    buildChatMessagesFromHistory: (history: HistoryMessage[]) => ChatMessage[]
    flushPendingStreamBlocksForSession: (sessionKey: string) => void
    shouldPreserveSessionLiveProjection: (sessionKey: string) => boolean
    invalidateSessionHistoryCache: (sessionKey?: string | null) => void
    writeSessionHistoryCache: (sessionKey: string, messages: ChatMessage[]) => void
    setChatMessages: ChatStore['setChatMessages']
    restoreTokenGridProjectionFromMessages: (
      sessionKey: string,
      messages: ChatMessage[] | null | undefined
    ) => unknown
    pruneEmptyAssistantTail: (sessionKey: string) => void
  }
}

function applyRecoveredSteeringBadges(local: ChatMessage[], recovered: ChatMessage[]): ChatMessage[] {
  const settled = new Set(recovered.flatMap((message) => message.role === 'assistant'
    ? (message.steeringAnnotations ?? []).map((item) => item.input_injection_id) : []))
  if (settled.size === 0) return local

  let changed = false
  const optimisticMatches = new Set<string>()
  const messages = local.map((message) => {
    const id = getSteeringAttemptId(message.metadata)
    if (message.role !== 'user' || message.message_id || !id || !settled.has(id)) return message
    optimisticMatches.add(id)
    if (message.pendingInputState === 'not_applied') return message
    changed = true
    return { ...message, pendingInputState: 'not_applied' as const }
  }).map((message) => {
    if (!message.steeringAnnotations?.some((item) => optimisticMatches.has(item.input_injection_id))) return message
    changed = true
    return { ...message, steeringAnnotations: message.steeringAnnotations.filter((item) => !optimisticMatches.has(item.input_injection_id)) }
  })
  return changed ? messages : local
}
export async function executeRecoverSessionHistory({
  sessionKey,
  options,
  refs: { executionIdBySessionRef, coreMessageCacheRef },
  actions: {
    resolveSessionKey,
    buildChatMessagesFromHistory,
    flushPendingStreamBlocksForSession,
    shouldPreserveSessionLiveProjection,
    invalidateSessionHistoryCache,
    writeSessionHistoryCache,
    setChatMessages,
    restoreTokenGridProjectionFromMessages,
    pruneEmptyAssistantTail,
  },
}: RecoverSessionHistoryParams): Promise<boolean> {
  const resolvedSessionKey = resolveSessionKey(sessionKey)
  if (!resolvedSessionKey || !isHydratableSessionHistoryKey(resolvedSessionKey)) {
    return false
  }

  try {
    const history = await apiClient.getSessionHistory(resolvedSessionKey)
    const processedMessages = buildChatMessagesFromHistory(history as unknown as HistoryMessage[])
    flushPendingStreamBlocksForSession(resolvedSessionKey)
    const localMessages = toCoreChatMessages(
      selectStoreSessionMessages(useStore.getState(), resolvedSessionKey),
      coreMessageCacheRef.current
    )
    const withSteeringBadges = applyRecoveredSteeringBadges(localMessages, processedMessages)
    if (withSteeringBadges !== localMessages) {
      // This is a display-only patch; do not blend current streaming rows into the history cache.
      invalidateSessionHistoryCache(resolvedSessionKey)
      setChatMessages(toStoreChatMessages(withSteeringBadges), resolvedSessionKey)
    }
    if (
      options?.deferEqualIncompleteTerminalProjection &&
      hasIncompleteTerminalProjectionWithEqualRecoveredText(localMessages, processedMessages)
    ) {
      return false
    }
    const preserveLiveProjection = shouldPreserveSessionLiveProjection(resolvedSessionKey)
    if (preserveLiveProjection && !options?.allowRuntimeFinalityConvergence) {
      const mergedMessages = mergeRecoveredHistoryWithLiveTurn(
        localMessages,
        processedMessages,
        executionIdBySessionRef.current.get(resolvedSessionKey) || ''
      )
      if (mergedMessages) {
        invalidateSessionHistoryCache(resolvedSessionKey)
        writeSessionHistoryCache(resolvedSessionKey, mergedMessages)
        setChatMessages(toStoreChatMessages(applyRecoveredSteeringBadges(mergedMessages, processedMessages)), resolvedSessionKey)
        restoreTokenGridProjectionFromMessages(resolvedSessionKey, mergedMessages)
        pruneEmptyAssistantTail(resolvedSessionKey)
        return !hasUncommittedFinalizingProjection(mergedMessages)
      }
    }
    if (!shouldApplyRecoveredHistory(localMessages, processedMessages, {
      allowStreamingLocalAssistant: options?.allowStreamingLocalAssistant,
      allowActiveHistoryConvergence: options?.allowRuntimeFinalityConvergence,
    })) {
      return false
    }
    const messagesWithRuntimeDiagnostics = mergeLocalRuntimeErrorsIntoRecoveredHistory(
      localMessages,
      processedMessages
    )
    invalidateSessionHistoryCache(resolvedSessionKey)
    writeSessionHistoryCache(resolvedSessionKey, messagesWithRuntimeDiagnostics)
    setChatMessages(toStoreChatMessages(messagesWithRuntimeDiagnostics), resolvedSessionKey)
    restoreTokenGridProjectionFromMessages(resolvedSessionKey, messagesWithRuntimeDiagnostics)
    pruneEmptyAssistantTail(resolvedSessionKey)
    return true
  } catch (error) {
    console.error('[ChatCore] Failed to recover session history after incomplete stream:', error)
    return false
  }
}

export function shouldDeferHistoryPreloadUntilAfterApply(): boolean {
  const report = usePerformanceStore.getState().chatSessionOpenReport
  return shouldDeferSessionPreloadUntilAfterApply(report)
}

export function shouldSkipHistoryMessageApply({
  sessionKey,
  messages,
  coreMessageCacheRef,
}: {
  sessionKey: string
  messages: ChatMessage[]
  coreMessageCacheRef: SharedHistoryRefs['coreMessageCacheRef']
}): boolean {
  const report = usePerformanceStore.getState().chatSessionOpenReport
  const currentMessages = toCoreChatMessages(
    selectStoreMessagesBySessionKey(useStore.getState(), sessionKey),
    coreMessageCacheRef.current
  )
  return shouldSkipSessionMessagesApply({
    report,
    currentMessages,
    nextMessages: messages,
  })
}

export async function executeSessionMessageApply({
  messages,
  sessionKey,
  setChatMessages,
}: {
  messages: ChatMessage[]
  sessionKey: string
  setChatMessages: ChatStore['setChatMessages']
}): Promise<void> {
  // Publish atomically: yielding between snapshot prefixes would overwrite live
  // changes, deletions, or a newer history refresh made during that yield.
  setChatMessages(toStoreChatMessages(messages), sessionKey)
}

export interface HydrateSessionMessagesParams {
  targetSessionId: string
  options: {
    targetSessionKey?: string | null
    sourceLabel: string
    activeExecutionId?: string | null
  }
  refs: SharedHistoryRefs & {
    historyLoadingBySessionRef: { current: Set<string> }
    executionIdBySessionRef: { current: Map<string, string> }
  }
  actions: {
    resolveSessionKey: (sessionKey?: string | null) => string
    shouldPreserveSessionLiveProjection: (sessionKey: string) => boolean
    invalidateSessionHistoryCache: (sessionKey?: string | null) => void
    loadSessionHistoryMessages: (
      sessionKey: string,
      options?: {
        onDiagnostics?: (diagnostics: SessionHistoryLoadDiagnostics) => void
      }
    ) => Promise<ChatMessage[] | null>
    flushPendingStreamBlocksForSession: (sessionKey: string) => void
    writeSessionHistoryCache: (sessionKey: string, messages: ChatMessage[]) => void
    setChatMessages: ChatStore['setChatMessages']
    pruneEmptyAssistantTail: (sessionKey: string) => void
  }
}

export async function executeHydrateSessionMessages({
  targetSessionId,
  options,
  refs: { historyLoadingBySessionRef, executionIdBySessionRef, coreMessageCacheRef },
  actions: {
    resolveSessionKey,
    shouldPreserveSessionLiveProjection,
    invalidateSessionHistoryCache,
    loadSessionHistoryMessages,
    flushPendingStreamBlocksForSession,
    writeSessionHistoryCache,
    setChatMessages,
    pruneEmptyAssistantTail,
  },
}: HydrateSessionMessagesParams): Promise<ChatMessage[] | null> {
  const normalizedSessionId = typeof targetSessionId === 'string' ? targetSessionId.trim() : ''
  if (!normalizedSessionId) return null

  const targetSessionKey = resolveSessionKey(options.targetSessionKey || normalizedSessionId)
  if (!targetSessionKey) return null
  const preserveLiveProjection = shouldPreserveSessionLiveProjection(targetSessionKey)
  if (historyLoadingBySessionRef.current.has(targetSessionKey)) {
    return preserveLiveProjection
      ? toCoreChatMessages(
          selectStoreSessionMessages(useStore.getState(), targetSessionKey),
          coreMessageCacheRef.current
        )
      : null
  }

  const localMessages = toCoreChatMessages(
    selectStoreSessionMessages(useStore.getState(), targetSessionKey),
    coreMessageCacheRef.current
  )
  if (
    localMessages.length > 0 &&
    !preserveLiveProjection &&
    !hasUnstableLocalHistoryProjection(localMessages)
  ) {
    return localMessages
  }

  historyLoadingBySessionRef.current.add(targetSessionKey)
  try {
    invalidateSessionHistoryCache(targetSessionKey)
    const processedMessages = await loadSessionHistoryMessages(normalizedSessionId)
    if (!processedMessages) return null
    const preserveLiveProjectionAfterLoad = shouldPreserveSessionLiveProjection(targetSessionKey)
    if (preserveLiveProjectionAfterLoad) {
      flushPendingStreamBlocksForSession(targetSessionKey)
      const latestLocalMessages = toCoreChatMessages(
        selectStoreSessionMessages(useStore.getState(), targetSessionKey),
        coreMessageCacheRef.current
      )
      const mergedMessages = mergeRecoveredHistoryWithLiveTurn(
        latestLocalMessages,
        processedMessages,
        (typeof options.activeExecutionId === 'string'
          ? options.activeExecutionId.trim()
          : '') || executionIdBySessionRef.current.get(targetSessionKey) || ''
      )
      const convergedMessages = mergedMessages || processedMessages
      if (mergedMessages && hasUncommittedFinalizingProjection(mergedMessages)) {
        writeSessionHistoryCache(targetSessionKey, mergedMessages)
      }
      setChatMessages(toStoreChatMessages(convergedMessages), targetSessionKey)
      if (!mergedMessages) {
        pruneEmptyAssistantTail(targetSessionKey)
      }
      return convergedMessages
    }
    setChatMessages(toStoreChatMessages(processedMessages), targetSessionKey)
    pruneEmptyAssistantTail(targetSessionKey)
    return processedMessages
  } catch (error) {
    if (!isCancelledRequestError(error)) {
      console.error(`[ChatCore] Failed to hydrate ${options.sourceLabel}:`, error)
    }
    return null
  } finally {
    historyLoadingBySessionRef.current.delete(targetSessionKey)
  }
}
