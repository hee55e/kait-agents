export type DiffOperationKey = 'edit_file' | 'write_file' | 'batch_edit' | 'bulk_edit_files' | 'patch_tx' | 'corpus_mutation'

export interface UnifiedDiffStats {
  added: number
  removed: number
  hunks: number
  diffChars?: number
  diff_chars?: number
}

export interface ShellDiffEvidenceFile {
  path?: string | null
  stats: UnifiedDiffStats
  diff_preview?: string
}

export interface ShellDiffEvidence {
  kind?: 'unified_diff_stdout' | string
  source?: 'stdout' | string
  command?: string | null
  complete?: boolean
  files?: ShellDiffEvidenceFile[]
  stats?: UnifiedDiffStats
}

export interface NormalizedDiffFile {
  id: string
  path: string | null
  diff: string
  replacements: number | null
  stats: UnifiedDiffStats
}

export interface NormalizedUnavailableDiffFile {
  path: string | null
  reason: string | null
}

export interface NormalizedBatchEditFile {
  id: string
  path: string | null
  editsApplied: number | null
  replacements: number | null
  changed: boolean
  status: string
  unavailableReason: string | null
  autoCorrectionInfo: string | null
  diff: string | null
  snippet: string | null
}

export interface NormalizedBatchEditReceipt {
  dryRun: boolean
  filesRequested: number | null
  filesChanged: number | null
  totalEdits: number | null
  totalReplacements: number | null
  files: NormalizedBatchEditFile[]
}

export interface NormalizedDiffAggregate extends UnifiedDiffStats {
  fileCount: number
  replacements: number | null
}

export interface NormalizedDiffPayload {
  operation: DiffOperationKey
  canonical: import('./canonicalFileDiff').CanonicalFileDiff | null
  canonicalStatus: string | null
  unavailableFiles: NormalizedUnavailableDiffFile[]
  errorText: string | null
  primaryPath: string | null
  files: NormalizedDiffFile[]
  summaryMessage: string | null
  snippet: string | null
  replacements: number | null
  aggregate: NormalizedDiffAggregate
  batchEditReceipt: NormalizedBatchEditReceipt | null
}

export interface DiffBlockInput {
  toolName?: string
  result?: unknown
  arguments?: Record<string, unknown>
  toolArgs?: Record<string, unknown>
}
