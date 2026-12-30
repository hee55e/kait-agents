import apiClient from '../../../../api/client'
import type { ViewportSession } from '../../../../api/client'

import {
  GIT_DIFF_REVIEW_SLOT_TYPE,
  getGitActionErrorCode,
  getGitActionErrorMessage,
  isGitFileDiffResponse,
  isGitRepositorySummary,
  isGitStatusSummary,
  type GitDiffKind,
  type GitFileDiffResponse,
  type GitMutationResult,
  type GitRepositoriesResult,
  type GitRepositorySelectedResult,
  type GitRepositorySummary,
  type GitStatusSummary,
} from './types'

export const GIT_DIFF_REVIEW_ACTIONS = {
  listRepositories: 'list_repositories',
  selectRepository: 'select_repository',
  refresh: 'refresh',
  getStatus: 'get_status',
  getFileDiff: 'get_file_diff',
  stageFile: 'stage_file',
  unstageFile: 'unstage_file',
} as const

type GitActionEnvelope = Record<string, unknown> & {
  success?: boolean
  ok?: boolean
  type?: string
  repositories?: unknown
  repository?: unknown
  status?: unknown
  diff?: unknown
  result?: unknown
}

function asEnvelope(value: unknown): GitActionEnvelope {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? value as GitActionEnvelope
    : {}
}

function resultRecord(envelope: GitActionEnvelope): Record<string, unknown> {
  return envelope.result && typeof envelope.result === 'object' && !Array.isArray(envelope.result)
    ? envelope.result as Record<string, unknown>
    : {}
}

function assertGitActionSuccess(value: unknown, fallback: string): GitActionEnvelope {
  const envelope = asEnvelope(value)
  const result = resultRecord(envelope)
  if (envelope.success === false || envelope.ok === false || result.success === false || result.ok === false) {
    const message = getGitActionErrorMessage(result, getGitActionErrorMessage(envelope, fallback))
    const error = new Error(message)
    const code = getGitActionErrorCode(result) || getGitActionErrorCode(envelope)
    if (code) {
      Object.defineProperty(error, 'code', { value: code, enumerable: true })
    }
    throw error
  }
  return envelope
}

function normalizeRepositories(value: unknown): GitRepositorySummary[] {
  return Array.isArray(value) ? value.filter(isGitRepositorySummary) : []
}

export async function createGitDiffReviewViewport(
  config: Record<string, unknown>,
  options?: { sessionId?: string | null; signal?: AbortSignal | null }
): Promise<ViewportSession> {
  return apiClient.createViewport(GIT_DIFF_REVIEW_SLOT_TYPE, config, options)
}

export async function listGitRepositories(
  sessionId: string,
  refresh: boolean,
  ownerProfileId?: string | null,
  boundAiId?: string | null
): Promise<GitRepositoriesResult> {
  const envelope = assertGitActionSuccess(
    await apiClient.viewportAction(
      sessionId,
      GIT_DIFF_REVIEW_ACTIONS.listRepositories,
      { refresh },
      ownerProfileId,
      boundAiId,
    ),
    'Failed to list Git repositories',
  )
  const result = resultRecord(envelope)
  return {
    repositories: normalizeRepositories(envelope.repositories ?? result.repositories),
    selected_repo_id: typeof envelope.selected_repo_id === 'string'
      ? envelope.selected_repo_id
      : typeof result.selected_repo_id === 'string'
        ? result.selected_repo_id
        : null,
    loading: envelope.loading === true || result.loading === true,
    discovery_loading: envelope.discovery_loading === true || result.discovery_loading === true,
  }
}

export async function selectGitRepository(
  sessionId: string,
  repoId: string,
  refresh: boolean,
  ownerProfileId?: string | null,
  boundAiId?: string | null
): Promise<GitRepositorySelectedResult> {
  const envelope = assertGitActionSuccess(
    await apiClient.viewportAction(
      sessionId,
      GIT_DIFF_REVIEW_ACTIONS.selectRepository,
      { repo_id: repoId, refresh },
      ownerProfileId,
      boundAiId,
    ),
    'Failed to select Git repository',
  )
  const result = resultRecord(envelope)
  const repository = envelope.repository ?? result.repository
  if (!isGitRepositorySummary(repository)) {
    throw new Error('Selected Git repository response did not include a repository')
  }
  const status = envelope.status ?? result.status
  return {
    repository,
    status: isGitStatusSummary(status) ? status : null,
  }
}

export async function refreshGitStatus(
  sessionId: string,
  repoId: string,
  ownerProfileId?: string | null,
  boundAiId?: string | null
): Promise<GitStatusSummary> {
  const envelope = assertGitActionSuccess(
    await apiClient.viewportAction(
      sessionId,
      GIT_DIFF_REVIEW_ACTIONS.refresh,
      { repo_id: repoId },
      ownerProfileId,
      boundAiId,
    ),
    'Failed to refresh Git status',
  )
  const status = envelope.status ?? resultRecord(envelope).status
  if (!isGitStatusSummary(status)) {
    throw new Error('Git status response did not include status')
  }
  return status
}

export async function getGitStatus(
  sessionId: string,
  repoId: string,
  ownerProfileId?: string | null,
  boundAiId?: string | null
): Promise<GitStatusSummary> {
  const envelope = assertGitActionSuccess(
    await apiClient.viewportAction(
      sessionId,
      GIT_DIFF_REVIEW_ACTIONS.getStatus,
      { repo_id: repoId },
      ownerProfileId,
      boundAiId,
    ),
    'Failed to read Git status',
  )
  const status = envelope.status ?? resultRecord(envelope).status
  if (!isGitStatusSummary(status)) {
    throw new Error('Git status response did not include status')
  }
  return status
}

export async function getGitFileDiff(
  sessionId: string,
  repoId: string,
  path: string,
  diffKind: GitDiffKind,
  ownerProfileId?: string | null,
  boundAiId?: string | null
): Promise<GitFileDiffResponse> {
  const envelope = assertGitActionSuccess(
    await apiClient.viewportAction(
      sessionId,
      GIT_DIFF_REVIEW_ACTIONS.getFileDiff,
      { repo_id: repoId, path, diff_kind: diffKind },
      ownerProfileId,
      boundAiId,
    ),
    'Failed to load Git diff',
  )
  const diff = envelope.diff ?? resultRecord(envelope).diff
  if (!isGitFileDiffResponse(diff)) {
    throw new Error('Git diff response did not include diff')
  }
  return diff
}

async function runGitMutation(
  sessionId: string,
  action: typeof GIT_DIFF_REVIEW_ACTIONS.stageFile | typeof GIT_DIFF_REVIEW_ACTIONS.unstageFile,
  repoId: string,
  path: string,
  ownerProfileId?: string | null,
  boundAiId?: string | null
): Promise<GitMutationResult> {
  const envelope = assertGitActionSuccess(
    await apiClient.viewportAction(sessionId, action, { repo_id: repoId, path }, ownerProfileId, boundAiId),
    action === GIT_DIFF_REVIEW_ACTIONS.stageFile ? 'Failed to stage file' : 'Failed to unstage file',
  )
  const result = envelope.result
  if (result && typeof result === 'object' && !Array.isArray(result) && isGitStatusSummary((result as Record<string, unknown>).status)) {
    return result as unknown as GitMutationResult
  }
  throw new Error('Git mutation response did not include a refreshed status')
}

export function stageGitFile(
  sessionId: string,
  repoId: string,
  path: string,
  ownerProfileId?: string | null,
  boundAiId?: string | null
): Promise<GitMutationResult> {
  return runGitMutation(sessionId, GIT_DIFF_REVIEW_ACTIONS.stageFile, repoId, path, ownerProfileId, boundAiId)
}

export function unstageGitFile(
  sessionId: string,
  repoId: string,
  path: string,
  ownerProfileId?: string | null,
  boundAiId?: string | null
): Promise<GitMutationResult> {
  return runGitMutation(sessionId, GIT_DIFF_REVIEW_ACTIONS.unstageFile, repoId, path, ownerProfileId, boundAiId)
}
