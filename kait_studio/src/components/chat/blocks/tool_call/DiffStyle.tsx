import { memo, useCallback, useMemo, useState, type CSSProperties, type Dispatch, type SetStateAction } from 'react'
import { Check, CircleDashed, FileEdit, FilePlus, Files, ShieldCheck } from 'lucide-react'
import clsx from 'clsx'
import UnifiedDiffTable from '../../../common/UnifiedDiffTable'
import useStore from '../../../../stores/useStore'
import { buildDiffAppearancePreviewVars, resolveDiffAppearanceSettings } from '../../../../theme/diffAppearanceContract'
import {
  buildUnifiedDiffRows,
  normalizeDiffBlock,
  type DiffDisplayRow,
  type DiffOperationKey,
  type NormalizedDiffFile,
  type UnifiedDiffStats,
} from '../../../../utils/diff'
import { getLanguageFromPath } from '../../../../utils/languageMapping'
import { useTranslation, type TranslationKey } from '../../../../locales'
import { useChatViewportScope, useResolveChatViewportScopeForOpen } from '../../ChatRuntimeScopeContext'
import { applyViewportScopeState } from '../../core/viewportScope'
import {
  buildToolCallErrorRowClassName,
  buildToolCallRootClassName,
  useToolCallSegmentChrome,
} from './segmentChrome'
import { ToolCallSegmentHeader } from './ToolCallSegmentHeader'

interface DiffBlock {
  toolName?: string
  status?: 'running' | 'completed' | 'error' | string
  completed?: boolean
  result?: unknown
  partialArguments?: unknown
  arguments?: Record<string, unknown>
  toolArgs?: Record<string, unknown>
  [key: string]: unknown
}

interface DiffStyleProps {
  block: DiffBlock
  expanded?: boolean
  setExpanded?: Dispatch<SetStateAction<boolean>>
}

interface ParsedDiffEntry extends NormalizedDiffFile {
  rows: DiffDisplayRow[]
}

type DiffOperationTone = 'info' | 'success' | 'warning'

type DiffTranslator = (key: TranslationKey, params?: Record<string, string | number>) => string
const diffKey = (suffix: string): TranslationKey => `toolSegments.diff.${suffix}` as TranslationKey

const OPERATION_META: Record<
  DiffOperationKey,
  { labelKey: TranslationKey; icon: typeof FileEdit; tone: DiffOperationTone }
> = {
  edit_file: { labelKey: diffKey('actions.editFile'), icon: FileEdit, tone: 'info' },
  write_file: { labelKey: diffKey('actions.writeFile'), icon: FilePlus, tone: 'success' },
  batch_edit: { labelKey: diffKey('actions.batchEdit'), icon: Files, tone: 'info' },
  bulk_edit_files: { labelKey: diffKey('actions.bulkEdit'), icon: Files, tone: 'info' },
  patch_tx: { labelKey: diffKey('actions.patchTx'), icon: ShieldCheck, tone: 'warning' },
  corpus_mutation: { labelKey: diffKey('actions.corpusDiff'), icon: ShieldCheck, tone: 'info' },
}

const OPERATION_ICON_TONE: Record<DiffOperationTone, string> = {
  info: 'text-[var(--status-info-text)]',
  success: 'text-[var(--status-success-text)]',
  warning: 'text-[var(--status-warning-text)]',
}

const DIFF_ROWS_CACHE_LIMIT = 48
const INLINE_DIFF_VIRTUALIZE_THRESHOLD = 180
const diffRowsCache = new Map<string, DiffDisplayRow[]>()
const diffBlockSignatureCache = new WeakMap<object, string>()

function getCachedUnifiedDiffRows(diff: string): DiffDisplayRow[] {
  const cached = diffRowsCache.get(diff)
  if (cached) {
    diffRowsCache.delete(diff)
    diffRowsCache.set(diff, cached)
    return cached
  }

  const rows = buildUnifiedDiffRows(diff)
  diffRowsCache.set(diff, rows)
  if (diffRowsCache.size > DIFF_ROWS_CACHE_LIMIT) {
    const oldestKey = diffRowsCache.keys().next().value
    if (typeof oldestKey === 'string') {
      diffRowsCache.delete(oldestKey)
    }
  }
  return rows
}

function basename(path: string | null): string {
  if (!path) return 'file'
  const parts = path.split(/[\\/]/).filter(Boolean)
  return parts[parts.length - 1] || path
}

function compactMiddle(value: string, maxLength: number): string {
  if (value.length <= maxLength) return value
  if (maxLength <= 3) return value.slice(0, maxLength)
  const headLength = Math.max(1, Math.ceil((maxLength - 1) * 0.58))
  const tailLength = Math.max(1, maxLength - headLength - 1)
  return `${value.slice(0, headLength)}…${value.slice(-tailLength)}`
}

function displayFileName(path: string | null, maxLength = 64): string {
  return compactMiddle(basename(path), maxLength)
}

function displayPath(path: string | null, maxLength = 96): string {
  if (!path) return 'file'
  return compactMiddle(path.replace(/\\/g, '/'), maxLength)
}

function formatCount(value: number | null | undefined, fallback = 0): number {
  return typeof value === 'number' && Number.isFinite(value) ? value : fallback
}

function fullStringChecksum(value: string): string {
  let left = 2166136261 >>> 0
  let right = 2246822519 >>> 0
  for (let index = 0; index < value.length; index += 1) {
    const code = value.charCodeAt(index)
    left ^= code
    left = Math.imul(left, 16777619) >>> 0
    right ^= (code + (index & 0xff)) >>> 0
    right = Math.imul(right, 3266489917) >>> 0
  }
  return `${left.toString(36)}:${right.toString(36)}`
}

function buildComparableValueSignature(value: unknown, seen = new WeakSet<object>()): string {
  if (value === null) return 'null'
  if (value === undefined) return 'undefined'
  if (typeof value === 'string') {
    return `string:${value.length}:${fullStringChecksum(value)}:${value.slice(0, 32)}:${value.slice(-32)}`
  }
  if (typeof value === 'number' || typeof value === 'boolean' || typeof value === 'bigint') {
    return `${typeof value}:${String(value)}`
  }
  if (typeof value === 'symbol' || typeof value === 'function') {
    return typeof value
  }
  if (!value || typeof value !== 'object') return String(value)
  if (seen.has(value)) return '[circular]'
  seen.add(value)

  if (Array.isArray(value)) {
    return `[${value.map((item) => buildComparableValueSignature(item, seen)).join(',')}]`
  }

  const record = value as Record<string, unknown>
  return `{${Object.keys(record).sort().map((key) => (
    `${JSON.stringify(key)}:${buildComparableValueSignature(record[key], seen)}`
  )).join(',')}}`
}

function getComparableDiffBlockSignature(block: DiffBlock | undefined): string {
  if (!block || typeof block !== 'object') return ''
  const cached = diffBlockSignatureCache.get(block)
  if (cached !== undefined) return cached

  const signature = buildComparableValueSignature({
    toolName: block.toolName,
    status: block.status,
    completed: block.completed,
    result: block.result,
  })
  diffBlockSignatureCache.set(block, signature)
  return signature
}

function areDiffStylePropsEqual(prevProps: DiffStyleProps, nextProps: DiffStyleProps): boolean {
  return (
    prevProps.expanded === nextProps.expanded &&
    getComparableDiffBlockSignature(prevProps.block) === getComparableDiffBlockSignature(nextProps.block)
  )
}

function buildDiffStatBadgeStyle(tone: 'add' | 'remove'): CSSProperties {
  const accent = tone === 'add' ? 'var(--accent-success)' : 'var(--accent-error)'

  return {
    borderColor: `color-mix(in oklab, ${accent} 26%, var(--border-default) 74%)`,
    backgroundColor: `color-mix(in oklab, ${accent} 12%, var(--bg-elevated) 88%)`,
    color: `color-mix(in oklab, ${accent} 60%, var(--text-primary) 40%)`,
  }
}

function DiffStatBadge({ value, tone, badgeBaseClassName }: { value: number; tone: 'add' | 'remove'; badgeBaseClassName: string }) {
  return (
    <span
      className={clsx(badgeBaseClassName, 'font-semibold tabular-nums tracking-[-0.01em]', value === 0 && 'opacity-80')}
      style={buildDiffStatBadgeStyle(tone)}
    >
      {tone === 'add' ? `+${value}` : `-${value}`}
    </span>
  )
}

function DiffStatsInline({ stats, badgeBaseClassName }: { stats: UnifiedDiffStats; badgeBaseClassName: string }) {
  return (
    <div className="flex items-center gap-1.5">
      <DiffStatBadge tone="add" value={stats.added} badgeBaseClassName={badgeBaseClassName} />
      <DiffStatBadge tone="remove" value={stats.removed} badgeBaseClassName={badgeBaseClassName} />
    </div>
  )
}

function BatchEditMetric({ label, value }: { label: string; value: number | null }) {
  if (value === null) return null
  return (
    <span className="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] text-ide-muted">
      <span className="font-semibold tabular-nums">{value}</span>
      {label}
    </span>
  )
}

function formatFilesLabel(count: number, t: DiffTranslator): string {
  return t(diffKey('counts.files'), { count })
}

function DiffStyle({ block, expanded: propExpanded, setExpanded: propSetExpanded }: DiffStyleProps) {
  const { t } = useTranslation()
  const [localExpanded, setLocalExpanded] = useState(false)
  const { mode, chrome } = useToolCallSegmentChrome('mutator')
  const expanded = propExpanded ?? localExpanded
  const setExpanded = propSetExpanded ?? setLocalExpanded
  const viewportScope = useChatViewportScope()
  const resolveViewportScopeForOpen = useResolveChatViewportScopeForOpen()
  const createViewportInstance = useStore((state) => (state as any).createViewportInstance)
  const updateViewportState = useStore((state) => (state as any).updateViewportState)
  const diffAppearance = useStore((state) => (state as any).diffAppearance)
  const theme = useStore((state) => (state as any).theme)
  const colorStyle = useStore((state) => (state as any).colorStyle)

  const normalized = useMemo(
    () => normalizeDiffBlock({ result: block.result }),
    [block.result]
  )

  const diffAppearanceVars = useMemo(() => {
    if (!diffAppearance || !theme || !colorStyle) return undefined
    return buildDiffAppearancePreviewVars(resolveDiffAppearanceSettings({
      settings: diffAppearance,
      theme,
      colorStyle,
      root: typeof document !== 'undefined' ? document.documentElement : null,
    }))
  }, [colorStyle, diffAppearance, theme])

  const operationMeta = OPERATION_META[normalized.operation]
  const operationLabel = t(operationMeta.labelKey)
  const OperationIcon = operationMeta.icon
  const diffEntries = normalized.files
  const expandedDiffEntries = useMemo<ParsedDiffEntry[]>(
    () => (
      expanded
        ? diffEntries.map((entry) => ({
            ...entry,
            rows: getCachedUnifiedDiffRows(entry.diff),
          }))
        : []
    ),
    [diffEntries, expanded]
  )

  const primaryPath = normalized.primaryPath
  const primaryLanguage = getLanguageFromPath(primaryPath, 'plaintext')
  const batchEditReceipt = normalized.batchEditReceipt
  const isBatchEdit = normalized.operation === 'batch_edit'
  const isBatchDiff = diffEntries.length > 1 || Boolean(isBatchEdit && batchEditReceipt && batchEditReceipt.files.length > 1)
  const hasVisibleDiffStats = diffEntries.length > 0
  const displayStats = isBatchDiff
    ? normalized.aggregate
    : (diffEntries[0]?.stats ?? { added: 0, removed: 0, hunks: 0, diffChars: 0 })
  const primaryDiff = useMemo(
    () => diffEntries.find((entry) => entry.path === primaryPath)?.diff || diffEntries[0]?.diff || null,
    [diffEntries, primaryPath]
  )
  const batchDiff = useMemo(
    () => diffEntries
      .map((entry) => entry.diff.trim())
      .filter(Boolean)
      .join('\n\n'),
    [diffEntries]
  )

  const hasError = Boolean(block.status === 'error' || normalized.errorText)
  const isRunning = block.status === 'running' || (!block.completed && block.status !== 'completed' && !hasError)
  const hasUnavailableDiff = normalized.canonicalStatus === 'unavailable' || normalized.unavailableFiles.length > 0
  const canExpand = !hasError && !isRunning && (
    diffEntries.length > 0 || Boolean(normalized.snippet) || Boolean(batchEditReceipt)
  )
  const handleToggleExpanded = useCallback(() => {
    setExpanded((value) => !value)
  }, [setExpanded])

  const openInViewport = useCallback(
    (path: string, diff?: string, diffOnly = false) => {
      const title = displayFileName(path)
      const state: Record<string, unknown> = { filePath: path }
      if (typeof diff === 'string' && diff.trim()) {
        state.diff = diff
        state.diff_view_mode = 'snapshot'
        state.embedded_diff_preview = true
        if (diffOnly) state.embedded_diff_only = true
      }
      const effectiveViewportScope = viewportScope || resolveViewportScopeForOpen()
      const instanceId = createViewportInstance('file', applyViewportScopeState(state, effectiveViewportScope), title)
      if (instanceId && typeof diff === 'string' && diff.trim()) {
        updateViewportState(instanceId, {
          diff,
          diff_view_mode: 'snapshot',
          embedded_diff_preview: true,
          ...(diffOnly ? { embedded_diff_only: true } : {}),
        })
      }
    },
    [createViewportInstance, resolveViewportScopeForOpen, updateViewportState, viewportScope]
  )

  const openPatchPreviewInViewport = useCallback((diff: string) => {
    openInViewport('patch.diff', diff, true)
  }, [openInViewport])

  const visualStatus = hasError ? 'error' : isRunning ? 'running' : 'done'
  const summaryText = isRunning
    ? t(diffKey('summary.applyingChanges'))
    : isBatchEdit && batchEditReceipt
      ? t(diffKey('summary.batchEditReceipt'), {
        mode: batchEditReceipt.dryRun ? t(diffKey('badges.dryRun')) : t(diffKey('actions.batchEdit')),
        changed: formatCount(batchEditReceipt.filesChanged),
        requested: formatCount(batchEditReceipt.filesRequested, batchEditReceipt.files.length),
        replacements: formatCount(batchEditReceipt.totalReplacements),
      })
      : hasUnavailableDiff
        ? t(diffKey('states.diffUnavailable'))
        : normalized.summaryMessage || (
          isBatchDiff
            ? t(diffKey('summary.filesChanged'), { count: normalized.aggregate.fileCount })
            : t(diffKey('summary.changeApplied'))
        )

  return (
    <div className={buildToolCallRootClassName(chrome, visualStatus)} data-segment-family="diff" data-segment-mode={mode}>
      <ToolCallSegmentHeader
        chrome={chrome}
        status={visualStatus}
        renderIcon={({ className, size }) => (
          <OperationIcon size={size} className={clsx(className, OPERATION_ICON_TONE[operationMeta.tone])} />
        )}
        label={operationLabel}
        title={operationLabel}
        canExpand={canExpand}
        expanded={expanded}
        onToggleExpanded={handleToggleExpanded}
        expandLabel={t(diffKey('aria.showDetails'))}
        collapseLabel={t(diffKey('aria.hideDetails'))}
      >
        {primaryPath ? (
          <button
            onClick={() => openInViewport(primaryPath, primaryDiff || undefined)}
            className="inline-flex min-w-0 max-w-full items-center gap-1 text-[11px] text-ide-muted hover:text-ide-text transition-colors"
            title={primaryPath}
          >
            <FileEdit size={11} className="text-[var(--status-info-text)]" />
            <span className="max-w-[260px] shrink min-w-0 overflow-hidden text-ellipsis whitespace-nowrap font-mono" data-testid="diff-primary-file-name">{displayFileName(primaryPath)}</span>
          </button>
        ) : null}
        {!hasError && hasVisibleDiffStats && <DiffStatsInline stats={displayStats} badgeBaseClassName={chrome.badgeBaseClassName} />}
        {isRunning && hasVisibleDiffStats && (
          <span className="inline-flex items-center rounded-full border border-[var(--status-info-border)] bg-[var(--status-info-surface)] px-1.5 py-0.5 text-[10px] leading-none text-[var(--status-info-text)]">
            {t(diffKey('badges.live'))}
          </span>
        )}
        {isBatchEdit && batchEditReceipt?.dryRun && (
          <span className="inline-flex items-center rounded-full border border-[var(--status-info-border)] bg-[var(--status-info-surface)] px-1.5 py-0.5 text-[10px] leading-none text-[var(--status-info-text)]">
            {t(diffKey('badges.dryRun'))}
          </span>
        )}
        {isBatchDiff && (() => {
          const batchFileCount = isBatchEdit && batchEditReceipt
            ? formatCount(batchEditReceipt.filesRequested, batchEditReceipt.files.length)
            : normalized.aggregate.fileCount
          const batchFileLabel = formatFilesLabel(batchFileCount, t)

          return batchDiff ? (
            <button
              type="button"
              onClick={() => openInViewport('batch-edit.diff', batchDiff, true)}
              className="inline-flex min-w-0 items-center rounded-sm px-1 py-0.5 text-[10px] text-[var(--status-info-text)] transition-colors hover:bg-[var(--status-info-surface)] hover:text-[var(--on-surface-control)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-primary)]/30"
              title={t(diffKey('aria.openBatchEditDiff'), { count: batchFileCount })}
              aria-label={t(diffKey('aria.openBatchEditDiff'), { count: batchFileCount })}
            >
              <span className="truncate">{batchFileLabel}</span>
            </button>
          ) : (
            <span className="truncate text-[10px]">{batchFileLabel}</span>
          )
        })()}
      </ToolCallSegmentHeader>

      {hasError ? (
        <div className={clsx(buildToolCallErrorRowClassName(chrome), 'mt-1.5')}>
          <div className="text-[11px] font-medium leading-4">{normalized.errorText || t(diffKey('states.unknownError'))}</div>
        </div>
      ) : (
        <div className={chrome.summaryClassName}>{summaryText}</div>
      )}

      {!hasError && isRunning && (
        <div className="mt-1.5 space-y-1 animate-pulse">
          <div className="h-2 rounded w-1/3" />
          <div className="h-2 rounded w-1/2" />
        </div>
      )}

      {!hasError && expanded && canExpand && (
        <div className="mt-2 space-y-2">
          {isBatchEdit && batchEditReceipt ? (
            <div
              className={clsx(
                'rounded border px-2 py-1.5 space-y-2 text-[11px]',
                batchEditReceipt.dryRun
                  ? 'border-[var(--status-info-border)] bg-[var(--status-info-surface)]'
                  : 'border-ide-border/70'
              )}
            >
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-medium text-ide-text">
                  {batchEditReceipt.dryRun ? t(diffKey('sections.dryRunBatchEdit')) : t(diffKey('sections.batchEdit'))}
                </span>
                <BatchEditMetric label={t(diffKey('metrics.filesChanged'))} value={batchEditReceipt.filesChanged} />
                <BatchEditMetric label={t(diffKey('metrics.filesRequested'))} value={batchEditReceipt.filesRequested} />
                <BatchEditMetric label={t(diffKey('metrics.edits'))} value={batchEditReceipt.totalEdits} />
                <BatchEditMetric label={t(diffKey('metrics.replacements'))} value={batchEditReceipt.totalReplacements} />
                {hasVisibleDiffStats && <DiffStatsInline stats={normalized.aggregate} badgeBaseClassName={chrome.badgeBaseClassName} />}
              </div>

              <div className="space-y-1">
                {batchEditReceipt.files.map((file) => {
                  const diffEntry = diffEntries.find((entry) => entry.id === file.id || entry.path === file.path) || null
                  const canOpen = Boolean(file.path && diffEntry?.diff)
                  return (
                    <div key={file.id} className="rounded-md px-2 py-1.5">
                      <div className="flex min-w-0 items-center gap-2">
                        {file.changed ? (
                          <Check size={11} className="shrink-0 text-[var(--status-success-text)]" />
                        ) : (
                          <CircleDashed size={11} className="shrink-0" />
                        )}
                        {canOpen && file.path ? (
                          <button
                            type="button"
                            onClick={() => openInViewport(file.path as string, diffEntry?.diff)}
                            className="min-w-0 truncate text-left text-[11px] text-ide-text transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-primary)]/30"
                            title={file.path}
                            aria-label={t(diffKey('aria.openBatchEditFile'), { file: displayFileName(file.path) })}
                          >
                            {displayFileName(file.path)}
                          </button>
                        ) : (
                          <span className="min-w-0 truncate text-[11px] text-ide-text" title={file.path || undefined}>
                            {displayFileName(file.path)}
                          </span>
                        )}
                        <span
                          className={clsx(
                            'ml-auto rounded-full px-1.5 py-0.5 text-[10px]',
                            file.changed
                              ? 'bg-[var(--status-success-surface)] text-[var(--status-success-text)] ring-1 ring-inset ring-[var(--status-success-border)]'
                              : 'text-ide-muted'
                          )}
                        >
                          {file.changed ? t(diffKey('states.changed')) : t(diffKey('states.noChange'))}
                        </span>
                      </div>
                      <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[10px] text-ide-muted">
                        {file.editsApplied !== null && <span>{t(diffKey('counts.edits'), { count: file.editsApplied })}</span>}
                        {file.replacements !== null && <span>{t(diffKey('counts.replacements'), { count: file.replacements })}</span>}
                        {file.autoCorrectionInfo && (
                          <span title={file.autoCorrectionInfo} className="text-[var(--status-warning-text)]">{t(diffKey('states.autoCorrected'))}</span>
                        )}
                        {diffEntry?.diff && <span>{t(diffKey('states.diffAvailable'))}</span>}
                      </div>
                      {!file.diff && file.snippet && (
                        <pre className="mt-1 max-h-24 overflow-auto whitespace-pre-wrap break-words rounded p-1.5 font-mono text-[10px] leading-4 text-ide-muted">
                          {file.snippet}
                        </pre>
                      )}
                    </div>
                  )
                })}
              </div>
            </div>
          ) : isBatchDiff && (
            <div className="rounded border border-ide-border/70 px-2 py-1.5 space-y-1.5 text-[11px]">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-medium text-ide-text">{t(diffKey('summary.filesChanged'), { count: normalized.aggregate.fileCount })}</span>
                <DiffStatsInline stats={normalized.aggregate} badgeBaseClassName={chrome.badgeBaseClassName} />
                {normalized.aggregate.replacements !== null && (
                  <span className="text-[10px] text-ide-muted">{t(diffKey('metrics.replacementsWithCount'), { count: normalized.aggregate.replacements })}</span>
                )}
              </div>
              <div className="flex flex-wrap gap-1.5">
                {diffEntries.map((entry) => (
                  entry.path ? (
                    <button
                      key={`quick-open-${entry.id}`}
                      type="button"
                      onClick={() => openInViewport(entry.path as string, entry.diff)}
                      className="inline-flex items-center gap-1 rounded border border-ide-border/70 px-2 py-0.5 text-[11px] text-ide-muted hover:text-ide-text transition-colors"
                      title={entry.path}
                      aria-label={t(diffKey('aria.openChangedFile'), { file: displayFileName(entry.path) })}
                    >
                      <FileEdit size={10} className="text-[var(--status-info-text)]" />
                      <span className="font-mono">{displayFileName(entry.path)}</span>
                    </button>
                  ) : null
                ))}
              </div>
            </div>
          )}

          {expandedDiffEntries.map((entry) => (
            <div key={entry.id} className="overflow-hidden rounded-lg border border-ide-border/55 bg-[color:var(--diff-appearance-editor-background,var(--bg-primary))] shadow-[inset_0_1px_0_rgba(255,255,255,0.035)]">
              <div className="flex min-w-0 items-center gap-2 border-b bg-[color:var(--diff-appearance-editor-background,var(--bg-primary))] px-3 py-1.5 text-[11px]">
                {entry.path ? (
                  <button
                    onClick={() => openInViewport(entry.path as string, entry.diff)}
                    className="inline-flex min-w-0 max-w-full items-center gap-1 text-ide-muted hover:text-ide-text transition-colors"
                    title={entry.path}
                  >
                    <FileEdit size={10} className="text-[var(--status-info-text)]" />
                    <span className="max-w-full min-w-0 overflow-hidden text-ellipsis whitespace-nowrap font-mono" data-testid="diff-entry-path-label">{displayPath(entry.path)}</span>
                  </button>
                ) : (
                  <span className="text-ide-muted">{t(diffKey('sections.patch'))}</span>
                )}
                <div className="ml-auto">
                  <DiffStatsInline stats={entry.stats} badgeBaseClassName={chrome.badgeBaseClassName} />
                </div>
              </div>

              <UnifiedDiffTable
                diff={entry.diff}
                rows={entry.rows}
                appearanceVars={diffAppearanceVars}
                virtualized
                virtualizeThreshold={INLINE_DIFF_VIRTUALIZE_THRESHOLD}
                virtualRowHeight={24}
                virtualOverscan={16}
                filePath={entry.path || primaryPath}
                language={getLanguageFromPath(entry.path || primaryPath, primaryLanguage)}
                onShowFullDiff={() => (entry.path ? openInViewport(entry.path, entry.diff) : openPatchPreviewInViewport(entry.diff))}
                showFullDiffLabel={entry.path ? t(diffKey('aria.openFullFileDiff')) : t(diffKey('aria.openFullPatchDiff'))}
              />
            </div>
          ))}

          {diffEntries.length === 0 && normalized.snippet && (
            <pre className="max-h-56 overflow-auto rounded border border-ide-border/70 p-2 font-mono text-[11px] leading-5 text-ide-text whitespace-pre-wrap break-words">
              {normalized.snippet}
            </pre>
          )}
        </div>
      )}
    </div>
  )
}

export default memo(DiffStyle, areDiffStylePropsEqual)
