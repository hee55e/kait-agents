import { useState, type ChangeEvent } from 'react'
import { Plus, Trash2 } from 'lucide-react'
import { PropertySection, PropertyField } from './common'
import useGraphStoreContext from '@/components/graph/state/useGraphStoreContext'
import { getNodeDisplayName } from '../../utils/nodeUtils'
import type { GraphNode, EdgeData } from './EdgePropertiesPanel'

/** Target entry */
interface TargetEntry {
  node_id: string
  mode: 'delegate' | 'call'
}

/** Selective edge data */
export interface SelectiveEdgeData extends EdgeData {
  targets?: Record<string, TargetEntry>
  fallback_node_id?: string
  selection_mode?: 'auto' | 'tool' | 'xml' | 'json' | 'message'
}

/** Component props */
export interface SelectiveEdgeConfigProps {
  edgeData: SelectiveEdgeData
  onChange: (updates: Partial<SelectiveEdgeData>) => void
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
 * Selective Edge Settings
 */
function SelectiveEdgeConfig({ edgeData, onChange, nodes }: SelectiveEdgeConfigProps) {
  const targets = edgeData.targets || {}
  const [expanded, setExpanded] = useState(true)

  // Load processors from store for node name resolution.
  const processors = useGraphStoreContext((state) => (state as any).processors)

  const addTarget = () => {
    const newKey = `option_${Object.keys(targets).length}`
    onChange({
      targets: { ...targets, [newKey]: { node_id: '', mode: 'delegate' } },
    })
  }

  const updateTarget = (key: string, field: string, value: string) => {
    const updated = { ...targets }
    if (field === 'key') {
      // Rename option key.
      const oldValue = updated[key]
      delete updated[key]
      updated[value] = oldValue
    } else {
      updated[key] = { ...updated[key], [field]: value } as TargetEntry
    }
    onChange({ targets: updated })
  }

  const removeTarget = (key: string) => {
    const updated = { ...targets }
    delete updated[key]
    onChange({ targets: updated })
  }

  return (
    <PropertySection title="Route Options" expanded={expanded} onToggle={() => setExpanded(!expanded)}>
      <div className="space-y-3">
        {Object.entries(targets).map(([key, target]) => (
          <div key={key} className="p-2 bg-ide-bg rounded border border-ide-border space-y-2">
            <div className="flex items-center gap-2">
              <input
                type="text"
                value={key}
                onChange={(e: ChangeEvent<HTMLInputElement>) => updateTarget(key, 'key', e.target.value)}
                placeholder="Option name"
                className="input-sm flex-1"
              />
              <button
                onClick={() => removeTarget(key)}
                className="p-1 rounded status-text-error hover-status-error"
              >
                <Trash2 size={12} />
              </button>
            </div>

            <select
              value={target.node_id || ''}
              onChange={(e: ChangeEvent<HTMLSelectElement>) => updateTarget(key, 'node_id', e.target.value)}
              className="input-sm"
            >
              <option value="">Target Node...</option>
              {nodes.map((node) => (
                <option key={node.id} value={node.id}>
                  {getNodeDisplayName(node, processors)}
                </option>
              ))}
            </select>

            <select
              value={target.mode || 'delegate'}
              onChange={(e: ChangeEvent<HTMLSelectElement>) => updateTarget(key, 'mode', e.target.value)}
              className="input-sm"
            >
              <option value="delegate">Delegate (transfer)</option>
              <option value="call">Call (subroutine)</option>
            </select>
          </div>
        ))}

        <button
          onClick={addTarget}
          className="w-full flex items-center justify-center gap-1 px-2 py-1.5 text-xs bg-ide-panel border border-ide-border rounded text-ide-muted hover:bg-ide-border"
        >
          <Plus size={12} />
          Add Option
        </button>

        <PropertyField label="Fallback Node" helper="Used when AI does not select a target">
          <select
            value={edgeData.fallback_node_id || ''}
            onChange={(e: ChangeEvent<HTMLSelectElement>) => onChange({ fallback_node_id: e.target.value })}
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

        <PropertyField label="Selection Mode" helper={
          edgeData.selection_mode === 'tool' || !edgeData.selection_mode
            ? "Automatically provides a 'goto_{option}' tool to the AI."
            : "How the AI outputs target selection"
        }>
          <select
            value={edgeData.selection_mode || 'tool'}
            onChange={(e: ChangeEvent<HTMLSelectElement>) => onChange({ selection_mode: e.target.value as SelectiveEdgeData['selection_mode'] })}
            className="input-sm"
          >
            <option value="tool">Tool Call (Auto-Bind)</option>
            <option value="xml">XML Tags (Anthropic)</option>
            <option value="json">JSON Field</option>
            <option value="auto">Auto (Legacy)</option>
          </select>
        </PropertyField>
      </div>
    </PropertySection>
  )
}

export default SelectiveEdgeConfig
