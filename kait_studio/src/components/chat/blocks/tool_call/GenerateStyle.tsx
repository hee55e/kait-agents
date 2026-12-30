import { memo, useMemo, useState, type Dispatch, type ReactNode, type SetStateAction } from 'react'
import {
  AlertTriangle,
  Check,
  ChevronDown,
  ChevronRight,
  CircleSlash2,
  Image as ImageIcon,
  Layers3,
  Loader2,
  Music2,
  Route,
  Settings2,
  Sparkles,
  Type,
  Video,
} from 'lucide-react'
import clsx from 'clsx'

import MediaPreviewSkeleton from '../MediaPreviewSkeleton'
import {
  buildGenerateViewModel,
  formatCapabilityStatus,
  formatGenerateTransform,
  generateKey,
  type GenerateCapabilityStatus,
  type GenerateMediaPreview,
  type GenerateTaskReceiptView,
  type GenerateToolBlock,
  type GenerateTranscriptView,
  type GenerateTranslator,
  type GenerateViewModel,
} from './generateResult'
import { resolveToolSkeletonState, type ToolVisualStatus } from './skeletonState'
import {
  buildToolCallExpandButtonClassName,
  resolveToolCallStatusTone,
  useToolCallSegmentChrome,
} from './segmentChrome'
import {
  ToolCallFamilyCanvas,
  ToolCallFamilySignals,
  buildToolCallFamilyRootClassName,
} from './toolCallVisualGrammar'
import { DisclosureMotion } from '../../../ui/DisclosureMotion'
import { ToolResultMediaCarousel } from './ToolResultMediaCarousel'
import { useTranslation } from '../../../../locales'
import { LiveDraftStrip } from './LiveDraftStrip'
import { formatCompactCount, projectLiveArguments, type LiveArgumentSpec } from '../../utils/liveToolArguments'
import { ToolPolicyTrigger } from '../../ToolPolicyTrigger'
import { useToolPolicyRenderScope } from '../../ToolPolicyRenderScope'

/**
 * What a GENERATE call's streaming arguments mean: the transform is identity
 * (already surfaced by the signals row), the prompt is the body being written.
 */
const GENERATE_LIVE_ARGUMENT_SPEC: LiveArgumentSpec = {
  headerKeys: ['action', 'from', 'to'],
  bodyKeys: ['prompt'],
}

interface GenerateStyleProps {
  block: GenerateToolBlock
  expanded?: boolean
  setExpanded?: Dispatch<SetStateAction<boolean>>
}

type FlatTone = 'neutral' | 'accent' | 'success' | 'warning' | 'danger' | 'muted'

const CONNECTOR_ICON_URL = '/connector-icons/native/native-generate.svg'

const FLAT_TONE: Record<FlatTone, string> = {
  neutral: 'bg-[var(--surface-control-inset)] text-[var(--on-surface-control-muted)] ring-[var(--edge-hairline)]',
  accent: 'bg-[var(--accent-palette-tag-bg)] text-[var(--accent-palette-tag-fg)] ring-[var(--accent-palette-tag-border)]',
  success: 'bg-[var(--status-success-surface)] text-[var(--status-success-text)] ring-[var(--status-success-border)]',
  warning: 'bg-[var(--status-warning-surface)] text-[var(--status-warning-text)] ring-[var(--status-warning-border)]',
  danger: 'bg-[var(--status-danger-surface)] text-[var(--status-danger-text)] ring-[var(--edge-danger)]',
  muted: 'bg-[var(--surface-control)] text-[var(--on-surface-control-muted)] ring-[var(--edge-hairline)]',
}

const CAPABILITY_TONE: Record<GenerateCapabilityStatus, FlatTone> = {
  available: 'success',
  configured_but_blocked: 'warning',
  supported_but_unconfigured: 'accent',
  unsupported: 'muted',
  unknown: 'muted',
}

const TASK_ACTIONS = new Set<GenerateViewModel['action']>([
  'get_task',
  'list_tasks',
  'wait_task',
  'mark_task_seen',
  'cancel_task',
  'retry_task',
])

const SYSTEM_DETAIL_ACTIONS = new Set<GenerateViewModel['action']>([
  'capabilities',
  'resolve',
  'list_binding_sets',
  'get_binding_set',
  'upsert_binding_set',
  'delete_binding_set',
  'activate_binding_set',
])

function mediaIconFor(preview: GenerateMediaPreview | null, className?: string) {
  if (!preview) return <Sparkles size={14} className={className} />
  if (preview.kind === 'video') return <Video size={14} className={className} />
  if (preview.kind === 'audio') return <Music2 size={14} className={className} />
  return <ImageIcon size={14} className={className} />
}

function statusFor(block: GenerateToolBlock, view: GenerateViewModel): ToolVisualStatus {
  if (view.interrupted) return 'interrupted'
  return resolveToolSkeletonState(block, Boolean(view.errorText || view.success === false)).status
}

function previewReadyLabel(view: GenerateViewModel, t: GenerateTranslator): string | null {
  if (!view.primaryPreview) return null
  const count = view.mediaPreviews.length
  const label = view.outputLabel || t(generateKey('media.asset'))
  return count > 1 ? t(generateKey('summary.generatedAssetsReady'), { count }) : t(generateKey('summary.outputReady'), { output: label })
}

function TranscriptBlock({ transcript, t }: { transcript: GenerateTranscriptView; t: GenerateTranslator }) {
  return (
    <div className={surfaceClassName('px-2 py-1.5')} data-generate-transcript="true">
      <div className="mb-1 flex items-center justify-between gap-2">
        <SectionTitle icon={<Type size={11} />}>{transcript.label}</SectionTitle>
        {transcript.languages.length > 0 && (
          <span className="text-[10px] text-[var(--on-surface-control-muted)]/78">{transcript.languages.join(' · ')}</span>
        )}
      </div>
      <p className="whitespace-pre-wrap break-words text-[11px] leading-5 text-[var(--on-surface-control)]/92">{transcript.text}</p>
    </div>
  )
}

function InlineTranscriptPreview({
  transcript,
  onExpand,
  t,
}: {
  transcript: GenerateTranscriptView
  onExpand: () => void
  t: GenerateTranslator
}) {
  return (
    <button
      type="button"
      onClick={onExpand}
      aria-label={t(generateKey('aria.expandOutput'), { label: transcript.label })}
      title={t(generateKey('tooltips.expandOutput'))}
      className="mt-1.5 grid max-w-full grid-cols-[auto_minmax(0,1fr)_auto] items-center gap-2 rounded-lg bg-[var(--surface-control-inset)] px-2 py-1 text-left text-[11px] text-[var(--on-surface-control)] ring-1 ring-inset ring-[var(--edge-hairline)] transition-colors duration-150 hover:bg-[var(--surface-control-hover)] hover:ring-[var(--edge-control-inset)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--edge-focus)]"
    >
      <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-md bg-[var(--accent-palette-tag-bg)] text-[var(--accent-palette-tag-fg)] ring-1 ring-inset ring-[var(--accent-palette-tag-border)]">
        <Type size={12} />
      </span>
      <span className="min-w-0">
        <span className="block truncate font-medium">{transcript.label}</span>
        <span className="block truncate text-[10px] text-[var(--on-surface-control-muted)]/78">{transcript.text}</span>
      </span>
      <ChevronRight size={12} className="shrink-0 text-[var(--on-surface-control-muted)]" />
    </button>
  )
}

function getStatusGlyph(status: ToolVisualStatus, size: number, className: string) {
  if (status === 'error') return <AlertTriangle size={size} className={className} />
  if (status === 'interrupted') return <CircleSlash2 size={size} className={className} />
  if (status === 'running') return <Loader2 size={size} className={clsx(className, 'animate-spin')} />
  return <Check size={size} className={className} />
}

function taskTone(task: GenerateTaskReceiptView): FlatTone {
  if (task.resultAvailable && !task.resultSeen) return 'success'
  if (task.backgroundContinues === true) return 'warning'
  if (task.status === 'failed' || task.status === 'timeout' || task.status === 'cancelled' || task.status === 'expired') return 'danger'
  return 'muted'
}

function actionDomainLabel(view: GenerateViewModel, t: GenerateTranslator): string {
  if (view.action === 'run') return view.outputLabel ? `${view.outputLabel}` : t(generateKey('domains.transform'))
  if (view.action === 'capabilities') return t(generateKey('domains.capabilities'))
  if (view.action === 'resolve') return t(generateKey('domains.route'))
  if (view.action.includes('binding')) return t(generateKey('domains.binding'))
  if (TASK_ACTIONS.has(view.action)) return t(generateKey('domains.task'))
  return t(generateKey('domains.generate'))
}

function surfaceClassName(className?: string): string {
  return clsx(
    'rounded-lg bg-[var(--surface-control-inset)] text-[var(--on-surface-control)] ring-1 ring-inset ring-[var(--edge-hairline)]',
    className
  )
}

function FlatChip({
  children,
  tone = 'neutral',
  mono = false,
  className,
}: {
  children: ReactNode
  tone?: FlatTone
  mono?: boolean
  className?: string
}) {
  return (
    <span
      className={clsx(
        'inline-flex min-w-0 max-w-full items-center gap-1 rounded-md px-1.5 py-0.5 text-[9.5px] leading-none ring-1 ring-inset',
        mono && 'font-mono',
        FLAT_TONE[tone],
        className
      )}
    >
      {children}
    </span>
  )
}

function SectionTitle({ children, icon }: { children: ReactNode; icon?: ReactNode }) {
  return (
    <div className="mb-1.5 flex min-w-0 items-center gap-1.5 text-[10px] uppercase tracking-[0.08em] text-[var(--on-surface-control-muted)]/82">
      {icon}
      <span className="truncate">{children}</span>
    </div>
  )
}

function TransformBadge({ view }: { view: GenerateViewModel }) {
  const transform = formatGenerateTransform(view.request.transform)
  if (!transform) return null
  return (
    <FlatChip tone="accent" mono>
      <Route size={10} className="shrink-0" />
      <span className="truncate">{transform}</span>
    </FlatChip>
  )
}

function StatusBadge({ view }: { view: GenerateViewModel }) {
  if (!view.statusLabel) return null
  const status = view.capabilityRows[0]?.status || 'unknown'
  return (
    <FlatChip tone={CAPABILITY_TONE[status]}>
      <span className="truncate">{view.statusLabel}</span>
    </FlatChip>
  )
}

function GenerateStatusLine({ view, status, t }: { view: GenerateViewModel; status: ToolVisualStatus; t: GenerateTranslator }) {
  const transform = formatGenerateTransform(view.request.transform)
  const engine = view.engine.displayName || view.engine.engineId || view.engine.targetRef || null
  const task = view.task
  const sourceLabel = view.request.sourceCount > 0 ? t(view.request.sourceCount === 1 ? generateKey('counts.source') : generateKey('counts.sources'), { count: view.request.sourceCount }) : null
  const capabilityLabel = view.capabilityRows.length > 0
    ? t(generateKey('summary.capabilitiesReady'), { available: view.capabilityCounts.available, total: view.capabilityRows.length })
    : null
  const bindingLabel = view.bindingSets.length > 0 ? t(view.bindingSets.length === 1 ? generateKey('counts.bindingSet') : generateKey('counts.bindingSets'), { count: view.bindingSets.length }) : null
  const slotLabel = view.slotRows.length > 0 ? t(view.slotRows.length === 1 ? generateKey('counts.slot') : generateKey('counts.slots'), { count: view.slotRows.length }) : null
  const taskLabel = view.taskRows.length > 1 ? t(generateKey('counts.generateTasks'), { count: view.taskRows.length }) : task?.statusLabel || task?.status || null
  const outputLabel = previewReadyLabel(view, t) || (view.transcript ? view.transcript.label : null) || capabilityLabel || bindingLabel || slotLabel || taskLabel || view.statusLabel || t(generateKey('states.tracked'))
  const statusTone: FlatTone = status === 'error' ? 'danger' : status === 'interrupted' ? 'muted' : status === 'running' ? 'warning' : task ? taskTone(task) : (view.primaryPreview || view.transcript) ? 'success' : 'neutral'
  const cells = [
    actionDomainLabel(view, t),
    transform,
    outputLabel,
    engine,
    sourceLabel,
    view.followup ? t(generateKey('labels.followup')) : null,
  ].filter((item): item is string => Boolean(item))

  if (cells.length === 0) return null
  return (
    <div className="mt-1 flex min-w-0 flex-wrap items-center gap-1 text-[10px] leading-none">
      {cells.slice(0, 5).map((item, index) => (
        <FlatChip key={`${item}:${index}`} tone={index === 1 && transform ? 'accent' : index === 2 ? statusTone : 'neutral'} mono={index === 1 && Boolean(transform)}>
          <span className="truncate">{item}</span>
        </FlatChip>
      ))}
    </div>
  )
}

function InlineOutputPreview({
  view,
  onExpand,
  t,
}: {
  view: GenerateViewModel
  onExpand: () => void
  t: GenerateTranslator
}) {
  const label = previewReadyLabel(view, t)
  if (!label || !view.primaryPreview) return null
  const preview = view.primaryPreview
  const extra = view.mediaPreviews.length > 1 ? t(generateKey('counts.assets'), { count: view.mediaPreviews.length }) : preview.label

  if (preview.kind === 'image') {
    return (
      <button
        type="button"
        onClick={onExpand}
        aria-label={t(generateKey('aria.expandOutput'), { label })}
        title={t(generateKey('tooltips.expandOutput'))}
        className="mt-1.5 grid max-w-full grid-cols-[56px_minmax(0,1fr)_auto] items-center gap-2 rounded-lg bg-[var(--surface-control-inset)] p-1 text-left text-[11px] text-[var(--on-surface-control)] ring-1 ring-inset ring-[var(--edge-hairline)] transition-colors duration-150 hover:bg-[var(--surface-control-hover)] hover:ring-[var(--edge-control-inset)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--edge-focus)]"
      >
        <img src={preview.url} alt="" className="h-10 w-14 rounded-md object-cover" loading="lazy" decoding="async" />
        <span className="min-w-0">
          <span className="block truncate font-medium">{label}</span>
          <span className="block truncate text-[10px] text-[var(--on-surface-control-muted)]/78">{extra}</span>
        </span>
        <ChevronRight size={12} className="shrink-0 text-[var(--on-surface-control-muted)]" />
      </button>
    )
  }

  return (
    <button
      type="button"
      onClick={onExpand}
      aria-label={t(generateKey('aria.expandOutput'), { label })}
      title={t(generateKey('tooltips.expandOutput'))}
      className="mt-1.5 grid max-w-full grid-cols-[auto_minmax(0,1fr)_auto] items-center gap-2 rounded-lg bg-[var(--surface-control-inset)] px-2 py-1 text-left text-[11px] text-[var(--on-surface-control)] ring-1 ring-inset ring-[var(--edge-hairline)] transition-colors duration-150 hover:bg-[var(--surface-control-hover)] hover:ring-[var(--edge-control-inset)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--edge-focus)]"
    >
      <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-md bg-[var(--accent-palette-tag-bg)] text-[var(--accent-palette-tag-fg)] ring-1 ring-inset ring-[var(--accent-palette-tag-border)]">
        {mediaIconFor(preview, 'h-3 w-3')}
      </span>
      <span className="min-w-0">
        <span className="block truncate font-medium">{label}</span>
        <span className="block truncate text-[10px] text-[var(--on-surface-control-muted)]/78">{extra}</span>
      </span>
      <ChevronRight size={12} className="shrink-0 text-[var(--on-surface-control-muted)]" />
    </button>
  )
}

function DetailRow({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="grid min-w-0 gap-0.5 py-1 text-[11px] sm:grid-cols-[88px_minmax(0,1fr)] sm:gap-2">
      <span className="min-w-0 overflow-hidden text-ellipsis whitespace-nowrap text-[10px] leading-4 text-[var(--on-surface-control-muted)]/75" title={label}>
        {label}
      </span>
      <span className="min-w-0 break-words leading-4 text-[var(--on-surface-control)]/92">{children}</span>
    </div>
  )
}

function PromptPanel({ prompt, t }: { prompt: string | null; t: GenerateTranslator }) {
  if (!prompt) return null
  return (
    <div className={surfaceClassName('px-2 py-1.5')}>
      <SectionTitle>{t(generateKey('sections.prompt'))}</SectionTitle>
      <div className="line-clamp-4 text-[11px] leading-4 text-[var(--on-surface-control)]/92">{prompt}</div>
    </div>
  )
}

function TaskStatusPill({ task, t }: { task: GenerateTaskReceiptView; t: GenerateTranslator }) {
  const tone = taskTone(task)
  return (
    <FlatChip tone={tone}>
      {task.backgroundContinues === true ? <Loader2 size={10} className="shrink-0 animate-spin" /> : <Sparkles size={10} className="shrink-0" />}
      <span className="truncate">{task.statusLabel || task.status || t(generateKey('domains.task'))}</span>
    </FlatChip>
  )
}

function GenerateTaskReceipt({
  task,
  compact = false,
  t,
}: {
  task: GenerateTaskReceiptView
  compact?: boolean
  t: GenerateTranslator
}) {
  const label = task.resultAvailable && !task.resultSeen ? t(generateKey('task.resultAvailable')) : t(generateKey('task.generateTask'))
  const actionLabel = task.resultAvailable && !task.resultSeen ? t(generateKey('task.fetchWithGetTask')) : t(generateKey('task.checkWithGetTask'))
  const ariaLabel = `${label}: ${task.taskId}. ${actionLabel}`
  if (compact) {
    return (
      <div
        role="status"
        aria-label={ariaLabel}
        className="mt-1 flex max-w-full items-center gap-1.5 text-[10px] leading-none text-[var(--on-surface-control-muted)]/82"
      >
        <Sparkles size={10} className="shrink-0 text-[var(--accent-palette-tag-fg)]" />
        <span className="shrink-0 font-medium text-[var(--on-surface-control)]/88">{label}</span>
        <span className="min-w-0 truncate font-mono">{task.taskId}</span>
        <span className="shrink-0">{actionLabel}</span>
      </div>
    )
  }
  return (
    <div className={surfaceClassName('px-2 py-1.5 text-[11px]')} role="status" aria-label={ariaLabel}>
      <div className="flex min-w-0 flex-wrap items-center gap-1.5">
        <Sparkles size={12} className="text-[var(--accent-palette-tag-fg)]" />
        <span className="font-medium text-[var(--on-surface-control)]/92">{label}</span>
        <TaskStatusPill task={task} t={t} />
        {task.partialSuccess && <FlatChip tone="warning">{t(generateKey('task.partialSuccess'))}</FlatChip>}
        <span className="min-w-0 truncate font-mono text-[var(--on-surface-control-muted)]/82">{task.taskId}</span>
      </div>
      {(task.taskSummary || task.transform || task.progress !== null || task.nextStep) && (
        <div className="mt-1 grid gap-0.5 text-[var(--on-surface-control-muted)]/82">
          {task.taskSummary && <div className="line-clamp-2 text-[var(--on-surface-control)]/88">{task.taskSummary}</div>}
          {task.transform && <div>{formatGenerateTransform(task.transform) || task.transform}</div>}
          {task.progress !== null && <div>{t(generateKey('labels.progress'), { progress: Math.round(task.progress) })}</div>}
          {task.nextStep && <div className="line-clamp-2">{task.nextStep}</div>}
        </div>
      )}
      {(task.providerRequestId
        || task.pointCharged !== null
        || task.chargeDisplay
        || task.remoteContinues !== null
        || task.remoteCancelled !== null
        || task.warningCount !== null) && (
        <div className="mt-1 border-t border-[var(--edge-hairline)] pt-1">
          {task.providerRequestId && (
            <DetailRow label={t(generateKey('task.providerRequestId'))}>
              <span className="font-mono">{task.providerRequestId}</span>
            </DetailRow>
          )}
          {(task.chargeDisplay || task.pointCharged !== null) && (
            <DetailRow label={t(generateKey('task.charge'))}>
              {task.chargeDisplay || t(generateKey('task.pointsCharged'), { count: task.pointCharged ?? 0 })}
            </DetailRow>
          )}
          {task.warningCount !== null && (
            <DetailRow label={t(generateKey('task.warnings'))}>{task.warningCount}</DetailRow>
          )}
          {task.remoteCancelled !== null && (
            <DetailRow label={t(generateKey('task.remoteCancel'))}>
              {task.remoteCancelled
                ? t(generateKey('task.remoteCancelConfirmed'))
                : t(generateKey('task.remoteCancelUnconfirmed'))}
            </DetailRow>
          )}
          {task.remoteContinues !== null && (
            <DetailRow label={t(generateKey('task.remoteContinuation'))}>
              {task.remoteContinues
                ? t(generateKey('task.remoteContinues'))
                : t(generateKey('task.remoteStopped'))}
            </DetailRow>
          )}
        </div>
      )}
    </div>
  )
}

function TaskReceiptsPanel({ view, t }: { view: GenerateViewModel; t: GenerateTranslator }) {
  if (view.taskRows.length === 0) return null
  return (
    <div className="grid gap-1.5">
      {view.taskRows.slice(0, 5).map((task) => (
        <GenerateTaskReceipt key={task.taskId} task={task} t={t} />
      ))}
      {view.taskRows.length > 5 && <div className="text-[10px] text-[var(--on-surface-control-muted)]/78">{t(generateKey('counts.moreGenerateTasks'), { count: view.taskRows.length - 5 })}</div>}
    </div>
  )
}

function OutputPanel({ view, t }: { view: GenerateViewModel; t: GenerateTranslator }) {
  if (view.mediaPreviews.length === 0) {
    if (view.outputKind) {
      return (
        <div className={surfaceClassName('px-2 py-2 text-[11px] text-[var(--on-surface-control-muted)]/82')}>
          {t(generateKey('messages.noRenderablePreview'), { output: view.outputLabel || t(generateKey('media.asset')) })}
        </div>
      )
    }
    return null
  }

  return (
    <div className={surfaceClassName('min-w-0 max-w-full overflow-hidden p-2')} data-generate-output-panel="true">
      <div className="mb-2 flex items-center justify-between gap-2">
        <SectionTitle icon={mediaIconFor(view.primaryPreview, 'h-3 w-3 text-[var(--accent-palette-tag-fg)]')}>{t(generateKey('sections.output'))}</SectionTitle>
        {view.mediaPreviews.length > 1 && (
          <FlatChip tone="neutral">{t(generateKey('counts.assets'), { count: view.mediaPreviews.length })}</FlatChip>
        )}
      </div>
      <ToolResultMediaCarousel<GenerateMediaPreview>
        previews={view.mediaPreviews}
        singleItemPresentation="featured"
        ariaLabel={t(generateKey('sections.output'))}
        renderLabel={(preview) => (
          <span className="inline-flex max-w-full items-center justify-center gap-1">
            <span className="truncate">{preview.label}</span>
            {preview.segmentType ? <span className="shrink-0 text-[var(--on-surface-control-muted)]/55">{preview.segmentType}</span> : null}
          </span>
        )}
      />
    </div>
  )
}

function CapabilityRows({ view, t }: { view: GenerateViewModel; t: GenerateTranslator }) {
  if (view.capabilityRows.length === 0) return null
  return (
    <div className={surfaceClassName('px-2 py-1.5')}>
      <div className="mb-1.5 flex items-center justify-between gap-2">
        <SectionTitle>{t(generateKey('sections.capabilityMatrix'))}</SectionTitle>
        <span className="text-[10px] text-[var(--on-surface-control-muted)]/78">{t(generateKey('summary.capabilitiesReady'), { available: view.capabilityCounts.available, total: view.capabilityRows.length })}</span>
      </div>
      <div className="space-y-1">
        {view.capabilityRows.slice(0, 8).map((row) => (
          <div key={`${row.transform}:${row.slot || ''}`} className="grid grid-cols-[minmax(0,1fr)_auto] items-start gap-2 rounded-md bg-[var(--surface-control)] px-2 py-1 text-[10.5px]">
            <div className="min-w-0">
              <div className="flex min-w-0 items-center gap-1.5">
                <span className="font-mono text-[var(--on-surface-control)]/90">{formatGenerateTransform(row.transform) || row.transform}</span>
                {row.slot && <span className="text-[var(--on-surface-control-muted)]/70">{row.slot}</span>}
              </div>
              <div className="mt-0.5 truncate text-[var(--on-surface-control-muted)]/82">
                {row.selectedEngine || row.outputSegmentType || row.reason || t(generateKey('empty.noSelectedEngine'))}
              </div>
            </div>
            <FlatChip tone={CAPABILITY_TONE[row.status]}>{formatCapabilityStatus(row.status, t)}</FlatChip>
          </div>
        ))}
        {view.capabilityRows.length > 8 && (
          <div className="text-[10px] text-[var(--on-surface-control-muted)]/78">{t(generateKey('counts.moreTransforms'), { count: view.capabilityRows.length - 8 })}</div>
        )}
      </div>
    </div>
  )
}

function SlotRowsPanel({ view, t }: { view: GenerateViewModel; t: GenerateTranslator }) {
  if (view.slotRows.length === 0) return null
  return (
    <div className={surfaceClassName('px-2 py-1.5')}>
      <SectionTitle icon={<Settings2 size={11} />}>{t(generateKey('sections.slotRouting'))}</SectionTitle>
      <div className="space-y-1">
        {view.slotRows.slice(0, 6).map((slot) => (
          <div key={slot.slot} className="grid grid-cols-[64px_minmax(0,1fr)_auto] items-center gap-2 rounded-md bg-[var(--surface-control)] px-2 py-1 text-[10.5px]">
            <span className="font-mono text-[var(--on-surface-control)]/90">{slot.slot}</span>
            <span className="min-w-0 truncate text-[var(--on-surface-control-muted)]/82">{slot.selectedEngine || t(generateKey('empty.noSelectedEngine'))}</span>
            <FlatChip tone="neutral">{t(slot.candidateCount === 1 ? generateKey('counts.candidate') : generateKey('counts.candidates'), { count: slot.candidateCount })}</FlatChip>
          </div>
        ))}
      </div>
    </div>
  )
}

function BindingSets({ view, t }: { view: GenerateViewModel; t: GenerateTranslator }) {
  if (view.bindingSets.length === 0) return null
  return (
    <div className={surfaceClassName('px-2 py-1.5')}>
      <SectionTitle icon={<Settings2 size={11} />}>{t(generateKey('sections.bindingSets'))}</SectionTitle>
      <div className="space-y-1">
        {view.bindingSets.slice(0, 5).map((binding) => (
          <div key={binding.name} className="rounded-md bg-[var(--surface-control)] px-2 py-1 text-[10.5px]">
            <div className="flex min-w-0 items-center gap-1.5">
              <span className="truncate font-medium text-[var(--on-surface-control)]/90">{binding.displayName || binding.name}</span>
              {binding.isDefault && <FlatChip tone="accent">{t(generateKey('states.default'))}</FlatChip>}
              {!binding.isActive && <FlatChip tone="muted">{t(generateKey('states.inactive'))}</FlatChip>}
            </div>
            <div className="mt-0.5 truncate font-mono text-[9.5px] text-[var(--on-surface-control-muted)]/78">
              {Object.entries(binding.slotSelections).filter(([, value]) => Boolean(value)).map(([slot, value]) => `${slot}:${value}`).join(' · ') || t(generateKey('empty.noSlotSelections'))}
            </div>
          </div>
        ))}
        {view.bindingSets.length > 5 && <div className="text-[10px] text-[var(--on-surface-control-muted)]/78">{t(generateKey('counts.moreBindingSets'), { count: view.bindingSets.length - 5 })}</div>}
      </div>
    </div>
  )
}

function FollowupPanel({ view, t }: { view: GenerateViewModel; t: GenerateTranslator }) {
  if (!view.followup) return null
  return (
    <div className={surfaceClassName('px-2 py-1.5 text-[11px]')}>
      <SectionTitle icon={<Layers3 size={11} />}>{t(generateKey('sections.followupSource'))}</SectionTitle>
      <div className="text-[var(--on-surface-control)]/90">
        {t(view.followup.sourceCount === 1 ? generateKey('counts.generatedSourceAvailable') : generateKey('counts.generatedSourcesAvailable'), { count: view.followup.sourceCount })}
        {view.followup.editTransform ? ` · ${formatGenerateTransform(view.followup.editTransform)}` : ''}
      </div>
      {view.followup.selectionSemantics && (
        <div className="mt-1 text-[10.5px] leading-4 text-[var(--on-surface-control-muted)]/82">
          {view.followup.selectionSemantics}
        </div>
      )}
      {view.followup.suggestedCallJson && (
        <details className="mt-1.5 rounded-md bg-[var(--surface-control)] p-1.5 ring-1 ring-inset ring-[var(--edge-hairline)]">
          <summary className="cursor-pointer text-[10px] text-[var(--on-surface-control-muted)] hover:text-[var(--on-surface-control)]">{t(generateKey('sections.suggestedGenerateCall'))}</summary>
          <pre className="mt-1 max-h-40 overflow-auto whitespace-pre-wrap break-words font-mono text-[10px] leading-4 text-[var(--on-surface-control)]/86">
            {view.followup.suggestedCallJson}
          </pre>
        </details>
      )}
    </div>
  )
}

function DetailJson({ title, preview }: { title: string; preview: GenerateViewModel['requestJson'] }) {
  if (!preview) return null
  return (
    <details className={surfaceClassName('p-2')}>
      <summary className="cursor-pointer select-none text-[11px] text-[var(--on-surface-control-muted)] hover:text-[var(--on-surface-control)]">{title}</summary>
      <pre className="mt-1 max-h-56 overflow-auto whitespace-pre-wrap break-words rounded-md bg-[var(--surface-control)] p-2 font-mono text-[11px] leading-5 text-[var(--on-surface-control)]/90 ring-1 ring-inset ring-[var(--edge-hairline)]">
        {preview.text}
      </pre>
    </details>
  )
}

function DetailPanels({ view, t }: { view: GenerateViewModel; t: GenerateTranslator }) {
  const hasEngine = Boolean(view.engine.displayName || view.engine.engineId || view.engine.targetRef || view.engine.routeId)
  return (
    <div className="grid min-w-0 max-w-full gap-1.5">
      <OutputPanel view={view} t={t} />
      {view.transcript && <TranscriptBlock transcript={view.transcript} t={t} />}
      {!view.primaryPreview && <PromptPanel prompt={view.request.prompt} t={t} />}
      <FollowupPanel view={view} t={t} />
      <TaskReceiptsPanel view={view} t={t} />
      {SYSTEM_DETAIL_ACTIONS.has(view.action) && <CapabilityRows view={view} t={t} />}
      {SYSTEM_DETAIL_ACTIONS.has(view.action) && <SlotRowsPanel view={view} t={t} />}
      {SYSTEM_DETAIL_ACTIONS.has(view.action) && <BindingSets view={view} t={t} />}
      {(hasEngine || view.request.bindingSet || view.request.parameters.length > 0 || view.statusReason) && (
        <div className={surfaceClassName('px-2 py-1.5')}>
          <SectionTitle>{t(generateKey('sections.runtime'))}</SectionTitle>
          {hasEngine && (
            <>
              <DetailRow label={t(generateKey('fields.engine'))}>{view.engine.displayName || view.engine.engineId || t(generateKey('states.unresolved'))}</DetailRow>
              {view.engine.targetRef && <DetailRow label={t(generateKey('fields.target'))}>{view.engine.targetRef}</DetailRow>}
              {view.engine.routeId && <DetailRow label={t(generateKey('fields.route'))}>{view.engine.routeId}</DetailRow>}
            </>
          )}
          {view.request.bindingSet && <DetailRow label={t(generateKey('fields.binding'))}>{view.request.bindingSet}</DetailRow>}
          {view.statusReason && <DetailRow label={t(generateKey('fields.reason'))}>{view.statusReason}</DetailRow>}
          {view.request.parameters.map((param) => (
            <DetailRow key={`${param.label}:${param.value}`} label={param.label}>{param.value}</DetailRow>
          ))}
        </div>
      )}
      <DetailJson title={t(generateKey('sections.request'))} preview={view.requestJson} />
      <DetailJson title={t(generateKey('sections.resultPayload'))} preview={view.resultJson} />
      {view.detailJson && view.detailJson.text !== view.resultJson?.text && <DetailJson title={t(generateKey('sections.envelope'))} preview={view.detailJson} />}
    </div>
  )
}

function GenerateStyle({ block, expanded: propExpanded, setExpanded: propSetExpanded }: GenerateStyleProps) {
  const policyTarget = useToolPolicyRenderScope()
  const [localExpanded, setLocalExpanded] = useState(false)
  const expanded = propExpanded ?? localExpanded
  const setExpanded = propSetExpanded ?? setLocalExpanded
  const family = 'execution' as const
  const { mode, chrome } = useToolCallSegmentChrome(family)
  const { t } = useTranslation()
  const view = useMemo(() => buildGenerateViewModel(block, t), [block, t])
  const skeletonState = useMemo(
    () => resolveToolSkeletonState(block, Boolean(view.errorText || view.success === false)),
    [block, view.errorText, view.success]
  )
  const status = statusFor(block, view)
  // Minimal live flavour: show the prompt being written instead of only a
  // status line. Argument echo, never a result.
  const liveDraft = useMemo(
    () => (
      status === 'running'
        ? projectLiveArguments(
          (block as Record<string, unknown>).partialArguments,
          GENERATE_LIVE_ARGUMENT_SPEC,
          block.arguments
        )
        : null
    ),
    [block, status]
  )
  const statusTone = resolveToolCallStatusTone(status)
  const transform = formatGenerateTransform(view.request.transform)
  const canExpand = status !== 'running' && Boolean(
    view.request.prompt
    || view.mediaPreviews.length > 0
    || view.transcript
    || view.followup
    || view.taskRows.length > 0
    || view.capabilityRows.length > 0
    || view.slotRows.length > 0
    || view.bindingSets.length > 0
    || view.requestJson
    || view.resultJson
    || view.detailJson
  )
  const signals = [
    view.actionLabel,
    transform,
    view.engine.displayName || view.engine.targetRef,
    view.request.sourceCount ? t(view.request.sourceCount === 1 ? generateKey('counts.source') : generateKey('counts.sources'), { count: view.request.sourceCount }) : null,
    view.slotRows.length ? t(view.slotRows.length === 1 ? generateKey('counts.slot') : generateKey('counts.slots'), { count: view.slotRows.length }) : null,
    view.task ? `${t(generateKey('domains.task'))} ${view.task.statusLabel || view.task.status || view.task.taskId}` : null,
  ]

  if (skeletonState.showSkeleton && skeletonState.isMedia) {
    return (
      <div className="py-2">
        <MediaPreviewSkeleton
          outputType={skeletonState.skeletonKind === 'default' ? undefined : skeletonState.skeletonKind}
          preview={block.preview}
          progress={block.progress}
          status={block.status}
          statusMessage={block.statusMessage || view.summary}
          estimatedTime={block.estimatedTime}
          startTime={block.startTime}
        />
      </div>
    )
  }

  return (
    <div className={buildToolCallFamilyRootClassName(chrome, family, status)} data-segment-family={family} data-segment-mode={mode} data-tool-segment="generate">
      <div className="flex w-full max-w-full min-w-0 items-start gap-2">
        <div className={chrome.iconWrapClassName}>
          <ToolPolicyTrigger {...policyTarget} label="Open current-session policy for GENERATE">
            <span
              aria-label={t(generateKey('aria.connectorIcon'))}
              title="GENERATE"
              className={clsx(chrome.iconShellClassName, statusTone.iconShellClassName)}
            >
              <img src={CONNECTOR_ICON_URL} alt="" className={clsx(chrome.iconGraphicClassName, 'object-contain')} loading="lazy" decoding="async" />
            </span>
          </ToolPolicyTrigger>
          {chrome.showStatusDot && (
            <span className={chrome.statusDotClassName}>
              {getStatusGlyph(status, chrome.statusDotIconSize, statusTone.statusGlyphClassName)}
            </span>
          )}
        </div>

        <div className="min-w-0 flex-1">
          <div className="flex min-w-0 flex-wrap items-center gap-1.5">
            <span className={chrome.labelClassName}>{view.connectorLabel}</span>
            <span className="text-[10px] text-[var(--on-surface-control-muted)]/50">·</span>
            <span className={chrome.secondaryLabelClassName}>{view.actionLabel}</span>
            <TransformBadge view={view} />
            <StatusBadge view={view} />
          </div>
          <div className={chrome.summaryClassName}>{view.summary}</div>
          {view.errorCode && status === 'error' && (
            <div className="mt-0.5 text-[10px] text-[var(--status-danger-text)]">{view.errorCode}</div>
          )}
          <ToolCallFamilySignals family={family} items={signals} />
          <GenerateStatusLine view={view} status={status} t={t} />
          {status === 'running' && liveDraft?.body?.text ? (
            <LiveDraftStrip
              text={liveDraft.body.text}
              label="prompt"
              meter={formatCompactCount(liveDraft.body.text.length)}
              maxHeightClassName="max-h-24"
              testId="generate-live-draft"
            />
          ) : null}
          {status !== 'running' && !expanded && view.primaryPreview && (
            <InlineOutputPreview view={view} onExpand={() => setExpanded(true)} t={t} />
          )}
          {status !== 'running' && !expanded && !view.primaryPreview && view.transcript && (
            <InlineTranscriptPreview transcript={view.transcript} onExpand={() => setExpanded(true)} t={t} />
          )}
          {status !== 'running' && !expanded && !view.primaryPreview && !view.transcript && view.task && (
            <GenerateTaskReceipt task={view.task} compact t={t} />
          )}
        </div>

        <ToolCallFamilyCanvas family={family} status={status} className="mt-0.5" />

        {canExpand && (
          <button
            type="button"
            onClick={() => setExpanded(!expanded)}
            aria-label={expanded ? t(generateKey('aria.hideDetails')) : t(generateKey('aria.showDetails'))}
            title={expanded ? t(generateKey('tooltips.hideDetails')) : t(generateKey('tooltips.showDetails'))}
            className={buildToolCallExpandButtonClassName(chrome, expanded)}
          >
            {expanded ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
          </button>
        )}
      </div>

      {status === 'running' && !skeletonState.isMedia && (
        <div className="mt-1.5 rounded-lg bg-[var(--status-warning-surface)] px-2 py-1.5 text-[11px] text-[var(--status-warning-text)] ring-1 ring-inset ring-[var(--status-warning-border)]">
          {t(generateKey('states.resolvingRoute'))}
        </div>
      )}

      {status !== 'running' && canExpand && (
        <DisclosureMotion open={expanded} className="mt-1.5" bodyClassName="space-y-1.5">
          <DetailPanels view={view} t={t} />
        </DisclosureMotion>
      )}
    </div>
  )
}

export default memo(GenerateStyle)
