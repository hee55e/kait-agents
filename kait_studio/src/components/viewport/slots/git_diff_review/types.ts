export const GIT_DIFF_REVIEW_SLOT_TYPE = 'git_diff_review' as const

export type GitDiffKind = 'unstaged' | 'staged'
export type GitDiffViewMode = 'unified' | 'split'
export type GitReviewOptionKey =
  | 'wordWrap'
  | 'hideWhitespace'
  | 'wordDiff'
  | 'expandedPreview'
  | 'diffsCollapsed'
  | 'loadFullFiles'
export type GitChangeKind =
  | 'modified'
  | 'added'
  | 'deleted'
  | 'renamed'
  | 'copied'
  | 'untracked'
  | 'conflicted'
  | 'binary'

export interface GitReviewOptions {
  wordWrap: boolean
  hideWhitespace: boolean
  wordDiff: boolean
  expandedPreview: boolean
  diffsCollapsed: boolean
  loadFullFiles: boolean
}

export interface GitStatusCounts {
  staged: number
  unstaged: number
  untracked: number
  conflicted: number
  renamed: number
  deleted: number
  binary: number
}

export interface GitBranchSummary {
  name: string | null
  upstream: string | null
  ahead: number | null
  behind: number | null
  head_sha: string | null
}

export interface GitChangedFile {
  repo_id: string
  path: string
  display_path: string
  staged_status: string | null
  unstaged_status: string | null
  old_path?: string | null
  conflict_status?: string | null
  is_untracked: boolean
  is_renamed: boolean
  is_deleted: boolean
  is_binary?: boolean
  language?: string | null
  additions?: number | null
  deletions?: number | null
}

export interface GitStatusSummary {
  repo_id: string
  branch: GitBranchSummary
  counts: GitStatusCounts
  files: GitChangedFile[]
  is_clean: boolean
  has_conflicts: boolean
  refreshed_at: string
  truncated?: boolean
}

export interface GitRepositorySummary {
  repo_id: string
  name: string
  root_path: string
  display_path: string
  branch: string | null
  head_sha: string | null
  is_worktree: boolean
  is_submodule: boolean
  is_bare: boolean
  status_counts?: GitStatusCounts | null
  last_scanned_at: string
}

export interface GitDiffLimits {
  max_bytes: number
  max_files: number
  max_hunks: number | null
}

export interface GitDiffStats {
  additions: number | null
  deletions: number | null
  hunks: number | null
}

export interface GitFileDiffResponse {
  repo_id: string
  path: string
  old_path?: string | null
  diff_kind: GitDiffKind
  change_kind: GitChangeKind
  unified_diff: string | null
  is_binary: boolean
  is_too_large: boolean
  truncated: boolean
  limits: GitDiffLimits
  stats: GitDiffStats
  loaded_at: string
}

export interface GitMutationResult {
  ok: boolean
  repo_id: string
  action: 'stage_file' | 'unstage_file'
  paths: string[]
  status: GitStatusSummary
  message?: string | null
  warnings?: string[]
}

export type GitOperationStatus = 'running' | 'succeeded' | 'failed'

export interface GitOperationState {
  operation: 'stage_file' | 'unstage_file' | 'refresh' | 'load_diff'
  status: GitOperationStatus
  message?: string | null
}

export interface GitDiffReviewViewState {
  repositories: GitRepositorySummary[]
  selectedRepoId: string | null
  statusByRepoId: Record<string, GitStatusSummary>
  selectedPath: string | null
  diffKind: GitDiffKind
  diffCache: Record<string, GitFileDiffResponse>
  loading: boolean
  refreshing: boolean
  diffLoading: boolean
  operationByPath: Record<string, GitOperationState>
  error: string | null
}

export interface GitRepositoriesResult {
  repositories: GitRepositorySummary[]
  selected_repo_id?: string | null
  loading?: boolean
  discovery_loading?: boolean
}

export interface GitRepositorySelectedResult {
  repository: GitRepositorySummary
  status?: GitStatusSummary | null
}

export interface GitViewportStreamEvent {
  event?: string
  type?: string
  data?: unknown
}

export interface GitViewportErrorPayload {
  message: string
  error_code: string | null
}

export const EMPTY_GIT_STATUS_COUNTS: GitStatusCounts = {
  staged: 0,
  unstaged: 0,
  untracked: 0,
  conflicted: 0,
  renamed: 0,
  deleted: 0,
  binary: 0,
}

export const DEFAULT_GIT_REVIEW_OPTIONS: GitReviewOptions = {
  wordWrap: false,
  hideWhitespace: false,
  wordDiff: false,
  expandedPreview: false,
  diffsCollapsed: false,
  loadFullFiles: false,
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value)
}

export function asNonEmptyString(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const trimmed = value.trim()
  return trimmed.length > 0 ? trimmed : null
}

export function diffCacheKey(repoId: string, diffKind: GitDiffKind, path: string): string {
  return `${repoId}::${diffKind}::${path}`
}

export function normalizeDiffKind(value: unknown): GitDiffKind {
  return value === 'staged' ? 'staged' : 'unstaged'
}

export function normalizeDiffViewMode(value: unknown): GitDiffViewMode {
  return value === 'split' ? 'split' : 'unified'
}

export function getGitActionErrorMessage(value: unknown, fallback: string): string {
  if (!isRecord(value)) return fallback
  return asNonEmptyString(value.message) || asNonEmptyString(value.error) || fallback
}

export function getGitActionErrorCode(value: unknown): string | null {
  if (!isRecord(value)) return null
  return asNonEmptyString(value.error_code) || asNonEmptyString(value.code)
}

export function isGitRepositorySummary(value: unknown): value is GitRepositorySummary {
  return isRecord(value) && typeof value.repo_id === 'string' && typeof value.name === 'string'
}

export function isGitStatusSummary(value: unknown): value is GitStatusSummary {
  return isRecord(value) && typeof value.repo_id === 'string' && Array.isArray(value.files)
}

export function isGitFileDiffResponse(value: unknown): value is GitFileDiffResponse {
  return isRecord(value) && typeof value.repo_id === 'string' && typeof value.path === 'string'
}
