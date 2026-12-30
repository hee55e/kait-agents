import { useState, useCallback, useMemo, useRef, type ChangeEvent, type DragEvent, type KeyboardEvent } from 'react'
import {
  X, Plus, Search, FolderOpen, FileText, Trash2, ChevronDown, ChevronRight,
  FolderTree, HardDrive, Maximize2, Minimize2, RefreshCw,
  Check, Copy, Filter, CheckSquare, Square, Upload,
  SearchCode, FolderSearch, Loader2, AlertCircle
} from 'lucide-react'
import clsx from 'clsx'
import FolderTreeBrowser from './FolderTreeBrowser'
import api from '../../../api/client'
import { useOverlayDismissGuard } from '../../ui/useOverlayDismissGuard'
import useMediaQuery from '../../../hooks/useMediaQuery'

/** Extension category definition */
interface ExtensionCategory {
  label: string
  icon: string | null
  extensions: string[] | null
}

/** Extension categories configuration */
const EXTENSION_CATEGORIES: Record<string, ExtensionCategory> = {
  all: { label: 'All', icon: null, extensions: null },
  code: { label: 'Code', icon: '💻', extensions: ['.py', '.js', '.jsx', '.ts', '.tsx', '.java', '.c', '.cpp', '.go', '.rs', '.rb', '.php'] },
  config: { label: 'Settings', icon: '⚙️', extensions: ['.json', '.yaml', '.yml', '.toml', '.ini', '.env', '.xml', '.conf'] },
  docs: { label: 'Document', icon: '📄', extensions: ['.md', '.txt', '.rst', '.doc', '.docx', '.pdf'] },
  data: { label: 'Data', icon: '📊', extensions: ['.csv', '.sql', '.db', '.sqlite'] },
}

/** File info in path group */
interface GroupFile {
  index: number
  path: string
  displayPath: string
  filename: string
}

/** Path group structure */
interface PathGroup {
  key: string
  basePath: string
  isAbsolute: boolean
  files: GroupFile[]
}

/** Pattern search result */
interface PatternSearchResult {
  path: string
  name: string
  parent_dir?: string
  extension?: string
}

/** Workspace config structure */
interface WorkspaceConfig {
  focus?: string[]
  root_path?: string
  [key: string]: unknown
}

/** Modal props */
interface WorkspaceManagementModalProps {
  isOpen: boolean
  onClose: () => void
  config?: WorkspaceConfig
  onChange: (config: WorkspaceConfig) => void
}

/** Path group item props */
interface PathGroupItemProps {
  group: PathGroup
  isSelected: boolean
  onSelect: () => void
  onRemove: () => void
}

/** File item props */
interface FileItemProps {
  file: GroupFile
  rootPath: string
  isChecked: boolean
  onToggleCheck: () => void
  onRemove: () => void
  onCopy: () => void
  isCopied: boolean
}

/** Empty state props */
interface EmptyStateProps {
  onAdd: () => void
}

/** Browser overlay props */
interface BrowserOverlayProps {
  onClose: () => void
  onSelect: (selected: string[], browsedPath: string) => void
  rootPath: string
}

/** Pattern search overlay props */
interface PatternSearchOverlayProps {
  onClose: () => void
  rootPath: string
  patternInput: string
  setPatternInput: (value: string) => void
  onSearch: () => void
  onKeyDown: (e: KeyboardEvent<HTMLInputElement>) => void
  isLoading: boolean
  error: string | null
  results: PatternSearchResult[]
  selectedResults: Set<number>
  onToggleResult: (index: number) => void
  onSelectAll: () => void
  onAddSelected: () => void
}

// 절대 Path를 상대 Path로 변환하는 유틸리티 함수
const convertToRelativePath = (absPath: string, baseRoot: string): string => {
  if (!baseRoot) return absPath
  const normalizedRoot = baseRoot.replace(/\\/g, '/').toLowerCase()
  const normalizedPath = absPath.replace(/\\/g, '/')
  if (normalizedPath.toLowerCase().startsWith(normalizedRoot)) {
    let relative = normalizedPath.substring(baseRoot.length)
    if (relative.startsWith('/') || relative.startsWith('\\')) {
      relative = relative.substring(1)
    }
    return relative.replace(/\\/g, '/')
  }
  return absPath
}

/**
 * WorkspaceManagementModal - 워크스페이스 파일 관리 모달
 *
 * 특징:
 * - Path별 그룹화 (C:\, D:\ 등 서로 다른 드라이브/Path 지원)
 * - File path 전체 표시 (truncate 없음)
 * - Path 클릭시 해당 Path의 파일들 표시
 * - 드래그앤드롭 Add file
 * - 일괄 관리 (Delete, 토글)
 */
function WorkspaceManagementModal({ isOpen, onClose, config, onChange }: WorkspaceManagementModalProps) {
  const [isFullscreen, setIsFullscreen] = useState(false)
  const [browserOpen, setBrowserOpen] = useState(false)
  const [searchQuery, setSearchQuery] = useState('')
  const [selectedPath, setSelectedPath] = useState<string | null>(null)
  const [copiedPath, setCopiedPath] = useState<string | null>(null)
  const [isRefreshing, setIsRefreshing] = useState(false)
  const [extensionFilter, setExtensionFilter] = useState('all')
  const [selectedFiles, setSelectedFiles] = useState<Set<number>>(new Set())
  const [isDragging, setIsDragging] = useState(false)
  const dropZoneRef = useRef<HTMLDivElement>(null)

  // Pattern search 상태
  const [patternSearchOpen, setPatternSearchOpen] = useState(false)
  const [patternInput, setPatternInput] = useState('')
  const [patternSearchResults, setPatternSearchResults] = useState<PatternSearchResult[]>([])
  const [patternSearchLoading, setPatternSearchLoading] = useState(false)
  const [patternSearchError, setPatternSearchError] = useState<string | null>(null)
  const [selectedSearchResults, setSelectedSearchResults] = useState<Set<number>>(new Set())

  const isMobileLayout = useMediaQuery('(max-width: 767px)', {
    defaultValue: typeof window !== 'undefined' ? window.innerWidth <= 767 : false,
  })

  const focusFiles = useMemo(() => config?.focus || [], [config?.focus])
  const rootPath = config?.root_path || ''

  // Path별 그룹화 계산
  const pathGroups = useMemo((): PathGroup[] => {
    const groups: Record<string, PathGroup> = {}

    focusFiles.forEach((filePath, index) => {
      // 절대 Path인지 상대 Path인지 Confirm
      const isAbsolute = /^[A-Za-z]:[\\/]/.test(filePath) || filePath.startsWith('/')

      let groupKey: string
      let displayPath: string

      if (isAbsolute) {
        // 절대 Path: 드라이브/루트 추출 (예: C:\, D:\, /)
        const match = filePath.match(/^([A-Za-z]:[\\/]|\/)/i)
        groupKey = match ? match[1].toUpperCase().replace(/\\/g, '/') : 'Other'
        displayPath = filePath
      } else {
        // 상대 Path: root_path 기준
        groupKey = rootPath ? `📁 ${rootPath}` : 'sangdae Path'
        displayPath = rootPath ? `${rootPath}/${filePath}`.replace(/\\/g, '/') : filePath
      }

      if (!groups[groupKey]) {
        groups[groupKey] = {
          key: groupKey,
          basePath: isAbsolute ? groupKey : rootPath,
          isAbsolute,
          files: []
        }
      }

      groups[groupKey].files.push({
        index,
        path: filePath,
        displayPath,
        filename: filePath.split(/[\\/]/).pop() || ''
      })
    })

    return Object.values(groups).sort((a, b) => a.key.localeCompare(b.key))
  }, [focusFiles, rootPath])

  // Search + 확장자 필터링
  const filteredGroups = useMemo((): PathGroup[] => {
    const query = searchQuery.toLowerCase()
    const categoryExtensions = EXTENSION_CATEGORIES[extensionFilter]?.extensions

    return pathGroups.map(group => ({
      ...group,
      files: group.files.filter(file => {
        // Search 필터
        const matchesSearch = !searchQuery ||
          file.path.toLowerCase().includes(query) ||
          file.filename.toLowerCase().includes(query)

        // 확장자 필터
        const matchesExtension = !categoryExtensions ||
          categoryExtensions.some(ext => file.filename.toLowerCase().endsWith(ext))

        return matchesSearch && matchesExtension
      })
    })).filter(group => group.files.length > 0)
  }, [pathGroups, searchQuery, extensionFilter])

  // 현재 보이는 모든 파일
  const allVisibleFiles = useMemo((): GroupFile[] => {
    return selectedPath
      ? (filteredGroups.find(g => g.key === selectedPath)?.files || [])
      : filteredGroups.flatMap(g => g.files)
  }, [selectedPath, filteredGroups])

  // Select된 Path의 파일들
  const selectedGroupFiles = useMemo((): GroupFile[] | null => {
    if (!selectedPath) return null
    const group = filteredGroups.find(g => g.key === selectedPath)
    return group?.files || null
  }, [selectedPath, filteredGroups])

  // Delete file
  const handleRemoveFile = useCallback((fileIndex: number) => {
    const newFocus = focusFiles.filter((_, i) => i !== fileIndex)
    onChange({ ...config, focus: newFocus })
  }, [focusFiles, config, onChange])

  // 그룹 전체 Delete
  const handleRemoveGroup = useCallback((groupKey: string) => {
    const group = pathGroups.find(g => g.key === groupKey)
    if (!group) return

    const indicesToRemove = new Set(group.files.map(f => f.index))
    const newFocus = focusFiles.filter((_, i) => !indicesToRemove.has(i))
    onChange({ ...config, focus: newFocus })
    setSelectedPath(null)
    setSelectedFiles(new Set())
  }, [pathGroups, focusFiles, config, onChange])

  // 파일 체크박스 토글
  const handleToggleFileSelect = useCallback((fileIndex: number) => {
    setSelectedFiles(prev => {
      const next = new Set(prev)
      if (next.has(fileIndex)) {
        next.delete(fileIndex)
      } else {
        next.add(fileIndex)
      }
      return next
    })
  }, [])

  // Select All/Clear
  const handleSelectAll = useCallback(() => {
    const allIndices = allVisibleFiles.map(f => f.index)
    const allSelected = allIndices.every(i => selectedFiles.has(i))

    if (allSelected) {
      setSelectedFiles(new Set())
    } else {
      setSelectedFiles(new Set(allIndices))
    }
  }, [allVisibleFiles, selectedFiles])

  // Select된 파일 일괄 Delete
  const handleRemoveSelected = useCallback(() => {
    if (selectedFiles.size === 0) return

    const newFocus = focusFiles.filter((_, i) => !selectedFiles.has(i))
    onChange({ ...config, focus: newFocus })
    setSelectedFiles(new Set())
  }, [selectedFiles, focusFiles, config, onChange])

  // 드래그앤드롭 핸들러
  const handleDragOver = useCallback((e: DragEvent<HTMLDivElement>) => {
    e.preventDefault()
    e.stopPropagation()
    setIsDragging(true)
  }, [])

  const handleDragLeave = useCallback((e: DragEvent<HTMLDivElement>) => {
    e.preventDefault()
    e.stopPropagation()
    // 자식 요소로 이동하는 경우 무시
    if (dropZoneRef.current?.contains(e.relatedTarget as Node)) return
    setIsDragging(false)
  }, [])

  const handleDrop = useCallback((e: DragEvent<HTMLDivElement>) => {
    e.preventDefault()
    e.stopPropagation()
    setIsDragging(false)

    // 드래그된 File path 처리 (Electron/데스크톱 환경)
    const files = Array.from(e.dataTransfer.files)
    if (files.length === 0) return

    // File path 추출
    const newPaths = files.map(f => (f as File & { path?: string }).path).filter(Boolean) as string[]
    if (newPaths.length === 0) return

    // 기존 Path와 중복 제거
    const existingPaths = new Set(
      focusFiles.map(p => p.replace(/\\/g, '/').toLowerCase())
    )

    const effectiveRoot = rootPath || ''
    const uniquePaths: string[] = []

    for (const absPath of newPaths) {
      const convertedPath = convertToRelativePath(absPath, effectiveRoot)
      const normalizedConverted = convertedPath.replace(/\\/g, '/').toLowerCase()

      if (!existingPaths.has(normalizedConverted)) {
        existingPaths.add(normalizedConverted)
        uniquePaths.push(convertedPath)
      }
    }

    if (uniquePaths.length > 0) {
      // root_path가 없으면 첫 번째 파일의 디렉토리로 Settings
      if (!rootPath && newPaths[0]) {
        const firstDir = newPaths[0].replace(/\\/g, '/').split('/').slice(0, -1).join('/')
        onChange({
          ...config,
          root_path: firstDir,
          focus: [...focusFiles, ...uniquePaths]
        })
      } else {
        onChange({
          ...config,
          focus: [...focusFiles, ...uniquePaths]
        })
      }
    }
  }, [focusFiles, rootPath, config, onChange])

  // Add file (브라우저에서)
  const handleBrowserSelect = useCallback((selected: string[], browsedPath: string) => {
    if (selected.length === 0) return

    // 기존 Path Set (정규화된 형태로)
    const existingPaths = new Set(
      focusFiles.map(p => p.replace(/\\/g, '/').toLowerCase())
    )

    // 실제 사용할 root path 결정
    const effectiveRoot = rootPath || browsedPath || ''

    // 변환 후 Path로 중복 체크
    const uniquePaths: string[] = []
    for (const absPath of selected) {
      const convertedPath = convertToRelativePath(absPath, effectiveRoot)
      const normalizedConverted = convertedPath.replace(/\\/g, '/').toLowerCase()

      // 변환된 Path가 기존에 없으면 Add
      if (!existingPaths.has(normalizedConverted)) {
        existingPaths.add(normalizedConverted)
        uniquePaths.push(convertedPath)
      }
    }

    // Add할 파일이 있을 때만 업데이트
    if (uniquePaths.length > 0) {
      // root_path가 없고 browsedPath가 있으면 자동 Settings
      if (!rootPath && browsedPath) {
        onChange({
          ...config,
          root_path: browsedPath,
          focus: [...focusFiles, ...uniquePaths]
        })
      } else {
        onChange({
          ...config,
          focus: [...focusFiles, ...uniquePaths]
        })
      }
    }

    // 중복 여부와 관계없이 모달 Close
    setBrowserOpen(false)
  }, [focusFiles, rootPath, config, onChange])

  // Path Copy
  const handleCopyPath = useCallback((path: string) => {
    navigator.clipboard.writeText(path)
    setCopiedPath(path)
    setTimeout(() => setCopiedPath(null), 2000)
  }, [])

  // Refresh 시뮬레이션
  const handleRefresh = useCallback(() => {
    setIsRefreshing(true)
    setTimeout(() => setIsRefreshing(false), 500)
  }, [])

  // ==================== Pattern search 핸들러 ====================

  // Pattern search 실행
  const handlePatternSearch = useCallback(async () => {
    if (!patternInput.trim()) {
      setPatternSearchError('Enter a filename pattern.')
      return
    }

    if (!rootPath) {
      setPatternSearchError('Workspace path (root_path) is not set.')
      return
    }

    setPatternSearchLoading(true)
    setPatternSearchError(null)
    setPatternSearchResults([])
    setSelectedSearchResults(new Set())

    try {
      const result = await api.searchWorkspaceFiles(rootPath, patternInput)

      if (result.success) {
        setPatternSearchResults(result.files)
        if (result.files.length === 0) {
          setPatternSearchError('No search results found')
        }
      } else {
        setPatternSearchError('Search failed.')
      }
    } catch (error) {
      console.error('[PatternSearch] Error:', error)
      const axiosError = error as { response?: { data?: { detail?: string } }; message?: string }
      setPatternSearchError(axiosError.response?.data?.detail || axiosError.message || 'An error occurred while searching.')
    } finally {
      setPatternSearchLoading(false)
    }
  }, [patternInput, rootPath])

  // Search 결과 체크박스 토글
  const handleToggleSearchResult = useCallback((index: number) => {
    setSelectedSearchResults(prev => {
      const next = new Set(prev)
      if (next.has(index)) {
        next.delete(index)
      } else {
        next.add(index)
      }
      return next
    })
  }, [])

  // Search 결과 Select All/Clear
  const handleSelectAllSearchResults = useCallback(() => {
    const allIndices = patternSearchResults.map((_, i) => i)
    const allSelected = allIndices.every(i => selectedSearchResults.has(i))

    if (allSelected) {
      setSelectedSearchResults(new Set())
    } else {
      setSelectedSearchResults(new Set(allIndices))
    }
  }, [patternSearchResults, selectedSearchResults])

  // Select된 Search 결과를 포커스에 Add
  const handleAddSearchResults = useCallback(() => {
    if (selectedSearchResults.size === 0) return

    // 기존 Path Set (정규화된 형태로)
    const existingPaths = new Set(
      focusFiles.map(p => p.replace(/\\/g, '/').toLowerCase())
    )

    // Select된 Search 결과의 상대 Path만 Add
    const newPaths: string[] = []
    selectedSearchResults.forEach(index => {
      const file = patternSearchResults[index]
      if (file) {
        const normalizedPath = file.path.replace(/\\/g, '/').toLowerCase()
        if (!existingPaths.has(normalizedPath)) {
          existingPaths.add(normalizedPath)
          newPaths.push(file.path)
        }
      }
    })

    if (newPaths.length > 0) {
      onChange({
        ...config,
        focus: [...focusFiles, ...newPaths]
      })
    }

    // Add 후 모달 Close
    setPatternSearchOpen(false)
    setPatternInput('')
    setPatternSearchResults([])
    setSelectedSearchResults(new Set())
  }, [selectedSearchResults, patternSearchResults, focusFiles, config, onChange])

  // Enter 키로 Search 실행
  const handlePatternInputKeyDown = useCallback((e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter' && !patternSearchLoading) {
      handlePatternSearch()
    }
  }, [handlePatternSearch, patternSearchLoading])

  const overlayDismiss = useOverlayDismissGuard(onClose)
  if (!isOpen) return null

  const totalFiles = focusFiles.length
  const totalGroups = pathGroups.length
  const visibleFileCount = selectedGroupFiles ? selectedGroupFiles.length : totalFiles

  return (
    <div
      className={clsx(
        'fixed inset-0 z-portal flex',
        isMobileLayout ? 'items-stretch justify-center p-0' : 'items-center justify-center'
      )}
      onPointerDownCapture={overlayDismiss.onRootPointerDownCapture}
    >
      {/* 배경 오버레이 */}
      <div
        className="modal-backdrop-heavy"
        onPointerDown={overlayDismiss.onOverlayPointerDown}
        onClick={overlayDismiss.onOverlayClick}
      />

      {/* 모달 */}
      <div
        className={clsx(
          'modal-surface-solid relative flex flex-col overflow-hidden transition-all duration-300',
          isMobileLayout
            ? 'h-[100dvh] w-full max-w-none rounded-none border-0'
            : isFullscreen
              ? 'w-[95vw] h-[90vh] max-w-[1400px] rounded-xl'
              : 'w-[900px] h-[650px] rounded-xl'
        )}
      >
        {/* 헤더 */}
        <div className={clsx(
          'label-surface surface-divider-bottom flex justify-between gap-3',
          isMobileLayout
            ? 'px-4 pb-3 pt-[calc(env(safe-area-inset-top)+0.75rem)]'
            : 'items-center px-5 py-4'
        )}>
          <div className="flex min-w-0 items-center gap-3">
            <div className="shrink-0 p-2 bg-[var(--status-info-surface)] rounded-lg">
              <FolderTree size={20} className="text-[var(--status-info-text)]" />
            </div>
            <div className="min-w-0">
              <h2 className="text-base font-semibold text-ide-text">Workspace management</h2>
              <p className="mt-0.5 text-2xs text-ide-muted break-words">
                Manage focused files and directories
              </p>
            </div>
          </div>
          <div className="flex shrink-0 items-center gap-2">
            {/* Refresh */}
            <button
              onClick={handleRefresh}
              className="p-2 rounded-lg transition-colors"
              title="Refresh"
            >
              <RefreshCw
                size={16}
                className={clsx('text-ide-muted', isRefreshing && 'animate-spin')}
              />
            </button>
            {/* 풀스크린 토글 */}
            {!isMobileLayout && (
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
            )}
            <button
              onClick={onClose}
              className="p-2 rounded-lg transition-colors"
            >
              <X size={18} className="text-ide-muted" />
            </button>
          </div>
        </div>

        {/* 툴바 */}
        <div className={clsx(
          'label-surface surface-divider-bottom flex flex-col gap-2',
          isMobileLayout ? 'px-4 py-3' : 'px-5 py-3'
        )}>
          {/* 상단: Search & 액션 */}
          <div className={clsx(
            'gap-2',
            isMobileLayout ? 'flex flex-col' : 'flex items-center justify-between'
          )}>
            {/* Search */}
            <div className={clsx('relative', isMobileLayout ? 'w-full' : 'w-56')}>
              <Search
                size={14}
                className="absolute left-3 top-1/2 -translate-y-1/2 text-ide-muted"
              />
              <input
                type="text"
                value={searchQuery}
                onChange={(e: ChangeEvent<HTMLInputElement>) => setSearchQuery(e.target.value)}
                placeholder="Search files..."
                className="w-full pl-9 pr-3 py-1.5 text-xs bg-ide-panel border border-ide-border rounded-lg focus:outline-none focus:border-ide-accent"
              />
            </div>

            {/* 액션 버튼들 */}
            <div className={clsx(
              'gap-2',
              isMobileLayout ? 'grid grid-cols-2' : 'flex items-center'
            )}>
              {/* Select된 Delete file */}
              {selectedFiles.size > 0 && (
                <button
                  onClick={handleRemoveSelected}
                  className={clsx(
                    'flex items-center justify-center gap-1.5 px-3 py-1.5 text-xs bg-[var(--status-danger-surface)] hover:bg-[var(--status-danger-surface-hover)] text-[var(--status-danger-text)] rounded-lg transition-colors',
                    isMobileLayout ? 'col-span-2' : ''
                  )}
                >
                  <Trash2 size={14} />
                  <span>Delete selected ({selectedFiles.size})</span>
                </button>
              )}
              {/* Pattern search 버튼 */}
              <button
                onClick={() => setPatternSearchOpen(true)}
                className="flex items-center justify-center gap-1.5 px-3 py-1.5 text-xs border border-[var(--accent-palette-tag-border)] bg-[var(--accent-palette-tag-bg)] hover:bg-[var(--accent-palette-surface)] text-ide-accent rounded-lg transition-colors"
                title="Search by filename pattern"
              >
                <SearchCode size={14} />
                <span>Pattern search</span>
              </button>
              {/* Add file 버튼 */}
              <button
                onClick={() => setBrowserOpen(true)}
                className="flex items-center justify-center gap-1.5 px-3 py-1.5 text-xs bg-ide-accent text-white rounded-lg transition-colors"
              >
                <Plus size={14} />
                <span>Add file</span>
              </button>
            </div>
          </div>

          {/* 하단: 확장자 필터 & 통계 */}
          <div className={clsx(
            'gap-2',
            isMobileLayout ? 'flex flex-col' : 'flex items-center justify-between'
          )}>
            {/* 확장자 필터 칩 */}
            <div className="flex items-center gap-1.5 overflow-x-auto pb-1 pr-1 scrollbar-thin">
              <Filter size={12} className="text-ide-muted mr-1 shrink-0" />
              {Object.entries(EXTENSION_CATEGORIES).map(([key, cat]) => (
                <button
                  key={key}
                  onClick={() => setExtensionFilter(key)}
                  className={clsx(
                    'shrink-0 px-2 py-1 text-2xs rounded-md transition-colors',
                    extensionFilter === key
                      ? 'bg-ide-accent text-white'
                      : 'text-ide-muted hover:bg-ide-panel hover:text-ide-text'
                  )}
                >
                  {cat.icon && <span className="mr-1">{cat.icon}</span>}
                  {cat.label}
                </button>
              ))}
            </div>

            {/* 통계 & Select All */}
            <div className={clsx(
              'text-xs text-ide-muted',
              isMobileLayout ? 'flex flex-wrap items-center gap-x-4 gap-y-2' : 'flex items-center gap-4'
            )}>
              <span className="flex items-center gap-1">
                <HardDrive size={12} />
                {totalGroups} paths</span>
              <span className="flex items-center gap-1">
                <FileText size={12} />
                {allVisibleFiles.length} files</span>
              {allVisibleFiles.length > 0 && (
                <button
                  onClick={handleSelectAll}
                  className="flex items-center gap-1 text-ide-accent"
                >
                  {allVisibleFiles.every(f => selectedFiles.has(f.index)) ? (
                    <>
                      <CheckSquare size={14} />
                      <span>Clear All</span>
                    </>
                  ) : (
                    <>
                      <Square size={14} />
                      <span>Select All</span>
                    </>
                  )}
                </button>
              )}
            </div>
          </div>
        </div>

        {/* 콘텐츠 영역 (드래그앤드롭 지원) */}
        <div
          ref={dropZoneRef}
          className={clsx(
            'relative flex flex-1 overflow-hidden min-h-0',
            isMobileLayout ? 'flex-col' : 'flex-row'
          )}
          onDragOver={handleDragOver}
          onDragLeave={handleDragLeave}
          onDrop={handleDrop}
        >
          {/* 드래그앤드롭 오버레이 */}
          {isDragging && (
            <div className="absolute inset-0 z-10 flex items-center justify-center border-2 border-dashed border-ide-accent rounded-lg">
              <div className="text-center">
                <Upload size={48} className="mx-auto mb-3 text-ide-accent" />
                <p className="text-sm font-medium text-ide-text">Drop files here</p>
                <p className="text-2xs text-ide-muted mt-1">Dropped files will be added to focus</p>
              </div>
            </div>
          )}
          {/* 왼쪽: Path 그룹 목록 */}
          <div className={clsx(
            'overflow-y-auto flex-shrink-0',
            isMobileLayout ? 'max-h-[38%] border-b border-ide-border' : 'w-72 border-r border-ide-border'
          )}>
            <div className="p-3">
              <h3 className="mb-2 px-2 text-2xs font-medium uppercase tracking-wider text-ide-muted">
                Path groups</h3>

              {/* 전체 보기 버튼 */}
              <button
                onClick={() => setSelectedPath(null)}
                className={clsx(
                  'mb-1 flex w-full items-center gap-2 rounded-lg px-3 py-2 text-xs transition-colors',
                  selectedPath === null
                    ? 'text-ide-accent'
                    : 'text-ide-text'
                )}
              >
                <FolderTree size={14} />
                <span className="flex-1 text-left">View all</span>
                <span className="text-2xs text-ide-muted">{totalFiles}</span>
              </button>

              <div className="my-2 h-px" />

              {/* Path 그룹 리스트 */}
              {filteredGroups.length > 0 ? (
                <div className="space-y-1">
                  {filteredGroups.map((group) => (
                    <PathGroupItem
                      key={group.key}
                      group={group}
                      isSelected={selectedPath === group.key}
                      onSelect={() => setSelectedPath(group.key)}
                      onRemove={() => handleRemoveGroup(group.key)}
                    />
                  ))}
                </div>
              ) : (
                <div className="text-center py-8">
                  <FolderOpen size={24} className="mx-auto mb-2" />
                  <p className="text-2xs text-ide-muted">
                    {searchQuery ? 'No search results' : 'No focused file'}
                  </p>
                </div>
              )}
            </div>
          </div>

          {/* 오른쪽: 파일 목록 */}
          <div className="min-h-0 flex-1 overflow-y-auto">
            <div className={clsx(isMobileLayout ? 'p-3' : 'p-4')}>
              {/* 헤더 */}
              <div className="mb-3 flex items-center justify-between gap-3">
                <h3 className="min-w-0 text-sm font-medium text-ide-text truncate">
                  {selectedPath || 'All File'}
                </h3>
                <span className="shrink-0 text-2xs text-ide-muted">
                  {visibleFileCount} File</span>
              </div>

              {/* 파일 목록 */}
              <div className="space-y-1">
                {allVisibleFiles.map((file) => (
                  <FileItem
                    key={file.index}
                    file={file}
                    rootPath={rootPath}
                    isChecked={selectedFiles.has(file.index)}
                    onToggleCheck={() => handleToggleFileSelect(file.index)}
                    onRemove={() => handleRemoveFile(file.index)}
                    onCopy={() => handleCopyPath(file.displayPath)}
                    isCopied={copiedPath === file.displayPath}
                  />
                ))}

                {allVisibleFiles.length === 0 && (
                  <EmptyState onAdd={() => setBrowserOpen(true)} />
                )}
              </div>
            </div>
          </div>
        </div>

        {/* root_path 표시 */}
        {rootPath && (
          <div className={clsx(
            'border-t border-ide-border/50',
            isMobileLayout
              ? 'px-4 pb-[calc(env(safe-area-inset-bottom)+0.75rem)] pt-2'
              : 'px-5 py-2'
          )}>
            <div className="flex items-start gap-2 text-2xs text-ide-muted">
              <FolderOpen size={12} className="mt-0.5 shrink-0" />
              <span className="shrink-0">Workspace Path:</span>
              <span className="min-w-0 break-all text-ide-text font-mono">{rootPath}</span>
            </div>
          </div>
        )}

        {/* 파일 브라우저 모달 */}
        {browserOpen && (
          <BrowserOverlay
            onClose={() => setBrowserOpen(false)}
            onSelect={handleBrowserSelect}
            rootPath={rootPath}
          />
        )}

        {/* Pattern search 모달 */}
        {patternSearchOpen && (
          <PatternSearchOverlay
            onClose={() => {
              setPatternSearchOpen(false)
              setPatternInput('')
              setPatternSearchResults([])
              setPatternSearchError(null)
              setSelectedSearchResults(new Set())
            }}
            rootPath={rootPath}
            patternInput={patternInput}
            setPatternInput={setPatternInput}
            onSearch={handlePatternSearch}
            onKeyDown={handlePatternInputKeyDown}
            isLoading={patternSearchLoading}
            error={patternSearchError}
            results={patternSearchResults}
            selectedResults={selectedSearchResults}
            onToggleResult={handleToggleSearchResult}
            onSelectAll={handleSelectAllSearchResults}
            onAddSelected={handleAddSearchResults}
          />
        )}
      </div>
    </div>
  )
}

/**
 * PathGroupItem - Path 그룹 아이템
 */
function PathGroupItem({ group, isSelected, onSelect, onRemove }: PathGroupItemProps) {
  const [showActions, setShowActions] = useState(false)
  const isMobileLayout = useMediaQuery('(max-width: 767px)', {
    defaultValue: typeof window !== 'undefined' ? window.innerWidth <= 767 : false,
  })
  const isDrive = /^[A-Z]:\/?$/i.test(group.key)

  return (
    <div
      className="relative"
      onMouseEnter={() => setShowActions(true)}
      onMouseLeave={() => setShowActions(false)}
    >
      <button
        onClick={onSelect}
        className={clsx(
          'w-full flex items-center gap-2 px-3 py-2 rounded-lg text-xs transition-colors',
          isSelected
            ? 'text-ide-accent'
            : 'text-ide-text'
        )}
      >
        {isDrive ? (
          <HardDrive size={14} className="text-[var(--status-info-text)] shrink-0" />
        ) : (
          <FolderOpen size={14} className="text-[var(--status-warning-text)] shrink-0" />
        )}
        <span className="flex-1 text-left truncate font-mono text-2xs">
          {group.key}
        </span>
        <span className="text-2xs text-ide-muted shrink-0">{group.files.length}</span>
      </button>

      {/* Delete 버튼 */}
      {(showActions || isMobileLayout) && (
        <button
          onClick={(e) => {
            e.stopPropagation()
            onRemove()
          }}
          className="absolute right-1 top-1/2 -translate-y-1/2 p-1 text-ide-muted hover:text-[var(--status-danger-text)] hover:bg-[var(--status-danger-surface)] rounded transition-colors"
          title="Delete entire group"
        >
          <Trash2 size={12} />
        </button>
      )}
    </div>
  )
}

/**
 * FileItem - 개별 파일 아이템
 */
function FileItem({ file, rootPath, isChecked, onToggleCheck, onRemove, onCopy, isCopied }: FileItemProps) {
  const [isExpanded, setIsExpanded] = useState(false)
  const isMobileLayout = useMediaQuery('(max-width: 767px)', {
    defaultValue: typeof window !== 'undefined' ? window.innerWidth <= 767 : false,
  })

  // 파일 확장자 추출
  const extension = file.filename.split('.').pop()?.toLowerCase() || ''
  const isCode = ['js', 'jsx', 'ts', 'tsx', 'py', 'java', 'c', 'cpp', 'go', 'rs'].includes(extension)
  const isConfig = ['json', 'yaml', 'yml', 'toml', 'ini', 'env'].includes(extension)
  const isDoc = ['md', 'txt', 'rst', 'doc', 'docx'].includes(extension)
  const isData = ['csv', 'sql', 'db', 'sqlite'].includes(extension)

  const iconColor = isCode ? 'text-[var(--status-info-text)]' : isConfig ? 'text-[var(--status-warning-text)]' : isDoc ? 'text-[var(--status-success-text)]' : isData ? 'text-ide-accent' : 'text-ide-muted'

  return (
    <div className={clsx(
      'group border rounded-lg overflow-hidden transition-colors',
      isChecked
        ? ''
        : 'hover:border-ide-border/60'
    )}>
      {/* 헤더 */}
      <div className="overlay-anchor overlay-anchor--interactive overlay-anchor--pad-end-sm flex items-center gap-2 px-3 py-2">
        {/* 체크박스 */}
        <button
          onClick={(e) => { e.stopPropagation(); onToggleCheck(); }}
          className={clsx(
            'w-4 h-4 rounded border flex items-center justify-center shrink-0 transition-colors',
            isChecked
              ? 'bg-ide-accent border-ide-accent'
              : 'border-ide-border hover:border-ide-accent'
          )}
        >
          {isChecked && <Check size={10} className="text-white" />}
        </button>

        <button
          onClick={() => setIsExpanded(!isExpanded)}
          className="p-0.5 rounded"
        >
          {isExpanded ? (
            <ChevronDown size={12} className="text-ide-muted" />
          ) : (
            <ChevronRight size={12} className="text-ide-muted" />
          )}
        </button>

        <FileText size={14} className={clsx('shrink-0', iconColor)} />

        <div className="flex-1 min-w-0">
          <div className="text-xs text-ide-text font-medium truncate">
            {file.filename}
          </div>
        </div>

        {/* 확장자 배지 */}
        {extension && (
          <span className={clsx(
            'px-1.5 py-0.5 text-2xs rounded',
            isCode ? 'bg-[var(--status-info-surface)] text-[var(--status-info-text)]' :
              isConfig ? 'bg-[var(--status-warning-surface)] text-[var(--status-warning-text)]' :
                isDoc ? 'bg-[var(--status-success-surface)] text-[var(--status-success-text)]' :
                  isData ? 'bg-[var(--accent-palette-tag-bg)] text-ide-accent' :
                    'bg-ide-panel text-ide-muted'
          )}>
            .{extension}
          </span>
        )}

        {/* 액션 버튼들 */}
        <div className={clsx(
          'overlay-rail overlay-rail--end items-center gap-1',
          isMobileLayout ? 'overlay-reveal--visible' : 'overlay-reveal'
        )}>
          <button
            onClick={onCopy}
            className="p-1 text-ide-muted hover:text-ide-accent rounded transition-colors"
            title="Path Copy"
          >
            {isCopied ? <Check size={12} className="text-[var(--status-success-text)]" /> : <Copy size={12} />}
          </button>
          <button
            onClick={onRemove}
            className="p-1 text-ide-muted hover:text-[var(--status-danger-text)] hover:bg-[var(--status-danger-surface)] rounded transition-colors"
            title="Delete"
          >
            <Trash2 size={12} />
          </button>
        </div>
      </div>

      {/* 펼친 내용 - 전체 Path 표시 */}
      {isExpanded && (
        <div className="px-3 py-2 border-t">
          <div className="text-2xs text-ide-muted mb-1">Full path:</div>
          <div className="font-mono text-xs text-ide-text break-all px-2 py-1.5 rounded">
            {file.displayPath}
          </div>
          {rootPath && file.path !== file.displayPath && (
            <div className="mt-2">
              <div className="text-2xs text-ide-muted mb-1">Relative path:</div>
              <div className="font-mono text-xs text-ide-accent break-all px-2 py-1.5 rounded">
                {file.path}
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  )
}

/**
 * EmptyState - 빈 상태
 */
function EmptyState({ onAdd }: EmptyStateProps) {
  return (
    <div className="flex flex-col items-center justify-center py-12 text-center">
      <div className="p-4 rounded-full mb-4">
        <FolderOpen size={32} className="text-ide-muted" />
      </div>
      <p className="text-sm text-ide-muted mb-2">No focused file</p>
      <p className="text-2xs mb-4 max-w-xs">
        Add files to include in LLM context</p>
      <button
        onClick={onAdd}
        className="flex items-center gap-1.5 px-4 py-2 text-xs bg-ide-accent text-white rounded-lg transition-colors"
      >
        <Plus size={14} />
        <span>Add files</span>
      </button>
    </div>
  )
}

/**
 * BrowserOverlay - 파일 브라우저 오버레이
 */
function BrowserOverlay({ onClose, onSelect, rootPath }: BrowserOverlayProps) {
  const [localSelection, setLocalSelection] = useState<string[]>([])
  const [browsedPath, setBrowsedPath] = useState(rootPath || '')
  const isMobileLayout = useMediaQuery('(max-width: 767px)', {
    defaultValue: typeof window !== 'undefined' ? window.innerWidth <= 767 : false,
  })

  const handleConfirm = () => {
    onSelect(localSelection, browsedPath)
  }

  return (
    <div className={clsx(
      'absolute inset-0 z-10 flex modal-overlay-responsive',
      isMobileLayout ? 'modal-overlay-sheet' : 'items-center justify-center'
    )}>
      <div className="modal-backdrop-heavy" />
      <div className="modal-surface-solid modal-shell-responsive modal-shell-sheet relative flex w-full max-w-[650px] h-[min(72dvh,500px)] sm:h-[500px] flex-col overflow-hidden">
        {/* 헤더 */}
        <div className="surface-divider-bottom flex items-start justify-between gap-3 px-4 py-3">
          <div className="min-w-0 flex-1">
            <h3 className="text-sm font-medium text-ide-text">Add file</h3>
            {!rootPath && browsedPath && (
              <div className="mt-1 break-all text-2xs text-[var(--status-success-text)]">
                Browse path to root_path: {browsedPath}
              </div>
            )}
            {rootPath && (
              <div className="mt-1 truncate text-2xs text-ide-muted" title={`Base path: ${rootPath}`}>
                Base path: {rootPath}
              </div>
            )}
          </div>
          <button onClick={onClose} className="shrink-0 p-1 rounded">
            <X size={16} className="text-ide-muted" />
          </button>
        </div>

        {/* 브라우저 */}
        <div className="flex-1 overflow-hidden p-3 sm:p-4">
          <FolderTreeBrowser
            mode="both"
            multiple={true}
            value={localSelection}
            onChange={(val) => setLocalSelection(Array.isArray(val) ? val : val ? [val] : [])}
            rootPath={rootPath}
            onCurrentPathChange={setBrowsedPath}
            apiMode="workspace"
          />
        </div>

        {/* 푸터 */}
        <div className="label-surface surface-divider-top flex modal-footer-stack items-center justify-end gap-2 px-4 py-3">
          <button
            onClick={onClose}
            className="w-full sm:w-auto px-3 py-1.5 text-xs text-ide-muted hover:text-ide-text rounded"
          >
            Cancel
          </button>
          <button
            onClick={handleConfirm}
            disabled={localSelection.length === 0}
            className={clsx(
              'w-full sm:w-auto px-3 py-1.5 text-xs rounded transition-colors',
              localSelection.length > 0
                ? 'bg-ide-accent text-white'
                : 'bg-ide-border text-ide-muted cursor-not-allowed'
            )}
          >
            Done ({localSelection.length})
          </button>
        </div>
      </div>
    </div>
  )
}

/**
 * PatternSearchOverlay - Pattern search 오버레이
 *
 * 파일명 패턴을 Input하면 워크스페이스 전체에서 재귀적으로 Search합니다.
 * 예: "handler.py, config.py" → 모든 handler.py, config.py Search files
 */
function PatternSearchOverlay({
  onClose,
  rootPath,
  patternInput,
  setPatternInput,
  onSearch,
  onKeyDown,
  isLoading,
  error,
  results,
  selectedResults,
  onToggleResult,
  onSelectAll,
  onAddSelected
}: PatternSearchOverlayProps) {
  const isMobileLayout = useMediaQuery('(max-width: 767px)', {
    defaultValue: typeof window !== 'undefined' ? window.innerWidth <= 767 : false,
  })
  // 파일 확장자별 아이콘 색상
  const getFileColor = (filename: string): string => {
    const ext = filename.split('.').pop()?.toLowerCase() || ''
    if (['js', 'jsx', 'ts', 'tsx', 'py', 'java', 'c', 'cpp', 'go', 'rs'].includes(ext)) return 'text-[var(--status-info-text)]'
    if (['json', 'yaml', 'yml', 'toml', 'ini', 'env'].includes(ext)) return 'text-[var(--status-warning-text)]'
    if (['md', 'txt', 'rst', 'doc', 'docx'].includes(ext)) return 'text-[var(--status-success-text)]'
    if (['csv', 'sql', 'db', 'sqlite'].includes(ext)) return 'text-ide-accent'
    return 'text-ide-muted'
  }

  const allSelected = results.length > 0 && results.every((_, i) => selectedResults.has(i))

  return (
    <div className={clsx(
      'absolute inset-0 z-10 flex modal-overlay-responsive',
      isMobileLayout ? 'modal-overlay-sheet' : 'items-center justify-center'
    )}>
      <div className="modal-backdrop-heavy" />
      <div className="modal-surface-solid modal-shell-responsive modal-shell-sheet relative flex w-full max-w-[700px] h-[min(78dvh,550px)] sm:h-[550px] flex-col overflow-hidden">
        {/* 헤더 */}
        <div className="surface-divider-bottom flex items-start justify-between gap-3 px-4 py-3">
          <div className="min-w-0 flex-1">
            <h3 className="flex items-center gap-2 text-sm font-medium text-ide-text">
              <SearchCode size={16} className="text-ide-accent" />
              Pattern search
            </h3>
            <p className="mt-0.5 text-2xs text-ide-muted break-words">
              Search all workspace files by filename pattern</p>
          </div>
          <button onClick={onClose} className="shrink-0 p-1 rounded">
            <X size={16} className="text-ide-muted" />
          </button>
        </div>

        {/* Search Input */}
        <div className="label-surface surface-divider-bottom px-4 py-3">
          <div className={clsx('gap-2', isMobileLayout ? 'flex flex-col' : 'flex items-center')}>
            <div className="relative flex-1">
              <Search
                size={14}
                className="absolute left-3 top-1/2 -translate-y-1/2 text-ide-muted"
              />
              <input
                type="text"
                value={patternInput}
                onChange={(e: ChangeEvent<HTMLInputElement>) => setPatternInput(e.target.value)}
                onKeyDown={onKeyDown}
                placeholder="handler.py, config.py, *.tsx, test_*"
                className="w-full pl-9 pr-3 py-2 text-sm bg-ide-bg border border-ide-border rounded-lg focus:outline-none focus:border-ide-accent"
                autoFocus
              />
            </div>
            <button
              onClick={onSearch}
              disabled={isLoading || !patternInput.trim()}
              className={clsx(
                'flex items-center justify-center gap-1.5 px-4 py-2 text-sm rounded-lg transition-colors',
                isMobileLayout ? 'w-full' : '',
                isLoading || !patternInput.trim()
                  ? 'bg-ide-border text-ide-muted cursor-not-allowed'
                  : 'bg-ide-accent text-white'
              )}
            >
              {isLoading ? (
                <>
                  <Loader2 size={14} className="animate-spin" />
                  <span>Searching...</span>
                </>
              ) : (
                <>
                  <FolderSearch size={14} />
                  <span>Search</span>
                </>
              )}
            </button>
          </div>

          {/* Search Path 표시 */}
          {rootPath && (
            <div className="mt-2 flex items-start gap-1.5 text-2xs text-ide-muted">
              <FolderOpen size={12} className="mt-0.5 shrink-0" />
              <span className="shrink-0">Search Path:</span>
              <span className="min-w-0 break-all font-mono text-ide-text">{rootPath}</span>
            </div>
          )}

          {/* Help */}
          <div className="mt-2 text-2xs">
            💡 Separate patterns with commas or spaces | * wildcard supported | Example: *handler*, test_*.py</div>
        </div>

        {/* Search 결과 */}
        <div className="flex-1 overflow-y-auto p-4">
          {error && (
            <div className="flex items-center gap-2 p-3 bg-[var(--status-danger-surface)] border border-[var(--status-danger-border)] rounded-lg text-[var(--status-danger-text)] text-sm mb-4">
              <AlertCircle size={16} />
              <span>{error}</span>
            </div>
          )}

          {results.length > 0 && (
            <>
              {/* 결과 헤더 */}
              <div className="flex items-center justify-between mb-3">
                <span className="text-xs text-ide-muted">
                  {results.length} files found</span>
                <button
                  onClick={onSelectAll}
                  className="flex items-center gap-1 text-xs text-ide-accent hover:text-ide-accent"
                >
                  {allSelected ? (
                    <>
                      <CheckSquare size={14} />
                      <span>Clear All</span>
                    </>
                  ) : (
                    <>
                      <Square size={14} />
                      <span>Select All</span>
                    </>
                  )}
                </button>
              </div>

              {/* 결과 목록 */}
              <div className="space-y-1">
                {results.map((file, index) => (
                  <div
                    key={file.path}
                    onClick={() => onToggleResult(index)}
                    className={clsx(
                      'flex items-center gap-3 px-3 py-2 rounded-lg cursor-pointer transition-colors',
                      selectedResults.has(index)
                        ? 'border border-ide-accent/35'
                        : 'border border-transparent'
                    )}
                  >
                    {/* 체크박스 */}
                    <div
                      className={clsx(
                        'w-4 h-4 rounded border flex items-center justify-center shrink-0 transition-colors',
                        selectedResults.has(index)
                          ? 'bg-ide-accent border-ide-accent'
                          : 'border-ide-border'
                      )}
                    >
                      {selectedResults.has(index) && <Check size={10} className="text-white" />}
                    </div>

                    {/* 파일 아이콘 */}
                    <FileText size={14} className={getFileColor(file.name)} />

                    {/* 파일 Info */}
                    <div className="flex-1 min-w-0">
                      <div className="text-sm text-ide-text font-medium truncate">
                        {file.name}
                      </div>
                      <div className="text-2xs text-ide-muted font-mono truncate">
                        {file.parent_dir || '/'}
                      </div>
                    </div>

                    {/* 확장자 배지 */}
                    {file.extension && (
                      <span className="px-1.5 py-0.5 text-2xs bg-ide-panel rounded text-ide-muted">
                        {file.extension}
                      </span>
                    )}
                  </div>
                ))}
              </div>
            </>
          )}

          {/* 빈 상태 */}
          {!isLoading && !error && results.length === 0 && (
            <div className="flex flex-col items-center justify-center py-12 text-center">
              <div className="p-4 rounded-full mb-4">
                <SearchCode size={32} className="text-ide-muted" />
              </div>
              <p className="text-sm text-ide-muted mb-2">Enter a filename pattern and search</p>
              <p className="text-2xs max-w-xs">
                Example: handler.py, config.py, *.tsx, test_*</p>
            </div>
          )}
        </div>

        {/* 푸터 */}
        <div className={clsx(
          'surface-divider-top px-4 py-3',
          isMobileLayout ? 'label-surface' : ''
        )}>
          <div className={clsx(
            'gap-2',
            isMobileLayout ? 'flex flex-col' : 'flex items-center justify-between'
          )}>
            <div className="text-xs text-ide-muted">
              {selectedResults.size > 0 && (
                <span className="text-ide-accent font-medium">{selectedResults.size} Selected</span>
              )}
            </div>
            <div className="flex modal-footer-stack items-center gap-2">
              <button
                onClick={onClose}
                className="w-full sm:w-auto px-3 py-1.5 text-xs text-ide-muted hover:text-ide-text rounded"
              >
                Cancel
              </button>
              <button
                onClick={onAddSelected}
                disabled={selectedResults.size === 0}
                className={clsx(
                  'w-full sm:w-auto px-3 py-1.5 text-xs rounded transition-colors',
                  selectedResults.size > 0
                    ? 'bg-ide-accent text-white'
                    : 'bg-ide-border text-ide-muted cursor-not-allowed'
                )}
              >
                Add to focus ({selectedResults.size})
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}

export default WorkspaceManagementModal
