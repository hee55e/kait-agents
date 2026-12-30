import { useCallback, useMemo, useRef, useState } from 'react'
import { shallow } from 'zustand/shallow'

import useStore from '../../../../stores/useStore'
import type { ViewportInstance } from '../../../../types/viewport'
import {
  getGitFileDiff,
  listGitRepositories,
  refreshGitStatus,
  selectGitRepository,
  stageGitFile,
  unstageGitFile,
} from './api'
import {
  asNonEmptyString,
  getGitActionErrorCode,
  diffCacheKey,
  EMPTY_GIT_STATUS_COUNTS,
  isGitFileDiffResponse,
  isGitRepositorySummary,
  isGitStatusSummary,
  isRecord,
  normalizeDiffKind,
  type GitChangedFile,
  type GitDiffKind,
  type GitDiffReviewViewState,
  type GitFileDiffResponse,
  type GitOperationState,
  type GitRepositorySummary,
  type GitStatusSummary,
  type GitViewportErrorPayload,
  type GitViewportStreamEvent,
} from './types'

interface UseGitDiffReviewControllerOptions {
  instance: ViewportInstance
  sessionId: string | null
  ownerProfileId: string | null
  boundAiId: string | null
}

function readStateRecord(instance: ViewportInstance): Record<string, unknown> {
  return isRecord(instance.state) ? instance.state : {}
}

function initialStateFromInstance(instance: ViewportInstance): GitDiffReviewViewState {
  const state = readStateRecord(instance)
  return {
    repositories: [],
    selectedRepoId: asNonEmptyString(state.selected_repo_id) || asNonEmptyString(state.git_repo_id),
    statusByRepoId: {},
    selectedPath: asNonEmptyString(state.selected_file_path) || asNonEmptyString(state.path),
    diffKind: normalizeDiffKind(state.selected_diff_kind || state.diff_kind),
    diffCache: {},
    loading: false,
    refreshing: false,
    diffLoading: false,
    operationByPath: {},
    error: null,
  }
}

function normalizeRepositories(value: unknown): GitRepositorySummary[] {
  return Array.isArray(value) ? value.filter(isGitRepositorySummary) : []
}

function normalizeStatusMap(value: unknown): Record<string, GitStatusSummary> {
  if (!isRecord(value)) return {}
  const next: Record<string, GitStatusSummary> = {}
  Object.entries(value).forEach(([repoId, item]) => {
    if (isGitStatusSummary(item)) next[repoId] = item
  })
  return next
}

function pickPreferredDiffKind(file: GitChangedFile, current: GitDiffKind): GitDiffKind {
  if (current === 'staged' && file.staged_status) return 'staged'
  if (current === 'unstaged' && (file.unstaged_status || file.is_untracked)) return 'unstaged'
  if (file.unstaged_status || file.is_untracked) return 'unstaged'
  return 'staged'
}

function mergeOperation(
  operationByPath: Record<string, GitOperationState>,
  path: string,
  operation: GitOperationState | null
): Record<string, GitOperationState> {
  const next = { ...operationByPath }
  if (operation) {
    next[path] = operation
  } else {
    delete next[path]
  }
  return next
}

function normalizeViewportError(value: unknown): GitViewportErrorPayload | null {
  if (!isRecord(value)) return null
  const message = asNonEmptyString(value.message) || asNonEmptyString(value.error)
  if (!message) return null
  return {
    message,
    error_code: asNonEmptyString(value.error_code) || asNonEmptyString(value.code),
  }
}

export function useGitDiffReviewController({
  instance,
  sessionId,
  ownerProfileId,
  boundAiId,
}: UseGitDiffReviewControllerOptions) {
  const [state, setState] = useState<GitDiffReviewViewState>(() => initialStateFromInstance(instance))
  const [errorCode, setErrorCode] = useState<string | null>(null)
  const bootstrappedSessionRef = useRef<string | null>(null)
  const { updateViewportState } = useStore((store) => ({
    updateViewportState: store.updateViewportState,
  }), shallow)

  const selectedStatus = state.selectedRepoId ? state.statusByRepoId[state.selectedRepoId] : null
  const selectedFile = useMemo(() => {
    if (!state.selectedPath || !selectedStatus) return null
    return selectedStatus.files.find((file) => file.path === state.selectedPath || file.old_path === state.selectedPath) || null
  }, [selectedStatus, state.selectedPath])
  const selectedDiff = useMemo(() => {
    if (!state.selectedRepoId || !state.selectedPath) return null
    return state.diffCache[diffCacheKey(state.selectedRepoId, state.diffKind, state.selectedPath)] || null
  }, [state.diffCache, state.diffKind, state.selectedPath, state.selectedRepoId])

  const persistSelection = useCallback((patch: Record<string, unknown>) => {
    updateViewportState(instance.id, patch)
  }, [instance.id, updateViewportState])

  const applyRepositories = useCallback((repositories: GitRepositorySummary[], selectedRepoId?: string | null) => {
    setState((prev) => {
      const nextSelectedRepoId = selectedRepoId || prev.selectedRepoId || repositories[0]?.repo_id || null
      return {
        ...prev,
        repositories,
        selectedRepoId: nextSelectedRepoId,
        error: null,
      }
    })
    setErrorCode(null)
    if (selectedRepoId) {
      persistSelection({ selected_repo_id: selectedRepoId })
    }
  }, [persistSelection])

  const applyStatus = useCallback((status: GitStatusSummary) => {
    setState((prev) => ({
      ...prev,
      selectedRepoId: status.repo_id,
      statusByRepoId: {
        ...prev.statusByRepoId,
        [status.repo_id]: status,
      },
      error: null,
    }))
    persistSelection({ selected_repo_id: status.repo_id, last_refresh_at: status.refreshed_at })
  }, [persistSelection])

  const applyDiff = useCallback((diff: GitFileDiffResponse) => {
    setState((prev) => ({
      ...prev,
      selectedRepoId: diff.repo_id,
      selectedPath: diff.path,
      diffKind: diff.diff_kind,
      diffCache: {
        ...prev.diffCache,
        [diffCacheKey(diff.repo_id, diff.diff_kind, diff.path)]: diff,
      },
      error: null,
    }))
    persistSelection({
      selected_repo_id: diff.repo_id,
      selected_file_path: diff.path,
      selected_diff_kind: diff.diff_kind,
    })
  }, [persistSelection])

  const loadDiff = useCallback(async (path: string, diffKind: GitDiffKind = state.diffKind) => {
    if (!sessionId || !state.selectedRepoId) return null
    setState((prev) => ({ ...prev, diffLoading: true, error: null }))
    try {
      const diff = await getGitFileDiff(sessionId, state.selectedRepoId, path, diffKind, ownerProfileId, boundAiId)
      applyDiff(diff)
      return diff
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error)
      setErrorCode(getGitActionErrorCode(error))
      setState((prev) => ({ ...prev, error: message }))
      return null
    } finally {
      setState((prev) => ({ ...prev, diffLoading: false }))
    }
  }, [applyDiff, boundAiId, ownerProfileId, sessionId, state.diffKind, state.selectedRepoId])

  const selectRepository = useCallback(async (repoId: string, refresh = true) => {
    if (!sessionId) return null
    setState((prev) => ({ ...prev, loading: true, selectedRepoId: repoId, error: null }))
    persistSelection({ selected_repo_id: repoId, selected_file_path: null })
    try {
      const result = await selectGitRepository(sessionId, repoId, refresh, ownerProfileId, boundAiId)
      if (result.status) applyStatus(result.status)
      return result
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error)
      setErrorCode(getGitActionErrorCode(error))
      setState((prev) => ({ ...prev, error: message }))
      return null
    } finally {
      setState((prev) => ({ ...prev, loading: false }))
    }
  }, [applyStatus, boundAiId, ownerProfileId, persistSelection, sessionId])

  const loadRepositories = useCallback(async (refresh = false) => {
    if (!sessionId) return
    let keepLoading = false
    setState((prev) => ({ ...prev, loading: true, error: null }))
    try {
      const result = await listGitRepositories(sessionId, refresh, ownerProfileId, boundAiId)
      applyRepositories(result.repositories, result.selected_repo_id)
      if (result.loading && result.repositories.length === 0) {
        keepLoading = true
        return
      }
      const targetRepoId = result.selected_repo_id || state.selectedRepoId || result.repositories[0]?.repo_id || null
      if (targetRepoId) {
        await selectRepository(targetRepoId, true)
      }
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error)
      setErrorCode(getGitActionErrorCode(error))
      setState((prev) => ({ ...prev, error: message }))
    } finally {
      setState((prev) => ({ ...prev, loading: keepLoading }))
    }
  }, [applyRepositories, boundAiId, ownerProfileId, selectRepository, sessionId, state.selectedRepoId])

  const bootstrap = useCallback(() => {
    if (!sessionId) return
    if (bootstrappedSessionRef.current === sessionId) return
    bootstrappedSessionRef.current = sessionId
    void loadRepositories(false)
  }, [loadRepositories, sessionId])

  const refresh = useCallback(async () => {
    if (!sessionId) return
    if (!state.selectedRepoId) {
      await loadRepositories(true)
      return
    }
    setState((prev) => ({ ...prev, refreshing: true, error: null }))
    try {
      const status = await refreshGitStatus(sessionId, state.selectedRepoId, ownerProfileId, boundAiId)
      applyStatus(status)
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error)
      setErrorCode(getGitActionErrorCode(error))
      setState((prev) => ({ ...prev, error: message }))
    } finally {
      setState((prev) => ({ ...prev, refreshing: false }))
    }
  }, [applyStatus, boundAiId, loadRepositories, ownerProfileId, sessionId, state.selectedRepoId])

  const selectFile = useCallback((file: GitChangedFile) => {
    const nextDiffKind = pickPreferredDiffKind(file, state.diffKind)
    setState((prev) => ({
      ...prev,
      selectedPath: file.path,
      diffKind: nextDiffKind,
      error: null,
    }))
    persistSelection({ selected_file_path: file.path, selected_diff_kind: nextDiffKind })
    void loadDiff(file.path, nextDiffKind)
  }, [loadDiff, persistSelection, state.diffKind])

  const setDiffKind = useCallback((diffKind: GitDiffKind) => {
    setState((prev) => ({ ...prev, diffKind }))
    persistSelection({ selected_diff_kind: diffKind })
    if (state.selectedPath) {
      void loadDiff(state.selectedPath, diffKind)
    }
  }, [loadDiff, persistSelection, state.selectedPath])

  const runFileMutation = useCallback(async (action: 'stage_file' | 'unstage_file', file: GitChangedFile) => {
    if (!sessionId || !state.selectedRepoId) return
    const operation = action === 'stage_file' ? stageGitFile : unstageGitFile
    setState((prev) => ({
      ...prev,
      operationByPath: mergeOperation(prev.operationByPath, file.path, {
        operation: action,
        status: 'running',
        message: action === 'stage_file' ? 'Staging file…' : 'Unstaging file…',
      }),
      error: null,
    }))
    try {
      const result = await operation(sessionId, state.selectedRepoId, file.path, ownerProfileId, boundAiId)
      applyStatus(result.status)
      const nextKind: GitDiffKind = action === 'stage_file' ? 'staged' : 'unstaged'
      setState((prev) => ({
        ...prev,
        diffKind: nextKind,
        operationByPath: mergeOperation(prev.operationByPath, file.path, null),
      }))
      if (state.selectedPath === file.path) {
        await loadDiff(file.path, nextKind)
      }
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error)
      setState((prev) => ({
        ...prev,
        error: message,
        operationByPath: mergeOperation(prev.operationByPath, file.path, {
          operation: action,
          status: 'failed',
          message,
        }),
      }))
    }
  }, [applyStatus, boundAiId, loadDiff, ownerProfileId, sessionId, state.selectedPath, state.selectedRepoId])

  const stageFile = useCallback((file: GitChangedFile) => runFileMutation('stage_file', file), [runFileMutation])
  const unstageFile = useCallback((file: GitChangedFile) => runFileMutation('unstage_file', file), [runFileMutation])

  const handleStreamEvent = useCallback((event: GitViewportStreamEvent) => {
    const processEvent = (evt: GitViewportStreamEvent) => {
      const eventType = evt.event || evt.type
      const data = isRecord(evt.data) ? evt.data : {}

      if (eventType === 'viewport_state_update' || eventType === 'state_update') {
        const nestedState = eventType === 'viewport_state_update' ? data.state : data
        if (isRecord(nestedState)) {
          const innerType = asNonEmptyString(nestedState.event || nestedState.type)
          if (innerType) {
            const innerData = isRecord(nestedState.data) ? nestedState.data : nestedState
            processEvent({
              type: innerType,
              data: innerData,
            })
          }
        }
        return
      }

      if (eventType === 'git_repositories_update') {
        const repositories = normalizeRepositories(data.repositories)
        const targetRepoId = asNonEmptyString(data.selected_repo_id) || state.selectedRepoId || repositories[0]?.repo_id || null
        applyRepositories(repositories, asNonEmptyString(data.selected_repo_id))
        setState((prev) => ({ ...prev, loading: false }))
        if (targetRepoId && !state.statusByRepoId[targetRepoId]) {
          void selectRepository(targetRepoId, true)
        }
        return
      }
      if (eventType === 'git_status_update' && isGitStatusSummary(data.status)) {
        applyStatus(data.status)
        return
      }
      if (eventType === 'git_diff_update' && isGitFileDiffResponse(data.diff)) {
        applyDiff(data.diff)
        return
      }
      if (eventType === 'git_operation_update') {
        const operation = asNonEmptyString(data.operation) === 'unstage_file' ? 'unstage_file' : 'stage_file'
        const status = asNonEmptyString(data.status) === 'failed'
          ? 'failed'
          : asNonEmptyString(data.status) === 'succeeded'
            ? 'succeeded'
            : 'running'
        setState((prev) => ({
          ...prev,
          operationByPath: mergeOperation(prev.operationByPath, '__repo__', {
            operation,
            status,
            message: asNonEmptyString(data.message),
          }),
        }))
        return
      }
      if (eventType === 'git_error') {
        const message = asNonEmptyString(data.message) || asNonEmptyString(data.error) || 'Git viewport stream error'
        setErrorCode(asNonEmptyString(data.error_code) || asNonEmptyString(data.code))
        setState((prev) => ({
          ...prev,
          loading: false,
          refreshing: false,
          diffLoading: false,
          error: message,
        }))
        return
      }
      if (eventType === 'git_diff_review_state') {
        const repositories = normalizeRepositories(data.repositories)
        const statusByRepoId = normalizeStatusMap(data.status_by_repo)
        const lastError = normalizeViewportError(data.last_error)
        if (lastError) setErrorCode(lastError.error_code)
        setState((prev) => {
          const nextRepositories = repositories.length ? repositories : prev.repositories
          return {
            ...prev,
            repositories: nextRepositories,
            statusByRepoId: Object.keys(statusByRepoId).length ? { ...prev.statusByRepoId, ...statusByRepoId } : prev.statusByRepoId,
            selectedRepoId: asNonEmptyString(data.selected_repo_id) || prev.selectedRepoId,
            selectedPath: asNonEmptyString(data.selected_file_path) || prev.selectedPath,
            diffKind: normalizeDiffKind(data.selected_diff_kind || prev.diffKind),
            loading: data.discovery_loading === true && nextRepositories.length === 0 && !lastError,
            refreshing: lastError ? false : prev.refreshing,
            diffLoading: lastError ? false : prev.diffLoading,
            error: lastError?.message || prev.error,
          }
        })
      }
    }

    processEvent(event)
  }, [applyDiff, applyRepositories, applyStatus, selectRepository, state.selectedRepoId, state.statusByRepoId])

  return {
    state,
    errorCode,
    selectedStatus,
    selectedFile,
    selectedDiff,
    statusCounts: selectedStatus?.counts || EMPTY_GIT_STATUS_COUNTS,
    bootstrap,
    loadRepositories,
    selectRepository,
    refresh,
    selectFile,
    setDiffKind,
    stageFile,
    unstageFile,
    handleStreamEvent,
  }
}
