import { memo, useMemo } from 'react'
import { Position } from '@xyflow/react'
import { GitMerge, ArrowDownToLine, AlertTriangle } from 'lucide-react'
import clsx from 'clsx'
import useGraphStoreContext from '@/components/graph/state/useGraphStoreContext'
import SchemaBasedHandles from '../SchemaBasedHandles'
import DynamicHandle from '../DynamicHandle'
import { NodeEntryMark, NodeOutputModeBadge } from '../common/NodeMetaMarks'
import { validateNodeConfig, getValidationMessage, type NodeData } from '../../../utils/nodeValidation'

/** Merge strategy type */
type MergeStrategy = 'dict' | 'list' | 'concat' | 'first' | 'custom'
type MergeMode = 'strategy' | 'append' | 'combine' | 'choose_branch'
type CombineBy = 'position' | 'fields' | 'all'

/** Merge node config */
interface MergeConfig {
  mode?: MergeMode
  merge_strategy?: MergeStrategy
  combine_by?: CombineBy
  branch_names?: string[]
  branch_count?: number
}

/** Merge node data */
interface MergeNodeData {
  label?: string
  config?: MergeConfig
  isEntry?: boolean
  isTerminal?: boolean
}

/** Component props */
interface MergeNodeProps {
  data: MergeNodeData
  selected?: boolean
  id: string
}



/**
 * MergeNode - 병렬 브랜치 동기화 노드
 *
 * 디자인 특징:
 * - Electric Cyan (#00F0FF) 액센트
 * - 수평 필 (Pill) 모양
 * - 동적 Input 핸들 (백엔드 스키마 기반)
 * - Merge 화살표 아이콘
 * - "Hub" 느낌의 레이아웃
 */
function MergeNode({ data, selected, id }: MergeNodeProps) {
  const { label, config, isEntry, isTerminal } = data
  const displayLabel = label || 'Merge'
  const nodeStatus = useGraphStoreContext((state) => (state as any).nodeStatuses[id])
  const statusClass = nodeStatus ? `node-status--${nodeStatus}` : null

  // 필수 Settings 검증 (merge_node는 기본값이 있어서 보통 유효함)
  const validation = useMemo(() => validateNodeConfig('merge_node', data as unknown as NodeData), [data])
  const validationMsg = getValidationMessage(validation.missingFields)

  const rawMode = config?.mode
  const mode: MergeMode = (
    rawMode === 'strategy' ||
    rawMode === 'append' ||
    rawMode === 'combine' ||
    rawMode === 'choose_branch'
  )
    ? rawMode
    : 'strategy'

  const rawStrategy = config?.merge_strategy
  const normalizedStrategy = (rawStrategy as string) === 'dict_merge' ? 'dict' : rawStrategy
  const strategy: MergeStrategy = (
    normalizedStrategy === 'dict' ||
    normalizedStrategy === 'list' ||
    normalizedStrategy === 'concat' ||
    normalizedStrategy === 'first' ||
    normalizedStrategy === 'custom'
  )
    ? normalizedStrategy
    : 'dict'

  const rawCombineBy = config?.combine_by
  const combineBy: CombineBy = (
    rawCombineBy === 'position' ||
    rawCombineBy === 'fields' ||
    rawCombineBy === 'all'
  )
    ? rawCombineBy
    : 'position'

  // 브랜치 카운트 (UI 표시용)
  const branchCount = config?.branch_names?.length || config?.branch_count || 2
  const actualBranchCount = Math.max(2, Math.min(10, branchCount))

  // 모드/전략에 따른 라벨
  const getModeLabel = (): string => {
    if (mode === 'append') return 'append'
    if (mode === 'choose_branch') return 'choose'
    if (mode === 'combine') {
      switch (combineBy) {
        case 'position': return 'cmb:pos'
        case 'fields': return 'cmb:key'
        case 'all': return 'cmb:all'
        default: return 'cmb'
      }
    }

    switch (strategy) {
      case 'dict': return '{...}'
      case 'list': return '[...]'
      case 'concat': return '+++'
      case 'first': return '1st'
      case 'custom': return 'fn'
      default: return strategy
    }
  }

  return (
    <div
      className={clsx(
        'merge-node-h',
        selected && 'merge-node-h--selected',
        statusClass
      )}
    >
      <NodeEntryMark isEntry={isEntry} />

      {/* 백엔드 스키마 기반 핸들 렌더링 - merge-node는 동적 Input 핸들을 가짐 */}
      <SchemaBasedHandles
        nodeId={id}
        nodeType="merge_node"
        config={config as Record<string, unknown>}
        handleClassName="merge-node-h-handle"
      />

      {/* 기본 출력 핸들 (Right/Bottom) - SchemaBasedHandles가 처리하지 않는 경우 명시적 Add */}
      {/* 보통 SchemaBasedHandles는 input만 처리하거나 정의된 것만 처리함. 
          MergeNode의 경우 output은 하나일 것임. 
          일단 안전하게 표준 위치에 출력 핸들 Add */}
      <DynamicHandle
        type="source"
        position={Position.Right}
        id="right"
        nodeId={id}
        className="merge-node-h-handle merge-node-h-handle--right"
      />
      <DynamicHandle
        type="source"
        position={Position.Bottom}
        nodeId={id}
        className="merge-node-h-handle merge-node-h-handle--bottom"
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
      <div className="merge-node-h-main">
        <div className="merge-node-h-icon">
          <GitMerge size={20} />
        </div>

        <div className="merge-node-h-content">
          <div className="merge-node-h-label">{displayLabel}</div>
          <div className="merge-node-h-desc">
            <span className="font-mono bg-black/10 px-1 rounded text-[10px]">{getModeLabel()}</span>
            <span className="mx-1 opacity-30">|</span>
            <ArrowDownToLine size={10} className="opacity-70" />
            <span>{actualBranchCount}</span>
          </div>
        </div>
        <NodeOutputModeBadge
          isTerminal={isTerminal}
          showLabel={false}
          className="ml-2 shrink-0"
          iconSize={10}
        />
      </div>
    </div>
  )
}

export default memo(MergeNode)
