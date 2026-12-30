import type { FloatingPaletteLayout } from '../FloatingPalette'
import { generateClientSessionId } from '../../chat/core/helpers/sessionRuntime'
import { normalizeCanvasBindMode, type CanvasBindMode } from '../../viewport/canvasBinding'
import type { CanvasMediaKind, CanvasMediaSource, CanvasMediaStatus } from '../canvasMedia/mediaDescriptor'

export type CanvasWindowType = 'chat' | 'explorer' | 'files' | 'search' | 'plugins' | 'viewport' | 'trigger' | 'debug' | 'mcp' | 'media'
export type CanvasNodeRole = 'entity' | 'instrument' | 'global'
export type CanvasEdgeRelation = 'context' | 'viewport_open'

export interface CanvasWindowNode {
  id: string
  type: CanvasWindowType
  title: string
  layout: FloatingPaletteLayout
  data: {
    bindMode: CanvasBindMode
    targetAiId?: string
    // Backward-compat alias for historical payloads.
    aiInstanceId?: string
    aiName?: string
    boundAiId?: string
    boundAiName?: string
    sessionId?: string | null
    sessionKey?: string | null
    collapsed?: boolean
    expandedWidth?: number
    expandedHeight?: number
    collapsedWidth?: number
    collapsedHeight?: number
    // Media object fields (node.type === 'media'). Owner: canvasMedia/*.
    mediaKind?: CanvasMediaKind
    mediaRef?: string
    mediaMime?: string
    naturalWidth?: number
    naturalHeight?: number
    mediaSource?: CanvasMediaSource
    mediaStatus?: CanvasMediaStatus
    objectUrl?: string
  }
}

export interface CanvasBindingEdge {
  id: string
  sourceId: string
  targetId: string
  createdAt: number
  relation?: CanvasEdgeRelation
  boundAiId?: string
  boundAiName?: string
  boundBindMode?: CanvasBindMode
}

export interface CanvasViewState {
  x: number
  y: number
  scale: number
}

export interface WorkspaceDocument {
  id: string
  name: string
  savedAt: number
  view: CanvasViewState
  nodes: CanvasWindowNode[]
  edges: CanvasBindingEdge[]
}

export const MIN_SCALE = 0.2
export const MAX_SCALE = 2.4
export const DEFAULT_VIEW: CanvasViewState = { x: 48, y: 36, scale: 1 }
export const CANVAS_WORKSPACE_SCHEMA_VERSION = 2
export const CANVAS_WORKSPACE_ID = 'workspace-main'
export const CANVAS_DEFAULT_DOCUMENT_NAME = 'Canvas 1'
export const CANVAS_WORKSPACE_SIGNATURE_SAVED_AT = 1

const COLLAPSED_AI_PROFILE_DEFAULT_SIZE = 112
const CHAT_COLLAPSED_MIN_WIDTH = 52
const CHAT_COLLAPSED_MIN_HEIGHT = 48
const NODE_SIZE_SNAP_THRESHOLD_PX = 18
const COLLAPSED_NODE_SIZE_SNAP_THRESHOLD_PX = 10

export const WINDOW_DEFAULTS: Record<CanvasWindowType, { width: number; height: number; minWidth: number; minHeight: number }> = {
  chat: { width: 520, height: 560, minWidth: 360, minHeight: 320 },
  explorer: { width: 340, height: 580, minWidth: 280, minHeight: 320 },
  files: { width: 360, height: 620, minWidth: 300, minHeight: 360 },
  search: { width: 380, height: 520, minWidth: 320, minHeight: 320 },
  plugins: { width: 430, height: 620, minWidth: 360, minHeight: 340 },
  viewport: { width: 920, height: 640, minWidth: 520, minHeight: 340 },
  trigger: { width: 430, height: 620, minWidth: 360, minHeight: 340 },
  debug: { width: 460, height: 560, minWidth: 360, minHeight: 320 },
  mcp: { width: 460, height: 620, minWidth: 360, minHeight: 340 },
  media: { width: 320, height: 320, minWidth: 80, minHeight: 80 },
}

const CANVAS_NODE_TYPE_ALIASES: Record<string, CanvasWindowType> = {
  chat: 'chat',
  ai: 'chat',
  ai_chat: 'chat',
  assistant: 'chat',
  explorer: 'explorer',
  ai_explorer: 'explorer',
  open_explorer: 'explorer',
  files: 'files',
  search: 'search',
  plugins: 'plugins',
  viewport: 'viewport',
  trigger: 'trigger',
  trigger_panel: 'trigger',
  'trigger-panel': 'trigger',
  triggerpanel: 'trigger',
  debug: 'debug',
  debug_panel: 'debug',
  'debug-panel': 'debug',
  debugpanel: 'debug',
  mcp: 'mcp',
  media: 'media',
}

export const clamp = (value: number, min: number, max: number): number => Math.min(max, Math.max(min, value))
export const normalizeText = (value: unknown): string => (typeof value === 'string' ? value.trim() : '')
export const normalizeBoolean = (value: unknown): boolean => value === true
export const isFiniteNumber = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value)

export const coerceSavedAtMillis = (value: unknown): number | null => {
  if (typeof value === 'number' && Number.isFinite(value) && value > 0) {
    return Math.trunc(value)
  }
  if (typeof value === 'string') {
    const trimmed = value.trim()
    if (!trimmed) return null
    const parsed = Number(trimmed)
    if (Number.isFinite(parsed) && parsed > 0) {
      return Math.trunc(parsed)
    }
  }
  return null
}

const normalizeCanvasWindowType = (value: unknown): CanvasWindowType | null => {
  const key = normalizeText(value).toLowerCase()
  if (!key) return null
  return CANVAS_NODE_TYPE_ALIASES[key] || null
}

export const getNodeRole = (type: CanvasWindowType): CanvasNodeRole => {
  if (type === 'chat') return 'entity'
  if (type === 'viewport' || type === 'trigger' || type === 'debug') return 'instrument'
  return 'global'
}

export const isEntityNode = (node: CanvasWindowNode): boolean => getNodeRole(node.type) === 'entity'
export const isInstrumentNode = (node: CanvasWindowNode): boolean => getNodeRole(node.type) === 'instrument'
export const isViewportNode = (node: CanvasWindowNode): boolean => node.type === 'viewport'
export const isViewportOpenSourceNode = (node: CanvasWindowNode): boolean => node.type === 'files'
export const isCanvasEdgeContextRelation = (edge: CanvasBindingEdge): boolean => (edge.relation || 'context') === 'context'
export const isCanvasEdgeViewportOpenRelation = (edge: CanvasBindingEdge): boolean => edge.relation === 'viewport_open'
export const isCanvasEdgeSourceNode = (node: CanvasWindowNode): boolean => isEntityNode(node) || isViewportOpenSourceNode(node)

export const getWindowMinimums = (
  type: CanvasWindowType,
  collapsed: boolean = false
): { minWidth: number; minHeight: number } => {
  if (type === 'chat' && collapsed) {
    return {
      minWidth: CHAT_COLLAPSED_MIN_WIDTH,
      minHeight: CHAT_COLLAPSED_MIN_HEIGHT,
    }
  }
  const size = WINDOW_DEFAULTS[type]
  return {
    minWidth: size.minWidth,
    minHeight: size.minHeight,
  }
}

export const normalizeNodeLayout = (
  type: CanvasWindowType,
  layout: FloatingPaletteLayout,
  collapsed: boolean = false
): FloatingPaletteLayout => {
  if (type === 'chat' && collapsed) {
    return {
      ...layout,
      width: Math.max(CHAT_COLLAPSED_MIN_WIDTH, layout.width),
      height: Math.max(CHAT_COLLAPSED_MIN_HEIGHT, layout.height),
    }
  }
  const mins = getWindowMinimums(type, collapsed)
  return {
    ...layout,
    width: Math.max(mins.minWidth, layout.width),
    height: Math.max(mins.minHeight, layout.height),
  }
}

export const getNodeDefaultSize = (
  type: CanvasWindowType,
  options?: { collapsed?: boolean }
): { width: number; height: number } => {
  if (type === 'chat' && options?.collapsed) {
    return {
      width: COLLAPSED_AI_PROFILE_DEFAULT_SIZE,
      height: COLLAPSED_AI_PROFILE_DEFAULT_SIZE,
    }
  }
  const defaults = WINDOW_DEFAULTS[type]
  return {
    width: defaults.width,
    height: defaults.height,
  }
}

export const snapNodeLayoutToDefaultSize = (
  node: CanvasWindowNode,
  layout: FloatingPaletteLayout
): FloatingPaletteLayout => {
  const collapsed = node.type === 'chat' && node.data.collapsed === true
  const baseline = getNodeDefaultSize(node.type, { collapsed })
  const threshold = collapsed ? COLLAPSED_NODE_SIZE_SNAP_THRESHOLD_PX : NODE_SIZE_SNAP_THRESHOLD_PX
  const shouldSnapBoth = collapsed
    ? Math.abs(layout.width - baseline.width) <= threshold && Math.abs(layout.height - baseline.height) <= threshold
    : false

  return {
    ...layout,
    width: shouldSnapBoth || Math.abs(layout.width - baseline.width) <= threshold ? baseline.width : layout.width,
    height: shouldSnapBoth || Math.abs(layout.height - baseline.height) <= threshold ? baseline.height : layout.height,
  }
}

export const resolveNodeTargetAiId = (data: CanvasWindowNode['data']): string | undefined => {
  const normalized = normalizeText(data.targetAiId || data.aiInstanceId || data.boundAiId)
  return normalized || undefined
}

export const resolveNodeBindMode = (type: CanvasWindowType, data?: Partial<CanvasWindowNode['data']>): CanvasBindMode => {
  if (data?.bindMode === 'global' || data?.bindMode === 'pinned') {
    return data.bindMode
  }
  if (type === 'chat') {
    const targetAiId = normalizeText(data?.targetAiId || data?.aiInstanceId)
    if (targetAiId) return 'pinned'
  }
  return 'global'
}

export const isValidCanvasNode = (node: CanvasWindowNode): boolean => (
  Boolean(node.id.trim())
  && Object.prototype.hasOwnProperty.call(WINDOW_DEFAULTS, node.type)
  && isFiniteNumber(node.layout.x)
  && isFiniteNumber(node.layout.y)
  && isFiniteNumber(node.layout.width)
  && isFiniteNumber(node.layout.height)
  && isFiniteNumber(node.layout.z)
  && node.layout.width > 0
  && node.layout.height > 0
  && Boolean(normalizeText(node.data.sessionId) || normalizeText(node.data.sessionKey))
  && (node.data.bindMode === 'global' || node.data.bindMode === 'pinned')
)

export const isValidCanvasEdge = (
  edge: CanvasBindingEdge,
  nodeMap: Map<string, CanvasWindowNode>
): boolean => {
  if (!edge.id.trim()) return false
  if (edge.sourceId === edge.targetId) return false
  const source = nodeMap.get(edge.sourceId)
  const target = nodeMap.get(edge.targetId)
  if (!source || !target) return false

  if (isCanvasEdgeViewportOpenRelation(edge)) {
    return isViewportOpenSourceNode(source) && isViewportNode(target)
  }

  const resolvedBoundAiId = normalizeText(
    edge.boundAiId
    || resolveNodeTargetAiId(source.data)
    || source.data.boundAiId
    || target.data.boundAiId
    || resolveNodeTargetAiId(target.data)
  )
  if (!resolvedBoundAiId) return false
  if ((edge.boundBindMode || 'pinned') !== 'pinned') return false
  return isEntityNode(source) && isInstrumentNode(target)
}

export const getWindowTitle = (type: CanvasWindowType, data: CanvasWindowNode['data']): string => {
  if (type === 'chat') {
    const aiName = (data.aiName || '').trim()
    if (data.collapsed) return aiName || 'AI'
    if (data.bindMode === 'global') return 'AI Chat'
    return aiName ? `${aiName} Chat` : 'Pinned AI Chat'
  }
  if (type === 'explorer') return 'AI Explorer'
  if (type === 'files') return 'Files Explorer'
  if (type === 'search') return 'Search'
  if (type === 'plugins') return 'Plugins'
  if (type === 'viewport') return 'Viewport'
  if (type === 'trigger') return 'Trigger'
  if (type === 'debug') return 'Debug'
  if (type === 'media') return data.mediaKind === 'video' ? 'Video' : 'Image'
  return 'MCP Servers'
}

export const parsePersistedCanvasNode = (raw: unknown, index: number): CanvasWindowNode | null => {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null
  const source = raw as Record<string, unknown>
  const type = normalizeCanvasWindowType(source.type)
  if (!type) return null

  const sourceLayout = (source.layout && typeof source.layout === 'object' && !Array.isArray(source.layout))
    ? source.layout as Record<string, unknown>
    : {}
  const layout: FloatingPaletteLayout = {
    x: isFiniteNumber(sourceLayout.x) ? sourceLayout.x : 80 + index * 12,
    y: isFiniteNumber(sourceLayout.y) ? sourceLayout.y : 64 + index * 10,
    width: isFiniteNumber(sourceLayout.width) ? sourceLayout.width : WINDOW_DEFAULTS[type].width,
    height: isFiniteNumber(sourceLayout.height) ? sourceLayout.height : WINDOW_DEFAULTS[type].height,
    z: isFiniteNumber(sourceLayout.z) ? sourceLayout.z : index + 1,
  }

  const sourceData = (source.data && typeof source.data === 'object' && !Array.isArray(source.data))
    ? source.data as Record<string, unknown>
    : {}
  const bindMode = normalizeCanvasBindMode(sourceData.bindMode || sourceData.bind_mode)
  const targetAiId = normalizeText(
    sourceData.targetAiId
    || sourceData.target_ai_id
    || sourceData.aiInstanceId
    || sourceData.ai_instance_id
  ) || undefined
  const aiName = normalizeText(sourceData.aiName || sourceData.ai_name) || undefined
  const boundAiId = normalizeText(sourceData.boundAiId || sourceData.bound_ai_id) || undefined
  const boundAiName = normalizeText(sourceData.boundAiName || sourceData.bound_ai_name) || undefined
  const sessionId = normalizeText(sourceData.sessionId || sourceData.session_id) || null
  const sessionKey = normalizeText(sourceData.sessionKey || sourceData.session_key) || sessionId || generateClientSessionId()
  const collapsed = normalizeBoolean(sourceData.collapsed)

  const nodeData: CanvasWindowNode['data'] = {
    bindMode,
    targetAiId,
    aiInstanceId: targetAiId,
    aiName,
    boundAiId,
    boundAiName,
    sessionId,
    sessionKey,
    collapsed,
    expandedWidth: isFiniteNumber(sourceData.expandedWidth) ? sourceData.expandedWidth : undefined,
    expandedHeight: isFiniteNumber(sourceData.expandedHeight) ? sourceData.expandedHeight : undefined,
    collapsedWidth: isFiniteNumber(sourceData.collapsedWidth) ? sourceData.collapsedWidth : undefined,
    collapsedHeight: isFiniteNumber(sourceData.collapsedHeight) ? sourceData.collapsedHeight : undefined,
    mediaKind: sourceData.mediaKind === 'image' || sourceData.mediaKind === 'video' ? sourceData.mediaKind : undefined,
    mediaRef: normalizeText(sourceData.mediaRef) || undefined,
    mediaMime: normalizeText(sourceData.mediaMime) || undefined,
    naturalWidth: isFiniteNumber(sourceData.naturalWidth) ? sourceData.naturalWidth : undefined,
    naturalHeight: isFiniteNumber(sourceData.naturalHeight) ? sourceData.naturalHeight : undefined,
    mediaSource: sourceData.mediaSource === 'ai' || sourceData.mediaSource === 'paste' || sourceData.mediaSource === 'drop' || sourceData.mediaSource === 'import' ? sourceData.mediaSource : undefined,
  }

  const node: CanvasWindowNode = {
    id: normalizeText(source.id) || `canvas-node-${index + 1}`,
    type,
    title: getWindowTitle(type, nodeData),
    data: nodeData,
    layout: normalizeNodeLayout(type, layout, collapsed),
  }
  return isValidCanvasNode(node) ? node : null
}

export const parsePersistedCanvasEdge = (
  raw: unknown,
  index: number,
  nodeMap: Map<string, CanvasWindowNode>
): CanvasBindingEdge | null => {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null
  const source = raw as Record<string, unknown>
  const sourceId = normalizeText(source.sourceId || source.source_id || source.source)
  const targetId = normalizeText(source.targetId || source.target_id || source.target)
  if (!sourceId || !targetId) return null

  const sourceNode = nodeMap.get(sourceId)
  const targetNode = nodeMap.get(targetId)
  const inferredBoundAiId = sourceNode && isEntityNode(sourceNode)
    ? normalizeText(resolveNodeTargetAiId(sourceNode.data))
    : ''
  const inferredBoundAiIdFromTarget = targetNode && isInstrumentNode(targetNode)
    ? normalizeText(targetNode.data.boundAiId || resolveNodeTargetAiId(targetNode.data))
    : ''
  const inferredBoundAiName = sourceNode && isEntityNode(sourceNode)
    ? normalizeText(sourceNode.data.aiName)
    : ''
  const inferredBoundAiNameFromTarget = targetNode && isInstrumentNode(targetNode)
    ? normalizeText(targetNode.data.boundAiName || targetNode.data.aiName)
    : ''
  const relation = normalizeText(source.relation || source.edgeRelation || source.edge_relation) === 'viewport_open'
    ? 'viewport_open'
    : 'context'
  const boundBindMode = normalizeCanvasBindMode(source.boundBindMode || source.bound_bind_mode || 'pinned')
  const edge: CanvasBindingEdge = {
    id: normalizeText(source.id) || `canvas-edge-${index + 1}`,
    sourceId,
    targetId,
    createdAt: isFiniteNumber(source.createdAt) ? source.createdAt : (
      isFiniteNumber(source.created_at) ? source.created_at : Date.now()
    ),
    relation,
    boundAiId: relation === 'context'
      ? (normalizeText(source.boundAiId || source.bound_ai_id) || inferredBoundAiId || inferredBoundAiIdFromTarget || undefined)
      : undefined,
    boundAiName: relation === 'context'
      ? (normalizeText(source.boundAiName || source.bound_ai_name) || inferredBoundAiName || inferredBoundAiNameFromTarget || undefined)
      : undefined,
    boundBindMode: relation === 'context'
      ? (boundBindMode === 'pinned' ? 'pinned' : 'global')
      : undefined,
  }
  return isValidCanvasEdge(edge, nodeMap) ? edge : null
}

export const cloneCanvasViewState = (view: CanvasViewState): CanvasViewState => ({
  x: view.x,
  y: view.y,
  scale: view.scale,
})

export const cloneCanvasNode = (node: CanvasWindowNode): CanvasWindowNode => ({
  ...node,
  layout: { ...node.layout },
  data: { ...node.data },
})

export const cloneCanvasEdge = (edge: CanvasBindingEdge): CanvasBindingEdge => ({ ...edge })

export const cloneWorkspaceDocument = (document: WorkspaceDocument): WorkspaceDocument => ({
  ...document,
  view: cloneCanvasViewState(document.view),
  nodes: document.nodes.map(cloneCanvasNode),
  edges: document.edges.map(cloneCanvasEdge),
})
