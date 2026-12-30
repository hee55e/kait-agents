import { Fragment, memo, type DragEvent, type MouseEvent as ReactMouseEvent, useCallback, useEffect, useMemo, useRef, useState, type WheelEvent } from 'react'
import { createPortal } from 'react-dom'
import {
  Bookmark,
  BookmarkPlus,
  ChevronDown,
  ChevronRight,
  Folder,
  FolderPlus,
  GripVertical,
  Pencil,
  Star,
  Trash2,
} from 'lucide-react'

import BookmarkEditorModal, { type BookmarkEditorModalSubmitValue } from './BookmarkEditorModal'
import BookmarkInputModal from './BookmarkInputModal'

const TOOLBAR_FOLDER_ID = 'toolbar'
const OTHER_FOLDER_ID = 'other'

type BookmarkNode = BookmarkFolderNode | BookmarkItemNode

type DropMode = 'insert' | 'inside'

interface BookmarkNodeBase {
  id: string
  type: 'folder' | 'bookmark'
  title: string
  createdAt?: string
  updatedAt?: string
}

interface BookmarkFolderNode extends BookmarkNodeBase {
  type: 'folder'
  children: BookmarkNode[]
}

interface BookmarkItemNode extends BookmarkNodeBase {
  type: 'bookmark'
  url: string
  faviconUrl?: string | null
}

interface BookmarkState {
  version: number
  updatedAt: string
  root: BookmarkFolderNode
}

interface BookmarkMutationResult {
  success: boolean
  error?: string
  state?: unknown
}

interface BookmarkLocation {
  node: BookmarkNode
  parent: BookmarkFolderNode | null
  index: number
}

interface DragBookmarkState {
  itemId: string
  sourceParentId: string
}

interface BookmarkDropTarget {
  parentId: string
  index: number
  mode: DropMode
  targetId?: string
}

interface BookmarkInputRequest {
  title: string
  message?: string
  label: string
  placeholder?: string
  initialValue: string
  confirmText: string
  onSubmit: (value: string) => Promise<boolean>
}

interface BookmarkEditorRequest {
  title: string
  message?: string
  initialTitle: string
  initialUrl: string
  confirmText: string
  onSubmit: (value: BookmarkEditorModalSubmitValue) => Promise<boolean>
}

interface BookmarkContextMenuState {
  x: number
  y: number
  itemId: string
}

interface BrowserBookmarkBarProps {
  profileName: string
  incognito: boolean
  currentUrl: string
  currentTitle: string
  currentFaviconUrl?: string
  onNavigate: (url: string) => void
}

interface BookmarkTreeProps {
  parentId: string
  nodes: BookmarkNode[]
  depth?: number
  expandedFolderIds: Set<string>
  draggedItemId: string | null
  activeDropTargetKey: string | null
  onToggleFolder: (folderId: string) => void
  onNavigate: (url: string) => void
  onCreateFolder: (parentId: string) => void
  onSaveCurrentPage: (parentId: string) => void
  onRenameItem: (item: BookmarkNode) => void
  onDeleteItem: (item: BookmarkNode) => void
  onDragStart: (itemId: string, parentId: string) => (event: DragEvent<HTMLElement>) => void
  onDragEnd: () => void
  onDragOverTarget: (target: BookmarkDropTarget) => (event: DragEvent<HTMLElement>) => void
  onDropToTarget: (target: BookmarkDropTarget) => (event: DragEvent<HTMLElement>) => void
  onOpenContextMenu: (item: BookmarkNode) => (event: ReactMouseEvent<HTMLElement>) => void
  isBusy: boolean
}

function getDesktopBookmarkApi(): KaitDesktopAPI['browser'] | null {
  const desktop = window.kaitDesktop as unknown as KaitDesktopAPI | undefined
  return desktop?.browser || null
}

function coerceBookmarkState(value: unknown): BookmarkState | null {
  if (!value || typeof value !== 'object') return null
  const candidate = value as Partial<BookmarkState>
  if (typeof candidate.version !== 'number') return null
  if (typeof candidate.updatedAt !== 'string') return null
  if (!candidate.root || typeof candidate.root !== 'object') return null
  if (candidate.root.type !== 'folder') return null
  if (!Array.isArray(candidate.root.children)) return null
  return candidate as BookmarkState
}

function isFolderNode(node: BookmarkNode | null | undefined): node is BookmarkFolderNode {
  return Boolean(node && node.type === 'folder' && Array.isArray(node.children))
}

function isSystemFolder(nodeId: string): boolean {
  return nodeId === TOOLBAR_FOLDER_ID || nodeId === OTHER_FOLDER_ID || nodeId === 'root'
}

function normalizeComparableUrl(rawUrl: string): string {
  const trimmed = String(rawUrl || '').trim()
  if (!trimmed) return ''
  try {
    return new URL(trimmed).toString()
  } catch {
    return trimmed
  }
}

function normalizeBookmarkInputUrl(rawUrl: string): string | null {
  const trimmed = String(rawUrl || '').trim()
  if (!trimmed) return null

  try {
    return new URL(trimmed).toString()
  } catch {
    try {
      return new URL(`https://${trimmed}`).toString()
    } catch {
      return null
    }
  }
}

function clampContextMenuPosition(x: number, y: number): { x: number; y: number } {
  if (typeof window === 'undefined') {
    return { x, y }
  }

  const margin = 8
  const estimatedWidth = 228
  const estimatedHeight = 260

  return {
    x: Math.min(Math.max(x, margin), Math.max(window.innerWidth - estimatedWidth - margin, margin)),
    y: Math.min(Math.max(y, margin), Math.max(window.innerHeight - estimatedHeight - margin, margin)),
  }
}

function findNodeById(node: BookmarkNode, targetId: string): BookmarkNode | null {
  if (!node || typeof node !== 'object') return null
  if (node.id === targetId) return node
  if (!isFolderNode(node)) return null

  for (const child of node.children) {
    const result = findNodeById(child, targetId)
    if (result) return result
  }
  return null
}

function findNodeLocation(
  node: BookmarkNode,
  targetId: string,
  parent: BookmarkFolderNode | null = null
): BookmarkLocation | null {
  if (!node || typeof node !== 'object') return null
  if (node.id === targetId) {
    return {
      node,
      parent,
      index: parent ? parent.children.findIndex((child) => child.id === targetId) : -1,
    }
  }
  if (!isFolderNode(node)) return null

  for (let index = 0; index < node.children.length; index += 1) {
    const child = node.children[index]
    if (child.id === targetId) {
      return {
        node: child,
        parent: node,
        index,
      }
    }
    const nested = findNodeLocation(child, targetId, node)
    if (nested) return nested
  }

  return null
}

function findBookmarkByUrl(node: BookmarkNode, targetUrl: string): BookmarkItemNode | null {
  const comparableTarget = normalizeComparableUrl(targetUrl)
  if (!comparableTarget) return null

  if (node.type === 'bookmark') {
    return normalizeComparableUrl(node.url) === comparableTarget ? node : null
  }

  for (const child of node.children) {
    const result = findBookmarkByUrl(child, comparableTarget)
    if (result) return result
  }
  return null
}

function buildDropTargetKey(target: BookmarkDropTarget): string {
  return `${target.parentId}:${target.index}:${target.mode}:${target.targetId || ''}`
}

function getDraggedBookmarkId(event: DragEvent<HTMLElement>): string {
  const { dataTransfer } = event
  if (!dataTransfer || typeof dataTransfer.getData !== 'function') return ''
  return dataTransfer.getData('application/x-kait-bookmark-id') || dataTransfer.getData('text/plain')
}

function resolveTreeItemDropTarget(
  event: DragEvent<HTMLElement>,
  item: BookmarkNode,
  parentId: string,
  index: number,
  sameParentDraggedIndex = -1
): BookmarkDropTarget {
  const rect = event.currentTarget.getBoundingClientRect()
  const pointerY = event.clientY - rect.top
  const height = Math.max(rect.height, 1)

  if (pointerY <= height * 0.35) {
    return { parentId, index, mode: 'insert', targetId: item.id }
  }
  if (pointerY >= height * 0.65) {
    return { parentId, index: index + 1, mode: 'insert', targetId: item.id }
  }

  if (sameParentDraggedIndex === index) {
    return { parentId, index, mode: 'insert', targetId: item.id }
  }

  const isSameParentReorder = sameParentDraggedIndex >= 0 && sameParentDraggedIndex !== index
  if (isSameParentReorder) {
    const pointerX = event.clientX - rect.left
    const shouldMoveInsideFolder = item.type === 'folder' && pointerX >= rect.width * 0.68
    if (shouldMoveInsideFolder) {
      return { parentId: item.id, index: item.children.length, mode: 'inside', targetId: item.id }
    }

    return {
      parentId,
      index: sameParentDraggedIndex > index ? index : index + 1,
      mode: 'insert',
      targetId: item.id,
    }
  }

  if (item.type === 'folder') {
    return { parentId: item.id, index: item.children.length, mode: 'inside', targetId: item.id }
  }
  return { parentId, index: index + 1, mode: 'insert', targetId: item.id }
}

function resolveLinearInsertIndex(
  pointer: number,
  orderedRects: Array<{ id: string; center: number }>
): number {
  for (let index = 0; index < orderedRects.length; index += 1) {
    if (pointer < orderedRects[index].center) {
      return index
    }
  }
  return orderedRects.length
}

function clampListIndex(value: number, length: number): number {
  if (!Number.isFinite(value)) return length
  if (value < 0) return 0
  if (value > length) return length
  return value
}

function normalizeWheelScrollDelta(delta: number, deltaMode: number, referenceWidth: number): number {
  if (!Number.isFinite(delta) || delta === 0) return 0
  if (deltaMode === 1) return delta * 16
  if (deltaMode === 2) return delta * Math.max(referenceWidth * 0.85, 1)
  return delta
}

function resolveSameParentFinalIndex(sourceIndex: number, requestedIndex: number): number {
  if (sourceIndex < 0) return requestedIndex
  if (requestedIndex > sourceIndex) {
    return requestedIndex - 1
  }
  return requestedIndex
}

export function applyToolbarDragPreviewOrder(
  items: BookmarkNode[],
  draggedItemId: string,
  requestedIndex: number
): BookmarkNode[] {
  const sourceIndex = items.findIndex((item) => item.id === draggedItemId)
  if (sourceIndex < 0) return items

  const draggedItem = items[sourceIndex]
  const remainingItems = items.filter((item) => item.id !== draggedItemId)
  const finalIndex = clampListIndex(
    resolveSameParentFinalIndex(sourceIndex, requestedIndex),
    remainingItems.length
  )

  const nextItems = [...remainingItems]
  nextItems.splice(finalIndex, 0, draggedItem)
  return nextItems
}

function resolveBookmarkFaviconCandidates(rawUrl: string, faviconUrl?: string | null): string[] {
  const candidates: string[] = []
  const normalizedFaviconUrl = typeof faviconUrl === 'string' && faviconUrl.trim() ? faviconUrl.trim() : ''
  if (normalizedFaviconUrl) {
    candidates.push(normalizedFaviconUrl)
  }

  const normalizedUrl = normalizeComparableUrl(rawUrl)
  if (!normalizedUrl) return candidates

  try {
    const parsed = new URL(normalizedUrl)
    const originFallback = `${parsed.origin}/favicon.ico`
    if (!candidates.includes(originFallback)) {
      candidates.push(originFallback)
    }
  } catch {
    return candidates
  }

  return candidates
}

function BookmarkFavicon({
  url,
  faviconUrl,
  size = 14,
  className = '',
}: {
  url: string
  faviconUrl?: string | null
  size?: number
  className?: string
}) {
  const candidates = useMemo(() => resolveBookmarkFaviconCandidates(url, faviconUrl), [faviconUrl, url])
  const [candidateIndex, setCandidateIndex] = useState(0)

  const src = candidates[candidateIndex] || null
  if (src) {
    return (
      <img
        src={src}
        alt=""
        aria-hidden="true"
        className={`shrink-0 rounded-sm object-contain ${className}`.trim()}
        style={{ width: size, height: size }}
        loading="lazy"
        decoding="async"
        referrerPolicy="no-referrer"
        draggable={false}
        onError={() => setCandidateIndex((current) => current + 1)}
      />
    )
  }

  return <Bookmark size={size} className={`shrink-0 text-ide-muted ${className}`.trim()} />
}

function BookmarkTree({
  parentId,
  nodes,
  depth = 0,
  expandedFolderIds,
  draggedItemId,
  activeDropTargetKey,
  onToggleFolder,
  onNavigate,
  onCreateFolder,
  onSaveCurrentPage,
  onRenameItem,
  onDeleteItem,
  onDragStart,
  onDragEnd,
  onDragOverTarget,
  onDropToTarget,
  onOpenContextMenu,
  isBusy,
}: BookmarkTreeProps) {
  if (!nodes.length) {
    const emptyTarget = { parentId, index: 0, mode: 'insert' as const }
    return (
      <div className="px-2 py-2">
        <div
          onDragOver={onDragOverTarget(emptyTarget)}
          onDrop={onDropToTarget(emptyTarget)}
          className="browser-bookmark-empty rounded-xl px-3 py-4 text-center text-xs text-ide-muted"
        >
          No bookmarks in this folder.
        </div>
      </div>
    )
  }

  const sameParentDraggedIndex = draggedItemId
    ? nodes.findIndex((node) => node.id === draggedItemId)
    : -1

  return (
    <div className="space-y-0.5 px-1.5 py-1.5">
      {nodes.map((node, index) => {
        const canMutate = !isSystemFolder(node.id)
        const isDragged = draggedItemId === node.id
        const canDrag = canMutate && !isBusy
        const insideTarget = isFolderNode(node)
          ? { parentId: node.id, index: node.children.length, mode: 'inside' as const, targetId: node.id }
          : null
        const leadingTarget = { parentId, index, mode: 'insert' as const, targetId: node.id }
        const trailingTarget = { parentId, index: index + 1, mode: 'insert' as const, targetId: node.id }
        const insideActive =
          activeDropTargetKey === buildDropTargetKey(leadingTarget)
          || activeDropTargetKey === buildDropTargetKey(trailingTarget)
          || (insideTarget ? activeDropTargetKey === buildDropTargetKey(insideTarget) : false)

        if (node.type === 'bookmark') {
          return (
            <Fragment key={node.id}>
              <div
                draggable={canDrag}
                onDragStart={canDrag ? onDragStart(node.id, parentId) : undefined}
                onDragEnd={canDrag ? onDragEnd : undefined}
                onContextMenu={onOpenContextMenu(node)}
                onDragOver={(event) => {
                  onDragOverTarget(resolveTreeItemDropTarget(event, node, parentId, index, sameParentDraggedIndex))(event)
                }}
                onDrop={(event) => {
                  onDropToTarget(resolveTreeItemDropTarget(event, node, parentId, index, sameParentDraggedIndex))(event)
                }}
                className={`flex items-center gap-1.5 rounded-lg px-2 py-1.5 text-sm transition-colors ${canDrag ? 'cursor-grab active:cursor-grabbing select-none' : ''} ${isDragged ? 'opacity-40' : ''} ${insideActive ? 'bg-ide-hover/65' : 'hover:bg-ide-hover/60'}`}
                style={{ paddingLeft: `${depth * 14 + 8}px` }}
              >
                <span
                  className="flex h-6 w-6 shrink-0 items-center justify-center rounded-md text-ide-muted"
                  aria-hidden="true"
                  title="Drag to reorder"
                >
                  <GripVertical size={13} />
                </span>
                <div
                  role="button"
                  tabIndex={0}
                  draggable={canDrag}
                  onDragStart={canDrag ? onDragStart(node.id, parentId) : undefined}
                  onDragEnd={canDrag ? onDragEnd : undefined}
                  onClick={() => onNavigate(node.url)}
                  onKeyDown={(event) => {
                    if (event.key === 'Enter' || event.key === ' ') {
                      event.preventDefault()
                      onNavigate(node.url)
                    }
                  }}
                  className="flex min-w-0 flex-1 items-center gap-2 rounded-md px-1 py-1 text-left transition-colors focus:outline-none focus:ring-1"
                  title={node.url}
                >
                  <BookmarkFavicon key={`${node.url}:${node.faviconUrl || ''}`} url={node.url} faviconUrl={node.faviconUrl} size={14} />
                  <span className="truncate text-ide-text">{node.title}</span>
                </div>
                <button
                  draggable={false}
                  onMouseDown={(event) => event.stopPropagation()}
                  onClick={() => onRenameItem(node)}
                  disabled={!canMutate || isBusy}
                  className="rounded-md p-1 text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text disabled:opacity-30"
                  title="Rename bookmark"
                >
                  <Pencil size={12} />
                </button>
                <button
                  draggable={false}
                  onMouseDown={(event) => event.stopPropagation()}
                  onClick={() => onDeleteItem(node)}
                  disabled={!canMutate || isBusy}
                  className="rounded-md p-1 text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-error disabled:opacity-30"
                  title="Delete bookmark"
                >
                  <Trash2 size={12} />
                </button>
              </div>
            </Fragment>
          )
        }

        const expanded = expandedFolderIds.has(node.id)
        return (
          <Fragment key={node.id}>
            <div
              draggable={canDrag}
              onDragStart={canDrag ? onDragStart(node.id, parentId) : undefined}
              onDragEnd={canDrag ? onDragEnd : undefined}
              onContextMenu={onOpenContextMenu(node)}
              onDragOver={(event) => {
                onDragOverTarget(resolveTreeItemDropTarget(event, node, parentId, index, sameParentDraggedIndex))(event)
              }}
              onDrop={(event) => {
                onDropToTarget(resolveTreeItemDropTarget(event, node, parentId, index, sameParentDraggedIndex))(event)
              }}
              className={`rounded-lg transition-colors ${canDrag ? 'cursor-grab active:cursor-grabbing select-none' : ''} ${isDragged ? 'opacity-40' : ''} ${insideActive ? 'bg-ide-hover/65' : 'hover:bg-ide-hover/50'}`}
            >
              <div
                className="flex items-center gap-1.5 rounded-lg px-2 py-1.5 text-sm transition-colors"
                style={{ paddingLeft: `${depth * 14 + 8}px` }}
              >
                <span
                  className="flex h-6 w-6 shrink-0 items-center justify-center rounded-md text-ide-muted"
                  aria-hidden="true"
                  title="Drag to reorder"
                >
                  <GripVertical size={13} />
                </span>
                <div
                  role="button"
                  tabIndex={0}
                  draggable={canDrag}
                  onDragStart={canDrag ? onDragStart(node.id, parentId) : undefined}
                  onDragEnd={canDrag ? onDragEnd : undefined}
                  onClick={() => onToggleFolder(node.id)}
                  onKeyDown={(event) => {
                    if (event.key === 'Enter' || event.key === ' ') {
                      event.preventDefault()
                      onToggleFolder(node.id)
                    }
                  }}
                  className="flex min-w-0 flex-1 items-center gap-2 rounded-md px-1 py-1 text-left transition-colors focus:outline-none focus:ring-1"
                  title={node.title}
                >
                  {expanded ? <ChevronDown size={14} className="shrink-0 text-ide-muted" /> : <ChevronRight size={14} className="shrink-0 text-ide-muted" />}
                  <Folder size={14} className="browser-bookmark-folder-icon shrink-0" />
                  <span className="truncate text-ide-text">{node.title}</span>
                </div>
                <button
                  draggable={false}
                  onMouseDown={(event) => event.stopPropagation()}
                  onClick={() => onSaveCurrentPage(node.id)}
                  disabled={isBusy}
                  className="rounded-md p-1 text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text disabled:opacity-30"
                  title="Save current page here"
                >
                  <BookmarkPlus size={12} />
                </button>
                <button
                  draggable={false}
                  onMouseDown={(event) => event.stopPropagation()}
                  onClick={() => onCreateFolder(node.id)}
                  disabled={isBusy}
                  className="rounded-md p-1 text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text disabled:opacity-30"
                  title="New subfolder"
                >
                  <FolderPlus size={12} />
                </button>
                <button
                  draggable={false}
                  onMouseDown={(event) => event.stopPropagation()}
                  onClick={() => onRenameItem(node)}
                  disabled={!canMutate || isBusy}
                  className="rounded-md p-1 text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text disabled:opacity-30"
                  title="Rename folder"
                >
                  <Pencil size={12} />
                </button>
                <button
                  draggable={false}
                  onMouseDown={(event) => event.stopPropagation()}
                  onClick={() => onDeleteItem(node)}
                  disabled={!canMutate || isBusy}
                  className="rounded-md p-1 text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-error disabled:opacity-30"
                  title="Delete folder"
                >
                  <Trash2 size={12} />
                </button>
              </div>
              {expanded && (
                <BookmarkTree
                  parentId={node.id}
                  nodes={node.children}
                  depth={depth + 1}
                  expandedFolderIds={expandedFolderIds}
                  draggedItemId={draggedItemId}
                  activeDropTargetKey={activeDropTargetKey}
                  onToggleFolder={onToggleFolder}
                  onNavigate={onNavigate}
                  onCreateFolder={onCreateFolder}
                  onSaveCurrentPage={onSaveCurrentPage}
                  onRenameItem={onRenameItem}
                  onDeleteItem={onDeleteItem}
                  onDragStart={onDragStart}
                  onDragEnd={onDragEnd}
                  onDragOverTarget={onDragOverTarget}
                  onDropToTarget={onDropToTarget}
                  onOpenContextMenu={onOpenContextMenu}
                  isBusy={isBusy}
                />
              )}
            </div>
          </Fragment>
        )
      })}
    </div>
  )
}

function BrowserBookmarkBar({
  profileName,
  incognito,
  currentUrl,
  currentTitle,
  currentFaviconUrl,
  onNavigate,
}: BrowserBookmarkBarProps) {
  const [bookmarkState, setBookmarkState] = useState<BookmarkState | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [openFolderId, setOpenFolderId] = useState<string | null>(null)
  const [expandedFolderIds, setExpandedFolderIds] = useState<Set<string>>(new Set())
  const [dragState, setDragState] = useState<DragBookmarkState | null>(null)
  const [dropTarget, setDropTarget] = useState<BookmarkDropTarget | null>(null)
  const [inputRequest, setInputRequest] = useState<BookmarkInputRequest | null>(null)
  const [editorRequest, setEditorRequest] = useState<BookmarkEditorRequest | null>(null)
  const [contextMenu, setContextMenu] = useState<BookmarkContextMenuState | null>(null)
  const dragStateRef = useRef<DragBookmarkState | null>(null)
  const containerRef = useRef<HTMLDivElement | null>(null)
  const contextMenuRef = useRef<HTMLDivElement | null>(null)
  const toolbarScrollRef = useRef<HTMLDivElement | null>(null)
  const toolbarItemRefs = useRef<Map<string, HTMLElement>>(new Map())

  const toolbarFolder = useMemo(() => {
    if (!bookmarkState?.root?.children) return null
    return bookmarkState.root.children.find((child) => child.id === TOOLBAR_FOLDER_ID && child.type === 'folder') as BookmarkFolderNode | null
  }, [bookmarkState])

  const otherFolder = useMemo(() => {
    if (!bookmarkState?.root?.children) return null
    return bookmarkState.root.children.find((child) => child.id === OTHER_FOLDER_ID && child.type === 'folder') as BookmarkFolderNode | null
  }, [bookmarkState])

  const openFolder = useMemo(() => {
    if (!bookmarkState?.root || !openFolderId) return null
    const candidate = findNodeById(bookmarkState.root, openFolderId)
    return isFolderNode(candidate) ? candidate : null
  }, [bookmarkState, openFolderId])

  const existingBookmark = useMemo(() => {
    if (!bookmarkState?.root || !currentUrl) return null
    return findBookmarkByUrl(bookmarkState.root, currentUrl)
  }, [bookmarkState, currentUrl])

  const contextMenuItem = useMemo(() => {
    if (!contextMenu?.itemId || !bookmarkState?.root) return null
    return findNodeById(bookmarkState.root, contextMenu.itemId)
  }, [bookmarkState, contextMenu])

  const activeDropTargetKey = useMemo(() => (dropTarget ? buildDropTargetKey(dropTarget) : null), [dropTarget])
  const draggedItemId = dragState?.itemId || null

  const setToolbarItemRef = useCallback((itemId: string, node: HTMLElement | null) => {
    if (node) {
      toolbarItemRefs.current.set(itemId, node)
      return
    }
    toolbarItemRefs.current.delete(itemId)
  }, [])

  const clearDragState = useCallback(() => {
    dragStateRef.current = null
    setDragState(null)
    setDropTarget(null)
  }, [])

  const loadBookmarks = useCallback(async () => {
    const api = getDesktopBookmarkApi()
    if (!api || incognito) {
      setBookmarkState(null)
      setError(null)
      clearDragState()
      return
    }

    setLoading(true)
    setError(null)
    try {
      const result = await api.listBookmarks(profileName)
      const nextState = coerceBookmarkState(result.state)
      if (!result.success || !nextState) {
        throw new Error(result.error || 'Failed to load bookmarks')
      }
      setBookmarkState(nextState)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setLoading(false)
    }
  }, [clearDragState, incognito, profileName])

  useEffect(() => {
    void loadBookmarks()
    if (incognito) {
      setOpenFolderId(null)
      setExpandedFolderIds(new Set())
    }
  }, [incognito, loadBookmarks])

  useEffect(() => {
    if (!openFolderId) return
    const handlePointerDown = (event: MouseEvent) => {
      const target = event.target as Node
      if (containerRef.current?.contains(target)) return
      if (contextMenuRef.current?.contains(target)) return
      setOpenFolderId(null)
    }

    document.addEventListener('mousedown', handlePointerDown)
    return () => {
      document.removeEventListener('mousedown', handlePointerDown)
    }
  }, [openFolderId])

  useEffect(() => {
    if (!contextMenu) return
    if (!bookmarkState?.root || !findNodeById(bookmarkState.root, contextMenu.itemId)) {
      setContextMenu(null)
    }
  }, [bookmarkState, contextMenu])

  const mutateBookmarks = useCallback(async (action: () => Promise<BookmarkMutationResult | undefined>) => {
    setBusy(true)
    setError(null)
    try {
      const result = await action()
      if (!result?.success) {
        throw new Error(result?.error || 'Bookmark update failed')
      }
      const nextState = coerceBookmarkState(result.state)
      if (nextState) {
        setBookmarkState(nextState)
      } else {
        await loadBookmarks()
      }
      return true
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
      return false
    } finally {
      setBusy(false)
    }
  }, [loadBookmarks])

  const toggleFolder = useCallback((folderId: string) => {
    setExpandedFolderIds((prev) => {
      const next = new Set(prev)
      if (next.has(folderId)) {
        next.delete(folderId)
      } else {
        next.add(folderId)
      }
      return next
    })
    setOpenFolderId((prev) => (prev === folderId ? null : folderId))
  }, [])

  const handleNavigate = useCallback((url: string) => {
    onNavigate(url)
    setOpenFolderId(null)
  }, [onNavigate])

  const closeContextMenu = useCallback(() => {
    setContextMenu(null)
  }, [])

  const closeInputRequest = useCallback(() => {
    if (busy) return
    setInputRequest(null)
  }, [busy])

  const closeEditorRequest = useCallback(() => {
    if (busy) return
    setEditorRequest(null)
  }, [busy])

  const handleOpenContextMenu = useCallback((item: BookmarkNode) => {
    return (event: ReactMouseEvent<HTMLElement>) => {
      event.preventDefault()
      event.stopPropagation()
      clearDragState()
      setContextMenu({
        x: event.clientX,
        y: event.clientY,
        itemId: item.id,
      })
    }
  }, [clearDragState])

  const handleCreateFolder = useCallback(async (parentId?: string) => {
    const api = getDesktopBookmarkApi()
    if (!api || incognito) return

    const targetParentId = parentId || openFolderId || TOOLBAR_FOLDER_ID
    setInputRequest({
      title: parentId ? 'New subfolder' : 'New folder',
      message: 'Create a bookmark folder in the current browser profile.',
      label: 'Folder name',
      placeholder: 'New Folder',
      initialValue: 'New Folder',
      confirmText: 'Create folder',
      onSubmit: async (title) => {
        const ok = await mutateBookmarks(() => api.createFolder(profileName, { parentId: targetParentId, title }))
        if (ok) {
          setExpandedFolderIds((prev) => new Set(prev).add(targetParentId))
          setOpenFolderId(targetParentId)
          setInputRequest(null)
        }
        return ok
      },
    })
  }, [incognito, mutateBookmarks, openFolderId, profileName])

  const handleSaveCurrentPage = useCallback(async (parentId?: string) => {
    const api = getDesktopBookmarkApi()
    const normalizedUrl = normalizeComparableUrl(currentUrl)
    if (!api || incognito || !normalizedUrl || normalizedUrl.startsWith('data:')) {
      return
    }

    const defaultTitle = (existingBookmark?.title || currentTitle || currentUrl || 'Saved Page').trim()
    const targetParentId = parentId || openFolderId || TOOLBAR_FOLDER_ID
    setInputRequest({
      title: existingBookmark ? 'Update bookmark' : 'Save bookmark',
      message: normalizedUrl,
      label: 'Bookmark title',
      placeholder: 'Saved Page',
      initialValue: defaultTitle,
      confirmText: existingBookmark ? 'Update bookmark' : 'Save bookmark',
      onSubmit: async (title) => {
        const ok = existingBookmark
          ? await mutateBookmarks(() => api.updateBookmark(profileName, {
            itemId: existingBookmark.id,
            patch: { title, url: normalizedUrl, faviconUrl: currentFaviconUrl || existingBookmark.faviconUrl || null },
          }))
          : await mutateBookmarks(() => api.createBookmark(profileName, {
            parentId: targetParentId,
            title,
            url: normalizedUrl,
            faviconUrl: currentFaviconUrl || null,
          }))

        if (ok) {
          setExpandedFolderIds((prev) => new Set(prev).add(targetParentId))
          setInputRequest(null)
        }
        return ok
      },
    })
  }, [currentTitle, currentUrl, existingBookmark, incognito, mutateBookmarks, openFolderId, profileName])

  const handleRenameItem = useCallback(async (item: BookmarkNode) => {
    const api = getDesktopBookmarkApi()
    if (!api || isSystemFolder(item.id)) return

    setInputRequest({
      title: item.type === 'folder' ? 'Rename folder' : 'Rename bookmark',
      label: 'Title',
      initialValue: item.title,
      confirmText: 'Rename',
      onSubmit: async (nextTitle) => {
        if (nextTitle === item.title) {
          setInputRequest(null)
          return true
        }

        const ok = await mutateBookmarks(() => api.updateBookmark(profileName, {
          itemId: item.id,
          patch: { title: nextTitle },
        }))
        if (ok) {
          setInputRequest(null)
        }
        return ok
      },
    })
  }, [mutateBookmarks, profileName])

  const handleEditBookmark = useCallback((item: BookmarkItemNode) => {
    const api = getDesktopBookmarkApi()
    if (!api) return

    setError(null)
    setEditorRequest({
      title: 'Edit bookmark',
      message: 'Update the bookmark title and target URL. If you enter a domain without a protocol, https:// will be added automatically.',
      initialTitle: item.title,
      initialUrl: item.url,
      confirmText: 'Save changes',
      onSubmit: async (value) => {
        const normalizedUrl = normalizeBookmarkInputUrl(value.url)
        if (!normalizedUrl) {
          setError('Enter a valid bookmark URL.')
          return false
        }

        const previousUrl = normalizeComparableUrl(item.url)
        const nextFaviconUrl = normalizedUrl === previousUrl ? item.faviconUrl || null : null
        const ok = await mutateBookmarks(() => api.updateBookmark(profileName, {
          itemId: item.id,
          patch: {
            title: value.title,
            url: normalizedUrl,
            faviconUrl: nextFaviconUrl,
          },
        }))

        if (ok) {
          setEditorRequest(null)
        }
        return ok
      },
    })
  }, [mutateBookmarks, profileName])

  const deleteBookmarkItem = useCallback(async (item: BookmarkNode, requireConfirm: boolean) => {
    const api = getDesktopBookmarkApi()
    if (!api || isSystemFolder(item.id)) return

    if (requireConfirm) {
      const confirmed = window.confirm(`Delete "${item.title}"?`)
      if (!confirmed) return
    }

    const ok = await mutateBookmarks(() => api.deleteBookmark(profileName, { itemId: item.id }))
    if (ok && openFolderId === item.id) {
      setOpenFolderId(null)
    }
  }, [mutateBookmarks, openFolderId, profileName])

  const handleDeleteItem = useCallback(async (item: BookmarkNode) => {
    await deleteBookmarkItem(item, true)
  }, [deleteBookmarkItem])

  const handleDeleteCurrentBookmark = useCallback(async () => {
    if (!existingBookmark) return
    await deleteBookmarkItem(existingBookmark, false)
  }, [deleteBookmarkItem, existingBookmark])

  const handleDragStart = useCallback((itemId: string, sourceParentId: string) => {
    return (event: React.DragEvent<HTMLElement>) => {
      if (busy) {
        event.preventDefault()
        return
      }
      event.dataTransfer.effectAllowed = 'move'
      event.dataTransfer.setData('application/x-kait-bookmark-id', itemId)
      event.dataTransfer.setData('text/plain', itemId)
      const nextDragState = { itemId, sourceParentId }
      dragStateRef.current = nextDragState
      setDragState(nextDragState)
      setDropTarget(null)
    }
  }, [busy])

  const handleDragOverTarget = useCallback((target: BookmarkDropTarget) => {
    return (event: React.DragEvent<HTMLElement>) => {
      const activeDragState = dragStateRef.current || dragState
      if (!activeDragState || busy) return
      const draggedItemId = getDraggedBookmarkId(event)
      if (draggedItemId && draggedItemId !== activeDragState.itemId) return
      event.preventDefault()
      event.stopPropagation()
      event.dataTransfer.dropEffect = 'move'
      setDropTarget((prev) => (prev && buildDropTargetKey(prev) === buildDropTargetKey(target) ? prev : target))
    }
  }, [busy, dragState])

  const handleDropToTarget = useCallback((target: BookmarkDropTarget) => {
    return async (event: React.DragEvent<HTMLElement>) => {
      event.preventDefault()
      event.stopPropagation()

      const api = getDesktopBookmarkApi()
      const activeDragState = dragStateRef.current || dragState
      const draggedItemId = getDraggedBookmarkId(event) || activeDragState?.itemId || ''
      if (!api || !activeDragState || !bookmarkState?.root || draggedItemId !== activeDragState.itemId) {
        clearDragState()
        return
      }

      const location = findNodeLocation(bookmarkState.root, activeDragState.itemId)
      if (!location?.parent) {
        clearDragState()
        return
      }

      const isNoOpWithinSameParent =
        location.parent.id === target.parentId &&
        (target.index === location.index || target.index === location.index + 1)

      if (isNoOpWithinSameParent) {
        clearDragState()
        return
      }

      const ok = await mutateBookmarks(() => api.moveBookmark(profileName, {
        itemId: activeDragState.itemId,
        targetParentId: target.parentId,
        index: target.index,
      }))

      if (ok) {
        setExpandedFolderIds((prev) => new Set(prev).add(target.parentId))
        if (target.mode === 'inside') {
          setOpenFolderId(target.parentId)
        }
      }

      clearDragState()
    }
  }, [bookmarkState?.root, clearDragState, dragState, mutateBookmarks, profileName])

  const toolbarItems = toolbarFolder?.children || []
  const toolbarPreviewActive = Boolean(
    dragState
    && dropTarget
    && dragState.sourceParentId === TOOLBAR_FOLDER_ID
    && dropTarget.parentId === TOOLBAR_FOLDER_ID
    && dropTarget.mode === 'insert'
  )
  const toolbarRenderItems = useMemo(() => {
    if (!toolbarPreviewActive || !dragState || !dropTarget) {
      return toolbarItems
    }
    return applyToolbarDragPreviewOrder(toolbarItems, dragState.itemId, dropTarget.index)
  }, [dragState, dropTarget, toolbarItems, toolbarPreviewActive])
  const currentFolderLabel = openFolder?.title || 'Folder'
  const currentFolderItemCount = openFolder?.children.length || 0

  const resolveToolbarInsertTarget = useCallback((clientX: number): BookmarkDropTarget | null => {
    if (!dragState) return null

    const sourceIndex = toolbarItems.findIndex((item) => item.id === dragState.itemId)
    const sameParentMove = dragState.sourceParentId === TOOLBAR_FOLDER_ID && sourceIndex >= 0
    const orderedRects = toolbarItems
      .filter((item) => item.id !== dragState.itemId)
      .map((item) => {
        const node = toolbarItemRefs.current.get(item.id)
        if (!node) return null
        const rect = node.getBoundingClientRect()
        return {
          id: item.id,
          center: rect.left + rect.width / 2,
        }
      })
      .filter((item): item is { id: string; center: number } => Boolean(item))

    const finalIndex = resolveLinearInsertIndex(clientX, orderedRects)
    let requestedIndex = finalIndex
    if (sameParentMove && finalIndex > sourceIndex) {
      requestedIndex += 1
    }

    return {
      parentId: TOOLBAR_FOLDER_ID,
      index: requestedIndex,
      mode: 'insert',
    }
  }, [dragState, toolbarItems])

  const handleToolbarInsertDragOver = useCallback((event: React.DragEvent<HTMLElement>) => {
    if (!dragState || busy) return
    const target = resolveToolbarInsertTarget(event.clientX)
    if (!target) return
    handleDragOverTarget(target)(event)
  }, [busy, dragState, handleDragOverTarget, resolveToolbarInsertTarget])

  const handleToolbarInsertDrop = useCallback((event: React.DragEvent<HTMLElement>) => {
    const target = resolveToolbarInsertTarget(event.clientX)
    if (!target) {
      clearDragState()
      return
    }
    void handleDropToTarget(target)(event)
  }, [clearDragState, handleDropToTarget, resolveToolbarInsertTarget])

  const handleToolbarWheel = useCallback((event: WheelEvent<HTMLDivElement>) => {
    const scroller = toolbarScrollRef.current
    if (!scroller) return

    const maxScrollLeft = scroller.scrollWidth - scroller.clientWidth
    if (maxScrollLeft <= 1) return

    const dominantAxisDelta = Math.abs(event.deltaX) > Math.abs(event.deltaY) ? event.deltaX : event.deltaY
    const scrollDelta = normalizeWheelScrollDelta(dominantAxisDelta, event.deltaMode, scroller.clientWidth)
    if (Math.abs(scrollDelta) < 0.5) return

    const nextScrollLeft = Math.min(maxScrollLeft, Math.max(0, scroller.scrollLeft + scrollDelta))
    if (Math.abs(nextScrollLeft - scroller.scrollLeft) < 0.5) return

    event.preventDefault()
    scroller.scrollLeft = nextScrollLeft
  }, [])

  const renderContextMenu = () => {
    if (!contextMenu || !contextMenuItem) return null

    const position = clampContextMenuPosition(contextMenu.x, contextMenu.y)
    const isSystemContextFolder = contextMenuItem.type === 'folder' && isSystemFolder(contextMenuItem.id)

    const MenuButton = ({ onClick, icon: Icon, label, danger = false }: any) => (
      <button
        type="button"
        className={`flex w-full items-center gap-2 rounded-xl px-3 py-2 text-xs transition-[background-color,color,transform] duration-150 ease-[cubic-bezier(0.23,1,0.32,1)] active:scale-[0.99] ${danger ? 'browser-bookmark-menu-action--danger' : 'text-ide-text hover:bg-ide-hover/75'}`}
        onClick={(event) => {
          event.stopPropagation()
          onClick()
        }}
      >
        {Icon ? <Icon size={13} /> : null}
        <span>{label}</span>
      </button>
    )

    const Separator = () => <div className="my-1 h-px" style={{ backgroundColor: 'color-mix(in srgb, var(--viewport-divider) 58%, transparent)' }} />
    const closeAndRun = (action: () => void | Promise<void>) => {
      closeContextMenu()
      void action()
    }

    const menuContent = contextMenuItem.type === 'bookmark'
      ? (
        <>
          <MenuButton
            icon={Bookmark}
            label="Open bookmark"
            onClick={() => closeAndRun(() => handleNavigate(contextMenuItem.url))}
          />
          <MenuButton
            icon={Pencil}
            label="Edit bookmark"
            onClick={() => closeAndRun(() => handleEditBookmark(contextMenuItem))}
          />
          <MenuButton
            icon={Pencil}
            label="Rename bookmark"
            onClick={() => closeAndRun(async () => {
              await handleRenameItem(contextMenuItem)
            })}
          />
          <Separator />
          <MenuButton
            icon={Trash2}
            label="Delete bookmark"
            danger
            onClick={() => closeAndRun(async () => {
              await handleDeleteItem(contextMenuItem)
            })}
          />
        </>
      )
      : (
        <>
          <MenuButton
            icon={Folder}
            label={openFolderId === contextMenuItem.id ? 'Hide folder' : 'Open folder'}
            onClick={() => closeAndRun(() => toggleFolder(contextMenuItem.id))}
          />
          <MenuButton
            icon={BookmarkPlus}
            label="Save current page here"
            onClick={() => closeAndRun(async () => {
              await handleSaveCurrentPage(contextMenuItem.id)
            })}
          />
          <MenuButton
            icon={FolderPlus}
            label="New subfolder"
            onClick={() => closeAndRun(async () => {
              await handleCreateFolder(contextMenuItem.id)
            })}
          />
          {!isSystemContextFolder && (
            <>
              <Separator />
              <MenuButton
                icon={Pencil}
                label="Rename folder"
                onClick={() => closeAndRun(async () => {
                  await handleRenameItem(contextMenuItem)
                })}
              />
              <MenuButton
                icon={Trash2}
                label="Delete folder"
                danger
                onClick={() => closeAndRun(async () => {
                  await handleDeleteItem(contextMenuItem)
                })}
              />
            </>
          )}
        </>
      )

    return createPortal(
      <>
        <div
          className="fixed inset-0 z-[59]"
          onMouseDown={closeContextMenu}
          onContextMenu={(event) => {
            event.preventDefault()
            closeContextMenu()
          }}
        />
        <div
          ref={contextMenuRef}
          className="browser-bookmark-context-menu fixed z-[60] min-w-[220px] rounded-2xl border p-1"
          style={{ top: position.y, left: position.x }}
          onMouseDown={(event) => event.stopPropagation()}
          onClick={(event) => event.stopPropagation()}
          onContextMenu={(event) => {
            event.preventDefault()
            event.stopPropagation()
          }}
        >
          <div className="px-3 py-1.5 text-[11px] font-semibold uppercase tracking-[0.08em] text-ide-muted">
            {contextMenuItem.title}
          </div>
          <Separator />
          {menuContent}
        </div>
      </>,
      document.body
    )
  }

  if (incognito) {
    return (
      <div className="browser-bookmark-chrome browser-bookmark-chrome--incognito flex items-center justify-between gap-2 px-3 py-1.5 text-xs">
        <span>Bookmarks are disabled in incognito mode.</span>
      </div>
    )
  }

  return (
    <div
      ref={containerRef}
      className="browser-bookmark-chrome relative"
    >
      <div className="flex items-center justify-between gap-2 px-2.5 py-1.5">
        <div
          ref={toolbarScrollRef}
          className="flex min-w-0 flex-1 items-center gap-1.5 overflow-x-auto overflow-y-hidden"
          onWheel={handleToolbarWheel}
          onDragOver={handleToolbarInsertDragOver}
          onDrop={handleToolbarInsertDrop}
        >
          {loading && <span className="px-2 text-xs text-ide-muted">Loading bookmarks...</span>}
          {!loading && !toolbarItems.length && !error && (
            <span className="px-2 text-xs text-ide-muted">No bookmarks yet.</span>
          )}
          {!loading && toolbarRenderItems.map((item) => {
            if (item.type === 'bookmark') {
              const isActive = existingBookmark?.id === item.id
              const isDragged = draggedItemId === item.id
              return (
                <Fragment key={item.id}>
                  <button
                    ref={(node) => setToolbarItemRef(item.id, node)}
                    draggable={!busy}
                    onDragStart={!busy ? handleDragStart(item.id, TOOLBAR_FOLDER_ID) : undefined}
                    onDragEnd={!busy ? clearDragState : undefined}
                    onContextMenu={handleOpenContextMenu(item)}
                    onClick={() => handleNavigate(item.url)}
                    aria-current={isActive ? 'page' : undefined}
                    className={`flex shrink-0 items-center gap-1.5 rounded-full px-2.5 py-1.5 text-xs transition-[background-color,border-color,color,box-shadow,transform] duration-150 ease-[cubic-bezier(0.23,1,0.32,1)] active:scale-[0.98] ${
                      isActive
                        ? 'browser-bookmark-item--active'
                        : 'text-ide-muted hover:bg-ide-hover/75 hover:text-ide-text'
                    } ${isDragged ? 'opacity-40 ring-1 ring-[color-mix(in_oklch,var(--edge-selected)_64%,transparent)] bg-[var(--surface-control-hover)]' : ''}`}
                    title={item.url}
                  >
                    <BookmarkFavicon
                      key={`${item.url}:${item.faviconUrl || ''}`}
                      url={item.url}
                      faviconUrl={item.faviconUrl}
                      size={12}
                      className={isActive ? 'browser-bookmark-favicon--active rounded-[4px] p-[1px]' : ''}
                    />
                    <span className={`max-w-[160px] truncate ${isActive ? 'font-medium tracking-[0.01em]' : ''}`}>{item.title}</span>
                  </button>
                </Fragment>
              )
            }

            const isOpen = openFolderId === item.id
            const isDragged = draggedItemId === item.id
            const insideTarget = { parentId: item.id, index: item.children.length, mode: 'inside' as const, targetId: item.id }
            const insideActive = activeDropTargetKey === buildDropTargetKey(insideTarget)
            return (
              <Fragment key={item.id}>
                <div
                  ref={(node) => setToolbarItemRef(item.id, node)}
                  draggable={!busy}
                  onDragStart={!busy ? handleDragStart(item.id, TOOLBAR_FOLDER_ID) : undefined}
                  onDragEnd={!busy ? clearDragState : undefined}
                  onContextMenu={handleOpenContextMenu(item)}
                  onDragOver={(event) => {
                    const rect = event.currentTarget.getBoundingClientRect()
                    const relativeX = event.clientX - rect.left
                    if (relativeX > rect.width * 0.25 && relativeX < rect.width * 0.75) {
                      event.stopPropagation()
                      handleDragOverTarget(insideTarget)(event)
                      return
                    }
                  }}
                  onDrop={(event) => {
                    const rect = event.currentTarget.getBoundingClientRect()
                    const relativeX = event.clientX - rect.left
                    if (relativeX > rect.width * 0.25 && relativeX < rect.width * 0.75) {
                      event.stopPropagation()
                      void handleDropToTarget(insideTarget)(event)
                      return
                    }
                  }}
                  className={`rounded-full ${insideActive ? 'ring-1 ring-[color-mix(in_oklch,var(--edge-selected)_64%,transparent)] bg-[var(--surface-control-hover)]' : ''} ${isDragged ? 'opacity-40' : ''}`}
                >
                  <button
                    onClick={() => toggleFolder(item.id)}
                    className={`flex shrink-0 items-center gap-1.5 rounded-full px-2.5 py-1.5 text-xs transition-[background-color,color,box-shadow,transform] duration-150 ease-[cubic-bezier(0.23,1,0.32,1)] active:scale-[0.98] ${isOpen ? 'browser-bookmark-folder-trigger--open' : 'text-ide-muted hover:bg-ide-hover/75 hover:text-ide-text'}`}
                    title={`${item.title} · drag items here to move into this folder`}
                  >
                    <Folder size={12} className="browser-bookmark-folder-icon" />
                    <span className="max-w-[160px] truncate">{item.title}</span>
                    <ChevronDown size={12} />
                  </button>
                </div>
              </Fragment>
            )
          })}
        </div>

        <div className="flex shrink-0 items-center gap-1">
          {otherFolder && (
            <div
              onContextMenu={handleOpenContextMenu(otherFolder)}
              onDragOver={handleDragOverTarget({ parentId: OTHER_FOLDER_ID, index: otherFolder.children.length, mode: 'inside', targetId: OTHER_FOLDER_ID })}
              onDrop={handleDropToTarget({ parentId: OTHER_FOLDER_ID, index: otherFolder.children.length, mode: 'inside', targetId: OTHER_FOLDER_ID })}
              className={activeDropTargetKey === buildDropTargetKey({ parentId: OTHER_FOLDER_ID, index: otherFolder.children.length, mode: 'inside', targetId: OTHER_FOLDER_ID }) ? 'rounded-full ring-1 ring-[color-mix(in_oklch,var(--edge-selected)_64%,transparent)] bg-[var(--surface-control-hover)]' : 'rounded-full'}
            >
              <button
                onClick={() => toggleFolder(OTHER_FOLDER_ID)}
                disabled={!otherFolder}
                className={`flex items-center gap-1.5 rounded-full px-2.5 py-1.5 text-xs transition-[background-color,color,box-shadow,transform] duration-150 ease-[cubic-bezier(0.23,1,0.32,1)] active:scale-[0.98] ${openFolderId === OTHER_FOLDER_ID ? 'browser-bookmark-folder-trigger--open' : 'text-ide-muted hover:bg-ide-hover/75 hover:text-ide-text'} disabled:opacity-30`}
                title="Other Bookmarks"
              >
                <Folder size={12} className="browser-bookmark-folder-icon" />
                Other
              </button>
            </div>
          )}
          <button
            onClick={() => handleCreateFolder()}
            disabled={busy}
            className="inline-flex h-7 w-7 items-center justify-center rounded-full text-ide-muted transition-[background-color,color,transform] duration-150 ease-[cubic-bezier(0.23,1,0.32,1)] hover:text-ide-text active:scale-[0.97] disabled:opacity-30"
            title="New folder"
            aria-label="New folder"
          >
            <FolderPlus size={14} />
          </button>
          <button
            onClick={() => {
              if (existingBookmark) {
                void handleDeleteCurrentBookmark()
                return
              }
              void handleSaveCurrentPage()
            }}
            disabled={busy || !currentUrl}
            className={`inline-flex h-7 w-7 items-center justify-center rounded-full transition-[background-color,color,transform] duration-150 ease-[cubic-bezier(0.23,1,0.32,1)] active:scale-[0.97] ${existingBookmark ? 'browser-bookmark-save-toggle--active' : 'text-ide-muted hover:text-ide-text'} hover:bg-ide-hover/75 disabled:opacity-30`}
            title={existingBookmark ? 'Remove current page bookmark' : 'Save current page'}
            aria-label={existingBookmark ? 'Remove current page bookmark' : 'Save current page'}
          >
            <Star size={14} fill={existingBookmark ? 'currentColor' : 'none'} />
          </button>
        </div>
      </div>

      {error && (
        <div className="browser-bookmark-error flex items-center justify-between gap-2 border-t px-3 py-2 text-xs" style={{ borderColor: 'var(--viewport-divider)' }}>
          <span className="truncate">{error}</span>
          <button onClick={() => void loadBookmarks()} className="rounded px-2 py-1 text-ide-text hover:bg-ide-hover">
            Retry
          </button>
        </div>
      )}

      {openFolder && (
        <div
          className="browser-bookmark-folder-popover absolute left-2 top-full z-20 mt-2 w-[min(440px,calc(100%-16px))] overflow-hidden rounded-2xl border"
        >
          <div
            className="browser-bookmark-folder-popover__header flex items-start justify-between gap-3 px-3 py-3"
          >
            <div className="flex min-w-0 items-start gap-2.5">
              <span
                className="browser-bookmark-folder-popover__icon mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-xl border"
                aria-hidden="true"
              >
                <Folder size={15} />
              </span>
              <div className="min-w-0">
                <div className="flex min-w-0 items-center gap-2">
                  <div className="truncate text-sm font-medium text-ide-text">{currentFolderLabel}</div>
                  <span className="browser-bookmark-folder-count shrink-0 rounded-full border px-2 py-0.5 text-[10px] font-medium text-ide-muted">
                    {currentFolderItemCount} items
                  </span>
                </div>
              </div>
            </div>
            <div className="flex shrink-0 items-center gap-1">
              <button
                onClick={() => handleSaveCurrentPage(openFolder.id)}
                disabled={busy}
                className="rounded-lg p-1.5 text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text disabled:opacity-30"
                title="Save current page in this folder"
              >
                <BookmarkPlus size={14} />
              </button>
              <button
                onClick={() => handleCreateFolder(openFolder.id)}
                disabled={busy}
                className="rounded-lg p-1.5 text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text disabled:opacity-30"
                title="New subfolder"
              >
                <FolderPlus size={14} />
              </button>
            </div>
          </div>
          <div className="max-h-[380px] overflow-y-auto px-1 py-1.5">
            <BookmarkTree
              parentId={openFolder.id}
              nodes={openFolder.children}
              expandedFolderIds={expandedFolderIds}
              draggedItemId={draggedItemId}
              activeDropTargetKey={activeDropTargetKey}
              onToggleFolder={toggleFolder}
              onNavigate={handleNavigate}
              onCreateFolder={handleCreateFolder}
              onSaveCurrentPage={handleSaveCurrentPage}
              onRenameItem={handleRenameItem}
              onDeleteItem={handleDeleteItem}
              onDragStart={handleDragStart}
              onDragEnd={clearDragState}
              onDragOverTarget={handleDragOverTarget}
              onDropToTarget={handleDropToTarget}
              onOpenContextMenu={handleOpenContextMenu}
              isBusy={busy}
            />
          </div>
        </div>
      )}
      {renderContextMenu()}
      <BookmarkEditorModal
        key={`${editorRequest?.title || ''}:${editorRequest?.initialTitle || ''}:${editorRequest?.initialUrl || ''}`}
        open={editorRequest !== null}
        title={editorRequest?.title || ''}
        message={editorRequest?.message}
        initialTitle={editorRequest?.initialTitle || ''}
        initialUrl={editorRequest?.initialUrl || ''}
        confirmText={editorRequest?.confirmText || 'Save changes'}
        busy={busy}
        onClose={closeEditorRequest}
        onSubmit={async (value) => {
          if (!editorRequest) return
          await editorRequest.onSubmit(value)
        }}
      />
      <BookmarkInputModal
        key={`${inputRequest?.title || ''}:${inputRequest?.initialValue || ''}`}
        open={inputRequest !== null}
        title={inputRequest?.title || ''}
        message={inputRequest?.message}
        label={inputRequest?.label || ''}
        placeholder={inputRequest?.placeholder}
        initialValue={inputRequest?.initialValue || ''}
        confirmText={inputRequest?.confirmText || 'Save'}
        busy={busy}
        onClose={closeInputRequest}
        onSubmit={async (value) => {
          if (!inputRequest) return
          await inputRequest.onSubmit(value)
        }}
      />
    </div>
  )
}

export type {
  BookmarkFolderNode,
  BookmarkItemNode,
  BookmarkNode,
  BookmarkState,
}

export default memo(BrowserBookmarkBar)
