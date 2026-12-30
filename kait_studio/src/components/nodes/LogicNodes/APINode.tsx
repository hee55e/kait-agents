import { memo, useMemo } from 'react'
import { Position } from '@xyflow/react'
import { Globe, Zap, ArrowRight, AlertTriangle } from 'lucide-react'
import clsx from 'clsx'
import useGraphStoreContext from '@/components/graph/state/useGraphStoreContext'
import DynamicHandle from '../DynamicHandle'
import { NodeEntryMark, NodeOutputModeBadge } from '../common/NodeMetaMarks'
import { validateNodeConfig, getValidationMessage } from '../../../utils/nodeValidation'
import type { NodeData } from '../../../utils/nodeValidation'

/** HTTP method type */
type HTTPMethod = 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE'

/** API node config */
interface APIConfig {
  method?: HTTPMethod
  url?: string
}

/** API node data */
interface APINodeData {
  label?: string
  config?: APIConfig
  isEntry?: boolean
  isTerminal?: boolean
}

/** Component props */
interface APINodeProps {
  data: APINodeData
  selected?: boolean
  id: string
}

/** Store state slice */
interface StoreState {
  nodeStatuses: Record<string, string>
}

/**
 * APINode - 경량 HTTP 요청 노드
 *
 * 디자인 특징:
 * - Network Blue (#2E93FA) 액센트
 * - 미니멀 디자인 (헤더 + 아이콘만)
 * - 글로브/번개 아이콘
 * - "Fast & Lightweight" 느낌
 * - 컴팩트 사이즈
 */
function APINode({ data, selected, id }: APINodeProps) {
  const { label, config, isEntry, isTerminal } = data
  const displayLabel = label || 'API'
  const nodeStatus = useGraphStoreContext((state) => (state as any).nodeStatuses[id])
  const statusClass = nodeStatus ? `node-status--${nodeStatus}` : null

  const method = config?.method || 'GET'
  const url = config?.url || ''

  // 필수 Settings 검증
  const validation = useMemo(() => validateNodeConfig('api_node', data as unknown as NodeData), [data])
  const validationMsg = getValidationMessage(validation.missingFields)

  // HTTP 메서드에 따른 색상 (텍스트 버전)
  const getMethodClass = (): string => {
    switch (method) {
      case 'GET': return 'text-blue-500'
      case 'POST': return 'text-green-500'
      case 'PUT': return 'text-orange-500'
      case 'DELETE': return 'text-red-500'
      default: return 'text-gray-500'
    }
  }

  // URL에서 도메인 추출
  const getDomain = (): string => {
    if (!url) return 'api.example.com'
    try {
      const urlObj = new URL(url.replace(/\$\{[^}]+\}/g, 'placeholder'))
      return urlObj.hostname
    } catch {
      return url.substring(0, 20) + '...'
    }
  }

  return (
    <div
      className={clsx(
        'api-node-h',
        selected && 'api-node-h--selected',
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
        className="api-node-h-handle api-node-h-handle--left"
      />
      <DynamicHandle
        type="target"
        position={Position.Top}
        id="top"
        nodeId={id}
        className="api-node-h-handle api-node-h-handle--top"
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
      <div className="api-node-h-main">
        <div className="api-node-h-icon">
          <Globe size={20} />
        </div>

        <div className="api-node-h-content">
          <div className="api-node-h-label">{displayLabel}</div>
          <div className="flex items-center gap-2 mt-0.5">
            <span className={clsx('text-[10px] font-bold uppercase', getMethodClass())}>
              {method}
            </span>
            <span className="text-[10px] text-gray-500 truncate max-w-[120px]">
              {getDomain()}
            </span>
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
        className="api-node-h-handle api-node-h-handle--right"
      />
      <DynamicHandle
        type="source"
        position={Position.Bottom}
        id="bottom"
        nodeId={id}
        className="api-node-h-handle api-node-h-handle--bottom"
      />
    </div>
  )
}

export default memo(APINode)

