import type { ChatStore, ChatSubscription } from '../../../../../stores/chatStore'
import useStore from '../../../../../stores/useStore'
import {
  processEventToBlocks,
  type ProcessEventOptions,
  type SSEEvent as EventToBlocksSSEEvent,
} from '../../../utils/eventToBlocks'
import type { ChatBlock } from '../../../utils/messageHelpers'
import { finalizeTerminalBlocks } from '../../../utils/toolRuntime'
import type { TokenGridState } from '../../../utils/tokenGrid'
import type { TokenSessionState } from '../../../utils/tokenSession'
import type { RuntimeResidue } from '../../../utils/streaming/persistence'
import { toCoreChatMessages } from '../../helpers/checkpointStoreBridge'
import {
  selectStoreLoadingBySessionKey,
  selectStoreSessionMessages,
} from '../../helpers/chatStoreSessionSelectors'
import { clearInputInjectionBoundarySessionState, type InputInjectionBoundaryRuntimeState } from '../../streaming/inputInjectionBoundary'
import { resolveInitialStreamBlocksForReset } from '../../streaming/streamBlockResetPolicy'
import type { CurrentTurnProjectionAction } from '../../streaming/currentTurnProjection'
import type { StreamBlockBuffer } from '../../streaming/streamBlockBuffer'
import { shouldPreserveSessionLiveProjection as shouldPreserveSessionLiveProjectionByPolicy } from '../../session/sessionLiveProjectionPolicy'
import type { CurrentTurnAssistantOwnerResolution } from '../../streaming/currentTurnAssistantOwnerResolution'
import type { StreamStateEntry } from '../../runtime/useChatCoreSharedRuntime'
import type { ChatMessage, HITLRequest, StreamingPhase } from '../../types'

interface RuntimeStateRefs {
  abortControllersRef: { current: Map<string, AbortController> }
  executionIdBySessionRef: { current: Map<string, string> }
  pendingCancelBySessionRef: { current: Set<string> }
  historyLoadingBySessionRef: { current: Set<string> }
  runtimePendingHydrationInFlightBySessionRef: { current: Set<string> }
  streamingContentBySessionRef: { current: Record<string, string> }
  nodeTerminalBySessionRef: { current: Record<string, boolean> }
  inputInjectionBoundaryStateRef: { current: InputInjectionBoundaryRuntimeState }
  lastPendingRuntimeHydrationSignatureBySessionRef: { current: Record<string, string> }
  streamEventFingerprintsBySessionRef: { current: Record<string, Map<string, number>> }
  tokenGridBySessionRef: { current: Record<string, TokenGridState | null> }
  tokenSessionBySessionRef: { current: Record<string, TokenSessionState | null> }
  settledHitlResumeTokensBySessionRef: { current: Record<string, Set<string>> }
  streamStateBySessionRef: { current: Record<string, StreamStateEntry> }
  lastEdgeTypeBySessionRef: { current: Record<string, string> }
}

export function executeResetSessionRuntimeState({
  sessionKey,
  refs,
  actions,
}: {
  sessionKey?: string | null
  refs: RuntimeStateRefs
  actions: {
    resolveSessionKey: (sessionKey?: string | null) => string
    clearPendingReplayStartTimer: (...sessionKeys: Array<string | null | undefined>) => void
    abortSessionHistoryRequest: (sessionKey: string) => void
    abortOlderSessionHistoryRequest: (sessionKey: string) => void
    resetOlderHistoryPageState: (sessionKey?: string | null) => void
    clearVoiceTurnBindings: (sessionKey?: string | null) => void
    clearPendingMessages: (sessionKey?: string | null) => void
    setChatLoading: ChatStore['setChatLoading']
    setStreamingPhaseForSession: (sessionKey: string, phase: StreamingPhase) => void
    setHitlForSession: (sessionKey: string, request: HITLRequest | null, visible: boolean) => void
    setHitlResidueForSession: (sessionKey: string, residue: RuntimeResidue | null) => void
    setTokenGridForSession: (sessionKey: string, next: TokenGridState | null) => void
    setTokenSessionForSession: (sessionKey: string, next: TokenSessionState | null) => void
    pruneEmptyAssistantTail: (sessionKey?: string | null) => void
  }
}): void {
  const key = actions.resolveSessionKey(sessionKey)
  if (!key) return

  actions.clearPendingReplayStartTimer(key)
  const controller = refs.abortControllersRef.current.get(key)
  if (controller) {
    try {
      controller.abort()
    } catch {
      // Ignore abort errors.
    }
    refs.abortControllersRef.current.delete(key)
  }
  actions.abortSessionHistoryRequest(key)
  actions.abortOlderSessionHistoryRequest(key)
  actions.resetOlderHistoryPageState(key)
  actions.clearVoiceTurnBindings(key)

  refs.executionIdBySessionRef.current.delete(key)
  refs.pendingCancelBySessionRef.current.delete(key)
  refs.historyLoadingBySessionRef.current.delete(key)
  refs.runtimePendingHydrationInFlightBySessionRef.current.delete(key)
  delete refs.streamingContentBySessionRef.current[key]
  delete refs.nodeTerminalBySessionRef.current[key]
  clearInputInjectionBoundarySessionState(refs.inputInjectionBoundaryStateRef.current, key)
  delete refs.lastPendingRuntimeHydrationSignatureBySessionRef.current[key]
  delete refs.streamEventFingerprintsBySessionRef.current[key]
  delete refs.tokenGridBySessionRef.current[key]
  delete refs.tokenSessionBySessionRef.current[key]
  delete refs.settledHitlResumeTokensBySessionRef.current[key]
  refs.streamStateBySessionRef.current[key] = {
    blocks: [],
    hasTokens: false,
    terminalEventReceived: false,
    terminalEventType: null,
  }
  delete refs.lastEdgeTypeBySessionRef.current[key]
  actions.clearPendingMessages(key)
  actions.setChatLoading(false, key)
  actions.setStreamingPhaseForSession(key, {
    phase: 'idle',
    toolName: null,
    processorName: null,
    step: null,
    startTime: null,
  })
  actions.setHitlForSession(key, null, false)
  actions.setHitlResidueForSession(key, null)
  actions.setTokenGridForSession(key, null)
  actions.setTokenSessionForSession(key, null)
  actions.pruneEmptyAssistantTail(key)
}

export function isSessionStreamInFlight({
  sessionKey,
  refs,
  resolveSessionKey,
}: {
  sessionKey?: string | null
  refs: Pick<RuntimeStateRefs, 'abortControllersRef' | 'executionIdBySessionRef'>
  resolveSessionKey: (sessionKey?: string | null) => string
}): boolean {
  const key = resolveSessionKey(sessionKey)
  if (!key) return false
  const state = useStore.getState()
  const sessionMessages = selectStoreSessionMessages(state, key)
  return (
    refs.abortControllersRef.current.has(key) ||
    refs.executionIdBySessionRef.current.has(key) ||
    selectStoreLoadingBySessionKey(state, key) ||
    sessionMessages.some((message) => message?.role === 'assistant' && Boolean(message?.isStreaming))
  )
}

export function shouldPreserveSessionLiveProjection({
  sessionKey,
  refs,
  resolveSessionKey,
}: {
  sessionKey?: string | null
  refs: Pick<
    RuntimeStateRefs,
    | 'abortControllersRef'
    | 'executionIdBySessionRef'
    | 'streamingContentBySessionRef'
    | 'streamStateBySessionRef'
  > & {
    streamingPhaseBySessionRef: { current: Record<string, StreamingPhase> }
    hitlVisibleBySessionRef: { current: Record<string, boolean> }
    hitlRequestBySessionRef: { current: Record<string, HITLRequest | null> }
  }
  resolveSessionKey: (sessionKey?: string | null) => string
}): boolean {
  const key = resolveSessionKey(sessionKey)
  if (!key) return false
  const state = useStore.getState()
  const streamState = refs.streamStateBySessionRef.current[key]
  return shouldPreserveSessionLiveProjectionByPolicy({
    sessionKey,
    resolvedSessionKey: key,
    subscriptions: (state.chatSubscriptions || {}) as Record<string, ChatSubscription>,
    messages: selectStoreSessionMessages(state, key),
    hasAbortController: refs.abortControllersRef.current.has(key),
    hasExecutionId: refs.executionIdBySessionRef.current.has(key),
    isLoading: selectStoreLoadingBySessionKey(state, key),
    streamingPhase: refs.streamingPhaseBySessionRef.current[key]?.phase,
    hasBufferedStreamProjection: Boolean(
      refs.streamingContentBySessionRef.current[key] ||
      streamState?.hasTokens ||
      streamState?.blocks?.length
    ),
    hasVisibleHitl: Boolean(
      refs.hitlVisibleBySessionRef.current[key] ||
      refs.hitlRequestBySessionRef.current[key]
    ),
  })
}

export function hasActiveSessionRuntimeStreamGate({
  sessionKey,
  refs,
  resolveSessionKey,
}: {
  sessionKey?: string | null
  refs: Pick<RuntimeStateRefs, 'abortControllersRef' | 'executionIdBySessionRef'>
  resolveSessionKey: (sessionKey?: string | null) => string
}): boolean {
  const key = resolveSessionKey(sessionKey)
  if (!key) return false
  const state = useStore.getState()
  return (
    refs.abortControllersRef.current.has(key) ||
    refs.executionIdBySessionRef.current.has(key) ||
    selectStoreLoadingBySessionKey(state, key)
  )
}

export function getOrCreateStreamState(
  sessionKey: string,
  streamStateBySessionRef: RuntimeStateRefs['streamStateBySessionRef']
): StreamStateEntry {
  if (!streamStateBySessionRef.current[sessionKey]) {
    streamStateBySessionRef.current[sessionKey] = {
      blocks: [],
      hasTokens: false,
      terminalEventReceived: false,
      terminalEventType: null,
    }
  }
  const state = streamStateBySessionRef.current[sessionKey]
  if (typeof state.terminalEventReceived !== 'boolean') {
    state.terminalEventReceived = false
  }
  return state
}

export function executeResetStreamBlocks({
  sessionKey,
  blocks = [],
  options = {},
  refs,
  actions,
}: {
  sessionKey: string
  blocks?: ChatBlock[]
  options?: { preserveExistingStreamingBlocks?: boolean }
  refs: Pick<RuntimeStateRefs, 'streamStateBySessionRef' | 'lastEdgeTypeBySessionRef' | 'streamEventFingerprintsBySessionRef'>
  actions: {
    resolveSessionKey: (sessionKey?: string | null) => string
    clearPendingStreamBlocksForSession: (sessionKey?: string | null) => void
  }
}): void {
  const resolvedSessionKey = actions.resolveSessionKey(sessionKey)
  actions.clearPendingStreamBlocksForSession(sessionKey)
  if (resolvedSessionKey !== sessionKey) {
    actions.clearPendingStreamBlocksForSession(resolvedSessionKey)
  }

  const storeKey = resolvedSessionKey || sessionKey
  const storeMessages = useStore.getState().chatMessagesBySession?.[storeKey] || []
  const initialBlocks = resolveInitialStreamBlocksForReset({
    blocks,
    preserveExistingStreamingBlocks: options.preserveExistingStreamingBlocks !== false,
    storeMessages,
  })

  refs.streamStateBySessionRef.current[sessionKey] = {
    blocks: initialBlocks,
    hasTokens: false,
    terminalEventReceived: false,
    terminalEventType: null,
  }
  delete refs.lastEdgeTypeBySessionRef.current[sessionKey]
  delete refs.streamEventFingerprintsBySessionRef.current[sessionKey]
  if (resolvedSessionKey !== sessionKey) {
    delete refs.streamEventFingerprintsBySessionRef.current[resolvedSessionKey]
  }
}

export function executeTerminalizeVisibleStreamingAssistants({
  sessionKey,
  assistantIndices,
  refs: { coreMessageCacheRef },
  actions: { resolveSessionKey, flushPendingStreamBlocksForSession, updateChatMessage },
}: {
  sessionKey?: string | null
  assistantIndices?: number[]
  refs: { coreMessageCacheRef: { current: WeakMap<object, ChatMessage> } }
  actions: {
    resolveSessionKey: (sessionKey?: string | null) => string
    flushPendingStreamBlocksForSession: (sessionKey?: string | null) => void
    updateChatMessage: ChatStore['updateChatMessage']
  }
}): string {
  const key = resolveSessionKey(sessionKey)
  flushPendingStreamBlocksForSession(key)
  const sessionMessages = toCoreChatMessages(
    selectStoreSessionMessages(useStore.getState(), key),
    coreMessageCacheRef.current
  )
  const targetIndices = assistantIndices ?? sessionMessages.reduce<number[]>((indices, message, index) => {
    if (message?.role === 'assistant' && message?.isStreaming) indices.push(index)
    return indices
  }, [])

  Array.from(new Set(targetIndices)).forEach((index) => {
    const message = sessionMessages[index]
    if (message?.role !== 'assistant' || !message?.isStreaming) return
    updateChatMessage(
      index,
      (previous) => ({
        isStreaming: false,
        blocks: finalizeTerminalBlocks(
          Array.isArray(previous.blocks) ? (previous.blocks as ChatBlock[]) : []
        ),
      }),
      key
    )
  })

  return key
}

export function executeApplyEventToBlocks({
  sessionKey,
  event,
  blocks,
  refs,
  actions,
}: {
  sessionKey: string
  event: EventToBlocksSSEEvent
  blocks?: ChatBlock[]
  refs: Pick<RuntimeStateRefs, 'lastEdgeTypeBySessionRef'>
  actions: {
    getStreamState: (sessionKey: string) => StreamStateEntry
    resolveToolSlotConfig: NonNullable<ProcessEventOptions['resolveToolSlotConfig']>
    registerHitlRequest: (
      incoming: Partial<HITLRequest> | null,
      sessionKey?: string | null,
      options?: { reveal?: boolean }
    ) => void
    setChatLoading: ChatStore['setChatLoading']
  }
}): { blocks: ChatBlock[]; status: unknown; meta: unknown; skipped?: boolean } {
  const eventType = event?.event || event?.type
  const state = actions.getStreamState(sessionKey)
  if (eventType === 'llm_token' || eventType === 'content_chunk' || eventType === 'intermediate_token') {
    state.hasTokens = true
  }

  const result = processEventToBlocks(event, blocks ?? state.blocks, {
    resolveToolSlotConfig: actions.resolveToolSlotConfig,
    lastEdgeType: refs.lastEdgeTypeBySessionRef.current[sessionKey],
  })
  state.blocks = result.blocks

  if (result.meta?.detectedEdgeType) {
    const detected = result.meta.detectedEdgeType as string
    console.log(`[useChatCore] Edge Type Detected: ${detected} for session ${sessionKey}`)
    refs.lastEdgeTypeBySessionRef.current[sessionKey] = detected
  }
  if (result.meta?.edgeTypeConsumed) {
    console.log(`[useChatCore] Edge Type Consumed/Cleared for session ${sessionKey}`)
    delete refs.lastEdgeTypeBySessionRef.current[sessionKey]
  }
  if (result.meta?.hitl && (eventType === 'awaiting_input' || eventType === 'interrupt_requested')) {
    const hitl = result.meta.hitl as any
    actions.registerHitlRequest({
      message: hitl.prompt,
      input_type: hitl.inputType,
      choices: hitl.choices,
      pending_output: hitl.pendingOutput,
      tool_name: event.data?.node_name,
      timeout_seconds: hitl.timeoutSeconds,
      continue_node_id: hitl.continueNodeId,
      reject_node_id: hitl.rejectNodeId,
      session_id: hitl.sessionId,
      execution_id: hitl.executionId,
    }, sessionKey)
    actions.setChatLoading(false, sessionKey)
  }

  return result as { blocks: ChatBlock[]; status: unknown; meta: unknown }
}

export interface LiveTurnBlocksWriteOptions {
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

export function executeApplyLiveTurnBlocksThroughGate({
  sessionKey,
  compute,
  options,
  refs,
  actions,
}: {
  sessionKey: string | null | undefined
  compute: (baseBlocks: ChatBlock[], key: string) => ChatBlock[]
  options: LiveTurnBlocksWriteOptions
  refs: {
    streamBlockBufferRef: { current: StreamBlockBuffer | null }
    coreMessageCacheRef: { current: WeakMap<object, ChatMessage> }
  }
  actions: {
    ensureCurrentTurnAssistantOwner: (
      sessionKey?: string | null,
      options?: LiveTurnBlocksWriteOptions['ensure'] & { eventType?: string | null }
    ) => CurrentTurnAssistantOwnerResolution
    getStreamState: (sessionKey: string) => StreamStateEntry
    patchCurrentTurnAssistantBlocks: (
      sessionKey: string | null | undefined,
      updater: (blocks: ChatBlock[], resolution: CurrentTurnAssistantOwnerResolution) => ChatBlock[],
      options?: LiveTurnBlocksWriteOptions['patch'] & { eventType?: string | null }
    ) => CurrentTurnAssistantOwnerResolution
    clearPendingStreamBlocksForSession: (sessionKey?: string | null) => void
  }
}): { key: string; blocks: ChatBlock[] } {
  const eventType = options.eventType ?? null
  const resolution = actions.ensureCurrentTurnAssistantOwner(sessionKey, {
    allowCreate: options.ensure?.allowCreate ?? true,
    requireNewTurnBoundary: options.ensure?.requireNewTurnBoundary,
    allowReuseCompletedCurrentTurnOwner:
      options.ensure?.allowReuseCompletedCurrentTurnOwner ?? true,
    initializeNewTurnState: options.ensure?.initializeNewTurnState,
    eventType,
    incomingTraceKey: options.ensure?.incomingTraceKey,
  })
  const key = resolution.targetSessionKey
  const streamState = actions.getStreamState(key)
  const ownerMessage = typeof resolution.targetMessageIndex === 'number'
    ? toCoreChatMessages(
        selectStoreSessionMessages(useStore.getState(), key),
        refs.coreMessageCacheRef.current
      )[resolution.targetMessageIndex]
    : null
  const ownerBlocks = Array.isArray(ownerMessage?.blocks)
    ? (ownerMessage.blocks as ChatBlock[])
    : undefined

  const baseBlocks = options.seedFromOwner || streamState.blocks.length === 0
    ? ownerBlocks
    : streamState.blocks

  const nextBlocks = compute(Array.isArray(baseBlocks) ? baseBlocks : [], key)
  streamState.blocks = nextBlocks

  if (options.defer) {
    refs.streamBlockBufferRef.current?.stage(key, nextBlocks)
    return { key, blocks: nextBlocks }
  }

  const patchResolution = actions.patchCurrentTurnAssistantBlocks(
    key,
    () => nextBlocks,
    {
      allowCreate: options.patch?.allowCreate ?? false,
      allowReuseCompletedCurrentTurnOwner:
        options.patch?.allowReuseCompletedCurrentTurnOwner ?? true,
      eventType,
      projectionAction: options.patch?.projectionAction,
      projectionSource: options.patch?.projectionSource,
    }
  )
  if (typeof patchResolution.targetMessageIndex === 'number') {
    actions.clearPendingStreamBlocksForSession(key)
  } else {
    refs.streamBlockBufferRef.current?.stage(key, nextBlocks)
  }
  return { key, blocks: nextBlocks }
}
