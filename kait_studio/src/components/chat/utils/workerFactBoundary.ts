import type { MessageMetadata } from './messageHelpers'

export const TERMINAL_PARENT_WORKER_FACT_CONTINUATION_SOURCE = 'worker_fact_terminal_parent_continuation'

function normalizeToken(value: unknown): string {
  return typeof value === 'string' ? value.trim().toLowerCase() : ''
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null
}

export function isTerminalParentWorkerFactContinuationMetadata(
  metadata: MessageMetadata | null | undefined
): boolean {
  const record = asRecord(metadata)
  if (!record) return false
  if (normalizeToken(record.source) === TERMINAL_PARENT_WORKER_FACT_CONTINUATION_SOURCE) return true
  if (asRecord(record[TERMINAL_PARENT_WORKER_FACT_CONTINUATION_SOURCE])) return true
  const actor = asRecord(record.actor)
  return normalizeToken(actor?.origin) === TERMINAL_PARENT_WORKER_FACT_CONTINUATION_SOURCE
}
