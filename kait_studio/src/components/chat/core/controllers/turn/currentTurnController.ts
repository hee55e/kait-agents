import type { ChatStore } from '../../../../../stores/chatStore'
import useStore from '../../../../../stores/useStore'
import type { ChatBlock, ContentValue } from '../../../utils/messageHelpers'
import { normalizeContent } from '../../../utils/messageHelpers'
import { isSessionCompactionSummaryBoundaryPayload } from '../../../utils/sessionCompaction'
import { finalizeTerminalBlocks } from '../../../utils/toolRuntime'
import type { TokenGridState } from '../../../utils/tokenGrid'
import { toCoreChatMessages } from '../../helpers/checkpointStoreBridge'
import { selectStoreSessionMessages } from '../../helpers/chatStoreSessionSelectors'
import type { StreamStateEntry } from '../../runtime/useChatCoreSharedRuntime'
import {
  collectCurrentTurnAssistantOwnerCleanupIndices,
  collectCurrentTurnAssistantOwnerResolution,
  collectCurrentTurnAssistantOwnerTransitionPlan,
  collectStrictCurrentTurnAssistantOwnerTransitionPlan,
  type CurrentTurnAssistantOwnerResolution,
} from '../../streaming/currentTurnAssistantOwnerResolution'
import {
  applyCurrentTurnProjectionMessagePatch,
  type CurrentTurnProjectionAction,
} from '../../streaming/currentTurnProjection'
import type { TurnOwnershipDebugPayload } from '../../streaming/streamDiagnostics'
import { toComparableUserInputSignature } from '../../streaming/inputInjectionPayload'
import type { ChatMessage, StreamingPhase } from '../../types'

export interface EnsureCurrentTurnAssistantOwnerOptions {
  allowCreate?: boolean
  requireNewTurnBoundary?: boolean
  allowReuseCompletedCurrentTurnOwner?: boolean
  initializeNewTurnState?: boolean
  eventType?: string | null
  incomingTraceKey?: string | null
}

export interface PatchCurrentTurnAssistantOwnerOptions
  extends EnsureCurrentTurnAssistantOwnerOptions {
  projectionAction?: CurrentTurnProjectionAction
  projectionSource?: string
}

interface TurnRefs {
  coreMessageCacheRef: { current: WeakMap<object, ChatMessage> }
  streamingContentBySessionRef: { current: Record<string, string> }
  nodeTerminalBySessionRef: { current: Record<string, boolean> }
  streamStateBySessionRef: { current: Record<string, StreamStateEntry> }
  streamBlockCommitRef: {
    current: ((updater: any, sessionKey?: string | null) => void | false) | null
  }
}

export interface ExecuteResolveCurrentTurnAssistantOwnerParams {
  sessionKey?: string | null
  options?: EnsureCurrentTurnAssistantOwnerOptions
  refs: Pick<TurnRefs, 'coreMessageCacheRef'>
  actions: {
    resolveSessionKey: (sessionKey?: string | null) => string
  }
}

export function executeResolveCurrentTurnAssistantOwner({
  sessionKey,
  options = {},
  refs: { coreMessageCacheRef },
  actions: { resolveSessionKey },
}: ExecuteResolveCurrentTurnAssistantOwnerParams): CurrentTurnAssistantOwnerResolution {
  const targetSessionKey = resolveSessionKey(sessionKey)
  const sessionMessages = toCoreChatMessages(
    selectStoreSessionMessages(useStore.getState(), targetSessionKey),
    coreMessageCacheRef.current
  )
  return collectCurrentTurnAssistantOwnerResolution(sessionMessages, targetSessionKey, {
    allowReuseCompletedCurrentTurnOwner: options.allowReuseCompletedCurrentTurnOwner,
  })
}

export interface ExecuteEnsureCurrentTurnAssistantOwnerParams {
  sessionKey?: string | null
  options?: EnsureCurrentTurnAssistantOwnerOptions
  refs: Pick<
    TurnRefs,
    | 'coreMessageCacheRef'
    | 'streamingContentBySessionRef'
    | 'nodeTerminalBySessionRef'
  >
  actions: {
    resolveSessionKey: (sessionKey?: string | null) => string
    resolveCurrentTurnAssistantOwner: (
      sessionKey?: string | null,
      options?: EnsureCurrentTurnAssistantOwnerOptions
    ) => CurrentTurnAssistantOwnerResolution
    logTurnOwnershipDebug: (payload: TurnOwnershipDebugPayload) => void
    terminalizeVisibleStreamingAssistantsForSession: (
      sessionKey?: string | null,
      assistantIndices?: number[]
    ) => string
    closeVisibleStreamingAssistantsForSession: (sessionKey?: string | null) => string
    removeChatMessage: ChatStore['removeChatMessage']
    resetStreamBlocks: (
      sessionKey: string,
      blocks?: ChatBlock[],
      options?: { preserveExistingStreamingBlocks?: boolean }
    ) => void
    setTokenGridForSession: (sessionKey: string, next: TokenGridState | null) => void
    addChatMessage: ChatStore['addChatMessage']
  }
}

export function executeEnsureCurrentTurnAssistantOwner({
  sessionKey,
  options = {},
  refs: {
    coreMessageCacheRef,
    streamingContentBySessionRef,
    nodeTerminalBySessionRef,
  },
  actions: {
    resolveSessionKey,
    resolveCurrentTurnAssistantOwner,
    logTurnOwnershipDebug,
    terminalizeVisibleStreamingAssistantsForSession,
    closeVisibleStreamingAssistantsForSession,
    removeChatMessage,
    resetStreamBlocks,
    setTokenGridForSession,
    addChatMessage,
  },
}: ExecuteEnsureCurrentTurnAssistantOwnerParams): CurrentTurnAssistantOwnerResolution {
  const eventType = options.eventType || null
  const targetSessionKey = resolveSessionKey(sessionKey)
  const initialResolution = resolveCurrentTurnAssistantOwner(targetSessionKey, options)
  const currentSessionMessages = toCoreChatMessages(
    selectStoreSessionMessages(useStore.getState(), targetSessionKey),
    coreMessageCacheRef.current
  )

  const initializeNewTurnState = (): void => {
    if (options.initializeNewTurnState === false) return
    streamingContentBySessionRef.current[targetSessionKey] = ''
    delete nodeTerminalBySessionRef.current[targetSessionKey]
    resetStreamBlocks(targetSessionKey, [], { preserveExistingStreamingBlocks: false })
    setTokenGridForSession(targetSessionKey, null)
  }
  const createPlaceholder = (): CurrentTurnAssistantOwnerResolution => {
    addChatMessage(
      {
        role: 'assistant',
        content: '',
        timestamp: new Date().toISOString(),
        isStreaming: true,
        blocks: [],
      },
      targetSessionKey
    )
    return resolveCurrentTurnAssistantOwner(targetSessionKey, {
      allowReuseCompletedCurrentTurnOwner: false,
    })
  }

  if (options.requireNewTurnBoundary) {
    const transitionPlan = collectStrictCurrentTurnAssistantOwnerTransitionPlan(
      currentSessionMessages,
      initialResolution,
      { incomingTraceKey: options.incomingTraceKey }
    )
    if (transitionPlan.terminalizeIndices.length > 0) {
      logTurnOwnershipDebug({
        sessionKey,
        resolvedSessionKey: targetSessionKey,
        eventType,
        resolution: initialResolution,
        action: 'close_visible_streaming_owner',
        stage: 'strict_boundary_before_create',
      })
      terminalizeVisibleStreamingAssistantsForSession(
        targetSessionKey,
        transitionPlan.terminalizeIndices
      )
    }
    transitionPlan.cleanupIndices
      .sort((left, right) => right - left)
      .forEach((index) => removeChatMessage(index, targetSessionKey))
    initializeNewTurnState()
    const createdResolution = createPlaceholder()
    logTurnOwnershipDebug({
      sessionKey,
      resolvedSessionKey: targetSessionKey,
      eventType,
      resolution: createdResolution,
      action: 'create_new_owner',
      stage: 'strict_boundary_after_create',
    })
    return createdResolution
  }

  if (typeof initialResolution.targetMessageIndex === 'number') {
    const transitionPlan = collectCurrentTurnAssistantOwnerTransitionPlan(
      currentSessionMessages,
      initialResolution,
      { mode: 'reuse', incomingTraceKey: options.incomingTraceKey }
    )
    if (transitionPlan.terminalizeIndices.length > 0) {
      terminalizeVisibleStreamingAssistantsForSession(
        targetSessionKey,
        transitionPlan.terminalizeIndices
      )
    }
    transitionPlan.cleanupIndices
      .sort((left, right) => right - left)
      .forEach((index) => removeChatMessage(index, targetSessionKey))
    logTurnOwnershipDebug({
      sessionKey,
      resolvedSessionKey: targetSessionKey,
      eventType,
      resolution: initialResolution,
      action: 'reuse_current_turn_owner',
    })
    return resolveCurrentTurnAssistantOwner(targetSessionKey, options)
  }

  if (
    initialResolution.stalePreviousTurnStreamingIndices.length > 0 &&
    options.allowCreate !== false
  ) {
    logTurnOwnershipDebug({
      sessionKey,
      resolvedSessionKey: targetSessionKey,
      eventType,
      resolution: initialResolution,
      action: 'close_stale_previous_turn_owner',
    })
    closeVisibleStreamingAssistantsForSession(targetSessionKey)
  }

  if (
    options.allowCreate === false ||
    (
      options.allowReuseCompletedCurrentTurnOwner !== false &&
      initialResolution.hasCompletedAssistantForCurrentTurn &&
      !initialResolution.requiresPostCompactionAssistantOwner
    )
  ) {
    logTurnOwnershipDebug({
      sessionKey,
      resolvedSessionKey: targetSessionKey,
      eventType,
      resolution: initialResolution,
      action: 'reuse_current_turn_owner',
      stage: 'no_create_path',
    })
    return resolveCurrentTurnAssistantOwner(targetSessionKey, options)
  }

  collectCurrentTurnAssistantOwnerCleanupIndices(
    currentSessionMessages,
    initialResolution,
    { mode: 'create', incomingTraceKey: options.incomingTraceKey }
  )
    .sort((left, right) => right - left)
    .forEach((index) => removeChatMessage(index, targetSessionKey))
  initializeNewTurnState()
  const createdResolution = createPlaceholder()
  logTurnOwnershipDebug({
    sessionKey,
    resolvedSessionKey: targetSessionKey,
    eventType,
    resolution: createdResolution,
    action: 'create_new_owner',
  })
  return createdResolution
}

export interface ExecuteSyncStreamStateBlocksFromOwnerParams {
  sessionKey?: string | null
  refs: Pick<TurnRefs, 'coreMessageCacheRef'>
  actions: {
    resolveSessionKey: (sessionKey?: string | null) => string
    resolveCurrentTurnAssistantOwner: (
      sessionKey?: string | null,
      options?: EnsureCurrentTurnAssistantOwnerOptions
    ) => CurrentTurnAssistantOwnerResolution
    getStreamState: (sessionKey: string) => StreamStateEntry
  }
}

export function executeSyncStreamStateBlocksFromOwner({
  sessionKey,
  refs: { coreMessageCacheRef },
  actions: {
    resolveSessionKey,
    resolveCurrentTurnAssistantOwner,
    getStreamState,
  },
}: ExecuteSyncStreamStateBlocksFromOwnerParams): void {
  const targetSessionKey = resolveSessionKey(sessionKey)
  if (!targetSessionKey) return
  const resolution = resolveCurrentTurnAssistantOwner(targetSessionKey, {
    allowReuseCompletedCurrentTurnOwner: true,
  })
  if (typeof resolution.targetMessageIndex !== 'number') return
  const sessionMessages = toCoreChatMessages(
    selectStoreSessionMessages(useStore.getState(), targetSessionKey),
    coreMessageCacheRef.current
  )
  const ownerMessage = sessionMessages[resolution.targetMessageIndex]
  if (!ownerMessage || !Array.isArray(ownerMessage.blocks)) return
  getStreamState(targetSessionKey).blocks = ownerMessage.blocks as ChatBlock[]
}

export interface ExecuteCommitPendingStreamBlocksToAssistantIndexParams {
  sessionKey: string
  assistantIndex: number
  refs: Pick<TurnRefs, 'streamBlockCommitRef'>
  actions: {
    resolveSessionKey: (sessionKey?: string | null) => string
    updateChatMessage: ChatStore['updateChatMessage']
    flushPendingStreamBlocksForSession: (sessionKey?: string | null) => void
  }
}

export function executeCommitPendingStreamBlocksToAssistantIndex({
  sessionKey,
  assistantIndex,
  refs: { streamBlockCommitRef },
  actions: {
    resolveSessionKey,
    updateChatMessage,
    flushPendingStreamBlocksForSession,
  },
}: ExecuteCommitPendingStreamBlocksToAssistantIndexParams): void {
  const key = resolveSessionKey(sessionKey)
  if (!key || assistantIndex < 0) return

  const previousCommitTarget = streamBlockCommitRef.current
  streamBlockCommitRef.current = (updater, commitSessionKey) => {
    const commitKey = resolveSessionKey(commitSessionKey || key)
    if (commitKey !== key) return previousCommitTarget?.(updater, commitSessionKey)
    updateChatMessage(
      assistantIndex,
      (previousMessage) => (
        typeof updater === 'function' ? updater(previousMessage) : updater
      ),
      key
    )
  }
  try {
    flushPendingStreamBlocksForSession(key)
  } finally {
    streamBlockCommitRef.current = previousCommitTarget
  }
}

export interface ExecutePatchCurrentTurnAssistantMessageParams {
  sessionKey: string | null | undefined
  updater: Partial<ChatMessage> | ((message: ChatMessage) => Partial<ChatMessage> | null)
  options?: PatchCurrentTurnAssistantOwnerOptions
  actions: {
    ensureCurrentTurnAssistantOwner: (
      sessionKey?: string | null,
      options?: EnsureCurrentTurnAssistantOwnerOptions
    ) => CurrentTurnAssistantOwnerResolution
    updateChatMessage: ChatStore['updateChatMessage']
    resolveCurrentTurnAssistantOwner: (
      sessionKey?: string | null,
      options?: EnsureCurrentTurnAssistantOwnerOptions
    ) => CurrentTurnAssistantOwnerResolution
  }
}

export function executePatchCurrentTurnAssistantMessage({
  sessionKey,
  updater,
  options = {},
  actions: {
    ensureCurrentTurnAssistantOwner,
    updateChatMessage,
    resolveCurrentTurnAssistantOwner,
  },
}: ExecutePatchCurrentTurnAssistantMessageParams): CurrentTurnAssistantOwnerResolution {
  const resolution = ensureCurrentTurnAssistantOwner(sessionKey, {
    allowCreate: options.allowCreate,
    requireNewTurnBoundary: options.requireNewTurnBoundary,
    allowReuseCompletedCurrentTurnOwner: options.allowReuseCompletedCurrentTurnOwner,
    initializeNewTurnState: options.initializeNewTurnState,
    eventType: options.eventType,
  })
  if (typeof resolution.targetMessageIndex !== 'number') return resolution

  updateChatMessage(
    resolution.targetMessageIndex,
    (previous) => {
      const patch = typeof updater === 'function'
        ? updater(previous as unknown as ChatMessage)
        : updater
      if (patch === null) return previous
      return applyCurrentTurnProjectionMessagePatch(
        previous as unknown as Record<string, unknown>,
        (patch || {}) as Record<string, unknown>,
        options.eventType || null,
        {
          source: options.projectionSource || 'current_turn_owner',
          action: options.projectionAction,
        }
      )
    },
    resolution.targetSessionKey
  )
  return resolveCurrentTurnAssistantOwner(resolution.targetSessionKey, {
    allowReuseCompletedCurrentTurnOwner: options.allowReuseCompletedCurrentTurnOwner,
  })
}

export interface ExecutePatchCurrentTurnAssistantBlocksParams {
  sessionKey: string | null | undefined
  updater: (
    blocks: ChatBlock[],
    resolution: CurrentTurnAssistantOwnerResolution
  ) => ChatBlock[]
  options?: PatchCurrentTurnAssistantOwnerOptions
  actions: {
    patchCurrentTurnAssistantMessage: (
      sessionKey: string | null | undefined,
      updater: Partial<ChatMessage> | ((message: ChatMessage) => Partial<ChatMessage> | null),
      options?: PatchCurrentTurnAssistantOwnerOptions
    ) => CurrentTurnAssistantOwnerResolution
    resolveCurrentTurnAssistantOwner: (
      sessionKey?: string | null,
      options?: EnsureCurrentTurnAssistantOwnerOptions
    ) => CurrentTurnAssistantOwnerResolution
  }
}

export function executePatchCurrentTurnAssistantBlocks({
  sessionKey,
  updater,
  options = {},
  actions: { patchCurrentTurnAssistantMessage, resolveCurrentTurnAssistantOwner },
}: ExecutePatchCurrentTurnAssistantBlocksParams): CurrentTurnAssistantOwnerResolution {
  return patchCurrentTurnAssistantMessage(
    sessionKey,
    (message) => ({
      blocks: updater(
        Array.isArray(message.blocks) ? message.blocks as ChatBlock[] : [],
        resolveCurrentTurnAssistantOwner(sessionKey, {
          allowReuseCompletedCurrentTurnOwner: options.allowReuseCompletedCurrentTurnOwner,
        })
      ),
    }),
    options
  )
}

export interface ExecuteFinalizeExecutionProgressParams {
  sessionKey?: string | null
  actions: {
    resolveSessionKey: (sessionKey?: string | null) => string
    logTurnOwnershipDebug: (payload: TurnOwnershipDebugPayload) => void
    resolveCurrentTurnAssistantOwner: (
      sessionKey?: string | null,
      options?: EnsureCurrentTurnAssistantOwnerOptions
    ) => CurrentTurnAssistantOwnerResolution
    flushPendingStreamBlocksForSession: (sessionKey?: string | null) => void
    setChatLoading: (loading: boolean, sessionKey?: string | null) => void
    setStreamingPhaseForSession: (sessionKey: string, phase: StreamingPhase) => void
  }
}

export function executeFinalizeExecutionProgress({
  sessionKey,
  actions: {
    resolveSessionKey,
    logTurnOwnershipDebug,
    resolveCurrentTurnAssistantOwner,
    flushPendingStreamBlocksForSession,
    setChatLoading,
    setStreamingPhaseForSession,
  },
}: ExecuteFinalizeExecutionProgressParams): void {
  const key = resolveSessionKey(sessionKey)
  if (!key) return
  logTurnOwnershipDebug({
    sessionKey,
    resolvedSessionKey: key,
    eventType: 'execution_progress_finalize',
    resolution: resolveCurrentTurnAssistantOwner(key),
    action: 'finalize_progress_only',
  })
  flushPendingStreamBlocksForSession(key)
  setChatLoading(false, key)
  setStreamingPhaseForSession(key, {
    phase: 'idle',
    toolName: null,
    processorName: null,
    step: null,
    startTime: null,
  })
}

export interface ExecuteFinalizeAssistantTurnParams {
  sessionKey?: string | null
  options?: { eventType?: string | null }
  refs: Pick<TurnRefs, 'streamStateBySessionRef'>
  actions: {
    resolveSessionKey: (sessionKey?: string | null) => string
    resolveCurrentTurnAssistantOwner: (
      sessionKey?: string | null,
      options?: EnsureCurrentTurnAssistantOwnerOptions
    ) => CurrentTurnAssistantOwnerResolution
    logTurnOwnershipDebug: (payload: TurnOwnershipDebugPayload) => void
    flushPendingStreamBlocksForSession: (sessionKey?: string | null) => void
    patchCurrentTurnAssistantMessage: (
      sessionKey: string | null | undefined,
      updater: Partial<ChatMessage> | ((message: ChatMessage) => Partial<ChatMessage> | null),
      options?: PatchCurrentTurnAssistantOwnerOptions
    ) => CurrentTurnAssistantOwnerResolution
    clearPendingStreamBlocksForSession: (sessionKey?: string | null) => void
    syncStreamStateBlocksFromOwner: (sessionKey?: string | null) => void
    pruneEmptyAssistantTail: (sessionKey?: string | null) => void
    setChatLoading: (loading: boolean, sessionKey?: string | null) => void
    setStreamingPhaseForSession: (sessionKey: string, phase: StreamingPhase) => void
  }
}

export function executeFinalizeAssistantTurn({
  sessionKey,
  options = {},
  refs: { streamStateBySessionRef },
  actions: {
    resolveSessionKey,
    resolveCurrentTurnAssistantOwner,
    logTurnOwnershipDebug,
    flushPendingStreamBlocksForSession,
    patchCurrentTurnAssistantMessage,
    clearPendingStreamBlocksForSession,
    syncStreamStateBlocksFromOwner,
    pruneEmptyAssistantTail,
    setChatLoading,
    setStreamingPhaseForSession,
  },
}: ExecuteFinalizeAssistantTurnParams): void {
  const key = resolveSessionKey(sessionKey)
  if (!key) return
  const resolution = resolveCurrentTurnAssistantOwner(key, {
    allowReuseCompletedCurrentTurnOwner: true,
  })
  logTurnOwnershipDebug({
    sessionKey,
    resolvedSessionKey: key,
    eventType: options.eventType || null,
    resolution,
    action: 'finalize_terminal_owner',
  })
  flushPendingStreamBlocksForSession(key)
  const terminalStreamStateBlocks = streamStateBySessionRef.current[key]?.blocks
  patchCurrentTurnAssistantMessage(
    key,
    (message) => ({
      isStreaming: false,
      blocks: finalizeTerminalBlocks(
        Array.isArray(terminalStreamStateBlocks) && terminalStreamStateBlocks.length > 0
          ? terminalStreamStateBlocks
          : Array.isArray(message.blocks)
            ? message.blocks as ChatBlock[]
            : []
      ),
    }),
    {
      allowCreate: false,
      allowReuseCompletedCurrentTurnOwner: true,
      eventType: options.eventType || null,
    }
  )
  clearPendingStreamBlocksForSession(key)
  syncStreamStateBlocksFromOwner(key)
  pruneEmptyAssistantTail(key)
  setChatLoading(false, key)
  setStreamingPhaseForSession(key, {
    phase: 'idle',
    toolName: null,
    processorName: null,
    step: null,
    startTime: null,
  })
}

export interface ExecuteRenderSyntheticUserTurnBoundaryParams {
  effectiveSessionKey: string
  userMessage: unknown
  userMetadata?: ChatMessage['metadata']
  refs: Pick<
    TurnRefs,
    'streamingContentBySessionRef' | 'nodeTerminalBySessionRef'
  >
  actions: {
    commitPendingStreamBlocksToAssistantIndex: (
      sessionKey: string,
      assistantIndex: number
    ) => void
    closeVisibleStreamingAssistantsForSession: (sessionKey?: string | null) => string
    addChatMessage: ChatStore['addChatMessage']
    resetStreamBlocks: (
      sessionKey: string,
      blocks?: ChatBlock[],
      options?: { preserveExistingStreamingBlocks?: boolean }
    ) => void
    setTokenGridForSession: (sessionKey: string, next: TokenGridState | null) => void
    setStreamingPhaseForSession: (sessionKey: string, phase: StreamingPhase) => void
    setChatLoading: (loading: boolean, sessionKey?: string | null) => void
  }
}

export function executeRenderSyntheticUserTurnBoundary({
  effectiveSessionKey,
  userMessage,
  userMetadata,
  refs: { streamingContentBySessionRef, nodeTerminalBySessionRef },
  actions: {
    commitPendingStreamBlocksToAssistantIndex,
    closeVisibleStreamingAssistantsForSession,
    addChatMessage,
    resetStreamBlocks,
    setTokenGridForSession,
    setStreamingPhaseForSession,
    setChatLoading,
  },
}: ExecuteRenderSyntheticUserTurnBoundaryParams): void {
  const normalizedUserContent = normalizeContent((userMessage as ContentValue) ?? '')
  const comparableUserContent = toComparableUserInputSignature(userMessage, userMetadata)
  const comparableNormalizedUserContent = toComparableUserInputSignature(
    normalizedUserContent,
    userMetadata
  )
  const comparableUserContentCandidates = new Set(
    [comparableUserContent, comparableNormalizedUserContent].filter(Boolean)
  )
  const isCompactionSummaryBoundary = isSessionCompactionSummaryBoundaryPayload(
    userMessage,
    userMetadata
  )
  const renderedUserContent = isCompactionSummaryBoundary
    ? (userMessage as ChatMessage['content']) ?? normalizedUserContent
    : normalizedUserContent
  const beforeMessages = selectStoreSessionMessages(useStore.getState(), effectiveSessionKey)

  if (isCompactionSummaryBoundary && comparableUserContentCandidates.size > 0) {
    let lastUserIndex = -1
    for (let index = beforeMessages.length - 1; index >= 0; index -= 1) {
      if (beforeMessages[index]?.role === 'user') {
        lastUserIndex = index
        break
      }
    }
    if (lastUserIndex >= 0) {
      const lastUserMessage = beforeMessages[lastUserIndex]
      const lastUserComparableContent = toComparableUserInputSignature(
        lastUserMessage?.content,
        lastUserMessage?.metadata as ChatMessage['metadata']
      )
      const hasAssistantAfterLastUser = beforeMessages
        .slice(lastUserIndex + 1)
        .some((message) => message?.role === 'assistant')
      if (
        comparableUserContentCandidates.has(lastUserComparableContent) &&
        hasAssistantAfterLastUser
      ) {
        return
      }
    }
  }

  // Compaction changes the visible/context boundary, not the execution's
  // consumed journal prefix. A blank cursor lets the next re-entry snapshot
  // admit the last steering input again as a new user bubble after the summary.
  // Carry only continuity evidence, never old content or terminal state.
  let compactionContinuationMetadata: ChatMessage['metadata'] | undefined
  if (isCompactionSummaryBoundary) {
    const previousAssistant = [...beforeMessages].reverse().find((message) => message.role === 'assistant')
    const previousMetadata = previousAssistant?.metadata as ChatMessage['metadata']
    const projection = previousMetadata?.current_turn_projection
    if (projection && typeof projection === 'object' && !Array.isArray(projection)) {
      const {
        execution_id, journal_watermark, journal_gap,
        steering_boundary_identity, steering_boundary_journal_seq, actor_boundary,
      } = projection
      compactionContinuationMetadata = {
        current_turn_projection: {
          execution_id, journal_watermark, journal_gap,
          steering_boundary_identity, steering_boundary_journal_seq, actor_boundary,
        },
      }
    }
  }

  let preBoundaryStreamingAssistantIndex = -1
  for (let index = beforeMessages.length - 1; index >= 0; index -= 1) {
    const candidate = beforeMessages[index]
    if (candidate?.role === 'assistant' && candidate?.isStreaming) {
      preBoundaryStreamingAssistantIndex = index
      break
    }
  }
  if (preBoundaryStreamingAssistantIndex >= 0) {
    commitPendingStreamBlocksToAssistantIndex(
      effectiveSessionKey,
      preBoundaryStreamingAssistantIndex
    )
    closeVisibleStreamingAssistantsForSession(effectiveSessionKey)
  }

  if (comparableUserContentCandidates.size > 0) {
    const latestMessages = selectStoreSessionMessages(useStore.getState(), effectiveSessionKey)
    let lastUserMessage: (typeof latestMessages)[number] | undefined
    for (let index = latestMessages.length - 1; index >= 0; index -= 1) {
      if (latestMessages[index]?.role === 'user') {
        lastUserMessage = latestMessages[index]
        break
      }
    }
    const lastUserComparableContent = toComparableUserInputSignature(
      lastUserMessage?.content,
      lastUserMessage?.metadata as ChatMessage['metadata']
    )
    if (!comparableUserContentCandidates.has(lastUserComparableContent)) {
      addChatMessage(
        {
          role: 'user',
          content: renderedUserContent,
          timestamp: new Date().toISOString(),
          metadata: userMetadata,
        },
        effectiveSessionKey
      )
    }
  }

  streamingContentBySessionRef.current[effectiveSessionKey] = ''
  delete nodeTerminalBySessionRef.current[effectiveSessionKey]
  resetStreamBlocks(effectiveSessionKey, [], { preserveExistingStreamingBlocks: false })
  setTokenGridForSession(effectiveSessionKey, null)
  setStreamingPhaseForSession(effectiveSessionKey, {
    phase: 'connecting',
    toolName: null,
    processorName: null,
    step: null,
    startTime: Date.now(),
  })
  setChatLoading(true, effectiveSessionKey)

  const afterMessages = selectStoreSessionMessages(useStore.getState(), effectiveSessionKey)
  const hasStreamingAssistantAfterBoundary = afterMessages.some(
    (message) => message?.role === 'assistant' && Boolean(message?.isStreaming)
  )
  if (!hasStreamingAssistantAfterBoundary) {
    addChatMessage(
      {
        role: 'assistant',
        content: '',
        timestamp: new Date().toISOString(),
        isStreaming: true,
        blocks: [],
        ...(compactionContinuationMetadata ? { metadata: compactionContinuationMetadata } : {}),
      },
      effectiveSessionKey
    )
  }
}
