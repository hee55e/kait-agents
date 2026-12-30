import type {
  ExecutionStatusResponse,
  SessionRuntimeStatusResponse,
} from '../../utils/streamChat'

export type PendingInputInjection = Record<string, unknown>

function isPendingInputInjection(value: unknown): value is PendingInputInjection {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value)
}

function normalizeNonNegativeInteger(value: unknown): number | null {
  if (typeof value !== 'number' || !Number.isFinite(value)) return null
  return Math.max(0, Math.trunc(value))
}

function extractPendingInputInjections(value: unknown): PendingInputInjection[] {
  if (!Array.isArray(value)) return []
  return value.filter(isPendingInputInjection)
}

export function extractPendingInputInjectionsFromRuntimeStatus(
  status: SessionRuntimeStatusResponse | null | undefined,
): PendingInputInjection[] {
  return extractPendingInputInjections(status?.pending_input_injections)
}

export function extractPendingInputRevisionFromRuntimeStatus(
  status: SessionRuntimeStatusResponse | null | undefined,
): number {
  return normalizeNonNegativeInteger(status?.pending_input_revision) ?? 0
}

export function extractPendingInputCountFromRuntimeStatus(
  status: SessionRuntimeStatusResponse | null | undefined,
  fallbackCount = extractPendingInputInjectionsFromRuntimeStatus(status).length,
): number {
  return normalizeNonNegativeInteger(status?.pending_input_count) ?? Math.max(0, Math.trunc(fallbackCount))
}

export function extractPendingInputInjectionsFromExecutionStatus(
  snapshot: ExecutionStatusResponse | null | undefined,
): PendingInputInjection[] {
  return extractPendingInputInjections(snapshot?.pending_input_injections)
}

export function extractPendingInputRevisionFromExecutionStatus(
  snapshot: ExecutionStatusResponse | null | undefined,
): number {
  return normalizeNonNegativeInteger(snapshot?.pending_input_revision) ?? 0
}

export function extractPendingInputCountFromExecutionStatus(
  snapshot: ExecutionStatusResponse | null | undefined,
  fallbackCount = extractPendingInputInjectionsFromExecutionStatus(snapshot).length,
): number {
  return normalizeNonNegativeInteger(snapshot?.pending_input_count) ?? Math.max(0, Math.trunc(fallbackCount))
}
