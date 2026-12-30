import type { Block, ErrorInfo, Message, Trace, TraceNode, TraceNodeChild } from '../model/types'
import { isToolResultFailurePayload } from '../../../chat/utils/toolResultFailure'
import { isErrorTraceStatus, isInterruptedTraceStatus } from '../status'
import { resolveToolActionDescriptor } from '../toolAction'
import { resolveBlockSequence, resolveBlockStep } from './blockTraceCommon'
import { handleParallelContainer, handleParallelGroupStart } from './blockTraceParallel'
import { createInitialState, findPreviousUserInput, type BlockBuildState } from './blockTraceState'
import {
  createEdgeTraversalNode,
  createGraphNodeUpdateNode,
  createPerceptionNode,
  createUnknownNode,
  createVisualBlockNode,
} from './blockTraceGenericNodes'

interface BuildTraceFromBlocksArgs {
  message: Message
  messages: Message[]
  msgIdx: number
  traceNamespace: string
}

export function buildTraceFromBlocks({
  message,
  messages,
  msgIdx,
  traceNamespace,
}: BuildTraceFromBlocksArgs): Trace | null {
  const blocks = message.blocks
  if (!Array.isArray(blocks) || blocks.length === 0) return null

  const userInput = findPreviousUserInput(messages, msgIdx)
  const state = createInitialState(userInput)
  processBlocks(blocks, state, msgIdx)

  if (state.currentProcessor) {
    state.nodes.push(state.currentProcessor)
  }
  if (state.nodes.length === 0) return null

  const hasError = state.nodes.some((node) => !node.success)
  const totalDuration = state.nodes.reduce((sum, node) => sum + (node.duration || 0), 0)

  return {
    id: `${traceNamespace}:trace-${msgIdx}`,
    messageIdx: msgIdx,
    timestamp: message.timestamp || new Date().toISOString(),
    nodes: state.nodes,
    success: !hasError,
    totalDuration,
    isStreaming: message.isStreaming,
  }
}

function processBlocks(blocks: Block[], state: BlockBuildState, msgIdx: number): void {
  blocks.forEach((block, blockIdx) => {
    switch (block.type) {
      case 'processor_start':
        handleProcessorStartBlock(state, block, msgIdx)
        return
      case 'thinking':
        handleThinkingBlock(state, block, msgIdx, blockIdx)
        return
      case 'tool_call':
        upsertToolCallNode(state, block, msgIdx, blockIdx)
        return
      case 'native_tool_call':
        state.nodes.push(createNativeToolCallNode(block, msgIdx, blockIdx))
        return
      case 'visual_block':
        state.nodes.push(createVisualBlockNode(block, msgIdx, blockIdx))
        return
      case 'perception_log':
        state.nodes.push(createPerceptionNode(block, msgIdx, blockIdx))
        return
      case 'graph_edge_traversal':
        state.nodes.push(createEdgeTraversalNode(state, block, msgIdx, blockIdx))
        return
      case 'graph_node_update':
        state.nodes.push(createGraphNodeUpdateNode(state, block, msgIdx, blockIdx))
        return
      case 'parallel_group_start':
        handleParallelGroupStart({ state, block, msgIdx, blockIdx })
        return
      case 'parallel_container':
        handleParallelContainer({ state, block, msgIdx, blockIdx })
        return
      case 'content':
        handleContentBlock(state, block, msgIdx, blockIdx)
        return
      case 'error':
        handleErrorBlock(state, block, msgIdx, blockIdx)
        return
      default:
        state.nodes.push(createUnknownNode(block, msgIdx, blockIdx))
    }
  })
}

function handleProcessorStartBlock(
  state: BlockBuildState,
  block: Block,
  msgIdx: number
): void {
  if (state.currentProcessor) {
    state.nodes.push(state.currentProcessor)
    if (state.currentProcessor.output) {
      state.lastOutput = state.currentProcessor.output
    }
  }

  const nodeId = state.nodeIdx
  state.nodeIdx += 1
  state.currentProcessor = {
    id: `${msgIdx}-proc-${nodeId}`,
    name: block.processorName || `Processor ${state.nodeIdx}`,
    type: block.processorType || 'llm',
    step: block.step,
    duration: block.executionTime || 0,
    tokens: block.tokens,
    success: block.completed !== false && !block.interrupted,
    interrupted: block.interrupted,
    awaitingInput: block.awaitingInput,
    input: state.lastOutput,
    output: null,
    realNodeId: block.nodeId,
    model: block.model,
    metadata: {
      timestamp: block.timestamp,
      nodeId: block.nodeId,
      groupId: block.groupId,
      model: block.model,
      sequence: resolveBlockSequence(block),
      step: resolveBlockStep(block),
      ...(block.prompt && { prompt: block.prompt }),
      ...(block.input_type && { input_type: block.input_type }),
      ...(block.choices && { choices: block.choices }),
    },
    children: [],
  }

  if (block.nodeId && block.processorName) {
    state.nodeNameById.set(block.nodeId, block.processorName)
  }
}

function handleThinkingBlock(
  state: BlockBuildState,
  block: Block,
  msgIdx: number,
  blockIdx: number
): void {
  const content = block.content || ''
  const thinkingNode: TraceNodeChild = {
    id: `${msgIdx}-think-${blockIdx}`,
    type: 'thinking',
    content,
  }
  if (state.currentProcessor) {
    state.currentProcessor.children.push(thinkingNode)
    return
  }

  upsertStandaloneThinkingNode(state, thinkingNode, block, msgIdx, blockIdx)
}

function upsertStandaloneThinkingNode(
  state: BlockBuildState,
  thinkingNode: TraceNodeChild,
  block: Block,
  msgIdx: number,
  blockIdx: number
): void {
  const incomingContent = thinkingNode.content || ''
  const node: TraceNode = {
    ...thinkingNode,
    name: 'Thinking',
    duration: 0,
    success: true,
    metadata: {
      timestamp: block.timestamp,
      sequence: resolveBlockSequence(block),
      step: resolveBlockStep(block),
    },
    input: null,
    output: incomingContent,
    children: incomingContent ? [thinkingNode] : [],
  } as TraceNode
  state.nodes.push(node)
}


function upsertToolCallNode(state: BlockBuildState, block: Block, msgIdx: number, blockIdx: number): void {
  const node = createToolCallNode(block, msgIdx, blockIdx)
  const callId = typeof node.callId === 'string' && node.callId.trim() ? node.callId.trim() : ''
  const pendingSkeleton = node.metadata?.pendingSkeleton === true
  const skeletonKey = pendingSkeleton ? resolvePendingToolSkeletonKey(node) : ''

  if (callId) {
    const existingIndex = state.toolCallIndexByCallId.get(callId)
    if (existingIndex !== undefined) {
      const existing = state.nodes[existingIndex]
      if (existing && existing.type === 'tool') {
        state.nodes[existingIndex] = mergeToolCallNode(existing, node)
        return
      }
    }
  }

  if (pendingSkeleton && skeletonKey) {
    const existingSkeletonIndex = state.pendingToolSkeletonIndexByKey.get(skeletonKey)
    if (existingSkeletonIndex !== undefined) {
      const existing = state.nodes[existingSkeletonIndex]
      if (existing && existing.type === 'tool' && existing.metadata?.pendingSkeleton === true) {
        const merged = mergeToolCallNode(existing, node)
        state.nodes[existingSkeletonIndex] = {
          ...merged,
          metadata: {
            ...merged.metadata,
            collapsedPendingSkeletonCount: Number(existing.metadata?.collapsedPendingSkeletonCount ?? 1) + 1,
          },
        }
        if (callId) state.toolCallIndexByCallId.set(callId, existingSkeletonIndex)
        return
      }
    }
  }

  const nextIndex = state.nodes.length
  state.nodes.push(node)
  if (callId) state.toolCallIndexByCallId.set(callId, nextIndex)
  if (pendingSkeleton && skeletonKey) state.pendingToolSkeletonIndexByKey.set(skeletonKey, nextIndex)
}

function resolvePendingToolSkeletonKey(node: TraceNode): string {
  const toolName = typeof node.name === 'string' && node.name.trim() ? node.name.trim() : 'Unknown Tool'
  const step = typeof node.step === 'number' && Number.isFinite(node.step) ? String(node.step) : ''
  return [toolName, step].filter(Boolean).join('::')
}

function mergeToolCallNode(previous: TraceNode, next: TraceNode): TraceNode {
  const nextChildTypes = new Set(next.children.map((child) => child.type))
  const previousChildren = previous.children.filter((child) => !nextChildTypes.has(child.type))
  const hasInput = Boolean(previous.metadata?.hasInput) || Boolean(next.metadata?.hasInput)
  const hasResult = Boolean(previous.metadata?.hasResult) || Boolean(next.metadata?.hasResult)
  return {
    ...previous,
    ...next,
    input: next.input ?? previous.input,
    output: next.output ?? previous.output,
    error: next.error ?? previous.error,
    success: previous.success && next.success,
    interrupted: previous.interrupted || next.interrupted,
    outputType: next.outputType ?? previous.outputType,
    savedImages: next.savedImages ?? previous.savedImages,
    savedVideos: next.savedVideos ?? previous.savedVideos,
    metadata: {
      ...previous.metadata,
      ...next.metadata,
      hasInput,
      hasResult,
      pendingSkeleton: !(hasInput || hasResult),
      toolCallUpdateCount: Number(previous.metadata?.toolCallUpdateCount ?? 1) + 1,
      collapsedPendingSkeletonCount: previous.metadata?.collapsedPendingSkeletonCount,
    },
    children: [...previousChildren, ...next.children],
  }
}

function resolveToolCallInput(block: Block): Record<string, unknown> | undefined {
  if (isRecord(block.arguments)) return block.arguments
  const rawInput = block.input
  return isRecord(rawInput) ? rawInput : undefined
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function createToolCallNode(block: Block, msgIdx: number, blockIdx: number): TraceNode {
  const inputPayload = resolveToolCallInput(block)
  const error = typeof block.error === 'string' && block.error.trim()
    ? { message: block.error }
    : undefined
  const hasError = isErrorTraceStatus(block.status) || Boolean(block.error) || isToolResultFailurePayload(block.result)
  const toolAction = resolveToolActionDescriptor(inputPayload)
  return {
    id: `${msgIdx}-tool-${blockIdx}`,
    name: block.toolName || 'Unknown Tool',
    type: 'tool',
    step: resolveBlockStep(block),
    input: inputPayload,
    output: block.result,
    error,
    callId: block.callId,
    duration: 0,
    success: !hasError,
    interrupted: isInterruptedTraceStatus(block.status),
    outputType: block.outputType,
    savedImages: block.savedImages,
    savedVideos: block.savedVideos,
    metadata: {
      timestamp: block.timestamp,
      sequence: resolveBlockSequence(block),
      step: resolveBlockStep(block),
      status: block.status,
      callId: block.callId,
      hasInput: inputPayload !== undefined,
      hasResult: block.result !== undefined,
      pendingSkeleton: !hasError && inputPayload === undefined && block.result === undefined,
      ...(toolAction
        ? {
          toolAction: toolAction.action,
          toolActionLabel: toolAction.label,
          toolActionSource: toolAction.source,
        }
        : {}),
    },
    children: [
      ...(inputPayload
        ? [{ id: `${msgIdx}-tool-args-${blockIdx}`, type: 'input', content: `Args: ${JSON.stringify(inputPayload, null, 2)}` }]
        : []),
      ...(block.result
        ? [{ id: `${msgIdx}-tool-res-${blockIdx}`, type: 'output', content: `Result: ${JSON.stringify(block.result, null, 2)}` }]
        : []),
    ],
  }
}

function createNativeToolCallNode(block: Block, msgIdx: number, blockIdx: number): TraceNode {
  const hasError = isErrorTraceStatus(block.status) || Boolean(block.error) || isToolResultFailurePayload(block.result)
  const toolAction = resolveToolActionDescriptor(block.data)
  return {
    id: `${msgIdx}-native-${blockIdx}`,
    name: block.toolName || 'Native Tool',
    type: 'native_tool',
    step: resolveBlockStep(block),
    provider: block.provider,
    input: block.data,
    output: block.result,
    callId: block.callId,
    duration: 0,
    success: !hasError,
    interrupted: isInterruptedTraceStatus(block.status),
    statusMessage: block.statusMessage,
    metadata: {
      timestamp: block.timestamp,
      sequence: resolveBlockSequence(block),
      step: resolveBlockStep(block),
      status: block.status,
      ...(toolAction
        ? {
          toolAction: toolAction.action,
          toolActionLabel: toolAction.label,
          toolActionSource: toolAction.source,
        }
        : {}),
    },
    children: [
      ...(block.data
        ? [{ id: `${msgIdx}-native-data-${blockIdx}`, type: 'input', content: `Data: ${JSON.stringify(block.data, null, 2)}` }]
        : []),
      ...(block.result
        ? [{ id: `${msgIdx}-native-res-${blockIdx}`, type: 'output', content: `Result: ${JSON.stringify(block.result, null, 2)}` }]
        : []),
    ],
  }
}

function handleContentBlock(
  state: BlockBuildState,
  block: Block,
  msgIdx: number,
  blockIdx: number
): void {
  if (state.currentProcessor) {
    state.currentProcessor.output = `${(state.currentProcessor.output as string) || ''}${block.content || ''}`
    return
  }
  if (state.nodes.length === 0 || state.nodes[state.nodes.length - 1].type !== 'llm_output') {
    state.nodes.push({
      id: `${msgIdx}-content-${blockIdx}`,
      name: 'LLM Response',
      type: 'llm_output',
      input: state.lastOutput,
      output: block.content || '',
      duration: 0,
      success: true,
      metadata: {
        timestamp: block.timestamp,
        sequence: resolveBlockSequence(block),
        step: resolveBlockStep(block),
      },
      children: [],
    })
    return
  }
  state.nodes[state.nodes.length - 1].output = `${state.nodes[state.nodes.length - 1].output as string}${block.content || ''}`
}

function handleErrorBlock(
  state: BlockBuildState,
  block: Block,
  msgIdx: number,
  blockIdx: number
): void {
  const errorInfo: ErrorInfo = {
    message: block.content,
    errorType: block.errorType,
    traceback: block.traceback,
    nodeId: block.nodeId,
  }

  if (state.currentProcessor) {
    state.currentProcessor.success = false
    state.currentProcessor.error = errorInfo
    return
  }

  state.nodes.push({
    id: `${msgIdx}-error-${blockIdx}`,
    name: block.errorType || 'Error',
    type: 'error',
    input: null,
    output: null,
    duration: 0,
    success: false,
    error: errorInfo,
    metadata: {
      timestamp: block.timestamp,
      sequence: resolveBlockSequence(block),
      step: resolveBlockStep(block),
    },
    children: [],
  })
}

