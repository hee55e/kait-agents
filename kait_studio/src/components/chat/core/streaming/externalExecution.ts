import type { StreamTranscriptOwner } from './externalTranscriptOwner'
import { isSyntheticSubscriptionSessionKey } from '../session/sessionKeyIdentity'

export const EXTERNAL_EXECUTION_STREAM_SOURCES = new Set(['trigger', 'delegation'])
export const EXTERNAL_EXECUTION_STREAM_ACTIVE_STATUSES = new Set(['queued', 'streaming'])

export interface ExternalExecutionSubscription {
  sessionKey?: string
  sessionId?: string | null
  aiInstanceId?: string
  aiName?: string
  profileImageUrl?: string | null
  source?: string
  status?: string
  executionStatus?: string
  executionId?: string
  ticketId?: string
  eventsUrl?: string | null
  transcriptOwner?: StreamTranscriptOwner
}

export interface ExternalExecutionTarget {
  source: 'trigger' | 'delegation' | 'chat'
  sessionKey: string
  sessionId: string | null
  aiInstanceId: string
  aiName?: string
  profileImageUrl?: string | null
  executionId: string
  executionStatus: string
  eventsUrl: string | null
  transcriptOwner?: StreamTranscriptOwner
}

function normalizeText(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const normalized = value.trim()
  return normalized.length > 0 ? normalized : null
}

function normalizeLowerText(value: unknown): string {
  return (normalizeText(value) || '').toLowerCase()
}

export function resolveExternalExecutionId(
  subscription: ExternalExecutionSubscription | null | undefined
): string | null {
  if (!subscription) return null
  return normalizeText(subscription.executionId) ?? normalizeText(subscription.ticketId)
}

export function resolveExternalExecutionStatus(
  subscription: ExternalExecutionSubscription | null | undefined
): string {
  if (!subscription) return ''
  return normalizeLowerText(subscription.executionStatus) || normalizeLowerText(subscription.status)
}

export function isExternalExecutionSource(source: unknown): source is 'trigger' | 'delegation' {
  return EXTERNAL_EXECUTION_STREAM_SOURCES.has(normalizeLowerText(source))
}

interface ResolveActiveExternalExecutionTargetParams {
  activeSessionKey: string
  activeSessionId?: string | null
  chatSubscriptions: Record<string, ExternalExecutionSubscription> | undefined
  resolveSessionKey: (sessionKey: string) => string
}

interface ExternalExecutionSubscriptionCandidate {
  subscriptionKey: string
  subscription: ExternalExecutionSubscription
  matchedBySessionId: boolean
}

function collectActiveExternalExecutionCandidates({
  activeSessionKey,
  activeSessionId,
  chatSubscriptions,
}: Pick<
  ResolveActiveExternalExecutionTargetParams,
  'activeSessionKey' | 'activeSessionId' | 'chatSubscriptions'
>): ExternalExecutionSubscriptionCandidate[] {
  if (!chatSubscriptions) return []
  const candidates: ExternalExecutionSubscriptionCandidate[] = []
  const seen = new Set<string>()
  const activeKey = normalizeText(activeSessionKey)
  const activeId = normalizeText(activeSessionId)

  const push = (
    subscriptionKey: string | null | undefined,
    matchedBySessionId: boolean
  ): void => {
    const key = normalizeText(subscriptionKey)
    if (!key || seen.has(key)) return
    const subscription = chatSubscriptions[key]
    if (!subscription) return
    seen.add(key)
    candidates.push({ subscriptionKey: key, subscription, matchedBySessionId })
  }

  push(activeKey, false)
  if (activeId && activeId !== activeKey) {
    push(activeId, false)
  }

  Object.entries(chatSubscriptions).forEach(([subscriptionKey, subscription]) => {
    const subscriptionSessionId = normalizeText(subscription?.sessionId)
    if (!subscriptionSessionId) return
    if (subscriptionSessionId === activeKey || subscriptionSessionId === activeId) {
      push(subscriptionKey, true)
    }
  })

  return candidates
}

function resolveExternalExecutionTargetSessionKey({
  activeSessionKey,
  activeSessionId,
  subscriptionKey,
  subscription,
  matchedBySessionId,
}: {
  activeSessionKey: string
  activeSessionId?: string | null
  subscriptionKey: string
  subscription: ExternalExecutionSubscription
  matchedBySessionId: boolean
}): string {
  const activeKey = normalizeText(activeSessionKey)
  const activeId = normalizeText(activeSessionId)
  const subscriptionSessionId = normalizeText(subscription.sessionId)
  const subscriptionSessionKey = normalizeText(subscription.sessionKey) || subscriptionKey
  const subscriptionKeyIsSynthetic =
    isSyntheticSubscriptionSessionKey(subscriptionKey) ||
    isSyntheticSubscriptionSessionKey(subscriptionSessionKey)

  if (
    subscriptionSessionId &&
    (
      matchedBySessionId ||
      subscriptionKeyIsSynthetic ||
      activeKey === subscriptionSessionId ||
      activeId === subscriptionSessionId
    )
  ) {
    return subscriptionSessionId
  }

  return subscriptionSessionKey
}

function resolveExternalExecutionTranscriptOwner({
  source,
  subscriptionTranscriptOwner,
  subscriptionKey,
  targetSessionKey,
  subscriptionSessionId,
  matchedBySessionId,
}: {
  source: 'trigger' | 'delegation'
  subscriptionTranscriptOwner?: string | null
  subscriptionKey: string
  targetSessionKey: string
  subscriptionSessionId: string | null
  matchedBySessionId: boolean
}): StreamTranscriptOwner {
  if (subscriptionTranscriptOwner === 'chat' || subscriptionTranscriptOwner === 'activity') {
    return subscriptionTranscriptOwner
  }
  if (subscriptionSessionId && targetSessionKey === subscriptionSessionId) {
    if (source === 'trigger') return 'chat'
    if (matchedBySessionId || isSyntheticSubscriptionSessionKey(subscriptionKey)) {
      return 'chat'
    }
  }
  return 'activity'
}

export function resolveActiveExternalExecutionTarget({
  activeSessionKey,
  activeSessionId,
  chatSubscriptions,
  resolveSessionKey,
}: ResolveActiveExternalExecutionTargetParams): ExternalExecutionTarget | null {
  const activeKey = normalizeText(activeSessionKey)
  if (!activeKey || !chatSubscriptions) return null

  const candidates = collectActiveExternalExecutionCandidates({
    activeSessionKey: activeKey,
    activeSessionId,
    chatSubscriptions,
  })

  for (const candidate of candidates) {
    const { subscription, subscriptionKey, matchedBySessionId } = candidate
    const sourceRaw = normalizeLowerText(subscription.source)
    if (!isExternalExecutionSource(sourceRaw)) continue

    const executionStatus = resolveExternalExecutionStatus(subscription)
    if (!EXTERNAL_EXECUTION_STREAM_ACTIVE_STATUSES.has(executionStatus)) continue

    const executionId = resolveExternalExecutionId(subscription)
    if (!executionId) continue

    const aiInstanceId = normalizeText(subscription.aiInstanceId)
    if (!aiInstanceId) continue

    const targetSessionKey = resolveExternalExecutionTargetSessionKey({
      activeSessionKey: activeKey,
      activeSessionId,
      subscriptionKey,
      subscription,
      matchedBySessionId,
    })
    const resolvedSessionKey = resolveSessionKey(targetSessionKey)
    const sessionKey = normalizeText(resolvedSessionKey)
    if (!sessionKey) continue

    const sessionId = normalizeText(subscription.sessionId)
    return {
      source: sourceRaw,
      sessionKey,
      sessionId,
      aiInstanceId,
      aiName: normalizeText(subscription.aiName) || undefined,
      profileImageUrl: normalizeText(subscription.profileImageUrl) || null,
      executionId,
      executionStatus,
      eventsUrl: normalizeText(subscription.eventsUrl),
      transcriptOwner: resolveExternalExecutionTranscriptOwner({
        source: sourceRaw,
        subscriptionTranscriptOwner: normalizeText(subscription.transcriptOwner),
        subscriptionKey,
        targetSessionKey: sessionKey,
        subscriptionSessionId: sessionId,
        matchedBySessionId,
      }),
    }
  }

  return null
}
