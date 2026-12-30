import { memo, useEffect, useMemo, useState, type Dispatch, type SetStateAction } from 'react'
import { createPortal } from 'react-dom'
import {
  Camera,
  Database,
  Download,
  ExternalLink,
  FileText,
  Globe2,
  Image as ImageIcon,
  Keyboard,
  Maximize2,
  Monitor,
  MousePointer,
  Search,
  Settings,
  X,
} from 'lucide-react'
import clsx from 'clsx'
import type { BrowserActionViewModel, BrowserEvidence, BrowserSegmentStatus, BrowserToolBlock } from './browserActionTypes'
import { buildBrowserActionViewModel } from './browserActionNormalize'
import {
  ToolCallFamilySignals,
  buildToolCallFamilyChipClassName,
  buildToolCallFamilyRootClassName,
} from './toolCallVisualGrammar'
import { useToolCallSegmentChrome, type ToolCallVisualStatus } from './segmentChrome'
import { ToolCallSegmentHeader } from './ToolCallSegmentHeader'
import { useTranslation } from '../../../../locales'
interface BrowserStyleProps {
  block: BrowserToolBlock
  expanded?: boolean
  setExpanded?: Dispatch<SetStateAction<boolean>>
}

const STATUS_TONE: Record<BrowserSegmentStatus, {
  iconClassName: string
  dotClassName: string
  surfaceClassName: string
  visualStatus: ToolCallVisualStatus
  labelClassName: string
}> = {
  done: {
    iconClassName: 'text-[var(--accent-palette-tag-fg)]',
    dotClassName: 'bg-[var(--accent-palette-tag-fg)]',
    surfaceClassName: '',
    visualStatus: 'done',
    labelClassName: 'text-[var(--on-surface-control-muted)]',
  },
  running: {
    iconClassName: 'text-[var(--status-warning-text)]',
    dotClassName: 'bg-[var(--status-warning-text)]',
    surfaceClassName: '',
    visualStatus: 'running',
    labelClassName: 'text-[var(--status-warning-text)]',
  },
  warning: {
    iconClassName: 'text-[var(--status-warning-text)]',
    dotClassName: 'bg-[var(--status-warning-text)]',
    surfaceClassName: '',
    visualStatus: 'running',
    labelClassName: 'text-[var(--status-warning-text)]',
  },
  error: {
    iconClassName: 'text-[var(--status-danger-text)]',
    dotClassName: 'bg-[var(--status-danger-text)]',
    surfaceClassName: '',
    visualStatus: 'error',
    labelClassName: 'text-[var(--status-danger-text)]',
  },
  interrupted: {
    iconClassName: 'text-[var(--on-surface-control-muted)]',
    dotClassName: 'bg-[var(--on-surface-control-muted)]',
    surfaceClassName: '',
    visualStatus: 'interrupted',
    labelClassName: 'text-[var(--on-surface-control-muted)]',
  },
}

function BrowserEvidenceGlyph({ kind, className }: { kind: BrowserEvidence['kind']; className?: string }) {
  const iconProps = { size: 12, className }
  if (kind === 'screenshot' || kind === 'image') return <Camera {...iconProps} />
  if (kind === 'download') return <Download {...iconProps} />
  if (kind === 'asset') return <ImageIcon {...iconProps} />
  if (kind === 'extract' || kind === 'snapshot' || kind === 'text') return <FileText {...iconProps} />
  if (kind === 'tabs' || kind === 'grid') return <Monitor {...iconProps} />
  if (kind === 'recording') return <Database {...iconProps} />
  return <FileText {...iconProps} />
}

function BrowserActionGlyph({ view, className }: { view: BrowserActionViewModel; className?: string }) {
  const iconProps = { size: 14, className }
  const kind = String(view.kind || '').toLowerCase()
  if (view.action === 'screenshot' || kind === 'screenshot') return <Camera {...iconProps} />
  if (view.action === 'overview') return <ImageIcon {...iconProps} />
  if (view.action === 'download' || kind === 'click_and_collect_download') return <Download {...iconProps} />
  if (view.action === 'extract' || view.action === 'snapshot' || kind === 'visible_text' || kind === 'text') return <Search {...iconProps} />
  if (view.action === 'network' || view.action === 'storage' || view.action === 'command') return <Settings {...iconProps} />
  if (kind === 'key' || kind === 'press' || kind === 'type' || kind === 'fill') return <Keyboard {...iconProps} />
  if (kind === 'click' || kind === 'double_click' || kind === 'hover') return <MousePointer {...iconProps} />
  if (view.action === 'asset_capture') return <ImageIcon {...iconProps} />
  return <Globe2 {...iconProps} />
}

function isVisualEvidence(item: BrowserEvidence): boolean {
  return Boolean(
    item.url && (
      item.kind === 'screenshot'
      || item.kind === 'image'
      || (item.kind === 'asset' && String(item.mimeType || '').toLowerCase().startsWith('image/'))
    )
  )
}

function compactEvidenceDetail(detail?: string): string | undefined {
  if (!detail) return undefined
  const parts = detail.split(' · ').map((part) => part.trim()).filter(Boolean)
  return parts.length > 1 ? parts[parts.length - 1] : detail
}

function evidenceSourceLabel(item: BrowserEvidence): string | undefined {
  return item.sourceTitle || item.sourceUrl || undefined
}

function evidenceDimensionsLabel(item: BrowserEvidence): string | undefined {
  return item.width && item.height ? `${item.width}×${item.height}` : compactEvidenceDetail(item.detail)
}

function BrowserScreenshotLightbox({ item, onClose }: { item: BrowserEvidence; onClose: () => void }) {
  const { t } = useTranslation()
  const dimensions = evidenceDimensionsLabel(item)
  const sourceLabel = evidenceSourceLabel(item)

  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', handleKeyDown)
    return () => window.removeEventListener('keydown', handleKeyDown)
  }, [onClose])

  return createPortal(
    <div
      className="fixed inset-0 z-[12000] flex items-center justify-center bg-black/82 p-3 text-white backdrop-blur-sm sm:p-5"
      role="dialog"
      aria-modal="true"
      aria-label="Browser screenshot preview"
      onClick={onClose}
    >
      <div
        className="flex max-h-[94vh] w-full max-w-[min(1280px,96vw)] flex-col overflow-hidden rounded-2xl border border-white/18 bg-[#080b10]"
        onClick={(event) => event.stopPropagation()}
      >
        <div className="flex min-w-0 items-center justify-between gap-3 border-b border-white/12 px-4 py-3">
          <div className="min-w-0">
            <div className="flex min-w-0 items-center gap-2">
              <Camera size={15} className="shrink-0 text-sky-200" />
              <span className="truncate text-sm font-semibold text-white">Browser screenshot viewport</span>
              {dimensions && (
                <span className="shrink-0 rounded-full border border-white/14 bg-white/8 px-2 py-0.5 font-mono text-[11px] text-white/78">
                  {dimensions}
                </span>
              )}
            </div>
            {sourceLabel && <div className="mt-1 truncate text-[11px] text-white/58">{sourceLabel}</div>}
          </div>
          <div className="flex shrink-0 items-center gap-2">
            <a
              href={item.url}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-1 rounded-lg border border-white/14 bg-white/8 px-2.5 py-1.5 text-[11px] font-medium text-white/82 transition-colors hover:bg-white/14 hover:text-white"
            >
              <ExternalLink size={12} />
              Open original
            </a>
            <button
              type="button"
              onClick={onClose}
              className="rounded-lg p-1.5 text-white/70 transition-colors hover:bg-white/12 hover:text-white"
              aria-label="Close browser screenshot preview"
            >
              <X size={16} />
            </button>
          </div>
        </div>
        <div className="min-h-0 flex-1 overflow-auto bg-black p-3">
          <img
            src={item.url}
            alt={item.label}
            className="mx-auto h-auto max-h-[calc(94vh-8.5rem)] w-auto max-w-full rounded-lg object-contain shadow-[0_0_0_1px_rgba(255,255,255,0.10)]"
          />
        </div>
        <div className="border-t border-white/10 px-4 py-2 text-[11px] text-white/58">
          {t('toolSegments.browser.screenshotLightbox.originalNotice')}
        </div>
      </div>
    </div>,
    document.body
  )
}

function BrowserScreenshotPreview({ item }: { item?: BrowserEvidence }) {
  const [lightboxOpen, setLightboxOpen] = useState(false)
  if (!item?.url) return null
  const dimensions = evidenceDimensionsLabel(item)
  const sourceLabel = evidenceSourceLabel(item)
  const title = [item.label, dimensions, sourceLabel ? `source: ${sourceLabel}` : null, 'Open full screenshot preview'].filter(Boolean).join(' · ')
  return (
    <>
      <button
        type="button"
        className="group/shot relative h-16 w-28 shrink-0 overflow-hidden rounded-lg border bg-ide-bg/[0.18] p-0 text-left shadow-[0_0_0_1px_rgba(255,255,255,0.03)] transition-colors hover:border-[var(--accent-palette-border)] focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-palette-tag-fg)]/55"
        aria-label="Open full browser screenshot preview"
        title={title}
        onClick={() => setLightboxOpen(true)}
      >
        <img
          src={item.url}
          alt={item.label}
          loading="lazy"
          decoding="async"
          className="h-full w-full object-contain bg-black/35 opacity-95 transition-opacity group-hover/shot:opacity-100"
        />
        <div className="pointer-events-none absolute inset-x-0 top-0 flex items-center justify-between gap-1 px-1.5 py-0.5">
          <span className="truncate text-[8.5px] font-semibold">Viewport</span>
          <Maximize2 size={9} className="shrink-0" />
        </div>
        <div className="pointer-events-none absolute inset-x-0 bottom-0 flex items-center justify-between gap-1 px-1.5 py-0.5">
          <span className="truncate text-[8.5px] font-semibold">Screenshot</span>
          {dimensions ? (
            <span className="max-w-[54px] truncate font-mono text-[8px]">{dimensions}</span>
          ) : sourceLabel ? (
            <span className="max-w-[54px] truncate text-[8px]">{sourceLabel}</span>
          ) : null}
        </div>
      </button>
      {lightboxOpen && <BrowserScreenshotLightbox item={item} onClose={() => setLightboxOpen(false)} />}
    </>
  )
}

function BrowserEvidencePill({ evidence, chipClassName }: { evidence: BrowserEvidence[]; chipClassName: string }) {
  if (evidence.length === 0) return null
  const visualCount = evidence.filter(isVisualEvidence).length
  const firstEvidence = evidence[0]
  const label = visualCount > 0
    ? `${visualCount} screenshot${visualCount === 1 ? '' : 's'}`
    : evidence.length === 1
      ? firstEvidence.label
      : `${evidence.length} evidence`
  const extra = visualCount > 0 && evidence.length > visualCount ? `+${evidence.length - visualCount}` : null
  return (
    <span className={clsx(chipClassName, 'max-w-[130px] shrink-0')}>
      <BrowserEvidenceGlyph kind={visualCount > 0 ? 'screenshot' : firstEvidence.kind} className="shrink-0 text-current opacity-70" />
      <span className="truncate">{label}</span>
      {extra && <span className="opacity-65">{extra}</span>}
    </span>
  )
}

function BrowserEvidenceStrip({ evidence }: { evidence: BrowserEvidence[] }) {
  if (evidence.length === 0) return null
  return (
    <div className="mt-1.5 flex max-w-full gap-1.5 overflow-x-auto pb-0.5 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
      {evidence.map((item) => {
        const isVisual = isVisualEvidence(item)
        return (
          <div
            key={item.id}
            className={clsx(
              'group/evidence min-w-0 shrink-0 overflow-hidden rounded-md border bg-ide-bg/[0.16]',
              isVisual ? 'w-36' : 'max-w-[190px] px-1.5 py-1'
            )}
            title={[item.label, item.detail, evidenceSourceLabel(item) ? `source: ${evidenceSourceLabel(item)}` : null].filter(Boolean).join(' · ')}
          >
            {isVisual ? (
              <>
                <div className="relative h-20 w-full overflow-hidden bg-black/30">
                  <img
                    src={item.url}
                    alt={item.label}
                    loading="lazy"
                    decoding="async"
                    className="h-full w-full object-contain opacity-95 transition-opacity group-hover/evidence:opacity-100"
                  />
                  <div className="pointer-events-none absolute inset-x-0 bottom-0 flex items-center justify-between gap-1 px-1.5 py-1 text-[9px]">
                    <span className="line-clamp-1 font-semibold">{item.kind === 'screenshot' ? 'Viewport screenshot' : item.label}</span>
                    {evidenceDimensionsLabel(item) && <span className="max-w-[64px] truncate font-mono text-[8.5px]">{evidenceDimensionsLabel(item)}</span>}
                  </div>
                  {evidenceSourceLabel(item) && (
                    <div className="pointer-events-none absolute inset-x-0 top-0 px-1.5 py-0.5 text-[8.5px] font-medium">
                      <span className="block truncate">Source: {evidenceSourceLabel(item)}</span>
                    </div>
                  )}
                </div>
              </>
            ) : (
              <div className="flex min-w-0 items-start gap-1.5">
                <BrowserEvidenceGlyph kind={item.kind} className="mt-0.5 shrink-0 text-[var(--accent-palette-tag-fg)]/75" />
                <div className="min-w-0">
                  {item.url ? (
                    <a
                      className="inline-flex max-w-full items-center gap-1 truncate text-[10px] font-medium hover:text-[var(--accent-palette-tag-fg)]"
                      href={item.url}
                      target="_blank"
                      rel="noreferrer"
                      download={item.kind === 'download' ? item.label : undefined}
                    >
                      <span className="truncate">{item.label}</span>
                      <ExternalLink size={9} className="shrink-0 opacity-70" />
                    </a>
                  ) : (
                    <div className="truncate text-[10px] font-medium">{item.label}</div>
                  )}
                  {item.detail && <div className="mt-0.5 line-clamp-2 text-[9.5px] leading-3.5">{item.detail}</div>}
                  {item.items?.length ? (
                    <div className="mt-1 flex max-w-full flex-wrap gap-1">
                      {item.items.slice(0, 3).map((entry, index) => (
                        <span key={`${item.id}:${index}`} className="max-w-[140px] truncate rounded-full bg-ide-hover/[0.08] px-1.5 py-0.5 text-[8.5px]">
                          {entry}
                        </span>
                      ))}
                    </div>
                  ) : null}
                </div>
              </div>
            )}
          </div>
        )
      })}
    </div>
  )
}

function BrowserTimeline({ view }: { view: BrowserActionViewModel }) {
  if (!view.timeline.length) return null
  const tone = STATUS_TONE[view.status]
  return (
    <div className="mt-1 space-y-1">
      {view.timeline.map((item) => (
        <div key={item.id} className="flex min-w-0 gap-1.5 py-0.5">
          <span className={clsx('mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full opacity-70', tone.dotClassName)} />
          <div className="min-w-0 flex-1">
            <div className="flex min-w-0 items-center gap-1.5">
              <span className="shrink-0 text-[10px] uppercase tracking-[0.08em]">{item.verb}</span>
              {item.target && <span className="truncate text-[10.5px] font-normal">{item.target}</span>}
            </div>
            {item.summary && <div className="mt-0.5 line-clamp-2 text-[10px] leading-4">{item.summary}</div>}
            {item.meta.length ? <ToolCallFamilySignals family="inspector" items={item.meta} /> : null}
          </div>
        </div>
      ))}
    </div>
  )
}

function BrowserDetails({ view }: { view: BrowserActionViewModel }) {
  if (view.details.length === 0 && !view.debugJson) return null
  return (
    <div className="mt-1 space-y-1 text-[10.5px]">
      {view.details.length > 0 && (
        <div className="space-y-0.5">
          {view.details.map((detail) => (
            <div key={`${detail.label}:${detail.value}`} className="grid grid-cols-[76px_minmax(0,1fr)] gap-2 py-0.5">
              <span className="">{detail.label}</span>
              <span className="break-words">{detail.value}</span>
            </div>
          ))}
        </div>
      )}
      {view.debugJson && (
        <details className="pt-0.5">
          <summary className="cursor-pointer select-none text-[10.5px] text-ide-muted hover:text-ide-text">Debug payload</summary>
          <pre className="mt-1 max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-md bg-ide-bg/[0.10] p-2 font-mono text-[10px] leading-4">
            {view.debugJson}
          </pre>
        </details>
      )}
    </div>
  )
}

function BrowserStyle({ block, expanded: propExpanded, setExpanded: propSetExpanded }: BrowserStyleProps) {
  const [localExpanded, setLocalExpanded] = useState(false)
  const expanded = propExpanded ?? localExpanded
  const setExpanded = propSetExpanded ?? setLocalExpanded
  const view = useMemo(() => buildBrowserActionViewModel(block), [block])
  const tone = STATUS_TONE[view.status]
  const family = 'inspector' as const
  const { mode, chrome } = useToolCallSegmentChrome(family)
  const canExpand = view.details.length > 0 || view.hasDebug || view.timeline.length > 0 || view.evidence.length > 0
  const visualEvidence = view.evidence.find(isVisualEvidence)
  const compactSignals = view.summarySignals
    .filter((item) => item !== view.statusLabel && item !== view.domain && !/evidence$/i.test(item))
    .slice(0, 2)
  const showSubtitle = Boolean(view.subtitle && view.status !== 'done')
  const subtitleIsError = view.status === 'error'

  return (
    <div
      className={clsx(buildToolCallFamilyRootClassName(chrome, family, tone.visualStatus), tone.surfaceClassName)}
      data-segment-family={family}
      data-segment-mode={mode}
      data-tool-segment="browser"
    >
      <ToolCallSegmentHeader
        chrome={chrome}
        status={tone.visualStatus}
        renderIcon={({ className }) => <BrowserActionGlyph view={view} className={clsx(className, tone.iconClassName)} />}
        label={view.toolLabel}
        title={view.title}
        canExpand={canExpand && view.status !== 'running'}
        expanded={expanded}
        onToggleExpanded={() => setExpanded(!expanded)}
        expandLabel="View browser detail"
        collapseLabel="Hide browser detail"
        after={
          <div className="flex shrink-0 items-center gap-1.5">
            <span className={clsx('shrink-0 text-[9px] font-medium uppercase tracking-[0.08em]', tone.labelClassName)}>{view.statusLabel}</span>
            <BrowserScreenshotPreview item={visualEvidence} />
          </div>
        }
      >
        <span className="min-w-0 truncate text-[11px] font-normal leading-4">{view.title}</span>
      </ToolCallSegmentHeader>

      <div className="mt-0.5 flex min-w-0 items-center gap-1.5 overflow-hidden pl-5">
        {view.domain && <span className="max-w-[150px] shrink-0 truncate font-mono text-[9.5px]">{view.domain}</span>}
        {compactSignals.map((signal) => (
          <span key={signal} className={clsx(buildToolCallFamilyChipClassName(chrome, family), 'max-w-[110px] shrink-0 truncate')}>
            {signal}
          </span>
        ))}
        <BrowserEvidencePill evidence={view.evidence} chipClassName={buildToolCallFamilyChipClassName(chrome, family)} />
      </div>

      {showSubtitle && (
        <div className={clsx('mt-0.5 line-clamp-1 pl-5 text-[10px] leading-3.5', subtitleIsError ? 'text-[var(--status-danger-text)]' : view.status === 'interrupted' ? 'text-[var(--on-surface-control-muted)]' : 'text-[var(--status-warning-text)]')}>
          {view.subtitle}
        </div>
      )}

      {view.status === 'running' && (
        <div className="mt-1 ml-5 flex items-center gap-1 animate-pulse">
          <div className="h-1 w-10 rounded-full" />
          <div className="h-1 w-16 rounded-full" />
        </div>
      )}

      {expanded && view.status !== 'running' && (
        <div className={clsx(chrome.detailStackClassName, 'pl-5')}>
          {view.page?.url && (
            <div className="flex min-w-0 items-center gap-1.5 text-[9.5px]">
              <Globe2 size={10} className="shrink-0 text-current opacity-70" />
              <span className="truncate font-mono">{view.page.url}</span>
              {/^https?:\/\//i.test(view.page.url) && (
                <a href={view.page.url} target="_blank" rel="noopener noreferrer" className="shrink-0 text-ide-muted transition-colors hover:text-ide-text" aria-label="Open browser page URL">
                  <ExternalLink size={10} />
                </a>
              )}
            </div>
          )}
          <BrowserEvidenceStrip evidence={view.evidence} />
          <BrowserTimeline view={view} />
          <BrowserDetails view={view} />
        </div>
      )}
    </div>
  )
}

export default memo(BrowserStyle)
