import { unstable_batchedUpdates } from 'react-dom'

import type { ChatStore } from '../../../../../stores/chatStore'
import useStore from '../../../../../stores/useStore'
import type { ChatBlock } from '../../../utils/messageHelpers'
import { cancelExecution, streamChat, streamExecutionEvents } from '../../../utils/streamChat'
import type { TokenGridState } from '../../../utils/tokenGrid'
import type { TokenSessionState } from '../../../utils/tokenSession'
import { toCoreChatMessages } from '../../helpers/checkpointStoreBridge'
import { generateClientSessionId } from '../../helpers/sessionRuntime'
import {
  selectStoreMessagesBySessionKey,
  selectStoreSessionMessages,
} from '../../helpers/chatStoreSessionSelectors'
import { getStreamingUrlDetector } from '../../../../../hooks/useLinkPreview'
import { hasCompletedAssistantForExecution } from '../../session/sessionMessageExecutionIdentity'
import { buildLiveResponseIdentityPatch } from '../../streaming/liveResponseIdentity'
import {
  appendRuntimeErrorBlock,
  isCleanConversationTerminalEventType,
  isLatestAssistantProseMissing,
} from '../../session/sessionRuntimeDiagnostics'
import type { InputInjectionBoundaryRuntimeState } from '../../streaming/inputInjectionBoundary'
import {
  clearInputInjectionBoundarySessionState,
  consumeHandledInputInjectionContents,
  isInputInjectionBoundaryApplied,
} from '../../streaming/inputInjectionBoundary'
import {
  extractPendingPayloadMessage,
  extractPendingPayloadMetadata,
  getSteeringAttemptId,
  hasPendingOrUnansweredUserTurn,
  inFlightSteeringQueueItems,
  normalizeMessageMetadata,
  toComparableUserInputSignature,
} from '../../streaming/inputInjectionPayload'
import {
  isExternalExecutionSource,
  type ExternalExecutionTarget,
} from '../../streaming/externalExecution'
import {
  resolveExternalStreamTranscriptOwner,
  type ScopedExternalTranscriptOwnerOverride,
  type StreamTranscriptOwner,
} from '../../streaming/externalTranscriptOwner'
import {
  resolveExternalExecutionStreamFinalizationDecision,
  resolvePrimaryChatStreamFinalizationDecision,
  shouldSurfaceExternalExecutionStreamError,
} from '../../streaming/streamFinalization'
import { resolvePrimaryChatStreamRecoveryDecision } from '../../streaming/streamRecoveryDecision'
import { resetStreamStartupState } from '../../streaming/streamStartupReset'
import { notifyPrimaryChatStreamOwnershipChanged } from '../../runtime/useChatCoreSharedRuntime'
import type { StreamStateEntry } from '../../runtime/useChatCoreSharedRuntime'
import type {
  ChatMessage,
  HITLRequest,
  PendingMessagePayload,
  SSEEvent,
  StreamingPhase,
} from '../../types'

interface PatchCurrentTurnAssistantOwnerOptions {
  allowCreate?: boolean
  allowReuseCompletedCurrentTurnOwner?: boolean
  requireNewTurnBoundary?: boolean
  initializeNewTurnState?: boolean
  eventType?: string | null
  projectionSource?: string
}

function hasUnsettledSteeringBubble(message: ChatMessage): boolean {
  return message.role === 'user' && !message.message_id &&
    (message.pendingInputState === 'accepted' || message.pendingInputState === 'unsettled'
      || message.pendingInputState === 'submitting') &&
    Boolean(getSteeringAttemptId(message.metadata))
}
export interface ExecuteExternalExecutionStreamParams {
  target: ExternalExecutionTarget
  state: {
    scopedExternalTranscriptOwnerOverride: ScopedExternalTranscriptOwnerOverride
  }
  refs: {
    activeSessionKeyRef: { current: string }
    abortControllersRef: { current: Map<string, AbortController> }
    executionIdBySessionRef: { current: Map<string, string> }
    streamingContentBySessionRef: { current: Record<string, string> }
    nodeTerminalBySessionRef: { current: Record<string, boolean> }
    inputInjectionBoundaryStateRef: { current: InputInjectionBoundaryRuntimeState }
    tokenSessionBySessionRef: { current: Record<string, TokenSessionState | null> }
    coreMessageCacheRef: { current: WeakMap<object, ChatMessage> }
    externalExecutionSourceBySessionRef: { current: Record<string, 'trigger' | 'delegation'> }
    externalExecutionTranscriptOwnerBySessionRef: { current: Record<string, StreamTranscriptOwner> }
    pendingCancelBySessionRef: { current: Set<string> }
    handleStreamEventRef: {
      current: ((event: SSEEvent, sessionKey: string) => void | Promise<void>) | null
    }
    streamStateBySessionRef: { current: Record<string, StreamStateEntry> }
    streamingPhaseBySessionRef: { current: Record<string, StreamingPhase> }
    hitlRequestBySessionRef: { current: Record<string, HITLRequest | null> }
  }
  actions: {
    resolveSessionKey: (sessionKey?: string | null) => string
    invalidateSessionHistoryCache: (sessionKey?: string | null) => void
    flushPendingStreamBlocksForSession: (sessionKey?: string | null) => void
    resetStreamBlocks: (
      sessionKey: string,
      blocks?: ChatBlock[],
      options?: { preserveExistingStreamingBlocks?: boolean }
    ) => void
    setTokenGridForSession: (sessionKey: string, next: TokenGridState | null) => void
    setTokenSessionForSession: (sessionKey: string, next: TokenSessionState | null) => void
    subscribeChatSession: ChatStore['subscribeChatSession']
    setChatLoading: (loading: boolean, sessionKey?: string | null) => void
    setStreamingPhaseForSession: (sessionKey: string, phase: StreamingPhase) => void
    addChatMessage: ChatStore['addChatMessage']
    handleStreamEvent: (event: SSEEvent, sessionKey: string) => void
    shouldTreatStreamErrorAsBenignCompletion: (
      error: unknown,
      sessionKey?: string | null
    ) => boolean
    hasTerminalEventReceivedForSession: (sessionKey?: string | null) => boolean
    recoverSessionHistoryIfMoreComplete: (
      sessionKey: string,
      options?: {
        allowStreamingLocalAssistant?: boolean
        allowRuntimeFinalityConvergence?: boolean
        deferEqualIncompleteTerminalProjection?: boolean
      }
    ) => Promise<boolean>
    patchCurrentTurnAssistantMessage: (
      sessionKey: string | null | undefined,
      updater: Partial<ChatMessage> | ((message: ChatMessage) => Partial<ChatMessage> | null),
      options?: PatchCurrentTurnAssistantOwnerOptions
    ) => unknown
    updateChatSubscriptionStatus: ChatStore['updateChatSubscriptionStatus']
    finalizeAssistantTurnForSession: (
      sessionKey?: string | null,
      options?: { eventType?: string | null }
    ) => void
    syncSessionAfterStream: (
      sessionKey: string,
      aiInstanceId?: string | null,
      options?: { recoverAuthoritativeHistory?: boolean }
    ) => Promise<void>
    pruneEmptyAssistantTail: (sessionKey?: string | null) => void
  }
}

/** Owns external execution transport attachment, recovery, finalization, and cleanup. */
export async function executeExternalExecutionStream({
  target,
  state: { scopedExternalTranscriptOwnerOverride },
  refs: {
    activeSessionKeyRef,
    abortControllersRef,
    executionIdBySessionRef,
    streamingContentBySessionRef,
    nodeTerminalBySessionRef,
    inputInjectionBoundaryStateRef,
    tokenSessionBySessionRef,
    coreMessageCacheRef,
    externalExecutionSourceBySessionRef,
    externalExecutionTranscriptOwnerBySessionRef,
    pendingCancelBySessionRef,
    handleStreamEventRef,
    streamStateBySessionRef,
    streamingPhaseBySessionRef,
    hitlRequestBySessionRef,
  },
  actions: {
    resolveSessionKey,
    invalidateSessionHistoryCache,
    flushPendingStreamBlocksForSession,
    resetStreamBlocks,
    setTokenGridForSession,
    setTokenSessionForSession,
    subscribeChatSession,
    setChatLoading,
    setStreamingPhaseForSession,
    addChatMessage,
    handleStreamEvent,
    shouldTreatStreamErrorAsBenignCompletion,
    hasTerminalEventReceivedForSession,
    recoverSessionHistoryIfMoreComplete,
    patchCurrentTurnAssistantMessage,
    updateChatSubscriptionStatus,
    finalizeAssistantTurnForSession,
    syncSessionAfterStream,
    pruneEmptyAssistantTail,
  },
}: ExecuteExternalExecutionStreamParams): Promise<void> {
      const streamSessionKey = resolveSessionKey(
        target.sessionKey || target.sessionId || activeSessionKeyRef.current
      )
      if (!streamSessionKey) return

      const existingController = abortControllersRef.current.get(streamSessionKey)
      const existingExecutionId = executionIdBySessionRef.current.get(streamSessionKey)
      if (existingController) {
        if (existingExecutionId === target.executionId) return
        if (existingExecutionId) {
          try {
            existingController.abort()
          } catch {
            // Ignore abort errors
          }
          abortControllersRef.current.delete(streamSessionKey)
          executionIdBySessionRef.current.delete(streamSessionKey)
        } else {
          return
        }
      }
      if (existingExecutionId && existingExecutionId !== target.executionId) {
        executionIdBySessionRef.current.delete(streamSessionKey)
      }

      resetStreamStartupState({
        sessionKey: streamSessionKey,
        streamingContentBySession: streamingContentBySessionRef.current,
        nodeTerminalBySession: nodeTerminalBySessionRef.current,
        inputInjectionBoundaryState: inputInjectionBoundaryStateRef.current,
        tokenSessionBySession: tokenSessionBySessionRef.current,
        invalidateSessionHistoryCache,
        flushPendingStreamBlocksForSession,
        resetStreamBlocks,
        setTokenGridForSession,
        setTokenSessionForSession,
        resetStreamingUrlDetector: () => getStreamingUrlDetector().reset(),
        inputInjectionBoundaryOptions: {
          preserveHandled: true,
          preserveSuppressTerminal: true,
        },
      })

      subscribeChatSession({
        sessionKey: streamSessionKey,
        sessionId: target.sessionId,
        aiInstanceId: target.aiInstanceId,
        aiName: target.aiName,
        profileImageUrl: target.profileImageUrl || null,
        source: target.source,
        executionId: target.executionId,
        eventsUrl: target.eventsUrl,
        transcriptOwner: target.transcriptOwner,
        status: target.executionStatus === 'hitl' ? 'hitl' : 'streaming',
        notify: false,
      })

      const ownsChatTranscript = (
        scopedExternalTranscriptOwnerOverride === 'auto' && target.transcriptOwner
          ? target.transcriptOwner
          : resolveExternalStreamTranscriptOwner({
            source: target.source,
            resolvedSessionKey: streamSessionKey,
            streamSessionKey,
            override: scopedExternalTranscriptOwnerOverride,
          })
      ) === 'chat'
      const localMessages = toCoreChatMessages(
        selectStoreSessionMessages(useStore.getState(), streamSessionKey),
        coreMessageCacheRef.current
      )
      const hasStreamingAssistant = localMessages.some(
        (message) => message?.role === 'assistant' && Boolean(message?.isStreaming)
      )
      const alreadyHasCompletedAssistantForExecution = hasCompletedAssistantForExecution(
        localMessages,
        target.executionId
      )
      const controller = new AbortController()
      abortControllersRef.current.set(streamSessionKey, controller)
      executionIdBySessionRef.current.set(streamSessionKey, target.executionId)
      if (isExternalExecutionSource(target.source)) {
        externalExecutionSourceBySessionRef.current[streamSessionKey] = target.source
      } else {
        delete externalExecutionSourceBySessionRef.current[streamSessionKey]
      }
      if (target.transcriptOwner) {
        externalExecutionTranscriptOwnerBySessionRef.current[streamSessionKey] = target.transcriptOwner
      } else {
        delete externalExecutionTranscriptOwnerBySessionRef.current[streamSessionKey]
      }
      const cancelKey = resolveSessionKey(streamSessionKey)
      const shouldCancelImmediately =
        pendingCancelBySessionRef.current.has(streamSessionKey) ||
        pendingCancelBySessionRef.current.has(cancelKey)

      unstable_batchedUpdates(() => {
        const isHitlReentry = target.executionStatus === 'hitl'
        setChatLoading(!isHitlReentry, streamSessionKey)
        setStreamingPhaseForSession(streamSessionKey, {
          phase: isHitlReentry ? 'idle' : 'connecting',
          toolName: null,
          processorName: null,
          step: null,
          startTime: isHitlReentry ? null : Date.now(),
        })

        // A pending HITL turn can have sparse canonical history while its
        // assistant/tool lanes already exist in the execution re-entry snapshot.
        // Keep an owner available for snapshot hydration without repainting the
        // session as actively streaming while the human decision is pending.
        if (ownsChatTranscript && !hasStreamingAssistant && !alreadyHasCompletedAssistantForExecution) {
          addChatMessage(
            {
              role: 'assistant',
              content: '',
              timestamp: new Date().toISOString(),
              isStreaming: true,
              blocks: [],
            },
            streamSessionKey
          )
        }
      })

      // Bind the known execution identity to the live owner before any surface renders.
      patchCurrentTurnAssistantMessage(
        streamSessionKey,
        (message) => buildLiveResponseIdentityPatch(message, { executionId: target.executionId }),
        {
          allowCreate: false,
          allowReuseCompletedCurrentTurnOwner: false,
          eventType: null,
          projectionSource: 'stream_identity_bind',
        }
      )

      if (shouldCancelImmediately) {
        pendingCancelBySessionRef.current.delete(streamSessionKey)
        pendingCancelBySessionRef.current.delete(cancelKey)
        void cancelExecution(target.executionId).catch(() => {
          // Ignore errors - execution may already be done
        })
      }

      let shouldMarkCompletedAfterBenignClose = false
      let pendingExternalStreamError: unknown | null = null

      try {
        await streamExecutionEvents(
          target.executionId,
          (event) => {
            const forward = handleStreamEventRef.current
            if (forward) {
              void Promise.resolve(forward(event as SSEEvent, streamSessionKey))
              return
            }
            handleStreamEvent(event as SSEEvent, streamSessionKey)
          },
          controller.signal,
          target.eventsUrl,
          ({ attempt, maxAttempts, reason, nextDelayMs }) => {
            handleStreamEvent({
              event: 'transport_reconnecting',
              data: {
                execution_id: target.executionId,
                attempt,
                max_attempts: maxAttempts,
                reason,
                next_delay_ms: nextDelayMs,
              },
            }, streamSessionKey)
          }
        )
      } catch (error) {
        if ((error as Error).name !== 'AbortError') {
          const errorSessionKey = resolveSessionKey(streamSessionKey)
          const shouldSuppressErrorUx = shouldTreatStreamErrorAsBenignCompletion(
            error,
            errorSessionKey
          )
          if (shouldSuppressErrorUx) {
            console.info('[ChatCore] External execution stream closed after meaningful output:', error)
            shouldMarkCompletedAfterBenignClose = true
          } else {
            pendingExternalStreamError = error
          }
        }
      } finally {
        const finalSessionKey = resolveSessionKey(streamSessionKey)
        const missingTerminalEvent =
          !hasTerminalEventReceivedForSession(finalSessionKey)
        const finalLocalMessages = toCoreChatMessages(
          selectStoreSessionMessages(useStore.getState(), finalSessionKey),
          coreMessageCacheRef.current
        )
        const terminalEventType =
          streamStateBySessionRef.current[finalSessionKey]?.terminalEventType
        const terminalAssistantProseMissing =
          target.source === 'chat' &&
          ownsChatTranscript &&
          !missingTerminalEvent &&
          isCleanConversationTerminalEventType(terminalEventType) &&
          isLatestAssistantProseMissing(finalLocalMessages)
        const recoveredAuthoritativeHistory =
          missingTerminalEvent || terminalAssistantProseMissing || (
            ownsChatTranscript && target.source === 'chat' && finalLocalMessages.some(hasUnsettledSteeringBubble)
          )
            ? await recoverSessionHistoryIfMoreComplete(finalSessionKey, {
                allowStreamingLocalAssistant: true,
                allowRuntimeFinalityConvergence: true,
              })
            : false
        const currentPhase = streamingPhaseBySessionRef.current[finalSessionKey]
        const preservePendingInputInjectionBoundary = isInputInjectionBoundaryApplied(
          inputInjectionBoundaryStateRef.current,
          finalSessionKey
        )
        const finalizationDecision = resolveExternalExecutionStreamFinalizationDecision({
          missingTerminalEvent,
          recoveredAuthoritativeHistory,
          preservePendingInputInjectionBoundary,
          source: target.source,
          executionStatus: target.executionStatus,
          currentPhase: currentPhase?.phase,
          shouldMarkCompletedAfterBenignClose,
        })
        const shouldSurfaceExternalStreamError = shouldSurfaceExternalExecutionStreamError({
          hasPendingError: pendingExternalStreamError !== null,
          missingTerminalEvent,
          recoveredAuthoritativeHistory,
          hasActionableHitl: Boolean(hitlRequestBySessionRef.current[finalSessionKey]),
          shouldFinalizeLocalStreamState: finalizationDecision.shouldFinalizeLocalStreamState,
        })
        if (shouldSurfaceExternalStreamError) {
          console.error('[ChatCore] External execution stream error:', pendingExternalStreamError)
          if (ownsChatTranscript) {
            patchCurrentTurnAssistantMessage(
              finalSessionKey,
              (prev) => ({
                blocks: appendRuntimeErrorBlock(
                  prev.blocks as unknown as ChatBlock[] | null | undefined,
                  pendingExternalStreamError,
                  'external_execution_stream'
                ),
                isStreaming: false,
              }),
              {
                allowCreate: false,
                allowReuseCompletedCurrentTurnOwner: true,
                eventType: 'execution_error',
              }
            )
          }
          updateChatSubscriptionStatus(finalSessionKey, 'error', { notify: true })
        }
        if (ownsChatTranscript) {
          flushPendingStreamBlocksForSession(finalSessionKey)
        }
        if (finalizationDecision.shouldFinalizeLocalStreamState) {
          if (ownsChatTranscript) {
            finalizeAssistantTurnForSession(finalSessionKey, { eventType: 'external_stream_finally' })
          } else {
            setChatLoading(false, finalSessionKey)
            setStreamingPhaseForSession(finalSessionKey, {
              phase: 'idle',
              toolName: null,
              processorName: null,
              step: null,
              startTime: null,
            })
          }
          if (finalizationDecision.shouldMarkSubscriptionCompleted) {
            updateChatSubscriptionStatus(finalSessionKey, 'completed', { notify: false })
          }
        }
        if (abortControllersRef.current.get(finalSessionKey) === controller) {
          abortControllersRef.current.delete(finalSessionKey)
        }
        if (abortControllersRef.current.get(streamSessionKey) === controller) {
          abortControllersRef.current.delete(streamSessionKey)
        }
        if (executionIdBySessionRef.current.get(finalSessionKey) === target.executionId) {
          executionIdBySessionRef.current.delete(finalSessionKey)
          delete externalExecutionSourceBySessionRef.current[finalSessionKey]
          delete externalExecutionTranscriptOwnerBySessionRef.current[finalSessionKey]
        }
        if (executionIdBySessionRef.current.get(streamSessionKey) === target.executionId) {
          executionIdBySessionRef.current.delete(streamSessionKey)
          delete externalExecutionSourceBySessionRef.current[streamSessionKey]
          delete externalExecutionTranscriptOwnerBySessionRef.current[streamSessionKey]
        }
        if (finalizationDecision.shouldClearInputInjectionBoundary) {
          clearInputInjectionBoundarySessionState(inputInjectionBoundaryStateRef.current, streamSessionKey)
          clearInputInjectionBoundarySessionState(inputInjectionBoundaryStateRef.current, finalSessionKey)
        }
        pendingCancelBySessionRef.current.delete(streamSessionKey)
        pendingCancelBySessionRef.current.delete(finalSessionKey)

        // After any interruption (pipeline_interrupted event OR stream closed without terminal
        // event), rely on the backend's own persistence authority.
        // Manual frontend persistence here causes duplicate messages because the backend
        // already saves the canonical transcript on disconnect/cancel.
        await syncSessionAfterStream(finalSessionKey, target.aiInstanceId, {
          recoverAuthoritativeHistory:
            finalizationDecision.shouldRecoverAuthoritativeHistory ||
            (terminalAssistantProseMissing && !recoveredAuthoritativeHistory),
        })
        if (ownsChatTranscript && finalizationDecision.shouldPruneEmptyAssistantTail) {
          pruneEmptyAssistantTail(finalSessionKey)
        }
      }
}


interface PrimaryChatAI {
  ai_instance_id?: string | null
  name?: string | null
  profile_image_url?: string | null
  [key: string]: unknown
}

export interface ExecutePrimaryChatStreamParams {
  payload: PendingMessagePayload
  state: {
    currentAI: PrimaryChatAI | null
    isScopedRuntime: boolean
    interruptMode: string
    sessionId: string | null
  }
  refs: {
    primaryChatStreamOwnersRef: { current: Map<string, Set<symbol>> }
    streamingContentBySessionRef: { current: Record<string, string> }
    nodeTerminalBySessionRef: { current: Record<string, boolean> }
    inputInjectionBoundaryStateRef: { current: InputInjectionBoundaryRuntimeState }
    tokenSessionBySessionRef: { current: Record<string, TokenSessionState | null> }
    abortControllersRef: { current: Map<string, AbortController> }
    executionIdBySessionRef: { current: Map<string, string> }
    pendingCancelBySessionRef: { current: Set<string> }
    coreMessageCacheRef: { current: WeakMap<object, ChatMessage> }
    streamStateBySessionRef: { current: Record<string, StreamStateEntry> }
    hitlRequestBySessionRef: { current: Record<string, HITLRequest | null> }
    activeSessionKeyRef: { current: string }
    sessionAliasRef: { current: Map<string, string> }
    pendingReplayStartTimersRef: { current: Map<string, ReturnType<typeof setTimeout>> }
  }
  actions: {
    addChatMessage: ChatStore['addChatMessage']
    resolveSessionKey: (sessionKey?: string | null) => string
    clearPendingReplayStartTimer: (...sessionKeys: Array<string | null | undefined>) => void
    handleStreamEvent: (event: SSEEvent, sessionKey: string) => void
    invalidateSessionHistoryCache: (sessionKey?: string | null) => void
    flushPendingStreamBlocksForSession: (sessionKey?: string | null) => void
    resetStreamBlocks: (
      sessionKey: string,
      blocks?: ChatBlock[],
      options?: { preserveExistingStreamingBlocks?: boolean }
    ) => void
    setTokenGridForSession: (sessionKey: string, next: TokenGridState | null) => void
    setTokenSessionForSession: (sessionKey: string, next: TokenSessionState | null) => void
    hasVisibleStreamingAssistantForSession: (sessionKey: string) => boolean
    setLatestUserPendingInputState: (
      state: ChatMessage['pendingInputState'] | null,
      sessionKey?: string | null,
      comparableContent?: string
    ) => void
    subscribeChatSession: ChatStore['subscribeChatSession']
    setChatLoading: (loading: boolean, sessionKey?: string | null) => void
    setStreamingPhaseForSession: (sessionKey: string, phase: StreamingPhase) => void
    shouldTreatStreamErrorAsBenignCompletion: (
      error: unknown,
      sessionKey?: string | null
    ) => boolean
    hasTerminalEventReceivedForSession: (sessionKey?: string | null) => boolean
    patchCurrentTurnAssistantMessage: (
      sessionKey: string | null | undefined,
      updater: Partial<ChatMessage> | ((message: ChatMessage) => Partial<ChatMessage> | null),
      options?: PatchCurrentTurnAssistantOwnerOptions
    ) => unknown
    recoverSessionHistoryIfMoreComplete: (
      sessionKey: string,
      options?: {
        allowStreamingLocalAssistant?: boolean
        allowRuntimeFinalityConvergence?: boolean
        deferEqualIncompleteTerminalProjection?: boolean
      }
    ) => Promise<boolean>
    finalizeAssistantTurnForSession: (
      sessionKey?: string | null,
      options?: { eventType?: string | null }
    ) => void
    updateChatSubscriptionStatus: ChatStore['updateChatSubscriptionStatus']
    startExternalExecutionStream: (target: ExternalExecutionTarget) => Promise<void>
    syncSessionAfterStream: (
      sessionKey: string,
      aiInstanceId?: string | null,
      options?: { recoverAuthoritativeHistory?: boolean }
    ) => Promise<void>
    pruneEmptyAssistantTail: (sessionKey?: string | null) => void
    activateSession: (params: {
      sessionKey: string
      sessionId: string | null
      source: 'user_select' | 'reconcile' | 'restore' | 'draft_reset' | 'seed_reconcile'
    }) => void
    consumePendingMessages: ChatStore['consumePendingMessages']
    replayPrimaryStream: (payload: PendingMessagePayload) => Promise<void>
  }
}

/** Owns primary chat transport, recovery handoff, terminal convergence, and queued replay. */
export async function executePrimaryChatStream({
  payload: {
    aiId,
    sessionId: sessionSnapshot,
    sessionKey,
    messagePayload,
    nonMediaAttachments,
    metadata,
  },
  state: { currentAI, isScopedRuntime, interruptMode, sessionId },
  refs: {
    primaryChatStreamOwnersRef,
    streamingContentBySessionRef,
    nodeTerminalBySessionRef,
    inputInjectionBoundaryStateRef,
    tokenSessionBySessionRef,
    abortControllersRef,
    executionIdBySessionRef,
    pendingCancelBySessionRef,
    coreMessageCacheRef,
    streamStateBySessionRef,
    hitlRequestBySessionRef,
    activeSessionKeyRef,
    sessionAliasRef,
    pendingReplayStartTimersRef,
  },
  actions: {
    addChatMessage,
    resolveSessionKey,
    clearPendingReplayStartTimer,
    handleStreamEvent,
    invalidateSessionHistoryCache,
    flushPendingStreamBlocksForSession,
    resetStreamBlocks,
    setTokenGridForSession,
    setTokenSessionForSession,
    hasVisibleStreamingAssistantForSession,
    setLatestUserPendingInputState,
    subscribeChatSession,
    setChatLoading,
    setStreamingPhaseForSession,
    shouldTreatStreamErrorAsBenignCompletion,
    hasTerminalEventReceivedForSession,
    patchCurrentTurnAssistantMessage,
    recoverSessionHistoryIfMoreComplete,
    finalizeAssistantTurnForSession,
    updateChatSubscriptionStatus,
    startExternalExecutionStream,
    syncSessionAfterStream,
    pruneEmptyAssistantTail,
    activateSession,
    consumePendingMessages,
    replayPrimaryStream,
  },
}: ExecutePrimaryChatStreamParams): Promise<void> {
      if (!aiId) {
        addChatMessage({
          role: 'assistant',
          content: 'Please select an AI instance.',
          timestamp: new Date().toISOString(),
        })
        return
      }

      const streamSessionKey = resolveSessionKey(sessionKey || sessionSnapshot)
      clearPendingReplayStartTimer(streamSessionKey)

      const primaryStreamOwner = Symbol(`primary-chat-stream:${streamSessionKey}`)

      let primaryStreamOwnershipReleased = false
      const releasePrimaryStreamOwnership = (): void => {
        if (primaryStreamOwnershipReleased) return
        primaryStreamOwnershipReleased = true

        let primaryOwnershipChanged = false
        for (const [ownerSessionKey, owners] of primaryChatStreamOwnersRef.current.entries()) {
          if (!owners.delete(primaryStreamOwner)) continue
          primaryOwnershipChanged = true
          if (owners.size === 0) {
            primaryChatStreamOwnersRef.current.delete(ownerSessionKey)
          }
        }
        if (primaryOwnershipChanged) {
          notifyPrimaryChatStreamOwnershipChanged()
        }
      }
      const comparableInputSignature = toComparableUserInputSignature(
        extractPendingPayloadMessage({
          messagePayload,
          metadata,
        } as PendingMessagePayload),
        normalizeMessageMetadata(metadata)
      )
      let sessionIdForStream = sessionSnapshot
      if (!sessionIdForStream) {
        sessionIdForStream = generateClientSessionId()
      }

      let streamExecutionId = ''
      let streamEventsUrl: string | null = null
      let chatStreamRecoveryTarget: ExternalExecutionTarget | null = null
      let shouldMarkCompletedAfterBenignClose = false
      let initialStreamSetupComplete = false
      const bufferedEarlyStreamEvents: SSEEvent[] = []

      const dispatchStreamEventWhenReady = (event: SSEEvent): void => {
        if (!initialStreamSetupComplete) {
          bufferedEarlyStreamEvents.push(event)
          return
        }
        handleStreamEvent(event, streamSessionKey)
      }

      try {
        const primaryStreamOwners = primaryChatStreamOwnersRef.current.get(streamSessionKey) || new Set<symbol>()
        primaryStreamOwners.add(primaryStreamOwner)
        primaryChatStreamOwnersRef.current.set(streamSessionKey, primaryStreamOwners)
        notifyPrimaryChatStreamOwnershipChanged()

        resetStreamStartupState({
          sessionKey: streamSessionKey,
          streamingContentBySession: streamingContentBySessionRef.current,
          nodeTerminalBySession: nodeTerminalBySessionRef.current,
          inputInjectionBoundaryState: inputInjectionBoundaryStateRef.current,
          tokenSessionBySession: tokenSessionBySessionRef.current,
          invalidateSessionHistoryCache,
          flushPendingStreamBlocksForSession,
          resetStreamBlocks,
          setTokenGridForSession,
          setTokenSessionForSession,
          resetStreamingUrlDetector: () => getStreamingUrlDetector().reset(),
        })

        const controller = new AbortController()
        abortControllersRef.current.set(streamSessionKey, controller)
        executionIdBySessionRef.current.delete(streamSessionKey)
        const hasStreamingAssistant = hasVisibleStreamingAssistantForSession(streamSessionKey)

        if (comparableInputSignature.length > 0) {
          setLatestUserPendingInputState(
            null,
            streamSessionKey,
            comparableInputSignature
          )
        }
        const streamPromise = streamChat(
          aiId,
          messagePayload as string | Array<Record<string, unknown>>,
          sessionIdForStream,
          nonMediaAttachments as any,
          metadata as Record<string, unknown> | undefined,
          (event) => dispatchStreamEventWhenReady(event as SSEEvent),
          controller.signal,
          (execId) => {
            streamExecutionId = execId
            streamEventsUrl = `/api/execution/events/${encodeURIComponent(execId)}`
            executionIdBySessionRef.current.set(streamSessionKey, execId)
            // The execution id is known before the first token. Bind it to the live assistant
            // owner here, in the stream lifecycle, so every surface reads the same identity
            // instead of each one waiting for its own server event.
            patchCurrentTurnAssistantMessage(
              streamSessionKey,
              (message) => buildLiveResponseIdentityPatch(message, { executionId: execId }),
              {
                allowCreate: false,
                allowReuseCompletedCurrentTurnOwner: false,
                eventType: null,
                projectionSource: 'stream_identity_bind',
              }
            )
            if (currentAI?.ai_instance_id) {
              subscribeChatSession({
                sessionKey: streamSessionKey,
                sessionId: sessionIdForStream || null,
                aiInstanceId: currentAI.ai_instance_id,
                aiName: (currentAI as { name?: string })?.name,
                profileImageUrl:
                  (currentAI as { profile_image_url?: string })?.profile_image_url || null,
                executionId: execId,
                eventsUrl: streamEventsUrl,
                statusUrl: `/api/execution/status/${encodeURIComponent(execId)}`,
                status: 'streaming',
                notify: false,
              })
            }
            const cancelKey = resolveSessionKey(streamSessionKey)
            const shouldCancel =
              pendingCancelBySessionRef.current.has(streamSessionKey) ||
              pendingCancelBySessionRef.current.has(cancelKey)
            if (shouldCancel) {
              pendingCancelBySessionRef.current.delete(streamSessionKey)
              pendingCancelBySessionRef.current.delete(cancelKey)
              cancelExecution(execId).catch(() => {
                // Ignore errors - execution may already be done
              })
            }
          },
          interruptMode,
          ({ attempt, maxAttempts, reason, nextDelayMs }) => {
            handleStreamEvent({
              event: 'transport_reconnecting',
              data: {
                execution_id: streamExecutionId,
                attempt,
                max_attempts: maxAttempts,
                reason,
                next_delay_ms: nextDelayMs,
              },
            }, streamSessionKey)
          }
        )

        unstable_batchedUpdates(() => {
          setChatLoading(true, streamSessionKey)
          setStreamingPhaseForSession(streamSessionKey, {
            phase: 'connecting',
            toolName: null,
            processorName: null,
            step: null,
            startTime: Date.now(),
          })
          if (!hasStreamingAssistant) {
            addChatMessage({
              role: 'assistant',
              content: '',
              timestamp: new Date().toISOString(),
              isStreaming: true,
              blocks: [],
            }, streamSessionKey)
          }
        })

        if (currentAI?.ai_instance_id) {
          subscribeChatSession({
            sessionKey: streamSessionKey,
            sessionId: sessionIdForStream || null,
            aiInstanceId: currentAI.ai_instance_id,
            aiName: (currentAI as { name?: string })?.name,
            profileImageUrl:
              (currentAI as { profile_image_url?: string })?.profile_image_url || null,
            executionId: streamExecutionId || undefined,
            eventsUrl: streamEventsUrl || undefined,
            statusUrl: streamExecutionId
              ? `/api/execution/status/${encodeURIComponent(streamExecutionId)}`
              : undefined,
            status: 'streaming',
            notify: false,
          })
        }
        initialStreamSetupComplete = true
        for (const event of bufferedEarlyStreamEvents.splice(0)) {
          handleStreamEvent(event, streamSessionKey)
        }

        await streamPromise
      } catch (error) {
        if ((error as Error).name !== 'AbortError') {
          const errorSessionKey = resolveSessionKey(streamSessionKey)
          const shouldSuppressErrorUx = shouldTreatStreamErrorAsBenignCompletion(
            error,
            errorSessionKey
          )
          const recoveryDecision = resolvePrimaryChatStreamRecoveryDecision({
            sessionKey: errorSessionKey,
            sessionId: sessionIdForStream || null,
            streamExecutionId,
            streamEventsUrl,
            currentAI,
            terminalEventReceived: hasTerminalEventReceivedForSession(errorSessionKey),
            shouldSuppressErrorUx,
          })
          chatStreamRecoveryTarget = recoveryDecision.recoveryTarget
          if (chatStreamRecoveryTarget) {
            if (recoveryDecision.logLevel === 'info') {
              console.info('[ChatCore] Primary chat stream closed after meaningful output; reattaching via execution stream:', error)
            } else if (recoveryDecision.logLevel === 'warn') {
              console.warn('[ChatCore] Primary chat stream lost before terminal event; reattaching via execution stream:', error)
            }
          } else if (recoveryDecision.shouldMarkCompletedAfterBenignClose) {
            console.info('Chat stream closed after meaningful output:', error)
            shouldMarkCompletedAfterBenignClose = true
          } else if (recoveryDecision.shouldRenderErrorUx) {
            console.error('Chat error:', error)
            patchCurrentTurnAssistantMessage(
              errorSessionKey,
              (prev) => ({
                blocks: appendRuntimeErrorBlock(
                  prev.blocks as unknown as ChatBlock[] | null | undefined,
                  error,
                  'primary_chat_stream'
                ),
                isStreaming: false,
              }),
              {
                allowCreate: false,
                allowReuseCompletedCurrentTurnOwner: true,
                eventType: 'execution_error',
              }
            )
          }
        }
      } finally {
        try {
          const finalSessionKey = resolveSessionKey(streamSessionKey)
          const missingTerminalEvent = !hasTerminalEventReceivedForSession(finalSessionKey)

          const finalLocalMessages = toCoreChatMessages(
          selectStoreSessionMessages(useStore.getState(), finalSessionKey),
          coreMessageCacheRef.current
        )
        const terminalEventType =
          streamStateBySessionRef.current[finalSessionKey]?.terminalEventType
        const terminalAssistantProseMissing =
          !missingTerminalEvent &&
          isCleanConversationTerminalEventType(terminalEventType) &&
          isLatestAssistantProseMissing(finalLocalMessages)
        const recoveredAuthoritativeHistory =
          missingTerminalEvent || terminalAssistantProseMissing || finalLocalMessages.some(hasUnsettledSteeringBubble)
            ? await recoverSessionHistoryIfMoreComplete(finalSessionKey, {
                allowStreamingLocalAssistant: true,
                allowRuntimeFinalityConvergence: true,
              })
            : false
        const preservePendingInputInjectionBoundary = isInputInjectionBoundaryApplied(
          inputInjectionBoundaryStateRef.current,
          finalSessionKey
        )
        const finalizationDecision = resolvePrimaryChatStreamFinalizationDecision({
          missingTerminalEvent,
          recoveredAuthoritativeHistory,
          preservePendingInputInjectionBoundary,
          hasChatStreamRecoveryTarget: Boolean(chatStreamRecoveryTarget),
          hasActionableHitl: Boolean(hitlRequestBySessionRef.current[finalSessionKey]),
          shouldMarkCompletedAfterBenignClose,
        })
        flushPendingStreamBlocksForSession(finalSessionKey)
        if (finalizationDecision.shouldFinalizeLocalStreamState) {
          finalizeAssistantTurnForSession(finalSessionKey, { eventType: 'primary_stream_finally' })
          if (finalizationDecision.shouldMarkSubscriptionCompleted) {
            updateChatSubscriptionStatus(finalSessionKey, 'completed', { notify: false })
          }
        }
        abortControllersRef.current.delete(finalSessionKey)
        executionIdBySessionRef.current.delete(finalSessionKey)
        if (streamSessionKey !== finalSessionKey) {
          // Entries were registered under streamSessionKey before alias resolution;
          // a leaked entry here keeps hasActiveLocalTurnStream true and would
          // foreign-gate the next backend-initiated turn on this session.
          abortControllersRef.current.delete(streamSessionKey)
          const staleStreamExecutionId = executionIdBySessionRef.current.get(streamSessionKey)
          if (!streamExecutionId || staleStreamExecutionId === streamExecutionId) {
            executionIdBySessionRef.current.delete(streamSessionKey)
          }
          pendingCancelBySessionRef.current.delete(streamSessionKey)
        }
        if (finalizationDecision.shouldClearInputInjectionBoundary) {
          clearInputInjectionBoundarySessionState(inputInjectionBoundaryStateRef.current, streamSessionKey, { preserveHandled: true })
          clearInputInjectionBoundarySessionState(inputInjectionBoundaryStateRef.current, finalSessionKey, { preserveHandled: true })
        }
        pendingCancelBySessionRef.current.delete(finalSessionKey)

        if (chatStreamRecoveryTarget && finalizationDecision.shouldReattachExternalExecutionStream) {
          const externalRecoveryStream = startExternalExecutionStream(chatStreamRecoveryTarget)
          // The external stream synchronously registers its own controller/execution
          // before its first await. From this point it owns live recovery; retaining
          // the primary token would indefinitely block queued steering drains while
          // the UI remains in "Recovering live turn".
          releasePrimaryStreamOwnership()
          await externalRecoveryStream
        } else {
          await syncSessionAfterStream(finalSessionKey, aiId, {
            recoverAuthoritativeHistory:
              finalizationDecision.shouldRecoverAuthoritativeHistory ||
              (terminalAssistantProseMissing && !recoveredAuthoritativeHistory),
          })
          // Prune after history recovery so the assistant bubble is not deleted
          // before server history has a chance to populate it.
          if (finalizationDecision.shouldPruneEmptyAssistantTail) {
            pruneEmptyAssistantTail(finalSessionKey)
          }

          const activeKey = activeSessionKeyRef.current
          const mappedSessionId = sessionAliasRef.current.get(streamSessionKey)
          const hasSessionId = isScopedRuntime ? Boolean(sessionId) : Boolean(useStore.getState().sessionId)
          if (
            !hasSessionId &&
            (activeKey === streamSessionKey || activeKey === finalSessionKey) &&
            mappedSessionId
          ) {
            activateSession({
              sessionKey: mappedSessionId,
              sessionId: mappedSessionId,
              source: 'reconcile',
            })
          }

          const pendingMessages = consumePendingMessages(finalSessionKey, (item) => inFlightSteeringQueueItems.has(item))
          const handledComparableContents = new Set<string>(
            consumeHandledInputInjectionContents(inputInjectionBoundaryStateRef.current, [
              streamSessionKey,
              finalSessionKey,
            ])
          )

          const replayablePendingMessages = pendingMessages.filter((pendingMessage) => {
            const pendingContent = extractPendingPayloadMessage(pendingMessage as PendingMessagePayload)
            const comparablePendingContent = toComparableUserInputSignature(
              pendingContent,
              extractPendingPayloadMetadata(pendingMessage as PendingMessagePayload)
            )
            if (!comparablePendingContent) return true
            return !handledComparableContents.has(comparablePendingContent)
          })

          if (replayablePendingMessages.length > 0) {
            const lastPending = replayablePendingMessages[
              replayablePendingMessages.length - 1
            ] as PendingMessagePayload

            const pendingContent = extractPendingPayloadMessage(lastPending)
            const pendingMetadata = extractPendingPayloadMetadata(lastPending)
            const comparablePendingContent = toComparableUserInputSignature(
              pendingContent,
              pendingMetadata
            )
            if (comparablePendingContent.length > 0) {
              const replaySearchSessionKeys = new Set<string>([streamSessionKey, finalSessionKey])
              for (const aliasKey of sessionAliasRef.current.keys()) {
                if (resolveSessionKey(aliasKey) === finalSessionKey) {
                  replaySearchSessionKeys.add(aliasKey)
                }
              }

              const storeSnapshot = useStore.getState()
              const alreadyVisiblePendingTurn = Array.from(replaySearchSessionKeys).some(
                (candidateSessionKey) => {
                  const normalizedCandidateSessionKey =
                    typeof candidateSessionKey === 'string' ? candidateSessionKey.trim() : ''
                  if (!normalizedCandidateSessionKey) return false

                  const candidateMessages = toCoreChatMessages(
                    selectStoreMessagesBySessionKey(storeSnapshot, normalizedCandidateSessionKey),
                    coreMessageCacheRef.current
                  )
                  return hasPendingOrUnansweredUserTurn(
                    candidateMessages,
                    comparablePendingContent
                  )
                }
              )

              if (!alreadyVisiblePendingTurn) {
                addChatMessage(
                  {
                    role: 'user',
                    content: pendingContent as unknown as string,
                    timestamp: new Date().toISOString(),
                    metadata: pendingMetadata,
                    pendingInputState: 'queued',
                  },
                  finalSessionKey
                )
              }
            }

            // Fix: Ensure we use the latest session ID if available
            // This prevents session loss when user sends a 2nd message while 1st is still initializing
            const currentSessionId = isScopedRuntime ? sessionId : useStore.getState().sessionId
            const mappedSessionId =
              sessionAliasRef.current.get(streamSessionKey) || sessionSnapshot || currentSessionId
            if (!lastPending.sessionId && mappedSessionId) {
              lastPending.sessionId = mappedSessionId
            }

            setLatestUserPendingInputState(
              null,
              finalSessionKey,
              comparablePendingContent
            )
            clearPendingReplayStartTimer(streamSessionKey, finalSessionKey)
            const replayTimerId = setTimeout(() => {
              pendingReplayStartTimersRef.current.delete(finalSessionKey)
              void replayPrimaryStream(lastPending)
            }, 0)
            pendingReplayStartTimersRef.current.set(finalSessionKey, replayTimerId)
          }
        }
        } finally {
          releasePrimaryStreamOwnership()
        }
      }
}
