import type { SyncTargetType } from './eventBus.contracts'
import type { RealtimeActivityEventDetail } from './realtimeActivity.contracts'
import {
  isDurableTransitionScopedTerminalEvent,
  resolveDurableTransitionWatermark,
  validateDurableTransitionEvidence,
} from './durableTransitionEvidence'

const TERMINAL_EXECUTION_STATUSES = new Set(['completed', 'error', 'hitl'])
const TERMINAL_DELIVERY_STATUSES = new Set(['persisted', 'failed'])
const COMPLETION_EVENT_HINTS = ['completed', 'finished', 'terminal', 'exit', 'failed']
const FAILURE_EVENT_HINTS = ['error', 'failed', 'failure']
const HITL_EVENT_HINTS = ['hitl', 'awaiting_input']

interface ResolvedCompletionIdentifier {
  value: string
  phaseStable: boolean
  weakOccurrenceId: string
}

interface WeakCompletionIdentityRegistry {
  occurrenceIdByData: WeakMap<object, string>
  nextOccurrenceId: number
}

const WEAK_COMPLETION_IDENTITY_REGISTRY_KEY = Symbol.for(
  'kait.realtimeActivityCompletionIdentity.registry'
)

function getWeakCompletionIdentityRegistry(): WeakCompletionIdentityRegistry {
  const scope = globalThis as typeof globalThis & Record<PropertyKey, unknown>
  const existing = scope[WEAK_COMPLETION_IDENTITY_REGISTRY_KEY]
  if (existing && typeof existing === 'object' && 'occurrenceIdByData' in existing) {
    const registry = existing as Partial<WeakCompletionIdentityRegistry>
    if (!(registry.occurrenceIdByData instanceof WeakMap)) {
      registry.occurrenceIdByData = new WeakMap<object, string>()
    }
    if (!Number.isSafeInteger(registry.nextOccurrenceId) || (registry.nextOccurrenceId || 0) < 1) {
      registry.nextOccurrenceId = 1
    }
    return registry as WeakCompletionIdentityRegistry
  }

  const registry: WeakCompletionIdentityRegistry = {
    occurrenceIdByData: new WeakMap<object, string>(),
    nextOccurrenceId: 1,
  }
  scope[WEAK_COMPLETION_IDENTITY_REGISTRY_KEY] = registry
  return registry
}

function resolveWeakCompletionOccurrenceId(data: Record<string, unknown>): string {
  const registry = getWeakCompletionIdentityRegistry()
  const existing = registry.occurrenceIdByData.get(data)
  if (existing) return existing

  const occurrenceId = `occurrence:${registry.nextOccurrenceId}`
  registry.nextOccurrenceId += 1
  registry.occurrenceIdByData.set(data, occurrenceId)
  return occurrenceId
}

export function normalizeRealtimeText(value: unknown): string {
  if (typeof value === 'string') return value.trim()
  if (typeof value === 'number' && Number.isFinite(value)) return String(value)
  return ''
}

export function asRealtimeRecord(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return {}
  return value as Record<string, unknown>
}

export function isCompletionData(data: Record<string, unknown>): boolean {
  const executionStatuses = [data.execution_status, data.trigger_status]
    .map((value) => normalizeRealtimeText(value).toLowerCase())
    .filter(Boolean)
  const deliveryStatus = normalizeRealtimeText(data.delivery_status).toLowerCase()
  return (
    executionStatuses.some((status) => TERMINAL_EXECUTION_STATUSES.has(status)) ||
    TERMINAL_DELIVERY_STATUSES.has(deliveryStatus)
  )
}

export function resolveCompletionTransitionEvidence(
  eventType: unknown,
  data: unknown
) {
  const normalizedData = asRealtimeRecord(data)
  if (!isDurableTransitionScopedTerminalEvent(eventType, normalizedData)) return null
  return validateDurableTransitionEvidence(normalizedData, {
    purpose: 'terminal',
    executionId: normalizedData.execution_id,
    sessionId: normalizedData.session_id,
    turnId: normalizedData.turn_id,
    journalWatermark: resolveDurableTransitionWatermark(normalizedData),
    requireHistoryBinding: true,
  })
}

export function isCompletionEventLike(eventType: unknown, data: unknown): boolean {
  const normalizedData = asRealtimeRecord(data)
  const statusOrHintCompletion = isCompletionData(normalizedData) || COMPLETION_EVENT_HINTS.some(
    (hint) => normalizeRealtimeText(eventType).toLowerCase().includes(hint)
  )
  if (!statusOrHintCompletion) return false
  const transitionEvidence = resolveCompletionTransitionEvidence(eventType, normalizedData)
  return transitionEvidence ? transitionEvidence.accepted : true
}

function resolveCompletionIdentifier(
  data: Record<string, unknown>,
  fallbackResourceId?: string
): ResolvedCompletionIdentifier {
  const strongCandidates: Array<[string, unknown]> = [
    ['execution', data.execution_id],
    ['ticket', data.ticket_id],
    ['trigger', data.trigger_id],
    ['turn', data.turn_id],
    ['completion', data.completion_id],
    ['invocation', data.invocation_id],
    ['wake', data.wake_event_id],
  ]
  for (const [kind, candidate] of strongCandidates) {
    const normalized = normalizeRealtimeText(candidate)
    if (normalized) {
      return { value: `${kind}:${normalized}`, phaseStable: true, weakOccurrenceId: '' }
    }
  }

  const scopedCandidates: Array<[string, unknown]> = [
    ['session', data.session_id],
    ['resource', fallbackResourceId],
  ]
  for (const [kind, candidate] of scopedCandidates) {
    const normalized = normalizeRealtimeText(candidate)
    if (normalized) {
      return {
        value: `${kind}:${normalized}`,
        phaseStable: false,
        weakOccurrenceId: resolveWeakCompletionOccurrenceId(data),
      }
    }
  }

  return {
    value: '',
    phaseStable: false,
    weakOccurrenceId: resolveWeakCompletionOccurrenceId(data),
  }
}

function resolveCompletionOutcome(
  data: Record<string, unknown>,
  eventType?: unknown
): string {
  const statuses = [data.execution_status, data.trigger_status, data.delivery_status]
    .map((value) => normalizeRealtimeText(value).toLowerCase())
    .filter(Boolean)
  const normalizedEventType = normalizeRealtimeText(eventType).toLowerCase()

  if (
    statuses.some((status) => status === 'error' || status === 'failed') ||
    FAILURE_EVENT_HINTS.some((hint) => normalizedEventType.includes(hint))
  ) {
    return 'failure'
  }
  if (
    statuses.includes('hitl') ||
    HITL_EVENT_HINTS.some((hint) => normalizedEventType.includes(hint))
  ) {
    return 'hitl'
  }
  if (
    statuses.some((status) => status === 'completed' || status === 'persisted') ||
    COMPLETION_EVENT_HINTS.some((hint) => normalizedEventType.includes(hint))
  ) {
    return 'success'
  }
  return 'terminal'
}

export function buildCompletionActivityDedupeKey(input: {
  target: SyncTargetType
  eventType?: unknown
  resourceId?: string
  data?: Record<string, unknown>
}): string {
  const data = asRealtimeRecord(input.data)
  const executionStatus = normalizeRealtimeText(data.execution_status || data.trigger_status).toLowerCase()
  const transitionEvidence = resolveCompletionTransitionEvidence(input.eventType, data)
  if (transitionEvidence?.accepted && transitionEvidence.dedupeKey) {
    return [input.target, 'durable-transition', transitionEvidence.dedupeKey].join('|')
  }
  const deliveryStatus = normalizeRealtimeText(data.delivery_status).toLowerCase()
  const completionIdentifier = resolveCompletionIdentifier(data, input.resourceId)
  const phaseIdentity = completionIdentifier.phaseStable
    ? `outcome:${resolveCompletionOutcome(data, input.eventType)}`
    : `${completionIdentifier.weakOccurrenceId}|phase:${executionStatus}:${deliveryStatus}`
  const identifier =
    completionIdentifier.value || `event:${normalizeRealtimeText(input.eventType).toLowerCase()}`

  return [input.target, identifier, phaseIdentity].join('|')
}

function buildResourceActivityDedupeKey(input: {
  target: SyncTargetType
  eventType: string
  action: string
  resourceId?: string
  data?: Record<string, unknown>
}): string {
  const data = asRealtimeRecord(input.data)
  const executionStatus = normalizeRealtimeText(data.execution_status || data.trigger_status).toLowerCase()
  const deliveryStatus = normalizeRealtimeText(data.delivery_status).toLowerCase()
  return [
    input.target,
    normalizeRealtimeText(input.eventType).toLowerCase(),
    normalizeRealtimeText(input.action).toLowerCase(),
    normalizeRealtimeText(input.resourceId),
    executionStatus,
    deliveryStatus,
  ].join('|')
}

export function buildNotificationDedupeKey(detail: RealtimeActivityEventDetail): string {
  if (isCompletionEventLike(detail.eventType, detail.data)) {
    return `completion|${buildCompletionActivityDedupeKey({
      target: detail.target,
      eventType: detail.eventType,
      resourceId: detail.resourceId,
      data: asRealtimeRecord(detail.data),
    })}`
  }
  return `resource|${buildResourceActivityDedupeKey({
    target: detail.target,
    eventType: detail.eventType,
    action: detail.action,
    resourceId: detail.resourceId,
    data: asRealtimeRecord(detail.data),
  })}`
}

export function buildAlertDedupeKey(input: {
  target: SyncTargetType
  eventType: string
  action: string
  reason: string
  resourceId?: string
  data?: Record<string, unknown>
}): string {
  if (isCompletionEventLike(input.eventType, input.data)) {
    return `alert|${input.reason}|completion|${buildCompletionActivityDedupeKey({
      target: input.target,
      eventType: input.eventType,
      resourceId: input.resourceId,
      data: asRealtimeRecord(input.data),
    })}`
  }
  return `alert|${input.reason}|resource|${buildResourceActivityDedupeKey({
    target: input.target,
    eventType: input.eventType,
    action: input.action,
    resourceId: input.resourceId,
    data: asRealtimeRecord(input.data),
  })}`
}
