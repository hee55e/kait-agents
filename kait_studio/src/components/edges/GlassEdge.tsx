import { memo, useCallback, useMemo } from 'react'
import {
  BaseEdge,
  EdgeLabelRenderer,
  getBezierPath,
  getSmoothStepPath,
  type EdgeProps,
} from '@xyflow/react'
import useGraphStoreContext from '@/components/graph/state/useGraphStoreContext'
import { buildEdgeKey } from '../../stores/graphStore'

/**
 * GlassEdge - Backdrop-blur 지원하는 Glass Chip 스타일 엣지
 *
 * foreignObject를 사용하여 CSS backdrop-filter를 Apply
 * SVG rect 대신 HTML div로 라벨 배경 구현
 */
function GlassEdge({
  id,
  source,
  target,
  sourceX,
  sourceY,
  targetX,
  targetY,
  sourcePosition,
  targetPosition,
  label,
  labelStyle,
  style,
  markerEnd,
  data,
  selected,
}: EdgeProps) {
  // Optimization: Subscribe to active state individually with memoized selector
  const isActiveSelector = useCallback((state: any) => state.activeEdges.has(buildEdgeKey(source, target)), [source, target])
  const isActive = useGraphStoreContext(isActiveSelector)

  // 엣지 타입에 따른 Path 계산 (Memoized to avoid recalc on every render if props don't change)
  const { edgePath, labelX, labelY } = useMemo(() => {
    const edgeType = data?.edgeType || 'linear'
    const renderStyle = data?.renderStyle as 'bezier' | 'smoothstep' | undefined
    const useSmoothStep = renderStyle ? renderStyle === 'smoothstep' : (edgeType === 'linear' || edgeType === 'error')

    let path = '', x = 0, y = 0
    if (useSmoothStep) {
      [path, x, y] = getSmoothStepPath({
        sourceX, sourceY, sourcePosition,
        targetX, targetY, targetPosition,
        borderRadius: renderStyle === 'smoothstep' ? 0 : 8,
      })
    } else {
      [path, x, y] = getBezierPath({
        sourceX, sourceY, sourcePosition,
        targetX, targetY, targetPosition,
        curvature: 0.25,
      })
    }
    return { edgePath: path, labelX: x, labelY: y }
  }, [sourceX, sourceY, sourcePosition, targetX, targetY, targetPosition, data?.edgeType, data?.renderStyle])

  const activeClass = isActive ? 'edge--active' : ''
  const edgeType = data?.edgeType || 'linear'

  const edgeLines = (
    <>
      <BaseEdge
        id={id}
        path={edgePath}
        style={style}
        markerEnd={markerEnd}
      />
      {isActive ? (
        <BaseEdge
          id={`${id}__activity`}
          path={edgePath}
          style={style}
          className="edge-activity-pulse"
        />
      ) : null}
    </>
  )

  // 라벨이 없으면 기본 엣지만 렌더링
  if (!label) {
    return edgeLines
  }

  // 엣지 타입별 클래스 결정
  const getEdgeTypeClass = () => {
    // Optimization: Only apply glass effect when active or selected to save GPU
    const baseClass = isActive || selected ? 'glass-edge-label--active' : 'glass-edge-label--static'
    
    switch (edgeType) {
      case 'conditional': return `${baseClass} glass-edge-label--conditional`
      case 'conditional_default': return `${baseClass} glass-edge-label--conditional-default`
      case 'conditional-default': return `${baseClass} glass-edge-label--conditional-default`
      case 'parallel': return `${baseClass} glass-edge-label--parallel`
      case 'selective': return `${baseClass} glass-edge-label--selective`
      case 'cyclic': return `${baseClass} glass-edge-label--cyclic`
      case 'error': return `${baseClass} glass-edge-label--error`
      case 'await': return `${baseClass} glass-edge-label--await`
      default: return `${baseClass} glass-edge-label--linear`
    }
  }

  return (
    <>
      {edgeLines}
      <EdgeLabelRenderer>
        <div
          className={`glass-edge-label ${getEdgeTypeClass()} ${selected ? 'glass-edge-label--selected' : ''} ${activeClass}`}
          style={{
            position: 'absolute',
            transform: `translate(-50%, -50%) translate(${labelX}px, ${labelY}px) scale(var(--edge-label-scale, 1))`,
            pointerEvents: 'all',
            zIndex: 2,
          }}
        >
          <span className="glass-edge-label-text">{label}</span>
        </div>
      </EdgeLabelRenderer>
    </>
  )
}

export default memo(GlassEdge)

