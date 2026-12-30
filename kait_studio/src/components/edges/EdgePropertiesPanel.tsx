import { useState, useEffect, type CSSProperties } from 'react'
import { ArrowRight, Trash2 } from 'lucide-react'
import clsx from 'clsx'
import useGraphStoreContext from '@/components/graph/state/useGraphStoreContext'
import { useEdgeTypes } from '../../hooks'
import type { EdgeTypeInfo as EdgeTypeMeta } from '../../api/client'

// 분리된 컴포넌트들
import { PropertySection, PropertyField } from './common'
import ConditionalEdgeConfig from './ConditionalEdgeConfig'
import SelectiveEdgeConfig from './SelectiveEdgeConfig'
import ParallelEdgeConfig from './ParallelEdgeConfig'
import CyclicEdgeConfig from './CyclicEdgeConfig'
import EdgeConfigFieldsPanel from './EdgeConfigFieldsPanel'
import { resolveEdgeIcon } from './edgeIcons'
import { resolveEdgeTypeColor } from '../../utils/edgeTypeUtils'

/** Node data */
interface NodeData {
  label?: string
  [key: string]: unknown
}

/** Graph node */
export interface GraphNode {
  id: string
  data?: NodeData
  [key: string]: unknown
}

/** Edge data */
export interface EdgeData {
  edgeType?: string
  [key: string]: unknown
}

/** Graph edge */
export interface GraphEdge {
  id: string
  source: string
  target: string
  data?: EdgeData
}

/** Store state slice */
interface StoreState {
  selectedEdge: GraphEdge | null
  updateEdge: (edgeId: string, updates: Partial<EdgeData>) => void
  changeEdgeType: (edgeId: string, newType: string) => void
  nodes: GraphNode[]
  removeEdge: (edgeId: string) => void
  setSelectedEdge: (edge: GraphEdge | null) => void
}

/**
 * Edge Properties Panel
 *
 * 엣지 타입별 Settings 패널
 */
function EdgePropertiesPanel() {
  const { selectedEdge, updateEdge, changeEdgeType, nodes, removeEdge, setSelectedEdge } = useGraphStoreContext((state) => state) as any
  const { edgeTypes, getEdgeType } = useEdgeTypes()
  const [localData, setLocalData] = useState<EdgeData>({})
  const [expandedSections, setExpandedSections] = useState<Record<string, boolean>>({ basic: true })

  // Select된 엣지 변경 시 로컬 데이터 Reset
  useEffect(() => {
    if (selectedEdge) {
      setLocalData(selectedEdge.data || {})
    }
  }, [selectedEdge?.id])

  if (!selectedEdge) {
    return (
      <div className="h-full flex items-center justify-center text-ide-muted text-sm p-6">
        <div className="text-center">
          <ArrowRight size={32} className="mx-auto mb-3" />
          <p>Select an edge to edit</p>
        </div>
      </div>
    )
  }

  const edgeType = (localData.edgeType as string) || 'linear'
  const typeInfo = getEdgeType(edgeType) as EdgeTypeMeta | undefined
  const TypeIcon = resolveEdgeIcon(typeInfo?.icon)
  const edgeColor = resolveEdgeTypeColor(typeInfo?.type_name || edgeType)

  const handleChange = (updates: Partial<EdgeData>) => {
    const newData = { ...localData, ...updates }
    setLocalData(newData)
    updateEdge(selectedEdge.id, updates)
  }

  const handleTypeChange = (newType: string) => {
    setLocalData({ ...localData, edgeType: newType })
    changeEdgeType(selectedEdge.id, newType)
  }

  const handleDelete = () => {
    removeEdge(selectedEdge.id)
    setSelectedEdge(null)
  }

  const toggleSection = (section: string) => {
    setExpandedSections((prev) => ({
      ...prev,
      [section]: !prev[section],
    }))
  }

  // 소스/타겟 노드 Info
  const sourceNode = nodes.find((n: any) => n.id === selectedEdge.source)
  const targetNode = nodes.find((n: any) => n.id === selectedEdge.target)

  return (
    <div className="h-full flex flex-col bg-ide-sidebar text-ide-text">
      {/* 헤더 */}
      <div className="panel-header">
        <div className="panel-title">
          <TypeIcon size={16} style={{ color: edgeColor }} />
          Edge Properties
        </div>
        <button
          onClick={handleDelete}
          className="btn-icon !p-1.5 hover:!bg-ide-error/20 hover:!text-ide-error"
          title="Delete Edge"
        >
          <Trash2 size={14} />
        </button>
      </div>

      {/* 스크롤 영역 */}
      <div className="flex-1 overflow-y-auto scrollbar-thin">
        {/* 기본 Info */}
        <PropertySection
          title="Basic Info"
          expanded={expandedSections.basic}
          onToggle={() => toggleSection('basic')}
        >
          <div className="space-y-3">
            {/* 연결 Info */}
            <div className="p-2 bg-ide-bg rounded border border-ide-border">
              <div className="text-xs text-ide-muted mb-1">Connection</div>
              <div className="flex items-center gap-2 text-xs">
                <span className="px-2 py-0.5 bg-ide-panel rounded">
                  {sourceNode?.data?.label || selectedEdge.source}
                </span>
                <ArrowRight size={12} className="text-ide-muted" />
                <span className="px-2 py-0.5 bg-ide-panel rounded">
                  {targetNode?.data?.label || selectedEdge.target}
                </span>
              </div>
            </div>

            {/* 엣지 타입 Select */}
            <PropertyField label="Edge Type">
              <div className="grid grid-cols-2 gap-1">
                {edgeTypes.map((edgeMeta) => {
                  const isSelected = edgeType === edgeMeta.type_name
                  const Icon = resolveEdgeIcon(edgeMeta.icon)
                  const swatchColor = resolveEdgeTypeColor(edgeMeta)
                  return (
                    <button
                      key={edgeMeta.type_name}
                      onClick={() => handleTypeChange(edgeMeta.type_name)}
                      className={clsx(
                        'edge-type-card flex items-center gap-1.5 px-2 py-1.5 rounded text-xs border transition-colors',
                        isSelected
                          ? 'edge-type-selected'
                          : 'bg-ide-panel border-ide-border text-ide-muted hover:bg-ide-border'
                      )}
                      style={{ '--edge-type-color': swatchColor } as CSSProperties}
                    >
                      <Icon size={12} style={{ color: swatchColor }} />
                      <span>{edgeMeta.display_name || edgeMeta.type_name}</span>
                    </button>
                  )
                })}
              </div>
            </PropertyField>

            {/* 타입 설명 */}
            <div className="text-3xs text-ide-muted">{typeInfo?.description || 'No description provided.'}</div>
          </div>
        </PropertySection>

        {/* 타입별 Settings */}
        {edgeType === 'conditional' && (
          <ConditionalEdgeConfig edgeData={localData} onChange={handleChange} nodes={nodes} />
        )}
        {edgeType === 'selective' && (
          <SelectiveEdgeConfig edgeData={localData} onChange={handleChange} nodes={nodes} />
        )}
        {edgeType === 'parallel' && (
          <ParallelEdgeConfig edgeData={localData} onChange={handleChange} nodes={nodes} />
        )}
        {edgeType === 'cyclic' && (
          <CyclicEdgeConfig edgeData={localData} onChange={handleChange} nodes={nodes} />
        )}

        {/* 타입별 Settings (manifest 기반) */}
        {typeInfo && !['conditional', 'selective', 'parallel', 'cyclic'].includes(edgeType) && (
          <EdgeConfigFieldsPanel edgeType={typeInfo} edgeData={localData} onChange={handleChange} />
        )}

        {/* Settings 없음 안내 */}
        {(!typeInfo || (typeInfo.config_fields?.length ?? 0) === 0) &&
          !['conditional', 'selective', 'parallel', 'cyclic'].includes(edgeType) && (
            <div className="px-3 py-4 text-xs text-ide-muted text-center">
              No additional settings for this edge type.
            </div>
          )}
      </div>
    </div>
  )
}

export default EdgePropertiesPanel
