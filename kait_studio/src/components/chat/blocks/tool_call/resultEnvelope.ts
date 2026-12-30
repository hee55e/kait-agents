function toText(value: unknown): string | undefined {
  if (typeof value === 'string') {
    const trimmed = value.trim()
    return trimmed || undefined
  }
  if (typeof value === 'number' || typeof value === 'boolean') {
    return String(value)
  }
  return undefined
}

function toNumber(value: unknown): number | undefined {
  if (typeof value === 'number' && Number.isFinite(value)) return value
  if (typeof value === 'string') {
    const parsed = Number(value)
    if (Number.isFinite(parsed)) return parsed
  }
  return undefined
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function errorTextFromValue(value: unknown): string | undefined {
  const scalar = toText(value)
  if (scalar) return scalar
  if (!isRecord(value)) return undefined

  return (
    toText(value.message) ||
    toText(value.error_message) ||
    toText(value.detail) ||
    toText(value.reason) ||
    toText(value.code)
  )
}

const FAILURE_STATUS = new Set([
  'error',
  'failed',
  'failure',
  'not_found',
  'not-found',
  'cancelled',
  'canceled',
  'timeout',
])

// A call cut off before a durable result. The synthetic closure still carries
// success:false and an error object, but "started, outcome unknown" is not a
// confirmed failure and must not render as one.
const INTERRUPTED_STATUS = new Set(['interrupted', 'outcome_unknown', 'outcome-unknown'])

function isInterruptedEnvelope(value: Record<string, unknown>, status?: string): boolean {
  if (status && INTERRUPTED_STATUS.has(status)) return true
  if (value.outcome_unknown === true) return true
  if (value.interrupted === true) return true
  return Boolean(toText(value.interrupted_reason))
}

export interface ResultEnvelopeState {
  failure: boolean
  interrupted?: boolean
  status?: string
  errorText?: string
  messageText?: string
  errorCode?: string
  retryAfterMs?: number
}

export function resolveResultEnvelopeState(value: unknown): ResultEnvelopeState {
  if (!isRecord(value)) {
    return {
      failure: false,
    }
  }

  const status = toText(value.status)?.toLowerCase()
  const interrupted = isInterruptedEnvelope(value, status)
  const directError =
    errorTextFromValue(value.error) ||
    toText(value.error_message) ||
    errorTextFromValue(value.process_error)
  const messageText =
    toText(value.message) ||
    toText(value.detail) ||
    toText(value.reason) ||
    toText(value.output_summary) ||
    errorTextFromValue(value.process_error)
  const failure =
    !interrupted && (
      Boolean(directError) ||
      value.success === false ||
      value.ok === false ||
      (status ? FAILURE_STATUS.has(status) : false)
    )

  return {
    failure,
    interrupted,
    status,
    // An interrupted call has no confirmed error: the synthetic closure's error
    // object is not a failure report, so consumers must not paint it as one.
    errorText: interrupted ? undefined : (directError || (failure ? messageText : undefined)),
    messageText,
    errorCode: toText(value.error_code) || toText(value.code) || (isRecord(value.error) ? toText(value.error.code) : undefined),
    retryAfterMs: toNumber(value.retry_after_ms),
  }
}

export function resolveResultFallbackText(value: unknown): string | undefined {
  const directText = toText(value)
  if (directText) return directText

  if (!isRecord(value)) return undefined

  const envelope = resolveResultEnvelopeState(value)
  if (envelope.errorText) return envelope.errorText

  const candidateKeys = ['message', 'detail', 'reason', 'output', 'stdout', 'stderr', 'result', 'process_error']
  for (const key of candidateKeys) {
    const text = errorTextFromValue(value[key])
    if (text) return text
  }

  return undefined
}
