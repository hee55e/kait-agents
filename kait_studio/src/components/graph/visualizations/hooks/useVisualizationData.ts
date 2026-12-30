/**
 * useVisualizationData - 시각화를 위한 데이터 변환 훅
 * 
 * graphStore의 raw 데이터를 시각화에 맞게 변환합니다.
 * 백엔드 manifest Info를 결합하여 풍부한 메타데이터를 제공합니다.
 */

import { useMemo } from 'react'
import { shallow } from 'zustand/shallow'
import type { Node, Edge, NodeChange, EdgeChange } from '@xyflow/react'

import useGraphStoreContext from '@/components/graph/state/useGraphStoreContext'
import { useEdgeTypes } from '../../../../hooks/useEdgeTypes'
import {
    normalizeNodeType,
    normalizeEdgeType,
    type NodeTypeMeta,
    type EdgeTypeMeta,
    type NodeTransformer,
    type EdgeTransformer,
} from '../types'

// =============================================================================
// Node Type Metadata (백엔드 API가 없으므로 임시 하드Coding)
// TODO: useNodeTypes() 훅 구현 시 교체
// =============================================================================

const NODE_TYPE_METADATA: Record<string, NodeTypeMeta> = {
    llm: {
        type_name: 'llm',
        display_name: 'LLM',
        description: 'Language Model node',
        icon: 'brain',
        color: '#8b5cf6',
        category: 'ai',
    },
    tool: {
        type_name: 'tool',
        display_name: 'Tool',
        description: 'External tool integration',
        icon: 'wrench',
        color: '#06b6d4',
        category: 'integration',
    },
    api: {
        type_name: 'api',
        display_name: 'API',
        description: 'API call node',
        icon: 'globe',
        color: '#3b82f6',
        category: 'integration',
    },
    script: {
        type_name: 'script',
        display_name: 'Script',
        description: 'Custom script execution',
        icon: 'code',
        color: '#22c55e',
        category: 'logic',
    },
    hitl: {
        type_name: 'hitl',
        display_name: 'Human-in-the-Loop',
        description: 'Human approval point',
        icon: 'user-check',
        color: '#f59e0b',
        category: 'control',
    },
    merge: {
        type_name: 'merge',
        display_name: 'Merge',
        description: 'Merge multiple inputs',
        icon: 'git-merge',
        color: '#ec4899',
        category: 'logic',
    },
    input: {
        type_name: 'input',
        display_name: 'Input',
        description: 'Pipeline entry point',
        icon: 'log-in',
        color: '#10b981',
        category: 'io',
    },
    output: {
        type_name: 'output',
        display_name: 'Output',
        description: 'Pipeline exit point',
        icon: 'log-out',
        color: '#ef4444',
        category: 'io',
    },
    sandbox: {
        type_name: 'sandbox',
        display_name: 'Sandbox',
        description: 'Isolated execution environment',
        icon: 'shield',
        color: '#6366f1',
        category: 'security',
    },
    subgraph: {
        type_name: 'subgraph',
        display_name: 'Subgraph',
        description: 'Nested graph reference',
        icon: 'layers',
        color: '#8b5cf6',
        category: 'structure',
    },
    processor: {
        type_name: 'processor',
        display_name: 'Processor',
        description: 'Generic processor node',
        icon: 'cpu',
        color: '#64748b',
        category: 'general',
    },
    note: {
        type_name: 'note',
        display_name: 'Note',
        description: 'Annotation node',
        icon: 'sticky-note',
        color: '#fbbf24',
        category: 'annotation',
    },
}

// =============================================================================
// Hook
// =============================================================================

interface UseVisualizationDataOptions {
    /** 노드 변환 함수 (시각화별) */
    transformNode?: NodeTransformer
    /** 엣지 변환 함수 (시각화별) */
    transformEdge?: EdgeTransformer
}

interface UseVisualizationDataReturn {
    /** 변환된 노드 목록 */
    nodes: Node[]
    /** 변환된 엣지 목록 */
    edges: Edge[]
    /** 노드 타입 메타데이터 맵 */
    nodeTypeMetas: Record<string, NodeTypeMeta>
    /** 엣지 타입 메타데이터 맵 */
    edgeTypeMetas: Record<string, EdgeTypeMeta>
    /** 노드 타입 메타 가져오기 */
    getNodeTypeMeta: (rawType: string | undefined) => NodeTypeMeta | undefined
    /** 엣지 타입 메타 가져오기 */
    getEdgeTypeMeta: (rawType: string | undefined) => EdgeTypeMeta | undefined
    /** 로딩 상태 */
    loading: boolean
    /** 노드 변경 핸들러 */
    onNodesChange: (changes: NodeChange[]) => void
    /** 엣지 변경 핸들러 */
    onEdgesChange: (changes: EdgeChange[]) => void
}

export function useVisualizationData(
    options: UseVisualizationDataOptions = {}
): UseVisualizationDataReturn {
    const { transformNode, transformEdge } = options

    // GraphStore에서 raw 데이터 가져오기
    const {
        nodes: rawNodes,
        edges: rawEdges,
        onNodesChange,
        onEdgesChange,
    } = useGraphStoreContext((state) => ({
        nodes: state.nodes,
        edges: state.edges,
        onNodesChange: state.onNodesChange,
        onEdgesChange: state.onEdgesChange,
    }), shallow)

    // 백엔드에서 엣지 타입 메타데이터 로드
    const { edgeTypes: edgeTypeList, loading: edgeTypesLoading, getEdgeType } = useEdgeTypes()

    // 엣지 타입 메타데이터를 맵으로 변환
    const edgeTypeMetas = useMemo(() => {
        const map: Record<string, EdgeTypeMeta> = {}
        for (const edgeType of edgeTypeList) {
            map[edgeType.type_name] = {
                type_name: edgeType.type_name,
                display_name: edgeType.display_name,
                description: edgeType.description || '',
                icon: edgeType.icon || '',
                color: edgeType.color || '',
                category: edgeType.category || '',
                target_mode: edgeType.target_mode as EdgeTypeMeta['target_mode'],
                direction: edgeType.direction as EdgeTypeMeta['direction'],
            }
        }
        return map
    }, [edgeTypeList])

    // 노드 타입 메타 가져오기 (정규화 포함)
    const getNodeTypeMeta = useMemo(() => {
        return (rawType: string | undefined): NodeTypeMeta | undefined => {
            const normalized = normalizeNodeType(rawType)
            return NODE_TYPE_METADATA[normalized]
        }
    }, [])

    // 엣지 타입 메타 가져오기 (정규화 포함)
    const getEdgeTypeMetaFn = useMemo(() => {
        return (rawType: string | undefined): EdgeTypeMeta | undefined => {
            const normalized = normalizeEdgeType(rawType)
            return edgeTypeMetas[normalized] || getEdgeType(normalized) as EdgeTypeMeta | undefined
        }
    }, [edgeTypeMetas, getEdgeType])

    // 노드 변환
    const nodes = useMemo(() => {
        if (!transformNode) return rawNodes

        return rawNodes.map(node => {
            const nodeData = node.data as Record<string, unknown>
            const rawType = (nodeData?.nodeType as string) || node.type
            const meta = getNodeTypeMeta(rawType)
            return transformNode(node, meta)
        })
    }, [rawNodes, transformNode, getNodeTypeMeta])

    // 엣지 변환
    const edges = useMemo(() => {
        if (!transformEdge) return rawEdges

        return rawEdges.map(edge => {
            const edgeData = edge.data as Record<string, unknown> | undefined
            const rawType = (edgeData?.type as string) || (edgeData?.edgeType as string) || edge.type
            const meta = getEdgeTypeMetaFn(rawType)
            return transformEdge(edge, meta)
        })
    }, [rawEdges, transformEdge, getEdgeTypeMetaFn])

    return {
        nodes,
        edges,
        nodeTypeMetas: NODE_TYPE_METADATA,
        edgeTypeMetas,
        getNodeTypeMeta,
        getEdgeTypeMeta: getEdgeTypeMetaFn,
        loading: edgeTypesLoading,
        onNodesChange,
        onEdgesChange,
    }
}
