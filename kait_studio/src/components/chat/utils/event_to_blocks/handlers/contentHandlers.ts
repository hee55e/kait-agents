import type {
  ChatBlock,
  ContentBlock,
  ErrorBlock,
  PerceptionLogBlock,
  ThinkingBlock,
  VisualBlock,
} from '../../messageHelpers'
import type { EventContext, MutableProcessState } from '../context'
import {
  extractImageUrlFromData,
  hasImageMarkdownBlock,
  hasToolMediaUrl,
  imageMarkdown,
  isImageMarkdownContent,
} from '../media'
import { findParallelContainer, updateParallelSlot } from '../parallel'
import { mergeThinkingText, normalizeSnapshotShapedThinkingChunk } from '../../thinkingMerger'
import type { ArtifactData, VisualBlockData } from '../types'

const TOKEN_EVENTS = new Set(['llm_token', 'content_chunk', 'intermediate_token'])
const ERROR_EVENTS = new Set([
  'error',
  'execution_error',
  'pipeline_error',
  'processor_error',
  'node_error',
  'subgraph_error',
  'script_syntax_error',
  'script_execution_error',
])

export function handleContentEvent(context: EventContext, state: MutableProcessState): boolean {
  switch (context.eventType) {
    case 'thinking':
      applyThinking(context, state)
      return true
    case 'llm_token':
    case 'content_chunk':
    case 'intermediate_token':
      applyToken(context, state)
      return true
    case 'final_chunk':
      applyFinalChunk(context, state)
      return true
    case 'image_generation':
      applyImageGeneration(context, state)
      return true
    case 'visual_block':
      applyVisualBlock(context, state)
      return true
    case 'viewport_artifact':
    case 'viewport_artifact_update':
      applyViewportArtifact(context, state)
      return true
    case 'perception_log':
      applyPerceptionLog(context, state)
      return true
    case 'error':
    case 'execution_error':
    case 'pipeline_error':
    case 'processor_error':
    case 'node_error':
    case 'subgraph_error':
    case 'script_syntax_error':
    case 'script_execution_error':
      applyError(context, state)
      return true
    default:
      return false
  }
}

function applyThinking(context: EventContext, state: MutableProcessState): void {
  state.status = 'thinking'
  // Thinking arrives as incremental deltas whose whitespace is provider-owned
  // ("The", " user", " wants" / trailing spaces before the next word).
  // Normalizing each delta trims that whitespace and gluing follows
  // ("Theuserwants..."), so deltas append verbatim. Only snapshot-shaped
  // payloads (replayed multi-section phases in one chunk) are normalized;
  // cross-chunk echo dedupe stays inside mergeThinkingText.
  const rawThinking = typeof context.data?.content === 'string'
    ? context.data.content
    : ''
  const isThinkingDelta = context.data?.thinking_delta === true
  const startsNewThinkingItem = context.data?.new_thinking_item === true
  const incomingThinking = isThinkingDelta
    ? rawThinking
    : normalizeSnapshotShapedThinkingChunk(rawThinking)
  if (!incomingThinking) return

  const thinkingBlock: ThinkingBlock = {
    type: 'thinking',
    content: incomingThinking,
    timestamp: new Date().toISOString(),
    ...(startsNewThinkingItem ? { newThinkingItem: true } : {}),
    ...(typeof context.data?.step === 'number' ? { step: context.data.step } : {}),
    ...(typeof context.data?.processor_name === 'string'
      ? { processorName: context.data.processor_name }
      : {}),
    ...(typeof context.data?.provider === 'string' ? { provider: context.data.provider } : {}),
  }
  if (context.isParallelEvent && context.groupId && context.nodeId) {
    state.blocks = updateParallelSlot(
      state.blocks,
      context.groupId,
      context.nodeId,
      context.nodeName,
      thinkingBlock,
      undefined,
      {
        appendThinkingDelta: isThinkingDelta,
        startNewThinkingItem: startsNewThinkingItem,
      }
    )
    return
  }

  const lastBlock = state.blocks[state.blocks.length - 1]
  if (lastBlock?.type === 'thinking') {
    const before = (lastBlock as ThinkingBlock).content || ''
    if (startsNewThinkingItem) {
      if (before === incomingThinking && (lastBlock as ThinkingBlock).newThinkingItem) return
      state.blocks.push(thinkingBlock)
      return
    }
    if (!isThinkingDelta && incomingThinking === before) return
    const merged = isThinkingDelta
      ? `${before}${incomingThinking}`
      : mergeThinkingText(before, incomingThinking)
    if (merged === before) return
    state.blocks = [
      ...state.blocks.slice(0, -1),
      {
        ...(lastBlock as ThinkingBlock),
        content: merged,
      },
    ]
    return
  }
  state.blocks.push(thinkingBlock)
}

function applyToken(context: EventContext, state: MutableProcessState): void {
  if (!context.eventType || !TOKEN_EVENTS.has(context.eventType)) return
  const tokenContent = context.data?.content || context.data?.delta?.text || context.data?.token || ''
  const maybeImageUrl = extractImageUrlFromData(context.data)
  state.status = 'generating'

  if (tokenContent) {
    appendContent(context, state, tokenContent)
    return
  }

  if (
    maybeImageUrl &&
    !hasImageMarkdownBlock(state.blocks, maybeImageUrl) &&
    !hasToolMediaUrl(state.blocks, maybeImageUrl)
  ) {
    appendContent(context, state, imageMarkdown(maybeImageUrl))
  }
}

function applyFinalChunk(context: EventContext, state: MutableProcessState): void {
  const finalContent = context.data?.delta?.text || context.data?.content || ''
  if (!finalContent) return

  if (context.isParallelEvent && context.groupId && context.nodeId) {
    const isGraphTerminal = context.data?.is_graph_terminal ?? context.data?.is_terminal
    const container = findParallelContainer(state.blocks, context.groupId)?.container
    const slot = container?.slots.find((candidate) => candidate.nodeId === context.nodeId)
    const currentContent = (slot?.blocks || [])
      .filter((block) => block.type === 'content')
      .map((block) => String((block as ContentBlock).content || ''))
      .join('')
    const suffix = currentContent
      ? finalContent.startsWith(currentContent)
        ? finalContent.slice(currentContent.length)
        : ''
      : finalContent
    if (!suffix) return
    state.blocks = updateParallelSlot(
      state.blocks,
      context.groupId,
      context.nodeId,
      context.nodeName,
      createContentBlock(suffix),
      isGraphTerminal
    )
    return
  }

  const currentContent = state.blocks
    .filter((block) => block.type === 'content')
    .map((block) => String((block as ContentBlock).content || ''))
    .join('')
  const suffix = currentContent
    ? finalContent.startsWith(currentContent)
      ? finalContent.slice(currentContent.length)
      : ''
    : finalContent
  if (!suffix) return

  // `final_chunk` is a cumulative fallback snapshot. Typed text deltas keep
  // ordering authority; only a clean missing suffix may be projected.
  appendContent(context, state, suffix)
}

function applyImageGeneration(context: EventContext, state: MutableProcessState): void {
  const imageUrl = extractImageUrlFromData(context.data)
  if (!imageUrl || hasImageMarkdownBlock(state.blocks, imageUrl) || hasToolMediaUrl(state.blocks, imageUrl)) {
    return
  }
  state.status = 'generating'
  appendContent(context, state, imageMarkdown(imageUrl))
}

function applyVisualBlock(context: EventContext, state: MutableProcessState): void {
  const visualBlock = normalizeVisualBlockData(context.data?.visual_block || context.data)
  const newVisual: VisualBlock = {
    type: 'visual_block',
    component: visualBlock.component || visualBlock.type || '',
    data: visualBlock.data ?? visualBlock,
    title: visualBlock.title,
    viewportId: visualBlock.viewport_id,
    toolCallId: context.data?.tool_call_id,
    timestamp: new Date().toISOString(),
  }
  if (context.isParallelEvent && context.groupId && context.nodeId) {
    state.blocks = updateParallelSlot(
      state.blocks,
      context.groupId,
      context.nodeId,
      context.nodeName,
      newVisual
    )
  } else {
    state.blocks.push(newVisual)
  }
  state.meta = { visualBlock }
}

function applyViewportArtifact(context: EventContext, state: MutableProcessState): void {
  const artifactData = normalizeArtifactData(context.data?.artifact || context.data)
  const newArtifact: VisualBlock = {
    type: 'visual_block',
    component: 'artifact',
    data: artifactData,
    title: artifactData.title || 'Artifact',
    viewportId: artifactData.viewport_id,
    timestamp: new Date().toISOString(),
  }

  if (context.isParallelEvent && context.groupId && context.nodeId) {
    state.blocks = updateParallelSlot(
      state.blocks,
      context.groupId,
      context.nodeId,
      context.nodeName,
      newArtifact
    )
  } else {
    state.blocks.push(newArtifact)
  }

  state.meta = {
    artifact: artifactData,
    isUpdate: context.eventType === 'viewport_artifact_update',
  }
}

function normalizeVisualBlockData(value: unknown): VisualBlockData {
  if (!value || typeof value !== 'object') return {}
  const record = value as Record<string, unknown>
  return {
    component: typeof record.component === 'string' ? record.component : undefined,
    type: typeof record.type === 'string' ? record.type : undefined,
    data: record.data,
    title: typeof record.title === 'string' ? record.title : undefined,
    viewport_id:
      typeof record.viewport_id === 'string' ? record.viewport_id : undefined,
  }
}

function normalizeArtifactData(value: unknown): ArtifactData {
  if (!value || typeof value !== 'object') return {}
  const record = value as Record<string, unknown>
  const normalized: ArtifactData = {}
  if (typeof record.title === 'string') normalized.title = record.title
  if (typeof record.viewport_id === 'string') normalized.viewport_id = record.viewport_id
  Object.assign(normalized, record)
  return normalized
}

function applyPerceptionLog(context: EventContext, state: MutableProcessState): void {
  const perceptionBlock: PerceptionLogBlock = {
    type: 'perception_log',
    content: context.data?.content,
    cognitiveState: context.data?.cognitive_state,
    step: context.data?.step,
    processorName: context.data?.processor_name,
    timestamp: new Date().toISOString(),
  }
  if (context.isParallelEvent && context.groupId && context.nodeId) {
    state.blocks = updateParallelSlot(
      state.blocks,
      context.groupId,
      context.nodeId,
      context.nodeName,
      perceptionBlock
    )
    return
  }
  state.blocks.push(perceptionBlock)
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value)
}

function normalizeErrorText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function buildStructuredErrorDetails(
  error: Record<string, unknown> | null
): Record<string, unknown> | undefined {
  if (!error) return undefined
  const details = Object.fromEntries(
    Object.entries(error).filter(([key, value]) => (
      !['message', 'error', 'detail', 'traceback', 'error_traceback', 'stack'].includes(key) &&
      value !== undefined
    ))
  )
  return Object.keys(details).length > 0 ? details : undefined
}

function isGenericErrorInterruptionBlock(block: ChatBlock): boolean {
  if (block.type !== 'api_response') return false
  const record = block as unknown as Record<string, unknown>
  if (record.variant !== 'pipeline_interrupted') return false
  const result = isRecord(record.result) ? record.result : null
  const reason = normalizeErrorText(record.reason || result?.reason).toLowerCase()
  return reason === 'error'
}

function applyError(context: EventContext, state: MutableProcessState): void {
  if (!context.eventType || !ERROR_EVENTS.has(context.eventType)) return
  state.status = 'error'
  const rawError = context.data?.error
  const structuredError = isRecord(rawError) ? rawError : null
  const errorMessage =
    normalizeErrorText(structuredError?.message) ||
    normalizeErrorText(structuredError?.error) ||
    normalizeErrorText(structuredError?.detail) ||
    normalizeErrorText(rawError) ||
    normalizeErrorText(context.data?.message) ||
    'Unknown error'
  const errorType =
    normalizeErrorText(context.data?.error_type) ||
    normalizeErrorText(structuredError?.error_type) ||
    normalizeErrorText(structuredError?.code) ||
    normalizeErrorText(structuredError?.error_code) ||
    normalizeErrorText(structuredError?.provider_error_code) ||
    normalizeErrorText(structuredError?.reason) ||
    undefined
  const details = buildStructuredErrorDetails(structuredError)
  state.meta = { error: errorMessage }
  const errorBlock: ErrorBlock = {
    type: 'error',
    content: errorMessage,
    errorType,
    traceback: context.data?.traceback,
    ...(details ? { details } : {}),
    timestamp: new Date().toISOString(),
  }
  if (context.isParallelEvent && context.groupId && context.nodeId) {
    state.blocks = updateParallelSlot(
      state.blocks,
      context.groupId,
      context.nodeId,
      context.nodeName,
      errorBlock,
      true
    )
    return
  }

  state.blocks = state.blocks.filter((block) => !isGenericErrorInterruptionBlock(block))
  const matchingErrorIndex = state.blocks.findIndex((block) => (
    block.type === 'error' &&
    normalizeErrorText((block as ErrorBlock).content) === errorMessage
  ))
  if (matchingErrorIndex >= 0) {
    const existingError = state.blocks[matchingErrorIndex] as ErrorBlock
    state.blocks[matchingErrorIndex] = {
      ...existingError,
      ...errorBlock,
      errorType: errorBlock.errorType || existingError.errorType,
      details: errorBlock.details || existingError.details,
      timestamp: existingError.timestamp || errorBlock.timestamp,
    }
    return
  }
  state.blocks.push(errorBlock)
}

function appendContent(context: EventContext, state: MutableProcessState, content: string): void {
  const contentBlock = createContentBlock(content)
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
    { ...(lastBlock as ContentBlock), content: `${before}${content}` },
  ]
}

function createContentBlock(content: string): ContentBlock {
  return {
    type: 'content',
    content,
    timestamp: new Date().toISOString(),
  }
}
