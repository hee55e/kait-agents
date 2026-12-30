/**
 * EdgeCreatorPanel - Manifest-based Edge Creator
 *
 * 노드 Select 시 표시되어 엣지 타입을 Select하고 타겟 노드를 지정합니다.
 * manifest 기반으로 엣지 타입 목록을 동적으로 로드합니다.
 *
 * Usage Flow:
 * 1. 노드 Select
 * 2. "Add Edge" 버튼 클릭
 * 3. 엣지 타입 Select (manifest에서 로드)
 * 4. 타겟 노드 Select (타입에 따라 단일/다중)
 * 5. 엣지 Create
 */
import { useState, useCallback, useMemo } from 'react'
import type { Node } from '@xyflow/react'
import { useEdgeTypes } from '../../hooks'
import type { EdgeTypeInfo } from '../../api/client'
import useGraphStoreContext from '@/components/graph/state/useGraphStoreContext'
import type { NodeData, EdgeType } from '../../stores/graphStore'
import {
  Check,
  X,
  ChevronRight,
  Loader2,
} from 'lucide-react'
import { resolveEdgeIcon } from './edgeIcons'
import { resolveEdgeTypeColor } from '../../utils/edgeTypeUtils'

// ============================================
// Types
// ============================================

interface EdgeCreatorPanelProps {
  sourceNode: Node<NodeData>
  onClose?: () => void
  className?: string
}

type CreatorStep = 'type_select' | 'target_select' | 'config'

// Category labels
const CATEGORY_LABELS: Record<string, string> = {
  'general': 'Basic',
  'control_flow': 'Control Flow',
  'data_flow': 'Data Flow',
  'error_handling': 'Error Handling',
}

// ============================================
// Sub-components
// ============================================

interface EdgeTypeCardProps {
  edgeType: EdgeTypeInfo
  selected: boolean
  onClick: () => void
}

function EdgeTypeCard({ edgeType, selected, onClick }: EdgeTypeCardProps) {
  const IconComponent = resolveEdgeIcon(edgeType.icon)
  const edgeColor = resolveEdgeTypeColor(edgeType)

  return (
    <button
      onClick={onClick}
      className={`
        w-full p-3 rounded-lg border text-left transition-all
        hover:bg-surface-hover
        ${selected
          ? 'border-accent bg-accent/10 ring-1 ring-accent'
          : 'border-border-subtle hover:border-border'
        }
      `}
    >
      <div className="flex items-start gap-3">
        <div
          className="w-8 h-8 rounded-md flex items-center justify-center shrink-0"
          style={{ backgroundColor: `color-mix(in srgb, ${edgeColor} 12%, transparent)`, color: edgeColor }}
        >
          <IconComponent size={18} />
        </div>
        <div className="flex-1 min-w-0">
          <div className="font-medium text-sm truncate">
            {edgeType.display_name}
          </div>
          <div className="text-xs mt-0.5 line-clamp-2">
            {edgeType.description}
          </div>
          <div className="flex items-center gap-2 mt-1.5">
            <span className="text-[10px] px-1.5 py-0.5 rounded">
              {edgeType.target_mode === 'single' && 'Single target'}
              {edgeType.target_mode === 'multiple' && 'Multiple targets'}
              {edgeType.target_mode === 'multiple_inbound' && 'Multiple sources'}
              {edgeType.target_mode === 'conditional' && 'Conditional'}
            </span>
            {edgeType.direction === 'inbound' && (
              <span className="text-[10px] px-1.5 py-0.5 rounded bg-accent/20 text-accent">
                ← Inbound
              </span>
            )}
          </div>
        </div>
        {selected && (
          <Check size={16} className="text-accent shrink-0" />
        )}
      </div>
    </button>
  )
}

interface TargetNodeSelectorProps {
  sourceNodeId: string
  edgeType: EdgeTypeInfo
  selectedTargets: string[]
  onToggleTarget: (nodeId: string) => void
  nodes: Node<NodeData>[]
}

function TargetNodeSelector({
  sourceNodeId,
  edgeType,
  selectedTargets,
  onToggleTarget,
  nodes,
}: TargetNodeSelectorProps) {
  // Filter out source node
  const availableNodes = useMemo(() => {
    return nodes.filter(n => n.id !== sourceNodeId)
  }, [nodes, sourceNodeId])

  const isInbound = edgeType.direction === 'inbound'
  const isMultiSelect = edgeType.target_mode === 'multiple' || edgeType.target_mode === 'multiple_inbound'

  // Get appropriate label based on direction
  const getSelectionLabel = () => {
    if (isInbound) {
      return isMultiSelect
        ? 'Select nodes to wait for (they will feed into this node):'
        : 'Select a node to wait for:'
    }
    return isMultiSelect
      ? 'Select one or more target nodes:'
      : 'Select a target node:'
  }

  return (
    <div className="space-y-2">
      <div className="text-xs mb-2">
        {getSelectionLabel()}
      </div>

      <div className="max-h-64 overflow-y-auto space-y-1.5">
        {availableNodes.map(node => {
          const isSelected = selectedTargets.includes(node.id)
          return (
            <button
              key={node.id}
              onClick={() => onToggleTarget(node.id)}
              className={`
                w-full p-2.5 rounded-lg border text-left transition-all
                hover:bg-surface-hover
                ${isSelected
                  ? 'border-accent bg-accent/10'
                  : 'border-border-subtle hover:border-border'
                }
              `}
            >
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <div className="w-2 h-2 rounded-full" style={{ backgroundColor: 'var(--accent-success)' }} />
                  <span className="text-sm">
                    {node.data?.label || node.id}
                  </span>
                  <span className="text-xs">
                    ({node.data?.nodeType || 'unknown'})
                  </span>
                </div>
                {isSelected && (
                  <Check size={14} className="text-accent" />
                )}
              </div>
            </button>
          )
        })}

        {availableNodes.length === 0 && (
          <div className="text-sm text-center py-4">
            No other nodes available
          </div>
        )}
      </div>
    </div>
  )
}

// ============================================
// Main Component
// ============================================

export function EdgeCreatorPanel({
  sourceNode,
  onClose,
  className = '',
}: EdgeCreatorPanelProps) {
  const { edgeTypes, groupedEdgeTypes, loading, error } = useEdgeTypes()
  const nodes = useGraphStoreContext(state => state.nodes)
  const addEdgeWithType = useGraphStoreContext(state => state.addEdgeWithType)

  const [step, setStep] = useState<CreatorStep>('type_select')
  const [selectedType, setSelectedType] = useState<EdgeTypeInfo | null>(null)
  const [selectedTargets, setSelectedTargets] = useState<string[]>([])

  // Handle edge type selection
  const handleTypeSelect = useCallback((edgeType: EdgeTypeInfo) => {
    setSelectedType(edgeType)
    setSelectedTargets([])
    setStep('target_select')
  }, [])

  // Handle target toggle
  const handleToggleTarget = useCallback((nodeId: string) => {
    if (!selectedType) return

    const isSingleSelect = selectedType.target_mode === 'single'

    if (isSingleSelect) {
      // Single select: replace
      setSelectedTargets([nodeId])
    } else {
      // Multi select (including multiple_inbound): toggle
      setSelectedTargets(prev =>
        prev.includes(nodeId)
          ? prev.filter(id => id !== nodeId)
          : [...prev, nodeId]
      )
    }
  }, [selectedType])

  // Handle create edge
  const handleCreate = useCallback(() => {
    if (!selectedType || selectedTargets.length === 0) return

    const isInbound = selectedType.direction === 'inbound'

    // Create edge(s) - for inbound edges, selected nodes are SOURCES feeding into the current node
    selectedTargets.forEach(selectedNodeId => {
      if (isInbound) {
        // Inbound: selected nodes → current node (await pattern)
        addEdgeWithType(
          {
            source: selectedNodeId,
            target: sourceNode.id,
            sourceHandle: null,
            targetHandle: null,
          },
          selectedType.type_name as EdgeType
        )
      } else {
        // Outbound: current node → selected nodes (normal pattern)
        addEdgeWithType(
          {
            source: sourceNode.id,
            target: selectedNodeId,
            sourceHandle: null,
            targetHandle: null,
          },
          selectedType.type_name as EdgeType
        )
      }
    })

    // Close panel
    onClose?.()
  }, [selectedType, selectedTargets, sourceNode.id, addEdgeWithType, onClose])

  // Handle back
  const handleBack = useCallback(() => {
    if (step === 'target_select') {
      setStep('type_select')
      setSelectedType(null)
      setSelectedTargets([])
    }
  }, [step])

  // Can create?
  const canCreate = selectedType && selectedTargets.length > 0

  return (
    <div className={`bg-ide-panel border border-ide-border rounded-xl ${className}`}>
      {/* Header */}
      <div className="flex items-center justify-between px-4 py-3 border-b border-border">
        <div className="flex items-center gap-2">
          {step === 'target_select' && (
            <button
              onClick={handleBack}
              className="p-1 rounded"
            >
              <ChevronRight size={16} className="rotate-180" />
            </button>
          )}
          <h3 className="font-semibold text-sm">
            {step === 'type_select' && 'Add Edge'}
            {step === 'target_select' && selectedType?.display_name}
          </h3>
        </div>
        <button
          onClick={onClose}
          className="p-1 rounded"
        >
          <X size={16} />
        </button>
      </div>

      {/* Content */}
      <div className="p-4">
        {/* Source node info */}
        <div className="text-xs mb-3">
          {selectedType?.direction === 'inbound' ? (
            <>
              Waiting node: <span className="font-medium">{sourceNode.data?.label || sourceNode.id}</span>
              <span className="ml-1 text-accent">(receives input)</span>
            </>
          ) : (
            <>
              From: <span className="font-medium">{sourceNode.data?.label || sourceNode.id}</span>
            </>
          )}
        </div>

        {/* Loading state */}
        {loading && (
          <div className="flex items-center justify-center py-8">
            <Loader2 size={24} className="animate-spin" />
          </div>
        )}

        {/* Error state */}
        {error && (
          <div className="text-sm status-text-warning status-bg-warning rounded-lg p-3 mb-3">
            {error}
          </div>
        )}

        {/* Step: Type Selection */}
        {!loading && step === 'type_select' && (
          <div className="space-y-4">
            {Object.entries(groupedEdgeTypes).map(([category, types]) => (
              <div key={category}>
                <div className="text-xs font-medium uppercase tracking-wider mb-2">
                  {CATEGORY_LABELS[category] || category}
                </div>
                <div className="space-y-2">
                  {types.map(edgeType => (
                    <EdgeTypeCard
                      key={edgeType.type_name}
                      edgeType={edgeType}
                      selected={selectedType?.type_name === edgeType.type_name}
                      onClick={() => handleTypeSelect(edgeType)}
                    />
                  ))}
                </div>
              </div>
            ))}
          </div>
        )}

        {/* Step: Target Selection */}
        {!loading && step === 'target_select' && selectedType && (
          <TargetNodeSelector
            sourceNodeId={sourceNode.id}
            edgeType={selectedType}
            selectedTargets={selectedTargets}
            onToggleTarget={handleToggleTarget}
            nodes={nodes}
          />
        )}
      </div>

      {/* Footer */}
      {step === 'target_select' && (
        <div className="flex items-center justify-end gap-2 px-4 py-3 border-t border-border">
          <button
            onClick={onClose}
            className="px-3 py-1.5 text-sm rounded-md"
          >
            Cancel
          </button>
          <button
            onClick={handleCreate}
            disabled={!canCreate}
            className={`
              px-3 py-1.5 text-sm rounded-md transition-colors
              ${canCreate
                ? 'bg-accent text-white hover:bg-accent-hover'
                : 'bg-surface-elevated text-text-tertiary cursor-not-allowed'
              }
            `}
          >
            Create Edge{selectedTargets.length > 1 ? 's' : ''}
          </button>
        </div>
      )}
    </div>
  )
}

export default EdgeCreatorPanel

