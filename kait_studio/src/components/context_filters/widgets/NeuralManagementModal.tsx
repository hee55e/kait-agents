import { useState, useEffect, useCallback, useMemo, type ChangeEvent, type FormEvent, type DragEvent } from 'react'
import {
  X, Plus, Search, Brain, BookOpen, MessageSquare,
  Power, Trash2, Edit3, ChevronDown, Upload, FileText,
  Network, List, Link2, FolderTree, Save,
  PanelLeftClose, Maximize2, Minimize2,
  Settings, Loader2, AlertCircle
} from 'lucide-react'
import clsx from 'clsx'
import useNeuralStore, { RELATION_TYPES, selectNeuralProcessorState } from '../../../stores/neuralStore'
import { useTranslation } from '../../../locales'
import CorpusGraphView from './CorpusGraphView'
import CorpusFileTree from './CorpusFileTree'
import MarkdownStudio from '../../common/MarkdownStudio'
import EmbeddingSettingsPanel from './EmbeddingSettingsPanel'
import CorpusMarkdownPreview from './CorpusMarkdownPreview'
import { useOverlayDismissGuard } from '../../ui/useOverlayDismissGuard'
import { collectDataTransferFiles, type ProjectFile } from '../../../utils/projectDetector'
import type { CorpusContextProjection } from '../../../api/conversationCorpus.contract'
import { normalizeCorpusContextProjection } from '../../../utils/corpusProjection'

function normalizeCorpusPath(rawPath: unknown): string | undefined {
  if (typeof rawPath !== 'string') return undefined
  const trimmed = rawPath.trim().replace(/\\/g, '/')
  if (!trimmed) return undefined
  const withLeadingSlash = trimmed.startsWith('/') ? trimmed : `/${trimmed}`
  const normalized = withLeadingSlash.replace(/\/+/g, '/')
  return normalized === '/' ? undefined : normalized.replace(/\/$/, '')
}

function inferCorpusKindFromPath(path: string | undefined, fallbackType?: string): 'module' | 'memory' {
  const normalized = normalizeCorpusPath(path)
  if (normalized?.startsWith('/memory') || fallbackType === 'memory') return 'memory'
  return 'module'
}

function extractPathFromMetadata(imprint: NeuralImprint): string | undefined {
  const metadata = imprint.imprint_metadata
  if (!metadata || typeof metadata !== 'object') return undefined
  const directPath = normalizeCorpusPath(metadata.path ?? metadata.vfs_path)
  if (directPath) return directPath
  const folder = normalizeCorpusPath(metadata.folder)
  const name = typeof imprint.name === 'string' ? imprint.name.trim() : ''
  if (folder && name) return normalizeCorpusPath(`${folder}/${name}`)
  return undefined
}

/** Neural imprint data structure */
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
  created_at?: string
  imprint_metadata?: {
    path?: string
    vfs_path?: string
    folder?: string
    original_filename?: string
    size_bytes?: number
    [key: string]: unknown
  }
}

/** Corpus edge data structure */
interface CorpusEdge {
  edge_id: string
  source_id: string
  target_id: string
  relation_type?: string
  weight?: number
  is_directed?: boolean
}

/** Tree node structure */
interface TreeNode {
  id: string
  name: string
  nodeType: string
  isOn?: boolean
  contextProjection?: CorpusContextProjection
  path?: string
  imprintType?: string
  embedEnabled?: boolean
  embedInherited?: boolean
  embeddingStatus?: string
}

/** Relation type config */
interface RelationTypeConfig {
  label: string
  color: string
  icon: string
}

/** Tab type */
type TabType = 'obsidian' | 'list' | 'graph' | 'relations' | 'settings'

/** Filter type */
type FilterType = 'all' | 'module' | 'memory'

/** Sort type */
type SortType = 'created' | 'name' | 'type'

/** Component props */
interface NeuralManagementModalProps {
  isOpen: boolean
  onClose: () => void
  processorId?: string
}

/** Neural imprint card props */
interface NeuralImprintCardProps {
  imprint: NeuralImprint
  isPending?: boolean
  onToggle: () => void
  onEdit: () => void
  onDelete: () => void
}

/** Neural edit modal props */
interface NeuralEditModalProps {
  isOpen: boolean
  onClose: () => void
  processorId?: string
  imprint?: NeuralImprint | null
}

/** Relations panel props */
interface RelationsPanelProps {
  processorId?: string
  imprints: NeuralImprint[]
  edges: CorpusEdge[]
  onCreateEdge: () => void
  onDeleteEdge: (edgeId: string) => void
}

/** Edge create modal props */
interface EdgeCreateModalProps {
  isOpen: boolean
  onClose: () => void
  processorId?: string
  imprints: NeuralImprint[]
  selectedNode?: string | null
}

/**
 * NeuralManagementModal - 옵시디언 스타일 신경(기억/지식) 관리 모달
 *
 * 레이아웃:
 * - 왼쪽: 파일 트리 (폴더/Tags 네비게이션)
 * - 중앙: 옵시디언 스타일 에디터 ([[링크]], #Tags 자동완성)
 * - 오른쪽: 그래프 뷰 (Select적)
 *
 * 자동 관계 추출:
 * - [[문서이름]] → references 엣지
 * - #Tags → tagged_with 엣지
 * - 폴더 구조 → part_of 엣지
 */
function NeuralManagementModal({ isOpen, onClose, processorId }: NeuralManagementModalProps) {
  const { t } = useTranslation()
  const {
    neuralImprints,
    isLoading,
    isMutating,
    pendingIds,
    error,
    corpusEdges,
    fetchNeuralImprints,
    fetchCorpusEdges,
    createNeuralImprint,
    updateNeuralImprint,
    deleteNeuralImprint,
    bulkDeleteNeuralImprints,
    bulkMoveNeuralImprints,
    importDroppedProjectFiles,
    createCorpusEdge,
    deleteCorpusEdge,
    clearError
  } = useNeuralStore((state: any) => {
    const scoped = selectNeuralProcessorState(state, processorId)
    return {
      neuralImprints: scoped.neuralImprints,
      isLoading: scoped.isLoading,
      isMutating: scoped.isMutating,
      pendingIds: scoped.pendingIds,
      error: scoped.error,
      corpusEdges: scoped.corpusEdges,
      fetchNeuralImprints: state.fetchNeuralImprints,
      fetchCorpusEdges: state.fetchCorpusEdges,
      createNeuralImprint: state.createNeuralImprint,
      updateNeuralImprint: state.updateNeuralImprint,
      deleteNeuralImprint: state.deleteNeuralImprint,
      bulkDeleteNeuralImprints: state.bulkDeleteNeuralImprints,
      bulkMoveNeuralImprints: state.bulkMoveNeuralImprints,
      importDroppedProjectFiles: state.importDroppedProjectFiles,
      createCorpusEdge: state.createCorpusEdge,
      deleteCorpusEdge: state.deleteCorpusEdge,
      clearError: state.clearError,
    }
  }) as any

  // 레이아웃 상태
  const [showFileTree, setShowFileTree] = useState(true)
  const [showGraphView, setShowGraphView] = useState(false)
  const [isFullscreen, setIsFullscreen] = useState(false)

  // 현재 Select/Edit 중인 문서
  const [selectedImprint, setSelectedImprint] = useState<NeuralImprint | null>(null)
  const [editContent, setEditContent] = useState('')
  const [editName, setEditName] = useState('')
  const [editType, setEditType] = useState('module')
  const [editProjection, setEditProjection] = useState<CorpusContextProjection>('content')
  const [hasUnsavedChanges, setHasUnsavedChanges] = useState(false)

  // 기존 호환성 상태
  const [activeTab, setActiveTab] = useState<TabType>('obsidian')
  const [searchQuery, setSearchQuery] = useState('')
  const [filterType, setFilterType] = useState<FilterType>('all')
  const [sortBy, setSortBy] = useState<SortType>('created')
  const [isCreateOpen, setIsCreateOpen] = useState(false)
  const [editingImprint, setEditingImprint] = useState<NeuralImprint | null>(null)
  const [isDragging, setIsDragging] = useState(false)
  const [isEdgeCreateOpen, setIsEdgeCreateOpen] = useState(false)
  const [selectedNodeForEdge, setSelectedNodeForEdge] = useState<string | null>(null)

  // 모달 열릴 때 데이터 로드
  useEffect(() => {
    if (isOpen && processorId) {
      fetchNeuralImprints(processorId)
      fetchCorpusEdges(processorId)
    }
  }, [isOpen, processorId, fetchNeuralImprints, fetchCorpusEdges])

  // 에러 자동 클리어
  useEffect(() => {
    if (error) {
      const timer = setTimeout(clearError, 5000)
      return () => clearTimeout(timer)
    }
    return undefined
  }, [error, clearError])

  // 필터링 및 정렬된 목록
  const filteredImprints = useCallback((): NeuralImprint[] => {
    let result = [...neuralImprints]

    // Search 필터
    if (searchQuery) {
      const query = searchQuery.toLowerCase()
      result = result.filter(
        (i) =>
          i.name?.toLowerCase().includes(query) ||
          i.content?.toLowerCase().includes(query)
      )
    }

    // 타입 필터
    if (filterType !== 'all') {
      result = result.filter((i) => i.imprint_type === filterType)
    }

    // 정렬
    result.sort((a, b) => {
      switch (sortBy) {
        case 'name':
          return (a.name || '').localeCompare(b.name || '')
        case 'type':
          return (a.imprint_type || '').localeCompare(b.imprint_type || '')
        case 'created':
        default:
          return new Date(b.created_at || 0).getTime() - new Date(a.created_at || 0).getTime()
      }
    })

    return result
  }, [neuralImprints, searchQuery, filterType, sortBy])

  // 토글 핸들러
  const handleToggle = async (imprintId: string) => {
    if (!processorId) return
    const imprint = neuralImprints.find((item: NeuralImprint) => item.imprint_id === imprintId)
    if (!imprint) return
    const currentProjection = normalizeCorpusContextProjection(imprint.context_projection, imprint.is_on)
    const nextProjection: CorpusContextProjection = currentProjection === 'content' ? 'index' : 'content'
    try {
      await updateNeuralImprint(processorId, imprintId, { context_projection: nextProjection })
    } catch {
      // 에러는 스토어에서 처리됨
    }
  }

  // Delete 핸들러
  const handleDelete = async (imprintId: string) => {
    if (!processorId) return
    if (!confirm('Delete neural entry?')) return
    try {
      await deleteNeuralImprint(processorId, imprintId)
    } catch {
      // 에러는 스토어에서 처리됨
    }
  }

  // 드래그앤드롭 핸들러
  const handleDragOver = (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault()
    e.stopPropagation()
    setIsDragging(true)
  }

  const handleDragLeave = (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault()
    e.stopPropagation()
    setIsDragging(false)
  }

  const handleDrop = async (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault()
    e.stopPropagation()
    setIsDragging(false)

    if (!processorId) return

    const projectFiles = await collectDataTransferFiles(e.dataTransfer)
    if (projectFiles.length === 0) return

    try {
      await importDroppedProjectFiles(processorId, projectFiles)
    } catch {
      // 에러는 스토어에서 처리됨
    }
  }

  // ==========================================
  // 옵시디언 모드 핸들러
  // ==========================================

  // 문서 Select 핸들러
  const handleSelectImprint = useCallback((node: { id: string }) => {
    // Save되지 않은 변경사항 Confirm
    if (hasUnsavedChanges && selectedImprint) {
      if (!confirm('You have unsaved changes. Do you want to continue?')) {
        return
      }
    }

    const imprint = neuralImprints.find((i: any) => i.imprint_id === node.id)
    if (imprint) {
      setSelectedImprint(imprint)
      setEditName(imprint.name || '')
      setEditContent(imprint.content || '')
      setEditType(imprint.imprint_type || 'module')
      setEditProjection(normalizeCorpusContextProjection(imprint.context_projection, imprint.is_on))
      setHasUnsavedChanges(false)
    }
  }, [neuralImprints, hasUnsavedChanges, selectedImprint])

  // 문서 내용 변경 핸들러
  const handleContentChange = useCallback((newContent: string) => {
    setEditContent(newContent)
    setHasUnsavedChanges(true)
  }, [])

  // 문서 Save 핸들러
  const handleSaveImprint = useCallback(async () => {
    if (!selectedImprint || !editName.trim() || !processorId) return

    try {
      await updateNeuralImprint(processorId, selectedImprint.imprint_id, {
        name: editName.trim(),
        content: editContent,
        imprint_type: editType,
        context_projection: editProjection
      })
      setHasUnsavedChanges(false)
      // 로컬 상태 업데이트
      setSelectedImprint(prev => prev ? ({
        ...prev,
        name: editName.trim(),
        content: editContent,
        imprint_type: editType,
        context_projection: editProjection,
      }) : null)
    } catch {
      // 에러는 스토어에서 처리됨
    }
  }, [processorId, selectedImprint, editName, editContent, editType, editProjection, updateNeuralImprint])

  // 새 문서/Create folder 핸들러
  const handleCreateNode = useCallback(async (options: { parentId?: string; nodeType?: string; name?: string } = {}) => {
    if (!processorId) return
    const { parentId, nodeType = 'concept', name = 'New document' } = options
    const parentImprint = parentId ? neuralImprints.find((item: NeuralImprint) => item.imprint_id === parentId) : null
    const parentPath = parentImprint ? extractPathFromMetadata(parentImprint) : undefined
    const imprintType = inferCorpusKindFromPath(parentPath, parentImprint?.imprint_type)

    try {
      const newImprint = await createNeuralImprint(processorId, {
        name,
        content: '',
        imprint_type: imprintType,
        node_type: nodeType,
        context_projection: nodeType === 'folder' ? 'index' : 'content'
      }, parentId)

      // 새로 Create된 문서 Select
      if (newImprint) {
        setSelectedImprint(newImprint)
        setEditName(newImprint.name || '')
        setEditContent('')
        setEditType(newImprint.imprint_type || 'module')
        setEditProjection(normalizeCorpusContextProjection(newImprint.context_projection, newImprint.is_on))
        setHasUnsavedChanges(false)
      }
    } catch {
      // 에러는 스토어에서 처리됨
    }
  }, [processorId, createNeuralImprint, neuralImprints])

  // 문서 이름 변경 핸들러
  const handleRenameImprint = useCallback(async (imprintId: string, newName: string) => {
    if (!processorId) return
    try {
      await updateNeuralImprint(processorId, imprintId, { name: newName })
    } catch {
      // 에러는 스토어에서 처리됨
    }
  }, [processorId, updateNeuralImprint])

  // 문서 Delete 핸들러 (트리용)
  const handleDeleteFromTree = useCallback(async (imprintId: string) => {
    if (!processorId) return
    if (!confirm('Delete document?')) return

    try {
      await deleteNeuralImprint(processorId, imprintId)
      // 현재 Select된 문서가 Delete되면 Clear selection
      if (selectedImprint?.imprint_id === imprintId) {
        setSelectedImprint(null)
        setEditContent('')
        setEditName('')
      }
    } catch {
      // 에러는 스토어에서 처리됨
    }
  }, [processorId, deleteNeuralImprint, selectedImprint])

  // 일괄 Delete 핸들러 (트리용)
  const handleBatchDeleteFromTree = useCallback(async (imprintIds: string[]) => {
    if (!processorId || imprintIds.length === 0) return

    try {
      await bulkDeleteNeuralImprints(processorId, imprintIds)
      // 현재 Select된 문서가 Delete되면 Clear selection
      if (selectedImprint && imprintIds.includes(selectedImprint.imprint_id)) {
        setSelectedImprint(null)
        setEditContent('')
        setEditName('')
      }
    } catch {
      // 에러는 스토어에서 처리됨
    }
  }, [processorId, bulkDeleteNeuralImprints, selectedImprint])

  // 문서 이동 핸들러 (드래그 앤 드롭)
  const handleSetProjection = useCallback(async (imprintId: string, projection: CorpusContextProjection) => {
    if (!processorId) return
    try {
      await updateNeuralImprint(processorId, imprintId, {
        context_projection: projection,
      })
      if (selectedImprint?.imprint_id === imprintId) {
        setEditProjection(projection)
        setSelectedImprint(prev => prev ? ({
          ...prev,
          context_projection: projection
        }) : null)
      }
    } catch {
      // 에러는 스토어에서 처리됨
    }
  }, [processorId, selectedImprint, updateNeuralImprint])

  const handleMoveImprint = useCallback(async (sourceId: string, targetId: string | null) => {
    if (!processorId) return
    try {
      await bulkMoveNeuralImprints(processorId, [sourceId], targetId)
    } catch {
      // 에러는 스토어에서 처리됨
    }
  }, [processorId, bulkMoveNeuralImprints])

  // 선택된 항목의 명시적 context projection을 일괄 변경한다.
  const handleBatchSetProjection = useCallback(async (
    selectedIds: string[],
    projection: CorpusContextProjection,
  ) => {
    if (!selectedIds || selectedIds.length === 0 || !processorId) return

    const confirmMsg = `Set ${selectedIds.length} selected items to ${projection} projection?`
    if (!confirm(confirmMsg)) return

    try {
      await Promise.allSettled(
        selectedIds.map((imprintId) =>
          updateNeuralImprint(processorId, imprintId, { context_projection: projection })
        )
      )
    } catch {
      // 에러는 스토어에서 처리됨
    }
  }, [processorId, updateNeuralImprint])

  // 위키링크 클릭 핸들러 (에디터에서 [[링크]] 클릭 시)
  const handleLinkClick = useCallback((docName: string) => {
    const imprint = neuralImprints.find(
      (i: any) => i.name?.toLowerCase() === docName.toLowerCase()
    )
    if (imprint) {
      handleSelectImprint({ id: imprint.imprint_id })
    } else {
      // 문서가 없으면 Create 제안
      if (confirm(t('corpus.neuralManagementModal.confirmCreateMissingDocument', { docName }))) {
        handleCreateNode({ name: docName })
      }
    }
  }, [neuralImprints, handleSelectImprint, handleCreateNode, t])

  // Tags 클릭 핸들러 (에디터에서 #Tags 클릭 시)
  const handleTagClick = useCallback((tagName: string) => {
    // Tags 노드 찾기
    const tagNode = neuralImprints.find(
      (i: any) => i.node_type === 'tag' && i.name === `#${tagName}`
    )
    if (tagNode) {
      handleSelectImprint({ id: tagNode.imprint_id })
    }
  }, [neuralImprints, handleSelectImprint])

  // 그래프에서 노드 Select 핸들러
  const handleGraphNodeSelect = useCallback((nodeId: string) => {
    const imprint = neuralImprints.find((i: any) => i.imprint_id === nodeId)
    if (imprint) {
      handleSelectImprint({ id: imprint.imprint_id })
    }
  }, [neuralImprints, handleSelectImprint])

  // 트리 데이터 변환 (neuralImprints → 트리 노드)
  // Tags 노드(node_type='tag')는 트리 뷰에서 제외 (그래프 시각화용으로만 사용)
  const treeNodes = useMemo((): TreeNode[] => {
    return neuralImprints
      .filter((imprint: any) => imprint.node_type !== 'tag')
      .map((imprint: any) => ({
        id: imprint.imprint_id,
        name: imprint.name || 'Untitled',
        nodeType: imprint.node_type || (imprint.imprint_type === 'module' ? 'concept' : 'memory'),
        path: extractPathFromMetadata(imprint),
        isOn: imprint.is_on,
        contextProjection: normalizeCorpusContextProjection(imprint.context_projection, imprint.is_on),
        imprintType: imprint.imprint_type,
        embedEnabled: imprint.embed_enabled ?? true,
        embedInherited: imprint.embed_inherited ?? true,
        embeddingStatus: imprint.embedding_status || 'raw'
      }))
  }, [neuralImprints])

  // 자동완성용 문서 목록
  const documentSuggestions = useMemo(() => {
    return neuralImprints
      .filter((i: any) => i.node_type !== 'tag')
      .map((i: any) => ({ name: i.name || '' }))
      .filter((doc: any) => Boolean(doc.name))
  }, [neuralImprints])

  // 자동완성용 Tags 목록
  const tagSuggestions = useMemo((): string[] => {
    return neuralImprints
      .filter((i: any) => i.node_type === 'tag')
      .map((i: any) => i.name?.replace('#', ''))
      .filter((doc: any) => Boolean(doc.name))
  }, [neuralImprints])

  const overlayDismiss = useOverlayDismissGuard(onClose)
  if (!isOpen) return null

  const displayedImprints = filteredImprints()
  const moduleCount = neuralImprints.filter((i: any) => i.imprint_type === 'module').length
  const memoryCount = neuralImprints.filter((i: any) => i.imprint_type === 'memory').length

  return (
    <div
      className="fixed inset-0 z-portal flex items-center justify-center"
      onPointerDownCapture={overlayDismiss.onRootPointerDownCapture}
    >
      {/* 배경 오버레이 */}
      <div
        className="absolute inset-0 bg-black/70"
        onPointerDown={overlayDismiss.onOverlayPointerDown}
        onClick={overlayDismiss.onOverlayClick}
      />

      {/* 모달 */}
      <div
        className={clsx(
          'relative bg-ide-bg border border-ide-border rounded-xl flex flex-col overflow-hidden transition-all duration-300',
          activeTab === 'obsidian' || isFullscreen
            ? 'w-[95vw] h-[90vh] max-w-[1600px]'
            : 'w-[95vw] sm:w-[90vw] md:w-[85vw] lg:w-[800px] h-[85vh] sm:h-[80vh] md:h-[75vh] lg:h-[600px] max-w-[800px]'
        )}
        onDragOver={handleDragOver}
        onDragLeave={handleDragLeave}
        onDrop={handleDrop}
      >
        {/* 헤더 */}
        <div className="flex items-center justify-between px-5 py-4 border-b border-ide-border">
          <div className="flex items-center gap-3">
            <div className="p-2 bg-purple-500/20 rounded-lg">
              <Brain size={20} className="text-purple-400" />
            </div>
            <div>
              <h2 className="text-base font-semibold text-ide-text">Neural management</h2>
              <p className="text-2xs text-ide-muted mt-0.5">
                Long-term memory and knowledge graph for this processor</p>
            </div>
          </div>
          <div className="flex items-center gap-2">
            {/* 옵시디언 모드 레이아웃 컨트롤 */}
            {activeTab === 'obsidian' && (
              <>
                <button
                  onClick={() => setShowFileTree(!showFileTree)}
                  className={clsx(
                    'p-2 rounded-lg transition-colors',
                    showFileTree
                      ? 'text-ide-accent'
                      : 'text-ide-muted'
                  )}
                  title="Toggle file tree"
                >
                  <PanelLeftClose size={16} />
                </button>
                <button
                  onClick={() => setShowGraphView(!showGraphView)}
                  className={clsx(
                    'p-2 rounded-lg transition-colors',
                    showGraphView
                      ? 'text-ide-accent'
                      : 'text-ide-muted'
                  )}
                  title="Toggle graph view"
                >
                  <Network size={16} />
                </button>
                <div className="w-px h-6 bg-ide-border" />
              </>
            )}
            {/* 풀스크린 토글 */}
            <button
              onClick={() => setIsFullscreen(!isFullscreen)}
              className="p-2 rounded-lg transition-colors"
              title={isFullscreen ? 'Minimize' : 'Maximize'}
            >
              {isFullscreen ? (
                <Minimize2 size={16} className="text-ide-muted" />
              ) : (
                <Maximize2 size={16} className="text-ide-muted" />
              )}
            </button>
            <button
              onClick={onClose}
              className="p-2 rounded-lg transition-colors"
            >
              <X size={18} className="text-ide-muted" />
            </button>
          </div>
        </div>

        {/* 탭 네비게이션 */}
        <div className="flex items-center gap-1 px-5 py-2 border-b border-ide-border/50">
          <button
            onClick={() => setActiveTab('obsidian')}
            className={clsx(
              'flex items-center gap-1.5 px-3 py-1.5 text-xs rounded-lg transition-colors',
              activeTab === 'obsidian'
                ? 'bg-ide-accent text-white'
                : 'text-ide-muted hover:text-ide-text'
            )}
          >
            <FolderTree size={14} />
            Obsidian</button>
          <button
            onClick={() => setActiveTab('list')}
            className={clsx(
              'flex items-center gap-1.5 px-3 py-1.5 text-xs rounded-lg transition-colors',
              activeTab === 'list'
                ? 'bg-ide-accent text-white'
                : 'text-ide-muted hover:text-ide-text'
            )}
          >
            <List size={14} />
            List</button>
          <button
            onClick={() => setActiveTab('graph')}
            className={clsx(
              'flex items-center gap-1.5 px-3 py-1.5 text-xs rounded-lg transition-colors',
              activeTab === 'graph'
                ? 'bg-ide-accent text-white'
                : 'text-ide-muted hover:text-ide-text'
            )}
          >
            <Network size={14} />
            Graph view</button>
          <button
            onClick={() => setActiveTab('relations')}
            className={clsx(
              'flex items-center gap-1.5 px-3 py-1.5 text-xs rounded-lg transition-colors',
              activeTab === 'relations'
                ? 'bg-ide-accent text-white'
                : 'text-ide-muted hover:text-ide-text'
            )}
          >
            <Link2 size={14} />
            Relation management</button>
          <div className="w-px h-4 mx-1" />
          <button
            onClick={() => setActiveTab('settings')}
            className={clsx(
              'flex items-center gap-1.5 px-3 py-1.5 text-xs rounded-lg transition-colors',
              activeTab === 'settings'
                ? 'bg-ide-accent text-white'
                : 'text-ide-muted hover:text-ide-text'
            )}
          >
            <Settings size={14} />
            Settings
          </button>
        </div>

        {/* 툴바 (리스트 탭에서만) */}
        {activeTab === 'list' && (
          <div className="flex items-center justify-between px-5 py-3 border-b border-ide-border/50">
            {/* Search & 필터 */}
            <div className="flex items-center gap-3">
              {/* Search */}
              <div className="relative">
                <Search
                  size={14}
                  className="absolute left-3 top-1/2 -translate-y-1/2 text-ide-muted"
                />
                <input
                  type="text"
                  value={searchQuery}
                  onChange={(e: ChangeEvent<HTMLInputElement>) => setSearchQuery(e.target.value)}
                  placeholder="Search..."
                  className="w-48 pl-9 pr-3 py-1.5 text-xs bg-ide-panel border border-ide-border rounded-lg focus:outline-none focus:border-ide-accent"
                />
              </div>

              {/* 타입 필터 */}
              <div className="flex items-center gap-1 p-0.5 bg-ide-panel rounded-lg border border-ide-border/50">
                <button
                  onClick={() => setFilterType('all')}
                  className={clsx(
                    'px-2.5 py-1 text-xs rounded-md transition-colors',
                    filterType === 'all'
                      ? 'bg-ide-accent text-white'
                      : 'text-ide-muted hover:text-ide-text'
                  )}
                >
                  All ({neuralImprints.length})
                </button>
                <button
                  onClick={() => setFilterType('module')}
                  className={clsx(
                    'flex items-center gap-1.5 px-2.5 py-1 text-xs rounded-md transition-colors',
                    filterType === 'module'
                      ? 'bg-blue-500 text-white'
                      : 'text-ide-muted hover:text-ide-text'
                  )}
                >
                  <BookOpen size={12} />
                  Knowledge ({moduleCount})
                </button>
                <button
                  onClick={() => setFilterType('memory')}
                  className={clsx(
                    'flex items-center gap-1.5 px-2.5 py-1 text-xs rounded-md transition-colors',
                    filterType === 'memory'
                      ? 'bg-green-500 text-white'
                      : 'text-ide-muted hover:text-ide-text'
                  )}
                >
                  <MessageSquare size={12} />
                  Memory ({memoryCount})
                </button>
              </div>
            </div>

            {/* 정렬 & Add 버튼 */}
            <div className="flex items-center gap-2">
              <select
                value={sortBy}
                onChange={(e: ChangeEvent<HTMLSelectElement>) => setSortBy(e.target.value as SortType)}
                className="px-2 py-1.5 text-xs bg-ide-panel border border-ide-border rounded-lg focus:outline-none focus:border-ide-accent text-ide-text"
              >
                <option value="created">Created date</option>
                <option value="name">Name</option>
                <option value="type">Type</option>
              </select>
              <button
                onClick={() => setIsCreateOpen(true)}
                className="flex items-center gap-1.5 px-3 py-1.5 text-xs bg-ide-accent text-white rounded-lg transition-colors"
              >
                <Plus size={14} />
                <span>Add</span>
              </button>
            </div>
          </div>
        )}

        {/* 관계 관리 툴바 */}
        {activeTab === 'relations' && (
          <div className="flex items-center justify-between px-5 py-3 border-b border-ide-border/50">
            <div className="text-xs text-ide-muted">
              Total {corpusEdges.length} relations</div>
            <button
              onClick={() => setIsEdgeCreateOpen(true)}
              className="flex items-center gap-1.5 px-3 py-1.5 text-xs bg-ide-accent text-white rounded-lg transition-colors"
            >
              <Plus size={14} />
              <span>Add relation</span>
            </button>
          </div>
        )}

        {/* 에러 표시 */}
        {error && (
          <div className="mx-5 mt-3 p-3 bg-red-500/10 border border-red-500/30 rounded-lg flex items-center gap-2">
            <AlertCircle size={16} className="text-red-400 shrink-0" />
            <span className="text-xs text-red-300">{error}</span>
          </div>
        )}

        {/* 콘텐츠 영역 */}
        <div className="flex-1 overflow-hidden">
          {/* 옵시디언 탭 - 3 패널 레이아웃 */}
          {activeTab === 'obsidian' && (
            <div className="h-full flex bg-gradient-to-b from-ide-bg">
              {/* 왼쪽: 파일 트리 */}
              {showFileTree && (
                <div className="w-64 border-r border-ide-border flex-shrink-0">
                  <CorpusFileTree
                    nodes={treeNodes}
                    edges={corpusEdges}
                    selectedId={selectedImprint?.imprint_id}
                    onSelect={handleSelectImprint}
                    onBatchSetProjection={handleBatchSetProjection}
                    showSelection={true}
                    onDelete={handleDeleteFromTree}
                    onBatchDelete={handleBatchDeleteFromTree}
                    onRename={handleRenameImprint}
                    onCreateNode={handleCreateNode}
                    onSetProjection={handleSetProjection}
                    onMove={handleMoveImprint}
                  />
                </div>
              )}

              {/* 중앙: 에디터 영역 */}
              <div className="flex-1 flex flex-col min-w-0 bg-gradient-to-b from-ide-bg">
                {selectedImprint ? (
                  <>
                    {/* 에디터 헤더 */}
                    <div className="flex items-center justify-between px-5 py-3 border-b border-ide-border/60">
                      <div className="flex items-center gap-3 min-w-0">
                        {/* 문서 이름 Edit */}
                        <input
                          type="text"
                          value={editName}
                          onChange={(e: ChangeEvent<HTMLInputElement>) => {
                            setEditName(e.target.value)
                            setHasUnsavedChanges(true)
                          }}
                          className="text-sm font-medium bg-transparent border-none outline-none text-ide-text min-w-0"
                          placeholder="Document name"
                        />
                        {hasUnsavedChanges && (
                          <span className="text-2xs text-yellow-400 shrink-0">● Unsaved</span>
                        )}
                      </div>
                      <div className="flex items-center gap-2">
                        {/* 타입 Select */}
                        <select
                          value={editType}
                          onChange={(e: ChangeEvent<HTMLSelectElement>) => {
                            setEditType(e.target.value)
                            setHasUnsavedChanges(true)
                          }}
                          className="px-2 py-1 text-xs bg-ide-panel border border-ide-border rounded focus:outline-none focus:border-ide-accent text-ide-text"
                        >
                          <option value="module">Knowledge</option>
                          <option value="memory">Memory</option>
                        </select>
                        <select
                          value={editProjection}
                          onChange={(e: ChangeEvent<HTMLSelectElement>) => {
                            setEditProjection(normalizeCorpusContextProjection(e.target.value))
                            setHasUnsavedChanges(true)
                          }}
                          className="px-2 py-1 text-xs bg-ide-panel border border-ide-border rounded focus:outline-none focus:border-ide-accent text-ide-text"
                          aria-label="Context projection"
                          title="Default context projection"
                        >
                          <option value="content">Content</option>
                          <option value="index">Index only</option>
                          <option value="none">None / hidden</option>
                        </select>
                        {/* Save 버튼 */}
                        <button
                          onClick={handleSaveImprint}
                          disabled={!hasUnsavedChanges || isMutating}
                          className={clsx(
                            'flex items-center gap-1.5 px-3 py-1.5 text-xs rounded-lg transition-colors',
                            hasUnsavedChanges && !isMutating
                              ? 'bg-ide-accent text-white'
                              : 'bg-ide-border text-ide-muted cursor-not-allowed'
                          )}
                        >
                          {isMutating ? (
                            <Loader2 size={12} className="animate-spin" />
                          ) : (
                            <Save size={12} />
                          )}
                          Save
                        </button>
                      </div>
                    </div>
                    {/* 에디터 본문 */}
                    <div className="flex-1 overflow-auto p-4 md:p-6">
                      <div className="mx-auto max-w-4xl h-full">
                        <MarkdownStudio
                          value={editContent}
                          onChange={handleContentChange}
                          documents={documentSuggestions}
                          tags={tagSuggestions}
                          onLinkClick={handleLinkClick}
                          onTagClick={handleTagClick}
                          className="h-full border-ide-border/70"
                        />
                      </div>
                    </div>
                  </>
                ) : (
                  /* 문서 미Select 상태 */
                  <div className="flex-1 flex flex-col items-center justify-center text-center p-8">
                    <div className="p-4 rounded-full mb-4">
                      <FileText size={32} className="text-ide-muted" />
                    </div>
                    <p className="text-sm text-ide-muted mb-2">Document Please select</p>
                    <p className="text-2xs mb-4 max-w-xs">
                      Select a document from the left tree or create a new document.</p>
                    <button
                      onClick={() => handleCreateNode({ name: 'New document' })}
                      className="flex items-center gap-1.5 px-4 py-2 text-xs bg-ide-accent text-white rounded-lg transition-colors"
                    >
                      <Plus size={14} />
                      Create new document</button>
                  </div>
                )}
              </div>

              {/* 오른쪽: 그래프 뷰 (Select적) */}
              {showGraphView && (
                <div className="w-80 border-l border-ide-border flex-shrink-0">
                  <CorpusGraphView
                    processorId={processorId}
                    onNodeSelect={handleGraphNodeSelect}
                  />
                </div>
              )}
            </div>
          )}

          {/* 리스트 탭 */}
          {activeTab === 'list' && (
            <div className="h-full overflow-y-auto p-5">
              {/* 로딩 상태 */}
              {isLoading ? (
                <div className="flex items-center justify-center h-full">
                  <Loader2 size={24} className="animate-spin text-ide-accent" />
                </div>
              ) : displayedImprints.length === 0 ? (
                /* 빈 상태 */
                <div className="flex flex-col items-center justify-center h-full text-center">
                  <div className="p-4 rounded-full mb-4">
                    <Brain size={32} className="text-ide-muted" />
                  </div>
                  <p className="text-sm text-ide-muted mb-2">
                    {searchQuery || filterType !== 'all'
                      ? 'No search results found'
                      : 'No neural entries yet'}
                  </p>
                  <p className="text-2xs mb-4 max-w-xs">
                    Neural entries store long-term AI memory, including knowledge modules and memory records</p>
                  {!searchQuery && filterType === 'all' && (
                    <button
                      onClick={() => setIsCreateOpen(true)}
                      className="flex items-center gap-1.5 px-4 py-2 text-xs bg-ide-accent text-white rounded-lg transition-colors"
                    >
                      <Plus size={14} />
                      <span>Add first neural entry</span>
                    </button>
                  )}
                </div>
              ) : (
                /* 신경 목록 */
                <div className="space-y-2">
                  {displayedImprints.map((imprint) => (
                    <NeuralImprintCard
                      key={imprint.imprint_id}
                      imprint={imprint}
                      isPending={pendingIds[imprint.imprint_id]}
                      onToggle={() => handleToggle(imprint.imprint_id)}
                      onEdit={() => setEditingImprint(imprint)}
                      onDelete={() => handleDelete(imprint.imprint_id)}
                    />
                  ))}
                </div>
              )}

              {/* 드래그앤드롭 오버레이 */}
              {isDragging && (
                <div className="absolute inset-0 border-2 border-dashed border-ide-accent rounded-xl flex items-center justify-center z-10">
                  <div className="text-center">
                    <Upload size={32} className="mx-auto mb-2 text-ide-accent" />
                    <p className="text-sm text-ide-accent">Drop files here</p>
                    <p className="text-2xs text-ide-muted mt-1">
                      tekseuteu File Autoas Knowledge modyulro Add</p>
                  </div>
                </div>
              )}
            </div>
          )}

          {/* 그래프 뷰 탭 */}
          {activeTab === 'graph' && (
            <div className="h-full">
              <CorpusGraphView
                processorId={processorId}
                onNodeSelect={(nodeId) => {
                  const imprint = neuralImprints.find((i: any) => i.imprint_id === nodeId)
                  if (imprint) setEditingImprint(imprint)
                }}
              />
            </div>
          )}

          {/* 관계 관리 탭 */}
          {activeTab === 'relations' && (
            <div className="h-full overflow-y-auto p-5">
              <RelationsPanel
                processorId={processorId}
                imprints={neuralImprints}
                edges={corpusEdges}
                onCreateEdge={() => setIsEdgeCreateOpen(true)}
                onDeleteEdge={async (edgeId) => {
                  if (!processorId) return
                  if (confirm('Delete relation?')) {
                    await deleteCorpusEdge(processorId, edgeId)
                  }
                }}
              />
            </div>
          )}

          {/* Settings 탭 */}
          {activeTab === 'settings' && (
            <div className="h-full overflow-y-auto">
              <EmbeddingSettingsPanel processorId={processorId} />
            </div>
          )}
        </div>

        {/* Create/Edit 모달 */}
        {(isCreateOpen || editingImprint) && (
          <NeuralEditModal
            isOpen={true}
            onClose={() => {
              setIsCreateOpen(false)
              setEditingImprint(null)
            }}
            processorId={processorId}
            imprint={editingImprint}
          />
        )}

        {/* 엣지 Create 모달 */}
        {isEdgeCreateOpen && (
          <EdgeCreateModal
            isOpen={true}
            onClose={() => {
              setIsEdgeCreateOpen(false)
              setSelectedNodeForEdge(null)
            }}
            processorId={processorId}
            imprints={neuralImprints}
            selectedNode={selectedNodeForEdge}
          />
        )}
      </div>
    </div>
  )
}

/**
 * NeuralImprintCard - 개별 신경 카드
 */
function NeuralImprintCard({ imprint, isPending, onToggle, onEdit, onDelete }: NeuralImprintCardProps) {
  const [isExpanded, setIsExpanded] = useState(false)
  const isModule = imprint.imprint_type === 'module'
  const projection = normalizeCorpusContextProjection(imprint.context_projection, imprint.is_on)
  const isContentProjection = projection === 'content'
  const previewText = summarizeContent(imprint.content, 110)

  return (
    <div
      className={clsx(
        'border rounded-xl overflow-hidden transition-all',
        isContentProjection
          ? 'border-ide-border hover:border-ide-accent/40'
          : 'border-ide-border/50 opacity-70'
      )}
    >
      {/* 카드 헤더 */}
      <div className="flex items-center gap-3 px-4 py-3">
        {/* 타입 아이콘 */}
        <div
          className={clsx(
            'p-1.5 rounded-lg shrink-0',
            isModule ? 'bg-blue-500/20' : 'bg-green-500/20'
          )}
        >
          {isModule ? (
            <BookOpen size={14} className="text-blue-400" />
          ) : (
            <MessageSquare size={14} className="text-green-400" />
          )}
        </div>

        {/* Info */}
        <div className="flex-1 min-w-0">
          <div className="flex items-center gap-2">
            <span className="text-sm font-medium text-ide-text truncate">
              {imprint.name || 'Untitled'}
            </span>
            <span
              className={clsx(
                'px-1.5 py-0.5 text-2xs rounded',
                isModule
                  ? 'bg-blue-500/20 text-blue-300'
                  : 'bg-green-500/20 text-green-300'
              )}
            >
              {isModule ? 'Knowledge' : 'Memory'}
            </span>
            <span className="px-1.5 py-0.5 text-2xs rounded text-ide-muted">
              {projection === 'content' ? 'Content' : projection === 'index' ? 'Index' : 'None'}
            </span>
          </div>
          <p className="text-2xs text-ide-muted truncate mt-0.5">
            {previewText || 'No content'}
          </p>
        </div>

        {/* 액션 버튼 */}
        <div className="flex items-center gap-1">
          {/* 펼치기/접기 */}
          <button
            onClick={() => setIsExpanded(!isExpanded)}
            className="p-1.5 text-ide-muted hover:text-ide-text rounded transition-colors"
          >
            <ChevronDown
              size={14}
              className={clsx('transition-transform', isExpanded && 'rotate-180')}
            />
          </button>

          {/* 토글 */}
          <button
            onClick={onToggle}
            disabled={isPending}
            className={clsx(
              'p-1.5 rounded transition-colors',
              isPending && 'opacity-50 cursor-not-allowed',
              isContentProjection
                ? 'text-green-400 hover:bg-green-500/20'
                : 'text-ide-muted'
            )}
            title={isContentProjection ? 'Move to Index projection' : 'Move to Content projection'}
          >
            {isPending ? (
              <Loader2 size={14} className="animate-spin" />
            ) : (
              <Power size={14} />
            )}
          </button>

          {/* Edit */}
          <button
            onClick={onEdit}
            className="p-1.5 text-ide-muted hover:text-ide-accent rounded transition-colors"
            title="Edit"
          >
            <Edit3 size={14} />
          </button>

          {/* Delete */}
          <button
            onClick={onDelete}
            disabled={isPending}
            className={clsx(
              'p-1.5 text-ide-muted hover:text-red-400 hover:bg-red-400/10 rounded transition-colors',
              isPending && 'opacity-50 cursor-not-allowed'
            )}
            title="Delete"
          >
            <Trash2 size={14} />
          </button>
        </div>
      </div>

      {/* 펼친 내용 */}
      {isExpanded && (
        <div className="px-4 pb-3 border-t">
          <CorpusMarkdownPreview
            content={imprint.content}
            emptyText="(No content)"
            showLinkCards={false}
            className="mt-3 max-h-64 overflow-y-auto"
          />
          {imprint.imprint_metadata && (
            <div className="mt-2 flex flex-wrap gap-2">
              {imprint.imprint_metadata.original_filename && (
                <span className="px-2 py-0.5 bg-ide-panel border border-ide-border/60 rounded text-2xs text-ide-muted">
                  {imprint.imprint_metadata.original_filename}
                </span>
              )}
              {imprint.imprint_metadata.size_bytes && (
                <span className="px-2 py-0.5 bg-ide-panel border border-ide-border/60 rounded text-2xs text-ide-muted">
                  {formatBytes(imprint.imprint_metadata.size_bytes)}
                </span>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  )
}

/**
 * NeuralEditModal - 신경 Create/Edit 모달
 */
function NeuralEditModal({ isOpen, onClose, processorId, imprint }: NeuralEditModalProps) {
  const { createNeuralImprint, updateNeuralImprint, isMutating } = useNeuralStore() as any
  const isEditing = !!imprint

  const [name, setName] = useState(imprint?.name || '')
  const [content, setContent] = useState(imprint?.content || '')
  const [imprintType, setImprintType] = useState(imprint?.imprint_type || 'module')
  const [projection, setProjection] = useState<CorpusContextProjection>(() =>
    normalizeCorpusContextProjection(imprint?.context_projection, imprint?.is_on)
  )

  const handleSubmit = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault()
    if (!name.trim() || !content.trim() || !processorId) return

    try {
      if (isEditing && imprint) {
        await updateNeuralImprint(processorId, imprint.imprint_id, {
          name: name.trim(),
          content: content.trim(),
          imprint_type: imprintType,
          context_projection: projection,
        })
      } else {
        await createNeuralImprint(processorId, {
          name: name.trim(),
          content: content.trim(),
          imprint_type: imprintType,
          context_projection: projection,
        })
      }
      onClose()
    } catch {
      // 에러는 스토어에서 처리됨
    }
  }

  if (!isOpen) return null

  return (
    <div className="absolute inset-0 z-10 flex items-center justify-center bg-black/50">
      <form
        onSubmit={handleSubmit}
        className="bg-ide-bg border border-ide-border rounded-xl w-[95vw] sm:w-[450px] md:w-[500px] max-w-[500px] max-h-[90vh] sm:max-h-[500px] flex flex-col"
      >
        {/* 헤더 */}
        <div className="flex items-center justify-between px-5 py-4 border-b border-ide-border">
          <h3 className="text-sm font-semibold text-ide-text">
            {isEditing ? 'Edit neural entry' : 'Add neural entry'}
          </h3>
          <button
            type="button"
            onClick={onClose}
            className="p-1.5 rounded"
          >
            <X size={16} className="text-ide-muted" />
          </button>
        </div>

        {/* 폼 */}
        <div className="flex-1 overflow-y-auto p-5 space-y-4">
          {/* 이름 */}
          <div>
            <label className="text-xs text-ide-muted mb-1.5 block">Name *</label>
            <input
              type="text"
              value={name}
              onChange={(e: ChangeEvent<HTMLInputElement>) => setName(e.target.value)}
              placeholder="Neural entry name"
              className="w-full px-3 py-2 text-sm bg-ide-panel border border-ide-border rounded-lg focus:outline-none focus:border-ide-accent text-ide-text"
              required
            />
          </div>

          {/* 타입 */}
          <div>
            <label className="text-xs text-ide-muted mb-1.5 block">Type</label>
            <div className="flex gap-2">
              <button
                type="button"
                onClick={() => setImprintType('module')}
                className={clsx(
                  'flex-1 flex items-center justify-center gap-2 px-3 py-2 rounded-lg border transition-colors',
                  imprintType === 'module'
                    ? 'bg-blue-500/20 border-blue-500/50 text-blue-300'
                    : 'bg-ide-panel border-ide-border text-ide-muted hover:text-ide-text'
                )}
              >
                <BookOpen size={14} />
                <span className="text-xs">Knowledge (Module)</span>
              </button>
              <button
                type="button"
                onClick={() => setImprintType('memory')}
                className={clsx(
                  'flex-1 flex items-center justify-center gap-2 px-3 py-2 rounded-lg border transition-colors',
                  imprintType === 'memory'
                    ? 'bg-green-500/20 border-green-500/50 text-green-300'
                    : 'bg-ide-panel border-ide-border text-ide-muted hover:text-ide-text'
                )}
              >
                <MessageSquare size={14} />
                <span className="text-xs">Memory (Memory)</span>
              </button>
            </div>
          </div>

          {/* 내용 */}
          <div>
            <label className="text-xs text-ide-muted mb-1.5 block">Content *</label>
            <MarkdownStudio
              value={content}
              onChange={setContent}
              placeholder="Enter content to store in the neural entry..."
              className=""
              minHeight={240}
            />
          </div>

          {/* Context projection */}
          <div>
            <label className="text-xs text-ide-muted mb-1.5 block">Context projection</label>
            <select
              value={projection}
              onChange={(event: ChangeEvent<HTMLSelectElement>) => {
                setProjection(normalizeCorpusContextProjection(event.target.value))
              }}
              className="w-full px-3 py-2 text-sm bg-ide-panel border border-ide-border rounded-lg focus:outline-none focus:border-ide-accent text-ide-text"
              aria-label="Context projection"
            >
              <option value="content">Content — always available in AI context</option>
              <option value="index">Index — visible as a recall hook</option>
              <option value="none">None — discoverable only by deliberate search</option>
            </select>
          </div>
        </div>

        {/* 푸터 */}
        <div className="flex items-center justify-end gap-2 px-5 py-4 border-t border-ide-border">
          <button
            type="button"
            onClick={onClose}
            className="px-4 py-2 text-xs text-ide-muted hover:text-ide-text rounded-lg transition-colors"
          >
            Cancel
          </button>
          <button
            type="submit"
            disabled={isMutating || !name.trim() || !content.trim()}
            className={clsx(
              'flex items-center gap-2 px-4 py-2 text-xs rounded-lg transition-colors',
              isMutating || !name.trim() || !content.trim()
                ? 'bg-ide-border text-ide-muted cursor-not-allowed'
                : 'bg-ide-accent text-white'
            )}
          >
            {isMutating && <Loader2 size={12} className="animate-spin" />}
            {isEditing ? 'Save' : 'Add'}
          </button>
        </div>
      </form>
    </div>
  )
}

/**
 * 바이트 포맷팅
 */
function summarizeContent(content: string | undefined, maxLength: number = 100): string {
  if (!content) return ''

  const compact = content
    .replace(/\s+/g, ' ')
    .trim()
    .replace(/\[\[([^\]|]+)(?:\|([^\]]+))?\]\]/g, (_, rawLink: string, label?: string) => {
      const link = String(rawLink || '').trim()
      const display = String(label || rawLink || '').trim()
      return display || link
    })

  if (!compact) return ''
  if (compact.length <= maxLength) return compact
  return `${compact.slice(0, Math.max(0, maxLength - 1)).trimEnd()}…`
}

function formatBytes(bytes: number): string {
  if (!bytes) return ''
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

/**
 * RelationsPanel - 관계 관리 패널
 */
function RelationsPanel({ imprints, edges, onCreateEdge, onDeleteEdge }: RelationsPanelProps) {
  // 관계 타입별 그룹화
  const groupedEdges = useMemo(() => {
    const groups: Record<string, CorpusEdge[]> = {}
    for (const type of Object.keys(RELATION_TYPES)) {
      groups[type] = []
    }

    for (const edge of edges) {
      const type = edge.relation_type || 'related_to'
      if (!groups[type]) groups[type] = []
      groups[type].push(edge)
    }

    return groups
  }, [edges])

  // 노드 이름 조회
  const getNodeName = useCallback(
    (nodeId: string | undefined): string => {
      if (!nodeId) return 'Unknown'
      const imprint = imprints.find((i) => i.imprint_id === nodeId)
      return imprint?.name || nodeId.substring(0, 8) || 'Unknown'
    },
    [imprints]
  )

  if (edges.length === 0) {
    return (
      <div className="flex flex-col items-center justify-center h-full text-center">
        <div className="p-4 rounded-full mb-4">
          <Link2 size={32} className="text-ide-muted" />
        </div>
        <p className="text-sm text-ide-muted mb-2">No relations yet</p>
        <p className="text-2xs mb-4 max-w-xs">
          Create relations between nodes to connect knowledge</p>
        <button
          onClick={onCreateEdge}
          className="flex items-center gap-1.5 px-4 py-2 text-xs bg-ide-accent text-white rounded-lg transition-colors"
        >
          <Plus size={14} />
          <span>Add first relation</span>
        </button>
      </div>
    )
  }

  return (
    <div className="space-y-4">
      {Object.entries(RELATION_TYPES as Record<string, RelationTypeConfig>).map(([type, config]) => {
        const typeEdges = groupedEdges[type] || []
        if (typeEdges.length === 0) return null

        return (
          <div key={type} className="border border-ide-border/50 rounded-lg overflow-hidden">
            {/* 헤더 */}
            <div
              className="flex items-center gap-2 px-4 py-2"
              style={{ borderLeft: `3px solid ${config.color}` }}
            >
              <span className="text-lg">{config.icon}</span>
              <span className="text-xs font-medium text-ide-text">{config.label}</span>
              <span className="text-2xs text-ide-muted">({typeEdges.length})</span>
            </div>

            {/* 엣지 목록 */}
            <div className="divide-y">
              {typeEdges.map((edge) => (
                <div
                  key={edge.edge_id}
                  className="flex items-center justify-between px-4 py-2"
                >
                  <div className="flex items-center gap-2 text-xs">
                    <span className="text-ide-text font-medium">
                      {getNodeName(edge.source_id)}
                    </span>
                    <span className="text-ide-muted">→</span>
                    <span className="text-ide-text font-medium">
                      {getNodeName(edge.target_id)}
                    </span>
                    {edge.weight && edge.weight !== 1 && (
                      <span className="text-2xs text-ide-muted">
                        (in progresschi:{edge.weight.toFixed(2)})
                      </span>
                    )}
                  </div>
                  <button
                    onClick={() => onDeleteEdge(edge.edge_id)}
                    className="p-1 text-ide-muted hover:text-red-400 hover:bg-red-400/10 rounded transition-colors"
                    title="Delete"
                  >
                    <Trash2 size={12} />
                  </button>
                </div>
              ))}
            </div>
          </div>
        )
      })}
    </div>
  )
}

/**
 * EdgeCreateModal - 엣지(관계) Create 모달
 */
function EdgeCreateModal({ isOpen, onClose, processorId, imprints, selectedNode }: EdgeCreateModalProps) {
  const { createCorpusEdge, isMutating } = useNeuralStore() as any

  const [sourceId, setSourceId] = useState(selectedNode || '')
  const [targetId, setTargetId] = useState('')
  const [relationType, setRelationType] = useState('related_to')
  const [weight, setWeight] = useState(1.0)
  const [isDirected, setIsDirected] = useState(false)

  const handleSubmit = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault()
    if (!sourceId || !targetId || sourceId === targetId || !processorId) return

    try {
      await createCorpusEdge(processorId, {
        source_id: sourceId,
        target_id: targetId,
        relation_type: relationType,
        provenance: 'manual',
        weight,
        is_directed: isDirected,
      })
      onClose()
    } catch {
      // 에러는 스토어에서 처리됨
    }
  }

  if (!isOpen) return null

  return (
    <div className="absolute inset-0 z-10 flex items-center justify-center bg-black/50">
      <form
        onSubmit={handleSubmit}
        className="bg-ide-bg border border-ide-border rounded-xl w-[95vw] sm:w-[400px] md:w-[450px] max-w-[450px] max-h-[90vh] sm:max-h-[500px] flex flex-col"
      >
        {/* 헤더 */}
        <div className="flex items-center justify-between px-5 py-4 border-b border-ide-border">
          <h3 className="text-sm font-semibold text-ide-text">Add relation</h3>
          <button
            type="button"
            onClick={onClose}
            className="p-1.5 rounded"
          >
            <X size={16} className="text-ide-muted" />
          </button>
        </div>

        {/* 폼 */}
        <div className="flex-1 overflow-y-auto p-5 space-y-4">
          {/* 소스 노드 */}
          <div>
            <label className="text-xs text-ide-muted mb-1.5 block">soseu Node *</label>
            <select
              value={sourceId}
              onChange={(e: ChangeEvent<HTMLSelectElement>) => setSourceId(e.target.value)}
              className="w-full px-3 py-2 text-sm bg-ide-panel border border-ide-border rounded-lg focus:outline-none focus:border-ide-accent text-ide-text"
              required
            >
              <option value="">Please select</option>
              {imprints.map((imprint) => (
                <option key={imprint.imprint_id} value={imprint.imprint_id}>
                  {imprint.name} ({imprint.imprint_type})
                </option>
              ))}
            </select>
          </div>

          {/* 관계 타입 */}
          <div>
            <label className="text-xs text-ide-muted mb-1.5 block">Relation type</label>
            <div className="grid grid-cols-2 gap-2">
              {Object.entries(RELATION_TYPES as Record<string, RelationTypeConfig>).map(([type, config]) => (
                <button
                  key={type}
                  type="button"
                  onClick={() => setRelationType(type)}
                  className={clsx(
                    'flex items-center gap-2 px-3 py-2 rounded-lg border transition-colors text-left',
                    relationType === type
                      ? 'border-transparent text-white'
                      : 'bg-ide-panel border-ide-border text-ide-muted hover:text-ide-text'
                  )}
                  style={{
                    backgroundColor: relationType === type ? config.color : undefined,
                  }}
                >
                  <span>{config.icon}</span>
                  <span className="text-xs">{config.label}</span>
                </button>
              ))}
            </div>
          </div>

          {/* 타겟 노드 */}
          <div>
            <label className="text-xs text-ide-muted mb-1.5 block">Target node *</label>
            <select
              value={targetId}
              onChange={(e: ChangeEvent<HTMLSelectElement>) => setTargetId(e.target.value)}
              className="w-full px-3 py-2 text-sm bg-ide-panel border border-ide-border rounded-lg focus:outline-none focus:border-ide-accent text-ide-text"
              required
            >
              <option value="">Please select</option>
              {imprints
                .filter((i) => i.imprint_id !== sourceId)
                .map((imprint) => (
                  <option key={imprint.imprint_id} value={imprint.imprint_id}>
                    {imprint.name} ({imprint.imprint_type})
                  </option>
                ))}
            </select>
          </div>

          {/* 가중치 */}
          <div>
            <label className="text-xs text-ide-muted mb-1.5 block">
              in progresschi:{weight.toFixed(2)}
            </label>
            <input
              type="range"
              min="0"
              max="1"
              step="0.1"
              value={weight}
              onChange={(e: ChangeEvent<HTMLInputElement>) => setWeight(parseFloat(e.target.value))}
              className="w-full accent-ide-accent"
            />
          </div>

          {/* 방향성 */}
          <label className="flex items-center gap-3 cursor-pointer">
            <input
              type="checkbox"
              checked={isDirected}
              onChange={(e: ChangeEvent<HTMLInputElement>) => setIsDirected(e.target.checked)}
              className="w-4 h-4 rounded border-ide-border accent-ide-accent"
            />
            <span className="text-xs text-ide-text">Directional relation</span>
          </label>
        </div>

        {/* 푸터 */}
        <div className="flex items-center justify-end gap-2 px-5 py-4 border-t border-ide-border">
          <button
            type="button"
            onClick={onClose}
            className="px-4 py-2 text-xs text-ide-muted hover:text-ide-text rounded-lg transition-colors"
          >
            Cancel
          </button>
          <button
            type="submit"
            disabled={isMutating || !sourceId || !targetId || sourceId === targetId}
            className={clsx(
              'flex items-center gap-2 px-4 py-2 text-xs rounded-lg transition-colors',
              isMutating || !sourceId || !targetId || sourceId === targetId
                ? 'bg-ide-border text-ide-muted cursor-not-allowed'
                : 'bg-ide-accent text-white'
            )}
          >
            {isMutating && <Loader2 size={12} className="animate-spin" />}
            Add
          </button>
        </div>
      </form>
    </div>
  )
}

export default NeuralManagementModal
