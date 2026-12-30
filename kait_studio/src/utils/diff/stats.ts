import type { UnifiedDiffStats } from './types'

const EMPTY_STATS: UnifiedDiffStats = {
  added: 0,
  removed: 0,
  hunks: 0,
  diffChars: 0,
}
const ANSI_ESCAPE_PATTERN = new RegExp(`${String.fromCharCode(27)}\\[[0-9;?]*[ -/]*[@-~]`, 'g')

export function summarizeUnifiedDiff(diff: string): UnifiedDiffStats {
  if (!diff) return { ...EMPTY_STATS }

  let added = 0
  let removed = 0
  let hunks = 0

  diff.split('\n').forEach((line) => {
    if (line.startsWith('@@')) hunks += 1
    if (line.startsWith('+') && !line.startsWith('+++')) added += 1
    if (line.startsWith('-') && !line.startsWith('---')) removed += 1
  })

  return {
    added,
    removed,
    hunks,
    diffChars: diff.length,
  }
}

export function mergeUnifiedDiffStats(items: UnifiedDiffStats[]): UnifiedDiffStats {
  return items.reduce<UnifiedDiffStats>(
    (acc, item) => ({
      added: acc.added + (item?.added ?? 0),
      removed: acc.removed + (item?.removed ?? 0),
      hunks: acc.hunks + (item?.hunks ?? 0),
      diffChars: (acc.diffChars ?? 0) + (item?.diffChars ?? item?.diff_chars ?? 0),
    }),
    { ...EMPTY_STATS }
  )
}

function stripAnsiForDiffStats(text: string): string {
  return String(text || '').replace(ANSI_ESCAPE_PATTERN, '')
}

export function summarizeUnifiedDiffCandidate(
  text: string,
  options?: { truncated?: boolean }
): UnifiedDiffStats | null {
  if (options?.truncated) return null

  const normalized = stripAnsiForDiffStats(text).replace(/\r\n/g, '\n').replace(/\r/g, '\n')
  if (!normalized.includes('@@')) return null
  if (!/(^|\n)(diff --git\s|---\s|\+\+\+\s)/.test(normalized)) return null

  const stats = summarizeUnifiedDiff(normalized)
  if (stats.hunks <= 0 || (stats.added <= 0 && stats.removed <= 0)) return null
  return stats
}
