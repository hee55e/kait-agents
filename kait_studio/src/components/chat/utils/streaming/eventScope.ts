import type { SSEEventData } from './contracts'

export interface StreamEventScope {
  aiInstanceId?: string | null
}

function normalizeText(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const trimmed = value.trim()
  return trimmed.length > 0 ? trimmed : null
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

export function applyStreamEventScope(
  event: SSEEventData,
  scope?: StreamEventScope,
): SSEEventData {
  const aiInstanceId = normalizeText(scope?.aiInstanceId)
  if (!aiInstanceId) return event

  const nestedData = isRecord(event.data) ? event.data : null
  const nextNestedData = nestedData ? { ...nestedData } : {}
  let changed = false

  if (!normalizeText(event.ai_instance_id)) {
    changed = true
  }

  if (!normalizeText(event.bound_ai_id)) {
    changed = true
  }

  if (!normalizeText(nextNestedData.ai_instance_id)) {
    nextNestedData.ai_instance_id = aiInstanceId
    changed = true
  }

  if (!normalizeText(nextNestedData.bound_ai_id)) {
    nextNestedData.bound_ai_id = aiInstanceId
    changed = true
  }

  if (!changed) return event

  return {
    ...event,
    ai_instance_id: normalizeText(event.ai_instance_id) || aiInstanceId,
    bound_ai_id: normalizeText(event.bound_ai_id) || aiInstanceId,
    data: nextNestedData,
  }
}
