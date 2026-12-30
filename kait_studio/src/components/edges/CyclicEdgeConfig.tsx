import { useState, type ChangeEvent } from 'react'
import { PropertySection, PropertyField } from './common'
import useGraphStoreContext from '@/components/graph/state/useGraphStoreContext'
import { getNodeDisplayName } from '../../utils/nodeUtils'
import type { GraphNode, EdgeData } from './EdgePropertiesPanel'
import ConditionListBuilder, { type ConditionEntry } from './ConditionListBuilder'
import { useTranslation } from '../../locales'

/** Cyclic edge strategy */
type CyclicStrategy = 'fixed_count' | 'conditional' | 'time_based' | 'exponential_backoff' | 'adaptive' | 'manual'

/** Cyclic edge data */
export interface CyclicEdgeData extends EdgeData {
  exit_node_id?: string
  strategy?: CyclicStrategy
  max_iterations?: number
  timeout_seconds?: number | null
  conditions?: ConditionEntry[]
}

/** Component props */
export interface CyclicEdgeConfigProps {
  edgeData: CyclicEdgeData
  onChange: (updates: Partial<CyclicEdgeData>) => void
  nodes: GraphNode[]
}

/** Processor type for store */
interface Processor {
  processor_id: string
  name?: string
}

/** Store state slice */
interface StoreState {
  processors: Processor[]
}

/**
 * Cyclic Edge Settings
 */
function CyclicEdgeConfig({ edgeData, onChange, nodes }: CyclicEdgeConfigProps) {
  const { t } = useTranslation()
  const [expanded, setExpanded] = useState(true)
  const [conditionsExpanded, setConditionsExpanded] = useState(true)
  const strategy = edgeData.strategy || (edgeData.conditions && edgeData.conditions.length > 0 ? 'conditional' : 'fixed_count')
  const conditions = edgeData.conditions || []

  const processors = useGraphStoreContext((state) => (state as any).processors)

  return (
    <>
      <PropertySection title="Cycle Settings" expanded={expanded} onToggle={() => setExpanded(!expanded)}>
        <div className="space-y-3">
          <PropertyField label="Exit Node" helper={t('graph.edgeConfig.exitNodeHelper')}>
            <select
              value={edgeData.exit_node_id || ''}
              onChange={(e: ChangeEvent<HTMLSelectElement>) => onChange({ exit_node_id: e.target.value })}
              className="w-full px-2 py-1 text-xs bg-ide-panel border border-ide-border rounded text-ide-text"
            >
              <option value="">None (End)</option>
              {nodes.map((node) => (
                <option key={node.id} value={node.id}>
                  {getNodeDisplayName(node, processors)}
                </option>
              ))}
            </select>
          </PropertyField>

          <PropertyField label="Strategy">
            <select
              value={strategy}
              onChange={(e: ChangeEvent<HTMLSelectElement>) => onChange({ strategy: e.target.value as CyclicStrategy })}
              className="w-full px-2 py-1 text-xs bg-ide-panel border border-ide-border rounded text-ide-text"
            >
              <option value="fixed_count">Fixed Count</option>
              <option value="conditional">Conditional</option>
              <option value="time_based">Time Based</option>
              <option value="exponential_backoff">Exponential Backoff</option>
              <option value="adaptive">Adaptive</option>
              <option value="manual">Manual</option>
            </select>
          </PropertyField>

          <PropertyField label="Max Iterations">
            <input
              type="number"
              value={edgeData.max_iterations || 5}
              onChange={(e: ChangeEvent<HTMLInputElement>) => onChange({ max_iterations: Number(e.target.value) })}
              min={1}
              max={100}
              className="w-full px-2 py-1 text-xs bg-ide-panel border border-ide-border rounded text-ide-text"
            />
          </PropertyField>

          <PropertyField label="Timeout (seconds)">
            <input
              type="number"
              value={edgeData.timeout_seconds ?? ''}
              onChange={(e: ChangeEvent<HTMLInputElement>) => onChange({ timeout_seconds: e.target.value ? Number(e.target.value) : null })}
              placeholder="No timeout"
              className="w-full px-2 py-1 text-xs bg-ide-panel border border-ide-border rounded text-ide-text"
            />
          </PropertyField>
        </div>
      </PropertySection>

      {strategy === 'conditional' && (
        <PropertySection title="Conditions" expanded={conditionsExpanded} onToggle={() => setConditionsExpanded(!conditionsExpanded)}>
          <ConditionListBuilder
            conditions={conditions}
            onChange={(updated) => onChange({ conditions: updated })}
            nodes={nodes}
          />
        </PropertySection>
      )}
    </>
  )
}

export default CyclicEdgeConfig
