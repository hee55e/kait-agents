import type {
  ExecutionStatusResponse,
  SessionRuntimeStatusResponse,
} from '../../utils/streamChat'
import type { Session } from '../types'
import { toHitlRequestFromActionabilityPayload } from './sessionHitlRequestPolicy'

export type HitlRuntimeProjectionRecord = Record<string, unknown>

function isObjectRecord(value: unknown): value is HitlRuntimeProjectionRecord {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value)
}

/**
 * Every runtime transport projects through the one field list in
 * `sessionHitlRequestPolicy`. This module used to keep a second hand-written
 * whitelist, which is how `interrupt_type` and `questions` went missing on
 * rehydration — a field added in one list and not the other disappears with no
 * error. Keep the delegation; do not re-inline a field list here.
 */
function toPendingHitlRequestFromActionability(
  payload: unknown,
): HitlRuntimeProjectionRecord | null {
  if (!isObjectRecord(payload)) return null
  const projected = toHitlRequestFromActionabilityPayload(payload)
  return projected ? (projected as unknown as HitlRuntimeProjectionRecord) : null
}

function toHitlInterruptedResidue(
  primaryPayload: unknown,
  legacyPayload: unknown,
  legacySource: string,
): HitlRuntimeProjectionRecord | null {
  if (isObjectRecord(primaryPayload)) return primaryPayload
  if (!isObjectRecord(legacyPayload)) return null
  return {
    kind: 'hitl_interrupted_residue',
    ...legacyPayload,
    source: legacySource,
    recoverable: Boolean(legacyPayload.checkpoint_id),
  }
}

export function extractPendingHitlRequestFromRuntimeStatus(
  status: SessionRuntimeStatusResponse | null | undefined,
): HitlRuntimeProjectionRecord | null {
  return toPendingHitlRequestFromActionability(status?.runtime_actionability)
}

export function extractHitlResidueFromRuntimeStatus(
  status: SessionRuntimeStatusResponse | null | undefined,
): HitlRuntimeProjectionRecord | null {
  return toHitlInterruptedResidue(
    status?.runtime_residue,
    status?.pending_hitl_request,
    'legacy_pending_hitl_request',
  )
}

export function extractPendingHitlRequestFromSessionSummary(
  session: Session | null | undefined,
): HitlRuntimeProjectionRecord | null {
  return toPendingHitlRequestFromActionability(
    (session as { runtime_actionability?: unknown } | null | undefined)?.runtime_actionability,
  )
}

export function extractHitlResidueFromSessionSummary(
  session: Session | null | undefined,
): HitlRuntimeProjectionRecord | null {
  return toHitlInterruptedResidue(
    (session as { runtime_residue?: unknown } | null | undefined)?.runtime_residue,
    (session as { runtime_pending_hitl_request?: unknown } | null | undefined)?.runtime_pending_hitl_request,
    'legacy_runtime_pending_hitl_request',
  )
}

export function extractPendingHitlRequestFromExecutionStatus(
  snapshot: ExecutionStatusResponse | null | undefined,
): HitlRuntimeProjectionRecord | null {
  return toPendingHitlRequestFromActionability(snapshot?.runtime_actionability)
}

export function extractHitlResidueFromExecutionStatus(
  snapshot: ExecutionStatusResponse | null | undefined,
): HitlRuntimeProjectionRecord | null {
  return toHitlInterruptedResidue(
    snapshot?.runtime_residue,
    snapshot?.pending_hitl_request,
    'legacy_pending_hitl_request',
  )
}
