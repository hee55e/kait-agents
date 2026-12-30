import type { TraceNode } from './model/types'

export interface ToolActionDescriptor {
  action: string
  label: string
  source: string
}

const PRIMARY_ACTION_KEYS = ['action', 'operation', 'fn', 'mode', 'kind'] as const
const REQUEST_KEYS = ['request', 'payload', 'data'] as const
const SUB_ACTION_KEYS = ['goal_action', 'kind', 'fn', 'mode', 'target_type'] as const
const OPERATION_PAYLOAD_KEYS = [
  'open',
  'click',
  'find',
  'screenshot',
  'search_query',
  'image_query',
  'finance',
  'weather',
  'sports',
  'time',
] as const

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function parseRecordLike(value: unknown): Record<string, unknown> | null {
  if (isRecord(value)) return value
  if (typeof value !== 'string') return null
  const trimmed = value.trim()
  if (!trimmed.startsWith('{') || !trimmed.endsWith('}')) return null
  try {
    const parsed = JSON.parse(trimmed) as unknown
    return isRecord(parsed) ? parsed : null
  } catch {
    return null
  }
}

function normalizeToken(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function getNestedRecord(record: Record<string, unknown>, key: string): Record<string, unknown> | null {
  return parseRecordLike(record[key])
}

function pickPrimaryAction(record: Record<string, unknown>, sourcePrefix = ''): ToolActionDescriptor | null {
  for (const key of PRIMARY_ACTION_KEYS) {
    const action = normalizeToken(record[key])
    if (!action) continue
    const subAction = pickSubAction(record, key)
    return {
      action,
      label: subAction ? `${action} · ${subAction}` : action,
      source: `${sourcePrefix}${key}`,
    }
  }
  return null
}

function pickSubAction(record: Record<string, unknown>, primaryKey: string): string | null {
  for (const key of SUB_ACTION_KEYS) {
    if (key === primaryKey) continue
    const value = normalizeToken(record[key])
    if (value) return value
  }
  const goal = getNestedRecord(record, 'goal')
  if (goal) {
    const goalAction = normalizeToken(goal.goal_action)
    if (goalAction) return goalAction
  }
  return null
}

function pickOperationPayloadKey(record: Record<string, unknown>, sourcePrefix = ''): ToolActionDescriptor | null {
  for (const key of OPERATION_PAYLOAD_KEYS) {
    if (record[key] === undefined) continue
    return {
      action: key,
      label: key,
      source: `${sourcePrefix}${key}`,
    }
  }
  return null
}

export function resolveToolActionDescriptor(payload: unknown): ToolActionDescriptor | null {
  const root = parseRecordLike(payload)
  if (!root) return null

  for (const key of REQUEST_KEYS) {
    const nested = getNestedRecord(root, key)
    if (!nested) continue
    const nestedAction = pickPrimaryAction(nested, `${key}.`) || pickOperationPayloadKey(nested, `${key}.`)
    if (nestedAction) return nestedAction
  }

  return pickPrimaryAction(root) || pickOperationPayloadKey(root)
}

export function getTraceNodeActionLabel(node: Pick<TraceNode, 'metadata'>): string | null {
  const value = node.metadata?.toolActionLabel
  if (typeof value === 'string' && value.trim().length > 0) return value.trim()

  if (node.metadata?.pendingSkeleton === true) {
    const status = normalizeToken(node.metadata.status)
    return status ? `pending tool_call · ${status}` : 'pending tool_call'
  }

  return null
}
