import { type ChangeEvent } from 'react'
import { Plus, Trash2 } from 'lucide-react'
import useGraphStoreContext from '@/components/graph/state/useGraphStoreContext'
import { getNodeDisplayName, type ProcessorUnit } from '../../utils/nodeUtils'
import type { GraphNode } from './EdgePropertiesPanel'

/** Condition operator type */
export type ConditionOperator = '==' | '!=' | '>' | '>=' | '<' | '<=' | 'contains' | 'matches'

/** Condition object */
export interface Condition {
  field: string
  operator: ConditionOperator
  value: string
}

/** Condition entry */
export interface ConditionEntry {
  condition?: Condition
  target?: string
  name?: string
}

/** Component props */
export interface ConditionListBuilderProps {
  conditions: ConditionEntry[]
  onChange: (conditions: ConditionEntry[]) => void
  nodes: GraphNode[]
  showTarget?: boolean
}

/**
 * Condition list builder for edge configs.
 */
function ConditionListBuilder({ conditions, onChange, nodes, showTarget = true }: ConditionListBuilderProps) {
  const processors = useGraphStoreContext((state) => (state as any).processors) as ProcessorUnit[]

  const addCondition = () => {
    onChange([
      ...conditions,
      {
        condition: { field: 'output', operator: '==', value: '' },
        target: '',
        name: `condition_${conditions.length}`,
      },
    ])
  }

  const updateCondition = (idx: number, field: string, value: string) => {
    const updated = [...conditions]
    if (field.includes('.')) {
      const [parent, child] = field.split('.')
      const parentObj = updated[idx] as Record<string, unknown>
      updated[idx] = {
        ...updated[idx],
        [parent]: { ...(parentObj[parent] as Record<string, unknown>), [child]: value },
      }
    } else {
      updated[idx] = { ...updated[idx], [field]: value }
    }
    onChange(updated)
  }

  const removeCondition = (idx: number) => {
    onChange(conditions.filter((_, i) => i !== idx))
  }

  return (
    <div className="space-y-3">
      {conditions.map((cond, idx) => (
        <div key={idx} className="p-2 bg-ide-bg rounded border border-ide-border space-y-2">
          <div className="flex items-center justify-between">
            <span className="text-xs font-medium text-ide-text">Condition {idx + 1}</span>
            <button
              onClick={() => removeCondition(idx)}
              className="p-1 rounded status-text-error hover-status-error"
            >
              <Trash2 size={12} />
            </button>
          </div>

          <div className="grid grid-cols-3 gap-1">
            <input
              type="text"
              value={cond.condition?.field || ''}
              onChange={(e: ChangeEvent<HTMLInputElement>) => updateCondition(idx, 'condition.field', e.target.value)}
              placeholder="field"
              className="input-sm"
            />
            <select
              value={cond.condition?.operator || '=='}
              onChange={(e: ChangeEvent<HTMLSelectElement>) => updateCondition(idx, 'condition.operator', e.target.value)}
              className="input-sm"
            >
              <option value="==">==</option>
              <option value="!=">!=</option>
              <option value=">">{'>'}</option>
              <option value=">=">{'>='}</option>
              <option value="<">{'<'}</option>
              <option value="<=">{'<='}</option>
              <option value="contains">contains</option>
              <option value="matches">matches</option>
            </select>
            <input
              type="text"
              value={cond.condition?.value ?? ''}
              onChange={(e: ChangeEvent<HTMLInputElement>) => updateCondition(idx, 'condition.value', e.target.value)}
              placeholder="value"
              className="input-sm"
            />
          </div>

          {showTarget && (
            <select
              value={cond.target || ''}
              onChange={(e: ChangeEvent<HTMLSelectElement>) => updateCondition(idx, 'target', e.target.value)}
              className="input-sm"
            >
              <option value="">Target Node...</option>
              {nodes.map((node) => (
                <option key={node.id} value={node.id}>
                  {getNodeDisplayName(node, processors)}
                </option>
              ))}
            </select>
          )}
        </div>
      ))}

      <button
        onClick={addCondition}
        className="w-full flex items-center justify-center gap-1 px-2 py-1.5 text-xs bg-ide-panel border border-ide-border rounded text-ide-muted hover:bg-ide-border"
      >
        <Plus size={12} />
        Add Condition
      </button>
    </div>
  )
}

export default ConditionListBuilder
