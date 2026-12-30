import {
  normalizeContent,
  type ChatBlock,
  type ContentValue,
  type MessageMetadata,
} from '../../utils/messageHelpers'
import type { ChatMessage } from '../types'

export const SUBSCRIPTION_HITL_EVENTS = new Set([
  'interrupt_requested',
  'awaiting_input',
  'hitl_required',
  'execution_paused',
])

export const SUBSCRIPTION_DONE_EVENTS = new Set([
  'pipeline_complete',
  'pipeline_end',
  'pipeline_interrupted',
])

export const SUBSCRIPTION_ERROR_EVENTS = new Set([
  'execution_error',
  'execution_timeout',
  'execution_rejected',
  'pipeline_error',
  'error',
])

export const SUBSCRIPTION_RESUME_EVENTS = new Set([
  'execution_resumed',
  'resume',
])

export interface AssistantMessageLike extends Pick<ChatMessage, 'result' | 'results'> {
  role?: string
  content?: ContentValue
  metadata?: MessageMetadata
  blocks?: ChatBlock[] | null
  isStreaming?: boolean
  message_id?: string
  timestamp?: string
}

function hasMeaningfulAssistantBlocks(
  blocks: ChatBlock[] | null | undefined,
  options?: { includeErrorBlocks?: boolean }
): boolean {
  if (!Array.isArray(blocks) || blocks.length === 0) return false
  const includeErrorBlocks = options?.includeErrorBlocks ?? true
  return blocks.some((block) => {
    const type = String((block as { type?: unknown })?.type || '')
    if (!type) return false
    if (type === 'error') {
      return includeErrorBlocks
    }
    if (type === 'content') {
      const text = (block as { content?: unknown })?.content
      return typeof text === 'string' ? text.trim().length > 0 : Boolean(text)
    }
    return true
  })
}


export function isCompletedProcessorStatusOnlyAssistantMessage(
  message: Partial<AssistantMessageLike> | null | undefined
): boolean {
  if (!message || message.role !== 'assistant' || Boolean(message.isStreaming)) return false
  if (normalizeContent((message.content as ContentValue) ?? '').trim().length > 0) return false

  const blocks = message.blocks
  if (!Array.isArray(blocks) || blocks.length === 0) return false

  return blocks.every((block) => {
    const processorStatus = block as {
      type?: unknown
      completed?: unknown
      interrupted?: unknown
      awaitingInput?: unknown
    }
    return processorStatus.type === 'processor_start'
      && processorStatus.completed === true
      && processorStatus.interrupted !== true
      && processorStatus.awaitingInput !== true
  })
}

const BENIGN_TRANSPORT_CLOSE_ERROR_PATTERNS = [
  /\bconnection closed by server\b/i,
  /\bexecution event stream disconnected before terminal event\b/i,
  /\bsse stream closed before terminal event\b/i,
  /\bstream closed before terminal event\b/i,
  /\bstream disconnected before terminal event\b/i,
]

export function isEmptyAssistantMessageBubble(
  message: Partial<AssistantMessageLike> | null | undefined
): boolean {
  if (!message || message.role !== 'assistant') return false
  if (message.result || message.results?.length) return false
  const normalized = normalizeContent((message.content as ContentValue) ?? '')
  if (normalized.trim().length > 0) return false
  return !hasMeaningfulAssistantBlocks((message.blocks as ChatBlock[] | null | undefined) || null)
}

export function isBenignTransportCloseError(error: unknown): boolean {
  if (!error) return false
  if ((error as { name?: unknown })?.name === 'AbortError') return false

  const message =
    typeof error === 'string'
      ? error
      : typeof (error as { message?: unknown })?.message === 'string'
        ? (error as { message: string }).message
        : ''
  const normalized = message.trim()
  if (!normalized) return false

  return BENIGN_TRANSPORT_CLOSE_ERROR_PATTERNS.some((pattern) => pattern.test(normalized))
}

function hasMeaningfulAssistantCompletionBlocks(
  blocks: ChatBlock[] | null | undefined
): boolean {
  if (!Array.isArray(blocks) || blocks.length === 0) return false
  return blocks.some((block) => {
    if (block?.type !== 'content') return false
    const text = (block as { content?: unknown })?.content
    return typeof text === 'string' ? text.trim().length > 0 : Boolean(text)
  })
}

function findLatestAssistantMessage(
  messages: Array<Partial<AssistantMessageLike> | null | undefined>
): Partial<AssistantMessageLike> | null {
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const candidate = messages[index]
    if (candidate?.role === 'assistant') {
      return candidate
    }
  }
  return null
}

export function hasAssistantTranscriptEvidence(
  params: {
    messages?: Array<Partial<AssistantMessageLike> | null | undefined> | null
    streamedContent?: ContentValue | null | undefined
    blocks?: ChatBlock[] | null | undefined
  } | null | undefined
): boolean {
  if (!params) return false

  const normalizedStreamedContent = normalizeContent((params.streamedContent as ContentValue) ?? '')
  if (normalizedStreamedContent.trim().length > 0) return true

  if (hasMeaningfulAssistantBlocks(params.blocks)) return true

  const latestAssistantMessage = findLatestAssistantMessage(params.messages || [])
  if (!latestAssistantMessage) return false

  const normalizedContent = normalizeContent(
    (latestAssistantMessage.content as ContentValue) ?? ''
  )
  if (normalizedContent.trim().length > 0) return true
  return hasMeaningfulAssistantBlocks(
    latestAssistantMessage.blocks as ChatBlock[] | null | undefined
  )
}

export function hasCompletionSafeAssistantOutput(
  params: {
    messages?: Array<Partial<AssistantMessageLike> | null | undefined> | null
    streamedContent?: ContentValue | null | undefined
    blocks?: ChatBlock[] | null | undefined
    terminalEventReceived?: boolean
  } | null | undefined
): boolean {
  if (!params) return false

  const normalizedStreamedContent = normalizeContent((params.streamedContent as ContentValue) ?? '')
  if (normalizedStreamedContent.trim().length > 0) return true

  if (params.terminalEventReceived) {
    return true
  }

  if (hasMeaningfulAssistantCompletionBlocks(params.blocks)) {
    return true
  }

  const latestAssistantMessage = findLatestAssistantMessage(params.messages || [])
  if (!latestAssistantMessage) return false

  const normalizedContent = normalizeContent(
    (latestAssistantMessage.content as ContentValue) ?? ''
  )
  if (normalizedContent.trim().length > 0) return true
  return hasMeaningfulAssistantCompletionBlocks(
    latestAssistantMessage.blocks as ChatBlock[] | null | undefined
  )
}
