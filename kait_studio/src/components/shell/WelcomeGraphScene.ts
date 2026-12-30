import type { ShapeType } from './WelcomeGraphShapes'

export type AIConnectivityState = 'unknown' | 'active' | 'idle'
export type AIRuntimeStatus = 'idle' | 'pending' | 'streaming' | 'hitl' | 'completed' | 'error'
export type AITopologyMode = 'linear' | 'parallel' | 'conditional' | 'routing' | 'cyclic' | 'await' | 'selective' | 'mesh'
export type ProjectInputMode = 'idle' | 'trigger' | 'delegate' | 'multimodal' | 'manual'

export interface WelcomeGraphAIInstanceLike {
  ai_instance_id?: string
  id?: string
  name?: string
  description?: string
  category?: string
  cognitive_pipeline?: {
    nodes?: Record<string, Record<string, unknown>>
    edges?: Array<Record<string, unknown>>
    triggers?: Array<Record<string, unknown>>
  } | null
  created_at?: string
  updated_at?: string
  [key: string]: unknown
}

export interface WelcomeGraphNodeLike {
  id: string
  data?: Record<string, unknown>
}

export interface WelcomeGraphEdgeLike {
  id?: string
  source: string
  target: string
  type?: string
  data?: Record<string, unknown>
}

export interface WelcomeGraphChatSubscriptionLike {
  aiInstanceId?: string
  status?: string
  executionStatus?: string
  deliveryStatus?: string
  lastUpdatedAt?: number
}

export interface AIVisualIdentity {
  instanceId: string
  name: string
  category: string
  description: string
  nodeCount: number
  edgeCount: number
  baseShape: ShapeType
  signatureSeed: number
}

export interface AIRuntimeState {
  instanceId: string
  status: AIRuntimeStatus
  connectivity: AIConnectivityState
  liveSessionCount: number
  pendingCount: number
  errorCount: number
  lastActiveAt: number | null
}

export interface AITopology {
  instanceId: string
  primaryMode: AITopologyMode
  edgeCounts: Record<AITopologyMode, number>
  nodeCount: number
  edgeCount: number
  triggerCount: number
}

export interface AIEvolutionState {
  instanceId: string
  sessionCount: number
  corpusTouchpoints: number
  freshnessHours: number
  collaborationScore: number
}

export interface ProjectFormationState {
  instanceId: string
  inputMode: ProjectInputMode
  collaborative: boolean
  formationShape: ShapeType
  activationWeight: number
}

export interface WelcomeGraphActor {
  identity: AIVisualIdentity
  runtime: AIRuntimeState
  topology: AITopology
  evolution: AIEvolutionState
  formation: ProjectFormationState
  performanceScale: number
  latencyScale: number
  clusterWeight: number
  favorite: boolean
  selected: boolean
}

export interface WelcomeGraphScene {
  signature: string
  actors: WelcomeGraphActor[]
  shapeSequence: ShapeType[]
  projectMode: ProjectInputMode
  collaborationLevel: number
}

export interface WelcomeGraphSceneInput {
  aiInstances: WelcomeGraphAIInstanceLike[]
  currentAI?: WelcomeGraphAIInstanceLike | null
  graphNodes?: WelcomeGraphNodeLike[]
  graphEdges?: WelcomeGraphEdgeLike[]
  graphTriggers?: Array<Record<string, unknown>>
  nodeStatuses?: Record<string, string>
  chatSubscriptions?: Record<string, WelcomeGraphChatSubscriptionLike>
  favoriteIds?: Iterable<string>
  maxActors?: number
}

const FALLBACK_SHAPES: ShapeType[] = [
  'neural',
  'network',
  'helix',
  'sphere',
  'tesseract',
  'infinity',
  'torus',
  'pyramid',
  'cat',
] as const

const EDGE_TO_TOPOLOGY: Record<string, AITopologyMode> = {
  linear: 'linear',
  conditional: 'conditional',
  parallel: 'parallel',
  routing: 'routing',
  cyclic: 'cyclic',
  await: 'await',
  selective: 'selective',
}

function clamp(value: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, value))
}

function hashString(input: string): number {
  let hash = 2166136261
  for (let index = 0; index < input.length; index += 1) {
    hash ^= input.charCodeAt(index)
    hash = Math.imul(hash, 16777619)
  }
  return hash >>> 0
}

function resolveInstanceId(ai: WelcomeGraphAIInstanceLike): string {
  const raw = typeof ai.ai_instance_id === 'string' && ai.ai_instance_id
    ? ai.ai_instance_id
    : typeof ai.id === 'string'
      ? ai.id
      : ''
  return raw.trim()
}

function resolveDisplayName(ai: WelcomeGraphAIInstanceLike): string {
  const raw = typeof ai.name === 'string' ? ai.name.trim() : ''
  return raw || 'AI'
}

function resolveDescription(ai: WelcomeGraphAIInstanceLike): string {
  return typeof ai.description === 'string' ? ai.description.trim() : ''
}

function resolveCategory(ai: WelcomeGraphAIInstanceLike): string {
  return typeof ai.category === 'string' && ai.category.trim()
    ? ai.category.trim()
    : 'uncategorized'
}

function resolveEdgeType(edge: Record<string, unknown>): AITopologyMode {
  const explicitType = typeof edge.type === 'string' ? edge.type : ''
  const dataType = edge.data && typeof edge.data === 'object' && typeof (edge.data as { edgeType?: unknown }).edgeType === 'string'
    ? (edge.data as { edgeType: string }).edgeType
    : ''
  const normalized = (dataType || explicitType || 'linear').toLowerCase()
  return EDGE_TO_TOPOLOGY[normalized] || 'mesh'
}

function detectCorpusTouchpoints(nodes: Array<Record<string, unknown>>): number {
  return nodes.reduce((count, node) => {
    const toolName = typeof node.tool_name === 'string' ? node.tool_name.toLowerCase() : ''
    const nodeType = typeof node.type === 'string' ? node.type.toLowerCase() : ''
    const label = typeof node.label === 'string' ? node.label.toLowerCase() : ''
    return toolName.includes('corpus') || nodeType.includes('corpus') || label.includes('corpus')
      ? count + 1
      : count
  }, 0)
}

function detectMultimodal(nodes: Array<Record<string, unknown>>): boolean {
  return nodes.some((node) => {
    const nodeType = typeof node.type === 'string' ? node.type.toLowerCase() : ''
    const label = typeof node.label === 'string' ? node.label.toLowerCase() : ''
    const toolName = typeof node.tool_name === 'string' ? node.tool_name.toLowerCase() : ''
    return (
      nodeType.includes('image') ||
      nodeType.includes('audio') ||
      nodeType.includes('video') ||
      nodeType.includes('browser') ||
      label.includes('image') ||
      label.includes('audio') ||
      label.includes('video') ||
      toolName.includes('image') ||
      toolName.includes('audio') ||
      toolName.includes('video')
    )
  })
}

function emptyEdgeCounts(): Record<AITopologyMode, number> {
  return {
    linear: 0,
    parallel: 0,
    conditional: 0,
    routing: 0,
    cyclic: 0,
    await: 0,
    selective: 0,
    mesh: 0,
  }
}

function resolvePrimaryTopology(edgeCounts: Record<AITopologyMode, number>, edgeCount: number): AITopologyMode {
  let winner: AITopologyMode = 'linear'
  let bestScore = -1

  for (const [mode, count] of Object.entries(edgeCounts) as Array<[AITopologyMode, number]>) {
    if (count > bestScore) {
      winner = mode
      bestScore = count
    }
  }

  if (edgeCount >= 6 && edgeCounts.parallel > 0 && edgeCounts.routing > 0) return 'mesh'
  if (bestScore <= 0) return edgeCount > 3 ? 'mesh' : 'linear'
  return winner
}

function resolveShapeForTopology(
  topology: AITopologyMode,
  category: string,
  multimodal: boolean,
): ShapeType {
  if (multimodal) return 'sphere'
  if (category.toLowerCase().includes('vision')) return 'cat'

  switch (topology) {
    case 'parallel':
      return 'network'
    case 'routing':
    case 'selective':
      return 'tesseract'
    case 'cyclic':
      return 'torus'
    case 'await':
      return 'helix'
    case 'conditional':
      return 'cat'
    case 'mesh':
      return 'neural'
    case 'linear':
      return 'pyramid'
    default:
      return 'infinity'
  }
}

function resolveProjectInputMode(
  triggerCount: number,
  hasMultimodalNode: boolean,
  topology: AITopologyMode,
  liveSessionCount: number,
): ProjectInputMode {
  if (triggerCount > 0) return 'trigger'
  if (hasMultimodalNode) return 'multimodal'
  if ((topology === 'parallel' || topology === 'routing' || topology === 'selective' || topology === 'mesh') && liveSessionCount > 0) {
    return 'delegate'
  }
  if (liveSessionCount > 0) return 'manual'
  return 'idle'
}

function toTimestamp(value: unknown): number | null {
  if (typeof value !== 'string' || !value.trim()) return null
  const parsed = Date.parse(value)
  return Number.isFinite(parsed) ? parsed : null
}

function uniqueShapes(shapes: ShapeType[]): ShapeType[] {
  const seen = new Set<ShapeType>()
  const output: ShapeType[] = []
  for (const shape of shapes) {
    if (seen.has(shape)) continue
    seen.add(shape)
    output.push(shape)
  }
  return output
}

function extractPipelineSnapshot(
  ai: WelcomeGraphAIInstanceLike,
  currentAIId: string,
  input: WelcomeGraphSceneInput,
): {
  nodes: Array<Record<string, unknown>>
  edges: Array<Record<string, unknown>>
  triggers: Array<Record<string, unknown>>
} {
  const instanceId = resolveInstanceId(ai)
  const isCurrent = Boolean(instanceId) && instanceId === currentAIId
  if (isCurrent && (input.graphNodes?.length || input.graphEdges?.length || input.graphTriggers?.length)) {
    return {
      nodes: (input.graphNodes || []).map((node) => ({
        id: node.id,
        ...(node.data || {}),
      })),
      edges: (input.graphEdges || []).map((edge) => ({
        source: edge.source,
        target: edge.target,
        type: edge.type,
        data: edge.data,
      })),
      triggers: [...(input.graphTriggers || [])],
    }
  }

  const pipeline = ai.cognitive_pipeline
  return {
    nodes: Object.values(pipeline?.nodes || {}),
    edges: [...(pipeline?.edges || [])],
    triggers: [...(pipeline?.triggers || [])],
  }
}

function pickRuntimeStatus(subscriptions: WelcomeGraphChatSubscriptionLike[]): AIRuntimeStatus {
  if (subscriptions.some((subscription) => subscription.status === 'error' || subscription.executionStatus === 'error' || subscription.deliveryStatus === 'failed')) {
    return 'error'
  }
  if (subscriptions.some((subscription) => subscription.status === 'hitl' || subscription.executionStatus === 'hitl')) {
    return 'hitl'
  }
  if (subscriptions.some((subscription) => subscription.status === 'streaming' || subscription.executionStatus === 'streaming')) {
    return 'streaming'
  }
  if (subscriptions.some((subscription) => subscription.deliveryStatus === 'pending')) {
    return 'pending'
  }
  if (subscriptions.some((subscription) => subscription.status === 'completed' || subscription.executionStatus === 'completed')) {
    return 'completed'
  }
  return 'idle'
}

function pickRuntimeStatusFromGraphStatuses(statuses: string[]): AIRuntimeStatus | null {
  if (statuses.some((status) => status === 'error' || status === 'failed')) return 'error'
  if (statuses.some((status) => status === 'running' || status === 'streaming' || status === 'in_progress')) return 'streaming'
  if (statuses.some((status) => status === 'completed' || status === 'complete')) return 'completed'
  return null
}

export function deriveWelcomeGraphScene(input: WelcomeGraphSceneInput): WelcomeGraphScene {
  const aiInstances = Array.isArray(input.aiInstances) ? input.aiInstances : []
  const favoriteIds = new Set(Array.from(input.favoriteIds || []))
  const currentAIId = input.currentAI ? resolveInstanceId(input.currentAI) : ''
  const maxActors = clamp(input.maxActors ?? 8, 1, 16)
  const subscriptions = Object.values(input.chatSubscriptions || {})
  const subscriptionsByAI = new Map<string, WelcomeGraphChatSubscriptionLike[]>()
  for (const subscription of subscriptions) {
    const instanceId = typeof subscription.aiInstanceId === 'string' ? subscription.aiInstanceId : ''
    if (!instanceId) continue
    const bucket = subscriptionsByAI.get(instanceId)
    if (bucket) {
      bucket.push(subscription)
      continue
    }
    subscriptionsByAI.set(instanceId, [subscription])
  }
  const currentGraphStatuses = currentAIId ? Object.values(input.nodeStatuses || {}) : []

  const actors = aiInstances
    .map((ai) => {
      const instanceId = resolveInstanceId(ai)
      if (!instanceId) return null

      const snapshot = extractPipelineSnapshot(ai, currentAIId, input)
      const edgeCounts = emptyEdgeCounts()
      for (const edge of snapshot.edges) {
        edgeCounts[resolveEdgeType(edge)] += 1
      }

      const liveSubscriptions = subscriptionsByAI.get(instanceId) || []
      const graphStatuses = instanceId === currentAIId ? currentGraphStatuses : []
      const runtimeStatus = pickRuntimeStatusFromGraphStatuses(graphStatuses) || pickRuntimeStatus(liveSubscriptions)
      const hasMultimodalNode = detectMultimodal(snapshot.nodes)
      const primaryTopology = resolvePrimaryTopology(edgeCounts, snapshot.edges.length)
      const baseShape = resolveShapeForTopology(primaryTopology, resolveCategory(ai), hasMultimodalNode)
      const pendingCount = liveSubscriptions.filter((subscription) => subscription.deliveryStatus === 'pending').length
      const errorCount = liveSubscriptions.filter((subscription) => (
        subscription.status === 'error' || subscription.executionStatus === 'error' || subscription.deliveryStatus === 'failed'
      )).length
      const lastActiveAt = liveSubscriptions.reduce<number | null>((latest, subscription) => {
        if (typeof subscription.lastUpdatedAt !== 'number') return latest
        return latest === null ? subscription.lastUpdatedAt : Math.max(latest, subscription.lastUpdatedAt)
      }, null)
      const updatedAt = toTimestamp(ai.updated_at) ?? toTimestamp(ai.created_at) ?? Date.now()
      const freshnessHours = Math.max(1, Math.round((Date.now() - updatedAt) / (1000 * 60 * 60)))
      const collaborationScore = clamp(
        edgeCounts.parallel * 0.9 +
        edgeCounts.selective * 0.8 +
        edgeCounts.routing * 0.8 +
        edgeCounts.await * 0.5 +
        snapshot.triggers.length * 0.4 +
        liveSubscriptions.length * 0.7,
        0,
        12,
      )
      const projectMode = resolveProjectInputMode(
        snapshot.triggers.length,
        hasMultimodalNode,
        primaryTopology,
        liveSubscriptions.length,
      )
      const selected = instanceId === currentAIId
      const favorite = favoriteIds.has(instanceId)
      const signatureSeed = hashString(`${instanceId}:${resolveDisplayName(ai)}:${resolveCategory(ai)}`)
      const performanceScale = clamp(
        0.9 +
        snapshot.nodes.length * 0.025 +
        snapshot.edges.length * 0.018 +
        (selected ? 0.22 : 0) +
        (favorite ? 0.08 : 0),
        0.9,
        2.1,
      )
      const latencyScale = clamp(
        runtimeStatus === 'streaming'
          ? 0.82
          : runtimeStatus === 'pending'
            ? 1.22
            : runtimeStatus === 'error'
              ? 1.3
              : runtimeStatus === 'hitl'
                ? 1.08
                : 1,
        0.8,
        1.4,
      )
      const clusterWeight = clamp(
        0.9 +
        collaborationScore * 0.06 +
        (selected ? 0.24 : 0) +
        (projectMode === 'delegate' ? 0.18 : projectMode === 'trigger' ? 0.12 : 0),
        0.9,
        1.8,
      )

      const actor: WelcomeGraphActor = {
        identity: {
          instanceId,
          name: resolveDisplayName(ai),
          category: resolveCategory(ai),
          description: resolveDescription(ai),
          nodeCount: snapshot.nodes.length,
          edgeCount: snapshot.edges.length,
          baseShape,
          signatureSeed,
        },
        runtime: {
          instanceId,
          status: runtimeStatus,
          connectivity: liveSubscriptions.length > 0 ? 'active' : selected ? 'idle' : 'unknown',
          liveSessionCount: liveSubscriptions.length,
          pendingCount,
          errorCount,
          lastActiveAt,
        },
        topology: {
          instanceId,
          primaryMode: primaryTopology,
          edgeCounts,
          nodeCount: snapshot.nodes.length,
          edgeCount: snapshot.edges.length,
          triggerCount: snapshot.triggers.length,
        },
        evolution: {
          instanceId,
          sessionCount: liveSubscriptions.length,
          corpusTouchpoints: detectCorpusTouchpoints(snapshot.nodes),
          freshnessHours,
          collaborationScore,
        },
        formation: {
          instanceId,
          inputMode: projectMode,
          collaborative: collaborationScore > 1.2,
          formationShape: projectMode === 'trigger'
            ? 'helix'
            : projectMode === 'delegate'
              ? 'network'
              : projectMode === 'multimodal'
                ? 'sphere'
                : baseShape,
          activationWeight: clamp(
            0.8 +
            liveSubscriptions.length * 0.18 +
            (selected ? 0.28 : 0) +
            (favorite ? 0.12 : 0) +
            (projectMode !== 'idle' ? 0.18 : 0),
            0.8,
            2.4,
          ),
        },
        performanceScale,
        latencyScale,
        clusterWeight,
        favorite,
        selected,
      }

      return actor
    })
    .filter((actor): actor is WelcomeGraphActor => Boolean(actor))
    .sort((left, right) => (
      right.formation.activationWeight - left.formation.activationWeight ||
      right.performanceScale - left.performanceScale
    ))
    .slice(0, maxActors)

  const shapeSequence = uniqueShapes([
    ...actors.filter((actor) => actor.selected).map((actor) => actor.formation.formationShape),
    ...actors.filter((actor) => actor.formation.collaborative).map((actor) => actor.formation.formationShape),
    ...actors.map((actor) => actor.identity.baseShape),
    ...FALLBACK_SHAPES,
  ])

  const collaborationLevel = actors.length > 0
    ? clamp(
      actors.reduce((sum, actor) => sum + actor.evolution.collaborationScore, 0) / (actors.length * 6),
      0,
      1,
    )
    : 0

  const activeProjectActor = actors.find((actor) => actor.selected) || actors[0]
  const signature = actors.map((actor) => (
    `${actor.identity.instanceId}:${actor.runtime.status}:${actor.topology.primaryMode}:${actor.formation.inputMode}`
  )).join('|')

  return {
    signature,
    actors,
    shapeSequence,
    projectMode: activeProjectActor?.formation.inputMode ?? 'idle',
    collaborationLevel,
  }
}
