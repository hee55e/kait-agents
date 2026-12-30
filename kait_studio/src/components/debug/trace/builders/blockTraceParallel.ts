import type { Block, TraceNode, TraceNodeChild } from '../model/types'
import { resolveBlockSequence, resolveBlockStep, resolveNodeLabel, toOptionalNumber } from './blockTraceCommon'
import type { BlockBuildState } from './blockTraceState'

interface ParallelSlotSummary {
  nodeId?: string
  title?: string
  status?: string
  blockCount: number
  blocks: Block[]
}

interface HandleParallelGroupStartArgs {
  state: BlockBuildState
  block: Block
  msgIdx: number
  blockIdx: number
}

interface HandleParallelContainerArgs {
  state: BlockBuildState
  block: Block
  msgIdx: number
  blockIdx: number
}

export function handleParallelGroupStart({
  state,
  block,
  msgIdx,
  blockIdx,
}: HandleParallelGroupStartArgs): void {
  const groupId = block.groupId as string | undefined
  if (!groupId) return

  state.nodes.push({
    id: `${msgIdx}-parallel-${blockIdx}`,
    name: buildParallelGroupName(block.expectedNodes),
    type: 'parallel',
    input: null,
    output: null,
    duration: 0,
    success: true,
    metadata: {
      timestamp: block.timestamp,
      groupId,
      expectedNodes: block.expectedNodes,
      sequence: resolveBlockSequence(block),
      step: resolveBlockStep(block),
    },
    children: [],
  })
  state.parallelGroupIndex.set(groupId, state.nodes.length - 1)
}

export function handleParallelContainer({
  state,
  block,
  msgIdx,
  blockIdx,
}: HandleParallelContainerArgs): void {
  const groupId = block.groupId as string | undefined
  if (!groupId) return

  const slots: ParallelSlotSummary[] = Array.isArray(block.slots)
    ? block.slots.map((slot) => ({
      nodeId: slot.nodeId,
      title: slot.title,
      status: slot.status,
      blockCount: Array.isArray(slot.blocks) ? slot.blocks.length : 0,
      blocks: normalizeSlotBlocks(slot.blocks),
    }))
    : []

  const slotSummaryRows = slots.map((slot) => ({
    nodeId: slot.nodeId,
    title: slot.title,
    status: slot.status,
    blockCount: slot.blockCount,
  }))
  const slotChildren: TraceNodeChild[] = slots.map((slot, slotIdx) => {
    const slotLabel = slot.title || slot.nodeId || `slot_${slotIdx + 1}`
    const slotStatus = slot.status || 'running'
    return {
      id: `${msgIdx}-parallel-slot-summary-${blockIdx}-${slotIdx}`,
      type: 'parallel_slot',
      content: `${slotLabel}: ${slotStatus} (${slot.blockCount} blocks)`,
    }
  })

  const summary = { expectedNodes: block.expectedNodes || [], slots: slotSummaryRows }
  const hasFailure = slots.some((slot) => slot.status === 'failed' || slot.status === 'error')
  const success = !hasFailure
  const existingIndex = state.parallelGroupIndex.get(groupId)

  if (existingIndex !== undefined) {
    const existing = state.nodes[existingIndex]
    state.nodes[existingIndex] = {
      ...existing,
      name: buildParallelGroupName(block.expectedNodes, slots),
      output: summary,
      success,
      metadata: {
        ...existing.metadata,
        timestamp: block.timestamp,
        expectedNodes: block.expectedNodes,
        sequence: resolveBlockSequence(block),
        step: resolveBlockStep(block),
      },
      children: slotChildren,
    }
    upsertParallelSlotNodes(state, groupId, slots, msgIdx, blockIdx, block.timestamp)
    return
  }

  state.nodes.push({
    id: `${msgIdx}-parallel-${blockIdx}`,
    name: buildParallelGroupName(block.expectedNodes, slots),
    type: 'parallel',
    input: null,
    output: summary,
    duration: 0,
    success,
    metadata: {
      timestamp: block.timestamp,
      groupId,
      expectedNodes: block.expectedNodes,
      sequence: resolveBlockSequence(block),
      step: resolveBlockStep(block),
    },
    children: slotChildren,
  })
  state.parallelGroupIndex.set(groupId, state.nodes.length - 1)
  upsertParallelSlotNodes(state, groupId, slots, msgIdx, blockIdx, block.timestamp)
}

function normalizeSlotBlocks(raw: unknown): Block[] {
  if (!Array.isArray(raw)) return []
  return raw.filter((item): item is Block => typeof item === 'object' && item !== null)
}

function upsertParallelSlotNodes(
  state: BlockBuildState,
  groupId: string,
  slots: ParallelSlotSummary[],
  msgIdx: number,
  blockIdx: number,
  timestamp?: string
): void {
  slots.forEach((slot, slotIdx) => {
    const nodeId =
      typeof slot.nodeId === 'string' && slot.nodeId.trim().length > 0
        ? slot.nodeId
        : `slot-${slotIdx + 1}`
    const slotKey = `${groupId}:${nodeId}`
    const processorStart = slot.blocks.find((slotBlock) => slotBlock.type === 'processor_start')
    const slotType = processorStart?.processorType || 'parallel_slot'
    const slotStatus = slot.status || 'running'
    const slotFailed = slotStatus === 'failed' || slotStatus === 'error'
    const slotChildren = buildParallelSlotChildren(slot.blocks, msgIdx, blockIdx, nodeId)
    const slotOutput = buildParallelSlotOutput(slot, slotStatus)
    const slotName = slot.title || processorStart?.processorName || resolveNodeLabel(state, nodeId)

    if (processorStart?.processorName) {
      state.nodeNameById.set(nodeId, processorStart.processorName)
    }

    const nextNode: TraceNode = {
      id: `${msgIdx}-parallel-slot-${sanitizeTraceId(groupId)}-${sanitizeTraceId(nodeId)}`,
      name: slotName,
      type: slotType,
      step: processorStart?.step,
      duration: processorStart?.executionTime || 0,
      tokens: processorStart?.tokens,
      success: !slotFailed,
      interrupted: slotStatus === 'interrupted',
      awaitingInput: processorStart?.awaitingInput,
      input: processorStart?.prompt || null,
      output: slotOutput,
      realNodeId: nodeId,
      model: processorStart?.model,
      metadata: {
        timestamp,
        nodeId,
        groupId,
        status: slotStatus,
        sequence: toOptionalNumber((processorStart as { sequence?: unknown } | undefined)?.sequence) ?? processorStart?.step,
        step: processorStart?.step,
      },
      children: slotChildren,
    }

    const existingIndex = state.parallelSlotIndex.get(slotKey)
    if (existingIndex !== undefined) {
      const existing = state.nodes[existingIndex]
      state.nodes[existingIndex] = {
        ...existing,
        ...nextNode,
        id: existing.id,
      }
      return
    }

    state.nodes.push(nextNode)
    state.parallelSlotIndex.set(slotKey, state.nodes.length - 1)
  })
}

function buildParallelSlotChildren(
  slotBlocks: Block[],
  msgIdx: number,
  blockIdx: number,
  nodeId: string
): TraceNodeChild[] {
  return slotBlocks
    .filter((slotBlock) => slotBlock.type !== 'processor_start')
    .map((slotBlock, slotBlockIdx) => ({
      id: `${msgIdx}-parallel-slot-child-${sanitizeTraceId(nodeId)}-${blockIdx}-${slotBlockIdx}`,
      type: slotBlock.type || 'event',
      content: mapParallelSlotBlockContent(slotBlock),
    }))
}

function buildParallelSlotOutput(slot: ParallelSlotSummary, status: string): unknown {
  const errorBlock = slot.blocks.find((slotBlock) => slotBlock.type === 'error')
  if (errorBlock) {
    return errorBlock.content || errorBlock.errorType || status
  }

  const contentOutput = slot.blocks
    .filter((slotBlock) => slotBlock.type === 'content')
    .map((slotBlock) => slotBlock.content || '')
    .join('')
  if (contentOutput) return contentOutput

  const toolResultBlock = [...slot.blocks].reverse().find(
    (slotBlock) =>
      (slotBlock.type === 'tool_call' || slotBlock.type === 'native_tool_call') &&
      slotBlock.result !== undefined
  )
  if (toolResultBlock) return toolResultBlock.result

  return {
    status,
    blockCount: slot.blockCount,
  }
}

function sanitizeTraceId(value: string): string {
  return value.replace(/[^a-zA-Z0-9_-]/g, '_')
}

function buildParallelGroupName(
  expectedNodes?: string[],
  slots?: ParallelSlotSummary[]
): string {
  const expectedCount = Array.isArray(expectedNodes) ? expectedNodes.length : 0
  const slotCount = Array.isArray(slots) ? slots.length : 0
  const branchCount = slotCount > 0 ? slotCount : expectedCount
  return branchCount > 0 ? `Parallel (${branchCount} branches)` : 'Parallel'
}

function mapParallelSlotBlockContent(block: Block): string {
  if (block.type === 'tool_call') {
    const args = block.arguments ? JSON.stringify(block.arguments, null, 2) : ''
    const result = block.result ? `\nResult: ${JSON.stringify(block.result, null, 2)}` : ''
    return `[${block.toolName}]\n${args}${result}`
  }
  if (block.type === 'native_tool_call') {
    return `[${block.provider}] ${block.toolName}\nData: ${JSON.stringify(block.data, null, 2)}`
  }
  if (block.type === 'thinking' || block.type === 'content') {
    return block.content || ''
  }
  if (block.type === 'error') {
    return block.content || block.errorType || 'Error'
  }
  return block.content || JSON.stringify(block, null, 2)
}
