export interface NormalizedRealtimeEvent {
  event: string
  type: string
  data: Record<string, unknown>
  [key: string]: unknown
}

const ENVELOPE_META_KEYS = new Set(['event', 'type', 'data'])

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function extractTopLevelData(payload: Record<string, unknown>): Record<string, unknown> {
  const result: Record<string, unknown> = {}
  for (const [key, value] of Object.entries(payload)) {
    if (ENVELOPE_META_KEYS.has(key)) continue
    result[key] = value
  }
  return result
}

function resolveEventType(
  payload: Record<string, unknown>,
  fallbackEventType?: string
): string | null {
  if (typeof payload.event === 'string' && payload.event.trim().length > 0) {
    return payload.event
  }
  if (typeof payload.type === 'string' && payload.type.trim().length > 0) {
    return payload.type
  }
  if (typeof fallbackEventType === 'string' && fallbackEventType.trim().length > 0) {
    return fallbackEventType
  }
  return null
}

function normalizeDataField(payload: Record<string, unknown>): Record<string, unknown> {
  const topLevelData = extractTopLevelData(payload)
  const nested = payload.data
  if (isRecord(nested)) {
    // Nested `data` is canonical. Top-level deprecated fields are merged as fallback.
    return { ...topLevelData, ...nested }
  }
  if (nested !== undefined) {
    return { ...topLevelData, value: nested }
  }
  return topLevelData
}

export function normalizeRealtimeEventPayload(
  payload: unknown,
  fallbackEventType?: string
): NormalizedRealtimeEvent | null {
  if (!isRecord(payload)) return null

  const eventType = resolveEventType(payload, fallbackEventType)
  if (!eventType) return null

  return {
    ...payload,
    event: eventType,
    type: eventType,
    data: normalizeDataField(payload),
  }
}

export function parseRealtimeEventPayload(
  payloadText: string,
  fallbackEventType?: string
): NormalizedRealtimeEvent | null {
  try {
    const parsed = JSON.parse(payloadText) as unknown
    return normalizeRealtimeEventPayload(parsed, fallbackEventType)
  } catch {
    return null
  }
}

export function decodeRealtimeTransportPayload(
  rawPayload: unknown,
  fallbackEventType?: string
): NormalizedRealtimeEvent | null {
  if (typeof rawPayload === 'string') {
    return parseRealtimeEventPayload(rawPayload, fallbackEventType)
  }
  return normalizeRealtimeEventPayload(rawPayload, fallbackEventType)
}
