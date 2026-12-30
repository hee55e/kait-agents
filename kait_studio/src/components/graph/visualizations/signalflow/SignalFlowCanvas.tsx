/**
 * SignalFlowCanvas - 시그널 플로우 시각화 메인 컴포넌트
 * 
 * 기존 GraphEditor의 데이터를 사용하여 전자 회로 스타일로 렌더링합니다.
 * React Flow를 기반으로 하되, 커스텀 노드/엣지를 사용합니다.
 */

import { useCallback, useMemo, memo, useEffect, useRef, useState } from 'react'
import { ChevronDown, ChevronUp } from 'lucide-react'
import {
    ReactFlow,
    Controls,
    MiniMap,
    Panel,
    useReactFlow,
    type Node,
    type Edge,
} from '@xyflow/react'
import { shallow } from 'zustand/shallow'

import useGraphStoreContext, { useGraphStoreApi } from '@/components/graph/state/useGraphStoreContext'
import ChipNode from './nodes/ChipNode'
import WireEdge from './edges/WireEdge'
import useSignalAnimation from './hooks/useSignalAnimation'
import type { ChipNodeData, WireEdgeData } from './types'
import { SCHEMATIC_SYMBOLS, WIRE_STYLES } from './types'
import { expandEdges, type EdgeData } from '../utils/expandEdges'

import type { VisualizationCanvasProps } from '../types'

import './signalflow.css'

// =============================================================================
// Node/Edge Type Definitions
// =============================================================================

// 모든 노드 타입을 ChipNode로 렌더링 (React Flow 경고 방지)
const NODE_TYPES = {
    chip: ChipNode,
    // 기존 타입들도 ChipNode로 매핑 (변환 누락 시 fallback)
    llmNode: ChipNode,
    toolNode: ChipNode,
    apiNode: ChipNode,
    scriptNode: ChipNode,
    hitlNode: ChipNode,
    mergeNode: ChipNode,
    processorNode: ChipNode,
    subgraphNode: ChipNode,
    inputNode: ChipNode,
    outputNode: ChipNode,
    noteNode: ChipNode,
    default: ChipNode,
} as const

const EDGE_TYPES = {
    wire: WireEdge,
    // 기존 타입들도 WireEdge로 매핑 (변환 누락 시 fallback)
    linear: WireEdge,
    conditional: WireEdge,
    parallel: WireEdge,
    cyclic: WireEdge,
    await: WireEdge,
    routing: WireEdge,
    error: WireEdge,
    interrupt: WireEdge,
    selective: WireEdge,
    bezier: WireEdge,
    smoothstep: WireEdge,
    default: WireEdge,
} as const

// =============================================================================
// Data Transformation
// =============================================================================

/**
 * 실제 노드 타입을 ChipNodeData 타입으로 정규화
 */
const NODE_TYPE_MAP: Record<string, ChipNodeData['nodeType']> = {
    // LLM 노드들
    'llm': 'llm',
    'llm_node': 'llm',
    'LLMNode': 'llm',
    // Tool 노드들
    'tool': 'tool',
    'tool_node': 'tool',
    'ToolNode': 'tool',
    // API 노드들
    'api': 'api',
    'api_node': 'api',
    'APINode': 'api',
    // Script 노드들
    'script': 'script',
    'script_node': 'script',
    'ScriptNode': 'script',
    // HITL 노드들
    'hitl': 'hitl',
    'hitl_node': 'hitl',
    'HITLNode': 'hitl',
    // Merge 노드들
    'merge': 'merge',
    'merge_node': 'merge',
    'MergeNode': 'merge',
    // Input/Output
    'input': 'input',
    'input_node': 'input',
    'output': 'output',
    'output_node': 'output',
    // Other
    'sandbox': 'sandbox',
    'subgraph': 'subgraph',
    'processor': 'processor',
    'note': 'note',
}

function normalizeNodeType(rawType: string | undefined): ChipNodeData['nodeType'] {
    if (!rawType) return 'processor'
    return NODE_TYPE_MAP[rawType] || 'processor'
}

/**
 * graphStore의 노드 데이터를 ChipNode 형식으로 변환
 */
function transformToChipNode(node: Node): Node<ChipNodeData> {
    const rawNodeType = (node.data as Record<string, unknown>)?.nodeType as string || node.type
    const nodeType = normalizeNodeType(rawNodeType)

    // 노드 타입에 따른 핀 수 결정
    let inputPins = 1
    let outputPins = 1

    if (nodeType === 'merge') {
        inputPins = 3 // 병합 노드는 여러 Input
        outputPins = 1
    } else if (nodeType === 'input') {
        inputPins = 0
        outputPins = 1
    } else if (nodeType === 'output') {
        inputPins = 1
        outputPins = 0
    }

    const nodeData = node.data as Record<string, unknown>

    return {
        ...node,
        type: 'chip',
        data: {
            label: (nodeData?.label || nodeData?.name || node.id) as string,
            nodeType,
            processorId: nodeData?.processorId as string | undefined,
            status: (nodeData?.status as ChipNodeData['status']) || 'idle',
            inputPins,
            outputPins,
            config: nodeData?.config as Record<string, unknown> | undefined,
            isEntry: nodeData?.isEntry as boolean | undefined,
            isTerminal: nodeData?.isTerminal as boolean | undefined,
        },
    }
}

/**
 * 엣지 타입 정규화 맵
 */
const EDGE_TYPE_MAP: Record<string, WireEdgeData['edgeType']> = {
    'linear': 'linear',
    'default': 'linear',
    'conditional': 'conditional',
    'selective': 'selective',
    'parallel': 'parallel',
    'cyclic': 'cyclic',
    'await': 'await',
    'routing': 'routing',
    'error': 'error',
    'interrupt': 'interrupt',
    // React Flow 기본 타입들
    'bezier': 'linear',
    'smoothstep': 'linear',
    'step': 'linear',
    'straight': 'linear',
}

function normalizeEdgeType(rawType: string | undefined): WireEdgeData['edgeType'] {
    if (!rawType) return 'linear'
    return EDGE_TYPE_MAP[rawType] || 'linear'
}

/**
 * graphStore의 엣지 데이터를 WireEdge 형식으로 변환
 */
function transformToWireEdge(
    edge: Edge,
    edgeStates: Map<string, WireEdgeData['signalState']>
): Edge<WireEdgeData> {
    const edgeData = edge.data as Record<string, unknown> | undefined
    const rawEdgeType = (edgeData?.type || edgeData?.edgeType || edge.type) as string | undefined
    const edgeType = normalizeEdgeType(rawEdgeType)

    return {
        ...edge,
        type: 'wire',
        data: {
            edgeType,
            signalState: edgeStates.get(edge.id) || 'idle',
            conditionLabel: (edgeData?.conditionLabel || edgeData?.label) as string | undefined,
            busWidth: edgeType === 'parallel' ? (edgeData?.targets as unknown[] | undefined)?.length ?? 3 : undefined,
            animated: edgeStates.get(edge.id) === 'pulse',
        },
    }
}

// =============================================================================
// Main Component
// =============================================================================

type SignalFlowCanvasProps = VisualizationCanvasProps

function SignalFlowCanvas({ className, isActive = true, aiInstanceId }: SignalFlowCanvasProps) {
    const { fitView } = useReactFlow()
    const graphStoreApi = useGraphStoreApi()
    const [isMiniMapOpen, setIsMiniMapOpen] = useState(false)
    const minimapWidth = 180
    const minimapHeight = 120
    const minimapOffset = 16
    const minimapToggleHeight = 32
    // Interaction state removed to restore stable edge rendering during viewport moves

    // Store 연결 (기존 graphStore 데이터 사용)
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

    // 신호 애니메이션 훅
    const { edgeStates, triggerPulse, clearPulses } = useSignalAnimation()

    // ChipNodes Transformation with Caching
    // rawNodes가 변경될 때마다 모든 노드를 새로 Create하지 않고, 
    // 참조가 변경된 노드만 변환하여 React Flow의 불필요한 리렌더링 방지
    const chipNodeCache = useRef<Map<string, { raw: Node; chip: Node<ChipNodeData> }>>(new Map())

    const chipNodes = useMemo(() => {
        const nextCache = new Map<string, { raw: Node; chip: Node<ChipNodeData> }>()
        
        const result = rawNodes.map(node => {
            const cached = chipNodeCache.current.get(node.id)
            
            // Raw node reference check - if same, reuse cached ChipNode
            if (cached && cached.raw === node) {
                nextCache.set(node.id, cached)
                return cached.chip
            }

            // Transform new/changed node
            const chip = transformToChipNode(node)
            nextCache.set(node.id, { raw: node, chip })
            return chip
        })

        chipNodeCache.current = nextCache
        return result
    }, [rawNodes])


    // 엣지 확장 (parallel, conditional, selective -> 여러 개 엣지로)
    const expandedEdges = useMemo(() => {
        return expandEdges(rawEdges as Edge<EdgeData>[], {
            stripHandles: true,
            labelGenerator: (type, idx, key) => {
                if (type === 'selective') return key || `S${idx + 1}`
                if (type === 'conditional') return `C${idx + 1}`
                return ''
            }
        })
    }, [rawEdges])

    // 백엔드 실행 상태 연동 (Trigger Pulse)
    const activeEdges = useGraphStoreContext((state) => state.activeEdges, shallow)

    useEffect(() => {
        if (!isActive || !activeEdges || activeEdges.size === 0) return

        // 현재 Enable된 엣지에 대해 펄스 트리거
        // activeEdges 키 포맷: `${source}::${target}`
        activeEdges.forEach((edgeKey) => {
            const [source, target] = edgeKey.split('::')
            if (!source || !target) return

            // 해당 source-target을 가진 wire edge 찾기
            const edge = expandedEdges.find(e => e.source === source && e.target === target)
            if (edge) {
                const uniqueKey = `${edge.id}-${Date.now()}` // 중복 방지용 임시 키
                // 이미 펄스가 돌고 있지 않으면 트리거 (너무 빈번한 호출 방지 로직은 useSignalAnimation 내부에 맡기거나 여기서 debounce)
                triggerPulse(edge.id, source, target)
            }
        })
    }, [activeEdges, expandedEdges, triggerPulse, isActive])
    // Interaction quality override removed to restore stable edge rendering

    // 엣지 데이터 변환 (WireEdge 형식으로) - Smart Memoization
    const edgeCache = useRef<Map<string, Edge<WireEdgeData>>>(new Map())

    const wireEdges = useMemo(() => {
        const nextCache = new Map<string, Edge<WireEdgeData>>()

        const nextEdges = expandedEdges.map(edge => {
            const id = edge.id
            const newState = edgeStates.get(id) || 'idle'
            const cachedEdge = edgeCache.current.get(id)

            // 캐시 히트 조건:
            // 1. 이전 렌더링에 존재했던 엣지이고
            // 2. signalState가 변경되지 않았으며
            // 3. 원본 edge 객체의 참조가 동일하거나 내용이 같음 (expandedEdges는 이미 memo됨)
            // 주의: expandedEdges가 변경되면 edge 객체도 새로 Create되므로, 
            // 여기서는 expandedEdges의 참조가 바뀌더라도 내부 데이터가 같다면 재사용을 시도할 수 있지만,
            // 안전을 위해 expandedEdges의 참조가 같을 때만 strict reuse를 하고,
            // 값이 같을지는 transform 로직에 의존.

            // 하지만 transformToWireEdge는 매번 새로운 객체를 반환하므로,
            // 여기서 수동으로 비교하여 이전 객체를 반환해야 함.

            if (cachedEdge) {
                const oldState = cachedEdge.data?.signalState
                // 상태가 같고, 원본 데이터가 (얕게) 변경되지 않았다고 가정
                // expandedEdges가 useMemo로 보호되고 있으므로, 
                // edge 객체 자체가 같다면 재사용 가능.
                // 만약 edge 객체는 다르지만 내용은 같다면? (ExpandEdges 로직 Confirm 필요)

                // 여기서는 안전하게: state가 같으면, 기존 cachedEdge의 data를 업데이트하지 않고
                // 원본 edge의 변경사항만 반영... 하려니 복잡함.

                // Simple Logic: 
                // expandedEdges가 변경되지 않았다면(dependency), edge 객체는 동일함.
                // edgeStates만 변경되었을 때, state가 같은 엣지는 그대로 반환.
                if (oldState === newState) {
                    nextCache.set(id, cachedEdge)
                    return cachedEdge
                }
            }

            const newEdge = transformToWireEdge(edge, edgeStates)
            nextCache.set(id, newEdge)
            return newEdge
        })

        edgeCache.current = nextCache
        return nextEdges
    }, [expandedEdges, edgeStates])

    // 노드 클릭 시 신호 시뮬레이션
    const handleNodeClick = useCallback((_: React.MouseEvent, node: Node) => {
        // 이 노드에서 나가는 모든 엣지에 펄스 트리거
        rawEdges
            .filter(edge => edge.source === node.id)
            .forEach(edge => {
                triggerPulse(edge.id, edge.source, edge.target)
            })
    }, [rawEdges, triggerPulse])

    // MiniMap 노드 색상
    const minimapNodeColor = useCallback((node: Node) => {
        const nodeType = node.data?.nodeType as ChipNodeData['nodeType']
        const symbol = SCHEMATIC_SYMBOLS[nodeType]

        switch (symbol?.category) {
            case 'processor': return 'var(--node-llm)'
            case 'io': return 'var(--node-tool)'
            case 'logic': return 'var(--node-api)'
            case 'control': return 'var(--accent-warning)'
            default: return 'var(--node-processor)'
        }
    }, [])

    const openProcessorEditor = useGraphStoreContext((state) => state.openProcessorEditor)

    const handleNodeDoubleClick = useCallback((event: React.MouseEvent, node: Node) => {
        let processorId = (node.data as Record<string, unknown>)?.processorId as string

        // Fallback: ChipNode 변환 과정에서 유실되었을 수 있으므로 원본 Store에서 다시 조회
        if (!processorId) {
            const originalNode = graphStoreApi.getState().nodes.find((n) => n.id === node.id)
            processorId = originalNode?.data?.processorId as string
        }

        if (processorId) {
            const normalizedAIInstanceId = typeof aiInstanceId === 'string' ? aiInstanceId.trim() : ''
            openProcessorEditor(processorId, normalizedAIInstanceId ? {
                connectorProfileUseSiteContext: {
                    aiInstanceId: normalizedAIInstanceId,
                    processorId,
                    nodeId: node.id,
                },
            } : undefined)
        } else {
            console.warn('No processor ID found for node:', node.id, node)
        }
    }, [aiInstanceId, graphStoreApi, openProcessorEditor])

    return (
        <div className={`signal-flow-canvas relative ${className || ''}`}>
            <ReactFlow
                nodes={chipNodes}
                edges={wireEdges}
                nodeTypes={NODE_TYPES}
                edgeTypes={EDGE_TYPES}
                // NOTE(perf, 2026-01-27): Do not re-enable onlyRenderVisibleElements here.
                // It caused edge paths to jump/warp during viewport pan in previous optimization attempts.
                // Read-only: Store를 Edit하지 않음 (type: 'chip' 오염 방지)
                // onNodesChange={onNodesChange}
                // onEdgesChange={onEdgesChange}
                onNodeClick={handleNodeClick}
                fitView
                snapToGrid
                snapGrid={[10, 10]}
                minZoom={0.1}
                maxZoom={2}
                nodesDraggable={true}
                nodesConnectable={false}
                elementsSelectable={true}
                onNodeDoubleClick={handleNodeDoubleClick}
                defaultEdgeOptions={{
                    type: 'wire',
                }}
            >
                {/* Controls */}
                <Controls className="signal-flow-controls" position="bottom-left" />

                {/* MiniMap */}
                {isMiniMapOpen ? (
                    <MiniMap
                        nodeColor={minimapNodeColor}
                        maskColor="var(--minimap-mask)"
                        className="signal-flow-minimap"
                        style={{
                            width: minimapWidth,
                            height: minimapHeight,
                            transform: `translateY(-${minimapToggleHeight + 8}px)`,
                        }}
                    />
                ) : null}

                {/* Legend Panel */}
                <Panel position="top-left" className="signal-flow-legend">
                    <div className="legend-title">Signal Flow Diagram</div>
                    <div className="legend-items">
                        <div className="legend-section">
                            <span className="legend-section-title">Nodes</span>
                            <div className="legend-item">
                                <span className="legend-symbol processor">μP</span>
                                <span>Processor</span>
                            </div>
                            <div className="legend-item">
                                <span className="legend-symbol io">I/O</span>
                                <span>Input/Output</span>
                            </div>
                        </div>
                        <div className="legend-section">
                            <span className="legend-section-title">Wires</span>
                            <div className="legend-item">
                                <span className="legend-line linear" />
                                <span>Linear</span>
                            </div>
                            <div className="legend-item">
                                <span className="legend-line parallel" />
                                <span>Bus</span>
                            </div>
                        </div>
                    </div>
                </Panel>

                {/* Action Panel */}
                <Panel position="bottom-center" className="signal-flow-actions">
                    <button
                        onClick={() => fitView({ padding: 0.2 })}
                        className="btn-secondary"
                        title="Fit View"
                    >
                        Fit
                    </button>
                    <button
                        onClick={clearPulses}
                        className="btn-secondary"
                        title="Clear Signals"
                    >
                        Reset
                    </button>
                </Panel>
            </ReactFlow>
            <div
                className="absolute z-20"
                style={{
                    right: minimapOffset,
                    bottom: minimapOffset,
                }}
            >
                <button
                    onClick={() => setIsMiniMapOpen((prev) => !prev)}
                    className="btn-secondary"
                    title={isMiniMapOpen ? 'Hide MiniMap' : 'Show MiniMap'}
                >
                    {isMiniMapOpen ? <ChevronDown size={16} /> : <ChevronUp size={16} />}
                </button>
            </div>
        </div>
    )
}

export default memo(SignalFlowCanvas)
