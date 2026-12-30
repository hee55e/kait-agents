import { generateClientSessionId } from '../../chat/core/helpers/sessionRuntime'
import useStore from '../../../stores/useStore'
import { shouldRestorePersistedCanvasWorkspace } from '../../../utils/startupFlags'
import {
  CANVAS_DEFAULT_DOCUMENT_NAME,
  cloneCanvasEdge,
  cloneCanvasNode,
  cloneCanvasViewState,
  cloneWorkspaceDocument,
  getWindowTitle,
  isInstrumentNode,
  normalizeText,
  resolveNodeBindMode,
  resolveNodeTargetAiId,
  type CanvasBindingEdge,
  type CanvasViewState,
  type CanvasWindowNode,
  type WorkspaceDocument,
} from './canvasWorkspaceModel'
import {
  buildWorkspaceSnapshotSignatureFromParsed,
  createEmptyWorkspaceDocument,
  getWorkspaceRuntimeCounters,
  parseWorkspaceDocumentsSnapshot,
  type ParsedWorkspaceSnapshot,
  type WorkspaceSnapshotCandidate,
  type WorkspaceSnapshotSource,
} from './workspaceSnapshot'

export interface WorkspaceCanvasBootstrap {
  documents: WorkspaceDocument[]
  activeDocumentId: string
  view: CanvasViewState
  nodes: CanvasWindowNode[]
  edges: CanvasBindingEdge[]
  workspaceHydrated: boolean
  localCandidate: WorkspaceSnapshotCandidate | null
  lastSnapshot: string | null
  lastSignature: string | null
  runtimeCounters: ReturnType<typeof getWorkspaceRuntimeCounters>
}

const CANVAS_WORKSPACE_STORAGE_KEY = 'kait-canvas-workspace-v1'
const CANVAS_WORKSPACE_STORAGE_KEY_PREFIX = 'kait-canvas-workspace-v2'
const CANVAS_WORKSPACE_LOCAL_STORAGE_MAX_CHARS = 1_500_000

const collectWorkspaceSnapshotExplicitAiIds = (parsed: ParsedWorkspaceSnapshot): string[] => {
  const aiIds = new Set<string>()
  parsed.documents.forEach((document) => {
    document.nodes.forEach((node) => {
      const targetAiId = normalizeText(resolveNodeTargetAiId(node.data))
      if (targetAiId) aiIds.add(targetAiId)
      const boundAiId = normalizeText(node.data.boundAiId)
      if (boundAiId) aiIds.add(boundAiId)
    })
    document.edges.forEach((edge) => {
      const boundAiId = normalizeText(edge.boundAiId)
      if (boundAiId) aiIds.add(boundAiId)
    })
  })
  return Array.from(aiIds)
}

const sanitizeLegacyAuthenticatedWorkspaceSnapshot = (
  parsed: ParsedWorkspaceSnapshot,
  ownerScope: string
): ParsedWorkspaceSnapshot => ({
  ...parsed,
  ownerScope,
  documents: parsed.documents.map((document) => ({
    ...cloneWorkspaceDocument(document),
    nodes: document.nodes.map((node) => {
      const clonedNode = cloneCanvasNode(node)
      const bindMode = resolveNodeBindMode(clonedNode.type, clonedNode.data)
      if (clonedNode.type === 'chat' && bindMode === 'global') {
        clonedNode.data.targetAiId = undefined
        clonedNode.data.aiInstanceId = undefined
        clonedNode.data.aiName = undefined
        clonedNode.data.boundAiId = undefined
        clonedNode.data.boundAiName = undefined
        clonedNode.data.sessionId = null
        clonedNode.data.sessionKey = generateClientSessionId()
        clonedNode.title = getWindowTitle(clonedNode.type, clonedNode.data)
      }
      if (isInstrumentNode(clonedNode) && bindMode === 'global') {
        clonedNode.data.boundAiId = undefined
        clonedNode.data.boundAiName = undefined
      }
      return clonedNode
    }),
    edges: document.edges.map(cloneCanvasEdge),
  })),
})

const getCanvasWorkspaceValidationContext = (): {
  ownerScope: string | null
  explicitAiIds: Set<string>
} => {
  const state = useStore.getState() as {
    aiInstances?: Array<{ ai_instance_id?: string | null }>
    currentAI?: { ai_instance_id?: string | null } | null
  }
  const explicitAiIds = new Set<string>()
  if (Array.isArray(state.aiInstances)) {
    state.aiInstances.forEach((ai) => {
      const aiId = typeof ai?.ai_instance_id === 'string' ? ai.ai_instance_id.trim() : ''
      if (aiId) explicitAiIds.add(aiId)
    })
  }
  const currentAIId = typeof state.currentAI?.ai_instance_id === 'string'
    ? state.currentAI.ai_instance_id.trim()
    : ''
  if (currentAIId) explicitAiIds.add(currentAIId)
  return {
    ownerScope: resolveCanvasWorkspaceOwnerScope(),
    explicitAiIds,
  }
}

export const buildWorkspaceSnapshotCandidate = (
  snapshot: unknown,
  options: { serialized?: string; source: WorkspaceSnapshotSource }
): WorkspaceSnapshotCandidate | null => {
  const serialized = options.serialized ?? JSON.stringify(snapshot)
  if (serialized.length > CANVAS_WORKSPACE_LOCAL_STORAGE_MAX_CHARS) {
    console.warn(`[WorkspaceCanvas] skip oversized ${options.source} workspace snapshot`)
    return null
  }
  let parsed = parseWorkspaceDocumentsSnapshot(snapshot)
  if (!parsed) return null
  const validationContext = getCanvasWorkspaceValidationContext()
  const currentOwnerScope = validationContext.ownerScope
  if (currentOwnerScope) {
    if (!parsed.ownerScope) {
      const explicitAiIds = collectWorkspaceSnapshotExplicitAiIds(parsed)
      if (
        explicitAiIds.length > 0
        && validationContext.explicitAiIds.size > 0
        && explicitAiIds.some((aiId) => !validationContext.explicitAiIds.has(aiId))
      ) {
        console.warn(`[WorkspaceCanvas] reject foreign unstamped ${options.source} workspace snapshot`, {
          expectedOwnerScope: currentOwnerScope,
          snapshotAiIds: explicitAiIds,
        })
        return null
      }
      if (explicitAiIds.length > 0 && validationContext.explicitAiIds.size === 0) {
        console.warn(`[WorkspaceCanvas] defer unstamped ${options.source} workspace snapshot until AI context is ready`)
        return null
      }
      parsed = sanitizeLegacyAuthenticatedWorkspaceSnapshot(parsed, currentOwnerScope)
    } else if (parsed.ownerScope !== currentOwnerScope) {
      console.warn(`[WorkspaceCanvas] reject foreign ${options.source} workspace snapshot`, {
        expectedOwnerScope: currentOwnerScope,
        snapshotOwnerScope: parsed.ownerScope,
      })
      return null
    }
  }
  return { parsed, serialized, source: options.source }
}

const hashCanvasWorkspaceStorageToken = (token: string): string => {
  let hash = 2166136261
  for (let index = 0; index < token.length; index += 1) {
    hash ^= token.charCodeAt(index)
    hash = Math.imul(hash, 16777619)
  }
  return (hash >>> 0).toString(36)
}

export const resolveCanvasWorkspaceOwnerScope = (): string | null => {
  const state = useStore.getState() as {
    auth?: {
      isAuthenticated?: boolean
      token?: string | null
      user?: Record<string, unknown> | null
    }
  }
  const auth = state.auth
  const userId = typeof auth?.user?.user_id === 'string' ? auth.user.user_id.trim() : ''
  if (userId) return `user:${userId}`
  const token = typeof auth?.token === 'string' ? auth.token.trim() : ''
  if (token) return `token:${hashCanvasWorkspaceStorageToken(token)}`
  if (auth?.isAuthenticated) return 'authenticated'
  return null
}

const resolveCanvasWorkspaceStorageKey = (): string => {
  const ownerScope = resolveCanvasWorkspaceOwnerScope()
  return ownerScope
    ? `${CANVAS_WORKSPACE_STORAGE_KEY_PREFIX}:${ownerScope}`
    : CANVAS_WORKSPACE_STORAGE_KEY
}

export const loadLocalWorkspaceSnapshotCandidate = (): WorkspaceSnapshotCandidate | null => {
  if (typeof window === 'undefined') return null
  const storageKey = resolveCanvasWorkspaceStorageKey()
  try {
    const raw = window.localStorage.getItem(storageKey)
    if (!raw) return null
    if (raw.length > CANVAS_WORKSPACE_LOCAL_STORAGE_MAX_CHARS) {
      console.warn('[WorkspaceCanvas] skip oversized local workspace cache restore')
      window.localStorage.removeItem(storageKey)
      return null
    }
    return buildWorkspaceSnapshotCandidate(JSON.parse(raw), {
      serialized: raw,
      source: 'local',
    })
  } catch (error) {
    console.warn('[WorkspaceCanvas] failed to restore local workspace cache', error)
    return null
  }
}

export const persistWorkspaceSnapshotToLocalStorage = (serialized: string): void => {
  if (typeof window === 'undefined') return
  const storageKey = resolveCanvasWorkspaceStorageKey()
  try {
    if (serialized.length > CANVAS_WORKSPACE_LOCAL_STORAGE_MAX_CHARS) {
      console.warn('[WorkspaceCanvas] skip local workspace cache persistence: payload exceeds size budget')
      window.localStorage.removeItem(storageKey)
      return
    }
    window.localStorage.setItem(storageKey, serialized)
  } catch (storageError) {
    console.warn('[WorkspaceCanvas] failed to persist local workspace cache', storageError)
  }
}

const createFallbackWorkspaceSnapshot = (): ParsedWorkspaceSnapshot => {
  const document = createEmptyWorkspaceDocument(CANVAS_DEFAULT_DOCUMENT_NAME)
  return {
    documents: [document],
    activeDocumentId: document.id,
    savedAt: document.savedAt,
    ownerScope: resolveCanvasWorkspaceOwnerScope(),
  }
}

export const createWorkspaceCanvasBootstrap = (): WorkspaceCanvasBootstrap => {
  const buildBootstrap = (
    parsed: ParsedWorkspaceSnapshot,
    options: {
      workspaceHydrated: boolean
      localCandidate: WorkspaceSnapshotCandidate | null
      lastSnapshot: string | null
      lastSignature: string | null
    },
  ): WorkspaceCanvasBootstrap => {
    const documents = parsed.documents.map(cloneWorkspaceDocument)
    const activeDocumentId = documents.some((document) => document.id === parsed.activeDocumentId)
      ? parsed.activeDocumentId
      : documents[0]?.id
    const activeDocument = documents.find((document) => document.id === activeDocumentId) || documents[0]
    if (!activeDocument) return buildBootstrap(createFallbackWorkspaceSnapshot(), options)
    return {
      documents,
      activeDocumentId: activeDocument.id,
      view: cloneCanvasViewState(activeDocument.view),
      nodes: activeDocument.nodes.map(cloneCanvasNode),
      edges: activeDocument.edges.map(cloneCanvasEdge),
      workspaceHydrated: options.workspaceHydrated,
      localCandidate: options.localCandidate,
      lastSnapshot: options.lastSnapshot,
      lastSignature: options.lastSignature,
      runtimeCounters: getWorkspaceRuntimeCounters(documents),
    }
  }

  if (typeof window === 'undefined' || !shouldRestorePersistedCanvasWorkspace()) {
    const fallback = createFallbackWorkspaceSnapshot()
    return buildBootstrap(fallback, {
      workspaceHydrated: true,
      localCandidate: null,
      lastSnapshot: null,
      lastSignature: buildWorkspaceSnapshotSignatureFromParsed(fallback),
    })
  }

  const localCandidate = loadLocalWorkspaceSnapshotCandidate()
  if (localCandidate) {
    return buildBootstrap(localCandidate.parsed, {
      workspaceHydrated: true,
      localCandidate,
      lastSnapshot: localCandidate.serialized,
      lastSignature: buildWorkspaceSnapshotSignatureFromParsed(localCandidate.parsed),
    })
  }

  return buildBootstrap(createFallbackWorkspaceSnapshot(), {
    workspaceHydrated: false,
    localCandidate: null,
    lastSnapshot: null,
    lastSignature: null,
  })
}
