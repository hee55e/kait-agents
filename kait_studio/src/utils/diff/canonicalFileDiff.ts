export const FILE_DIFF_TYPE = 'file_diff' as const
export const FILE_DIFF_SCHEMA = 'kait.filesystem.file_diff.v1' as const

export type CanonicalFileDiffStatus = 'changed' | 'preview' | 'unchanged' | 'unavailable' | string
export type CanonicalFileDiffFileStatus = 'changed' | 'unchanged' | 'unavailable' | string

export interface CanonicalFileDiffStats {
  added: number
  removed: number
  hunks: number
  diff_chars: number
  file_count?: number
  changed_files?: number
  unavailable_files?: number
}

export interface CanonicalFileDiffFile {
  path: string
  status: CanonicalFileDiffFileStatus
  diff: string
  stats: CanonicalFileDiffStats
  replacements?: number
  unavailable_reason?: string
}

export interface CanonicalFileDiff {
  type: typeof FILE_DIFF_TYPE
  schema: typeof FILE_DIFF_SCHEMA | string
  operation: string
  status: CanonicalFileDiffStatus
  dry_run: boolean
  files: CanonicalFileDiffFile[]
  stats: CanonicalFileDiffStats
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function isFiniteNumber(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value)
}

function isStats(value: unknown): value is CanonicalFileDiffStats {
  if (!isRecord(value)) return false
  return (
    isFiniteNumber(value.added)
    && isFiniteNumber(value.removed)
    && isFiniteNumber(value.hunks)
    && isFiniteNumber(value.diff_chars)
  )
}

function isFile(value: unknown): value is CanonicalFileDiffFile {
  if (!isRecord(value)) return false
  return (
    typeof value.path === 'string'
    && typeof value.status === 'string'
    && typeof value.diff === 'string'
    && isStats(value.stats)
    && (value.replacements === undefined || isFiniteNumber(value.replacements))
    && (value.unavailable_reason === undefined || typeof value.unavailable_reason === 'string')
  )
}

export function isCanonicalFileDiff(value: unknown): value is CanonicalFileDiff {
  if (!isRecord(value)) return false
  return (
    value.type === FILE_DIFF_TYPE
    && typeof value.schema === 'string'
    && typeof value.operation === 'string'
    && typeof value.status === 'string'
    && typeof value.dry_run === 'boolean'
    && Array.isArray(value.files)
    && value.files.every(isFile)
    && isStats(value.stats)
  )
}

function parseJson(value: unknown): unknown {
  if (typeof value !== 'string') return value
  const trimmed = value.trim()
  if (!trimmed.startsWith('{') && !trimmed.startsWith('[')) return value
  try {
    return JSON.parse(trimmed) as unknown
  } catch {
    return value
  }
}

export function findCanonicalFileDiff(value: unknown, maxDepth = 8): CanonicalFileDiff | null {
  const root = parseJson(value)
  const seen = new WeakSet<object>()

  const visit = (rawCandidate: unknown, depth: number): CanonicalFileDiff | null => {
    if (depth > maxDepth) return null
    // Persisted history wraps tool results as content parts whose `text` holds
    // the JSON envelope (double-encoded). Decode nested JSON strings too, or
    // the canonical diff is found live but lost after refresh.
    const candidate = typeof rawCandidate === 'string' ? parseJson(rawCandidate) : rawCandidate
    if (isCanonicalFileDiff(candidate)) return candidate
    if (!candidate || typeof candidate !== 'object') return null
    if (seen.has(candidate)) return null
    seen.add(candidate)

    if (Array.isArray(candidate)) {
      for (const item of candidate) {
        const found = visit(item, depth + 1)
        if (found) return found
      }
      return null
    }

    for (const nested of Object.values(candidate as Record<string, unknown>)) {
      const found = visit(nested, depth + 1)
      if (found) return found
    }
    return null
  }

  return visit(root, 0)
}
