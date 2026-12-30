import type { Session } from '../types'
import {
  isDraftSessionKey,
  isHydratableSessionHistoryKey,
  isSyntheticSubscriptionSessionKey,
} from './sessionKeyIdentity'

export type SessionSelectionSubscription = {
  sessionKey?: string | null
  sessionId?: string | null
  aiInstanceId?: string | null
}

export type SessionSelectionSnapshot = {
  activeSessionKey?: string | null
  sessionId?: string | null
  chatSubscriptions?: Record<string, SessionSelectionSubscription | undefined>
}

export interface SessionSelectionCacheEntry {
  sessionKey?: string | null
  sessionId?: string | null
}

export interface SendSessionTargetPolicyParams {
  aiId?: string | null
  sessionKey?: string | null
  sessionId?: string | null
  fallbackSessionKey?: string | null
  aiMismatch?: boolean
  isScopedRuntime?: boolean
  chatSubscriptions?: Record<string, SessionSelectionSubscription | undefined>
  previousAiInstanceId?: string | null
  sessionSummaries?: readonly Session[]
  aiSessionCacheEntries?: Iterable<readonly [string, SessionSelectionCacheEntry | null | undefined]>
}

export type SendSessionTargetPolicyDecision =
  | {
      action: 'use-current'
      target: {
        sessionKey: string
        sessionId: string | null
      }
    }
  | {
      action: 'reset-draft'
      targetAiInstanceId: string
    }

function normalizeText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function normalizeSessionIdText(value: unknown): string | null {
  const normalized = normalizeText(value)
  return normalized.length > 0 ? normalized : null
}

export function isSameSessionSelection(
  left: { sessionKey?: string | null; sessionId?: string | null },
  right: { sessionKey?: string | null; sessionId?: string | null }
): boolean {
  const leftIdentities = new Set([
    normalizeText(left.sessionKey),
    normalizeText(left.sessionId),
  ].filter(Boolean))
  if (leftIdentities.size === 0) return false

  return [normalizeText(right.sessionKey), normalizeText(right.sessionId)]
    .filter(Boolean)
    .some((identity) => leftIdentities.has(identity))
}

export function resolvePinnedSessionSelection(
  snapshot: SessionSelectionSnapshot,
  aiInstanceId: string
): { sessionKey: string; sessionId: string | null } | null {
  const subscriptions = snapshot.chatSubscriptions || {}
  const activeKeyRaw = typeof snapshot.activeSessionKey === 'string'
    ? snapshot.activeSessionKey
    : ''
  const activeSessionKey = activeKeyRaw.trim()

  const activeSubscription = activeSessionKey ? subscriptions[activeSessionKey] : undefined
  if (activeSubscription?.aiInstanceId === aiInstanceId) {
    const sessionIdFromSubscription = normalizeSessionIdText(activeSubscription.sessionId)
    const sessionIdFromSnapshot = normalizeSessionIdText(snapshot.sessionId)
    const pinnedSessionId = sessionIdFromSubscription ?? (
      isDraftSessionKey(activeSessionKey) ||
      activeSessionKey === 'default' ||
      isSyntheticSubscriptionSessionKey(activeSessionKey)
        ? null
        : sessionIdFromSnapshot
    )
    return {
      sessionKey: activeSessionKey,
      sessionId: pinnedSessionId,
    }
  }

  const currentSessionId = normalizeSessionIdText(snapshot.sessionId)
  if (!currentSessionId) return null

  const matchedSubscription = Object.values(subscriptions).find((subscription) => {
    const subscriptionAiId = typeof subscription?.aiInstanceId === 'string'
      ? subscription.aiInstanceId.trim()
      : ''
    const subscriptionSessionId = normalizeSessionIdText(subscription?.sessionId)
    return subscriptionAiId === aiInstanceId && subscriptionSessionId === currentSessionId
  })

  if (!matchedSubscription) return null
  const matchedKey = normalizeSessionIdText(matchedSubscription.sessionKey) || currentSessionId
  return {
    sessionKey: matchedKey,
    sessionId: currentSessionId,
  }
}

export function doesSessionSelectionBelongToAI(
  snapshot: SessionSelectionSnapshot,
  aiInstanceId?: string | null
): boolean {
  const normalizedAiInstanceId = typeof aiInstanceId === 'string' ? aiInstanceId.trim() : ''
  if (!normalizedAiInstanceId) return true

  const subscriptions = snapshot.chatSubscriptions || {}
  const activeSessionKey = typeof snapshot.activeSessionKey === 'string'
    ? snapshot.activeSessionKey.trim()
    : ''
  const currentSessionId = normalizeSessionIdText(snapshot.sessionId)

  if (!activeSessionKey && !currentSessionId) return true

  const activeSubscription = activeSessionKey ? subscriptions[activeSessionKey] : undefined
  const activeSubscriptionAiId = typeof activeSubscription?.aiInstanceId === 'string'
    ? activeSubscription.aiInstanceId.trim()
    : ''
  if (activeSubscription) {
    if (!activeSubscriptionAiId) return true
    return activeSubscriptionAiId === normalizedAiInstanceId
  }

  if (!currentSessionId) return true

  const explicitSessionOwners = Object.values(subscriptions)
    .map((subscription) => {
      const subscriptionSessionId = normalizeSessionIdText(subscription?.sessionId)
      const subscriptionAiId = typeof subscription?.aiInstanceId === 'string'
        ? subscription.aiInstanceId.trim()
        : ''
      return subscriptionSessionId === currentSessionId && subscriptionAiId
        ? subscriptionAiId
        : null
    })
    .filter((value): value is string => Boolean(value))

  if (explicitSessionOwners.length === 0) return true
  return explicitSessionOwners.includes(normalizedAiInstanceId)
}

export function resolveSessionSummaryAiInstanceId(sessionSummary: Session | Record<string, unknown>): string {
  const summary = sessionSummary as Record<string, unknown>
  return (
    normalizeText(summary.target_ai_id) ||
    normalizeText(summary.target_ai_instance_id) ||
    normalizeText(summary.ai_instance_id) ||
    normalizeText(summary.bound_ai_id) ||
    normalizeText(summary.bound_ai_instance_id)
  )
}

function sameSessionIdentity(a: unknown, b: unknown): boolean {
  const normalizedA = normalizeText(a)
  const normalizedB = normalizeText(b)
  return Boolean(normalizedA && normalizedB && normalizedA === normalizedB)
}

function isSessionCacheEntryForTarget(
  entry: SessionSelectionCacheEntry | null | undefined,
  currentSessionKeyCandidate: string,
  concreteExistingSessionId: string | null
): boolean {
  if (!entry) return false
  if (sameSessionIdentity(entry.sessionKey, currentSessionKeyCandidate)) return true
  return Boolean(
    concreteExistingSessionId &&
    normalizeSessionIdText(entry.sessionId) === concreteExistingSessionId
  )
}

function findSessionSummaryOwner(
  sessionSummaries: readonly Session[],
  currentSessionIdCandidate: string | null
): string {
  if (!currentSessionIdCandidate) return ''
  const currentSessionSummary = sessionSummaries.find((session) => (
    sameSessionIdentity(session.session_id, currentSessionIdCandidate)
  ))
  return currentSessionSummary
    ? resolveSessionSummaryAiInstanceId(currentSessionSummary)
    : ''
}

export function resolveSendSessionTargetOwnershipPolicy({
  aiId,
  sessionKey,
  sessionId: candidateSessionId,
  fallbackSessionKey,
  aiMismatch = false,
  isScopedRuntime = false,
  chatSubscriptions = {},
  previousAiInstanceId,
  sessionSummaries = [],
  aiSessionCacheEntries = [],
}: SendSessionTargetPolicyParams): SendSessionTargetPolicyDecision {
  const targetAiInstanceId = normalizeText(aiId)
  const fallbackKey = normalizeText(fallbackSessionKey) || 'default'
  const currentSessionKeyCandidate = normalizeText(sessionKey) || fallbackKey
  const currentSessionIdCandidate = normalizeSessionIdText(candidateSessionId)
  const concreteExistingSessionId = (
    currentSessionIdCandidate && isHydratableSessionHistoryKey(currentSessionIdCandidate)
      ? currentSessionIdCandidate
      : isHydratableSessionHistoryKey(currentSessionKeyCandidate)
        ? currentSessionKeyCandidate
        : null
  )

  const currentTarget = {
    sessionKey: currentSessionKeyCandidate,
    sessionId: concreteExistingSessionId,
  }

  if (!targetAiInstanceId || isScopedRuntime) {
    return {
      action: 'use-current',
      target: currentTarget,
    }
  }

  const selectionSnapshot: SessionSelectionSnapshot = {
    activeSessionKey: currentSessionKeyCandidate,
    sessionId: concreteExistingSessionId ?? null,
    chatSubscriptions,
  }
  const belongsToCurrentAI = doesSessionSelectionBelongToAI(
    selectionSnapshot,
    targetAiInstanceId
  )
  const activeSubscriptionOwner = normalizeText(
    chatSubscriptions[currentSessionKeyCandidate]?.aiInstanceId
  )
  const activeSubscriptionMatchesTarget = activeSubscriptionOwner === targetAiInstanceId
  const activeSubscriptionOwnerMismatch = Boolean(
    activeSubscriptionOwner && activeSubscriptionOwner !== targetAiInstanceId
  )
  const previousAiId = normalizeText(previousAiInstanceId)
  const isMidAiTransition = Boolean(
    previousAiId && previousAiId !== targetAiInstanceId
  )
  const currentSessionSummaryOwner = findSessionSummaryOwner(
    sessionSummaries,
    currentSessionIdCandidate
  )
  const summaryOwnerMatchesTarget = currentSessionSummaryOwner === targetAiInstanceId
  const summaryOwnerMismatch = Boolean(
    currentSessionSummaryOwner && !summaryOwnerMatchesTarget
  )
  const cacheEntries = Array.from(aiSessionCacheEntries)
  const currentAiCacheEntry = cacheEntries.find(([cachedAiInstanceId]) => cachedAiInstanceId === targetAiInstanceId)?.[1]
  const currentAiCacheMatchesTarget = isSessionCacheEntryForTarget(
    currentAiCacheEntry,
    currentSessionKeyCandidate,
    concreteExistingSessionId
  )
  const cacheOwnerMismatch = cacheEntries.some(([
    cachedAiInstanceId,
    cachedSelection,
  ]) => {
    if (cachedAiInstanceId === targetAiInstanceId) return false
    return isSessionCacheEntryForTarget(
      cachedSelection,
      currentSessionKeyCandidate,
      concreteExistingSessionId
    )
  })
  const hasConcreteExistingSession = Boolean(concreteExistingSessionId)
  const lacksTargetOwnerProofDuringAITransition = Boolean(
    isMidAiTransition &&
    !hasConcreteExistingSession &&
    !activeSubscriptionMatchesTarget &&
    !summaryOwnerMatchesTarget &&
    !currentAiCacheMatchesTarget
  )
  const hardSubscriptionOwnerMismatch = Boolean(
    activeSubscriptionOwnerMismatch &&
    !hasConcreteExistingSession &&
    !summaryOwnerMatchesTarget
  )
  const hardCacheOwnerMismatch = Boolean(
    cacheOwnerMismatch &&
    !hasConcreteExistingSession &&
    !activeSubscriptionMatchesTarget &&
    !summaryOwnerMatchesTarget
  )
  const hardOwnerMismatch = Boolean(
    summaryOwnerMismatch ||
    hardSubscriptionOwnerMismatch ||
    hardCacheOwnerMismatch
  )

  if (
    belongsToCurrentAI &&
    !hardOwnerMismatch &&
    !lacksTargetOwnerProofDuringAITransition &&
    (!aiMismatch || hasConcreteExistingSession)
  ) {
    return {
      action: 'use-current',
      target: currentTarget,
    }
  }

  return {
    action: 'reset-draft',
    targetAiInstanceId,
  }
}
