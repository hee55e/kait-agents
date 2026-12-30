import clsx from 'clsx'
import { Activity, Bug, ChevronDown, ChevronLeft, ChevronRight, CircleAlert, Database, FileDiff, ImageIcon, LoaderCircle, Lock, LockOpen, MessagesSquare, PanelsTopLeft, Radio, Square, Users } from 'lucide-react'
import { memo, useEffect, useMemo, useState, type FocusEvent } from 'react'

import { useTranslation } from '../../../locales'
import useStore from '../../../stores/useStore'
import { toRenderableProfileImageUrl } from '../../../utils/profileImageGuard'

import { cancelExecution } from '../utils/streaming/persistence'
import { SESSION_SUBSCRIPTION_STATUS_LABEL_KEYS, type SessionSubscriptionDisplayStatus } from '../utils/sessionSubscriptions'
import { useOpenChatSessionDebugViewport } from './openChatSessionDebugViewport'
import { useOpenChatSessionViewport } from './openChatSessionViewport'
import type {
  SessionActivityDetailsController,
  SessionActivityPinMode,
  SessionActivitySnapshot,
  SessionActivitySurfaceVariant,
  WorkerSessionActivityItem,
} from './sessionActivityTypes'
import { isWorkerActivityOngoing, resolveWorkerActivityStopExecutionId } from './sessionActivityTypes'

const statusTone: Record<string, string> = {
  running: 'bg-sky-400 ring-sky-500/25',
  completed: 'bg-emerald-400 ring-emerald-500/25',
  terminal_unread: 'bg-ide-accent ring-ide-accent/25',
  failed: 'bg-rose-500 ring-rose-500/25',
  blocked: 'bg-amber-400 ring-amber-500/25',
  cancelled: 'bg-ide-muted/60 ring-ide-border-subtle',
  seen: 'bg-ide-muted/45 ring-ide-border-subtle',
}

const normalizeText = (value: unknown): string => (typeof value === 'string' ? value.trim() : '')

function WorkerAvatar({ worker }: { worker: WorkerSessionActivityItem }) {
  const { t } = useTranslation()
  const imageUrl = toRenderableProfileImageUrl(worker.workerProfileImageUrl || undefined)
  const label = worker.workerAiName || t('chat.sessionActivity.workerFallback')
  const initial = label.trim().charAt(0).toUpperCase() || 'W'
  const tone = statusTone[worker.status] || statusTone.seen
  return (
    <span className="relative inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-xl border border-ide-border/70 bg-[var(--color-base)] text-[11px] font-semibold text-ide-text">
      {imageUrl ? (
        <img src={imageUrl} alt="" className="h-full w-full rounded-xl object-cover" decoding="async" loading="lazy" />
      ) : (
        <span>{initial}</span>
      )}
      <span className={clsx('absolute -right-0.5 -top-0.5 h-2.5 w-2.5 rounded-full ring-2 ring-[color:var(--panel-bg)]', tone)} />
      {worker.unread ? (
        <span className="absolute -left-0.5 -top-0.5 h-2 w-2 rounded-full bg-ide-accent ring-2 ring-[color:var(--panel-bg)]" />
      ) : null}
    </span>
  )
}

interface WorkerRowProps {
  worker: WorkerSessionActivityItem
  canDebug: boolean
  stopping: boolean
  stopError: string | null
  onOpen: (worker: WorkerSessionActivityItem) => void
  onOpenDebug: (worker: WorkerSessionActivityItem) => void
  onStop: (worker: WorkerSessionActivityItem) => void
}

function WorkerRow({ worker, canDebug, stopping, stopError, onOpen, onOpenDebug, onStop }: WorkerRowProps) {
  const { t } = useTranslation()
  const canOpen = Boolean(worker.childSessionId)
  const statusLabel = worker.coordinationActive && worker.coordinationStatus
    ? t(`chat.sessionActivity.coordination.${worker.coordinationStatus}`)
    : t(`chat.sessionActivity.status.${worker.status}`)

  const stopExecutionId = resolveWorkerActivityStopExecutionId(worker)
  const progress = worker.progress
  const progressLabel = progress?.summary
    || (progress?.currentStep && progress?.totalSteps ? `${progress.currentStep}/${progress.totalSteps}` : '')
  const elapsedLabel = typeof progress?.elapsedSeconds === 'number'
    ? t('chat.sessionActivity.elapsed', { minutes: Math.max(0, Math.floor(progress.elapsedSeconds / 60)), seconds: Math.max(0, progress.elapsedSeconds % 60) })
    : ''

  const progressPercent = progress?.totalSteps && progress.totalSteps > 0 && progress.currentStep
    ? Math.min(100, Math.max(0, (progress.currentStep / progress.totalSteps) * 100))
    : null
  return (
    <div className="group grid w-full grid-cols-[30px_minmax(0,1fr)_auto] items-center gap-2 rounded-xl border border-transparent px-1.5 py-2 text-left transition-colors hover:border-ide-border/70 hover:bg-panel-hover">
      <WorkerAvatar worker={worker} />
      <button
        type="button"
        onClick={() => canOpen && onOpen(worker)}
        disabled={!canOpen}
        className={clsx('min-w-0 rounded-lg text-left focus:outline-none focus-visible:ring-2 focus-visible:ring-ide-accent/40', !canOpen && 'cursor-default')}
        aria-label={t('chat.sessionActivity.workerSessionStatus', { name: worker.workerAiName, status: statusLabel })}
        title={canOpen ? t('chat.sessionActivity.openWorker') : t('chat.sessionActivity.workerUnavailable')}
      >
        <span className="block truncate text-xs font-medium text-ide-text">{worker.trackingLabel || worker.workerAiName}</span>
        <span className="block truncate text-[10px] leading-4 text-ide-muted">
          {[worker.workerAiName, statusLabel, progressLabel, elapsedLabel].filter(Boolean).join(' · ')}
        </span>
        {progress?.currentNodeId ? (
          <span className="block truncate text-[10px] leading-4 text-ide-muted/80">{progress.currentNodeId}</span>
        ) : null}
        {progressPercent !== null ? (
          <span className="mt-1 block h-1 overflow-hidden rounded-full bg-[var(--color-mantle)]" aria-hidden="true">
            <span
              className="block h-full rounded-full bg-ide-accent"
              style={{ width: `${progressPercent}%` }}
            />
          </span>
        ) : null}
        {stopError ? (
          <span className="mt-1 block text-[10px] leading-4 text-[var(--status-danger-text)]">{stopError}</span>
        ) : null}
      </button>
      <span className="flex shrink-0 items-center gap-1 self-center">
        {canOpen ? <MessagesSquare size={13} className="mr-0.5 text-ide-muted group-hover:text-ide-accent" /> : null}
        {stopExecutionId ? (
          <button
            type="button"
            onClick={() => onStop(worker)}
            disabled={stopping}
            className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-[var(--status-danger-border)] bg-[var(--color-base)] text-[var(--status-danger-text)] transition-colors hover:bg-[var(--status-danger-surface)] focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--status-danger-border)] disabled:cursor-wait disabled:opacity-60"
            aria-label={t('chat.sessionActivity.stopWorker', { name: worker.trackingLabel || worker.workerAiName })}
            title={t('chat.sessionActivity.stop')}
          >
            {stopping ? <LoaderCircle size={13} className="animate-spin" /> : <Square size={11} fill="currentColor" />}
          </button>
        ) : null}
        {canDebug ? (
          <button
            type="button"
            onClick={() => onOpenDebug(worker)}
            className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-ide-muted transition-colors hover:bg-status-warning/10 hover:text-status-warning focus:outline-none focus-visible:ring-2 focus-visible:ring-status-warning/40"
            aria-label={t('chat.sessionActivity.openWorkerDebug', { name: worker.workerAiName })}
            title={t('chat.sessionActivity.rawDebug')}
          >
            <Bug size={12} />
          </button>
        ) : null}
      </span>
    </div>
  )
}

export interface SessionActivityViewportShortcut {
  label: string
  description?: string
  available?: boolean
  onOpen: () => void
}

export interface SessionActivityPinLayerProps {
  variant: SessionActivitySurfaceVariant
  sessionId?: string | null
  sessionKey: string
  sessionName?: string | null
  currentAIId?: string | null
  currentAIName?: string | null
  activity: SessionActivitySnapshot
  detailsController?: SessionActivityDetailsController | null
  hasTurnAdjacentCoordination?: boolean
  viewportShortcut?: SessionActivityViewportShortcut | null
  className?: string
}

function SessionActivityPinLayer({
  variant,
  sessionId = null,
  sessionKey,
  sessionName = null,
  currentAIId = null,
  currentAIName = null,
  activity,
  detailsController = null,
  hasTurnAdjacentCoordination = false,
  viewportShortcut = null,
  className,
}: SessionActivityPinLayerProps) {
  const { t } = useTranslation()
  const [pinMode, setPinMode] = useState<SessionActivityPinMode>('auto')
  const [expanded, setExpanded] = useState(false)
  const [showAllWorkers, setShowAllWorkers] = useState(false)
  const [hovered, setHovered] = useState(false)
  const [focusWithin, setFocusWithin] = useState(false)

  const [stoppingExecutionId, setStoppingExecutionId] = useState<string | null>(null)
  const [stopErrors, setStopErrors] = useState<Record<string, string>>({})
  const auth = useStore((store) => (store as any).auth)
  const canDebug = Boolean(auth?.user?.is_admin === true || import.meta.env.DEV)
  const openChatSessionViewport = useOpenChatSessionViewport()
  const openChatSessionDebugViewport = useOpenChatSessionDebugViewport()
  useEffect(() => {
    if (!detailsController) return undefined
    detailsController.open = () => setExpanded(true)
    return () => {
      detailsController.open = () => undefined
    }
  }, [detailsController])

  const attentionCount = useMemo(() => (
    activity.sections.reduce((count, section) => count + (section.attention ? 1 : 0), 0)
  ), [activity.sections])
  const visible = pinMode === 'pinned' || expanded || hovered || focusWithin
  const panelOpen = pinMode === 'pinned' || expanded
  const affordanceOpen = visible || panelOpen
  const compact = variant === 'mini'
  const workerPreviewLimit = compact ? 2 : 3
  const ongoingWorkers = activity.workers.filter(isWorkerActivityOngoing)
  const visibleWorkers = showAllWorkers ? ongoingWorkers : ongoingWorkers.slice(0, workerPreviewLimit)
  const hiddenWorkers = Math.max(0, ongoingWorkers.length - visibleWorkers.length)
  const runtimeStatus = activity.runtime.subscription?.status || 'idle'
  const runtimeLabel = Object.prototype.hasOwnProperty.call(SESSION_SUBSCRIPTION_STATUS_LABEL_KEYS, runtimeStatus)
    ? t(SESSION_SUBSCRIPTION_STATUS_LABEL_KEYS[runtimeStatus as SessionSubscriptionDisplayStatus])
    : runtimeStatus
  const activeCoordinationWorker = activity.workers.find((worker) => worker.coordinationActive) || null
  const workerSourceUnavailable = activity.sourceStatus.workers === 'error'
  // A source read failure alone is diagnostic, not evidence that background work
  // exists or failed. Keep it inside the details panel instead of forcing an
  // undismissable floating warning over the conversation.
  const coordinationChipVisible = !hasTurnAdjacentCoordination && Boolean(activeCoordinationWorker)
  const coordinationLabel = activeCoordinationWorker?.coordinationStatus
    ? t(`chat.sessionActivity.coordination.${activeCoordinationWorker.coordinationStatus}`)
    : t('chat.sessionActivity.coordinationActive')
  const coordinationDetail = workerSourceUnavailable
    ? t('chat.sessionActivity.lastKnown')
    : activeCoordinationWorker?.coordinationPhase === 'retrying'
      ? t('chat.sessionActivity.retryDetail')
      : activeCoordinationWorker?.coordinationPhase === 'takeover'
        ? t('chat.sessionActivity.finishing')
        : t('chat.sessionActivity.autoResume')
  const coordinationTone = activeCoordinationWorker?.coordinationPhase === 'retrying' || workerSourceUnavailable
    ? {
      container: 'border-[var(--status-warning-border)] bg-[var(--status-warning-surface)] text-[var(--status-warning-text)]',
      detail: 'text-[var(--status-warning-text-muted)]',
    }
    : activeCoordinationWorker?.coordinationPhase === 'takeover'
      ? {
        container: 'border-[var(--status-success-border)] bg-[var(--status-success-surface)] text-[var(--status-success-text)]',
        detail: 'text-[var(--status-success-text-muted)]',
      }
      : {
        container: 'border-[var(--status-info-border)] bg-[var(--status-info-surface)] text-[var(--status-info-text)]',
        detail: 'text-[var(--status-info-text-muted)]',
      }

  const handleFocus = () => setFocusWithin(true)
  const handleBlur = (event: FocusEvent<HTMLDivElement>) => {
    if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
      setFocusWithin(false)
    }
  }
  const handleOpenWorker = (worker: WorkerSessionActivityItem) => {
    const childSessionId = normalizeText(worker.childSessionId)
    if (!childSessionId) return
    openChatSessionViewport({
      chatSessionId: childSessionId,
      chatSessionKey: worker.childSessionKey,
      parentChatSessionId: activity.sessionId,
      relationKind: 'worker',
      sourceExecutionId: worker.executionId,
      sourceTicketId: worker.ticketId,
      sourceOpenedFrom: 'worker_session_chip',
      aiInstanceId: worker.workerAiId,
      aiName: worker.workerAiName,
      profileImageUrl: worker.workerProfileImageUrl,
      sessionName: worker.trackingLabel || worker.summary || null,
      status: worker.status,
      title: t('chat.sessionActivity.workerSessionTitle', { name: worker.workerAiName }),
    })
  }
  const handleOpenWorkerDebug = (worker: WorkerSessionActivityItem) => {
    const childSessionId = normalizeText(worker.childSessionId)
    if (!childSessionId) return
    openChatSessionDebugViewport({
      debugTargetChatSessionId: childSessionId,
      debugTargetChatSessionKey: worker.childSessionKey,
      debugTargetTitle: t('chat.sessionActivity.workerTitle', { name: worker.workerAiName }),
      parentChatSessionId: activity.sessionId,
      relationKind: 'worker',
      sourceOpenedFrom: 'session_activity_pin',
      sourceExecutionId: worker.executionId,
      sourceTicketId: worker.ticketId,
    })
  }

  const handleStopWorker = async (worker: WorkerSessionActivityItem) => {
    const executionId = resolveWorkerActivityStopExecutionId(worker)
    if (!executionId || stoppingExecutionId) return
    setStoppingExecutionId(executionId)
    setStopErrors((current) => {
      const next = { ...current }
      delete next[worker.id]
      return next
    })
    const result = await cancelExecution(executionId)
    if (!result?.cancelled) {
      setStopErrors((current) => ({
        ...current,
        [worker.id]: t('chat.sessionActivity.stopFailed'),
      }))
    }
    setStoppingExecutionId(null)
  }
  const handleOpenCurrentDebug = () => {
    if (!activity.sessionId) return
    openChatSessionDebugViewport({
      debugTargetChatSessionId: activity.sessionId,
      debugTargetChatSessionKey: activity.sessionKey,
      debugTargetTitle: activity.sessionName || activity.aiName || activity.sessionKey,
      parentChatSessionId: activity.sessionId,
      relationKind: 'parent',
      sourceOpenedFrom: 'session_activity_pin',
    })
  }

  if (ongoingWorkers.length === 0) return null

  return (
    <div
      className={clsx(
        'session-activity-pin-layer pointer-events-none absolute z-20',
        compact ? 'right-1 top-2' : 'right-0 top-4',
        className,
      )}
      data-session-activity-variant={variant}
      data-session-activity-mode={pinMode}
      onMouseEnter={() => setHovered(true)}
      onMouseLeave={() => {
        setHovered(false)
      }}
      onFocus={handleFocus}
      onBlur={handleBlur}
    >
      <div className="pointer-events-auto relative flex items-start justify-end gap-2">
        {coordinationChipVisible ? (
          <button
            type="button"
            onClick={() => setExpanded(true)}
            className={clsx(
              'inline-flex min-h-10 max-w-[min(280px,calc(100vw-4rem))] items-center gap-2 rounded-2xl border px-2.5 py-1.5 text-left transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-ide-accent/40',
              compact && 'max-w-[min(230px,calc(100vw-3rem))]',
              coordinationTone.container,
            )}
            data-testid="session-coordination-status"

            data-coordination-phase={activeCoordinationWorker?.coordinationPhase || 'unknown'}
            aria-live="polite"
            aria-label={`${coordinationLabel}. ${coordinationDetail}`}
            title={`${coordinationLabel} — ${coordinationDetail}`}
          >
            {workerSourceUnavailable ? (
              <CircleAlert size={14} className="shrink-0" />
            ) : (
              <LoaderCircle size={14} className="shrink-0 animate-spin" />
            )}
            <span className="min-w-0">
              <span className="block truncate text-[11px] font-semibold">{coordinationLabel}</span>
              <span className={clsx('block truncate text-[10px]', coordinationTone.detail)}>{coordinationDetail}</span>
            </span>
          </button>
        ) : null}
        <button
          type="button"
          onClick={() => setExpanded((value) => !value)}
          className={clsx(
            'relative inline-flex h-10 items-center justify-center border border-ide-border/70 bg-[var(--color-base)] text-xs font-medium text-ide-muted transition-colors duration-150 hover:border-ide-accent/35 hover:bg-[var(--color-mantle)] hover:text-ide-text focus:outline-none focus-visible:ring-2',
            affordanceOpen
              ? 'min-w-10 gap-1 rounded-full px-2'
              : 'w-4 rounded-l-full rounded-r-none px-0',
            visible && 'text-ide-text',
          )}
          aria-expanded={panelOpen}
          aria-label={t('chat.sessionActivity.activity')}
          title={t('chat.sessionActivity.activity')}
        >
          {affordanceOpen ? <Activity size={compact ? 13 : 14} /> : <ChevronLeft size={12} />}
          {attentionCount > 0 ? (
            <span
              className={clsx(
                'inline-flex h-4 min-w-4 items-center justify-center rounded-full bg-ide-accent px-1 text-[10px] font-semibold text-[color:var(--on-accent-fill)]',
                affordanceOpen ? 'ml-0.5' : 'absolute -left-1 -top-1'
              )}
            >
              {attentionCount}
            </span>
          ) : null}
          {affordanceOpen ? <ChevronDown size={12} className={clsx('transition-transform', panelOpen && 'rotate-180')} /> : null}
        </button>

        {panelOpen ? (
          <aside
            className={clsx(
              'absolute right-0 top-12 z-30 w-[min(420px,calc(100vw-2rem))] rounded-2xl border border-ide-border/80 bg-[var(--color-base)] p-3 text-ide-text',
              compact && 'w-[min(360px,calc(100vw-1rem))]'
            )}
            aria-label={t('chat.sessionActivity.details')}
          >
            <div className="mb-3 flex items-start justify-between gap-2">
              <div className="min-w-0">
                <div className="text-xs font-semibold text-ide-text">{t('chat.sessionActivity.background')}</div>
                <div className="truncate text-[11px] text-ide-muted">{activity.sessionName || activity.sessionKey}</div>
              </div>
              <div className="flex shrink-0 items-center gap-1">
                {canDebug && activity.sessionId ? (
                  <button
                    type="button"
                    onClick={handleOpenCurrentDebug}
                    className="btn-icon-sm"
                    title={t('chat.sessionActivity.currentDebug')}
                    aria-label={t('chat.sessionActivity.currentDebug')}
                  >
                    <Bug size={13} />
                  </button>
                ) : null}
                <button
                  type="button"
                  onClick={() => setPinMode((mode) => (mode === 'pinned' ? 'auto' : 'pinned'))}
                  className={pinMode === 'pinned' ? 'btn-icon-sm-active' : 'btn-icon-sm'}
                  aria-pressed={pinMode === 'pinned'}
                  title={pinMode === 'pinned' ? t('chat.sessionActivity.unpin') : t('chat.sessionActivity.pin')}
                >
                  {pinMode === 'pinned' ? <Lock size={13} /> : <LockOpen size={13} />}
                </button>
              </div>
            </div>

            <div className="space-y-3">
              {viewportShortcut?.available !== false && viewportShortcut ? (
                <section>
                  <div className="mb-1.5 flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-[0.1em] text-ide-muted">
                    <PanelsTopLeft size={12} /> {t('chat.sessionActivity.viewport')}
                  </div>
                  <button
                    type="button"
                    onClick={viewportShortcut.onOpen}
                    className="flex w-full items-center gap-2 rounded-xl border border-ide-border/70 bg-[var(--color-base)] px-2.5 py-2 text-left text-xs text-ide-text transition-colors hover:border-ide-accent/35 hover:bg-[var(--color-mantle)] focus:outline-none focus-visible:ring-2 focus-visible:ring-ide-accent/40"
                    aria-label={viewportShortcut.label}
                  >
                    <PanelsTopLeft size={14} className="shrink-0 text-ide-accent" />
                    <span className="min-w-0 flex-1">
                      <span className="block font-semibold">{viewportShortcut.label}</span>
                      {viewportShortcut.description ? (
                        <span className="block truncate text-[11px] text-ide-muted">{viewportShortcut.description}</span>
                      ) : null}
                    </span>
                  </button>
                </section>
              ) : null}

              <section>
                <div className="mb-1.5 flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-[0.1em] text-ide-muted">
                  <Users size={12} /> {t('chat.sessionActivity.ongoing')}
                </div>
                {ongoingWorkers.length > 0 ? (
                  <div className="space-y-1">
                    {visibleWorkers.map((worker) => (
                      <WorkerRow
                        key={worker.id}
                        worker={worker}
                        canDebug={canDebug}

                        stopping={stoppingExecutionId === resolveWorkerActivityStopExecutionId(worker)}
                        stopError={stopErrors[worker.id] || null}
                        onOpen={handleOpenWorker}
                        onOpenDebug={handleOpenWorkerDebug}

                        onStop={handleStopWorker}
                      />
                    ))}
                    {ongoingWorkers.length > workerPreviewLimit ? (
                      <button
                        type="button"
                        onClick={() => setShowAllWorkers((value) => !value)}
                        className="inline-flex items-center gap-1 rounded-lg px-2 py-1 text-[11px] font-medium text-ide-muted transition-colors hover:bg-panel-hover hover:text-ide-text focus:outline-none focus-visible:ring-2 focus-visible:ring-ide-accent/40"
                        aria-expanded={showAllWorkers}
                        aria-label={showAllWorkers ? t('chat.sessionActivity.showLess') : t('chat.sessionActivity.showMore', { count: hiddenWorkers })}
                      >
                        {showAllWorkers ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
                        <span>{showAllWorkers ? t('chat.sessionActivity.showLess') : t('chat.sessionActivity.showMore', { count: hiddenWorkers })}</span>
                      </button>
                    ) : null}
                  </div>
                ) : workerSourceUnavailable ? (
                  <div className="rounded-xl border border-[var(--status-warning-border)] bg-[var(--status-warning-surface)] px-3 py-2 text-[11px] text-[var(--status-warning-text)]">
                    {t('chat.sessionActivity.delayed')}
                  </div>
                ) : (
                  <div className="rounded-xl border border-dashed border-ide-border/70 px-3 py-2 text-[11px] text-ide-muted">
                    {t('chat.sessionActivity.empty')}
                  </div>
                )}
              </section>

              <section className="grid grid-cols-2 gap-2 text-[11px]">
                <div className="rounded-xl border border-ide-border/60 bg-[var(--color-mantle)] px-2.5 py-2">
                  <div className="mb-1 flex items-center gap-1.5 text-ide-muted"><Radio size={12} /> {t('chat.sessionActivity.runtime')}</div>
                  <div className="font-medium text-ide-text">{runtimeLabel}</div>
                </div>
                <div className="rounded-xl border border-ide-border/60 bg-[var(--color-mantle)] px-2.5 py-2">
                  <div className="mb-1 flex items-center gap-1.5 text-ide-muted"><FileDiff size={12} /> {t('chat.sessionActivity.diff')}</div>
                  <div className="font-medium text-ide-muted">{t('chat.sessionActivity.pendingSource')}</div>
                </div>
                <div className="rounded-xl border border-ide-border/60 bg-[var(--color-mantle)] px-2.5 py-2">
                  <div className="mb-1 flex items-center gap-1.5 text-ide-muted"><Database size={12} /> {t('chat.sessionActivity.corpus')}</div>
                  <div className="font-medium text-ide-muted">{t('chat.sessionActivity.pendingSource')}</div>
                </div>
                <div className="rounded-xl border border-ide-border/60 bg-[var(--color-mantle)] px-2.5 py-2">
                  <div className="mb-1 flex items-center gap-1.5 text-ide-muted"><ImageIcon size={12} /> {t('chat.sessionActivity.generated')}</div>
                  <div className="font-medium text-ide-muted">{t('chat.sessionActivity.pendingSource')}</div>
                </div>
              </section>
            </div>
          </aside>
        ) : null}
      </div>
    </div>
  )
}

export default memo(SessionActivityPinLayer)
