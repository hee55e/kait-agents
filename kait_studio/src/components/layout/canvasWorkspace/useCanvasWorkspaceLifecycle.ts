import { useCallback, useEffect, useRef, useState } from 'react'

import apiClient from '../../../api/client'
import { emitCanvasSyncOperation } from '../../../services/canvasSyncMiddleware'
import { shouldRestorePersistedCanvasWorkspace } from '../../../utils/startupFlags'
import {
  CANVAS_DEFAULT_DOCUMENT_NAME,
  CANVAS_WORKSPACE_ID,
  CANVAS_WORKSPACE_SCHEMA_VERSION,
  CANVAS_WORKSPACE_SIGNATURE_SAVED_AT,
  DEFAULT_VIEW,
  cloneCanvasEdge,
  cloneCanvasNode,
  cloneCanvasViewState,
  cloneWorkspaceDocument,
  normalizeText,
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
  selectPreferredWorkspaceSnapshotCandidate,
  serializeWorkspaceDocument,
  type ParsedWorkspaceSnapshot,
  type WorkspaceSnapshotCandidate,
} from './workspaceSnapshot'
import {
  buildWorkspaceSnapshotCandidate,
  loadLocalWorkspaceSnapshotCandidate,
  persistWorkspaceSnapshotToLocalStorage,
  resolveCanvasWorkspaceOwnerScope,
  type WorkspaceCanvasBootstrap,
} from './workspaceSnapshotStorage'

const CANVAS_WORKSPACE_SAVE_DEBOUNCE_MS = 1000

export type CanvasWorkspaceGraphReplaceReason =
  | 'hydrate'
  | 'switch'
  | 'create'
  | 'close'
  | 'clear'
  | 'load'

export interface CanvasWorkspaceActiveGraph {
  view: CanvasViewState
  nodes: CanvasWindowNode[]
  edges: CanvasBindingEdge[]
}

export interface UseCanvasWorkspaceLifecycleOptions {
  bootstrap: WorkspaceCanvasBootstrap
  readActiveGraph: () => CanvasWorkspaceActiveGraph
  replaceActiveGraph: (
    document: WorkspaceDocument,
    reason: CanvasWorkspaceGraphReplaceReason,
  ) => void
  liveView: CanvasViewState
  liveNodes: CanvasWindowNode[]
  liveEdges: CanvasBindingEdge[]
  aiInstancesSignature: string
  currentAiId?: string
}

export interface CanvasWorkspaceLifecycle {
  documents: WorkspaceDocument[]
  activeDocumentId: string
  workspaceHydrated: boolean
  workspaceBusy: boolean
  getDocuments: () => WorkspaceDocument[]
  getActiveDocumentId: () => string
  updateDocumentView: (documentId: string, view: CanvasViewState) => void
  renameDocument: (documentId: string, requestedName: string) => boolean
  switchDocument: (documentId: string) => void
  createDocument: () => void
  closeDocument: (documentId: string) => void
  clearActiveDocument: () => void
  save: () => Promise<void>
  load: () => Promise<void>
  nextNodeId: () => string
  nextEdgeId: () => string
  nextZ: () => number
  currentZ: () => number
}

export function useCanvasWorkspaceLifecycle({
  bootstrap,
  readActiveGraph,
  replaceActiveGraph,
  liveView,
  liveNodes,
  liveEdges,
  aiInstancesSignature,
  currentAiId,
}: UseCanvasWorkspaceLifecycleOptions): CanvasWorkspaceLifecycle {
  const [documents, setDocuments] = useState<WorkspaceDocument[]>(() => (
    bootstrap.documents.map(cloneWorkspaceDocument)
  ))
  const [activeDocumentId, setActiveDocumentId] = useState(bootstrap.activeDocumentId)
  const [workspaceHydrated, setWorkspaceHydrated] = useState(bootstrap.workspaceHydrated)
  const [workspaceBusy, setWorkspaceBusy] = useState(false)

  const documentsRef = useRef<WorkspaceDocument[]>(bootstrap.documents.map(cloneWorkspaceDocument))
  const activeDocumentIdRef = useRef(bootstrap.activeDocumentId)
  const workspaceHydratedRef = useRef(bootstrap.workspaceHydrated)
  const workspaceBusyRef = useRef(false)
  const lastWorkspaceSnapshotRef = useRef<string | null>(bootstrap.lastSnapshot)
  const lastWorkspaceSnapshotSignatureRef = useRef<string | null>(bootstrap.lastSignature)
  const nodeIdRef = useRef(bootstrap.runtimeCounters.nodeId)
  const edgeIdRef = useRef(bootstrap.runtimeCounters.edgeId)
  const zRef = useRef(bootstrap.runtimeCounters.z)

  const commitDocuments = useCallback((nextDocuments: WorkspaceDocument[]): void => {
    const cloned = nextDocuments.map(cloneWorkspaceDocument)
    documentsRef.current = cloned
    setDocuments(cloned)
  }, [])

  const commitActiveDocumentId = useCallback((nextDocumentId: string): void => {
    activeDocumentIdRef.current = nextDocumentId
    setActiveDocumentId(nextDocumentId)
  }, [])

  const markHydrated = useCallback((): void => {
    if (workspaceHydratedRef.current) return
    workspaceHydratedRef.current = true
    setWorkspaceHydrated(true)
  }, [])

  const setBusy = useCallback((nextBusy: boolean): void => {
    workspaceBusyRef.current = nextBusy
    setWorkspaceBusy(nextBusy)
  }, [])

  const syncRuntimeCounters = useCallback((sourceDocuments: WorkspaceDocument[]): void => {
    const counters = getWorkspaceRuntimeCounters(sourceDocuments)
    nodeIdRef.current = counters.nodeId
    edgeIdRef.current = counters.edgeId
    zRef.current = counters.z
  }, [])

  const buildWorkspaceDocumentsSnapshot = useCallback((savedAt: number = Date.now()): WorkspaceDocument[] => {
    const sourceDocuments = documentsRef.current.length > 0
      ? documentsRef.current
      : [createEmptyWorkspaceDocument(CANVAS_DEFAULT_DOCUMENT_NAME)]
    const activeId = activeDocumentIdRef.current
    const activeGraph = readActiveGraph()
    return sourceDocuments.map((document) => {
      if (document.id !== activeId) return cloneWorkspaceDocument(document)
      return {
        ...document,
        savedAt,
        view: cloneCanvasViewState(activeGraph.view),
        nodes: activeGraph.nodes.map(cloneCanvasNode),
        edges: activeGraph.edges.map(cloneCanvasEdge),
      }
    })
  }, [readActiveGraph])

  const buildWorkspaceSnapshotPayload = useCallback((options?: {
    savedAt?: number
    documents?: WorkspaceDocument[]
    activeDocumentId?: string
  }): Record<string, unknown> => {
    const savedAt = options?.savedAt || Date.now()
    const documentsSnapshot = (options?.documents || buildWorkspaceDocumentsSnapshot(savedAt))
      .map(cloneWorkspaceDocument)
    const requestedActiveId = normalizeText(
      options?.activeDocumentId || activeDocumentIdRef.current,
    )
    const resolvedActiveId = documentsSnapshot.some((document) => document.id === requestedActiveId)
      ? requestedActiveId
      : documentsSnapshot[0]?.id
    const activeDocument = documentsSnapshot.find((document) => document.id === resolvedActiveId)
      || documentsSnapshot[0]
    return {
      version: CANVAS_WORKSPACE_SCHEMA_VERSION,
      workspaceId: CANVAS_WORKSPACE_ID,
      savedAt,
      ownerScope: resolveCanvasWorkspaceOwnerScope(),
      activeDocumentId: resolvedActiveId,
      documents: documentsSnapshot.map(serializeWorkspaceDocument),
      view: activeDocument?.view || { ...DEFAULT_VIEW },
      nodes: activeDocument?.nodes.map(cloneCanvasNode) || [],
      edges: activeDocument?.edges.map(cloneCanvasEdge) || [],
    }
  }, [buildWorkspaceDocumentsSnapshot])

  const buildWorkspaceSnapshotSignature = useCallback((): string => (
    buildWorkspaceSnapshotSignatureFromParsed({
      documents: buildWorkspaceDocumentsSnapshot(CANVAS_WORKSPACE_SIGNATURE_SAVED_AT),
      activeDocumentId: activeDocumentIdRef.current,
      savedAt: CANVAS_WORKSPACE_SIGNATURE_SAVED_AT,
      ownerScope: resolveCanvasWorkspaceOwnerScope(),
    })
  ), [buildWorkspaceDocumentsSnapshot])

  const applyParsedWorkspaceSnapshot = useCallback((
    parsed: ParsedWorkspaceSnapshot,
    reason: CanvasWorkspaceGraphReplaceReason,
  ): void => {
    const nextDocuments = parsed.documents.length > 0
      ? parsed.documents.map(cloneWorkspaceDocument)
      : [createEmptyWorkspaceDocument(CANVAS_DEFAULT_DOCUMENT_NAME)]
    syncRuntimeCounters(nextDocuments)
    const resolvedActiveId = nextDocuments.some((document) => document.id === parsed.activeDocumentId)
      ? parsed.activeDocumentId
      : nextDocuments[0].id
    const activeDocument = nextDocuments.find((document) => document.id === resolvedActiveId)
      || nextDocuments[0]
    commitDocuments(nextDocuments)
    commitActiveDocumentId(resolvedActiveId)
    replaceActiveGraph(activeDocument, reason)
  }, [commitActiveDocumentId, commitDocuments, replaceActiveGraph, syncRuntimeCounters])

  const getDocuments = useCallback((): WorkspaceDocument[] => documentsRef.current, [])
  const getActiveDocumentId = useCallback((): string => activeDocumentIdRef.current, [])

  const updateDocumentView = useCallback((documentId: string, nextView: CanvasViewState): void => {
    const normalizedDocumentId = normalizeText(documentId)
    if (!normalizedDocumentId) return
    const nextDocuments = documentsRef.current.map((document) => (
      document.id === normalizedDocumentId
        ? { ...document, view: cloneCanvasViewState(nextView) }
        : document
    ))
    commitDocuments(nextDocuments)
  }, [commitDocuments])

  const renameDocument = useCallback((documentId: string, requestedName: string): boolean => {
    const normalizedDocumentId = normalizeText(documentId)
    const nextName = normalizeText(requestedName)
    if (!normalizedDocumentId || !nextName) return false
    const savedAt = Date.now()
    const currentDocuments = buildWorkspaceDocumentsSnapshot(savedAt)
    const targetDocument = currentDocuments.find((document) => document.id === normalizedDocumentId)
    if (!targetDocument || targetDocument.name === nextName) return false
    const nextDocuments = currentDocuments.map((document) => (
      document.id === normalizedDocumentId
        ? { ...document, name: nextName, savedAt }
        : document
    ))
    commitDocuments(nextDocuments)
    emitCanvasSyncOperation({
      workspaceId: CANVAS_WORKSPACE_ID,
      documentId: normalizedDocumentId,
      type: 'document_renamed',
      payload: {
        previousName: targetDocument.name,
        nextName,
      },
    })
    return true
  }, [buildWorkspaceDocumentsSnapshot, commitDocuments])

  const switchDocument = useCallback((documentId: string): void => {
    const normalizedDocumentId = normalizeText(documentId)
    if (!normalizedDocumentId) return
    const currentActiveId = activeDocumentIdRef.current
    if (normalizedDocumentId === currentActiveId) return
    const documentsSnapshot = buildWorkspaceDocumentsSnapshot(Date.now())
    const targetDocument = documentsSnapshot.find((document) => document.id === normalizedDocumentId)
    if (!targetDocument) return
    commitDocuments(documentsSnapshot)
    commitActiveDocumentId(normalizedDocumentId)
    replaceActiveGraph(targetDocument, 'switch')
    emitCanvasSyncOperation({
      workspaceId: CANVAS_WORKSPACE_ID,
      documentId: normalizedDocumentId,
      type: 'document_switched',
      payload: {
        fromDocumentId: currentActiveId,
        toDocumentId: normalizedDocumentId,
      },
    })
  }, [buildWorkspaceDocumentsSnapshot, commitActiveDocumentId, commitDocuments, replaceActiveGraph])

  const createDocument = useCallback((): void => {
    const savedAt = Date.now()
    const currentDocuments = buildWorkspaceDocumentsSnapshot(savedAt)
    const existingNames = new Set(currentDocuments.map((document) => normalizeText(document.name)))
    let nextNameIndex = currentDocuments.length + 1
    let nextName = `Canvas ${nextNameIndex}`
    while (existingNames.has(nextName)) {
      nextNameIndex += 1
      nextName = `Canvas ${nextNameIndex}`
    }
    const newDocument = createEmptyWorkspaceDocument(nextName)
    newDocument.savedAt = savedAt
    const nextDocuments = [...currentDocuments, newDocument]
    commitDocuments(nextDocuments)
    commitActiveDocumentId(newDocument.id)
    replaceActiveGraph(newDocument, 'create')
    emitCanvasSyncOperation({
      workspaceId: CANVAS_WORKSPACE_ID,
      documentId: newDocument.id,
      type: 'document_created',
      payload: { name: newDocument.name },
    })
  }, [buildWorkspaceDocumentsSnapshot, commitActiveDocumentId, commitDocuments, replaceActiveGraph])

  const closeDocument = useCallback((documentId: string): void => {
    const normalizedDocumentId = normalizeText(documentId)
    if (!normalizedDocumentId) return
    const savedAt = Date.now()
    const currentDocuments = buildWorkspaceDocumentsSnapshot(savedAt)
    const closingIndex = currentDocuments.findIndex((document) => document.id === normalizedDocumentId)
    if (closingIndex < 0) return

    if (currentDocuments.length <= 1) {
      const currentDocument = currentDocuments[0]
      const clearedDocument: WorkspaceDocument = {
        ...currentDocument,
        savedAt,
        view: { ...DEFAULT_VIEW },
        nodes: [],
        edges: [],
      }
      commitDocuments([clearedDocument])
      commitActiveDocumentId(clearedDocument.id)
      replaceActiveGraph(clearedDocument, 'clear')
      emitCanvasSyncOperation({
        workspaceId: CANVAS_WORKSPACE_ID,
        documentId: clearedDocument.id,
        type: 'document_cleared',
        payload: { reason: 'single_document_reset' },
      })
      return
    }

    const nextDocuments = currentDocuments.filter((document) => document.id !== normalizedDocumentId)
    const currentActiveId = activeDocumentIdRef.current
    const isClosingActive = currentActiveId === normalizedDocumentId
    const nextActiveId = (() => {
      if (!isClosingActive) {
        return nextDocuments.some((document) => document.id === currentActiveId)
          ? currentActiveId
          : (nextDocuments[0]?.id || '')
      }
      return (
        nextDocuments[closingIndex]?.id
        || nextDocuments[closingIndex - 1]?.id
        || nextDocuments[0]?.id
        || ''
      )
    })()
    const fallbackDocument = nextDocuments.find((document) => document.id === nextActiveId)
      || nextDocuments[0]
    commitDocuments(nextDocuments)
    commitActiveDocumentId(fallbackDocument.id)
    if (isClosingActive) replaceActiveGraph(fallbackDocument, 'close')
    emitCanvasSyncOperation({
      workspaceId: CANVAS_WORKSPACE_ID,
      documentId: normalizedDocumentId,
      type: 'document_closed',
      payload: {
        nextActiveDocumentId: fallbackDocument.id,
        closedActive: isClosingActive,
      },
    })
  }, [buildWorkspaceDocumentsSnapshot, commitActiveDocumentId, commitDocuments, replaceActiveGraph])

  const clearActiveDocument = useCallback((): void => {
    const savedAt = Date.now()
    const documentsSnapshot = buildWorkspaceDocumentsSnapshot(savedAt)
    const activeId = activeDocumentIdRef.current
    const activeDocument = documentsSnapshot.find((document) => document.id === activeId)
    if (!activeDocument) return
    const clearedDocument: WorkspaceDocument = {
      ...activeDocument,
      savedAt,
      view: { ...DEFAULT_VIEW },
      nodes: [],
      edges: [],
    }
    const nextDocuments = documentsSnapshot.map((document) => (
      document.id === activeId ? clearedDocument : document
    ))
    commitDocuments(nextDocuments)
    replaceActiveGraph(clearedDocument, 'clear')
    emitCanvasSyncOperation({
      workspaceId: CANVAS_WORKSPACE_ID,
      documentId: activeId,
      type: 'document_cleared',
      payload: { reason: 'manual_clear' },
    })
  }, [buildWorkspaceDocumentsSnapshot, commitDocuments, replaceActiveGraph])

  const save = useCallback(async (): Promise<void> => {
    if (workspaceBusyRef.current) return
    setBusy(true)
    try {
      const savedAt = Date.now()
      const documentsSnapshot = buildWorkspaceDocumentsSnapshot(savedAt)
      const payload = buildWorkspaceSnapshotPayload({
        savedAt,
        documents: documentsSnapshot,
        activeDocumentId: activeDocumentIdRef.current,
      })
      const serialized = JSON.stringify(payload)
      lastWorkspaceSnapshotRef.current = serialized
      lastWorkspaceSnapshotSignatureRef.current = buildWorkspaceSnapshotSignatureFromParsed({
        documents: documentsSnapshot,
        activeDocumentId: activeDocumentIdRef.current,
        savedAt: CANVAS_WORKSPACE_SIGNATURE_SAVED_AT,
        ownerScope: resolveCanvasWorkspaceOwnerScope(),
      })
      persistWorkspaceSnapshotToLocalStorage(serialized)
      await apiClient.updateWorkspaceCanvasState(payload)
      commitDocuments(documentsSnapshot)
    } catch (error) {
      console.warn('[WorkspaceCanvas] failed to save workspace snapshot', error)
    } finally {
      setBusy(false)
    }
  }, [buildWorkspaceDocumentsSnapshot, buildWorkspaceSnapshotPayload, commitDocuments, setBusy])

  const load = useCallback(async (): Promise<void> => {
    if (workspaceBusyRef.current) return
    setBusy(true)
    try {
      const response = await apiClient.getWorkspaceCanvasState()
      const state = response?.state
      if (!state) {
        const fallback = createEmptyWorkspaceDocument(CANVAS_DEFAULT_DOCUMENT_NAME)
        const parsed: ParsedWorkspaceSnapshot = {
          documents: [fallback],
          activeDocumentId: fallback.id,
          savedAt: Date.now(),
          ownerScope: resolveCanvasWorkspaceOwnerScope(),
        }
        applyParsedWorkspaceSnapshot(parsed, 'load')
        lastWorkspaceSnapshotSignatureRef.current = buildWorkspaceSnapshotSignatureFromParsed(parsed)
        return
      }
      const parsed = parseWorkspaceDocumentsSnapshot(state)
      if (!parsed) return
      applyParsedWorkspaceSnapshot(parsed, 'load')
      lastWorkspaceSnapshotSignatureRef.current = buildWorkspaceSnapshotSignatureFromParsed(parsed)
      if (typeof window !== 'undefined') {
        const serialized = JSON.stringify(state)
        lastWorkspaceSnapshotRef.current = serialized
        persistWorkspaceSnapshotToLocalStorage(serialized)
      }
    } catch (error) {
      console.warn('[WorkspaceCanvas] failed to load workspace snapshot', error)
    } finally {
      setBusy(false)
    }
  }, [applyParsedWorkspaceSnapshot, setBusy])

  useEffect(() => {
    let cancelled = false
    if (typeof window === 'undefined') {
      markHydrated()
      return () => { cancelled = true }
    }

    if (!shouldRestorePersistedCanvasWorkspace()) {
      const fallback = createEmptyWorkspaceDocument(CANVAS_DEFAULT_DOCUMENT_NAME)
      const parsed: ParsedWorkspaceSnapshot = {
        documents: [fallback],
        activeDocumentId: fallback.id,
        savedAt: Date.now(),
        ownerScope: resolveCanvasWorkspaceOwnerScope(),
      }
      applyParsedWorkspaceSnapshot(parsed, 'hydrate')
      lastWorkspaceSnapshotRef.current = null
      lastWorkspaceSnapshotSignatureRef.current = buildWorkspaceSnapshotSignatureFromParsed(parsed)
      markHydrated()
      return () => { cancelled = true }
    }

    void (async () => {
      const localCandidate = bootstrap.localCandidate ?? loadLocalWorkspaceSnapshotCandidate()
      if (localCandidate && !workspaceHydratedRef.current) {
        applyParsedWorkspaceSnapshot(localCandidate.parsed, 'hydrate')
        lastWorkspaceSnapshotRef.current = localCandidate.serialized
        lastWorkspaceSnapshotSignatureRef.current = buildWorkspaceSnapshotSignatureFromParsed(
          localCandidate.parsed,
        )
        markHydrated()
      }

      let backendCandidate: WorkspaceSnapshotCandidate | null = null
      try {
        const response = await apiClient.getWorkspaceCanvasState()
        if (cancelled) return
        if (response?.state) {
          backendCandidate = buildWorkspaceSnapshotCandidate(response.state, { source: 'backend' })
        }
      } catch (error) {
        if (!cancelled) {
          console.warn('[WorkspaceCanvas] failed to restore backend workspace snapshot', error)
        }
      }

      if (cancelled) return
      const preferredCandidate = selectPreferredWorkspaceSnapshotCandidate(
        localCandidate,
        backendCandidate,
      )
      if (preferredCandidate) {
        const localBaselineSignature = localCandidate
          ? buildWorkspaceSnapshotSignatureFromParsed(localCandidate.parsed)
          : null
        const currentSignature = localCandidate ? buildWorkspaceSnapshotSignature() : null
        const shouldApplyPreferredCandidate = !localCandidate
          || currentSignature === localBaselineSignature
        if (
          shouldApplyPreferredCandidate
          && lastWorkspaceSnapshotRef.current !== preferredCandidate.serialized
        ) {
          applyParsedWorkspaceSnapshot(preferredCandidate.parsed, 'hydrate')
        }
        if (shouldApplyPreferredCandidate) {
          lastWorkspaceSnapshotRef.current = preferredCandidate.serialized
          lastWorkspaceSnapshotSignatureRef.current = buildWorkspaceSnapshotSignatureFromParsed(
            preferredCandidate.parsed,
          )
          persistWorkspaceSnapshotToLocalStorage(preferredCandidate.serialized)
        }
      } else {
        const fallback = createEmptyWorkspaceDocument(CANVAS_DEFAULT_DOCUMENT_NAME)
        const parsed: ParsedWorkspaceSnapshot = {
          documents: [fallback],
          activeDocumentId: fallback.id,
          savedAt: Date.now(),
          ownerScope: resolveCanvasWorkspaceOwnerScope(),
        }
        applyParsedWorkspaceSnapshot(parsed, 'hydrate')
        lastWorkspaceSnapshotRef.current = null
        lastWorkspaceSnapshotSignatureRef.current = buildWorkspaceSnapshotSignatureFromParsed(parsed)
      }
      markHydrated()
    })()

    return () => { cancelled = true }
  }, [
    aiInstancesSignature,
    applyParsedWorkspaceSnapshot,
    bootstrap.localCandidate,
    buildWorkspaceSnapshotSignature,
    currentAiId,
    markHydrated,
  ])

  useEffect(() => {
    if (!workspaceHydratedRef.current || typeof window === 'undefined') return
    const timeoutId = window.setTimeout(() => {
      try {
        const nextSignature = buildWorkspaceSnapshotSignature()
        if (lastWorkspaceSnapshotSignatureRef.current === nextSignature) return
        const payload = buildWorkspaceSnapshotPayload()
        const nextSnapshot = JSON.stringify(payload)
        lastWorkspaceSnapshotSignatureRef.current = nextSignature
        lastWorkspaceSnapshotRef.current = nextSnapshot
        persistWorkspaceSnapshotToLocalStorage(nextSnapshot)
        void apiClient.updateWorkspaceCanvasState(payload).catch((error: unknown) => {
          const statusCode = (error as { response?: { status?: number } })?.response?.status
          if (statusCode === 401 || statusCode === 403) return
          console.warn('[WorkspaceCanvas] failed to persist backend workspace snapshot', error)
        })
      } catch (error) {
        console.warn('[WorkspaceCanvas] failed to serialize workspace snapshot', error)
      }
    }, CANVAS_WORKSPACE_SAVE_DEBOUNCE_MS)
    return () => { window.clearTimeout(timeoutId) }
  }, [
    activeDocumentId,
    buildWorkspaceSnapshotPayload,
    buildWorkspaceSnapshotSignature,
    documents,
    liveEdges,
    liveNodes,
    liveView,
  ])

  const nextNodeId = useCallback((): string => `canvas-node-${++nodeIdRef.current}`, [])
  const nextEdgeId = useCallback((): string => `canvas-edge-${++edgeIdRef.current}`, [])
  const nextZ = useCallback((): number => ++zRef.current, [])
  const currentZ = useCallback((): number => zRef.current, [])

  return {
    documents,
    activeDocumentId,
    workspaceHydrated,
    workspaceBusy,
    getDocuments,
    getActiveDocumentId,
    updateDocumentView,
    renameDocument,
    switchDocument,
    createDocument,
    closeDocument,
    clearActiveDocument,
    save,
    load,
    nextNodeId,
    nextEdgeId,
    nextZ,
    currentZ,
  }
}
