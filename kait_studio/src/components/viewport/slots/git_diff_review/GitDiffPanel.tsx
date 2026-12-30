import { useTranslation } from '../../../../locales'
import clsx from 'clsx'
import { AlignLeft, Columns2 } from 'lucide-react'
import { useMemo, type CSSProperties } from 'react'

import UnifiedDiffTable from '../../../common/UnifiedDiffTable'

import { buildSplitDiffPairs, buildUnifiedDiffRowsFromGitResponse, type SplitDiffDisplayPair } from './diffAdapter'
import { basenameFromPathLike } from './pathLabels'
import type { GitChangedFile, GitDiffKind, GitDiffViewMode, GitFileDiffResponse, GitReviewOptions } from './types'

interface GitDiffPanelProps {
  selectedFile: GitChangedFile | null
  diff: GitFileDiffResponse | null
  diffKind: GitDiffKind
  viewMode: GitDiffViewMode
  reviewOptions: GitReviewOptions
  appearanceVars?: Record<`--${string}`, string>
  loading?: boolean
  onDiffKindChange: (diffKind: GitDiffKind) => void
  onViewModeChange: (viewMode: GitDiffViewMode) => void
}

function EmptyState({ title, detail }: { title: string; detail?: string }) {
  return (
    <div className="flex h-full items-center justify-center p-8 text-center">
      <div>
        <div className="text-sm font-medium text-ide-text">{title}</div>
        {detail ? <div className="mt-1 max-w-md text-xs text-ide-muted">{detail}</div> : null}
      </div>
    </div>
  )
}

function DiffSideCell({
  row,
  side,
  wordWrap,
}: {
  row: NonNullable<SplitDiffDisplayPair['left']>
  side: 'left' | 'right'
  wordWrap: boolean
}) {
  const isActiveLine = side === 'left' ? row.oldNumber !== null : row.newNumber !== null
  const lineNumber = side === 'left' ? row.oldNumber : row.newNumber
  const activeLineToneClass = row.tone === 'add'
    ? 'git-diff-review__stat-add'
    : row.tone === 'remove'
      ? 'git-diff-review__stat-remove'
      : row.tone === 'hunk'
        ? 'text-[color:var(--diff-appearance-moved-border,var(--accent-primary))]'
        : 'text-ide-muted'
  return (
    <div
      className={clsx(
        'grid min-w-0 grid-cols-[20px_46px_minmax(0,1fr)] items-start gap-x-2 border-l-2 px-2 py-0.5 text-[11px] leading-6 tracking-[-0.01em] text-[color:var(--diff-appearance-editor-foreground,var(--text-primary))]',
        row.tone === 'add' && 'git-diff-review__split-row--add',
        row.tone === 'remove' && 'git-diff-review__split-row--remove',
        row.tone === 'hunk' && 'git-diff-review__split-row--hunk',
        row.tone === 'meta' && 'git-diff-review__split-row--meta',
        row.tone === 'context' && 'git-diff-review__split-row--context'
      )}
    >
      <span className={clsx(
        'font-semibold tabular-nums',
        row.tone === 'add' && 'git-diff-review__stat-add',
        row.tone === 'remove' && 'git-diff-review__stat-remove',
        row.tone === 'hunk' && 'text-[color:var(--diff-appearance-moved-border,var(--accent-primary))]',
        (row.tone === 'context' || row.tone === 'meta') && 'text-ide-muted'
      )}>
        {row.marker}
      </span>
      <span className={clsx('select-none text-right tabular-nums', isActiveLine ? activeLineToneClass : '')}>
        {lineNumber ?? ''}
      </span>
      <span className={clsx('min-w-0', wordWrap ? 'whitespace-pre-wrap break-words' : 'whitespace-pre')}>
        {row.content || ' '}
      </span>
    </div>
  )
}

function SplitPlaceholderCell() {
  return <div className="min-h-7 border-l-2 border-l-transparent bg-[color:var(--diff-appearance-editor-background,var(--bg-primary))] px-2 py-0.5" />
}

function SplitDiffTable({
  pairs,
  wordWrap,
  appearanceVars,
}: {
  pairs: SplitDiffDisplayPair[]
  wordWrap: boolean
  appearanceVars?: Record<`--${string}`, string>
}) {
  const { t } = useTranslation()
  return (
    <div
      className="h-full overflow-auto bg-[color:var(--diff-appearance-editor-background,var(--bg-primary))] font-mono text-[color:var(--diff-appearance-editor-foreground,var(--text-primary))]"
      style={appearanceVars as CSSProperties | undefined}
    >
      <div className="sticky top-0 z-10 grid min-w-[760px] grid-cols-2 border-b border-ide-border bg-[color:var(--diff-appearance-panel-background,var(--bg-primary))] text-[11px] font-semibold uppercase tracking-wide text-ide-muted">
        <div className="border-r border-ide-border px-3 py-1.5">{t('viewport.gitReview.before')}</div>
        <div className="px-3 py-1.5">{t('viewport.gitReview.after')}</div>
      </div>
      <div className="min-w-[760px]">
        {pairs.map((pair) => (
          <div
            key={pair.id}
            className={clsx(
              'grid grid-cols-2',
              pair.tone === 'hunk' && 'border-y border-ide-border/50',
              pair.tone === 'change' && 'border-y border-transparent'
            )}
          >
            <div className="min-w-0 border-r border-ide-border/70">
              {pair.left ? <DiffSideCell row={pair.left} side="left" wordWrap={wordWrap} /> : <SplitPlaceholderCell />}
            </div>
            <div className="min-w-0">
              {pair.right ? <DiffSideCell row={pair.right} side="right" wordWrap={wordWrap} /> : <SplitPlaceholderCell />}
            </div>
          </div>
        ))}
      </div>
    </div>
  )
}

export function GitDiffPanel({
  selectedFile,
  diff,
  diffKind,
  viewMode,
  reviewOptions,
  appearanceVars,
  loading = false,
  onDiffKindChange,
  onViewModeChange,
}: GitDiffPanelProps) {
  const { t } = useTranslation()
  const rows = useMemo(() => buildUnifiedDiffRowsFromGitResponse(diff), [diff])
  const displayRows = useMemo(() => {
    if (!rows) return null
    return rows
      .filter((row) => !reviewOptions.hideWhitespace || (row.tone !== 'add' && row.tone !== 'remove') || row.content.trim().length > 0)
      .filter((row) => !reviewOptions.diffsCollapsed || row.tone === 'meta' || row.tone === 'hunk')
  }, [rows, reviewOptions.hideWhitespace, reviewOptions.diffsCollapsed])
  const splitPairs = useMemo(
    () => (viewMode === 'split' ? buildSplitDiffPairs(displayRows) : []),
    [viewMode, displayRows]
  )

  if (!selectedFile) {
    return <EmptyState title={t('viewport.gitReview.selectFile')} detail={t('viewport.gitReview.selectFileHint')} />
  }

  const canShowDiff = Boolean(diff?.unified_diff && rows)
  const canShowUnstaged = Boolean(selectedFile.unstaged_status || selectedFile.is_untracked)
  const canShowStaged = Boolean(selectedFile.staged_status)
  const changeSummary = diff?.stats
    ? `+${(diff.stats.additions ?? 0).toLocaleString()} −${(diff.stats.deletions ?? 0).toLocaleString()}`
    : null
  const selectedDisplayPath = selectedFile.display_path || selectedFile.path
  const selectedFileName = basenameFromPathLike(selectedDisplayPath)
  const previousFileName = selectedFile.old_path ? basenameFromPathLike(selectedFile.old_path) : null

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="git-diff-review__diff-header flex min-h-11 items-center justify-between gap-3 px-3 py-2">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <div className="truncate text-sm font-semibold text-ide-text" title={selectedDisplayPath}>
              {selectedFileName}
            </div>
            {changeSummary ? <span className="git-diff-review__change-summary shrink-0 text-xs">{changeSummary}</span> : null}
          </div>
          {previousFileName ? <div className="truncate text-xs text-ide-muted" title={selectedFile.old_path || undefined}>{t('viewport.gitReview.renamedFrom', { name: previousFileName })}</div> : null}
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <div className="git-diff-review-segmented text-xs" aria-label={t('viewport.gitReview.diffSource')}>
            <button
              type="button"
              className="git-diff-review-segmented__button"
              data-active={diffKind === 'unstaged' || undefined}
              disabled={!canShowUnstaged}
              onClick={() => onDiffKindChange('unstaged')}
            >
              {t('viewport.gitReview.unstaged')}
            </button>
            <button
              type="button"
              className="git-diff-review-segmented__button"
              data-active={diffKind === 'staged' || undefined}
              disabled={!canShowStaged}
              onClick={() => onDiffKindChange('staged')}
            >
              {t('viewport.gitReview.staged')}
            </button>
          </div>
          <div className="git-diff-review-segmented text-xs" aria-label={t('viewport.gitReview.viewMode')}>
            <button
              type="button"
              className="git-diff-review-segmented__button"
              data-active={viewMode === 'split' || undefined}
              title={t('viewport.gitReview.switchSplit')}
              aria-label={t('viewport.gitReview.switchSplit')}
              onClick={() => onViewModeChange('split')}
            >
              <Columns2 size={13} />
              {t('viewport.gitReview.split')}
            </button>
            <button
              type="button"
              className="git-diff-review-segmented__button"
              data-active={viewMode === 'unified' || undefined}
              title={t('viewport.gitReview.switchUnified')}
              aria-label={t('viewport.gitReview.switchUnified')}
              onClick={() => onViewModeChange('unified')}
            >
              <AlignLeft size={13} />
              {t('viewport.gitReview.unified')}
            </button>
          </div>
        </div>
      </div>
      <div className="min-h-0 flex-1 overflow-hidden bg-ide-bg">
        {loading ? (
          <EmptyState title={t('viewport.gitReview.loadingDiff')} />
        ) : diff?.is_binary ? (
          <EmptyState title={t('viewport.gitReview.binary')} detail={t('viewport.gitReview.binaryHint')} />
        ) : diff?.is_too_large || diff?.truncated ? (
          <EmptyState title={t('viewport.gitReview.tooLarge')} detail={t('viewport.gitReview.tooLargeHint', { limit: diff.limits.max_bytes.toLocaleString() })} />
        ) : canShowDiff && diff?.unified_diff ? (
          viewMode === 'split' ? (
            <SplitDiffTable pairs={splitPairs} wordWrap={reviewOptions.wordWrap} appearanceVars={appearanceVars} />
          ) : (
            <UnifiedDiffTable
              diff={diff.unified_diff}
              rows={displayRows || undefined}
              filePath={diff.path}
              language={selectedFile.language || undefined}
              appearanceVars={appearanceVars}
              className={clsx('h-full', reviewOptions.wordWrap && '[&_.kait-unified-diff-row__content]:whitespace-pre-wrap [&_.kait-unified-diff-row__content]:break-words')}
              virtualized
              virtualizeThreshold={160}
              maxRows={reviewOptions.expandedPreview ? 3000 : 1200}
            />
          )
        ) : (
          <EmptyState title={t('viewport.gitReview.noDiff')} detail={t('viewport.gitReview.noDiffHint')} />
        )}
      </div>
    </div>
  )
}

export default GitDiffPanel
