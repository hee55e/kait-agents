
import React, { useCallback, useEffect, useRef, useState, memo, useMemo, type KeyboardEvent as ReactKeyboardEvent, type MouseEvent as ReactMouseEvent } from 'react'
import { ChevronDown, ChevronUp } from 'lucide-react'
import {
    ReactFlow,
    Controls,
    MiniMap,
    useReactFlow,
    applyNodeChanges,
    type Node,
    type Edge,
    type Connection,
    type NodeChange,
} from '@xyflow/react'
import '@xyflow/react/dist/style.css'

import { shallow } from 'zustand/shallow'
import WelcomeView from '../shell/WelcomeView'
import apiClient from '../../api/client'
import useGraphStoreContext, { useGraphStoreApi } from '@/components/graph/state/useGraphStoreContext'
import type { NodeData as GraphStoreNodeData } from '../../stores/graphStore'
import { useThemeVariables } from '../../hooks/useThemeVariables'
import { useSyncFocus, SyncTarget } from '../../hooks/useSyncFocus'
import { useExpandedEdges } from '../../hooks/useExpandedEdges'
import { requestChatInputFocus } from '../chat/utils/chatInputFocus'
import ConnectionModeOverlay from './ConnectionModeOverlay'
import EdgeTypeModal from './EdgeTypeModal'
import NodePalettePanel from './NodePalettePanel'
import GraphContextMenu from './GraphContextMenu'
import GraphRunPanel from './GraphRunPanel'
import { getVisualization } from './visualizations'
import GraphToolbar from './GraphToolbar'
import { getInlineNodeTemplate, getInlineNodeTemplateByNodeType } from './logicNodeTemplates'
import { useGraphPipelineSync } from './hooks/useGraphPipelineSync'
import { useViewportLocalBinding } from '../viewport/ViewportLocalProvider'
import { useTranslation } from '../../locales'
import {
    buildClipboardEntry,
    clipboardProcessorId,
    useGraphClipboardStore,
} from '../../stores/graphClipboardStore'
import { shouldDeferClipboardShortcutToNative } from '../../utils/clipboardShortcutGuard'

import { useMediaQuery } from '../../hooks/useMediaQuery'

/**
 * GraphEditor Types
 */
type NodeData = GraphStoreNodeData


const MOBILE_GRAPH_QUERY = '(max-width: 767px), (hover: none) and (pointer: coarse)'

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

interface CompatibilityResult {
    is_compatible: boolean
    warnings?: string[]
    errors?: string[]
}

interface GraphEditorProps {
    isActive?: boolean
    nodeTypes: Record<string, any> // Using any for React Component Type to avoid complex type issues
    edgeTypes: Record<string, any>
    defaultEdgeOptions: any
    proOptions?: any
    aiOverride?: {
        ai_instance_id?: string
        name?: string
        cognitive_pipeline?: unknown
        [key: string]: unknown
    } | null
}

function isLiveDraggingPositionChange(change: NodeChange): boolean {
    return change.type === 'position' && (change as { dragging?: boolean }).dragging === true
}

function compactLiveDraggingPositionChanges(changes: NodeChange[]): NodeChange[] {
    const latestPositionChangeByNode = new Map<string, NodeChange>()
    const passthroughChanges: NodeChange[] = []

    for (const change of changes) {
        if (isLiveDraggingPositionChange(change)) {
            latestPositionChangeByNode.set((change as { id: string }).id, change)
        } else {
            passthroughChanges.push(change)
        }
    }

    return [...latestPositionChangeByNode.values(), ...passthroughChanges]
}

function GraphEditor({
    isActive = true,
    nodeTypes,
    edgeTypes,
    defaultEdgeOptions,
    proOptions,
    aiOverride = null,
}: GraphEditorProps) {
    const graphStoreApi = useGraphStoreApi()
    const { saveGraphPipeline } = useGraphPipelineSync({ currentAIOverride: aiOverride || null })
    const localBinding = useViewportLocalBinding()
    const isCanvasScoped = localBinding.isCanvasScoped === true
    const isMobileGraph = useMediaQuery(MOBILE_GRAPH_QUERY, {
        defaultValue: typeof window !== 'undefined' ? window.innerWidth <= 767 : false,
    })

    // 1. Data Subscriptions (High Frequency) - Individual subscriptions prevent giant object creation
    const nodes = useGraphStoreContext((state) => state.nodes)
    const edges = useGraphStoreContext((state) => state.edges)
    const currentAI = useGraphStoreContext(
        useCallback((state: any) => (aiOverride ? aiOverride : state.currentAI), [aiOverride]),
        shallow
    )
    
    // 2. UI State Subscriptions (Low Frequency)
    const theme = useGraphStoreContext((state) => state.theme)
    const edgeStyle = useGraphStoreContext((state) => state.edgeStyle)
    const graphVisualizationMode = useGraphStoreContext((state) => state.graphVisualizationMode)

    // 3. Action Subscriptions (Stable) - Grouped with shallow
    const {
        onNodesChange,
        onEdgesChange,
        reconnectEdge,
        addEdgeWithType,
        removeEdge,
        addNode,
        duplicateNode,
        removeNode,
        setEntryNode,
        setSelectedNode,
        selectedNode,
        selectedEdge,
        setSelectedEdge,
        propertiesPanelOpen,
        propertiesAutoFollowSelectionEnabled,
        openPropertiesPanel,
        closePropertiesPanel,
        openProcessorEditor,
        openNodeConfigModal,
        openChatPanel,
        refreshProcessors,
    } = useGraphStoreContext((state) => ({
        onNodesChange: state.onNodesChange,
        onEdgesChange: state.onEdgesChange,
        reconnectEdge: state.reconnectEdge,
        addEdgeWithType: state.addEdgeWithType,
        removeEdge: state.removeEdge,
        addNode: state.addNode,
        duplicateNode: state.duplicateNode,
        removeNode: state.removeNode,
        setEntryNode: state.setEntryNode,
        setSelectedNode: state.setSelectedNode,
        selectedNode: state.selectedNode,
        selectedEdge: state.selectedEdge,
        setSelectedEdge: state.setSelectedEdge,
        propertiesPanelOpen: state.propertiesPanelOpen,
        propertiesAutoFollowSelectionEnabled: state.propertiesAutoFollowSelectionEnabled,
        openPropertiesPanel: state.openPropertiesPanel,
        closePropertiesPanel: state.closePropertiesPanel,
        openProcessorEditor: state.openProcessorEditor,
        openNodeConfigModal: state.openNodeConfigModal,
        openChatPanel: state.openChatPanel,
        refreshProcessors: state.refreshProcessors,
    }), shallow)

    const { setCenter, getZoom, fitView, screenToFlowPosition } = useReactFlow()
    useSyncFocus(SyncTarget.GRAPH, { auto: isActive, trackState: false })
    const { edgeStyles: branchEdgeStyles, nodePalette: nodeMenuColors, uiColors } = useThemeVariables()
    const { t } = useTranslation()
    const clipboardEntry = useGraphClipboardStore((state) => state.entry)
    const copyNodeToClipboard = useGraphClipboardStore((state) => state.copyNode)
    const [pasteNotice, setPasteNotice] = useState<{ tone: 'ok' | 'error'; text: string } | null>(null)
    const [isPasting, setIsPasting] = useState(false)

    const lastCenteredAIRef = useRef<string | null>(null)

    const [contextMenu, setContextMenu] = useState<{
        type: 'node' | 'canvas'
        nodeId?: string
        x: number
        y: number
    } | null>(null)
    const [edgeModalOpen, setEdgeModalOpen] = useState(false)
    const [pendingConnection, setPendingConnection] = useState<Connection | null>(null)
    const [modalPosition, setModalPosition] = useState({ x: 0, y: 0 })
    const [isCheckingCompatibility, setIsCheckingCompatibility] = useState(false)
    const [compatibility, setCompatibility] = useState<CompatibilityResult | null>(null)
    const [connectionNodeLabels, setConnectionNodeLabels] = useState({ source: '', target: '' })
    const [isMiniMapOpen, setIsMiniMapOpen] = useState(false)
    const [liveNodes, setLiveNodes] = useState(() => nodes)
    const graphCanvasRef = useRef<HTMLDivElement | null>(null)
    const interactionReleaseTimerRef = useRef<number | null>(null)
    const interactionActiveRef = useRef(false)
    const liveNodeFrameRef = useRef<number | null>(null)
    const pendingLiveNodeChangesRef = useRef<NodeChange[]>([])
    // Interaction state removed to restore stable edge rendering during viewport moves

    const renderNodes = isCanvasScoped ? liveNodes : nodes
    // Inject exact graph authority only into ReactFlow render props. The graph store and
    // exported cognitive pipeline remain free of this authoring-only context.
    const processorRenderNodes = useMemo(() => {
        const aiInstanceId = typeof currentAI?.ai_instance_id === 'string'
            ? currentAI.ai_instance_id.trim()
            : ''
        if (!aiInstanceId) return renderNodes

        return renderNodes.map((node) => {
            if (node.type !== 'processorNode') return node
            const nodeData = (node.data || {}) as NodeData
            const processorId = typeof nodeData.processorId === 'string'
                ? nodeData.processorId.trim()
                : ''
            if (!processorId) return node

            return {
                ...node,
                data: {
                    ...nodeData,
                    connectorProfileUseSiteContext: {
                        aiInstanceId,
                        processorId,
                        nodeId: node.id,
                    },
                },
            }
        })
    }, [currentAI?.ai_instance_id, renderNodes])

    const cancelPendingLiveNodeFrame = useCallback(() => {
        if (typeof window === 'undefined' || liveNodeFrameRef.current === null) return
        window.cancelAnimationFrame(liveNodeFrameRef.current)
        liveNodeFrameRef.current = null
    }, [])

    const applyLiveNodeChanges = useCallback((changesToApply: NodeChange[]) => {
        if (changesToApply.length === 0) return
        setLiveNodes((prev) => applyNodeChanges(changesToApply, prev) as Node<NodeData>[])
    }, [])

    const flushPendingLiveNodeChanges = useCallback((immediateChanges: NodeChange[] = []) => {
        cancelPendingLiveNodeFrame()
        const pendingChanges = pendingLiveNodeChangesRef.current
        pendingLiveNodeChangesRef.current = []
        const changesToApply = pendingChanges.length > 0
            ? [...compactLiveDraggingPositionChanges(pendingChanges), ...immediateChanges]
            : immediateChanges
        applyLiveNodeChanges(changesToApply)
    }, [applyLiveNodeChanges, cancelPendingLiveNodeFrame])

    const scheduleLiveNodeDragChanges = useCallback((dragChanges: NodeChange[]) => {
        if (dragChanges.length === 0) return
        pendingLiveNodeChangesRef.current = [
            ...pendingLiveNodeChangesRef.current,
            ...dragChanges,
        ]

        if (typeof window === 'undefined' || typeof window.requestAnimationFrame !== 'function') {
            flushPendingLiveNodeChanges()
            return
        }

        if (liveNodeFrameRef.current !== null) return

        liveNodeFrameRef.current = window.requestAnimationFrame(() => {
            liveNodeFrameRef.current = null
            const pendingChanges = compactLiveDraggingPositionChanges(pendingLiveNodeChangesRef.current)
            pendingLiveNodeChangesRef.current = []
            applyLiveNodeChanges(pendingChanges)
        })
    }, [applyLiveNodeChanges, flushPendingLiveNodeChanges])

    useEffect(() => {
        pendingLiveNodeChangesRef.current = []
        cancelPendingLiveNodeFrame()
        setLiveNodes(nodes)
    }, [cancelPendingLiveNodeFrame, nodes])

    useEffect(() => {
        if (!currentAI?.ai_instance_id) return
        const viewportSignature = `${currentAI.ai_instance_id}:${isMobileGraph ? 'mobile' : 'desktop'}`
        if (lastCenteredAIRef.current === viewportSignature) return
        const entryNode = renderNodes.find((n) => n.data?.isEntry)
        if (entryNode && renderNodes.length > 0) {
            const timer = setTimeout(() => {
                if (isMobileGraph) {
                    fitView({
                        nodes: renderNodes,
                        padding: 0.2,
                        duration: 450,
                        maxZoom: 0.9,
                    })
                } else {
                    const zoom = getZoom() || 1
                    setCenter(entryNode.position.x + 100, entryNode.position.y + 60, { zoom, duration: 500 })
                }
                lastCenteredAIRef.current = viewportSignature
            }, 100)
            return () => clearTimeout(timer)
        }
        return undefined
    }, [currentAI?.ai_instance_id, fitView, getZoom, isMobileGraph, renderNodes, setCenter])

    // Use custom hook for optimized edge expansion
    const expandedEdges = useExpandedEdges(edges, edgeStyle, branchEdgeStyles)

    const setGraphInteractionDomState = useCallback((active: boolean) => {
        const element = graphCanvasRef.current
        if (!element) return

        if (active) {
            element.dataset.graphInteraction = 'true'
            element.classList.add('graph-canvas-bg--interaction')
            return
        }

        element.removeAttribute('data-graph-interaction')
        element.classList.remove('graph-canvas-bg--interaction')
    }, [])

    const beginGraphInteraction = useCallback(() => {
        if (typeof window !== 'undefined' && interactionReleaseTimerRef.current !== null) {
            window.clearTimeout(interactionReleaseTimerRef.current)
            interactionReleaseTimerRef.current = null
        }
        if (interactionActiveRef.current) {
            setGraphInteractionDomState(true)
            return
        }
        interactionActiveRef.current = true
        setGraphInteractionDomState(true)
    }, [setGraphInteractionDomState])

    const endGraphInteraction = useCallback(() => {
        if (!interactionActiveRef.current) {
            if (typeof window !== 'undefined' && interactionReleaseTimerRef.current !== null) {
                window.clearTimeout(interactionReleaseTimerRef.current)
                interactionReleaseTimerRef.current = null
            }
            setGraphInteractionDomState(false)
            return
        }
        if (typeof window === 'undefined') {
            interactionActiveRef.current = false
            setGraphInteractionDomState(false)
            return
        }
        if (interactionReleaseTimerRef.current !== null) {
            window.clearTimeout(interactionReleaseTimerRef.current)
        }
        // Keep a short tail to avoid flickering quality toggles between tiny move gaps.
        interactionReleaseTimerRef.current = window.setTimeout(() => {
            interactionReleaseTimerRef.current = null
            interactionActiveRef.current = false
            setGraphInteractionDomState(false)
        }, 120)
    }, [setGraphInteractionDomState])

    const handleNodesChange = useCallback((changes: NodeChange[]) => {
        if (isCanvasScoped) {
            const liveDragChanges = changes.filter(isLiveDraggingPositionChange)
            const changesToCommit = changes.filter((change) => !isLiveDraggingPositionChange(change))

            if (liveDragChanges.length > 0) {
                scheduleLiveNodeDragChanges(liveDragChanges)
            }
            if (changesToCommit.length > 0) {
                flushPendingLiveNodeChanges(changesToCommit)
                onNodesChange(changesToCommit)
            }
            return
        }
        onNodesChange(changes)
    }, [flushPendingLiveNodeChanges, isCanvasScoped, onNodesChange, scheduleLiveNodeDragChanges])

    const onConnect = useCallback(async (connection: Connection) => {
        setModalPosition({ x: window.innerWidth / 2, y: window.innerHeight / 2 })
        setPendingConnection(connection)
        setEdgeModalOpen(true)
        
        // Use getState() to avoid 'nodes' dependency in useCallback
        const currentNodes = graphStoreApi.getState().nodes
        const sourceNode = currentNodes.find((n) => n.id === connection.source)
        const targetNode = currentNodes.find((n) => n.id === connection.target)
        
        setConnectionNodeLabels({
            source: (sourceNode?.data as NodeData)?.label || connection.source || '',
            target: (targetNode?.data as NodeData)?.label || connection.target || '',
        })
        setCompatibility(null)

        if (currentAI?.ai_instance_id) {
            const savedNodes = (currentAI?.cognitive_pipeline as any)?.nodes || {}
            const sourceIsSaved = connection.source ? connection.source in savedNodes : false
            const targetIsSaved = connection.target ? connection.target in savedNodes : false

            if (!sourceIsSaved || !targetIsSaved) {
                setCompatibility({
                    is_compatible: true,
                    warnings: ['⚠️ Save the graph first to enable schema validation.'],
                    errors: [],
                })
                return
            }

            setIsCheckingCompatibility(true)
            try {
                const result = await apiClient.checkEdgeCompatibility(
                    currentAI.ai_instance_id,
                    connection.source!,
                    connection.target!
                )
                setCompatibility(result)
            } catch {
                setCompatibility(null)
            } finally {
                setIsCheckingCompatibility(false)
            }
        }
    }, [currentAI, graphStoreApi])

    const handleEdgeTypeSelect = useCallback((edgeType: string) => {
        if (pendingConnection) addEdgeWithType(pendingConnection, edgeType as any)
        setEdgeModalOpen(false)
        setPendingConnection(null)
    }, [pendingConnection, addEdgeWithType])

    const handleEdgeModalClose = useCallback(() => {
        setEdgeModalOpen(false)
        setPendingConnection(null)
        setCompatibility(null)
        setIsCheckingCompatibility(false)
    }, [])

    const onEdgeClick = useCallback((event: React.MouseEvent, edge: Edge) => {
        event.stopPropagation()
        if ((edge.data as EdgeData)?._isBranchEdge && (edge.data as EdgeData)?._parentEdgeId) {
            const parentEdge = edges.find((e) => e.id === (edge.data as EdgeData)._parentEdgeId)
            if (parentEdge) setSelectedEdge(parentEdge)
            if (propertiesAutoFollowSelectionEnabled && !propertiesPanelOpen) {
                openPropertiesPanel()
            }
            return
        }
        setSelectedEdge(edge as any)
        if (propertiesAutoFollowSelectionEnabled && !propertiesPanelOpen) {
            openPropertiesPanel()
        }
    }, [
        edges,
        openPropertiesPanel,
        propertiesAutoFollowSelectionEnabled,
        propertiesPanelOpen,
        setSelectedEdge
    ])

    const onEdgeDoubleClick = useCallback((event: React.MouseEvent, edge: Edge) => {
        event.stopPropagation()
        if ((edge.data as EdgeData)?._isBranchEdge && (edge.data as EdgeData)?._parentEdgeId) {
            removeEdge((edge.data as EdgeData)._parentEdgeId!)
        } else {
            removeEdge(edge.id)
        }
        setSelectedEdge(null)
    }, [removeEdge, setSelectedEdge])

    const onKeyDown = useCallback((event: ReactKeyboardEvent) => {
        if ((event.key === 'Delete' || event.key === 'Backspace') && selectedEdge) {
            event.preventDefault()
            removeEdge(selectedEdge.id)
            setSelectedEdge(null)
        }
    }, [selectedEdge, removeEdge, setSelectedEdge])

    const onNodeContextMenu = useCallback((event: React.MouseEvent, node: Node) => {
        event.preventDefault()
        event.stopPropagation()
        setContextMenu({
            type: 'node',
            nodeId: node.id,
            x: event.clientX,
            y: event.clientY,
        })
    }, [])

    const onPaneContextMenu = useCallback((event: MouseEvent | ReactMouseEvent<Element, MouseEvent>) => {
        event.preventDefault()
        event.stopPropagation()
        setContextMenu({
            type: 'canvas',
            x: event.clientX,
            y: event.clientY,
        })
    }, [])

    const handleDuplicateNode = useCallback(() => {
        if (contextMenu?.nodeId) duplicateNode(contextMenu.nodeId)
        setContextMenu(null)
    }, [contextMenu, duplicateNode])

    const currentAIId = typeof currentAI?.ai_instance_id === 'string'
        ? currentAI.ai_instance_id.trim()
        : ''
    const currentAIName = typeof currentAI?.name === 'string' ? currentAI.name : ''

    const announce = useCallback((tone: 'ok' | 'error', text: string) => {
        setPasteNotice({ tone, text })
    }, [])

    useEffect(() => {
        if (!pasteNotice) return
        const timer = window.setTimeout(() => setPasteNotice(null), 4000)
        return () => window.clearTimeout(timer)
    }, [pasteNotice])

    /**
     * Copy a node together with the identity of the Processor behind it.
     *
     * Only a reference is stored: the Processor config (model, tools, skills,
     * filters) stays on the server, and paste duplicates it there. That keeps
     * credentials out of browser storage while still carrying the full setup.
     */
    const copyNode = useCallback((nodeId: string | undefined) => {
        if (!nodeId) return false
        const node = renderNodes.find((candidate) => candidate.id === nodeId)
        if (!node) return false

        const entry = buildClipboardEntry(node as any, {
            aiInstanceId: currentAIId,
            aiName: currentAIName,
        })
        if (!entry) return false

        copyNodeToClipboard(entry)
        announce('ok', t('graph.paste.copied', { label: entry.node.data.label as string || entry.node.nodeType }))
        return true
    }, [announce, copyNodeToClipboard, currentAIName, currentAIId, renderNodes, t])

    /**
     * Paste the clipboard node into the current AI.
     *
     * A Processor-backed node gets an independent Processor copy, so the pasted
     * node keeps its own model/tool/skill/filter setup and later edits on either
     * side stay local. Inline nodes (memo, logic) carry their own data and are
     * added directly.
     */
    const pasteNode = useCallback(async (position: { x: number; y: number }) => {
        const entry = useGraphClipboardStore.getState().entry
        if (!entry) {
            announce('error', t('graph.paste.empty'))
            return
        }
        if (!currentAIId) {
            announce('error', t('graph.paste.noAI'))
            return
        }

        const label = (entry.node.data.label as string) || entry.node.nodeType
        setIsPasting(true)
        try {
            const sourceProcessorId = clipboardProcessorId(entry)
            if (!sourceProcessorId) {
                addNode({
                    ...entry.node.data,
                    nodeType: entry.node.nodeType,
                    position,
                } as any)
                announce('ok', t('graph.paste.pasted', { label }))
                return
            }

            const duplicated = await apiClient.duplicateProcessor(sourceProcessorId, {})
            const newProcessorId = duplicated.processor_id || duplicated.id
            if (!newProcessorId) {
                throw new Error('duplicate response carried no processor id')
            }

            addNode({
                ...entry.node.data,
                nodeType: entry.node.nodeType,
                processorId: newProcessorId,
                processorType: duplicated.processor_type,
                label: duplicated.name || label,
                position,
            } as any)

            refreshProcessors?.()
            announce('ok', t('graph.paste.pasted', { label: duplicated.name || label }))
        } catch (error) {
            const message = error instanceof Error ? error.message : String(error)
            announce('error', t('graph.paste.failed', { message }))
        } finally {
            setIsPasting(false)
        }
    }, [addNode, announce, currentAIId, refreshProcessors, t])

    const handleCopyNode = useCallback(() => {
        copyNode(contextMenu?.nodeId)
        setContextMenu(null)
    }, [contextMenu, copyNode])

    const handlePasteNode = useCallback((position: { x: number; y: number }) => {
        void pasteNode(position)
        setContextMenu(null)
    }, [pasteNode])

    /**
     * Mod+C / Mod+V for nodes.
     *
     * Bound on the document rather than ReactFlow's onKeyDown so a copy works while
     * the canvas is not focused. The browser keeps its native clipboard whenever the
     * user has selected text or is editing a field: this graph viewport stays mounted
     * behind other tabs, so without that guard a stale node selection would swallow
     * ordinary copy everywhere in the shell.
     */
    useEffect(() => {
        // An inactive viewport is still mounted (hidden with display:none), so it must not
        // own document-level shortcuts. Without this gate a graph tab the user left behind
        // keeps intercepting copy/paste for the whole shell.
        if (!isActive) return

        const handleKeyDown = (event: KeyboardEvent) => {
            if (!(event.metaKey || event.ctrlKey) || event.altKey) return
            if (shouldDeferClipboardShortcutToNative(event)) return

            const key = event.key.toLowerCase()
            if (key === 'c') {
                const nodeId = selectedNode?.id || contextMenu?.nodeId
                if (!nodeId) return
                if (copyNode(nodeId)) event.preventDefault()
                return
            }
            if (key === 'v') {
                if (!useGraphClipboardStore.getState().entry) return
                event.preventDefault()
                // Paste at the viewport centre so a keyboard paste lands somewhere visible.
                const bounds = graphCanvasRef.current?.getBoundingClientRect()
                const position = bounds
                    ? screenToFlowPosition({ x: bounds.left + bounds.width / 2, y: bounds.top + bounds.height / 2 })
                    : { x: 250, y: 150 }
                void pasteNode(position)
            }
        }

        document.addEventListener('keydown', handleKeyDown)
        return () => document.removeEventListener('keydown', handleKeyDown)
    }, [contextMenu?.nodeId, copyNode, isActive, pasteNode, screenToFlowPosition, selectedNode?.id])

    const handleDeleteNode = useCallback(() => {
        if (contextMenu?.nodeId) removeNode(contextMenu.nodeId)
        setContextMenu(null)
    }, [contextMenu, removeNode])

    const handleSetEntryNode = useCallback(() => {
        if (contextMenu?.nodeId) setEntryNode(contextMenu.nodeId)
        setContextMenu(null)
    }, [contextMenu, setEntryNode])

    const onNodeClick = useCallback((event: React.MouseEvent, node: Node) => {
        const selectedGraphNode = renderNodes.find((candidate) => candidate.id === node.id) || node
        setSelectedNode(selectedGraphNode as any)
        setContextMenu(null)
        if (propertiesAutoFollowSelectionEnabled && !propertiesPanelOpen) {
            openPropertiesPanel()
        }
    }, [
        openPropertiesPanel,
        propertiesAutoFollowSelectionEnabled,
        propertiesPanelOpen,
        renderNodes,
        setSelectedNode
    ])

    const onNodeDoubleClick = useCallback((event: React.MouseEvent, node: Node) => {
        event.stopPropagation()
        const nodeData = (node.data || {}) as NodeData
        if (node.type === 'processorNode' && nodeData.processorId) {
            const aiInstanceId = typeof currentAI?.ai_instance_id === 'string'
                ? currentAI.ai_instance_id.trim()
                : ''
            openProcessorEditor(nodeData.processorId, aiInstanceId ? {
                connectorProfileUseSiteContext: {
                    aiInstanceId,
                    processorId: nodeData.processorId,
                    nodeId: node.id,
                },
            } : undefined)
            return
        }
        const inlineNodeTypes: Record<string, string> = {
            llmNode: 'llm_node',
            toolNode: 'tool_node',
            scriptNode: 'script_node',
            hitlNode: 'hitl_node',
            mergeNode: 'merge_node',
            apiNode: 'api_node',
            subgraphNode: 'subgraph_node',
            inputNode: 'input_node',
            outputNode: 'output_node',
            noteNode: 'note_node',
        }
        const nodeType = node.type ? inlineNodeTypes[node.type] : undefined
        if (nodeType) {
            let config: Record<string, unknown> = {}
            if (nodeType === 'llm_node') config = nodeData.llm_config || {}
            else if (nodeType === 'tool_node') config = { tool_name: nodeData.tool_name, ...nodeData.tool_config }
            else config = nodeData.config || {}
            openNodeConfigModal(node.id, nodeType, config)
            return
        }
        setSelectedNode(node as any)
    }, [currentAI?.ai_instance_id, openNodeConfigModal, openProcessorEditor, setSelectedNode])

    const onPaneClick = useCallback(() => {
        setSelectedNode(null)
        setSelectedEdge(null)
        setContextMenu(null)
        if (propertiesAutoFollowSelectionEnabled && propertiesPanelOpen) {
            closePropertiesPanel()
        }
    }, [
        closePropertiesPanel,
        propertiesAutoFollowSelectionEnabled,
        propertiesPanelOpen,
        setSelectedNode,
        setSelectedEdge
    ])

    const onDragOver = useCallback((event: React.DragEvent) => {
        event.preventDefault()
        event.dataTransfer.dropEffect = 'move'
    }, [])

    const onDrop = useCallback((event: React.DragEvent) => {
        event.preventDefault()
        const jsonData = event.dataTransfer.getData('application/json')
        if (!jsonData) return
        try {
            const data = JSON.parse(jsonData)
            const { item, type } = data
            const reactFlowBounds = event.currentTarget.getBoundingClientRect()
            const position = {
                x: event.clientX - reactFlowBounds.left - 90,
                y: event.clientY - reactFlowBounds.top - 40,
            }
            if (type === 'processor') {
                addNode({
                    nodeType: 'processor',
                    processorType: item.processor_type,
                    label: item.name,
                    processorId: item.processor_id,
                    position,
                } as any)
            } else if (type === 'tool') {
                addNode({
                    nodeType: 'tool_node',
                    label: item.display_name || item.name,
                    tool_name: item.name,
                    tool_config: {},
                    position,
                } as any)
            } else if (type === 'logicNode') {
                const inlineTemplate = getInlineNodeTemplateByNodeType(item.nodeType)
                addNode({
                    nodeType: item.nodeType || inlineTemplate?.nodeType,
                    label: item.name || inlineTemplate?.label || 'Logic Node',
                    config: item.config || inlineTemplate?.config || {},
                    position,
                } as any)
            }
        } catch (e) {
            console.error('Drop failed:', e)
        }
    }, [addNode])

    const handleAddNode = useCallback((type: string, _nodeType?: string, customPosition?: { x: number, y: number }) => {
        const position = customPosition || {
            x: 250 + (Math.random() * 50), // Reduced randomness, centered-ish
            y: 150 + (Math.random() * 50),
        }
        const template = getInlineNodeTemplate(type)
        if (template) {
            addNode({ ...template, position } as any)
        }
    }, [addNode])

    const handleOpenChat = useCallback(() => {
        openChatPanel()
        requestChatInputFocus({ source: 'graph_context_menu' })
    }, [openChatPanel])

    const handleContextMenuClose = useCallback(() => setContextMenu(null), [])

    // Reconstruct save handler for context menu
    const [saving, setSaving] = useState(false)
    const handleSave = useCallback(async () => {
        if (!currentAI) return
        setSaving(true)
        try {
            await saveGraphPipeline({ reason: 'context_menu' })
        } catch (error) {
            console.error('Failed to save pipeline:', error)
        } finally {
            setSaving(false)
        }
    }, [currentAI, saveGraphPipeline])

    const miniMapNodeColor = useCallback((node: Node) => {
        const type = (node.data as NodeData)?.nodeType || node.type
        if (type === 'llm_node' || type === 'llm') return nodeMenuColors.llm
        if (type === 'tool_node' || type === 'tool') return nodeMenuColors.tool
        if (type === 'script_node') return nodeMenuColors.script
        return uiColors.surface2
    }, [nodeMenuColors, uiColors])

    const minimapStyle = useMemo(() => ({ backgroundColor: 'var(--bg-secondary)' }), [])
    const isContextNodeEntry = useMemo(() => {
        if (contextMenu?.type !== 'node' || !contextMenu.nodeId) return false
        return renderNodes.some((node) => node.id === contextMenu.nodeId && !!node.data?.isEntry)
    }, [contextMenu, renderNodes])
    const minimapWidth = 180
    const minimapHeight = 120
    const minimapOffset = 16
    const minimapToggleHeight = 32

    // Memoize static/stable child components to prevent re-renders on every node drag
    const miniMapElement = useMemo(() => (
        !isMobileGraph && isMiniMapOpen ? (
            <MiniMap
                nodeColor={miniMapNodeColor}
                className="minimap-styled"
                maskColor={theme === 'dark' ? 'rgba(0, 0, 0, 0.4)' : 'rgba(255, 255, 255, 0.6)'}
                style={{
                    ...minimapStyle,
                    width: minimapWidth,
                    height: minimapHeight,
                    transform: `translateY(-${minimapToggleHeight + 8}px)`,
                }}
            />
        ) : null
    ), [isMiniMapOpen, isMobileGraph, miniMapNodeColor, theme, minimapStyle, minimapWidth, minimapHeight])

    const controlsElement = useMemo(() => (
        isMobileGraph ? null : <Controls position="bottom-left" className="controls-styled" />
    ), [isMobileGraph])

    const nodePaletteElement = useMemo(() => (
        <NodePalettePanel
            compact={isMobileGraph}
            onAddNode={handleAddNode}
            nodeMenuColors={nodeMenuColors as any}
        />
    ), [handleAddNode, isMobileGraph, nodeMenuColors])

    // Unmount safety (Optional cleanup if needed)
    const isMounted = useRef(true)
    useEffect(() => {
        return () => {
            isMounted.current = false
            if (typeof window !== 'undefined' && interactionReleaseTimerRef.current !== null) {
                window.clearTimeout(interactionReleaseTimerRef.current)
            }
            pendingLiveNodeChangesRef.current = []
            cancelPendingLiveNodeFrame()
            setGraphInteractionDomState(false)
        }
    }, [cancelPendingLiveNodeFrame, setGraphInteractionDomState])
    // Interaction quality is toggled outside React so pan/drag does not force a ReactFlow prop refresh.

    if (!currentAI) return <WelcomeView isActive={isActive} />

    // Dynamic Visualization Rendering
    const visualizationModule = getVisualization(graphVisualizationMode as any)

    if (visualizationModule) {
        const Canvas = visualizationModule.Canvas
        return (
            <div className={`w-full h-full relative graph-canvas-bg${isCanvasScoped ? ' graph-canvas-bg--canvas-scoped' : ''}${isMobileGraph ? ' graph-canvas-bg--mobile' : ''}`}>
                <Canvas
                    className="w-full h-full"
                    isActive={isActive}
                    aiInstanceId={typeof currentAI.ai_instance_id === 'string' ? currentAI.ai_instance_id : undefined}
                />
                <GraphToolbar
                    compact={isMobileGraph}
                    className="graph-toolbar-anchor absolute top-4 right-4"
                    aiOverride={aiOverride || null}
                />
                <div className="graph-run-panel-anchor absolute bottom-3 right-3 z-20">
                    <GraphRunPanel />
                </div>
            </div>
        )
    }

    // Workflow View (기본 React Flow 스타일)
    const canvasClassName = `w-full h-full relative graph-canvas-bg${isCanvasScoped ? ' graph-canvas-bg--canvas-scoped' : ''}${isMobileGraph ? ' graph-canvas-bg--mobile' : ''}`

    return (
        <div ref={graphCanvasRef} className={canvasClassName}>
            <ReactFlow
                nodes={processorRenderNodes}
                edges={expandedEdges}
                onNodesChange={handleNodesChange}
                onEdgesChange={onEdgesChange}
                onConnect={onConnect}
                onReconnect={(edge, connection) => reconnectEdge(
                    (edge.data as EdgeData)?._parentEdgeId || edge.id,
                    connection,
                    edge.target
                )}
                onNodeContextMenu={onNodeContextMenu}
                onNodeClick={onNodeClick}
                onNodeDoubleClick={onNodeDoubleClick}
                onPaneClick={onPaneClick}
                onPaneContextMenu={onPaneContextMenu}
                onMove={beginGraphInteraction}
                onMoveEnd={endGraphInteraction}
                onNodeDrag={beginGraphInteraction}
                onNodeDragStop={endGraphInteraction}
                onEdgeClick={onEdgeClick}
                onEdgeDoubleClick={onEdgeDoubleClick}
                onKeyDown={onKeyDown}
                onDragOver={onDragOver}
                onDrop={onDrop}
                nodeTypes={nodeTypes}
                edgeTypes={edgeTypes}

                fitView

                fitViewOptions={isMobileGraph ? { padding: 0.2, maxZoom: 0.9 } : undefined}
                connectionRadius={36}
                // NOTE(perf, 2026-01-27): Do not re-enable onlyRenderVisibleElements here.
                // It caused edge paths to jump/warp during viewport pan in previous optimization attempts.
                defaultEdgeOptions={defaultEdgeOptions}
                proOptions={proOptions}
                // React Scan showed frequent ReactFlow/A11yDescriptions work during graph interaction.
                // This graph surface is mouse-first in the studio, so we can skip React Flow's keyboard a11y layer here.
                disableKeyboardA11y
            >
                {miniMapElement}
                {controlsElement}

                <GraphContextMenu
                    onClose={handleContextMenuClose}
                    contextMenu={contextMenu}
                    onDuplicateNode={handleDuplicateNode}
                    onCopyNode={handleCopyNode}
                    onPasteNode={handlePasteNode}
                    clipboardLabel={clipboardEntry
                        ? String(clipboardEntry.node.data.label || clipboardEntry.node.nodeType)
                        : ''}
                    canPaste={!!clipboardEntry}
                    isPasting={isPasting}
                    onSetEntryNode={handleSetEntryNode}
                    onDeleteNode={handleDeleteNode}
                    isEntryNode={isContextNodeEntry}
                    onAddNode={handleAddNode}
                    onOpenChat={handleOpenChat}
                    onSave={handleSave}
                    isSaving={saving}
                />

                <EdgeTypeModal
                    isOpen={edgeModalOpen}
                    onClose={handleEdgeModalClose}
                    onSelect={handleEdgeTypeSelect}
                    position={modalPosition}
                    compatibility={compatibility}
                    isCheckingCompatibility={isCheckingCompatibility}
                    sourceNodeLabel={connectionNodeLabels.source}
                    targetNodeLabel={connectionNodeLabels.target}
                />
            </ReactFlow>

            {/* Overlay UI (kept outside ReactFlow to avoid Panel re-renders on pan/zoom) */}
            <ConnectionModeOverlay />
            <div className="graph-node-palette-anchor absolute top-3 left-3 z-20">
                {nodePaletteElement}
            </div>
            <div className="graph-toolbar-anchor absolute top-3 right-3 z-20 flex gap-2">
                <GraphToolbar compact={isMobileGraph} aiOverride={aiOverride || null} />
            </div>
            {pasteNotice && (
                <div
                    role="status"
                    aria-live="polite"
                    className={`absolute top-3 left-1/2 z-20 -translate-x-1/2 max-w-[min(28rem,calc(100%-1.5rem))] rounded-lg border px-3 py-2 text-xs shadow-lg ${
                        pasteNotice.tone === 'error'
                            ? 'border-red-500/20 bg-red-500/10 text-red-300'
                            : 'border-emerald-500/20 bg-emerald-500/10 text-emerald-300'
                    }`}
                >
                    {pasteNotice.text}
                </div>
            )}
            <div className="graph-run-panel-anchor absolute bottom-3 right-3 z-20">
                <GraphRunPanel />
            </div>
            {!isMobileGraph && (
                <div
                    className="graph-minimap-toggle-anchor absolute z-20"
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
            )}
        </div>
    )
}

export default memo(GraphEditor)
