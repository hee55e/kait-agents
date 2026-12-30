import {
  CANVAS_DEFAULT_DOCUMENT_NAME,
  CANVAS_WORKSPACE_ID,
  CANVAS_WORKSPACE_SCHEMA_VERSION,
  CANVAS_WORKSPACE_SIGNATURE_SAVED_AT,
  DEFAULT_VIEW,
  MAX_SCALE,
  MIN_SCALE,
  clamp,
  cloneCanvasEdge,
  cloneCanvasNode,
  cloneCanvasViewState,
  cloneWorkspaceDocument,
  coerceSavedAtMillis,
  isFiniteNumber,
  normalizeText,
  parsePersistedCanvasEdge,
  parsePersistedCanvasNode,
  resolveNodeTargetAiId,
  type CanvasBindingEdge,
  type CanvasViewState,
  type CanvasWindowNode,
  type WorkspaceDocument,
} from './canvasWorkspaceModel'

export type WorkspaceSnapshotSource = 'local' | 'backend'

export interface ParsedWorkspaceSnapshot {
  documents: WorkspaceDocument[]
  activeDocumentId: string
  savedAt: number
  ownerScope: string | null
}

export interface WorkspaceSnapshotCandidate {
  parsed: ParsedWorkspaceSnapshot
  serialized: string
  source: WorkspaceSnapshotSource
}

export interface WorkspaceRuntimeCounters {
  nodeId: number
  edgeId: number
  z: number
}

const createWorkspaceDocumentId = (): string => {
  const random = Math.random().toString(36).slice(2, 9)
  return `canvas-doc-${Date.now().toString(36)}-${random}`
}

export const createEmptyWorkspaceDocument = (name: string = CANVAS_DEFAULT_DOCUMENT_NAME): WorkspaceDocument => ({
  id: createWorkspaceDocumentId(),
  name: normalizeText(name) || CANVAS_DEFAULT_DOCUMENT_NAME,
  savedAt: Date.now(),
  view: { ...DEFAULT_VIEW },
  nodes: [],
  edges: [],
})

const parseWorkspaceDocumentGraph = (
  source: Record<string, unknown>
): { view: CanvasViewState; nodes: CanvasWindowNode[]; edges: CanvasBindingEdge[] } | null => {
  const persistedNodes = Array.isArray(source.nodes)
    ? source.nodes
      .map((item, index) => parsePersistedCanvasNode(item, index))
      .filter((node): node is CanvasWindowNode => Boolean(node))
    : []
  const nodeMap = new Map<string, CanvasWindowNode>(persistedNodes.map((node) => [node.id, node]))
  const persistedEdges = Array.isArray(source.edges)
    ? source.edges
      .map((item, index) => parsePersistedCanvasEdge(item, index, nodeMap))
      .filter((edge): edge is CanvasBindingEdge => Boolean(edge))
    : []
  const persistedView = (source.view && typeof source.view === 'object' && !Array.isArray(source.view))
    ? source.view as Record<string, unknown>
    : null
  if (!persistedView) return null

  return {
    view: {
      x: isFiniteNumber(persistedView.x) ? persistedView.x : DEFAULT_VIEW.x,
      y: isFiniteNumber(persistedView.y) ? persistedView.y : DEFAULT_VIEW.y,
      scale: isFiniteNumber(persistedView.scale)
        ? clamp(persistedView.scale, MIN_SCALE, MAX_SCALE)
        : DEFAULT_VIEW.scale,
    },
    nodes: persistedNodes,
    edges: persistedEdges,
  }
}

const parseWorkspaceDocument = (
  raw: unknown,
  index: number
): WorkspaceDocument | null => {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null
  const source = raw as Record<string, unknown>
  const graph = parseWorkspaceDocumentGraph(source)
  if (!graph) return null
  return {
    id: normalizeText(source.id) || `canvas-doc-${index + 1}`,
    name: normalizeText(source.name) || `Canvas ${index + 1}`,
    savedAt: coerceSavedAtMillis(source.savedAt) || Date.now(),
    view: graph.view,
    nodes: graph.nodes,
    edges: graph.edges,
  }
}

export const parseWorkspaceDocumentsSnapshot = (
  snapshot: unknown
): ParsedWorkspaceSnapshot | null => {
  if (!snapshot || typeof snapshot !== 'object' || Array.isArray(snapshot)) {
    return null
  }
  const source = snapshot as Record<string, unknown>
  const documents = (() => {
    if (Array.isArray(source.documents)) {
      return source.documents
        .map((item, index) => parseWorkspaceDocument(item, index))
        .filter((document): document is WorkspaceDocument => Boolean(document))
    }
    const legacyGraph = parseWorkspaceDocumentGraph(source)
    if (!legacyGraph) return []
    return [{
      id: normalizeText(source.activeDocumentId) || 'canvas-doc-1',
      name: CANVAS_DEFAULT_DOCUMENT_NAME,
      savedAt: coerceSavedAtMillis(source.savedAt) || Date.now(),
      view: legacyGraph.view,
      nodes: legacyGraph.nodes,
      edges: legacyGraph.edges,
    }]
  })()
  if (documents.length === 0) return null

  const requestedActiveId = normalizeText(source.activeDocumentId)
  return {
    documents,
    activeDocumentId: documents.some((document) => document.id === requestedActiveId)
      ? requestedActiveId
      : documents[0].id,
    savedAt: coerceSavedAtMillis(source.savedAt) || Date.now(),
    ownerScope: normalizeText(source.ownerScope || source.owner_scope) || null,
  }
}

export const selectPreferredWorkspaceSnapshotCandidate = (
  ...candidates: Array<WorkspaceSnapshotCandidate | null>
): WorkspaceSnapshotCandidate | null => {
  let preferred: WorkspaceSnapshotCandidate | null = null
  candidates.forEach((candidate) => {
    if (!candidate) return
    if (!preferred || candidate.parsed.savedAt > preferred.parsed.savedAt) {
      preferred = candidate
      return
    }
    if (
      candidate.parsed.savedAt === preferred.parsed.savedAt
      && candidate.source === 'backend'
      && preferred.source !== 'backend'
    ) {
      preferred = candidate
    }
  })
  return preferred
}

export const getWorkspaceRuntimeCounters = (sourceDocuments: WorkspaceDocument[]): WorkspaceRuntimeCounters => {
  let maxNodeId = 0
  let maxEdgeId = 0
  let maxZ = 40
  sourceDocuments.forEach((document) => {
    document.nodes.forEach((node) => {
      const match = /^canvas-node-(\d+)$/.exec(node.id)
      if (match) maxNodeId = Math.max(maxNodeId, Number(match[1]))
      maxZ = Math.max(maxZ, node.layout.z || 0)
    })
    document.edges.forEach((edge) => {
      const match = /^canvas-edge-(\d+)$/.exec(edge.id)
      if (match) maxEdgeId = Math.max(maxEdgeId, Number(match[1]))
    })
  })
  return { nodeId: maxNodeId, edgeId: maxEdgeId, z: Math.max(40, maxZ) }
}

export const serializeWorkspaceDocument = (document: WorkspaceDocument): Record<string, unknown> => ({
  id: document.id,
  name: document.name,
  savedAt: document.savedAt,
  view: {
    x: document.view.x,
    y: document.view.y,
    scale: document.view.scale,
  },
  nodes: document.nodes.map((node) => ({
    id: node.id,
    type: node.type,
    layout: {
      x: node.layout.x,
      y: node.layout.y,
      width: node.layout.width,
      height: node.layout.height,
      z: node.layout.z,
    },
    data: {
      bindMode: node.data.bindMode,
      targetAiId: resolveNodeTargetAiId(node.data) || null,
      aiName: node.data.aiName || null,
      boundAiId: node.data.boundAiId || null,
      boundAiName: node.data.boundAiName || null,
      sessionId: node.data.sessionId,
      sessionKey: node.data.sessionKey || null,
      collapsed: node.data.collapsed === true,
      expandedWidth: node.data.expandedWidth ?? null,
      expandedHeight: node.data.expandedHeight ?? null,
      collapsedWidth: node.data.collapsedWidth ?? null,
      collapsedHeight: node.data.collapsedHeight ?? null,
      mediaKind: node.data.mediaKind ?? null,
      mediaRef: node.data.mediaRef ?? null,
      mediaMime: node.data.mediaMime ?? null,
      naturalWidth: node.data.naturalWidth ?? null,
      naturalHeight: node.data.naturalHeight ?? null,
      mediaSource: node.data.mediaSource ?? null,
    },
  })),
  edges: document.edges.map((edge) => ({
    id: edge.id,
    sourceId: edge.sourceId,
    targetId: edge.targetId,
    createdAt: edge.createdAt,
    relation: edge.relation || 'context',
    boundAiId: edge.boundAiId || null,
    boundAiName: edge.boundAiName || null,
    boundBindMode: edge.boundBindMode || null,
  })),
})

export const buildWorkspaceSnapshotSignatureFromParsed = (
  parsed: ParsedWorkspaceSnapshot
): string => {
  const documents = parsed.documents.map((document) => ({
    ...cloneWorkspaceDocument(document),
    savedAt: CANVAS_WORKSPACE_SIGNATURE_SAVED_AT,
  }))
  const resolvedActiveId = documents.some((document) => document.id === parsed.activeDocumentId)
    ? parsed.activeDocumentId
    : documents[0]?.id
  const activeDocument = documents.find((document) => document.id === resolvedActiveId) || documents[0]
  return JSON.stringify({
    version: CANVAS_WORKSPACE_SCHEMA_VERSION,
    workspaceId: CANVAS_WORKSPACE_ID,
    savedAt: CANVAS_WORKSPACE_SIGNATURE_SAVED_AT,
    ownerScope: parsed.ownerScope,
    activeDocumentId: resolvedActiveId,
    documents: documents.map(serializeWorkspaceDocument),
    view: activeDocument?.view ? cloneCanvasViewState(activeDocument.view) : { ...DEFAULT_VIEW },
    nodes: activeDocument?.nodes.map(cloneCanvasNode) || [],
    edges: activeDocument?.edges.map(cloneCanvasEdge) || [],
  })
}
