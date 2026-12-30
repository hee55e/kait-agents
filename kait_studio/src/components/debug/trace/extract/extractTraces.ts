import { buildTraceFromBlocks, buildTraceFromPipeline } from '../builders'
import type { Message, Trace, TraceNode, ViewMode } from '../model/types'

export function extractTraces(
  messages: Message[],
  viewMode: ViewMode = 'graph',
  traceNamespace = 'default',
  previousTraces: readonly Trace[] = []
): Trace[] {
  const traces: Trace[] = []

  messages.forEach((message, msgIdx) => {
    if (message.role !== 'assistant') return

    const trace = extractTraceFromMessage({
      message,
      messages,
      msgIdx,
      viewMode,
      traceNamespace,
    })
    if (trace) {
      traces.push(trace)
    }
  })

  return previousTraces.length > 0
    ? reuseStableTraceReferences(traces, previousTraces)
    : traces
}

export function reuseStableTraceReferences(
  nextTraces: Trace[],
  previousTraces: readonly Trace[]
): Trace[] {
  if (nextTraces.length === 0 || previousTraces.length === 0) return nextTraces

  const previousTraceById = new Map(previousTraces.map((trace) => [trace.id, trace]))

  const reconciledTraces = nextTraces.map((nextTrace) => {
    const previousTrace = previousTraceById.get(nextTrace.id)
    if (!previousTrace) return nextTrace

    const reconciledNodes = reconcileTraceNodes(nextTrace, previousTrace)
    const canReuseTrace =
      reconciledNodes === previousTrace.nodes &&
      areTraceShellsEquivalent(previousTrace, nextTrace)
    if (canReuseTrace) return previousTrace

    return reconciledNodes === nextTrace.nodes ? nextTrace : { ...nextTrace, nodes: reconciledNodes }
  })

  const canReuseTraceArray =
    previousTraces.length === reconciledTraces.length &&
    reconciledTraces.every((trace, index) => trace === previousTraces[index])
  return canReuseTraceArray ? previousTraces as Trace[] : reconciledTraces
}

function reconcileTraceNodes(nextTrace: Trace, previousTrace: Trace): Trace['nodes'] {
  if (nextTrace.nodes.length === 0 || previousTrace.nodes.length === 0) return nextTrace.nodes

  let didReuseNode = false
  let didChangeNode = previousTrace.nodes.length !== nextTrace.nodes.length
  const previousNodeById = new Map(previousTrace.nodes.map((node) => [node.id, node]))

  const reconciledNodes = nextTrace.nodes.map((nextNode, nodeIndex) => {
    const previousNode = previousNodeById.get(nextNode.id)
    if (previousNode) {
      const reconciledNode = reconcileTraceNode(nextNode, previousNode)
      if (reconciledNode === previousNode) {
        didReuseNode = true
        didChangeNode = didChangeNode || previousNode !== previousTrace.nodes[nodeIndex]
        return previousNode
      }
      if (reconciledNode !== nextNode) {
        didReuseNode = true
      }
      didChangeNode = true
      return reconciledNode
    }
    didChangeNode = true
    return nextNode
  })

  if (!didChangeNode && didReuseNode) return previousTrace.nodes

  return didReuseNode || didChangeNode ? reconciledNodes : nextTrace.nodes
}

function reconcileTraceNode(nextNode: TraceNode, previousNode: TraceNode): TraceNode {
  const reconciledChildren = reconcileTraceNodeChildren(nextNode.children, previousNode.children)
  const reconciledMetadata = reconcileTraceValue(nextNode.metadata, previousNode.metadata)
  const reconciledInput = reconcileTraceValue(nextNode.input, previousNode.input)
  const reconciledOutput = reconcileTraceValue(nextNode.output, previousNode.output)
  const reconciledCognitiveState = reconcileTraceValue(nextNode.cognitiveState, previousNode.cognitiveState)
  const reconciledError = reconcileTraceValue(nextNode.error, previousNode.error)
  const reconciledSavedImages = reconcileTraceValue(nextNode.savedImages, previousNode.savedImages)
  const reconciledSavedVideos = reconcileTraceValue(nextNode.savedVideos, previousNode.savedVideos)
  const reconciledSavedAudios = reconcileTraceValue(nextNode.savedAudios, previousNode.savedAudios)

  const candidate =
    reconciledChildren === nextNode.children &&
    reconciledMetadata === nextNode.metadata &&
    reconciledInput === nextNode.input &&
    reconciledOutput === nextNode.output &&
    reconciledCognitiveState === nextNode.cognitiveState &&
    reconciledError === nextNode.error &&
    reconciledSavedImages === nextNode.savedImages &&
    reconciledSavedVideos === nextNode.savedVideos &&
    reconciledSavedAudios === nextNode.savedAudios
      ? nextNode
      : {
        ...nextNode,
        children: reconciledChildren,
        metadata: reconciledMetadata,
        input: reconciledInput,
        output: reconciledOutput,
        cognitiveState: reconciledCognitiveState,
        error: reconciledError,
        savedImages: reconciledSavedImages,
        savedVideos: reconciledSavedVideos,
        savedAudios: reconciledSavedAudios,
      }

  return areTraceNodesEquivalent(previousNode, candidate) ? previousNode : candidate
}

function reconcileTraceNodeChildren(
  nextChildren: TraceNode['children'],
  previousChildren: TraceNode['children']
): TraceNode['children'] {
  return reconcileTraceValue(nextChildren, previousChildren) as TraceNode['children']
}

function reconcileTraceValue<T>(nextValue: T, previousValue: T): T {
  return areTraceValuesEquivalent(previousValue, nextValue) ? previousValue : nextValue
}

function areTraceShellsEquivalent(left: Trace, right: Trace): boolean {
  return left.id === right.id &&
    left.messageIdx === right.messageIdx &&
    left.timestamp === right.timestamp &&
    left.success === right.success &&
    left.totalDuration === right.totalDuration &&
    left.isStreaming === right.isStreaming
}

function areTraceNodesEquivalent(left: TraceNodeLike, right: TraceNodeLike): boolean {
  return left.id === right.id &&
    left.name === right.name &&
    left.type === right.type &&
    left.step === right.step &&
    left.duration === right.duration &&
    left.tokens === right.tokens &&
    left.success === right.success &&
    left.interrupted === right.interrupted &&
    left.awaitingInput === right.awaitingInput &&
    left.callId === right.callId &&
    left.outputType === right.outputType &&
    left.provider === right.provider &&
    left.statusMessage === right.statusMessage &&
    left.component === right.component &&
    left.realNodeId === right.realNodeId &&
    left.model === right.model &&
    areTraceValuesEquivalent(left.input, right.input) &&
    areTraceValuesEquivalent(left.output, right.output) &&
    areTraceValuesEquivalent(left.metadata, right.metadata) &&
    areTraceValuesEquivalent(left.children, right.children) &&
    areTraceValuesEquivalent(left.cognitiveState, right.cognitiveState) &&
    areTraceValuesEquivalent(left.error, right.error) &&
    areTraceValuesEquivalent(left.savedImages, right.savedImages) &&
    areTraceValuesEquivalent(left.savedVideos, right.savedVideos) &&
    areTraceValuesEquivalent(left.savedAudios, right.savedAudios)
}

type TraceNodeLike = TraceNode

function areTraceValuesEquivalent(left: unknown, right: unknown, depth = 0): boolean {
  if (Object.is(left, right)) return true
  if (depth > 4) return false
  if (typeof left !== 'object' || left === null || typeof right !== 'object' || right === null) {
    return false
  }

  if (Array.isArray(left) || Array.isArray(right)) {
    if (!Array.isArray(left) || !Array.isArray(right)) return false
    if (left.length !== right.length) return false
    return left.every((item, index) => areTraceValuesEquivalent(item, right[index], depth + 1))
  }

  const leftRecord = left as Record<string, unknown>
  const rightRecord = right as Record<string, unknown>
  const leftKeys = Object.keys(leftRecord)
  const rightKeys = Object.keys(rightRecord)
  if (leftKeys.length !== rightKeys.length) return false

  return leftKeys.every((key) => (
    Object.prototype.hasOwnProperty.call(rightRecord, key) &&
    areTraceValuesEquivalent(leftRecord[key], rightRecord[key], depth + 1)
  ))
}

interface ExtractTraceFromMessageArgs {
  message: Message
  messages: Message[]
  msgIdx: number
  viewMode: ViewMode
  traceNamespace: string
}

function extractTraceFromMessage({
  message,
  messages,
  msgIdx,
  viewMode,
  traceNamespace,
}: ExtractTraceFromMessageArgs): Trace | null {
  const hasPipeline = hasPipelineData(message)
  const hasBlocks = Array.isArray(message.blocks) && message.blocks.length > 0

  if (viewMode === 'graph' && hasPipeline) {
    const pipelineTrace = buildTraceFromPipeline({ message, msgIdx, traceNamespace })
    if (pipelineTrace) {
      const blockTrace = hasBlocks
        ? buildTraceFromBlocks({ message, messages, msgIdx, traceNamespace })
        : null
      return mergePipelineTraceWithParallelNodes(pipelineTrace, blockTrace)
    }
  }

  if (!hasBlocks) {
    if (!hasPipeline) return null
    return buildTraceFromPipeline({ message, msgIdx, traceNamespace })
  }

  return buildTraceFromBlocks({ message, messages, msgIdx, traceNamespace })
}

function mergePipelineTraceWithParallelNodes(
  pipelineTrace: Trace,
  blockTrace: Trace | null
): Trace {
  if (!blockTrace?.nodes?.length) return pipelineTrace

  const existingParallelGroupIds = new Set<string>()
  const existingPipelineNodeIds = new Set<string>()
  pipelineTrace.nodes.forEach((node) => {
    if (typeof node.realNodeId === 'string' && node.realNodeId.trim()) {
      existingPipelineNodeIds.add(node.realNodeId)
    }
    if (node.type !== 'parallel') return
    const groupId = (node.metadata as { groupId?: unknown } | undefined)?.groupId
    if (typeof groupId === 'string' && groupId.trim()) {
      existingParallelGroupIds.add(groupId)
    }
  })

  const supplementalParallelNodes = blockTrace.nodes.filter((node) => {
    const groupId = (node.metadata as { groupId?: unknown } | undefined)?.groupId as string | undefined
    const hasGroup = typeof groupId === 'string' && groupId.trim().length > 0

    if (node.type === 'parallel') {
      if (!hasGroup) return true
      return !existingParallelGroupIds.has(groupId)
    }

    if (!hasGroup) return false
    if (typeof node.realNodeId === 'string' && existingPipelineNodeIds.has(node.realNodeId)) {
      return false
    }
    return true
  })

  if (!supplementalParallelNodes.length) return pipelineTrace

  const mergedNodes = [...pipelineTrace.nodes, ...supplementalParallelNodes]
  return {
    ...pipelineTrace,
    nodes: mergedNodes,
    success: pipelineTrace.success && supplementalParallelNodes.every((node) => node.success),
    totalDuration: mergedNodes.reduce((sum, node) => sum + (node.duration || 0), 0),
  }
}

function hasPipelineData(message: Message): boolean {
  const meta = message.metadata as Record<string, unknown> | undefined
  const pipeline =
    (message.processor_pipeline as Array<Record<string, unknown>> | undefined) ??
    (meta?.processor_pipeline as Array<Record<string, unknown>> | undefined)
  return Array.isArray(pipeline) && pipeline.length > 0
}

export function formatTime(timestamp: string | undefined): string {
  if (!timestamp) return 'Unknown'
  return new Date(timestamp).toLocaleTimeString()
}
