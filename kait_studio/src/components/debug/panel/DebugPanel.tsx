import { useMemo, type ChangeEvent } from 'react'
import { X, Activity, Cpu, Eye } from 'lucide-react'
import clsx from 'clsx'
import { useTranslation } from '../../../locales'
import TraceTimeline from '../timeline'
import NodeInspector from '../inspector'
import { formatTime, type Trace, type TraceNode, type ViewMode } from '../trace'
import { type TraceSummaryChip } from './traceSummary'
import { useDebugPanelModel } from './useDebugPanelModel'

interface DebugPanelProps {
  onClose: () => void
  canvasBindMode?: 'global' | 'pinned'
  canvasTargetAiId?: string
  canvasTargetAiName?: string
  canvasNodeId?: string
}

type TabId = 'timeline' | 'inspector'

interface Tab {
  id: TabId
  labelKey: 'debugPanel.tabs.timeline' | 'debugPanel.tabs.inspector'
  icon: typeof Activity | typeof Cpu
}

const TABS: Tab[] = [
  { id: 'timeline', labelKey: 'debugPanel.tabs.timeline', icon: Activity },
  { id: 'inspector', labelKey: 'debugPanel.tabs.inspector', icon: Cpu },
]

function DebugPanel({
  onClose,
  canvasBindMode,
  canvasTargetAiId,
}: DebugPanelProps) {
  const { t } = useTranslation()
  const panel = useDebugPanelModel({ canvasBindMode, canvasTargetAiId, t })

  return (
    <div className="debug-panel">
      <DebugPanelHeader
        activeTab={panel.activeTab}
        onClose={onClose}
        setActiveTab={panel.setActiveTab}
        setViewMode={panel.setViewMode}
        t={t}
        viewMode={panel.viewMode}
      />
      <DebugTraceContext
        autoFollow={panel.autoFollow}
        onToggleAutoFollow={panel.toggleAutoFollow}
        onTraceChange={panel.handleTraceChange}
        selectedTraceId={panel.selectedTraceId}
        t={t}
        traceSummary={panel.traceSummary}
        traces={panel.traces}
      />

      <DebugContent
        selectedTrace={panel.selectedTrace}
        activeTab={panel.activeTab}
        viewMode={panel.viewMode}
        selectedNode={panel.selectedNode}
        onSelectNode={panel.setSelectedNode}
      />
    </div>
  )
}

function DebugPanelHeader({
  activeTab,
  onClose,
  setActiveTab,
  setViewMode,
  t,
  viewMode,
}: {
  activeTab: TabId
  onClose: () => void
  setActiveTab: (next: TabId) => void
  setViewMode: (next: ViewMode) => void
  t: ReturnType<typeof useTranslation>['t']
  viewMode: ViewMode
}) {
  const viewModeOptions = useMemo<Array<SegmentedOption<ViewMode>>>(() => [
    { value: 'graph', label: t('debugPanel.view.graph') },
    { value: 'sequence', label: t('debugPanel.view.sequence') },
  ], [t])
  const tabOptions = useMemo<Array<SegmentedOption<TabId>>>(() => TABS.map((tab) => ({
    value: tab.id,
    label: t(tab.labelKey),
    icon: tab.icon,
  })), [t])

  return (
    <div className="debug-panel-header">
      <div className="debug-panel-header-title">
        <Activity size={16} />
        <h2>{t('debugPanel.title')}</h2>
      </div>

      <div className="debug-panel-toolbar">
        <SegmentedControl<ViewMode>
          value={viewMode}
          options={viewModeOptions}
          onChange={setViewMode}
        />
        <SegmentedControl<TabId>
          value={activeTab}
          options={tabOptions}
          onChange={setActiveTab}
        />
      </div>

      <button type="button" onClick={onClose} className="btn-icon ml-auto" aria-label={t('common.close')}>
        <X size={16} />
      </button>
    </div>
  )
}

function DebugTraceContext({
  autoFollow,
  onToggleAutoFollow,
  onTraceChange,
  selectedTraceId,
  t,
  traceSummary,
  traces,
}: {
  autoFollow: boolean
  onToggleAutoFollow: () => void
  onTraceChange: (traceId: string | null) => void
  selectedTraceId: string | null
  t: ReturnType<typeof useTranslation>['t']
  traceSummary: TraceSummaryChip[]
  traces: Trace[]
}) {
  return (
    <div className="debug-trace-context">
      <div className="debug-trace-context-topline">
        <TraceSelector traces={traces} selectedTraceId={selectedTraceId} onChange={onTraceChange} />
        <button
          type="button"
          onClick={onToggleAutoFollow}
          className={clsx('debug-chip debug-chip--interactive', autoFollow && 'debug-chip--active')}
          aria-pressed={autoFollow}
        >
          <Eye size={12} />
          {t('debugPanel.autoFollow')}
        </button>
      </div>
      <div className="debug-trace-summary" aria-live="polite">
        {traceSummary.map((chip) => {
          const Icon = chip.icon
          return (
            <span
              key={chip.key}
              className={clsx('debug-chip', chip.tone && `debug-chip--${chip.tone}`)}
            >
              {Icon ? <Icon size={12} /> : null}
              {chip.label}
            </span>
          )
        })}
      </div>
    </div>
  )
}

interface SegmentedOption<T extends string> {
  value: T
  label: string
  icon?: typeof Activity
}

interface SegmentedControlProps<T extends string> {
  value: T
  options: Array<SegmentedOption<T>>
  onChange: (next: T) => void
}

function SegmentedControl<T extends string>({ value, options, onChange }: SegmentedControlProps<T>) {
  return (
    <div className="debug-segmented-control" role="tablist">
      {options.map((option) => {
        const Icon = option.icon
        return (
          <button
            key={option.value}
            type="button"
            onClick={() => onChange(option.value)}
            className={clsx('debug-segmented-control__button', value === option.value && 'is-active')}
          >
            {Icon ? <Icon size={12} /> : null}
            {option.label}
          </button>
        )
      })}
    </div>
  )
}

interface TraceSelectorProps {
  traces: Trace[]
  selectedTraceId: string | null
  onChange: (traceId: string | null) => void
}

function TraceSelector({ traces, selectedTraceId, onChange }: TraceSelectorProps) {
  const { t } = useTranslation()

  const handleChange = (event: ChangeEvent<HTMLSelectElement>) => {
    onChange(event.target.value || null)
  }

  return (
    <div className="debug-trace-selector">
      <select
        value={selectedTraceId || ''}
        onChange={handleChange}
        className="input-sm w-full text-xs"
        aria-label={t('debugPanel.trace.select')}
      >
        <option value="">{t('debugPanel.trace.select')}</option>
        {traces.map((trace, idx) => (
          <option key={trace.id} value={trace.id}>
            #{idx + 1} · {formatTime(trace.timestamp)} · {formatTraceOptionStatus(trace, t)}
          </option>
        ))}
      </select>
    </div>
  )
}

function formatTraceOptionStatus(
  trace: Trace,
  t: ReturnType<typeof useTranslation>['t']
): string {
  if (trace.isStreaming) return t('debugPanel.summary.status.streaming')
  if (trace.nodes.some((node) => node.awaitingInput)) return t('debugPanel.summary.status.awaiting')
  if (trace.nodes.some((node) => node.interrupted)) return t('debugPanel.summary.status.interrupted')
  return trace.success ? t('debugPanel.summary.status.success') : t('debugPanel.summary.status.failed')
}

interface DebugContentProps {
  selectedTrace: Trace | null
  activeTab: TabId
  viewMode: ViewMode
  selectedNode: TraceNode | null
  onSelectNode: (node: TraceNode | null) => void
}

function DebugContent({
  selectedTrace,
  activeTab,
  viewMode,
  selectedNode,
  onSelectNode,
}: DebugContentProps) {
  const { t } = useTranslation()

  if (!selectedTrace) {
    return (
      <div className="debug-content">
        <div className="debug-empty-state">
          <Activity size={28} />
          <p>{t('debugPanel.empty.title')}</p>
          <p className="mt-1 text-[10px]">{t('debugPanel.empty.description')}</p>
        </div>
      </div>
    )
  }

  return (
    <div className="debug-content">
      {activeTab === 'timeline' ? (
        <TraceTimeline
          trace={selectedTrace}
          viewMode={viewMode}
          selectedNode={selectedNode}
          onSelectNode={onSelectNode}
        />
      ) : (
        <NodeInspector
          trace={selectedTrace}
          selectedNode={selectedNode}
          onSelectNode={onSelectNode}
        />
      )}
    </div>
  )
}

export default DebugPanel
