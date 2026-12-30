/**
 * Graph Store - 그래프 상태 관리 (nodes, edges, triggers)
 */
import type { StateCreator } from 'zustand'
import { createStore, type StoreApi } from 'zustand/vanilla'
import { addEdge, applyNodeChanges, applyEdgeChanges } from '@xyflow/react'
import type { Node, Edge, Connection, NodeChange, EdgeChange } from '@xyflow/react'
import { telemetry } from '../services/telemetry'
import { edgeTypeToCssVarValue } from '../utils/edgeTypeUtils'
import { normalizeResponseSegments, type ResponseSegments } from '../types/responseSegments'

// ============================================
// Utilities
// ============================================

/** 고유 ID Create (timestamp + random suffix) */
let idCounter = 0
function generateUniqueId(prefix: string): string {
  idCounter = (idCounter + 1) % 10000
  return `${prefix}_${Date.now()}_${idCounter}_${Math.random().toString(36).slice(2, 6)}`
}

// ============================================
// Types
// ============================================

export interface NodeData {
  label: string
  nodeType: string
  processorId?: string
  processorType?: string
  tool_name?: string
  tool_config?: Record<string, unknown>
  llm_config?: LLMConfig | null
  config?: Record<string, unknown>
  isEntry?: boolean
  isTerminal?: boolean
  isTerminalManual?: boolean
  responseSegments?: ResponseSegments
  [key: string]: unknown
}

export interface NodeMeta {
  label: string
  nodeType?: string
}

export interface AwaitDependency {
  nodeId: string
  label: string
  nodeType?: string
}

export interface LLMConfig {
  model?: string
  provider?: string
  temperature?: number
  top_p?: number
  max_tokens?: number
  max_iterations?: number
  input_token_limit?: number
  top_k?: number
  [key: string]: unknown
}

export interface EdgeData {
  edgeType: EdgeType
  renderStyle?: 'bezier' | 'smoothstep'
  targets?: string[] | Record<string, SelectiveTarget>
  conditions?: ConditionEntry[]
  strategy?: string
  exit_node_id?: string
  default_node_id?: string
  evaluation_mode?: string
  fallback_node_id?: string
  selection_mode?: string
  max_iterations?: number
  exit_condition?: string
  break_condition?: string
  merge_node_id?: string
  merge_node?: string
  merge_target?: string
  aggregation_mode?: string
  timeout_seconds?: number
  timeout?: number
  continue_on_error?: boolean
  max_concurrent?: number
  [key: string]: unknown
}

export interface ConditionEntry {
  condition?: { field: string; operator: string; value: string }
  target?: string
  name?: string
}

export interface SelectiveTarget {
  node_id: string
  mode?: string
}

export type EdgeType = 'linear' | 'conditional' | 'parallel' | 'selective' | 'cyclic' | 'error' | 'interrupt' | 'routing' | 'await' | (string & {})

export interface Trigger {
  trigger_id: string
  enabled?: boolean
  [key: string]: unknown
}

export interface ConnectionMode {
  active: boolean
  sourceNodeId: string | null
  sourceHandleId: string | null
  edgeType: EdgeType | null
  selectedTargets: string[]
  showEdgeTypeSelector: boolean
  selectorPosition: { x: number; y: number; top?: number }
}

export interface EdgeStyle {
  stroke: string
  animated: boolean
  strokeDasharray?: string
}

export interface PipelineNode {
  x: number
  y: number
  type: string
  label: string
  is_terminal?: boolean
  response_segments?: ResponseSegments
  processor_id?: string
  processor_type?: string
  tool_name?: string
  tool_config?: Record<string, unknown>
  model?: string
  provider?: string
  config?: Record<string, unknown>
  llm_config?: LLMConfig
  [key: string]: unknown
}

export interface PipelineEdge {
  id: string
  source: string
  target: string
  type: string
  source_handle?: string
  target_handle?: string
  targets?: string[] | Record<string, SelectiveTarget>
  routes?: Record<string, string | SelectiveTarget>
  conditions?: ConditionEntry[]
  strategy?: string
  cycle_strategy?: string
  exit_node_id?: string
  exit_node?: string
  default_node_id?: string
  evaluation_mode?: string
  fallback_node_id?: string
  selection_mode?: string
  max_iterations?: number
  exit_condition?: string
  merge_node_id?: string
  merge_node?: string
  merge_target?: string
  aggregation_mode?: string
  timeout_seconds?: number
  timeout?: number
  continue_on_error?: boolean
  max_concurrent?: number
  data?: EdgeData
  [key: string]: unknown
}

export interface CognitivePipeline {
  nodes: Record<string, PipelineNode>
  edges: PipelineEdge[]
  entry_node_id?: string
  triggers?: Trigger[]
}

export interface GraphState {
  nodes: Node<NodeData>[]
  edges: Edge<EdgeData>[]
  triggers: Trigger[]
  nodeStatuses: Record<string, string>
  activeEdges: Set<string>
  nodeMetaMap: Record<string, NodeMeta>
  awaitDependencyMap: Record<string, AwaitDependency[]>
  selectedNode: Node<NodeData> | null
  selectedEdge: Edge<EdgeData> | null
  connectionMode: ConnectionMode
  editModeEnabled: boolean
}

export interface GraphActions {
  setNodes: (nodes: Node<NodeData>[]) => void
  setEdges: (edges: Edge<EdgeData>[]) => void
  setTriggers: (triggers: Trigger[]) => void
  resetExecutionState: () => void
  scheduleExecutionReset: (delayMs?: number) => void
  setNodeStatus: (nodeId: string, status: string) => void
  activateEdge: (source: string, target: string) => void
  onNodesChange: (changes: NodeChange[]) => void
  onEdgesChange: (changes: EdgeChange[]) => void
  onConnect: (connection: Connection) => void
  reconnectEdge: (edgeId: string, connection: Connection, previousTarget?: string) => void
  addTrigger: (trigger: Trigger) => void
  updateTrigger: (triggerId: string, data: Partial<Trigger>) => void
  removeTrigger: (triggerId: string) => void
  addEdgeWithType: (connection: Connection, edgeType: EdgeType) => void
  removeEdge: (edgeId: string) => void
  recalculateTerminalNodes: () => void
  addNode: (node: Partial<Node<NodeData>> & { nodeType?: string; processorId?: string; processorType?: string; label?: string }) => Node<NodeData>
  duplicateNode: (nodeId: string) => Node<NodeData> | null
  removeNode: (nodeId: string) => void
  setEntryNode: (nodeId: string) => void
  updateNode: (nodeId: string, data: Partial<NodeData>) => void
  setSelectedNode: (node: Node<NodeData> | null) => void
  setSelectedEdge: (edge: Edge<EdgeData> | null) => void
  updateEdge: (edgeId: string, data: Partial<EdgeData>) => void
  changeEdgeType: (edgeId: string, newType: EdgeType) => void
  loadGraph: (cognitivePipeline: CognitivePipeline | null) => void
  exportGraph: () => CognitivePipeline
  handleGraphExecutionEvent: (eventType: string, data: Record<string, unknown>) => void
  handleGraphSSEEvent: (eventType: string, data: Record<string, unknown>) => void
  setEditMode: (enabled: boolean) => void
  startConnectionMode: (nodeId: string, handleId: string, position?: ConnectionMode['selectorPosition']) => void
  selectConnectionEdgeType: (edgeType: EdgeType) => void
  selectConnectionTarget: (nodeId: string) => boolean
  completeConnection: () => void
  cancelConnectionMode: () => void
  updateAllEdgesRenderType: (renderType: 'bezier' | 'smoothstep') => void
}

export type GraphStore = GraphState & GraphActions

// Extended store type for accessing edgeStyle from UI store
interface ExtendedStore extends GraphStore {
  edgeStyle?: 'bezier' | 'smoothstep'
}

export type GraphEdgeStyle = 'bezier' | 'smoothstep'
export type GraphVisualizationMode = 'workflow' | 'signalflow' | 'cascade'

export interface GraphScopedUIState {
  edgeStyle: GraphEdgeStyle
  setEdgeStyle: (style: GraphEdgeStyle) => void
  toggleEdgeStyle: () => void
  graphVisualizationMode: GraphVisualizationMode
  setGraphVisualizationMode: (mode: GraphVisualizationMode) => void
  toggleGraphVisualizationMode: () => void
}

export type GraphScopedStore = GraphStore & GraphScopedUIState
export type GraphScopedStoreApi = StoreApi<GraphScopedStore>

export interface CreateGraphStoreOptions {
  edgeStyle?: GraphEdgeStyle
  graphVisualizationMode?: GraphVisualizationMode
}

const normalizeGraphEdgeStyle = (value: unknown): GraphEdgeStyle => (
  value === 'smoothstep' ? 'smoothstep' : 'bezier'
)

const normalizeGraphVisualizationMode = (value: unknown): GraphVisualizationMode => (
  value === 'signalflow' || value === 'cascade' ? value : 'workflow'
)

// ============================================
// Constants & Helpers
// ============================================

const EXECUTION_RESET_DELAY_MS = 4000
const EDGE_FLOW_DURATION_MS = 1000

const scheduleFrame = (callback: () => void): number => {
  if (typeof window === 'undefined' || typeof window.requestAnimationFrame !== 'function') {
    return setTimeout(callback, 0) as unknown as number
  }
  return window.requestAnimationFrame(callback)
}

const cancelFrame = (id: number) => {
  if (typeof window === 'undefined' || typeof window.cancelAnimationFrame !== 'function') {
    clearTimeout(id)
    return
  }
  window.cancelAnimationFrame(id)
}

export const buildEdgeKey = (source: string, target: string): string => `${source}::${target}`

const buildNodeMetaMap = (nodes: Node<NodeData>[]): Record<string, NodeMeta> => {
  const map: Record<string, NodeMeta> = {}
  nodes.forEach((node) => {
    map[node.id] = {
      label: node.data?.label || node.id,
      nodeType: (node.data?.nodeType as string | undefined) || node.type,
    }
  })
  return map
}

const buildAwaitDependencyMap = (
  edges: Edge<EdgeData>[],
  nodeMetaMap: Record<string, NodeMeta>
): Record<string, AwaitDependency[]> => {
  const map: Record<string, AwaitDependency[]> = {}
  edges.forEach((edge) => {
    const edgeType = (edge.data as EdgeData | undefined)?.edgeType
    if (edgeType !== 'await') return
    const sourceId = edge.source
    const targetId = edge.target
    if (!sourceId || !targetId) return
    const sourceMeta = nodeMetaMap[sourceId]
    const entry: AwaitDependency = {
      nodeId: sourceId,
      label: sourceMeta?.label || sourceId,
      nodeType: sourceMeta?.nodeType,
    }
    if (!map[targetId]) {
      map[targetId] = [entry]
    } else {
      map[targetId].push(entry)
    }
  })
  return map
}

const ensureSingleEntryNode = (
  nodes: Node<NodeData>[],
  preferredNodeId?: string
): Node<NodeData>[] => {
  if (nodes.length === 0) return nodes

  const hasPreferred = !!(preferredNodeId && nodes.some((node) => node.id === preferredNodeId))
  let entryNodeId: string | null = hasPreferred ? preferredNodeId! : null

  if (!entryNodeId) {
    const currentEntry = nodes.find((node) => !!node.data?.isEntry)
    entryNodeId = currentEntry?.id || nodes[0].id
  }

  let changed = false
  const normalizedNodes = nodes.map((node) => {
    const shouldBeEntry = node.id === entryNodeId
    if (!!node.data?.isEntry === shouldBeEntry) return node
    changed = true
    return {
      ...node,
      data: {
        ...node.data,
        isEntry: shouldBeEntry,
      },
    }
  })

  return changed ? normalizedNodes : nodes
}

// Helper: normalize parallel edge targets to array of node IDs without dropping malformed input
const extractParallelTargetId = (value: unknown, source: string): string => {
  if (typeof value === 'string') {
    const normalized = value.trim()
    if (normalized) return normalized
  } else if (typeof value === 'object' && value !== null && !Array.isArray(value)) {
    const target = value as Record<string, unknown>
    for (const key of ['node_id', 'target', 'id', 'next']) {
      if (typeof target[key] === 'string' && target[key].trim()) return target[key].trim()
    }
  }
  throw new Error(
    `Invalid parallel target in ${source}: expected a non-empty node ID string ` +
    'or target object with node_id/target/id/next'
  )
}

const normalizeParallelTargets = (targets: unknown, source = 'parallel targets'): string[] => {
  if (targets === null || targets === undefined) return []

  let values: unknown[]
  if (Array.isArray(targets)) {
    values = targets
  } else if (typeof targets === 'object') {
    const target = targets as Record<string, unknown>
    const isStructuredTarget = ['node_id', 'target', 'id', 'next'].some((key) => key in target)
    values = isStructuredTarget ? [target] : Object.values(target)
  } else {
    values = [targets]
  }

  return values.map((value) => extractParallelTargetId(value, source))
}


const resolveCompatibleParallelTargets = (
  candidates: Array<[string, unknown, 'plural' | 'singular']>
): string[] => {
  const normalizeCandidate = ([source, value]: [string, unknown]) => {
    const normalized = normalizeParallelTargets(value, source)
    if (normalized.length === 0) {
      throw new Error(`Parallel target field ${source} must define at least one valid target`)
    }
    return [source, normalized] as const
  }
  const plural = candidates
    .filter(([, value, kind]) => kind === 'plural' && value !== undefined)
    .map(([source, value]) => normalizeCandidate([source, value]))
  const singular = candidates
    .filter(([, value, kind]) => kind === 'singular' && value !== undefined)
    .map(([source, value]) => {
      const candidate = normalizeCandidate([source, value])
      if (candidate[1].length !== 1) {
        throw new Error(`Parallel singular target field ${source} must resolve to exactly one target`)
      }
      return candidate
    })

  const sequencesMatch = (left: string[], right: string[]) =>
    left.length === right.length && left.every((value, index) => value === right[index])

  const active = plural.length > 0 ? plural : singular
  if (active.length === 0) return []
  const [firstSource, resolved] = active[0]
  const conflicts = active.slice(1).filter(([, value]) => !sequencesMatch(value, resolved))
  if (plural.length > 0) {
    const expectedSingular = resolved.slice(0, 1)
    conflicts.push(...singular.filter(([, value]) => !sequencesMatch(value, expectedSingular)))
  }
  if (conflicts.length > 0) {
    const rendered = [[firstSource, resolved] as const, ...conflicts]
      .map(([source, value]) => `${source}=${JSON.stringify(value)}`)
      .join(', ')
    throw new Error(`Conflicting parallel targets values across canonical/legacy fields: ${rendered}`)
  }
  return [...resolved]
}

const SUPPORTED_PARALLEL_AGGREGATION_MODES = ['wait_all', 'merge', 'first_completed', 'race'] as const
type ParallelAggregationMode = typeof SUPPORTED_PARALLEL_AGGREGATION_MODES[number]

const normalizeParallelAggregationMode = (value: unknown, source: string): ParallelAggregationMode => {
  if (typeof value !== 'string' || !value.trim()) {
    throw new Error(`Parallel aggregation_mode in ${source} must be a non-empty string`)
  }
  const normalized = value.trim().toLowerCase()
  if (!SUPPORTED_PARALLEL_AGGREGATION_MODES.includes(normalized as ParallelAggregationMode)) {
    throw new Error(
      `Unknown parallel aggregation_mode '${normalized}' in ${source}; supported modes: ` +
      SUPPORTED_PARALLEL_AGGREGATION_MODES.join(', ')
    )
  }
  return normalized as ParallelAggregationMode
}

const resolveCompatibleParallelAggregationMode = (
  candidates: Array<[string, unknown]>
): ParallelAggregationMode | undefined => {
  const present = candidates.filter(([, value]) => value !== undefined)
  if (present.length === 0) return undefined
  const normalized = present.map(([source, value]) => [source, normalizeParallelAggregationMode(value, source)] as const)
  const [firstSource, firstValue] = normalized[0]
  const conflict = normalized.slice(1).find(([, value]) => value !== firstValue)
  if (conflict) {
    const [conflictSource, conflictValue] = conflict
    throw new Error(
      'Conflicting parallel aggregation_mode values across canonical/legacy fields: ' +
      `${firstSource}=${JSON.stringify(firstValue)}, ${conflictSource}=${JSON.stringify(conflictValue)}`
    )
  }
  return firstValue
}

const normalizeParallelContinueOnError = (value: unknown, source: string): boolean => {
  if (typeof value !== 'boolean') {
    throw new Error(`Parallel continue_on_error in ${source} must be a boolean`)
  }
  return value
}

const resolveCompatibleParallelContinueOnError = (
  candidates: Array<[string, unknown]>
): boolean | undefined => {
  const present = candidates.filter(([, value]) => value !== undefined)
  if (present.length === 0) return undefined
  const normalized = present.map(([source, value]) => [source, normalizeParallelContinueOnError(value, source)] as const)
  const [firstSource, firstValue] = normalized[0]
  const conflict = normalized.slice(1).find(([, value]) => value !== firstValue)
  if (conflict) {
    const [conflictSource, conflictValue] = conflict
    throw new Error(
      'Conflicting parallel continue_on_error values across canonical/legacy fields: ' +
      `${firstSource}=${JSON.stringify(firstValue)}, ${conflictSource}=${JSON.stringify(conflictValue)}`
    )
  }
  return firstValue
}

const resolveCompatibleParallelValue = <T>(
  settingName: string,
  candidates: Array<[string, T | null | undefined]>
): T | undefined => {
  const present = candidates.filter((candidate): candidate is [string, T] => candidate[1] !== undefined && candidate[1] !== null)
  if (present.length === 0) return undefined
  const [firstSource, firstValue] = present[0]
  const valuesMatch = (left: T, right: T) => Object.is(left, right)
  const conflict = present.slice(1).find(([, value]) => !valuesMatch(value, firstValue))
  if (conflict) {
    const [conflictSource, conflictValue] = conflict
    throw new Error(
      `Conflicting parallel ${settingName} values across canonical/legacy fields: ` +
      `${firstSource}=${JSON.stringify(firstValue)}, ${conflictSource}=${JSON.stringify(conflictValue)}`
    )
  }
  return firstValue
}

// Helper: normalize selective edge targets/routes to object mapping
const normalizeSelectiveTargets = (targets: unknown): Record<string, SelectiveTarget> => {
  if (!targets) return {}
  if (Array.isArray(targets)) {
    const normalized: Record<string, SelectiveTarget> = {}
    targets.forEach((t, idx) => {
      if (typeof t === 'object' && t !== null && 'node_id' in t) {
        const item = t as { node_id: string; mode?: string }
        normalized[`route_${idx + 1}`] = { node_id: item.node_id, mode: item.mode || 'delegate' }
      } else if (typeof t === 'string' && t) {
        normalized[`route_${idx + 1}`] = { node_id: t, mode: 'delegate' }
      }
    })
    return normalized
  }
  if (typeof targets === 'string') {
    return { route_1: { node_id: targets, mode: 'delegate' } }
  }
  if (typeof targets === 'object' && targets !== null) {
    const normalized: Record<string, SelectiveTarget> = {}
    Object.entries(targets as Record<string, unknown>).forEach(([key, value]) => {
      if (typeof value === 'object' && value !== null && 'node_id' in value) {
        const item = value as { node_id: string; mode?: string }
        normalized[key] = { node_id: item.node_id, mode: item.mode || 'delegate' }
      } else if (typeof value === 'string' && value) {
        normalized[key] = { node_id: value, mode: 'delegate' }
      }
    })
    return normalized
  }
  return {}
}

const pruneEdgeDataForType = (edgeType: EdgeType, data: Partial<EdgeData> = {}): Partial<EdgeData> => {
  switch (edgeType) {
    case 'parallel':
      return {
        edgeType,
        targets: data.targets,
        merge_node_id: data.merge_node_id,
        aggregation_mode: data.aggregation_mode,
        timeout_seconds: data.timeout_seconds,
        continue_on_error: data.continue_on_error,
        max_concurrent: data.max_concurrent,
      }
    case 'conditional':
      return {
        edgeType,
        conditions: data.conditions,
        default_node_id: data.default_node_id,
        evaluation_mode: data.evaluation_mode,
      }
    case 'selective':
      return {
        edgeType,
        targets: data.targets,
        fallback_node_id: data.fallback_node_id,
        selection_mode: data.selection_mode,
      }
    case 'cyclic':
      return {
        edgeType,
        strategy: data.strategy,
        exit_node_id: data.exit_node_id,
        max_iterations: data.max_iterations,
        conditions: data.conditions,
        exit_condition: data.exit_condition,
        break_condition: data.break_condition,
        timeout_seconds: data.timeout_seconds,
      }
    case 'linear':
      return { edgeType }
    case 'await':
    case 'error':
    case 'interrupt':
    case 'routing':
    default:
      return { edgeType, ...data }
  }
}

const filterOrphanedEdges = (edges: Edge<EdgeData>[], nodes: Node<NodeData>[]) => {
  const nodeIds = new Set(nodes.map((node) => node.id))
  const seen = new Set<string>()
  return edges.filter((edge) => {
    if (!edge.source || !edge.target) return false
    if (!nodeIds.has(edge.source) || !nodeIds.has(edge.target)) return false
    // Equal endpoints do not imply equal conditions or execution policy.
    const dedupeKey = edge.id
    if (seen.has(dedupeKey)) {
      return false
    }
    seen.add(dedupeKey)
    return true
  })
}

const normalizeInputNodeConfig = (
  config: Record<string, unknown> | undefined
): Record<string, unknown> | undefined => {
  if (!config) return config
  if (config.default_value !== '') return config
  return { ...config, default_value: null }
}

const buildEdgeDataForType = (
  edgeType: EdgeType,
  baseData: Partial<EdgeData> = {},
  connection: Connection | null = null
): EdgeData => {
  const data: EdgeData = { ...baseData, edgeType }
  const connectionTarget = connection?.target

  if (edgeType === 'parallel') {
    const fallbackTargets = connectionTarget ? [connectionTarget] : []
    data.targets = normalizeParallelTargets(data.targets ?? fallbackTargets)
  }

  if (edgeType === 'conditional') {
    const hasConditions = Array.isArray(data.conditions) && data.conditions.length > 0
    if (!hasConditions && connectionTarget) {
      data.conditions = [{
        condition: { field: 'output', operator: '==', value: '' },
        target: connectionTarget,
        name: 'condition_1',
      }]
    }
  }

  if (edgeType === 'selective') {
    const hasTargets = data.targets && typeof data.targets === 'object' && Object.keys(data.targets).length > 0
    if (!hasTargets && connectionTarget) {
      data.targets = { route_1: { node_id: connectionTarget, mode: 'delegate' } }
    }
  }

  return data
}

/**
 * 엣지 타입별 스타일 정의 (CSS 변수 사용으로 테마 대응)
 */
export const EDGE_STYLES: Record<EdgeType | string, EdgeStyle> = {
  linear: {
    stroke: edgeTypeToCssVarValue('linear'),
    animated: false,
    strokeDasharray: undefined,
  },
  await: {
    stroke: edgeTypeToCssVarValue('await'),
    animated: false,
    strokeDasharray: '6,4',
  },
  conditional: {
    stroke: edgeTypeToCssVarValue('conditional'),
    animated: false,
    strokeDasharray: '5,5',
  },
  parallel: {
    stroke: edgeTypeToCssVarValue('parallel'),
    animated: true,
    strokeDasharray: undefined,
  },
  selective: {
    stroke: edgeTypeToCssVarValue('selective'),
    animated: true,
    strokeDasharray: '10,5',
  },
  cyclic: {
    stroke: edgeTypeToCssVarValue('cyclic'),
    animated: true,
    strokeDasharray: undefined,
  },
  error: {
    stroke: edgeTypeToCssVarValue('error'),
    animated: false,
    strokeDasharray: '4,3',
  },
  interrupt: {
    stroke: edgeTypeToCssVarValue('interrupt'),
    animated: false,
    strokeDasharray: '2,4',
  },
  routing: {
    stroke: edgeTypeToCssVarValue('routing'),
    animated: true,
    strokeDasharray: '8,4',
  },
}

/**
 * 엣지 스타일 Create 헬퍼
 */
export const buildEdgeStyle = (
  edgeType: EdgeType | string,
  renderType: 'bezier' | 'smoothstep' = 'bezier'
): {
  type: string
  animated: boolean
  style: Record<string, unknown>
  label?: string
  labelStyle: Record<string, unknown>
  labelBgStyle: Record<string, unknown>
} => {
  const style = EDGE_STYLES[edgeType] || {
    stroke: edgeTypeToCssVarValue(edgeType),
    animated: false,
  }
  const reactFlowType = renderType === 'bezier' ? 'default' : 'smoothstep'
  return {
    type: reactFlowType,
    animated: style.animated,
    style: {
      stroke: style.stroke,
      strokeWidth: 2,
      ...(style.strokeDasharray && { strokeDasharray: style.strokeDasharray }),
    },
    label: edgeType !== 'linear' ? edgeType : undefined,
    labelStyle: { fill: style.stroke, fontWeight: 500, fontSize: 10 },
    labelBgStyle: { fill: 'var(--bg-secondary)', fillOpacity: 0.9 },
  }
}

// ============================================
// Slice Creator
// ============================================

export const createGraphSlice: StateCreator<ExtendedStore, [], [], GraphStore> = (set, get) => {
  const edgeActivityTimers = new Map<string, ReturnType<typeof setTimeout>>()
  let executionResetTimer: ReturnType<typeof setTimeout> | null = null
  const pendingNodeCoalescedByKey = new Map<string, NodeChange>()
  const pendingNodeStructuralChanges: NodeChange[] = []
  const pendingEdgeCoalescedByKey = new Map<string, EdgeChange>()
  const pendingEdgeStructuralChanges: EdgeChange[] = []
  let nodeChangeRaf: number | null = null
  let edgeChangeRaf: number | null = null

  return ({
  // 그래프 상태
  nodes: [],
  edges: [],
  triggers: [],
  nodeStatuses: {},
  activeEdges: new Set(),
  nodeMetaMap: {},
  awaitDependencyMap: {},

  setNodes: (nodes) => {
    const nodeMetaMap = buildNodeMetaMap(nodes)
    set({
      nodes,
      nodeMetaMap,
      awaitDependencyMap: buildAwaitDependencyMap(get().edges, nodeMetaMap),
    })
    // Update performance metrics
    telemetry.setGauge('nodes', nodes.length)
  },
  setEdges: (edges) => {
    const nodeMetaMap = get().nodeMetaMap
    set({
      edges,
      awaitDependencyMap: buildAwaitDependencyMap(edges, nodeMetaMap),
    })
    // Update performance metrics
    telemetry.setGauge('edges', edges.length)
  },
  setTriggers: (triggers) => set({ triggers }),

  resetExecutionState: () => {
    if (executionResetTimer) {
      clearTimeout(executionResetTimer)
      executionResetTimer = null
    }
    edgeActivityTimers.forEach((timer) => clearTimeout(timer))
    edgeActivityTimers.clear()
    set({ nodeStatuses: {}, activeEdges: new Set() })
  },

  scheduleExecutionReset: (delayMs = EXECUTION_RESET_DELAY_MS) => {
    if (executionResetTimer) {
      clearTimeout(executionResetTimer)
    }
    executionResetTimer = setTimeout(() => {
      edgeActivityTimers.forEach((timer) => clearTimeout(timer))
      edgeActivityTimers.clear()
      set({ nodeStatuses: {}, activeEdges: new Set() })
    }, delayMs)
  },

  setNodeStatus: (nodeId, status) => set((state) => ({
    nodeStatuses: { ...state.nodeStatuses, [nodeId]: status },
  })),

  activateEdge: (source, target) => {
    if (!source || !target) return
    const edgeKey = buildEdgeKey(source, target)

    // Optimization: Check before update to prevent unnecessary re-renders
    const currentActive = get().activeEdges
    if (!currentActive.has(edgeKey)) {
      set((state) => {
        const next = new Set(state.activeEdges)
        next.add(edgeKey)
        // Update performance metrics
        telemetry.setGauge('animations', next.size)
        return { activeEdges: next }
      })
    }

    // Reset timer regardless (extend active duration)
    if (edgeActivityTimers.has(edgeKey)) {
      clearTimeout(edgeActivityTimers.get(edgeKey)!)
    }
    edgeActivityTimers.set(edgeKey, setTimeout(() => {
      set((state) => {
        // Optimization: Check if it still exists before deleting
        if (!state.activeEdges.has(edgeKey)) return {}
        const next = new Set(state.activeEdges)
        next.delete(edgeKey)
        // Update performance metrics
        telemetry.setGauge('animations', next.size)
        return { activeEdges: next }
      })
      edgeActivityTimers.delete(edgeKey)
    }, EDGE_FLOW_DURATION_MS))
  },

  // React Flow 이벤트 핸들러
  onNodesChange: (changes) => {
    changes.forEach((change) => {
      const changeId = (change as { id?: string }).id
      if (
        changeId
        && (change.type === 'position' || change.type === 'dimensions' || change.type === 'select')
      ) {
        pendingNodeCoalescedByKey.set(`${change.type}:${changeId}`, change)
        return
      }
      pendingNodeStructuralChanges.push(change)
    })

    if (nodeChangeRaf !== null) return

    nodeChangeRaf = scheduleFrame(() => {
      nodeChangeRaf = null
      if (pendingNodeStructuralChanges.length === 0 && pendingNodeCoalescedByKey.size === 0) return

      const changesToApply: NodeChange[] = [
        ...pendingNodeStructuralChanges,
        ...pendingNodeCoalescedByKey.values(),
      ]
      pendingNodeStructuralChanges.length = 0
      pendingNodeCoalescedByKey.clear()

      const nextNodes = applyNodeChanges(changesToApply, get().nodes) as Node<NodeData>[]
      set({ nodes: nextNodes })
    })
  },

  onEdgesChange: (changes) => {
    changes.forEach((change) => {
      const changeId = (change as { id?: string }).id
      if (change.type === 'select' && changeId) {
        pendingEdgeCoalescedByKey.set(`select:${changeId}`, change)
        return
      }
      pendingEdgeStructuralChanges.push(change)
    })

    if (edgeChangeRaf !== null) return

    edgeChangeRaf = scheduleFrame(() => {
      edgeChangeRaf = null
      if (pendingEdgeStructuralChanges.length === 0 && pendingEdgeCoalescedByKey.size === 0) return

      const changesToApply: EdgeChange[] = [
        ...pendingEdgeStructuralChanges,
        ...pendingEdgeCoalescedByKey.values(),
      ]
      const shouldRefresh = pendingEdgeStructuralChanges.some((change) => change.type !== 'select')
      pendingEdgeStructuralChanges.length = 0
      pendingEdgeCoalescedByKey.clear()

      const nextEdges = applyEdgeChanges(changesToApply, get().edges) as Edge<EdgeData>[]

      if (shouldRefresh) {
        const nodeMetaMap = get().nodeMetaMap
        set({ edges: nextEdges, awaitDependencyMap: buildAwaitDependencyMap(nextEdges, nodeMetaMap) })
        return
      }
      set({ edges: nextEdges })
    })
  },

  onConnect: (connection) => {
    const edgeStyle = get().edgeStyle || 'bezier'
    const reactFlowType = edgeStyle === 'bezier' ? 'default' : 'smoothstep'
    set({
      edges: addEdge({
        ...connection,
        type: reactFlowType,
        animated: true,
        style: { stroke: 'var(--edge-linear)' },
        data: { edgeType: 'linear' },
      }, get().edges) as Edge<EdgeData>[],
    })
  },

  reconnectEdge: (edgeId, connection, previousTarget) => {
    if (!connection.source || !connection.target) return
    const state = get()
    if (!state.nodes.some((node) => node.id === connection.source) ||
        !state.nodes.some((node) => node.id === connection.target)) return
    const edge = state.edges.find((item) => item.id === edgeId)
    if (!edge) return
    const oldTarget = previousTarget || edge.target
    const newTarget = connection.target
    const data: EdgeData = { ...edge.data, edgeType: edge.data?.edgeType || 'linear' }
    const replaceSelector = (value: unknown): unknown => {
      if (value === oldTarget) return newTarget
      if (!value || typeof value !== 'object' || Array.isArray(value)) return value
      const selector = { ...value as Record<string, unknown> }
      for (const key of ['node_id', 'target', 'id', 'next']) {
        if (selector[key] === oldTarget) selector[key] = newTarget
      }
      return selector
    }
    for (const key of ['targets', 'routes', 'options']) {
      const value = data[key]
      if (Array.isArray(value)) data[key] = value.map(replaceSelector)
      else if (value && typeof value === 'object') {
        data[key] = Object.fromEntries(Object.entries(value).map(([name, target]) => [name, replaceSelector(target)]))
      }
    }
    if (data.conditions) data.conditions = data.conditions.map((condition) => ({
      ...condition, ...(condition.target === oldTarget ? { target: newTarget } : {}),
    }))
    for (const key of ['target', 'target_node_id', 'default_node_id', 'fallback_node_id', 'fallback',
      'exit_node_id', 'exit_node', 'error_node_id', 'error_node', 'continue_node_id', 'continue_node', 'reject_node_id', 'reject_node']) {
      if (data[key] === oldTarget) data[key] = newTarget
    }
    const nextEdge = { ...edge, ...connection, data }
    const edges = state.edges.map((item) => item.id === edgeId ? nextEdge : item)
    set({ edges, awaitDependencyMap: buildAwaitDependencyMap(edges, state.nodeMetaMap),
      selectedEdge: state.selectedEdge?.id === edgeId ? nextEdge : state.selectedEdge })
    get().recalculateTerminalNodes()
  },

  // 트리거 관리
  addTrigger: (trigger) => {
    set({ triggers: [...get().triggers, trigger] })
  },

  updateTrigger: (triggerId, data) => {
    set({
      triggers: get().triggers.map((t) =>
        t.trigger_id === triggerId ? { ...t, ...data } : t
      ),
    })
  },

  removeTrigger: (triggerId) => {
    set({ triggers: get().triggers.filter((t) => t.trigger_id !== triggerId) })
  },

  // 엣지 타입 지정하여 Add
  addEdgeWithType: (connection, edgeType) => {
    const { edges } = get()
    if (
      edgeType === 'await' &&
      edges.some((edge) =>
        edge.data?.edgeType === 'await' &&
        edge.source === connection.source &&
        edge.target === connection.target
      )
    ) {
      return
    }
    const edgeStyle = get().edgeStyle || 'bezier'
    const styleProps = buildEdgeStyle(edgeType, edgeStyle)

    const newEdge: Edge<EdgeData> = {
      id: generateUniqueId('edge'),
      source: connection.source!,
      target: connection.target!,
      sourceHandle: connection.sourceHandle ?? undefined,
      targetHandle: connection.targetHandle ?? undefined,
      ...styleProps,
      data: buildEdgeDataForType(edgeType, {}, connection),
    }

    const nextEdges = [...edges, newEdge]
    const nextState: Partial<GraphState> = { edges: nextEdges }
    if (edgeType === 'await') {
      nextState.awaitDependencyMap = buildAwaitDependencyMap(nextEdges, get().nodeMetaMap)
    }
    set(nextState)
    get().recalculateTerminalNodes()
  },

  // 엣지 Delete
  removeEdge: (edgeId) => {
    const edgeToRemove = get().edges.find((e) => e.id === edgeId)

    // activeEdges에서 해당 엣지 키 정리
    if (edgeToRemove) {
      const edgeKey = buildEdgeKey(edgeToRemove.source, edgeToRemove.target)
      if (edgeActivityTimers.has(edgeKey)) {
        clearTimeout(edgeActivityTimers.get(edgeKey)!)
        edgeActivityTimers.delete(edgeKey)
      }
      set((state) => {
        const nextActiveEdges = new Set(state.activeEdges)
        nextActiveEdges.delete(edgeKey)
        const nextEdges = state.edges.filter((e) => e.id !== edgeId)
        const nextState: Partial<GraphState> = {
          edges: nextEdges,
          activeEdges: nextActiveEdges,
        }
        if (edgeToRemove.data?.edgeType === 'await') {
          nextState.awaitDependencyMap = buildAwaitDependencyMap(nextEdges, state.nodeMetaMap)
        }
        return {
          ...nextState,
        }
      })
    } else {
      set({ edges: get().edges.filter((e) => e.id !== edgeId) })
    }

    get().recalculateTerminalNodes()
  },

  // Terminal 노드 자동 계산
  recalculateTerminalNodes: () => {
    const { nodes, edges } = get()
    const sanitizedEdges = filterOrphanedEdges(edges, nodes)
    if (sanitizedEdges.length !== edges.length) {
      set({
        edges: sanitizedEdges,
        awaitDependencyMap: buildAwaitDependencyMap(sanitizedEdges, get().nodeMetaMap),
      })
    }
    const nodesWithOutgoing = new Set(sanitizedEdges.map((e) => e.source))

    const updatedNodes = nodes.map((node) => {
      const hasOutgoing = nodesWithOutgoing.has(node.id)
      if (node.data.isTerminalManual) {
        return node
      }
      const isTerminal = !hasOutgoing
      return {
        ...node,
        data: { ...node.data, isTerminal },
      }
    })

    set({ nodes: updatedNodes })
  },

  // Add node
  addNode: (node) => {
    const { id, position, data, ...restNodeProps } = node
    const existingNodes = get().nodes
    const hasProcessorRef = !!node.processorId

    const getNormalizedNodeType = (): string => {
      if (hasProcessorRef) return 'processor'
      const rawType = (node.nodeType || 'llm_node').toLowerCase()

      // Normalize short enum types
      if (['llm', 'tool', 'script', 'hitl', 'merge', 'api', 'subgraph', 'note'].includes(rawType)) {
        return `${rawType}_node`
      }
      if (rawType === 'input') return 'input_node'
      if (rawType === 'output') return 'output_node'

      return rawType
    }

    const nodeType = getNormalizedNodeType()
    const incomingData = (data || {}) as NodeData
    const incomingResponseSegments = normalizeResponseSegments(incomingData.responseSegments)
    const hasExistingEntry = existingNodes.some((existingNode) => !!existingNode.data?.isEntry)
    const shouldBeEntry = incomingData.isEntry ?? !hasExistingEntry
    const isLlmLikeNode =
      nodeType === 'llm_node' || (nodeType === 'processor' && node.processorType === 'llm')
    const defaultResponseSegments: ResponseSegments = isLlmLikeNode
      ? { thinking: true, content: true, tool: true, tool_output: true }
      : { content: true }
    const mergedResponseSegments = normalizeResponseSegments({
      ...defaultResponseSegments,
      ...incomingResponseSegments,
    })

    const getVisualType = (): string => {
      const typeMap: Record<string, string> = {
        processor: 'processorNode',
        llm_node: 'llmNode',
        tool_node: 'toolNode',
        script_node: 'scriptNode',
        sandbox_node: 'sandboxNode',
        hitl_node: 'hitlNode',
        merge_node: 'mergeNode',
        api_node: 'apiNode',
        subgraph_node: 'subgraphNode',
        input_node: 'inputNode',
        output_node: 'outputNode',
        note_node: 'noteNode',
      }
      return typeMap[nodeType] || 'llmNode'
    }

    const newNode: Node<NodeData> = {
      id: id || generateUniqueId('node'),
      type: getVisualType(),
      position: position || { x: 250, y: 150 },
      data: {
        processorType: node.processorType,
        ...restNodeProps,
        ...incomingData,
        label: incomingData.label || restNodeProps.label || 'New Node',
        nodeType,
        isEntry: shouldBeEntry,
        isTerminal: incomingData.isTerminal ?? true,
        isTerminalManual: incomingData.isTerminalManual ?? true,
        responseSegments: mergedResponseSegments,
      },
    }
    const nextNodes = ensureSingleEntryNode(
      [...existingNodes, newNode],
      shouldBeEntry ? newNode.id : undefined
    )
    const nextNodeMetaMap = {
      ...get().nodeMetaMap,
      [newNode.id]: { label: newNode.data.label || newNode.id, nodeType: newNode.data.nodeType || newNode.type },
    }
    set({
      nodes: nextNodes,
      nodeMetaMap: nextNodeMetaMap,
      awaitDependencyMap: buildAwaitDependencyMap(get().edges, nextNodeMetaMap),
    })
    get().recalculateTerminalNodes()
    return newNode
  },

  // 노드 Copy
  duplicateNode: (nodeId) => {
    const sourceNode = get().nodes.find((n) => n.id === nodeId)
    if (!sourceNode) return null

    const offset = 50
    const newNode: Node<NodeData> = {
      ...sourceNode,
      id: generateUniqueId('node'),
      position: {
        x: sourceNode.position.x + offset,
        y: sourceNode.position.y + offset,
      },
      data: {
        ...sourceNode.data,
        label: `${sourceNode.data.label} (copy)`,
        isEntry: false, // Copy된 노드는 엔트리가 아님
      },
      selected: false,
    }

    const nextNodes = [...get().nodes, newNode]
    const nextNodeMetaMap = {
      ...get().nodeMetaMap,
      [newNode.id]: { label: newNode.data.label || newNode.id, nodeType: newNode.data.nodeType || newNode.type },
    }
    set({
      nodes: nextNodes,
      nodeMetaMap: nextNodeMetaMap,
      awaitDependencyMap: buildAwaitDependencyMap(get().edges, nextNodeMetaMap),
    })
    get().recalculateTerminalNodes()
    return newNode
  },

  // Delete node
  removeNode: (nodeId) => {
    const nextNodes = ensureSingleEntryNode(get().nodes.filter((n) => n.id !== nodeId))
    const referencesRemovedNode = (value: unknown): boolean => {
      if (value === nodeId) return true
      if (!value || typeof value !== 'object' || Array.isArray(value)) return false
      const selector = value as Record<string, unknown>
      return ['node_id', 'target', 'id', 'next'].some((key) => selector[key] === nodeId)
    }
    const nextEdges = get().edges.filter((e) => e.source !== nodeId && e.target !== nodeId).map((edge) => {
      const data: EdgeData = { ...edge.data, edgeType: edge.data?.edgeType || 'linear' }
      for (const key of ['targets', 'routes', 'options']) {
        const value = data[key]
        if (Array.isArray(value)) data[key] = value.filter((target) => !referencesRemovedNode(target))
        else if (value && typeof value === 'object') {
          data[key] = Object.fromEntries(Object.entries(value).filter(([, target]) => !referencesRemovedNode(target)))
        }
      }
      if (data.conditions) data.conditions = data.conditions.filter((condition) => !referencesRemovedNode(condition))
      for (const key of ['default_node_id', 'fallback_node_id', 'fallback', 'exit_node_id', 'exit_node',
        'error_node_id', 'error_node', 'continue_node_id', 'continue_node', 'reject_node_id', 'reject_node',
        'merge_node_id', 'merge_node', 'merge_target']) {
        if (referencesRemovedNode(data[key])) delete data[key]
      }
      return { ...edge, data }
    })
    const nextNodeMetaMap = { ...get().nodeMetaMap }
    delete nextNodeMetaMap[nodeId]
    set({
      nodes: nextNodes,
      edges: nextEdges,
      nodeMetaMap: nextNodeMetaMap,
      awaitDependencyMap: buildAwaitDependencyMap(nextEdges, nextNodeMetaMap),
    })
    get().recalculateTerminalNodes()
  },

  // 엔트리 노드 Settings (항상 하나만 true)
  setEntryNode: (nodeId) => {
    set((state) => {
      let exists = false
      let changed = false

      const nextNodes = state.nodes.map((node) => {
        const shouldBeEntry = node.id === nodeId
        if (shouldBeEntry) exists = true

        if (!!node.data.isEntry === shouldBeEntry) return node
        changed = true

        return {
          ...node,
          data: {
            ...node.data,
            isEntry: shouldBeEntry,
          },
        }
      })

      if (!exists || !changed) return state

      const nextSelectedNode = state.selectedNode
        ? (nextNodes.find((node) => node.id === state.selectedNode?.id) || null)
        : null

      return {
        nodes: nextNodes,
        selectedNode: nextSelectedNode,
      }
    })
  },

  // 노드 업데이트
  updateNode: (nodeId, data) => {
    set((state) => {
      const nodeIndex = state.nodes.findIndex((n) => n.id === nodeId)
      if (nodeIndex === -1) return state

      const node = state.nodes[nodeIndex]
      const newNodes = [...state.nodes]
      const mergedData: NodeData = { ...node.data, ...data }
      if ('responseSegments' in data) {
        mergedData.responseSegments = normalizeResponseSegments((data as { responseSegments?: ResponseSegments | null }).responseSegments)
      }
      const nextNode = { ...node, data: mergedData }
      newNodes[nodeIndex] = nextNode
      const nextNodeMetaMap = {
        ...state.nodeMetaMap,
        [nodeId]: { label: nextNode.data.label || nodeId, nodeType: nextNode.data.nodeType || nextNode.type },
      }
      const nextSelectedNode = state.selectedNode?.id === nodeId ? nextNode : state.selectedNode
      return {
        nodes: newNodes,
        nodeMetaMap: nextNodeMetaMap,
        awaitDependencyMap: buildAwaitDependencyMap(state.edges, nextNodeMetaMap),
        selectedNode: nextSelectedNode,
      }
    })
  },

  // Select된 노드/엣지
  selectedNode: null,
  selectedEdge: null,

  setSelectedNode: (node) => set({ selectedNode: node, selectedEdge: null }),
  setSelectedEdge: (edge) => set({ selectedEdge: edge, selectedNode: null }),

  // 엣지 업데이트
  updateEdge: (edgeId, data) => {
    set((state) => {
      const edgeIndex = state.edges.findIndex((e) => e.id === edgeId)
      if (edgeIndex === -1) return state

      const edge = state.edges[edgeIndex]
      const newEdges = [...state.edges]
      const nextEdgeType = (data.edgeType || edge.data?.edgeType || 'linear') as EdgeType
      const nextData = buildEdgeDataForType(
        nextEdgeType,
        { ...edge.data, ...data },
        { source: edge.source, target: edge.target, sourceHandle: null, targetHandle: null }
      )
      let nextTarget = edge.target
      if (nextEdgeType === 'cyclic') {
        const conditionTarget = nextData.conditions?.find((cond) => cond.target)?.target
        if (conditionTarget) {
          nextTarget = conditionTarget
        }
      }
      newEdges[edgeIndex] = {
        ...edge,
        target: nextTarget,
        data: nextData,
      }
      const touchesAwait = edge.data?.edgeType === 'await' || nextEdgeType === 'await'
      return {
        edges: newEdges,
        ...(touchesAwait && {
          awaitDependencyMap: buildAwaitDependencyMap(newEdges, state.nodeMetaMap),
        }),
      }
    })
  },

  // 엣지 타입 변경
  changeEdgeType: (edgeId, newType) => {
    const edgeStyle = get().edgeStyle || 'bezier'
    const styleProps = buildEdgeStyle(newType, edgeStyle)

    set((state) => {
      const edgeIndex = state.edges.findIndex((e) => e.id === edgeId)
      if (edgeIndex === -1) return state

      const edge = state.edges[edgeIndex]
      const newEdges = [...state.edges]
      const nextData = buildEdgeDataForType(
        newType,
        pruneEdgeDataForType(newType, edge.data || {}),
        { source: edge.source, target: edge.target, sourceHandle: null, targetHandle: null }
      )
      let nextTarget = edge.target
      if (newType === 'cyclic') {
        const conditionTarget = nextData.conditions?.find((cond) => cond.target)?.target
        if (conditionTarget) {
          nextTarget = conditionTarget
        }
      }
      newEdges[edgeIndex] = {
        ...edge,
        ...styleProps,
        target: nextTarget,
        data: nextData,
      }
      const touchesAwait = edge.data?.edgeType === 'await' || newType === 'await'
      return {
        edges: newEdges,
        ...(touchesAwait && {
          awaitDependencyMap: buildAwaitDependencyMap(newEdges, state.nodeMetaMap),
        }),
      }
    })
  },

  // 그래프 로드
  loadGraph: (cognitivePipeline) => {
    if (!cognitivePipeline) {
      set({ nodes: [], edges: [], triggers: [], nodeMetaMap: {}, awaitDependencyMap: {} })
      return
    }

    const { nodes: pipelineNodes, edges: pipelineEdges, entry_node_id, triggers: pipelineTriggers } = cognitivePipeline

    // 노드 변환
    const rawNodes: Node<NodeData>[] = Object.entries(pipelineNodes || {}).map(([id, nodeData]) => {
      const hasExplicitTerminal = nodeData.is_terminal !== undefined
      const hasResponseSegments = nodeData.response_segments !== undefined

      const reconstructLlmConfig = (): LLMConfig | null => {
        if (nodeData.llm_config) return nodeData.llm_config
        if (nodeData.model || nodeData.provider || nodeData.config) {
          return {
            ...(nodeData.model && { model: nodeData.model }),
            ...(nodeData.provider && { provider: nodeData.provider }),
            ...(nodeData.config && nodeData.config),
          }
        }
        return null
      }

      const rawType = typeof nodeData.type === 'string' ? nodeData.type.toLowerCase() : ''

      // Normalize short enum types to deprecated graph types (frontend compatibility)
      let normalizedType = rawType
      if (rawType === 'input' || rawType === 'inputgate') normalizedType = 'input_node'
      else if (rawType === 'output' || rawType === 'outputgate') normalizedType = 'output_node'
      else if (['llm', 'tool', 'script', 'sandbox', 'hitl', 'merge', 'api', 'subgraph', 'note'].includes(rawType)) {
        normalizedType = `${rawType}_node`
      }

      const getVisualType = (): string => {
        const visualTypeMap: Record<string, string> = {
          processor: 'processorNode',
          llm_node: 'llmNode',
          tool_node: 'toolNode',
          script_node: 'scriptNode',
          sandbox_node: 'sandboxNode',
          hitl_node: 'hitlNode',
          merge_node: 'mergeNode',
          api_node: 'apiNode',
          subgraph_node: 'subgraphNode',
          input_node: 'inputNode',
          output_node: 'outputNode',
          note_node: 'noteNode',
        }
        return visualTypeMap[normalizedType || ''] || 'llmNode'
      }

      const getNormalizedNodeType = (): string => {
        const validTypes = [
          'processor',
          'llm_node',
          'tool_node',
          'script_node',
          'sandbox_node',
          'hitl_node',
          'merge_node',
          'api_node',
          'subgraph_node',
          'input_node',
          'output_node',
          'note_node',
        ]
        return validTypes.includes(normalizedType || '') ? normalizedType! : 'llm_node'
      }

      const nodeType = getNormalizedNodeType()
      const isLogicNode = ['script_node', 'sandbox_node', 'hitl_node', 'merge_node', 'api_node', 'subgraph_node', 'input_node', 'output_node', 'note_node'].includes(nodeType)

      return {
        id,
        type: getVisualType(),
        position: { x: nodeData.x || 0, y: nodeData.y || 0 },
        data: {
          label: nodeData.label || id,
          nodeType,
          processorId: nodeData.processor_id,
          processorType: nodeData.processor_type || undefined,
          tool_name: nodeData.tool_name,
          tool_config: nodeData.tool_config,
          llm_config: reconstructLlmConfig(),
          ...(isLogicNode && nodeData.config && {
            config: nodeType === 'input_node' ? normalizeInputNodeConfig(nodeData.config) : nodeData.config,
          }),
          isEntry: id === entry_node_id,
          // Note node specific data
          ...(nodeType === 'note_node' && {
            color: nodeData.color,
            text: nodeData.text || nodeData.label,
            content: nodeData.content || nodeData.text || nodeData.label
          }),
          ...(hasExplicitTerminal && {
            isTerminal: nodeData.is_terminal,
            isTerminalManual: true,
          }),
          ...(hasResponseSegments && {
            responseSegments: normalizeResponseSegments(nodeData.response_segments),
          }),
        },
      }
    })
    const nodes = ensureSingleEntryNode(rawNodes, entry_node_id)

    // 엣지 변환
    const currentEdgeStyle = get().edgeStyle || 'bezier'
    let edges: Edge<EdgeData>[] = (pipelineEdges || []).map((edge, idx) => {
      const edgeType = (edge.type || 'linear') as EdgeType
      const styleProps = buildEdgeStyle(edgeType, currentEdgeStyle)

      const { id: _id, source: _source, target: _target, type: _type,
        source_handle: _sourceHandle, target_handle: _targetHandle, data: nestedData, ...runtimeConfig } = edge
      const edgeData: EdgeData = { ...runtimeConfig, ...nestedData, edgeType }
      let edgeTarget = edge.target

      if (edgeType === 'parallel') {
        const targets = resolveCompatibleParallelTargets([
          ['edge.targets', edge.targets, 'plural'],
          ['edge.data.targets', edge.data?.targets, 'plural'],
          ['edge.target', edge.target, 'singular'],
          ['edge.data.target', edge.data?.target, 'singular'],
        ])
        if (targets.length > 0) {
          edgeData.targets = targets
        }
        const mergeNode = resolveCompatibleParallelValue('merge_node_id', [
          ['edge.merge_node_id', edge.merge_node_id],
          ['edge.merge_node', edge.merge_node],
          ['edge.merge_target', edge.merge_target],
          ['edge.data.merge_node_id', edge.data?.merge_node_id],
          ['edge.data.merge_node', edge.data?.merge_node],
          ['edge.data.merge_target', edge.data?.merge_target as string | undefined],
        ])
        if (mergeNode) edgeData.merge_node_id = mergeNode
        const aggregationMode = resolveCompatibleParallelAggregationMode([
          ['edge.aggregation_mode', edge.aggregation_mode],
          ['edge.data.aggregation_mode', edge.data?.aggregation_mode],
        ])
        if (aggregationMode !== undefined) edgeData.aggregation_mode = aggregationMode
        const timeoutSeconds = resolveCompatibleParallelValue('timeout_seconds', [
          ['edge.timeout_seconds', edge.timeout_seconds],
          ['edge.timeout', edge.timeout],
          ['edge.data.timeout_seconds', edge.data?.timeout_seconds],
          ['edge.data.timeout', edge.data?.timeout as number | undefined],
        ])
        if (timeoutSeconds !== undefined) edgeData.timeout_seconds = timeoutSeconds
        const continueOnError = resolveCompatibleParallelContinueOnError([
          ['edge.continue_on_error', edge.continue_on_error],
          ['edge.data.continue_on_error', edge.data?.continue_on_error],
        ])
        if (continueOnError !== undefined) edgeData.continue_on_error = continueOnError
        const maxConcurrent = resolveCompatibleParallelValue('max_concurrent', [
          ['edge.max_concurrent', edge.max_concurrent],
          ['edge.data.max_concurrent', edge.data?.max_concurrent],
        ])
        if (maxConcurrent !== undefined) edgeData.max_concurrent = maxConcurrent
        for (const alias of ['merge_node', 'merge_target', 'timeout', 'target']) delete edgeData[alias]
      }

      if (edgeType === 'conditional') {
        const conditions = edge.conditions || edge.data?.conditions || []
        if (conditions.length > 0) {
          edgeData.conditions = conditions
        }
        if (edge.default_node_id || edge.data?.default_node_id) {
          edgeData.default_node_id = edge.default_node_id || edge.data?.default_node_id
        }
        if (edge.evaluation_mode || edge.data?.evaluation_mode) {
          edgeData.evaluation_mode = edge.evaluation_mode || edge.data?.evaluation_mode
        }
      }

      if (edgeType === 'selective') {
        const routes = normalizeSelectiveTargets(edge.routes || edge.targets || edge.data?.routes || edge.data?.targets)
        if (Object.keys(routes).length > 0) {
          edgeData.targets = routes
        }
        if (edge.fallback_node_id || edge.data?.fallback_node_id) {
          edgeData.fallback_node_id = edge.fallback_node_id || edge.data?.fallback_node_id
        }
        if (edge.selection_mode || edge.data?.selection_mode) {
          edgeData.selection_mode = edge.selection_mode || edge.data?.selection_mode
        }
        delete edgeData.routes
        delete edgeData.options
      }

      if (edgeType === 'cyclic') {
        if (edge.max_iterations || edge.data?.max_iterations) {
          edgeData.max_iterations = edge.max_iterations || edge.data?.max_iterations
        }
        const strategy = edge.cycle_strategy || edge.strategy || edge.data?.cycle_strategy || edge.data?.strategy
        if (strategy) {
          edgeData.strategy = String(strategy)
        }
        const exitNode = edge.exit_node_id || edge.exit_node || edge.exit || edge.data?.exit_node_id || edge.data?.exit_node || edge.data?.exit
        if (exitNode) {
          edgeData.exit_node_id = String(exitNode)
        }
        const timeoutSeconds = edge.timeout_seconds ?? edge.timeout ?? edge.data?.timeout_seconds ?? edge.data?.timeout
        if (timeoutSeconds !== undefined && timeoutSeconds !== null) {
          edgeData.timeout_seconds = timeoutSeconds
        }
        const conditions = edge.conditions || edge.data?.conditions || []
        if (Array.isArray(conditions) && conditions.length > 0) {
          edgeData.conditions = conditions
          const conditionTarget = conditions.find((cond) => cond.target)?.target
          if (conditionTarget) {
            edgeTarget = conditionTarget
          }
        }
        const exitCondition = edge.exit_condition || edge.data?.exit_condition || (edge as PipelineEdge & { break_condition?: string }).break_condition || edge.data?.break_condition
        if (exitCondition) {
          edgeData.exit_condition = exitCondition
        }
        for (const alias of ['cycle_strategy', 'exit_node', 'exit', 'timeout']) delete edgeData[alias]
      }

      return {
        id: edge.id || `edge_${idx}`,
        source: edge.source,
        target: edgeTarget,
        ...(edge.source_handle && { sourceHandle: edge.source_handle }),
        ...(edge.target_handle && { targetHandle: edge.target_handle }),
        ...styleProps,
        data: edgeData,
      }
    })

    const triggers = Array.isArray(pipelineTriggers) ? pipelineTriggers : []
    const sanitizedEdges = filterOrphanedEdges(edges, nodes)
    if (sanitizedEdges.length !== edges.length) {
      edges = sanitizedEdges
    }

    // Terminal 노드 계산
    const nodesWithOutgoing = new Set(edges.map((e) => e.source))
    const nodesWithTerminal = nodes.map((node) => {
      if (node.data.isTerminalManual) return node
      const hasOutgoing = nodesWithOutgoing.has(node.id)
      return {
        ...node,
        data: { ...node.data, isTerminal: !hasOutgoing, isTerminalManual: false },
      }
    })

    const nodeMetaMap = buildNodeMetaMap(nodesWithTerminal)
    set({
      nodes: nodesWithTerminal,
      edges,
      triggers,
      nodeMetaMap,
      awaitDependencyMap: buildAwaitDependencyMap(edges, nodeMetaMap),
    })

    // Update performance metrics
    telemetry.setGauge('nodes', nodesWithTerminal.length)
    telemetry.setGauge('edges', edges.length)
  },

  // 그래프 Export
  exportGraph: () => {
    const { nodes, edges, triggers } = get()
    const sanitizedEdges = filterOrphanedEdges(edges, nodes)
    if (sanitizedEdges.length !== edges.length) {
      set({
        edges: sanitizedEdges,
        awaitDependencyMap: buildAwaitDependencyMap(sanitizedEdges, get().nodeMetaMap),
      })
    }
    const sanitizeLlmConfig = (config: LLMConfig | null | undefined): LLMConfig | null => {
      if (!config) return null
      const numericFields = ['temperature', 'top_p', 'max_tokens', 'max_iterations', 'input_token_limit', 'top_k']
      const sanitized = { ...config }
      numericFields.forEach((field) => {
        const value = sanitized[field as keyof LLMConfig]
        if (value === undefined || value === null || value === '') {
          delete sanitized[field as keyof LLMConfig]
        } else {
          const num = Number(value)
          if (Number.isNaN(num)) {
            delete sanitized[field as keyof LLMConfig]
          } else {
            (sanitized as Record<string, unknown>)[field] = num
          }
        }
      })
      return sanitized
    }

    const pipelineNodes: Record<string, PipelineNode> = {}
    let entryNodeId: string | null = null

    nodes.forEach((node) => {
      if (node.data.isEntry) entryNodeId = node.id

      const llmConfig = sanitizeLlmConfig(node.data.llm_config)

      const isTerminal = node.data.isTerminal !== false

      const buildResponseSegments = (): ResponseSegments => {
        const userSegments = normalizeResponseSegments(node.data.responseSegments)
        const isLlmLikeNode =
          node.data.nodeType === 'llm_node' ||
          (node.data.nodeType === 'processor' && node.data.processorType === 'llm')
        // `content` is the persistence/output gate paired with Output Mode.
        // When no explicit responseSegments exist (legacy/old graph payload),
        // derive the default from the node terminal flag so IPC nodes do not
        // silently re-save as DB/terminal persisted outputs.
        const content = userSegments.content ?? isTerminal
        const merged: ResponseSegments = {
          ...userSegments,
          content,
        }
        if (isLlmLikeNode) {
          const toolEnabled = userSegments.tool ?? userSegments.tool_calls ?? true
          merged.thinking = userSegments.thinking ?? true
          merged.tool = toolEnabled
          merged.tool_output = userSegments.tool_output ?? true
        }
        return merged
      }

      const buildLlmFields = (): Record<string, unknown> => {
        if (!llmConfig) return {}
        const { model, provider, ...restConfig } = llmConfig
        return {
          ...(model && { model }),
          ...(provider && { provider }),
          ...(Object.keys(restConfig).length > 0 && { config: restConfig }),
        }
      }

      const getBackendType = (): string => {
        if (node.data.processorId) return 'processor'
        const nodeType = node.data.nodeType
        if (nodeType === 'processor') {
          // Incomplete processor placeholders (no processor_id) are exported as llm_node
          // to satisfy backend pipeline schema while preserving draft graph saves.
          return 'llm_node'
        }
        if (nodeType === 'llm_node') return 'llm_node'
        if (nodeType === 'tool_node') return 'tool_node'
        if (['script_node', 'sandbox_node', 'hitl_node', 'merge_node', 'api_node', 'subgraph_node', 'input_node', 'output_node', 'note_node'].includes(nodeType)) {
          return nodeType
        }
        return 'llm_node'
      }

      const backendType = getBackendType()

      pipelineNodes[node.id] = {
        x: Math.round(node.position.x),
        y: Math.round(node.position.y),
        type: backendType,
        label: node.data.label,
        is_terminal: isTerminal,
        response_segments: buildResponseSegments(),
        ...(node.data.processorId && {
          processor_id: node.data.processorId,
          processor_type: node.data.processorType,
        }),
        ...(node.data.tool_name && { tool_name: node.data.tool_name }),
        ...(node.data.tool_config && { tool_config: node.data.tool_config }),
        ...buildLlmFields(),
        ...(['script_node', 'sandbox_node', 'hitl_node', 'merge_node', 'api_node', 'subgraph_node', 'input_node', 'output_node'].includes(backendType) && node.data.config && {
          config: backendType === 'input_node' ? normalizeInputNodeConfig(node.data.config) : node.data.config,
        }),
        ...(backendType === 'note_node' && {
          color: node.data.color,
          text: node.data.text || node.data.label,
        }),
      }
    })

    if (!entryNodeId && nodes.length > 0) {
      entryNodeId = nodes[0].id
      const healedNodes = ensureSingleEntryNode(nodes, entryNodeId)
      if (healedNodes !== nodes) {
        set({ nodes: healedNodes })
      }
    }

    // 엣지 변환
    const pipelineEdges: PipelineEdge[] = sanitizedEdges.map((edge) => {
      const edgeType = edge.data?.edgeType || 'linear'
      const edgeData = edge.data || {} as EdgeData

      const { edgeType: _edgeType, renderStyle: _renderStyle,
        _isBranchEdge: _branch, _parentEdgeId: _parent, ...runtimeConfig } = edgeData
      const pipelineEdge: PipelineEdge = {
        ...runtimeConfig,
        id: edge.id,
        source: edge.source,
        target: edge.target,
        type: edgeType,
        ...(edge.sourceHandle && { source_handle: edge.sourceHandle }),
        ...(edge.targetHandle && { target_handle: edge.targetHandle }),
      }

      if (edgeType === 'parallel') {
        const rawTargets = Object.prototype.hasOwnProperty.call(edgeData, 'targets')
          ? edgeData.targets
          : edge.target
        const targets = normalizeParallelTargets(rawTargets)
        if (targets.length === 0) {
          throw new Error('Parallel target field edge.data.targets must define at least one valid target')
        }
        pipelineEdge.targets = targets
        if (edgeData.merge_node_id) pipelineEdge.merge_node_id = edgeData.merge_node_id
        if (edgeData.aggregation_mode !== undefined) {
          pipelineEdge.aggregation_mode = normalizeParallelAggregationMode(
            edgeData.aggregation_mode,
            'edge.data.aggregation_mode'
          )
        }
        if (edgeData.timeout_seconds !== undefined && edgeData.timeout_seconds !== null) {
          pipelineEdge.timeout_seconds = edgeData.timeout_seconds
        }
        if (edgeData.continue_on_error !== undefined) {
          pipelineEdge.continue_on_error = normalizeParallelContinueOnError(
            edgeData.continue_on_error,
            'edge.data.continue_on_error'
          )
        }
        if (edgeData.max_concurrent !== undefined && edgeData.max_concurrent !== null) {
          pipelineEdge.max_concurrent = edgeData.max_concurrent
        }
      }

      if (edgeType === 'conditional') {
        if (edgeData.conditions && edgeData.conditions.length > 0) {
          pipelineEdge.conditions = edgeData.conditions
        } else if (edge.target) {
          pipelineEdge.conditions = [{
            condition: { field: 'output', operator: '==', value: '' },
            target: edge.target,
            name: 'condition_1',
          }]
        }
        if (edgeData.default_node_id) pipelineEdge.default_node_id = edgeData.default_node_id
        if (edgeData.evaluation_mode) pipelineEdge.evaluation_mode = edgeData.evaluation_mode
      }

      if (edgeType === 'selective') {
        const routes = normalizeSelectiveTargets(edgeData.targets || (edge.target ? { route_1: edge.target } : {}))
        if (routes && Object.keys(routes).length > 0) {
          pipelineEdge.routes = routes
        }
        if (edgeData.fallback_node_id) pipelineEdge.fallback_node_id = edgeData.fallback_node_id
        if (edgeData.selection_mode) pipelineEdge.selection_mode = edgeData.selection_mode
      }

      if (edgeType === 'cyclic') {
        if (edgeData.max_iterations) pipelineEdge.max_iterations = edgeData.max_iterations
        if (edgeData.strategy) pipelineEdge.strategy = edgeData.strategy
        if (edgeData.exit_node_id) pipelineEdge.exit_node_id = edgeData.exit_node_id
        if (edgeData.timeout_seconds !== undefined && edgeData.timeout_seconds !== null) {
          pipelineEdge.timeout_seconds = edgeData.timeout_seconds
        }
        if (edgeData.conditions && edgeData.conditions.length > 0) {
          pipelineEdge.conditions = edgeData.conditions
        }
        const exitCondition = edgeData.exit_condition || edgeData.break_condition
        if (exitCondition) pipelineEdge.exit_condition = exitCondition
      }

      const { id: _id, source: _source, target: _target, type: _type,
        source_handle: _sourceHandle, target_handle: _targetHandle, data: _data, ...canonicalConfig } = pipelineEdge
      pipelineEdge.data = { ...canonicalConfig, edgeType }
      return pipelineEdge
    })

    return {
      nodes: pipelineNodes,
      edges: pipelineEdges,
      // Frontend does not infer a synthetic entry node. Backend graph state is the source of truth.
      entry_node_id: entryNodeId || undefined,
      triggers: triggers.length > 0 ? triggers : undefined,
    }
  },

  // ========================================
  // Graph Execution - Transient State
  // ========================================

  handleGraphExecutionEvent: (eventType, data) => {
    const { setNodeStatus, activateEdge } = get()

    switch (eventType) {
      case 'graph_node_update': {
        const { node_id, status } = data as { node_id?: string; status?: string }
        if (!node_id || !status) return
        const normalizedStatus = status === 'completed'
          ? 'success'
          : status === 'failed'
            ? 'error'
            : 'running'
        setNodeStatus(node_id, normalizedStatus)
        break
      }
      case 'graph_edge_traversal': {
        const { source, target } = data as { source?: string; target?: string }
        if (!source || !target) return
        activateEdge(source, target)
        break
      }
      default:
        break
    }
  },

  // ========================================
  // AI Edit Mode - SSE Event Handlers
  // ========================================

  handleGraphSSEEvent: (eventType, data) => {
    const { addNode, updateNode, removeNode, removeEdge, loadGraph } = get()

    switch (eventType) {
      case 'graph_node_added': {
        const { node_id, node_type, position, data: nodeData } = data as {
          node_id?: string
          node_type?: string
          position?: { x: number; y: number }
          data?: Record<string, unknown>
        }
        if (node_id) {
          addNode({
            id: node_id,
            position: position || { x: 100, y: 100 },
            nodeType: node_type,
            label: (nodeData?.label as string) || node_id,
            ...nodeData,
          })
          console.log('[GraphStore] Node added via SSE:', node_id)
        }
        break
      }

      case 'graph_node_updated': {
        const { node_id, changes } = data as {
          node_id?: string
          changes?: { position?: { x: number; y: number }; config?: Record<string, unknown>; label?: string }
        }
        if (node_id && changes) {
          if (changes.position) {
            set({
              nodes: get().nodes.map(node =>
                node.id === node_id
                  ? { ...node, position: changes.position! }
                  : node
              )
            })
          }
          if (changes.config || changes.label) {
            updateNode(node_id, {
              ...(changes.label && { label: changes.label }),
              ...(changes.config || {}),
            })
          }
          console.log('[GraphStore] Node updated via SSE:', node_id, changes)
        }
        break
      }

      case 'graph_node_removed': {
        const { node_id } = data as { node_id?: string }
        if (node_id) {
          removeNode(node_id)
          console.log('[GraphStore] Node removed via SSE:', node_id)
        }
        break
      }

      case 'graph_edge_added': {
        const { edge_id, source, target, edge_type, data: edgeData } = data as {
          edge_id?: string
          source?: string
          target?: string
          edge_type?: string
          data?: Record<string, unknown>
        }
        if (edge_id && source && target) {
          const currentEdgeStyle = get().edgeStyle || 'bezier'
          const resolvedEdgeType = (edge_type || (edgeData as { edgeType?: string })?.edgeType || 'linear') as EdgeType
          const styleProps = buildEdgeStyle(resolvedEdgeType, currentEdgeStyle)
          const nextEdges = [
            ...get().edges,
            {
              id: edge_id,
              source,
              target,
              ...styleProps,
              data: { edgeType: resolvedEdgeType, ...edgeData },
            }
          ]
          const nextState: Partial<GraphState> = { edges: nextEdges }
          if (resolvedEdgeType === 'await') {
            nextState.awaitDependencyMap = buildAwaitDependencyMap(nextEdges, get().nodeMetaMap)
          }
          set(nextState)
          get().recalculateTerminalNodes()
          console.log('[GraphStore] Edge added via SSE:', edge_id)
        }
        break
      }

      case 'graph_edge_removed': {
        const { edge_id } = data as { edge_id?: string }
        if (edge_id) {
          removeEdge(edge_id)
          console.log('[GraphStore] Edge removed via SSE:', edge_id)
        }
        break
      }

      case 'graph_updated': {
        const { ai_instance_id, nodes, edges, full_sync } = data as {
          ai_instance_id?: string
          nodes?: Record<string, PipelineNode>
          edges?: PipelineEdge[]
          full_sync?: boolean
        }
        if (full_sync && nodes && edges) {
          loadGraph({ nodes, edges })
        }
        console.log('[GraphStore] Graph sync event:', ai_instance_id)
        break
      }

      default:
        console.log('[GraphStore] Unknown graph event:', eventType, data)
    }
  },

  // Edit Mode state
  editModeEnabled: false,
  setEditMode: (enabled) => set({ editModeEnabled: enabled }),

  // ========================================
  // Connection Mode - 핸들 클릭 기반 연결
  // ========================================

  connectionMode: {
    active: false,
    sourceNodeId: null,
    sourceHandleId: null,
    edgeType: null,
    selectedTargets: [],
    showEdgeTypeSelector: false,
    selectorPosition: { x: 0, y: 0 },
  },

  startConnectionMode: (nodeId, handleId, position) => {
    set({
      connectionMode: {
        active: true,
        sourceNodeId: nodeId,
        sourceHandleId: handleId,
        edgeType: null,
        selectedTargets: [],
        showEdgeTypeSelector: true,
        selectorPosition: position || { x: 0, y: 0 },
      },
    })
  },

  selectConnectionEdgeType: (edgeType) => {
    set({
      connectionMode: {
        ...get().connectionMode,
        edgeType,
        showEdgeTypeSelector: false,
      },
    })
  },

  selectConnectionTarget: (nodeId) => {
    const { connectionMode, addEdgeWithType, edges } = get()
    const { sourceNodeId, sourceHandleId, edgeType, selectedTargets } = connectionMode

    if (!sourceNodeId || !edgeType) return false

    // 자기 자신은 Select 불가 (cyclic 제외)
    if (nodeId === sourceNodeId && edgeType !== 'cyclic') {
      return false
    }

    if (edgeType === 'linear') {
      const hasLinearFromSource = edges.some(
        (e) => e.source === sourceNodeId && e.data?.edgeType === 'linear'
      )
      if (hasLinearFromSource) {
        console.warn('[ConnectionMode] Source already has a linear edge')
        return false
      }

      addEdgeWithType({
        source: sourceNodeId,
        target: nodeId,
        sourceHandle: sourceHandleId,
        targetHandle: null,
      }, 'linear')

      get().cancelConnectionMode()
      return true
    }

    if (edgeType === 'parallel') {
      const isSelected = selectedTargets.includes(nodeId)
      const newTargets = isSelected
        ? selectedTargets.filter((id) => id !== nodeId)
        : [...selectedTargets, nodeId]

      set({
        connectionMode: {
          ...connectionMode,
          selectedTargets: newTargets,
        },
      })
      return false
    }

    if (edgeType === 'cyclic') {
      addEdgeWithType({
        source: sourceNodeId,
        target: nodeId,
        sourceHandle: sourceHandleId,
        targetHandle: null,
      }, 'cyclic')

      get().cancelConnectionMode()
      return true
    }

    if (edgeType === 'conditional') {
      const isSelected = selectedTargets.includes(nodeId)
      const newTargets = isSelected
        ? selectedTargets.filter((id) => id !== nodeId)
        : [...selectedTargets, nodeId]

      set({
        connectionMode: {
          ...connectionMode,
          selectedTargets: newTargets,
        },
      })
      return false
    }

    if (edgeType === 'selective') {
      const isSelected = selectedTargets.includes(nodeId)
      const newTargets = isSelected
        ? selectedTargets.filter((id) => id !== nodeId)
        : [...selectedTargets, nodeId]

      set({
        connectionMode: {
          ...connectionMode,
          selectedTargets: newTargets,
        },
      })
      return false
    }

    return false
  },

  completeConnection: () => {
    const { connectionMode, edges, recalculateTerminalNodes } = get()
    const { sourceNodeId, sourceHandleId, edgeType, selectedTargets } = connectionMode

    if (!sourceNodeId || !edgeType || selectedTargets.length === 0) {
      get().cancelConnectionMode()
      return
    }

    const edgeStyle = get().edgeStyle || 'bezier'
    const styleProps = buildEdgeStyle(edgeType, edgeStyle)

    if (edgeType === 'parallel') {
      const newEdge: Edge<EdgeData> = {
        id: generateUniqueId('edge'),
        source: sourceNodeId,
        target: selectedTargets[0],
        sourceHandle: sourceHandleId ?? undefined,
        ...styleProps,
        data: {
          edgeType: 'parallel',
          targets: selectedTargets,
        },
      }
      set({ edges: [...edges, newEdge] })
    } else if (edgeType === 'conditional') {
      const newEdge: Edge<EdgeData> = {
        id: generateUniqueId('edge'),
        source: sourceNodeId,
        target: selectedTargets[0],
        sourceHandle: sourceHandleId ?? undefined,
        ...styleProps,
        data: {
          edgeType: 'conditional',
          conditions: selectedTargets.map((nodeId, idx) => ({
            condition: { field: 'output', operator: '==', value: '' },
            target: nodeId,
            name: `condition_${idx + 1}`,
          })),
          evaluation_mode: 'first_match',
        },
      }
      set({ edges: [...edges, newEdge] })
    } else if (edgeType === 'selective') {
      const targetsObj: Record<string, SelectiveTarget> = {}
      selectedTargets.forEach((nodeId, idx) => {
        targetsObj[`route_${idx + 1}`] = { node_id: nodeId }
      })
      const newEdge: Edge<EdgeData> = {
        id: generateUniqueId('edge'),
        source: sourceNodeId,
        target: selectedTargets[0],
        sourceHandle: sourceHandleId ?? undefined,
        ...styleProps,
        data: {
          edgeType: 'selective',
          targets: targetsObj,
        },
      }
      set({ edges: [...edges, newEdge] })
    }

    recalculateTerminalNodes()
    get().cancelConnectionMode()
  },

  cancelConnectionMode: () => {
    set({
      connectionMode: {
        active: false,
        sourceNodeId: null,
        sourceHandleId: null,
        edgeType: null,
        selectedTargets: [],
        showEdgeTypeSelector: false,
        selectorPosition: { x: 0, y: 0 },
      },
    })
  },

  updateAllEdgesRenderType: (renderType) => {
    const reactFlowType = renderType === 'bezier' ? 'default' : 'smoothstep'
    set({
      edges: get().edges.map((edge) => ({
        ...edge,
        type: reactFlowType,
        data: {
          edgeType: 'linear',
          ...(edge.data || {}),
          renderStyle: renderType
        } as EdgeData,
      })),
    })
  },
  })
}

export const createGraphStore = (
  options: CreateGraphStoreOptions = {}
): GraphScopedStoreApi => {
  const initialEdgeStyle = normalizeGraphEdgeStyle(options.edgeStyle)
  const initialVisualizationMode = normalizeGraphVisualizationMode(options.graphVisualizationMode)

  return createStore<GraphScopedStore>()((set, get, store) => ({
    edgeStyle: initialEdgeStyle,
    setEdgeStyle: (style) => {
      const normalizedStyle = normalizeGraphEdgeStyle(style)
      set({ edgeStyle: normalizedStyle })
      get().updateAllEdgesRenderType(normalizedStyle)
    },
    toggleEdgeStyle: () => {
      const next = get().edgeStyle === 'bezier' ? 'smoothstep' : 'bezier'
      set({ edgeStyle: next })
      get().updateAllEdgesRenderType(next)
    },
    graphVisualizationMode: initialVisualizationMode,
    setGraphVisualizationMode: (mode) => {
      set({ graphVisualizationMode: normalizeGraphVisualizationMode(mode) })
    },
    toggleGraphVisualizationMode: () => {
      const current = get().graphVisualizationMode
      const next: GraphVisualizationMode = current === 'workflow'
        ? 'signalflow'
        : current === 'signalflow'
          ? 'cascade'
          : 'workflow'
      set({ graphVisualizationMode: next })
    },
    ...createGraphSlice(set as any, get as any, store as any),
  }))
}
