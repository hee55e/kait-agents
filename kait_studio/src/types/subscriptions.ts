export const CHAT_SUBSCRIPTION_STATUSES = Object.freeze([
  'idle',
  'streaming',
  'hitl',
  'completed',
  'error',
] as const)

export const TRIGGER_EXECUTION_STATUSES = Object.freeze([
  'queued',
  'streaming',
  'hitl',
  'completed',
  'error',
] as const)

export const TRIGGER_DELIVERY_STATUSES = Object.freeze([
  'pending',
  'persisted',
  'failed',
] as const)

export type ChatSubscriptionStatus = (typeof CHAT_SUBSCRIPTION_STATUSES)[number]
export type TriggerExecutionStatus = (typeof TRIGGER_EXECUTION_STATUSES)[number]
export type TriggerDeliveryStatus = (typeof TRIGGER_DELIVERY_STATUSES)[number]
