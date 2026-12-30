import { Handle, Position } from '@xyflow/react'
import { Radio, Clock, Webhook, Zap, type LucideIcon } from 'lucide-react'
import clsx from 'clsx'
import DynamicHandle from './DynamicHandle'
import { NodeEntryMark, NodeOutputModeBadge } from './common/NodeMetaMarks'
import type { ReactNode, ComponentType } from 'react'

/** Accent color type */
export type AccentColor = 'purple' | 'green' | 'blue' | 'cyan' | 'orange' | 'amber' | 'gray'

/** Node type */
export type NodeType = 'processor' | 'llm' | 'tool' | 'default'

/** Trigger type */
export type TriggerType = 'schedule' | 'webhook' | 'event_bus' | string

/** Trigger */
export interface Trigger {
  type: TriggerType
  [key: string]: unknown
}

/** BaseNode props */
export interface BaseNodeProps {
  children: ReactNode
  selected?: boolean
  accentColor?: AccentColor
  nodeType?: NodeType
  nodeId?: string  // 연결 수 표시를 위해 노드 ID 전달
  className?: string
}

/** NodeHeader props */
export interface NodeHeaderProps {
  icon?: LucideIcon
  badge?: ReactNode
  badgeClass?: string
  accentColor?: AccentColor
  nodeType?: NodeType
  isEntry?: boolean
  triggers?: Trigger[]
  customIcon?: ReactNode
}

/** NodeBody props */
export interface NodeBodyProps {
  children: ReactNode
  className?: string
  compact?: boolean
}

/** NodeLabel props */
export interface NodeLabelProps {
  children: ReactNode
}

/** NodeInfo props */
export interface NodeInfoProps {
  icon?: LucideIcon
  children: ReactNode
  className?: string
}

/** NodeFooter props */
export interface NodeFooterProps {
  isTerminal?: boolean
}

/**
 * BaseNode - 모든 노드의 공통 레이아웃
 *
 * Performance Optimized Design:
 * - 불투명 배경 (no backdrop-filter)
 * - 작고 선명한 그림자
 * - CSS 변수 사용 (테마 호환)
 *
 * nodeType에 따른 시각적 차별화:
 * - processor: 무겁고 안정적 (Deep Slate)
 * - llm: 창의적 (Purple → Blue 그라디언트)
 * - tool: 기능적, 컴팩트 (Amber/Teal)
 *
 * 연결 수 표시:
 * - nodeId가 전달되면 DynamicHandle 사용하여 연결 수 배지 표시
 * - nodeId가 없으면 기존 Handle 사용
 */
export function BaseNode({
  children,
  selected,
  accentColor = 'purple',
  nodeType = 'default',
  nodeId,
  className,
}: BaseNodeProps) {
  // nodeId가 있으면 DynamicHandle 사용 (연결 수 배지 표시)
  const HandleComponent: ComponentType<{
    type: 'source' | 'target'
    position: Position
    id?: string
    nodeId?: string
    className?: string
  }> = nodeId ? DynamicHandle : Handle

  return (
    <div
      className={clsx(
        'base-node',
        `base-node--${nodeType}`,
        selected && 'base-node--selected',
        `accent-${accentColor}`,
        className
      )}
    >
      {/* Input 핸들 */}
      <HandleComponent
        type="target"
        position={Position.Top}
        nodeId={nodeId}
        className="node-handle node-handle--target"
      />
      <HandleComponent
        type="target"
        position={Position.Left}
        id="left"
        nodeId={nodeId}
        className="node-handle node-handle--target"
      />

      {children}

      {/* 출력 핸들 */}
      <HandleComponent
        type="source"
        position={Position.Bottom}
        nodeId={nodeId}
        className="node-handle node-handle--source"
      />
      <HandleComponent
        type="source"
        position={Position.Right}
        id="right"
        nodeId={nodeId}
        className="node-handle node-handle--source"
      />
    </div>
  )
}

/**
 * NodeHeader - 노드 헤더 with 왼쪽 인디케이터 바
 *
 * nodeType에 따른 헤더 스타일:
 * - processor: 단색 헤더 (Deep Slate)
 * - llm: 그라디언트 헤더 (Purple → Blue)
 * - tool: 포인트 컬러 헤더 (Amber)
 */
export function NodeHeader({
  icon: Icon,
  badge,
  badgeClass = 'badge-gray',
  accentColor = 'purple',
  nodeType = 'default',
  isEntry,
  triggers = [],
  customIcon = null,
}: NodeHeaderProps) {
  const getTriggerIcon = (type: TriggerType): LucideIcon => {
    switch (type) {
      case 'schedule': return Clock
      case 'webhook': return Webhook
      case 'event_bus': return Radio
      default: return Zap
    }
  }

  return (
    <div className={clsx('node-header', `node-header--${nodeType}`)}>
      {/* 왼쪽 인디케이터 바 */}
      <div className={clsx('node-indicator', `node-indicator--${accentColor}`)} />

      <div className="flex items-center gap-2.5 pl-2">
        <div className={clsx('node-icon-wrap', `node-icon-wrap--${accentColor}`)}>
          {customIcon || (Icon && <Icon size={14} className={`node-icon--${accentColor}`} />)}
        </div>
        <span className={badgeClass}>{badge}</span>
      </div>

      <div className="flex items-center gap-1.5">
        {/* 트리거 배지 - Outlined 스타일 (절제된) */}
        {triggers.length > 0 && (
          <div className="flex items-center gap-1">
            {triggers.slice(0, 2).map((trigger, idx) => {
              const TriggerIcon = getTriggerIcon(trigger.type)
              return (
                <span key={idx} className="trigger-badge">
                  <TriggerIcon size={11} />
                </span>
              )
            })}
            {triggers.length > 2 && (
              <span className="trigger-badge-count">
                +{triggers.length - 2}
              </span>
            )}
          </div>
        )}
        {/* Entry 배지 - Outlined 스타일 */}
        {isEntry && (
          <NodeEntryMark
            isEntry={isEntry}
            placement="inline"
            size="inline"
            className="!border-0 !shadow-none"
            title="Entry"
          />
        )}
      </div>
    </div>
  )
}

/**
 * NodeBody - 노드 바디 (라벨 + 커스텀 내용)
 */
export function NodeBody({ children, className, compact = false }: NodeBodyProps) {
  return (
    <div className={clsx('node-body', compact && 'node-body--compact', className)}>
      {children}
    </div>
  )
}

/**
 * NodeLabel - 노드 라벨
 */
export function NodeLabel({ children }: NodeLabelProps) {
  return (
    <div className="node-label">
      {children}
    </div>
  )
}

/**
 * NodeInfo - 노드 Info 라인 (아이콘 + 텍스트)
 */
export function NodeInfo({ icon: Icon, children, className }: NodeInfoProps) {
  return (
    <div className={clsx('node-info', className)}>
      {Icon && <Icon size={10} />}
      <span className="truncate">{children}</span>
    </div>
  )
}

/**
 * NodeFooter - 노드 푸터 (Terminal/IPC 배지)
 */
export function NodeFooter({ isTerminal }: NodeFooterProps) {
  return (
    <div className="node-footer">
      <NodeOutputModeBadge
        isTerminal={isTerminal}
        terminalLabel="Terminal"
        ipcLabel="IPC"
      />
    </div>
  )
}

export default BaseNode

