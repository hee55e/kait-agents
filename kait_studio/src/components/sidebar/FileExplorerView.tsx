import {
  memo,
  useCallback,
  useEffect,
  useRef,
  useState,
  type DragEvent,
  type HTMLAttributes,
} from 'react'
import {
  ChevronDown,
  Download,
  FilePlus,
  FolderPlus,
  HardDrive,
  Home,
  RefreshCw,
  Shield,
  Square,
} from 'lucide-react'
import { shallow } from 'zustand/shallow'

import apiClient from '../../api/client'
import useStore from '../../stores/useStore'
import { useSyncFocus, SyncTarget } from '../../hooks/useSyncFocus'
import {
  findItemByPath,
  isSameOrDescendantPath,
  normalizePath,
  type FileItem,
} from './fileExplorerTree'
import FileExplorerContextMenu from './FileExplorerContextMenu'
import FileExplorerTreePanel from './FileExplorerTreePanel'
import { resolveDirectoryActionTarget } from './fileExplorerContracts'
import { resolveFileBrowserParentPath } from '../../utils/fileBrowserPath'
import useFileExplorerContextMenu from './useFileExplorerContextMenu'
import useFileExplorerCrud from './useFileExplorerCrud'
import useFileExplorerData from './useFileExplorerData'
import useFileExplorerScopeMode from './useFileExplorerScopeMode'
import { resolveFilePathViewportOpenTarget } from '../viewport/filePathViewportOpenTarget'
import { applyViewportScopeState, type NormalizedViewportScope } from '../chat/core/viewportScope'
import { downloadEntriesAsZip, createTimestampSlug, sanitizeArchiveSegment } from '../../utils/exportArchive'
import { collectFileBrowserExportEntries } from '../../utils/fileBrowserExport'

export interface FileExplorerViewProps extends HTMLAttributes<HTMLDivElement> {
  isActive?: boolean
  viewportOpenScope?: NormalizedViewportScope | null
  onViewportOpen?: () => void
}

function getPathLabel(path: string): string {
  const normalized = path.replace(/\\/g, '/')
  const segments = normalized.split('/').filter(Boolean)
  return segments[segments.length - 1] || 'filesystem-export'
}

const FILE_EXPLORER_DRAG_MIME = 'application/x-kait-file-explorer-item'

function canMoveItemIntoDirectory(sourceItem: FileItem | null, targetItem: FileItem): boolean {
  if (!sourceItem || !targetItem.is_directory) return false

  const sourcePath = normalizePath(sourceItem.path)
  const targetPath = normalizePath(targetItem.path)
  if (!sourcePath || !targetPath) return false
  if (sourcePath === targetPath) return false

  const sourceParentPath = resolveFileBrowserParentPath(sourceItem.path)
  if (sourceParentPath && normalizePath(sourceParentPath) === targetPath) {
    return false
  }

  if (sourceItem.is_directory && isSameOrDescendantPath(targetPath, sourcePath)) {
    return false
  }

  return true
}

function resolveMovedPath(candidatePath: string, sourcePath: string, movedPath: string): string | null {
  const normalizedCandidatePath = normalizePath(candidatePath)
  const normalizedSourcePath = normalizePath(sourcePath)
  const normalizedMovedPath = normalizePath(movedPath)

  if (normalizedCandidatePath === normalizedSourcePath) {
    return normalizedMovedPath
  }

  if (!isSameOrDescendantPath(normalizedCandidatePath, normalizedSourcePath)) {
    return null
  }

  return `${normalizedMovedPath}${normalizedCandidatePath.slice(normalizedSourcePath.length)}`
}

function useStableEventCallback<T extends (...args: any[]) => unknown>(handler: T): T {
  const handlerRef = useRef(handler)

  useEffect(() => {
    handlerRef.current = handler
  }, [handler])

  return useCallback((...args: Parameters<T>) => handlerRef.current(...args), []) as T
}

function FileExplorerView({
  isActive = true,
  viewportOpenScope = null,
  onViewportOpen,
}: FileExplorerViewProps) {
  const { createViewportInstance, sidebarOpen, updateViewportState, viewportInstances } = useStore(
    (state) => ({
      createViewportInstance: state.createViewportInstance,
      sidebarOpen: state.sidebarOpen,
      updateViewportState: state.updateViewportState,
      viewportInstances: state.viewportInstances,
    }),
    shallow
  )

  useSyncFocus(SyncTarget.FILE_TREE, { auto: sidebarOpen && isActive })

  const containerRef = useRef<HTMLDivElement>(null)
  const treeScrollContainerRef = useRef<HTMLDivElement>(null)
  const invalidatedPathRef = useRef<((path: string) => void) | null>(null)
  const [showDriveSelector, setShowDriveSelector] = useState(false)
  const [selectionMode, setSelectionMode] = useState(false)
  const [selectedPaths, setSelectedPaths] = useState<Set<string>>(new Set())
  const [isExporting, setIsExporting] = useState(false)
  const draggedItemRef = useRef<FileItem | null>(null)
  const [draggedItem, setDraggedItem] = useState<FileItem | null>(null)
  const [dropTargetPath, setDropTargetPath] = useState<string | null>(null)
  const [movingPath, setMovingPath] = useState<string | null>(null)
  const {
    allowedRoots,
    hasAllowedRoots,
    isAllowedMode,
    reloadScopeConfig,
    setAllowedMode,
  } = useFileExplorerScopeMode()

  const {
    rootPath,
    parentPath,
    files,
    expandedFolders,
    loading,
    error,
    drives,
    selectedPath,
    setSelectedPath,
    visibleRows,
    rootPagination,
    isRootLoadingMore,
    fetchDirectory,
    handleRefresh,
    handleLoadMoreRoot,
    handleLoadMoreFolder,
    handleSelectDrive: selectDrive,
    handleToggleFolder,
    revealDirectoryTarget,
    handleGoUp,
    handleGoHome: goHome,
  } = useFileExplorerData({
    allowedRoots,
    isActive,
    onPathInvalidatedRef: invalidatedPathRef,
    scopeMode: isAllowedMode ? 'allowed' : 'filesystem',
  })

  const resolveDirectoryActionTargetPath = useCallback((requestedPath?: string | null) => (
    resolveDirectoryActionTarget({
      files,
      rootPath,
      selectedPath,
      requestedPath,
    }).directoryPath
  ), [files, rootPath, selectedPath])

  const {
    clipboard,
    creatingItem,
    renamingPath,
    setRenamingPath,
    setCreatingItem,
    handleDelete,
    handlePaste,
    handleMoveItem,
    handleNewFile,
    handleNewFolder,
    handleCreateSubmit,
    handleRenameSubmit,
    handleRenameCancel,
    handleCopy,
    handleCut,
  } = useFileExplorerCrud({
    containerRef,
    files,
    selectedPath,
    setSelectedPath,
    resolveDirectoryActionTargetPath,
    revealDirectoryTarget,
  })

  useEffect(() => {
    invalidatedPathRef.current = (path: string) => {
      setRenamingPath((prev) => (
        prev && isSameOrDescendantPath(prev, path)
          ? null
          : prev
      ))
    }

    return () => {
      invalidatedPathRef.current = null
    }
  }, [setRenamingPath])

  useEffect(() => {
    if (!selectionMode) {
      setSelectedPaths(new Set())
      return
    }

    setSelectedPaths((prev) => {
      const next = new Set<string>()
      for (const path of prev) {
        if (findItemByPath(files, path)) {
          next.add(normalizePath(path))
        }
      }
      return next.size === prev.size ? prev : next
    })
  }, [files, selectionMode])

  const {
    contextMenu,
    contextMenuItems,
    handleContextMenu,
    handleBackgroundContextMenu,
    closeContextMenu,
  } = useFileExplorerContextMenu({
    clipboard,
    setSelectedPath,
    resolveDirectoryActionTargetPath,
    handleNewFile,
    handleNewFolder,
    handleCopy,
    handleCut,
    handlePaste,
    handleDelete,
    setRenamingPath,
  })

  const handleSelectDrive = useCallback((drivePath: string) => {
    selectDrive(drivePath)
    setShowDriveSelector(false)
  }, [selectDrive])

  const handleToggleAllowedMode = useCallback(() => {
    if (!hasAllowedRoots) return
    setShowDriveSelector(false)
    setAllowedMode(!isAllowedMode)
  }, [hasAllowedRoots, isAllowedMode, setAllowedMode])

  const handleGoHome = useCallback(() => {
    setShowDriveSelector(false)
    goHome()
  }, [goHome])

  const rootOptions = isAllowedMode
    ? allowedRoots.map((path) => ({ name: path, path }))
    : drives
  const selectablePaths = visibleRows
    .filter((row) => row.kind === 'item')
    .map((row) => normalizePath(row.item.path))
  const allVisibleSelected = selectablePaths.length > 0
    && selectablePaths.every((path) => selectedPaths.has(path))
  const rootSelectorTitle = isAllowedMode
    ? 'Click to select allowed directory'
    : 'Click to select drive'
  const allowedModeTitle = hasAllowedRoots
    ? (isAllowedMode ? 'Showing allowed directories only' : 'View only allowed directories')
    : 'No allowed directories configured'

  const handleFileClick = useCallback((file: FileItem) => {
    const target = resolveFilePathViewportOpenTarget({
      path: file.path,
      fileName: file.name,
      fileSize: file.size,
    })

    const baseInitialState = target.slotType === 'file'
      ? { ...target.initialState, diff: null, diff_view_mode: null }
      : { ...target.initialState }
    const nextInitialState = viewportOpenScope
      ? applyViewportScopeState(baseInitialState, viewportOpenScope)
      : baseInitialState

    const viewportId = createViewportInstance(target.slotType, nextInitialState, target.title)
    if (viewportId) {
      updateViewportState(viewportId, { reload_nonce: Date.now() })
    }
    onViewportOpen?.()
  }, [createViewportInstance, onViewportOpen, updateViewportState, viewportOpenScope])

  const toggleSelectionMode = useCallback(() => {
    setSelectionMode((prev) => !prev)
  }, [])

  const handleToggleSelectedPath = useCallback((path: string) => {
    const normalized = normalizePath(path)
    setSelectedPaths((prev) => {
      const next = new Set(prev)
      if (next.has(normalized)) {
        next.delete(normalized)
      } else {
        next.add(normalized)
      }
      return next
    })
  }, [])

  const handleSelectAllVisible = useCallback(() => {
    setSelectedPaths((prev) => {
      if (allVisibleSelected) {
        const next = new Set(prev)
        for (const path of selectablePaths) next.delete(path)
        return next
      }
      const next = new Set(prev)
      for (const path of selectablePaths) next.add(path)
      return next
    })
  }, [allVisibleSelected, selectablePaths])

  const handleClearSelection = useCallback(() => {
    setSelectedPaths(new Set())
  }, [])

  const refreshOpenFileViewports = useCallback(() => {
    const nextReloadNonce = Date.now()
    viewportInstances.forEach((instance) => {
      if (instance.type !== 'file' && instance.type !== 'preview') return
      const instanceFilePath = typeof instance.state?.filePath === 'string'
        ? instance.state.filePath
        : typeof instance.state?.file_path === 'string'
          ? instance.state.file_path
          : null
      if (!instanceFilePath) return
      updateViewportState(instance.id, { reload_nonce: nextReloadNonce })
    })
  }, [updateViewportState, viewportInstances])

  const syncMovedOpenFileViewports = useCallback((sourcePath: string, movedPath: string) => {
    const nextReloadNonce = Date.now()

    viewportInstances.forEach((instance) => {
      if (instance.type !== 'file' && instance.type !== 'preview') return

      const instanceFilePath = typeof instance.state?.filePath === 'string'
        ? instance.state.filePath
        : typeof instance.state?.file_path === 'string'
          ? instance.state.file_path
          : null
      if (!instanceFilePath) return

      const nextFilePath = resolveMovedPath(instanceFilePath, sourcePath, movedPath)
      if (!nextFilePath) return

      const nextState: Record<string, unknown> = {
        filePath: nextFilePath,
        reload_nonce: nextReloadNonce,
      }

      if (instance.type === 'preview' || typeof instance.state?.file_path === 'string') {
        nextState.file_path = nextFilePath
      }

      updateViewportState(instance.id, nextState)
    })
  }, [updateViewportState, viewportInstances])

  const handleRefreshAll = useCallback(async () => {
    await handleRefresh()
    refreshOpenFileViewports()
  }, [handleRefresh, refreshOpenFileViewports])

  const handleExportSelected = useCallback(async () => {
    if (selectedPaths.size === 0 || isExporting) return

    setIsExporting(true)
    try {
      const entries = await collectFileBrowserExportEntries({
        selectedPaths: Array.from(selectedPaths),
        listDirectory: apiClient.listDirectory.bind(apiClient),
        readFileContent: apiClient.readFileContent.bind(apiClient),
      })

      const primaryLabel = selectedPaths.size === 1
        ? sanitizeArchiveSegment(getPathLabel(Array.from(selectedPaths)[0] || 'filesystem-export'))
        : 'filesystem-selection'

      await downloadEntriesAsZip({
        fileName: `${primaryLabel}-${createTimestampSlug()}.zip`,
        entries,
      })
    } finally {
      setIsExporting(false)
    }
  }, [isExporting, selectedPaths])

  const clearDragState = useCallback(() => {
    draggedItemRef.current = null
    setDraggedItem(null)
    setDropTargetPath(null)
  }, [])

  const resolveDropDirectoryPath = useCallback((targetItem: FileItem): string | null => (
    canMoveItemIntoDirectory(draggedItemRef.current, targetItem) ? targetItem.path : null
  ), [])

  const commitDropTargetPath = useCallback((targetDirectoryPath: string | null) => {
    setDropTargetPath((prev) => (
      normalizePath(prev ?? '') === normalizePath(targetDirectoryPath ?? '')
        ? prev
        : targetDirectoryPath
    ))
  }, [])

  const handleItemDragStart = useCallback((event: DragEvent<HTMLDivElement>, item: FileItem) => {
    if (movingPath) {
      event.preventDefault()
      return
    }

    draggedItemRef.current = item
    setDraggedItem(item)
    setDropTargetPath(null)
    setSelectedPath(item.path)
    event.dataTransfer.effectAllowed = 'move'
    event.dataTransfer.dropEffect = 'move'
    event.dataTransfer.setData(FILE_EXPLORER_DRAG_MIME, JSON.stringify({
      path: item.path,
      is_directory: item.is_directory,
      name: item.name,
    }))
    event.dataTransfer.setData('text/plain', item.path)
  }, [movingPath, setSelectedPath])

  const handleItemDragEnter = useCallback((event: DragEvent<HTMLDivElement>, item: FileItem) => {
    const targetDirectoryPath = resolveDropDirectoryPath(item)
    if (!targetDirectoryPath) return

    event.preventDefault()
    event.stopPropagation()
    event.dataTransfer.dropEffect = 'move'
    commitDropTargetPath(targetDirectoryPath)
  }, [commitDropTargetPath, resolveDropDirectoryPath])

  const handleItemDragOver = useCallback((event: DragEvent<HTMLDivElement>, item: FileItem) => {
    const targetDirectoryPath = resolveDropDirectoryPath(item)
    if (!targetDirectoryPath) {
      event.dataTransfer.dropEffect = 'none'
      return
    }

    event.preventDefault()
    event.stopPropagation()
    event.dataTransfer.dropEffect = 'move'
    commitDropTargetPath(targetDirectoryPath)
  }, [commitDropTargetPath, resolveDropDirectoryPath])

  const handleItemDragLeave = useCallback((event: DragEvent<HTMLDivElement>, item: FileItem) => {
    if (!item.is_directory) return
    const relatedTarget = event.relatedTarget as Node | null
    if (relatedTarget && event.currentTarget.contains(relatedTarget)) return

    setDropTargetPath((prev) => (
      prev && normalizePath(prev) === normalizePath(item.path)
        ? null
        : prev
    ))
  }, [])

  const handleItemDrop = useCallback((event: DragEvent<HTMLDivElement>, item: FileItem) => {
    event.preventDefault()
    event.stopPropagation()

    const targetDirectoryPath = resolveDropDirectoryPath(item)
    const sourceItem = draggedItemRef.current
    if (!sourceItem || !targetDirectoryPath || movingPath) {
      clearDragState()
      return
    }

    setMovingPath(sourceItem.path)
    setDropTargetPath(null)

    void (async () => {
      try {
        const result = await handleMoveItem(sourceItem.path, targetDirectoryPath)
        if (result?.new_path) {
          syncMovedOpenFileViewports(sourceItem.path, result.new_path)
          setSelectedPath(result.new_path)
        }
        await handleRefresh()
      } finally {
        setMovingPath(null)
        clearDragState()
      }
    })()
  }, [
    clearDragState,
    handleMoveItem,
    handleRefresh,
    movingPath,
    resolveDropDirectoryPath,
    setSelectedPath,
    syncMovedOpenFileViewports,
  ])

  const stableHandleItemDragStart = useStableEventCallback(handleItemDragStart)
  const stableHandleItemDragEnter = useStableEventCallback(handleItemDragEnter)
  const stableHandleItemDragOver = useStableEventCallback(handleItemDragOver)
  const stableHandleItemDragLeave = useStableEventCallback(handleItemDragLeave)
  const stableHandleItemDrop = useStableEventCallback(handleItemDrop)

  if (!sidebarOpen) return null

  return (
    <div
      ref={containerRef}
      tabIndex={0}
      className="panel-surface panel-surface-left flex flex-col h-full overflow-hidden outline-none"
      onContextMenu={handleBackgroundContextMenu}
    >
      <div className="panel-chrome space-y-2 px-4 py-3">
        <div className="flex items-center justify-between">
          <h2 className="flex items-baseline gap-1.5 text-sm font-semibold text-ide-text">
            Explorer
            <span className="text-[11px] font-normal tabular-nums">
              {rootPagination
                ? (files.length === rootPagination.total_items
                    ? files.length
                    : `${files.length}/${rootPagination.total_items}`)
                : files.length}
            </span>
          </h2>
          <div className="flex items-center gap-1">
            <button
              onClick={toggleSelectionMode}
              className={`btn-icon-sm ${selectionMode ? 'text-ide-accent bg-ide-hover' : ''}`}
              title="Toggle selection mode"
              aria-pressed={selectionMode}
            >
              <Square size={14} />
            </button>
            {selectionMode && (
              <button
                onClick={() => { void handleExportSelected() }}
                disabled={selectedPaths.size === 0 || isExporting}
                className="btn-icon-sm"
                title="Export selected"
              >
                <Download size={14} className={isExporting ? 'loading-spinner' : ''} />
              </button>
            )}
            <button onClick={() => handleNewFile()} className="btn-icon-sm" title="New File">
              <FilePlus size={14} />
            </button>
            <button onClick={() => handleNewFolder()} className="btn-icon-sm" title="New Folder">
              <FolderPlus size={14} />
            </button>
            <button onClick={handleGoHome} className="btn-icon-sm" title="Go to Home">
              <Home size={14} />
            </button>
            <button
              onClick={handleToggleAllowedMode}
              disabled={!hasAllowedRoots}
              className={`btn-icon-sm ${isAllowedMode ? 'text-ide-accent bg-ide-hover' : ''}`}
              title={allowedModeTitle}
              aria-pressed={isAllowedMode}
            >
              <Shield size={14} />
            </button>
            <button
              onClick={() => {
                void reloadScopeConfig()
                void handleRefreshAll()
              }}
              disabled={loading}
              className="btn-icon-sm"
              title="Refresh"
            >
              <RefreshCw size={14} className={loading ? 'loading-spinner' : ''} />
            </button>
          </div>
        </div>

        <div className="relative">
          {selectionMode && (
            <div className="mb-2 flex items-center gap-2 rounded-lg border border-ide-border/70 px-2 py-1 text-[11px] text-ide-muted">
              <button
                onClick={handleSelectAllVisible}
                className="rounded px-1.5 py-0.5 hover:bg-ide-hover hover:text-ide-text"
              >
                {allVisibleSelected ? 'Clear visible' : 'Select visible'}
              </button>
              <button
                onClick={handleClearSelection}
                className="rounded px-1.5 py-0.5 hover:bg-ide-hover hover:text-ide-text"
              >
                Clear all
              </button>
              <span className="ml-auto">{selectedPaths.size} selected</span>
            </div>
          )}
          <button
            onClick={() => setShowDriveSelector((prev) => !prev)}
            className="w-full flex items-center gap-1 text-xs text-ide-muted hover:text-ide-text hover:bg-ide-hover rounded px-2 py-1 transition-colors"
            title={rootSelectorTitle}
          >
            {isAllowedMode ? (
              <Shield size={12} className="flex-shrink-0" />
            ) : (
              <HardDrive size={12} className="flex-shrink-0" />
            )}
            <span className="truncate flex-1 text-left" title={rootPath || 'Root'}>
              {rootPath || '/'}
            </span>
            <ChevronDown
              size={12}
              className={`flex-shrink-0 transition-transform ${showDriveSelector ? 'rotate-180' : ''}`}
            />
          </button>

          {showDriveSelector && rootOptions.length > 0 && (
            <div className="absolute top-full left-0 right-0 mt-1 bg-ide-panel border border-ide-border rounded z-popover max-h-48 overflow-y-auto">
              {rootOptions.map((drive) => (
                <button
                  key={drive.path}
                  onClick={() => handleSelectDrive(drive.path)}
                  className="w-full flex items-center gap-2 px-3 py-2 text-xs text-ide-text hover:bg-ide-hover transition-colors"
                >
                  {isAllowedMode ? (
                    <Shield size={14} className="text-ide-accent" />
                  ) : (
                    <HardDrive size={14} className="text-ide-accent" />
                  )}
                  <span>{drive.name || drive.path}</span>
                </button>
              ))}
            </div>
          )}
        </div>
      </div>

      <FileExplorerTreePanel
        treeScrollContainerRef={treeScrollContainerRef}
        loading={loading}
        error={error}
        files={files}
        rootPath={rootPath}
        parentPath={parentPath}
        expandedFolders={expandedFolders}
        selectedPath={selectedPath}
        renamingPath={renamingPath}
        creatingItem={creatingItem}
        visibleRows={visibleRows}
        rootPagination={rootPagination}
        isRootLoadingMore={isRootLoadingMore}
        onRetry={() => { void fetchDirectory(rootPath) }}
        onGoUp={handleGoUp}
        onLoadMoreRoot={() => { void handleLoadMoreRoot() }}
        onLoadMoreFolder={handleLoadMoreFolder}
        onFileClick={handleFileClick}
        onToggleFolder={handleToggleFolder}
        onSelectPath={setSelectedPath}
        onContextMenu={handleContextMenu}
        selectionMode={selectionMode}
        selectedPaths={selectedPaths}
        onToggleSelectedPath={handleToggleSelectedPath}
        draggingPath={draggedItem?.path ?? null}
        dropTargetPath={dropTargetPath}
        movingPath={movingPath}
        onItemDragStart={stableHandleItemDragStart}
        onItemDragEnter={stableHandleItemDragEnter}
        onItemDragOver={stableHandleItemDragOver}
        onItemDragLeave={stableHandleItemDragLeave}
        onItemDrop={stableHandleItemDrop}
        onItemDragEnd={clearDragState}
        onRenameSubmit={handleRenameSubmit}
        onRenameCancel={handleRenameCancel}
        onCreateSubmit={handleCreateSubmit}
        onCreateCancel={() => setCreatingItem(null)}
        onBackgroundContextMenu={handleBackgroundContextMenu}
      />

      {clipboard && (
        <div className="panel-footer text-xs text-ide-muted flex items-center justify-end">
          <span className="text-ide-accent text-[10px]">
            {clipboard.isCut ? 'Cut' : 'Copied'}: {getPathLabel(clipboard.path)}
          </span>
        </div>
      )}

      {contextMenu && (
        <FileExplorerContextMenu
          x={contextMenu.x}
          y={contextMenu.y}
          onClose={closeContextMenu}
          items={contextMenuItems}
        />
      )}
    </div>
  )
}

export default memo(FileExplorerView)
