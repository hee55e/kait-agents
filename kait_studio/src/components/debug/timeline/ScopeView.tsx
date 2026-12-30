import { memo, useMemo } from 'react'
import clsx from 'clsx'
import type { useTranslation } from '../../../locales'
import { isRunningTraceNode } from '../trace/status'
import type { Trace, TraceNode } from '../trace'
import { formatTimelineDuration, type TimelinePoint, type TimelineProjection } from './timelineProjection'
import { TIMELINE_LANE_COLOR } from './timelineVisuals'

type Translator = ReturnType<typeof useTranslation>['t']

interface ScopeViewProps {
  trace: Trace
  projection: TimelineProjection
  selectedNode: TraceNode | null
  onSelectNode: (node: TraceNode | null) => void
  t: Translator
}

const SCOPE_WIDTH = 1000
const SCOPE_HEIGHT = 120
const BASELINE_Y = 104
const MIN_SPIKE_WIDTH = 3
const MIN_SPIKE_HEIGHT = 12
const MAX_SPIKE_HEIGHT = 86

interface SpikeShape {
  point: TimelinePoint
  path: string
  color: string
  isStreaming: boolean
}

function buildSpikes(
  points: TimelinePoint[],
  totalSpanMs: number,
  maxDuration: number,
  isTraceStreaming: boolean
): SpikeShape[] {
  const span = totalSpanMs > 0 ? totalSpanMs : 1
  const lastIndex = points.length - 1

  return points.map((point, index) => {
    const x = (point.offsetMs / span) * SCOPE_WIDTH
    const width = Math.max((point.durationMs / span) * SCOPE_WIDTH, MIN_SPIKE_WIDTH)
    const height = MIN_SPIKE_HEIGHT + (MAX_SPIKE_HEIGHT - MIN_SPIKE_HEIGHT) * ((point.durationMs || 0) / maxDuration)
    const apexX = x + width / 2
    const apexY = BASELINE_Y - height
    const isStreaming = isRunningTraceNode(point.node) || (isTraceStreaming && index === lastIndex)

    return {
      point,
      path: `M ${x.toFixed(2)} ${BASELINE_Y} L ${apexX.toFixed(2)} ${apexY.toFixed(2)} L ${(x + width).toFixed(2)} ${BASELINE_Y} Z`,
      color: TIMELINE_LANE_COLOR[point.lane],
      isStreaming,
    }
  })
}

function ScopeView({ trace, projection, selectedNode, onSelectNode, t }: ScopeViewProps) {
  const { points, totalSpanMs, maxDuration, timeAxis } = projection
  const spikes = useMemo(
    () => buildSpikes(points, totalSpanMs, maxDuration, Boolean(trace.isStreaming)),
    [points, totalSpanMs, maxDuration, trace.isStreaming]
  )

  if (spikes.length === 0) {
    return <div className="debug-empty-state">{t('debugPanel.timeline.noData')}</div>
  }

  return (
    <div className="dbgtl-scope">
      <svg
        className="dbgtl-scope-svg"
        viewBox={`0 0 ${SCOPE_WIDTH} ${SCOPE_HEIGHT}`}
        preserveAspectRatio="none"
        role="img"
        aria-label={t('debugPanel.timeline.modes.scope')}
      >
        <line
          x1="0"
          y1={BASELINE_Y}
          x2={SCOPE_WIDTH}
          y2={BASELINE_Y}
          className="dbgtl-scope-baseline"
        />
        {spikes.map(({ point, path, color, isStreaming }) => (
          <path
            key={point.node.id}
            d={path}
            className={clsx(
              'dbgtl-spike',
              isStreaming && 'dbgtl-spike--streaming',
              selectedNode?.id === point.node.id && 'dbgtl-spike--selected'
            )}
            style={{ fill: color, stroke: color }}
            onClick={() => onSelectNode(selectedNode?.id === point.node.id ? null : point.node)}
          >
            <title>
              {`${point.node.name} · ${formatTimelineDuration(point.durationMs)}${point.inParallel ? ' · parallel' : ''}`}
            </title>
          </path>
        ))}
      </svg>
      <ScopeAxis totalSpanMs={totalSpanMs} timeAxis={timeAxis} t={t} />
    </div>
  )
}

const ScopeAxis = memo(function ScopeAxis({
  totalSpanMs,
  timeAxis,
  t,
}: {
  totalSpanMs: number
  timeAxis: 'timestamp' | 'cumulative'
  t: Translator
}) {
  return (
    <div className="dbgtl-axis">
      <span>0s</span>
      <span>{formatTimelineDuration(totalSpanMs / 2)}</span>
      <span className="dbgtl-axis-end">
        {formatTimelineDuration(totalSpanMs)}
        {timeAxis === 'cumulative' && (
          <em className="dbgtl-axis-approx">{t('debugPanel.timeline.approxAxis')}</em>
        )}
      </span>
    </div>
  )
})

export default ScopeView
