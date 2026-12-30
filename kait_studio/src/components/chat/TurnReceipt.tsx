import { CheckCircle2, ChevronDown, CircleDashed, Database, FileCheck2, FileCode2, Image, LoaderCircle, Music2, TerminalSquare, TestTubeDiagonal, Video, XCircle } from 'lucide-react'
import { type MouseEvent, useCallback, useMemo, useState } from 'react'
import { useTranslation, type TranslationKey } from '../../locales'
import useStore from '../../stores/useStore'
import { resolveMediaUrlForRender } from '../../utils/mediaUrl'
import { resolveMarkdownFileReference, type MarkdownFileReference, type MarkdownFileReferenceKind } from '../common/markdown/fileReferences'
import { resolveFileReferenceIconSource } from '../common/markdown/fileReferenceIcons'
import { resolveCorpusPathViewportOpenTarget } from '../viewport/corpusPathViewportOpenTarget'
import { resolveFilePathViewportOpenTarget } from '../viewport/filePathViewportOpenTarget'
import { useResolveChatViewportScopeForOpen } from './ChatRuntimeScopeContext'
import { applyViewportScopeState } from './core/viewportScope'
import type { TurnReceiptArtifact, TurnReceiptCorpusChange, TurnReceiptFileChange, TurnReceiptModel, TurnReceiptStatus, TurnReceiptToolRun, TurnReceiptVerification } from './utils/turnReceipt'

interface TurnReceiptProps {
  receipt: TurnReceiptModel
}

const RECEIPT_PREVIEW_LIMIT = 8
const TOOL_RUN_PREVIEW_LIMIT = 8
type TurnReceiptTranslator = (key: TranslationKey, params?: Record<string, string | number>) => string
const turnReceiptKey = (suffix: string): TranslationKey => `toolSegments.turnReceipt.${suffix}` as TranslationKey

function countText(
  t: TurnReceiptTranslator,
  count: number,
  singularSuffix: string,
  pluralSuffix = `${singularSuffix}Plural`
): string {
  return t(turnReceiptKey(`counts.${count === 1 ? singularSuffix : pluralSuffix}`), { count: count.toLocaleString() })
}

function formatDelta(receipt: TurnReceiptModel, t: TurnReceiptTranslator): string | null {
  const diff = receipt.diff
  if (!diff) return null
  const parts = [countText(t, diff.fileCount, 'realDiff')]
  if (diff.editPassCount > diff.fileCount) parts.push(countText(t, diff.editPassCount, 'editPass'))
  if (diff.replacements !== null && diff.replacements > 0) parts.push(countText(t, diff.replacements, 'replacement'))
  return parts.join(' · ')
}

function formatStatus(status: TurnReceiptStatus, t: TurnReceiptTranslator): string {
  if (status === 'passed') return t(turnReceiptKey('status.passed'))
  if (status === 'failed') return t(turnReceiptKey('status.failed'))
  if (status === 'running') return t(turnReceiptKey('status.running'))
  return t(turnReceiptKey('status.checked'))
}

function statusClassName(status: TurnReceiptStatus): string {
  if (status === 'passed') return 'turn-receipt__status turn-receipt__status--passed'
  if (status === 'failed') return 'turn-receipt__status turn-receipt__status--failed'
  if (status === 'running') return 'turn-receipt__status turn-receipt__status--running'
  return 'turn-receipt__status'
}

function summaryMarkClassName(status: TurnReceiptStatus): string {
  const base = 'turn-receipt__summary-mark'
  if (status === 'passed' || status === 'failed' || status === 'running') {
    return `${base} ${base}--${status}`
  }
  return base
}

function statusToneClassName(status: TurnReceiptStatus): string {
  if (status === 'passed') return 'turn-receipt__evidence-glyph turn-receipt__evidence-glyph--passed'
  if (status === 'failed') return 'turn-receipt__evidence-glyph turn-receipt__evidence-glyph--failed'
  if (status === 'running') return 'turn-receipt__evidence-glyph turn-receipt__evidence-glyph--running'
  return 'turn-receipt__evidence-glyph turn-receipt__evidence-glyph--unknown'
}

function StatusGlyph({ status }: { status: TurnReceiptStatus }) {
  if (status === 'passed') return <CheckCircle2 size={13} aria-hidden="true" />
  if (status === 'failed') return <XCircle size={13} aria-hidden="true" />
  if (status === 'running') return <LoaderCircle size={13} aria-hidden="true" />
  return <CircleDashed size={13} aria-hidden="true" />
}

interface EvidenceRowProps {
  label: string
  status: TurnReceiptStatus
  source?: string | null
  title?: string | null
  t: TurnReceiptTranslator
}

function EvidenceRow({ label, status, source, title, t }: EvidenceRowProps) {
  const rowTitle = title && title !== label ? title : undefined

  return (
    <div className="turn-receipt__evidence-row" title={rowTitle}>
      <span className={statusToneClassName(status)}>
        <StatusGlyph status={status} />
      </span>
      <span className="turn-receipt__evidence-copy">
        <span className="turn-receipt__evidence-label">{label}</span>
        {source ? <span className="turn-receipt__evidence-source">{source}</span> : null}
      </span>
      <span className={statusClassName(status)}>{formatStatus(status, t)}</span>
    </div>
  )
}

function buildSummary(receipt: TurnReceiptModel, t: TurnReceiptTranslator): string {
  const chunks: string[] = []
  const delta = formatDelta(receipt, t)
  if (delta) chunks.push(delta)
  if (receipt.corpusChanges.length > 0) chunks.push(countText(t, receipt.corpusChanges.length, 'memoryUpdate'))
  if (receipt.artifacts.length > 0) chunks.push(countText(t, receipt.artifacts.length, 'artifact'))
  if (receipt.verifications.length > 0) {
    const failed = receipt.verifications.filter((item) => item.status === 'failed').length
    if (failed > 0) {
      chunks.push(t(turnReceiptKey('counts.checksFailed'), { failed: failed.toLocaleString(), total: receipt.verifications.length.toLocaleString() }))
    }
  }
  return chunks.length > 0 ? chunks.join(' · ') : t(turnReceiptKey('title'))
}

function resolveReceiptSummaryStatus(receipt: TurnReceiptModel): TurnReceiptStatus {
  if (receipt.totals.failures > 0) return 'failed'
  if (
    receipt.toolRuns.some((item) => item.status === 'running') ||
    receipt.verifications.some((item) => item.status === 'running')
  ) {
    return 'running'
  }
  if (
    receipt.toolRuns.some((item) => item.status === 'passed') ||
    receipt.verifications.some((item) => item.status === 'passed') ||
    receipt.diff ||
    receipt.corpusChanges.length > 0 ||
    receipt.artifacts.length > 0
  ) {
    return 'passed'
  }
  return 'unknown'
}

function ReceiptSummaryGlyph({ status }: { status: TurnReceiptStatus }) {
  if (status === 'failed') return <XCircle size={13} aria-hidden="true" />
  if (status === 'running') return <LoaderCircle size={13} aria-hidden="true" />
  if (status === 'passed') return <FileCheck2 size={13} aria-hidden="true" />
  return <FileCode2 size={13} aria-hidden="true" />
}

function fileName(path: string | null, t?: TurnReceiptTranslator): string {
  if (!path) return t ? t(turnReceiptKey('fallbacks.untitledFile')) : 'Untitled file'
  const parts = path.split(/[\\/]/).filter(Boolean)
  return parts[parts.length - 1] || path
}

function fileExtension(name: string): string | null {
  const match = name.match(/\.([A-Za-z0-9][A-Za-z0-9_-]{0,11})$/)
  return match ? match[1].toLowerCase() : null
}

function fileKind(extension: string | null): MarkdownFileReferenceKind {
  if (!extension) return 'file'
  if (extension === 'md' || extension === 'markdown' || extension === 'mdx') return 'markdown'
  if (extension === 'html' || extension === 'htm') return 'html'
  if (['png', 'jpg', 'jpeg', 'gif', 'webp', 'svg', 'avif'].includes(extension)) return 'image'
  if (['mp4', 'mov', 'webm', 'm4v'].includes(extension)) return 'video'
  if (['mp3', 'wav', 'm4a', 'ogg'].includes(extension)) return 'audio'
  if (extension === 'pdf') return 'pdf'
  if (['ts', 'tsx', 'js', 'jsx', 'py', 'css', 'scss', 'json', 'yaml', 'yml', 'xml', 'rs', 'go', 'java', 'sh', 'ps1', 'sql'].includes(extension)) return 'code'
  if (['txt', 'log', 'csv', 'toml', 'ini'].includes(extension)) return 'text'
  return 'file'
}

function buildReceiptFileReference(path: string | null): MarkdownFileReference | null {
  if (!path) return null
  const resolved = resolveMarkdownFileReference(path)
  if (resolved) return resolved
  const name = fileName(path)
  if (!name) return null
  const extension = fileExtension(name)
  return {
    raw: path,
    path,
    displayPath: path,
    href: `#kait-file:${encodeURIComponent(path)}`,
    fileName: name,
    extension,
    typeLabel: extension ? extension.toUpperCase() : 'FILE',
    kind: fileKind(extension),

    action: 'open',
  }
}

function ReceiptFileIcon({ path }: { path: string | null }) {
  const reference = buildReceiptFileReference(path)
  if (!reference) {
    return <FileCode2 size={15} aria-hidden="true" />
  }
  const iconSource = resolveFileReferenceIconSource(reference)
  return (
    <span
      aria-hidden="true"
      className="turn-receipt__file-icon-svg"
      dangerouslySetInnerHTML={{ __html: iconSource.svg }}
    />
  )
}

function diffTokenClassName(kind: 'add' | 'remove', value: number): string {
  const tone = kind === 'add' ? 'turn-receipt__diff-token--add' : 'turn-receipt__diff-token--remove'
  const base = `turn-receipt__diff-token ${tone}`
  return value === 0 ? `${base} turn-receipt__diff-token--zero` : base
}

function isPlainLeftClick(event: MouseEvent<HTMLElement>): boolean {
  if (event.defaultPrevented) return false
  if (event.button !== 0) return false
  if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return false
  return true
}

interface ViewportOpenStore {
  createViewportInstance?: (type: string, initialState?: Record<string, unknown>, title?: string | null) => string | null
  activateViewport?: (instanceId: string) => void
  viewportPanelOpen?: boolean
  toggleViewportPanel?: () => void
}

function formatOperations(file: TurnReceiptFileChange): string {
  const operations = file.operations.length > 0 ? file.operations : [file.operation]
  return operations.map((operation) => operation.replace(/_/g, ' ')).join(', ')
}

function formatFileChangeContext(file: TurnReceiptFileChange, t: TurnReceiptTranslator): string {
  const parts = [file.evidenceSource === 'console' ? t(turnReceiptKey('labels.consoleDiff')) : formatOperations(file)]
  if (file.editPasses > 1) parts.push(countText(t, file.editPasses, 'pass'))
  if (file.diffPreviews.length > 0) parts.push(t(turnReceiptKey('labels.diffPreview')))
  return parts.join(' · ')
}

function normalizeReceiptDiffHeaderPath(path: string | null): string {
  const normalized = (path || 'file').replace(/\\/g, '/').replace(/^\/+/, '')
  return normalized || 'file'
}

function buildReceiptFileDiffPreview(file: TurnReceiptFileChange): string | null {
  const previews = file.diffPreviews.filter((preview) => preview.diff.trim().length > 0)
  if (previews.length === 0) return null

  const headerPath = normalizeReceiptDiffHeaderPath(file.path)
  return previews.map((preview, index) => {
    const operation = preview.operation.replace(/_/g, '-')
    const source = preview.evidenceSource === 'console' ? 'console' : 'filesystem'
    const receiptHeader = [
      `diff --git a/${headerPath} b/${headerPath}`,
      `index receipt-pass-${index + 1}-${operation}..receipt-pass-${index + 1}-${source} 100644`,
    ].join('\n')
    return `${receiptHeader}\n${preview.diff.trimEnd()}`
  }).join('\n')
}

function formatCorpusAction(action: TurnReceiptCorpusChange['action']): string {
  return action.replace(/_/g, ' ')
}

function corpusActionClassName(action: TurnReceiptCorpusChange['action']): string {
  const normalized = String(action || '').toLowerCase()
  if (normalized === 'write') return 'turn-receipt__corpus-pill turn-receipt__corpus-pill--write'
  if (normalized === 'patch') return 'turn-receipt__corpus-pill turn-receipt__corpus-pill--patch'
  if (normalized === 'delete') return 'turn-receipt__corpus-pill turn-receipt__corpus-pill--delete'
  return 'turn-receipt__corpus-pill'
}

function formatCorpusContext(item: TurnReceiptCorpusChange, t: TurnReceiptTranslator): string {
  const path = item.path || ''
  if (path.startsWith('/knowledge/')) return t(turnReceiptKey('labels.knowledgeCorpus'))
  if (path.startsWith('/memory/')) return t(turnReceiptKey('labels.memoryCorpus'))
  return t(turnReceiptKey('fallbacks.corpusEntry'))
}

interface CorpusChangeRowProps {
  item: TurnReceiptCorpusChange
  onOpen: (item: TurnReceiptCorpusChange) => void
  t: TurnReceiptTranslator
}

function CorpusChangeRow({ item, onOpen, t }: CorpusChangeRowProps) {
  const canOpen = Boolean(item.path)
  const handleClick = useCallback((event: MouseEvent<HTMLButtonElement>) => {
    if (!isPlainLeftClick(event)) return
    onOpen(item)
  }, [item, onOpen])

  const content = (
    <>
      <span className="turn-receipt__file-main">
        <span className="turn-receipt__file-icon turn-receipt__corpus-icon"><Database size={14} aria-hidden="true" /></span>
        <span className="turn-receipt__file-copy">
          <span className="turn-receipt__file-name" title={item.path || undefined}>{item.path || t(turnReceiptKey('fallbacks.corpusEntry'))}</span>
          <span className="turn-receipt__file-context">{formatCorpusContext(item, t)}</span>
        </span>
      </span>
      <span className={corpusActionClassName(item.action)}>{formatCorpusAction(item.action)}</span>
    </>
  )

  if (!canOpen) {
    return <div className="turn-receipt__file-row turn-receipt__corpus-row">{content}</div>
  }

  return (
    <button
      type="button"
      className="turn-receipt__file-row turn-receipt__file-row--interactive turn-receipt__corpus-row"
      title={t(turnReceiptKey('tooltips.openCorpusPath'), { path: item.path || t(turnReceiptKey('fallbacks.corpusEntry')) })}
      aria-label={t(turnReceiptKey('aria.openCorpusPath'), { path: item.path || t(turnReceiptKey('fallbacks.corpusEntry')) })}
      onClick={handleClick}
    >
      {content}
    </button>
  )
}

interface ReceiptFileRowProps {
  file: TurnReceiptFileChange
  onOpen: (file: TurnReceiptFileChange) => void
  t: TurnReceiptTranslator
}

function ReceiptFileRow({ file, onOpen, t }: ReceiptFileRowProps) {
  const handleClick = useCallback((event: MouseEvent<HTMLButtonElement>) => {
    if (!isPlainLeftClick(event)) return
    onOpen(file)
  }, [file, onOpen])

  const content = (
    <>
      <span className="turn-receipt__file-main">
        <span className="turn-receipt__file-icon"><ReceiptFileIcon path={file.path} /></span>
        <span className="turn-receipt__file-copy">
          <span className="turn-receipt__file-name" title={file.path || undefined}>{fileName(file.path, t)}</span>
          <span className="turn-receipt__file-context">
            {formatFileChangeContext(file, t)}
          </span>
        </span>
      </span>
      <span className="turn-receipt__diff-meter" aria-label={`${file.stats.added.toLocaleString()} additions, ${file.stats.removed.toLocaleString()} deletions`}>
        <span className={diffTokenClassName('add', file.stats.added)}>+{file.stats.added.toLocaleString()}</span>
        <span className={diffTokenClassName('remove', file.stats.removed)}>-{file.stats.removed.toLocaleString()}</span>
      </span>
    </>
  )

  if (!file.path) {
    return <div className="turn-receipt__file-row">{content}</div>
  }

  return (
    <button
      type="button"
      className="turn-receipt__file-row turn-receipt__file-row--interactive"
      title={file.evidenceSource === 'console' && file.command ? t(turnReceiptKey('tooltips.consoleDiffFrom'), { command: file.command }) : file.diffPreviews.length > 0 ? t(turnReceiptKey('tooltips.openDiffPreview'), { path: file.path }) : t(turnReceiptKey('tooltips.openPath'), { path: file.path })}
      aria-label={file.evidenceSource === 'console' ? t(turnReceiptKey('aria.openConsoleDiff'), { path: file.path }) : file.diffPreviews.length > 0 ? t(turnReceiptKey('aria.openDiffPreview'), { path: file.path }) : t(turnReceiptKey('aria.openFile'), { path: file.path })}
      onClick={handleClick}
    >
      {content}
    </button>
  )
}

function artifactKindLabel(item: TurnReceiptArtifact, t: TurnReceiptTranslator): string {
  if (item.source === 'gallery') return t(turnReceiptKey('labels.galleryAsset'))
  if (item.kind === 'image') return t(turnReceiptKey('labels.imageAsset'))
  if (item.kind === 'video') return t(turnReceiptKey('labels.videoAsset'))
  if (item.kind === 'audio') return t(turnReceiptKey('labels.audioAsset'))
  return t(turnReceiptKey('labels.artifactAsset'))
}

function ArtifactGlyph({ item, url }: { item: TurnReceiptArtifact; url: string | null }) {
  if (item.kind === 'image' && url) {
    return <img src={url} alt="" className="turn-receipt__artifact-thumb-image" loading="lazy" decoding="async" />
  }
  if (item.kind === 'video') return <Video size={15} aria-hidden="true" />
  if (item.kind === 'audio') return <Music2 size={15} aria-hidden="true" />
  return <Image size={15} aria-hidden="true" />
}

function ArtifactRow({ item, t }: { item: TurnReceiptArtifact; t: TurnReceiptTranslator }) {
  const renderUrl = item.url ? resolveMediaUrlForRender(item.url) || item.url : null
  const content = (
    <>
      <span className="turn-receipt__artifact-main">
        <span className="turn-receipt__artifact-thumb"><ArtifactGlyph item={item} url={renderUrl} /></span>
        <span className="turn-receipt__file-copy">
          <span className="turn-receipt__file-name" title={item.label}>{item.label}</span>
          <span className="turn-receipt__file-context">{artifactKindLabel(item, t)}</span>
        </span>
      </span>
      <span className="turn-receipt__artifact-pill">{item.kind}</span>
    </>
  )

  if (!renderUrl) {
    return <div className="turn-receipt__file-row turn-receipt__artifact-row">{content}</div>
  }

  return (
    <a
      className="turn-receipt__file-row turn-receipt__file-row--interactive turn-receipt__artifact-row"
      href={renderUrl}
      target="_blank"
      rel="noreferrer"
      title={t(turnReceiptKey('tooltips.openAsset'), { label: item.label })}
      aria-label={t(turnReceiptKey('aria.openAsset'), { label: item.label })}
    >
      {content}
    </a>
  )
}

export default function TurnReceipt({ receipt }: TurnReceiptProps) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const [showAllFiles, setShowAllFiles] = useState(false)
  const [showAllToolRuns, setShowAllToolRuns] = useState(false)
  const [debugOpen, setDebugOpen] = useState(false)
  const summary = useMemo(() => buildSummary(receipt, t), [receipt, t])
  const summaryStatus = useMemo(() => resolveReceiptSummaryStatus(receipt), [receipt])

  const visibleFiles = showAllFiles
    ? receipt.diff?.files || []
    : receipt.diff?.files.slice(0, RECEIPT_PREVIEW_LIMIT) || []
  const hiddenFileCount = Math.max(0, (receipt.diff?.files.length || 0) - RECEIPT_PREVIEW_LIMIT)

  const visibleToolRuns = showAllToolRuns
    ? receipt.toolRuns
    : receipt.toolRuns.slice(0, TOOL_RUN_PREVIEW_LIMIT)
  const hiddenToolRunCount = Math.max(0, receipt.toolRuns.length - TOOL_RUN_PREVIEW_LIMIT)

  const debugCount = receipt.verifications.length + receipt.toolRuns.length
  const hasDebugDetails = debugCount > 0
  const failedChecks = receipt.verifications.filter((item) => item.status === 'failed').length
  const hasDetails = Boolean(
    receipt.diff?.files.length ||
    receipt.corpusChanges.length ||
    receipt.artifacts.length ||
    receipt.verifications.length ||
    receipt.toolRuns.length
  )
  const resolveViewportScopeForOpen = useResolveChatViewportScopeForOpen()
  const openViewportTarget = useCallback((slotType: string, initialState: Record<string, unknown>, title: string) => {
    const store = useStore.getState() as ViewportOpenStore
    if (typeof store.createViewportInstance !== 'function') return

    const viewportScope = resolveViewportScopeForOpen()
    const instanceId = store.createViewportInstance(
      slotType,
      applyViewportScopeState({
        ...initialState,
        turn_receipt_reference: true,
      }, viewportScope),
      title
    )
    if (instanceId && typeof store.activateViewport === 'function') {
      store.activateViewport(instanceId)
    }
    if (!viewportScope && store.viewportPanelOpen === false && typeof store.toggleViewportPanel === 'function') {
      store.toggleViewportPanel()
    }
  }, [resolveViewportScopeForOpen])

  const openFilePath = useCallback((path: string | null) => {
    if (!path) return
    const target = resolveFilePathViewportOpenTarget({ path, fileName: fileName(path, t) })
    openViewportTarget(target.slotType, target.initialState, target.title)
  }, [openViewportTarget, t])

  const openFileChange = useCallback((file: TurnReceiptFileChange) => {
    if (!file.path) return
    const diffPreview = buildReceiptFileDiffPreview(file)
    if (!diffPreview) {
      openFilePath(file.path)
      return
    }

    const name = fileName(file.path, t)
    openViewportTarget(
      'file',
      {
        filePath: file.path,
        diff: diffPreview,
        diff_view_mode: 'snapshot',
        turn_receipt_diff_preview: true,
      },
      `${name} diff`
    )
  }, [openFilePath, openViewportTarget, t])

  const openCorpusChange = useCallback((item: TurnReceiptCorpusChange) => {
    if (!item.path) return
    const store = useStore.getState() as ViewportOpenStore
    const target = resolveCorpusPathViewportOpenTarget({
      path: item.path,
      storeState: store,
    })
    if (!target) return

    openViewportTarget(
      target.slotType,
      {
        ...target.initialState,
        turn_receipt_corpus_reference: true,
        turn_receipt_corpus_action: item.action,
      },
      target.title
    )
  }, [openViewportTarget])

  return (
    <section className="turn-receipt" aria-label={t(turnReceiptKey('title'))}>
      <button
        type="button"
        className="turn-receipt__summary"
        aria-expanded={open}
        onClick={() => setOpen((value) => !value)}
      >
        <span className={summaryMarkClassName(summaryStatus)} aria-hidden="true">
          <ReceiptSummaryGlyph status={summaryStatus} />
        </span>
        <span className="turn-receipt__summary-copy">
          <span className="turn-receipt__eyebrow">{t(turnReceiptKey('title'))}</span>
          <span className="turn-receipt__headline">{summary}</span>
        </span>
        {failedChecks > 0 ? <span className="turn-receipt__failure-pill">{t(turnReceiptKey('counts.failed'), { count: failedChecks.toLocaleString() })}</span> : null}
        {hasDetails ? <ChevronDown className="turn-receipt__chevron" size={15} aria-hidden="true" /> : null}
      </button>

      {open && hasDetails ? (
        <div className="turn-receipt__body">
          {receipt.diff ? (
            <div className="turn-receipt__section">
              <div className="turn-receipt__section-title">
                <FileCode2 size={13} aria-hidden="true" />
                {t(turnReceiptKey('sections.fileChanges'))}
              </div>
              <div className="turn-receipt__file-list">
                {visibleFiles.map((file) => (
                  <ReceiptFileRow file={file} key={file.id} onOpen={openFileChange} t={t} />
                ))}
                {hiddenFileCount > 0 || showAllFiles ? (
                  <button
                    type="button"
                    className="turn-receipt__more-button"
                    aria-expanded={showAllFiles}
                    onClick={() => setShowAllFiles((value) => !value)}
                  >
                    <ChevronDown size={13} aria-hidden="true" />
                    <span>{showAllFiles ? t(turnReceiptKey('actions.collapseFiles')) : t(turnReceiptKey('actions.showMoreFiles'), { count: hiddenFileCount.toLocaleString() })}</span>
                  </button>
                ) : null}
              </div>
            </div>
          ) : null}

          {receipt.corpusChanges.length > 0 ? (
            <div className="turn-receipt__section">
              <div className="turn-receipt__section-title">
                <Database size={13} aria-hidden="true" />
                {t(turnReceiptKey('sections.memory'))}
              </div>
              <div className="turn-receipt__file-list turn-receipt__corpus-list">
                {receipt.corpusChanges.map((item) => (
                  <CorpusChangeRow item={item} key={item.id} onOpen={openCorpusChange} t={t} />
                ))}
              </div>
            </div>
          ) : null}

          {receipt.artifacts.length > 0 ? (
            <div className="turn-receipt__section">
              <div className="turn-receipt__section-title">
                <Image size={13} aria-hidden="true" />
                {t(turnReceiptKey('sections.artifacts'))}
              </div>
              {receipt.artifacts.map((item) => (
                <ArtifactRow item={item} key={item.id} t={t} />
              ))}
            </div>
          ) : null}

          {hasDebugDetails ? (
            <div className="turn-receipt__section turn-receipt__section--debug">
              <button
                type="button"
                className="turn-receipt__debug-toggle"
                aria-expanded={debugOpen}
                onClick={() => setDebugOpen((value) => !value)}
              >
                <span className="turn-receipt__section-title">
                  <TerminalSquare size={13} aria-hidden="true" />
                  {t(turnReceiptKey('sections.debugDetails'))}
                </span>
                <span className="turn-receipt__debug-summary">
                  {t(turnReceiptKey('counts.debugItems'), { count: debugCount.toLocaleString() })}
                  {failedChecks > 0 ? ` · ${t(turnReceiptKey('counts.failed'), { count: failedChecks.toLocaleString() })}` : ''}
                </span>
                <ChevronDown className="turn-receipt__debug-chevron" size={13} aria-hidden="true" />
              </button>
              {debugOpen ? (
                <div className="turn-receipt__debug-body">
                  {receipt.verifications.length > 0 ? (
                    <div className="turn-receipt__debug-group">
                      <div className="turn-receipt__section-title turn-receipt__section-title--subtle">
                        <TestTubeDiagonal size={13} aria-hidden="true" />
                        {t(turnReceiptKey('sections.verification'))}
                      </div>
                      <div className="turn-receipt__evidence-list turn-receipt__evidence-list--verification">
                        {receipt.verifications.map((item: TurnReceiptVerification) => (
                          <EvidenceRow
                            key={item.id}
                            label={item.label}
                            status={item.status}
                            title={item.command}
                            t={t}
                          />
                        ))}
                      </div>
                    </div>
                  ) : null}
                  {receipt.toolRuns.length > 0 ? (
                    <div className="turn-receipt__debug-group">
                      <div className="turn-receipt__section-title turn-receipt__section-title--subtle">
                        <TerminalSquare size={13} aria-hidden="true" />
                        {t(turnReceiptKey('sections.toolRuns'))}
                      </div>
                      <div className="turn-receipt__evidence-list turn-receipt__evidence-list--tool-runs">
                        {visibleToolRuns.map((item: TurnReceiptToolRun) => (
                          <EvidenceRow
                            key={item.id}
                            label={item.label}
                            status={item.status}
                            source={item.toolName}
                            t={t}
                          />
                        ))}
                        {hiddenToolRunCount > 0 ? (
                          <button
                            type="button"
                            className="turn-receipt__more-button"
                            aria-expanded={showAllToolRuns}
                            onClick={() => setShowAllToolRuns((value) => !value)}
                          >
                            <ChevronDown size={13} aria-hidden="true" />
                            <span>{showAllToolRuns ? t(turnReceiptKey('actions.collapseToolRuns')) : t(turnReceiptKey('actions.showMoreToolRuns'), { count: hiddenToolRunCount.toLocaleString() })}</span>
                          </button>
                        ) : null}
                      </div>
                    </div>
                  ) : null}
                </div>
              ) : null}
            </div>
          ) : null}
        </div>
      ) : null}
    </section>
  )
}
