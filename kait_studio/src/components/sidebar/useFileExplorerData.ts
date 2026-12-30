import {
  startTransition,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type Dispatch,
  type MutableRefObject,
  type SetStateAction,
} from 'react'

import apiClient from '../../api/client'
import {
  isFileBrowserPathWithinRoots,
  resolveAllowedFileBrowserParentPath,
  resolveFileBrowserAllowedHomePath,
} from '../../utils/fileBrowserPath'
import {
  SyncTarget,
  useSyncSubscription,
  type SyncEvent,
} from '../../hooks/useSyncFocus'
import {
  appendItemsPreservingChildren,
  buildFileItemsFromListing,
  buildVisibleRows,
  findItemByPath,
  isSameOrDescendantPath,
  mergeItemsPreservingChildren,
  normalizePath,
  pruneExpandedFolders,
  removeItemByPath,
  replaceChildrenAtPath,
  toPaginationState,
  type DriveInfo,
  type FileItem,
  type FileTreeRow,
  type PaginationState,
} from './fileExplorerTree'
import type { FileExplorerScopeMode } from './fileExplorerContracts'

const DEFAULT_PAGE_SIZE = 200
const REFRESH_DEBOUNCE_MS = 2000
const INCLUDE_HIDDEN_FILES = true

interface UseFileExplorerDataParams {
  allowedRoots?: readonly string[]
  isActive?: boolean
  onPathInvalidatedRef?: MutableRefObject<((path: string) => void) | null>
  scopeMode?: FileExplorerScopeMode
}

interface FileExplorerNavigateDetail {
  path?: string
  selectPath?: string
}

interface UseFileExplorerDataResult {
  rootPath: string
  parentPath: string | null
  files: FileItem[]
  expandedFolders: ReadonlySet<string>
  loading: boolean
  error: string | null
  drives: DriveInfo[]
  selectedPath: string | null
  setSelectedPath: Dispatch<SetStateAction<string | null>>
  visibleRows: FileTreeRow[]
  rootPagination: PaginationState | undefined
  isRootLoadingMore: boolean
  fetchDirectory: (path?: string, options?: { append?: boolean }) => Promise<void>
  handleRefresh: () => Promise<void>
  handleLoadMoreRoot: () => Promise<void>
  handleLoadMoreFolder: (folderPath: string) => Promise<void>
  handleSelectDrive: (drivePath: string) => void
  handleToggleFolder: (folderPath: string) => Promise<void>
  revealDirectoryTarget: (directoryPath: string) => Promise<void>
  handleGoUp: () => void
  handleGoHome: () => void
}

export default function useFileExplorerData({
  allowedRoots = [],
  isActive = true,
  onPathInvalidatedRef,
  scopeMode = 'filesystem',
}: UseFileExplorerDataParams = {}): UseFileExplorerDataResult {
  const [rootPath, setRootPath] = useState('')
  const [parentPath, setParentPath] = useState<string | null>(null)
  const [files, setFiles] = useState<FileItem[]>([])
  const [expandedFolders, setExpandedFolders] = useState<Set<string>>(new Set())
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [drives, setDrives] = useState<DriveInfo[]>([])
  const [paginationByPath, setPaginationByPath] = useState<Record<string, PaginationState>>({})
  const [loadingMorePaths, setLoadingMorePaths] = useState<Set<string>>(new Set())
  const [selectedPath, setSelectedPath] = useState<string | null>(null)

  const filesRef = useRef<FileItem[]>([])
  const rootPathRef = useRef(rootPath)
  const expandedFoldersRef = useRef(expandedFolders)
  const paginationRef = useRef<Record<string, PaginationState>>({})
  const allowedRootsRef = useRef(allowedRoots)
  const scopeModeRef = useRef(scopeMode)
  const rootRequestSeqRef = useRef(0)
  const folderRequestSeqRef = useRef<Map<string, number>>(new Map())
  const lastRefreshRef = useRef<number>(Date.now())
  const isAllowedScope = scopeMode === 'allowed' && allowedRoots.length > 0

  allowedRootsRef.current = allowedRoots
  scopeModeRef.current = scopeMode

  useEffect(() => {
    filesRef.current = files
  }, [files])

  useEffect(() => {
    rootPathRef.current = rootPath
  }, [rootPath])

  useEffect(() => {
    expandedFoldersRef.current = expandedFolders
  }, [expandedFolders])

  useEffect(() => {
    paginationRef.current = paginationByPath
  }, [paginationByPath])

  const resetTreeState = useCallback((nextSelectedPath: string | null = null) => {
    const nextExpandedFolders = new Set<string>()
    expandedFoldersRef.current = nextExpandedFolders
    startTransition(() => {
      setExpandedFolders(nextExpandedFolders)
      setSelectedPath(nextSelectedPath)
    })
  }, [])

  const setPathLoading = useCallback((path: string, isPathLoading: boolean) => {
    setLoadingMorePaths((prev) => {
      const next = new Set(prev)
      if (isPathLoading) {
        next.add(path)
      } else {
        next.delete(path)
      }
      return next
    })
  }, [])

  const isPathAllowed = useCallback((path: string): boolean => {
    if (scopeModeRef.current !== 'allowed' || allowedRootsRef.current.length === 0) {
      return true
    }
    return isFileBrowserPathWithinRoots(path, allowedRootsRef.current)
  }, [])

  const resolveAllowedHomePath = useCallback((currentPath: string): string => {
    if (scopeModeRef.current !== 'allowed' || allowedRootsRef.current.length === 0) {
      return ''
    }
    return resolveFileBrowserAllowedHomePath(currentPath, allowedRootsRef.current)
      ?? allowedRootsRef.current[0]
      ?? ''
  }, [])

  const resolveDirectoryTargetPath = useCallback((path?: string): string | null => {
    const hasExplicitPath = path !== undefined

    if (scopeModeRef.current !== 'allowed' || allowedRootsRef.current.length === 0) {
      return hasExplicitPath ? path ?? '' : rootPathRef.current
    }

    if (hasExplicitPath) {
      if (!path) {
        return resolveAllowedHomePath(rootPathRef.current)
      }
      return isFileBrowserPathWithinRoots(path, allowedRootsRef.current) ? path : null
    }

    if (rootPathRef.current && isFileBrowserPathWithinRoots(rootPathRef.current, allowedRootsRef.current)) {
      return rootPathRef.current
    }

    return resolveAllowedHomePath(rootPathRef.current)
  }, [resolveAllowedHomePath])

  const fetchDirectory = useCallback(async (path?: string, options: { append?: boolean } = {}) => {
    const targetPath = resolveDirectoryTargetPath(path)
    if (targetPath === null) return

    const isAppend = options.append === true
    const requestId = rootRequestSeqRef.current + 1
    rootRequestSeqRef.current = requestId
    const requestedPathKey = normalizePath(targetPath)

    if (!isAppend) {
      setLoading(true)
      setError(null)
    }

    try {
      const currentPagination = paginationRef.current[requestedPathKey]
      const nextOffset = isAppend
        ? (currentPagination?.offset ?? 0) + (currentPagination?.limit ?? DEFAULT_PAGE_SIZE)
        : 0

      const data = await apiClient.listDirectory(targetPath || null, {
        limit: DEFAULT_PAGE_SIZE,
        offset: nextOffset,
        include_hidden: INCLUDE_HIDDEN_FILES,
        sort_by: 'name',
        sort_order: 'asc',
        group_directories: true,
        include_size: true,
      })

      if (!data || requestId !== rootRequestSeqRef.current) return

      const items = buildFileItemsFromListing(data)
      const nextRootPath = data.current_path || targetPath
      if (nextRootPath && !isPathAllowed(nextRootPath)) return

      const normalizedKey = normalizePath(nextRootPath)
      const pagination = toPaginationState(data, items.length)
      const shouldClampParentPath =
        scopeModeRef.current === 'allowed' && allowedRootsRef.current.length > 0
      const nextParentPath = shouldClampParentPath
        ? resolveAllowedFileBrowserParentPath(nextRootPath, data.parent_path ?? null, allowedRootsRef.current)
        : data.parent_path ?? null

      rootPathRef.current = nextRootPath

      startTransition(() => {
        setRootPath(nextRootPath)
        setParentPath(nextParentPath)
        setFiles((prev) => (
          isAppend
            ? appendItemsPreservingChildren(prev, items)
            : mergeItemsPreservingChildren(prev, items)
        ))
        setPaginationByPath((prev) => ({ ...prev, [normalizedKey]: pagination }))
      })
    } catch (err: unknown) {
      if (requestId !== rootRequestSeqRef.current) return
      console.error('Failed to fetch directory:', err)
      const errorObj = err as { response?: { data?: { detail?: string } }; message?: string }
      if (!isAppend) {
        setError(errorObj.response?.data?.detail || errorObj.message || 'Failed to load directory')
        setParentPath(null)
        setFiles([])
      }
    } finally {
      if (!isAppend && requestId === rootRequestSeqRef.current) {
        setLoading(false)
      }
    }
  }, [isPathAllowed, resolveDirectoryTargetPath])

  const fetchDrives = useCallback(async () => {
    try {
      const data = await apiClient.listDrives()
      setDrives(Array.isArray(data) ? data : [])
    } catch (err) {
      console.error('Failed to fetch drives:', err)
      setDrives([])
    }
  }, [])

  const fetchFolderContents = useCallback(async (folderPath: string, options: { append?: boolean } = {}) => {
    if (!isPathAllowed(folderPath)) return

    const isAppend = options.append === true
    const normalizedKey = normalizePath(folderPath)
    const requestSeq = (folderRequestSeqRef.current.get(normalizedKey) || 0) + 1
    folderRequestSeqRef.current.set(normalizedKey, requestSeq)

    if (isAppend) {
      setPathLoading(normalizedKey, true)
    }

    try {
      const currentPagination = paginationRef.current[normalizedKey]
      const nextOffset = isAppend
        ? (currentPagination?.offset ?? 0) + (currentPagination?.limit ?? DEFAULT_PAGE_SIZE)
        : 0

      const data = await apiClient.listDirectory(folderPath, {
        limit: DEFAULT_PAGE_SIZE,
        offset: nextOffset,
        include_hidden: INCLUDE_HIDDEN_FILES,
        sort_by: 'name',
        sort_order: 'asc',
        group_directories: true,
        include_size: true,
      })

      if (!data) return
      if (folderRequestSeqRef.current.get(normalizedKey) !== requestSeq) return
      if (!isSameOrDescendantPath(folderPath, rootPathRef.current)) return
      if (data.current_path && !isPathAllowed(data.current_path)) return

      const children = buildFileItemsFromListing(data)
      const pagination = toPaginationState(data, children.length)

      startTransition(() => {
        setFiles((prevFiles) => replaceChildrenAtPath(prevFiles, folderPath, children, { append: isAppend }))
        setPaginationByPath((prev) => ({ ...prev, [normalizedKey]: pagination }))
      })
    } catch (err: unknown) {
      const errorObj = err as { response?: { status: number } }
      if (errorObj.response?.status === 404) {
        setExpandedFolders((prev) => {
          const next = pruneExpandedFolders(prev, folderPath)
          expandedFoldersRef.current = next
          return next
        })
      } else {
        console.error(`Failed to refresh folder contents for ${folderPath}:`, err)
      }
    } finally {
      if (isAppend && folderRequestSeqRef.current.get(normalizedKey) === requestSeq) {
        setPathLoading(normalizedKey, false)
      }
    }
  }, [isPathAllowed, setPathLoading])

  const handleRefresh = useCallback(async () => {
    const activeRootPath = rootPathRef.current
    await fetchDirectory(activeRootPath)

    const expandedPaths = Array.from(expandedFoldersRef.current)
      .filter((path) => isSameOrDescendantPath(path, rootPathRef.current))

    await Promise.all(expandedPaths.map((path) => fetchFolderContents(path)))
  }, [fetchDirectory, fetchFolderContents])

  const handleLoadMoreRoot = useCallback(async () => {
    const normalizedKey = normalizePath(rootPath)
    if (loadingMorePaths.has(normalizedKey)) return
    setPathLoading(normalizedKey, true)
    await fetchDirectory(rootPath, { append: true })
    setPathLoading(normalizedKey, false)
  }, [fetchDirectory, loadingMorePaths, rootPath, setPathLoading])

  const handleLoadMoreFolder = useCallback(async (folderPath: string) => {
    const normalizedKey = normalizePath(folderPath)
    if (loadingMorePaths.has(normalizedKey)) return
    await fetchFolderContents(folderPath, { append: true })
  }, [fetchFolderContents, loadingMorePaths])

  useEffect(() => {
    void fetchDirectory()
    void fetchDrives()
  }, [fetchDirectory, fetchDrives])

  useEffect(() => {
    if (!isAllowedScope) return

    const currentRootPath = rootPathRef.current
    if (currentRootPath && isFileBrowserPathWithinRoots(currentRootPath, allowedRoots)) {
      return
    }

    const nextRootPath = resolveFileBrowserAllowedHomePath(currentRootPath, allowedRoots) ?? allowedRoots[0]
    if (!nextRootPath) return

    rootPathRef.current = nextRootPath
    resetTreeState()

    startTransition(() => {
      setRootPath(nextRootPath)
      setParentPath(null)
      setFiles([])
      setError(null)
    })

    void fetchDirectory(nextRootPath)
  }, [allowedRoots, fetchDirectory, isAllowedScope, resetTreeState])

  useEffect(() => {
    const handleNavigate = (event: Event) => {
      const customEvent = event as CustomEvent<FileExplorerNavigateDetail>
      const targetPath = typeof customEvent.detail?.path === 'string' ? customEvent.detail.path : ''
      const selectPath = typeof customEvent.detail?.selectPath === 'string' ? customEvent.detail.selectPath : ''
      if (!targetPath) return
      if (!isPathAllowed(targetPath)) return
      if (selectPath && !isPathAllowed(selectPath)) return

      const nextSelectedPath = selectPath || targetPath
      void fetchDirectory(targetPath)
      resetTreeState(nextSelectedPath)
    }

    window.addEventListener('kait:file-explorer:navigate', handleNavigate as EventListener)
    return () => {
      window.removeEventListener('kait:file-explorer:navigate', handleNavigate as EventListener)
    }
  }, [fetchDirectory, isPathAllowed, resetTreeState])

  useEffect(() => {
    const refreshIfVisible = () => {
      if (!isActive) return
      const now = Date.now()
      if (now - lastRefreshRef.current <= REFRESH_DEBOUNCE_MS) return
      lastRefreshRef.current = now
      void handleRefresh()
    }

    const handleVisibilityChange = () => {
      if (document.visibilityState === 'visible') {
        refreshIfVisible()
      }
    }

    document.addEventListener('visibilitychange', handleVisibilityChange)
    window.addEventListener('focus', refreshIfVisible)

    return () => {
      document.removeEventListener('visibilitychange', handleVisibilityChange)
      window.removeEventListener('focus', refreshIfVisible)
    }
  }, [handleRefresh, isActive])

  useEffect(() => {
    if (!isActive) return
    const now = Date.now()
    if (now - lastRefreshRef.current <= REFRESH_DEBOUNCE_MS) return
    lastRefreshRef.current = now
    void handleRefresh()
  }, [handleRefresh, isActive])

  const handleSyncEvent = useCallback((event: SyncEvent) => {
    const eventType = typeof event?.eventType === 'string' ? event.eventType : ''
    const action = typeof event?.action === 'string' ? event.action : ''

    if (action === 'refresh') {
      lastRefreshRef.current = Date.now()
      void handleRefresh()
      return
    }

    const rawChangedPath = typeof event.data === 'object' && event.data !== null && 'path' in event.data
      ? (event.data as { path?: string }).path
      : event.resource_id

    if (!rawChangedPath) {
      void handleRefresh()
      return
    }

    const changedPath = normalizePath(rawChangedPath)
    if (!isPathAllowed(changedPath)) return

    const normalizedRootPath = normalizePath(rootPathRef.current)
    const lastSeparatorIndex = changedPath.lastIndexOf('/')
    const changedParentPath = lastSeparatorIndex > -1 ? changedPath.substring(0, lastSeparatorIndex) : ''
    const isDirectoryDeleted =
      eventType === 'directory_deleted' ||
      (action === 'deleted' && typeof event.data === 'object' && event.data !== null && 'type' in event.data
        ? (event.data as { type?: string }).type === 'directory'
        : false)

    if (isDirectoryDeleted) {
      setExpandedFolders((prev) => {
        const next = pruneExpandedFolders(prev, changedPath)
        expandedFoldersRef.current = next
        return next
      })
    }

    if (changedParentPath === normalizedRootPath || !changedParentPath) {
      void fetchDirectory(rootPathRef.current)
    } else if (expandedFoldersRef.current.has(changedParentPath)) {
      void fetchFolderContents(changedParentPath)
    }

    if (action === 'deleted' || eventType === 'directory_deleted' || eventType === 'file_deleted') {
      startTransition(() => {
        setFiles((prev) => removeItemByPath(prev, changedPath))
        setSelectedPath((prev) => (
          prev && isSameOrDescendantPath(prev, changedPath)
            ? null
            : prev
        ))
      })
      onPathInvalidatedRef?.current?.(changedPath)
    }

    lastRefreshRef.current = Date.now()
  }, [fetchDirectory, fetchFolderContents, handleRefresh, isPathAllowed, onPathInvalidatedRef])

  useSyncSubscription(SyncTarget.FILE_TREE, handleSyncEvent)

  const handleSelectDrive = useCallback((drivePath: string) => {
    if (!isPathAllowed(drivePath)) return
    void fetchDirectory(drivePath)
    resetTreeState()
  }, [fetchDirectory, isPathAllowed, resetTreeState])

  const revealDirectoryTarget = useCallback(async (directoryPath: string) => {
    if (!isPathAllowed(directoryPath)) return

    const normalizedDirectoryPath = normalizePath(directoryPath)
    if (!normalizedDirectoryPath || normalizedDirectoryPath === normalizePath(rootPathRef.current)) {
      return
    }

    setExpandedFolders((prev) => {
      if (prev.has(normalizedDirectoryPath)) {
        return prev
      }
      const next = new Set(prev)
      next.add(normalizedDirectoryPath)
      expandedFoldersRef.current = next
      return next
    })

    const folder = findItemByPath(filesRef.current, directoryPath)
    if (folder && !folder.children) {
      await fetchFolderContents(directoryPath)
    }
  }, [fetchFolderContents, isPathAllowed])

  const handleToggleFolder = useCallback(async (folderPath: string) => {
    if (!isPathAllowed(folderPath)) return

    const normalizedFolderPath = normalizePath(folderPath)
    setExpandedFolders((prev) => {
      const next = new Set(prev)
      if (next.has(normalizedFolderPath)) {
        next.delete(normalizedFolderPath)
      } else {
        next.add(normalizedFolderPath)
      }
      expandedFoldersRef.current = next
      return next
    })

    const folder = findItemByPath(filesRef.current, normalizedFolderPath)
    if (folder && !folder.children) {
      await fetchFolderContents(folderPath)
    }
  }, [fetchFolderContents, isPathAllowed])

  const handleGoHome = useCallback(() => {
    void fetchDirectory('')
    resetTreeState()
  }, [fetchDirectory, resetTreeState])

  const effectiveParentPath = useMemo(() => (
    isAllowedScope
      ? resolveAllowedFileBrowserParentPath(rootPath, parentPath, allowedRoots)
      : parentPath
  ), [allowedRoots, isAllowedScope, parentPath, rootPath])

  const handleGoUp = useCallback(() => {
    if (!effectiveParentPath) return
    void fetchDirectory(effectiveParentPath)
    resetTreeState()
  }, [effectiveParentPath, fetchDirectory, resetTreeState])

  const visibleRows = useMemo(
    () => buildVisibleRows(files, expandedFolders, paginationByPath, loadingMorePaths),
    [expandedFolders, files, loadingMorePaths, paginationByPath]
  )
  const normalizedRootKey = useMemo(() => normalizePath(rootPath), [rootPath])
  const rootPagination = paginationByPath[normalizedRootKey]
  const isRootLoadingMore = loadingMorePaths.has(normalizedRootKey)

  return {
    rootPath,
    parentPath: effectiveParentPath,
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
    handleSelectDrive,
    handleToggleFolder,
    revealDirectoryTarget,
    handleGoUp,
    handleGoHome,
  }
}
