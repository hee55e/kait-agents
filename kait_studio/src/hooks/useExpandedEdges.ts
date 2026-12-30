import { useMemo, useRef } from 'react'
import { type Edge } from '@xyflow/react'
import { type EdgeStyles } from './useThemeVariables'
import { useTranslation } from '../locales'

interface EdgeData {
    edgeType?: string
    renderStyle?: 'bezier' | 'smoothstep'
    conditions?: Array<{
        target?: string
        name?: string
        condition?: {
            field?: string
            operator?: string
            value?: unknown
        }
        expression?: string
    }>
    targets?: string | string[] | Record<string, string>
    default_node_id?: string
    _isBranchEdge?: boolean
    _parentEdgeId?: string
}

/**
 * Helper to check edge equality for caching
 */
function isEdgePropsEqual(prev: Edge, next: Edge): boolean {
    if (prev === next) return true

    return (
        prev.id === next.id &&
        prev.source === next.source &&
        prev.target === next.target &&
        prev.sourceHandle === next.sourceHandle &&
        prev.targetHandle === next.targetHandle &&
        prev.selected === next.selected &&
        prev.type === next.type &&
        prev.animated === next.animated &&
        prev.className === next.className &&
        prev.label === next.label &&
        // Style check (shallow)
        prev.style?.stroke === next.style?.stroke &&
        prev.style?.strokeWidth === next.style?.strokeWidth &&
        prev.style?.strokeDasharray === next.style?.strokeDasharray &&
        // Data check (shallow check specifically for renderStyle/edgeType)
        (prev.data as EdgeData)?.renderStyle === (next.data as EdgeData)?.renderStyle &&
        (prev.data as EdgeData)?.edgeType === (next.data as EdgeData)?.edgeType
    )
}

const normalizeParallelTargets = (targets: unknown): string[] => {
    if (!targets) return []
    if (Array.isArray(targets)) return targets.filter(Boolean) as string[]
    if (typeof targets === 'string') return [targets]
    if (typeof targets === 'object') return Object.values(targets).filter(Boolean) as string[]
    return []
}

const normalizeSelectiveTargets = (targets: unknown): Record<string, string> => {
    if (!targets) return {}
    if (Array.isArray(targets)) {
        const normalized: Record<string, string> = {}
        targets.forEach((t, idx) => {
            const nodeId = typeof t === 'object' && t !== null ? (t as { node_id?: string })?.node_id : t
            if (nodeId) normalized[`route_${idx + 1}`] = nodeId as string
        })
        return normalized
    }
    if (typeof targets === 'string') return { route_1: targets }
    if (typeof targets === 'object' && targets !== null) {
        const normalized: Record<string, string> = {}
        Object.entries(targets as Record<string, unknown>).forEach(([key, value]) => {
            const nodeId = typeof value === 'object' && value !== null ? (value as { node_id?: string })?.node_id : value
            if (nodeId) normalized[key] = nodeId as string
        })
        return normalized
    }
    return {}
}

/**
 * useExpandedEdges Hook
 * 
 * Expands logical edges (conditional, parallel, etc.) into physical React Flow edges.
 * Uses caching to prevent unnecessary object recreation.
 */
export function useExpandedEdges(
    edges: Edge[],
    edgeStyle: 'bezier' | 'smoothstep',
    branchEdgeStyles: EdgeStyles
) {
    const { t } = useTranslation()
    const reactFlowEdgeType = edgeStyle === 'bezier' ? 'default' : 'smoothstep'

    // Ref for cached edges to maintain object referential equality
    const edgeCacheRef = useRef<Map<string, Edge>>(new Map())

    return useMemo(() => {
        const buildClassName = (source: string, target: string, edgeType: string, baseClassName?: string) => {
            const normalizedType = edgeType.replace(/_/g, '-')
            const typeClass = `edge-type-${normalizedType}`
            return [baseClassName, typeClass].filter(Boolean).join(' ')
        }

        const nextEdges: Edge[] = []
        const nextCache = new Map<string, Edge>()

        const processEdge = (edgeData: Edge) => {
            const existing = edgeCacheRef.current.get(edgeData.id)
            if (existing && isEdgePropsEqual(existing, edgeData)) {
                nextCache.set(edgeData.id, existing)
                nextEdges.push(existing)
            } else {
                nextCache.set(edgeData.id, edgeData)
                nextEdges.push(edgeData)
            }
        }

        edges.forEach((edge) => {
            const edgeType = (edge.data as EdgeData)?.edgeType || 'linear'
            const edgeData = (edge.data || {}) as EdgeData
            const renderData = { ...edgeData, renderStyle: edgeStyle }

            // Common logic to add an edge to the list
            const addEdge = (
                id: string,
                target: string,
                styleType: keyof EdgeStyles,
                label?: string,
                additionalData?: Partial<EdgeData>,
                animated: boolean = false
            ) => {
                const styleConfig = branchEdgeStyles[styleType] || branchEdgeStyles.linear
                processEdge({
                    id,
                    source: edge.source,
                    target,
                    sourceHandle: edge.sourceHandle,
                    targetHandle: edge.targetHandle,
                    selected: edge.selected,
                    type: reactFlowEdgeType,
                    animated,
                    style: styleConfig as React.CSSProperties,
                    className: buildClassName(edge.source, target, String(styleType), edge.className),
                    label,
                    labelBgPadding: label ? [6, 4] : undefined,
                    data: { ...renderData, ...additionalData, edgeType: String(styleType) },
                })
            }

            if (edgeType === 'conditional') {
                const conditions = edgeData.conditions || []
                let hasSubEdges = false

                if (conditions.length > 0) {
                    conditions.forEach((cond, idx) => {
                        if (cond.target) {
                            hasSubEdges = true
                            const condLabel = cond.condition?.field && cond.condition?.operator
                                ? `${cond.condition.field} ${cond.condition.operator} ${cond.condition.value ?? ''}`
                                : cond.expression || t('graph.expandedEdges.conditionFallback', { index: idx + 1 })

                            addEdge(
                                `${edge.id}_cond_${idx}`,
                                cond.target,
                                'conditional',
                                condLabel,
                                { _isBranchEdge: true, _parentEdgeId: edge.id }
                            )
                        }
                    })
                }

                if (edgeData.default_node_id) {
                    hasSubEdges = true
                    addEdge(
                        `${edge.id}_default`,
                        edgeData.default_node_id,
                        'conditional_default',
                        t('graph.expandedEdges.defaultBranchLabel'),
                        { _isBranchEdge: true, _parentEdgeId: edge.id }
                    )
                }

                // If no sub-edges created (invalid config), render as broken/linear edge
                if (!hasSubEdges) {
                    addEdge(edge.id, edge.target, 'conditional')
                }

            } else if (edgeType === 'parallel') {
                const targets = normalizeParallelTargets(edgeData.targets)
                if (targets.length === 0) {
                    addEdge(edge.id, edge.target, 'parallel', undefined, undefined, true)
                } else {
                    targets.forEach((targetId, idx) => {
                        if (targetId) {
                            addEdge(
                                `${edge.id}_parallel_${idx}`,
                                targetId,
                                'parallel',
                                `parallel ${idx + 1}`,
                                { _isBranchEdge: true, _parentEdgeId: edge.id },
                                true
                            )
                        }
                    })
                }
            } else if (edgeType === 'selective') {
                const targets = normalizeSelectiveTargets(edgeData.targets)
                const targetEntries = Object.entries(targets)
                if (targetEntries.length === 0) {
                    addEdge(edge.id, edge.target, 'selective', undefined, undefined, true)
                } else {
                    targetEntries.forEach(([key, target]) => {
                        const nodeId = typeof target === 'object' ? (target as { node_id?: string }).node_id : target
                        if (nodeId) {
                            addEdge(
                                `${edge.id}_select_${key}`,
                                nodeId,
                                'selective',
                                key,
                                { _isBranchEdge: true, _parentEdgeId: edge.id },
                                true
                            )
                        }
                    })
                }
            } else {
                // Linear, Cyclic, etc.
                const styleType = (branchEdgeStyles[edgeType as keyof EdgeStyles] ? edgeType : 'linear') as keyof EdgeStyles
                const isAnimated = edgeType === 'cyclic' || edgeType === 'await'

                processEdge({
                    ...edge,
                    type: reactFlowEdgeType,
                    animated: isAnimated,
                    style: branchEdgeStyles[styleType] as React.CSSProperties,
                    className: buildClassName(edge.source, edge.target, edgeType, edge.className),
                    data: renderData,
                })
            }
        })

        edgeCacheRef.current = nextCache
        return nextEdges
    }, [edges, reactFlowEdgeType, branchEdgeStyles, edgeStyle, t])
}
