import { useMemo } from 'react'
import { shallow } from 'zustand/shallow'

import type { TranslationKey } from '../../../locales'
import useStore from '../../../stores/useStore'
import {
  CHAT_SUBSCRIPTION_STATUSES,
  TRIGGER_DELIVERY_STATUSES,
  TRIGGER_EXECUTION_STATUSES,
  type ChatSubscriptionStatus,
  type TriggerDeliveryStatus,
  type TriggerExecutionStatus,
} from '../../../types/subscriptions'

const CHAT_STATUS_SET = new Set<string>(CHAT_SUBSCRIPTION_STATUSES)
const TRIGGER_EXECUTION_STATUS_SET = new Set<string>(TRIGGER_EXECUTION_STATUSES)
const TRIGGER_DELIVERY_STATUS_SET = new Set<string>(TRIGGER_DELIVERY_STATUSES)

export type SessionSubscriptionDisplayStatus = ChatSubscriptionStatus | 'pending'
export type SessionSubscriptionTone = 'muted' | 'info' | 'warning' | 'success' | 'error'
export type SessionSubscriptionSourceKind = 'chat' | 'voice' | 'trigger' | 'delegation' | 'activity' | 'other'

export interface SessionSubscriptionSummary {
  sessionKey: string
  sessionId: string | null
  sessionName: string | null
  aiInstanceId: string | null
  aiName: string | null
  profileImageUrl: string | null
  status: SessionSubscriptionDisplayStatus
  executionId?: string
  executionStatus?: TriggerExecutionStatus
  deliveryStatus?: TriggerDeliveryStatus
  sourceKind: SessionSubscriptionSourceKind
  triggerId?: string
  delegationExecutionId?: string
  notify: boolean
  transcriptOwner?: 'chat' | 'activity' | null
  lastUpdatedAt: number
}

export interface RuntimeAIProfileSummary {
  aiInstanceId: string
  aiName: string | null
  profileImageUrl: string | null
  status: SessionSubscriptionDisplayStatus
  sourceKind: SessionSubscriptionSourceKind
  notify: boolean
  lastUpdatedAt: number
  sessionCount: number
}

const SESSION_ATTENTION_STATUSES = new Set<SessionSubscriptionDisplayStatus>([
  'pending',
  'streaming',
  'hitl',
  'error',
])

interface AIInstanceMeta {
  ai_instance_id?: string
  name?: string | null
  profile_image_url?: string | null
}

interface RuntimeAIProfileWithPriority extends RuntimeAIProfileSummary {
  _priority: number
}

export interface ActivityBarChatSubscriptionGroup {
  profileKey: string
  aiInstanceId: string | null
  aiName: string | null
  profileImageUrl: string | null
  dominant: SessionSubscriptionSummary
  subscriptions: SessionSubscriptionSummary[]
  sessionCount: number
  notify: boolean
  lastUpdatedAt: number
}

export const SESSION_SUBSCRIPTION_STATUS_LABEL_KEYS: Record<SessionSubscriptionDisplayStatus, TranslationKey> = {
  idle: 'activityBar.subscriptions.status.idle',
  pending: 'activityBar.subscriptions.status.pending',
  streaming: 'activityBar.subscriptions.status.streaming',
  hitl: 'activityBar.subscriptions.status.hitl',
  completed: 'activityBar.subscriptions.status.completed',
  error: 'activityBar.subscriptions.status.error',
}

export const SESSION_SUBSCRIPTION_SOURCE_LABEL_KEYS: Partial<Record<SessionSubscriptionSourceKind, TranslationKey>> = {
  trigger: 'activityBar.subscriptions.sources.trigger',
  delegation: 'activityBar.subscriptions.sources.delegation',
  activity: 'activityBar.subscriptions.sources.activity',
}

function normalizeText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function normalizeTriggerExecutionStatus(value: unknown): TriggerExecutionStatus | undefined {
  const normalized = normalizeText(value).toLowerCase()
  return TRIGGER_EXECUTION_STATUS_SET.has(normalized)
    ? normalized as TriggerExecutionStatus
    : undefined
}

function normalizeTriggerDeliveryStatus(value: unknown): TriggerDeliveryStatus | undefined {
  const normalized = normalizeText(value).toLowerCase()
  return TRIGGER_DELIVERY_STATUS_SET.has(normalized)
    ? normalized as TriggerDeliveryStatus
    : undefined
}

function normalizeSubscriptionStatus(
  value: unknown,
  executionStatus?: TriggerExecutionStatus,
  deliveryStatus?: TriggerDeliveryStatus
): SessionSubscriptionDisplayStatus {
  const normalized = normalizeText(value).toLowerCase()

  // Execution status owns whether the run itself succeeded. Delivery status is
  // a separate persistence/notification projection and must not repaint a
  // successfully completed execution as a failed run in the ActivityBar.
  switch (executionStatus) {
    case 'error':
      return 'error'
    case 'hitl':
      return 'hitl'
    case 'queued':
      return 'pending'
    case 'completed':
      return deliveryStatus === 'pending' ? 'pending' : 'completed'
    case 'streaming':
      return 'streaming'
    default:
      break
  }

  if (normalized === 'error') return 'error'
  if (normalized === 'hitl') return 'hitl'
  if (normalized === 'pending' || deliveryStatus === 'pending') return 'pending'
  if (normalized === 'completed') return 'completed'
  if (normalized === 'streaming') return 'streaming'

  // A delivery-only failure is still useful error evidence when no successful
  // execution terminal status exists.
  if (deliveryStatus === 'failed') return 'error'

  if (CHAT_STATUS_SET.has(normalized)) {
    return normalized as ChatSubscriptionStatus
  }

  return 'idle'
}

function normalizeSubscriptionSourceKind(
  source: unknown,
  sessionKey: string,
  triggerId?: string
): SessionSubscriptionSourceKind {
  const normalizedSource = normalizeText(source).toLowerCase()
  if (normalizedSource === 'trigger' || Boolean(triggerId)) return 'trigger'
  if (normalizedSource === 'delegation' || sessionKey.startsWith('delegation:')) return 'delegation'
  if (normalizedSource === 'activity') return 'activity'
  if (normalizedSource === 'voice') return 'voice'
  if (normalizedSource === 'chat' || normalizedSource.length === 0) return 'chat'
  return 'other'
}

function getDelegationExecutionId(sessionKey: string, sourceKind: SessionSubscriptionSourceKind): string | undefined {
  if (sourceKind !== 'delegation' || !sessionKey.startsWith('delegation:')) return undefined
  const executionId = sessionKey.split(':').slice(2).join(':').trim()
  return executionId || undefined
}

function isTransientSessionKey(sessionKey: string): boolean {
  return sessionKey === 'default' || sessionKey.startsWith('draft-')
}

function getCanonicalActivitySubscriptionKey(subscription: SessionSubscriptionSummary): string {
  const aiInstanceId = normalizeText(subscription.aiInstanceId)
  const aiScope = aiInstanceId ? `ai:${aiInstanceId}|` : ''

  const executionId = normalizeText(subscription.executionId)
  if (executionId) {
    return `${aiScope}execution:${executionId}`
  }

  const sessionId = normalizeText(subscription.sessionId)
  if (sessionId) {
    return `${aiScope}session:${sessionId}`
  }

  return `${aiScope}key:${subscription.sessionKey}`
}

function pickActivityBarTargetSubscription(
  subscriptions: SessionSubscriptionSummary[]
): SessionSubscriptionSummary {
  let selected = subscriptions[0]

  for (let index = 1; index < subscriptions.length; index += 1) {
    const candidate = subscriptions[index]
    const selectedHasEstablishedKey = !isTransientSessionKey(selected.sessionKey)
    const candidateHasEstablishedKey = !isTransientSessionKey(candidate.sessionKey)

    if (candidateHasEstablishedKey !== selectedHasEstablishedKey) {
      if (candidateHasEstablishedKey) {
        selected = candidate
      }
      continue
    }

    const selectedHasSessionId = Boolean(normalizeText(selected.sessionId))
    const candidateHasSessionId = Boolean(normalizeText(candidate.sessionId))
    if (candidateHasSessionId !== selectedHasSessionId) {
      if (candidateHasSessionId) {
        selected = candidate
      }
      continue
    }

    if (candidate.lastUpdatedAt >= selected.lastUpdatedAt) {
      selected = candidate
    }
  }

  return selected
}

export function summarizeChatSubscription(raw: unknown): SessionSubscriptionSummary | null {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null
  const value = raw as Record<string, unknown>
  const sessionKey =
    normalizeText(value.sessionKey) ||
    normalizeText(value.session_key) ||
    normalizeText(value.sessionId) ||
    normalizeText(value.session_id)
  const sessionId =
    normalizeText(value.sessionId) ||
    normalizeText(value.session_id) ||
    null

  if (!sessionKey && !sessionId) return null

  const triggerId = normalizeText(value.triggerId) || normalizeText(value.trigger_id) || undefined
  const executionStatus = normalizeTriggerExecutionStatus(value.executionStatus ?? value.execution_status)
  const deliveryStatus = normalizeTriggerDeliveryStatus(value.deliveryStatus ?? value.delivery_status)
  const status = normalizeSubscriptionStatus(value.status, executionStatus, deliveryStatus)
  const resolvedSessionKey = sessionKey || sessionId || ''
  const sourceKind = normalizeSubscriptionSourceKind(value.source, resolvedSessionKey, triggerId)
  const normalizedTranscriptOwner = normalizeText(value.transcriptOwner ?? value.transcript_owner).toLowerCase()
  const transcriptOwner = normalizedTranscriptOwner === 'chat' || normalizedTranscriptOwner === 'activity'
    ? normalizedTranscriptOwner
    : null

  return {
    sessionKey: resolvedSessionKey,
    sessionId,
    sessionName:
      normalizeText(value.sessionName) ||
      normalizeText(value.session_name) ||
      normalizeText(value.name) ||
      null,
    aiInstanceId: normalizeText(value.aiInstanceId) || normalizeText(value.ai_instance_id) || null,
    aiName: normalizeText(value.aiName) || normalizeText(value.ai_name) || null,
    profileImageUrl: normalizeText(value.profileImageUrl) || normalizeText(value.profile_image_url) || null,
    status,
    executionId: normalizeText(value.executionId) || normalizeText(value.execution_id) || undefined,
    executionStatus,
    deliveryStatus,
    sourceKind,
    triggerId,
    delegationExecutionId: getDelegationExecutionId(resolvedSessionKey, sourceKind),
    notify: Boolean(value.notify),
    transcriptOwner,
    lastUpdatedAt:
      typeof value.lastUpdatedAt === 'number' && Number.isFinite(value.lastUpdatedAt)
        ? value.lastUpdatedAt
        : 0,
  }
}

export function getOrderedChatSubscriptions(
  chatSubscriptionOrder: string[],
  chatSubscriptions: Record<string, unknown>
): SessionSubscriptionSummary[] {
  return chatSubscriptionOrder
    .map((key) => summarizeChatSubscription(chatSubscriptions[key]))
    .filter((subscription): subscription is SessionSubscriptionSummary => Boolean(subscription))
}

function collapseEquivalentActivitySubscriptions(
  orderedSubscriptions: SessionSubscriptionSummary[]
): SessionSubscriptionSummary[] {
  const equivalentRuntimeGroups = new Map<string, SessionSubscriptionSummary[]>()
  const equivalentRuntimeOrder: string[] = []

  orderedSubscriptions.forEach((subscription) => {
    const canonicalKey = getCanonicalActivitySubscriptionKey(subscription)
    if (!equivalentRuntimeGroups.has(canonicalKey)) {
      equivalentRuntimeOrder.push(canonicalKey)
      equivalentRuntimeGroups.set(canonicalKey, [])
    }
    equivalentRuntimeGroups.get(canonicalKey)?.push(subscription)
  })

  return equivalentRuntimeOrder
    .map((canonicalKey) => {
      const group = equivalentRuntimeGroups.get(canonicalKey) || []
      if (group.length === 0) return null
      if (group.length === 1) return group[0]

      const dominant = pickDominantSessionSubscription(group)
      if (!dominant) return group[0]
      const target = pickActivityBarTargetSubscription(group)

      return {
        ...dominant,
        sessionKey: target.sessionKey,
        sessionId: target.sessionId ?? dominant.sessionId,
        sessionName:
          normalizeText(dominant.sessionName) ||
          normalizeText(target.sessionName) ||
          group.find((entry) => normalizeText(entry.sessionName))?.sessionName ||
          null,
        aiInstanceId: dominant.aiInstanceId || target.aiInstanceId,
        aiName: dominant.aiName || target.aiName,
        profileImageUrl: dominant.profileImageUrl || target.profileImageUrl,
        executionId: dominant.executionId || target.executionId,
        executionStatus: dominant.executionStatus || target.executionStatus,
        deliveryStatus: dominant.deliveryStatus || target.deliveryStatus,
        triggerId: dominant.triggerId || target.triggerId,
        delegationExecutionId: dominant.delegationExecutionId || target.delegationExecutionId,
        notify: group.some((entry) => entry.notify),
        lastUpdatedAt: Math.max(...group.map((entry) => entry.lastUpdatedAt)),
      } satisfies SessionSubscriptionSummary
    })
    .filter((subscription): subscription is SessionSubscriptionSummary => Boolean(subscription))
}

function compareActivityBarSubscriptionDisplayOrder(
  left: SessionSubscriptionSummary,
  right: SessionSubscriptionSummary
): number {
  const priorityDelta = getSessionSubscriptionPriority(right) - getSessionSubscriptionPriority(left)
  if (priorityDelta !== 0) return priorityDelta

  if (right.lastUpdatedAt !== left.lastUpdatedAt) {
    return right.lastUpdatedAt - left.lastUpdatedAt
  }

  const leftReference = left.sessionId || left.sessionKey
  const rightReference = right.sessionId || right.sessionKey
  return leftReference.localeCompare(rightReference)
}

export function getActivityBarChatSubscriptionGroups(
  chatSubscriptionOrder: string[],
  chatSubscriptions: Record<string, unknown>
): ActivityBarChatSubscriptionGroup[] {
  const orderedSubscriptions = getOrderedChatSubscriptions(chatSubscriptionOrder, chatSubscriptions)
  const collapsedEquivalentSubscriptions = collapseEquivalentActivitySubscriptions(orderedSubscriptions)
  const groupedByProfile = new Map<string, SessionSubscriptionSummary[]>()
  const groupedProfileOrder: string[] = []

  collapsedEquivalentSubscriptions.forEach((subscription) => {
    const profileKey = subscription.aiInstanceId
      ? `ai:${subscription.aiInstanceId}`
      : getCanonicalActivitySubscriptionKey(subscription)
    if (!groupedByProfile.has(profileKey)) {
      groupedProfileOrder.push(profileKey)
      groupedByProfile.set(profileKey, [])
    }
    groupedByProfile.get(profileKey)?.push(subscription)
  })

  return groupedProfileOrder
    .map((profileKey) => {
      const group = groupedByProfile.get(profileKey) || []
      if (group.length === 0) return null

      const dominant = pickDominantSessionSubscription(group)
      if (!dominant) return null

      const subscriptions = [...group].sort(compareActivityBarSubscriptionDisplayOrder)
      const resolvedName = dominant.aiName || subscriptions.find((entry) => entry.aiName)?.aiName || null
      const resolvedProfileImageUrl = dominant.profileImageUrl || subscriptions.find((entry) => entry.profileImageUrl)?.profileImageUrl || null

      return {
        profileKey,
        aiInstanceId: dominant.aiInstanceId || null,
        aiName: resolvedName,
        profileImageUrl: resolvedProfileImageUrl,
        dominant,
        subscriptions,
        sessionCount: subscriptions.length,
        notify: group.some((entry) => entry.notify),
        lastUpdatedAt: Math.max(...group.map((entry) => entry.lastUpdatedAt)),
      } satisfies ActivityBarChatSubscriptionGroup
    })
    .filter((group): group is ActivityBarChatSubscriptionGroup => Boolean(group))
}

export function getActivityBarChatSubscriptions(
  chatSubscriptionOrder: string[],
  chatSubscriptions: Record<string, unknown>
): SessionSubscriptionSummary[] {
  return getActivityBarChatSubscriptionGroups(chatSubscriptionOrder, chatSubscriptions)
    .map((group) => group.dominant)
}

export function getSessionSubscriptionTone(status: SessionSubscriptionDisplayStatus): SessionSubscriptionTone {
  switch (status) {
    case 'streaming':
      return 'info'
    case 'hitl':
    case 'pending':
      return 'warning'
    case 'completed':
      return 'success'
    case 'error':
      return 'error'
    default:
      return 'muted'
  }
}

function getSessionSubscriptionPriority(subscription: SessionSubscriptionSummary): number {
  const statusPriority: Record<SessionSubscriptionDisplayStatus, number> = {
    hitl: 60,
    streaming: 50,
    pending: 45,
    // Terminal sessions share one priority tier. Recency decides which terminal
    // session represents an AI profile, so an old error cannot permanently
    // repaint a newer successful completion red.
    error: 20,
    completed: 20,
    idle: 0,
  }
  return statusPriority[subscription.status] || 0
}

export function pickDominantSessionSubscription(
  subscriptions: SessionSubscriptionSummary[]
): SessionSubscriptionSummary | null {
  if (subscriptions.length === 0) return null

  let selected = subscriptions[0]
  let selectedPriority = getSessionSubscriptionPriority(selected)

  for (let index = 1; index < subscriptions.length; index += 1) {
    const candidate = subscriptions[index]
    const candidatePriority = getSessionSubscriptionPriority(candidate)
    if (candidatePriority > selectedPriority) {
      selected = candidate
      selectedPriority = candidatePriority
      continue
    }
    if (candidatePriority < selectedPriority) {
      continue
    }

    if (candidate.lastUpdatedAt !== selected.lastUpdatedAt) {
      if (candidate.lastUpdatedAt > selected.lastUpdatedAt) {
        selected = candidate
        selectedPriority = candidatePriority
      }
      continue
    }

    const selectedNotify = Boolean(selected.notify)
    const candidateNotify = Boolean(candidate.notify)
    if (candidateNotify && !selectedNotify) {
      selected = candidate
      selectedPriority = candidatePriority
    }
  }

  return selected
}

export function buildSessionSubscriptionIndex(
  subscriptions: SessionSubscriptionSummary[]
): Map<string, SessionSubscriptionSummary> {
  const grouped = new Map<string, SessionSubscriptionSummary[]>()

  subscriptions.forEach((subscription) => {
    const normalizedAiInstanceId = normalizeText(subscription.aiInstanceId)
    const keys = new Set<string>()

    if (subscription.sessionId) {
      keys.add(`id:${subscription.sessionId}`)
      if (normalizedAiInstanceId) {
        keys.add(`id:${subscription.sessionId}|ai:${normalizedAiInstanceId}`)
      }
    }

    if (subscription.sessionKey) {
      keys.add(`key:${subscription.sessionKey}`)
      if (normalizedAiInstanceId) {
        keys.add(`key:${subscription.sessionKey}|ai:${normalizedAiInstanceId}`)
      }
    }

    keys.forEach((key) => {
      const next = grouped.get(key) || []
      next.push(subscription)
      grouped.set(key, next)
    })
  })

  const index = new Map<string, SessionSubscriptionSummary>()
  grouped.forEach((group, key) => {
    const dominant = pickDominantSessionSubscription(group)
    if (dominant) {
      index.set(key, dominant)
    }
  })

  return index
}

export function resolveSessionSubscription(
  subscriptionIndex: Map<string, SessionSubscriptionSummary>,
  sessionId?: string | null,
  sessionKey?: string | null,
  aiInstanceId?: string | null
): SessionSubscriptionSummary | null {
  const normalizedSessionId = normalizeText(sessionId)
  const normalizedSessionKey = normalizeText(sessionKey)
  const normalizedAiInstanceId = normalizeText(aiInstanceId)

  const matchesAiScope = (summary: SessionSubscriptionSummary | undefined): summary is SessionSubscriptionSummary => {
    if (!summary) return false
    if (!normalizedAiInstanceId) return true
    if (!summary.aiInstanceId) return true
    return summary.aiInstanceId === normalizedAiInstanceId
  }

  if (normalizedSessionId && normalizedAiInstanceId) {
    const scopedById = subscriptionIndex.get(`id:${normalizedSessionId}|ai:${normalizedAiInstanceId}`)
    if (scopedById) return scopedById
  }

  if (normalizedSessionKey && normalizedAiInstanceId) {
    const scopedByKey = subscriptionIndex.get(`key:${normalizedSessionKey}|ai:${normalizedAiInstanceId}`)
    if (scopedByKey) return scopedByKey
  }

  if (normalizedSessionId) {
    const byId = subscriptionIndex.get(`id:${normalizedSessionId}`)
    if (matchesAiScope(byId)) return byId
  }

  if (normalizedSessionKey) {
    const byKey = subscriptionIndex.get(`key:${normalizedSessionKey}`)
    if (matchesAiScope(byKey)) return byKey
  }

  return null
}

export function isSessionAttentionStatus(
  status?: SessionSubscriptionDisplayStatus | null
): boolean {
  return Boolean(status && SESSION_ATTENTION_STATUSES.has(status))
}

export function filterSessionAttentionSubscription(
  subscription: SessionSubscriptionSummary | null
): SessionSubscriptionSummary | null {
  if (!subscription) return null
  return isSessionAttentionStatus(subscription.status) ? subscription : null
}

export function resolveSessionAttentionSubscription(
  subscriptionIndex: Map<string, SessionSubscriptionSummary>,
  sessionId?: string | null,
  sessionKey?: string | null,
  aiInstanceId?: string | null
): SessionSubscriptionSummary | null {
  return filterSessionAttentionSubscription(
    resolveSessionSubscription(subscriptionIndex, sessionId, sessionKey, aiInstanceId)
  )
}

function buildAIInstanceMetaIndex(aiInstances: unknown[]): Map<string, { name: string | null; profileImageUrl: string | null }> {
  const index = new Map<string, { name: string | null; profileImageUrl: string | null }>()

  aiInstances.forEach((entry) => {
    if (!entry || typeof entry !== 'object' || Array.isArray(entry)) return
    const value = entry as AIInstanceMeta
    const aiInstanceId = normalizeText(value.ai_instance_id)
    if (!aiInstanceId) return
    index.set(aiInstanceId, {
      name: normalizeText(value.name) || null,
      profileImageUrl: normalizeText(value.profile_image_url) || null,
    })
  })

  return index
}

export function buildActiveRuntimeAIProfileSummaries(
  subscriptions: SessionSubscriptionSummary[],
  aiInstances: unknown[] = []
): RuntimeAIProfileSummary[] {
  const aiMetaIndex = buildAIInstanceMetaIndex(aiInstances)
  const grouped = new Map<string, SessionSubscriptionSummary[]>()

  subscriptions.forEach((subscription) => {
    if (!subscription.aiInstanceId) return
    if (!isSessionAttentionStatus(subscription.status)) return

    const next = grouped.get(subscription.aiInstanceId) || []
    next.push(subscription)
    grouped.set(subscription.aiInstanceId, next)
  })

  return Array.from(grouped.entries())
    .map(([aiInstanceId, group]) => {
      const dominant = pickDominantSessionSubscription(group)
      if (!dominant) return null

      const fallbackMeta = aiMetaIndex.get(aiInstanceId)
      return {
        aiInstanceId,
        aiName: dominant.aiName || fallbackMeta?.name || null,
        profileImageUrl: dominant.profileImageUrl || fallbackMeta?.profileImageUrl || null,
        status: dominant.status,
        sourceKind: dominant.sourceKind,
        notify: group.some((entry) => entry.notify),
        lastUpdatedAt: dominant.lastUpdatedAt,
        sessionCount: group.length,
        _priority: getSessionSubscriptionPriority(dominant),
      } as RuntimeAIProfileWithPriority
    })
    .filter((profile): profile is RuntimeAIProfileWithPriority => Boolean(profile))
    .sort((left, right) => {
      if (right._priority !== left._priority) {
        return right._priority - left._priority
      }
      if (right.lastUpdatedAt !== left.lastUpdatedAt) {
        return right.lastUpdatedAt - left.lastUpdatedAt
      }
      return (left.aiName || left.aiInstanceId).localeCompare(right.aiName || right.aiInstanceId)
    })
    .map((profile) => ({
      aiInstanceId: profile.aiInstanceId,
      aiName: profile.aiName,
      profileImageUrl: profile.profileImageUrl,
      status: profile.status,
      sourceKind: profile.sourceKind,
      notify: profile.notify,
      lastUpdatedAt: profile.lastUpdatedAt,
      sessionCount: profile.sessionCount,
    }))
}

export function useSessionSubscriptionIndex(): Map<string, SessionSubscriptionSummary> {
  const { chatSubscriptions, chatSubscriptionOrder } = useStore((state) => ({
    chatSubscriptions: ((state as any).chatSubscriptions || {}) as Record<string, unknown>,
    chatSubscriptionOrder: ((state as any).chatSubscriptionOrder || []) as string[],
  }), shallow)

  return useMemo(() => {
    const orderedSubscriptions = getOrderedChatSubscriptions(chatSubscriptionOrder, chatSubscriptions)
    return buildSessionSubscriptionIndex(orderedSubscriptions)
  }, [chatSubscriptionOrder, chatSubscriptions])
}

export function useActiveRuntimeAIProfiles(): RuntimeAIProfileSummary[] {
  const { chatSubscriptions, chatSubscriptionOrder, aiInstances } = useStore((state) => ({
    chatSubscriptions: ((state as any).chatSubscriptions || {}) as Record<string, unknown>,
    chatSubscriptionOrder: ((state as any).chatSubscriptionOrder || []) as string[],
    aiInstances: ((state as any).aiInstances || []) as unknown[],
  }), shallow)

  return useMemo(() => {
    const orderedSubscriptions = getOrderedChatSubscriptions(chatSubscriptionOrder, chatSubscriptions)
    return buildActiveRuntimeAIProfileSummaries(orderedSubscriptions, aiInstances)
  }, [aiInstances, chatSubscriptionOrder, chatSubscriptions])
}
