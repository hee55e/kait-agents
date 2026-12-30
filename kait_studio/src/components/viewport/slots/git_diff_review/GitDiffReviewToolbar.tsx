import { useTranslation, type TranslationKey } from '../../../../locales'
import clsx from 'clsx'
import {
  AlignLeft,
  Check,
  ChevronDown,
  Columns2,
  Copy,
  Eye,
  EyeOff,
  FileSearch,
  ListCollapse,
  MoreHorizontal,
  RefreshCw,
  Search,
  WholeWord,
} from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState, type ElementType } from 'react'

import GitRepositorySelector from './GitRepositorySelector'
import GitStatusBadges from './GitStatusBadges'
import { summarizeChangedFiles } from './pathTree'
import type {
  GitDiffViewMode,
  GitRepositorySummary,
  GitReviewOptionKey,
  GitReviewOptions,
  GitStatusCounts,
  GitStatusSummary,
} from './types'

interface GitDiffReviewToolbarProps {
  repositories: GitRepositorySummary[]
  selectedRepoId: string | null
  selectedStatus: GitStatusSummary | null
  counts: GitStatusCounts
  filesVisible: boolean
  viewMode: GitDiffViewMode
  reviewOptions: GitReviewOptions
  loading?: boolean
  refreshing?: boolean
  onSelectRepository: (repoId: string) => void
  onRefresh: () => void
  onToggleFiles: () => void
  onViewModeChange: (viewMode: GitDiffViewMode) => void
  onToggleReviewOption: (option: GitReviewOptionKey) => void
}

interface ReviewMenuItem {
  key: GitReviewOptionKey
  label: TranslationKey
  icon: ElementType
}

interface ReviewMenuGroup {
  label: TranslationKey
  items: ReviewMenuItem[]
}

const REVIEW_MENU_GROUPS: ReviewMenuGroup[] = [
  {
    label: 'viewport.gitReview.options.reading',
    items: [
      { key: 'wordWrap', label: 'viewport.gitReview.options.wordWrap', icon: AlignLeft },
      { key: 'expandedPreview', label: 'viewport.gitReview.options.expandedPreview', icon: Search },
    ],
  },
  {
    label: 'viewport.gitReview.options.diffFilter',
    items: [
      { key: 'hideWhitespace', label: 'viewport.gitReview.options.hideWhitespace', icon: EyeOff },
      { key: 'wordDiff', label: 'viewport.gitReview.options.wordDiff', icon: WholeWord },
      { key: 'diffsCollapsed', label: 'viewport.gitReview.options.collapseHunks', icon: ListCollapse },
    ],
  },
  {
    label: 'viewport.gitReview.options.fetch',
    items: [
      { key: 'loadFullFiles', label: 'viewport.gitReview.options.loadFullFiles', icon: FileSearch },
    ],
  },
]

function useCloseOnOutsideClick(isOpen: boolean, onClose: () => void) {
  const ref = useRef<HTMLDivElement | null>(null)
  useEffect(() => {
    if (!isOpen) return undefined
    const handlePointerDown = (event: MouseEvent) => {
      const target = event.target as Node | null
      if (target && ref.current?.contains(target)) return
      onClose()
    }
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose()
    }
    document.addEventListener('mousedown', handlePointerDown)
    document.addEventListener('keydown', handleKeyDown)
    return () => {
      document.removeEventListener('mousedown', handlePointerDown)
      document.removeEventListener('keydown', handleKeyDown)
    }
  }, [isOpen, onClose])
  return ref
}

export function GitDiffReviewToolbar({
  repositories,
  selectedRepoId,
  selectedStatus,
  counts,
  filesVisible,
  viewMode,
  reviewOptions,
  loading = false,
  refreshing = false,
  onSelectRepository,
  onRefresh,
  onToggleFiles,
  onViewModeChange,
  onToggleReviewOption,
}: GitDiffReviewToolbarProps) {
  const { t } = useTranslation()
  const [reviewMenuOpen, setReviewMenuOpen] = useState(false)
  const closeReviewMenu = useCallback(() => setReviewMenuOpen(false), [])
  const menuRef = useCloseOnOutsideClick(reviewMenuOpen, closeReviewMenu)
  const branchName = selectedStatus?.branch?.name || 'detached'
  const totalChanges = counts.staged + counts.unstaged + counts.untracked + counts.conflicted
  const selectedRepository = repositories.find((repository) => repository.repo_id === selectedRepoId) || null
  const diffSummary = useMemo(
    () => (selectedStatus ? summarizeChangedFiles(selectedStatus.files) : { additions: 0, deletions: 0, known: false }),
    [selectedStatus]
  )
  const aheadBehind = selectedStatus?.branch
    ? [
        selectedStatus.branch.ahead ? `↑${selectedStatus.branch.ahead}` : null,
        selectedStatus.branch.behind ? `↓${selectedStatus.branch.behind}` : null,
      ].filter(Boolean).join(' ')
    : ''
  const branchLabel = `${branchName}${aheadBehind ? ` ${aheadBehind}` : ''}`

  return (
    <div className="git-diff-review-toolbar border-b border-ide-border bg-ide-bg">
      <div className="git-diff-review-toolbar__grid min-h-11 px-3 py-2">
        <div className="git-diff-review-toolbar__repo min-w-0">
          <GitRepositorySelector
            repositories={repositories}
            selectedRepoId={selectedRepoId}
            disabled={loading || refreshing}
            onSelect={onSelectRepository}
          />
        </div>

        <div className="git-diff-review-toolbar__summary min-w-0">
          {selectedStatus ? (
            <span className="git-diff-review-toolbar__branch shrink-0 px-2 py-1 text-xs" title={t('viewport.gitReview.currentBranch')}>
              {branchLabel}
            </span>
          ) : null}
          <GitStatusBadges counts={counts} isClean={selectedStatus?.is_clean} />
          {diffSummary.known ? (
            <span className="git-diff-review-toolbar__delta shrink-0 px-2 py-1 text-xs" title={t('viewport.gitReview.lineDelta')}>
              <span className="git-diff-review__stat-add">+{diffSummary.additions.toLocaleString()}</span>
              <span className="mx-1">/</span>
              <span className="git-diff-review__stat-remove">−{diffSummary.deletions.toLocaleString()}</span>
            </span>
          ) : null}
          {!selectedStatus?.is_clean && totalChanges > 0 ? (
            <span className="git-diff-review-toolbar__notice truncate text-xs text-ide-muted" title={t('viewport.gitReview.largeDiffHint')}>
              {t('viewport.gitReview.largeDiffNotice')}
            </span>
          ) : null}
        </div>

        {selectedRepository ? (
          <div className="git-diff-review-toolbar__identity min-w-0 text-[10px] leading-tight text-ide-muted">
            <span className="truncate font-medium text-ide-text" title={selectedRepository.root_path}>{selectedRepository.name}</span>
            <span className="truncate" title={selectedRepository.root_path}>{selectedRepository.root_path}</span>
          </div>
        ) : null}

        <div className="git-diff-review-toolbar__actions shrink-0">
          <button
            type="button"
            className="git-diff-review-toolbar__icon-button inline-flex h-7 w-7 items-center justify-center rounded-md text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text disabled:cursor-not-allowed disabled:opacity-60"
            disabled={loading || refreshing}
            onClick={onRefresh}
            aria-label={t('viewport.gitReview.refreshStatus')}
            title={t('viewport.gitReview.refresh')}
          >
            <RefreshCw size={14} className={refreshing ? 'animate-spin' : undefined} />
          </button>

          <div className="relative" ref={menuRef}>
            <button
              type="button"
              className={clsx(
                'git-diff-review-toolbar__icon-button inline-flex h-7 w-7 items-center justify-center rounded-md text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text',
                reviewMenuOpen && 'bg-ide-hover text-ide-text'
              )}
              aria-label={t('viewport.gitReview.options.title')}
              aria-haspopup="menu"
              aria-expanded={reviewMenuOpen}
              title={t('viewport.gitReview.options.title')}
              onClick={() => setReviewMenuOpen((value) => !value)}
            >
              <MoreHorizontal size={16} />
            </button>

            {reviewMenuOpen ? (
              <div
                role="menu"
                className="git-diff-review-options-menu absolute right-0 top-full z-30 mt-2 w-64 overflow-hidden rounded-xl border border-ide-border bg-ide-sidebar text-sm text-ide-text shadow-none"
              >
                <div className="border-b border-ide-border/70 px-3 py-2">
                  <div className="text-[11px] font-semibold uppercase tracking-[0.16em] text-ide-muted">{t('viewport.gitReview.options.title')}</div>
                  <div className="mt-0.5 truncate text-xs text-ide-text">{t('viewport.gitReview.options.hint')}</div>
                </div>
                <div className="p-1.5">
                  <button
                    type="button"
                    role="menuitemcheckbox"
                    aria-checked={viewMode === 'unified'}
                    className="git-diff-review-options-menu__item git-diff-review-options-menu__item--primary flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-xs transition-colors hover:bg-ide-hover"
                    onClick={() => onViewModeChange(viewMode === 'split' ? 'unified' : 'split')}
                  >
                    {viewMode === 'split' ? <AlignLeft size={14} /> : <Columns2 size={14} />}
                    <span className="min-w-0 flex-1">
                      <span className="block font-medium">{viewMode === 'split' ? t('viewport.gitReview.unifiedDiff') : t('viewport.gitReview.splitDiff')}</span>
                      <span className="block text-[10px] text-ide-muted">{t('viewport.gitReview.switchCurrentView')}</span>
                    </span>
                    <ChevronDown size={12} className="rotate-[-90deg] text-ide-muted" />
                  </button>

                  {REVIEW_MENU_GROUPS.map((group) => (
                    <div key={group.label} className="mt-2 first:mt-1">
                      <div className="px-2 pb-1 text-[10px] font-semibold uppercase tracking-[0.14em]">{t(group.label)}</div>
                      {group.items.map((item) => {
                        const Icon = item.icon
                        const checked = reviewOptions[item.key]
                        return (
                          <button
                            key={item.key}
                            type="button"
                            role="menuitemcheckbox"
                            aria-checked={checked}
                            className="git-diff-review-options-menu__item flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs transition-colors hover:bg-ide-hover"
                            onClick={() => onToggleReviewOption(item.key)}
                          >
                            <Icon size={14} className={checked ? 'text-ide-accent' : 'text-ide-muted'} />
                            <span className="flex-1">{t(item.label)}</span>
                            {checked ? <Check size={13} className="text-ide-accent" /> : null}
                          </button>
                        )
                      })}
                    </div>
                  ))}
                </div>
                <div className="border-t border-ide-border/70 p-1.5">
                  <button
                    type="button"
                    role="menuitem"
                    className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text"
                    onClick={() => {
                      void navigator.clipboard?.writeText?.(branchName)
                      closeReviewMenu()
                    }}
                  >
                    <Copy size={14} />
                    <span>{t('viewport.gitReview.copyBranch')}</span>
                  </button>
                </div>
              </div>
            ) : null}
          </div>

          <button
            type="button"
            className="git-diff-review-toolbar__icon-button inline-flex h-7 w-7 items-center justify-center rounded-md text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text"
            onClick={onToggleFiles}
            aria-pressed={filesVisible}
            aria-label={filesVisible ? t('viewport.gitReview.hideFiles') : t('viewport.gitReview.showFiles')}
            title={filesVisible ? t('viewport.gitReview.hideFiles') : t('viewport.gitReview.showFiles')}
          >
            {filesVisible ? <EyeOff size={15} /> : <Eye size={15} />}
          </button>

          <div className="git-diff-review-toolbar__divider" />
          <div className="git-diff-review-toolbar__view-mode git-diff-review-segmented text-xs" aria-label={t('viewport.gitReview.viewMode')}>
            <button
              type="button"
              className="git-diff-review-segmented__button"
              data-active={viewMode === 'split' || undefined}
              aria-label={t('viewport.gitReview.switchSplit')}
              title={t('viewport.gitReview.splitDiff')}
              onClick={() => onViewModeChange('split')}
            >
              <Columns2 size={13} />
              <span className="git-diff-review-toolbar__mode-label">{t('viewport.gitReview.split')}</span>
            </button>
            <button
              type="button"
              className="git-diff-review-segmented__button"
              data-active={viewMode === 'unified' || undefined}
              aria-label={t('viewport.gitReview.switchUnified')}
              title={t('viewport.gitReview.unifiedDiff')}
              onClick={() => onViewModeChange('unified')}
            >
              <AlignLeft size={13} />
              <span className="git-diff-review-toolbar__mode-label">{t('viewport.gitReview.unified')}</span>
            </button>
          </div>
        </div>
      </div>
    </div>
  )
}

export default GitDiffReviewToolbar
