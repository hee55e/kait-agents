import type { ChatSubscription } from '../../../../stores/chatStore'

function normalizeLookupText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function normalizeSessionIdText(value: unknown): string | null {
  const normalized = normalizeLookupText(value)
  return normalized.length > 0 ? normalized : null
}

export function findExistingSubscriptionForSessionSummary(
  subscriptions: Record<string, ChatSubscription>,
  sessionId: string,
  executionId: string,
): ChatSubscription | undefined {
  const direct = subscriptions[sessionId]
  if (direct) return direct

  return Object.values(subscriptions).find((subscription) => {
    const subscriptionSessionId = normalizeSessionIdText(subscription?.sessionId)
    if (subscriptionSessionId && subscriptionSessionId === sessionId) return true
    return Boolean(
      executionId && normalizeLookupText(subscription?.executionId) === executionId,
    )
  })
}
