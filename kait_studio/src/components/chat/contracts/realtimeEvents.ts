import { ROUTED_SSE_EVENT_TYPES } from '../../../services/eventBus'

const EXTRA_ROUTED_EVENT_TYPES = ['state_update'] as const

export const ROUTED_EVENT_TYPES = new Set<string>([
  ...ROUTED_SSE_EVENT_TYPES,
  ...EXTRA_ROUTED_EVENT_TYPES,
])

export const TERMINAL_EVENT_TYPES: readonly string[] = [
  'pipeline_end',
  'pipeline_complete',
  'pipeline_interrupted',
  'pipeline_error',
  'execution_complete',
  'execution_error',
  'execution_timeout',
  'execution_rejected',
  'error',
  'interrupt_requested',
] as const

export const TRANSPORT_PROGRESS_EVENT_TYPES: readonly string[] = [
  'transport_reconnecting',
] as const

export function isRoutedEventType(eventType: string | undefined): boolean {
  if (!eventType) return false
  if (TRANSPORT_PROGRESS_EVENT_TYPES.includes(eventType)) return true
  return ROUTED_EVENT_TYPES.has(eventType)
}

export function isTerminalEventType(eventType: string | undefined): boolean {
  if (!eventType) return false
  return TERMINAL_EVENT_TYPES.includes(eventType)
}
