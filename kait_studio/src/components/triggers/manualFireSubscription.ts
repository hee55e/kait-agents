import type { FireTriggerResult } from '../../api/integrationOps.contract'

export interface ManualFireSubscriptionCoordinates {
  executionId: string
  eventsUrl: string
  statusUrl: string
  executionStatus: 'queued'
  deliveryStatus: 'pending'
  subscriptionStatus: 'streaming'
}

const normalizeText = (value: unknown): string | null =>
  typeof value === 'string' && value.trim() ? value.trim() : null

export const resolveManualFireSubscriptionCoordinates = (
  result: FireTriggerResult
): ManualFireSubscriptionCoordinates | null => {
  const executionStatus = normalizeText(result.execution_status)?.toLowerCase()
  const deliveryStatus = normalizeText(result.delivery_status)?.toLowerCase()
  const executionId = normalizeText(result.execution_id)

  if (executionStatus !== 'queued' || deliveryStatus !== 'pending' || !executionId) {
    return null
  }

  return {
    executionId,
    eventsUrl:
      normalizeText(result.events_url) ||
      `/api/execution/events/${encodeURIComponent(executionId)}`,
    statusUrl:
      normalizeText(result.status_url) ||
      `/api/execution/status/${encodeURIComponent(executionId)}`,
    executionStatus: 'queued',
    deliveryStatus: 'pending',
    subscriptionStatus: 'streaming',
  }
}
