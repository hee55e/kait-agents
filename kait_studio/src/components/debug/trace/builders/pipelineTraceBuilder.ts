import type { Block, Message, Trace, TraceNode, TraceNodeChild } from '../model/types'

interface BuildTraceFromPipelineArgs {
  message: Message
  msgIdx: number
  traceNamespace: string
}

interface PipelineNodeBuildArgs {
  proc: Record<string, unknown>
  idx: number
  msgIdx: number
  message: Message
  startBlockIndices: number[]
  lastOutput: unknown
  executionLogs: Array<Record<string, unknown>>
}

export function buildTraceFromPipeline({
  message,
  msgIdx,
  traceNamespace,
}: BuildTraceFromPipelineArgs): Trace | null {
  const meta = message.metadata as Record<string, unknown> | undefined
  const pipeline = resolvePipeline(message, meta)
  if (!pipeline) return null

  const executionLogs = resolveExecutionLogs(meta)
  const startBlockIndices = collectProcessorStartIndices(message.blocks)

  let lastOutput: unknown = null
  const nodes = pipeline.map((proc, idx) => {
    const node = buildPipelineNode({
      proc,
      idx,
      msgIdx,
      message,
      startBlockIndices,
      lastOutput,
      executionLogs,
    })
    if (node.output !== null && node.output !== undefined) {
      lastOutput = node.output
    }
    return node
  })

  const hasError = nodes.some((node) => !node.success)
  const totalDuration = nodes.reduce((sum, node) => sum + (node.duration || 0), 0)

  return {
    id: `${traceNamespace}:trace-${msgIdx}`,
    messageIdx: msgIdx,
    timestamp: message.timestamp || new Date().toISOString(),
    nodes,
    success: !hasError,
    totalDuration,
    isStreaming: message.isStreaming,
  }
}

function resolvePipeline(
  message: Message,
  meta: Record<string, unknown> | undefined
): Array<Record<string, unknown>> | null {
  const pipeline =
    (message.processor_pipeline as Array<Record<string, unknown>> | undefined) ??
    (meta?.processor_pipeline as Array<Record<string, unknown>> | undefined)
  if (!Array.isArray(pipeline) || pipeline.length === 0) {
    return null
  }
  return pipeline
}

function resolveExecutionLogs(meta: Record<string, unknown> | undefined): Array<Record<string, unknown>> {
  const pipelineState = (meta?.pipeline_state as Record<string, unknown> | undefined) || {}
  const executionLogs = (pipelineState.execution_logs as Array<Record<string, unknown>> | undefined) || []
  return Array.isArray(executionLogs) ? executionLogs : []
}

function collectProcessorStartIndices(blocks: Block[] | undefined): number[] {
  if (!Array.isArray(blocks)) return []

  const startBlockIndices: number[] = []
  blocks.forEach((block, index) => {
    if (block.type === 'processor_start') {
      startBlockIndices.push(index)
    }
  })
  return startBlockIndices
}

function buildPipelineNode({
  proc,
  idx,
  msgIdx,
  message,
  startBlockIndices,
  lastOutput,
  executionLogs,
}: PipelineNodeBuildArgs): TraceNode {
  const procMeta = (proc.metadata as Record<string, unknown> | undefined) || {}
  const procConfig = (proc.config as Record<string, unknown> | undefined) || {}
  const step = (proc.step as number | undefined) ?? idx + 1
  const sequence =
    (procMeta.sequence as number | undefined) ??
    (proc.sequence as number | undefined) ??
    step

  const inputCandidate = resolveInputCandidate(proc, procMeta, step, executionLogs)
  const outputCandidate = resolveOutputCandidate(proc, step, executionLogs)
  const children = resolveNodeChildren(message, procMeta, idx, msgIdx, startBlockIndices)
  const errorInfo = resolveErrorInfo(procMeta)

  return {
    id: `${msgIdx}-pipeline-${idx}`,
    name: (proc.processor_name as string) || (proc.processor_id as string) || `Processor ${idx + 1}`,
    type:
      (procMeta.node_type as string) ||
      (procMeta.processor_type as string) ||
      (proc.type as string) ||
      'processor',
    step,
    duration: resolveExecutionDuration(procMeta),
    tokens: (procMeta.total_tokens as number | undefined) || (procMeta.tokens as number | undefined),
    success: !errorInfo,
    input: inputCandidate ?? lastOutput,
    output: outputCandidate ?? null,
    metadata: {
      timestamp: message.timestamp,
      sequence,
      step,
      ...procMeta,
      ...(Object.keys(procConfig).length > 0 ? { config: procConfig } : {}),
    },
    children,
    error: errorInfo ? toErrorPayload(errorInfo, procMeta, proc) : undefined,
    provider: (procMeta.provider as string) || (procConfig.provider as string),
    model: (procMeta.model as string) || (procConfig.model as string),
    realNodeId: (procMeta.node_id as string) || (proc.node_id as string) || (proc.processor_id as string),
  }
}

function resolveInputCandidate(
  proc: Record<string, unknown>,
  procMeta: Record<string, unknown>,
  step: number,
  executionLogs: Array<Record<string, unknown>>
): unknown {
  return (
    proc.input ??
    procMeta.input ??
    procMeta.raw_input ??
    resolveFromLogs(step, 'input', executionLogs) ??
    resolveFromLogs(step, 'raw_input', executionLogs)
  )
}

function resolveOutputCandidate(
  proc: Record<string, unknown>,
  step: number,
  executionLogs: Array<Record<string, unknown>>
): unknown {
  return proc.output ?? resolveFromLogs(step, 'output', executionLogs)
}

function resolveFromLogs(
  step: number | undefined,
  field: 'input' | 'raw_input' | 'output',
  executionLogs: Array<Record<string, unknown>>
): unknown {
  if (!step) return null

  const match = executionLogs.find(
    (log) =>
      log?.step === step &&
      (log.type === 'llm_output' || log.type === 'tool_output' || log.type === 'processor_output')
  )
  if (!match) return null

  return match[field] ?? null
}

function resolveNodeChildren(
  message: Message,
  procMeta: Record<string, unknown>,
  idx: number,
  msgIdx: number,
  startBlockIndices: number[]
): TraceNodeChild[] {
  const childrenFromBlocks = collectChildrenFromBlocks(message.blocks, idx, msgIdx, startBlockIndices)
  if (childrenFromBlocks.length > 0) return childrenFromBlocks

  const cognitiveSegments =
    (procMeta.cognitiveSegments as Array<Record<string, unknown>> | undefined) ||
    ((procMeta.response_metadata as Record<string, unknown> | undefined)?.cognitiveSegments as
      | Array<Record<string, unknown>>
      | undefined) ||
    []

  return collectChildrenFromCognitiveSegments(cognitiveSegments, msgIdx, idx)
}

function collectChildrenFromBlocks(
  blocks: Block[] | undefined,
  idx: number,
  msgIdx: number,
  startBlockIndices: number[]
): TraceNodeChild[] {
  if (!Array.isArray(blocks) || blocks.length === 0) return []

  const myStartIdx = startBlockIndices[idx]
  const nextStartIdx = startBlockIndices[idx + 1]
  if (myStartIdx === undefined) return []

  return blocks
    .slice(myStartIdx + 1, nextStartIdx !== undefined ? nextStartIdx : undefined)
    .filter((block) => block.type !== 'graph_node_update' && block.type !== 'content')
    .map((block, blockIdx) => ({
      id: `${msgIdx}-block-${idx}-${blockIdx}`,
      type: block.type,
      content: mapBlockContent(block),
    }))
}

function mapBlockContent(block: Block): string {
  if (block.type === 'tool_call') {
    const args = block.arguments ? JSON.stringify(block.arguments, null, 2) : ''
    const result = block.result ? `\nResult: ${JSON.stringify(block.result, null, 2)}` : ''
    return `[${block.toolName}]\n${args}${result}`
  }
  if (block.type === 'native_tool_call') {
    return `[${block.provider}] ${block.toolName}\nData: ${JSON.stringify(block.data, null, 2)}`
  }
  if (block.type === 'thinking') {
    return block.content || ''
  }
  if (block.type === 'visual_block') {
    return `Visual: ${block.title || block.component}`
  }
  if (block.type === 'error') {
    return block.content || block.errorType || 'Error'
  }
  return block.content || JSON.stringify(block, null, 2)
}

function collectChildrenFromCognitiveSegments(
  cognitiveSegments: Array<Record<string, unknown>>,
  msgIdx: number,
  idx: number
): TraceNodeChild[] {
  if (!Array.isArray(cognitiveSegments)) return []

  return cognitiveSegments
    .filter((segment) => segment?.type === 'thinking' || segment?.type === 'reasoning')
    .map((segment, segmentIdx) => {
      const rawSegmentId = typeof segment.id === 'string' && segment.id.trim().length > 0
        ? segment.id.trim()
        : 'segment'
      return {
        id: `${msgIdx}-seg-${idx}-${segmentIdx}-${rawSegmentId}`,
        type: (segment.type as string) || 'thinking',
        content: (segment.text as string) || (segment.content as string) || '',
      }
    })
}

function resolveErrorInfo(
  procMeta: Record<string, unknown>
): Record<string, unknown> | null {
  return (
    (procMeta.error as Record<string, unknown> | undefined) ||
    (procMeta.error_info as Record<string, unknown> | undefined) ||
    null
  )
}

function toErrorPayload(
  errorInfo: Record<string, unknown>,
  procMeta: Record<string, unknown>,
  proc: Record<string, unknown>
) {
  return {
    message: (errorInfo.message as string) || (errorInfo.error as string) || 'Error',
    errorType: (errorInfo.errorType as string) || (errorInfo.error_type as string),
    traceback: (errorInfo.traceback as string) || (errorInfo.stack as string),
    nodeId: (procMeta.node_id as string) || (proc.node_id as string),
  }
}

function resolveExecutionDuration(procMeta: Record<string, unknown>): number {
  const executionTimeMs = Number(procMeta.execution_time_ms || 0)
  if (executionTimeMs > 0) return executionTimeMs
  const executionTimeSec = Number(procMeta.execution_time_s || 0)
  return executionTimeSec > 0 ? executionTimeSec * 1000 : 0
}
