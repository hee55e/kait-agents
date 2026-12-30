import { useCallback, useEffect } from 'react'

import apiClient from '../../../../../api/client'
import useVoiceChat, { type UseVoiceChatReturn } from '../../../../../hooks/useVoiceChat'
import { getStreamingUrlDetector } from '../../../../../hooks/useLinkPreview'
import useStore from '../../../../../stores/useStore'
import { isCancelledRequestError } from '../../helpers/constants'
import { saveInterruptedMessage } from '../../../utils/streamChat'
import type { ChatBlock } from '../../../utils/messageHelpers'
import {
  buildVoiceAssistantPatch,
  extractLatestMessageText,
} from '../../helpers/voiceMessagePatch'
import {
  selectStoreSessionMessages,
} from '../../helpers/chatStoreSessionSelectors'
import {
  toCoreChatMessages,
  toStoreChatMessages,
} from '../../helpers/checkpointStoreBridge'
import { handleVoiceStreamEvent as handleVoiceStreamEventCore } from '../../streaming/voiceStreamEvents'
import { resolveActiveVoiceTranscript } from '../../streaming/voiceTurnBindings'
import type { CurrentTurnProjectionAction } from '../../streaming/currentTurnProjection'
import type {
  ChatMessage,
  Session,
  SSEEvent,
  SSEEventData,
  StreamingPhase,
} from '../../types'
import type { VoiceSessionRefs } from './voiceSessionBridge'

const STUDIO_LATEST_SESSION_LOOKUP_LIMIT = 1

type CurrentAI = {
  ai_instance_id?: string
  name?: string
  profile_image_url?: string | null
}

type SessionActivationSource =
  | 'user_select'
  | 'reconcile'
  | 'restore'
  | 'draft_reset'
  | 'seed_reconcile'

interface CurrentTurnOwnerOptions {
  allowCreate?: boolean
  requireNewTurnBoundary?: boolean
  allowReuseCompletedCurrentTurnOwner?: boolean
  initializeNewTurnState?: boolean
  eventType?: string | null
}

interface CurrentTurnPatchOptions extends CurrentTurnOwnerOptions {
  projectionAction?: CurrentTurnProjectionAction
  projectionSource?: string
}

interface VoiceProjectionBridge {
  coreMessageCacheRef: { current: WeakMap<object, ChatMessage> }
  addChatMessage: (message: ChatMessage, sessionKey?: string | null) => void
  setChatMessages: (messages: ReturnType<typeof toStoreChatMessages>, sessionKey?: string | null) => void
  ensureCurrentTurnAssistantOwner: (
    sessionKey?: string | null,
    options?: CurrentTurnOwnerOptions
  ) => { targetSessionKey: string }
  patchCurrentTurnAssistantMessage: (
    sessionKey: string | null | undefined,
    updater: Partial<ChatMessage> | ((message: ChatMessage) => Partial<ChatMessage> | null),
    options?: CurrentTurnPatchOptions
  ) => unknown
  pruneEmptyAssistantTail: (sessionKey?: string | null) => void
}

interface VoiceHistoryBridge {
  selectionVersionRef: { current: number }
  historyLoadingBySessionRef: { current: Set<string> }
  loadSessions: (options?: { background?: boolean }) => Promise<void>
  loadSessionHistoryMessages: (sessionId: string) => Promise<ChatMessage[] | null>
}

interface VoiceSessionBridge {
  sessionId: string | null
  visibleSessionId: string | null
  activeSessionKeyRef: { current: string }
  sessionAliasRef: { current: Map<string, string> }
  resolveSessionKey: (sessionKey?: string | null) => string
  syncSessionDataId: (sessionId: string | null) => void
  activateSession: (params: {
    sessionKey: string
    sessionId: string | null
    source: SessionActivationSource
  }) => void
  migrateSessionKey: (from: string, to: string) => void
  migrateChatSubscriptionKey: (from: string, to: string) => void
  moveStreamSessionRefs: (from: string, to: string) => void
  isScopedRuntime: boolean
  aiSessionCacheStore: {
    set: (aiInstanceId: string, selection: { sessionKey: string; sessionId: string | null }) => void
  }
}

interface VoiceStreamBridge {
  streamingContentBySessionRef: { current: Record<string, string> }
  nodeTerminalBySessionRef: { current: Record<string, boolean> }
  handleStreamEventRef: {
    current: ((event: SSEEvent, sessionKey: string) => void | Promise<void>) | null
  }
  setStreamingPhaseForSession: (sessionKey: string, phase: StreamingPhase) => void
  setChatLoading: (loading: boolean, sessionKey?: string | null) => void
  subscribeChatSession: (params: {
    sessionKey: string
    sessionId: string | null
    aiInstanceId: string
    aiName?: string
    profileImageUrl?: string | null
    status: 'streaming'
    notify: false
  }) => void
  updateChatSubscriptionStatus: (
    sessionKey: string,
    status: 'streaming' | 'completed' | 'error',
    options: { notify: false }
  ) => void
  resetStreamBlocks: (
    sessionKey: string,
    blocks?: ChatBlock[],
    options?: { preserveExistingStreamingBlocks?: boolean }
  ) => void
}

interface VoiceExecutionBridge {
  sessionExecutionActiveCount: number
  abortControllersRef: { current: Map<string, AbortController> }
  executionIdBySessionRef: { current: Map<string, string> }
  pendingCancelBySessionRef: { current: Set<string> }
}

export interface UseChatVoiceControllerParams {
  enableVoice: boolean
  currentAI: CurrentAI | null
  refs: VoiceSessionRefs
  voiceRealtimeSyncedRef: { current: boolean }
  projection: VoiceProjectionBridge
  history: VoiceHistoryBridge
  session: VoiceSessionBridge
  stream: VoiceStreamBridge
  execution: VoiceExecutionBridge
}

export interface UseChatVoiceControllerReturn {
  voiceChat: UseVoiceChatReturn & { disabled?: boolean }
  canStop: (sessionKey?: string | null) => boolean
  isDeleteBlockedForSession: (sessionKey?: string | null) => boolean
  resolveSubscribedSessionIdForKey: (sessionKeyHint?: string | null) => string | null
  ensureVoiceSessionSeedAsync: () => Promise<string | null>
  hasActiveVoiceTurn: () => boolean
  cancelActiveVoiceTurn: () => void
}

function findTrailingStreamingAssistantIndex(messages: ChatMessage[]): number {
  let index = -1
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    const message = messages[i]
    if (message?.role === 'assistant' && Boolean(message?.isStreaming)) {
      index = i
      continue
    }
    break
  }
  return index
}

export function useChatVoiceController({
  enableVoice,
  currentAI,
  refs,
  voiceRealtimeSyncedRef,
  projection,
  history,
  session,
  stream,
  execution,
}: UseChatVoiceControllerParams): UseChatVoiceControllerReturn {
  const handleVoiceComplete = useCallback(
    async (completedSessionId: string | undefined): Promise<void> => {
      if (!enableVoice) return
      const selectionVersionAtStart = history.selectionVersionRef.current

      let targetSessionId = completedSessionId
      if (!targetSessionId && currentAI) {
        try {
          const result = await apiClient.listSessions(currentAI.ai_instance_id || '', {
            limit: STUDIO_LATEST_SESSION_LOOKUP_LIMIT,
            includeDisplayMessageCounts: false,
            includeRuntimeSummary: false,
          })
          const recentSessions = (result || []) as Session[]
          if (recentSessions.length > 0) {
            targetSessionId = recentSessions[0].session_id
          }
        } catch (err) {
          console.error('[Voice] Failed to get recent sessions:', err)
        }
      }

      if (!targetSessionId) return
      if (selectionVersionAtStart !== history.selectionVersionRef.current) return

      const targetSessionKey = targetSessionId

      if (session.sessionId !== targetSessionId) {
        session.syncSessionDataId(targetSessionId)
      }
      refs.sessionSeedRef.current = targetSessionId

      if (voiceRealtimeSyncedRef.current) {
        voiceRealtimeSyncedRef.current = false
        try {
          if (selectionVersionAtStart === history.selectionVersionRef.current) {
            await history.loadSessions({ background: true })
          }
        } catch (error) {
          console.error('[Voice] Failed to refresh sessions after realtime voice stream:', error)
        }
        return
      }

      history.historyLoadingBySessionRef.current.add(targetSessionKey)
      try {
        const processedMessages = await history.loadSessionHistoryMessages(targetSessionId)
        if (!processedMessages) return
        if (selectionVersionAtStart !== history.selectionVersionRef.current) return
        projection.setChatMessages(toStoreChatMessages(processedMessages), targetSessionId)
        if (selectionVersionAtStart === history.selectionVersionRef.current) {
          void history.loadSessions({ background: true })
        }
      } catch (error) {
        if (isCancelledRequestError(error)) return
        console.error('[Voice] Failed to reload after voice:', error)
      } finally {
        history.historyLoadingBySessionRef.current.delete(targetSessionKey)
      }
    },
    [
      enableVoice,
      session.sessionId,
      currentAI,
      projection.setChatMessages,
      history.loadSessions,
      history.loadSessionHistoryMessages,
      session.syncSessionDataId,
    ]
  )

  const ensureVoiceUserMessage = useCallback((userText: string, sessionKey?: string | null): void => {
    const trimmed = userText.trim()
    if (!trimmed) return

    const key = session.resolveSessionKey(sessionKey)
    const sessionMessages = toCoreChatMessages(
      selectStoreSessionMessages(useStore.getState(), key),
      projection.coreMessageCacheRef.current
    )
    const lastMessage = sessionMessages[sessionMessages.length - 1]
    const lastText = extractLatestMessageText(lastMessage)

    if (lastMessage?.role === 'user' && lastText.trim() === trimmed) return

    const userMessage = {
      role: 'user' as const,
      content: trimmed,
      timestamp: new Date().toISOString(),
    }

    // A realtime provider can open its response before it finishes
    // transcribing the user's speech, so the streaming assistant placeholder
    // already exists when the user's words arrive. Place the user message in
    // front of it so the turn still reads user -> assistant.
    const streamingAssistantIndex = findTrailingStreamingAssistantIndex(sessionMessages)
    if (streamingAssistantIndex >= 0) {
      const previous = sessionMessages[streamingAssistantIndex - 1]
      if (previous?.role === 'user' && extractLatestMessageText(previous).trim() === trimmed) return
      const nextMessages = [
        ...sessionMessages.slice(0, streamingAssistantIndex),
        userMessage,
        ...sessionMessages.slice(streamingAssistantIndex),
      ]
      projection.setChatMessages(toStoreChatMessages(nextMessages), key)
      return
    }

    projection.addChatMessage(
      userMessage,
      key
    )
  }, [projection.addChatMessage, projection.coreMessageCacheRef, projection.setChatMessages, session.resolveSessionKey])

  const closeVoiceStreamingAssistantMessages = useCallback((sessionKey?: string | null): void => {
    const key = session.resolveSessionKey(sessionKey)
    const sessionMessages = toCoreChatMessages(
      selectStoreSessionMessages(useStore.getState(), key),
      projection.coreMessageCacheRef.current
    )
    if (!Array.isArray(sessionMessages) || sessionMessages.length === 0) return
    const hasStreamingAssistant = sessionMessages.some(
      (message) => message?.role === 'assistant' && Boolean(message?.isStreaming)
    )
    if (!hasStreamingAssistant) return
    const nextMessages = sessionMessages.map((message) => {
      if (message?.role !== 'assistant' || !message?.isStreaming) return message
      return { ...message, isStreaming: false }
    })
    projection.setChatMessages(toStoreChatMessages(nextMessages), key)
  }, [projection.coreMessageCacheRef, projection.setChatMessages, session.resolveSessionKey])

  const handleVoiceInterrupt = useCallback(
    async (data: {
      playedText?: string
      allText?: string
      wasInterrupted?: boolean
      playedSentences?: string[]
      allSentences?: string[]
    } = {}): Promise<void> => {
      if (!enableVoice) return

      const { playedText, wasInterrupted } = data
      const trimmedPlayedText = playedText?.trim() || ''
      const playedTimestamp = new Date().toISOString()
      if (trimmedPlayedText) {
        const targetKey = session.resolveSessionKey(
          session.sessionId || session.activeSessionKeyRef.current
        )
        projection.patchCurrentTurnAssistantMessage(
          targetKey,
          (message) => buildVoiceAssistantPatch(
            message,
            trimmedPlayedText,
            false,
            playedTimestamp
          ),
          {
            allowCreate: false,
            allowReuseCompletedCurrentTurnOwner: true,
            eventType: 'voice_transcript',
          }
        )
      }

      if (
        session.sessionId &&
        currentAI?.ai_instance_id &&
        trimmedPlayedText &&
        wasInterrupted
      ) {
        try {
          await saveInterruptedMessage(
            session.sessionId,
            currentAI.ai_instance_id,
            '',
            trimmedPlayedText,
            [{
              type: 'content',
              content: trimmedPlayedText,
              timestamp: playedTimestamp,
              interrupted: true,
            }]
          )
        } catch (error) {
          console.error('[Voice] Interrupt save failed:', error)
        }
      }
    },
    [
      enableVoice,
      session.sessionId,
      session.activeSessionKeyRef,
      currentAI?.ai_instance_id,
      session.resolveSessionKey,
      projection.patchCurrentTurnAssistantMessage,
    ]
  )

  const ensureStreamingAssistantMessage = useCallback((sessionKey?: string | null): string => {
    return projection.ensureCurrentTurnAssistantOwner(sessionKey, {
      allowCreate: true,
      allowReuseCompletedCurrentTurnOwner: true,
      initializeNewTurnState: false,
      eventType: 'ensure_streaming_assistant_owner',
    }).targetSessionKey
  }, [projection.ensureCurrentTurnAssistantOwner])

  // Kept in the extracted hook sequence as the strict visible-turn owner adapter.
  // Voice stream ownership currently calls the reusable-current-turn path instead.
  const ensureStreamingAssistantMessageForVisibleTurn = useCallback(
    (sessionKey?: string | null): string => {
      return projection.ensureCurrentTurnAssistantOwner(sessionKey, {
        allowCreate: true,
        requireNewTurnBoundary: true,
        allowReuseCompletedCurrentTurnOwner: false,
        initializeNewTurnState: true,
        eventType: 'ensure_visible_turn_assistant_owner',
      }).targetSessionKey
    },
    [projection.ensureCurrentTurnAssistantOwner]
  )
  void ensureStreamingAssistantMessageForVisibleTurn

  const applyVoiceTranscriptToAssistant = useCallback((text: string, sessionKey?: string | null): string => {
    const key = ensureStreamingAssistantMessage(sessionKey)
    const transcript = text.trim()
    if (!transcript) return key

    stream.streamingContentBySessionRef.current[key] = transcript
    const timestamp = new Date().toISOString()
    projection.patchCurrentTurnAssistantMessage(
      key,
      (message) => buildVoiceAssistantPatch(message, transcript, true, timestamp),
      {
        allowCreate: false,
        allowReuseCompletedCurrentTurnOwner: true,
        eventType: 'voice_transcript',
      }
    )
    return key
  }, [ensureStreamingAssistantMessage, projection.patchCurrentTurnAssistantMessage, stream.streamingContentBySessionRef])

  const handleVoiceTranscript = useCallback((text: string): void => {
    if (!enableVoice) return
    const resolution = resolveActiveVoiceTranscript({
      activeTurnId: refs.activeTurnIdRef.current,
      voiceTurnStarted: refs.turnStartedRef.current,
      voiceTurnLastTranscript: refs.turnLastTranscriptRef.current,
      voiceTurnSessionById: refs.turnSessionByIdRef.current,
      text,
      fallbackSessionKey: session.resolveSessionKey(
        session.sessionId || session.activeSessionKeyRef.current
      ),
    })
    if (!resolution.accepted) return

    voiceRealtimeSyncedRef.current = true
    applyVoiceTranscriptToAssistant(resolution.transcript, resolution.sessionKey)
  }, [enableVoice, session.resolveSessionKey, session.sessionId, applyVoiceTranscriptToAssistant])
  void handleVoiceTranscript

  const handleVoiceStreamEvent = useCallback((event: SSEEvent): void => {
    handleVoiceStreamEventCore({
      event,
      enableVoice,
      currentAiId: currentAI?.ai_instance_id,
      sessionId: session.sessionId,
      activeSessionKey: session.activeSessionKeyRef.current,
      resolveSessionKey: session.resolveSessionKey,
      sessionAliasRef: session.sessionAliasRef,
      voiceTurnSessionByIdRef: refs.turnSessionByIdRef,
      voiceTurnStartedRef: refs.turnStartedRef,
      voiceTurnLastTranscriptRef: refs.turnLastTranscriptRef,
      activeVoiceTurnIdRef: refs.activeTurnIdRef,
      voiceSessionSeedRef: refs.sessionSeedRef,
      voiceRealtimeSyncedRef,
      streamingContentBySessionRef: stream.streamingContentBySessionRef,
      nodeTerminalBySessionRef: stream.nodeTerminalBySessionRef,
      migrateSessionKey: session.migrateSessionKey,
      migrateChatSubscriptionKey: session.migrateChatSubscriptionKey,
      moveStreamSessionRefs: session.moveStreamSessionRefs,
      activateSession: session.activateSession,
      syncSessionDataId: session.syncSessionDataId,
      setStreamingPhaseForSession: stream.setStreamingPhaseForSession,
      setChatLoading: stream.setChatLoading,
      subscribeStreamingSession: (targetSessionKey, targetSessionId) => {
        if (!currentAI?.ai_instance_id) return
        stream.subscribeChatSession({
          sessionKey: targetSessionKey,
          sessionId: targetSessionId || null,
          aiInstanceId: currentAI.ai_instance_id,
          aiName: currentAI.name,
          profileImageUrl: currentAI.profile_image_url || null,
          status: 'streaming',
          notify: false,
        })
      },
      updateStreamingStatus: (targetSessionKey, status) => {
        if (!currentAI?.ai_instance_id) return
        stream.updateChatSubscriptionStatus(targetSessionKey, status, { notify: false })
      },
      resetStreamBlocks: stream.resetStreamBlocks,
      resetStreamingUrlDetector: () => {
        getStreamingUrlDetector().reset()
      },
      closeVoiceStreamingAssistantMessages,
      ensureVoiceUserMessage,
      ensureVoiceStreamingAssistantMessage: ensureStreamingAssistantMessage,
      applyVoiceTranscriptToAssistant,
      updateLastChatMessage: (updater: unknown, targetSessionKey?: string | null) => {
        projection.patchCurrentTurnAssistantMessage(
          targetSessionKey,
          updater as Partial<ChatMessage> | ((message: ChatMessage) => Partial<ChatMessage> | null),
          {
            allowCreate: false,
            allowReuseCompletedCurrentTurnOwner: true,
            eventType: 'voice_projection_fallback',
            projectionSource: 'voice_stream_events_fallback',
          }
        )
      },
      applyCurrentTurnProjectionAction: (action, updater, targetSessionKey, options = {}) => {
        projection.patchCurrentTurnAssistantMessage(
          targetSessionKey,
          updater as Partial<ChatMessage> | ((message: ChatMessage) => Partial<ChatMessage> | null),
          {
            allowCreate: false,
            allowReuseCompletedCurrentTurnOwner: true,
            eventType: options.eventType || null,
            projectionAction: action,
            projectionSource: options.source || 'voice_stream_events',
          }
        )
      },
      pruneEmptyAssistantTail: projection.pruneEmptyAssistantTail,
      forwardStreamEvent: (incomingEvent, targetSessionKey) => {
        const forward = stream.handleStreamEventRef.current
        if (!forward) return false
        void Promise.resolve(forward(incomingEvent as SSEEvent, targetSessionKey))
        return true
      },
      forwardStreamError: (message, targetSessionKey) => {
        const forward = stream.handleStreamEventRef.current
        if (!forward) return false
        void Promise.resolve(forward({ event: 'error', data: { message } as SSEEventData }, targetSessionKey))
        return true
      },
    })
  }, [
    enableVoice,
    currentAI,
    session.sessionId,
    session.resolveSessionKey,
    session.migrateSessionKey,
    session.migrateChatSubscriptionKey,
    session.moveStreamSessionRefs,
    session.activateSession,
    session.syncSessionDataId,
    stream.setStreamingPhaseForSession,
    stream.setChatLoading,
    stream.subscribeChatSession,
    stream.updateChatSubscriptionStatus,
    stream.resetStreamBlocks,
    ensureVoiceUserMessage,
    closeVoiceStreamingAssistantMessages,
    ensureStreamingAssistantMessage,
    projection.patchCurrentTurnAssistantMessage,
    projection.pruneEmptyAssistantTail,
    applyVoiceTranscriptToAssistant,
  ])

  // This hook remains unconditional. enableVoice gates options and public behavior only.
  const voiceChat = useVoiceChat(
    enableVoice
      ? {
        aiInstanceId: currentAI?.ai_instance_id,
        sessionId: session.visibleSessionId ?? undefined,
        onStreamEvent: handleVoiceStreamEvent,
        onComplete: handleVoiceComplete,
        onInterrupt: handleVoiceInterrupt,
      }
      : ({ disabled: true } as never)
  ) as UseVoiceChatReturn & { disabled?: boolean }

  useEffect(() => {
    if (!enableVoice) {
      refs.cancelRef.current = null
      refs.exitModeRef.current = null
      refs.isModeActiveRef.current = false
      return
    }
    refs.cancelRef.current = typeof voiceChat.cancel === 'function' ? voiceChat.cancel : null
    refs.exitModeRef.current = typeof voiceChat.exitVoiceMode === 'function'
      ? voiceChat.exitVoiceMode
      : null
    refs.isModeActiveRef.current = Boolean(voiceChat.isVoiceMode)
  }, [enableVoice, voiceChat.cancel, voiceChat.exitVoiceMode, voiceChat.isVoiceMode])

  useEffect(() => {
    if (session.sessionId) {
      refs.sessionSeedRef.current = session.sessionId
      return
    }
    refs.sessionSeedRef.current = null
    refs.sessionSeedPromiseRef.current = null
  }, [session.sessionId])

  const canStop = useCallback(
    (sessionKey?: string | null): boolean => {
      const key = session.resolveSessionKey(sessionKey)
      if (!key) return false
      const currentSessionKey = session.resolveSessionKey(
        session.sessionId || session.activeSessionKeyRef.current || ''
      )
      if (currentSessionKey === key && execution.sessionExecutionActiveCount > 0) return true
      if (execution.abortControllersRef.current.has(key)) return true
      if (execution.executionIdBySessionRef.current.has(key)) return true
      if (Boolean(voiceChat.isProcessing) || Boolean(voiceChat.isSpeaking)) return true
      return false
    },
    [
      session.resolveSessionKey,
      execution.sessionExecutionActiveCount,
      session.sessionId,
      session.activeSessionKeyRef,
      execution.abortControllersRef,
      execution.executionIdBySessionRef,
      voiceChat.isProcessing,
      voiceChat.isSpeaking,
    ]
  )

  const isDeleteBlockedForSession = useCallback(
    (sessionKey?: string | null): boolean => {
      const key = session.resolveSessionKey(sessionKey)
      if (!key) return false
      const currentSessionKey = session.resolveSessionKey(
        session.sessionId || session.activeSessionKeyRef.current || ''
      )
      if (currentSessionKey === key && execution.sessionExecutionActiveCount > 0) return true
      if (execution.abortControllersRef.current.has(key)) return true
      if (execution.executionIdBySessionRef.current.has(key)) return true
      if (execution.pendingCancelBySessionRef.current.has(key)) return true
      return false
    },
    [
      session.resolveSessionKey,
      execution.sessionExecutionActiveCount,
      session.sessionId,
      session.activeSessionKeyRef,
      execution.abortControllersRef,
      execution.executionIdBySessionRef,
      execution.pendingCancelBySessionRef,
    ]
  )

  const resolveSubscribedSessionIdForKey = useCallback(
    (sessionKeyHint?: string | null): string | null => {
      const requestedKey =
        typeof sessionKeyHint === 'string' && sessionKeyHint.trim().length > 0
          ? sessionKeyHint.trim()
          : null
      const resolvedKey = session.resolveSessionKey(
        requestedKey || session.activeSessionKeyRef.current || ''
      )
      const subscriptions = (useStore.getState().chatSubscriptions || {}) as Record<
        string,
        { sessionId?: string | null }
      >
      const candidateKeys = [requestedKey, resolvedKey].filter(
        (value): value is string => typeof value === 'string' && value.length > 0
      )

      for (const candidateKey of candidateKeys) {
        const subscriptionSessionId = String(subscriptions[candidateKey]?.sessionId || '').trim()
        if (subscriptionSessionId) return subscriptionSessionId
      }

      return null
    },
    [session.resolveSessionKey, session.activeSessionKeyRef]
  )

  const applyVoiceSessionSeed = useCallback((seed: string): string => {
    const snapshot = useStore.getState() as {
      activeSessionKey?: string
      sessionId?: string | null
    }
    const normalizedSeed = seed.trim()
    if (!normalizedSeed) return normalizedSeed

    const currentSessionKey = session.isScopedRuntime
      ? (session.activeSessionKeyRef.current || session.resolveSessionKey())
      : (snapshot.activeSessionKey || session.activeSessionKeyRef.current || session.resolveSessionKey())
    if (currentSessionKey && currentSessionKey !== normalizedSeed) {
      session.sessionAliasRef.current.set(currentSessionKey, normalizedSeed)
      session.migrateSessionKey(currentSessionKey, normalizedSeed)
      session.migrateChatSubscriptionKey(currentSessionKey, normalizedSeed)
      session.moveStreamSessionRefs(currentSessionKey, normalizedSeed)
    }

    refs.sessionSeedRef.current = normalizedSeed
    session.activateSession({
      sessionKey: normalizedSeed,
      sessionId: normalizedSeed,
      source: 'seed_reconcile',
    })

    if (currentAI?.ai_instance_id) {
      session.aiSessionCacheStore.set(currentAI.ai_instance_id, {
        sessionKey: normalizedSeed,
        sessionId: normalizedSeed,
      })
    }

    return normalizedSeed
  }, [
    currentAI?.ai_instance_id,
    session.aiSessionCacheStore,
    session.migrateChatSubscriptionKey,
    session.migrateSessionKey,
    session.moveStreamSessionRefs,
    session.resolveSessionKey,
    session.activateSession,
  ])

  const ensureVoiceSessionSeedAsync = useCallback(async (): Promise<string | null> => {
    const snapshot = useStore.getState() as { sessionId?: string | null }
    const existing = session.isScopedRuntime
      ? (session.sessionId || refs.sessionSeedRef.current)
      : (snapshot.sessionId || session.sessionId || refs.sessionSeedRef.current)
    if (existing) {
      refs.sessionSeedRef.current = existing
      return existing
    }

    if (refs.sessionSeedPromiseRef.current) {
      return refs.sessionSeedPromiseRef.current
    }

    const seedPromise = (async () => {
      try {
        const result = await apiClient.issueConversationSessionSeed()
        if (typeof result?.session_seed === 'string' && result.session_seed.trim()) {
          return applyVoiceSessionSeed(result.session_seed)
        }
      } catch (error) {
        console.warn(
          '[Voice] Failed to issue session seed, fallback to server implicit materialization:',
          error
        )
      }
      return null
    })()

    refs.sessionSeedPromiseRef.current = seedPromise
    try {
      return await seedPromise
    } finally {
      if (refs.sessionSeedPromiseRef.current === seedPromise) {
        refs.sessionSeedPromiseRef.current = null
      }
    }
  }, [applyVoiceSessionSeed, session.isScopedRuntime, session.sessionId])

  const hasActiveVoiceTurn = (): boolean => (
    Boolean(refs.activeTurnIdRef.current) ||
    Boolean(voiceChat.isProcessing) ||
    Boolean(voiceChat.isSpeaking)
  )

  const cancelActiveVoiceTurn = (): void => {
    try {
      refs.cancelRef.current?.()
    } catch {
      // Ignore voice cancel errors; stop flow still owns runtime convergence.
    }
  }

  return {
    voiceChat,
    canStop,
    isDeleteBlockedForSession,
    resolveSubscribedSessionIdForKey,
    ensureVoiceSessionSeedAsync,
    hasActiveVoiceTurn,
    cancelActiveVoiceTurn,
  }
}

export default useChatVoiceController
