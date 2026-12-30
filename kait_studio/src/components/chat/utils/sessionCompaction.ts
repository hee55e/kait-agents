/**
 * Session compaction boundary helpers.
 *
 * This is the single frontend predicate owner across stream snapshots, synthetic
 * user boundaries, and message rendering. Only structured kinds and runtime
 * metadata establish a boundary; marker-looking prose is ordinary content.
 * Keep this pure and allocation-light; it runs on hot chat paths.
 */

const SESSION_COMPACTION_SUMMARY_KIND = 'session_compaction_summary'
const SESSION_COMPACTION_SUMMARY_PAYLOAD_KIND = 'summary_context'
const MAX_COMPACTION_SCAN_DEPTH = 8
const TEXTISH_KEYS = ['text', 'content', 'summary', 'message', 'output', 'result'] as const

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value && typeof value === 'object' && !Array.isArray(value))
}

function normalizeToken(value: unknown): string {
  return typeof value === 'string' ? value.trim().toLowerCase() : ''
}

export function isSessionCompactionSummaryContent(value: unknown, depth = 0): boolean {
  if (depth > MAX_COMPACTION_SCAN_DEPTH) return false

  if (Array.isArray(value)) {
    return value.some((entry) => isSessionCompactionSummaryContent(entry, depth + 1))
  }

  if (!isRecord(value)) return false

  const type = normalizeToken(value.type)
  const kind = normalizeToken(value.kind)
  if (type === SESSION_COMPACTION_SUMMARY_KIND || kind === SESSION_COMPACTION_SUMMARY_KIND) {
    return true
  }

  for (const key of TEXTISH_KEYS) {
    const nested: unknown = value[key]
    if (nested === undefined || nested === value) continue
    if (isSessionCompactionSummaryContent(nested, depth + 1)) return true
  }

  return false
}

export function hasSessionCompactionSnapshotMetadata(metadata: unknown): boolean {
  if (!isRecord(metadata)) return false
  const snapshotId = metadata.session_compaction_snapshot_id
  return typeof snapshotId === 'string' && snapshotId.trim().length > 0
}

export function hasSessionCompactionSummaryMetadata(metadata: unknown): boolean {
  if (!isRecord(metadata)) return false
  if (normalizeToken(metadata.payload_kind) === SESSION_COMPACTION_SUMMARY_PAYLOAD_KIND) {
    return true
  }
  return hasSessionCompactionSnapshotMetadata(metadata)
}

export function isSessionCompactionSummaryBoundaryPayload(
  userMessage: unknown,
  metadata?: unknown
): boolean {
  return hasSessionCompactionSummaryMetadata(metadata) || isSessionCompactionSummaryContent(userMessage)
}

export function isSessionCompactionBoundaryMessage(message: unknown): boolean {
  if (!isRecord(message)) return false
  return isSessionCompactionSummaryBoundaryPayload(message.content, message.metadata)
}

export function isSessionCompactionSummarySegment(segment: unknown): boolean {
  return isSessionCompactionSummaryContent(segment)
}

/** Live progress is owned by status events, never by a summary checkpoint. */
export function resolveSessionCompactionLifecycle(data: unknown): 'running' | 'terminal' | null {
  if (!isRecord(data)) return null
  const status = normalizeToken(data.status)
  const phase = normalizeToken(data.phase)
  const terminal = ['complete', 'completed', 'failed', 'error', 'unresolved', 'cancelled', 'canceled', 'skipped', 'interrupted']
  // Terminal wins even if the other field still contains an earlier phase.
  if (terminal.includes(status) || terminal.includes(phase)) return 'terminal'
  if (status === 'running' && ['checking', 'summarizing'].includes(phase)) return 'running'
  return null
}

export type SummaryProgress =
  | { stage: 'preparing' | 'awaiting_summary' | 'validating'; seq: number; characters?: never }
  | { stage: 'receiving'; seq: number; characters: number }

/** Optional, ordered status detail. Legacy status has no evidence of received text. */
export function readSummaryProgress(data: unknown): SummaryProgress | undefined {
  if (!isRecord(data) || resolveSessionCompactionLifecycle(data) !== 'running') return
  const { summary_stage: stage, progress_seq: seq, summary_chars: characters } = data
  if (typeof seq !== 'number' || !Number.isSafeInteger(seq) || seq <= 0) return
  if (stage === 'preparing' || stage === 'awaiting_summary' || stage === 'validating') return { stage, seq }
  if (stage === 'receiving' && typeof characters === 'number' && Number.isSafeInteger(characters) && characters > 0) {
    return { stage, seq, characters }
  }
  return undefined
}

/** Best available wire identity; event_id is NOT an invocation identity. */
export function sessionCompactionActivityKey(data: unknown): string {
  const record = isRecord(data) ? data : {}
  return JSON.stringify([
    record.execution_id ?? null,
    record.assistant_boundary_id ?? record.turn_id ?? null,
    record.processor_name ?? null,
    typeof record.iteration === 'number' ? record.iteration : null,
  ])
}
