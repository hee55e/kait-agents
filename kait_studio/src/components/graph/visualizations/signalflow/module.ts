/**
 * Signal Flow Visualization Module
 * 
 * VisualizationModule 인터페이스를 구현하여 레지스트리에 등록
 */

import type { Node, Edge } from '@xyflow/react'
import type { VisualizationModule, NodeTypeMeta, EdgeTypeMeta } from '../types'
import { normalizeNodeType, normalizeEdgeType } from '../types'

import SignalFlowCanvas from './SignalFlowCanvas'
import ChipNode from './nodes/ChipNode'
import WireEdge from './edges/WireEdge'
import { signalFlowTheme, NODE_CIRCUIT_SYMBOLS, EDGE_WIRE_STYLES } from './theme'
import type { ChipNodeData, WireEdgeData } from './types'

// =============================================================================
// Node Transformer
// =============================================================================

function transformNode(node: Node, meta: NodeTypeMeta | undefined): Node<ChipNodeData> {
    const nodeData = node.data as Record<string, unknown>
    const rawType = (nodeData?.nodeType as string) || node.type
    const normalizedType = normalizeNodeType(rawType) as ChipNodeData['nodeType']

    // 확장 스타일 가져오기
    const extension = NODE_CIRCUIT_SYMBOLS[normalizedType]

    // 핀 수 결정
    let inputPins = 1
    let outputPins = 1

    if (normalizedType === 'merge') {
        inputPins = 3
        outputPins = 1
    } else if (normalizedType === 'input') {
        inputPins = 0
        outputPins = 1
    } else if (normalizedType === 'output') {
        inputPins = 1
        outputPins = 0
    }

    return {
        ...node,
        type: 'chip',
        data: {
            label: (nodeData?.label || nodeData?.name || node.id) as string,
            nodeType: normalizedType,
            processorId: nodeData?.processorId as string | undefined,
            status: (nodeData?.status as ChipNodeData['status']) || 'idle',
            inputPins,
            outputPins,
            config: nodeData?.config as Record<string, unknown> | undefined,
            // Manifest 메타데이터
            meta: meta ? {
                displayName: meta.display_name,
                icon: extension?.icon || meta.icon,
                color: meta.color,
                category: extension?.styleCategory || meta.category,
                shortLabel: extension?.shortLabel,
            } : undefined,
        },
    }
}

// =============================================================================
// Edge Transformer
// =============================================================================

function transformEdge(edge: Edge, meta: EdgeTypeMeta | undefined): Edge<WireEdgeData> {
    const edgeData = edge.data as Record<string, unknown> | undefined
    const rawType = (edgeData?.type || edgeData?.edgeType || edge.type) as string | undefined
    const normalizedType = normalizeEdgeType(rawType) as WireEdgeData['edgeType']

    // 확장 스타일 가져오기
    const extension = EDGE_WIRE_STYLES[normalizedType]

    return {
        ...edge,
        type: 'wire',
        data: {
            edgeType: normalizedType,
            signalState: 'idle',
            conditionLabel: (edgeData?.conditionLabel || edgeData?.label) as string | undefined,
            busWidth: normalizedType === 'parallel' ? (edgeData?.targets as unknown[] | undefined)?.length ?? 3 : undefined,
            animated: false,
            // Manifest 메타데이터
            meta: meta ? {
                displayName: meta.display_name,
                color: meta.color,
                strokePattern: extension?.strokePattern || 'solid',
                colorVar: extension?.colorVar,
            } : undefined,
        },
    }
}

// =============================================================================
// Module Definition
// =============================================================================

export const signalFlowModule: VisualizationModule = {
    meta: {
        id: 'signalflow',
        displayName: 'Signal Flow',
        description: 'Electronic circuit-style visualization with IC chips and wires',
        icon: 'circuit-board',
        supportsEditing: false,  // 현재는 읽기 전용
        minNodes: 1,
        supportedNodeTypes: [],  // 모든 타입 지원
        supportedEdgeTypes: [],  // 모든 타입 지원
    },
    Canvas: SignalFlowCanvas,
    nodeTypes: {
        chip: ChipNode,
    },
    edgeTypes: {
        wire: WireEdge,
    },
    transformNode,
    transformEdge,
    themeOverrides: signalFlowTheme,
}
