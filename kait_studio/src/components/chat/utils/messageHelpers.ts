import { parseBrowserAuthPrompt, type BrowserAuthPrompt } from '../contracts/browserAuth'
/**
 * Message helper functions for chat interface
 */

import type {
  ContextTokenTracePayload,
  TokenBillingPayload,
  TokenUsagePayload,
  TokenUsageTotals,
  ToolContextTracePayload,
} from '../contracts/sse'
import { collapseCommandRunnerBlocks } from './commandRunnerBlockDedupe'
import { resolveToolAppTemplateOverride } from './mcpApp'
import {
  finalizeTerminalBlocks,
  getCommandRunnerRuntime,
} from './toolRuntime'
import { resolveMediaUrlForRender } from '../../../utils/mediaUrl'
import { buildImageMarkdown } from './imageMarkdown'
import { isSessionCompactionSummarySegment } from './sessionCompaction'
import { mergeThinkingText, normalizeThinkingText } from './thinkingMerger'
import type { CanonicalFileDiff } from '../../../utils/diff/canonicalFileDiff'

// ============================================================================
// Block Types (camelCase for internal/React state)
// ============================================================================

export interface ThinkingBlock {
  type: 'thinking'
  content: string
  timestamp: string
  /** Preserves a provider-authored reasoning item/card boundary. */
  newThinkingItem?: boolean
  step?: number
  processorName?: string
  provider?: string
}

export interface ToolCallBlock {
  type: 'tool_call'
  toolName: string
  arguments?: Record<string, unknown>
  commandId?: string
  nodeId?: string
  processorName?: string
  processorId?: string
  result?: unknown
  resultProjection?: Record<string, unknown>
  completed: boolean
  error?: string
  callId?: string
  status?: 'generating' | 'running' | 'completed' | 'error' | 'cancelled' | 'interrupted'
  startTime?: number
  isStreaming?: boolean
  partialArguments?: string
  // UTCP metadata
  outputType?: string
  hideToolCall?: boolean
  savedImages?: Array<Record<string, unknown> | string>
  savedVideos?: Array<Record<string, unknown> | string>
  savedAudios?: Array<Record<string, unknown> | string>
  artifactData?: Record<string, unknown>
  preview?: unknown
  estimatedTime?: number
  progressTrackable?: boolean
  templateOverride?: string
  renderSlot?: 'tool_call' | 'skeleton' | 'tool_output'
  timestamp: string
}

export interface NativeToolCallBlock {
  type: 'native_tool_call'
  toolName: string
  provider?: string
  nativeToolProvider?: string
  providerNativeToolName?: string
  attributionProvider?: string
  usageObservability?: string
  data: Record<string, unknown>
  result?: unknown
  resultProjection?: Record<string, unknown>
  completed: boolean
  error?: string
  callId?: string
  status?: 'generating' | 'running' | 'completed' | 'error' | 'interrupted'
  statusMessage?: string
  startTime?: number
  timestamp: string
  // Extended fields for compatibility
  isStreaming?: boolean
  partialArguments?: string
  outputType?: string
  hideToolCall?: boolean
  savedImages?: Array<Record<string, unknown> | string>
  savedVideos?: Array<Record<string, unknown> | string>
  savedAudios?: Array<Record<string, unknown> | string>
  artifactData?: Record<string, unknown>
  preview?: unknown
  estimatedTime?: number
  progressTrackable?: boolean
}

export interface CitationAnnotation {
  type: string
  url?: string
  title?: string
  start_index?: number
  end_index?: number
  [key: string]: unknown
}

export interface ContentBlock {
  type: 'content'
  content: string
  timestamp: string
  annotations?: CitationAnnotation[]
}

export interface VisualBlock {
  type: 'visual_block'
  component: string
  data: unknown
  title?: string
  viewportId?: string
  toolCallId?: string
  timestamp: string
}

export interface PerceptionLogBlock {
  type: 'perception_log'
  content?: string
  cognitiveState?: string
  step?: number
  processorName?: string
  timestamp: string
}

export interface ErrorBlock {
  type: 'error'
  content: string
  errorType?: string
  traceback?: string
  source?: string
  diagnostics?: unknown
  details?: unknown
  context?: unknown
  timestamp: string
}

export interface ProcessorStartBlock {
  type: 'processor_start'
  processorName?: string
  processorType?: string
  edgeType?: string
  step?: number
  completed?: boolean
  interrupted?: boolean
  awaitingInput?: boolean
  executionTime?: number
  tokens?: number
  statusMessage?: string
  compactionKey?: string
  nodeId?: string
  groupId?: string
  model?: string
  sequence?: number
  timestamp: string
}

export interface GraphEdgeTraversalBlock {
  type: 'graph_edge_traversal'
  source: string
  target: string
  timestamp: string
}

export interface GraphNodeUpdateBlock {
  type: 'graph_node_update'
  nodeId: string
  status?: string
  timestamp: string
}

export interface ParallelGroupStartBlock {
  type: 'parallel_group_start'
  groupId: string
  expectedNodes?: string[]
  timestamp: string
}

export interface HITLRequestBlock {
  browser_auth?: BrowserAuthPrompt
  type: 'hitl_request'
  checkpointId?: string
  message?: string
  prompt?: string
  interruptType?: string
  inputType?: string
  choices?: string[]
  /** ASK question set; authoritative when interruptType === 'question'. */
  questions?: Array<{
    question: string
    header: string
    multi_select?: boolean
    options: Array<{ label: string; description: string }>
  }>
  pendingOutput?: unknown
  toolName?: string
  riskLevel?: string
  skeletonArgs?: Record<string, unknown>
  resumeToken?: string
  status?: 'pending' | 'approved' | 'rejected' | 'timeout' | 'cancelled' | 'not_accepted'
  status_message?: string
  timestamp: string
}

// Unknown/forward-compatible segment preservation
export interface RawSegmentBlock {
  type: string
  rawSegment: CognitiveSegment
  timestamp: string
}

export interface ParallelSlot {
  nodeId: string
  title: string
  status: 'running' | 'completed' | 'error'
  blocks: ChatBlock[]
}

export interface ParallelContainerBlock {
  type: 'parallel_container'
  groupId: string
  expectedNodes: string[]
  slots: ParallelSlot[]
  timestamp: string
}

export type ChatBlock =
  | ThinkingBlock
  | ToolCallBlock
  | NativeToolCallBlock
  | ContentBlock
  | VisualBlock
  | PerceptionLogBlock
  | ErrorBlock
  | ProcessorStartBlock
  | GraphEdgeTraversalBlock
  | GraphNodeUpdateBlock
  | ParallelGroupStartBlock
  | HITLRequestBlock
  | ParallelContainerBlock
  | RawSegmentBlock

function isProcessorStartBlock(block: ChatBlock | null | undefined): block is ProcessorStartBlock {
  return block?.type === 'processor_start'
}

function normalizeProcessorStartIdentityText(value: unknown): string {
  return typeof value === 'string' ? value.trim().toLowerCase() : ''
}

function buildProcessorStartIdentityKey(block: ProcessorStartBlock): string {
  const step = typeof block.step === 'number' && Number.isFinite(block.step) ? String(block.step) : ''
  const sequence =
    typeof block.sequence === 'number' && Number.isFinite(block.sequence)
      ? String(block.sequence)
      : ''

  return [
    normalizeProcessorStartIdentityText(block.processorName),
    normalizeProcessorStartIdentityText(block.processorType),
    normalizeProcessorStartIdentityText(block.edgeType),
    normalizeProcessorStartIdentityText(block.nodeId),
    block.compactionKey || '',
    step,
    sequence,
  ].join('|')
}

function shouldMergeConsecutiveProcessorStartBlocks(
  existing: ProcessorStartBlock,
  incoming: ProcessorStartBlock
): boolean {
  if (buildProcessorStartIdentityKey(existing) !== buildProcessorStartIdentityKey(incoming)) {
    return false
  }

  if (existing.completed === true && incoming.completed !== true) {
    return false
  }
  if (existing.interrupted === true && incoming.interrupted !== true) {
    return false
  }
  if (existing.awaitingInput === true && incoming.awaitingInput !== true) {
    return false
  }

  return true
}

function mergeConsecutiveProcessorStartBlocks(
  existing: ProcessorStartBlock,
  incoming: ProcessorStartBlock
): ProcessorStartBlock {
  return {
    ...existing,
    ...incoming,
    timestamp: existing.timestamp || incoming.timestamp,
    completed: incoming.completed ?? existing.completed,
    interrupted: incoming.interrupted ?? existing.interrupted,
    awaitingInput: incoming.awaitingInput ?? existing.awaitingInput,
    executionTime: incoming.executionTime ?? existing.executionTime,
    tokens: incoming.tokens ?? existing.tokens,
  }
}

function collapseProcessorStartBlocksInSlot(slot: ParallelSlot): ParallelSlot {
  return {
    ...slot,
    blocks: collapseProcessorStartBlocks(slot.blocks),
  }
}

export function collapseProcessorStartBlocks(blocks: ChatBlock[] | null | undefined): ChatBlock[] {
  if (!Array.isArray(blocks) || blocks.length === 0) {
    return Array.isArray(blocks) ? blocks : []
  }

  const collapsed: ChatBlock[] = []

  blocks.forEach((block) => {
    if (block.type === 'parallel_container') {
      const container = block as ParallelContainerBlock
      collapsed.push({
        ...container,
        slots: (container.slots || []).map((slot) => collapseProcessorStartBlocksInSlot(slot)),
      } as ParallelContainerBlock)
      return
    }

    if (!isProcessorStartBlock(block)) {
      collapsed.push(block)
      return
    }

    const existing = collapsed[collapsed.length - 1]
    if (
      isProcessorStartBlock(existing) &&
      shouldMergeConsecutiveProcessorStartBlocks(existing, block)
    ) {
      collapsed[collapsed.length - 1] = mergeConsecutiveProcessorStartBlocks(existing, block)
      return
    }

    collapsed.push(block)
  })

  return collapsed
}

function pickNativeToolIdentityPart(value: unknown): string {
  return typeof value === 'string' && value.trim().length > 0 ? value.trim() : ''
}

function buildNativeToolIdentityKey(block: NativeToolCallBlock): string | null {
  const data = block.data && typeof block.data === 'object' && !Array.isArray(block.data)
    ? block.data as Record<string, unknown>
    : {}
  const identity =
    pickNativeToolIdentityPart(data.tool_id) ||
    pickNativeToolIdentityPart(data.tool_use_id) ||
    pickNativeToolIdentityPart(data.call_id) ||
    pickNativeToolIdentityPart(data.item_id) ||
    pickNativeToolIdentityPart(block.callId)

  return identity ? `native:${identity}` : null
}

function isNativeToolBlockTerminal(block: NativeToolCallBlock): boolean {
  return block.completed === true || block.status === 'completed' || block.status === 'error'
}

function mergeNativeToolData(
  existing: NativeToolCallBlock,
  incoming: NativeToolCallBlock
): Record<string, unknown> {
  const existingData = existing.data && typeof existing.data === 'object' && !Array.isArray(existing.data)
    ? existing.data
    : {}
  const incomingData = incoming.data && typeof incoming.data === 'object' && !Array.isArray(incoming.data)
    ? incoming.data
    : {}
  return {
    ...existingData,
    ...incomingData,
  }
}

function mergeNativeToolCallBlocks(
  existing: NativeToolCallBlock,
  incoming: NativeToolCallBlock
): NativeToolCallBlock {
  const incomingTerminal = isNativeToolBlockTerminal(incoming)
  const existingTerminal = isNativeToolBlockTerminal(existing)
  const shouldKeepExistingTerminal = existingTerminal && !incomingTerminal

  const mergedData = mergeNativeToolData(existing, incoming)
  const mergedCallId =
    pickNativeToolIdentityPart(mergedData.tool_id) ||
    pickNativeToolIdentityPart(mergedData.tool_use_id) ||
    pickNativeToolIdentityPart(mergedData.call_id) ||
    pickNativeToolIdentityPart(mergedData.item_id) ||
    pickNativeToolIdentityPart(incoming.callId) ||
    pickNativeToolIdentityPart(existing.callId) ||
    undefined

  const merged = {
    ...existing,
    ...incoming,
    data: mergedData,
    timestamp: existing.timestamp || incoming.timestamp,
    startTime: existing.startTime ?? incoming.startTime,
    callId: mergedCallId,
    provider: incoming.provider || existing.provider,
    nativeToolProvider: incoming.nativeToolProvider || existing.nativeToolProvider,
    providerNativeToolName: incoming.providerNativeToolName || existing.providerNativeToolName,
    attributionProvider: incoming.attributionProvider || existing.attributionProvider,
    usageObservability: incoming.usageObservability || existing.usageObservability,
    toolName: incoming.toolName || existing.toolName,
    statusMessage: incoming.statusMessage || existing.statusMessage,
    result: incoming.result !== undefined ? incoming.result : existing.result,
  } as NativeToolCallBlock

  if (shouldKeepExistingTerminal) {
    merged.completed = existing.completed
    merged.status = existing.status
    merged.result = existing.result
    merged.error = existing.error
    return merged
  }

  if (incomingTerminal) {
    merged.completed = incoming.completed ?? true
    merged.status = incoming.status || 'completed'
    return merged
  }

  merged.completed = incoming.completed ?? existing.completed
  merged.status = incoming.status || existing.status
  return merged
}

function collapseNativeToolCallsInSlot(slot: ParallelSlot): ParallelSlot {
  return {
    ...slot,
    blocks: collapseNativeToolCallBlocks(slot.blocks),
  }
}

export function collapseNativeToolCallBlocks(blocks: ChatBlock[] | null | undefined): ChatBlock[] {
  if (!Array.isArray(blocks)) {
    return []
  }
  if (blocks.length === 0) {
    return blocks
  }

  const collapsed: ChatBlock[] = []
  const nativeToolIndexByIdentity = new Map<string, number>()

  blocks.forEach((block) => {
    if (block.type === 'parallel_container') {
      const container = block as ParallelContainerBlock
      collapsed.push({
        ...container,
        slots: (container.slots || []).map((slot) => collapseNativeToolCallsInSlot(slot)),
      } as ParallelContainerBlock)
      return
    }

    if (block.type !== 'native_tool_call') {
      collapsed.push(block)
      return
    }

    const nativeBlock = block as NativeToolCallBlock
    const identityKey = buildNativeToolIdentityKey(nativeBlock)
    if (!identityKey) {
      collapsed.push(nativeBlock)
      return
    }

    const existingIndex = nativeToolIndexByIdentity.get(identityKey)
    if (existingIndex === undefined) {
      nativeToolIndexByIdentity.set(identityKey, collapsed.length)
      collapsed.push(nativeBlock)
      return
    }

    const existing = collapsed[existingIndex] as NativeToolCallBlock
    const merged = mergeNativeToolCallBlocks(existing, nativeBlock)
    collapsed.splice(existingIndex, 1)
    for (const [knownIdentity, knownIndex] of nativeToolIndexByIdentity.entries()) {
      if (knownIndex > existingIndex) {
        nativeToolIndexByIdentity.set(knownIdentity, knownIndex - 1)
      }
    }
    nativeToolIndexByIdentity.set(identityKey, collapsed.length)
    collapsed.push(merged)
  })

  return collapsed
}

// ============================================================================
// SSE/Backend Response Types (snake_case as per Backend is Law)
// ============================================================================

export interface CognitiveSegment {
  type: string
  content?: string
  text?: string
  output?: unknown
  message?: unknown
  image?: {
    url?: string
    [key: string]: unknown
  }
  tool_name?: string
  tool_args?: Record<string, unknown>
  result?: unknown
  resultProjection?: Record<string, unknown>
  result_projection?: Record<string, unknown>
  stream_payload_sanitized?: boolean
  stream_projection_full_result_ssot?: string
  stream_payload_policy?: Record<string, unknown>
  tool_result_budget?: Record<string, unknown>
  isSuccess?: boolean
  error?: string
  output_type?: string
  hide_tool_call?: boolean
  saved_images?: Array<Record<string, unknown> | string>
  saved_videos?: Array<Record<string, unknown> | string>
  saved_audios?: Array<Record<string, unknown> | string>
  artifact_data?: Record<string, unknown>
  template_override?: string
  provider?: string
  native_tool_provider?: string
  new_thinking_item?: boolean
  provider_native_tool_name?: string
  attribution_provider?: string
  usage_observability?: string
  data?: Record<string, unknown>
  completed?: boolean
  call_id?: string
  callId?: string
  tool_call_id?: string
  cognitive_state?: string
  group_id?: string
  node_id?: string
  node_name?: string
  processor_name?: string
  processor_id?: string

  actor_name?: string
  worker_name?: string
  target_name?: string
  target_ai_name?: string
  worker_status?: string
  ticket_id?: string
  worker_execution_id?: string
  parent_execution_id?: string
  execution_time_ms?: number
  total_tokens?: number
  expected_nodes?: string[]
  source?: string
  target?: string
  status?: string
  summary?: string
  mode?: string
  cutoff_message_order?: number
  compacted_message_count?: number
  summary_chars?: number
  trigger_reason?: string
  phase?: string
  selective_range?: {
    from_order?: number
    to_order?: number
  }
  interrupted?: boolean
  created_at?: string
  timestamp?: string
  annotations?: CitationAnnotation[]
}

export interface MessageMetadata {
  interrupted?: boolean
  interrupt_reason?: string
  input_injection_id?: string
  turn_id?: string
  execution_id?: string
  assistant_boundary_id?: string
  trace_key?: string
  trace_key_source?: string
  actor?: {
    kind?: string
    type?: string
    id?: string
    actor_id?: string
    account_id?: string
    name?: string
    origin?: string
  }
  analytics_client?: 'desktop' | 'cli' | 'extension' | 'cloud' | 'automation' | 'unknown'
  request_source?: string
  request_platform?: string
  request_surface?: string
  payload_kind?: string
  synthetic?: boolean
  cognitiveSegments?: CognitiveSegment[]
  user_input_segments?: Array<Record<string, unknown>>
  attachments?: Array<Record<string, unknown>>
  attachment_parse_results?: Array<Record<string, unknown>>
  usage?: TokenUsageTotals
  token_usage?: TokenUsagePayload
  context_token_trace?: ContextTokenTracePayload
  tool_context_trace?: ToolContextTracePayload
  billing?: TokenBillingPayload
  response_metadata?: {
    cognitiveSegments?: CognitiveSegment[]
    usage?: TokenUsageTotals
    token_usage?: TokenUsagePayload
    context_token_trace?: ContextTokenTracePayload
    tool_context_trace?: ToolContextTracePayload
    billing?: TokenBillingPayload
  }
  canonical_turn_transcript?: Array<Record<string, unknown>>
  tool_presentation_result?: CanonicalFileDiff
  assistant_response_finality?: {
    schema?: string
    state?: string
    terminal?: boolean
    semantic_final?: boolean
    durable_checkpoint?: boolean
    reason?: string
  }
  current_turn_projection?: {
    owner?: string
    state?: 'streaming' | 'steering_applied' | 'finalizing' | 'committed' | 'recovering' | 'hitl' | 'interrupted' | 'failed'
    lane?: string
    source_event?: string
    action?: string
    reducer_role?: string
    durable_authority?: string
    source?: string
    committed?: boolean
    execution_id?: string | null
    journal_watermark?: number
    journal_gap?: { expected_seq: number; received_seq: number } | null
    snapshot_completeness?: string | null
    actor_boundary?: {
      kind: 'worker_fact'
      id: string
    } | null
    steering_boundary_identity?: string | null
    steering_boundary_journal_seq?: number | null
    updated_at?: string
  }
  checkpoint_id?: string
  checkpoint_phase?: string
  checkpoint_payload?: Record<string, unknown>
  session_compaction_mode?: string
  session_compaction_cutoff_order?: number
  session_compaction_snapshot_id?: string
}

export interface ContentPart {
  type?: string
  text?: string
  annotations?: CitationAnnotation[]
  [key: string]: unknown
}

export type ContentValue = string | ContentPart | ContentPart[] | null | undefined

// ============================================================================
// Functions
// ============================================================================

const isRecord = (value: unknown): value is Record<string, unknown> => (
  value !== null && typeof value === 'object' && !Array.isArray(value)
)

const hasRawSegment = (block: ChatBlock): block is RawSegmentBlock => {
  return !!(block && typeof block === 'object' && 'rawSegment' in block)
}

const isThinkingBlock = (block: ChatBlock | null | undefined): block is ThinkingBlock => {
  return Boolean(block && block.type === 'thinking' && 'content' in block)
}

const isToolCallBlock = (block: ChatBlock): block is ToolCallBlock => {
  return block.type === 'tool_call' && 'toolName' in block
}

const isContentBlock = (block: ChatBlock): block is ContentBlock => {
  return block.type === 'content' && 'content' in block
}

const isNativeToolCallBlock = (block: ChatBlock): block is NativeToolCallBlock => {
  return block.type === 'native_tool_call' && 'toolName' in block
}

const isPerceptionLogBlock = (block: ChatBlock): block is PerceptionLogBlock => {
  return block.type === 'perception_log' && ('content' in block || 'cognitiveState' in block)
}

const isGraphEdgeTraversalBlock = (block: ChatBlock): block is GraphEdgeTraversalBlock => {
  return block.type === 'graph_edge_traversal' && 'source' in block && 'target' in block
}

const isGraphNodeUpdateBlock = (block: ChatBlock): block is GraphNodeUpdateBlock => {
  return block.type === 'graph_node_update' && 'nodeId' in block
}

const isParallelGroupStartBlock = (block: ChatBlock): block is ParallelGroupStartBlock => {
  return block.type === 'parallel_group_start' && 'groupId' in block
}

const isParallelContainerBlock = (block: ChatBlock): block is ParallelContainerBlock => {
  return block.type === 'parallel_container' && 'groupId' in block && 'slots' in block
}

const TOOL_RESULT_SEGMENT_TYPES = new Set(['tool_output', 'tool_result', 'native_tool_result'])
const TOOL_DONE_STATUSES = new Set([
  'completed',
  'complete',
  'done',
  'success',
  'succeeded',
  'ok',
])
const TOOL_ERROR_STATUSES = new Set([
  'error',
  'failed',
  'failure',
  'cancelled',
  'canceled',
  'timeout',
  'aborted',
])
const TOOL_RUNNING_STATUSES = new Set([
  'running',
  'generating',
  'pending',
  'queued',
  'in_progress',
  'in-progress',
  'streaming',
  'processing',
  'active',
])

const RESULT_PROJECTION_MARKER_KEYS = [
  'stream_payload_sanitized',
  'stream_projection_full_result_ssot',
  'stream_payload_policy',
  'tool_result_budget',
] as const

type ToolLifecycleLike = {
  type?: unknown
  status?: unknown
  completed?: boolean
  result?: unknown
  renderSlot?: unknown
  error?: unknown
}

function normalizeToolStatusToken(value: unknown): string {
  return typeof value === 'string' ? value.trim().toLowerCase() : ''
}

function resolveToolLifecyclePhaseFromValue(
  value: ToolLifecycleLike | null | undefined
): 'call' | 'result' | null {
  if (!value || typeof value !== 'object') return null

  const type = typeof value.type === 'string' ? value.type.trim().toLowerCase() : ''
  if (!type) return null
  if (
    type !== 'tool_call' &&
    type !== 'tool_output' &&
    type !== 'tool_result' &&
    type !== 'native_tool_call' &&
    type !== 'native_tool_result'
  ) {
    return null
  }

  if (TOOL_RESULT_SEGMENT_TYPES.has(type)) {
    return 'result'
  }

  const renderSlot =
    typeof (value as { renderSlot?: unknown }).renderSlot === 'string'
      ? (value as { renderSlot?: string }).renderSlot?.trim().toLowerCase()
      : ''
  if (renderSlot === 'tool_output') return 'result'

  const status = normalizeToolStatusToken(value.status)
  if (TOOL_ERROR_STATUSES.has(status) || TOOL_DONE_STATUSES.has(status)) {
    return 'result'
  }
  if (TOOL_RUNNING_STATUSES.has(status)) {
    return 'call'
  }

  if ((value as { error?: unknown }).error) return 'result'
  if (value.completed === true) return 'result'
  if (value.completed === false) return 'call'
  if ((value as { result?: unknown }).result !== undefined) return 'result'

  return 'call'
}

export function resolveToolLifecyclePhase(
  value: ToolLifecycleLike | null | undefined
): 'call' | 'result' | null {
  return resolveToolLifecyclePhaseFromValue(value)
}

export function resolveToolLifecycleLabel(
  value: ToolLifecycleLike | null | undefined
): 'Tool Call' | 'Tool Result' | null {
  const phase = resolveToolLifecyclePhaseFromValue(value)
  if (phase === 'call') return 'Tool Call'
  if (phase === 'result') return 'Tool Result'
  return null
}

function resolveToolSegmentType(
  block: ToolCallBlock | NativeToolCallBlock
): 'tool_call' | 'tool_output' | 'native_tool_call' | 'native_tool_result' {
  const phase = resolveToolLifecyclePhaseFromValue(block)
  if (block.type === 'native_tool_call') {
    return phase === 'result' ? 'native_tool_result' : 'native_tool_call'
  }
  return phase === 'result' ? 'tool_output' : 'tool_call'
}

// A storage redaction is not a URL. Match only typed media slots, never
// literal text discussing a diagnostic or a tool's original result.
function isOmittedImageUrl(value: string): boolean {
  return /^\[data-url omitted \(\d+ chars\)\]$/.test(value.trim())
}
/**
 * Normalize content to string (content may be object or array)
 */
export function normalizeContent(content: ContentValue): string {
  if (content === null || content === undefined) return ''
  if (typeof content === 'string') return content
  if (typeof content === 'object') {
    // {text, type} format or array
    if (Array.isArray(content)) {
      return content.map((c) => normalizeContent(c)).join('')
    }
    if (isHiddenCompactionStatePart(content)) return ''

    const part = content as ContentPart & Record<string, unknown>
    const nestedContent = part.content as ContentValue | undefined
    if (nestedContent !== undefined && nestedContent !== content) {
      const normalizedNested = normalizeContent(nestedContent)
      if (normalizedNested) return normalizedNested
    }

    if (part.text) return part.text || ''

    const explicitType = typeof part.type === 'string' ? part.type.trim().toLowerCase() : ''
    if (explicitType === 'image' || explicitType === 'image_url' || part.image_url || part.image) {
      const imageUrlPart = part.image_url as { url?: unknown } | undefined
      const imagePart = part.image as { url?: unknown } | undefined
      const imageUrl =
        (typeof imageUrlPart?.url === 'string' && imageUrlPart.url) ||
        (typeof imagePart?.url === 'string' ? (imagePart.url || '') : '') ||
        (typeof part.url === 'string' ? part.url : '')
      if (imageUrl) {
        if (isOmittedImageUrl(imageUrl)) return ''
        const resolvedUrl = resolveMediaUrlForRender(imageUrl) || imageUrl
        return buildImageMarkdown(resolvedUrl)
      }
    }

    return JSON.stringify(content)
  }
  return String(content)
}

function isHiddenCompactionStatePart(content: unknown): boolean {
  if (!content || typeof content !== 'object' || Array.isArray(content)) {
    return false
  }
  const kind = typeof (content as { kind?: unknown }).kind === 'string'
    ? ((content as { kind?: string }).kind || '').trim().toLowerCase()
    : ''
  return kind === 'session_compaction_state'
}

/**
 * UCF content를 순서 보존 content 블록으로 변환한다.
 * - text/image 인터리빙 순서를 유지
 * - 연속 텍스트는 하나의 content 블록으로 병합
 */
function appendThinkingBlock(
  blocks: ChatBlock[],
  content: string,
  timestamp?: string,
  options: { startNewThinkingItem?: boolean } = {}
): void {
  const incomingContent = String(content || '')
  if (!incomingContent) return

  const lastBlock = blocks[blocks.length - 1]
  if (lastBlock?.type === 'thinking') {
    const previous = (lastBlock as ThinkingBlock).content || ''
    if (options.startNewThinkingItem) {
      // An exact same-item replay remains idempotent, but an independently worded
      // provider item owns a new execution row instead of extending the first one.
      if (previous === incomingContent && (lastBlock as ThinkingBlock).newThinkingItem) return
      blocks.push({
        type: 'thinking',
        content: incomingContent,
        timestamp: timestamp || new Date().toISOString(),
        newThinkingItem: true,
      })
      return
    }
    const merged = mergeThinkingText(previous, incomingContent)
    if (!merged || merged === previous) return
    blocks[blocks.length - 1] = {
      ...(lastBlock as ThinkingBlock),
      content: merged,
    }
    return
  }

  blocks.push({
    type: 'thinking',
    content: incomingContent,
    timestamp: timestamp || new Date().toISOString(),
    ...(options.startNewThinkingItem ? { newThinkingItem: true } : {}),
  })
}

export function buildOrderedContentBlocks(content: ContentValue): ChatBlock[] {
  const blocks: ChatBlock[] = []
  let pendingText = ''

  const flushText = (): void => {
    if (!pendingText) return
    blocks.push({
      type: 'content',
      content: pendingText,
      timestamp: new Date().toISOString(),
    })
    pendingText = ''
  }

  const pushTextPart = (text: string, annotations?: CitationAnnotation[]): void => {
    if (!text) return
    if (Array.isArray(annotations) && annotations.length > 0) {
      flushText()
      blocks.push({
        type: 'content',
        content: text,
        annotations,
        timestamp: new Date().toISOString(),
      })
      return
    }
    pendingText += text
  }

  const pushImage = (url: string): void => {
    if (!url || isOmittedImageUrl(url)) return
    const resolvedUrl = resolveMediaUrlForRender(url)
    const renderUrl = resolvedUrl || url
    flushText()
    blocks.push({
      type: 'content',
      content: buildImageMarkdown(renderUrl),
      timestamp: new Date().toISOString(),
    })
  }

  if (Array.isArray(content)) {
    content.forEach((part) => {
      if (part == null) return

      if (typeof part === 'string') {
        pendingText += part
        return
      }

      if (typeof part !== 'object') return
      if (isHiddenCompactionStatePart(part)) return

      if (part.type === 'text' && part.text) {
        pushTextPart(String(part.text), part.annotations)
        return
      }

      if (part.type === 'thinking') {
        flushText()
        const thinkingText =
          typeof part.text === 'string'
            ? part.text
            : typeof (part as Record<string, unknown>).thinking === 'string'
              ? ((part as Record<string, unknown>).thinking as string)
              : ''
        if (!thinkingText) return
        appendThinkingBlock(blocks, thinkingText, undefined, {
          startNewThinkingItem: (part as Record<string, unknown>).new_thinking_item === true,
        })
        return
      }

      if (part.type === 'image_url') {
        const imageUrl = (part.image_url as { url?: string } | undefined)?.url
        if (typeof imageUrl === 'string' && imageUrl) pushImage(imageUrl)
        return
      }

      if (part.type === 'image') {
        const imageObj = (part.image as { url?: string } | undefined) || undefined
        const url = imageObj?.url || (part as Record<string, unknown>).url
        if (typeof url === 'string' && url) pushImage(url)
      }
    })

    flushText()
    return blocks
  }

  const textContent = normalizeContent(content)
  if (textContent) {
    blocks.push({
      type: 'content',
      content: textContent,
      timestamp: new Date().toISOString(),
    })
  }
  return blocks
}

function parseTranscriptToolArguments(value: unknown): Record<string, unknown> | undefined {
  if (value && typeof value === 'object' && !Array.isArray(value)) {
    return value as Record<string, unknown>
  }
  if (typeof value !== 'string') return undefined
  const trimmed = value.trim()
  if (!trimmed.startsWith('{') && !trimmed.startsWith('[')) return undefined
  try {
    const parsed = JSON.parse(trimmed) as unknown
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed)
      ? parsed as Record<string, unknown>
      : undefined
  } catch {
    return undefined
  }
}

function normalizeTranscriptToolCall(
  raw: Record<string, unknown>
): { callId?: string; toolName: string; arguments?: Record<string, unknown> } | null {
  const nestedFunction =
    raw.function && typeof raw.function === 'object' && !Array.isArray(raw.function)
      ? raw.function as Record<string, unknown>
      : null

  const callIdValue = raw.id || raw.tool_call_id || raw.tool_use_id || raw.call_id
  const callId =
    typeof callIdValue === 'string' && callIdValue.trim()
      ? callIdValue.trim()
      : undefined

  const toolNameValue = raw.name || raw.tool_name || nestedFunction?.name
  const toolName =
    typeof toolNameValue === 'string' && toolNameValue.trim()
      ? toolNameValue.trim()
      : 'tool'

  const argumentsValue = raw.args ?? raw.input ?? raw.arguments ?? nestedFunction?.arguments
  const argumentsPayload = parseTranscriptToolArguments(argumentsValue)

  return {
    callId,
    toolName,
    arguments: argumentsPayload,
  }
}

export function buildOrderedAssistantTranscriptBlocks(
  content: ContentValue,
  toolCalls?: Array<Record<string, unknown>> | null
): ChatBlock[] {
  const blocks: ChatBlock[] = []
  const embeddedToolIds = new Set<string>()
  let pendingText = ''

  const flushText = (): void => {
    if (!pendingText) return
    blocks.push({
      type: 'content',
      content: pendingText,
      timestamp: new Date().toISOString(),
    })
    pendingText = ''
  }

  const pushTextPart = (text: string, annotations?: CitationAnnotation[]): void => {
    if (!text) return
    if (Array.isArray(annotations) && annotations.length > 0) {
      flushText()
      blocks.push({
        type: 'content',
        content: text,
        annotations,
        timestamp: new Date().toISOString(),
      })
      return
    }
    pendingText += text
  }

  const pushImage = (url: string): void => {
    if (!url || isOmittedImageUrl(url)) return
    const resolvedUrl = resolveMediaUrlForRender(url)
    const renderUrl = resolvedUrl || url
    flushText()
    blocks.push({
      type: 'content',
      content: buildImageMarkdown(renderUrl),
      timestamp: new Date().toISOString(),
    })
  }

  const pushToolCall = (
    rawToolCall: Record<string, unknown>,
    options: {
      trackEmbedded: boolean
    }
  ): void => {
    const normalized = normalizeTranscriptToolCall(rawToolCall)
    if (!normalized) return
    if (normalized.callId && embeddedToolIds.has(normalized.callId)) return
    flushText()
    blocks.push({
      type: 'tool_call',
      toolName: normalized.toolName,
      arguments: normalized.arguments,
      callId: normalized.callId,
      renderSlot: 'tool_call',
      status: 'running',
      completed: false,
      timestamp: new Date().toISOString(),
    })
    if (options.trackEmbedded && normalized.callId) {
      embeddedToolIds.add(normalized.callId)
    }
  }

  if (Array.isArray(content)) {
    content.forEach((part) => {
      if (part == null) return

      if (typeof part === 'string') {
        pendingText += part
        return
      }

      if (typeof part !== 'object') return

      if (part.type === 'text' && part.text) {
        pushTextPart(String(part.text), part.annotations)
        return
      }

      if (part.type === 'thinking') {
        flushText()
        const thinkingText =
          typeof part.text === 'string'
            ? part.text
            : typeof (part as Record<string, unknown>).thinking === 'string'
              ? ((part as Record<string, unknown>).thinking as string)
              : ''
        if (!thinkingText) return
        appendThinkingBlock(blocks, thinkingText, undefined, {
          startNewThinkingItem: (part as Record<string, unknown>).new_thinking_item === true,
        })
        return
      }

      if (part.type === 'image_url') {
        const imageUrl = (part.image_url as { url?: string } | undefined)?.url
        if (typeof imageUrl === 'string' && imageUrl) pushImage(imageUrl)
        return
      }

      if (part.type === 'image') {
        const imageObj = (part.image as { url?: string } | undefined) || undefined
        const url = imageObj?.url || (part as Record<string, unknown>).url
        if (typeof url === 'string' && url) pushImage(url)
        return
      }

      if (part.type === 'tool_use') {
        pushToolCall(part as Record<string, unknown>, { trackEmbedded: true })
      }
    })
  } else {
    const textBlocks = buildOrderedContentBlocks(content)
    textBlocks.forEach((block) => {
      if (block.type === 'content') {
        const contentBlock = block as ContentBlock
        if (typeof contentBlock.content === 'string') {
          pendingText += contentBlock.content
        }
      }
    })
  }

  flushText()

  if (Array.isArray(toolCalls)) {
    toolCalls.forEach((toolCall) => {
      if (toolCall && typeof toolCall === 'object') {
        pushToolCall(toolCall as Record<string, unknown>, { trackEmbedded: false })
      }
    })
  }

  return blocks
}

function resolveRestoredToolRenderSlot(seg: CognitiveSegment): ToolCallBlock['renderSlot'] {
  const phase = resolveToolLifecyclePhaseFromValue(seg)
  if (phase === 'result') return 'tool_output'
  const status = normalizeToolStatusToken(seg.status)
  if (status === 'generating' || status === 'pending') return 'skeleton'
  return 'tool_call'
}

function resolveSegmentResultProjection(seg: CognitiveSegment): Record<string, unknown> | undefined {
  if (isRecord(seg.resultProjection)) return seg.resultProjection
  if (isRecord(seg.result_projection)) return seg.result_projection

  const markers: Record<string, unknown> = {}
  RESULT_PROJECTION_MARKER_KEYS.forEach((key) => {
    const value = seg[key]
    if (value !== undefined) markers[key] = value
  })

  return Object.keys(markers).length > 0 ? markers : undefined
}

function buildResultProjectionSegmentFields(
  resultProjection: Record<string, unknown> | undefined
): Record<string, unknown> {
  if (!isRecord(resultProjection)) return {}

  const fields: Record<string, unknown> = {}
  RESULT_PROJECTION_MARKER_KEYS.forEach((key) => {
    const value = resultProjection[key]
    if (value !== undefined) fields[key] = value
  })
  return fields
}

/**
 * Restore blocks from metadata - preserving cognitiveSegments order
 */
export function restoreBlocksFromMetadata(
  metadata: MessageMetadata | null | undefined,
  content: ContentValue
): ChatBlock[] | null {
  const canonicalContentBlocks = buildOrderedContentBlocks(content)
  if (!metadata) return canonicalContentBlocks.length > 0 ? canonicalContentBlocks : null

  const blocks: ChatBlock[] = []
  const groupBlocks = new Map<string, ParallelContainerBlock>()
  let hasSegmentContent = false
  let hasInterruptedSegments = false

  // cognitiveSegments array preserves streaming order
  // FIX: DB saves inside response_metadata, so check both paths
  const topLevelSegments = Array.isArray(metadata.cognitiveSegments)
    ? metadata.cognitiveSegments
    : []
  const responseSegments = Array.isArray(metadata.response_metadata?.cognitiveSegments)
    ? metadata.response_metadata.cognitiveSegments
    : []
  const segments = topLevelSegments.length > 0 ? topLevelSegments : responseSegments

  if (Array.isArray(segments) && segments.length > 0) {
    const orderedSegments = segments as CognitiveSegment[]
    hasInterruptedSegments = orderedSegments.some((seg) => seg?.interrupted === true)

    const normalizeSegmentStatus = (
      value: unknown
    ): 'generating' | 'running' | 'completed' | 'error' | undefined => {
      if (typeof value !== 'string') return undefined
      const normalized = value.trim().toLowerCase()
      if (!normalized) return undefined
      if (normalized === 'generating' || normalized === 'pending') return 'generating'
      if (
        normalized === 'running' ||
        normalized === 'in_progress' ||
        normalized === 'in-progress'
      ) {
        return 'running'
      }
      if (
        normalized === 'completed' ||
        normalized === 'done' ||
        normalized === 'success' ||
        normalized === 'succeeded'
      ) {
        return 'completed'
      }
      if (
        normalized === 'error' ||
        normalized === 'failed' ||
        normalized === 'failure' ||
        normalized === 'cancelled' ||
        normalized === 'canceled'
      ) {
        return 'error'
      }
      return undefined
    }

    const resolveToolStatus = (
      seg: CognitiveSegment
    ): 'generating' | 'running' | 'completed' | 'error' => {
      const byStatus = normalizeSegmentStatus(seg.status)
      if (byStatus) return byStatus
      if (seg.error || seg.isSuccess === false) return 'error'
      if (seg.completed === true) return 'completed'
      if (seg.completed === false) return 'running'
      const phase = resolveToolLifecyclePhaseFromValue(seg)
      if (phase === 'call') return 'running'
      if (seg.type === 'tool_call' || seg.type === 'tool_output' || seg.type === 'tool_result') {
        const runtime = getCommandRunnerRuntime(resolveSegmentToolName(seg), resolveSegmentToolResult(seg))
        if (runtime.isBackgroundRunning) return 'running'
      }
      return 'completed'
    }

    const resolveSegmentToolName = (seg: CognitiveSegment): string => {
      if (typeof seg.tool_name === 'string' && seg.tool_name.trim()) return seg.tool_name
      const dataToolName = (seg.data as { tool_name?: unknown } | undefined)?.tool_name
      return typeof dataToolName === 'string' ? dataToolName : ''
    }

    const resolveSegmentToolResult = (seg: CognitiveSegment): unknown => {
      if (seg.result !== undefined) return seg.result
      if (seg.content !== undefined) return seg.content
      if (seg.text !== undefined) return seg.text
      if (seg.output !== undefined) return seg.output
      if (seg.message !== undefined) return seg.message
      if (seg.data !== undefined) return seg.data
      return undefined
    }

    const resolveSegmentArtifactData = (
      seg: CognitiveSegment
    ): Record<string, unknown> | undefined => {
      if (seg.artifact_data && typeof seg.artifact_data === 'object' && !Array.isArray(seg.artifact_data)) {
        return seg.artifact_data as Record<string, unknown>
      }

      const toolResult = resolveSegmentToolResult(seg)
      if (!toolResult || typeof toolResult !== 'object' || Array.isArray(toolResult)) {
        return undefined
      }

      const visualBlock = (toolResult as { __visual_block__?: unknown }).__visual_block__
      if (!visualBlock || typeof visualBlock !== 'object' || Array.isArray(visualBlock)) {
        return undefined
      }

      const visualBlockRecord = visualBlock as Record<string, unknown>
      const nestedData = visualBlockRecord.data
      if (nestedData && typeof nestedData === 'object' && !Array.isArray(nestedData)) {
        return nestedData as Record<string, unknown>
      }
      return visualBlockRecord
    }

    const extractSegmentText = (value: unknown): string => {
      if (value === null || value === undefined) return ''
      if (typeof value === 'string') return value
      if (Array.isArray(value)) {
        return value
          .map((item) => extractSegmentText(item))
          .join('')
      }
      if (typeof value !== 'object') return String(value)

      const record = value as Record<string, unknown>
      if (typeof record.text === 'string') return record.text
      if (typeof record.content === 'string') return record.content

      for (const key of ['text', 'content', 'output', 'result', 'message']) {
        if (!(key in record)) continue
        const nested = extractSegmentText(record[key])
        if (nested) return nested
      }
      return ''
    }

    const segmentToBlock = (seg: CognitiveSegment): ChatBlock | null => {
      switch (seg.type) {
        case 'thinking': {
          const thinkingText = extractSegmentText(seg.content) || extractSegmentText(seg.text)
          if (!thinkingText) return null
          return {
            type: 'thinking',
            content: thinkingText,
            timestamp: seg.timestamp || new Date().toISOString(),
            ...(seg.new_thinking_item === true ? { newThinkingItem: true } : {}),
          }
        }

        case 'content': {
          const textContent =
            typeof seg.text === 'string'
              ? seg.text
              : typeof seg.content === 'string'
                ? seg.content
                : ''
          if (!textContent) return null
          return {
            type: 'content',
            content: textContent,
            annotations: Array.isArray(seg.annotations) ? seg.annotations : undefined,
            timestamp: seg.timestamp || new Date().toISOString(),
          }
        }

        case 'llm_output':
        case 'processor_output': {
          const textContent = extractSegmentText(
            seg.output ?? seg.result ?? seg.message ?? seg.content ?? seg.text
          )
          if (!textContent) return null
          return {
            type: 'content',
            content: textContent,
            timestamp: seg.timestamp || new Date().toISOString(),
          }
        }

        case 'image_generation': {
          const imageUrl =
            (typeof seg.image?.url === 'string' && seg.image.url) ||
            (typeof (seg.data as { url?: string } | undefined)?.url === 'string'
              ? (seg.data as { url?: string }).url
              : '') ||
            (typeof (seg as unknown as { url?: string }).url === 'string'
              ? (seg as unknown as { url?: string }).url
              : '')
          if (!imageUrl || isOmittedImageUrl(imageUrl)) return null
          return {
            type: 'content',
            content: buildImageMarkdown(imageUrl),
            timestamp: seg.timestamp || new Date().toISOString(),
          }
        }

        case 'tool_call':
        case 'tool_output':
        case 'tool_result': {
          const toolName = resolveSegmentToolName(seg)
          const result = resolveSegmentToolResult(seg)
          const status = resolveToolStatus(seg)
          const artifactData = resolveSegmentArtifactData(seg)
          const resultProjection = resolveSegmentResultProjection(seg)
          return {
            type: 'tool_call',
            toolName,
            arguments: seg.tool_args,
            nodeId: typeof seg.node_id === 'string' ? seg.node_id : undefined,
            processorName: typeof seg.processor_name === 'string' ? seg.processor_name : undefined,
            processorId: typeof seg.processor_id === 'string' ? seg.processor_id : undefined,
            result,
            resultProjection,
            completed: status === 'completed',
            error: seg.error,
            callId: seg.call_id || seg.callId || seg.tool_call_id,
            status,
            // UTCP metadata based tool config restoration
            outputType: seg.output_type,
            hideToolCall: seg.hide_tool_call,
            savedImages: seg.saved_images,
            savedVideos: seg.saved_videos,
            savedAudios: seg.saved_audios,
            artifactData,
            renderSlot: resolveRestoredToolRenderSlot(seg),
            templateOverride:
              seg.template_override ||
              resolveToolAppTemplateOverride(
                seg.output_type,
                artifactData,
                toolName
              ),
            timestamp: seg.timestamp || new Date().toISOString(),
          }
        }

        // Native tool call restoration (Claude web_search, OpenAI code_interpreter, etc.)
        case 'native_tool_call':
        case 'native_tool_result': {
          const status = resolveToolStatus(seg)
          return {
            type: 'native_tool_call',
            toolName: resolveSegmentToolName(seg),
            provider: seg.provider,
            nativeToolProvider: seg.native_tool_provider,
            providerNativeToolName: seg.provider_native_tool_name,
            attributionProvider: seg.attribution_provider,
            usageObservability: seg.usage_observability,
            data: seg.data || seg.tool_args || {},
            result: resolveSegmentToolResult(seg),
            resultProjection: resolveSegmentResultProjection(seg),
            completed: status === 'completed',
            callId: seg.call_id || seg.callId || seg.tool_call_id,
            status,
            timestamp: seg.timestamp || new Date().toISOString(),
          }
        }

        case 'worker_fact':
          return null

        case 'processor_start':
        case 'processor_status':
          return {
            type: 'processor_start',
            processorName:
              seg.processor_name ||
              ((seg.data as { processor_name?: unknown } | undefined)
                ?.processor_name as string | undefined),
            processorType: ((seg.data as { processor_type?: unknown } | undefined)
              ?.processor_type as string | undefined),
            edgeType: ((seg.data as { edge_type?: unknown } | undefined)
              ?.edge_type as string | undefined),
            step: (seg.data as { step?: unknown } | undefined)?.step as number | undefined,
            sequence: (seg.data as { sequence?: unknown } | undefined)
              ?.sequence as number | undefined,
            executionTime:
              typeof seg.execution_time_ms === 'number'
                ? seg.execution_time_ms
                : ((seg.data as { execution_time_ms?: unknown } | undefined)
                  ?.execution_time_ms as number | undefined),
            tokens:
              typeof seg.total_tokens === 'number'
                ? seg.total_tokens
                : ((seg.data as { total_tokens?: unknown } | undefined)
                  ?.total_tokens as number | undefined),
            completed: resolveToolStatus(seg) === 'completed',
            nodeId: seg.node_id,
            timestamp: seg.timestamp || new Date().toISOString(),
          }

        case 'graph_edge_traversal':
          return {
            type: 'graph_edge_traversal',
            source: seg.source || '',
            target: seg.target || '',
            timestamp: seg.timestamp || new Date().toISOString(),
          }

        case 'graph_node_update':
          return {
            type: 'graph_node_update',
            nodeId: seg.node_id || '',
            status: seg.status,
            timestamp: seg.timestamp || new Date().toISOString(),
          }

        case 'parallel_group_start':
          return {
            type: 'parallel_group_start',
            groupId: seg.group_id || '',
            expectedNodes: seg.expected_nodes || [],
            timestamp: seg.timestamp || new Date().toISOString(),
          }

        case 'hitl_request':
        case 'hitl':
          // HITL Request restoration
          return {
            type: 'hitl_request',
            message: seg.content || seg.text || (seg.data?.message as string),
            toolName: seg.tool_name,
            skeletonArgs: seg.tool_args,
            resumeToken: (seg.data?.resume_token as string) || (seg.tool_args?.resume_token as string),
            // 이걸 빼면 되살린 ASK 카드가 선택지를 잃고 승인 카드로 퇴화한다.
            interruptType: (seg.data?.interrupt_type as string) || undefined,
            questions: (seg.data?.questions as HITLRequestBlock['questions']) || undefined,
            browser_auth: parseBrowserAuthPrompt(seg.data?.browser_auth),
            // History has no proof the Desktop challenge is still live. Only the live event enables input.
            status: seg.data?.browser_auth && (!seg.status || seg.status === 'pending') ? 'not_accepted' : (seg.status as any) || 'pending',
            timestamp: seg.timestamp || new Date().toISOString(),
          }

        default:
          return {
            type: seg.type,
            rawSegment: seg,
            timestamp: seg.timestamp || new Date().toISOString(),
          }
      }
    }

    const ensureGroupBlock = (
      groupId: string,
      expectedNodeId?: string
    ): ParallelContainerBlock => {
      if (!groupBlocks.has(groupId)) {
        const groupBlock: ParallelContainerBlock = {
          type: 'parallel_container',
          groupId,
          expectedNodes: [],
          slots: [],
          timestamp: new Date().toISOString(),
        }
        groupBlocks.set(groupId, groupBlock)
        blocks.push(groupBlock)
      }

      const groupBlock = groupBlocks.get(groupId)!
      if (expectedNodeId && !groupBlock.expectedNodes.includes(expectedNodeId)) {
        groupBlock.expectedNodes.push(expectedNodeId)
      }
      return groupBlock
    }

    const ensureSlot = (
      groupBlock: ParallelContainerBlock,
      nodeId: string | undefined,
      title: string | undefined
    ): ParallelSlot | null => {
      if (!nodeId) return null
      const existing = groupBlock.slots.find((slot) => slot.nodeId === nodeId)
      if (existing) return existing
      const slot: ParallelSlot = {
        nodeId,
        title: title || `Slot ${groupBlock.slots.length + 1}`,
        status: 'completed',
        blocks: [],
      }
      groupBlock.slots.push(slot)
      return slot
    }

    const hasParallelGroupStart = orderedSegments.some((segment) =>
      segment?.type === 'parallel_group_start' && typeof segment.group_id === 'string' && segment.group_id
    )
    const explicitParallelGroupIds = new Set(
      orderedSegments
        .filter((segment) => segment?.type === 'parallel_group_start' && typeof segment.group_id === 'string')
        .map((segment) => segment.group_id as string)
    )

    // parallel_group_start is a control-only segment stripped from persisted
    // metadata, so on RELOAD explicitParallelGroupIds is empty and production
    // group_ids are bare uuid4() strings that fail the legacy /^parallel[-_]/
    // fallback — collapsing every persisted parallel fan-out into a flat list.
    // Recover genuine parallel groups structurally: a group_id shared by >=2
    // DISTINCT node_ids is a real branch fan-out (a single sequential node never
    // spans two node_ids under one group_id), so we can re-group its branch
    // segments without depending on the stripped marker or a name prefix.
    const nodeIdsByGroupId = new Map<string, Set<string>>()
    orderedSegments.forEach((segment) => {
      const gid = typeof segment?.group_id === 'string' ? segment.group_id : ''
      const nid = typeof segment?.node_id === 'string' ? segment.node_id : ''
      if (!gid || !nid) return
      const seen = nodeIdsByGroupId.get(gid) || new Set<string>()
      seen.add(nid)
      nodeIdsByGroupId.set(gid, seen)
    })
    const derivedParallelGroupIds = new Set(
      Array.from(nodeIdsByGroupId.entries())
        .filter(([, nodeIds]) => nodeIds.size >= 2)
        .map(([gid]) => gid)
    )

    orderedSegments.forEach((seg) => {
      if (!seg || !seg.type) return
      if (isSessionCompactionSummarySegment(seg)) return

      const block = segmentToBlock(seg)
      if (!block) return

      if (block.type === 'content') {
        hasSegmentContent = true
      }

      const groupId = typeof seg.group_id === 'string' ? seg.group_id : ''
      const nodeId = typeof seg.node_id === 'string' ? seg.node_id : ''
      const isParallelScopedSegment = Boolean(
        groupId &&
        nodeId &&
        (explicitParallelGroupIds.has(groupId) ||
          derivedParallelGroupIds.has(groupId) ||
          (!hasParallelGroupStart && /^parallel[-_]/.test(groupId)))
      )

      if (isParallelScopedSegment) {
        const slotTitle = seg.node_name || seg.processor_name
        const groupBlock = ensureGroupBlock(groupId, nodeId)
        const slot = ensureSlot(groupBlock, nodeId, slotTitle)
        if (slot) {
          if (seg.isSuccess === false || seg.error) {
            slot.status = 'error'
          }
          if (block.type === 'thinking') {
            appendThinkingBlock(
              slot.blocks,
              (block as ThinkingBlock).content,
              block.timestamp,
              { startNewThinkingItem: (block as ThinkingBlock).newThinkingItem === true }
            )
          } else {
            slot.blocks.push(block)
          }
        }
      } else if (block.type === 'thinking') {
        appendThinkingBlock(
          blocks,
          (block as ThinkingBlock).content,
          block.timestamp,
          { startNewThinkingItem: (block as ThinkingBlock).newThinkingItem === true }
        )
      } else {
        blocks.push(block)
      }
    })
  }

  if (!hasSegmentContent && canonicalContentBlocks.length > 0) {
    blocks.push(...canonicalContentBlocks)
  }

  const normalizedBlocks = collapseNativeToolCallBlocks(
    collapseProcessorStartBlocks(collapseCommandRunnerBlocks(blocks))
  )
  if (normalizedBlocks.length === 0) return null
  if (hasInterruptedSegments) {
    return normalizedBlocks
  }
  return finalizeTerminalBlocks(normalizedBlocks)
}

/**
 * Convert file to base64 string
 */
export function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => {
      const result = reader.result as string
      const base64 = result.split(',')[1] // Remove data:...;base64, prefix
      resolve(base64)
    }
    reader.onerror = reject
    reader.readAsDataURL(file)
  })
}

/**
 * Convert blocks to cognitiveSegments format for persistence
 */
export function blocksToCognitiveSegments(blocks: ChatBlock[]): CognitiveSegment[] {
  const blockToSegment = (block: ChatBlock): CognitiveSegment | null => {
    if (hasRawSegment(block)) {
      return block.rawSegment
    }
    if (isThinkingBlock(block)) {
      return {
        type: 'thinking',
        text: block.content,
        timestamp: block.timestamp,
        ...(block.newThinkingItem ? { new_thinking_item: true } : {}),
      }
    }
    if (isToolCallBlock(block)) {
      return {
        type: resolveToolSegmentType(block),
        tool_name: block.toolName,
        tool_args: block.arguments,
        tool_call_id: block.callId,
        ...(block.nodeId ? { node_id: block.nodeId } : {}),
        ...(block.processorName ? { processor_name: block.processorName } : {}),
        ...(block.processorId ? { processor_id: block.processorId } : {}),
        result: block.result,
        ...buildResultProjectionSegmentFields(block.resultProjection),
        completed: block.completed,
        status: block.status,
        error: block.error,
        timestamp: block.timestamp,
        // UTCP metadata based tool config storage
        output_type: block.outputType,
        hide_tool_call: block.hideToolCall,
        saved_images: block.savedImages,
        saved_videos: block.savedVideos,
        saved_audios: block.savedAudios,
        artifact_data: block.artifactData,
        template_override: block.templateOverride,
      }
    }
    if (isContentBlock(block)) {
      return {
        type: 'content',
        text: block.content,
        annotations: block.annotations,
        timestamp: block.timestamp,
      }
    }
    if (isNativeToolCallBlock(block)) {
      // Native tool call storage (Claude web_search, OpenAI code_interpreter, etc.)
      return {
        type: resolveToolSegmentType(block),
        tool_name: block.toolName,
        provider: block.provider,
        native_tool_provider: block.nativeToolProvider,
        provider_native_tool_name: block.providerNativeToolName,
        attribution_provider: block.attributionProvider,
        usage_observability: block.usageObservability,
        tool_args: block.data,
        result: block.result,
        ...buildResultProjectionSegmentFields(block.resultProjection),
        completed: block.completed,
        status: block.status,
        tool_call_id: block.callId,
        timestamp: block.timestamp,
      }
    }
    if (isPerceptionLogBlock(block)) {
      // IntentParser: cognitive state log (persist=false so usually not saved)
      return {
        type: 'perception_log',
        content: block.content,
        cognitive_state: block.cognitiveState,
        timestamp: block.timestamp,
      }
    }
    if (isProcessorStartBlock(block)) {
      return {
        type: 'processor_start',
        ...(block.processorName ? { processor_name: block.processorName } : {}),
        ...(block.nodeId ? { node_id: block.nodeId } : {}),
        ...(typeof block.executionTime === 'number' ? { execution_time_ms: block.executionTime } : {}),
        ...(typeof block.tokens === 'number' ? { total_tokens: block.tokens } : {}),
        ...(typeof block.completed === 'boolean' ? { completed: block.completed } : {}),
        data: {
          ...(block.processorType ? { processor_type: block.processorType } : {}),
          ...(block.edgeType ? { edge_type: block.edgeType } : {}),
          ...(typeof block.step === 'number' ? { step: block.step } : {}),
          ...(typeof block.sequence === 'number' ? { sequence: block.sequence } : {}),
        },
        timestamp: block.timestamp,
      }
    }
    if (isGraphEdgeTraversalBlock(block)) {
      return {
        type: 'graph_edge_traversal',
        source: block.source,
        target: block.target,
        timestamp: block.timestamp,
      }
    }
    if (isGraphNodeUpdateBlock(block)) {
      return {
        type: 'graph_node_update',
        node_id: block.nodeId,
        status: block.status,
        timestamp: block.timestamp,
      }
    }
    if (isParallelGroupStartBlock(block)) {
      return {
        type: 'parallel_group_start',
        group_id: block.groupId,
        expected_nodes: block.expectedNodes,
        timestamp: block.timestamp,
      }
    }
    return null
  }

  const segments: CognitiveSegment[] = []
  blocks.forEach((block) => {
    if (isParallelContainerBlock(block)) {
      const groupId = block.groupId
      const slots = block.slots || []
      slots.forEach((slot) => {
        const nodeId = slot.nodeId
        const slotBlocks = slot.blocks || []
        slotBlocks.forEach((slotBlock) => {
          const segment = blockToSegment(slotBlock)
          if (!segment) return
          if (groupId) segment.group_id = groupId
          if (nodeId) segment.node_id = nodeId
          segments.push(segment)
        })
      })
      return
    }

    const segment = blockToSegment(block)
    if (segment) segments.push(segment)
  })

  return segments
}
