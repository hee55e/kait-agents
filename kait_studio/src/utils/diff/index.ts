export type {
  DiffBlockInput,
  DiffOperationKey,
  NormalizedDiffAggregate,
  NormalizedDiffFile,
  NormalizedDiffPayload,
  NormalizedUnavailableDiffFile,
  ShellDiffEvidence,
  ShellDiffEvidenceFile,
  UnifiedDiffStats,
} from './types'

export { summarizeUnifiedDiff, summarizeUnifiedDiffCandidate, mergeUnifiedDiffStats } from './stats'
export { shellDiffEvidenceStats } from './shellEvidence'
export { buildUnifiedDiffRows } from './render'
export type { DiffDisplayRow, DiffRowTone } from './render'
export { normalizeDiffBlock } from './normalize'
export { findCanonicalFileDiff, isCanonicalFileDiff, FILE_DIFF_SCHEMA, FILE_DIFF_TYPE } from './canonicalFileDiff'
export type { CanonicalFileDiff, CanonicalFileDiffFile, CanonicalFileDiffStats } from './canonicalFileDiff'
export { tokenizeCodeLineForDisplay } from '../codeSyntaxTokens'
export type { CodeSyntaxToken, CodeSyntaxTokenKind } from '../codeSyntaxTokens'
