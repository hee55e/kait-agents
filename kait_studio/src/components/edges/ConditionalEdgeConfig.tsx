import { useState, type ChangeEvent } from 'react'
import { PropertySection, PropertyField } from './common'
import useGraphStoreContext from '@/components/graph/state/useGraphStoreContext'
import { getNodeDisplayName } from '../../utils/nodeUtils'
import type { GraphNode, EdgeData } from './EdgePropertiesPanel'
import ConditionListBuilder, { type ConditionEntry } from './ConditionListBuilder'
import { useTranslation } from '../../locales'

/** Conditional edge data */
export interface ConditionalEdgeData extends EdgeData {
  conditions?: ConditionEntry[]
  default_node_id?: string
  evaluation_mode?: 'first_match' | 'all_matches' | 'priority'
}

/** Component props */
export interface ConditionalEdgeConfigProps {
  edgeData: ConditionalEdgeData
  onChange: (updates: Partial<ConditionalEdgeData>) => void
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
 * Conditional Edge Settings
 */
function ConditionalEdgeConfig({ edgeData, onChange, nodes }: ConditionalEdgeConfigProps) {
  const { t } = useTranslation()
  const conditions = edgeData.conditions || []
  const [expanded, setExpanded] = useState(true)

  // ✅ processors store 가져오기
  const processors = useGraphStoreContext((state) => (state as any).processors)

  return (
    <PropertySection title="Conditions" expanded={expanded} onToggle={() => setExpanded(!expanded)}>
      <div className="space-y-3">
        <ConditionListBuilder
          conditions={conditions}
          onChange={(updated) => onChange({ conditions: updated })}
          nodes={nodes}
        />

        <PropertyField label="Default Node" helper={t('graph.edgeConfig.defaultNodeHelper')}>
          <select
            value={edgeData.default_node_id || ''}
            onChange={(e: ChangeEvent<HTMLSelectElement>) => onChange({ default_node_id: e.target.value })}
            className="input-sm"
          >
            <option value="">None (End)</option>
            {nodes.map((node) => (
              <option key={node.id} value={node.id}>
                {getNodeDisplayName(node, processors)}
              </option>
            ))}
          </select>
        </PropertyField>

        <PropertyField label="Evaluation Mode">
          <select
            value={edgeData.evaluation_mode || 'first_match'}
            onChange={(e: ChangeEvent<HTMLSelectElement>) => onChange({ evaluation_mode: e.target.value as ConditionalEdgeData['evaluation_mode'] })}
            className="input-sm"
          >
            <option value="first_match">First Match</option>
            <option value="all_matches">All Matches</option>
            <option value="priority">Priority Order</option>
          </select>
        </PropertyField>
      </div>
    </PropertySection>
  )
}

export default ConditionalEdgeConfig
