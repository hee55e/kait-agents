export const DURABLE_TRANSITION_RECEIPT_SCHEMA_VERSION = 1 as const

export type DurableTransitionPurpose = 'terminal' | 'hitl'

export type DurableTransitionEvidenceReason =
  | 'valid'
  | 'missing_receipt'
  | 'unsupported_schema'
  | 'invalid_identity'
  | 'wrong_kind'
  | 'foreign_execution'
  | 'foreign_session'
  | 'foreign_turn'
  | 'invalid_cut'
  | 'gapful_cut'
  | 'stale_cut'
  | 'backend_verification_required'
  | 'missing_history_binding'
  | 'foreign_history_binding'
  | 'ambiguous_history_binding'

export interface DurableTransitionParticipantRef {
  kind: string
  stable_id: string
  owner_scope: string
  expected_version_or_status: string | null
  digest: string | null
}

/**
 * Bounded structural mirror of backend `transition_receipt_to_dict`.
 * Studio never recomputes or claims cryptographic authority for the digests;
 * it consumes the backend validation status and checks only identity/cut binding.
 */
export interface DurableTransitionReceiptRef {
  schema_version: number
  transition_kind: string
  transition_id: string
  idempotency_key: string
  execution_id: string
  session_id: string | null
  user_id: string | null
  ai_instance_id: string | null
  turn_id: string | null
  journal_event_id: string
  journal_event_type: string
  semantic_kind: string | null
  committed_seq: number
  predecessor_seq: number | null
  process_generation: string | null
  participant_refs: DurableTransitionParticipantRef[]
  participant_digest: string
  transition_payload_digest: string
  committed_at: string | null
}

export interface CanonicalHistoryBindingRef {
  execution_id: string
  session_id: string | null
  turn_id: string | null
  transition_id: string | null
  committed_seq: number | null
  message_id: string | null
  history_revision: string | null
}

export interface DurableTransitionEvidenceResult {
  accepted: boolean
  reason: DurableTransitionEvidenceReason
  receipt: DurableTransitionReceiptRef | null
  historyBinding: CanonicalHistoryBindingRef | null
  dedupeKey: string | null
  observedWatermark: number | null
}

interface DurableTransitionEvidenceContext {
  purpose: DurableTransitionPurpose
  executionId?: unknown
  sessionId?: unknown
  turnId?: unknown
  journalWatermark?: unknown
  requireHistoryBinding?: boolean
}

const RECEIPT_FIELD_NAMES = [
  'durable_transition_receipt',
  'durable_transition_receipt_ref',
  'transition_receipt',
  'transition_receipt_ref',
  'receipt_ref',
] as const

const HISTORY_BINDING_FIELD_NAMES = [
  'canonical_history_binding',
  'canonical_turn_history_binding',
  'history_binding',
] as const

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value)
}

function text(value: unknown): string {
  if (typeof value === 'string') return value.trim()
  if (typeof value === 'number' && Number.isFinite(value)) return String(value)
  return ''
}

function optionalText(value: unknown): string | null {
  return text(value) || null
}

function nonNegativeInteger(value: unknown): number | null {
  if (typeof value !== 'number' || !Number.isFinite(value)) return null
  const normalized = Math.trunc(value)
  return normalized >= 0 ? normalized : null
}

function positiveInteger(value: unknown): number | null {
  const normalized = nonNegativeInteger(value)
  return normalized !== null && normalized > 0 ? normalized : null
}

function nestedRecord(container: Record<string, unknown>, fieldNames: readonly string[]): Record<string, unknown> | null {
  for (const fieldName of fieldNames) {
    if (isRecord(container[fieldName])) return container[fieldName] as Record<string, unknown>
  }
  return null
}

function receiptCandidate(containerValue: unknown): Record<string, unknown> | null {
  if (!isRecord(containerValue)) return null
  const direct = nestedRecord(containerValue, RECEIPT_FIELD_NAMES)
  if (direct) return direct
  for (const envelopeField of ['finality', 'hitl', 'actionability', 'data']) {
    const envelope = containerValue[envelopeField]
    if (!isRecord(envelope)) continue
    const nested = nestedRecord(envelope, RECEIPT_FIELD_NAMES)
    if (nested) return nested
  }
  return null
}

function historyBindingCandidate(containerValue: unknown): Record<string, unknown> | null {
  if (!isRecord(containerValue)) return null
  const direct = nestedRecord(containerValue, HISTORY_BINDING_FIELD_NAMES)
  if (direct) return direct
  if (isRecord(containerValue.finality)) {
    return nestedRecord(containerValue.finality, HISTORY_BINDING_FIELD_NAMES)
  }
  return null
}

function parseParticipantRefs(value: unknown): DurableTransitionParticipantRef[] | null {
  if (!Array.isArray(value)) return null
  const refs: DurableTransitionParticipantRef[] = []
  for (const item of value) {
    if (!isRecord(item)) return null
    const kind = text(item.kind)
    const stableId = text(item.stable_id)
    const ownerScope = text(item.owner_scope)
    if (!kind || !stableId || !ownerScope) return null
    refs.push({
      kind,
      stable_id: stableId,
      owner_scope: ownerScope,
      expected_version_or_status: optionalText(item.expected_version_or_status),
      digest: optionalText(item.digest),
    })
  }
  return refs
}

export function parseDurableTransitionReceiptRef(value: unknown): DurableTransitionReceiptRef | null {
  if (!isRecord(value)) return null
  const committedSeq = positiveInteger(value.committed_seq)
  const schemaVersion = nonNegativeInteger(value.schema_version)
  const transitionKind = text(value.transition_kind)
  const transitionId = text(value.transition_id)
  const idempotencyKey = text(value.idempotency_key)
  const executionId = text(value.execution_id)
  const journalEventId = text(value.journal_event_id)
  const journalEventType = text(value.journal_event_type)
  const participantRefs = parseParticipantRefs(value.participant_refs)
  const participantDigest = text(value.participant_digest)
  const transitionPayloadDigest = text(value.transition_payload_digest)
  if (
    schemaVersion === null || !transitionKind || !transitionId || !idempotencyKey ||
    !executionId || !journalEventId || !journalEventType || committedSeq === null ||
    participantRefs === null || !participantDigest || !transitionPayloadDigest
  ) return null

  return {
    schema_version: schemaVersion,
    transition_kind: transitionKind,
    transition_id: transitionId,
    idempotency_key: idempotencyKey,
    execution_id: executionId,
    session_id: optionalText(value.session_id),
    user_id: optionalText(value.user_id),
    ai_instance_id: optionalText(value.ai_instance_id),
    turn_id: optionalText(value.turn_id),
    journal_event_id: journalEventId,
    journal_event_type: journalEventType,
    semantic_kind: optionalText(value.semantic_kind),
    committed_seq: committedSeq,
    predecessor_seq: nonNegativeInteger(value.predecessor_seq),
    process_generation: optionalText(value.process_generation),
    participant_refs: participantRefs,
    participant_digest: participantDigest,
    transition_payload_digest: transitionPayloadDigest,
    committed_at: optionalText(value.committed_at),
  }
}

function parseHistoryBindingRef(value: unknown): CanonicalHistoryBindingRef | null {
  if (!isRecord(value)) return null
  const executionId = text(value.execution_id)
  if (!executionId) return null
  return {
    execution_id: executionId,
    session_id: optionalText(value.session_id),
    turn_id: optionalText(value.turn_id),
    transition_id: optionalText(value.transition_id),
    committed_seq: positiveInteger(value.committed_seq),
    message_id: optionalText(value.message_id),
    history_revision: optionalText(value.history_revision ?? value.revision),
  }
}

function transitionKindMatchesPurpose(kindValue: string, purpose: DurableTransitionPurpose): boolean {
  const kind = kindValue.toLowerCase()
  if (purpose === 'terminal') {
    return kind === 'terminal_projection' || kind === 'execution_terminal' || kind.includes('terminal')
  }
  return kind.includes('hitl') || kind.includes('await') || kind.includes('interrupt') || kind.includes('external_wait')
}

function backendValidationStatus(containerValue: unknown): string | null {
  if (!isRecord(containerValue)) return null
  const candidates: unknown[] = [
    containerValue.validation_status,
    containerValue.receipt_validation_status,
    containerValue.verification_status,
  ]
  for (const envelopeField of ['finality', 'hitl', 'actionability']) {
    const envelope = containerValue[envelopeField]
    if (!isRecord(envelope)) continue
    candidates.push(envelope.validation_status, envelope.receipt_validation_status, envelope.verification_status)
  }
  for (const candidate of candidates) {
    const status = text(candidate).toLowerCase()
    if (status) return status
  }
  return null
}

function evidenceResult(
  accepted: boolean,
  reason: DurableTransitionEvidenceReason,
  receipt: DurableTransitionReceiptRef | null,
  historyBinding: CanonicalHistoryBindingRef | null,
  observedWatermark: number | null,
): DurableTransitionEvidenceResult {
  return {
    accepted,
    reason,
    receipt,
    historyBinding,
    observedWatermark,
    dedupeKey: receipt
      ? [receipt.execution_id, receipt.committed_seq, receipt.transition_id, receipt.idempotency_key].join('|')
      : null,
  }
}

export function validateDurableTransitionEvidence(
  containerValue: unknown,
  context: DurableTransitionEvidenceContext,
): DurableTransitionEvidenceResult {
  const observedWatermark = nonNegativeInteger(context.journalWatermark)
  const rawReceipt = receiptCandidate(containerValue)
  if (!rawReceipt) return evidenceResult(false, 'missing_receipt', null, null, observedWatermark)
  const receipt = parseDurableTransitionReceiptRef(rawReceipt)
  if (!receipt) return evidenceResult(false, 'invalid_identity', null, null, observedWatermark)
  if (receipt.schema_version !== DURABLE_TRANSITION_RECEIPT_SCHEMA_VERSION) {
    return evidenceResult(false, 'unsupported_schema', receipt, null, observedWatermark)
  }
  if (backendValidationStatus(containerValue) !== 'valid') {
    return evidenceResult(false, 'backend_verification_required', receipt, null, observedWatermark)
  }
  if (!transitionKindMatchesPurpose(receipt.transition_kind, context.purpose)) {
    return evidenceResult(false, 'wrong_kind', receipt, null, observedWatermark)
  }

  const expectedExecutionId = text(context.executionId)
  const expectedSessionId = text(context.sessionId)
  const expectedTurnId = text(context.turnId)
  if (expectedExecutionId && receipt.execution_id !== expectedExecutionId) {
    return evidenceResult(false, 'foreign_execution', receipt, null, observedWatermark)
  }
  if (expectedSessionId && receipt.session_id !== expectedSessionId) {
    return evidenceResult(false, 'foreign_session', receipt, null, observedWatermark)
  }
  if (expectedTurnId && receipt.turn_id !== expectedTurnId) {
    return evidenceResult(false, 'foreign_turn', receipt, null, observedWatermark)
  }
  if (receipt.predecessor_seq !== null && receipt.committed_seq !== receipt.predecessor_seq + 1) {
    return evidenceResult(false, 'gapful_cut', receipt, null, observedWatermark)
  }
  if (observedWatermark !== null && receipt.committed_seq > observedWatermark) {
    return evidenceResult(false, 'stale_cut', receipt, null, observedWatermark)
  }
  if (observedWatermark === null) {
    return evidenceResult(false, 'invalid_cut', receipt, null, observedWatermark)
  }

  const historyBinding = parseHistoryBindingRef(historyBindingCandidate(containerValue))
  if (context.requireHistoryBinding) {
    if (!historyBinding) {
      return evidenceResult(false, 'missing_history_binding', receipt, null, observedWatermark)
    }
    if (
      historyBinding.execution_id !== receipt.execution_id ||
      (receipt.session_id && historyBinding.session_id !== receipt.session_id) ||
      (receipt.turn_id && historyBinding.turn_id !== receipt.turn_id)
    ) {
      return evidenceResult(false, 'foreign_history_binding', receipt, historyBinding, observedWatermark)
    }
    if (
      historyBinding.transition_id !== receipt.transition_id ||
      historyBinding.committed_seq !== receipt.committed_seq ||
      (!historyBinding.message_id && !historyBinding.history_revision)
    ) {
      return evidenceResult(false, 'ambiguous_history_binding', receipt, historyBinding, observedWatermark)
    }
  }
  return evidenceResult(true, 'valid', receipt, historyBinding, observedWatermark)
}

export function isDurableTransitionScopedTerminalEvent(eventTypeValue: unknown, dataValue: unknown): boolean {
  const eventType = text(eventTypeValue).toLowerCase()
  const data = isRecord(dataValue) ? dataValue : {}
  const executionStatus = text(data.execution_status ?? data.trigger_status).toLowerCase()
  const deliveryStatus = text(data.delivery_status).toLowerCase()
  return Boolean(
    text(data.execution_id) || eventType.startsWith('execution_') || eventType.startsWith('pipeline_') ||
    ['completed', 'error', 'failed', 'hitl', 'interrupted', 'timeout', 'cancelled', 'canceled'].includes(executionStatus) ||
    ['persisted', 'failed'].includes(deliveryStatus)
  )
}

export function isDurableTransitionScopedHitlEvent(eventTypeValue: unknown): boolean {
  return ['awaiting_input', 'interrupt_requested', 'hitl_required', 'recursion_hitl_wait_admission'].includes(text(eventTypeValue).toLowerCase())
}

export function resolveDurableTransitionWatermark(value: unknown): number | null {
  if (!isRecord(value)) return null
  return nonNegativeInteger(value.journal_watermark)
}

export function hasDurableTransitionReceiptReference(value: unknown): boolean {
  return receiptCandidate(value) !== null
}
