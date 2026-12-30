import {
  createElement,
  memo,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type DragEvent,
  type ElementType,
  type KeyboardEvent,
  type MouseEvent,
  type RefObject,
} from 'react'
import {
  AlertCircle,
  Check,
  ChevronDown,
  ChevronRight,
  File,
  FileCode,
  FileImage,
  FileJson,
  FileText,
  Folder,
  FolderOpen,
  RefreshCw,
  Square,
} from 'lucide-react'

import VirtualizedList from '../common/VirtualizedList'
import type { CreatingItemState } from './fileExplorerContracts'
import {
  insertCreateRow,
  normalizePath,
  type FileItem,
  type FileTreeRow,
  type PaginationState,
} from './fileExplorerTree'

const FILE_TREE_ROW_HEIGHT = 30

const FILE_ICONS: Record<string, ElementType> = {
  js: FileCode,
  jsx: FileCode,
  ts: FileCode,
  tsx: FileCode,
  py: FileCode,
  java: FileCode,
  cpp: FileCode,
  c: FileCode,
  h: FileCode,
  go: FileCode,
  rs: FileCode,
  rb: FileCode,
  php: FileCode,
  cs: FileCode,
  swift: FileCode,
  kt: FileCode,
  json: FileJson,
  yaml: FileText,
  yml: FileText,
  xml: FileText,
  toml: FileText,
  md: FileText,
  txt: FileText,
  log: FileText,
  csv: FileText,
  png: FileImage,
  jpg: FileImage,
  jpeg: FileImage,
  gif: FileImage,
  svg: FileImage,
  webp: FileImage,
  ico: FileImage,
  bmp: FileImage,
}

interface FileExplorerTreePanelProps {
  treeScrollContainerRef: RefObject<HTMLDivElement | null>
  loading: boolean
  error: string | null
  files: FileItem[]
  rootPath: string
  parentPath: string | null
  expandedFolders: ReadonlySet<string>
  selectedPath: string | null
  renamingPath: string | null
  creatingItem: CreatingItemState | null
  visibleRows: FileTreeRow[]
  rootPagination: PaginationState | undefined
  isRootLoadingMore: boolean
  onRetry: () => void
  onGoUp: () => void
  onLoadMoreRoot: () => void
  onLoadMoreFolder: (folderPath: string) => Promise<void>
  onFileClick: (file: FileItem) => void
  onToggleFolder: (path: string) => Promise<void>
  onSelectPath: (path: string) => void
  onContextMenu: (event: MouseEvent, item: FileItem) => void
  selectionMode?: boolean
  selectedPaths?: ReadonlySet<string>
  onToggleSelectedPath?: (path: string) => void
  draggingPath?: string | null
  dropTargetPath?: string | null
  movingPath?: string | null
  onItemDragStart?: (event: DragEvent<HTMLDivElement>, item: FileItem) => void
  onItemDragEnter?: (event: DragEvent<HTMLDivElement>, item: FileItem) => void
  onItemDragOver?: (event: DragEvent<HTMLDivElement>, item: FileItem) => void
  onItemDragLeave?: (event: DragEvent<HTMLDivElement>, item: FileItem) => void
  onItemDrop?: (event: DragEvent<HTMLDivElement>, item: FileItem) => void
  onItemDragEnd?: (event: DragEvent<HTMLDivElement>) => void
  onRenameSubmit: (path: string, newName: string) => Promise<void>
  onRenameCancel: () => void
  onCreateSubmit: (name: string) => Promise<void>
  onCreateCancel: () => void
  onBackgroundContextMenu: (event: MouseEvent<HTMLDivElement>) => void
}

function getFileIcon(filename: string): ElementType {
  const ext = filename.split('.').pop()?.toLowerCase()
  return (ext && FILE_ICONS[ext]) || File
}

function formatFileSize(bytes: number): string {
  if (bytes === 0) return '0 B'
  const k = 1024
  const sizes = ['B', 'KB', 'MB', 'GB']
  const i = Math.floor(Math.log(bytes) / Math.log(k))
  return `${parseFloat((bytes / Math.pow(k, i)).toFixed(1))} ${sizes[i]}`
}

interface InlineInputProps {
  initialValue?: string
  onSubmit: (value: string) => void | Promise<void>
  onCancel: () => void
  isFolder?: boolean
}

function InlineInput({ initialValue = '', onSubmit, onCancel, isFolder }: InlineInputProps) {
  const [value, setValue] = useState(initialValue)
  const inputRef = useRef<HTMLInputElement>(null)
  const submittedRef = useRef(false)

  useEffect(() => {
    inputRef.current?.focus()
    inputRef.current?.select()
  }, [])

  const handleSubmit = useCallback(() => {
    if (submittedRef.current) return
    if (!value.trim()) {
      onCancel()
      return
    }
    submittedRef.current = true
    void onSubmit(value.trim())
  }, [onCancel, onSubmit, value])

  const handleKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === 'Enter') {
      event.preventDefault()
      handleSubmit()
      return
    }

    if (event.key === 'Escape') {
      event.preventDefault()
      submittedRef.current = true
      onCancel()
    }
  }

  const handleBlur = () => {
    setTimeout(() => {
      if (!submittedRef.current) {
        handleSubmit()
      }
    }, 10)
  }

  return (
    <div className="flex items-center gap-1 py-0.5 px-1 rounded">
      {isFolder ? (
        <Folder size={14} className="text-ide-accent flex-shrink-0" />
      ) : (
        <File size={14} className="text-ide-muted flex-shrink-0" />
      )}
      <input
        ref={inputRef}
        type="text"
        value={value}
        onChange={(event) => setValue(event.target.value)}
        onKeyDown={handleKeyDown}
        onBlur={handleBlur}
        className="flex-1 bg-transparent text-sm text-ide-text border border-ide-accent rounded px-1 py-0.5 outline-none min-w-0"
        placeholder={isFolder ? 'New folder...' : 'New file...'}
      />
    </div>
  )
}

interface FileTreeItemProps {
  item: FileItem
  depth: number
  isExpanded: boolean
  isSelected: boolean
  isRenaming: boolean
  selectionMode?: boolean
  isChecked?: boolean
  onToggleSelectedPath?: (path: string) => void
  isDragging?: boolean
  isDropTarget?: boolean
  isMoving?: boolean
  onItemDragStart?: (event: DragEvent<HTMLDivElement>, item: FileItem) => void
  onItemDragEnter?: (event: DragEvent<HTMLDivElement>, item: FileItem) => void
  onItemDragOver?: (event: DragEvent<HTMLDivElement>, item: FileItem) => void
  onItemDragLeave?: (event: DragEvent<HTMLDivElement>, item: FileItem) => void
  onItemDrop?: (event: DragEvent<HTMLDivElement>, item: FileItem) => void
  onItemDragEnd?: (event: DragEvent<HTMLDivElement>) => void
  onFileClick: (file: FileItem) => void
  onToggleFolder: (path: string) => Promise<void>
  onSelectPath: (path: string) => void
  onContextMenu: (event: MouseEvent, item: FileItem) => void
  onRenameSubmit: (path: string, newName: string) => Promise<void>
  onRenameCancel: () => void
}

const FileTreeItem = memo(function FileTreeItem({
  item,
  depth,
  isExpanded,
  isSelected,
  isRenaming,
  selectionMode = false,
  isChecked = false,
  onToggleSelectedPath,
  isDragging = false,
  isDropTarget = false,
  isMoving = false,
  onItemDragStart,
  onItemDragEnter,
  onItemDragOver,
  onItemDragLeave,
  onItemDrop,
  onItemDragEnd,
  onFileClick,
  onToggleFolder,
  onSelectPath,
  onContextMenu,
  onRenameSubmit,
  onRenameCancel,
}: FileTreeItemProps) {
  const isFolder = item.is_directory
  const isDraggable = !isRenaming && !isMoving
  const iconClassName = `flex-shrink-0 ${isFolder
    ? (isSelected || isDropTarget ? 'text-ide-accent' : 'text-ide-accent/90')
    : isSelected
      ? 'text-ide-text'
      : 'text-ide-muted group-hover:text-ide-text'
  }`

  const handleClick = (event: MouseEvent) => {
    event.stopPropagation()
    onSelectPath(item.path)
    if (selectionMode) {
      onToggleSelectedPath?.(item.path)
      return
    }
    if (isFolder) {
      void onToggleFolder(item.path)
      return
    }
    onFileClick(item)
  }

  const handleDisclosureClick = (event: MouseEvent<HTMLSpanElement>) => {
    if (!isFolder) return
    event.stopPropagation()
    void onToggleFolder(item.path)
  }

  const handleContextMenu = (event: MouseEvent) => {
    event.preventDefault()
    event.stopPropagation()
    onSelectPath(item.path)
    onContextMenu(event, item)
  }

  if (isRenaming) {
    return (
      <div style={{ paddingLeft: `${depth * 10 + 8}px` }}>
        <InlineInput
          initialValue={item.name}
          onSubmit={(newName) => onRenameSubmit(item.path, newName)}
          onCancel={onRenameCancel}
          isFolder={isFolder}
        />
      </div>
    )
  }

  return (
    <div
      onClick={handleClick}
      onContextMenu={handleContextMenu}
      draggable={isDraggable}
      onDragStart={(event) => onItemDragStart?.(event, item)}
      onDragEnter={(event) => onItemDragEnter?.(event, item)}
      onDragOver={(event) => onItemDragOver?.(event, item)}
      onDragLeave={(event) => onItemDragLeave?.(event, item)}
      onDrop={(event) => onItemDrop?.(event, item)}
      onDragEnd={onItemDragEnd}
      aria-expanded={isFolder ? isExpanded : undefined}
      aria-grabbed={isDragging ? true : undefined}
      data-path={item.path}
      data-node-type={isFolder ? 'directory' : 'file'}
      data-selected={isSelected ? 'true' : 'false'}
      data-dragging={isDragging ? 'true' : 'false'}
      data-drop-target={isDropTarget ? 'true' : 'false'}
      className={`
        w-full rounded-md border overlay-anchor overlay-anchor--interactive overlay-anchor--pad-end-xs flex items-center gap-1 py-1 px-2 text-left text-xs transition-colors group cursor-pointer cursor-grab active:cursor-grabbing
        ${isSelected
          ? 'border-ide-accent/40 bg-ide-accent/24 text-ide-text'
          : isFolder
            ? 'border-transparent text-ide-text hover:bg-ide-hover active:bg-ide-accent/10'
            : 'border-transparent text-ide-muted hover:text-ide-text hover:bg-ide-hover active:bg-ide-accent/10'
        }
        ${isDragging ? 'opacity-45 scale-[0.99]' : ''}
        ${isMoving ? 'opacity-60 pointer-events-none' : ''}
        ${isDropTarget ? 'border-ide-accent/70 bg-ide-accent/18 text-ide-text ring-1 ring-ide-accent/30' : ''}
      `}
      style={{ paddingLeft: `${depth * 10 + 8}px` }}
    >
      {isFolder ? (
        <span
          className="w-4 h-4 flex items-center justify-center flex-shrink-0"
          role="button"
          aria-label={isExpanded ? `Collapse ${item.name}` : `Expand ${item.name}`}
          onClick={handleDisclosureClick}
        >
          {isExpanded ? (
            <ChevronDown size={12} className="text-ide-muted" />
          ) : (
            <ChevronRight size={12} className="text-ide-muted" />
          )}
        </span>
      ) : (
        <span className="w-4" />
      )}

      {selectionMode ? (
        <span
          className="w-4 h-4 flex items-center justify-center flex-shrink-0 rounded-sm border border-ide-border/70"
          role="checkbox"
          aria-checked={isChecked}
          onClick={(event) => {
            event.stopPropagation()
            onSelectPath(item.path)
            onToggleSelectedPath?.(item.path)
          }}
        >
          {isChecked ? <Check size={11} className="text-ide-accent" /> : <Square size={10} className="text-ide-muted" />}
        </span>
      ) : null}

      {isFolder
        ? createElement(isExpanded ? FolderOpen : Folder, {
          size: 14,
          className: iconClassName,
        })
        : createElement(getFileIcon(item.name), {
          size: 14,
          className: iconClassName,
        })}

      <span className="truncate flex-1">{item.name}</span>

      {!isFolder && item.size !== undefined && (
        <span className="overlay-meta-label overlay-meta-label--end-middle overlay-reveal text-2xs text-ide-muted">
          {formatFileSize(item.size)}
        </span>
      )}
    </div>
  )
})

function FileExplorerTreePanel({
  treeScrollContainerRef,
  loading,
  error,
  files,
  rootPath,
  parentPath,
  expandedFolders,
  selectedPath,
  renamingPath,
  creatingItem,
  visibleRows,
  rootPagination,
  isRootLoadingMore,
  onRetry,
  onGoUp,
  onLoadMoreRoot,
  onLoadMoreFolder,
  onFileClick,
  onToggleFolder,
  onSelectPath,
  onContextMenu,
  selectionMode = false,
  selectedPaths = new Set<string>(),
  onToggleSelectedPath,
  draggingPath = null,
  dropTargetPath = null,
  movingPath = null,
  onItemDragStart,
  onItemDragEnter,
  onItemDragOver,
  onItemDragLeave,
  onItemDrop,
  onItemDragEnd,
  onRenameSubmit,
  onRenameCancel,
  onCreateSubmit,
  onCreateCancel,
  onBackgroundContextMenu,
}: FileExplorerTreePanelProps) {
  const normalizedSelectedPath = useMemo(
    () => (selectedPath ? normalizePath(selectedPath) : null),
    [selectedPath]
  )
  const normalizedRenamingPath = useMemo(
    () => (renamingPath ? normalizePath(renamingPath) : null),
    [renamingPath]
  )
  const normalizedDraggingPath = useMemo(
    () => (draggingPath ? normalizePath(draggingPath) : null),
    [draggingPath]
  )
  const normalizedDropTargetPath = useMemo(
    () => (dropTargetPath ? normalizePath(dropTargetPath) : null),
    [dropTargetPath]
  )
  const normalizedMovingPath = useMemo(
    () => (movingPath ? normalizePath(movingPath) : null),
    [movingPath]
  )

  const displayRows = useMemo(
    () => insertCreateRow(visibleRows, creatingItem, rootPath),
    [creatingItem, rootPath, visibleRows]
  )

  useEffect(() => {
    if (!normalizedSelectedPath) return

    const selectedRowIndex = displayRows.findIndex((row) => (
      row.kind === 'item' && row.normalizedPath === normalizedSelectedPath
    ))
    if (selectedRowIndex < 0) return

    const scrollContainer = treeScrollContainerRef.current
    if (!scrollContainer) return

    const rowTop = selectedRowIndex * FILE_TREE_ROW_HEIGHT
    const rowBottom = rowTop + FILE_TREE_ROW_HEIGHT
    const visibleTop = scrollContainer.scrollTop
    const visibleBottom = visibleTop + scrollContainer.clientHeight

    if (rowTop < visibleTop) {
      scrollContainer.scrollTop = Math.max(0, rowTop - FILE_TREE_ROW_HEIGHT)
      return
    }

    if (rowBottom > visibleBottom) {
      scrollContainer.scrollTop = Math.max(0, rowBottom - scrollContainer.clientHeight + FILE_TREE_ROW_HEIGHT)
    }
  }, [displayRows, normalizedSelectedPath, treeScrollContainerRef])

  const renderVisibleRow = useCallback((row: FileTreeRow) => {
    if (row.kind === 'create') {
      return (
        <div key={row.key} className="px-2 py-0.5" style={{ paddingLeft: `${row.depth * 10 + 8}px` }}>
          <InlineInput
            onSubmit={onCreateSubmit}
            onCancel={onCreateCancel}
            isFolder={row.itemType === 'folder'}
          />
        </div>
      )
    }

    if (row.kind === 'load_more') {
      return (
        <button
          key={row.key}
          onClick={() => { void onLoadMoreFolder(row.parentPath) }}
          disabled={row.isLoading}
          className="w-full flex items-center gap-1.5 py-1 px-2 text-left text-xs text-ide-muted hover:text-ide-text hover:bg-ide-hover transition-colors"
          style={{ paddingLeft: `${row.depth * 10 + 8}px` }}
        >
          <span className="w-4" />
          <span>
            {row.isLoading
              ? 'Loading...'
              : `Load more (${row.childCount}/${row.totalItems})`}
          </span>
        </button>
      )
    }

    const { item, depth, normalizedPath } = row

    return (
      <FileTreeItem
        key={row.key}
        item={item}
        depth={depth}
        isExpanded={expandedFolders.has(normalizedPath)}
        isSelected={normalizedSelectedPath === normalizedPath}
        isRenaming={normalizedRenamingPath === normalizedPath}
        selectionMode={selectionMode}
        isChecked={selectedPaths.has(normalizedPath)}
        onToggleSelectedPath={onToggleSelectedPath}
        isDragging={normalizedDraggingPath === normalizedPath}
        isDropTarget={item.is_directory && normalizedDropTargetPath === normalizedPath}
        isMoving={normalizedMovingPath === normalizedPath}
        onItemDragStart={onItemDragStart}
        onItemDragEnter={onItemDragEnter}
        onItemDragOver={onItemDragOver}
        onItemDragLeave={onItemDragLeave}
        onItemDrop={onItemDrop}
        onItemDragEnd={onItemDragEnd}
        onFileClick={onFileClick}
        onToggleFolder={onToggleFolder}
        onSelectPath={onSelectPath}
        onContextMenu={onContextMenu}
        onRenameSubmit={onRenameSubmit}
        onRenameCancel={onRenameCancel}
      />
    )
  }, [
    expandedFolders,
    normalizedDraggingPath,
    normalizedDropTargetPath,
    normalizedMovingPath,
    normalizedRenamingPath,
    normalizedSelectedPath,
    onContextMenu,
    onCreateCancel,
    onCreateSubmit,
    onFileClick,
    onItemDragEnd,
    onItemDragEnter,
    onItemDragLeave,
    onItemDragOver,
    onItemDragStart,
    onItemDrop,
    onLoadMoreFolder,
    onRenameCancel,
    onRenameSubmit,
    onSelectPath,
    onToggleFolder,
    onToggleSelectedPath,
    selectedPaths,
    selectionMode,
  ])

  return (
    <div ref={treeScrollContainerRef} className="flex-1 overflow-y-auto scrollbar-thin">
      {loading && files.length === 0 ? (
        <div className="flex items-center justify-center py-8">
          <RefreshCw size={16} className="loading-spinner text-ide-muted" />
        </div>
      ) : error ? (
        <div className="flex flex-col items-center justify-center py-8 px-4 text-center">
          <AlertCircle size={24} className="text-red-400 mb-2" />
          <div className="text-sm text-red-400 mb-2">Failed to load</div>
          <div className="text-xs text-ide-muted mb-3">{error}</div>
          <button onClick={onRetry} className="btn-primary-sm">
            Retry
          </button>
        </div>
      ) : (
        <div className="py-1">
          {parentPath && (
            <button
              onClick={onGoUp}
              className="w-full flex items-center gap-1.5 py-1 px-2 text-left text-xs text-ide-muted hover:text-ide-text hover:bg-ide-hover transition-colors"
            >
              <span className="w-4" />
              <Folder size={14} className="text-ide-muted" />
              <span>..</span>
            </button>
          )}

          {files.length === 0 && !creatingItem ? (
            <div className="flex flex-col items-center justify-center py-8 px-4 text-center text-ide-muted">
              <Folder size={24} className="mb-2 opacity-50" />
              <div className="text-sm">Empty directory</div>
            </div>
          ) : (
            <VirtualizedList
              items={displayRows}
              itemHeight={FILE_TREE_ROW_HEIGHT}
              overscan={10}
              threshold={120}
              scrollContainerRef={treeScrollContainerRef}
              renderItem={renderVisibleRow}
            />
          )}

          {rootPagination?.has_more && (
            <button
              onClick={onLoadMoreRoot}
              disabled={isRootLoadingMore}
              className="w-full flex items-center gap-1.5 py-1 px-2 text-left text-xs text-ide-muted hover:text-ide-text hover:bg-ide-hover transition-colors"
            >
              <span className="w-4" />
              <span>
                {isRootLoadingMore
                  ? 'Loading...'
                  : `Load more (${files.length}/${rootPagination.total_items})`}
              </span>
            </button>
          )}

          <div className="h-32" onContextMenu={onBackgroundContextMenu} />
        </div>
      )}
    </div>
  )
}

export default memo(FileExplorerTreePanel)
