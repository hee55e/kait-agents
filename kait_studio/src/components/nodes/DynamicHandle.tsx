import { useCallback, type MouseEvent, type CSSProperties, useMemo, memo } from 'react'
import { Handle, Position } from '@xyflow/react'
import clsx from 'clsx'
import { shallow } from 'zustand/shallow'
import useGraphStoreContext from '@/components/graph/state/useGraphStoreContext'

/** DynamicHandle props */
export interface DynamicHandleProps {
  type: 'source' | 'target'
  position: Position
  id?: string
  nodeId?: string
  className?: string
  style?: CSSProperties
  [key: string]: unknown
}

/**
 * DynamicHandle - 연결 수에 따라 시각적 피드백을 제공하는 핸들
 *
 * IMPORTANT: wrapper div 없이 Handle을 직접 반환해야 ReactFlow 위치 계산이 정상 작동함
 *
 * Features:
 * - 연결된 엣지 수를 카운트
 * - 2개 이상 연결 시 glow 효과
 * - 배지는 CSS data-attribute로 표시 (::after pseudo-element)
 * - 연결 모드: 클릭으로 엣지 Create
 *
 * Usage:
 * <DynamicHandle
 *   type="source"
 *   position={Position.Bottom}
 *   nodeId={id}  // 부모 노드에서 전달받은 id
 * />
 */
function DynamicHandle({
  type,
  position,
  id: handleId,
  nodeId,
  className,
  style,
  ...rest
}: DynamicHandleProps) {
  // 연결 모드 상태 - Optimized selectors to prevent re-renders on every store update
  const {
    isConnectionActive,
    connectionEdgeType,
    connectionSourceId,
    isSelectedTarget,
    startConnectionMode,
    selectConnectionTarget
  } = useGraphStoreContext(
    (state) => ({
      isConnectionActive: state.connectionMode.active,
      connectionEdgeType: state.connectionMode.edgeType,
      connectionSourceId: state.connectionMode.sourceNodeId,
      // Only re-render if THIS node's selection state changes
      isSelectedTarget: nodeId ? state.connectionMode.selectedTargets.includes(nodeId) : false,
      startConnectionMode: state.startConnectionMode,
      selectConnectionTarget: state.selectConnectionTarget,
    }),
    shallow
  )

  // PERFORMANCE FIX: Optimized selector to subscribe ONLY to the count, not the edges array.
  // Previously, subscribing to state.edges caused every handle to re-render on any edge update (drag, selection).
  // Now, re-renders only happen if the connection count for THIS handle actually changes.
  // PERFORMANCE FIX: Optimized selector with internal memoization
  // This memoized selector caches the result based on state.edges reference equality.
  // This prevents the O(E) loop from running on every store update (like node dragging)
  // unless the edges array actually changes.
  const connectionCountSelector = useMemo(() => {
    let lastEdges: any[] | null = null
    let lastCount = 0

    return (state: any) => {
      // If edges array ref hasn't changed, return cached count
      if (state.edges === lastEdges) {
        return lastCount
      }

      // Recalculate
      const edges = state.edges
      let count = 0

      // Manual loop for performance
      for (let i = 0; i < edges.length; i++) {
        const edge = edges[i]
        if (type === 'source') {
          if (edge.source === nodeId && (!handleId || edge.sourceHandle === handleId || (!edge.sourceHandle && !handleId))) {
            count++
          }
        } else {
          if (edge.target === nodeId && (!handleId || edge.targetHandle === handleId || (!edge.targetHandle && !handleId))) {
            count++
          }
        }
      }

      lastEdges = edges
      lastCount = count
      return count
    }
  }, [nodeId, handleId, type])

  const connectionCount = useGraphStoreContext(connectionCountSelector)

  const showBadge = connectionCount > 1

  // Position enum을 CSS 클래스명으로 변환
  const getPositionClass = (): string => {
    switch (position) {
      case Position.Top: return 'top'
      case Position.Bottom: return 'bottom'
      case Position.Left: return 'left'
      case Position.Right: return 'right'
      default: return 'bottom'
    }
  }

  // Source 핸들 클릭 → 연결 모드 시작
  const handleSourceClick = useCallback((e: MouseEvent<HTMLDivElement>) => {
    e.stopPropagation()
    e.preventDefault()

    // 이미 연결 모드면 무시
    if (isConnectionActive || !nodeId || !handleId) return

    const rect = e.currentTarget.getBoundingClientRect()
    const pos = {
      x: rect.left + rect.width / 2,
      y: rect.bottom,
      top: rect.top,
    }

    startConnectionMode(nodeId, handleId, pos)
  }, [nodeId, handleId, isConnectionActive, startConnectionMode])

  // Target 핸들 클릭 → 타겟 Select (연결 모드일 때만)
  const handleTargetClick = useCallback((e: MouseEvent<HTMLDivElement>) => {
    e.stopPropagation()
    e.preventDefault()

    // 연결 모드이고 엣지 타입이 Select된 경우에만
    if (!isConnectionActive || !connectionEdgeType) return

    selectConnectionTarget(nodeId || '')
  }, [nodeId, isConnectionActive, connectionEdgeType, selectConnectionTarget])

  // 연결 모드 상태
  const isInConnectionMode = isConnectionActive && connectionEdgeType
  const isSourceNode = connectionSourceId === nodeId
  const isValidTarget = isInConnectionMode && !isSourceNode

  // IMPORTANT: wrapper div 없이 Handle 직접 반환
  // ReactFlow가 Handle 위치를 올바르게 계산하려면 노드의 직접 자식이어야 함
  return (
    <Handle
      type={type}
      position={position}
      id={handleId}
      style={style}
      className={clsx(
        className,
        connectionCount > 0 && 'handle--connected',
        showBadge && 'handle--multi',
        showBadge && `handle--multi-${getPositionClass()}`,
        // 연결 모드 클래스
        type === 'source' && isSourceNode && 'connection-mode-source',
        type === 'target' && isValidTarget && 'connection-mode-target',
        isSelectedTarget && 'connection-mode-selected'
      )}
      data-connection-count={connectionCount > 1 ? connectionCount : undefined}
      title={connectionCount > 1 ? `${connectionCount} connections` : undefined}
      onClick={type === 'source' ? handleSourceClick : handleTargetClick}
      {...rest}
    />
  )
}

export default memo(DynamicHandle)
