import { normalizeAskQuestions } from '../../hitl/intentSummary'
import type { HITLRequest } from '../types'

/**
 * Single owner of the HITL request field contract.
 *
 * A HITL request reaches the screen through several transports — the live SSE
 * `awaiting_input` event, the session summary, the session runtime poll and the
 * execution status poll — and each of them carries a *different subset* of the
 * request. Historically each transport kept its own hand-written field list, so
 * adding a field meant editing three whitelists plus an equivalence guard, and
 * missing one dropped the field silently with no error (2026-07-30: an ASK
 * question set rendered as an approval card with no options for exactly this
 * reason).
 *
 * Two rules keep that class of bug out:
 *
 *  1. **One field list.** Every transport projects through
 *     `toHitlRequestFromActionabilityPayload`, and the equivalence check derives
 *     its comparison from the same list, so the two cannot drift apart.
 *  2. **Projection remains partial, so projections merge — they never substitute.**
 *     Current runtime actionability can carry Graph `checkpoint_id` and the
 *     decision fields, but older or narrower transports can still omit them.
 *     `mergeHitlRequest` keeps what an incoming projection could not know, and
 *     only starts fresh when the capability identity itself changes.
 */

function extractString(value: unknown): string | undefined {
  return typeof value === 'string' ? value : undefined
}

function extractNumber(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isFinite(value) ? value : undefined
}

function extractStringList(value: unknown): string[] | undefined {
  if (!Array.isArray(value)) return undefined
  const items = value.filter((item): item is string => typeof item === 'string')
  return items.length > 0 ? items : undefined
}

function extractRecord(value: unknown): Record<string, unknown> | undefined {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : undefined
}

/**
 * Fields compared when deciding whether two projections describe the same
 * request state. Derived from `HITLRequest`, so a field added to the projection
 * is compared here too — an identity-only check would treat "the same request,
 * but now carrying its questions" as no change and drop the write that first
 * carries them.
 */
const COMPARABLE_SCALAR_FIELDS = [
  'checkpoint_id',
  'issuer',
  'tool_name',
  'risk_level',
  'message',
  'source_node_id',
  'continue_node_id',
  'reject_node_id',
  'status',
  'status_message',
] as const

/**
 * Pure projection: the same payload always yields the same request. `receivedAt`
 * is stamped by whoever writes the request into the store, not here — a parser
 * that reads the clock cannot be compared or tested without freezing time.
 */
export function toHitlRequestFromActionabilityPayload(
  payload: Record<string, unknown> | null | undefined,
): HITLRequest | null {
  if (!payload) return null
  const interruptType = extractString(payload.interrupt_type) ?? extractString(payload.input_type)
  const questions = normalizeAskQuestions(payload.questions)
  return {
    resume_token: extractString(payload.action_token) ?? extractString(payload.resume_token),
    execution_id: extractString(payload.execution_id),
    session_id: extractString(payload.session_id),
    checkpoint_id: extractString(payload.checkpoint_id),
    issuer: extractString(payload.issuer),
    tool_name: extractString(payload.tool_name),
    risk_level: extractString(payload.risk_level),
    message: extractString(payload.message),
    interrupt_type: interruptType,
    input_type: interruptType,
    questions: questions.length > 0 ? questions : undefined,
    choices: extractStringList(payload.choices),
    pending_output: payload.pending_output ?? undefined,
    skeleton_args: extractRecord(payload.skeleton_args),
    source_node_id: extractString(payload.source_node_id) ?? extractString(payload.node_id),
    continue_node_id: extractString(payload.continue_node_id),
    reject_node_id: extractString(payload.reject_node_id),
    timeout_seconds: extractNumber(payload.timeout_seconds),
    status: extractString(payload.status),
    status_message: extractString(payload.status_message),
  }
}

/**
 * Question-set signature used by the equivalence check. Identity alone cannot
 * see a payload that gained its questions on a later projection, and treating
 * that as "no change" would drop the write that first carries the options.
 */
function buildQuestionSignature(value: Partial<HITLRequest> | null | undefined): string {
  const questions = Array.isArray(value?.questions) ? value?.questions ?? [] : []
  if (questions.length === 0) return ''
  return questions
    .map((question) => [
      question.header,
      question.question,
      question.multi_select ? '1' : '0',
      (question.options || []).map((option) => option.label).join(','),
    ].join('~'))
    .join('|')
}

function stableStringifyRecord(value: unknown): string {
  if (value === null || typeof value !== 'object') {
    return JSON.stringify(value) ?? ''
  }
  if (Array.isArray(value)) {
    return `[${value.map((item) => stableStringifyRecord(item)).join(',')}]`
  }
  const record = value as Record<string, unknown>
  return `{${Object.keys(record)
    .sort()
    .map((key) => `${JSON.stringify(key)}:${stableStringifyRecord(record[key])}`)
    .join(',')}}`
}

/**
 * Signature for the projected tool arguments. Like the question set, arguments
 * can arrive only on a later, richer projection (runtime actionability carries
 * them after a restart). Comparing them here keeps the write that first
 * carries them from being dropped as "no change".
 */
function buildSkeletonArgsSignature(value: Partial<HITLRequest> | null | undefined): string {
  const record = extractRecord(value?.skeleton_args)
  if (!record) return ''
  return stableStringifyRecord(record)
}

export function buildHitlRequestIdentity(value: Partial<HITLRequest> | null | undefined): string {
  if (!value) return ''
  const resumeToken = typeof value.resume_token === 'string' ? value.resume_token.trim() : ''
  const executionId = typeof value.execution_id === 'string' ? value.execution_id.trim() : ''
  const sessionId = typeof value.session_id === 'string' ? value.session_id.trim() : ''
  return [resumeToken, executionId, sessionId].join('|')
}

export type HitlDecisionRoute = 'registry' | 'graph' | 'missing'

/**
 * Resolve through the authority that owns the request, not merely whichever
 * identity fields happen to be present. A recursion wait can carry both a live
 * registry token and a durable `rhitl_*` checkpoint; that checkpoint belongs to
 * the recursion namespace and must never be sent to Graph `/conversation/resume`.
 */
export function resolveHitlDecisionRoute(
  request: Partial<HITLRequest> | null | undefined,
  options: { hasAnswer?: boolean } = {},
): HitlDecisionRoute {
  if (!request) return 'missing'

  const resumeToken = typeof request.resume_token === 'string' ? request.resume_token.trim() : ''
  const checkpointId = typeof request.checkpoint_id === 'string' ? request.checkpoint_id.trim() : ''
  const issuer = typeof request.issuer === 'string' ? request.issuer.trim().toLowerCase() : ''

  if (
    resumeToken &&
    (
      options.hasAnswer ||
      issuer === 'hitl_registry' ||
      issuer === 'recursion_checkpoint' ||
      checkpointId.startsWith('rhitl_')
    )
  ) {
    return 'registry'
  }
  if (checkpointId) return 'graph'
  if (resumeToken) return 'registry'
  return 'missing'
}

export function areHitlRequestsEquivalent(
  previous: Partial<HITLRequest> | null | undefined,
  next: Partial<HITLRequest> | null | undefined,
): boolean {
  if (!previous && !next) return true
  if (!previous || !next) return false
  if (buildHitlRequestIdentity(previous) !== buildHitlRequestIdentity(next)) return false
  if (
    (previous.interrupt_type || previous.input_type || '') !==
    (next.interrupt_type || next.input_type || '')
  ) {
    return false
  }
  if (buildQuestionSignature(previous) !== buildQuestionSignature(next)) return false
  if (buildSkeletonArgsSignature(previous) !== buildSkeletonArgsSignature(next)) return false
  if ((previous.choices || []).join('\u0000') !== (next.choices || []).join('\u0000')) return false
  return COMPARABLE_SCALAR_FIELDS.every(
    (field) => (previous[field] || '') === (next[field] || ''),
  )
}

/**
 * Fold one projection into the live request.
 *
 * Returns `incoming` untouched when it describes a different capability — a new
 * token must not inherit the previous request's fields. Within one capability
 * the transports only ever *add* knowledge, so a field the narrower transport
 * could not carry is kept rather than erased.
 */
export function mergeHitlRequest(
  previous: Partial<HITLRequest> | null | undefined,
  incoming: HITLRequest | null,
): HITLRequest | null {
  if (!incoming) return null
  if (!previous) return incoming
  if (buildHitlRequestIdentity(previous) !== buildHitlRequestIdentity(incoming)) return incoming

  const merged: HITLRequest = { ...(previous as HITLRequest) }
  Object.entries(incoming).forEach(([field, value]) => {
    if (value !== undefined && value !== null) {
      (merged as Record<string, unknown>)[field] = value
    }
  })
  return merged
}

export interface RegisteredHitlRequestState {
  request: HITLRequest
  visible: boolean
}

export function resolveRegisteredHitlRequestState(params: {
  previousRequest?: Partial<HITLRequest> | null
  previousVisible?: boolean
  incoming: Partial<HITLRequest>
  reveal?: boolean
  receivedAt?: string
}): RegisteredHitlRequestState {
  const next: HITLRequest = { ...(params.previousRequest || {}) }
  Object.entries(params.incoming).forEach(([entryKey, value]) => {
    if (value !== undefined && value !== null) {
      (next as Record<string, unknown>)[entryKey] = value
    }
  })
  next.receivedAt = params.receivedAt || new Date().toISOString()

  const reveal = params.reveal ?? true
  const nextIdentity = buildHitlRequestIdentity(next)
  const prevIdentity = buildHitlRequestIdentity(params.previousRequest)
  const isSameRequest = nextIdentity.length > 0 && nextIdentity === prevIdentity
  const visible = reveal ? (!isSameRequest || Boolean(params.previousVisible)) : Boolean(params.previousVisible)

  return { request: next, visible }
}
