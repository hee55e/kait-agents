import { memo, useMemo } from 'react'
import { Position } from '@xyflow/react'
import { Terminal, Code2, AlertTriangle } from 'lucide-react'
import clsx from 'clsx'
import useGraphStoreContext from '@/components/graph/state/useGraphStoreContext'
import DynamicHandle from '../DynamicHandle'
import { NodeEntryMark, NodeOutputModeBadge } from '../common/NodeMetaMarks'
import { validateNodeConfig, getValidationMessage } from '../../../utils/nodeValidation'
import type { NodeData } from '../../../utils/nodeValidation'

/** Script node config */
interface ScriptConfig {
  code?: string
}

/** Script node data */
interface ScriptNodeData {
  label?: string
  config?: ScriptConfig
  isEntry?: boolean
  isTerminal?: boolean
}

/** Component props */
interface ScriptNodeProps {
  data: ScriptNodeData
  selected?: boolean
  id: string
}



/**
 * ScriptNode - 터미널/코드 블록 스타일 노드
 *
 * 디자인 특징:
 * - 매트 블랙 배경 (VS Code 스타일)
 * - Matrix Green (#00FF94) 액센트
 * - 날카로운 모서리 (radius 4px)
 * - 모노스페이스 폰트
 * - 터미널 프롬프트 아이콘
 * - DynamicHandle: 2개 이상 연결 시 카운트 배지 표시
 */
function ScriptNode({ data, selected, id }: ScriptNodeProps) {
  const { label, config, isEntry, isTerminal } = data
  const displayLabel = label || 'Script'
  const nodeStatus = useGraphStoreContext((state) => (state as any).nodeStatuses[id])
  const statusClass = nodeStatus ? `node-status--${nodeStatus}` : null

  // 필수 Settings 검증
  const validation = useMemo(() => validateNodeConfig('script_node', data as unknown as NodeData), [data])
  const validationMsg = getValidationMessage(validation.missingFields)

  // 코드 미리보기 (첫 줄만)
  const codePreview = config?.code
    ? config.code.split('\n')[0].substring(0, 30) + '...'
    : 'def execute(input, ctx):'

  return (
    <div
      className={clsx(
        'script-node-h',
        selected && 'script-node-h--selected',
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
        className="script-node-h-handle script-node-h-handle--left"
      />
      <DynamicHandle
        type="target"
        position={Position.Top}
        id="top"
        nodeId={id}
        className="script-node-h-handle script-node-h-handle--top"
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
      <div className="script-node-h-main">
        <div className="script-node-h-icon">
          <Terminal size={20} />
        </div>

        <div className="script-node-h-content">
          <div className="script-node-h-label">{displayLabel}</div>
          <div className="script-node-h-desc">
            <Code2 size={10} className="inline mr-1" />
            {codePreview}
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
        className="script-node-h-handle script-node-h-handle--right"
      />
      <DynamicHandle
        type="source"
        position={Position.Bottom}
        id="bottom"
        nodeId={id}
        className="script-node-h-handle script-node-h-handle--bottom"
      />
    </div>
  )
}

export default memo(ScriptNode)
