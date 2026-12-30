import { createElement, memo, useCallback, useMemo } from 'react'
import { ChevronRight, Clock, Layers } from 'lucide-react'
import clsx from 'clsx'
import type { useTranslation } from '../../../locales'
import { getTraceNodeActionLabel } from '../trace/toolAction'
import type { Trace, TraceNode, TraceNodeChild } from '../trace'
import type { TimelineEntry, TimelineProjection } from './timelineProjection'
import {
  buildChildPreview,
  getNodeIcon,
  getStatusPillStyle,
  getTimelineNodeState,
  readChildDurationMs,
  readCognitiveChip,
  TONE_ICON_CLASS,
  TONE_NODE_CLASS,
  TONE_PILL_CLASS,
  TONE_SOMA_CLASS,
  type TimelineState,
} from './timelineVisuals'

const CHILD_TONE_ICON_CLASS: Record<string, string> = {
  thinking: 'dbgtl-inner-icon--thinking',
  tool: 'dbgtl-inner-icon--tool',
  error: 'dbgtl-inner-icon--error',
  content: 'dbgtl-inner-icon--content',
}

type Translator = ReturnType<typeof useTranslation>['t']

interface ChainViewProps {
  trace: Trace
  projection: TimelineProjection
  selectedNode: TraceNode | null
  onSelectNode: (node: TraceNode | null) => void
  t: Translator
}

function resolveTailNodeId(entries: TimelineEntry[]): string | null {
  const last = entries[entries.length - 1]
  if (!last) return null
  if (last.kind === 'parallel' && last.branches.length > 0) {
    return last.branches[last.branches.length - 1].id
  }
  return last.node.id
}

function ChainView({ trace, projection, selectedNode, onSelectNode, t }: ChainViewProps) {
  const { entries, maxDuration } = projection
  const isTraceStreaming = Boolean(trace.isStreaming)
  const tailNodeId = useMemo(() => resolveTailNodeId(entries), [entries])

  return (
    <div className="dbgtl-rail">
      {entries.map((entry) => (
        entry.kind === 'parallel' ? (
          <ForkEntry
            key={entry.node.id}
            entry={entry}
            maxDuration={maxDuration}
            selectedNode={selectedNode}
            onSelectNode={onSelectNode}
            isTraceStreaming={isTraceStreaming}
            tailNodeId={tailNodeId}
            t={t}
          />
        ) : (
          <NodeRow
            key={entry.node.id}
            node={entry.node}
            variant="rail"
            isSelected={selectedNode?.id === entry.node.id}
            isTailStreaming={isTraceStreaming && entry.node.id === tailNodeId}
            onSelectNode={onSelectNode}
            maxDuration={maxDuration}
            t={t}
          />
        )
      ))}
    </div>
  )
}

interface ForkEntryProps {
  entry: TimelineEntry
  maxDuration: number
  selectedNode: TraceNode | null
  onSelectNode: (node: TraceNode | null) => void
  isTraceStreaming: boolean
  tailNodeId: string | null
  t: Translator
}

const ForkEntry = memo(function ForkEntry({
  entry,
  maxDuration,
  selectedNode,
  onSelectNode,
  isTraceStreaming,
  tailNodeId,
  t,
}: ForkEntryProps) {
  const group = entry.node
  const groupState = getTimelineNodeState(group, false, t)
  const GroupStateIcon = groupState.icon
  const isGroupSelected = selectedNode?.id === group.id
  const handleGroupClick = useCallback(() => {
    onSelectNode(isGroupSelected ? null : group)
  }, [group, isGroupSelected, onSelectNode])

  return (
    <div className="dbgtl-fork" data-branches={entry.branches.length}>
      <button
        type="button"
        onClick={handleGroupClick}
        className={clsx('dbgtl-fork-header', isGroupSelected && 'is-selected')}
      >
        <Layers size={13} className="dbgtl-fork-glyph" />
        <span className="dbgtl-fork-name">{group.name}</span>
        <span
          className={clsx('debug-status-pill', TONE_PILL_CLASS[groupState.tone])}
          style={getStatusPillStyle(groupState.tone)}
        >
          <GroupStateIcon size={11} strokeWidth={2.4} />
          {groupState.label}
        </span>
        <span className="dbgtl-fork-count">
          {t('debugPanel.timeline.branches', { count: entry.branches.length })}
        </span>
      </button>
      <div className="dbgtl-branches">
        {entry.branches.map((branch) => (
          <div key={branch.id} className="dbgtl-branch">
            <NodeRow
              node={branch}
              variant="branch"
              isSelected={selectedNode?.id === branch.id}
              isTailStreaming={isTraceStreaming && branch.id === tailNodeId}
              onSelectNode={onSelectNode}
              maxDuration={maxDuration}
              t={t}
            />
          </div>
        ))}
      </div>
    </div>
  )
})

interface NodeRowProps {
  node: TraceNode
  variant: 'rail' | 'branch'
  isSelected: boolean
  isTailStreaming: boolean
  onSelectNode: (node: TraceNode | null) => void
  maxDuration: number
  t: Translator
}

const NodeRow = memo(function NodeRow({
  node,
  variant,
  isSelected,
  isTailStreaming,
  onSelectNode,
  maxDuration,
  t,
}: NodeRowProps) {
  const nodeState = useMemo(
    () => getTimelineNodeState(node, isTailStreaming, t),
    [node, isTailStreaming, t]
  )
  const handleClick = useCallback(() => {
    onSelectNode(isSelected ? null : node)
  }, [isSelected, node, onSelectNode])

  return (
    <div className={clsx('debug-timeline-row dbgtl-row', variant === 'branch' && 'dbgtl-row--branch')}>
      {variant === 'rail' && (
        <span
          className={clsx('dbgtl-soma', TONE_SOMA_CLASS[nodeState.tone])}
          aria-hidden="true"
        />
      )}
      {/* Arrival impulse: pinned to the node that is actually streaming —
          signal travelling down the rail and absorbed into its soma. */}
      {variant === 'rail' && nodeState.tone === 'streaming' && (
        <span className="dbgtl-impulse" aria-hidden="true" />
      )}
      <button
        type="button"
        onClick={handleClick}
        className={clsx(
          'debug-timeline-node',
          TONE_NODE_CLASS[nodeState.tone],
          isSelected && 'debug-timeline-node--selected'
        )}
      >
        <div className="debug-timeline-node-shell">
          <div className={clsx('debug-node-icon', TONE_ICON_CLASS[nodeState.tone])}>
            {createElement(getNodeIcon(node.type), { size: 14 })}
          </div>
          <NodeCardContent
            node={node}
            nodeState={nodeState}
            maxDuration={maxDuration}
          />
          {Boolean(node.children?.length) && (
            <ChevronRight
              size={14}
              className={clsx('text-ide-muted transition-transform shrink-0', isSelected && 'rotate-90')}
            />
          )}
        </div>
      </button>

      {isSelected && node.children && node.children.length > 0 && (
        <div className="dbgtl-inner">
          <div className="dbgtl-inner-label">{t('debugPanel.timeline.innerTrack')}</div>
          {node.children.map((child, idx) => (
            <InnerTrackItem key={child.id || idx} child={child} />
          ))}
        </div>
      )}
    </div>
  )
})

interface NodeCardContentProps {
  node: TraceNode
  nodeState: TimelineState
  maxDuration: number
}

const NodeCardContent = memo(function NodeCardContent({ node, nodeState, maxDuration }: NodeCardContentProps) {
  const durationPercent = maxDuration > 0 ? ((node.duration || 0) / maxDuration) * 100 : 0
  const isBottleneck = durationPercent > 50
  const hasDuration = (node.duration ?? 0) > 0
  const actionLabel = getTraceNodeActionLabel(node)
  const cognitiveChip = readCognitiveChip(node)
  const NodeStateIcon = nodeState.icon

  return (
    <div className="debug-timeline-node-content">
      <div className="debug-timeline-node-topline">
        <span className="debug-node-name">{node.name}</span>
        <div className="debug-timeline-node-badges">
          {hasDuration ? (
            <span className={clsx('debug-node-duration', isBottleneck && 'debug-node-duration--slow')}>
              <Clock size={10} />
              {node.duration?.toFixed(0)}ms
            </span>
          ) : null}
          {node.tokens ? <span className="debug-node-meta-badge">{node.tokens} tokens</span> : null}
        </div>
      </div>

      <div className="debug-timeline-node-meta">
        <span className="debug-node-type">{node.type}</span>
        {actionLabel ? <span className="debug-node-action">{actionLabel}</span> : null}
        {node.model ? <span className="dbgtl-model-badge">{node.model}</span> : null}
        {!node.model && node.provider ? <span className="debug-provider-badge">{node.provider}</span> : null}
        {cognitiveChip ? <span className="dbgtl-cognitive-chip" title={cognitiveChip}>{cognitiveChip}</span> : null}
        <span
          className={clsx('debug-status-pill', TONE_PILL_CLASS[nodeState.tone])}
          style={getStatusPillStyle(nodeState.tone)}
        >
          <NodeStateIcon size={11} strokeWidth={2.4} className={nodeState.tone === 'streaming' ? 'debug-streaming-indicator' : ''} />
          {nodeState.label}
        </span>
      </div>

      {hasDuration && (
        <div className="debug-duration-bar">
          <div
            className={clsx(
              'debug-duration-bar-fill',
              isBottleneck ? 'debug-duration-bar-fill--slow' : 'debug-duration-bar-fill--normal'
            )}
            style={{ transform: `scaleX(${Math.min(Math.max(durationPercent, 6), 100) / 100})` }}
          />
        </div>
      )}

      {node.error && (
        <div className="mt-2 debug-badge debug-badge--error truncate">
          {node.error.message || 'Error occurred'}
        </div>
      )}
    </div>
  )
})

const InnerTrackItem = memo(function InnerTrackItem({ child }: { child: TraceNodeChild }) {
  const preview = buildChildPreview(child)
  const durationMs = readChildDurationMs(child)
  const ChildIcon = getNodeIcon(child.type)

  return (
    <div className="dbgtl-inner-item">
      <span className={clsx('dbgtl-inner-icon', CHILD_TONE_ICON_CLASS[normalizeChildTone(child.type)])}>
        <ChildIcon size={11} />
      </span>
      <div className="dbgtl-inner-copy">
        <span className="dbgtl-inner-type">{child.type}</span>
        <span className="dbgtl-inner-body">{preview}</span>
      </div>
      {durationMs !== null && (
        <span className="dbgtl-inner-duration">{durationMs.toFixed(0)}ms</span>
      )}
    </div>
  )
})

function normalizeChildTone(type: string | undefined): string {
  switch ((type || '').toLowerCase()) {
    case 'thinking':
    case 'reasoning':
      return 'thinking'
    case 'tool':
    case 'tool_call':
    case 'native_tool_call':
      return 'tool'
    case 'error':
      return 'error'
    default:
      return 'content'
  }
}

export default ChainView
