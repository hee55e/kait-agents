import type { CorpusContextProjection } from '../api/conversationCorpus.contract'

export const CORPUS_CONTEXT_PROJECTIONS: readonly CorpusContextProjection[] = [
  'content',
  'index',
  'none',
]

export function isCorpusContextProjection(value: unknown): value is CorpusContextProjection {
  return value === 'content' || value === 'index' || value === 'none'
}

/**
 * Normalize a server/read-model value at the Studio boundary.
 *
 * `context_projection` is authoritative. `is_on` is accepted only as a
 * temporary read-compatibility fallback for old payloads, where false can
 * mean only `index` — it must never be used to infer `none`.
 */
export function normalizeCorpusContextProjection(
  value: unknown,
  legacyIsOn?: boolean,
): CorpusContextProjection {
  if (isCorpusContextProjection(value)) return value
  if (legacyIsOn === true) return 'content'
  return 'index'
}

export function isContentProjection(projection: CorpusContextProjection): boolean {
  return projection === 'content'
}
