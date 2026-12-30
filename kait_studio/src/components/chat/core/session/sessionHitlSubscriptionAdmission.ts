import type { ChatSubscription, ChatSubscriptionSource, ChatSubscriptionTranscriptOwner } from '../../../../stores/chatStore'
import type { HITLRequest, Session } from '../types'

import { resolveRegisteredHitlRequestState } from './sessionHitlRequestPolicy'

export type HitlSubscriptionAdmissionPayload = Omit<ChatSubscription, 'lastUpdatedAt'>

export interface HitlSubscriptionAdmissionCurrentAI {
  ai_instance_id?: string | null
  name?: string
  profile_image_url?: string | null
}

function normalizeText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function findExistingSubscription(params: {
  subscriptions: Record<string, ChatSubscription>
  sessionKey: string
  sessionId: string
  fallbackSessionId: string
  executionId: string
}): ChatSubscription | undefined {
  const direct = params.subscriptions[params.sessionKey]
  if (direct) return direct

  return Object.values(params.subscriptions).find((subscription) => {
    const subscriptionSessionId = normalizeText(subscription?.sessionId)
    if (
      subscriptionSessionId &&
      (subscriptionSessionId === params.sessionId || subscriptionSessionId === params.fallbackSessionId)
    ) {
      return true
    }
    return Boolean(
      params.executionId && normalizeText(subscription?.executionId) === params.executionId
    )
  })
}

export function buildHitlSubscriptionAdmission(params: {
  sessionKey: string
  fallbackSessionId?: string | null
  request: Partial<HITLRequest>
  currentAI?: HitlSubscriptionAdmissionCurrentAI | null
  sessions: ReadonlyArray<Session>
  subscriptions: Record<string, ChatSubscription>
  source?: ChatSubscriptionSource
  transcriptOwner?: ChatSubscriptionTranscriptOwner
  notify: boolean
}): HitlSubscriptionAdmissionPayload | null {
  const sessionKey = normalizeText(params.sessionKey)
  if (!sessionKey) return null

  const requestSessionId = normalizeText(params.request.session_id)
  const fallbackSessionId = normalizeText(params.fallbackSessionId)
  const requestExecutionId = normalizeText(params.request.execution_id)
  const existing = findExistingSubscription({
    subscriptions: params.subscriptions,
    sessionKey,
    sessionId: requestSessionId,
    fallbackSessionId,
    executionId: requestExecutionId,
  })
  const sessionId = requestSessionId || normalizeText(existing?.sessionId) || fallbackSessionId || null
  const sessionSummary = sessionId
    ? params.sessions.find((session) => normalizeText(session?.session_id) === sessionId)
    : undefined
  const existingAiInstanceId = normalizeText(existing?.aiInstanceId)
  const currentAiInstanceId = normalizeText(params.currentAI?.ai_instance_id)
  const aiInstanceId = existingAiInstanceId || currentAiInstanceId
  if (!aiInstanceId) return null
  const currentAiOwnsSubscription = !existingAiInstanceId || currentAiInstanceId === existingAiInstanceId

  const executionId = requestExecutionId || normalizeText(existing?.executionId) || undefined
  const sessionName =
    normalizeText(sessionSummary?.name) || normalizeText(existing?.sessionName) || null
  const messageCount =
    typeof sessionSummary?.message_count === 'number' && Number.isFinite(sessionSummary.message_count)
      ? sessionSummary.message_count
      : existing?.messageCount

  return {
    sessionKey,
    sessionId,
    sessionName,
    aiInstanceId,
    aiName:
      normalizeText(existing?.aiName) ||
      (currentAiOwnsSubscription ? normalizeText(params.currentAI?.name) : '') ||
      undefined,
    profileImageUrl:
      normalizeText(existing?.profileImageUrl) ||
      (currentAiOwnsSubscription ? normalizeText(params.currentAI?.profile_image_url) : '') ||
      null,
    source: existing?.source || params.source || 'chat',
    triggerId: existing?.triggerId,
    executionId,
    eventsUrl:
      existing?.eventsUrl ??
      (executionId ? `/api/execution/events/${encodeURIComponent(executionId)}` : null),
    statusUrl:
      existing?.statusUrl ??
      (executionId ? `/api/execution/status/${encodeURIComponent(executionId)}` : null),
    transcriptOwner: existing?.transcriptOwner || params.transcriptOwner,
    status: 'hitl',
    executionStatus: 'hitl',
    deliveryStatus: existing?.deliveryStatus,
    messageCount,
    notify: params.notify || Boolean(existing?.notify),
  }
}


export function admitHitlRequest(params: {
  previousRequest?: Partial<HITLRequest> | null
  previousVisible?: boolean
  incoming: Partial<HITLRequest>
  reveal?: boolean
  sessionKey: string
  fallbackSessionId?: string | null
  currentAI?: HitlSubscriptionAdmissionCurrentAI | null
  sessions: ReadonlyArray<Session>
  subscriptions: Record<string, ChatSubscription>
  source?: ChatSubscriptionSource
  transcriptOwner?: ChatSubscriptionTranscriptOwner
  notify: boolean
  subscribeChatSession?: (payload: HitlSubscriptionAdmissionPayload) => void
  setHitlForSession: (sessionKey: string, request: HITLRequest, visible: boolean) => void
}): {
  request: HITLRequest
  visible: boolean
  subscription: HitlSubscriptionAdmissionPayload | null
} {
  const { request, visible } = resolveRegisteredHitlRequestState({
    previousRequest: params.previousRequest,
    previousVisible: params.previousVisible,
    incoming: params.incoming,
    reveal: params.reveal,
  })
  const subscription = buildHitlSubscriptionAdmission({
    sessionKey: params.sessionKey,
    fallbackSessionId: params.fallbackSessionId,
    request,
    currentAI: params.currentAI,
    sessions: params.sessions,
    subscriptions: params.subscriptions,
    source: params.source,
    transcriptOwner: params.transcriptOwner,
    notify: params.notify,
  })
  if (subscription) {
    params.subscribeChatSession?.(subscription)
  }
  params.setHitlForSession(params.sessionKey, request, visible)
  return { request, visible, subscription }
}
