import { useMemo, useState } from 'react'
import { Activity, AudioWaveform, Rows3 } from 'lucide-react'
import clsx from 'clsx'
import { useTranslation, type TranslationKey } from '../../../locales'
import type { Trace, TraceNode, ViewMode } from '../trace'
import ChainView from './ChainView'
import LanesView from './LanesView'
import ScopeView from './ScopeView'
import { buildTimelineProjection, type TimelineMode } from './timelineProjection'
import { getStatusPillStyle, getTraceTimelineStatus, TONE_PILL_CLASS } from './timelineVisuals'

interface TraceTimelineProps {
  trace: Trace | null
  viewMode: ViewMode
  selectedNode: TraceNode | null
  onSelectNode: (node: TraceNode | null) => void
}

const MODE_ORDER: Array<{ id: TimelineMode; icon: typeof Activity; labelKey: TranslationKey }> = [
  { id: 'chain', icon: Rows3, labelKey: 'debugPanel.timeline.modes.chain' as TranslationKey },
  { id: 'scope', icon: AudioWaveform, labelKey: 'debugPanel.timeline.modes.scope' as TranslationKey },
  { id: 'lanes', icon: Activity, labelKey: 'debugPanel.timeline.modes.lanes' as TranslationKey },
]

function TraceTimeline(props: TraceTimelineProps) {
  const { trace, selectedNode, onSelectNode } = props
  const { t } = useTranslation()
  const [mode, setMode] = useState<TimelineMode>('chain')

  const projection = useMemo(() => buildTimelineProjection(trace), [trace])
  const traceStatus = useMemo(
    () => (trace ? getTraceTimelineStatus(trace, t) : null),
    [trace, t]
  )

  if (!trace || projection.entries.length === 0 || !traceStatus) {
    return <div className="debug-empty-state">{t('debugPanel.timeline.noData')}</div>
  }

  const TraceStatusIcon = traceStatus.icon

  return (
    <div className="debug-timeline">
      <div className="debug-timeline-header">
        <div className="debug-timeline-header-main">
          <span className="debug-timeline-title">{t('debugPanel.timeline.title')}</span>
          <span
            className={clsx('debug-status-pill', TONE_PILL_CLASS[traceStatus.tone])}
            style={getStatusPillStyle(traceStatus.tone)}
          >
            <TraceStatusIcon
              size={12}
              strokeWidth={2.4}
              className={traceStatus.tone === 'streaming' ? 'debug-streaming-indicator' : ''}
            />
            {traceStatus.label}
          </span>
        </div>
        <div className="debug-timeline-header-side">
          <span className="debug-timeline-header-meta">
            {projection.entries.length} {t('debugPanel.summary.steps')}
            {projection.parallelGroupCount > 0
              ? ` · ${projection.parallelGroupCount} ${t('debugPanel.timeline.parallel')}`
              : ''}
          </span>
          <div className="debug-segmented-control dbgtl-mode-switch" role="tablist">
            {MODE_ORDER.map(({ id, icon: Icon, labelKey }) => (
              <button
                key={id}
                type="button"
                role="tab"
                aria-selected={mode === id}
                onClick={() => setMode(id)}
                className={clsx('debug-segmented-control__button', mode === id && 'is-active')}
                title={t(labelKey)}
              >
                <Icon size={12} />
                <span className="dbgtl-mode-label">{t(labelKey)}</span>
              </button>
            ))}
          </div>
        </div>
      </div>

      {mode === 'chain' && (
        <ChainView
          trace={trace}
          projection={projection}
          selectedNode={selectedNode}
          onSelectNode={onSelectNode}
          t={t}
        />
      )}
      {mode === 'scope' && (
        <ScopeView
          trace={trace}
          projection={projection}
          selectedNode={selectedNode}
          onSelectNode={onSelectNode}
          t={t}
        />
      )}
      {mode === 'lanes' && (
        <LanesView
          trace={trace}
          projection={projection}
          selectedNode={selectedNode}
          onSelectNode={onSelectNode}
          t={t}
        />
      )}
    </div>
  )
}

export default TraceTimeline
