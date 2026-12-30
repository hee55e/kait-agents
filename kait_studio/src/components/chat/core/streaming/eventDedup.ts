import type { SSEEventData } from '../types'

const DEFAULT_TTL_MS = 10 * 60_000
const TOKEN_STREAM_EVENT_TYPES = new Set([
  'llm_token',
  'content_chunk',
  'intermediate_token',
  'final_chunk',
])

const DEFAULT_MAX_SIZE = 2048

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function resolveTextField(source: Record<string, unknown>, field: string): string | null {
  const value = source[field]
  if (typeof value !== 'string') return null
  const trimmed = value.trim()
  return trimmed || null
}

function resolveNumberField(source: Record<string, unknown>, field: string): number | null {
  const value = source[field]
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

function resolveEventId(source: Record<string, unknown>): string | null {
  return resolveTextField(source, 'event_id') || resolveTextField(source, 'id')
}

function resolveStablePayloadFingerprint(
  eventType: string,
  source: Record<string, unknown>
): string | null {
  if (TOKEN_STREAM_EVENT_TYPES.has(eventType)) {
    // Token events are append/delta traffic. Backend `step` is the processor
    // step, not a per-token sequence, and content can legitimately repeat.
    // Without an explicit event_id/id, treating step as a replay key drops every
    // later token in the same processor step and freezes the live projection
    // until terminal/history reconciliation.
    return null
  }

  const executionId = resolveTextField(source, 'execution_id')
  const turnId = resolveTextField(source, 'turn_id')
  const sessionId = resolveTextField(source, 'session_id')
  const groupId = resolveTextField(source, 'group_id')
  const nodeId = resolveTextField(source, 'node_id')
  const sequence = resolveNumberField(source, 'sequence')
  const step = resolveNumberField(source, 'step')

  const ownerKey = executionId || turnId || sessionId
  const sequenceKey = sequence ?? step
  if (!ownerKey || sequenceKey === null) return null

  return [
    'stable_payload',
    eventType,
    ownerKey,
    groupId || '',
    nodeId || '',
    String(sequenceKey),
  ].join(':')
}

export function buildStreamEventFingerprint(
  eventType: string | null | undefined,
  data: SSEEventData | undefined
): string | null {
  if (typeof eventType !== 'string' || !eventType.trim()) return null
  const normalizedEventType = eventType.trim()
  const source = isRecord(data) ? data : {}
  const eventId = resolveEventId(source)
  if (eventId) return `event_id:${eventId}`
  return resolveStablePayloadFingerprint(normalizedEventType, source)
}

export function registerStreamEventFingerprint(
  seenFingerprints: Map<string, number>,
  fingerprint: string,
  options?: {
    now?: number
    ttlMs?: number
    maxEntries?: number
  }
): boolean {
  const now = options?.now ?? Date.now()
  const ttlMs = options?.ttlMs ?? DEFAULT_TTL_MS
  const maxEntries = options?.maxEntries ?? DEFAULT_MAX_SIZE

  for (const [key, seenAt] of seenFingerprints.entries()) {
    if (now - seenAt > ttlMs) {
      seenFingerprints.delete(key)
    }
  }

  const isDuplicate = seenFingerprints.has(fingerprint)
  seenFingerprints.set(fingerprint, now)

  if (seenFingerprints.size > maxEntries) {
    const staleOrder = [...seenFingerprints.entries()].sort((a, b) => a[1] - b[1])
    while (seenFingerprints.size > maxEntries && staleOrder.length > 0) {
      const oldest = staleOrder.shift()
      if (!oldest) break
      seenFingerprints.delete(oldest[0])
    }
  }

  return isDuplicate
}
