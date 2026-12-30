const MAX_SIGNATURE_DEPTH = 4
const MAX_SIGNATURE_KEYS = 24
const MAX_SIGNATURE_ITEMS = 24
const MAX_SIGNATURE_STR = 240
const LARGE_TEXT_SCAN_THRESHOLD = 512
const PREVIEW_LENGTH = 48
const BINARY_SAMPLE_WINDOW_LENGTH = 12
const BINARY_SAMPLE_WINDOW_COUNT = 17
const BINARY_KEY_HINT_PATTERN = /^(content_base64|base64|binary|blob|bytes)$/i
const RAW_DIAGNOSTIC_ALWAYS_KEYS = new Set([
  '_meta',
  '_t',
  '_ui_meta',
  'logs_meta',
  'rawResponse',
  'raw_response',
  'stream_payload_sanitized',
  'stream_projection_full_result_ssot',
  'tool_result_budget',
])
const RAW_DIAGNOSTIC_SCALAR_KEYS = new Set([
  'duration_ms',
  'limits',
  'trace',
  'trace_id',
  'view',
])
const NESTED_RAW_ENVELOPE_KEYS = new Set(['result', 'output', 'final_output'])

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function looksLikeRawResultEnvelope(value: unknown): boolean {
  if (!isRecord(value)) return false
  return value.success !== undefined || value.ok !== undefined || value.meta !== undefined
}

function normalizeWhitespace(value: string): string {
  return value.replace(/\s+/g, ' ').trim()
}

function fullStringChecksum(value: string): string {
  if (!value) return '0'

  let left = 2166136261 >>> 0
  let right = 2246822519 >>> 0
  for (let index = 0; index < value.length; index += 1) {
    const code = value.charCodeAt(index)
    left ^= code
    left = Math.imul(left, 16777619) >>> 0
    right ^= (code + (index & 0xff)) >>> 0
    right = Math.imul(right, 3266489917) >>> 0
  }

  return `${left.toString(36)}:${right.toString(36)}`
}

function sampleChecksum(value: string): string {
  return fullStringChecksum(value)
}


function binarySampleChecksum(value: string): string {
  return fullStringChecksum(value)
}


function smallValueChecksum(value: string): string {
  return fullStringChecksum(value)
}


function buildBoundedSignature(kind: 'text' | 'binary', value: string): string {
  const head = value.slice(0, PREVIEW_LENGTH)
  const tail = value.length > PREVIEW_LENGTH ? value.slice(-PREVIEW_LENGTH) : ''
  const checksum = kind === 'binary'
    ? (value.length > LARGE_TEXT_SCAN_THRESHOLD ? binarySampleChecksum(value) : smallValueChecksum(value))
    : sampleChecksum(value)
  return `[${kind}:${value.length}:${checksum}:${head}:${tail}]`
}

function normalizeComparableString(value: string, keyHint = ''): string {
  if (BINARY_KEY_HINT_PATTERN.test(keyHint) || (keyHint === 'data' && value.length > LARGE_TEXT_SCAN_THRESHOLD)) {
    return buildBoundedSignature('binary', value)
  }

  if (value.length > LARGE_TEXT_SCAN_THRESHOLD) {
    return buildBoundedSignature('text', value)
  }

  const normalized = keyHint === 'text' || keyHint === '' ? normalizeWhitespace(value) : value.trim()
  if (normalized.length > MAX_SIGNATURE_STR) {
    return buildBoundedSignature('text', normalized)
  }
  return normalized
}

function normalizeComparablePayloadValue(
  value: unknown,
  depth = 0,
  keyHint = '',
  stripScalarDiagnostics = false,
): unknown {
  if (depth >= MAX_SIGNATURE_DEPTH) {
    if (typeof value === 'string') {
      return normalizeComparableString(value, keyHint)
    }
    if (typeof value === 'number' || typeof value === 'boolean') {
      return value
    }
    if (value === null || value === undefined) return undefined
    return '[max-depth]'
  }

  if (value === null || value === undefined) return undefined
  if (typeof value === 'string') return normalizeComparableString(value, keyHint)
  if (typeof value === 'number' || typeof value === 'boolean') return value

  if (Array.isArray(value)) {
    const items = value
      .slice(0, MAX_SIGNATURE_ITEMS)
      .map((item) => normalizeComparablePayloadValue(item, depth + 1, keyHint, stripScalarDiagnostics))
      .filter((item) => item !== undefined)
    if (value.length > MAX_SIGNATURE_ITEMS) {
      items.push(`omitted-items:${value.length - MAX_SIGNATURE_ITEMS}`)
    }
    return items
  }

  if (!isRecord(value)) return String(value)

  const normalized: Record<string, unknown> = {}
  const sourceKeyCount = Object.keys(value).length
  const keys = Object.keys(value)
    .filter((key) => !RAW_DIAGNOSTIC_ALWAYS_KEYS.has(key))
    .filter((key) => !(stripScalarDiagnostics && RAW_DIAGNOSTIC_SCALAR_KEYS.has(key)))
    .sort()
  keys
    .slice(0, MAX_SIGNATURE_KEYS)
    .forEach((key) => {
      const normalizedValue = normalizeComparablePayloadValue(
        value[key],
        depth + 1,
        key,
        key === 'metadata'
          || key === 'meta'
          || (NESTED_RAW_ENVELOPE_KEYS.has(key) && looksLikeRawResultEnvelope(value[key]))
      )
      if (normalizedValue !== undefined) {
        normalized[key] = normalizedValue
      }
    })
  if (keys.length > MAX_SIGNATURE_KEYS) {
    normalized.__truncated_key_count = keys.length - MAX_SIGNATURE_KEYS
  }
  if (Object.keys(normalized).length === 0 && sourceKeyCount > 0) return undefined
  return normalized
}

/**
 * Lossless comparison for chat state publication/reference reuse. Diagnostic
 * signatures below deliberately omit data and must never authorize a write skip.
 * Missing optional properties and explicit undefined are the same wire value.
 * Non-JSON objects only reuse by reference; cycles terminate without recursion.
 */
export function areChatPayloadsEqual(left: unknown, right: unknown): boolean {
  const pending: Array<readonly [unknown, unknown]> = [[left, right]]
  const visited = new WeakMap<object, WeakSet<object>>()
  while (pending.length > 0) {
    const [a, b] = pending.pop()!
    if (Object.is(a, b)) continue
    if (!a || !b || typeof a !== 'object' || typeof b !== 'object') return false
    if (Object.getPrototypeOf(a) !== Object.getPrototypeOf(b)) return false
    const arrays = Array.isArray(a) && Array.isArray(b)
    if (!arrays && Object.getPrototypeOf(a) !== Object.prototype && Object.getPrototypeOf(a) !== null) return false
    if (Array.isArray(a) !== Array.isArray(b)) return false
    if (arrays && a.length !== b.length) return false
    if (Object.getOwnPropertySymbols(a).length || Object.getOwnPropertySymbols(b).length) return false
    const seen = visited.get(a)
    if (seen?.has(b)) continue
    if (seen) seen.add(b)
    else visited.set(a, new WeakSet([b]))
    const aRecord = a as Record<string, unknown>
    const bRecord = b as Record<string, unknown>
    const aKeys = Object.keys(aRecord).filter((key) => aRecord[key] !== undefined)
    const bKeys = Object.keys(bRecord).filter((key) => bRecord[key] !== undefined)
    if (aKeys.length !== bKeys.length) return false
    for (const key of aKeys) {
      if (!Object.prototype.hasOwnProperty.call(bRecord, key)) return false
      pending.push([aRecord[key], bRecord[key]])
    }
  }
  return true
}

export function stableComparablePayloadSignature(value: unknown): string {
  if (value === null || value === undefined) return ''
  if (typeof value === 'string') return normalizeComparableString(value)

  try {
    return JSON.stringify(normalizeComparablePayloadValue(value, 0, '', true)) || ''
  } catch {
    return String(value)
  }
}
