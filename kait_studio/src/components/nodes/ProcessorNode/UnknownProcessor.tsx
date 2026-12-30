import { memo, useMemo, useState, useEffect } from 'react'
import { Position } from '@xyflow/react'
import { HelpCircle, AlertTriangle, Zap } from 'lucide-react'
import clsx from 'clsx'
import useGraphStoreContext from '@/components/graph/state/useGraphStoreContext'
import apiClient from '../../../api/client'
import DynamicHandle from '../DynamicHandle'
import { NodeEntryMark, NodeOutputModeBadge } from '../common/NodeMetaMarks'

/** Unknown processor node data */
interface UnknownProcessorData {
  label?: string
  isEntry?: boolean
  isTerminal?: boolean
  processorId?: string
  processorType?: string
}

/** Component props */
interface UnknownProcessorProps {
  data: UnknownProcessorData
  selected?: boolean
  id: string
}

/** Trigger type */
interface Trigger {
  config?: {
    start_node_id?: string
  }
}

/** Processor type */
interface Processor {
  processor_id: string
  name?: string
  processor_type?: string
}

/** Store state slice */
interface StoreState {
  triggers: Trigger[]
  processors: Processor[]
  nodeStatuses: Record<string, string>
}

/**
 * UnknownProcessor - 알 수 없는 타입의 프로세서 노드
 *
 * 디자인 컨셉: "Warning State" - 주의 필요
 * - 물음표 아이콘 + 점선 테두리
 * - 경고 색상 (옐로우)
 * - 타입 경고 메시지
 */
function UnknownProcessor({ data, selected, id }: UnknownProcessorProps) {
  const { label, isEntry, isTerminal, processorId, processorType } = data
  const triggers = useGraphStoreContext((state) => (state as any).triggers)
  const processors = useGraphStoreContext((state) => (state as any).processors)
  const nodeStatus = useGraphStoreContext((state) => (state as any).nodeStatuses[id])
  const statusClass = nodeStatus ? `node-status--${nodeStatus}` : null

  const [processorData, setProcessorData] = useState<Processor | null>(null)

  useEffect(() => {
    if (processorId) {
      const cached = processors.find((p: any) => p.processor_id === processorId)
      if (cached) {
        setProcessorData(cached)
      } else {
        apiClient
          .getProcessor(processorId)
          .then((data) => setProcessorData(data as Processor))
          .catch(console.error)
      }
    }
  }, [processorId, processors])

  const nodeTriggers = useMemo(() => {
    return triggers.filter((t: any) => t.config?.start_node_id === id)
  }, [triggers, id])

  const actualType = processorData?.processor_type || processorType || 'unknown'
  const displayName = processorData?.name || label || 'Unknown'

  return (
    <div
      className={clsx(
        'proc-unknown',
        selected && 'proc-unknown--selected',
        statusClass
      )}
    >
      <NodeEntryMark isEntry={isEntry} />

      {/* Input 핸들 - Top/Left */}
      <DynamicHandle type="target" position={Position.Top} nodeId={id} className="proc-unknown-handle" />
      <DynamicHandle type="target" position={Position.Left} id="left" nodeId={id} className="proc-unknown-handle" />

      {/* 상단 배지들 */}
      <div className="proc-unknown-badges">
        {nodeTriggers.length > 0 && (
          <span className="proc-badge proc-badge--trigger">
            <Zap size={10} />
            {nodeTriggers.length}
          </span>
        )}
      </div>

      {/* Output Mode 배지 (DB/IPC) */}
      <NodeOutputModeBadge
        isTerminal={isTerminal}
        showLabel={false}
        placement="corner-bottom-right"
        className={clsx('proc-output-mode', isTerminal ? 'terminal' : 'ipc')}
        iconSize={10}
      />

      {/* 헤더 */}
      <div className="proc-unknown-header">
        <AlertTriangle size={12} />
        <span>UNKNOWN</span>
      </div>

      {/* 물음표 아이콘 */}
      <div className="proc-unknown-icon">
        <HelpCircle size={28} />
      </div>

      {/* 이름 */}
      <div className="proc-unknown-name">{displayName}</div>

      {/* 타입 경고 */}
      <div className="proc-unknown-warning">
        <AlertTriangle size={10} />
        <span>Type: {actualType}</span>
      </div>

      {/* 출력 핸들 - Bottom/Right */}
      <DynamicHandle type="source" position={Position.Bottom} nodeId={id} className="proc-unknown-handle" />
      <DynamicHandle type="source" position={Position.Right} id="right" nodeId={id} className="proc-unknown-handle" />
    </div>
  )
}

export default memo(UnknownProcessor)

