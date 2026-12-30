import { memo, useMemo, type SyntheticEvent, useCallback } from 'react'
import { Position } from '@xyflow/react'
import { Wrench, AlertTriangle, Save, Clock, type LucideIcon } from 'lucide-react'
import clsx from 'clsx'
import useGraphStoreContext from '@/components/graph/state/useGraphStoreContext'
import DynamicHandle from './DynamicHandle'
import { NodeEntryMark, NodeOutputModeBadge } from './common/NodeMetaMarks'
import { validateNodeConfig, getValidationMessage } from '../../utils/nodeValidation'
import { getThemedToolIconStyle, isThemedToolIconUrl, ThemedToolIcon } from '../common/ThemedToolIcon'
import type { ResponseSegments } from '../../types/responseSegments'

/** Tool data from store */
interface Tool {
  name: string
  icon_url?: string
  [key: string]: unknown
}

/** Node data */
interface ToolNodeData {
  label?: string
  isEntry?: boolean
  isTerminal?: boolean
  tool_name?: string
  tool_icon?: string
  responseSegments?: ResponseSegments
  [key: string]: unknown
}

/** Store state slice */
interface StoreState {
  tools: Tool[]
  nodeStatuses: Record<string, string>
}

/** ToolNode props */
export interface ToolNodeProps {
  data: ToolNodeData
  selected?: boolean
  id: string
}

/** ToolIcon props */
interface ToolIconProps {
  iconUrl?: string
  fallbackIcon?: LucideIcon
  size?: number
}

const EMPTY_AWAIT_DEPENDENCIES: { nodeId: string; label: string }[] = []

/**
 * ToolIcon - UTCP 도구 아이콘 렌더링
 * 이모지 또는 URL 지원
 */
function ToolIcon({ iconUrl, fallbackIcon: FallbackIcon = Wrench, size = 20 }: ToolIconProps) {
  if (!iconUrl) {
    return <FallbackIcon size={size} className="text-node-tool-inline" />
  }

  if (isThemedToolIconUrl(iconUrl)) {
    return (
      <ThemedToolIcon
        iconUrl={iconUrl}
        className="text-node-tool-inline"
        style={{ width: size + 4, height: size + 4, ...getThemedToolIconStyle(iconUrl) }}
      />
    )
  }

  // 이모지인 경우 (짧고 URL이 아님)
  const isEmoji = iconUrl.length <= 4 && !iconUrl.startsWith('http')

  if (isEmoji) {
    return <span style={{ fontSize: size * 1.2, lineHeight: 1 }}>{iconUrl}</span>
  }

  // URL인 경우
  return (
    <img
      src={iconUrl}
      alt=""
      style={{ width: size + 4, height: size + 4 }}
      className="object-contain"
      onError={(e: SyntheticEvent<HTMLImageElement>) => {
        const target = e.target as HTMLImageElement
        target.style.display = 'none'
        const nextSibling = target.nextSibling as HTMLElement | null
        nextSibling?.classList.remove('hidden')
      }}
    />
  )
}

/**
 * ToolNode - Horizontal Design (Hybrid)
 * Matches LLMNode style for consistency
 *
 * 가로형 디자인:
 * - 상단: 도구 아이콘 + 이름 + 설명
 * - 우측: 상태 배지 (Session Save, Terminal)
 * - 하단 (옵션): Await 의존성 목록
 */
function ToolNode({ data, selected, id }: ToolNodeProps) {
  const { label, isEntry, isTerminal, tool_name, tool_icon, responseSegments } = data
  const tools = useGraphStoreContext((state) => (state as any).tools)
  const nodeStatus = useGraphStoreContext((state) => (state as any).nodeStatuses?.[id])
  const statusClass = nodeStatus ? `node-status--${nodeStatus}` : null

  // 필수 Settings 검증
  const validation = useMemo(() => validateNodeConfig('tool_node', data), [data])
  const validationMsg = getValidationMessage(validation.missingFields)

  const awaitDependencies = useGraphStoreContext(useCallback(
    (state) => (state as any).awaitDependencyMap?.[id] || EMPTY_AWAIT_DEPENDENCIES,
    [id]
  ))

  // Tool Info에서 아이콘 가져오기
  const toolData = useMemo(() => {
    if (!tool_name) return null
    return tools.find((t: Tool) => t.name === tool_name)
  }, [tool_name, tools])

  // 도구가 존재하지 않는 경우
  const toolNotFound = tool_name && tools.length > 0 && !toolData

  const iconUrl = tool_icon || toolData?.icon_url
  const displayName = label || tool_name || 'Tool'

  // 세션 Save(content) 여부
  const isPersist = (responseSegments?.content ?? responseSegments?.persist ?? false) === true

  // 도구가 존재하지 않을 때 에러 상태 표시
  if (toolNotFound) {
    return (
      <div
        className={clsx('tool-node-h tool-node-h--error', selected && 'tool-node-h--selected', statusClass)}
        title="Tool not found. Check the tool name or delete this node."
      >
        <DynamicHandle type="target" position={Position.Left} id="left" nodeId={id} className="tool-node-h-handle tool-node-h-handle--left" />
        <DynamicHandle type="target" position={Position.Top} id="top" nodeId={id} className="tool-node-h-handle tool-node-h-handle--top" />

        <div className="tool-node-h-warning" title="Tool Missing">
          <AlertTriangle size={12} />
        </div>

        <div className="tool-node-h-main">
          <div className="tool-node-h-icon opacity-40">
            <Wrench size={20} />
          </div>
          <div className="tool-node-h-content">
            <div className="tool-node-h-label text-status-error">{tool_name}</div>
            <div className="tool-node-h-desc">Tool Missing</div>
          </div>
        </div>

        <DynamicHandle type="source" position={Position.Right} id="right" nodeId={id} className="tool-node-h-handle tool-node-h-handle--right" />
        <DynamicHandle type="source" position={Position.Bottom} id="bottom" nodeId={id} className="tool-node-h-handle tool-node-h-handle--bottom" />
      </div>
    )
  }

  return (
    <div
      className={clsx(
        'tool-node-h',
        selected && 'tool-node-h--selected',
        isTerminal && 'tool-node-h--terminal',
        awaitDependencies.length > 0 && 'tool-node-h--expanded', // Await 목록이 있으면 확장됨
        statusClass
      )}
    >
      {/* Input 핸들 */}
      <DynamicHandle
        type="target"
        position={Position.Left}
        id="left"
        nodeId={id}
        className="tool-node-h-handle tool-node-h-handle--left"
      />
      <DynamicHandle
        type="target"
        position={Position.Top}
        id="top"
        nodeId={id}
        className="tool-node-h-handle tool-node-h-handle--top"
      />

      {/* Entry 인디케이터 */}
      <NodeEntryMark
        isEntry={isEntry}
        placement="corner-right"
        size="compact"
        className="tool-node-h-entry"
      />

      {/* 경고 배지 */}
      {!validation.isValid && (
        <div className="tool-node-h-warning" title={validationMsg || ''}>
          <AlertTriangle size={12} />
        </div>
      )}

      {/* 메인 행: 아이콘 + 콘텐츠 + 인디케이터 */}
      <div className="tool-node-h-main">
        {/* 아이콘 */}
        <div className="tool-node-h-icon">
          <ToolIcon iconUrl={iconUrl} />
        </div>

        {/* 콘텐츠 */}
        <div className="tool-node-h-content">
          <div className="tool-node-h-label">{displayName}</div>
          {/* <div className="tool-node-h-desc">Function Call</div> */}
        </div>

        {/* 인디케이터 (상태 배지들) */}
        <div className="tool-node-h-indicators">
          {/* Output Mode (Terminal vs IPC) */}
          <NodeOutputModeBadge
            isTerminal={isTerminal}
            showLabel={false}
            framed={false}
            className={clsx('tool-node-h-badge tool-node-h-badge--mode')}
            iconSize={10}
          />

          {/* Session Save Badge */}
          {isPersist && (
            <div
              className={clsx('tool-node-h-badge tool-node-h-badge--persist active')}
              title="Result Saved to Session History"
            >
              <Save size={10} />
            </div>
          )}
        </div>
      </div>

      {/* Await 의존성 목록 (확장형) */}
      {awaitDependencies.length > 0 && (
        <div className="tool-node-h-await-section">
          <div className="tool-node-h-await-header">
            <Clock size={10} />
            <span>Awaiting</span>
          </div>
          <div className="tool-node-h-await-list">
            {awaitDependencies.map((dep: { nodeId: string; label: string }) => (
              <div key={dep.nodeId} className="tool-node-h-await-item">
                <Clock size={10} className="text-teal-400" />
                <span className="tool-node-h-await-label">{dep.label}</span>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* 출력 핸들 */}
      <DynamicHandle
        type="source"
        position={Position.Right}
        id="right"
        nodeId={id}
        className="tool-node-h-handle tool-node-h-handle--right"
      />
      <DynamicHandle
        type="source"
        position={Position.Bottom}
        id="bottom"
        nodeId={id}
        className="tool-node-h-handle tool-node-h-handle--bottom"
      />
    </div>
  )
}

export default memo(ToolNode)

