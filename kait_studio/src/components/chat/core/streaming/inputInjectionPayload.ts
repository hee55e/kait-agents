import { stableComparablePayloadSignature } from '../../../../utils/chatComparablePayload'
import type { ChatMessage, PendingMessagePayload, SSEEventData } from '../types'

// Shared by the queue drain and stream finalizer. The store retains the exact
// queued object while the request owns it; the finalizer must not replay it.
export const inFlightSteeringQueueItems = new WeakSet<object>()

export function getSteeringAttemptId(metadata: unknown): string | undefined {
  if (!metadata || typeof metadata !== 'object') return undefined
  const value = (metadata as Record<string, unknown>).input_injection_id
  return typeof value === 'string' && value ? value : undefined
}
export type RuntimePendingInputInjectionEntry = {
  userMessage: unknown
  metadata?: ChatMessage['metadata']
  comparableContent: string
}

export function toComparableMessageContent(value: unknown): string {
  return stableComparablePayloadSignature(value)
}

export function normalizeMessageMetadata(value: unknown): ChatMessage['metadata'] | undefined {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return undefined
  return value as ChatMessage['metadata']
}

export function toComparableUserInputSignature(
  userMessage: unknown,
  metadata?: ChatMessage['metadata']
): string {
  const comparableContent = toComparableMessageContent(userMessage)
  if (comparableContent.length > 0) return comparableContent

  const segments = metadata && typeof metadata === 'object'
    ? (metadata as Record<string, unknown>).user_input_segments
    : undefined
  return toComparableMessageContent(segments)
}

export function extractInjectedUserMessage(data: SSEEventData | null | undefined): unknown {
  if (!data || typeof data !== 'object' || Array.isArray(data)) return ''
  const payload = data as Record<string, unknown>
  if (payload.user_message !== undefined && payload.user_message !== null) {
    return payload.user_message
  }
  const text = payload.text
  return typeof text === 'string' ? text : ''
}

export function extractInjectedUserMetadata(data: unknown): ChatMessage['metadata'] | undefined {
  if (!data || typeof data !== 'object' || Array.isArray(data)) return undefined
  return normalizeMessageMetadata((data as Record<string, unknown>).metadata)
}

export function extractPendingPayloadMessage(payload: PendingMessagePayload | null | undefined): unknown {
  if (!payload || typeof payload !== 'object') return ''
  if (payload.messagePayload !== undefined && payload.messagePayload !== null) {
    return payload.messagePayload
  }
  const rawPayload = payload as unknown as Record<string, unknown>
  if (rawPayload.content !== undefined && rawPayload.content !== null) {
    return rawPayload.content
  }
  return ''
}

export function extractPendingPayloadMetadata(
  payload: PendingMessagePayload | null | undefined
): ChatMessage['metadata'] | undefined {
  if (!payload || typeof payload !== 'object') return undefined
  return normalizeMessageMetadata(payload.metadata)
}

export function hasPendingOrUnansweredUserTurn(
  messages: Array<Partial<ChatMessage> | null | undefined>,
  comparableContent: string
): boolean {
  if (!comparableContent) return false

  let hasLaterAssistant = false
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const candidate = messages[index]
    if (candidate?.role === 'assistant') {
      hasLaterAssistant = true
      continue
    }
    if (candidate?.role !== 'user') continue

    const comparableCandidateContent = toComparableUserInputSignature(
      candidate?.content,
      candidate?.metadata
    )
    if (comparableCandidateContent !== comparableContent) continue

    if (
      candidate.pendingInputState === 'queued'
      || candidate.pendingInputState === 'accepted'
      || candidate.pendingInputState === 'submitting'
    ) {
      return true
    }
    if (!hasLaterAssistant) {
      return true
    }
  }

  return false
}

export function extractRuntimePendingInputInjectionEntries(
  rawPendingInputInjections: unknown
): RuntimePendingInputInjectionEntry[] {
  if (!Array.isArray(rawPendingInputInjections)) return []

  return rawPendingInputInjections
    .map((entry) => {
      if (!entry || typeof entry !== 'object' || Array.isArray(entry)) return null
      const userMessage = extractInjectedUserMessage(entry as Record<string, unknown>)
      const metadata = extractInjectedUserMetadata(entry)
      return {
        userMessage,
        metadata,
        comparableContent: toComparableUserInputSignature(userMessage, metadata),
      }
    })
    .filter((entry) => entry !== null) as RuntimePendingInputInjectionEntry[]
}
