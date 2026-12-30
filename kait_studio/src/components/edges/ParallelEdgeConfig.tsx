import { useState, type ChangeEvent } from 'react'
import { Plus, Trash2 } from 'lucide-react'
import { PropertySection, PropertyField } from './common'
import useGraphStoreContext from '@/components/graph/state/useGraphStoreContext'
import { getNodeDisplayName } from '../../utils/nodeUtils'
import type { GraphNode, EdgeData } from './EdgePropertiesPanel'

/** Parallel edge data */
export interface ParallelEdgeData extends EdgeData {
  targets?: string[] | Record<string, string> | string
  merge_node_id?: string
  aggregation_mode?: 'wait_all' | 'merge' | 'first_completed' | 'race'
  timeout_seconds?: number | null
  continue_on_error?: boolean
  max_concurrent?: number | null
}

/** Component props */
export interface ParallelEdgeConfigProps {
  edgeData: ParallelEdgeData
  onChange: (updates: Partial<ParallelEdgeData>) => void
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
 * Parallel Edge Settings
 */
function ParallelEdgeConfig({ edgeData, onChange, nodes }: ParallelEdgeConfigProps) {
  const normalizeTargets = (targets: ParallelEdgeData['targets']): string[] => {
    if (!targets) return []
    if (Array.isArray(targets)) return targets
    if (typeof targets === 'string') return [targets]
    if (typeof targets === 'object') return Object.values(targets)
    return []
  }

  const targets = normalizeTargets(edgeData.targets)
  const [expanded, setExpanded] = useState(true)

  const processors = useGraphStoreContext((state) => (state as any).processors)

  const addTarget = () => {
    onChange({ targets: [...targets, ''] })
  }

  const updateTarget = (idx: number, value: string) => {
    const updated = [...targets]
    updated[idx] = value
    onChange({ targets: updated })
  }

  const removeTarget = (idx: number) => {
    onChange({ targets: targets.filter((_, i) => i !== idx) })
  }

  return (
    <PropertySection title="Parallel Targets" expanded={expanded} onToggle={() => setExpanded(!expanded)}>
      <div className="space-y-3">
        {targets.map((target, idx) => (
          <div key={idx} className="flex items-center gap-2">
            <select
              value={target || ''}
              onChange={(e: ChangeEvent<HTMLSelectElement>) => updateTarget(idx, e.target.value)}
              className="input-sm flex-1"
            >
              <option value="">Target Node...</option>
              {nodes.map((node) => (
                <option key={node.id} value={node.id}>
                  {getNodeDisplayName(node, processors)}
                </option>
              ))}
            </select>
            <button
              onClick={() => removeTarget(idx)}
              className="p-1 rounded status-text-error hover-status-error"
            >
              <Trash2 size={12} />
            </button>
          </div>
        ))}

        <button
          onClick={addTarget}
          className="w-full flex items-center justify-center gap-1 px-2 py-1.5 text-xs bg-ide-panel border border-ide-border rounded text-ide-muted hover:bg-ide-border"
        >
          <Plus size={12} />
          Add Target
        </button>

        <PropertyField label="Merge Node" helper="Node that collects results after parallel execution">
          <select
            value={edgeData.merge_node_id || ''}
            onChange={(e: ChangeEvent<HTMLSelectElement>) => onChange({ merge_node_id: e.target.value })}
            className="input-sm"
          >
            <option value="">None</option>
            {nodes.map((node) => (
              <option key={node.id} value={node.id}>
                {getNodeDisplayName(node, processors)}
              </option>
            ))}
          </select>
        </PropertyField>

        <PropertyField label="Aggregation Mode">
          <select
            value={edgeData.aggregation_mode || 'wait_all'}
            onChange={(e: ChangeEvent<HTMLSelectElement>) => onChange({ aggregation_mode: e.target.value as ParallelEdgeData['aggregation_mode'] })}
            className="input-sm"
          >
            <option value="wait_all">Wait All</option>
            <option value="merge">Merge</option>
            <option value="first_completed">First Completed</option>
            <option value="race">Race</option>
          </select>
        </PropertyField>

        <PropertyField label="Timeout (seconds)">
          <input
            type="number"
            value={edgeData.timeout_seconds ?? ''}
            onChange={(e: ChangeEvent<HTMLInputElement>) => onChange({ timeout_seconds: e.target.value ? Number(e.target.value) : null })}
            placeholder="No timeout"
            className="input-sm"
          />
        </PropertyField>


        <PropertyField label="Maximum Concurrency">
          <input
            type="number"
            min={1}
            step={1}
            value={edgeData.max_concurrent ?? ''}
            onChange={(e: ChangeEvent<HTMLInputElement>) => onChange({ max_concurrent: e.target.value ? Number(e.target.value) : null })}
            placeholder="No limit"
            className="input-sm"
          />
        </PropertyField>

        <PropertyField label="Continue on Error" helper="Keep running sibling branches after one branch fails">
          <input
            type="checkbox"
            checked={edgeData.continue_on_error ?? true}
            onChange={(e: ChangeEvent<HTMLInputElement>) => onChange({ continue_on_error: e.target.checked })}
          />
        </PropertyField>
      </div>
    </PropertySection>
  )
}

export default ParallelEdgeConfig
