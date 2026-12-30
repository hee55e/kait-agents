import type { ShellDiffEvidence, UnifiedDiffStats } from './types'

export function shellDiffEvidenceStats(evidence: unknown): UnifiedDiffStats | null {
  if (!evidence || typeof evidence !== 'object') return null
  const stats = (evidence as ShellDiffEvidence).stats
  if (!stats) return null

  const added = Number(stats.added || 0)
  const removed = Number(stats.removed || 0)
  const hunks = Number(stats.hunks || 0)
  if (hunks <= 0 || (added <= 0 && removed <= 0)) return null

  return {
    added,
    removed,
    hunks,
    diffChars: Number(stats.diffChars ?? stats.diff_chars ?? 0),
  }
}
