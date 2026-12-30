/**
 * Neural Store - Corpus Memory Management
 *
 * NeuralImprint: Processor-level long-term memory/knowledge modules
 * - module: Structured knowledge (documents, guidelines, etc.)
 * - memory: Experience/memory (conversation logs, learned content, etc.)
 *
 * CorpusGraph: Knowledge graph (Obsidian-like)
 * - Node: NeuralImprint
 * - Edge: part_of, references, tagged_with, related_to, contradicts, requires, supports
 */
import axios from 'axios'
import { createWithEqualityFn } from 'zustand/traditional'
import apiClient from '../api/client'
import { withTimeout } from '../api/client.runtimeBaseUrl'
import type { Edge, EdgeChange, Node, NodeChange } from '@xyflow/react'
import type { ProjectFile } from '../utils/projectDetector'
import type { CorpusContextProjection } from '../api/conversationCorpus.contract'
import { normalizeCorpusContextProjection } from '../utils/corpusProjection'
import {
  buildCorpusDropImportPlan,
  buildCorpusDropMetadata,
  readProjectFileContentForCorpus,
} from '../utils/corpusDropImport'

// ============================================
// Types
// ============================================

export interface RelationTypeConfig {
  label: string
  color: string
  icon: string
}

export type RelationType =
  | 'part_of'
  | 'references'
  | 'tagged_with'
  | 'related_to'
  | 'contradicts'
  | 'requires'
  | 'supports'

export interface ImprintMetadata {
  formation_source?: string
  original_filename?: string
  mime_type?: string | null
  size_bytes?: number | null
  uploaded_at?: string
  [key: string]: unknown
}

export interface NeuralImprint {
  imprint_id: string
  name: string
  content?: string
  imprint_type: string
  is_on?: boolean
  context_projection?: CorpusContextProjection
  node_type?: string
  embed_enabled?: boolean
  embed_inherited?: boolean
  imprint_metadata?: ImprintMetadata
  [key: string]: unknown
}

export interface CorpusEdge {
  edge_id: string
  source_id: string
  target_id: string
  relation_type: RelationType
  provenance?: 'manual' | 'wikilink' | 'hierarchy' | 'mined'
  weight?: number
  directed?: boolean
  [key: string]: unknown
}

export interface CorpusNodeData {
  label: string
  nodeType: string
  status?: string
  isOn: boolean
  contextProjection?: CorpusContextProjection
  [key: string]: unknown
}

export interface CorpusEdgeData {
  relationType: RelationType
  provenance?: 'manual' | 'wikilink' | 'hierarchy' | 'mined'
  weight?: number
  directed: boolean
  [key: string]: unknown
}

export interface GraphData {
  nodes: Array<{
    id: string
    label: string
    type: string
    status?: string
    is_on: boolean
    x?: number
    y?: number
  }>
  edges: Array<{
    id: string
    source: string
    target: string
    type: RelationType
    provenance?: 'manual' | 'wikilink' | 'hierarchy' | 'mined'
    weight?: number
    directed?: boolean
  }>
}

export interface EmbedStats {
  total: number
  enabled: number
  disabled: number
  [key: string]: unknown
}

export interface BulkCreateOptions {
  imprint_type?: string
  context_projection?: CorpusContextProjection
  onProgress?: (done: number, total: number) => void
}

export interface BulkCreateItem {
  name: string
  content: string
  type?: string
  size?: number
}

export interface NeuralProcessorState {
  neuralImprints: NeuralImprint[]
  isLoading: boolean
  isMutating: boolean
  pendingIds: Record<string, unknown>
  error: string | null
  loadError: string | null
  graphNodes: Node<CorpusNodeData>[]
  graphEdges: Edge<CorpusEdgeData>[]
  corpusEdges: CorpusEdge[]
  isGraphLoading: boolean
  selectedNodeId: string | null
  selectedEdgeId: string | null
  embedStats: EmbedStats | null
  isStatsLoading: boolean
}

export interface NeuralState extends NeuralProcessorState {
  processorStateById: Record<string, NeuralProcessorState>
}

export interface NeuralActions {
  fetchNeuralImprints: (processorId: string) => Promise<void>

  fetchContentProjectionNeuralImprints: (processorId: string) => Promise<NeuralImprint[]>
  createNeuralImprint: (
    processorId: string,
    imprintData: Partial<NeuralImprint>,
    parentId?: string | null
  ) => Promise<NeuralImprint>
  updateNeuralImprint: (
    processorId: string,
    imprintId: string,
    imprintData: Partial<NeuralImprint>
  ) => Promise<NeuralImprint>
  deleteNeuralImprint: (processorId: string, imprintId: string) => Promise<void>
  bulkDeleteNeuralImprints: (
    processorId: string,
    imprintIds: string[]
  ) => Promise<{ deleted: number; failed: number }>
  bulkMoveNeuralImprints: (
    processorId: string,
    imprintIds: string[],
    targetFolderId: string | null
  ) => Promise<{ moved: number; failed: number }>
  bulkCreateNeuralImprints: (
    processorId: string,
    items: BulkCreateItem[],
    options?: BulkCreateOptions
  ) => Promise<{ created: number; failed: number }>
  importDroppedProjectFiles: (
    processorId: string,
    projectFiles: ProjectFile[]
  ) => Promise<{ created: number; failed: number }>
  clearNeuralImprints: () => void
  clearError: () => void
  fetchCorpusGraph: (processorId: string) => Promise<void>
  fetchCorpusEdges: (processorId: string) => Promise<void>
  createCorpusEdge: (processorId: string, edgeData: Partial<CorpusEdge>) => Promise<CorpusEdge>
  deleteCorpusEdge: (processorId: string, edgeId: string) => Promise<void>
  updateNodePosition: (
    processorId: string,
    imprintId: string,
    position: { x: number; y: number }
  ) => Promise<void>
  onNodesChange: (changes: NodeChange[]) => void
  onEdgesChange: (changes: EdgeChange[]) => void
  setSelectedNodeId: (nodeId: string | null) => void
  setSelectedEdgeId: (edgeId: string | null) => void
  clearGraph: () => void
  toggleEmbedEnabled: (
    processorId: string,
    imprintId: string,
    embedEnabled: boolean,
    cascade?: boolean
  ) => Promise<NeuralImprint>
  fetchEmbedStats: (processorId: string) => Promise<EmbedStats | null>
  reindexAll: (processorId: string) => Promise<unknown>
  reindexSingle: (processorId: string, imprintId: string) => Promise<unknown>
  enableEmbedding: (processorId: string, imprintId: string) => Promise<unknown>
  disableEmbedding: (processorId: string, imprintId: string) => Promise<unknown>
}

export type NeuralStore = NeuralState & NeuralActions

// ============================================
// Constants
// ============================================

export const RELATION_TYPES: Record<RelationType, RelationTypeConfig> = {
  part_of: { label: 'Folder Structure', color: '#6366f1', icon: 'folder' },
  references: { label: 'References', color: '#3b82f6', icon: 'link' },
  tagged_with: { label: 'Tag', color: '#8b5cf6', icon: 'tag' },
  related_to: { label: 'Related', color: '#10b981', icon: 'arrow' },
  contradicts: { label: 'Contradicts', color: '#ef4444', icon: 'warning' },
  requires: { label: 'Requires', color: '#f59e0b', icon: 'up' },
  supports: { label: 'Supports', color: '#22c55e', icon: 'check' },
}

const CORPUS_LOAD_TIMEOUT_MS = 15000
const CORPUS_MUTATION_TIMEOUT_MS = 45000
const CORPUS_BULK_MUTATION_TIMEOUT_MS = 90000

function getCorpusRequestErrorMessage(error: unknown, fallback: string): string {
  const responseDetail = axios.isAxiosError(error) ? error.response?.data?.detail : null
  if (typeof responseDetail === 'string' && responseDetail.trim()) {
    return responseDetail.trim()
  }

  if (error instanceof Error && error.message.trim()) {
    return error.message.trim()
  }

  return fallback
}

function normalizeCorpusPath(rawPath: unknown): string | null {
  if (typeof rawPath !== 'string') return null
  const raw = rawPath.trim().replace(/\\/g, '/')
  if (!raw) return null
  const withRoot = raw.startsWith('/') ? raw : `/${raw}`
  const normalized = withRoot
  const compacted = normalized.replace(/\/+/g, '/')
  const withoutTrailingSlash = compacted === '/' ? compacted : compacted.replace(/\/$/, '')
  return withoutTrailingSlash === '/' ? null : withoutTrailingSlash
}

function getImprintVfsPath(imprint: Partial<NeuralImprint> | null | undefined): string | null {
  const kind = inferCorpusRootKind(imprint?.imprint_type)
  const metadata = imprint?.imprint_metadata
  if (!metadata || typeof metadata !== 'object') return null
  const direct = coerceCorpusPathRoot(metadata.path ?? metadata.vfs_path, kind)
  if (direct) return direct
  const folder = coerceCorpusPathRoot(metadata.folder, kind)
  const name = typeof imprint?.name === 'string' ? imprint.name.trim() : ''
  return folder && name ? coerceCorpusPathRoot(`${folder}/${name}`, kind) : null
}

function inferCorpusRootKind(imprintType: unknown, fallback: 'knowledge' | 'memory' | 'other' = 'knowledge'): 'knowledge' | 'memory' | 'other' {
  const normalized = String(imprintType || '').trim().toLowerCase()
  if (normalized === 'memory' || normalized === 'memory_summary') return 'memory'
  if (normalized === 'module' || normalized === 'knowledge' || normalized === 'file') return 'knowledge'
  return fallback
}

const CORPUS_ROOT_KINDS = new Set(['knowledge', 'memory', 'other'])

function readCorpusRootKind(path: string | null): 'knowledge' | 'memory' | 'other' | null {
  const first = path?.split('/').filter(Boolean)[0]?.toLowerCase()
  return first && CORPUS_ROOT_KINDS.has(first) ? first as 'knowledge' | 'memory' | 'other' : null
}

function coerceCorpusPathRoot(
  rawPath: unknown,
  kind: 'knowledge' | 'memory' | 'other'
): string | null {
  const normalized = normalizeCorpusPath(rawPath)
  if (!normalized) return null
  if (readCorpusRootKind(normalized)) return normalized
  return `/${kind}${normalized}`.replace(/\/+/g, '/')
}

function parentFolderFromPath(path: string, kind: 'knowledge' | 'memory' | 'other'): string {
  const parts = path.split('/').filter(Boolean)
  if (parts.length <= 1) return `/${kind}`
  return `/${parts.slice(0, -1).join('/')}`
}

function sanitizeVfsSegment(value: unknown): string {
  const raw = String(value || '').trim().replace(/\\/g, '/').split('/').filter(Boolean).pop() || 'untitled'
  return raw.replace(/[^\p{L}\p{N}_.-]+/gu, '-').replace(/^[-_.]+|[-_.]+$/g, '') || 'untitled'
}

function ensureCreatedImprintVfsMetadata(
  imprint: NeuralImprint,
  requested: Partial<NeuralImprint>,
  parent: NeuralImprint | null,
): NeuralImprint {
  const existingPath = getImprintVfsPath(imprint)
  if (existingPath) {
    const kind = readCorpusRootKind(existingPath) || inferCorpusRootKind(imprint.imprint_type)
    const folder = parentFolderFromPath(existingPath, kind)
    return {
      ...imprint,
      imprint_metadata: {
        ...(imprint.imprint_metadata || {}),
        path: existingPath,
        folder,
        is_dir: String(imprint.node_type || requested.node_type || '').toLowerCase() === 'folder',
      },
    }
  }

  const parentPath = getImprintVfsPath(parent)
  const parentKind = parentPath?.split('/').filter(Boolean)[0] as 'knowledge' | 'memory' | 'other' | undefined
  const requestedMetadata = requested.imprint_metadata && typeof requested.imprint_metadata === 'object' ? requested.imprint_metadata : {}
  const kind = parentKind || inferCorpusRootKind(requested.imprint_type || imprint.imprint_type)
  const requestedFolder = coerceCorpusPathRoot(requestedMetadata.folder, kind)
  const requestedPath = coerceCorpusPathRoot(requestedMetadata.path ?? requestedMetadata.vfs_path, kind)
  const folder = requestedFolder || parentPath || `/${kind}`
  const path = requestedPath || coerceCorpusPathRoot(`${folder}/${sanitizeVfsSegment(imprint.name || requested.name || 'untitled')}`, kind) || `/${kind}/untitled`

  return {
    ...imprint,
    imprint_metadata: {
      ...(imprint.imprint_metadata || {}),
      ...requestedMetadata,
      path,
      folder,
      is_dir: String(imprint.node_type || requested.node_type || '').toLowerCase() === 'folder',
    },
  }
}


function normalizeFetchedImprintVfsMetadata(imprint: NeuralImprint): NeuralImprint {
  const contextProjection = normalizeCorpusContextProjection(imprint.context_projection, imprint.is_on)
  const normalizedImprint: NeuralImprint = {
    ...imprint,
    context_projection: contextProjection,
    // Read-only compatibility mirror. Mutation payloads must send context_projection only.
    is_on: contextProjection === 'content',
  }
  if (String(normalizedImprint.node_type || '').trim().toLowerCase() === 'tag') return normalizedImprint
  return ensureCreatedImprintVfsMetadata(normalizedImprint, normalizedImprint, null)
}

function rewriteImprintVfsRootForType(
  imprint: Partial<NeuralImprint> | null | undefined,
  nextImprintType: unknown
): ImprintMetadata | null {
  const kind = inferCorpusRootKind(nextImprintType)
  const currentPath = getImprintVfsPath(imprint)
  if (!currentPath) return null

  const parts = currentPath.split('/').filter(Boolean)
  const hasKnownRoot = parts.length > 0 && CORPUS_ROOT_KINDS.has(parts[0].toLowerCase())
  const suffix = hasKnownRoot ? parts.slice(1) : parts
  if (suffix.length === 0) return null

  const path = `/${[kind, ...suffix].join('/')}`
  const folder = parentFolderFromPath(path, kind)
  return {
    ...(imprint?.imprint_metadata || {}),
    path,
    vfs_path: path,
    folder,
  }
}

// ============================================
// Helpers
// ============================================

const createEmptyProcessorState = (): NeuralProcessorState => ({
  neuralImprints: [],
  isLoading: false,
  isMutating: false,
  pendingIds: {},
  error: null,
  loadError: null,
  graphNodes: [],
  graphEdges: [],
  corpusEdges: [],
  isGraphLoading: false,
  selectedNodeId: null,
  selectedEdgeId: null,
  embedStats: null,
  isStatsLoading: false,
})

function cloneLegacyProcessorState(state: NeuralState): NeuralProcessorState {
  return {
    neuralImprints: state.neuralImprints,
    isLoading: state.isLoading,
    isMutating: state.isMutating,
    pendingIds: state.pendingIds,
    error: state.error,
    loadError: state.loadError,
    graphNodes: state.graphNodes,
    graphEdges: state.graphEdges,
    corpusEdges: state.corpusEdges,
    isGraphLoading: state.isGraphLoading,
    selectedNodeId: state.selectedNodeId,
    selectedEdgeId: state.selectedEdgeId,
    embedStats: state.embedStats,
    isStatsLoading: state.isStatsLoading,
  }
}

function buildLegacyMirror(slice: NeuralProcessorState): NeuralState {
  return {
    ...slice,
    processorStateById: {},
  }
}

function getStoredProcessorState(state: NeuralState, processorId: string): NeuralProcessorState {
  return state.processorStateById[processorId] || createEmptyProcessorState()
}

export function selectNeuralProcessorState(
  state: Pick<NeuralState, keyof NeuralState>,
  processorId?: string | null
): NeuralProcessorState {
  if (processorId) {
    return state.processorStateById?.[processorId] || createEmptyProcessorState()
  }
  return cloneLegacyProcessorState(state as NeuralState)
}

type ProcessorStateUpdater =
  | Partial<NeuralProcessorState>
  | ((state: NeuralProcessorState) => Partial<NeuralProcessorState>)

function mergeProcessorState(
  state: NeuralState,
  processorId: string,
  updater: ProcessorStateUpdater
): Partial<NeuralState> {
  const current = getStoredProcessorState(state, processorId)
  const patch = typeof updater === 'function' ? updater(current) : updater
  const next = { ...current, ...patch }
  return {
    ...buildLegacyMirror(next),
    processorStateById: {
      ...state.processorStateById,
      [processorId]: next,
    },
  }
}

function removePendingId(pendingIds: Record<string, unknown>, targetId: string): Record<string, unknown> {
  return Object.fromEntries(Object.entries(pendingIds).filter(([key]) => key !== targetId))
}

function mapAllProcessorStates(
  state: NeuralState,
  mapper: (slice: NeuralProcessorState) => NeuralProcessorState
): Record<string, NeuralProcessorState> {
  return Object.fromEntries(
    Object.entries(state.processorStateById).map(([processorId, slice]) => [processorId, mapper(slice)])
  )
}

function findAllDescendants(nodeId: string, edges: CorpusEdge[]): string[] {
  const descendants: string[] = []
  const childEdges = edges.filter((edge) => edge.relation_type === 'part_of' && edge.target_id === nodeId)
  for (const edge of childEdges) {
    descendants.push(edge.source_id)
    descendants.push(...findAllDescendants(edge.source_id, edges))
  }
  return descendants
}

function buildGraphEdge(edge: any): Edge<CorpusEdgeData> {
  return {
    id: edge.id || edge.edge_id,
    source: edge.source || edge.source_id,
    target: edge.target || edge.target_id,
    type: edge.directed !== false ? 'default' : 'straight',
    label: RELATION_TYPES[(edge.type || edge.relation_type) as RelationType]?.icon || edge.type || edge.relation_type,
    style: { stroke: RELATION_TYPES[(edge.type || edge.relation_type) as RelationType]?.color || '#888' },
    data: {
      relationType: (edge.type || edge.relation_type) as RelationType,
      provenance: edge.provenance,
      weight: edge.weight,
      directed: edge.directed !== false,
    },
  }
}

function buildGraphNodes(graphData: any): Node<CorpusNodeData>[] {
  return (graphData.nodes || []).map((node: any) => ({
    id: node.id,
    type: 'corpusNode',
    position: { x: node.x ?? Math.random() * 500, y: node.y ?? Math.random() * 400 },
    data: {
      label: node.label,
      nodeType: node.type,
      status: node.status,
      isOn: node.is_on,
      contextProjection: node.context_projection,
    },
  }))
}

function buildGraphEdges(graphData: any): Edge<CorpusEdgeData>[] {
  return (graphData.edges || []).map((edge: any) => buildGraphEdge(edge))
}

// ============================================
// Store Creator
// ============================================

const useNeuralStore = createWithEqualityFn<NeuralStore>((set, get) => {
  const activeImprintFetches = new Map<string, Promise<void>>()
  const activeEdgeFetches = new Map<string, Promise<void>>()
  const imprintFetchVersions = new Map<string, number>()

  const setProcessorState = (processorId: string, updater: ProcessorStateUpdater) => {
    set((state) => mergeProcessorState(state, processorId, updater))
  }

  const getProcessorState = (processorId: string): NeuralProcessorState => {
    return getStoredProcessorState(get(), processorId)
  }

  const beginImprintFetch = (processorId: string): number => {
    const nextVersion = (imprintFetchVersions.get(processorId) || 0) + 1
    imprintFetchVersions.set(processorId, nextVersion)
    return nextVersion
  }

  const isLatestImprintFetch = (processorId: string, version: number): boolean => {
    return imprintFetchVersions.get(processorId) === version
  }


  const invalidateImprintFetch = (processorId: string) => {
    beginImprintFetch(processorId)
    activeImprintFetches.delete(processorId)
    setProcessorState(processorId, { isLoading: false })
  }

  return {
    ...buildLegacyMirror(createEmptyProcessorState()),
    processorStateById: {},

    fetchNeuralImprints: async (processorId) => {
      if (!processorId) return

      const activeRequest = activeImprintFetches.get(processorId)
      if (activeRequest) return activeRequest

      const fetchVersion = beginImprintFetch(processorId)
      const request = (async () => {
        setProcessorState(processorId, { isLoading: true, loadError: null })
        try {
          const imprints = await withTimeout(
            apiClient.getNeuralImprints(processorId),
            CORPUS_LOAD_TIMEOUT_MS,
            'Corpus imprints load'
          )
          if (!isLatestImprintFetch(processorId, fetchVersion)) return
          setProcessorState(processorId, {
            neuralImprints: ((imprints || []) as NeuralImprint[]).map(normalizeFetchedImprintVfsMetadata),
            isLoading: false,
            loadError: null,
          })
        } catch (error) {
          if (!isLatestImprintFetch(processorId, fetchVersion)) return
          const errorMessage = getCorpusRequestErrorMessage(error, 'Corpus data could not load')
          setProcessorState(processorId, { loadError: errorMessage, isLoading: false })
          console.error('Failed to load neural imprints:', error)
        }
      })().finally(() => {
        if (activeImprintFetches.get(processorId) === request) {
          activeImprintFetches.delete(processorId)
        }
      })

      activeImprintFetches.set(processorId, request)
      return request
    },


    fetchContentProjectionNeuralImprints: async (processorId) => {
      if (!processorId) return []
      const imprints = await withTimeout(
        apiClient.getContentProjectionNeuralImprints(processorId),
        CORPUS_LOAD_TIMEOUT_MS,
        'Corpus content-projection imprints load'
      )
      return ((imprints || []) as NeuralImprint[]).map(normalizeFetchedImprintVfsMetadata)
    },

    createNeuralImprint: async (processorId, imprintData, parentId = null) => {

      invalidateImprintFetch(processorId)
      setProcessorState(processorId, { isMutating: true, error: null })
      const before = getProcessorState(processorId).neuralImprints
      const parentImprint = parentId ? before.find((item) => item.imprint_id === parentId) || null : null
      try {
        const options = parentId ? { parentId } : {}
        const newImprint = await withTimeout(
          apiClient.createNeuralImprint(processorId, imprintData as any, options),
          CORPUS_MUTATION_TIMEOUT_MS,
          'Corpus imprint create'
        )
        const projectedImprint = normalizeFetchedImprintVfsMetadata(
          ensureCreatedImprintVfsMetadata(newImprint as NeuralImprint, imprintData, parentImprint)
        )
        setProcessorState(processorId, (state) => ({
          neuralImprints: [...state.neuralImprints, projectedImprint],
          isMutating: false,
        }))

        if (parentId) {
          await get().fetchCorpusEdges(processorId)
        }

        return projectedImprint
      } catch (error) {
        const errorMessage = getCorpusRequestErrorMessage(error, 'Corpus document could not be created')
        setProcessorState(processorId, { error: errorMessage, isMutating: false })
        console.error('Failed to create neural imprint:', error)
        throw error
      }
    },

    updateNeuralImprint: async (processorId, imprintId, imprintData) => {

      invalidateImprintFetch(processorId)
      setProcessorState(processorId, (state) => ({
        isMutating: true,
        error: null,
        pendingIds: { ...state.pendingIds, [imprintId]: true },
      }))

      try {
        const existingImprint = getProcessorState(processorId).neuralImprints.find((item) => item.imprint_id === imprintId)
        const nextMetadata = imprintData.imprint_type !== undefined
          && imprintData.imprint_type !== existingImprint?.imprint_type
          ? rewriteImprintVfsRootForType(existingImprint, imprintData.imprint_type)
          : null
        const requestPayload = nextMetadata
          ? { ...imprintData, imprint_metadata: nextMetadata }
          : imprintData
        const updatedImprint = await withTimeout(
          apiClient.updateNeuralImprint(processorId, imprintId, requestPayload),
          CORPUS_MUTATION_TIMEOUT_MS,
          'Corpus imprint update'
        )
        const normalizedUpdatedImprint = normalizeFetchedImprintVfsMetadata(updatedImprint as NeuralImprint)
        setProcessorState(processorId, (state) => ({
          neuralImprints: state.neuralImprints.map((item) =>
            item.imprint_id === imprintId ? normalizedUpdatedImprint : item
          ),
          isMutating: false,
          pendingIds: removePendingId(state.pendingIds, imprintId),
        }))

        if (imprintData.content !== undefined) {
          await get().fetchCorpusEdges(processorId)
        }

        return normalizedUpdatedImprint
      } catch (error) {
        const errorMessage = getCorpusRequestErrorMessage(error, 'Corpus document could not be saved')
        setProcessorState(processorId, (state) => ({
          error: errorMessage,
          isMutating: false,
          pendingIds: removePendingId(state.pendingIds, imprintId),
        }))
        console.error('Failed to update neural imprint:', error)
        throw error
      }
    },

    deleteNeuralImprint: async (processorId, imprintId) => {

      invalidateImprintFetch(processorId)
      const before = getProcessorState(processorId).neuralImprints
      const beforeEdges = getProcessorState(processorId).corpusEdges
      const idsToDelete = [imprintId, ...findAllDescendants(imprintId, beforeEdges)]

      setProcessorState(processorId, (state) => ({
        neuralImprints: state.neuralImprints.filter((item) => !idsToDelete.includes(item.imprint_id)),
        corpusEdges: state.corpusEdges.filter(
          (edge) => !idsToDelete.includes(edge.source_id) && !idsToDelete.includes(edge.target_id)
        ),
        isMutating: true,
        error: null,
        pendingIds: { ...state.pendingIds, [imprintId]: true },
      }))

      try {
        await withTimeout(
          apiClient.deleteNeuralImprint(processorId, imprintId),
          CORPUS_MUTATION_TIMEOUT_MS,
          'Corpus imprint delete'
        )
        setProcessorState(processorId, (state) => ({
          isMutating: false,
          pendingIds: removePendingId(state.pendingIds, imprintId),
        }))
      } catch (error) {
        setProcessorState(processorId, (state) => ({
          neuralImprints: before,
          corpusEdges: beforeEdges,
          error: error instanceof Error ? error.message : 'Unknown error',
          isMutating: false,
          pendingIds: removePendingId(state.pendingIds, imprintId),
        }))
        console.error('Failed to delete neural imprint:', error)
        throw error
      }
    },

    bulkDeleteNeuralImprints: async (processorId, imprintIds) => {
      if (!imprintIds.length) return { deleted: 0, failed: 0 }


      invalidateImprintFetch(processorId)

      const before = getProcessorState(processorId).neuralImprints
      const beforeEdges = getProcessorState(processorId).corpusEdges

      const allIdsToDelete = new Set<string>()
      for (const id of imprintIds) {
        allIdsToDelete.add(id)
        findAllDescendants(id, beforeEdges).forEach((descendantId) => allIdsToDelete.add(descendantId))
      }

      setProcessorState(processorId, (state) => ({
        neuralImprints: state.neuralImprints.filter((item) => !allIdsToDelete.has(item.imprint_id)),
        corpusEdges: state.corpusEdges.filter(
          (edge) => !allIdsToDelete.has(edge.source_id) && !allIdsToDelete.has(edge.target_id)
        ),
        isMutating: true,
        error: null,
      }))

      try {
        const results = await Promise.allSettled(
          imprintIds.map((id) => withTimeout(
            apiClient.deleteNeuralImprint(processorId, id),
            CORPUS_MUTATION_TIMEOUT_MS,
            'Corpus bulk delete'
          ))
        )

        const deleted = results.filter((result) => result.status === 'fulfilled').length
        const failed = results.filter((result) => result.status === 'rejected').length

        setProcessorState(processorId, {
          isMutating: false,
          error: failed > 0 ? `${failed} items failed to delete` : null,
        })

        return { deleted, failed }
      } catch (error) {
        setProcessorState(processorId, {
          neuralImprints: before,
          corpusEdges: beforeEdges,
          error: error instanceof Error ? error.message : 'Unknown error',
          isMutating: false,
        })
        console.error('Failed to bulk delete neural imprints:', error)
        throw error
      }
    },

    bulkMoveNeuralImprints: async (processorId, imprintIds, targetFolderId) => {
      if (!imprintIds.length) return { moved: 0, failed: 0 }


      invalidateImprintFetch(processorId)

      setProcessorState(processorId, { isMutating: true, error: null })

      try {
        const result = await withTimeout(
          apiClient.bulkMoveNeuralImprints(processorId, imprintIds, targetFolderId),
          CORPUS_MUTATION_TIMEOUT_MS,
          'Corpus bulk move'
        )
        const moved = typeof result?.moved === 'number' ? result.moved : 0
        const failed = typeof result?.failed === 'number' ? result.failed : 0

        await Promise.all([get().fetchNeuralImprints(processorId), get().fetchCorpusEdges(processorId)])

        setProcessorState(processorId, {
          isMutating: false,
          error: failed > 0 ? `${failed} items failed to move` : null,
        })

        return { moved, failed }
      } catch (error) {
        const responseDetail = axios.isAxiosError(error) ? error.response?.data?.detail : null
        const errorMessage =
          typeof responseDetail === 'string' && responseDetail.length > 0
            ? responseDetail
            : error instanceof Error
              ? error.message
              : 'Unknown error'
        setProcessorState(processorId, {
          error: errorMessage,
          isMutating: false,
        })
        console.error('Failed to bulk move neural imprints:', error)
        throw error
      }
    },

    bulkCreateNeuralImprints: async (processorId, items, options = {}) => {

      invalidateImprintFetch(processorId)
      const { imprint_type = 'module', context_projection = 'content', onProgress } = options
      setProcessorState(processorId, { isMutating: true, error: null })

      try {
        const total = items.length
        let done = 0

        const results = await Promise.allSettled(
          items.map(async (item) => {
            const imprintData: Partial<NeuralImprint> = {
              name: item.name,
              content: item.content,
              imprint_type,
              context_projection,
              imprint_metadata: {
                formation_source: 'upload',
                original_filename: item.name,
                mime_type: item.type || null,
                size_bytes: item.size || null,
                uploaded_at: new Date().toISOString(),
              },
            }
            const created = await withTimeout(
              apiClient.createNeuralImprint(processorId, imprintData as any),
              CORPUS_MUTATION_TIMEOUT_MS,
              'Corpus bulk create'
            )
            done += 1
            onProgress?.(done, total)
            return created as NeuralImprint
          })
        )

        const fulfilled = results
          .filter((result): result is PromiseFulfilledResult<NeuralImprint> => result.status === 'fulfilled')
          .map((result) => normalizeFetchedImprintVfsMetadata(result.value))
        const rejected = results.filter((result) => result.status === 'rejected')

        setProcessorState(processorId, (state) => ({
          neuralImprints: fulfilled.length > 0 ? [...state.neuralImprints, ...fulfilled] : state.neuralImprints,
          error: rejected.length > 0 ? `${rejected.length} file uploads failed.` : null,
          isMutating: false,
        }))

        return { created: fulfilled.length, failed: rejected.length }
      } catch (error) {
        setProcessorState(processorId, {
          error: error instanceof Error ? error.message : 'Unknown error',
          isMutating: false,
        })
        console.error('Failed to bulk create neural imprints:', error)
        throw error
      }
    },

    importDroppedProjectFiles: async (processorId, projectFiles) => {

      invalidateImprintFetch(processorId)
      setProcessorState(processorId, { isMutating: true, error: null })

      try {
        const plan = buildCorpusDropImportPlan(projectFiles)
        const folderIdsByPath = new Map<string, string>()
        const uploadedAt = new Date().toISOString()
        let created = 0
        let failed = 0

        for (const directory of plan.directories) {
          if (directory.parentRelativePath && !folderIdsByPath.has(directory.parentRelativePath)) {
            failed += 1
            continue
          }

          try {
            const parentId = directory.parentRelativePath
              ? folderIdsByPath.get(directory.parentRelativePath)
              : undefined

            const createdFolder = await withTimeout(
              apiClient.createNeuralImprint(
                processorId,
                {
                  name: directory.name,
                  imprint_type: 'module',
                  node_type: 'folder',
                  context_projection: 'index',
                  imprint_metadata: buildCorpusDropMetadata(directory.relativePath, {
                    isDirectory: true,
                    uploadedAt,
                    rootKind: 'knowledge',
                  }),
                },
                { parentId, autoExtract: false }
              ),
              CORPUS_MUTATION_TIMEOUT_MS,
              'Corpus dropped folder import'
            )

            if (createdFolder.imprint_id) {
              folderIdsByPath.set(directory.relativePath, createdFolder.imprint_id)
            }
            created += 1
          } catch (error) {
            failed += 1
            console.error('Failed to import dropped folder:', directory.relativePath, error)
          }
        }

        for (const filePlan of plan.files) {
          if (filePlan.parentRelativePath && !folderIdsByPath.has(filePlan.parentRelativePath)) {
            failed += 1
            continue
          }

          try {
            const parentId = filePlan.parentRelativePath
              ? folderIdsByPath.get(filePlan.parentRelativePath)
              : undefined
            const content = await readProjectFileContentForCorpus(filePlan.projectFile)

            await withTimeout(
              apiClient.createNeuralImprint(
                processorId,
                {
                  name: filePlan.name,
                  content,
                  imprint_type: 'module',
                  node_type: 'document',
                  context_projection: 'content',
                  imprint_metadata: buildCorpusDropMetadata(filePlan.relativePath, {
                    isDirectory: false,
                    uploadedAt,
                    file: filePlan.projectFile.file,
                    rootKind: 'knowledge',
                  }),
                },
                { parentId }
              ),
              CORPUS_MUTATION_TIMEOUT_MS,
              'Corpus dropped file import'
            )

            created += 1
          } catch (error) {
            failed += 1
            console.error('Failed to import dropped file:', filePlan.relativePath, error)
          }
        }

        await Promise.all([get().fetchNeuralImprints(processorId), get().fetchCorpusEdges(processorId)])

        setProcessorState(processorId, {
          isMutating: false,
          error: failed > 0 ? `${failed} dropped item(s) failed to import.` : null,
        })

        return { created, failed }
      } catch (error) {
        setProcessorState(processorId, {
          error: error instanceof Error ? error.message : 'Unknown error',
          isMutating: false,
        })
        console.error('Failed to import dropped project files:', error)
        throw error
      }
    },

    clearNeuralImprints: () => {
      set((state) => ({
        neuralImprints: [],
        error: null,
        loadError: null,
        processorStateById: mapAllProcessorStates(state, (slice) => ({
          ...slice,
          neuralImprints: [],
          error: null,
          loadError: null,
        })),
      }))
    },

    clearError: () => {
      set((state) => ({
        error: null,
        loadError: null,
        processorStateById: mapAllProcessorStates(state, (slice) => ({
          ...slice,
          error: null,
          loadError: null,
        })),
      }))
    },

    // ==================== Graph Actions ====================

    fetchCorpusGraph: async (processorId) => {
      if (!processorId) return

      setProcessorState(processorId, { isGraphLoading: true, error: null })
      try {
        const graphData: any = await withTimeout(
          apiClient.getCorpusGraph(processorId),
          CORPUS_LOAD_TIMEOUT_MS,
          'Corpus graph load'
        )
        setProcessorState(processorId, {
          graphNodes: buildGraphNodes(graphData),
          graphEdges: buildGraphEdges(graphData),
          isGraphLoading: false,
        })
      } catch (error) {
        setProcessorState(processorId, {
          error: error instanceof Error ? error.message : 'Unknown error',
          isGraphLoading: false,
        })
        console.error('Failed to load corpus graph:', error)
      }
    },

    fetchCorpusEdges: async (processorId) => {
      if (!processorId) return

      const activeRequest = activeEdgeFetches.get(processorId)
      if (activeRequest) return activeRequest

      const request = (async () => {
        try {
          const edges = await withTimeout(
            apiClient.getCorpusEdges(processorId),
            CORPUS_LOAD_TIMEOUT_MS,
            'Corpus edge load'
          )
          setProcessorState(processorId, { corpusEdges: (edges || []) as CorpusEdge[] })
        } catch (error) {
          console.error('Failed to load corpus edges:', error)
        }
      })().finally(() => {
        if (activeEdgeFetches.get(processorId) === request) {
          activeEdgeFetches.delete(processorId)
        }
      })

      activeEdgeFetches.set(processorId, request)
      return request
    },

    createCorpusEdge: async (processorId, edgeData) => {
      setProcessorState(processorId, { isMutating: true, error: null })
      try {
        const newEdge = await withTimeout(
          apiClient.createCorpusEdge(processorId, edgeData as any),
          CORPUS_MUTATION_TIMEOUT_MS,
          'Corpus edge create'
        )

        setProcessorState(processorId, (state) => ({
          corpusEdges: [...state.corpusEdges, newEdge as CorpusEdge],
          graphEdges: [...state.graphEdges, buildGraphEdge(newEdge)],
          isMutating: false,
        }))

        return newEdge as CorpusEdge
      } catch (error) {
        setProcessorState(processorId, {
          error: error instanceof Error ? error.message : 'Unknown error',
          isMutating: false,
        })
        console.error('Failed to create corpus edge:', error)
        throw error
      }
    },

    deleteCorpusEdge: async (processorId, edgeId) => {
      const before = getProcessorState(processorId).corpusEdges

      setProcessorState(processorId, (state) => ({
        corpusEdges: state.corpusEdges.filter((edge) => edge.edge_id !== edgeId),
        graphEdges: state.graphEdges.filter((edge) => edge.id !== edgeId),
        isMutating: true,
        error: null,
      }))

      try {
        await withTimeout(
          apiClient.deleteCorpusEdge(processorId, edgeId),
          CORPUS_MUTATION_TIMEOUT_MS,
          'Corpus edge delete'
        )
        setProcessorState(processorId, { isMutating: false })
      } catch (error) {
        setProcessorState(processorId, {
          corpusEdges: before,
          error: error instanceof Error ? error.message : 'Unknown error',
          isMutating: false,
        })
        await get().fetchCorpusGraph(processorId)
        console.error('Failed to delete corpus edge:', error)
        throw error
      }
    },

    updateNodePosition: async (processorId, imprintId, position) => {
      setProcessorState(processorId, (state) => ({
        graphNodes: state.graphNodes.map((node) =>
          node.id === imprintId ? { ...node, position } : node
        ),
      }))

      try {
        await apiClient.updateNodePosition(processorId, imprintId, position)
      } catch (error) {
        console.error('Failed to update node position:', error)
      }
    },

    onNodesChange: (changes) => {
      set((state) => {
        const updatedNodes = [...state.graphNodes]
        for (const change of changes) {
          if (change.type === 'position' && 'position' in change && change.position) {
            const idx = updatedNodes.findIndex((node) => node.id === change.id)
            if (idx !== -1) {
              updatedNodes[idx] = { ...updatedNodes[idx], position: change.position }
            }
          }
        }
        return { graphNodes: updatedNodes }
      })
    },

    onEdgesChange: (changes) => {
      set((state) => {
        let updatedEdges = [...state.graphEdges]
        for (const change of changes) {
          if (change.type === 'remove') {
            updatedEdges = updatedEdges.filter((edge) => edge.id !== change.id)
          }
        }
        return { graphEdges: updatedEdges }
      })
    },

    setSelectedNodeId: (nodeId) => set({ selectedNodeId: nodeId }),
    setSelectedEdgeId: (edgeId) => set({ selectedEdgeId: edgeId }),

    clearGraph: () => {
      set((state) => ({
        graphNodes: [],
        graphEdges: [],
        corpusEdges: [],
        selectedNodeId: null,
        selectedEdgeId: null,
        processorStateById: mapAllProcessorStates(state, (slice) => ({
          ...slice,
          graphNodes: [],
          graphEdges: [],
          corpusEdges: [],
          selectedNodeId: null,
          selectedEdgeId: null,
        })),
      }))
    },

    // ==================== Embedding Control Actions ====================

    toggleEmbedEnabled: async (processorId, imprintId, embedEnabled, cascade = false) => {

      invalidateImprintFetch(processorId)
      const before = getProcessorState(processorId).neuralImprints
      const beforeEdges = getProcessorState(processorId).corpusEdges

      const idsToUpdate = [imprintId]
      if (cascade) {
        idsToUpdate.push(...findAllDescendants(imprintId, beforeEdges))
      }

      setProcessorState(processorId, {
        neuralImprints: before.map((item) =>
          idsToUpdate.includes(item.imprint_id)
            ? {
                ...item,
                embed_enabled: embedEnabled,
                embed_inherited: item.imprint_id === imprintId ? false : item.embed_inherited,
              }
            : item
        ),
        isMutating: true,
        error: null,
      })

      try {
        const updated = await withTimeout(
          apiClient.toggleEmbedEnabled(processorId, imprintId, embedEnabled, cascade),
          CORPUS_MUTATION_TIMEOUT_MS,
          'Corpus embed toggle'
        )

        setProcessorState(processorId, (state) => ({
          neuralImprints: state.neuralImprints.map((item) =>
            item.imprint_id === imprintId ? (updated as NeuralImprint) : item
          ),
          isMutating: false,
        }))

        await get().fetchEmbedStats(processorId)
        return updated as NeuralImprint
      } catch (error) {
        setProcessorState(processorId, {
          neuralImprints: before,
          error: error instanceof Error ? error.message : 'Unknown error',
          isMutating: false,
        })
        console.error('Failed to toggle embed enabled:', error)
        throw error
      }
    },

    fetchEmbedStats: async (processorId) => {
      if (!processorId) return null

      setProcessorState(processorId, { isStatsLoading: true })
      try {
        const stats: any = await withTimeout(
          apiClient.getEmbedStats(processorId),
          CORPUS_LOAD_TIMEOUT_MS,
          'Corpus embed stats load'
        )
        setProcessorState(processorId, { embedStats: stats, isStatsLoading: false })
        return stats
      } catch (error) {
        setProcessorState(processorId, { isStatsLoading: false })
        console.error('Failed to fetch embed stats:', error)
        return null
      }
    },

    reindexAll: async (processorId) => {
      if (!processorId) return null

      try {
        const result = await withTimeout(
          apiClient.reindexAll(processorId),
          CORPUS_BULK_MUTATION_TIMEOUT_MS,
          'Corpus reindex all'
        )
        console.log(`[NeuralStore] Reindex queued: ${result.queued} items`)
        return result
      } catch (error) {
        console.error('Failed to reindex all:', error)
        throw error
      }
    },

    reindexSingle: async (processorId, imprintId) => {
      if (!processorId || !imprintId) return null

      try {
        const result = await withTimeout(
          apiClient.reindexSingle(processorId, imprintId),
          CORPUS_MUTATION_TIMEOUT_MS,
          'Corpus reindex single'
        )
        console.log(`[NeuralStore] Single imprint reindexed: ${imprintId}`)
        return result
      } catch (error) {
        console.error('Failed to reindex single:', error)
        throw error
      }
    },

    enableEmbedding: async (processorId, imprintId) => {
      if (!processorId || !imprintId) return null

      try {
        const result = await withTimeout(
          apiClient.enableEmbedding(processorId, imprintId),
          CORPUS_MUTATION_TIMEOUT_MS,
          'Corpus embedding enable'
        )
        console.log(`[NeuralStore] Embedding enabled: ${imprintId}`)
        return result
      } catch (error) {
        console.error('Failed to enable embedding:', error)
        throw error
      }
    },

    disableEmbedding: async (processorId, imprintId) => {
      if (!processorId || !imprintId) return null

      try {
        const result = await withTimeout(
          apiClient.disableEmbedding(processorId, imprintId),
          CORPUS_MUTATION_TIMEOUT_MS,
          'Corpus embedding disable'
        )
        console.log(`[NeuralStore] Embedding disabled and ChromaDB cleaned: ${imprintId}`)
        return result
      } catch (error) {
        console.error('Failed to disable embedding:', error)
        throw error
      }
    },
  }
}, Object.is)

export default useNeuralStore
