import type { SyncEvent, SyncTargetType } from '../eventBus'
import {
  TRIGGER_DELIVERY_STATUSES,
  TRIGGER_EXECUTION_STATUSES,
  type TriggerDeliveryStatus,
  type TriggerExecutionStatus,
} from '../../types/subscriptions'
import type { TriggerSubscriptionStatus } from './types'

export const STORE_SYNC_DEBUG = process.env.NODE_ENV === 'development'

const TRIGGER_EXECUTION_STATUS_SET = new Set<TriggerExecutionStatus>(TRIGGER_EXECUTION_STATUSES)
const TRIGGER_DELIVERY_STATUS_SET = new Set<TriggerDeliveryStatus>(TRIGGER_DELIVERY_STATUSES)

export function log(target: SyncTargetType, action: string, data?: SyncEvent): void {
  if (STORE_SYNC_DEBUG) {
    console.log(`[StoreSync] ${target}:${action}`, data?.resource_id || '')
  }
}

export function normalizeText(value: unknown): string | undefined {
  if (typeof value !== 'string') return undefined
  const normalized = value.trim()
  return normalized.length > 0 ? normalized : undefined
}

export function normalizeTriggerExecutionStatus(
  value: unknown,
  fallback: TriggerExecutionStatus = 'completed'
): TriggerExecutionStatus {
  if (typeof value === 'string' && TRIGGER_EXECUTION_STATUS_SET.has(value as TriggerExecutionStatus)) {
    return value as TriggerExecutionStatus
  }
  return fallback
}

export function normalizeTriggerDeliveryStatus(
  value: unknown,
  fallback: TriggerDeliveryStatus = 'pending'
): TriggerDeliveryStatus {
  if (typeof value === 'string' && TRIGGER_DELIVERY_STATUS_SET.has(value as TriggerDeliveryStatus)) {
    return value as TriggerDeliveryStatus
  }
  return fallback
}

export function toChatSubscriptionStatus(executionStatus: TriggerExecutionStatus): TriggerSubscriptionStatus {
  if (executionStatus === 'queued') return 'streaming'
  return executionStatus
}
