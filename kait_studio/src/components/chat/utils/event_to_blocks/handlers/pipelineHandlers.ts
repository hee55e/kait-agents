import { resolveSessionCompactionLifecycle, sessionCompactionActivityKey } from '../../sessionCompaction'
import { mergeStreamingText } from '../../textMerger'
import type {
  ChatBlock,
  ContentBlock,
  ParallelContainerBlock,
  ParallelSlot,
} from '../../messageHelpers'
import type { EventContext, MutableProcessState } from '../context'
import { isImageMarkdownContent } from '../media'
import {
  ensureParallelContainer,
  ensureSlot,
  updateParallelSlot,
} from '../parallel'
import { finalizeTerminalBlocks } from '../../toolRuntime'
import type { ProcessEventResult } from '../types'

const TERMINAL_PIPELINE_EVENTS = new Set([
  'pipeline_end',
  'pipeline_complete',
  'pipeline_status_update',
  'pipeline_interrupted',
  'ephemeral_complete',
])

const ROUTE_HINTS: Record<string, string> = {
  loop_iteration: 'cyclic',
  conditional_branch: 'conditional',
  selective_route_chosen: 'selective',
}

const HITL_WAIT_EVENTS = new Set([
  'interrupt_requested',
  'awaiting_input',
  'execution_paused',
])

const SESSION_COMPACTION_STATUS_LABELS: Record<string, string> = {
  checking: 'Checking',
  summarizing: 'Summarizing',
  complete: 'Complete',
  completed: 'Complete',
  failed: 'Failed',
  unresolved: 'Needs attention',
}

const NODE_STATUS_EVENTS = new Set([
  'graph_node_update',
  'node_end',
  'node_complete',
  'processor_complete',
])

export function handlePipelineLifecycle(
  context: EventContext,
  state: MutableProcessState
): ProcessEventResult | null {
  if (context.eventType === 'pipeline_start') {
    // Request/runtime owners reset their own state before starting a new turn.
    // This shared reducer may also receive recursion-cycle starts after visible
    // text and tool evidence already exist, so it must not erase caller-owned
    // blocks or emit a second storage-reset command.
    return { blocks: [...state.blocks], status: 'thinking', meta: null }
  }

  if (!context.eventType || !TERMINAL_PIPELINE_EVENTS.has(context.eventType)) {
    return null
  }

  return {
    blocks: finalizeTerminalBlocks(state.blocks),
    status: 'complete',
    meta: { finished: true },
  }
}

export function handleStructureEvent(
  context: EventContext,
  state: MutableProcessState
): boolean {
  switch (context.eventType) {
    case 'parallel_group_start':
      applyParallelGroupStart(context, state)
      return true
    case 'node_start':
    case 'processor_start':
      applyProcessorStart(context, state)
      return true
    case 'session_compaction_status':
      applySessionCompactionStatus(context, state)
      return true
    case 'loop_iteration':
    case 'conditional_branch':
    case 'selective_route_chosen':
      applyRouteHint(context, state)
      return true
    case 'interrupt_requested':
    case 'awaiting_input':
    case 'execution_paused':
      applyHitlWaitMeta(context, state)
      return true
    case 'processor_output':
      applyProcessorOutput(context, state)
      return true
    case 'graph_node_update':
    case 'node_end':
    case 'node_complete':
    case 'processor_complete':
      applyNodeStatusUpdate(context, state)
      return true
    default:
      return false
  }
}

function applyParallelGroupStart(context: EventContext, state: MutableProcessState): void {
  if (!context.groupId) return
  const result = ensureParallelContainer(
    state.blocks,
    context.groupId,
    context.data?.expected_nodes
  )
  state.blocks = result.blocks
  state.meta = { groupId: context.groupId, detectedEdgeType: 'parallel' }
  console.log('[EventToBlocks] Parallel Group Start -> Set EdgeType: parallel')
}

function applyProcessorStart(context: EventContext, state: MutableProcessState): void {
  state.status = 'processing'
  state.meta = { processorName: context.data?.processor_name }
  const currentEdgeType = context.options.lastEdgeType

  console.log(
    `[EventToBlocks] ProcessorStart. Parallel: ${context.isParallelEvent}, LastEdge: ${currentEdgeType}`
  )

  if (
    context.isParallelEvent &&
    context.groupId &&
    context.nodeId
  ) {
    state.meta.groupId = context.groupId
    state.meta.nodeId = context.nodeId
    state.blocks = upsertParallelProcessorStart(state.blocks, context, currentEdgeType)
    return
  }

  const processorBlock = buildProcessorStartBlock(context, currentEdgeType)
  state.blocks.push(processorBlock)
  if (currentEdgeType) {
    state.meta.edgeTypeConsumed = true
  }
}

function upsertParallelProcessorStart(
  blocks: ChatBlock[],
  context: EventContext,
  currentEdgeType: string | undefined
): ChatBlock[] {
  const result = ensureParallelContainer(
    blocks,
    context.groupId as string,
    context.data?.expected_nodes
  )
  const { slot, wasCreated } = ensureSlot(
    result.container,
    context.nodeId as string,
    context.nodeName
  )

  const updatedSlot: ParallelSlot = {
    ...slot,
    status: 'running',
    title: context.nodeName || slot.title,
    blocks: [...slot.blocks, buildProcessorStartBlock(context, currentEdgeType || 'parallel')],
  }

  const updatedContainer: ParallelContainerBlock = {
    ...result.container,
    slots: wasCreated
      ? [...result.container.slots, updatedSlot]
      : result.container.slots.map((s) =>
          s.nodeId === context.nodeId ? updatedSlot : s
        ),
  }

  const newBlocks = [...result.blocks]
  newBlocks[result.index] = updatedContainer
  return newBlocks
}

function buildProcessorStartBlock(
  context: EventContext,
  edgeType: string | undefined
): ChatBlock {
  return {
    type: 'processor_start',
    processorName: context.data?.processor_name || context.data?.node_name,
    processorType: context.data?.processor_type,
    step: context.data?.step,
    sequence: context.data?.sequence,
    timestamp: new Date().toISOString(),
    edgeType,
    nodeId: context.data?.node_id,
  } as ChatBlock
}

function resolveSessionCompactionStatusLabel(context: EventContext): string {
  const phase = typeof context.data?.phase === 'string'
    ? context.data.phase.trim().toLowerCase()
    : ''
  const status = typeof context.data?.status === 'string'
    ? context.data.status.trim().toLowerCase()
    : ''
  const terminalStatus = resolveSessionCompactionLifecycle({ status, phase: '' }) === 'terminal'
  if (terminalStatus) {
    return (phase === 'unresolved' ? SESSION_COMPACTION_STATUS_LABELS[phase] : SESSION_COMPACTION_STATUS_LABELS[status]) || 'Stopped'
  }
  return SESSION_COMPACTION_STATUS_LABELS[phase]
    || SESSION_COMPACTION_STATUS_LABELS[status]
    || 'Running'
}

function applySessionCompactionStatus(context: EventContext, state: MutableProcessState): void {
  const lifecycle = resolveSessionCompactionLifecycle(context.data)
  if (!lifecycle) return
  state.status = lifecycle === 'running' ? 'processing' : null
  state.meta = { sessionCompactionStatus: context.data?.status || null }
  const compactionKey = sessionCompactionActivityKey(context.data)
  const block = {
    type: 'processor_start',
    processorName: 'Session compaction',
    processorType: 'session_compaction',
    statusMessage: resolveSessionCompactionStatusLabel(context),
    step: typeof context.data?.iteration === 'number' ? context.data.iteration : undefined,
    completed: lifecycle === 'terminal',
    compactionKey,
    timestamp: new Date().toISOString(),
  } as ChatBlock

  const previousIndex = [...state.blocks].reverse().findIndex((candidate) => (
    candidate.type === 'processor_start'
    && (candidate as { processorType?: unknown }).processorType === 'session_compaction'
    && ((candidate as unknown as Record<string, unknown>).compactionKey === compactionKey
      || (!(candidate as unknown as Record<string, unknown>).compactionKey
        && (candidate as unknown as Record<string, unknown>).step === context.data?.iteration))
  ))
  if (previousIndex < 0) {
    state.blocks.push(block)
    return
  }
  const index = state.blocks.length - 1 - previousIndex
  const previousBlock = state.blocks[index] as unknown as Record<string, unknown>
  if (previousBlock.completed === true && lifecycle === 'running') return
  state.blocks = [
    ...state.blocks.slice(0, index),
    {
      ...previousBlock,
      ...block,
      timestamp: previousBlock.timestamp || block.timestamp,
    } as ChatBlock,
    ...state.blocks.slice(index + 1),
  ]
}

function applyRouteHint(context: EventContext, state: MutableProcessState): void {
  if (!context.eventType) return
  const edgeType = ROUTE_HINTS[context.eventType]
  if (!edgeType) return
  state.meta = { detectedEdgeType: edgeType }
  if (context.eventType === 'loop_iteration') {
    console.log('[EventToBlocks] Loop Iteration detected -> cyclic')
  } else if (context.eventType === 'conditional_branch') {
    console.log('[EventToBlocks] Conditional Branch detected -> conditional')
  } else {
    console.log('[EventToBlocks] Selective Route detected -> selective')
  }
}

function applyHitlWaitMeta(context: EventContext, state: MutableProcessState): void {
  if (!context.eventType || !HITL_WAIT_EVENTS.has(context.eventType)) return
  state.status = 'thinking'
  state.meta = {
    hitl: {
      nodeId: context.data?.node_id || context.data?.source_node_id,
      prompt: context.data?.prompt || context.data?.message,
      inputType: context.data?.input_type || context.data?.interrupt_type,
      choices: context.data?.choices,
      pendingOutput: context.data?.pending_output,
      timeoutSeconds: context.data?.timeout_seconds,
      continueNodeId: context.data?.continue_node_id,
      rejectNodeId: context.data?.reject_node_id,
      executionId: context.data?.execution_id,
    },
  }
}

function applyProcessorOutput(context: EventContext, state: MutableProcessState): void {
  const outputVal = context.data?.output
  const outputContent =
    typeof outputVal === 'string'
      ? outputVal
      : outputVal !== undefined && outputVal !== null
      ? JSON.stringify(outputVal, null, 2)
      : ''
  if (!outputContent) return

  state.status = 'processing'
  const contentBlock: ContentBlock = {
    type: 'content',
    content: outputContent,
    timestamp: new Date().toISOString(),
  }

  if (context.isParallelEvent && context.groupId && context.nodeId) {
    state.blocks = updateParallelSlot(
      state.blocks,
      context.groupId,
      context.nodeId,
      context.nodeName,
      contentBlock
    )
    return
  }

  const lastBlock = state.blocks[state.blocks.length - 1]
  if (lastBlock?.type !== 'content') {
    state.blocks.push(contentBlock)
    return
  }

  const before = (lastBlock as ContentBlock).content || ''
  if (isImageMarkdownContent(before)) {
    state.blocks.push(contentBlock)
    return
  }

  state.blocks = [
    ...state.blocks.slice(0, -1),
    { ...(lastBlock as ContentBlock), content: mergeStreamingText(before, outputContent) },
  ]
}

function applyNodeStatusUpdate(context: EventContext, state: MutableProcessState): void {
  if (!context.eventType || !NODE_STATUS_EVENTS.has(context.eventType)) return
  if (!context.isParallelEvent || !context.groupId || !context.nodeId) return

  state.meta = { groupId: context.groupId, nodeId: context.nodeId }
  const result = ensureParallelContainer(state.blocks, context.groupId)
  state.blocks = result.blocks
  const { slot: existingSlot, wasCreated } = ensureSlot(
    result.container,
    context.nodeId,
    context.nodeName
  )

  const mapped = mapParallelSlotStatus(context.data?.status)
  let newStatus: ParallelSlot['status'] = existingSlot.status
  if (mapped) {
    newStatus = mapped
  } else if (
    context.eventType === 'node_complete' ||
    context.eventType === 'processor_complete'
  ) {
    newStatus = 'completed'
  }

  if (newStatus === existingSlot.status && !wasCreated) return

  const updatedSlot: ParallelSlot = { ...existingSlot, status: newStatus }
  const updatedSlots = wasCreated
    ? [...result.container.slots, updatedSlot]
    : result.container.slots.map((s) => (s.nodeId === context.nodeId ? updatedSlot : s))
  const updatedContainer: ParallelContainerBlock = {
    ...result.container,
    slots: updatedSlots,
  }
  const newBlocks = [...state.blocks]
  newBlocks[result.index] = updatedContainer
  state.blocks = newBlocks
}

function mapParallelSlotStatus(status: string | undefined): ParallelSlot['status'] | null {
  if (!status) return null
  if (status === 'completed') return 'completed'
  if (status === 'failed' || status === 'error') return 'error'
  if (status === 'running' || status === 'awaiting') return 'running'
  return null
}
