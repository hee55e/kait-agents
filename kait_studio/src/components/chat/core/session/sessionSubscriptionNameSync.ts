import type { ChatSubscription } from '../../../../stores/chatStore'
import type { Session } from '../types'

export interface SessionSubscriptionNameSyncCurrentAI {
  ai_instance_id?: string | null
  name?: string
  profile_image_url?: string | null
  [key: string]: unknown
}

export type SessionSubscriptionNameSyncPayload = Omit<ChatSubscription, 'lastUpdatedAt'>

function normalizeSubscriptionText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function collectNamedSessionsById(sessions: ReadonlyArray<Session>): Map<string, string> {
  const sessionNameById = new Map<string, string>()
  sessions.forEach((session) => {
    const sessionId = normalizeSubscriptionText(session?.session_id)
    const sessionName = normalizeSubscriptionText(session?.name)
    if (!sessionId || !sessionName) return
    sessionNameById.set(sessionId, sessionName)
  })
  return sessionNameById
}

export function collectSessionSubscriptionNameSyncPayloads(params: {
  currentAI?: SessionSubscriptionNameSyncCurrentAI | null
  sessions: ReadonlyArray<Session>
  subscriptions: Record<string, ChatSubscription>
}): SessionSubscriptionNameSyncPayload[] {
  const currentAI = params.currentAI ?? null
  const currentAiInstanceId = normalizeSubscriptionText(currentAI?.ai_instance_id)
  if (!currentAiInstanceId || params.sessions.length === 0) return []

  const sessionNameById = collectNamedSessionsById(params.sessions)
  if (sessionNameById.size === 0) return []

  const payloads: SessionSubscriptionNameSyncPayload[] = []
  Object.entries(params.subscriptions).forEach(([subscriptionKey, subscription]) => {
    const sessionId = normalizeSubscriptionText(subscription.sessionId)
    if (!sessionId) return

    const aiInstanceId = normalizeSubscriptionText(subscription.aiInstanceId)
    if (aiInstanceId !== currentAiInstanceId) return

    const resolvedSessionName = sessionNameById.get(sessionId)
    if (!resolvedSessionName) return

    const existingSessionName = normalizeSubscriptionText(subscription.sessionName)
    if (existingSessionName === resolvedSessionName) return

    payloads.push({
      sessionKey: subscriptionKey,
      sessionId,
      sessionName: resolvedSessionName,
      aiInstanceId,
      aiName: subscription.aiName || currentAI?.name,
      profileImageUrl: subscription.profileImageUrl ?? (currentAI?.profile_image_url || null),
      source: subscription.source,
      triggerId: subscription.triggerId,
      executionId: subscription.executionId,
      eventsUrl: subscription.eventsUrl ?? null,
      statusUrl: subscription.statusUrl ?? null,
      status: subscription.status,
      executionStatus: subscription.executionStatus,
      deliveryStatus: subscription.deliveryStatus,
      messageCount:
        typeof subscription.messageCount === 'number' && Number.isFinite(subscription.messageCount)
          ? subscription.messageCount
          : undefined,
      notify: Boolean(subscription.notify),
    })
  })

  return payloads
}
