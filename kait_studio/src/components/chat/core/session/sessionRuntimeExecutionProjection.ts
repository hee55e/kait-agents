import type { SessionRuntimeStatusResponse } from '../../utils/streamChat'
import type { Session } from '../types'

export type RuntimeExecutionSource = 'chat' | 'trigger' | 'delegation'

const RUNTIME_EXECUTION_SOURCES = new Set<RuntimeExecutionSource>([
  'chat',
  'trigger',
  'delegation',
])

function isObjectRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value)
}

function normalizeRuntimeExecutionSource(value: unknown): RuntimeExecutionSource | null {
  if (typeof value !== 'string') return null
  const normalized = value.trim().toLowerCase()
  return RUNTIME_EXECUTION_SOURCES.has(normalized as RuntimeExecutionSource)
    ? normalized as RuntimeExecutionSource
    : null
}

function extractTrimmedStringArray(value: unknown): string[] {
  if (!Array.isArray(value)) return []
  return value
    .map((entry) => (typeof entry === 'string' ? entry.trim() : ''))
    .filter((entry) => entry.length > 0)
}

export function extractActiveExecutionIdsFromRuntimeStatus(
  status: SessionRuntimeStatusResponse | null | undefined,
): string[] {
  return extractTrimmedStringArray(status?.active_execution_ids)
}

export function extractRuntimeStatusExecutionSource(
  status: SessionRuntimeStatusResponse | null | undefined,
  executionId: string,
): RuntimeExecutionSource | null {
  if (!executionId) return null

  const sourceMap = isObjectRecord(status?.active_execution_sources)
    ? status.active_execution_sources
    : null
  const sourceFromMap = sourceMap ? normalizeRuntimeExecutionSource(sourceMap[executionId]) : null
  if (sourceFromMap) return sourceFromMap

  return normalizeRuntimeExecutionSource(status?.execution_source)
}

export function extractRuntimeActiveCountFromRuntimeStatus(
  status: SessionRuntimeStatusResponse | null | undefined,
  activeExecutionIds = extractActiveExecutionIdsFromRuntimeStatus(status),
): number {
  if (activeExecutionIds.length > 0) return activeExecutionIds.length
  return Math.max(0, Number(status?.active_count || 0))
}

export function extractActiveExecutionIdsFromSessionSummary(
  session: Session | null | undefined,
): string[] {
  return extractTrimmedStringArray(
    (session as { runtime_active_execution_ids?: unknown } | null | undefined)?.runtime_active_execution_ids,
  )
}

export function extractRuntimeExecutionSourceFromSessionSummary(
  session: Session | null | undefined,
  executionId: string,
): RuntimeExecutionSource | null {
  if (!executionId) return null

  const sourceMap = isObjectRecord(
    (session as Record<string, unknown> | null | undefined)?.runtime_active_execution_sources,
  )
    ? (session as Record<string, unknown>).runtime_active_execution_sources as Record<string, unknown>
    : null
  const sourceFromMap = sourceMap ? normalizeRuntimeExecutionSource(sourceMap[executionId]) : null
  if (sourceFromMap) return sourceFromMap

  return normalizeRuntimeExecutionSource(
    (session as { runtime_execution_source?: unknown } | null | undefined)?.runtime_execution_source,
  )
}

export function extractRuntimeActiveCountFromSessionSummary(
  session: Session | null | undefined,
  activeExecutionIds: string[],
): number {
  if (activeExecutionIds.length > 0) return activeExecutionIds.length
  const rawCount = (session as { runtime_active_count?: unknown } | null | undefined)?.runtime_active_count
  if (typeof rawCount !== 'number' || !Number.isFinite(rawCount)) return 0
  return Math.max(0, Math.trunc(rawCount))
}
