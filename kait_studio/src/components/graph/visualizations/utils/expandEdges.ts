/**
 * Edge Expansion Utility
 * 
 * 백엔드의 논리적 엣지 (1:N 관계를 하나의 엣지로 표현)를
 * React Flow가 렌더링할 수 있는 시각적 엣지 (1:1 관계)로 확장합니다.
 * 
 * ## 확장이 필요한 엣지 타입
 * 
 * | 타입 | 데이터 구조 | 확장 방식 |
 * |------|------------|----------|
 * | parallel | targets: string[] | 각 타겟마다 별도 엣지 |
 * | conditional | conditions: {target, condition}[] | 각 조건마다 별도 엣지 + default |
 * | selective | targets: Record<string, target> | 각 키마다 별도 엣지 |
 * | cyclic | target (단일) | 확장 불필요 |
 * | linear | target (단일) | 확장 불필요 |
 */

import type { Edge } from '@xyflow/react'

// =============================================================================
// Types
// =============================================================================

export interface EdgeData {
    edgeType?: string
    type?: string
    targets?: string[] | Record<string, unknown>
    conditions?: Array<{
        target?: string
        expression?: string
        condition?: {
            field?: string
            operator?: string
            value?: unknown
        }
    }>
    default_node_id?: string
    renderStyle?: string
    [key: string]: unknown
}

export interface ExpandEdgesOptions {
    /** 확장된 엣지에 Apply할 스타일 오버라이드 */
    styleOverrides?: Record<string, React.CSSProperties>
    /** 엣지 타입 오버라이드 (예: 'wire') */
    edgeTypeOverride?: string
    /** 라벨 Create 함수 */
    labelGenerator?: (edgeType: string, index: number, key?: string) => string
    /** 핸들 ID 제거 (다른 시각화에서 사용 시) */
    stripHandles?: boolean
}

// =============================================================================
// Normalization Helpers
// =============================================================================

/**
 * parallel 엣지의 targets 정규화
 */
export function normalizeParallelTargets(targets: unknown): string[] {
    if (!targets) return []
    if (Array.isArray(targets)) {
        return targets.filter((t): t is string => typeof t === 'string' && t.length > 0)
    }
    if (typeof targets === 'object') {
        // Record<string, string> 형태도 지원
        return Object.values(targets as Record<string, unknown>)
            .filter((t): t is string => typeof t === 'string' && t.length > 0)
    }
    return []
}

/**
 * selective 엣지의 targets 정규화
 */
export function normalizeSelectiveTargets(targets: unknown): Record<string, string> {
    if (!targets || typeof targets !== 'object') return {}

    const result: Record<string, string> = {}
    for (const [key, value] of Object.entries(targets as Record<string, unknown>)) {
        if (typeof value === 'string') {
            result[key] = value
        } else if (typeof value === 'object' && value && 'node_id' in value) {
            const nodeId = (value as { node_id?: string }).node_id
            if (nodeId) result[key] = nodeId
        }
    }
    return result
}

// =============================================================================
// Main Expansion Function
// =============================================================================

/**
 * 논리적 엣지를 시각적 엣지로 확장
 */
export function expandEdges(
    edges: Edge<EdgeData>[],
    options: ExpandEdgesOptions = {}
): Edge<EdgeData>[] {
    const { edgeTypeOverride, labelGenerator, stripHandles = false } = options
    const result: Edge<EdgeData>[] = []

    // 핸들 ID를 제거하는 헬퍼
    const cleanEdge = (e: Edge<EdgeData>): Edge<EdgeData> => {
        if (!stripHandles) return e
        const { sourceHandle, targetHandle, ...rest } = e
        return rest as Edge<EdgeData>
    }

    for (const edge of edges) {
        const edgeData = (edge.data || {}) as EdgeData
        const edgeType = edgeData.edgeType || edgeData.type || 'linear'

        if (edgeType === 'parallel') {
            const targets = normalizeParallelTargets(edgeData.targets)
            if (targets.length === 0) {
                // 타겟이 없으면 원본 그대로
                result.push(applyOverrides(edge, edgeTypeOverride))
            } else {
                // 각 타겟마다 별도 엣지 Create
                targets.forEach((targetId, idx) => {
                    result.push({
                        ...edge,
                        id: `${edge.id}_parallel_${idx}`,
                        source: edge.source,
                        target: targetId,
                        type: edgeTypeOverride || edge.type,
                        label: labelGenerator?.('parallel', idx) || `P${idx + 1}`,
                        data: {
                            ...edgeData,
                            _isExpandedEdge: true,
                            _parentEdgeId: edge.id,
                            _expandedIndex: idx,
                        },
                    })
                })
            }
        } else if (edgeType === 'conditional') {
            const conditions = edgeData.conditions || []
            if (conditions.length === 0) {
                result.push(applyOverrides(edge, edgeTypeOverride))
            } else {
                // 각 조건마다 별도 엣지 Create
                conditions.forEach((cond, idx) => {
                    if (cond.target) {
                        const condLabel = cond.condition?.field && cond.condition?.operator
                            ? `${cond.condition.field} ${cond.condition.operator} ${cond.condition.value ?? ''}`
                            : cond.expression || `C${idx + 1}`

                        result.push({
                            ...edge,
                            id: `${edge.id}_cond_${idx}`,
                            source: edge.source,
                            target: cond.target,
                            type: edgeTypeOverride || edge.type,
                            label: labelGenerator?.('conditional', idx) || condLabel,
                            data: {
                                ...edgeData,
                                _isExpandedEdge: true,
                                _parentEdgeId: edge.id,
                                _expandedIndex: idx,
                            },
                        })
                    }
                })
                // default 엣지
                if (edgeData.default_node_id) {
                    result.push({
                        ...edge,
                        id: `${edge.id}_default`,
                        source: edge.source,
                        target: edgeData.default_node_id,
                        type: edgeTypeOverride || edge.type,
                        label: 'else',
                        data: {
                            ...edgeData,
                            _isExpandedEdge: true,
                            _parentEdgeId: edge.id,
                            _isDefault: true,
                        },
                    })
                }
            }
        } else if (edgeType === 'selective') {
            const targets = normalizeSelectiveTargets(edgeData.targets)
            const targetEntries = Object.entries(targets)
            if (targetEntries.length === 0) {
                result.push(applyOverrides(edge, edgeTypeOverride))
            } else {
                targetEntries.forEach(([key, targetId], idx) => {
                    result.push({
                        ...edge,
                        id: `${edge.id}_select_${key}`,
                        source: edge.source,
                        target: targetId,
                        type: edgeTypeOverride || edge.type,
                        label: labelGenerator?.('selective', idx, key) || key,
                        data: {
                            ...edgeData,
                            _isExpandedEdge: true,
                            _parentEdgeId: edge.id,
                            _selectKey: key,
                        },
                    })
                })
            }
        } else {
            // linear, cyclic, await 등 - 확장 불필요
            result.push(cleanEdge(applyOverrides(edge, edgeTypeOverride)))
        }
    }

    // stripHandles 옵션이 켜져 있으면 모든 결과에 cleanEdge Apply
    return stripHandles ? result.map(cleanEdge) : result
}

function applyOverrides(edge: Edge<EdgeData>, typeOverride?: string): Edge<EdgeData> {
    if (typeOverride) {
        return { ...edge, type: typeOverride }
    }
    return edge
}

