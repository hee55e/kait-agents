const FAILURE_STATUSES = new Set(['error', 'failed', 'failure'])
// A tool call cut off before it returned a durable result. The payload may still
// carry is_error/success:false from the synthetic closure, but "started, outcome
// unknown" is not a confirmed failure and must not render as one.
const INTERRUPTED_STATUSES = new Set(['interrupted', 'outcome_unknown', 'outcome-unknown'])

function isInterruptedRecord(value: Record<string, unknown>): boolean {
  const status = toText(value.status)?.toLowerCase()
  if (status && INTERRUPTED_STATUSES.has(status)) return true
  return value.outcome_unknown === true
}

export function isToolResultInterruptedPayload(value: unknown): boolean {
  if (!isRecord(value)) return false
  if (isInterruptedRecord(value)) return true
  return isRecord(value.result) ? isInterruptedRecord(value.result) : false
}

export function isToolResultInterruptedEventData(data: unknown): boolean {
  return isToolResultInterruptedPayload(data)
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function toText(value: unknown): string | null {
  if (typeof value === 'string') {
    const trimmed = value.trim()
    return trimmed.length > 0 ? trimmed : null
  }
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  return null
}

function hasErrorValue(value: unknown): boolean {
  if (value === null || value === undefined || value === false) return false
  if (typeof value === 'string') return value.trim().length > 0
  if (Array.isArray(value)) return value.length > 0
  if (isRecord(value)) return Object.keys(value).length > 0
  return true
}

function hasProjectionFailurePrefix(value: unknown): boolean {
  if (typeof value !== 'string') return false
  return /^\s*(ERR|ERROR|FAIL|FAILED)\b/i.test(value)
}

function hasProjectionFailureText(value: unknown): boolean {
  if (typeof value === 'string') return hasProjectionFailurePrefix(value)
  if (!Array.isArray(value)) return false
  return value.some((entry) => hasProjectionFailureText(entry))
}

function hasFailureMarker(value: unknown): boolean {
  if (!isRecord(value)) return hasProjectionFailureText(value)
  if (isInterruptedRecord(value)) return false
  const status = toText(value.status)?.toLowerCase()
  if (status && FAILURE_STATUSES.has(status)) return true
  if (value.is_error === true) return true
  if (value.success === false || value.ok === false) return true
  return hasErrorValue(value.error) || hasErrorValue(value.error_code) || hasProjectionFailureText(value.result)
}

function formatErrorObject(value: Record<string, unknown>): string | null {
  const message =
    toText(value.message) ||
    toText(value.detail) ||
    toText(value.reason) ||
    toText(value.description)
  const code = toText(value.code) || toText(value.error_code) || toText(value.type)
  if (message && code) return `${code}: ${message}`
  return message || code || null
}

export function resolveToolResultErrorText(value: unknown): string | null {
  const direct = toText(value)
  if (direct) return direct
  if (!isRecord(value)) return null
  const nestedError =
    resolveToolResultErrorText(value.error_message) ||
    resolveToolResultErrorText(value.error)
  if (nestedError) return nestedError
  return formatErrorObject(value)
}

export function isToolResultFailurePayload(value: unknown): boolean {
  return hasFailureMarker(value)
}

export function isToolResultFailureEventData(data: unknown): boolean {
  if (!isRecord(data)) return false
  if (hasFailureMarker(data)) return true
  return hasFailureMarker(data.result)
}
