/**
 * WireEdge - 직각 와이어 엣지 컴포넌트
 * 
 * 전자 회로의 배선처럼 직각으로 꺾이는 엣지를 렌더링합니다.
 * 엣지 타입에 따라 다른 스타일(실선, 점선, 버스)을 Apply합니다.
 */

import { memo, useMemo } from 'react'
import {
    BaseEdge,
    EdgeLabelRenderer,
    getSmoothStepPath,
    type EdgeProps,
    type Edge,
} from '@xyflow/react'
import clsx from 'clsx'

import type { WireEdgeData } from '../types'
import { WIRE_STYLES } from '../types'

// Define the edge type
type WireEdgeType = Edge<WireEdgeData, 'wire'>

// Default wire style for unknown edge types
const DEFAULT_WIRE_STYLE = {
    strokeWidth: 2,
    strokePattern: 'solid' as const,
    color: '--edge-linear',
    label: 'Wire'
}

function WireEdge({
    id,
    sourceX,
    sourceY,
    targetX,
    targetY,
    sourcePosition,
    targetPosition,
    data,
    selected,
    markerEnd,
}: EdgeProps<WireEdgeType>) {
    // Get edge type with fallback to 'linear'
    const edgeType = data?.edgeType || 'linear'
    const wireStyle = WIRE_STYLES[edgeType] || DEFAULT_WIRE_STYLE

    // SmoothStep path for right-angle routing
    const [edgePath, labelX, labelY] = getSmoothStepPath({
        sourceX,
        sourceY,
        sourcePosition,
        targetX,
        targetY,
        targetPosition,
        borderRadius: 0, // Sharp corners like PCB traces
    })

    // Stroke dash array based on pattern
    const strokeDasharray = useMemo(() => {
        switch (wireStyle.strokePattern) {
            case 'dashed':
                return '8 4'
            case 'dotted':
                return '2 4'
            default:
                return undefined
        }
    }, [wireStyle.strokePattern])

    // Signal state colors and effects
    const signalClass = useMemo(() => {
        switch (data?.signalState) {
            case 'pulse':
                return 'wire-pulse'
            case 'high':
                return 'wire-high'
            case 'low':
                return 'wire-low'
            case 'error':
                return 'wire-error'
            default:
                return 'wire-idle'
        }
    }, [data?.signalState])

    // Bus rendering (multiple parallel lines for parallel edges)
    const busLines = useMemo(() => {
        if (data?.edgeType !== 'parallel' || !data.busWidth) return null

        const lines = []
        const spacing = 2
        const offset = ((data.busWidth - 1) * spacing) / 2

        for (let i = 0; i < data.busWidth; i++) {
            const currentOffset = (i * spacing) - offset
            lines.push(
                <path
                    key={i}
                    d={edgePath}
                    className="wire-bus-line"
                    style={{
                        transform: `translateY(${currentOffset}px)`,
                        stroke: `var(${wireStyle.color})`,
                        strokeWidth: 1,
                        fill: 'none',
                    }}
                />
            )
        }
        return lines
    }, [data?.edgeType, data?.busWidth, edgePath, wireStyle.color])

    return (
        <>
            {/* Bus lines (if parallel) */}
            {busLines}

            {/* Main edge path */}
            <BaseEdge
                id={id}
                path={edgePath}
                className={clsx('wire-edge', signalClass, selected && 'wire-selected')}
                style={{
                    stroke: `var(${wireStyle.color})`,
                    strokeWidth: wireStyle.strokeWidth,
                    strokeDasharray,
                }}
                markerEnd={markerEnd}
            />

            {/* Animated pulse overlay */}
            {data?.animated && (
                <path
                    d={edgePath}
                    className="wire-pulse-animation"
                    style={{
                        stroke: `var(${wireStyle.color})`,
                        strokeWidth: wireStyle.strokeWidth + 2,
                        fill: 'none',
                    }}
                />
            )}

            {/* Edge label (for conditional labels) */}
            {data?.conditionLabel && (
                <EdgeLabelRenderer>
                    <div
                        className="wire-label"
                        style={{
                            position: 'absolute',
                            transform: `translate(-50%, -50%) translate(${labelX}px, ${labelY}px)`,
                            pointerEvents: 'all',
                        }}
                    >
                        {/* Diamond marker for conditional */}
                        {data.edgeType === 'conditional' && (
                            <div className="wire-diamond" />
                        )}
                        <span className="wire-label-text">{data.conditionLabel}</span>
                    </div>
                </EdgeLabelRenderer>
            )}
        </>
    )
}

export default memo(WireEdge)
