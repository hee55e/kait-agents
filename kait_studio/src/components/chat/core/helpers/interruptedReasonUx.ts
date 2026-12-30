import { translate } from '../../../../locales'
import type { SSEEventData } from '../../contracts/sse'

export type InterruptedReasonCategory = 'cancel' | 'hitl' | 'continuation' | 'error' | 'unknown'
export type InterruptedSeverity = 'info' | 'warning' | 'error'

type UxState =
  | 'cancelled'
  | 'awaiting_human'
  | 'publication_held'
  | 'interrupted_error'
  | 'interrupted_unknown'
  | 'interrupted_post_response_warning'

const CANCEL_REASONS = new Set([
  'cancelled',
  'canceled',
  'user_cancelled',
  'user_canceled',
  'client_cancelled',
  'client_canceled',
  'client_abort',
  'backend_shutdown',
  'server_shutdown',
  'process_shutdown',
])

const USER_ACTION_CANCEL_REASONS = new Set([
  'user_cancelled',
  'user_canceled',
  'client_cancelled',
  'client_canceled',
  'client_abort',
])

const HITL_REASONS = new Set([
  'hitl',
  'approval',
  'await_input',
  'await_choice',
  'interrupt',
])


// A held publication is not an interruption failure: the backend deliberately
// withholds the answer until pending evidence arrives and does not persist it
// (interrupted_policy.continuation.persist_mode = "never"). The backend already
// declares ux_state "publication_held" for it, so the surface must be able to
// name that state instead of collapsing it into an unknown interruption.
const CONTINUATION_REASONS = new Set(['goal_publication_held'])

const ERROR_REASON_KEYWORDS = [
  'error',
  'timeout',
  'failed',
  'failure',
  'exception',
  'rate_limit',
  'token_limit',
  'token_error',
  'resource_exhausted',
  'byte_budget',
  'message_too_big',
]


const PROVIDER_OVERLOAD_REASONS = new Set(['server_is_overloaded'])

// The request never left this machine: the outgoing body exceeded the local
// byte budget for the provider's WebSocket path. Naming it explicitly keeps the
// surface from collapsing to an unexplained INTERRUPTED badge.
const REQUEST_BYTE_BUDGET_REASONS = new Set([
  'request_byte_budget_exceeded',
  'codex_request_byte_budget_exceeded',
])

// Older envelopes expose only the typed exception in retry provenance.
const BYTE_BUDGET_EXCEPTION = 'codexrequestbytebudgetexceeded'

// Reasons that name the transport lane rather than a cause. When the same
// terminal payload carries a specific typed cause, that cause is the better
// label: "provider_stream_error" alone leaves the owner an unexplained error.
const TRANSPORT_LANE_REASONS = new Set([
  'provider_stream_error',
  'stream_error',
  'error_stream',
])

const FALLBACK_POLICY_BY_CATEGORY: Record<
  InterruptedReasonCategory,
  {
    ux_state: UxState
    ux_severity: InterruptedSeverity
    user_action: string
  }
> = {
  cancel: {
    ux_state: 'cancelled',
    ux_severity: 'info',
    user_action: 'none',
  },
  hitl: {
    ux_state: 'awaiting_human',
    ux_severity: 'warning',
    user_action: 'resolve_hitl',
  },
  error: {
    ux_state: 'interrupted_error',
    ux_severity: 'error',
    user_action: 'retry_or_wait',
  },
  continuation: {
    ux_state: 'publication_held',
    ux_severity: 'warning',
    user_action: 'wait_or_retry',
  },
  unknown: {
    ux_state: 'interrupted_unknown',
    ux_severity: 'warning',
    user_action: 'review',
  },
}

const BADGE_BY_CATEGORY: Record<InterruptedReasonCategory, string> = {
  cancel: 'CANCELLED',
  hitl: 'HITL',
  continuation: 'HELD',
  error: 'ERROR',
  unknown: 'INTERRUPTED',
}

const MESSAGE_BY_STATE: Record<UxState, string> = {
  cancelled: 'Execution was cancelled.',
  awaiting_human: 'Execution is waiting for human approval or input.',
  publication_held:
    'This answer was held until pending evidence arrived, so it was not saved to this conversation. The follow-up turn publishes the answer.',
  interrupted_error: 'Execution was interrupted by an error. Retry after resolving the issue.',
  interrupted_unknown: 'Execution was interrupted for an unknown reason. Review and continue.',
  interrupted_post_response_warning:
    'The visible assistant response was saved, but the provider stream ended before terminal confirmation. Review the saved response and retry if needed.',
}

interface KnownReasonUx {
  uxState: UxState
  severity: InterruptedSeverity
  userAction: string
  title?: string
  badge?: string
  message: string
}

function toFiniteNumber(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

function toNonnegativeInteger(value: unknown): number | null {
  const numberValue = toFiniteNumber(value)
  return numberValue !== null && numberValue >= 0 && Number.isInteger(numberValue) ? numberValue : null
}

function hasProviderOverloadRetryExhaustionEvidence(
  streamError: Record<string, unknown> | null
): boolean {
  if (!streamError) return false
  const receiptReason = normalizeReason(streamError.reason)
  const provider = normalizeReason(streamError.provider)
  const providerErrorCode = normalizeReason(streamError.provider_error_code)
  const providerRetryReason = normalizeReason(streamError.provider_retry_reason)
  const cutoffFaultDomain = normalizeReason(streamError.stream_cutoff_fault_domain)
  const cutoffKind = normalizeReason(streamError.stream_cutoff_kind)
  const attemptCount = toNonnegativeInteger(streamError.provider_retry_attempt_count)
  const reasonAttemptCount = toNonnegativeInteger(streamError.provider_retry_reason_attempt_count)
  const retryLimit = toNonnegativeInteger(streamError.provider_retry_limit)
  const attemptBudgetExhausted = streamError.provider_retry_attempt_budget_exhausted
  const wallClockBudgetExhausted = streamError.provider_retry_wall_clock_budget_exhausted
  if (
    attemptCount === null ||
    reasonAttemptCount === null ||
    retryLimit === null ||
    typeof attemptBudgetExhausted !== 'boolean' ||
    typeof wallClockBudgetExhausted !== 'boolean'
  ) {
    return false
  }
  if (attemptCount < reasonAttemptCount) return false

  const expectedExhaustionReason = attemptBudgetExhausted
    ? wallClockBudgetExhausted
      ? 'attempt_and_wall_clock_budget'
      : 'attempt_budget'
    : wallClockBudgetExhausted
      ? 'wall_clock_budget'
      : null
  if (!expectedExhaustionReason) return false
  if (normalizeReason(streamError.provider_retry_budget_exhaustion_reason) !== expectedExhaustionReason) {
    return false
  }
  if (attemptBudgetExhausted !== (reasonAttemptCount >= retryLimit)) return false

  return (
    receiptReason === 'provider_api_retry_exhausted' &&
    provider === 'openai' &&
    providerErrorCode === 'server_is_overloaded' &&
    providerRetryReason === 'overload' &&
    cutoffFaultDomain === 'provider_api' &&
    cutoffKind === 'provider_api_retry_exhausted_before_payload' &&
    streamError.provider_retry_exhausted === true &&
    streamError.partial_output_preserved === false &&
    streamError.emitted_payload_count === 0 &&
    streamError.safe_to_non_stream_recreate === true
  )
}

function hasProviderOverloadSignal(
  reason: string,
  streamError: Record<string, unknown> | null
): boolean {
  if (PROVIDER_OVERLOAD_REASONS.has(reason)) return true
  if (!streamError) return false
  for (const key of ['reason', 'normalized_reason', 'code', 'error_code', 'provider_error_code']) {
    if (PROVIDER_OVERLOAD_REASONS.has(normalizeReason(streamError[key]))) return true
  }
  for (const key of ['error', 'message', 'detail']) {
    const value = toText(streamError[key])
    if (value && deriveReasonFromDiagnosticText(value) === 'server_is_overloaded') return true
  }
  return false
}

function resolveKnownReasonUx(
  reason: string,
  streamError: Record<string, unknown> | null,
  hasRenderableProgress: boolean,
  providerOverloadObserved: boolean
): KnownReasonUx | null {
  if (hasProviderOverloadRetryExhaustionEvidence(streamError)) {
    const retryCount = toFiniteNumber(streamError?.provider_retry_reason_attempt_count)
    const retryLimit = toFiniteNumber(streamError?.provider_retry_limit)
    const retrySummary = retryCount !== null && retryLimit !== null
      ? ` (${retryCount}/${retryLimit})`
      : ''
    return {
      uxState: 'interrupted_error',
      severity: 'error',
      userAction: 'retry_or_wait',
      title: 'OpenAI overloaded — retries exhausted',
      badge: 'OVERLOADED',
      message: `OpenAI is overloaded — retries exhausted${retrySummary}. Wait briefly, then retry.`,
    }
  }
  if (isRequestByteBudgetReason(reason)) {
    return {
      uxState: 'interrupted_error',
      severity: 'error',
      userAction: 'review',
      title: translate('chat.message.requestByteBudgetTitle', 'en'),
      badge: translate('chat.message.requestByteBudgetBadge', 'en'),
      message: translate('chat.message.requestByteBudgetMessage', 'en'),
    }
  }
  if (!providerOverloadObserved) return null
  if (hasRenderableProgress) {
    return {
      uxState: 'interrupted_post_response_warning',
      severity: 'warning',
      userAction: 'review_or_retry',
      message:
        'The provider is temporarily overloaded. The visible partial response was saved; review it and retry or continue if needed.',
    }
  }
  return {
    uxState: 'interrupted_error',
    severity: 'error',
    userAction: 'retry_or_wait',
    message: 'The provider is temporarily overloaded. Wait briefly, then retry.',
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function toText(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const trimmed = value.trim()
  return trimmed.length > 0 ? trimmed : null
}


function toBoolean(value: unknown): boolean | null {
  return typeof value === 'boolean' ? value : null
}

function normalizeReason(reason: unknown): string {
  return String(reason || '').trim().toLowerCase()
}

export function isRequestByteBudgetReason(reason: unknown): boolean {
  const normalized = toText(reason)?.toLowerCase() ?? ''
  return REQUEST_BYTE_BUDGET_REASONS.has(normalized) || normalized === BYTE_BUDGET_EXCEPTION
}

function deriveRequestByteBudgetReason(
  streamError: Record<string, unknown> | null
): string | null {
  if (!streamError) return null
  for (const key of [
    'error_type',
    'transport_failure_reason',
    'reason',
    'normalized_reason',
    'code',
    'error_code',
    'provider_error_code',
  ]) {
    if (isRequestByteBudgetReason(streamError[key])) return 'request_byte_budget_exceeded'
  }
  const last = Array.isArray(streamError.retry_provenance) ? streamError.retry_provenance.at(-1) : null
  return isRecord(last) && last.stage === 'transport_non_retryable_before_payload'
    && isRequestByteBudgetReason(last.error_type) ? 'request_byte_budget_exceeded' : null
}

function normalizeCategory(category: unknown): InterruptedReasonCategory | null {
  const value = String(category || '').trim().toLowerCase()
  if (
    value === 'cancel' ||
    value === 'hitl' ||
    value === 'continuation' ||
    value === 'error' ||
    value === 'unknown'
  ) {
    return value
  }
  return null
}

function classifyReason(reason: string): InterruptedReasonCategory {
  if (!reason) return 'unknown'
  if (CANCEL_REASONS.has(reason)) return 'cancel'
  if (HITL_REASONS.has(reason)) return 'hitl'
  if (CONTINUATION_REASONS.has(reason)) return 'continuation'

  if (PROVIDER_OVERLOAD_REASONS.has(reason)) return 'error'
  if (isRequestByteBudgetReason(reason)) return 'error'
  if (ERROR_REASON_KEYWORDS.some((keyword) => reason.includes(keyword))) return 'error'
  return 'unknown'
}

function isGenericReason(reason: string): boolean {
  return !reason || reason === 'unknown' || reason === 'interrupted' || reason === 'error'
}

export function isUnspecificInterruptionReason(value: unknown): boolean {
  const reason = normalizeReason(value)
  return isGenericReason(reason) || reason === 'pipeline_interrupted' || TRANSPORT_LANE_REASONS.has(reason)
}

export function isPipelineInterruptedBlock(value: unknown): value is Record<string, unknown> {
  return isRecord(value) && value.type === 'api_response' && value.variant === 'pipeline_interrupted'
}

export function readInterruptionBlockReason(block: Record<string, unknown>): string | null {
  return toText(block.reason) || (isRecord(block.result) ? toText(block.result.reason) : null)
}

function deriveReasonFromDiagnosticText(text: string): string | null {
  const normalized = text.trim().toLowerCase()
  if (!normalized) return null
  if (normalized.includes('timeout') || normalized.includes('timed out')) return 'error_timeout'
  if (
    normalized.includes('incomplete chunked read') ||
    normalized.includes('peer closed connection') ||
    normalized.includes('remote protocol error') ||
    normalized.includes('server disconnected without sending a response')
  ) {
    return 'error_transport'
  }
  if (
    normalized.includes('resource_exhausted') ||
    normalized.includes('rate_limit') ||
    normalized.includes('rate limit') ||
    normalized.includes('too many requests')
  ) {
    return 'error_rate_limit'
  }
  if (
    normalized.includes('token') &&
    (normalized.includes('limit') || normalized.includes('exceed') || normalized.includes('length'))
  ) {
    return 'error_token_limit'
  }
  if (normalized.includes('overloaded')) return 'server_is_overloaded'
  if (
    normalized.includes('an error occurred while processing your request') ||
    normalized.includes('help.openai.com') ||
    normalized.includes('try again later')
  ) {
    return 'error_provider'
  }
  return ERROR_REASON_KEYWORDS.some((keyword) => normalized.includes(keyword)) ? 'error_stream' : null
}

function deriveReasonFromStreamError(streamError: Record<string, unknown> | null): string | null {
  if (!streamError) return null
  let genericReason: string | null = null
  for (const key of ['reason', 'normalized_reason', 'code', 'error_code']) {
    const value = toText(streamError[key])
    if (!value) continue
    const normalized = normalizeReason(value)
    if (!isGenericReason(normalized)) return normalized
    genericReason = genericReason || normalized
  }
  let diagnosticTextObserved = false
  for (const key of ['error', 'message', 'detail']) {
    const value = toText(streamError[key])
    if (!value) continue
    diagnosticTextObserved = true
    const derived = deriveReasonFromDiagnosticText(value)
    if (derived) return derived
  }
  return diagnosticTextObserved ? 'error_stream' : genericReason
}

const TERMINAL_PROVIDER_RETRY_RECEIPT_KEYS = [
  'provider',
  'provider_error_code',
  'provider_retry_reason',
  'provider_retry_attempt_count',
  'provider_retry_reason_attempt_count',
  'provider_retry_limit',
  'provider_retry_elapsed_seconds',
  'provider_retry_projected_elapsed_seconds',
  'provider_retry_wall_clock_seconds',
  'provider_retry_exhausted',
  'provider_retry_attempt_budget_exhausted',
  'provider_retry_wall_clock_budget_exhausted',
  'provider_retry_budget_exhaustion_reason',
  'stream_cutoff_fault_domain',
  'stream_cutoff_kind',
  'emitted_payload_count',
  'partial_output_preserved',
  'safe_to_non_stream_recreate',
] as const

function resolveFlatTerminalProviderDiagnostic(
  errorInfo: Record<string, unknown>
): Record<string, unknown> | null {
  const diagnostic: Record<string, unknown> = {}
  const receiptReason = toText(errorInfo.provider_retry_receipt_reason)
  for (const key of [
    'normalized_reason',
    'code',
    'error_code',
    'error_type',
    'transport_failure_reason',
    'retry_provenance',
    'message',
    'error',
    'detail',
    'details',
    ...TERMINAL_PROVIDER_RETRY_RECEIPT_KEYS,
  ] as const) {
    if (isPresentValue(errorInfo[key])) diagnostic[key] = errorInfo[key]
  }

  const fallbackReason = toText(errorInfo.reason)
  if (receiptReason || fallbackReason) diagnostic.reason = receiptReason || fallbackReason
  return Object.keys(diagnostic).length > 0 ? diagnostic : null
}

function resolveStreamError(data: SSEEventData | undefined): Record<string, unknown> | null {
  const metadata = (data as Record<string, unknown> | undefined)?.metadata
  if (isRecord(metadata) && isRecord(metadata.stream_error)) return metadata.stream_error

  const errorInfo = (data as Record<string, unknown> | undefined)?.error_info
  if (isRecord(errorInfo)) {
    if (isRecord(errorInfo.stream_error)) return errorInfo.stream_error
    return resolveFlatTerminalProviderDiagnostic(errorInfo)
  }

  return null
}

function isPresentValue(value: unknown): boolean {
  return value !== undefined && value !== null && value !== ''
}

export interface InterruptedReasonUxContext {
  reason: string
  category: InterruptedReasonCategory
  severity: InterruptedSeverity
  uxState: string
  userAction: string
  title: string
  badge: string
  message: string
  reasonPolicy: Record<string, unknown>
  openaiResponseId: string | null
  responseStatus: string | null
  terminalEventObserved: boolean | null
  responseLifecycleTerminalEventObserved: boolean | null
  providerErrorEventObserved: boolean | null
  streamEndCause: string | null
  requestId: string | null
  retryProvenance: Array<Record<string, unknown>>
  streamError: Record<string, unknown> | null
}

export function resolveInterruptedReasonUx(
  data: SSEEventData | undefined
): InterruptedReasonUxContext {
  const rawReason = normalizeReason(data?.reason)
  const streamError = resolveStreamError(data)
  // In older terminal events the last attempt can exist only at the root.
  const metadata = isRecord(data?.metadata) ? data.metadata : null
  const byteBudgetReason = deriveRequestByteBudgetReason(streamError)
    || deriveRequestByteBudgetReason({ retry_provenance: data?.retry_provenance })
    || (isRequestByteBudgetReason(metadata?.interrupt_reason) ? 'request_byte_budget_exceeded' : null)
  const streamErrorReason = byteBudgetReason || deriveReasonFromStreamError(streamError)
  const overloadRetryExhausted = hasProviderOverloadRetryExhaustionEvidence(streamError)
  const providerOverloadObserved = hasProviderOverloadSignal(rawReason, streamError)
  const preferSpecificCause = isGenericReason(rawReason) || overloadRetryExhausted
    || (Boolean(byteBudgetReason) && isUnspecificInterruptionReason(rawReason))
  const reason = preferSpecificCause && streamErrorReason ? streamErrorReason : rawReason
  const rawPolicy = isRecord(data?.reason_policy) ? data.reason_policy : {}
  const reasonCategory = classifyReason(reason)
  const streamErrorCategory = classifyReason(streamErrorReason || '')
  const payloadCategory = normalizeCategory(data?.reason_category)
  const policyCategory = normalizeCategory(rawPolicy.category)
  const declaredSpecificCategory =
    (payloadCategory && payloadCategory !== 'unknown' ? payloadCategory : null) ||
    (policyCategory && policyCategory !== 'unknown' ? policyCategory : null)
  const inferredCategory = overloadRetryExhausted || providerOverloadObserved
    ? 'error'
    : reasonCategory !== 'unknown'
      ? reasonCategory
      : streamErrorCategory
  const category =
    declaredSpecificCategory ||
    (inferredCategory !== 'unknown' ? inferredCategory : null) ||
    payloadCategory ||
    policyCategory ||
    'unknown'
  const correctedFromDeclaredUnknown =
    !declaredSpecificCategory &&
    (payloadCategory === 'unknown' || policyCategory === 'unknown') &&
    category !== 'unknown'
  const hasRenderableProgress = toBoolean(rawPolicy.has_renderable_progress) === true
  const knownReasonUx = category === 'error'
    ? resolveKnownReasonUx(reason, streamError, hasRenderableProgress, providerOverloadObserved)
    : null

  const fallbackPolicy = FALLBACK_POLICY_BY_CATEGORY[category]
  const severity =
    knownReasonUx?.severity ||
    (!correctedFromDeclaredUnknown
      ? (toText(rawPolicy.ux_severity) as InterruptedSeverity | null)
      : null) ||
    fallbackPolicy.ux_severity
  const uxState =
    knownReasonUx?.uxState ||
    (!correctedFromDeclaredUnknown ? (toText(rawPolicy.ux_state) as UxState | null) : null) ||
    fallbackPolicy.ux_state
  const userAction =
    knownReasonUx?.userAction ||
    (!correctedFromDeclaredUnknown ? toText(rawPolicy.user_action) : null) ||
    fallbackPolicy.user_action

  const interruptedMessage = toText((data as Record<string, unknown> | undefined)?.interrupted_message)
  const messageFromPayload =
    toText(data?.message) ||
    toText((data?.error as { message?: unknown } | undefined)?.message) ||
    toText(data?.error) ||
    toText(streamError?.message) ||
    toText(streamError?.error) ||
    interruptedMessage ||
    toText(rawPolicy.ui_message)
  const trustedKnownReasonMessage = !correctedFromDeclaredUnknown
    ? toText(rawPolicy.ui_message)
    : null

  const genericFallbackMessage = MESSAGE_BY_STATE[uxState] || MESSAGE_BY_STATE[fallbackPolicy.ux_state]
  const fallbackMessage =
    uxState === 'cancelled' && USER_ACTION_CANCEL_REASONS.has(reason)
      ? 'Execution was cancelled by user action.'
      : genericFallbackMessage
  const title =
    knownReasonUx?.title ||
    toText((data as Record<string, unknown> | undefined)?.title) ||
    toText(rawPolicy.ui_title) ||
    'Pipeline interrupted'
  const badge =
    knownReasonUx?.badge ||
    toText((data as Record<string, unknown> | undefined)?.interrupted_badge) ||
    toText(rawPolicy.ui_badge) ||
    BADGE_BY_CATEGORY[category]
  const message =
    knownReasonUx?.message ||
    trustedKnownReasonMessage ||
    messageFromPayload ||
    (reason ? `${fallbackMessage} (reason: ${reason})` : fallbackMessage)

  const rawRetryProvenance = Array.isArray((data as Record<string, unknown> | undefined)?.retry_provenance)
    ? (((data as Record<string, unknown> | undefined)?.retry_provenance as Array<Record<string, unknown>>) || [])
    : Array.isArray((data?.metadata as Record<string, unknown> | undefined)?.retry_provenance)
      ? ((((data?.metadata as Record<string, unknown> | undefined)?.retry_provenance as Array<Record<string, unknown>>) || []))
      : Array.isArray(streamError?.retry_provenance)
        ? ((streamError?.retry_provenance as Array<Record<string, unknown>>) || [])
      : []
  const retryProvenance = rawRetryProvenance.filter((item) => isRecord(item))
  const termination = isRecord(streamError?.processor_termination) ? streamError.processor_termination : null
  const summaryTerminal = termination?.termination_class === 'compaction_summary_failed'
    && termination.termination_owner === 'execution_pipeline'
    && termination.current_runtime === true
    && termination.recoverable === false
  // Summary generation is a separate request; cumulative metadata can still
  // name the successful tool turn before compaction, not this failed response.
  const notSent = isRequestByteBudgetReason(reason)
  const openaiResponseId = notSent ? null : summaryTerminal
    ? toText(streamError?.openai_response_id)
    : toText((data as Record<string, unknown> | undefined)?.openai_response_id) ||
      toText((data?.metadata as Record<string, unknown> | undefined)?.openai_response_id) ||
      toText(streamError?.openai_response_id)
  const responseStatus = notSent ? null : summaryTerminal
    ? toText(streamError?.response_status)
    : toText((data as Record<string, unknown> | undefined)?.response_status) ||
      toText((data?.metadata as Record<string, unknown> | undefined)?.response_status) ||
      toText(streamError?.response_status)

  const rawTerminalEventObserved =
    toBoolean((data as Record<string, unknown> | undefined)?.terminal_event_observed) ??
    toBoolean((data?.metadata as Record<string, unknown> | undefined)?.terminal_event_observed) ??
    toBoolean(streamError?.terminal_event_observed)
  const rawResponseLifecycleTerminalEventObserved =
    toBoolean((data as Record<string, unknown> | undefined)?.response_lifecycle_terminal_event_observed) ??
    toBoolean((data?.metadata as Record<string, unknown> | undefined)?.response_lifecycle_terminal_event_observed) ??
    toBoolean(streamError?.response_lifecycle_terminal_event_observed)
  const terminalEventObserved = rawTerminalEventObserved ?? rawResponseLifecycleTerminalEventObserved
  const responseLifecycleTerminalEventObserved =
    rawResponseLifecycleTerminalEventObserved ?? rawTerminalEventObserved
  const providerErrorEventObserved =
    toBoolean((data as Record<string, unknown> | undefined)?.provider_error_event_observed) ??
    toBoolean((data?.metadata as Record<string, unknown> | undefined)?.provider_error_event_observed) ??
    toBoolean(streamError?.provider_error_event_observed)
  const streamEndCause =
    toText((data as Record<string, unknown> | undefined)?.stream_end_cause) ||
    toText((data?.metadata as Record<string, unknown> | undefined)?.stream_end_cause) ||
    toText(streamError?.stream_end_cause)
  const requestId =
    toText((data as Record<string, unknown> | undefined)?.request_id) ||
    toText((data?.metadata as Record<string, unknown> | undefined)?.request_id) ||
    toText(streamError?.request_id)

  const reasonPolicy: Record<string, unknown> = {
    ...rawPolicy,
    category,
    reason: reason || rawPolicy.reason || 'unknown',
    ux_state: uxState,
    ux_severity: severity,
    user_action: userAction,
  }

  return {
    reason: reason || 'unknown',
    category,
    severity,
    uxState,
    userAction,
    title,
    badge,
    message,
    reasonPolicy,
    openaiResponseId,
    responseStatus,
    terminalEventObserved,
    responseLifecycleTerminalEventObserved,
    providerErrorEventObserved,
    streamEndCause,
    requestId,
    retryProvenance,
    streamError,
  }
}

export interface InterruptedDiagnosticErrorBlock {
  type: 'error'
  content: string
  errorType?: string
  source: string
  timestamp: string
  diagnostics?: Record<string, unknown>
  details?: unknown
}

const INTERRUPTED_ERROR_DIAGNOSTIC_KEYS = [
  'reason',
  'normalized_reason',
  'code',
  'error_code',
  'provider_error_code',
  'transport_failure_reason',
  'codex_websocket_original_request_bytes',
  'codex_websocket_request_bytes',
  'codex_websocket_request_byte_budget',
  'codex_websocket_lossless_image_replacements',
  'codex_websocket_resized_image_replacements',
  'codex_websocket_resized_jpeg_replacements',
  'codex_websocket_budget_long_edge',
  'status_code',
  'param',
  'request_id',
  'openai_response_id',
  'response_status',
  'stream_end_cause',
  'retry_provenance',
  'details',
] as const

function resolveInterruptedDiagnosticSource(
  data: SSEEventData | undefined
): { source: string; diagnostic: Record<string, unknown> } | null {
  const record = data as Record<string, unknown> | undefined
  const metadata = isRecord(record?.metadata) ? record.metadata : null
  if (isRecord(metadata?.stream_error)) {
    return { source: 'pipeline_interrupted.stream_error', diagnostic: metadata.stream_error }
  }
  if (isRecord(record?.error_info)) {
    if (isRecord(record.error_info.stream_error)) {
      return { source: 'pipeline_interrupted.stream_error', diagnostic: record.error_info.stream_error }
    }
    return { source: 'pipeline_interrupted.error_info', diagnostic: record.error_info }
  }
  if (isRecord(record?.error)) {
    return { source: 'pipeline_interrupted.error', diagnostic: record.error }
  }
  return null
}

function resolveInterruptedDiagnosticMessage(
  data: SSEEventData | undefined,
  diagnosticSource: Record<string, unknown> | null
): string | null {
  for (const candidate of [
    diagnosticSource?.message,
    diagnosticSource?.error,
    diagnosticSource?.detail,
  ]) {
    const message = toText(candidate)
    if (message) return message
  }
  const directError = (data as Record<string, unknown> | undefined)?.error
  return toText(directError)
}

export function buildInterruptedDiagnosticErrorBlock(
  data: SSEEventData | undefined
): InterruptedDiagnosticErrorBlock | null {
  const resolvedSource = resolveInterruptedDiagnosticSource(data)
  const diagnosticSource = resolvedSource?.diagnostic || null
  const content = resolveInterruptedDiagnosticMessage(data, diagnosticSource)
  if (!content) return null

  const diagnostics: Record<string, unknown> = {}
  for (const key of INTERRUPTED_ERROR_DIAGNOSTIC_KEYS) {
    if (isPresentValue(diagnosticSource?.[key])) diagnostics[key] = diagnosticSource?.[key]
  }
  const rootErrorType = toText((data as Record<string, unknown> | undefined)?.error_type)
  const errorType =
    rootErrorType ||
    toText(diagnosticSource?.error_type) ||
    toText(diagnosticSource?.provider_error_code) ||
    toText(diagnosticSource?.error_code) ||
    toText(diagnosticSource?.code) ||
    toText(diagnosticSource?.reason) ||
    'ProviderStreamError'
  const details = diagnosticSource?.details

  return {
    type: 'error',
    content,
    errorType,
    source: resolvedSource?.source || 'pipeline_interrupted.error',
    timestamp: new Date().toISOString(),
    ...(Object.keys(diagnostics).length > 0 ? { diagnostics } : {}),
    ...(isPresentValue(details) ? { details } : {}),
  }
}

export interface InterruptedApiResponseResult {
  reason: string
  reason_category: InterruptedReasonCategory
  reason_policy: Record<string, unknown>
  execution_id?: unknown
  session_id?: unknown
  openai_response_id?: string
  response_status?: string
  terminal_event_observed?: boolean
  response_lifecycle_terminal_event_observed?: boolean
  provider_error_event_observed?: boolean
  stream_end_cause?: string
  request_id?: string
  retry_provenance?: Array<Record<string, unknown>>
}

export interface InterruptedApiResponseBlock {
  type: 'api_response'
  variant: 'pipeline_interrupted'
  title: string
  interrupted_badge: string
  interrupted_message: string
  interrupted_severity: InterruptedSeverity
  interrupted_user_action: string
  reason: string
  reason_category: InterruptedReasonCategory
  reason_policy: Record<string, unknown>
  result: InterruptedApiResponseResult
  timestamp: string
}

export function buildInterruptedApiResponseBlock(
  data: SSEEventData | undefined
): InterruptedApiResponseBlock {
  const context = resolveInterruptedReasonUx(data)
  const result: InterruptedApiResponseResult = {
    reason: context.reason,
    reason_category: context.category,
    reason_policy: context.reasonPolicy,
  }
  const executionId = data?.execution_id
  const sessionId = data?.session_id
  if (isPresentValue(executionId)) {
    result.execution_id = executionId
  }
  if (isPresentValue(sessionId)) {
    result.session_id = sessionId
  }
  if (context.openaiResponseId) result.openai_response_id = context.openaiResponseId
  if (context.responseStatus) result.response_status = context.responseStatus

  if (context.terminalEventObserved !== null) result.terminal_event_observed = context.terminalEventObserved
  if (context.responseLifecycleTerminalEventObserved !== null) {
    result.response_lifecycle_terminal_event_observed = context.responseLifecycleTerminalEventObserved
  }
  if (context.providerErrorEventObserved !== null) {
    result.provider_error_event_observed = context.providerErrorEventObserved
  }
  if (context.streamEndCause) result.stream_end_cause = context.streamEndCause
  if (context.requestId) result.request_id = context.requestId
  if (context.retryProvenance.length > 0) result.retry_provenance = context.retryProvenance

  return {
    type: 'api_response',
    variant: 'pipeline_interrupted',
    title: context.title,
    interrupted_badge: context.badge,
    interrupted_message: context.message,
    interrupted_severity: context.severity,
    interrupted_user_action: context.userAction,
    reason: context.reason,
    reason_category: context.category,
    reason_policy: context.reasonPolicy,
    result,
    timestamp: new Date().toISOString(),
  }
}

export function buildInterruptedMetadataPatch(
  data: SSEEventData | undefined
): Record<string, unknown> {
  const context = resolveInterruptedReasonUx(data)
  const patch: Record<string, unknown> = {
    interrupted: true,
    reason: context.reason,
    reason_category: context.category,
    reason_policy: context.reasonPolicy,
    interrupted_reason: context.reason,
    interrupted_ux_state: context.uxState,
    interrupted_ux_severity: context.severity,
    interrupted_user_action: context.userAction,
  }
  if (context.openaiResponseId) patch.openai_response_id = context.openaiResponseId
  if (context.responseStatus) patch.response_status = context.responseStatus

  if (context.terminalEventObserved !== null) patch.terminal_event_observed = context.terminalEventObserved
  if (context.responseLifecycleTerminalEventObserved !== null) {
    patch.response_lifecycle_terminal_event_observed = context.responseLifecycleTerminalEventObserved
  }
  if (context.providerErrorEventObserved !== null) {
    patch.provider_error_event_observed = context.providerErrorEventObserved
  }
  if (context.streamEndCause) patch.stream_end_cause = context.streamEndCause
  if (context.requestId) patch.request_id = context.requestId
  if (context.retryProvenance.length > 0) patch.retry_provenance = context.retryProvenance
  return patch
}
