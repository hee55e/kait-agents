import { memo, useState, useMemo, useCallback, useRef, useEffect, type ChangeEvent, type KeyboardEvent, type DragEvent, type MouseEvent } from 'react'
import { createPortal } from 'react-dom'
import {
  ChevronRight, ChevronDown, FileText, Folder, FolderOpen,
  MoreVertical, Trash2, Edit2, FolderPlus, FilePlus,
  Tag, Hash, Power, Brain, Check, Square, Download, Plus, BookOpen, Database
} from 'lucide-react'
import clsx from 'clsx'
import useMediaQuery from '../../../hooks/useMediaQuery'
import { useTranslation } from '../../../locales'
import type { CorpusContextProjection } from '../../../api/conversationCorpus.contract'
import { normalizeCorpusContextProjection } from '../../../utils/corpusProjection'

interface TreeNodeData {
  id: string
  name: string
  path?: string
  nodeType?: 'folder' | 'tag' | 'concept' | string
  imprintType?: 'memory' | 'knowledge' | 'other' | string
  isOn?: boolean
  contextProjection?: CorpusContextProjection
  context_projection?: CorpusContextProjection
  synthetic?: boolean
  embedEnabled?: boolean
  embed_enabled?: boolean
  embedInherited?: boolean
  embed_inherited?: boolean
  embeddingStatus?: 'embedded' | 'mined' | 'raw' | 'failed' | 'pending' | string
  embedding_status?: string
  children?: TreeNodeData[]
  created_at?: string
}

/** Corpus edge type */
interface CorpusEdge {
  source_id: string
  target_id: string
  relation_type: string
}

/** Drag state */
interface DragState {
  draggingId: string
  draggingNode: TreeNodeData
  dragOverId: string | null
  /** When dragging multiple selected items */
  draggingIds?: string[]
}

/** Context menu state */
interface ContextMenuState {
  nodeId: string
  node: TreeNodeData
  x: number
  y: number
}

/** View mode */
type ViewMode = 'tree' | 'tags' | 'all'

/** Create node params */
interface CreateNodeParams {
  parentId?: string
  nodeType: string
  name: string
}

/** Component props */
interface CorpusFileTreeProps {
  nodes?: TreeNodeData[]
  edges?: CorpusEdge[]
  selectedId?: string
  onSelect?: (node: TreeNodeData) => void
  onBatchSetProjection?: (nodeIds: string[], projection: CorpusContextProjection) => Promise<void>
  onDelete?: (nodeId: string) => void
  onBatchDelete?: (nodeIds: string[]) => Promise<void>
  onBatchExport?: (nodeIds: string[]) => Promise<void> | void
  onRename?: (nodeId: string, newName: string) => void
  onCreateNode?: (params: CreateNodeParams) => void
  onSetProjection?: (nodeId: string, projection: CorpusContextProjection) => void
  /** Called when item(s) are moved via drag-and-drop. When multiple items are selected and dragged, this is called for each item. */
  onMove?: (nodeId: string, targetId: string | null) => void
  showSelection?: boolean
  className?: string
  forceCompactLayout?: boolean
  headerDensity?: 'default' | 'dense'
}

/** Tree node component props */
interface TreeNodeComponentProps {
  node: TreeNodeData
  level?: number
  selectedId?: string
  expandedIds: Set<string>
  selectedIds?: Set<string> | null
  renamingNodeId: string | null
  onSelect: (node: TreeNodeData) => void
  onToggleExpand: (nodeId: string) => void
  onToggleSelect?: ((nodeId: string) => void) | null
  onDelete?: (nodeId: string) => void
  onRename?: (nodeId: string, newName: string) => void
  onCreateChild?: (parentId: string, type: 'folder' | 'file') => void
  onSetProjection?: (nodeId: string, projection: CorpusContextProjection) => void
  onMove?: (nodeId: string, targetId: string | null) => void
  setRenamingNodeId: (nodeId: string | null) => void
  dragState: DragState | null
  setDragState: (state: DragState | null) => void
  contextMenu: ContextMenuState | null
  setContextMenu: (menu: ContextMenuState | null) => void
  compact?: boolean
  selectionMode?: boolean
}

/** Context menu props */
interface ContextMenuProps {
  menu: ContextMenuState | null
  onClose: () => void
  onBatchSetProjection?: (nodeIds: string[], projection: CorpusContextProjection) => Promise<void>
  onStartRename?: (nodeId: string) => void
  onCreateChild: (parentId: string, type: 'folder' | 'file') => void
  onSetProjection?: (nodeId: string, projection: CorpusContextProjection) => void
  onDelete?: (nodeId: string) => void
  compact?: boolean
}

interface NodeStatusIndicator {
  label: string
  tone: 'muted' | 'warning' | 'error' | 'support' | 'accent' | 'accent-strong'
  dotClassName: string
  animate?: boolean
}

const CORPUS_FILE_TREE_COMPACT_QUERY = '(max-width: 1023px)'
const CORPUS_ROOT_LABELS: Record<string, string> = {
  knowledge: 'Knowledge',
  memory: 'Memory',
  other: 'Other',
}

function resolveContextProjection(node: TreeNodeData): CorpusContextProjection {
  return normalizeCorpusContextProjection(
    node.contextProjection || node.context_projection,
    node.isOn,
  )
}

function resolveProjectionBadge(node: TreeNodeData): { label: string; title: string; className: string } | null {
  if (node.synthetic) return null
  const projection = resolveContextProjection(node)
  if (projection === 'content') return null
  if (projection === 'none') {
    return {
      label: 'None',
      title: 'Hidden from default context',
      className: 'border-ide-border/55 bg-ide-border/14 text-ide-muted',
    }
  }
  return {
    label: 'Index',
    title: 'Path/title only in default context',
    className: 'border-ide-accent/25 bg-ide-accent/8 text-ide-accent',
  }
}

function resolveNodeStatusIndicator(node: TreeNodeData): NodeStatusIndicator | null {
  if (node.synthetic) return null
  const nodeType = typeof node.nodeType === 'string' ? node.nodeType.trim().toLowerCase() : ''
  const projection = resolveContextProjection(node)

  if (projection === 'none') {
    return {
      label: 'Hidden from context',
      tone: 'muted',
      dotClassName: 'corpus-tree-status-dot--muted corpus-tree-status-dot--soft',
    }
  }

  if (projection === 'index') {
    return {
      label: 'Index only',
      tone: 'support',
      dotClassName: 'corpus-tree-status-dot--support',
    }
  }

  if (nodeType === 'folder' || nodeType === 'tag') {
    return null
  }

  if (projection === 'content') {
    return {
      label: 'Active',
      tone: 'accent-strong',
      dotClassName: 'corpus-tree-status-dot--accent-strong',
    }
  }

  const embedEnabled = typeof node.embedEnabled === 'boolean'
    ? node.embedEnabled
    : typeof node.embed_enabled === 'boolean'
      ? node.embed_enabled
      : undefined

  const embeddingStatus = typeof node.embeddingStatus === 'string'
    ? node.embeddingStatus.trim().toLowerCase()
    : typeof node.embedding_status === 'string'
      ? node.embedding_status.trim().toLowerCase()
      : ''

  if (node.isOn === false) {
    return {
      label: 'Inactive',
      tone: 'muted',
      dotClassName: 'corpus-tree-status-dot--muted',
    }
  }

  if (embeddingStatus === 'failed') {
    return {
      label: 'Embedding failed',
      tone: 'error',
      dotClassName: 'corpus-tree-status-dot--error',
    }
  }

  if (embeddingStatus === 'pending') {
    return {
      label: 'Embedding in progress',
      tone: 'warning',
      dotClassName: 'corpus-tree-status-dot--warning',
      animate: true,
    }
  }

  if (embeddingStatus === 'mined' || embeddingStatus === 'indexed') {
    return {
      label: 'Indexed',
      tone: 'support',
      dotClassName: 'corpus-tree-status-dot--support',
    }
  }

  if (embedEnabled === false) {
    return {
      label: 'Embeddings off',
      tone: 'muted',
      dotClassName: 'corpus-tree-status-dot--muted corpus-tree-status-dot--soft',
    }
  }

  if (embeddingStatus === 'embedded') {
    return {
      label: 'Embedded',
      tone: 'accent-strong',
      dotClassName: 'corpus-tree-status-dot--accent-strong',
    }
  }

  if (embeddingStatus === 'raw' || embeddingStatus === '') {
    return {
      label: 'Ready',
      tone: 'accent',
      dotClassName: 'corpus-tree-status-dot--accent',
    }
  }

  return {
    label: 'Active',
    tone: 'accent-strong',
    dotClassName: 'corpus-tree-status-dot--accent-strong',
  }
}

// 트리 노드 컴포넌트
function TreeNodeComponent({
  node,
  level = 0,
  selectedId,
  expandedIds,
  selectedIds,
  renamingNodeId,
  onSelect,
  onToggleExpand,
  onToggleSelect,
  onDelete,
  onRename,
  onCreateChild,
  onSetProjection,
  onMove,
  setRenamingNodeId,
  dragState,
  setDragState,
  contextMenu,
  setContextMenu,
  compact = false,
  selectionMode = false,
}: TreeNodeComponentProps) {
  const isSynthetic = node.synthetic === true
  const isFolder = node.nodeType === 'folder' || (node.children && node.children.length > 0)
  const isTag = node.nodeType === 'tag'
  const isMemory = node.imprintType === 'memory'
  const isExpanded = isSynthetic || expandedIds.has(node.id)
  const isFocused = selectedId === node.id
  const isChecked = selectedIds?.has(node.id) || false

  const nodeRef = useRef<HTMLDivElement>(null)
  const [renameValue, setRenameValue] = useState(node.name)
  const isRenaming = renamingNodeId === node.id

  useEffect(() => {
    if (!isRenaming) {
      setRenameValue(node.name)
      return
    }

    setRenameValue(node.name)
  }, [isRenaming, node.name])

  // 드래그 상태
  const isDragging = dragState?.draggingId === node.id
  const isDragOver = dragState?.dragOverId === node.id

  const handleClick = () => {
    if (selectionMode && onToggleSelect && !isSynthetic) {
      onToggleSelect(node.id)
      return
    }
    if (isFolder) {
      onToggleExpand(node.id)
    }
    if (!isSynthetic) {
      onSelect(node)
    }
  }

  const handleRenameSubmit = () => {
    if (renameValue.trim() && renameValue !== node.name) {
      onRename?.(node.id, renameValue.trim())
    }
    setRenamingNodeId(null)
  }

  const handleRenameKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter') {
      handleRenameSubmit()
    } else if (e.key === 'Escape') {
      setRenameValue(node.name)
      setRenamingNodeId(null)
    }
  }

  // 드래그 시작
  const handleDragStart = (e: DragEvent) => {
    e.stopPropagation()
    // If dragging a selected item, include all selected items
    const draggingIds = selectedIds?.has(node.id) && selectedIds.size > 1
      ? Array.from(selectedIds)
      : [node.id]

    setDragState({
      draggingId: node.id,
      draggingNode: node,
      dragOverId: null,
      draggingIds,
    })
    e.dataTransfer.effectAllowed = 'move'
    e.dataTransfer.setData('text/plain', draggingIds.join(','))
  }

  // 드래그 종료
  const handleDragEnd = () => {
    setDragState(null)
  }

  // 드래그 오버 (드롭 타겟)
  const handleDragOver = (e: DragEvent) => {
    e.preventDefault()
    e.stopPropagation()

    if (dragState?.draggingId === node.id) return

    if (isFolder || isTag) {
      e.dataTransfer.dropEffect = 'move'
      setDragState(dragState ? { ...dragState, dragOverId: node.id } : null)
    }
  }

  // 드래그 떠남
  const handleDragLeave = (e: DragEvent) => {
    e.preventDefault()
    if (dragState?.dragOverId === node.id) {
      setDragState(dragState ? { ...dragState, dragOverId: null } : null)
    }
  }

  // 드롭
  const handleDrop = (e: DragEvent) => {
    e.preventDefault()
    e.stopPropagation()

    if (!dragState?.draggingId || dragState.draggingId === node.id) return
    if (!isFolder && !isTag) return

    // 자식을 부모로 이동 방지 (순환 참조)
    const isDescendant = (parentNode: TreeNodeData, childId: string): boolean => {
      if (!parentNode.children) return false
      for (const child of parentNode.children) {
        if (child.id === childId) return true
        if (isDescendant(child, childId)) return true
      }
      return false
    }

    // Check for circular reference with any of the dragging items
    const draggingIds = dragState.draggingIds || [dragState.draggingId]
    for (const id of draggingIds) {
      if (id === node.id) {
        setDragState(null)
        return
      }
    }

    if (isDescendant(dragState.draggingNode, node.id)) {
      setDragState(null)
      return
    }

    // Move all dragging items
    if (draggingIds.length > 1) {
      // Bulk move - call onMove for each item
      draggingIds.forEach(id => onMove?.(id, node.id))
    } else {
      onMove?.(dragState.draggingId, node.id)
    }
    setDragState(null)
  }

  // 우클릭 컨텍스트 메뉴
  const handleContextMenu = (e: MouseEvent) => {
    e.preventDefault()
    e.stopPropagation()

    setContextMenu({
      nodeId: node.id,
      node: node,
      x: e.clientX,
      y: e.clientY,
    })
  }

  // 아이콘 Select (지식/기억 구분)
  const Icon = useMemo(() => {
    if (node.synthetic && node.imprintType === 'knowledge') return BookOpen
    if (node.synthetic && node.imprintType === 'memory') return Brain
    if (node.synthetic) return Database
    if (isTag) return Hash
    if (isFolder) return isExpanded ? FolderOpen : Folder
    if (isMemory) return Brain
    return FileText
  }, [node.synthetic, node.imprintType, isTag, isFolder, isExpanded, isMemory])

  const iconClassName = useMemo(() => {
    if (node.synthetic && node.imprintType === 'knowledge') return 'corpus-tree-icon--knowledge-root'
    if (node.synthetic && node.imprintType === 'memory') return 'corpus-tree-icon--memory-root'
    if (node.synthetic) return 'corpus-tree-icon--other-root'
    if (isTag) return 'corpus-tree-icon--tag'
    if (isFolder) return 'corpus-tree-icon--folder'
    if (isMemory) return 'corpus-tree-icon--memory'
    return 'corpus-tree-icon--document'
  }, [node.synthetic, node.imprintType, isTag, isFolder, isMemory])

  const projectionBadge = resolveProjectionBadge(node)
  const statusIndicator = resolveNodeStatusIndicator(node)

  return (
    <div role="listitem">
      {/* 노드 행 */}
      <div
        ref={nodeRef}
        draggable={!selectionMode && !isRenaming && !isSynthetic}
        onDragStart={handleDragStart}
        onDragEnd={handleDragEnd}
        onDragOver={handleDragOver}
        onDragLeave={handleDragLeave}
        onDrop={handleDrop}
        onContextMenu={isSynthetic || selectionMode ? undefined : handleContextMenu}
        data-node-id={node.id}
        data-selected={isFocused && !isSynthetic && !selectionMode ? 'true' : 'false'}
        data-selection-mode={selectionMode ? 'true' : 'false'}
        className={clsx(
          'corpus-tree-row group overlay-anchor overlay-anchor--interactive overlay-anchor--pad-end-xs relative flex items-center gap-2 overflow-hidden rounded-lg px-2.5 transition-colors',
          compact ? 'min-h-11 py-1.5' : 'min-h-10 py-1.5',
          'cursor-pointer',
          isFocused && !isSynthetic && !selectionMode && 'corpus-tree-row--selected text-ide-text',
          isSynthetic && 'cursor-default',
          isChecked && (!isFocused || selectionMode) && !isSynthetic && 'corpus-tree-row--checked',
          isDragging && 'opacity-50',
          isDragOver && 'ring-1 ring-ide-accent/35 ring-inset'
        )}
        style={{ paddingLeft: `${level * (compact ? 16 : 12) + 10}px` }}
        onClick={handleClick}
      >
        <span
          aria-hidden="true"
          className={clsx(
            'absolute left-0 top-1.5 bottom-1.5 w-1 rounded-r-full transition-opacity',
            isFocused && !selectionMode
              ? 'corpus-tree-row-accent--selected opacity-100'
              : isChecked
                ? 'corpus-tree-row-accent--checked opacity-80'
                : 'opacity-0'
          )}
        />
        {isFolder && !isSynthetic ? (
          <button
            type="button"
            draggable={false}
            onClick={(e: MouseEvent<HTMLButtonElement>) => {
              e.stopPropagation()
              onToggleExpand(node.id)
            }}
            className={clsx(
              'shrink-0 rounded-lg text-ide-muted transition-colors',
              compact ? 'flex h-8 w-8 items-center justify-center' : 'flex h-7 w-7 items-center justify-center'
            )}
            aria-label={`${isExpanded ? 'Collapse' : 'Expand'} ${node.name}`}
            aria-expanded={isExpanded}
          >
            {isExpanded ? (
              <ChevronDown size={compact ? 14 : 12} className="text-ide-muted" />
            ) : (
              <ChevronRight size={compact ? 14 : 12} className="text-ide-muted" />
            )}
          </button>
        ) : (
          <span className={clsx('shrink-0', compact ? 'w-8' : 'w-7')} />
        )}

        {onToggleSelect && !isSynthetic && (
          selectionMode && compact ? (
            <span
              aria-hidden="true"
              className="corpus-tree-selection-indicator flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-ide-muted"
              data-checked={isChecked ? 'true' : 'false'}
            >
              {isChecked ? (
                <Check size={14} className="corpus-tree-check-icon" />
              ) : (
                <Square size={14} className="text-ide-muted" />
              )}
            </span>
          ) : (
            <button
              type="button"
              draggable={false}
              onClick={(e: MouseEvent<HTMLButtonElement>) => {
                e.stopPropagation()
                onToggleSelect(node.id)
              }}
              className={clsx(
                'corpus-tree-selection-toggle shrink-0 rounded-lg text-ide-muted transition-colors',
                compact ? 'flex h-8 w-8 items-center justify-center' : 'flex h-7 w-7 items-center justify-center'
              )}
              data-compact={compact ? 'true' : 'false'}
              data-visible={compact || isChecked || isFocused ? 'true' : 'false'}
              aria-label={`${isChecked ? 'Deselect' : 'Select'} ${node.name}`}
              aria-pressed={isChecked}
            >
              {isChecked ? (
                <Check size={compact ? 14 : 12} className="corpus-tree-check-icon" />
              ) : (
                <Square size={compact ? 14 : 12} className="text-ide-muted" />
              )}
            </button>
          )
        )}

        {isRenaming ? (
          <>
            <Icon size={compact ? 16 : 14} className={clsx('shrink-0', iconClassName)} />
            <div className="corpus-tree-rename-surface min-w-0 flex-1 rounded-xl border border-ide-accent/45 px-2.5 py-2 ring-1">
            <div className="mb-1 flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-[0.14em] text-ide-accent">
              <Edit2 size={10} />
              Renaming
            </div>
            <input
              autoFocus
              value={renameValue}
              onChange={(e: ChangeEvent<HTMLInputElement>) => setRenameValue(e.target.value)}
              onBlur={handleRenameSubmit}
              onKeyDown={handleRenameKeyDown}
              onClick={(e: MouseEvent) => e.stopPropagation()}
              aria-label={`Rename ${node.name}`}
              className="w-full bg-transparent text-sm font-medium text-ide-text outline-none"
              placeholder="Rename document"
            />
            </div>
          </>
        ) : isSynthetic ? (
          <div className={clsx(
            'flex min-w-0 flex-1 items-center gap-2 text-ide-text',
            compact ? 'text-sm' : 'text-[13px]',
          )}>
            <Icon size={compact ? 16 : 14} className={clsx('shrink-0', iconClassName)} />
            <span className="min-w-0 flex-1 truncate">{node.name}</span>
          </div>
        ) : (
          <button
            type="button"
            draggable={false}
            onClick={(event: MouseEvent<HTMLButtonElement>) => {
              event.stopPropagation()
              handleClick()
            }}
            className={clsx(
              'corpus-tree-open-button flex min-w-0 flex-1 items-center gap-2 rounded-lg text-left text-ide-text',
              isFocused ? 'font-semibold' : 'font-medium',
              compact ? 'text-sm' : 'text-[13px]',
            )}
            title={node.path || node.name}
            aria-label={selectionMode
              ? `${isChecked ? 'Deselect' : 'Select'} ${node.name}`
              : isFolder
                ? `Open and ${isExpanded ? 'collapse' : 'expand'} ${node.name}`
                : `Open ${node.name}`}
            aria-pressed={selectionMode ? isChecked : undefined}
            aria-current={!selectionMode && isFocused ? 'true' : undefined}
            aria-expanded={!selectionMode && isFolder ? isExpanded : undefined}
          >
            <Icon size={compact ? 16 : 14} className={clsx('shrink-0', iconClassName)} />
            <span className="min-w-0 flex-1 truncate">{node.name}</span>
          </button>
        )}

        {projectionBadge && (
          <span
            className={clsx(
              'corpus-tree-projection-badge shrink-0 rounded-full border px-1.5 py-0.5 text-[9px] font-semibold uppercase tracking-[0.08em]',
              projectionBadge.className,
            )}
            title={projectionBadge.title}
          >
            {projectionBadge.label}
          </span>
        )}

        {statusIndicator && (
          <span
            data-testid={`corpus-node-status-${node.id}`}
            data-status-tone={statusIndicator.tone}
            className={clsx(
              'corpus-tree-status-indicator inline-flex shrink-0 items-center justify-center rounded-full',
              `corpus-tree-status-indicator--${statusIndicator.tone}`,
              compact ? 'h-6 w-6' : 'h-5 w-5'
            )}
            title={statusIndicator.label}
            aria-label={statusIndicator.label}
          >
            <span
              aria-hidden="true"
              className={clsx(
                'block rounded-full',
                compact ? 'h-2.5 w-2.5' : 'h-2 w-2',
                statusIndicator.dotClassName,
                statusIndicator.animate && 'animate-pulse'
              )}
            />
            <span className="sr-only">{statusIndicator.label}</span>
          </span>
        )}

        {!isSynthetic && !selectionMode && (
        <button
          type="button"
          draggable={false}
          onClick={(e: MouseEvent<HTMLButtonElement>) => {
            e.stopPropagation()
            const rect = e.currentTarget.getBoundingClientRect()
            setContextMenu({
              nodeId: node.id,
              node: node,
              x: rect.right,
              y: rect.top,
            })
          }}
          aria-label={`Actions for ${node.name}`}
          title={`Actions for ${node.name}`}
          className={clsx(
            'shrink-0 rounded-xl text-ide-muted hover:text-ide-text',
            compact
              ? 'flex h-8 w-8 items-center justify-center overlay-reveal--visible'
              : 'overlay-rail overlay-rail--end overlay-reveal flex h-8 w-8 items-center justify-center',
            isFocused && 'overlay-reveal--visible text-ide-text',
            isRenaming && 'pointer-events-none opacity-0'
          )}
        >
          <MoreVertical size={compact ? 14 : 12} className="text-ide-muted" />
        </button>
        )}
      </div>

      {/* 자식 노드 */}
      {isExpanded && node.children && node.children.length > 0 && (
        <div role="list" aria-label={`Contents of ${node.name}`}>
          {node.children.map((child) => (
            <TreeNode
              key={child.id}
              node={child}
              level={level + 1}
              selectedId={selectedId}
              expandedIds={expandedIds}
              selectedIds={selectedIds}
              renamingNodeId={renamingNodeId}
              onSelect={onSelect}
              onToggleExpand={onToggleExpand}
              onToggleSelect={onToggleSelect}
              onDelete={onDelete}
              onRename={onRename}
              onCreateChild={onCreateChild}
              onSetProjection={onSetProjection}
              onMove={onMove}
              setRenamingNodeId={setRenamingNodeId}
              dragState={dragState}
              setDragState={setDragState}
              contextMenu={contextMenu}
              setContextMenu={setContextMenu}
              compact={compact}
              selectionMode={selectionMode}
            />
          ))}
        </div>
      )}
    </div>
  )
}

const TreeNode = memo(TreeNodeComponent)

/**
 * 노드와 모든 자손의 ID 수집
 */
function collectAllDescendantIds(node: TreeNodeData): string[] {
  const ids: string[] = [node.id]
  if (node.children) {
    for (const child of node.children) {
      ids.push(...collectAllDescendantIds(child))
    }
  }
  return ids
}

/**
 * 컨텍스트 메뉴 컴포넌트
 */
function ContextMenu({
  menu,
  onClose,
  onBatchSetProjection,
  onStartRename,
  onCreateChild,
  onSetProjection,
  onDelete,
  compact = false,
}: ContextMenuProps) {
  const menuRef = useRef<HTMLDivElement>(null)

  // 메뉴 외부 클릭 시 Close
  useEffect(() => {
    if (!menu) return undefined
    const handleClickOutside = (event: globalThis.MouseEvent | globalThis.TouchEvent) => {
      const target = event.target
      if (!(target instanceof Node)) return
      if (menuRef.current && !menuRef.current.contains(target)) {
        onClose()
      }
    }
    document.addEventListener('mousedown', handleClickOutside)
    document.addEventListener('touchstart', handleClickOutside)
    return () => {
      document.removeEventListener('mousedown', handleClickOutside)
      document.removeEventListener('touchstart', handleClickOutside)
    }
  }, [menu, onClose])

  // ESC 키로 Close
  useEffect(() => {
    if (!menu) return undefined
    const handleKeyDown = (e: globalThis.KeyboardEvent) => {
      if (e.key === 'Escape') onClose()
    }
    document.addEventListener('keydown', handleKeyDown)
    return () => document.removeEventListener('keydown', handleKeyDown)
  }, [menu, onClose])

  if (!menu) return null

  const { node, x, y } = menu
  const isFolder = node.nodeType === 'folder' || (node.children && node.children.length > 0)
  const currentProjection = resolveContextProjection(node)

  // 화면 밖으로 넘어가지 않도록 위치 조정
  const menuWidth = compact ? 200 : 160
  const menuHeight = compact ? 300 : 260
  const viewportWidth = window.innerWidth
  const viewportHeight = window.innerHeight
  let adjustedX = x
  let adjustedY = y

  if (adjustedX + menuWidth > viewportWidth - 8) {
    adjustedX = Math.max(8, x - menuWidth)
  } else {
    adjustedX = Math.max(8, adjustedX)
  }

  adjustedY = Math.min(Math.max(8, adjustedY), viewportHeight - menuHeight - 8)

  return createPortal(
    <div
      ref={menuRef}
      role="menu"
      onClick={(event) => event.stopPropagation()}
      className={clsx(
        'corpus-floating-panel corpus-tree-menu-panel corpus-focus-scope--portal fixed z-portal overflow-hidden rounded-2xl border py-1',
        compact ? 'min-w-[200px]' : 'min-w-[180px]'
      )}
      style={{
        left: adjustedX,
        top: adjustedY,
      }}
    >
      <div className="px-3 pb-1 pt-1 text-[10px] font-semibold uppercase tracking-[0.14em]">
        Context projection
      </div>
      {(['content', 'index', 'none'] as CorpusContextProjection[]).map((projection) => {
        const active = currentProjection === projection
        return (
          <button
            key={projection}
            type="button"
            role="menuitemradio"
            aria-checked={active}
            onClick={() => {
              onSetProjection?.(node.id, projection)
              onClose()
            }}
            className={clsx(
              'w-full text-left flex items-center gap-2',
              active && 'text-ide-accent font-semibold',
              compact ? 'px-3 py-2.5 text-sm' : 'px-3 py-1.5 text-xs',
            )}
          >
            <span className="flex h-4 w-4 shrink-0 items-center justify-center">
              {active ? <Check size={12} /> : null}
            </span>
            {projection === 'content' ? 'Content' : projection === 'index' ? 'Index only' : 'None / hidden'}
            {active && <span className="ml-auto text-[10px] uppercase tracking-[0.12em]">Current</span>}
          </button>
        )
      })}
      <div className="border-t border-ide-border my-1" />

      <button
        type="button"
        role="menuitem"
        onClick={() => {
          onStartRename?.(node.id)
          onClose()
        }}
        className={clsx('w-full text-left flex items-center gap-2', compact ? 'px-3 py-2.5 text-sm' : 'px-3 py-1.5 text-xs')}
      >
        <Edit2 size={12} />
        Rename</button>
      {isFolder && (
        <>
          <div className="border-t border-ide-border my-1" />
          <button
            type="button"
            role="menuitem"
            onClick={() => {
              onCreateChild(node.id, 'folder')
              onClose()
            }}
            className={clsx('w-full text-left flex items-center gap-2', compact ? 'px-3 py-2.5 text-sm' : 'px-3 py-1.5 text-xs')}
          >
            <FolderPlus size={12} />
            Add child folder</button>
          <button
            type="button"
            role="menuitem"
            onClick={() => {
              onCreateChild(node.id, 'file')
              onClose()
            }}
            className={clsx('w-full text-left flex items-center gap-2', compact ? 'px-3 py-2.5 text-sm' : 'px-3 py-1.5 text-xs')}
          >
            <FilePlus size={12} />
            Add child document</button>
        </>
      )}
      <div className="border-t border-ide-border my-1" />
      <button
        type="button"
        role="menuitem"
        onClick={() => {
          onDelete?.(node.id)
          onClose()
        }}
        className={clsx('corpus-tree-menu-action corpus-tree-menu-action--error w-full text-left flex items-center gap-2', compact ? 'px-3 py-2.5 text-sm' : 'px-3 py-1.5 text-xs')}
      >
        <Trash2 size={12} />
        Delete
      </button>
    </div>,
    document.body,
  )
}

/**
 * 플랫 리스트를 트리 구조로 변환
 * part_of 엣지를 기반으로 부모-자식 관계 구성
 */
function normalizeCorpusPath(path?: string): string | null {
  if (!path || typeof path !== 'string') return null
  const raw = path.trim().replace(/\\/g, '/')
  if (!raw) return null
  const withLeadingSlash = raw.startsWith('/') ? raw : `/${raw}`
  const normalized = withLeadingSlash.replace(/\/+/g, '/')
  const withoutTrailingSlash = normalized === '/' ? normalized : normalized.replace(/\/$/, '')
  return withoutTrailingSlash === '/' ? null : withoutTrailingSlash
}

function getParentPath(path: string): string | null {
  const normalized = normalizeCorpusPath(path)
  if (!normalized) return null
  const parts = normalized.split('/').filter(Boolean)
  if (parts.length <= 2) {
    return null
  }
  return `/${parts.slice(0, -1).join('/')}`
}

function buildTree(nodes: TreeNodeData[], edges: CorpusEdge[]): TreeNodeData[] {
  const nodeMap = new Map<string, TreeNodeData>()
  const pathToId = new Map<string, string>()
  const syntheticRootIds = new Set<string>()
  nodes.forEach(n => {
    const normalizedPath = normalizeCorpusPath(n.path)
    nodeMap.set(n.id, {
      ...n,
      path: normalizedPath || n.path,
      embedEnabled: n.embedEnabled ?? (n.embed_enabled !== false),
      embedInherited: n.embedInherited ?? (n.embed_inherited !== false),
      embeddingStatus: n.embeddingStatus || n.embedding_status || 'raw',
      children: []
    })
    if (normalizedPath) {
      pathToId.set(normalizedPath, n.id)
    }
  })

  const rootKinds = new Set<string>()
  pathToId.forEach((_id, path) => {
    const first = path.split('/').filter(Boolean)[0]?.toLowerCase()
    if (first && CORPUS_ROOT_LABELS[first]) rootKinds.add(first)
  })
  rootKinds.forEach((kind) => {
    const syntheticId = `__corpus-root-${kind}`
    syntheticRootIds.add(syntheticId)
    nodeMap.set(syntheticId, {
      id: syntheticId,
      name: CORPUS_ROOT_LABELS[kind],
      path: `/${kind}`,
      nodeType: 'folder',
      imprintType: kind,
      synthetic: true,
      children: [],
    })
  })

  const childIds = new Set<string>()
  const linkedPairs = new Set<string>()
  const partOfAssignedChildIds = new Set<string>()
  const linkChildToParent = (childId: string, parentId: string) => {
    const parent = nodeMap.get(parentId)
    const child = nodeMap.get(childId)
    if (!parent || !child || childId === parentId) return

    const pairKey = `${parentId}->${childId}`
    if (linkedPairs.has(pairKey)) return

    parent.children = parent.children || []
    if (!parent.children.some((existing) => existing.id === child.id)) {
      parent.children.push(child)
    }
    parent.nodeType = 'folder'
    childIds.add(childId)
    linkedPairs.add(pairKey)
  }

  edges.forEach(edge => {
    if (edge.relation_type === 'part_of') {
      if (partOfAssignedChildIds.has(edge.source_id)) return
      linkChildToParent(edge.source_id, edge.target_id)
      if (childIds.has(edge.source_id)) {
        partOfAssignedChildIds.add(edge.source_id)
      }
    }
  })

  // part_of가 없거나 누락된 경우 path를 기반으로 트리 연결
  nodeMap.forEach((node) => {
    if (partOfAssignedChildIds.has(node.id)) return
    const normalizedPath = normalizeCorpusPath(node.path)
    if (!normalizedPath) return
    const parentPath = getParentPath(normalizedPath)
    if (!parentPath) {
      const first = normalizedPath.split('/').filter(Boolean)[0]?.toLowerCase()
      const syntheticRootId = first ? `__corpus-root-${first}` : null
      if (syntheticRootId && syntheticRootIds.has(syntheticRootId) && node.id !== syntheticRootId) {
        linkChildToParent(node.id, syntheticRootId)
      }
      return
    }
    const parentId = pathToId.get(parentPath)
    if (!parentId) return
    linkChildToParent(node.id, parentId)
  })

  const roots: TreeNodeData[] = []
  nodeMap.forEach((node, id) => {
    if (node.synthetic && (!node.children || node.children.length === 0)) return
    if (!childIds.has(id)) {
      roots.push(node)
    }
  })

  const sortNodes = (nodeList: TreeNodeData[]): TreeNodeData[] => {
    nodeList.sort((a, b) => {
      if (a.nodeType === 'folder' && b.nodeType !== 'folder') return -1
      if (a.nodeType !== 'folder' && b.nodeType === 'folder') return 1
      if (a.nodeType === 'tag' && b.nodeType !== 'tag') return -1
      if (a.nodeType !== 'tag' && b.nodeType === 'tag') return 1
      return a.name.localeCompare(b.name)
    })
    nodeList.forEach(node => {
      if (node.children && node.children.length > 0) {
        sortNodes(node.children)
      }
    })
    return nodeList
  }

  return sortNodes(roots)
}

/**
 * Tags 그룹 구성 (tagged_with 엣지 기반)
 */
function buildTagGroups(nodes: TreeNodeData[], edges: CorpusEdge[]): TreeNodeData[] {
  const tagNodes = nodes.filter(n => n.nodeType === 'tag' || n.name.startsWith('#'))
  const groups: TreeNodeData[] = []

  tagNodes.forEach(tagNode => {
    const taggedDocs: TreeNodeData[] = []
    edges.forEach(edge => {
      if (edge.relation_type === 'tagged_with' && edge.target_id === tagNode.id) {
        const doc = nodes.find(n => n.id === edge.source_id)
        if (doc) {
          taggedDocs.push({
            ...doc,
            embedEnabled: doc.embedEnabled ?? (doc.embed_enabled !== false),
            embedInherited: doc.embedInherited ?? (doc.embed_inherited !== false),
            embeddingStatus: doc.embeddingStatus || doc.embedding_status || 'raw',
            children: []
          })
        }
      }
    })

    if (taggedDocs.length > 0) {
      groups.push({
        ...tagNode,
        nodeType: 'tag',
        children: taggedDocs
      })
    }
  })

  return groups
}

function CorpusFileTree({
  nodes = [],
  edges = [],
  selectedId,
  onSelect,
  onBatchSetProjection,
  onDelete,
  onBatchDelete,
  onBatchExport,
  onRename,
  onCreateNode,
  onSetProjection,
  onMove,
  showSelection = false,
  className,
  forceCompactLayout,
  headerDensity = 'default',
}: CorpusFileTreeProps) {
  const { t } = useTranslation()
  const mediaCompactLayout = useMediaQuery(CORPUS_FILE_TREE_COMPACT_QUERY)
  const compact = forceCompactLayout ?? mediaCompactLayout
  const denseHeader = headerDensity === 'dense'
  const [expandedIds, setExpandedIds] = useState<Set<string>>(new Set())
  const autoExpandedRootIdsRef = useRef<Set<string>>(new Set())
  const [viewMode, setViewMode] = useState<ViewMode>('tree')
  const [searchQuery, setSearchQuery] = useState('')
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set())
  const [compactSelectionMode, setCompactSelectionMode] = useState(false)
  const [createMenuOpen, setCreateMenuOpen] = useState(false)

  const [dragState, setDragState] = useState<DragState | null>(null)
  const [contextMenu, setContextMenu] = useState<ContextMenuState | null>(null)
  const [renamingNodeId, setRenamingNodeId] = useState<string | null>(null)
  const createMenuRef = useRef<HTMLDivElement | null>(null)
  const selectionMode = showSelection && compact && compactSelectionMode

  const handleToggleSelect = useCallback((nodeId: string) => {
    setSelectedIds(prev => {
      const newSet = new Set(prev)
      if (newSet.has(nodeId)) {
        newSet.delete(nodeId)
      } else {
        newSet.add(nodeId)
      }
      return newSet
    })
  }, [])

  const handleSelectAll = useCallback((selectAll: boolean) => {
    if (selectAll) {
      setSelectedIds(new Set(nodes.map(n => n.id)))
    } else {
      setSelectedIds(new Set())
    }
  }, [nodes])

  const enterCompactSelectionMode = useCallback(() => {
    setCompactSelectionMode(true)
    setCreateMenuOpen(false)
    setContextMenu(null)
  }, [])

  const exitCompactSelectionMode = useCallback(() => {
    setCompactSelectionMode(false)
    setSelectedIds(new Set())
  }, [])

  const handleBatchAction = useCallback(async (projection: CorpusContextProjection) => {
    if (selectedIds.size === 0) return
    await onBatchSetProjection?.(Array.from(selectedIds), projection)
    setSelectedIds(new Set())
  }, [selectedIds, onBatchSetProjection])

  const handleBatchDelete = useCallback(async () => {
    if (selectedIds.size === 0) return
    if (!confirm(`Delete ${selectedIds.size} items? Child items will also be deleted.`)) return
    await onBatchDelete?.(Array.from(selectedIds))
    setSelectedIds(new Set())
  }, [selectedIds, onBatchDelete])

  // Bulk move is handled via drag-and-drop (see handleDrop in TreeNode)
  // When dragging a selected item, all selected items are moved together

  const treeData = useMemo(() => {
    return buildTree(nodes, edges)
  }, [nodes, edges])

  useEffect(() => {
    const syntheticRootIds = treeData
      .filter((node) => node.synthetic)
      .map((node) => node.id)
      .filter((id) => !autoExpandedRootIdsRef.current.has(id))

    if (syntheticRootIds.length === 0) return
    setExpandedIds((previous) => {
      const next = new Set(previous)
      syntheticRootIds.forEach((id) => {
        next.add(id)
        autoExpandedRootIdsRef.current.add(id)
      })
      return next
    })
  }, [treeData])

  const tagGroups = useMemo(() => {
    return buildTagGroups(nodes, edges)
  }, [nodes, edges])

  const filteredData = useMemo(() => {
    if (!searchQuery) {
      return viewMode === 'tags' ? tagGroups : treeData
    }

    const query = searchQuery.toLowerCase()
    const filterNodes = (nodeList: TreeNodeData[]): TreeNodeData[] => {
      return nodeList
        .map(node => {
          const matchesQuery = node.name.toLowerCase().includes(query)
          const filteredChildren = node.children ? filterNodes(node.children) : []

          if (matchesQuery || filteredChildren.length > 0) {
            return { ...node, children: filteredChildren }
          }
          return null
        })
        .filter((n): n is NonNullable<typeof n> => n !== null)
    }

    const source = viewMode === 'tags' ? tagGroups : treeData
    return filterNodes(source)
  }, [treeData, tagGroups, viewMode, searchQuery])

  const handleToggleExpand = useCallback((id: string) => {
    setExpandedIds(prev => {
      const newSet = new Set(prev)
      if (newSet.has(id)) {
        newSet.delete(id)
      } else {
        newSet.add(id)
      }
      return newSet
    })
  }, [])

  useEffect(() => {
    if (!renamingNodeId) return
    if (nodes.some((node) => node.id === renamingNodeId)) return
    setRenamingNodeId(null)
  }, [nodes, renamingNodeId])

  const handleCreateChild = useCallback((parentId: string, type: 'folder' | 'file') => {
    onCreateNode?.({
      parentId,
      nodeType: type === 'folder' ? 'folder' : 'concept',
      name: type === 'folder'
        ? t('corpus.fileTree.defaultNewFolderName')
        : t('corpus.fileTree.defaultNewDocumentName')
    })
    setExpandedIds(prev => new Set([...prev, parentId]))
  }, [onCreateNode, t])

  useEffect(() => {
    if (!createMenuOpen) return undefined

    const handlePointerDown = (event: globalThis.MouseEvent | globalThis.TouchEvent) => {
      const target = event.target
      if (!(target instanceof Node)) return
      if (createMenuRef.current?.contains(target)) return
      setCreateMenuOpen(false)
    }

    document.addEventListener('mousedown', handlePointerDown)
    document.addEventListener('touchstart', handlePointerDown)
    return () => {
      document.removeEventListener('mousedown', handlePointerDown)
      document.removeEventListener('touchstart', handlePointerDown)
    }
  }, [createMenuOpen])

  const handleRootDragOver = (e: DragEvent) => {
    e.preventDefault()
    if (dragState) {
      e.dataTransfer.dropEffect = 'move'
    }
  }

  const handleRootDrop = (e: DragEvent) => {
    e.preventDefault()
    if (!dragState?.draggingId) return

    // Move all dragging items to root
    const draggingIds = dragState.draggingIds || [dragState.draggingId]
    if (draggingIds.length > 1) {
      draggingIds.forEach(id => onMove?.(id, null))
    } else {
      onMove?.(dragState.draggingId, null)
    }
    setDragState(null)
  }

  return (
    <div
      className={clsx('relative flex h-full flex-col overflow-hidden', className)}
      onDragOver={handleRootDragOver}
      onDrop={handleRootDrop}
    >
      {/* 헤더 */}
      <div className={clsx(
        'corpus-tree-header flex flex-col border-b bg-transparent',
        denseHeader
          ? (compact ? 'gap-1.5 px-2.5 py-2' : 'gap-1.5 px-3 py-2')
          : 'gap-2 px-3 py-2.5',
      )}>
        <div className={clsx('flex items-center justify-between gap-3', denseHeader && 'flex-wrap gap-2')}>
          <div className={clsx(
            'min-w-0 font-medium',
            denseHeader ? 'text-[11px]' : 'text-xs',
          )}>
            {nodes.length} items · {edges.length} relations
          </div>
          <div className="ml-auto flex shrink-0 items-center gap-2">
            <div className={clsx('corpus-tree-view-switch flex shrink-0 items-center rounded-xl p-0.5', denseHeader && 'rounded-lg')}>
              <button
                type="button"
                onClick={() => setViewMode('tree')}
                className={clsx(
                  'corpus-tree-view-switch-button inline-flex items-center gap-1.5 rounded-lg transition-colors',
                  compact
                    ? (denseHeader ? 'px-2.5 py-1.5 text-xs' : 'px-3 py-2 text-sm')
                    : (denseHeader ? 'px-2 py-1.5 text-[11px]' : 'px-2 py-1 text-2xs'),
                  viewMode === 'tree' ? 'text-ide-accent' : 'text-ide-muted hover:text-ide-text'
                )}
                title={t('corpus.fileTree.viewModeTreeTitle')}
                aria-label={t('corpus.fileTree.viewModeTreeTitle')}
                aria-pressed={viewMode === 'tree'}
                data-active={viewMode === 'tree' ? 'true' : 'false'}
              >
                <Folder size={compact ? 14 : 12} />
                {(compact || !denseHeader) ? <span>Tree</span> : null}
              </button>
              <button
                type="button"
                onClick={() => setViewMode('tags')}
                className={clsx(
                  'corpus-tree-view-switch-button inline-flex items-center gap-1.5 rounded-lg transition-colors',
                  compact
                    ? (denseHeader ? 'px-2.5 py-1.5 text-xs' : 'px-3 py-2 text-sm')
                    : (denseHeader ? 'px-2 py-1.5 text-[11px]' : 'px-2 py-1 text-2xs'),
                  viewMode === 'tags' ? 'text-ide-accent' : 'text-ide-muted hover:text-ide-text'
                )}
                title={t('corpus.fileTree.viewModeTagsTitle')}
                aria-label={t('corpus.fileTree.viewModeTagsTitle')}
                aria-pressed={viewMode === 'tags'}
                data-active={viewMode === 'tags' ? 'true' : 'false'}
              >
                <Tag size={compact ? 14 : 12} />
                {(compact || !denseHeader) ? <span>Tags</span> : null}
              </button>
            </div>
          </div>
        </div>
        <div className={clsx(
          'flex gap-2',
          denseHeader ? 'flex-wrap items-center' : (compact ? 'flex-col' : 'flex-wrap items-center'),
        )}>
          <div className={clsx('min-w-0', denseHeader ? 'flex-[1_1_12rem]' : (compact ? 'w-full' : 'flex-[1_1_12rem]'))}>
            <input
              type="text"
              value={searchQuery}
              onChange={(e: ChangeEvent<HTMLInputElement>) => setSearchQuery(e.target.value)}
              placeholder="Search documents..."
              aria-label="Search corpus documents"
              className={clsx(
                'corpus-tree-search w-full rounded-xl border border-ide-border/60 focus:border-ide-accent/45 focus:outline-none',
                compact
                  ? (denseHeader ? 'px-3 py-2 text-sm' : 'px-3 py-2.5 text-sm')
                  : (denseHeader ? 'px-3 py-1.5 text-[11px]' : 'px-3 py-2 text-xs')
              )}
            />
          </div>

          <div className={clsx('flex items-center gap-2', denseHeader ? 'ml-auto flex-wrap' : (compact ? 'w-full justify-between' : 'ml-auto'))}>
            {showSelection && (compact || denseHeader) ? (
              compact ? (
                <button
                  type="button"
                  onClick={selectionMode ? exitCompactSelectionMode : enterCompactSelectionMode}
                  className={clsx(
                    'corpus-tree-selection-mode-toggle inline-flex items-center gap-1.5 rounded-lg px-2.5 py-2 text-xs font-medium whitespace-nowrap transition-colors',
                    selectionMode ? 'text-ide-accent' : 'text-ide-muted hover:text-ide-text',
                  )}
                  title={selectionMode ? 'Finish selecting' : 'Select multiple documents'}
                  aria-label={selectionMode ? 'Done selecting' : 'Select documents'}
                  aria-pressed={selectionMode}
                  data-active={selectionMode ? 'true' : 'false'}
                >
                  {selectionMode ? <Check size={12} /> : <Square size={12} />}
                  <span>{selectionMode ? 'Done' : 'Select'}</span>
                </button>
              ) : selectedIds.size === 0 ? (
                <button
                  type="button"
                  onClick={() => handleSelectAll(true)}
                  className="inline-flex items-center gap-1 rounded-lg px-2 py-1.5 text-[11px] text-ide-muted hover:text-ide-text whitespace-nowrap"
                  title="Select All"
                >
                  <Check size={10} />
                  <span>Select all</span>
                </button>
              ) : null
            ) : null}

            {compact ? (!selectionMode ? (
              <div ref={createMenuRef} className="relative">
                <button
                  type="button"
                  onClick={() => setCreateMenuOpen((current) => !current)}
                  className={clsx(
                    'inline-flex items-center justify-center rounded-xl border border-ide-border bg-ide-bg text-ide-muted transition-colors hover:border-ide-accent/30 hover:text-ide-text',
                    denseHeader ? 'h-9 w-9' : 'h-10 gap-1.5 px-3 text-sm font-medium',
                  )}
                  title="Create new"
                  aria-label="Create new"
                >
                  <Plus size={14} />
                  {denseHeader ? null : <span>New</span>}
                </button>
                {createMenuOpen ? (
                  <div className="corpus-floating-panel absolute right-0 top-full z-20 mt-2 min-w-[12rem] overflow-hidden rounded-xl border">
                    <button
                      type="button"
                      onClick={() => {
                        onCreateNode?.({
                          nodeType: 'concept',
                          name: t('corpus.fileTree.defaultNewDocumentName'),
                        })
                        setCreateMenuOpen(false)
                      }}
                      className="corpus-tree-menu-action flex w-full items-center gap-2 px-3 py-2.5 text-left text-sm"
                    >
                      <FilePlus size={14} />
                      New document
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        onCreateNode?.({
                          nodeType: 'folder',
                          name: t('corpus.fileTree.defaultNewFolderName'),
                        })
                        setCreateMenuOpen(false)
                      }}
                      className="corpus-tree-menu-action flex w-full items-center gap-2 px-3 py-2.5 text-left text-sm"
                    >
                      <FolderPlus size={14} />
                      New folder
                    </button>
                  </div>
                ) : null}
              </div>
              ) : null
            ) : (
              <div className="ml-auto flex shrink-0 items-center gap-1">
                <button
                  type="button"
                  onClick={() => onCreateNode?.({
                    nodeType: 'concept',
                    name: t('corpus.fileTree.defaultNewDocumentName'),
                  })}
                  className={clsx(
                    'rounded-lg text-ide-muted hover:text-ide-text',
                    denseHeader ? 'p-1.5' : 'p-1.5',
                  )}
                  title={t('corpus.fileTree.createDocumentTitle')}
                  aria-label={t('corpus.fileTree.createDocumentTitle')}
                >
                  <FilePlus size={14} />
                </button>
                <button
                  type="button"
                  onClick={() => onCreateNode?.({
                    nodeType: 'folder',
                    name: t('corpus.fileTree.defaultNewFolderName'),
                  })}
                  className={clsx(
                    'rounded-lg text-ide-muted hover:text-ide-text',
                    denseHeader ? 'p-1.5' : 'p-1.5',
                  )}
                  title={t('corpus.fileTree.createFolderTitle')}
                  aria-label={t('corpus.fileTree.createFolderTitle')}
                >
                  <FolderPlus size={14} />
                </button>
              </div>
            )}
          </div>
        </div>

        {/* 하단 행: Select 모드 컨트롤 (Select 항목 있을 때만) */}
        {showSelection && selectedIds.size > 0 && (
          <div className={clsx(
            'corpus-tree-batch-bar flex flex-wrap items-center gap-2',
            selectionMode && 'corpus-tree-batch-bar--selection-mode',
          )}>
            <button
              type="button"
              onClick={() => handleSelectAll(false)}
              className={clsx('rounded-lg text-ide-muted hover:text-ide-text whitespace-nowrap', compact ? 'px-3 py-2 text-sm' : (denseHeader ? 'px-2 py-1.5 text-[11px]' : 'px-1.5 py-0.5 text-2xs'))}
              title="Clear selection"
            >
              <Square size={compact ? 12 : 10} className="inline mr-0.5" />
              Clear
            </button>
            <span className={clsx('whitespace-nowrap text-ide-muted', compact ? 'text-xs' : (denseHeader ? 'text-[11px]' : 'text-2xs'))}>
              {selectedIds.size} selected
            </span>
            <div className="h-3 w-px" />
            <button
              type="button"
              onClick={() => handleBatchAction('content')}
              className={clsx('corpus-tree-batch-action corpus-tree-batch-action--accent rounded-lg whitespace-nowrap shrink-0', compact ? 'px-3 py-2 text-sm' : (denseHeader ? 'px-2 py-1.5 text-[11px]' : 'px-1.5 py-0.5 text-2xs'))}
              title="Set selected items to Content projection"
            >
              Content
            </button>
            <button
              type="button"
              onClick={() => handleBatchAction('index')}
              className={clsx('corpus-tree-batch-action corpus-tree-batch-action--warning rounded-lg whitespace-nowrap shrink-0', compact ? 'px-3 py-2 text-sm' : (denseHeader ? 'px-2 py-1.5 text-[11px]' : 'px-1.5 py-0.5 text-2xs'))}
              title="Set selected items to Index only projection"
            >
              Index
            </button>
            {onBatchSetProjection && (
              <button
                type="button"
                onClick={() => handleBatchAction('none')}
                className={clsx('corpus-tree-batch-action corpus-tree-batch-action--warning rounded-lg whitespace-nowrap shrink-0', compact ? 'px-3 py-2 text-sm' : (denseHeader ? 'px-2 py-1.5 text-[11px]' : 'px-1.5 py-0.5 text-2xs'))}
                title="Set selected items to None / hidden projection"
              >
                None
              </button>
            )}
            {onBatchExport && (
              <button
                type="button"
                onClick={() => { void onBatchExport(Array.from(selectedIds)) }}
                className={clsx('corpus-tree-batch-action corpus-tree-batch-action--accent shrink-0 inline-flex items-center gap-1 rounded-lg whitespace-nowrap', compact ? 'px-3 py-2 text-sm' : (denseHeader ? 'px-2 py-1.5 text-[11px]' : 'px-1.5 py-0.5 text-2xs'))}
                title="Export selected"
              >
                <Download size={compact ? 12 : 10} />
                Export
              </button>
            )}
            {onBatchDelete && (
              <button
                type="button"
                onClick={handleBatchDelete}
                className={clsx('corpus-tree-batch-action corpus-tree-batch-action--error shrink-0 inline-flex items-center gap-1 rounded-lg whitespace-nowrap', compact ? 'px-3 py-2 text-sm' : (denseHeader ? 'px-2 py-1.5 text-[11px]' : 'px-1.5 py-0.5 text-2xs'))}
                title={t('corpus.fileTree.deleteSelectedTitle')}
              >
                <Trash2 size={compact ? 12 : 10} />
                Delete
              </button>
            )}
          </div>
        )}

        {showSelection && selectedIds.size === 0 && !compact && !denseHeader && (
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => handleSelectAll(true)}
              className={clsx('rounded-lg text-ide-muted hover:text-ide-text whitespace-nowrap', compact ? 'px-3 py-2 text-sm' : 'px-1.5 py-0.5 text-2xs')}
              title="Select All"
            >
              <Check size={compact ? 12 : 10} className="inline mr-0.5" />
              Select all
            </button>
          </div>
        )}
      </div>

      {/* 트리 */}
      <div className="flex-1 overflow-y-auto px-2 py-2 sm:px-3" role="list" aria-label="Corpus documents">
        {filteredData.length === 0 ? (
          <div className="flex flex-col items-center justify-center h-full text-ide-muted text-xs">
            <FileText size={24} className="mb-2 opacity-50" />
            {searchQuery ? 'No search results found' : 'Document not available'}
          </div>
        ) : (
          filteredData.map((node) => (
            <TreeNode
              key={node.id}
              node={node}
              level={0}
              selectedId={selectedId}
              expandedIds={expandedIds}
              selectedIds={showSelection ? selectedIds : null}
              renamingNodeId={renamingNodeId}
              onSelect={onSelect || (() => {})}
              onToggleExpand={handleToggleExpand}
              onToggleSelect={showSelection && (!compact || selectionMode) ? handleToggleSelect : null}
              onSetProjection={onSetProjection}
              onDelete={onDelete}
              onRename={onRename}
              onCreateChild={handleCreateChild}
              onMove={onMove}
              setRenamingNodeId={setRenamingNodeId}
              dragState={dragState}
              setDragState={setDragState}
              contextMenu={contextMenu}
              setContextMenu={setContextMenu}
              compact={compact}
              selectionMode={selectionMode}
            />
          ))
        )}
      </div>

      {/* 푸터 통계 */}

      {/* 컨텍스트 메뉴 */}
      <ContextMenu
        menu={contextMenu}
        onClose={() => setContextMenu(null)}
        onBatchSetProjection={onBatchSetProjection}
        onStartRename={setRenamingNodeId}
        onCreateChild={handleCreateChild}
        onSetProjection={onSetProjection}
        onDelete={onDelete}
        compact={compact}
      />

      {/* 드래그 힌트 */}
      {dragState && (
        <div className="absolute bottom-8 left-1/2 -translate-x-1/2 px-3 py-1.5 bg-ide-accent text-white text-xs rounded-full pointer-events-none">
          {dragState.draggingIds && dragState.draggingIds.length > 1
            ? t('corpus.fileTree.dragMoveHintMultiple', { count: dragState.draggingIds.length })
            : t('corpus.fileTree.dragMoveHintSingle')}
        </div>
      )}
    </div>
  )
}

export default memo(CorpusFileTree)
