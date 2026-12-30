import type { LiveTurnReentryCatchupRequest } from '../../streaming/liveTurnReentryCatchup'
import { type Dispatch, type SetStateAction } from 'react'

import type { ChatStore, ChatSubscription } from '../../../../../stores/chatStore'
import useStore from '../../../../../stores/useStore'
import { getStreamingUrlDetector } from '../../../../../hooks/useLinkPreview'
import { logStreamEvent } from '../../../../debug'
import type { ChatBlock, ParallelSlot } from '../../../utils/messageHelpers'
import type { TokenGridState } from '../../../utils/tokenGrid'
import type { TokenSessionState } from '../../../utils/tokenSession'
import type { ViewportArtifactActions } from '../../viewportArtifactBridge'
import type { StreamStateEntry } from '../../runtime/useChatCoreSharedRuntime'
import type { InputInjectionBoundaryRuntimeState } from '../../streaming/inputInjectionBoundary'
import {
  INPUT_INJECTION_TERMINAL_EVENTS,
  clearInputInjectionBoundarySessionState,
  clearInputInjectionSuppressTerminal,
  consumeBufferedInputInjectionSignalEvents,
  consumeDeferredInputInjectionTurnStartData,
  hasDeferredInputInjectionTurnStart,
  hasPendingInputInjection as hasPendingInputInjectionState,
  isAwaitingInputInjectionTerminal,
  isInternalToolInputInjectionData,
  peekDeferredInputInjectionTurnStartData,
  queueBufferedInputInjectionSignalEvent,
  setInputInjectionAwaitingTerminal,
  setInputInjectionSuppressTerminal,
  shouldBufferPendingInputInjectionSignalEvent,
  shouldClearDeferredPreSteeringTerminalSuppression,
  shouldForceInputInjectionBoundaryBeforeDispatch,
  shouldSuppressDeferredPreSteeringTerminal,
  shouldSuppressPreBoundaryInputInjectionSignalEvent,
  stagePendingInputInjectionEventState,
} from '../../streaming/inputInjectionBoundary'
import {
  type CurrentTurnDurableSteeringSource,
  type CurrentTurnProjectionAction,
  type CurrentTurnProjectionMessageUpdater,
} from '../../streaming/currentTurnProjection'
import { dispatchStreamEvent } from '../../streaming/streamEventDispatcher'
import {
  resolveEffectiveStreamTranscriptOwner,
  type ScopedExternalTranscriptOwnerOverride,
  type StreamTranscriptOwner,
} from '../../streaming/externalTranscriptOwner'
import { shouldSyncStreamStateFromOwner } from '../../streaming/streamStateOwnerSyncPolicy'
import { markStreamTransportActivity } from '../../streaming/streamTransportLiveness'
import {
  extractInjectedUserMessage,
  extractInjectedUserMetadata,
} from '../../streaming/inputInjectionPayload'
import type {
  ChatMessage,
  HITLRequest,
  Session,
  SSEEvent,
  SSEEventData,
  StreamingPhase,
} from '../../types'

interface PatchCurrentTurnAssistantOwnerOptions {
  allowCreate?: boolean
  allowReuseCompletedCurrentTurnOwner?: boolean
  requireNewTurnBoundary?: boolean
  initializeNewTurnState?: boolean
  eventType?: string | null
  projectionAction?: CurrentTurnProjectionAction
  projectionSource?: string
}

interface ApplyLiveTurnBlocksOptions {
  defer?: boolean
  eventType?: string | null
  seedFromOwner?: boolean
  ensure?: {
    allowCreate?: boolean
    requireNewTurnBoundary?: boolean
    allowReuseCompletedCurrentTurnOwner?: boolean
    initializeNewTurnState?: boolean
    incomingTraceKey?: string | null
  }
  patch?: {
    allowCreate?: boolean
    allowReuseCompletedCurrentTurnOwner?: boolean
    projectionAction?: CurrentTurnProjectionAction
    projectionSource?: string
  }
}

export interface ExecuteChatStreamEventParams {
  event: SSEEvent
  sessionKey: string
  state: {
    debugMode: boolean
    editModeEnabled: boolean
    isScopedRuntime: boolean
    sessionId: string | null
    scopedExternalTranscriptOwnerOverride: ScopedExternalTranscriptOwnerOverride
    chatSubscriptionsRecord: Record<string, ChatSubscription>
  }
  refs: {
    streamTransportActivityBySessionRef: { current: Record<string, number> }
    inputInjectionBoundaryStateRef: { current: InputInjectionBoundaryRuntimeState }
    externalExecutionSourceBySessionRef: { current: Record<string, 'trigger' | 'delegation'> }
    externalExecutionTranscriptOwnerBySessionRef: { current: Record<string, StreamTranscriptOwner> }
    executionIdBySessionRef: { current: Map<string, string> }
    abortControllersRef: { current: Map<string, AbortController> }
    streamingPhaseBySessionRef: { current: Record<string, StreamingPhase> }
    activeSessionKeyRef: { current: string }
    streamingContentBySessionRef: { current: Record<string, string> }
    nodeTerminalBySessionRef: { current: Record<string, boolean> }
    tokenGridBySessionRef: { current: Record<string, TokenGridState | null> }
    tokenSessionBySessionRef: { current: Record<string, TokenSessionState | null> }
    sessionAliasRef: { current: Map<string, string> }
  }
  actions: {
    resolveSessionKey: (sessionKey?: string | null) => string
    shouldSkipDuplicateStreamEvent: (
      sessionKey: string,
      eventType: string | null | undefined,
      data: SSEEventData | undefined
    ) => boolean
    flushPendingStreamBlocksForSession: (sessionKey?: string | null) => void
    invalidateSessionHistoryCache: (sessionKey?: string | null) => void
    setStreamingPhaseForSession: (sessionKey: string, phase: StreamingPhase) => void
    applySyntheticUserTurnBoundary: (
      sessionKey: string,
      userMessage: unknown,
      userMetadata?: ChatMessage['metadata']
    ) => void
    commitAcceptedInputInjectionState: (
      sessionKey: string,
      data: SSEEventData | undefined
    ) => unknown
    getStreamState: (sessionKey: string) => StreamStateEntry
    patchCurrentTurnAssistantMessage: (
      sessionKey: string | null | undefined,
      updater: Partial<ChatMessage> | ((message: ChatMessage) => Partial<ChatMessage> | null),
      options?: PatchCurrentTurnAssistantOwnerOptions
    ) => unknown
    syncStreamStateBlocksFromOwner: (sessionKey?: string | null) => void
    updateChatSubscriptionStatus: ChatStore['updateChatSubscriptionStatus']
    admitDurableSteeringBoundary: (
      source: CurrentTurnDurableSteeringSource,
      value: unknown,
      sessionKey: string
    ) => void
    requestLiveTurnReentryCatchup: (request: LiveTurnReentryCatchupRequest) => void
    updateParallelSlot: (
      groupId: string,
      nodeId: string,
      updater: (slot: ParallelSlot) => ParallelSlot,
      expectedNodes?: string[],
      sessionKey?: string | null
    ) => boolean
    applyStreamBlocksToLastMessage: (
      event: SSEEvent,
      sessionKey?: string | null,
      options?: { defer?: boolean; preferNewTurnPlaceholder?: boolean }
    ) => { blocks: ChatBlock[]; status: unknown; meta: unknown } | null
    handleToolLifecycle: (
      toolName: string,
      toolCallId?: string,
      terminalResult?: boolean,
      sessionKey?: string
    ) => void
    handleToolResultArtifactData: (artifactData: Record<string, unknown>) => void
    registerHitlRequest: (
      incoming: Partial<HITLRequest> | null,
      sessionKey?: string | null,
      options?: { reveal?: boolean }
    ) => void
    setChatLoading: (loading: boolean, sessionKey?: string | null) => void
    setHitlForSession: (sessionKey: string, request: HITLRequest | null, visible: boolean) => void
    clearHitlForSessionIfResumeToken: (
      sessionKey: string,
      resumeToken: string,
      nextSubscriptionStatus?: 'idle' | 'streaming'
    ) => boolean
    getScopedViewportActions: (options?: { ensureScopeForCreate?: boolean }) => ViewportArtifactActions
    setTokenGridForSession: (sessionKey: string, next: TokenGridState | null) => void
    setTokenSessionForSession: (sessionKey: string, next: TokenSessionState | null) => void
    ensureParallelContainer: (
      groupId: string,
      expectedNodes?: string[],
      sessionKey?: string | null
    ) => void
    resetExecutionState: () => void
    resetStreamBlocks: (
      sessionKey: string,
      blocks?: ChatBlock[],
      options?: { preserveExistingStreamingBlocks?: boolean }
    ) => void
    scheduleExecutionReset: (delayMs?: number) => void
    finalizeExecutionProgressForSession: (sessionKey?: string | null) => void
    finalizeAssistantTurnForSession: (
      sessionKey?: string | null,
      options?: { eventType?: string | null }
    ) => void
    applyLiveTurnBlocksThroughGate: (
      sessionKey: string | null | undefined,
      compute: (baseBlocks: ChatBlock[], key: string) => ChatBlock[],
      options: ApplyLiveTurnBlocksOptions
    ) => unknown
    markTerminalEventReceivedForSession: (
      sessionKey?: string | null,
      eventType?: string
    ) => void
    migrateSessionKey: (fromKey: string, toKey: string) => void
    migrateChatSubscriptionKey: ChatStore['migrateChatSubscriptionKey']
    moveStreamSessionRefs: (fromKey: string, toKey: string) => void
    activateSession: (params: {
      sessionKey: string
      sessionId: string | null
      source: 'user_select' | 'reconcile' | 'restore' | 'draft_reset' | 'seed_reconcile'
    }) => void
    syncSessionDataId: (sessionId: string | null) => void
    setSessions: Dispatch<SetStateAction<Session[]>>
    handleGraphSSEEvent: (eventType: string, data: Record<string, unknown>) => void
    handleGraphExecutionEvent: (eventType: string, data: Record<string, unknown>) => void
    handleInputInjectionTurnStart: (
      sessionKey: string,
      data: SSEEventData | undefined
    ) => void
    closeVisibleStreamingAssistantsForSession: (sessionKey?: string | null) => string
  }
}

/** Owns ordered stream ingress, input-injection boundary admission, and dispatcher port assembly. */
export function executeChatStreamEvent({
  event,
  sessionKey,
  state: {
    debugMode,
    editModeEnabled,
    isScopedRuntime,
    sessionId,
    scopedExternalTranscriptOwnerOverride,
    chatSubscriptionsRecord,
  },
  refs: {
    streamTransportActivityBySessionRef,
    inputInjectionBoundaryStateRef,
    externalExecutionSourceBySessionRef,
    externalExecutionTranscriptOwnerBySessionRef,
    executionIdBySessionRef,
    abortControllersRef,
    streamingPhaseBySessionRef,
    activeSessionKeyRef,
    streamingContentBySessionRef,
    nodeTerminalBySessionRef,
    tokenGridBySessionRef,
    tokenSessionBySessionRef,
    sessionAliasRef,
  },
  actions: {
    resolveSessionKey,
    shouldSkipDuplicateStreamEvent,
    flushPendingStreamBlocksForSession,
    invalidateSessionHistoryCache,
    setStreamingPhaseForSession,
    applySyntheticUserTurnBoundary,
    commitAcceptedInputInjectionState,
    getStreamState,
    patchCurrentTurnAssistantMessage,
    syncStreamStateBlocksFromOwner,
    updateChatSubscriptionStatus,
    admitDurableSteeringBoundary,
    requestLiveTurnReentryCatchup,
    updateParallelSlot,
    applyStreamBlocksToLastMessage,
    handleToolLifecycle,
    handleToolResultArtifactData,
    registerHitlRequest,
    setChatLoading,
    setHitlForSession,
    clearHitlForSessionIfResumeToken,
    getScopedViewportActions,
    setTokenGridForSession,
    setTokenSessionForSession,
    ensureParallelContainer,
    resetExecutionState,
    resetStreamBlocks,
    scheduleExecutionReset,
    finalizeExecutionProgressForSession,
    finalizeAssistantTurnForSession,
    applyLiveTurnBlocksThroughGate,
    markTerminalEventReceivedForSession,
    migrateSessionKey,
    migrateChatSubscriptionKey,
    moveStreamSessionRefs,
    activateSession,
    syncSessionDataId,
    setSessions,
    handleGraphSSEEvent,
    handleGraphExecutionEvent,
    handleInputInjectionTurnStart,
    closeVisibleStreamingAssistantsForSession,
  },
}: ExecuteChatStreamEventParams): void {
      logStreamEvent(event)

      const streamSessionKey = sessionKey
      const resolvedSessionKey = resolveSessionKey(sessionKey)
      // Delivery is the only evidence that this session's transport is alive.
      // Stamp before any early return so a stream that is only producing
      // duplicate or ignored events still counts as delivering.
      markStreamTransportActivity(streamTransportActivityBySessionRef.current, resolvedSessionKey)
      const eventType = event.event || event.type
      const data = event.data as SSEEventData | undefined
      if (shouldSkipDuplicateStreamEvent(resolvedSessionKey, eventType, data)) {
        if (debugMode) {
          console.debug('[SSE Dedup] duplicate event skipped:', eventType)
        }
        return
      }

      if (eventType === 'session_compaction_summary') {
        flushPendingStreamBlocksForSession(resolvedSessionKey)
        invalidateSessionHistoryCache(resolvedSessionKey)
        setStreamingPhaseForSession(resolvedSessionKey, {
          phase: 'idle',
          toolName: null,
          processorName: null,
          step: null,
          startTime: null,
        })
        applySyntheticUserTurnBoundary(
          resolvedSessionKey,
          extractInjectedUserMessage(data),
          extractInjectedUserMetadata(data)
        )
        return
      }

      if (eventType === 'input_injection') {
        if (isInternalToolInputInjectionData(data)) {
          clearInputInjectionBoundarySessionState(inputInjectionBoundaryStateRef.current, resolvedSessionKey, {
            preserveHandled: true,
            preserveSuppressTerminal: false,
          })
          return
        }

        stagePendingInputInjectionEventState(
          inputInjectionBoundaryStateRef.current,
          resolvedSessionKey,
          data
        )
        return
      }

      if (eventType === 'input_consumed') {
        // input_consumed means the injected user input has been accepted into the
        // pending turn chain; it does not mean the next assistant turn has started.
        // Opening a synthetic boundary here lets the previous turn's terminal tail
        // patch the new assistant bubble and causes duplicated pre-steering output.
        commitAcceptedInputInjectionState(resolvedSessionKey, data)
        return
      }

      const hasPendingInputInjection = hasPendingInputInjectionState(
        inputInjectionBoundaryStateRef.current,
        resolvedSessionKey
      )
      const awaitingInputInjectionTerminal = isAwaitingInputInjectionTerminal(
        inputInjectionBoundaryStateRef.current,
        resolvedSessionKey
      )
      const dispatchResolvedStreamEvent = (
        resolvedEvent: SSEEvent,
        resolvedEventType: string | null | undefined,
        resolvedData: SSEEventData | undefined
      ): void => {
        const streamState = getStreamState(resolvedSessionKey)
        const streamSubscription =
          chatSubscriptionsRecord[resolvedSessionKey] || chatSubscriptionsRecord[streamSessionKey]
        const explicitExternalSource =
          externalExecutionSourceBySessionRef.current[resolvedSessionKey] ||
          externalExecutionSourceBySessionRef.current[streamSessionKey]
        const streamSource = explicitExternalSource || streamSubscription?.source
        // The backend declares transcript ownership on the subscription itself
        // (sessions.ts: delegation/trigger -> 'chat'). The ref map is only filled by
        // streams this client started, so a stream adopted from store sync left it
        // empty and the resolver defaulted a delegation stream to 'activity',
        // discarding every content event. Honor the declared owner as a fallback.
        const declaredTranscriptOwner =
          streamSubscription?.transcriptOwner ||
          chatSubscriptionsRecord[streamSessionKey]?.transcriptOwner
        const transcriptOwner = resolveEffectiveStreamTranscriptOwner({
          refOwner:
            externalExecutionTranscriptOwnerBySessionRef.current[resolvedSessionKey] ||
            externalExecutionTranscriptOwnerBySessionRef.current[streamSessionKey],
          declaredOwner: declaredTranscriptOwner,
          source: streamSource,
          resolvedSessionKey,
          streamSessionKey,
          override: scopedExternalTranscriptOwnerOverride,
        })
        const allowCurrentTurnPatchCreate = !hasPendingInputInjection && !awaitingInputInjectionTerminal
        const updateStreamingAssistantMessage = (
          updater: unknown,
          targetSessionKey?: string | null
        ): void => {
          const ownerSessionKey = targetSessionKey ?? resolvedSessionKey
          // A dispatcher-owned reducer may enrich/reshape the current owner while
          // a token snapshot is still waiting for its paint-cadence commit. Land
          // that ordered token prefix first so no older callback remains queued
          // behind the richer direct owner mutation.
          flushPendingStreamBlocksForSession(ownerSessionKey)
          patchCurrentTurnAssistantMessage(
            ownerSessionKey,
            updater as any,
            {
              allowCreate: allowCurrentTurnPatchCreate,
              allowReuseCompletedCurrentTurnOwner: true,
              eventType: resolvedEventType || null,
              projectionSource: 'stream_dispatcher',
            }
          )
          if (shouldSyncStreamStateFromOwner(resolvedEventType)) {
            syncStreamStateBlocksFromOwner(ownerSessionKey)
          }
        }
        const applyCurrentTurnProjectionAction: CurrentTurnProjectionMessageUpdater = (
          action,
          updater,
          targetSessionKey,
          options = {}
        ): void => {
          const ownerSessionKey = targetSessionKey ?? resolvedSessionKey
          flushPendingStreamBlocksForSession(ownerSessionKey)
          patchCurrentTurnAssistantMessage(
            ownerSessionKey,
            updater as any,
            {
              allowCreate: action !== 'patchUsageMetadata' && action !== 'bindLiveResponseIdentity' && allowCurrentTurnPatchCreate,
              allowReuseCompletedCurrentTurnOwner: action !== 'bindLiveResponseIdentity',
              eventType: options.eventType || resolvedEventType || null,
              projectionAction: action,
              projectionSource: options.source || 'stream_dispatcher_action',
            }
          )
          if (shouldSyncStreamStateFromOwner(resolvedEventType)) {
            syncStreamStateBlocksFromOwner(ownerSessionKey)
          }
        }
        dispatchStreamEvent({
          event: resolvedEvent,
          streamSessionKey,
          resolvedSessionKey,
          eventType: resolvedEventType,
          data: resolvedData,
          currentExecutionId:
            executionIdBySessionRef.current.get(resolvedSessionKey) ||
            executionIdBySessionRef.current.get(streamSessionKey) ||
            null,
          hasActiveLocalTurnStream:
            abortControllersRef.current.has(resolvedSessionKey) ||
            abortControllersRef.current.has(streamSessionKey) ||
            executionIdBySessionRef.current.has(resolvedSessionKey) ||
            executionIdBySessionRef.current.has(streamSessionKey),
          streamState,
          debugMode,
          currentStreamingPhase: streamingPhaseBySessionRef.current[resolvedSessionKey],
          activeSessionKey: activeSessionKeyRef.current,
          currentSessionId: isScopedRuntime ? sessionId : useStore.getState().sessionId,
          updateChatSubscriptionStatus,
          updateLastChatMessage: updateStreamingAssistantMessage as (updater: unknown, sessionKey?: string | null) => void,
          applyCurrentTurnProjectionAction,
          admitDurableSteeringBoundary,
          requestLiveTurnReentryCatchup,
          streamingContentBySession: streamingContentBySessionRef.current,
          updateParallelSlot,
          setStreamingPhaseForSession,
          applyStreamBlocksToLastMessage,
          onToolLifecycle: handleToolLifecycle,
          onToolResultArtifactData: handleToolResultArtifactData,
          nodeIsTerminal: nodeTerminalBySessionRef.current[resolvedSessionKey],
          detectAndPrefetchStreamingUrls: (content: string) => {
            getStreamingUrlDetector().detectAndPrefetch(content)
          },
          registerHitlRequest,
          setChatLoading,
          setHitlForSession,
          clearHitlForSessionIfResumeToken,
          getViewportActions: () => {
            return getScopedViewportActions({ ensureScopeForCreate: true })
          },
          tokenGridBySession: tokenGridBySessionRef.current,
          tokenSessionBySession: tokenSessionBySessionRef.current,
          setTokenGridForSession,
          setTokenSessionForSession,
          setNodeTerminal: (targetSessionKey, isTerminal) => {
            nodeTerminalBySessionRef.current[targetSessionKey] = isTerminal
          },
          ensureParallelContainer,
          resetExecutionState,
          resetStreamBlocks,
          scheduleExecutionReset,
          flushPendingStreamBlocksForSession,
          finalizeExecutionProgressForSession,
          finalizeAssistantTurnForSession,
          patchCurrentTurnAssistantBlocks: (sessionKey, updater, options) => {
            applyLiveTurnBlocksThroughGate(
              sessionKey,
              (blocks) => updater(blocks),
              {
                eventType: options?.eventType ?? resolvedEventType ?? null,
                ensure: {
                  allowCreate: options?.allowCreate ?? true,
                  allowReuseCompletedCurrentTurnOwner:
                    options?.allowReuseCompletedCurrentTurnOwner ?? true,
                },
                patch: options,
              }
            )
          },
          patchCurrentTurnAssistantMessage,
          markTerminalEventReceived: (sessionKey: string, evtType?: string) => markTerminalEventReceivedForSession(sessionKey, evtType),
          hasSessionAlias: (key) => sessionAliasRef.current.has(key),
          setSessionAlias: (from, to) => sessionAliasRef.current.set(from, to),
          migrateSessionKey,
          migrateChatSubscriptionKey,
          moveStreamSessionRefs,
          activateSession,
          syncSessionDataId,
          setSessions,
          editModeEnabled,
          handleGraphSSEEvent: handleGraphSSEEvent as (eventType: string, data?: Record<string, unknown>) => void,
          handleGraphExecutionEvent: handleGraphExecutionEvent as (eventType: string, data?: Record<string, unknown>) => void,
          transcriptOwner,
        })
      }
      let inputInjectionBoundaryApplied = false

      if (eventType === 'input_injection_turn_start' && hasPendingInputInjection) {
        // input_injection_turn_start is the explicit runtime boundary for the
        // post-steering assistant turn. The backend emits it immediately before
        // the next recursion micro-step, and there may be no separate
        // pre-boundary pipeline terminal event. Waiting for terminal here keeps
        // the old assistant bubble active and lets post-steering tool/thinking
        // snapshots render into the stale pre-steering owner until refresh.
        if (awaitingInputInjectionTerminal) {
          setInputInjectionSuppressTerminal(inputInjectionBoundaryStateRef.current, resolvedSessionKey)
        }
        handleInputInjectionTurnStart(resolvedSessionKey, data)
        inputInjectionBoundaryApplied = true
        return
      }

      if (
        eventType === 'pipeline_start' &&
        hasPendingInputInjection
      ) {
        // Some runtimes use pipeline_start as the first concrete post-steering
        // turn signal. Treat it as the same boundary instead of buffering behind
        // a terminal event that may never exist for the pre-steering slice.
        // Unlike explicit input_injection_turn_start, pipeline_start is itself a
        // pipeline lifecycle owner; suppressing the next terminal here would swallow
        // the real post-steering final response for fast no-token turns.
        handleInputInjectionTurnStart(resolvedSessionKey, data)
        inputInjectionBoundaryApplied = true
      }

      const hasDeferredInputInjectionTurnStartForSession = hasDeferredInputInjectionTurnStart(
        inputInjectionBoundaryStateRef.current,
        resolvedSessionKey
      )
      if (shouldBufferPendingInputInjectionSignalEvent({
        eventType,
        hasPendingInputInjection,
        awaitingInputInjectionTerminal,
        hasDeferredInputInjectionTurnStart: hasDeferredInputInjectionTurnStartForSession,
      })) {
        queueBufferedInputInjectionSignalEvent(inputInjectionBoundaryStateRef.current, resolvedSessionKey, event)
        return
      }

      if (shouldSuppressPreBoundaryInputInjectionSignalEvent({
        eventType,
        hasPendingInputInjection,
        awaitingInputInjectionTerminal,
        hasDeferredInputInjectionTurnStart: hasDeferredInputInjectionTurnStartForSession,
      })) {
        return
      }

      let bufferedInputInjectionSignalEvents: SSEEvent[] = []
      let shouldApplyDeferredInputInjectionTurnStartAfterDispatch = false
      if (
        INPUT_INJECTION_TERMINAL_EVENTS.has(eventType || '') &&
        hasPendingInputInjection &&
        awaitingInputInjectionTerminal
      ) {
        setInputInjectionAwaitingTerminal(inputInjectionBoundaryStateRef.current, resolvedSessionKey, false)
        shouldApplyDeferredInputInjectionTurnStartAfterDispatch =
          hasDeferredInputInjectionTurnStart(inputInjectionBoundaryStateRef.current, resolvedSessionKey)
        bufferedInputInjectionSignalEvents = consumeBufferedInputInjectionSignalEvents(
          inputInjectionBoundaryStateRef.current,
          resolvedSessionKey
        )

        // This terminal event belongs to the pre-steering assistant turn. Do not route it
        // through the normal current-turn owner resolver after the injected user message,
        // because that would mint an extra assistant bubble between the steering user turn
        // and the real post-steering assistant stream.
        closeVisibleStreamingAssistantsForSession(resolvedSessionKey)

        if (shouldApplyDeferredInputInjectionTurnStartAfterDispatch || bufferedInputInjectionSignalEvents.length > 0) {
          const deferredTurnStartData =
            peekDeferredInputInjectionTurnStartData(inputInjectionBoundaryStateRef.current, resolvedSessionKey)
          handleInputInjectionTurnStart(resolvedSessionKey, deferredTurnStartData)
          inputInjectionBoundaryApplied = true
        }

        if (bufferedInputInjectionSignalEvents.length > 0) {
          bufferedInputInjectionSignalEvents.forEach((bufferedEvent) => {
            const bufferedEventType = bufferedEvent.event || bufferedEvent.type
            dispatchResolvedStreamEvent(
              bufferedEvent,
              bufferedEventType,
              bufferedEvent.data as SSEEventData | undefined
            )
          })
        }
        return
      }

      if (shouldSuppressDeferredPreSteeringTerminal(
        inputInjectionBoundaryStateRef.current,
        resolvedSessionKey,
        eventType
      )) {
        clearInputInjectionSuppressTerminal(inputInjectionBoundaryStateRef.current, resolvedSessionKey)
        return
      }

      if (shouldClearDeferredPreSteeringTerminalSuppression(
        inputInjectionBoundaryStateRef.current,
        resolvedSessionKey,
        eventType
      )) {
        clearInputInjectionSuppressTerminal(inputInjectionBoundaryStateRef.current, resolvedSessionKey)
      }

      const awaitingInputInjectionTerminalAfterEvent = isAwaitingInputInjectionTerminal(
        inputInjectionBoundaryStateRef.current,
        resolvedSessionKey
      )
      if (shouldForceInputInjectionBoundaryBeforeDispatch({
        eventType,
        hasPendingInputInjection,
        inputInjectionBoundaryApplied,
        awaitingInputInjectionTerminalAfterEvent,
      })) {
        const deferredTurnStartData = consumeDeferredInputInjectionTurnStartData(
          inputInjectionBoundaryStateRef.current,
          resolvedSessionKey
        )
        handleInputInjectionTurnStart(resolvedSessionKey, deferredTurnStartData || data)
        inputInjectionBoundaryApplied = true
      }

      dispatchResolvedStreamEvent(event, eventType, data)

      if (
        (shouldApplyDeferredInputInjectionTurnStartAfterDispatch ||
          bufferedInputInjectionSignalEvents.length > 0) &&
        !inputInjectionBoundaryApplied
      ) {
        const deferredTurnStartData =
          peekDeferredInputInjectionTurnStartData(inputInjectionBoundaryStateRef.current, resolvedSessionKey)
        handleInputInjectionTurnStart(resolvedSessionKey, deferredTurnStartData)
        inputInjectionBoundaryApplied = true
      }

      if (bufferedInputInjectionSignalEvents.length > 0) {
        bufferedInputInjectionSignalEvents.forEach((bufferedEvent) => {
          const bufferedEventType = bufferedEvent.event || bufferedEvent.type
          dispatchResolvedStreamEvent(
            bufferedEvent,
            bufferedEventType,
            bufferedEvent.data as SSEEventData | undefined
          )
        })
      }
}

export default executeChatStreamEvent
