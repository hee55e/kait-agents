import { Activity, AlertCircle, CheckCircle, Clock, Cpu, Loader2 } from 'lucide-react'

import type { useTranslation } from '../../../locales'
import { formatTime, isRunningTraceNode, type Trace } from '../trace'

type TraceStatusTone = 'success' | 'error' | 'streaming' | 'warning' | 'muted'

export interface TraceSummaryChip {
  key: string
  label: string
  tone?: TraceStatusTone
  icon?: typeof Activity
}

export function buildTraceSummary(
  trace: Trace | null,
  t: ReturnType<typeof useTranslation>['t']
): TraceSummaryChip[] {
  if (!trace) {
    return [{ key: 'empty', label: t('debugPanel.summary.noSelection'), tone: 'muted', icon: Activity }]
  }

  const awaitingCount = trace.nodes.filter((node) => node.awaitingInput).length
  const hasRunningNode = trace.nodes.some(isRunningTraceNode)
  const interruptedCount = trace.nodes.filter((node) => node.interrupted).length
  const isActivelyStreaming = trace.isStreaming || hasRunningNode
  const statusKey = isActivelyStreaming
    ? 'debugPanel.summary.status.streaming'
    : interruptedCount > 0
      ? 'debugPanel.summary.status.interrupted'
      : trace.success
        ? 'debugPanel.summary.status.success'
        : 'debugPanel.summary.status.failed'
  const statusTone: TraceStatusTone = isActivelyStreaming
    ? 'streaming'
    : interruptedCount > 0
      ? 'warning'
      : trace.success
        ? 'success'
        : 'error'

  const chips: TraceSummaryChip[] = [
    { key: 'status', label: t(statusKey), tone: statusTone, icon: isActivelyStreaming ? Loader2 : trace.success ? CheckCircle : AlertCircle },
    { key: 'run', label: `${t('debugPanel.summary.run')} ${formatTime(trace.timestamp)}`, tone: 'muted', icon: Clock },
    { key: 'steps', label: `${trace.nodes.length} ${t('debugPanel.summary.steps')}`, tone: 'muted', icon: Cpu },
    { key: 'duration', label: `${trace.totalDuration.toFixed(0)}ms`, tone: 'muted', icon: Clock },
  ]

  if (awaitingCount > 0) {
    chips.push({
      key: 'awaiting',
      label: t('debugPanel.summary.awaiting', { count: awaitingCount }),
      tone: 'warning',
      icon: AlertCircle,
    })
  }

  return chips
}

