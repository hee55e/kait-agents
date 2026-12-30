import type { LiveTurnReentryCatchupRequest } from './liveTurnReentryCatchup'
import type {
  ChatBlock,
  ParallelSlot,
} from '../../utils/messageHelpers'
import type {
  ChatMessage,
  HITLRequest,
  Session,
  SSEEvent,
  SSEEventData,
  StreamingPhase,
} from '../types'
import { handleHitlStreamEvent } from './hitlEvents'
import { handlePipelineRuntimeStreamEvent } from './pipelineRuntimeEvents'
import { handleSessionGraphStreamEvent } from './sessionGraphEvents'
import { applySubscriptionStatusFromEvent } from './subscriptionStatus'
import { isBrowserAuthId, RESPONSE_LOGIN_READY_EVENT, type ResponseLoginReady } from '../../contracts/browserAuth'
import { buildLiveResponseIdentityPatch } from './liveResponseIdentity'
import { handleTokenStreamEvent } from './tokenEvents'
import { handleTokenUsageStreamEvent } from './tokenUsageEvents'
import { handleToolStreamEvent } from './toolEvents'
import { handleVisualArtifactStreamEvent } from './visualArtifactEvents'
import {
  applyCurrentTurnProjectionJournalDelta,
  classifyCurrentTurnProjectionAction,
  describeCurrentTurnProjectionReducerEvent,
  hydrateCurrentTurnProjectionSnapshot,
  markCurrentTurnProjectionResetRequired,
  type CurrentTurnDurableSteeringSource,
  type CurrentTurnProjectionAction,
  type CurrentTurnProjectionMessageUpdater,
} from './currentTurnProjection'
import { handleWorkerFactStudioSegments } from './workerFactSegments'
import { getActiveStreamingDiagnosticsRecorder } from '../../utils/streaming/streamDiagnostics'
import type { TokenGridState } from '../../utils/tokenGrid'
import type { TokenSessionState } from '../../utils/tokenSession'

interface StreamStateLike {
  blocks: ChatBlock[]
  hasTokens: boolean
  [key: string]: unknown
}

type UpdateParallelSlot = (
  groupId: string,
  nodeId: string,
  updater: (slot: ParallelSlot) => ParallelSlot,
  expectedNodes?: string[],
  sessionKey?: string | null
) => boolean

interface DispatchStreamEventParams {
  transcriptOwner?: 'chat' | 'activity'
  event: SSEEvent
  streamSessionKey: string
  resolvedSessionKey: string
  /** Execution id that owns the session's currently streaming turn, if known. */
  currentExecutionId?: string | null
  /** True while this client owns an actively streaming turn for the session. */
  hasActiveLocalTurnStream?: boolean
  eventType: string | null | undefined
  data: SSEEventData | undefined
  streamState: StreamStateLike
  debugMode: boolean
  currentStreamingPhase: StreamingPhase | undefined
  activeSessionKey: string
  currentSessionId: string | null
  updateChatSubscriptionStatus: (
    sessionKey: string,
    status: 'idle' | 'streaming' | 'hitl' | 'completed' | 'error',
    options?: { notify?: boolean }
  ) => void
  updateLastChatMessage: (updater: unknown, sessionKey?: string | null) => void
  applyCurrentTurnProjectionAction?: CurrentTurnProjectionMessageUpdater

  admitDurableSteeringBoundary?: (
    source: CurrentTurnDurableSteeringSource,
    value: unknown,
    sessionKey: string
  ) => void
  /**
   * Asks the session-level catch-up runner to close a recorded `journal_gap`
   * by re-requesting durable journal deltas (seq range). The runner reads the
   * projection cursor itself, so this is a cheap probe on every re-entry event.
   */
  requestLiveTurnReentryCatchup?: (request: LiveTurnReentryCatchupRequest) => void
  streamingContentBySession: Record<string, string>
  updateParallelSlot: UpdateParallelSlot
  setStreamingPhaseForSession: (sessionKey: string, phase: StreamingPhase) => void
  applyStreamBlocksToLastMessage: (
    event: SSEEvent,
    sessionKey?: string | null,
    options?: { defer?: boolean; preferNewTurnPlaceholder?: boolean }
  ) => { blocks: ChatBlock[]; status: unknown; meta: unknown } | null
  onToolLifecycle: (
    toolName: string,
    toolCallId?: string,
    terminalResult?: boolean,
    sessionKey?: string
  ) => void
  onToolResultArtifactData: (artifactData: Record<string, unknown>) => void
  nodeIsTerminal: boolean | undefined
  detectAndPrefetchStreamingUrls: (content: string) => void
  registerHitlRequest: (
    incoming: Partial<HITLRequest> | null,
    sessionKey?: string | null,
    options?: { reveal?: boolean }
  ) => void
  setChatLoading: (loading: boolean, sessionKey?: string | null) => void
  setHitlForSession: (sessionKey: string, request: HITLRequest | null, visible: boolean) => void
  clearHitlForSessionIfResumeToken?: (
    sessionKey: string,
    resumeToken: string,
    nextSubscriptionStatus?: 'idle' | 'streaming'
  ) => boolean
  getViewportActions: () => {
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
  tokenGridBySession: Record<string, TokenGridState | null>
  tokenSessionBySession: Record<string, TokenSessionState | null>
  setTokenGridForSession: (sessionKey: string, next: TokenGridState | null) => void
  setTokenSessionForSession: (
    sessionKey: string,
    next: TokenSessionState | null
  ) => void
  finalizeExecutionProgressForSession: (sessionKey: string) => void
  finalizeAssistantTurnForSession: (
    sessionKey: string,
    options?: { eventType?: string | null }
  ) => void
  patchCurrentTurnAssistantBlocks: (
    sessionKey: string | null | undefined,
    updater: (blocks: ChatBlock[]) => ChatBlock[],
    options?: {
      allowCreate?: boolean
      allowReuseCompletedCurrentTurnOwner?: boolean
      eventType?: string | null
      projectionAction?: CurrentTurnProjectionAction
    }
  ) => void
  patchCurrentTurnAssistantMessage: (
    sessionKey: string | null | undefined,
    updater: any,
    options?: { allowCreate?: boolean; allowReuseCompletedCurrentTurnOwner?: boolean; eventType?: string | null }
  ) => void
  markTerminalEventReceived?: (sessionKey: string) => void
  setNodeTerminal: (sessionKey: string, isTerminal: boolean) => void
  ensureParallelContainer: (
    groupId: string,
    expectedNodes?: string[],
    sessionKey?: string | null
  ) => void
  flushPendingStreamBlocksForSession: (sessionKey?: string | null) => void
  resetExecutionState: () => void
  resetStreamBlocks: (sessionKey: string, blocks?: ChatBlock[]) => void
  scheduleExecutionReset: () => void
  hasSessionAlias: (key: string) => boolean
  setSessionAlias: (from: string, to: string) => void
  migrateSessionKey: (from: string, to: string) => void
  migrateChatSubscriptionKey: (from: string, to: string) => void
  moveStreamSessionRefs: (from: string, to: string) => void
  activateSession: (params: {
    sessionKey: string
    sessionId: string | null
    source: 'reconcile'
  }) => void
  syncSessionDataId: (sessionId: string | null) => void
  setSessions: (updater: (prev: Session[]) => Session[]) => void
  editModeEnabled: boolean
  handleGraphSSEEvent: (eventType: string, data?: SSEEventData) => void
  handleGraphExecutionEvent: (eventType: string, data?: SSEEventData) => void
}

const TERMINAL_EXECUTION_PROGRESS_EVENTS = new Set<string>([
  'execution_complete',
  'execution_error',
  'execution_timeout',
  'execution_interrupted',
  'execution_paused',
])
const DEFERRED_BLOCK_EVENT_TYPES = new Set<string>([
  'content_chunk',
  'final_chunk',
  'thinking',
  'intermediate_token',
  'llm_token',
])

const PIPELINE_TERMINAL_EVENTS = new Set<string>([
  'pipeline_end',
  'pipeline_complete',
  'pipeline_interrupted',
])

const KNOWN_NOOP_REDUCER_EVENTS = new Set<string>([
  'connected',
  'heartbeat',
  'keepalive',
])

const ACTIVITY_OWNER_CURRENT_TURN_PROJECTION_EVENTS = new Set<string>()

function isActivityOnlyTranscript(params: DispatchStreamEventParams): boolean {
  if (params.transcriptOwner !== 'activity') return false
  const eventType = typeof params.eventType === 'string' ? params.eventType.trim() : ''
  // Activity-owned executions never project transcript content into the selected
  // chat. Durable history/session recovery remains the only cross-owner bridge.
  return !ACTIVITY_OWNER_CURRENT_TURN_PROJECTION_EVENTS.has(eventType)
}

function shouldFinalizeActivityOnlyProgress(params: DispatchStreamEventParams): boolean {
  if (!params.eventType) return false
  if (TERMINAL_EXECUTION_PROGRESS_EVENTS.has(params.eventType)) return true
  if (PIPELINE_TERMINAL_EVENTS.has(params.eventType)) return true
  if (params.eventType !== 'pipeline_status_update') return false
  return String(params.data?.status || '').trim().toLowerCase() === 'idle'
}

function handleActivityOnlyStreamEvent(params: DispatchStreamEventParams): boolean {
  applySubscriptionStatus(params)
  const handledSessionOrGraph = handleSessionGraphEvents(params)
  if (shouldFinalizeActivityOnlyProgress(params)) {
    params.updateChatSubscriptionStatus(params.resolvedSessionKey, 'completed', { notify: false })
    params.finalizeExecutionProgressForSession(params.resolvedSessionKey)
    params.scheduleExecutionReset()
    return true
  }
  if (!handledSessionOrGraph && params.debugMode) {
    console.log('[SSE Activity Event]', params.eventType, params.data)
  }
  return true
}

function applySubscriptionStatus(params: DispatchStreamEventParams): void {
  applySubscriptionStatusFromEvent({
    eventType: params.eventType,
    data:
      params.data && typeof params.data === 'object' && !Array.isArray(params.data)
        ? (params.data as Record<string, unknown>)
        : null,
    resolvedSessionKey: params.resolvedSessionKey,
    updateChatSubscriptionStatus: params.updateChatSubscriptionStatus,
  })
}

function shouldDeferSubscriptionStatusUntilTerminalProjection(
  params: DispatchStreamEventParams
): boolean {
  if (!params.eventType) return false
  if (PIPELINE_TERMINAL_EVENTS.has(params.eventType)) return true
  if (params.eventType !== 'pipeline_status_update') return false
  return String(params.data?.status || '').trim().toLowerCase() === 'idle'
}

function applySubscriptionAndIgnoreSegmentSnapshot(
  params: DispatchStreamEventParams,
  options?: { skipSubscriptionStatus?: boolean }
): boolean {
  if (!options?.skipSubscriptionStatus) {
    applySubscriptionStatus(params)
  }
  // `cognitive_segments_update` is a backend cumulative read model for durable
  // recovery and owner-scoped viewport projection. It is deliberately not a
  // Studio live-chat message event; typed events own every visible live lane.
  return params.eventType === 'cognitive_segments_update'
}

function handleLiveTurnReentryEvents(params: DispatchStreamEventParams): boolean {
  if (!params.eventType || !params.applyCurrentTurnProjectionAction) return false
  if (params.eventType === 'execution_reentry_snapshot') {

    params.admitDurableSteeringBoundary?.(
      'snapshot',
      params.data,
      params.resolvedSessionKey
    )
    params.applyCurrentTurnProjectionAction(
      'hydrateSnapshot',
      (previousMessage: unknown) => hydrateCurrentTurnProjectionSnapshot(previousMessage as any, params.data),
      params.resolvedSessionKey,
      { eventType: params.eventType, source: 'backend_reentry_snapshot' }
    )
    return true
  }
  if (params.eventType === 'execution_reentry_journal_delta') {

    params.admitDurableSteeringBoundary?.(
      'journal_delta',
      params.data,
      params.resolvedSessionKey
    )
    params.applyCurrentTurnProjectionAction(
      'applyJournalDelta',
      (previousMessage: unknown) => applyCurrentTurnProjectionJournalDelta(previousMessage as any, params.data),
      params.resolvedSessionKey,
      { eventType: params.eventType, source: 'backend_reentry_journal_delta' }
    )
    params.requestLiveTurnReentryCatchup?.({
      sessionKey: params.resolvedSessionKey,
      executionId: typeof params.data?.execution_id === 'string' ? params.data.execution_id : null,
      reason: 'journal_delta',
    })
    return true
  }
  if (params.eventType === 'execution_reentry_reset_required') {
    params.applyCurrentTurnProjectionAction(
      'reset',
      (previousMessage: unknown) => markCurrentTurnProjectionResetRequired(previousMessage as any, params.data),
      params.resolvedSessionKey,
      { eventType: params.eventType, source: 'backend_reentry_reset_required' }
    )
    // The reset grants no block-replacement authority (see currentTurnProjection
    // hydrate rule). The visible truth stays; only the durable cursor is repaired.
    params.requestLiveTurnReentryCatchup?.({
      sessionKey: params.resolvedSessionKey,
      executionId: typeof params.data?.execution_id === 'string' ? params.data.execution_id : null,
      reason: 'reset_required',
    })
    return true
  }
  return false
}

function handleToolTokenHitlEvents(params: DispatchStreamEventParams): boolean {
  if (
    handleToolStreamEvent({
      event: params.event,
      eventType: params.eventType,
      data: params.data,
      resolvedSessionKey: params.resolvedSessionKey,
      currentStreamingPhase: params.currentStreamingPhase,
      updateParallelSlot: params.updateParallelSlot,
      setStreamingPhaseForSession: params.setStreamingPhaseForSession,
      applyStreamBlocksToLastMessage: params.applyStreamBlocksToLastMessage,
      onToolLifecycle: params.onToolLifecycle,
      onToolResultArtifactData: params.onToolResultArtifactData,
    })
  ) {
    return true
  }

  const recorder = getActiveStreamingDiagnosticsRecorder()
  const isTokenEvent = Boolean(params.eventType && DEFERRED_BLOCK_EVENT_TYPES.has(params.eventType))
  const tokenStartedAt = isTokenEvent ? (globalThis.performance?.now?.() ?? Date.now()) : 0
  const handledToken = handleTokenStreamEvent({
    event: params.event,
    eventType: params.eventType,
    data: params.data,
    resolvedSessionKey: params.resolvedSessionKey,
    debugMode: params.debugMode,
    nodeIsTerminal: params.nodeIsTerminal,
    streamState: params.streamState,
    currentStreamingPhase: params.currentStreamingPhase,
    streamingContentBySession: params.streamingContentBySession,
    updateParallelSlot: params.updateParallelSlot,
    setStreamingPhaseForSession: params.setStreamingPhaseForSession,
    applyStreamBlocksToLastMessage: params.applyStreamBlocksToLastMessage,
    detectAndPrefetchStreamingUrls: params.detectAndPrefetchStreamingUrls,
  })
  if (isTokenEvent) {
    recorder?.recordTiming(
      params.resolvedSessionKey,
      'token_handler',
      (globalThis.performance?.now?.() ?? Date.now()) - tokenStartedAt
    )
  }
  if (handledToken) {
    return true
  }

  if (
    handleHitlStreamEvent({
      event: params.event,
      eventType: params.eventType,
      data: params.data,
      resolvedSessionKey: params.resolvedSessionKey,
      debugMode: params.debugMode,
      updateLastChatMessage: params.updateLastChatMessage,
      applyCurrentTurnProjectionAction: params.applyCurrentTurnProjectionAction,
      registerHitlRequest: params.registerHitlRequest,
      setChatLoading: params.setChatLoading,
      setHitlForSession: params.setHitlForSession,
      clearHitlForSessionIfResumeToken: params.clearHitlForSessionIfResumeToken,
    })
  ) {
    return true
  }
  return false
}

function handleVisualUsagePipelineEvents(params: DispatchStreamEventParams): boolean {
  if (
    handleVisualArtifactStreamEvent({
      eventType: params.eventType,
      data: params.data,
      resolvedSessionKey: params.resolvedSessionKey,
      getViewportActions: params.getViewportActions,
      patchCurrentTurnAssistantBlocks: params.patchCurrentTurnAssistantBlocks,
    })
  ) {
    return true
  }

  if (
    handleTokenUsageStreamEvent({
      eventType: params.eventType,
      data: params.data,
      resolvedSessionKey: params.resolvedSessionKey,
      tokenGridBySession: params.tokenGridBySession,
      tokenSessionBySession: params.tokenSessionBySession,
      setTokenGridForSession: params.setTokenGridForSession,
      setTokenSessionForSession: params.setTokenSessionForSession,
      updateLastChatMessage: params.updateLastChatMessage,
      applyCurrentTurnProjectionAction: params.applyCurrentTurnProjectionAction,
    })
  ) {
    return true
  }

  if (
    handlePipelineRuntimeStreamEvent({
      event: params.event,
      eventType: params.eventType,
      data: params.data,
      resolvedSessionKey: params.resolvedSessionKey,
      currentExecutionId: params.currentExecutionId,
      debugMode: params.debugMode,
      terminalEventAlreadyReceived: Boolean(
        (params.streamState as { terminalEventReceived?: unknown })?.terminalEventReceived
      ),
      updateLastChatMessage: params.updateLastChatMessage,
      applyCurrentTurnProjectionAction: params.applyCurrentTurnProjectionAction,
      setNodeTerminal: params.setNodeTerminal,
      currentStreamingPhase: params.currentStreamingPhase,
      setStreamingPhaseForSession: params.setStreamingPhaseForSession,
      applyStreamBlocksToLastMessage: params.applyStreamBlocksToLastMessage,
      updateParallelSlot: params.updateParallelSlot,
      ensureParallelContainer: params.ensureParallelContainer,
      resetExecutionState: params.resetExecutionState,
      streamState: params.streamState,
      resetStreamBlocks: params.resetStreamBlocks,
      setTokenGridForSession: params.setTokenGridForSession,
      scheduleExecutionReset: params.scheduleExecutionReset,
      finalizeExecutionProgressForSession: params.finalizeExecutionProgressForSession,
      finalizeAssistantTurnForSession: params.finalizeAssistantTurnForSession,
      patchCurrentTurnAssistantMessage: params.patchCurrentTurnAssistantMessage,
      markTerminalEventReceived: params.markTerminalEventReceived,
    })
  ) {
    return true
  }
  return false
}

function handleSessionGraphEvents(params: DispatchStreamEventParams): boolean {
  return handleSessionGraphStreamEvent({
    event: params.event,
    eventType: params.eventType,
    data: params.data,
    streamSessionKey: params.streamSessionKey,
    resolvedSessionKey: params.resolvedSessionKey,
    activeSessionKey: params.activeSessionKey,
    currentSessionId: params.currentSessionId,
    hasSessionAlias: params.hasSessionAlias,
    setSessionAlias: params.setSessionAlias,
    migrateSessionKey: params.migrateSessionKey,
    migrateChatSubscriptionKey: params.migrateChatSubscriptionKey,
    moveStreamSessionRefs: params.moveStreamSessionRefs,
    activateSession: params.activateSession,
    syncSessionDataId: params.syncSessionDataId,
    setSessions: params.setSessions,
    editModeEnabled: params.editModeEnabled,
    handleGraphSSEEvent: params.handleGraphSSEEvent,
    handleGraphExecutionEvent: params.handleGraphExecutionEvent,
  })
}

function instrumentDispatchParams(params: DispatchStreamEventParams): DispatchStreamEventParams {
  const recorder = getActiveStreamingDiagnosticsRecorder()
  if (!recorder) return params

  const sessionKey = params.resolvedSessionKey
  return {
    ...params,
    flushPendingStreamBlocksForSession: (key?: string | null) => {
      recorder.recordFrontendFlush(key || sessionKey)
      return params.flushPendingStreamBlocksForSession(key)
    },
    applyStreamBlocksToLastMessage: (event, key, options) => {
      const resolvedKey = key || sessionKey
      const startedAt = globalThis.performance?.now?.() ?? Date.now()
      try {
        return params.applyStreamBlocksToLastMessage(event, key, options)
      } finally {
        recorder.recordApplyStreamBlocks(
          resolvedKey,
          (globalThis.performance?.now?.() ?? Date.now()) - startedAt
        )
      }
    },
    updateLastChatMessage: (updater, key) => {
      const resolvedKey = key || sessionKey
      const startedAt = globalThis.performance?.now?.() ?? Date.now()
      try {
        return params.updateLastChatMessage(updater, key)
      } finally {
        recorder.recordUpdateLastChatMessage(
          resolvedKey,
          (globalThis.performance?.now?.() ?? Date.now()) - startedAt
        )
      }
    },
    applyCurrentTurnProjectionAction: params.applyCurrentTurnProjectionAction
      ? (
          action: CurrentTurnProjectionAction,
          updater: unknown,
          key?: string | null,
          options?: Parameters<CurrentTurnProjectionMessageUpdater>[3]
        ) => {
          recorder.recordProjectionPatch(
            key || sessionKey,
            classifyCurrentTurnProjectionAction(action, options?.eventType).lane
          )
          return params.applyCurrentTurnProjectionAction?.(action, updater, key, options)
        }
      : undefined,
    finalizeAssistantTurnForSession: (key, options) => {
      const resolvedKey = key || sessionKey
      const startedAt = globalThis.performance?.now?.() ?? Date.now()
      try {
        return params.finalizeAssistantTurnForSession(key, options)
      } finally {
        recorder.recordTerminalFinalization(
          resolvedKey,
          (globalThis.performance?.now?.() ?? Date.now()) - startedAt
        )
      }
    },
  }
}

function shouldWarnForUnhandledProjectionEvent(params: DispatchStreamEventParams): boolean {
  if (!params.eventType) return false
  if (KNOWN_NOOP_REDUCER_EVENTS.has(params.eventType)) return false
  const diagnostic = describeCurrentTurnProjectionReducerEvent(params.eventType)
  if (!diagnostic.known) return true
  return diagnostic.reducerRole !== 'ignore'
}

// Session-scoped streams can carry events from OTHER executions (delegated
// children with track_in_parent_session, background continuations). Applying
// their runtime/content events to the currently streaming turn splits open
// markdown blocks mid-text (observed live: a "Preparing execution" +
// processor-status pair rendered INSIDE a streaming table, breaking it).
// Only turn-agnostic events may cross the execution boundary.
const FOREIGN_EXECUTION_ALLOWED_EVENT_TYPES = new Set([
  'worker_fact',
  'worker_fact_appended',
  'session_runtime_state',
  'execution_queue_update',
  'awaiting_input',
  'interrupt_requested',
  'execution_paused',
  'transport_reconnecting',
])

const loggedForeignExecutionSkips = new Set<string>()

function logForeignExecutionSkipOnce(params: {
  resolvedSessionKey: string
  eventType?: string | null
  data?: SSEEventData
  currentExecutionId?: string | null
}): void {
  const key = `${params.resolvedSessionKey}:${String(params.data?.execution_id || '')}`
  if (loggedForeignExecutionSkips.has(key)) return
  loggedForeignExecutionSkips.add(key)
  console.debug(
    '[StreamDispatcher] Skipping foreign-execution turn events:',
    `event=${params.eventType} foreign=${String(params.data?.execution_id || '').slice(0, 8)}`,
    `current=${String(params.currentExecutionId || '').slice(0, 8)}`
  )
}

export function isForeignExecutionTurnEvent(params: {
  eventType?: string | null
  data?: SSEEventData
  currentExecutionId?: string | null
  hasActiveLocalTurnStream?: boolean
}): boolean {
  if (!params.hasActiveLocalTurnStream) return false
  const eventExecutionId = String(params.data?.execution_id || '').trim()
  const currentExecutionId = String(params.currentExecutionId || '').trim()
  if (!eventExecutionId || !currentExecutionId) return false
  if (eventExecutionId === currentExecutionId) return false
  const normalizedType = String(params.eventType || '').trim().toLowerCase()
  if (normalizedType && FOREIGN_EXECUTION_ALLOWED_EVENT_TYPES.has(normalizedType)) return false
  return true
}

function dispatchStreamEventImpl(params: DispatchStreamEventParams): void {
  if (isActivityOnlyTranscript(params)) {
    handleActivityOnlyStreamEvent(params)
    return
  }

  if (isForeignExecutionTurnEvent(params)) {
    logForeignExecutionSkipOnce(params)
    return
  }

  if (!params.eventType || !DEFERRED_BLOCK_EVENT_TYPES.has(params.eventType)) {
    // Non-token block snapshots may still be frame-buffered; commit them before
    // lifecycle/tool mutations so the existing event order remains visible.
    params.flushPendingStreamBlocksForSession(params.resolvedSessionKey)
  }
  if (params.eventType === RESPONSE_LOGIN_READY_EVENT) {
    const { session_id, execution_id, turn_id } = params.data || {}
    if (session_id === params.resolvedSessionKey && execution_id === params.currentExecutionId &&
        isBrowserAuthId(session_id) && isBrowserAuthId(execution_id) && isBrowserAuthId(turn_id)) {
      // The placeholder and ordered text blocks can be visible before terminal
      // metadata arrives. Bind only an existing live owner, never create a row.
      // The binding rule itself is shared with the stream lifecycle, so this event is
      // only one of the places that supplies identity — not the place that defines it.
      params.applyCurrentTurnProjectionAction?.('bindLiveResponseIdentity', (message: ChatMessage) =>
        buildLiveResponseIdentityPatch(message, { executionId: execution_id, turnId: turn_id }),
      session_id)
      window.dispatchEvent(new CustomEvent<ResponseLoginReady>(RESPONSE_LOGIN_READY_EVENT, {
        detail: { sessionId: session_id, executionId: execution_id, turnId: turn_id },
      }))
    }
    return
  }
  const deferSubscriptionStatusUntilTerminalProjection =
    shouldDeferSubscriptionStatusUntilTerminalProjection(params)
  if (
    applySubscriptionAndIgnoreSegmentSnapshot(params, {
      skipSubscriptionStatus: deferSubscriptionStatusUntilTerminalProjection,
    })
  ) return
  if (handleLiveTurnReentryEvents(params)) return
  if (params.eventType === 'transport_reconnecting') {
    const attempt = typeof params.data?.attempt === 'number' ? params.data.attempt : null
    const maxAttempts = typeof params.data?.max_attempts === 'number' ? params.data.max_attempts : null
    params.setStreamingPhaseForSession(params.resolvedSessionKey, {
      phase: 'connecting',
      toolName: null,
      processorName:
        attempt !== null && maxAttempts !== null
          ? `Reconnecting ${attempt}/${maxAttempts}`
          : 'Reconnecting',
      step: null,
      startTime: Date.now(),
    })
    return
  }
  if (
    handleWorkerFactStudioSegments({
      eventType: params.eventType,
      data: params.data,
      resolvedSessionKey: params.resolvedSessionKey,
      patchCurrentTurnAssistantBlocks: params.patchCurrentTurnAssistantBlocks,
    })
  ) return
  if (handleToolTokenHitlEvents(params)) return
  const isTerminalExecutionProgressEvent = Boolean(
    params.eventType && TERMINAL_EXECUTION_PROGRESS_EVENTS.has(params.eventType)
  )
  const handledVisualUsagePipeline = handleVisualUsagePipelineEvents(params)
  if (isTerminalExecutionProgressEvent) {
    params.finalizeExecutionProgressForSession(params.resolvedSessionKey)
    return
  }
  if (handledVisualUsagePipeline) {
    if (deferSubscriptionStatusUntilTerminalProjection) {
      applySubscriptionStatus(params)
    }
    return
  }

  const handledSessionOrGraph = handleSessionGraphEvents(params)
  if (params.eventType && TERMINAL_EXECUTION_PROGRESS_EVENTS.has(params.eventType)) {
    params.finalizeExecutionProgressForSession(params.resolvedSessionKey)
    return
  }
  if (!handledSessionOrGraph && shouldWarnForUnhandledProjectionEvent(params)) {
    console.warn('[CurrentTurnProjection] Unhandled reducer event', {
      eventType: params.eventType,
      sessionKey: params.resolvedSessionKey,
      diagnostic: describeCurrentTurnProjectionReducerEvent(params.eventType),
      data: params.data,
    })
    return
  }
  if (!handledSessionOrGraph && params.debugMode) {
    console.log('[SSE Event]', params.eventType, params.data)
  }
}

export function dispatchStreamEvent(params: DispatchStreamEventParams): void {
  const recorder = getActiveStreamingDiagnosticsRecorder()
  const instrumentedParams = instrumentDispatchParams(params)
  if (!recorder) {
    dispatchStreamEventImpl(instrumentedParams)
    return
  }
  recorder.measure(
    params.resolvedSessionKey,
    'dispatch',
    () => dispatchStreamEventImpl(instrumentedParams)
  )
}
