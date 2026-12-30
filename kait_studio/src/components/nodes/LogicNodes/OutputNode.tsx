import { memo } from 'react'
import { Position } from '@xyflow/react'
import { Flag } from 'lucide-react'
import clsx from 'clsx'
import useGraphStoreContext from '@/components/graph/state/useGraphStoreContext'
import DynamicHandle from '../DynamicHandle'
import { NodeEntryMark, NodeOutputModeBadge } from '../common/NodeMetaMarks'

/** Output node data */
interface OutputNodeData {
  label?: string
  isEntry?: boolean
  isTerminal?: boolean
}

/** Component props */
interface OutputNodeProps {
  data: OutputNodeData
  selected?: boolean
  id: string
}

/**
 * OutputNode - 명시적 종료 지점 표시 노드
 *
 * 디자인: Gold/Amber 계열, Flag 아이콘
 */
function OutputNode({ data, selected, id }: OutputNodeProps) {
  const { label, isEntry, isTerminal } = data
  const nodeStatus = useGraphStoreContext((state) => (state as any).nodeStatuses[id])
  const statusClass = nodeStatus ? `node-status--${nodeStatus}` : null
  const displayLabel = label || 'Output'

  return (
    <div
      className={clsx(
        'output-node-h',
        selected && 'output-node-h--selected',
        statusClass
      )}
    >
      <NodeEntryMark isEntry={isEntry} />

      {/* Input 핸들 - 모든 방향에서 수신 가능 */}
      <DynamicHandle
        type="target"
        position={Position.Left}
        nodeId={id}
        className="output-node-h-handle output-node-h-handle--left"
      />
      <DynamicHandle
        type="target"
        position={Position.Top}
        nodeId={id}
        className="output-node-h-handle output-node-h-handle--top"
      />
      <DynamicHandle
        type="target"
        position={Position.Right}
        id="right"
        nodeId={id}
        className="output-node-h-handle output-node-h-handle--right"
      />
      <DynamicHandle
        type="target"
        position={Position.Bottom}
        id="bottom"
        nodeId={id}
        className="output-node-h-handle output-node-h-handle--bottom"
      />

      {/* 메인 행 */}
      <div className="output-node-h-main">
        <div className="output-node-h-icon">
          <Flag size={20} />
        </div>

        <div className="output-node-h-content">
          <div className="output-node-h-label text-center">{displayLabel}</div>
          <div className="output-node-h-desc text-center opacity-70">
            Pipeline End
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

export default memo(OutputNode)

