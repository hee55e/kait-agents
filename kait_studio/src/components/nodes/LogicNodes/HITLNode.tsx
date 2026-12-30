import { memo, useMemo, type ReactNode } from 'react'
import { Position } from '@xyflow/react'
import { Hand, Pause, CheckCircle, AlertTriangle } from 'lucide-react'
import clsx from 'clsx'
import useGraphStoreContext from '@/components/graph/state/useGraphStoreContext'
import DynamicHandle from '../DynamicHandle'
import { NodeEntryMark, NodeOutputModeBadge } from '../common/NodeMetaMarks'
import { validateNodeConfig, getValidationMessage } from '../../../utils/nodeValidation'
import type { NodeData } from '../../../utils/nodeValidation'

/** HITL input type */
type HITLInputType = 'approval' | 'text' | 'choice'

/** HITL node config */
interface HITLConfig {
  input_type?: HITLInputType
  prompt?: string
}

/** HITL node data */
interface HITLNodeData {
  label?: string
  config?: HITLConfig
  isWaiting?: boolean
  isEntry?: boolean
  isTerminal?: boolean
}

/** Component props */
interface HITLNodeProps {
  data: HITLNodeData
  selected?: boolean
  id: string
}



/**
 * HITLNode - Human-in-the-Loop 체크포인트 노드
 *
 * 디자인 특징:
 * - Alert Amber (#FFB020) 액센트
 * - 팔각형 느낌의 둥근 사각형
 * - 두꺼운 테두리
 * - Waiting일 때 펄싱 글로우 애니메이션
 * - 손/일시정지 아이콘
 */
function HITLNode({ data, selected, id }: HITLNodeProps) {
  const { label, config, isWaiting, isEntry, isTerminal } = data
  const displayLabel = label || 'Human Approval'
  const nodeStatus = useGraphStoreContext((state) => (state as any).nodeStatuses[id])
  const statusClass = nodeStatus ? `node-status--${nodeStatus}` : null

  // 필수 Settings 검증
  const validation = useMemo(() => validateNodeConfig('hitl_node', data as unknown as NodeData), [data])
  const validationMsg = getValidationMessage(validation.missingFields)

  const inputType = config?.input_type || 'approval'
  const prompt = config?.prompt || 'Do you want to continue?'

  // Input 타입에 따른 아이콘
  const getInputTypeIcon = (): ReactNode => {
    switch (inputType) {
      case 'approval': return <CheckCircle size={10} />
      case 'text': return <span className="text-[10px] font-mono">Aa</span>
      case 'choice': return <span className="text-[10px]">▼</span>
      default: return <Hand size={10} />
    }
  }

  return (
    <div
      className={clsx(
        'hitl-node-h',
        selected && 'hitl-node-h--selected',
        isWaiting && 'hitl-node-h--waiting',
        statusClass
      )}
    >
      <NodeEntryMark isEntry={isEntry} />

      {/* Input 핸들 */}
      <DynamicHandle
        type="target"
        position={Position.Left}
        nodeId={id}
        className="hitl-node-h-handle hitl-node-h-handle--left"
      />
      <DynamicHandle
        type="target"
        position={Position.Top}
        nodeId={id}
        className="hitl-node-h-handle hitl-node-h-handle--top"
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
      <div className="hitl-node-h-main">
        <div className="hitl-node-h-icon">
          {isWaiting ? <Pause size={20} className="animate-pulse" /> : <Hand size={20} />}
        </div>

        <div className="hitl-node-h-content">
          <div className="hitl-node-h-label">{displayLabel}</div>
          <div className="hitl-node-h-status flex items-center gap-2">
            <span className="flex items-center gap-1 opacity-70">
              {getInputTypeIcon()}
              <span className="capitalize">{inputType}</span>
            </span>
            {isWaiting && (
              <span className="text-orange-400 font-bold text-[10px] animate-pulse">
                WAITING
              </span>
            )}
          </div>
        </div>
        <NodeOutputModeBadge
          isTerminal={isTerminal}
          showLabel={false}
          className="ml-2 shrink-0"
          iconSize={10}
        />
      </div>

      {/* 출력 핸들 - Approve (Bottom) / Reject (Right) */}
      <DynamicHandle
        type="source"
        position={Position.Bottom}
        id="approve"
        nodeId={id}
        className="hitl-node-h-handle hitl-node-h-handle--bottom bg-green-500 border-green-700"
        title="Approve / Continue"
      />
      <DynamicHandle
        type="source"
        position={Position.Right}
        id="reject"
        nodeId={id}
        className="hitl-node-h-handle hitl-node-h-handle--right bg-red-500 border-red-700"
        title="Reject / Alternate"
      />
    </div>
  )
}

export default memo(HITLNode)
