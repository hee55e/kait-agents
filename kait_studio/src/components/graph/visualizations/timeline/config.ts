import type { Node, Edge } from '@xyflow/react'
import type { NodeTypeMeta, EdgeTypeMeta } from '../types'
import { normalizeNodeType, normalizeEdgeType } from '../types'

import TimeBarNode, { type TimeBarNodeData } from './nodes/TimeBarNode'

// =============================================================================
// Node Types
// =============================================================================

export const nodeTypes = {
    timeBar: TimeBarNode,
}

export const edgeTypes = {} // Use default types

// =============================================================================
// Transformers
// =============================================================================

export function transformNode(node: Node, meta: NodeTypeMeta | undefined): Node<TimeBarNodeData> {
    const nodeData = node.data as Record<string, unknown>
    const status = (nodeData?.status as string) || 'idle'

    // Mock duration for demo
    const duration = status === 'complete' ? `${Math.floor(Math.random() * 500 + 50)}ms` : '0ms'

    return {
        ...node,
        type: 'timeBar',
        data: {
            label: (nodeData?.label || node.id) as string,
            status: status as any,
            duration,
            typeLabel: normalizeNodeType(nodeData?.nodeType as string),
            ...nodeData,
        },
    }
}

const getEdgeColorVar = (type: string = 'linear') => {
    switch (type) {
        case 'conditional': return 'var(--edge-conditional)'
        case 'parallel': return 'var(--edge-parallel)'
        case 'selective': return 'var(--edge-selective)'
        case 'cyclic': return 'var(--edge-cyclic)'
        case 'await': return 'var(--edge-await)'
        case 'default':
        case 'linear':
        default: return 'var(--edge-linear)'
    }
}

export function transformEdge(edge: Edge, _meta: EdgeTypeMeta | undefined): Edge {
    // Determine edge type from explicit data or fallback to 'type' or meta
    const rawType = (edge.data?.type as string) || (edge.data?.edgeType as string) || (_meta?.type_name) || 'linear'
    const edgeType = normalizeEdgeType(rawType)
    const colorVar = getEdgeColorVar(edgeType)

    return {
        ...edge,
        type: 'smoothstep', // Gantt charts look best with orthogonal/smoothstep lines
        animated: edgeType === 'await' || edgeType === 'running', // Animate active/waiting edges
        sourceHandle: null,
        targetHandle: null,
        style: {
            stroke: colorVar,
            strokeWidth: 2,
            opacity: 0.8
        },
        markerEnd: {
            type: 'arrowclosed',
            color: colorVar,
        } as any,
    }
}
