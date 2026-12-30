import React, { useEffect, useState, useCallback, memo, useMemo } from 'react'
import {
    ReactFlow,
    Background,
    BackgroundVariant,
    Controls,
    MiniMap,
    Panel,
    useReactFlow,
    applyNodeChanges,
    type Node,
    type Edge,
    type NodeChange,
    ReactFlowProvider,
} from '@xyflow/react'
import { shallow } from 'zustand/shallow'

import useGraphStoreContext from '@/components/graph/state/useGraphStoreContext'
import { useVisualizationData } from '../hooks/useVisualizationData'
// import { transformNode, transformEdge, nodeTypes, edgeTypes } from './config' // Removed to fix import issues
import './timeline.css'

import type { NodeTypeMeta, EdgeTypeMeta } from '../types'
import { normalizeNodeType, normalizeEdgeType } from '../types'
import TimeBarNode, { type TimeBarNodeData } from './nodes/TimeBarNode'

// =============================================================================
// Constants & Types
// =============================================================================

const PIXELS_PER_MS = 0.2 // 1ms = 0.2px (Scale)
const ROW_HEIGHT = 80
// const HEADER_HEIGHT = 40 // Removed as it's not used
const START_PADDING_X = 50
const START_PADDING_Y = 50

interface TimelineNodeData extends Record<string, unknown> {
    startTime: number // ms offset from 0
    duration: number  // ms
    lane: number      // Y-axis row index
    status?: string
    nodeType?: string
}

// =============================================================================
// Transformers (Defined BEFORE usage)
// =============================================================================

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

function transformNode(node: Node, meta: NodeTypeMeta | undefined): Node<TimeBarNodeData> {
    const nodeData = node.data as Record<string, unknown>
    const status = (nodeData?.status as string) || 'idle'

    // Mock duration for demo
    const duration = status === 'complete' ? `${Math.floor(Math.random() * 500 + 50)} ms` : '0ms'

    const nodeType = (nodeData?.nodeType as string) || node.type || 'unknown'

    return {
        ...node,
        type: 'timeBar',
        draggable: false, // Timeline nodes shouldn't be dragged manually
        connectable: false,
        data: {
            label: (nodeData?.label || node.id) as string,
            status: status as any,
            duration,
            typeLabel: normalizeNodeType(nodeType),
            ...nodeData,
        },
    }
}

function transformEdge(edge: Edge, _meta: EdgeTypeMeta | undefined): Edge {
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

// =============================================================================
// Node Types Configuration
// =============================================================================

const nodeTypes = {
    timeBar: TimeBarNode,
}

const edgeTypes = {} // Use default types

// =============================================================================
// Gantt Layout Algorithm
// =============================================================================

/**
 * 1. Assign Mock Times based on Dependencies (Topological-ish)
 * 실제 실행 데이터가 없으므로 그래프 구조를 기반으로 "가상 시간"을 할당합니다.
 */
const assignMockTimes = (nodes: Node[], edges: Edge[]) => {
    const nodeMap = new Map(nodes.map(n => [n.id, { ...n, data: { ...n.data, startTime: 0, duration: 2000, lane: 0 } }]))
    const incomingEdges = new Map<string, string[]>()

    edges.forEach(e => {
        if (!incomingEdges.has(e.target)) incomingEdges.set(e.target, [])
        incomingEdges.get(e.target)!.push(e.source)
    })

    // Simple BFS/Topological traversal order for timing
    // Cycle detection omitted for simple mock
    const processed = new Set<string>()
    const queue = nodes.filter(n => !incomingEdges.has(n.id) || incomingEdges.get(n.id)!.length === 0).map(n => n.id)

    // If cycle or no roots, just take all
    if (queue.length === 0 && nodes.length > 0) queue.push(nodes[0].id)

    let maxTime = 0

    // Process queue
    while (queue.length > 0) {
        const nodeId = queue.shift()!
        if (processed.has(nodeId)) continue
        processed.add(nodeId)

        const node = nodeMap.get(nodeId)!
        const parents = incomingEdges.get(nodeId) || []

        // Calculate Start Time: Max(Parent End Time) + Gap
        let startTime = 0
        if (parents.length > 0) {
            let maxParentEndTime = 0
            parents.forEach(pid => {
                const parent = nodeMap.get(pid)
                if (parent) {
                    const pStart = (parent.data as any).startTime || 0
                    const pDur = (parent.data as any).duration || 2000
                    if (pStart + pDur > maxParentEndTime) maxParentEndTime = pStart + pDur
                }
            })
            startTime = maxParentEndTime + 500 // 500ms gap
        }

        // status에 따른 duration 보정 (mock)
        const nodeData = node.data as any
        const status = nodeData.status
        let duration = 2000 // default 2s
        if (status === 'error') duration = 500
        if (nodeData.nodeType === 'llm') duration = 4000;

        (node.data as any).startTime = startTime
            ; (node.data as any).duration = duration

        if (startTime + duration > maxTime) maxTime = startTime + duration

        // Add children to queue
        const children = edges.filter(e => e.source === nodeId).map(e => e.target)
        children.forEach(childId => {
            // Check if all parents processed (for stricter topo sort), or just loose
            queue.push(childId)
        })
    }

    // Handle disconnected nodes/cycles - assign default time
    nodes.forEach(n => {
        if (!processed.has(n.id)) {
            (nodeMap.get(n.id)!.data as any).startTime = maxTime + 500
            maxTime += 2000 + 500
        }
    })

    return { nodes: Array.from(nodeMap.values()), maxTime }
}

/**
 * 2. Assign Lanes (Y-axis) - Packing Algorithm
 * 시간대가 겹치지 않으면 같은 Lane에 배치하여 공간을 절약합니다.
 */
const calculateGanttLayout = (nodes: Node[]) => {
    // Sort by start time
    const sortedNodes = [...nodes].sort((a, b) => ((a.data as any).startTime) - ((b.data as any).startTime))

    const lanes: number[] = [] // stores the 'endTime' of the last node in each lane

    sortedNodes.forEach(node => {
        const start = (node.data as any).startTime
        const end = start + ((node.data as any).duration as number)

        // Find a lane where this node fits (lane's endTime <= node's startTime)
        let assignedLane = -1
        for (let i = 0; i < lanes.length; i++) {
            if (lanes[i] < start) {
                assignedLane = i
                lanes[i] = end + 200 // Add visual gap
                break
            }
        }

        // If no fit, create new lane
        if (assignedLane === -1) {
            lanes.push(end + 200)
            assignedLane = lanes.length - 1
        }

        (node.data as any).lane = assignedLane

        // Calculate final X, Y position
        node.position = {
            x: START_PADDING_X + (start * PIXELS_PER_MS),
            y: START_PADDING_Y + (assignedLane * ROW_HEIGHT)
        }

        // Pass style for visual width
        node.style = {
            width: ((node.data as any).duration as number) * PIXELS_PER_MS,
        }
    })

    return sortedNodes
}

// =============================================================================
// Time Header Component
// =============================================================================

function TimeHeader({ maxTime }: { maxTime: number }) {
    // Determine tick interval based on total duration
    // e.g. every 1000ms or 5000ms
    const interval = maxTime > 10000 ? 5000 : 1000
    const ticks = []

    for (let t = 0; t <= maxTime + 2000; t += interval) {
        ticks.push(t)
    }

    return (
        <div className="time-header-container">
            <div className="time-header-ticks" style={{ transform: `translateX(${START_PADDING_X}px)` }}>
                {ticks.map(time => (
                    <div
                        key={time}
                        className="time-tick-marker"
                        style={{ left: time * PIXELS_PER_MS }}
                    >
                        <span className="time-tick-label">{time / 1000}s</span>
                    </div>
                ))}
            </div>
        </div>
    )
}

// =============================================================================
// Canvas Component
// =============================================================================


// =============================================================================
// Canvas Component
// =============================================================================


// =============================================================================
// Canvas Component
// =============================================================================

function TimelineInner({ className }: { className?: string }) {
    // 1. Get RAW nodes from store. 
    // We strictly read from store and do NOT write back from this component.
    const { nodes: rawNodes, edges: rawEdges } = useGraphStoreContext(
        (state) => ({ nodes: state.nodes, edges: state.edges }),
        shallow
    )
    const { fitView } = useReactFlow()

    // 2. Transform Data Locally (Strict Isolation)
    // Create new objects to ensure we never mutate store types via shallow copies
    const transformedNodes = useMemo(() => {
        // Log to debug if rawNodes are coming in correctly
        // console.log('TimelineCanvas: Transforming nodes', rawNodes.length, rawNodes[0]?.type)
        return rawNodes.map(node => transformNode(node, undefined))
    }, [rawNodes])

    const transformedEdges = useMemo(() => {
        return rawEdges.map(edge => transformEdge(edge, undefined))
    }, [rawEdges])

    // 3. Apply Gantt Layout & Local State
    const [layoutData, setLayoutData] = useState<{ nodes: Node[], maxTime: number }>({ nodes: [], maxTime: 0 })

    useEffect(() => {
        // A. Assign Times
        const { nodes: timedNodes, maxTime } = assignMockTimes(transformedNodes, transformedEdges)

        // B. Assign Lanes & Positions
        const finalNodes = calculateGanttLayout(timedNodes)

        setLayoutData({ nodes: finalNodes, maxTime })

        // 3. Fit View on data change
        const timer = setTimeout(() => {
            fitView({ padding: 0.2, duration: 800 })
        }, 50)
        return () => clearTimeout(timer)
    }, [transformedNodes, transformedEdges, fitView])

    // 4. Local onNodesChange to handle selection/dimensions WITHOUT updating global store
    const onNodesChangeLocal = useCallback((changes: NodeChange[]) => {
        setLayoutData(prev => ({
            ...prev,
            nodes: applyNodeChanges(changes, prev.nodes)
        }))
    }, [])

    return (
        <ReactFlow
            nodes={layoutData.nodes}
            edges={transformedEdges}
            onNodesChange={onNodesChangeLocal}
            nodeTypes={nodeTypes}
            edgeTypes={edgeTypes}
            // Prevent node dragging to keep timeline integrity (optional)
            nodesDraggable={false}
            nodesConnectable={false}
            fitView
            minZoom={0.1}
            maxZoom={2}
        >
            {/* Vertical Time Lines (Calendar Columns) */}
            <Background
                variant={BackgroundVariant.Lines}
                gap={1000 * PIXELS_PER_MS} // 1 second lines
                className="timeline-grid-vertical"
            />

            {/* Horizontal Lane Lines */}
            <div className="timeline-grid-horizontal" style={{ top: START_PADDING_Y }} />

            <Controls />
            <MiniMap
                zoomable
                pannable
                nodeColor={() => '#3b82f6'}
                className="timeline-minimap"
            />
            {/* Custom Panel for Legend or Info if needed */}
            <Panel position="top-left" className="timeline-controls-panel">
                <div className="text-xs font-mono text-muted-foreground opacity-50">
                    Timeline View
                </div>
            </Panel>
        </ReactFlow>
    )
}

function TimelineCanvas({ className }: { className?: string }) {
    return (
        <div className={`timeline-canvas h-full w-full flex flex-col ${className || ''}`}>
            <ReactFlowProvider>
                <div className="flex-1 relative overflow-hidden gantt-area h-full w-full">
                    <TimelineInner />
                </div>
            </ReactFlowProvider>
        </div>
    )
}

export default memo(TimelineCanvas)
