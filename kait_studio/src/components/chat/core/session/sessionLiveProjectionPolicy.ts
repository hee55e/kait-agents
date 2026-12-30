import type { ChatSubscription } from '../../../../stores/chatStore'

export interface SessionLiveProjectionPolicyParams {
  sessionKey?: string | null
  resolvedSessionKey?: string | null
  subscriptions?: Record<string, Partial<ChatSubscription> | null | undefined>
  messages?: Array<{
    role?: unknown
    isStreaming?: unknown
    [key: string]: unknown
  } | null | undefined>
  hasAbortController?: boolean
  hasExecutionId?: boolean
  isLoading?: boolean
  streamingPhase?: string | null
  hasBufferedStreamProjection?: boolean
  hasVisibleHitl?: boolean
}

function normalizeText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function normalizeStatus(value: unknown): string {
  return normalizeText(value).toLowerCase()
}

function collectSessionIdentities(
  sessionKey?: string | null,
  resolvedSessionKey?: string | null,
): Set<string> {
  return new Set([
    normalizeText(sessionKey),
    normalizeText(resolvedSessionKey),
  ].filter(Boolean))
}

function findMatchingSubscription(
  subscriptions: Record<string, Partial<ChatSubscription> | null | undefined>,
  identities: Set<string>,
): Partial<ChatSubscription> | null {
  if (identities.size === 0) return null

  for (const [recordKey, subscription] of Object.entries(subscriptions)) {
    if (!subscription) continue
    const candidates = [
      normalizeText(recordKey),
      normalizeText(subscription.sessionKey),
      normalizeText(subscription.sessionId),
    ]
    if (candidates.some((candidate) => candidate && identities.has(candidate))) {
      return subscription
    }
  }
  return null
}

function isLiveSubscription(subscription: Partial<ChatSubscription> | null): boolean {
  if (!subscription) return false
  const status = normalizeStatus(subscription.status)
  const executionStatus = normalizeStatus(subscription.executionStatus)
  const deliveryStatus = normalizeStatus(subscription.deliveryStatus)
  return (
    status === 'streaming' ||
    status === 'pending' ||
    status === 'hitl' ||
    executionStatus === 'queued' ||
    executionStatus === 'streaming' ||
    executionStatus === 'hitl' ||
    deliveryStatus === 'pending'
  )
}

function hasLocalStreamingAssistant(
  messages: Array<{
    role?: unknown
    isStreaming?: unknown
    [key: string]: unknown
  } | null | undefined>,
): boolean {
  return messages.some((message) => (
    message?.role === 'assistant' && Boolean(message.isStreaming)
  ))
}


function hasUncommittedFinalizingAssistant(
  messages: Array<{
    role?: unknown
    metadata?: unknown
    [key: string]: unknown
  } | null | undefined>,
): boolean {
  return messages.some((message) => {
    if (message?.role !== 'assistant') return false
    const metadata = message.metadata
    if (!metadata || typeof metadata !== 'object' || Array.isArray(metadata)) return false
    const projection = (metadata as {
      current_turn_projection?: { state?: unknown; committed?: unknown }
    }).current_turn_projection
    return projection?.state === 'finalizing' && projection.committed !== true
  })
}

/**
 * Returns whether durable history must preserve the session's in-memory live turn.
 *
 * This is intentionally broader than "a local stream controller is attached".
 * A session can stay live while the user views another session, leaving its
 * subscription and per-session projection buckets as the only current owner.
 */
export function shouldPreserveSessionLiveProjection({
  sessionKey,
  resolvedSessionKey,
  subscriptions = {},
  messages = [],
  hasAbortController = false,
  hasExecutionId = false,
  isLoading = false,
  streamingPhase,
  hasBufferedStreamProjection = false,
  hasVisibleHitl = false,
}: SessionLiveProjectionPolicyParams): boolean {
  const identities = collectSessionIdentities(sessionKey, resolvedSessionKey)
  const subscription = findMatchingSubscription(subscriptions, identities)
  const normalizedPhase = normalizeStatus(streamingPhase)

  return (
    hasAbortController ||
    hasExecutionId ||
    isLoading ||
    hasLocalStreamingAssistant(messages) ||

    hasUncommittedFinalizingAssistant(messages) ||
    isLiveSubscription(subscription) ||
    Boolean(normalizedPhase && normalizedPhase !== 'idle') ||
    hasBufferedStreamProjection ||
    hasVisibleHitl
  )
}
