import { memo, useCallback, useEffect, useMemo, useRef, useState, type ComponentType, type DragEvent } from 'react'
import { shallow } from 'zustand/shallow'
import { STUDIO_SHORTCUTS } from '../../../../features/shortcuts/registry'
import { formatShortcutLabel, useKeyboardShortcut } from '../../../../hooks/useKeyboardShortcut'
import {
  Brain,
  Check,
  ChevronLeft,
  Edit3,
  Eye,
  FileText,
  FolderTree,
  Loader2,
  MoreHorizontal,
  Network,
  Save,
  Settings,
  Upload,
} from 'lucide-react'
import { downloadEntriesAsZip } from '../../../../utils/exportArchive'
import { buildCorpusExportArchive } from '../../../../utils/corpusExport'
import clsx from 'clsx'
import useNeuralStore, { selectNeuralProcessorState } from '../../../../stores/neuralStore'
import { collectDataTransferFiles } from '../../../../utils/projectDetector'
import type { CorpusContextProjection } from '../../../../api/conversationCorpus.contract'
import { normalizeCorpusContextProjection } from '../../../../utils/corpusProjection'

import CorpusGraphView from '../../../context_filters/widgets/CorpusGraphView'
import CorpusFileTree from '../../../context_filters/widgets/CorpusFileTree'
import MarkdownStudio from '../../../common/MarkdownStudio'
import ExpandedEditorModal from '../../../common/ExpandedEditorModal'
import EmbeddingSettingsPanel from '../../../context_filters/widgets/EmbeddingSettingsPanel'
import Resizer from '../../../shell/Resizer'
import useMediaQuery from '../../../../hooks/useMediaQuery'
import {
  CORPUS_COMPACT_MEDIA_QUERY,
  CORPUS_GRAPH_PANE_DEFAULT_WIDTH,
  CORPUS_GRAPH_PANE_MAX_WIDTH,
  CORPUS_GRAPH_PANE_MIN_WIDTH,
  CORPUS_TREE_PANE_DEFAULT_WIDTH,
  CORPUS_TREE_PANE_MAX_WIDTH,
  CORPUS_TREE_PANE_MIN_WIDTH,
  clampCorpusPaneWidth,
} from './layout'

interface CorpusWorkspaceProps {
  processorId: string
  onBack: () => void
  corpusName?: string
  focusPath?: string
}

interface NeuralImprint {
  imprint_id: string
  name?: string
  content?: string
  imprint_type?: string
  node_type?: string
  is_on?: boolean
  context_projection?: CorpusContextProjection
  embed_enabled?: boolean
  embed_inherited?: boolean
  embedding_status?: string
  imprint_metadata?: {
    path?: string
    vfs_path?: string
    folder?: string
  }
}

type TabType = 'workspace' | 'editor' | 'settings' | 'graph'

interface CorpusDraftSnapshot {
  name: string
  type: 'module' | 'memory'
  projection: CorpusContextProjection
  content: string
}

function getImprintDraftSnapshot(imprint: NeuralImprint): CorpusDraftSnapshot {
  return {
    name: imprint.name || '',
    type: imprint.imprint_type === 'memory' ? 'memory' : 'module',
    projection: normalizeCorpusContextProjection(imprint.context_projection, imprint.is_on),
    content: imprint.content || '',
  }
}

function buildDraftSnapshotSignature(snapshot: CorpusDraftSnapshot): string {
  return JSON.stringify([snapshot.name, snapshot.type, snapshot.projection, snapshot.content])
}

function buildImprintDraftSignature(imprint: NeuralImprint): string {
  return buildDraftSnapshotSignature(getImprintDraftSnapshot(imprint))
}

const CORPUS_AUTOSAVE_DELAY_MS = 900
const CORPUS_INITIAL_BLOCKING_LOAD_MS = 1200
const CORPUS_AUTOSAVE_STORAGE_KEY = 'kait-corpus-autosave-enabled'

function readPersistedCorpusAutosaveEnabled(): boolean {
  if (typeof window === 'undefined') return true
  try {
    return window.localStorage.getItem(CORPUS_AUTOSAVE_STORAGE_KEY) !== '0'
  } catch {
    return true
  }
}

function persistCorpusAutosaveEnabled(enabled: boolean): void {
  if (typeof window === 'undefined') return
  try {
    window.localStorage.setItem(CORPUS_AUTOSAVE_STORAGE_KEY, enabled ? '1' : '0')
  } catch {
    // Ignore localStorage failures in restricted environments.
  }
}

function normalizePath(rawPath: unknown): string | undefined {
  if (typeof rawPath !== 'string') return undefined
  const trimmed = rawPath.trim().replace(/\\/g, '/')
  if (!trimmed) return undefined
  const withLeadingSlash = trimmed.startsWith('/') ? trimmed : `/${trimmed}`
  const normalized = withLeadingSlash.replace(/\/+/g, '/')
  return normalized === '/' ? normalized : normalized.replace(/\/$/, '')
}

function extractPathFromMetadata(imprint: NeuralImprint): string | undefined {
  const metadata = imprint.imprint_metadata
  if (!metadata || typeof metadata !== 'object') return undefined

  const directPath = normalizePath(metadata.path ?? metadata.vfs_path)
  if (directPath) return directPath

  const folder = normalizePath(metadata.folder)
  const name = typeof imprint.name === 'string' ? imprint.name.trim() : ''
  if (folder && name) return normalizePath(`${folder}/${name}`)
  return undefined
}

function basenameFromPath(path: string | undefined): string | undefined {
  const normalized = normalizePath(path)
  if (!normalized) return undefined
  const parts = normalized.split('/').filter(Boolean)
  return parts.length > 0 ? parts[parts.length - 1] : undefined
}

function inferCorpusKindFromPath(path: string | undefined, fallbackType?: string): 'module' | 'memory' {
  const normalized = normalizePath(path)
  if (normalized?.startsWith('/memory') || fallbackType === 'memory') return 'memory'
  return 'module'
}

function findImprintByFocusPath(imprints: NeuralImprint[], focusPath: string): NeuralImprint | null {
  const normalizedFocusPath = normalizePath(focusPath)
  if (!normalizedFocusPath) return null

  const exact = imprints.find((imprint) => extractPathFromMetadata(imprint) === normalizedFocusPath)
  if (exact) return exact

  const relaxed = imprints.find((imprint) => {
    const imprintPath = extractPathFromMetadata(imprint)
    if (!imprintPath) return false
    return imprintPath.endsWith(normalizedFocusPath) || normalizedFocusPath.endsWith(imprintPath)
  })
  if (relaxed) return relaxed

  const focusBaseName = basenameFromPath(normalizedFocusPath)?.toLowerCase()
  if (!focusBaseName) return null

  const byName = imprints.find((imprint) => {
    const name = (imprint.name || '').trim().toLowerCase()
    if (!name) return false
    if (name === focusBaseName) return true
    const imprintBaseName = basenameFromPath(extractPathFromMetadata(imprint))?.toLowerCase()
    return imprintBaseName === focusBaseName
  })
  return byName || null
}

function collectTags(content: string | undefined): string[] {
  if (!content) return []
  const tagRegex = /(^|[\s(])#([a-zA-Z0-9_\u3131-\u318E\uAC00-\uD7A3-]+)/g
  const tags = new Set<string>()
  let match: RegExpExecArray | null
  while ((match = tagRegex.exec(content)) !== null) {
    if (match[2]) tags.add(match[2])
  }
  return Array.from(tags)
}

export const CorpusWorkspace = memo(function CorpusWorkspace({ processorId, onBack, corpusName, focusPath }: CorpusWorkspaceProps) {
  const {
    fetchNeuralImprints,
    fetchCorpusEdges,
    createNeuralImprint,
    updateNeuralImprint,
    deleteNeuralImprint,
    bulkDeleteNeuralImprints,
    bulkMoveNeuralImprints,
    importDroppedProjectFiles,
    isLoading,
    isMutating,
    loadError,
    neuralImprints,
    corpusEdges,
  } = useNeuralStore((state: any) => {
    const scoped = selectNeuralProcessorState(state, processorId)
    return {
      fetchNeuralImprints: state.fetchNeuralImprints,
      fetchCorpusEdges: state.fetchCorpusEdges,
      createNeuralImprint: state.createNeuralImprint,
      updateNeuralImprint: state.updateNeuralImprint,
      deleteNeuralImprint: state.deleteNeuralImprint,
      bulkDeleteNeuralImprints: state.bulkDeleteNeuralImprints,
      bulkMoveNeuralImprints: state.bulkMoveNeuralImprints,
      importDroppedProjectFiles: state.importDroppedProjectFiles,
      isLoading: scoped.isLoading,
      isMutating: scoped.isMutating,
      loadError: scoped.loadError,
      neuralImprints: scoped.neuralImprints,
      corpusEdges: scoped.corpusEdges,
    }
  }, shallow) as any

  const imprints = (neuralImprints || []) as NeuralImprint[]
  const isCompactLayout = useMediaQuery(CORPUS_COMPACT_MEDIA_QUERY)

  const [activeTab, setActiveTab] = useState<TabType>('workspace')
  const [showFileTree, setShowFileTree] = useState(true)
  const [showGraphView, setShowGraphView] = useState(false)
  const [treePaneWidth, setTreePaneWidth] = useState(CORPUS_TREE_PANE_DEFAULT_WIDTH)
  const [graphPaneWidth, setGraphPaneWidth] = useState(CORPUS_GRAPH_PANE_DEFAULT_WIDTH)

  const [selectedTreeNodeId, setSelectedTreeNodeId] = useState<string | null>(null)
  const [selectedImprintId, setSelectedImprintId] = useState<string | null>(null)
  const [draftName, setDraftName] = useState('')
  const [draftType, setDraftType] = useState<'module' | 'memory'>('module')
  const [draftProjection, setDraftProjection] = useState<CorpusContextProjection>('content')
  const [draftContent, setDraftContent] = useState('')
  const [saveInFlight, setSaveInFlight] = useState(false)
  const [saveError, setSaveError] = useState(false)
  const [baseRevision, setBaseRevision] = useState(0)
  const saveRequestRef = useRef<string | null>(null)
  const selectionIdentityRef = useRef('')
  selectionIdentityRef.current = `${processorId}:${selectedImprintId}`
  const [autosaveEnabled, setAutosaveEnabled] = useState<boolean>(() => readPersistedCorpusAutosaveEnabled())
  const [expandedEditorMode, setExpandedEditorMode] = useState<'preview' | 'edit' | null>(null)
  const [isDraggingFiles, setIsDraggingFiles] = useState(false)
  const [loadingBypassProcessorId, setLoadingBypassProcessorId] = useState<string | null>(null)
  const lastAppliedFocusPathRef = useRef<string | null>(null)
  const dragCounterRef = useRef(0)
  const workspaceRootRef = useRef<HTMLDivElement | null>(null)
  const autosaveTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const draftBaseSignatureRef = useRef<string | null>(null)
  const saveShortcutLabel = useMemo(() => formatShortcutLabel(STUDIO_SHORTCUTS.SAVE_ACTIVE_EDITOR), [])
  const autosaveHintLabel = useMemo(() => `Auto-save after a short pause · Save with ${saveShortcutLabel}`, [saveShortcutLabel])
  const manualSaveHintLabel = useMemo(() => `Autosave off · Save with ${saveShortcutLabel}`, [saveShortcutLabel])

  useEffect(() => {
    if (!processorId) return
    fetchNeuralImprints(processorId)
    fetchCorpusEdges(processorId)
  }, [processorId, fetchNeuralImprints, fetchCorpusEdges])

  useEffect(() => {
    if (!isLoading || imprints.length > 0) {
      return undefined
    }

    const currentProcessorId = processorId
    const timeout = setTimeout(() => {
      setLoadingBypassProcessorId(currentProcessorId)
    }, CORPUS_INITIAL_BLOCKING_LOAD_MS)

    return () => clearTimeout(timeout)
  }, [imprints.length, isLoading, processorId])

  const selectedImprint = useMemo(() => {
    if (!selectedImprintId) return null
    return imprints.find((item) => item.imprint_id === selectedImprintId) || null
  }, [imprints, selectedImprintId])

  useEffect(() => {
    if (!selectedImprint) {
      draftBaseSignatureRef.current = null
      return
    }
    const snapshot = getImprintDraftSnapshot(selectedImprint)
    const sourceSignature = buildDraftSnapshotSignature(snapshot)
    draftBaseSignatureRef.current = sourceSignature
    setDraftName(snapshot.name)
    setDraftType(snapshot.type)
    setDraftProjection(snapshot.projection)
    setDraftContent(snapshot.content)
  }, [selectedImprint?.imprint_id])

  useEffect(() => {
    if (!selectedImprint) {
      setExpandedEditorMode(null)
    }
  }, [selectedImprint?.imprint_id])

  useEffect(() => {
    if (!isCompactLayout && activeTab === 'editor') {
      setActiveTab('workspace')
    }
  }, [activeTab, isCompactLayout])

  useEffect(() => {
    if (isCompactLayout && !selectedImprint && activeTab === 'editor') {
      setActiveTab('workspace')
    }
  }, [activeTab, isCompactLayout, selectedImprint])

  const draftSignature = useMemo(() => buildDraftSnapshotSignature({
    name: draftName,
    type: draftType,
    projection: draftProjection,
    content: draftContent,
  }), [draftContent, draftName, draftProjection, draftType])

  const selectedSourceSignature = useMemo(() => (
    selectedImprint ? buildImprintDraftSignature(selectedImprint) : null
  ), [selectedImprint])

  const hasUnsavedChanges = useMemo(() => {
    if (!selectedImprint) return false
    const baseSignature = draftBaseSignatureRef.current || selectedSourceSignature || buildImprintDraftSignature(selectedImprint)
    return draftSignature !== baseSignature
  }, [draftSignature, selectedImprint, selectedSourceSignature, baseRevision])

  const hasRemoteDraftConflict = useMemo(() => {
    if (!selectedImprint || !selectedSourceSignature) return false
    const baseSignature = draftBaseSignatureRef.current
    return Boolean(baseSignature && selectedSourceSignature !== baseSignature && draftSignature !== baseSignature)
  }, [draftSignature, selectedImprint, selectedSourceSignature, baseRevision])

  useEffect(() => {
    if (!selectedImprint || !selectedSourceSignature) return
    if (saveRequestRef.current === `${processorId}:${selectedImprint.imprint_id}`) return
    const sourceSignature = selectedSourceSignature
    const baseSignature = draftBaseSignatureRef.current

    if (!baseSignature) {
      draftBaseSignatureRef.current = sourceSignature
      return
    }

    if (sourceSignature === baseSignature) return

    if (draftSignature === baseSignature) {
      const snapshot = getImprintDraftSnapshot(selectedImprint)
      draftBaseSignatureRef.current = sourceSignature
      setDraftName(snapshot.name)
      setDraftType(snapshot.type)
      setDraftProjection(snapshot.projection)
      setDraftContent(snapshot.content)
    }
  }, [draftSignature, selectedImprint, selectedSourceSignature, baseRevision])

  const selectedImprintPath = useMemo(() => {
    if (!selectedImprint) return undefined
    return extractPathFromMetadata(selectedImprint)
  }, [selectedImprint])

  const selectedImprintSubtitle = useMemo(() => {
    if (!selectedImprint) return ''
    const projection = normalizeCorpusContextProjection(selectedImprint.context_projection, selectedImprint.is_on)
    const projectionLabel = projection === 'content' ? 'Content' : projection === 'index' ? 'Index only' : 'None / hidden'
    if (selectedImprintPath) return `${selectedImprintPath} · ${projectionLabel}`
    return `${selectedImprint.imprint_type === 'memory' ? 'Memory note' : 'Knowledge document'} · ${projectionLabel}`
  }, [selectedImprint, selectedImprintPath])

  const editorTitle = useMemo(() => (
    draftName.trim() || selectedImprint?.name || 'Untitled'
  ), [draftName, selectedImprint?.name])

  const treeNodes = useMemo(() =>
    imprints.map((imprint) => {
      const nodeType = imprint.node_type || 'file'
      return {
        path: extractPathFromMetadata(imprint),
        id: imprint.imprint_id,
        name: imprint.name || 'Untitled',
        nodeType,
        imprintType: imprint.imprint_type,
        contextProjection: normalizeCorpusContextProjection(imprint.context_projection, imprint.is_on),
        isOn: nodeType === 'folder' || nodeType === 'tag' ? undefined : imprint.is_on,
        embedEnabled: nodeType === 'folder' || nodeType === 'tag' ? undefined : imprint.embed_enabled,
        embedInherited: nodeType === 'folder' || nodeType === 'tag' ? undefined : imprint.embed_inherited,
        embeddingStatus: nodeType === 'folder' || nodeType === 'tag' ? undefined : imprint.embedding_status,
      }
    }),
  [imprints])

  const autocompleteDocuments = useMemo(() => (
    imprints.map((imprint) => ({
      id: imprint.imprint_id,
      name: imprint.name || 'Untitled',
      tags: collectTags(imprint.content),
    }))
  ), [imprints])

  const tagSuggestions = useMemo(() => {
    const tags = new Set<string>()
    for (const imprint of imprints) {
      for (const tag of collectTags(imprint.content)) tags.add(tag)
    }
    return Array.from(tags)
  }, [imprints])

  const applyImprintSelection = useCallback((imprint: NeuralImprint) => {
    const snapshot = getImprintDraftSnapshot(imprint)
    draftBaseSignatureRef.current = buildDraftSnapshotSignature(snapshot)
    setSelectedTreeNodeId(imprint.imprint_id)
    setSelectedImprintId(imprint.imprint_id)
    setDraftName(snapshot.name)
    setDraftType(snapshot.type)
    setDraftProjection(snapshot.projection)
    setDraftContent(snapshot.content)
  }, [])

  const selectImprint = useCallback((node: any) => {
    const targetId = node?.id || node?.imprint_id
    if (!targetId || typeof targetId !== 'string') return

    const fullNode = imprints.find((item) => item.imprint_id === targetId)
    if (!fullNode) return

    const nodeType = node?.nodeType || fullNode.node_type || 'concept'
    const isEditorNode = nodeType !== 'tag'

    if (!isEditorNode) {
      setSelectedTreeNodeId(targetId)
      if (isCompactLayout) setActiveTab('workspace')
      return
    }

    if (targetId === selectedImprintId) {
      setSelectedTreeNodeId(targetId)
      if (isCompactLayout) {
        setActiveTab('editor')
      }
      return
    }
    if (hasUnsavedChanges && !window.confirm('Discard unsaved changes?')) return

    applyImprintSelection(fullNode)
    if (isCompactLayout) {
      setActiveTab('editor')
    }
  }, [applyImprintSelection, hasUnsavedChanges, imprints, isCompactLayout, selectedImprintId])

  useEffect(() => {
    if (!focusPath || imprints.length === 0) return
    const normalized = normalizePath(focusPath)
    if (!normalized) return
    if (lastAppliedFocusPathRef.current === normalized) return

    const target = findImprintByFocusPath(imprints, normalized)
    if (!target) return
    if (hasUnsavedChanges && target.imprint_id !== selectedImprintId && !window.confirm('Discard unsaved changes?')) return
    lastAppliedFocusPathRef.current = normalized
    if (target.imprint_id === selectedImprintId) return
    applyImprintSelection(target)
    if (isCompactLayout) setActiveTab('editor')
  }, [focusPath, imprints, selectedImprintId, applyImprintSelection, isCompactLayout, hasUnsavedChanges])

  const clearAutosaveTimeout = useCallback(() => {
    if (autosaveTimeoutRef.current === null) return
    clearTimeout(autosaveTimeoutRef.current)
    autosaveTimeoutRef.current = null
  }, [])

  const persistDraft = useCallback(async () => {
    if (!processorId || !selectedImprint || saveRequestRef.current) return
    if (hasRemoteDraftConflict && !window.confirm('This document changed externally. Replace the external version with your local draft?')) return
    const requestIdentity = `${processorId}:${selectedImprint.imprint_id}`
    saveRequestRef.current = requestIdentity
    setSaveInFlight(true)
    setSaveError(false)
    const safeName = draftName.trim() || 'Untitled'
    const previousBaseSignature = draftBaseSignatureRef.current
    const requestedSnapshot: CorpusDraftSnapshot = {
      name: safeName,
      type: draftType,
      projection: draftProjection,
      content: draftContent,
    }
    setDraftName(safeName)

    try {
      const updatedImprint = await updateNeuralImprint(processorId, selectedImprint.imprint_id, {
        name: safeName,
        content: draftContent,
        imprint_type: draftType,
        context_projection: draftProjection,
      })
      if (selectionIdentityRef.current !== requestIdentity) return
      const nextSnapshot = getImprintDraftSnapshot((updatedImprint || {
        ...selectedImprint,
        name: safeName,
        content: draftContent,
        imprint_type: draftType,
        context_projection: draftProjection,
      }) as NeuralImprint)
      // The base signature always tracks what the server now holds. If the
      // author typed during the round trip the local buffer legitimately
      // diverges from it, which is exactly what should keep `hasUnsavedChanges`
      // true and re-arm autosave — instead of the echo overwriting those
      // keystrokes and then reporting "saved".
      draftBaseSignatureRef.current = buildDraftSnapshotSignature(nextSnapshot)
      setBaseRevision(v => v + 1)
      setDraftName((current) => (current === requestedSnapshot.name ? nextSnapshot.name : current))
      setDraftType((current) => (current === requestedSnapshot.type ? nextSnapshot.type : current))
      setDraftProjection((current) => (current === requestedSnapshot.projection ? nextSnapshot.projection : current))
      // Adopt the echo only where the buffer still matches what was sent. If
      // the author typed during the round trip, `current` has moved on and the
      // updater keeps their text — the echo must never win a race against live
      // keystrokes.
      setDraftContent((current) => (current === requestedSnapshot.content ? nextSnapshot.content : current))
    } catch {
      if (selectionIdentityRef.current === requestIdentity) {
        draftBaseSignatureRef.current = previousBaseSignature
        setSaveError(true)
        setBaseRevision(v => v + 1)
      }
    } finally {
      saveRequestRef.current = null
      setSaveInFlight(false)
    }
  }, [processorId, selectedImprint, draftName, draftContent, draftType, draftProjection, updateNeuralImprint, hasRemoteDraftConflict])

  const handleSave = useCallback(() => {
    setSaveError(false)
    clearAutosaveTimeout()
    void persistDraft()
  }, [clearAutosaveTimeout, persistDraft])

  useEffect(() => {
    if (!autosaveEnabled || !processorId || !selectedImprint || !hasUnsavedChanges || hasRemoteDraftConflict || isMutating || saveInFlight || saveError) {
      clearAutosaveTimeout()
      return undefined
    }

    autosaveTimeoutRef.current = setTimeout(() => {
      void persistDraft()
    }, CORPUS_AUTOSAVE_DELAY_MS)

    return clearAutosaveTimeout
  }, [
    clearAutosaveTimeout,
    autosaveEnabled,
    saveInFlight,
    saveError,
    draftContent,
    draftName,
    draftType,
    draftProjection,
    hasRemoteDraftConflict,
    hasUnsavedChanges,
    isMutating,
    persistDraft,
    processorId,
    selectedImprint,
  ])

  const toggleAutosave = useCallback(() => {
    setAutosaveEnabled((previous) => {
      const next = !previous
      if (!next) {
        clearAutosaveTimeout()
      }
      persistCorpusAutosaveEnabled(next)
      return next
    })
  }, [clearAutosaveTimeout])

  useKeyboardShortcut({
    shortcut: STUDIO_SHORTCUTS.SAVE_ACTIVE_EDITOR,
    onTrigger: () => handleSave(),
    enabled: activeTab !== 'graph' && activeTab !== 'settings' && Boolean(selectedImprint) && hasUnsavedChanges && !isMutating,
    scopeRef: workspaceRootRef,
    target: typeof document !== 'undefined' ? document : null,
    preventDefault: true,
    stopPropagation: false,
    capture: true,
  })

  const handleCreateNode = useCallback(async (params: { parentId?: string; nodeType?: string; name?: string }) => {
    if (!processorId) return
    const nodeType = params.nodeType === 'folder' ? 'folder' : 'concept'
    const defaultName = nodeType === 'folder' ? 'New Folder' : 'New Document'
    const name = params.name?.trim() || defaultName
    const parentImprint = params.parentId ? imprints.find((item) => item.imprint_id === params.parentId) : null
    const parentPath = parentImprint ? extractPathFromMetadata(parentImprint) : undefined
    const imprintType = inferCorpusKindFromPath(parentPath, parentImprint?.imprint_type)
    const contextProjection: CorpusContextProjection = nodeType === 'folder' ? 'index' : 'content'

    try {
      const created = await createNeuralImprint(
        processorId,
        {
          name,
          content: '',
          imprint_type: imprintType,
          node_type: nodeType,
          context_projection: contextProjection,
        },
        params.parentId || null,
      )
      if (created?.imprint_id) {
        applyImprintSelection(created as NeuralImprint)
        if (isCompactLayout) {
          setActiveTab('editor')
          setExpandedEditorMode('edit')
        }
      }
    } catch {
      // store handles errors
    }
  }, [processorId, createNeuralImprint, applyImprintSelection, imprints, isCompactLayout])

  const handleRenameImprint = useCallback(async (imprintId: string, newName: string) => {
    if (!processorId) return
    const safeName = newName.trim()
    if (!safeName) return
    try {
      const updatedImprint = await updateNeuralImprint(processorId, imprintId, { name: safeName })
      if (selectedImprintId === imprintId) {
        const nextSnapshot = getImprintDraftSnapshot((updatedImprint || {
          ...selectedImprint,
          name: safeName,
        }) as NeuralImprint)
        draftBaseSignatureRef.current = buildDraftSnapshotSignature(nextSnapshot)
        setDraftName(nextSnapshot.name)
        setDraftType(nextSnapshot.type)
        setDraftProjection(nextSnapshot.projection)
        // Renaming does not PATCH `content`, so the echo carries the last
        // *saved* body. Writing it back would discard every unsaved edit in the
        // open document — no race required.
      }
    } catch {
      // store handles errors
    }
  }, [processorId, selectedImprint, selectedImprintId, updateNeuralImprint])

  const handleBatchSetProjection = useCallback(async (
    selectedIds: string[],
    projection: CorpusContextProjection,
  ) => {
    if (!processorId || selectedIds.length === 0) return
    const eligibleIds = selectedIds.filter((imprintId) => {
      const imprint = imprints.find((item) => item.imprint_id === imprintId)
      const nodeType = imprint?.node_type || 'file'
      return nodeType !== 'folder' && nodeType !== 'tag'
    })
    if (eligibleIds.length === 0) return
    try {
      await Promise.allSettled(
        eligibleIds.map((imprintId) => updateNeuralImprint(processorId, imprintId, { context_projection: projection })),
      )
    } catch {
      // store handles errors
    }
  }, [imprints, processorId, updateNeuralImprint])

  const handleDeleteFromTree = useCallback(async (imprintId: string) => {
    if (!processorId) return
    if (!window.confirm('Delete document?')) return
    try {
      await deleteNeuralImprint(processorId, imprintId)
      if (selectedTreeNodeId === imprintId) {
        setSelectedTreeNodeId(null)
      }
      if (selectedImprintId === imprintId) {
        draftBaseSignatureRef.current = null
        setSelectedImprintId(null)
        setDraftName('')
        setDraftType('module')
        setDraftContent('')
        setDraftProjection('content')
        if (isCompactLayout) setActiveTab('workspace')
      }
    } catch {
      // store handles errors
    }
  }, [processorId, deleteNeuralImprint, selectedImprintId, selectedTreeNodeId, isCompactLayout])

  const handleBatchDeleteFromTree = useCallback(async (imprintIds: string[]) => {
    if (!processorId || imprintIds.length === 0) return
    if (!window.confirm(`Delete ${imprintIds.length} items? Child items will also be deleted.`)) return
    try {
      await bulkDeleteNeuralImprints(processorId, imprintIds)
      if (selectedTreeNodeId && imprintIds.includes(selectedTreeNodeId)) {
        setSelectedTreeNodeId(null)
      }
      if (selectedImprintId && imprintIds.includes(selectedImprintId)) {
        draftBaseSignatureRef.current = null
        setSelectedImprintId(null)
        setDraftName('')
        setDraftType('module')
        setDraftContent('')
        setDraftProjection('content')
        if (isCompactLayout) setActiveTab('workspace')
      }
    } catch {
      // store handles errors
    }
  }, [processorId, bulkDeleteNeuralImprints, selectedImprintId, selectedTreeNodeId, isCompactLayout])

  const handleSetProjection = useCallback(async (imprintId: string, projection: CorpusContextProjection) => {
    if (!processorId) return
    try {
      const updatedImprint = await updateNeuralImprint(processorId, imprintId, {
        context_projection: projection,
      })
      if (selectedImprintId === imprintId) {
        const nextSnapshot = getImprintDraftSnapshot((updatedImprint || {
          ...selectedImprint,
          context_projection: projection,
        }) as NeuralImprint)
        draftBaseSignatureRef.current = buildDraftSnapshotSignature(nextSnapshot)
        setDraftName(nextSnapshot.name)
        setDraftType(nextSnapshot.type)
        setDraftProjection(nextSnapshot.projection)
        // Same as rename: this PATCH carries only `context_projection`, so the
        // echoed body is the last saved one and must not replace the buffer.
      }
    } catch {
      // store handles errors
    }
  }, [processorId, selectedImprint, selectedImprintId, updateNeuralImprint])

  const handleMoveImprint = useCallback(async (sourceId: string, targetId: string | null) => {
    if (!processorId) return
    try {
      await bulkMoveNeuralImprints(processorId, [sourceId], targetId)
    } catch {
      // store handles errors
    }
  }, [processorId, bulkMoveNeuralImprints])

  const handleBatchExportFromTree = useCallback(async (imprintIds: string[]) => {
    if (imprintIds.length === 0) return

    const archive = buildCorpusExportArchive({
      selectedIds: imprintIds,
      imprints,
      edges: corpusEdges,
      corpusName,
    })

    await downloadEntriesAsZip(archive)
  }, [corpusEdges, corpusName, imprints])

  const handleWikiLinkClick = useCallback((link: string) => {
    const normalized = link.trim().toLowerCase()
    const target = imprints.find((item) => (item.name || '').trim().toLowerCase() === normalized)
    if (target) selectImprint({ id: target.imprint_id })
  }, [imprints, selectImprint])

  const handleDragEnter = useCallback((event: DragEvent<HTMLDivElement>) => {
    if (!event.dataTransfer.types.includes('Files')) return
    event.preventDefault()
    event.stopPropagation()
    dragCounterRef.current += 1
    setIsDraggingFiles(true)
  }, [])

  const handleDragLeave = useCallback((event: DragEvent<HTMLDivElement>) => {
    if (!event.dataTransfer.types.includes('Files')) return
    event.preventDefault()
    event.stopPropagation()
    dragCounterRef.current = Math.max(0, dragCounterRef.current - 1)
    if (dragCounterRef.current === 0) {
      setIsDraggingFiles(false)
    }
  }, [])

  const handleDragOver = useCallback((event: DragEvent<HTMLDivElement>) => {
    if (!event.dataTransfer.types.includes('Files')) return
    event.preventDefault()
    event.stopPropagation()
    event.dataTransfer.dropEffect = 'copy'
  }, [])

  const handleDrop = useCallback(async (event: DragEvent<HTMLDivElement>) => {
    if (!event.dataTransfer.types.includes('Files')) return
    event.preventDefault()
    event.stopPropagation()
    dragCounterRef.current = 0
    setIsDraggingFiles(false)

    if (!processorId) return

    const projectFiles = await collectDataTransferFiles(event.dataTransfer)
    if (projectFiles.length === 0) return

    try {
      await importDroppedProjectFiles(processorId, projectFiles)
    } catch {
      // store handles errors
    }
  }, [importDroppedProjectFiles, processorId])

  const openExpandedEditor = useCallback((mode: 'preview' | 'edit') => {
    if (!selectedImprint) return
    setExpandedEditorMode(mode)
  }, [selectedImprint])

  const openCompactEditFocus = useCallback(() => {
    if (!selectedImprint) return
    if (!isCompactLayout) return
    setExpandedEditorMode('edit')
  }, [isCompactLayout, selectedImprint])

  const handleTreePaneResize = useCallback((delta: number) => {
    setTreePaneWidth((previous) => clampCorpusPaneWidth(previous + delta, CORPUS_TREE_PANE_MIN_WIDTH, CORPUS_TREE_PANE_MAX_WIDTH))
  }, [])

  const handleGraphPaneResize = useCallback((delta: number) => {
    setGraphPaneWidth((previous) => clampCorpusPaneWidth(previous - delta, CORPUS_GRAPH_PANE_MIN_WIDTH, CORPUS_GRAPH_PANE_MAX_WIDTH))
  }, [])

  const closeExpandedEditor = useCallback(() => {
    setExpandedEditorMode(null)
  }, [])

  const saveStatusLabel = saveError ? 'Save failed' : (isMutating || saveInFlight)
    ? 'Saving'
    : hasUnsavedChanges
      ? (autosaveEnabled && !hasRemoteDraftConflict ? 'Autosave' : 'Unsaved')
      : (autosaveEnabled ? 'Saved' : 'Manual')
  const saveStatusTitle = isMutating
    ? 'Saving changes'
    : hasUnsavedChanges
      ? (hasRemoteDraftConflict
        ? `Remote corpus changed while you were editing · Save manually to keep this draft (${saveShortcutLabel})`
        : (autosaveEnabled ? `${autosaveHintLabel} · Click to switch to manual save` : `${manualSaveHintLabel} · Click to turn autosave back on`))
      : autosaveEnabled
        ? 'All changes saved · Click to switch to manual save'
        : 'All changes saved · Manual save mode · Click to turn autosave back on'
  const showSaveAction = hasUnsavedChanges || isMutating || !autosaveEnabled
  const saveStatusToneClass = isMutating
    ? 'status-bg-info status-border-info status-text-info'
    : hasRemoteDraftConflict || hasUnsavedChanges
      ? 'status-bg-warning status-border-warning status-text-warning'
      : autosaveEnabled
        ? 'status-bg-success status-border-success status-text-success'
        : 'border-ide-border/70 bg-ide-bg/72 text-ide-muted'
  const activeActionClass = 'border-ide-accent/40 bg-ide-accent/10 text-ide-accent'

  const renderWorkspaceTree = () => (
    <div
      data-testid="corpus-tree-surface"
      className={clsx(
        'corpus-tree-surface flex h-full min-h-0 flex-col overflow-hidden',
        isCompactLayout && 'flex-1 rounded-none bg-transparent ring-0',
      )}
    >
      <CorpusFileTree
        nodes={treeNodes}
        edges={corpusEdges}
        onSelect={selectImprint}
        selectedId={selectedTreeNodeId || undefined}
        className="flex-1 overflow-y-auto bg-transparent"
        showSelection={true}
        onBatchSetProjection={handleBatchSetProjection}
        onDelete={handleDeleteFromTree}
        onBatchDelete={handleBatchDeleteFromTree}
        onBatchExport={handleBatchExportFromTree}
        onRename={handleRenameImprint}
        onCreateNode={handleCreateNode}
        onSetProjection={handleSetProjection}
        onMove={handleMoveImprint}
        headerDensity="dense"
      />
    </div>
  )

  const renderEditorSurface = () => {
    const desktopActionButtonClass = 'corpus-editor-focus-action inline-flex h-8 w-8 items-center justify-center rounded-lg border border-ide-border/60 bg-ide-bg/86 text-ide-muted transition-colors hover:border-ide-accent/30 hover:text-ide-text'
    const compactActionButtonClass = 'corpus-editor-focus-action inline-flex h-8 w-8 items-center justify-center rounded-lg border border-ide-border/70 bg-ide-bg/70 text-ide-muted transition-colors hover:border-ide-accent/35 hover:text-ide-text'
    const desktopSaveStatusClass = clsx(
      'corpus-save-status inline-flex h-7 items-center gap-1 rounded-full border px-2 py-0.5 text-[10px] font-medium transition-colors',
      saveStatusToneClass,
      !isMutating && 'cursor-pointer hover:border-ide-accent/35 hover:text-ide-text',
    )
    return (
      <div
        data-testid="corpus-editor-surface"
        className={clsx(
          'corpus-editor-surface flex min-w-0 flex-1 min-h-0 flex-col overflow-hidden',
          isCompactLayout && 'rounded-none bg-transparent ring-0',
        )}
      >
        {selectedImprint ? (
          <>
            <div className={clsx('corpus-editor-header border-b', isCompactLayout ? 'px-3 py-1.5' : 'px-4 py-2.5')}>
              {isCompactLayout ? (
                <div
                  className="flex min-w-0 items-center gap-1.5"
                  data-corpus-compact-document-bar="true"
                >
                  <input
                    value={draftName}
                    onChange={(event) => setDraftName(event.target.value)}
                    aria-label="Document title"
                    title={draftName}
                        className="corpus-document-title min-w-0 flex-1 bg-transparent text-[15px] font-semibold leading-tight text-ide-text outline-none"
                    placeholder="Document title"
                  />
                  <button
                    type="button"
                    onClick={toggleAutosave}
                    disabled={isMutating}
                    className={clsx(
                      compactActionButtonClass,
                      'shrink-0 disabled:cursor-default disabled:opacity-80',
                      saveStatusToneClass,
                    )}
                    title={saveStatusTitle}
                    aria-pressed={autosaveEnabled}
                    aria-label={`Autosave: ${saveStatusLabel}. Toggle autosave`}
                  >
                    {isMutating ? <Loader2 size={13} className="animate-spin" /> : <Check size={13} />}
                    <span className="sr-only">{saveStatusLabel}</span>
                  </button>
                  <details className="group relative shrink-0" data-corpus-document-options="true">
                    <summary
                      className={clsx(
                        compactActionButtonClass,
                        'cursor-pointer list-none [&::-webkit-details-marker]:hidden',
                      )}
                      aria-label="Document options"
                      title="Document options"
                    >
                      <MoreHorizontal size={15} />
                    </summary>
                    <div className="corpus-floating-panel absolute right-0 top-full z-20 mt-1.5 w-[min(19rem,calc(100vw-1.5rem))] rounded-xl border border-ide-border/70 p-2.5 shadow-none">
                      <div className="grid grid-cols-2 gap-2">
                        <label className="min-w-0 text-[10px] font-medium text-ide-muted">
                          Type
                          <select
                            value={draftType}
                            onChange={(event) => setDraftType(event.target.value === 'memory' ? 'memory' : 'module')}
                            className="corpus-document-select mt-1 h-8 w-full rounded-lg border border-ide-border/70 px-2 text-xs text-ide-text outline-none focus:border-ide-accent/45"
                            aria-label="Document type"
                          >
                            <option value="module">Knowledge</option>
                            <option value="memory">Memory</option>
                          </select>
                        </label>
                        <label className="min-w-0 text-[10px] font-medium text-ide-muted">
                          Context
                          <select
                            value={draftProjection}
                            onChange={(event) => setDraftProjection(normalizeCorpusContextProjection(event.target.value))}
                            className="corpus-document-select mt-1 h-8 w-full rounded-lg border border-ide-border/70 px-2 text-xs text-ide-text outline-none focus:border-ide-accent/45"
                            aria-label="Context projection"
                            title="Default context projection"
                          >
                            <option value="content">Content</option>
                            <option value="index">Index only</option>
                            <option value="none">None / hidden</option>
                          </select>
                        </label>
                      </div>
                      <div className="mt-2 flex items-center justify-end gap-1.5 border-t border-ide-border/50 pt-2">
                        <button
                          type="button"
                          onClick={() => openExpandedEditor('preview')}
                          className={clsx(
                            'inline-flex h-8 items-center justify-center gap-1.5 rounded-lg px-2.5 text-xs font-medium text-ide-muted transition-colors hover:bg-ide-panel/50 hover:text-ide-text',
                            expandedEditorMode === 'preview' && activeActionClass,
                          )}
                          title="Open read focus"
                          aria-label="Read focus"
                        >
                          <Eye size={13} />
                          Focus read
                        </button>
                        <button
                          type="button"
                          onClick={() => openExpandedEditor('edit')}
                          className={clsx(
                            'inline-flex h-8 items-center justify-center gap-1.5 rounded-lg px-2.5 text-xs font-medium text-ide-muted transition-colors hover:bg-ide-panel/50 hover:text-ide-text',
                            expandedEditorMode === 'edit' && activeActionClass,
                          )}
                          title="Open edit focus"
                          aria-label="Edit focus"
                        >
                          <Edit3 size={13} />
                          Focus edit
                        </button>
                        {showSaveAction ? (
                          <button
                            type="button"
                            onClick={handleSave}
                            disabled={!hasUnsavedChanges || isMutating}
                            className={clsx(
                              compactActionButtonClass,
                              hasUnsavedChanges && !isMutating
                                ? 'border-ide-accent/35 text-ide-accent'
                                : 'cursor-not-allowed opacity-60',
                            )}
                            title={hasUnsavedChanges ? `Save changes (${saveShortcutLabel})` : 'Already saved'}
                            aria-label="Save changes"
                          >
                            {isMutating ? <Loader2 size={14} className="animate-spin" /> : <Save size={14} />}
                          </button>
                        ) : null}
                      </div>
                    </div>
                  </details>
                </div>
              ) : (
                <div className="flex min-w-0 items-center gap-2.5">
                  <div className="min-w-0 flex-1">
                    <div className="corpus-document-heading flex min-w-0 items-center gap-2">
                      <input
                        value={draftName}
                        onChange={(event) => setDraftName(event.target.value)}
                        aria-label="Document title"
                        title={draftName}
                        className="corpus-document-title min-w-0 flex-1 bg-transparent text-lg font-semibold leading-tight text-ide-text outline-none"
                        placeholder="Document title"
                      />
                      <button
                        type="button"
                        onClick={toggleAutosave}
                        disabled={isMutating}
                        className={clsx(desktopSaveStatusClass, 'disabled:cursor-default disabled:opacity-80')}
                        title={saveStatusTitle}
                        aria-pressed={autosaveEnabled}
                        aria-label="Toggle autosave"
                      >
                        {isMutating ? <Loader2 size={11} className="animate-spin" /> : <Check size={11} />}
                        {saveStatusLabel}
                      </button>
                    </div>
                  </div>

                  <div className="corpus-document-properties flex shrink-0 items-center gap-1.5">
                    <select
                      value={draftType}
                      onChange={(event) => setDraftType(event.target.value === 'memory' ? 'memory' : 'module')}
                      className="corpus-document-select h-8 rounded-lg border border-ide-border/70 px-2.5 text-[11px] text-ide-text outline-none focus:border-ide-accent/45"
                      aria-label="Document type"
                    >
                      <option value="module">Knowledge</option>
                      <option value="memory">Memory</option>
                    </select>
                    <select
                      value={draftProjection}
                      onChange={(event) => setDraftProjection(normalizeCorpusContextProjection(event.target.value))}
                      className="corpus-document-select h-8 min-w-[8rem] flex-1 rounded-lg border border-ide-border/70 px-2.5 text-xs text-ide-text outline-none focus:border-ide-accent/45"
                      aria-label="Context projection"
                      title="Default context projection"
                    >
                      <option value="content">Content</option>
                      <option value="index">Index only</option>
                      <option value="none">None / hidden</option>
                    </select>
                    <button
                      type="button"
                      onClick={() => openExpandedEditor('preview')}
                      className={clsx(
                        desktopActionButtonClass,
                        expandedEditorMode === 'preview' && activeActionClass
                      )}
                      title="Read focus"
                      aria-label="Read focus"
                    >
                      <Eye size={13} />
                    </button>
                    <button
                      type="button"
                      onClick={() => openExpandedEditor('edit')}
                      className={clsx(
                        desktopActionButtonClass,
                        expandedEditorMode === 'edit' && activeActionClass
                      )}
                      title="Edit focus"
                      aria-label="Edit focus"
                    >
                      <Edit3 size={13} />
                    </button>
                    {showSaveAction ? (
                      <button
                        type="button"
                        onClick={handleSave}
                        disabled={!hasUnsavedChanges || isMutating}
                        className={clsx(
                          desktopActionButtonClass,
                          hasUnsavedChanges && !isMutating
                            ? 'border-ide-accent/35 text-ide-accent'
                            : 'cursor-not-allowed opacity-60'
                        )}
                        title={hasUnsavedChanges ? `Save changes (${saveShortcutLabel})` : 'Already saved'}
                        aria-label="Save changes"
                      >
                        {isMutating ? <Loader2 size={13} className="animate-spin" /> : <Save size={13} />}
                      </button>
                    ) : null}
                  </div>
                </div>
              )}
            </div>

            <div className={clsx(
              'flex-1 min-h-0 overflow-hidden',
              isCompactLayout
                ? 'px-3 pb-2.5 pt-1.5'
                : 'px-3 pb-3 pt-1.5 sm:px-4 sm:pb-4 sm:pt-2 md:px-6 md:pb-6 md:pt-2.5'
            )}>
              <div className="mx-auto flex h-full min-h-0 w-full max-w-4xl flex-col">
                {hasRemoteDraftConflict && <div role="alert" className="px-3 py-2 text-xs text-ide-muted">External changes detected. Your local draft is preserved; autosave is paused. Save to confirm replacement, or
                  <button type="button" className="ml-1 underline" onClick={() => { if (selectedImprint && window.confirm('Discard your local draft and load the external version?')) { applyImprintSelection(selectedImprint); setBaseRevision(v => v + 1) } }}>load external version</button>.
                </div>}
                <MarkdownStudio
                  editorEngine="document"
                  documentId={`${processorId}:${selectedImprintId}`}
                  value={draftContent}
                  onChange={setDraftContent}
                  documents={autocompleteDocuments}
                  tags={tagSuggestions}
                  placeholder="Write in markdown. Use [[Document]] and #tags."
                  onLinkClick={handleWikiLinkClick}
                  initialMode={isCompactLayout ? 'edit' : 'live'}
                  onCompactPreviewBlankTap={openCompactEditFocus}
                  allowCompactPreviewBlankTapToEdit={isCompactLayout}
                  compactModeBehavior="edit-preview-only"
                  surfaceVariant="embedded"
                  allowCustomProfileManager={false}
                  className="h-full min-h-0 w-full"
                  minHeight={isCompactLayout ? 400 : 420}
                />
              </div>
            </div>
          </>
        ) : (
          <div className="flex flex-1 flex-col items-center justify-center px-6 text-center">
            <div className="corpus-empty-surface mb-4 rounded-2xl border p-4">
              <Brain size={36} className="text-ide-muted" />
            </div>
            <p className="text-sm text-ide-text">Select a document to open the editor.</p>
            <p className="mt-1 max-w-sm text-xs text-ide-muted">
              Mobile now keeps navigation and writing separate. Pick a document from Library first, then continue in Editor.
            </p>
            {isCompactLayout ? (
              <button
                type="button"
                onClick={() => setActiveTab('workspace')}
                className="mt-4 inline-flex items-center justify-center rounded-xl border border-ide-border px-4 py-2 text-sm font-medium text-ide-muted transition-colors hover:border-ide-accent/40 hover:text-ide-text"
              >
                Open library
              </button>
            ) : null}
          </div>
        )}
      </div>
    )
  }

  const renderWorkspaceTab = () => {
    if (isCompactLayout) {
      return activeTab === 'editor' ? renderEditorSurface() : renderWorkspaceTree()
    }

    return (
      <div className="flex flex-1 min-h-0 overflow-hidden">
        {showFileTree ? (
          <>
            <div style={{ width: treePaneWidth }} className="min-h-0 shrink-0 border-r border-ide-border/55">
              {renderWorkspaceTree()}
            </div>
            <Resizer
              direction="horizontal"
              onResize={handleTreePaneResize}
              resizeTarget="prev"
              className="resizer-split-left corpus-workspace-tree-resizer"
            />
          </>
        ) : null}

        {renderEditorSurface()}

        {showGraphView ? (
          <>
            <Resizer
              direction="horizontal"
              onResize={handleGraphPaneResize}
              resizeTarget="next"
              className="resizer-split-right corpus-workspace-graph-resizer"
            />
            <div style={{ width: graphPaneWidth }} className="corpus-graph-surface min-h-0 shrink-0 border-l border-ide-border/55">
              <div className="relative flex h-full min-h-0 flex-col overflow-hidden bg-transparent">
                <div className="flex items-center justify-between border-b border-ide-border/35 px-3 py-2.5">
                  <div className="flex items-center gap-2 text-[11px] font-semibold uppercase tracking-[0.16em]">
                    <Network size={12} />
                    Graph view
                  </div>
                  <span className="text-[11px]">Relations</span>
                </div>
                <div className="relative flex-1 min-h-0">
                  <CorpusGraphView
                    processorId={processorId}
                    onNodeSelect={(id: string) => selectImprint({ id })}
                    className="absolute inset-0"
                  />
                </div>
              </div>
            </div>
          </>
        ) : null}
      </div>
    )
  }

  const renderGraphTab = () => (
    <div className="corpus-graph-stage relative h-full flex-1">
      <CorpusGraphView
        processorId={processorId}
        onNodeSelect={(id: string) => selectImprint({ id })}
        className="absolute inset-0"
      />
    </div>
  )

  const renderSettingsTab = () => (
    <div className="corpus-settings-surface flex-1 overflow-y-auto p-4 sm:p-6">
      <EmbeddingSettingsPanel processorId={processorId} />
    </div>
  )

  const renderReadinessNotice = () => {
    if (loadError) {
      return (
        <div
          className="flex items-center justify-between gap-3 border-b border-[color:var(--status-danger-border)] bg-[color:var(--status-danger-surface)] px-4 py-2 text-xs text-[color:var(--status-danger-text)]"
          role="status"
          aria-live="polite"
        >
          <span>Corpus data could not refresh. You can keep using this workspace.</span>
          <button
            type="button"
            onClick={() => {
              fetchNeuralImprints(processorId)
              fetchCorpusEdges(processorId)
            }}
            className="shrink-0 rounded-lg border border-[color:var(--status-danger-border)] bg-[color:var(--status-danger-surface)] px-2 py-1 font-medium text-[color:var(--status-danger-text)] transition-colors hover:bg-[color:var(--status-danger-surface-hover)]"
          >
            Retry data
          </button>
        </div>
      )
    }

    if (!isLoading || imprints.length > 0) return null

    return (
      <div
        className="flex items-center gap-2 border-b border-[color:var(--status-info-border)] bg-[color:var(--status-info-surface)] px-4 py-2 text-xs text-[color:var(--status-info-text-muted)]"
        role="status"
        aria-live="polite"
      >
        <Loader2 size={13} className="animate-spin text-[color:var(--status-info-text)]" />
        <span>Updating corpus data. New document and folder actions remain available.</span>
      </div>
    )
  }

  const renderContent = () => {
    const allowLoadingBypass = loadingBypassProcessorId === processorId && isLoading && imprints.length === 0 && !loadError
    const showBlockingInitialLoader = isLoading && imprints.length === 0 && !allowLoadingBypass && !loadError
    if (showBlockingInitialLoader) {
      return (
        <div className="flex-1 flex items-center justify-center text-ide-muted">
          <Loader2 className="mr-2 animate-spin" size={18} />
          Loading corpus data...
        </div>
      )
    }

    if (isCompactLayout) {
      return (
        <div className="flex min-h-0 flex-1 flex-col">
          {renderReadinessNotice()}
          <div
            data-testid="corpus-compact-library-pane"
            className={clsx(
              'min-h-0 flex-1 flex-col',
              activeTab === 'workspace' ? 'flex' : 'hidden',
            )}
            hidden={activeTab !== 'workspace'}
            aria-hidden={activeTab !== 'workspace'}
          >
            {renderWorkspaceTree()}
          </div>
          <div
            data-testid="corpus-compact-editor-pane"
            className={clsx(
              'min-h-0 flex-1 flex-col',
              activeTab === 'editor' ? 'flex' : 'hidden',
            )}
            hidden={activeTab !== 'editor'}
            aria-hidden={activeTab !== 'editor'}
          >
            {renderEditorSurface()}
          </div>
          {activeTab === 'graph' ? renderGraphTab() : null}
          {activeTab === 'settings' ? renderSettingsTab() : null}
        </div>
      )
    }

    const content = activeTab === 'graph'
      ? renderGraphTab()
      : activeTab === 'settings'
        ? renderSettingsTab()
        : renderWorkspaceTab()

    return (
      <div className="flex min-h-0 flex-1 flex-col">
        {renderReadinessNotice()}
        {content}
      </div>
    )
  }

  const displayedTab = !isCompactLayout && activeTab === 'editor' ? 'workspace' : activeTab

  return (
    <div
      ref={workspaceRootRef}
      className="corpus-viewport-shell corpus-viewport-shell--workspace relative flex h-full flex-col text-ide-text"
      data-viewport-drop-owner="corpus"
      data-testid="corpus-drop-surface"
      onDragEnterCapture={handleDragEnter}
      onDragLeaveCapture={handleDragLeave}
      onDragOverCapture={handleDragOver}
      onDropCapture={handleDrop}
      onDragEnter={handleDragEnter}
      onDragLeave={handleDragLeave}
      onDragOver={handleDragOver}
      onDrop={handleDrop}
    >
      <div className={clsx('corpus-toolbar-shell border-b', isCompactLayout ? 'px-2.5 py-2' : 'px-4 py-2')}>
        <div className={clsx('flex', isCompactLayout ? 'flex-col gap-2' : 'items-center justify-between gap-3')}>
          <div className={clsx('flex min-w-0 items-center', isCompactLayout ? 'gap-2' : 'gap-3')}>
            <button
              onClick={onBack}
              aria-label="Back"
              title="Back"
              className={clsx(
                'inline-flex shrink-0 items-center justify-center rounded-lg text-ide-muted transition-colors hover:text-ide-text',
                isCompactLayout ? 'h-8 w-8' : 'h-8 px-2 text-xs',
              )}
            >
              <ChevronLeft size={16} />
              {!isCompactLayout ? <span className="ml-1">Back</span> : null}
            </button>
            {!isCompactLayout ? <div className="corpus-toolbar-divider h-4 w-px shrink-0" /> : null}
            <div className="min-w-0">
              <div className="truncate text-sm font-semibold text-ide-text">{corpusName || 'Corpus Workspace'}</div>
            </div>
          </div>

          <div className={clsx('flex items-center gap-2', isCompactLayout ? 'w-full' : 'shrink-0')}>
            {!isCompactLayout ? (
              <div className="corpus-workspace-pane-controls flex items-center gap-1" aria-label="Workspace panes">
                <button
                  type="button"
                  onClick={() => setShowFileTree((prev) => !prev)}
                  className={clsx(
                    'corpus-workspace-pane-toggle inline-flex h-8 w-8 items-center justify-center rounded-md transition-colors',
                    showFileTree
                      ? 'text-ide-accent'
                      : 'text-ide-muted hover:text-ide-text'
                  )}
                  title="Toggle file tree"
                  aria-label="Toggle file tree"
                  aria-pressed={showFileTree}
                  data-active={showFileTree ? 'true' : 'false'}
                >
                  <FolderTree size={13} />
                </button>
                <button
                  type="button"
                  onClick={() => setShowGraphView((prev) => !prev)}
                  className={clsx(
                    'corpus-workspace-pane-toggle inline-flex h-8 w-8 items-center justify-center rounded-md transition-colors',
                    showGraphView
                      ? 'text-ide-accent'
                      : 'text-ide-muted hover:text-ide-text'
                  )}
                  title="Toggle graph sidebar"
                  aria-label="Toggle graph sidebar"
                  aria-pressed={showGraphView}
                  data-active={showGraphView ? 'true' : 'false'}
                >
                  <Network size={13} />
                </button>
              </div>
            ) : null}

            <div className={clsx('corpus-workspace-nav flex', isCompactLayout && 'w-full')} aria-label="Corpus workspace views">
              <TabButton
                id="workspace"
                icon={FolderTree}
                active={displayedTab}
                setActive={setActiveTab}
                title={isCompactLayout ? 'Library' : 'Workspace'}
                compact={isCompactLayout}
              />
              {isCompactLayout ? (
                <TabButton
                  id="editor"
                  icon={FileText}
                  active={displayedTab}
                  setActive={setActiveTab}
                  title="Editor"
                  compact={true}
                  disabled={!selectedImprint}
                />
              ) : null}
              <TabButton
                id="graph"
                icon={Network}
                active={displayedTab}
                setActive={setActiveTab}
                title="Graph"
                compact={isCompactLayout}
              />
              <TabButton
                id="settings"
                icon={Settings}
                active={displayedTab}
                setActive={setActiveTab}
                title="Settings"
                compact={isCompactLayout}
              />
            </div>
          </div>
        </div>
      </div>

      {renderContent()}

              <ExpandedEditorModal
        open={Boolean(selectedImprint && expandedEditorMode)}
        onClose={closeExpandedEditor}
        title={editorTitle}
        subtitle={selectedImprintSubtitle}
        closeLabel="Close focus editor"
        trapFocus
        className="corpus-focus-scope--portal !max-w-[1280px] w-[min(98vw,1280px)] h-[min(92vh,980px)]"
        bodyClassName="!p-0"
        headerActions={selectedImprint ? (
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={toggleAutosave}
              disabled={isMutating}
              className={clsx(
                'inline-flex h-8 items-center gap-1 rounded-full border px-2.5 text-[11px] font-medium transition-colors',
                saveStatusToneClass,
                !isMutating && 'cursor-pointer hover:border-ide-accent/35 hover:text-ide-text',
                'disabled:cursor-default disabled:opacity-80',
              )}
              title={saveStatusTitle}
              aria-pressed={autosaveEnabled}
              aria-label="Toggle autosave"
            >
              {isMutating ? <Loader2 size={12} className="animate-spin" /> : <Check size={12} />}
              {saveStatusLabel}
            </button>
            <button
              type="button"
              onClick={() => setExpandedEditorMode('preview')}
              className={clsx(
                'inline-flex items-center justify-center gap-1.5 rounded-lg border border-ide-border px-3 py-1.5 text-xs font-medium text-ide-muted transition-colors hover:border-ide-accent/35 hover:text-ide-text',
                expandedEditorMode === 'preview' && activeActionClass,
              )}
              aria-label="Read focus"
            >
              <Eye size={13} />
              Read
            </button>
            <button
              type="button"
              onClick={() => setExpandedEditorMode('edit')}
              className={clsx(
                'inline-flex items-center justify-center gap-1.5 rounded-lg border border-ide-border px-3 py-1.5 text-xs font-medium text-ide-muted transition-colors hover:border-ide-accent/35 hover:text-ide-text',
                expandedEditorMode === 'edit' && activeActionClass,
              )}
              aria-label="Edit focus"
            >
              <Edit3 size={13} />
              Edit
            </button>
            {showSaveAction ? (
              <button
                type="button"
                onClick={handleSave}
                disabled={!hasUnsavedChanges || isMutating}
                className={clsx(
                  'inline-flex items-center justify-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs font-medium transition-colors',
                  hasUnsavedChanges && !isMutating
                    ? 'border-ide-accent/35 text-ide-accent hover:border-ide-accent/45'
                    : 'border-ide-border text-ide-muted',
                  (!hasUnsavedChanges || isMutating) && 'cursor-not-allowed opacity-60',
                )}
                title={hasUnsavedChanges ? `Save changes (${saveShortcutLabel})` : 'Already saved'}
                aria-label="Save changes"
              >
                {isMutating ? <Loader2 size={13} className="animate-spin" /> : <Save size={13} />}
                Save
              </button>
            ) : null}
          </div>
        ) : null}
      >
        <div className="corpus-modal-editor flex h-full min-h-0 flex-col">
          <MarkdownStudio
                  editorEngine="document"
                  documentId={`${processorId}:${selectedImprintId}`}
            value={draftContent}
            onChange={setDraftContent}
            documents={autocompleteDocuments}
            tags={tagSuggestions}
            placeholder="Write in markdown. Use [[Document]] and #tags."
            onLinkClick={handleWikiLinkClick}
            initialMode={expandedEditorMode === 'preview' ? 'preview' : 'edit'}
            allowPreviewQuickEdit={expandedEditorMode === 'preview'}
            onCompactPreviewBlankTap={() => setExpandedEditorMode('edit')}
            allowCompactPreviewBlankTapToEdit={expandedEditorMode === 'preview'}
            autoFocusOnMount={expandedEditorMode === 'edit'}
            compactModeBehavior="edit-preview-only"
            surfaceVariant="embedded"
            allowCustomProfileManager={false}
            className="h-full min-h-0 w-full"
            minHeight={560}
          />
        </div>
      </ExpandedEditorModal>

      {isDraggingFiles ? (
        <div className="pointer-events-none absolute inset-0 z-30 flex items-center justify-center">
          <div className="corpus-drop-overlay absolute inset-0" />
          <div className="corpus-drop-panel relative flex flex-col items-center gap-3 rounded-2xl border px-6 py-5 shadow-none">
            <div className="flex h-12 w-12 items-center justify-center rounded-2xl text-ide-accent">
              <Upload size={22} />
            </div>
            <div className="text-center">
              <div className="text-sm font-semibold text-ide-text">Drop files or folders to import</div>
              <div className="mt-1 text-xs text-ide-muted">
                Import directly into this corpus instead of opening a new viewport
              </div>
            </div>
          </div>
        </div>
      ) : null}
    </div>
  )
})

CorpusWorkspace.displayName = 'CorpusWorkspace'

interface TabButtonProps {
  id: TabType
  icon: ComponentType<{ size?: number }>
  active: TabType
  setActive: (tab: TabType) => void
  title: string
  compact?: boolean
  disabled?: boolean
}

function TabButton({ id, icon: Icon, active, setActive, title, compact = false, disabled = false }: TabButtonProps) {
  return (
    <button
      type="button"
      onClick={() => {
        if (!disabled) setActive(id)
      }}
      disabled={disabled}
      className={clsx(
        'corpus-workspace-tab rounded-lg border border-transparent transition-all',
        compact
          ? 'flex h-9 flex-1 items-center justify-center gap-1 px-2.5 text-xs font-medium'
          : 'inline-flex h-8 items-center gap-1.5 px-2.5 text-xs font-medium',
        active === id
          ? 'text-ide-accent'
          : 'text-ide-muted hover:text-ide-text',
        disabled && 'cursor-not-allowed opacity-40',
      )}
      title={title}
      aria-label={title}
      aria-pressed={active === id}
      data-active={active === id ? 'true' : 'false'}
    >
      <Icon size={14} />
      <span>{title}</span>
    </button>
  )
}
