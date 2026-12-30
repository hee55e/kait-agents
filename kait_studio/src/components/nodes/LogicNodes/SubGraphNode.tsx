import { memo, useMemo } from 'react'
import { Position } from '@xyflow/react'
import { Layers, FolderOpen, ExternalLink, Box, AlertTriangle } from 'lucide-react'
import clsx from 'clsx'
import useGraphStoreContext from '@/components/graph/state/useGraphStoreContext'
import DynamicHandle from '../DynamicHandle'
import { NodeEntryMark, NodeOutputModeBadge } from '../common/NodeMetaMarks'
import { validateNodeConfig, getValidationMessage } from '../../../utils/nodeValidation'
import type { NodeData } from '../../../utils/nodeValidation'

/** SubGraph node config */
interface SubGraphConfig {
  target_pipeline_id?: string
  ai_instance_id?: string
  max_depth?: number
}

/** SubGraph node data */
interface SubGraphNodeData {
  label?: string
  config?: SubGraphConfig
  isEntry?: boolean
  isTerminal?: boolean
}

/** Component props */
interface SubGraphNodeProps {
  data: SubGraphNodeData
  selected?: boolean
  id: string
}

/** Store state slice */
interface StoreState {
  nodeStatuses: Record<string, string>
}

/**
 * SubGraphNode - 하위 파이프라인 실행 노드
 *
 * 디자인 특징:
 * - Royal Gold (#FFD700) 액센트
 * - 스택 카드 효과 (CSS box-shadow)
 * - 레이어/폴더 아이콘
 * - "더 많은 것이 안에 있다" 느낌
 * - External Link 아이콘
 */
function SubGraphNode({ data, selected, id }: SubGraphNodeProps) {
  const { label, config, isEntry, isTerminal } = data
  const displayLabel = label || 'Sub-Graph'
  const nodeStatus = useGraphStoreContext((state) => (state as any).nodeStatuses[id])
  const statusClass = nodeStatus ? `node-status--${nodeStatus}` : null

  // 필수 Settings 검증
  const validation = useMemo(() => validateNodeConfig('subgraph_node', data as unknown as NodeData), [data])
  const validationMsg = getValidationMessage(validation.missingFields)

  const targetPipelineId = config?.target_pipeline_id || config?.ai_instance_id
  const maxDepth = config?.max_depth || 3

  // 파이프라인 ID에서 짧은 이름 추출
  const getPipelineName = (): string => {
    if (!targetPipelineId) return 'Select Pipeline'
    // UUID의 처음 8자만 표시
    return targetPipelineId.substring(0, 8) + '...'
  }

  return (
    <div
      className={clsx(
        'subgraph-node-h',
        selected && 'subgraph-node-h--selected',
        statusClass
      )}
    >
      <NodeEntryMark isEntry={isEntry} />

      {/* Input 핸들 */}
      <DynamicHandle
        type="target"
        position={Position.Left}
        id="left"
        nodeId={id}
        className="subgraph-node-h-handle subgraph-node-h-handle--left"
      />
      <DynamicHandle
        type="target"
        position={Position.Top}
        nodeId={id}
        className="subgraph-node-h-handle subgraph-node-h-handle--top"
      />

      {/* 경고 배지 */}
      {!validation.isValid && (
        <div
          className="absolute -top-2 -right-2 z-10 bg-status-warning text-black p-1 rounded-full"
          title={validationMsg ?? undefined}
        >
          <AlertTriangle size={12} />
        </div>
      )}

      {/* 메인 행 */}
      <div className="subgraph-node-h-main">
        <div className="subgraph-node-h-icon">
          <Layers size={20} />
        </div>

        <div className="subgraph-node-h-content">
          <div className="subgraph-node-h-label flex items-center gap-1">
            {displayLabel}
            <ExternalLink size={10} className="text-orange-400 opacity-60 ml-auto" />
          </div>
          <div className="subgraph-node-h-desc">
            <FolderOpen size={10} className="opacity-70" />
            <span className="truncate max-w-[100px]">{getPipelineName()}</span>
            <span className="mx-1 opacity-30">|</span>
            <Box size={10} className="opacity-70" />
            <span>Depth: {maxDepth}</span>
          </div>
        </div>
        <NodeOutputModeBadge
          isTerminal={isTerminal}
          showLabel={false}
          className="ml-2 shrink-0"
          iconSize={10}
        />
      </div>

      {/* 출력 핸들 */}
      <DynamicHandle
        type="source"
        position={Position.Right}
        id="right"
        nodeId={id}
        className="subgraph-node-h-handle subgraph-node-h-handle--right"
      />
      <DynamicHandle
        type="source"
        position={Position.Bottom}
        nodeId={id}
        className="subgraph-node-h-handle subgraph-node-h-handle--bottom"
      />
    </div>
  )
}

export default memo(SubGraphNode)

