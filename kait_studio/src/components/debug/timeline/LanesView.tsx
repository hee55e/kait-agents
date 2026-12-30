import { memo } from 'react'
import clsx from 'clsx'
import type { useTranslation } from '../../../locales'
import { isRunningTraceNode } from '../trace/status'
import type { Trace, TraceNode } from '../trace'
import { formatTimelineDuration, type TimelineLane, type TimelineProjection } from './timelineProjection'
import { TIMELINE_LANE_COLOR } from './timelineVisuals'

type Translator = ReturnType<typeof useTranslation>['t']

interface LanesViewProps {
  trace: Trace
  projection: TimelineProjection
  selectedNode: TraceNode | null
  onSelectNode: (node: TraceNode | null) => void
  t: Translator
}

const SUB_ROW_HEIGHT = 16
const TRACK_PADDING = 4

function LanesView({ trace, projection, selectedNode, onSelectNode, t }: LanesViewProps) {
  const { lanes, totalSpanMs, timeAxis } = projection
  const isTraceStreaming = Boolean(trace.isStreaming)

  if (lanes.length === 0) {
    return <div className="debug-empty-state">{t('debugPanel.timeline.noData')}</div>
  }

  return (
    <div className="dbgtl-lanes">
      {lanes.map((lane) => (
        <LaneRow
          key={lane.id}
          lane={lane}
          selectedNode={selectedNode}
          onSelectNode={onSelectNode}
          isTraceStreaming={isTraceStreaming}
        />
      ))}
      <div className="dbgtl-axis dbgtl-axis--lanes">
        <span>0s</span>
        <span>{formatTimelineDuration(totalSpanMs / 2)}</span>
        <span className="dbgtl-axis-end">
          {formatTimelineDuration(totalSpanMs)}
          {timeAxis === 'cumulative' && (
            <em className="dbgtl-axis-approx">{t('debugPanel.timeline.approxAxis')}</em>
          )}
        </span>
      </div>
    </div>
  )
}

interface LaneRowProps {
  lane: TimelineLane
  selectedNode: TraceNode | null
  onSelectNode: (node: TraceNode | null) => void
  isTraceStreaming: boolean
}

const LaneRow = memo(function LaneRow({ lane, selectedNode, onSelectNode, isTraceStreaming }: LaneRowProps) {
  const laneColor = TIMELINE_LANE_COLOR[lane.id]
  const trackHeight = TRACK_PADDING * 2 + SUB_ROW_HEIGHT * lane.subRowCount

  return (
    <div className="dbgtl-lane">
      <div className="dbgtl-lane-label">
        <i style={{ background: laneColor }} aria-hidden="true" />
        {lane.id}
      </div>
      <div className="dbgtl-lane-track" style={{ height: `${trackHeight}px` }}>
        {lane.clips.map(({ point, leftPct, widthPct, subRow }) => {
          const isSelected = selectedNode?.id === point.node.id
          const isStreaming = isTraceStreaming && isRunningTraceNode(point.node)
          return (
            <button
              key={point.node.id}
              type="button"
              className={clsx(
                'dbgtl-clip',
                isStreaming && 'dbgtl-clip--streaming',
                isSelected && 'dbgtl-clip--selected'
              )}
              style={{
                left: `${leftPct}%`,
                width: `${widthPct}%`,
                top: `${TRACK_PADDING + subRow * SUB_ROW_HEIGHT}px`,
                height: `${SUB_ROW_HEIGHT - 2}px`,
                ['--dbgtl-clip-color' as string]: laneColor,
              }}
              title={`${point.node.name} · ${formatTimelineDuration(point.durationMs)}${point.inParallel ? ' · parallel' : ''}`}
              onClick={() => onSelectNode(isSelected ? null : point.node)}
              aria-label={point.node.name}
            />
          )
        })}
      </div>
    </div>
  )
})

export default LanesView
