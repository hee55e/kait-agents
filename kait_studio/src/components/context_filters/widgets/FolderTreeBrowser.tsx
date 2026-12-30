import {
  createElement,
  startTransition,
  useState,
  useEffect,
  useCallback,
  useMemo,
  useRef,
  type ChangeEvent,
  type MouseEvent,
} from 'react'
import {
  // ChevronDown,
  // ChevronRight,
  Folder,
  // FolderOpen,
  FileText,
  FileCode,
  FileJson,
  FileType,
  Database,
  HardDrive,
  Home,
  RefreshCw,
  Search,
  X,
  Check,
  ArrowUp,
  CheckSquare,
  Square,
  type LucideIcon,
} from 'lucide-react'
import clsx from 'clsx'
import apiClient from '../../../api/client'
import { loadWorkspaceDrivesCached } from '../../../resources/workspaceDiscoveryResource'
import VirtualizedList from '../../common/VirtualizedList'
import {
  normalizeFileBrowserPath,
  resolveFileBrowserParentPath,
} from '../../../utils/fileBrowserPath'

/** File type configuration */
interface FileTypeConfig {
  extensions: string[]
  icon: LucideIcon
  color: string
}

/** Directory info */
interface DirectoryInfo {
  name: string
  path: string
}

/** File info */
interface FileInfo {
  name: string
  path: string
  size?: number
}

/** Drive info */
interface DriveInfo {
  name: string
  path: string
}

/** File type info result */
interface FileTypeInfo {
  icon: LucideIcon
  color: string
  extension: string
}

// 파일 타입별 아이콘 및 색상 매핑
const FILE_TYPE_CONFIG: Record<string, FileTypeConfig> = {
  code: {
    extensions: ['js', 'jsx', 'ts', 'tsx', 'py', 'java', 'c', 'cpp', 'go', 'rs', 'rb', 'php', 'swift', 'kt'],
    icon: FileCode,
    color: 'text-blue-400'
  },
  config: {
    extensions: ['json', 'yaml', 'yml', 'toml', 'ini', 'env', 'xml', 'conf'],
    icon: FileJson,
    color: 'text-amber-400'
  },
  docs: {
    extensions: ['md', 'txt', 'rst', 'doc', 'docx', 'pdf'],
    icon: FileType,
    color: 'text-green-400'
  },
  data: {
    extensions: ['csv', 'sql', 'db', 'sqlite', 'xlsx', 'xls'],
    icon: Database,
    color: 'text-purple-400'
  }
}

// 파일 확장자로 타입 Info 가져오기
const getFileTypeInfo = (filename: string): FileTypeInfo => {
  const ext = filename.split('.').pop()?.toLowerCase() || ''
  for (const [, config] of Object.entries(FILE_TYPE_CONFIG)) {
    if (config.extensions.includes(ext)) {
      return { ...config, extension: ext }
    }
  }
  return { icon: FileText, color: 'text-ide-muted', extension: ext }
}

/** Browser mode */
type BrowserMode = 'file' | 'folder' | 'both'
type BrowserApiMode = 'file-browser' | 'workspace'

/** Component props */
interface FolderTreeBrowserProps {
  mode?: BrowserMode
  multiple?: boolean
  value?: string | string[]
  onChange?: (value: string | string[] | null) => void
  rootPath?: string | null
  extensions?: string[] | null
  onCurrentPathChange?: ((path: string) => void) | null
  apiMode?: BrowserApiMode
}

/** Folder item props */
interface FolderItemProps {
  item: DirectoryInfo
  isSelected: boolean
  canSelect: boolean
  onSelect: () => void
  onNavigate: () => void
}

/** File item props */
interface FileItemProps {
  item: FileInfo
  isSelected: boolean
  onSelect: () => void
}

type BrowserRow =
  | { kind: 'directory'; item: DirectoryInfo }
  | { kind: 'file'; item: FileInfo }

function isNonEmptyFileBrowserPath(value: unknown): value is string {
  return typeof value === 'string' && value.length > 0
}

function normalizeSelectedFileBrowserValues(
  value: string | string[] | undefined,
  multiple: boolean,
): string[] {
  const normalizedValues = (
    Array.isArray(value)
      ? value
      : isNonEmptyFileBrowserPath(value)
        ? [value]
        : []
  ).filter(isNonEmptyFileBrowserPath)

  return multiple ? normalizedValues : normalizedValues.slice(0, 1)
}

/**
 * FolderTreeBrowser - 파일/폴더 트리 탐색 컴포넌트
 *
 * 기능:
 * - 드라이브/루트 Select
 * - 폴더 트리 탐색
 * - 파일/폴더 체크박스 Select (다중)
 * - Search 필터링
 * - Select된 항목 목록 표시
 *
 * Props:
 * - mode: 'file' | 'folder' | 'both' (Select 가능 타입)
 * - multiple: boolean (다중 Select 여부)
 * - value: string | string[] (Select된 Path)
 * - onChange: (value) => void
 * - rootPath: string (시작 Path, Select)
 * - extensions: string[] (파일 확장자 필터, mode='file' 시)
 * - onCurrentPathChange: (path) => void (현재 탐색 Path 변경 콜백)
 */
function FolderTreeBrowser({
  mode = 'both',
  multiple = true,
  value,
  onChange,
  rootPath = null,
  extensions = null,
  onCurrentPathChange = null,
  apiMode = 'file-browser',
}: FolderTreeBrowserProps) {
  const [currentPath, setCurrentPath] = useState(rootPath || '')
  const [parentPath, setParentPath] = useState<string | null>(null)
  const [directories, setDirectories] = useState<DirectoryInfo[]>([])
  const [files, setFiles] = useState<FileInfo[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  // const [expandedFolders, setExpandedFolders] = useState<Record<string, boolean>>({})
  const [searchQuery, setSearchQuery] = useState('')
  const [drives, setDrives] = useState<DriveInfo[]>([])
  const listViewportRef = useRef<HTMLDivElement>(null)
  const requestSeqRef = useRef(0)

  // Select된 항목 (배열로 정규화)
  const selectedPaths = useMemo(
    () => normalizeSelectedFileBrowserValues(value, multiple),
    [multiple, value]
  )
  const normalizedSelectedPaths = useMemo(
    () => new Set(selectedPaths.map((path) => normalizeFileBrowserPath(path))),
    [selectedPaths]
  )

  const loadDrives = useCallback(async () => {
    try {
      const result = apiMode === 'workspace'
        ? await loadWorkspaceDrivesCached()
        : await apiClient.listDrives()
      setDrives(result)
    } catch (err) {
      console.error('Failed to load drives:', err)
    }
  }, [apiMode])

  const loadDirectory = useCallback(async (path: string | null) => {
    const requestId = requestSeqRef.current + 1
    requestSeqRef.current = requestId
    setLoading(true)
    setError(null)

    try {
      const result = apiMode === 'workspace'
        ? await apiClient.listWorkspaceDirectory(path)
        : await apiClient.listDirectory(path)
      if (requestId !== requestSeqRef.current) return

      const newPath = result.current_path
      const nextParentPath = resolveFileBrowserParentPath(newPath, result.parent_path)

      startTransition(() => {
        setCurrentPath(newPath)
        setParentPath(nextParentPath)
        setDirectories(Array.isArray(result.directories) ? result.directories : [])
        setFiles(Array.isArray(result.files) ? result.files : [])
      })

      // 현재 Path 변경 콜백 호출
      if (onCurrentPathChange) {
        onCurrentPathChange(newPath)
      }
    } catch (err: unknown) {
      if (requestId !== requestSeqRef.current) return
      const errorMessage = err instanceof Error ? err.message : 'Failed to load directory'
      setError(errorMessage)
      console.error('Failed to load directory:', err)
    } finally {
      if (requestId === requestSeqRef.current) {
        setLoading(false)
      }
    }
  }, [onCurrentPathChange, apiMode])

  // 드라이브 목록 로드 (Windows)
  useEffect(() => {
    void loadDrives()
  }, [loadDrives])

  // 초기 Path 로드
  useEffect(() => {
    if (rootPath) {
      void loadDirectory(rootPath)
    } else {
      void loadDirectory(null)
    }
  }, [rootPath, loadDirectory])

  const handleFolderClick = useCallback((folderPath: string) => {
    void loadDirectory(folderPath)
  }, [loadDirectory])

  /* const handleFolderExpand = useCallback((folderPath: string, e: MouseEvent) => {
    e.stopPropagation()
    setExpandedFolders(prev => ({
      ...prev,
      [folderPath]: !prev[folderPath],
    }))
  }, []) */

  const handleSelect = useCallback((itemPath: string, isDir: boolean) => {
    // 모드에 따라 Select 가능 여부 체크
    if (mode === 'file' && isDir) return
    if (mode === 'folder' && !isDir) return

    if (multiple) {
      const normalizedItemPath = normalizeFileBrowserPath(itemPath)
      const selectedIndex = selectedPaths.findIndex((path) => (
        normalizeFileBrowserPath(path) === normalizedItemPath
      ))
      if (selectedIndex > -1) {
        onChange?.(selectedPaths.filter((_, index) => index !== selectedIndex))
      } else {
        onChange?.([...selectedPaths, itemPath])
      }
    } else {
      onChange?.(itemPath)
    }
  }, [mode, multiple, selectedPaths, onChange])

  const handleNavigateUp = useCallback(() => {
    if (!parentPath) return
    void loadDirectory(parentPath)
  }, [parentPath, loadDirectory])

  const handleDriveSelect = useCallback((drivePath: string) => {
    void loadDirectory(drivePath)
  }, [loadDirectory])

  const handleGoToRoot = useCallback(() => {
    requestSeqRef.current += 1
    setCurrentPath('')
    setParentPath(null)
    setDirectories([])
    setFiles([])
    setError(null)
    setLoading(false)
  }, [])

  const handleRemoveSelected = useCallback((itemPath: string) => {
    if (multiple) {
      const normalizedTargetPath = normalizeFileBrowserPath(itemPath)
      onChange?.(selectedPaths.filter((path) => normalizeFileBrowserPath(path) !== normalizedTargetPath))
    } else {
      onChange?.(null)
    }
  }, [multiple, selectedPaths, onChange])

  // Search 필터링
  const filteredDirectories = directories.filter((directory) =>
    directory.name.toLowerCase().includes(searchQuery.toLowerCase())
  )
  const filteredFiles = files.filter(f => {
    const matchesSearch = f.name.toLowerCase().includes(searchQuery.toLowerCase())
    const matchesExtension = !extensions || extensions.length === 0 ||
      extensions.some(ext => f.name.toLowerCase().endsWith(ext.toLowerCase()))
    return matchesSearch && matchesExtension
  })

  // Select All 가능한 항목들
  const selectableItems = useMemo(() => {
    const items: string[] = []
    if (mode !== 'file') {
      items.push(...filteredDirectories.map(d => d.path))
    }
    if (mode !== 'folder') {
      items.push(...filteredFiles.map(f => f.path))
    }
    return items
  }, [mode, filteredDirectories, filteredFiles])

  // Select All/Clear
  const handleSelectAll = useCallback(() => {
    if (!multiple) return

    const allSelected = selectableItems.every((path) => (
      normalizedSelectedPaths.has(normalizeFileBrowserPath(path))
    ))
    if (allSelected) {
      // 현재 보이는 항목들만 Clear
      const selectablePathSet = new Set(selectableItems.map((path) => normalizeFileBrowserPath(path)))
      onChange?.(selectedPaths.filter((path) => !selectablePathSet.has(normalizeFileBrowserPath(path))))
    } else {
      // 현재 보이는 항목들 모두 Select
      const newPaths = [...new Set([...selectedPaths, ...selectableItems])]
      onChange?.(newPaths)
    }
  }, [multiple, normalizedSelectedPaths, selectableItems, selectedPaths, onChange])

  const allSelected = selectableItems.length > 0 && selectableItems.every((path) => (
    normalizedSelectedPaths.has(normalizeFileBrowserPath(path))
  ))
  const someSelected = selectableItems.some((path) => (
    normalizedSelectedPaths.has(normalizeFileBrowserPath(path))
  ))
  const browserRows = useMemo<BrowserRow[]>(() => ([
    ...filteredDirectories.map((item) => ({ kind: 'directory' as const, item })),
    ...filteredFiles.map((item) => ({ kind: 'file' as const, item })),
  ]), [filteredDirectories, filteredFiles])

  const renderBrowserRow = useCallback((row: BrowserRow) => {
    if (row.kind === 'directory') {
      return (
        <FolderItem
          key={row.item.path}
          item={row.item}
          isSelected={normalizedSelectedPaths.has(normalizeFileBrowserPath(row.item.path))}
          canSelect={mode !== 'file'}
          onSelect={() => handleSelect(row.item.path, true)}
          onNavigate={() => handleFolderClick(row.item.path)}
        />
      )
    }

    return (
      <FileItem
        key={row.item.path}
        item={row.item}
        isSelected={normalizedSelectedPaths.has(normalizeFileBrowserPath(row.item.path))}
        onSelect={() => handleSelect(row.item.path, false)}
      />
    )
  }, [handleFolderClick, handleSelect, mode, normalizedSelectedPaths])

  return (
    <div className="flex flex-col h-full bg-ide-bg rounded-lg border border-ide-border overflow-hidden">
      {/* 헤더: Path 표시 + Search */}
      <div className="p-2 border-b border-ide-border/50 space-y-2">
        {/* 현재 Path */}
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={handleGoToRoot}
            className="p-1.5 rounded"
            title="deurabeu Select"
          >
            <Home size={14} />
          </button>
          <button
            type="button"
            onClick={handleNavigateUp}
            disabled={!parentPath}
            className="p-1.5 rounded disabled:opacity-30"
            title="sangwi Folder"
          >
            <ArrowUp size={14} />
          </button>
          <div className="flex-1 px-2 py-1 rounded text-xs text-ide-text truncate">
            {currentPath || 'deurabeu Select'}
          </div>
          <button
            type="button"
            onClick={() => {
              if (currentPath) {
                void loadDirectory(currentPath)
              } else {
                void loadDrives()
              }
            }}
            className="p-1.5 rounded"
            title="Refresh"
          >
            <RefreshCw size={14} className={loading ? 'animate-spin' : ''} />
          </button>
        </div>

        {/* Search + Select All */}
        <div className="flex items-center gap-2">
          <div className="relative flex-1">
            <Search size={12} className="absolute left-2 top-1/2 -translate-y-1/2 text-ide-muted" />
            <input
              type="text"
              value={searchQuery}
              onChange={(e: ChangeEvent<HTMLInputElement>) => setSearchQuery(e.target.value)}
              placeholder="Search files..."
              className="w-full pl-7 pr-2 py-1.5 text-xs bg-ide-panel border border-ide-border/50 rounded focus:outline-none focus:border-ide-accent"
            />
          </div>
          {/* Select All 버튼 (다중 Select 모드일 때만) */}
          {multiple && selectableItems.length > 0 && (
            <button
              type="button"
              onClick={handleSelectAll}
              className="flex items-center gap-1 px-2 py-1.5 text-2xs text-ide-accent rounded transition-colors whitespace-nowrap"
              title={allSelected ? 'Clear All' : 'Select All'}
            >
              {allSelected ? <CheckSquare size={14} /> : someSelected ? <CheckSquare size={14} className="opacity-50" /> : <Square size={14} />}
              <span>{selectableItems.length}</span>
            </button>
          )}
        </div>
      </div>

      {/* 드라이브 목록 (루트일 때) */}
      {!currentPath && drives.length > 0 && (
        <div className="p-2 border-b border-ide-border/50">
          <div className="text-2xs text-ide-muted mb-1.5 uppercase">deurabeu</div>
          <div className="flex flex-wrap gap-1.5">
            {drives.map((drive) => (
              <button
                type="button"
                key={drive.path}
                onClick={() => handleDriveSelect(drive.path)}
                className="flex items-center gap-1.5 px-2 py-1 bg-ide-panel rounded text-xs"
              >
                <HardDrive size={12} className="text-ide-accent" />
                <span>{drive.name}</span>
              </button>
            ))}
          </div>
        </div>
      )}

      {/* 에러 표시 */}
      {error && (
        <div className="p-2 bg-red-500/10 text-red-400 text-xs">
          {error}
        </div>
      )}

      {/* 폴더/파일 트리 */}
      <div ref={listViewportRef} className="flex-1 overflow-y-auto p-2">
        {loading ? (
          <div className="flex items-center justify-center py-8 text-ide-muted">
            <RefreshCw size={16} className="animate-spin mr-2" />
            <span className="text-xs">Loading...</span>
          </div>
        ) : (
          browserRows.length === 0 ? (
            <div className="text-center py-8 text-ide-muted text-xs">
              {searchQuery ? 'No search results found' : 'bin Folder'}
            </div>
          ) : (
            <VirtualizedList
              items={browserRows}
              itemHeight={34}
              overscan={8}
              threshold={80}
              scrollContainerRef={listViewportRef}
              renderItem={renderBrowserRow}
            />
          )
        )}
      </div>

      {/* Select된 항목 */}
      {selectedPaths.length > 0 && (
        <div className="p-2 border-t border-ide-border/50 max-h-32 overflow-y-auto">
          <div className="text-2xs text-ide-muted mb-1.5 uppercase">
            Selected ({selectedPaths.length})
          </div>
          <div className="space-y-1">
            {selectedPaths.map((path) => (
              <div
                key={path}
                className="group overlay-anchor overlay-anchor--interactive overlay-anchor--pad-end-xs flex items-center gap-2 px-2 py-1 rounded text-xs"
              >
                <span className="flex-1 truncate text-ide-text">{path}</span>
                <button
                  type="button"
                  onClick={() => handleRemoveSelected(path)}
                  className="overlay-rail overlay-rail--end overlay-reveal p-0.5 text-ide-muted hover:text-red-400"
                >
                  <X size={12} />
                </button>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}

/**
 * FolderItem - 폴더 항목
 */
function FolderItem({ item, isSelected, canSelect, onSelect, onNavigate }: FolderItemProps) {
  return (
    <div
      className={clsx(
        'flex items-center gap-2 px-2 py-1.5 rounded cursor-pointer group',
        isSelected ? '' : ''
      )}
    >
      {/* Select 체크박스 */}
      {canSelect && (
        <button
          type="button"
          aria-label={`${isSelected ? 'Deselect' : 'Select'} folder ${item.name}`}
          aria-pressed={isSelected}
          onClick={(e: MouseEvent) => { e.stopPropagation(); onSelect(); }}
          className={clsx(
            'w-4 h-4 rounded border flex items-center justify-center shrink-0',
            isSelected
              ? 'bg-ide-accent border-ide-accent'
              : 'border-ide-border hover:border-ide-accent'
          )}
        >
          {isSelected && <Check size={10} className="text-white" />}
        </button>
      )}

      {/* 폴더 아이콘 + 이름 (클릭 시 탐색) */}
      <div
        onClick={onNavigate}
        className="flex items-center gap-2 flex-1 min-w-0"
      >
        <Folder size={14} className="text-ide-accent shrink-0" />
        <span className="text-xs text-ide-text truncate">{item.name}</span>
      </div>
    </div>
  )
}

/**
 * FileItem - 파일 항목
 */
function FileItem({ item, isSelected, onSelect }: FileItemProps) {
  const formatSize = (bytes: number): string => {
    if (bytes < 1024) return `${bytes} B`
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
    return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
  }

  // 파일 타입 Info
  const typeInfo = getFileTypeInfo(item.name)

  return (
    <div
      onClick={onSelect}
      className={clsx(
        'flex items-center gap-2 px-2 py-1.5 rounded cursor-pointer group',
        isSelected ? '' : ''
      )}
    >
      {/* Select 체크박스 */}
      <button
        type="button"
        aria-label={`${isSelected ? 'Deselect' : 'Select'} file ${item.name}`}
        aria-pressed={isSelected}
        onClick={(e: MouseEvent) => {
          e.stopPropagation()
          onSelect()
        }}
        className={clsx(
          'w-4 h-4 rounded border flex items-center justify-center shrink-0',
          isSelected
            ? 'bg-ide-accent border-ide-accent'
            : 'border-ide-border group-hover:border-ide-accent'
        )}
      >
        {isSelected && <Check size={10} className="text-white" />}
      </button>

      {/* 파일 아이콘 + 이름 */}
      {createElement(typeInfo.icon, {
        size: 14,
        className: clsx('shrink-0', typeInfo.color),
      })}
      <span className="text-xs text-ide-text truncate flex-1">{item.name}</span>

      {/* 확장자 배지 */}
      {typeInfo.extension && (
        <span className={clsx(
          'px-1 py-0.5 text-2xs rounded opacity-70',
          typeInfo.color.replace('text-', 'bg-').replace('400', '500/20'),
          typeInfo.color.replace('400', '300')
        )}>
          .{typeInfo.extension}
        </span>
      )}

      {/* 파일 크기 */}
      {item.size !== undefined && (
        <span className="text-2xs text-ide-muted shrink-0">
          {formatSize(item.size)}
        </span>
      )}
    </div>
  )
}

export default FolderTreeBrowser
