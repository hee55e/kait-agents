import clsx from 'clsx'
import { AlertTriangle, ChevronRight, LoaderCircle, RotateCcw } from 'lucide-react'
import { memo } from 'react'

import { useTranslation, type UseTranslationReturn } from '../../../locales'

import { backgroundTaskToolNames } from './backgroundTaskProjection'
import type { TurnContinuationProjection } from './turnContinuationProjection'

export interface TurnContinuationStatusRowProps {
  projection: TurnContinuationProjection
  currentAIName?: string | null
  compact?: boolean
  onOpenActivity?: () => void
}

function getPresentation(
  projection: TurnContinuationProjection,
  currentAIName: string | null | undefined,
  t: UseTranslationReturn['t'],
): { label: string; detail: string; tone: string } {
  const aiName = currentAIName?.trim() || 'AI'
  const count = projection.workers.length
  const backgroundTasks = projection.backgroundTasks ?? []
  const backgroundCount = backgroundTasks.length
  const backgroundTools = backgroundTaskToolNames(backgroundTasks).join(', ')
  const continuationRunningCount = projection.workers.filter(
    (worker) => worker.coordinationStatus === 'continuation_running',
  ).length
  const runningCount = projection.workers.filter(
    (worker) => !worker.coordinationStatus || worker.coordinationStatus === 'continuation_running',
  ).length
  const waitingCount = Math.max(0, count - runningCount)
  const detailParts = [
    runningCount > 0 ? t('chat.continuation.runningCount', { count: runningCount }) : '',
    waitingCount > 0 ? t('chat.continuation.waitingCount', { count: waitingCount }) : '',
    backgroundCount > 0 ? t('chat.continuation.backgroundTaskCount', { count: backgroundCount }) : '',
  ].filter(Boolean)

  // Detached tool work with no AI-network worker: the runtime owes this
  // conversation a terminal result by auto-wake, for any tool family.
  if (count === 0 && backgroundCount > 0) {
    return {
      label: t('chat.continuation.backgroundTaskRunning', { count: backgroundCount }),
      detail: t('chat.continuation.backgroundTaskDetail', {
        tools: backgroundTools || t('chat.continuation.backgroundTaskToolFallback'),
      }),
      tone: 'running',
    }
  }

  if (count > 1) {
    return {
      label: t('chat.continuation.workCount', { count }),
      detail: detailParts.join(' · '),
      tone: projection.status === 'continuation_retrying' ? 'retrying' : 'running',
    }
  }

  switch (projection.status) {
    case 'waiting_on_worker':
      return {
        label: t('chat.continuation.waiting'),
        detail: t('chat.continuation.waitingDetail', { name: aiName }),
        tone: 'waiting',
      }
    case 'worker_result_available':
    case 'continuation_deferred':
    case 'continuation_queued':
      return {
        label: t('chat.continuation.queued'),
        detail: t('chat.continuation.queuedDetail', { name: aiName }),
        tone: 'queued',
      }
    case 'continuation_running':
      return {
        label: t('chat.continuation.runningLabel', { name: aiName }),
        detail: continuationRunningCount > 0
          ? t('chat.continuation.connecting')
          : t('chat.continuation.currentStep'),
        tone: 'running',
      }
    case 'continuation_retrying':
      return {
        label: t('chat.continuation.retrying'),
        detail: t('chat.continuation.notFinished'),
        tone: 'retrying',
      }
    case 'result_applied':
      return {
        label: t('chat.continuation.applied'),
        detail: t('chat.continuation.appliedDetail'),
        tone: 'settled',
      }
    default:
      return {
        label: t('chat.continuation.working'),
        detail: detailParts.join(' · ') || t('chat.continuation.currentPhase'),
        tone: 'running',
      }
  }
}

function ContinuationIcon({
  tone,
  sourceUnavailable,
}: {
  tone: string
  sourceUnavailable: boolean
}) {
  if (sourceUnavailable) {
    return <AlertTriangle size={15} aria-hidden="true" />
  }
  if (tone === 'retrying') {
    return <RotateCcw size={15} className="turn-continuation-status__retry-icon" aria-hidden="true" />
  }
  return <LoaderCircle size={15} className="turn-continuation-status__spinner" aria-hidden="true" />
}

function TurnContinuationStatusRow({
  projection,
  currentAIName = null,
  compact = false,
  onOpenActivity,
}: TurnContinuationStatusRowProps) {
  const { t } = useTranslation()
  const presentation = getPresentation(projection, currentAIName, t)
  const sourceUnavailable = projection.sourceUnavailable
  const label = sourceUnavailable ? t('chat.continuation.unavailable') : presentation.label
  const detail = sourceUnavailable
    ? t('chat.continuation.lastKnown', { label: presentation.label })
    : presentation.detail
  const interactive = typeof onOpenActivity === 'function'

  return (
    <button
      type="button"
      className={clsx(
        'turn-continuation-status',
        `turn-continuation-status--${sourceUnavailable ? 'unavailable' : presentation.tone}`,
        compact && 'turn-continuation-status--compact',
      )}
      data-testid="turn-continuation-status"
      data-coordination-status={projection.status}
      data-parent-execution-id={projection.parentExecutionId}
      data-background-work-count={projection.workers.length + (projection.backgroundTasks?.length ?? 0)}
      data-background-task-count={projection.backgroundTasks?.length ?? 0}
      onClick={onOpenActivity}
      disabled={!interactive}
      aria-live="polite"
      aria-label={`${label}. ${detail}${interactive ? `. ${t('chat.continuation.openDetails')}` : ''}`}
      title={interactive ? t('chat.continuation.openDetails') : `${label} — ${detail}`}
    >
      <span className="turn-continuation-status__icon">
        <ContinuationIcon tone={presentation.tone} sourceUnavailable={sourceUnavailable} />
      </span>
      <span className="turn-continuation-status__copy">
        <span className="turn-continuation-status__label">{label}</span>
        <span className="turn-continuation-status__separator" aria-hidden="true"> · </span>
        <span className="turn-continuation-status__detail">{detail}</span>
      </span>
      {interactive ? <ChevronRight size={13} className="turn-continuation-status__action" aria-hidden="true" /> : null}
    </button>
  )
}

export default memo(TurnContinuationStatusRow)
