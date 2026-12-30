import { mergeUnifiedDiffStats, summarizeUnifiedDiff } from './stats'
import { findCanonicalFileDiff, type CanonicalFileDiff } from './canonicalFileDiff'
import type {
  DiffBlockInput,
  DiffOperationKey,
  NormalizedBatchEditFile,
  NormalizedBatchEditReceipt,
  NormalizedDiffAggregate,
  NormalizedDiffFile,
  NormalizedDiffPayload,
} from './types'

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

function toNumber(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

function parseJsonSafely(value: unknown): unknown {
  if (typeof value !== 'string') return value
  const trimmed = value.trim()
  if (!trimmed.startsWith('{') && !trimmed.startsWith('[')) return value
  try {
    return JSON.parse(trimmed) as unknown
  } catch {
    return value
  }
}

function extractEnvelope(value: unknown): {
  envelope: Record<string, unknown>
  payload: Record<string, unknown>
  errorText: string | null
} {
  const parsed = parseJsonSafely(value)
  if (!isRecord(parsed)) {
    return { envelope: {}, payload: {}, errorText: null }
  }

  const payload = isRecord(parsed.data) ? parsed.data : parsed
  const errorText = toText(parsed.error_message)
    || (typeof parsed.error === 'string' ? toText(parsed.error) : null)
    || toText(payload.error_message)
    || (typeof payload.error === 'string' ? toText(payload.error) : null)

  return { envelope: parsed, payload, errorText }
}

function operationFromCanonical(value: CanonicalFileDiff): DiffOperationKey {
  switch (value.operation) {
    case 'edit':
    case 'edit_file':
      return 'edit_file'
    case 'write':
    case 'write_file':
      return 'write_file'
    case 'batch_edit':
      return 'batch_edit'
    case 'bulk_edit_files':
      return 'bulk_edit_files'
    case 'patch_tx':
      return 'patch_tx'
    case 'corpus_mutation':
      return 'corpus_mutation'
    default:
      return 'edit_file'
  }
}

function normalizeCanonicalFiles(value: CanonicalFileDiff): NormalizedDiffFile[] {
  return value.files
    .filter((file) => file.status === 'changed' && file.diff.trim().length > 0)
    .map((file, index) => ({
      id: `canonical-${index}`,
      path: file.path || null,
      diff: file.diff,
      replacements: toNumber(file.replacements),
      stats: summarizeUnifiedDiff(file.diff),
    }))
}

function normalizeCanonicalReceipt(value: CanonicalFileDiff): NormalizedBatchEditReceipt | null {
  if (operationFromCanonical(value) !== 'batch_edit') return null

  const files: NormalizedBatchEditFile[] = value.files.map((file, index) => ({
    id: `canonical-${index}`,
    path: file.path || null,
    editsApplied: null,
    replacements: toNumber(file.replacements),
    changed: file.status === 'changed',
    status: file.status,
    unavailableReason: toText(file.unavailable_reason),
    diff: file.status === 'changed' && file.diff.trim() ? file.diff : null,
    snippet: null,
    autoCorrectionInfo: null,
  }))

  return {
    dryRun: value.dry_run,
    filesRequested: value.stats.file_count ?? files.length,
    filesChanged: value.stats.changed_files ?? files.filter((file) => file.changed).length,
    totalEdits: null,
    totalReplacements: files
      .map((file) => file.replacements)
      .filter((replacement): replacement is number => replacement !== null)
      .reduce((sum, replacement) => sum + replacement, 0),
    files,
  }
}

function compactSummary(value: unknown): string | null {
  const message = toText(value)
  if (!message) return null
  const first = message
    .replace(/\r\n/g, '\n')
    .replace(/\r/g, '\n')
    .split('\n')
    .map((line) => line.trim())
    .find((line) => line && !/^refs\s*:/i.test(line))
  if (!first || first.startsWith('{') || first.startsWith('[')) return null
  return first.length <= 180 ? first : `${first.slice(0, 179).trimEnd()}…`
}

function computeAggregate(files: NormalizedDiffFile[], value: CanonicalFileDiff): NormalizedDiffAggregate {
  const merged = mergeUnifiedDiffStats(files.map((file) => file.stats))
  const replacements = files
    .map((file) => file.replacements)
    .filter((replacement): replacement is number => replacement !== null)

  return {
    fileCount: value.stats.file_count ?? files.length,
    added: value.stats.added ?? merged.added,
    removed: value.stats.removed ?? merged.removed,
    hunks: value.stats.hunks ?? merged.hunks,
    diffChars: value.stats.diff_chars ?? merged.diffChars,
    replacements: replacements.length > 0
      ? replacements.reduce((sum, replacement) => sum + replacement, 0)
      : null,
  }
}

function defaultEmptyPayload(errorText: string | null, summaryMessage: string | null): NormalizedDiffPayload {
  return {
    operation: 'edit_file',
    canonical: null,
    canonicalStatus: null,
    unavailableFiles: [],
    errorText,
    primaryPath: null,
    files: [],
    summaryMessage,
    snippet: null,
    replacements: null,
    aggregate: {
      fileCount: 0,
      added: 0,
      removed: 0,
      hunks: 0,
      diffChars: 0,
      replacements: null,
    },
    batchEditReceipt: null,
  }
}

export function normalizeDiffBlock(input: DiffBlockInput): NormalizedDiffPayload {
  const { envelope, payload, errorText } = extractEnvelope(input.result)
  const canonical = findCanonicalFileDiff(input.result)
  const summaryMessage = compactSummary(payload.message) || compactSummary(envelope.summary)

  if (!canonical) return defaultEmptyPayload(errorText, summaryMessage)

  const operation = operationFromCanonical(canonical)
  const files = normalizeCanonicalFiles(canonical)
  const unavailableFiles = canonical.files
    .filter((file) => file.status === 'unavailable')
    .map((file) => ({
      path: file.path || null,
      reason: toText(file.unavailable_reason),
    }))
  const primaryPath = canonical.files[0]?.path || null
  const replacements = files
    .map((file) => file.replacements)
    .filter((replacement): replacement is number => replacement !== null)
    .reduce((sum, replacement) => sum + replacement, 0)

  return {
    operation,
    canonical,
    canonicalStatus: canonical.status,
    unavailableFiles,
    errorText,
    primaryPath,
    files,
    summaryMessage,
    snippet: null,
    replacements: replacements > 0 ? replacements : null,
    aggregate: computeAggregate(files, canonical),
    batchEditReceipt: normalizeCanonicalReceipt(canonical),
  }
}
