import { useTranslation } from '../../../../locales'
import clsx from 'clsx'
import { AlertTriangle, GitBranch, Loader2 } from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from 'react'

import useStore from '../../../../stores/useStore'
import {
  buildDiffAppearancePreviewVars,
  resolveDiffAppearanceSettings,
} from '../../../../theme/diffAppearanceContract'
import type { ViewportInstance } from '../../../../types/viewport'
import type { CanvasBindMode } from '../../canvasBinding'
import GitChangedFileTree from './GitChangedFileTree'
import GitDiffPanel from './GitDiffPanel'
import GitDiffReviewToolbar from './GitDiffReviewToolbar'
import { useGitDiffReviewController } from './useGitDiffReviewController'
import { useGitDiffReviewSession } from './useGitDiffReviewSession'
import {
  DEFAULT_GIT_REVIEW_OPTIONS,
  normalizeDiffViewMode,
  type GitChangedFile,
  type GitDiffViewMode,
  type GitReviewOptionKey,
  type GitReviewOptions,
} from './types'

interface GitDiffReviewRendererProps {
  instance: ViewportInstance
  isActive?: boolean
  canvasNodeId?: string
  canvasBindMode?: CanvasBindMode
  canvasTargetAiId?: string
  canvasTargetAiName?: string
}

function readBoolean(value: unknown, fallback: boolean): boolean {
  return typeof value === 'boolean' ? value : fallback
}

function readReviewOptions(state: Record<string, unknown>): GitReviewOptions {
  const options = typeof state.review_options === 'object' && state.review_options !== null
    ? state.review_options as Record<string, unknown>
    : {}
  return {
    wordWrap: readBoolean(options.wordWrap ?? state.review_word_wrap, DEFAULT_GIT_REVIEW_OPTIONS.wordWrap),
    hideWhitespace: readBoolean(options.hideWhitespace ?? state.review_hide_whitespace, DEFAULT_GIT_REVIEW_OPTIONS.hideWhitespace),
    wordDiff: readBoolean(options.wordDiff ?? state.review_word_diff, DEFAULT_GIT_REVIEW_OPTIONS.wordDiff),
    expandedPreview: readBoolean(options.expandedPreview ?? state.review_expanded_preview, DEFAULT_GIT_REVIEW_OPTIONS.expandedPreview),
    diffsCollapsed: readBoolean(options.diffsCollapsed ?? state.review_diffs_collapsed, DEFAULT_GIT_REVIEW_OPTIONS.diffsCollapsed),
    loadFullFiles: readBoolean(options.loadFullFiles ?? state.review_load_full_files, DEFAULT_GIT_REVIEW_OPTIONS.loadFullFiles),
  }
}

function readInstanceState(instance: ViewportInstance): Record<string, unknown> {
  return typeof instance.state === 'object' && instance.state !== null && !Array.isArray(instance.state)
    ? instance.state as Record<string, unknown>
    : {}
}

export function GitDiffReviewRenderer({
  instance,
  isActive = true,
  canvasNodeId,
  canvasBindMode = 'global',
  canvasTargetAiId,
}: GitDiffReviewRendererProps) {
  const { t } = useTranslation()
  const initialViewportState = readInstanceState(instance)
  const [filesVisible, setFilesVisible] = useState(() => readBoolean(initialViewportState.files_visible, true))
  const [viewMode, setViewMode] = useState<GitDiffViewMode>(() => normalizeDiffViewMode(initialViewportState.diff_view_mode))
  const [reviewOptions, setReviewOptions] = useState<GitReviewOptions>(() => readReviewOptions(initialViewportState))
  const colorStyle = useStore((store) => store.colorStyle)
  const diffAppearance = useStore((store) => store.diffAppearance)
  const theme = useStore((store) => store.theme)
  const updateViewportState = useStore((store) => store.updateViewportState)
  const resolvedDiffAppearance = useMemo(
    () => resolveDiffAppearanceSettings({
      settings: diffAppearance,
      theme,
      colorStyle,
      root: typeof document !== 'undefined' ? document.documentElement : null,
    }),
    [colorStyle, diffAppearance, theme]
  )
  const diffAppearanceVars = useMemo(
    () => buildDiffAppearancePreviewVars(resolvedDiffAppearance),
    [resolvedDiffAppearance]
  )
  const streamEventHandlerRef = useRef<(event: Parameters<ReturnType<typeof useGitDiffReviewController>['handleStreamEvent']>[0]) => void>(() => undefined)
  const handleStreamEvent = useCallback((event: Parameters<ReturnType<typeof useGitDiffReviewController>['handleStreamEvent']>[0]) => {
    streamEventHandlerRef.current(event)
  }, [])
  const sessionBridge = useGitDiffReviewSession({
    instance,
    isActive,
    canvasNodeId,
    canvasBindMode,
    canvasTargetAiId,
    onStreamEvent: handleStreamEvent,
  })
  const controller = useGitDiffReviewController({
    instance,
    sessionId: sessionBridge.sessionId,
    ownerProfileId: sessionBridge.ownerProfileId,
    boundAiId: sessionBridge.boundAiId,
  })

  useEffect(() => {
    streamEventHandlerRef.current = controller.handleStreamEvent
  }, [controller.handleStreamEvent])

  useEffect(() => {
    controller.bootstrap()
  }, [controller.bootstrap])

  const persistViewportUiState = useCallback((patch: Record<string, unknown>) => {
    updateViewportState(instance.id, patch)
  }, [instance.id, updateViewportState])

  const toggleFilesVisible = useCallback(() => {
    setFilesVisible((value) => {
      const next = !value
      persistViewportUiState({ files_visible: next })
      return next
    })
  }, [persistViewportUiState])

  const handleViewModeChange = useCallback((nextMode: GitDiffViewMode) => {
    setViewMode(nextMode)
    persistViewportUiState({ diff_view_mode: nextMode })
  }, [persistViewportUiState])

  const handleToggleReviewOption = useCallback((option: GitReviewOptionKey) => {
    setReviewOptions((current) => {
      const next = {
        ...current,
        [option]: !current[option],
      }
      persistViewportUiState({ review_options: next })
      return next
    })
  }, [persistViewportUiState])

  const handleSelectRepository = useCallback((repoId: string) => {
    void controller.selectRepository(repoId, true)
  }, [controller.selectRepository])

  const handleRefresh = useCallback(() => {
    void controller.refresh()
  }, [controller.refresh])

  const handleStageFile = useCallback((file: GitChangedFile) => {
    void controller.stageFile(file)
  }, [controller.stageFile])

  const handleUnstageFile = useCallback((file: GitChangedFile) => {
    void controller.unstageFile(file)
  }, [controller.unstageFile])

  const error = sessionBridge.sessionError || sessionBridge.streamError || controller.state.error
  const isFilesystemConfigMissing = controller.errorCode === 'filesystem_config_missing' && Boolean(controller.state.error)
  const selectedFiles = controller.selectedStatus?.files || []

  return (
    <div
      className="git-diff-review flex h-full min-h-0 flex-col bg-ide-bg text-ide-text"
      data-testid="git-diff-review-renderer"
      style={diffAppearanceVars as CSSProperties}
    >
      <GitDiffReviewToolbar
        repositories={controller.state.repositories}
        selectedRepoId={controller.state.selectedRepoId}
        selectedStatus={controller.selectedStatus}
        counts={controller.statusCounts}
        filesVisible={filesVisible}
        viewMode={viewMode}
        reviewOptions={reviewOptions}
        loading={controller.state.loading}
        refreshing={controller.state.refreshing}
        onSelectRepository={handleSelectRepository}
        onRefresh={handleRefresh}
        onToggleFiles={toggleFilesVisible}
        onViewModeChange={handleViewModeChange}
        onToggleReviewOption={handleToggleReviewOption}
      />
      {error ? (
        <div className="border-b border-red-500/30 bg-red-500/10 px-3 py-2 text-xs text-red-200" role="alert">
          {error}
        </div>
      ) : null}
      {!sessionBridge.sessionId && controller.state.loading ? (
        <div className="flex flex-1 items-center justify-center gap-2 text-sm text-ide-muted">
          <Loader2 className="animate-spin" size={16} />
          {t('viewport.gitReview.starting')}
        </div>
      ) : controller.state.repositories.length === 0 && controller.state.loading ? (
        <div className="flex flex-1 items-center justify-center gap-2 text-sm text-ide-muted">
          <Loader2 className="animate-spin" size={16} />
          {t('viewport.gitReview.discovering')}
        </div>
      ) : isFilesystemConfigMissing ? (
        <div className="flex flex-1 items-center justify-center p-8 text-center text-sm text-ide-muted">
          <div>
            <AlertTriangle className="mx-auto mb-2 text-amber-300" size={28} />
            <div className="font-medium text-ide-text">{t('viewport.gitReview.filesystemMissing')}</div>
            <div className="mt-1 max-w-md text-xs">{t('viewport.gitReview.filesystemHint')}</div>
          </div>
        </div>
      ) : controller.state.repositories.length === 0 && !controller.state.loading ? (
        <div className="flex flex-1 items-center justify-center p-8 text-center text-sm text-ide-muted">
          <div>
            <GitBranch className="mx-auto mb-2 opacity-60" size={28} />
            <div className="font-medium text-ide-text">{t('viewport.gitReview.repositoriesMissing')}</div>
            <div className="mt-1 max-w-md text-xs">{t('viewport.gitReview.repositoriesHint')}</div>
          </div>
        </div>
      ) : (
        <div className={clsx(
          'git-diff-review__body min-h-0 flex-1',
          filesVisible ? 'git-diff-review__body--with-files' : 'git-diff-review__body--diff-only'
        )}>
          {filesVisible ? (
            <aside className="git-diff-review__sidebar min-h-0">
              <GitChangedFileTree
                files={selectedFiles}
                selectedPath={controller.state.selectedPath}
                operationByPath={controller.state.operationByPath}
                onSelectFile={controller.selectFile}
                onStageFile={handleStageFile}
                onUnstageFile={handleUnstageFile}
              />
            </aside>
          ) : null}
          <main className="git-diff-review__main min-h-0">
            <GitDiffPanel
              selectedFile={controller.selectedFile}
              diff={controller.selectedDiff}
              diffKind={controller.state.diffKind}
              viewMode={viewMode}
              reviewOptions={reviewOptions}
              appearanceVars={diffAppearanceVars}
              loading={controller.state.diffLoading}
              onDiffKindChange={controller.setDiffKind}
              onViewModeChange={handleViewModeChange}
            />
          </main>
        </div>
      )}
    </div>
  )
}

export default GitDiffReviewRenderer
