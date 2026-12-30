import {
  type ChatBlock,
  type MessageMetadata,
  type ParallelSlot,
} from '../../utils/messageHelpers'
import {
  buildInterruptedApiResponseBlock,
  buildInterruptedDiagnosticErrorBlock,
  buildInterruptedMetadataPatch,
  isPipelineInterruptedBlock,
  isRequestByteBudgetReason,
  isUnspecificInterruptionReason,
  readInterruptionBlockReason,
} from '../helpers/interruptedReasonUx'
import type { ChatMessage, SSEEvent, SSEEventData, StreamingPhase } from '../types'
import {
  applyTraceIdentityToMetadata,
  resolveTraceIdentityFromUnknown,
  type TraceIdentity,
} from '../../contracts/traceIdentity'
import type { TokenGridState } from '../../utils/tokenGrid'
import { readSummaryProgress, resolveSessionCompactionLifecycle, sessionCompactionActivityKey } from '../../utils/sessionCompaction'
import type { CurrentTurnProjectionMessageUpdater } from './currentTurnProjection'

type UpdateParallelSlot = (
  groupId: string,
  nodeId: string,
  updater: (slot: ParallelSlot) => ParallelSlot,
  expectedNodes?: string[],
  sessionKey?: string | null
) => boolean

interface HandlePipelineRuntimeEventParams {
  event: SSEEvent
  eventType: string | null | undefined
  data: SSEEventData | undefined
  resolvedSessionKey: string
  currentExecutionId?: string | null
  debugMode: boolean
  terminalEventAlreadyReceived: boolean
  updateLastChatMessage: (updater: unknown, sessionKey?: string | null) => void
  applyCurrentTurnProjectionAction?: CurrentTurnProjectionMessageUpdater
  setNodeTerminal: (sessionKey: string, isTerminal: boolean) => void
  currentStreamingPhase: StreamingPhase | undefined
  setStreamingPhaseForSession: (sessionKey: string, phase: StreamingPhase) => void
  applyStreamBlocksToLastMessage: (
    event: SSEEvent,
    sessionKey?: string | null,
    options?: { defer?: boolean; preferNewTurnPlaceholder?: boolean }
  ) => { blocks: ChatBlock[]; status: unknown; meta: unknown } | null
  updateParallelSlot: UpdateParallelSlot
  ensureParallelContainer: (
    groupId: string,
    expectedNodes?: string[],
    sessionKey?: string | null
  ) => void
  resetExecutionState: () => void
  streamState: {
    blocks: ChatBlock[]
    hasTokens: boolean
    [key: string]: unknown
  }
  resetStreamBlocks: (sessionKey: string, blocks?: ChatBlock[]) => void
  setTokenGridForSession: (sessionKey: string, next: TokenGridState | null) => void
  scheduleExecutionReset: () => void
  finalizeExecutionProgressForSession: (sessionKey: string) => void
  finalizeAssistantTurnForSession: (
    sessionKey: string,
    options?: { eventType?: string | null }
  ) => void
  patchCurrentTurnAssistantMessage: (
    sessionKey: string | null | undefined,
    updater: unknown,
    options?: { allowCreate?: boolean; allowReuseCompletedCurrentTurnOwner?: boolean; eventType?: string | null }
  ) => void
  markTerminalEventReceived?: (sessionKey: string, eventType?: string) => void
}

function buildPhase(
  base: StreamingPhase | undefined,
  patch: Partial<StreamingPhase>
): StreamingPhase {
  return {
    phase: base?.phase || 'idle',
    toolName: base?.toolName || null,
    processorName: base?.processorName || null,
    step: base?.step ?? null,
    startTime: base?.startTime ?? null,
    ...patch,
  }
}

function completeLatestProcessorStartBlock(
  blocks: ChatBlock[],
  data: SSEEventData | undefined
): ChatBlock[] {
  const nextBlocks = [...(blocks || [])]
  for (let index = nextBlocks.length - 1; index >= 0; index -= 1) {
    const block = nextBlocks[index] as { type?: string; completed?: boolean }
    if (block?.type !== 'processor_start' || block.completed === true) continue
    nextBlocks[index] = {
      ...nextBlocks[index],
      completed: true,
      executionTime: data?.execution_time_ms,
      tokens: data?.total_tokens,
    } as unknown as ChatBlock
    return nextBlocks
  }
  return blocks
}

function handleNodeStartOrProcessorStart(
  params: HandlePipelineRuntimeEventParams
): boolean {
  params.setNodeTerminal(params.resolvedSessionKey, Boolean(params.data?.is_terminal))
  params.setStreamingPhaseForSession(
    params.resolvedSessionKey,
    buildPhase(params.currentStreamingPhase, {
      phase: 'processing',
      toolName: null,
      processorName: (params.data?.processor_name as string) || null,
      step: (params.data?.step as number) || null,
      startTime: Date.now(),
    })
  )
  params.applyStreamBlocksToLastMessage(params.event, params.resolvedSessionKey)
  return true
}

function handleProcessorComplete(params: HandlePipelineRuntimeEventParams): boolean {
  const patchProcessorComplete = (prev: Partial<ChatMessage>) => {
    const blocks = completeLatestProcessorStartBlock(
      (prev.blocks as unknown as ChatBlock[]) || [],
      params.data
    )
    return { blocks }
  }

  if (params.applyCurrentTurnProjectionAction) {
    params.applyCurrentTurnProjectionAction(
      'patchParallelLane',
      patchProcessorComplete,
      params.resolvedSessionKey,
      { eventType: params.eventType || 'processor_complete', source: 'pipeline_runtime_events' }
    )
  } else {
    params.updateLastChatMessage(patchProcessorComplete, params.resolvedSessionKey)
  }

  if (params.data?.group_id && params.data?.node_id) {
    params.updateParallelSlot(
      params.data.group_id,
      params.data.node_id,
      (slot) => ({
        ...slot,
        status:
          params.data?.status === 'failed' || params.data?.status === 'error'
            ? 'error'
            : 'completed',
        blocks: completeLatestProcessorStartBlock(
          (slot.blocks || []) as ChatBlock[],
          params.data
        ),
      }),
      [],
      params.resolvedSessionKey
    )
  }
  return true
}

function handleSessionCompactionStatus(params: HandlePipelineRuntimeEventParams): boolean {
  const lifecycle = resolveSessionCompactionLifecycle(params.data)
  if (!lifecycle || params.terminalEventAlreadyReceived) return true
  const eventExecutionId = resolveTraceIdentityFromUnknown(params.event)?.executionId
    || params.data?.execution_id
  if (params.currentExecutionId && eventExecutionId && params.currentExecutionId !== eventExecutionId) return true
  const step = typeof params.data?.iteration === 'number' ? params.data.iteration : null
  const compactionKey = sessionCompactionActivityKey({ ...params.data, execution_id: eventExecutionId })
  const current = params.currentStreamingPhase
  const sameCompaction = current?.phase === 'processing'
    && current.processorName === 'Session compaction'
    && (current.compactionKey ? current.compactionKey === compactionKey : current.step === step)
  const closed = params.streamState.blocks.some((block) => {
    const record = block as unknown as Record<string, unknown>
    return record.compactionKey === compactionKey && record.completed === true
  })
  if (lifecycle === 'running' && closed) return true

  if (lifecycle === 'terminal' && sameCompaction) {
    params.setStreamingPhaseForSession(
      params.resolvedSessionKey,
      buildPhase(params.currentStreamingPhase, {
        phase: 'idle',
        toolName: null,
        processorName: null,
        step: null,
        startTime: null,
      })
    )
  } else if (lifecycle === 'running') {
    const summaryProgress = readSummaryProgress(params.data)
    if (sameCompaction && current.summaryProgress && (!summaryProgress || summaryProgress.seq <= current.summaryProgress.seq)) return true
    params.setStreamingPhaseForSession(
      params.resolvedSessionKey,
      buildPhase(current, {
        phase: 'processing',
        toolName: null,
        processorName: 'Session compaction',
        compactionKey,
        summaryProgress,
        step,
        // A preceding processor/tool clock is not compaction elapsed time.
        startTime: sameCompaction ? current.startTime ?? Date.now() : Date.now(),
      })
    )
  }

  params.applyStreamBlocksToLastMessage(params.event, params.resolvedSessionKey)
  return true
}

function buildProviderRetryLabel(data: SSEEventData | undefined): string {
  const verb = String(data?.reason || '') === 'transport_error' ? 'Reconnecting' : 'Retrying'
  const attempt = Number(data?.attempt)
  const limit = Number(data?.limit)
  if (!Number.isFinite(attempt) || attempt <= 0) return verb
  if (!Number.isFinite(limit) || limit <= 0) return `${verb} ${attempt}`
  return `${verb} ${attempt}/${limit}`
}

function handleProviderRetry(params: HandlePipelineRuntimeEventParams): boolean {
  // Pre-payload retry of the same turn: indicator only. No stream block is
  // applied, so the retry never becomes transcript content and never finalizes
  // or fails the turn — a later attempt may still succeed.
  params.setStreamingPhaseForSession(
    params.resolvedSessionKey,
    buildPhase(params.currentStreamingPhase, {
      phase: 'connecting',
      toolName: null,
      processorName: buildProviderRetryLabel(params.data),
      startTime: Date.now(),
    })
  )
  return true
}

function handleCompactionBoundaryRestart(params: HandlePipelineRuntimeEventParams): boolean {
  params.setStreamingPhaseForSession(
    params.resolvedSessionKey,
    buildPhase(params.currentStreamingPhase, {
      phase: 'connecting',
      toolName: null,
      processorName: null,
      step: null,
      startTime: Date.now(),
    })
  )
  return true
}

function normalizeDiagnosticErrorText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function isGenericErrorInterruptionBlock(block: ChatBlock): boolean {
  return isPipelineInterruptedBlock(block) && readInterruptionBlockReason(block)?.toLowerCase() === 'error'
}

function mergeInterruptedDiagnosticBlocks(
  existingBlocks: ChatBlock[],
  data: SSEEventData
): ChatBlock[] {
  const diagnosticError = buildInterruptedDiagnosticErrorBlock(data) as unknown as ChatBlock | null
  const receipt = buildInterruptedApiResponseBlock(data)
  const interruptionBlock = receipt as unknown as ChatBlock
  const isByteBudget = receipt.reason_category === 'error' && isRequestByteBudgetReason(receipt.reason)
  const rawReason = normalizeDiagnosticErrorText(data.reason).toLowerCase()
  let nextBlocks = [...existingBlocks]

  if (diagnosticError) {
    const diagnosticContent = normalizeDiagnosticErrorText(
      (diagnosticError as unknown as { content?: unknown }).content
    )
    const hasMatchingError = nextBlocks.some((block) => (
      block.type === 'error' &&
      normalizeDiagnosticErrorText((block as unknown as { content?: unknown }).content) === diagnosticContent
    ))
    if (!hasMatchingError) {
      const firstInterruptionIndex = nextBlocks.findIndex(isPipelineInterruptedBlock)
      nextBlocks = firstInterruptionIndex >= 0
        ? [
            ...nextBlocks.slice(0, firstInterruptionIndex),
            diagnosticError,
            ...nextBlocks.slice(firstInterruptionIndex),
          ]
        : [...nextBlocks, diagnosticError]
    }
  }

  const suppressGenericError = !isByteBudget && rawReason === 'error'
    && nextBlocks.some((block) => block.type === 'error')
  if (suppressGenericError) {
    nextBlocks = nextBlocks.filter((block) => !isGenericErrorInterruptionBlock(block))
  }

  const interruptionIndex = nextBlocks.findIndex(isPipelineInterruptedBlock)
  if (interruptionIndex < 0 && !suppressGenericError) {
    nextBlocks.push(interruptionBlock)
  } else if (isByteBudget && interruptionIndex >= 0) {
    const existing = nextBlocks[interruptionIndex]
    if (isPipelineInterruptedBlock(existing) && isUnspecificInterruptionReason(readInterruptionBlockReason(existing))) {
      nextBlocks[interruptionIndex] = interruptionBlock
    }
  }
  return nextBlocks
}

function buildPipelineTerminalMessagePatch(
  prev: Partial<ChatMessage>,
  data: SSEEventData,
  isInterruptedTerminalEvent: boolean,
  terminalTraceIdentity?: TraceIdentity | null
): Partial<ChatMessage> {
  const existingBlocks = [...((prev.blocks as unknown as ChatBlock[]) || [])]
  const interruptedMetadataPatch = isInterruptedTerminalEvent
    ? buildInterruptedMetadataPatch(data)
    : {}
  const mergedMetadataBase: MessageMetadata = {
    ...(prev.metadata || {}),
    ...(data.metadata as MessageMetadata | undefined),
    ...(interruptedMetadataPatch as MessageMetadata),
    // An empty array is truthy in JavaScript, so a terminal payload carrying
    // `terminal_processors: []` used to overwrite accumulated processor output
    // with nothing. That empty array is exactly what the interrupted contract
    // publishes (`set_persistable_processors(payload, [])`), so every interrupt
    // silently erased the recovery source the message metadata already held.
    ...(Array.isArray(data.terminal_processors) && data.terminal_processors.length > 0
      ? { terminal_processors: data.terminal_processors }
      : {}),
  }
  const resolvedTerminalTraceIdentity =
    terminalTraceIdentity ||
    resolveTraceIdentityFromUnknown(data) ||
    resolveTraceIdentityFromUnknown({ metadata: mergedMetadataBase })
  const mergedMetadata = (applyTraceIdentityToMetadata(
    mergedMetadataBase,
    resolvedTerminalTraceIdentity || null
  ) || mergedMetadataBase) as MessageMetadata

  let nextBlocks: ChatBlock[] = existingBlocks

  if (isInterruptedTerminalEvent) {
    nextBlocks = mergeInterruptedDiagnosticBlocks(nextBlocks, data)
  }

  return {
    blocks: nextBlocks,
    metadata: mergedMetadata,
  }
}

function isForeignTerminalProjectionOwner(
  owner: Partial<ChatMessage>,
  terminalTraceIdentity: TraceIdentity | null
): boolean {
  if (!terminalTraceIdentity) return false
  const ownerTraceIdentity = resolveTraceIdentityFromUnknown(owner)
  return Boolean(
    ownerTraceIdentity?.executionId
    && terminalTraceIdentity.executionId
    && ownerTraceIdentity.executionId !== terminalTraceIdentity.executionId
  )
}

function handlePipelineTerminalEvent(
  params: HandlePipelineRuntimeEventParams
): boolean {
  const isInterruptedTerminalEvent = params.eventType === 'pipeline_interrupted'
  const terminalTraceIdentity = resolveTraceIdentityFromUnknown(params.event)
  const terminalData = params.data
  let terminalProjectionAdmitted = true
  const buildTerminalPatch = (prev: Partial<ChatMessage>): Partial<ChatMessage> | null => {
    if (isForeignTerminalProjectionOwner(prev, terminalTraceIdentity)) {
      terminalProjectionAdmitted = false
      return null
    }
    return buildPipelineTerminalMessagePatch(
      prev as ChatMessage,
      terminalData as SSEEventData,
      isInterruptedTerminalEvent,
      terminalTraceIdentity
    )
  }

  if (params.terminalEventAlreadyReceived) {
    if (terminalData) {
      params.patchCurrentTurnAssistantMessage(
        params.resolvedSessionKey,
        buildTerminalPatch,
        {
          allowCreate: false,
          allowReuseCompletedCurrentTurnOwner: true,
          eventType: params.eventType || null,
        }
      )
    }
    return true
  }

  if (terminalData) {
    params.patchCurrentTurnAssistantMessage(
      params.resolvedSessionKey,
      buildTerminalPatch,
      {
        allowCreate: false,
        allowReuseCompletedCurrentTurnOwner: true,
        eventType: params.eventType || null,
      }
    )
    if (!terminalProjectionAdmitted) return true
  }
  params.markTerminalEventReceived?.(params.resolvedSessionKey, params.eventType || undefined)
  params.finalizeAssistantTurnForSession(params.resolvedSessionKey, {
    eventType: params.eventType || null,
  })
  params.scheduleExecutionReset()
  return true
}

function handleParallelOrErrorEvent(
  params: HandlePipelineRuntimeEventParams
): boolean {
  if (params.data?.group_id && params.data?.node_id) {
    params.updateParallelSlot(
      params.data.group_id,
      params.data.node_id,
      (slot) => {
        slot.status = 'error'
        slot.blocks.push({
          type: 'error',
          content: (params.data?.error as string) || (params.data?.message as string) || 'Error',
          errorType: params.data?.error_type,
          traceback: params.data?.traceback,
        } as unknown as ChatBlock)
        return slot
      },
      [],
      params.resolvedSessionKey
    )
    return true
  }
  params.applyStreamBlocksToLastMessage(params.event, params.resolvedSessionKey)
  return true
}

export function handlePipelineRuntimeStreamEvent(
  params: HandlePipelineRuntimeEventParams
): boolean {
  switch (params.eventType) {
    case 'node_start':
    case 'processor_start':
      return handleNodeStartOrProcessorStart(params)
    case 'processor_output':
      params.applyStreamBlocksToLastMessage(params.event, params.resolvedSessionKey)
      return true
    case 'processor_complete':
      return handleProcessorComplete(params)
    case 'session_compaction_status':
      return handleSessionCompactionStatus(params)
    case 'compaction_boundary_restart':
      return handleCompactionBoundaryRestart(params)
    case 'provider_retry':
      return handleProviderRetry(params)
    case 'parallel_group_start':
      params.ensureParallelContainer(
        params.data?.group_id || '',
        (params.data?.expected_nodes as string[]) || [],
        params.resolvedSessionKey
      )
      return true
    case 'pipeline_start': {
      const currentStreamBlocks = params.streamState.blocks
      params.resetExecutionState()
      // A recursion cycle can start before a frame-buffered assistant delta
      // successfully commits to its Zustand owner. The in-memory stream lineage
      // is still authoritative at this boundary; seeding from the store alone
      // would clear that intermediate text until terminal history recovery.
      params.resetStreamBlocks(params.resolvedSessionKey, currentStreamBlocks)
      params.setTokenGridForSession(params.resolvedSessionKey, null)
      params.setStreamingPhaseForSession(
        params.resolvedSessionKey,
        buildPhase(params.currentStreamingPhase, {
          phase: 'processing',
          toolName: null,
          processorName: (params.data?.processor_name as string) || null,
          step: (params.data?.step as number) || null,
          startTime: Date.now(),
        })
      )
      return true
    }
    case 'pipeline_end':
    case 'pipeline_complete':
    case 'pipeline_status_update':
      if (
        params.eventType === 'pipeline_status_update' &&
        String(params.data?.status || '').trim().toLowerCase() !== 'idle'
      ) {
        return false
      }
      return handlePipelineTerminalEvent(params)
    case 'pipeline_interrupted':
      return handlePipelineTerminalEvent(params)
    case 'perception_log':
    case 'image_generation':
    case 'pipeline_error':
    case 'error':
    case 'execution_error':
      params.applyStreamBlocksToLastMessage(params.event, params.resolvedSessionKey)
      return true
    case 'processor_error':
    case 'node_error':
    case 'subgraph_error':
    case 'script_syntax_error':
    case 'script_execution_error':
      return handleParallelOrErrorEvent(params)
    default:
      return false
  }
}
