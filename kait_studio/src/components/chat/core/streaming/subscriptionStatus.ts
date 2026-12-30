import {
  SUBSCRIPTION_DONE_EVENTS,
  SUBSCRIPTION_ERROR_EVENTS,
  SUBSCRIPTION_HITL_EVENTS,
  SUBSCRIPTION_RESUME_EVENTS,
} from '../helpers/checkpointHydration'

interface ApplySubscriptionStatusParams {
  eventType: string | null | undefined
  data?: Record<string, unknown> | null | undefined
  resolvedSessionKey: string
  updateChatSubscriptionStatus: (
    sessionKey: string,
    status: 'idle' | 'streaming' | 'hitl' | 'completed' | 'error',
    options?: { notify?: boolean }
  ) => void
}

export function applySubscriptionStatusFromEvent({
  eventType,
  data,
  resolvedSessionKey,
  updateChatSubscriptionStatus,
}: ApplySubscriptionStatusParams): void {
  if (!eventType) return


  if (
    eventType === 'pipeline_status_update' &&
    typeof data?.status === 'string' &&
    data.status.trim().toLowerCase() === 'idle'
  ) {
    updateChatSubscriptionStatus(resolvedSessionKey, 'idle', { notify: false })
    return
  }

  if (SUBSCRIPTION_HITL_EVENTS.has(eventType)) {
    updateChatSubscriptionStatus(resolvedSessionKey, 'hitl', { notify: true })
    return
  }
  if (SUBSCRIPTION_DONE_EVENTS.has(eventType)) {
    updateChatSubscriptionStatus(resolvedSessionKey, 'completed', { notify: true })
    return
  }
  if (SUBSCRIPTION_ERROR_EVENTS.has(eventType)) {
    updateChatSubscriptionStatus(resolvedSessionKey, 'error', { notify: true })
    return
  }
  if (
    SUBSCRIPTION_RESUME_EVENTS.has(eventType) &&
    typeof data?.resume_token === 'string' &&
    data.resume_token.trim()
  ) {
    // Token-bearing resume must be settled by the request-identity owner. A stale
    // resume event must not demote a newer actionable HITL subscription.
    return
  }
  if (SUBSCRIPTION_RESUME_EVENTS.has(eventType)) {
    updateChatSubscriptionStatus(resolvedSessionKey, 'streaming', { notify: false })
  }
}
