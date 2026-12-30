export type TraceKeySource = 'execution_id' | 'turn_id'

export interface TraceIdentity {
  source: TraceKeySource
  key: string
  executionId?: string
  turnId?: string
}

const TRACE_ID_SOURCE_KEYS = ['metadata', 'data', 'payload', 'checkpoint_payload', 'response_metadata'] as const
const EXECUTION_ID_KEYS = ['execution_id', 'executionId'] as const
const TURN_ID_KEYS = ['turn_id', 'turnId'] as const
const TRACE_KEY_KEYS = ['trace_key', 'traceKey'] as const

type GenericRecord = Record<string, unknown>

function asRecord(value: unknown): GenericRecord | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  return value as GenericRecord
}

function pickString(record: GenericRecord | null, keys: readonly string[]): string | null {
  if (!record) return null
  for (const key of keys) {
    const raw = record[key]
    if (typeof raw !== 'string') continue
    const trimmed = raw.trim()
    if (trimmed.length > 0) return trimmed
  }
  return null
}

function collectTraceSourceRecords(root: unknown): GenericRecord[] {
  const records: GenericRecord[] = []
  const queue: Array<{ value: unknown; depth: number }> = [{ value: root, depth: 0 }]
  const visited = new Set<GenericRecord>()

  while (queue.length > 0) {
    const current = queue.shift()
    if (!current) continue
    const record = asRecord(current.value)
    if (!record || visited.has(record)) continue
    visited.add(record)
    records.push(record)
    if (current.depth >= 2) continue
    TRACE_ID_SOURCE_KEYS.forEach((field) => {
      queue.push({ value: record[field], depth: current.depth + 1 })
    })
  }

  return records
}

export function resolveTraceIdentityFromUnknown(value: unknown): TraceIdentity | null {
  const records = collectTraceSourceRecords(value)
  let executionId: string | null = null
  let turnId: string | null = null
  let traceKey: string | null = null

  for (const record of records) {
    if (!executionId) executionId = pickString(record, EXECUTION_ID_KEYS)
    if (!turnId) turnId = pickString(record, TURN_ID_KEYS)
    if (!traceKey) traceKey = pickString(record, TRACE_KEY_KEYS)
    if (executionId && turnId && traceKey) break
  }

  if (!executionId && !turnId && traceKey) {
    if (traceKey.startsWith('execution_id:')) {
      executionId = traceKey.slice('execution_id:'.length).trim() || null
    } else if (traceKey.startsWith('execution:')) {
      executionId = traceKey.slice('execution:'.length).trim() || null
    } else if (traceKey.startsWith('turn_id:')) {
      turnId = traceKey.slice('turn_id:'.length).trim() || null
    } else if (traceKey.startsWith('turn:')) {
      turnId = traceKey.slice('turn:'.length).trim() || null
    }
  }

  if (executionId) {
    return {
      source: 'execution_id',
      key: `execution_id:${executionId}`,
      executionId,
      turnId: turnId || undefined,
    }
  }

  if (turnId) {
    return {
      source: 'turn_id',
      key: `turn_id:${turnId}`,
      turnId,
    }
  }

  return null
}

export function buildTraceId(
  traceNamespace: string,
  identity: TraceIdentity
): string {
  return `${traceNamespace}:${identity.key}`
}

export function applyTraceIdentityToMetadata(
  metadata: unknown,
  identity: TraceIdentity | null
): Record<string, unknown> | undefined {
  const base = asRecord(metadata)
  if (!identity) return base || undefined

  const baseline = base || {}
  const next: Record<string, unknown> = { ...baseline }
  let changed = false

  const setField = (key: string, value: string | undefined): void => {
    if (!value) return
    if (next[key] === value) return
    next[key] = value
    changed = true
  }

  setField('execution_id', identity.executionId)
  setField('turn_id', identity.turnId)
  setField('trace_key', identity.key)
  setField('trace_key_source', identity.source)

  if (!changed) {
    return base || undefined
  }
  return next
}
