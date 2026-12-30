import { useState, useMemo, useCallback, type ChangeEvent, type MouseEvent } from 'react'
import { X, FolderKanban, FileText, Folder, Plus, Trash2, Search, ChevronRight, ChevronDown, Settings, RefreshCw } from 'lucide-react'
import clsx from 'clsx'
import FolderTreeBrowser from './FolderTreeBrowser'

/** Tab type */
type TabType = 'files' | 'folders'

/** Browser mode */
type BrowserMode = 'file' | 'folder'

/** Project file config */
interface ProjectFile {
  filename?: string
  file_path?: string
  url?: string
}

/** Project folder config */
interface ProjectFolder {
  name?: string
  folder_path?: string
  recursive?: boolean
  file_extensions?: string[]
  exclude_patterns?: string[]
  max_files?: number
  max_file_size?: string
  max_file_content_length?: number
}

/** Project config */
interface ProjectConfig {
  files?: ProjectFile[]
  folders?: ProjectFolder[]
}

/** Component props */
interface ProjectManagementModalProps {
  isOpen: boolean
  onClose: () => void
  config?: ProjectConfig
  onChange: (config: ProjectConfig) => void
}

/** Files panel props */
interface FilesPanelProps {
  files: ProjectFile[]
  allFiles: ProjectFile[]
  onRemove: (index: number) => void
}

/** Folders panel props */
interface FoldersPanelProps {
  folders: ProjectFolder[]
  allFolders: ProjectFolder[]
  expandedFolders: Set<number>
  setExpandedFolders: (folders: Set<number>) => void
  editingFolder: number | null
  setEditingFolder: (index: number | null) => void
  onRemove: (index: number) => void
  onUpdate: (index: number, updates: Partial<ProjectFolder>) => void
}

/** Folder settings props */
interface FolderSettingsProps {
  folder: ProjectFolder
  isEditing: boolean
  onUpdate: (updates: Partial<ProjectFolder>) => void
}

/** Browser overlay props */
interface BrowserOverlayProps {
  mode: BrowserMode
  onClose: () => void
  onSelect: (selection: string[]) => void
}

/**
 * ProjectManagementModal - 프로젝트 필터 전체 관리 모달
 *
 * 파일과 폴더를 시각적으로 관리하고, 폴더별 상세 Settings을 편하게 할 수 있는 UI
 */
export default function ProjectManagementModal({ isOpen, onClose, config, onChange }: ProjectManagementModalProps) {
  const [activeTab, setActiveTab] = useState<TabType>('files')
  const [searchQuery, setSearchQuery] = useState('')
  const [showBrowser, setShowBrowser] = useState(false)
  const [browserMode, setBrowserMode] = useState<BrowserMode>('file')
  const [expandedFolders, setExpandedFolders] = useState<Set<number>>(new Set())
  const [editingFolder, setEditingFolder] = useState<number | null>(null)

  const files = useMemo(() => config?.files || [], [config?.files])
  const folders = useMemo(() => config?.folders || [], [config?.folders])

  // Search files 필터링
  const filteredFiles = useMemo(() => {
    if (!searchQuery.trim()) return files
    const query = searchQuery.toLowerCase()
    return files.filter(f =>
      f.filename?.toLowerCase().includes(query) ||
      f.file_path?.toLowerCase().includes(query)
    )
  }, [files, searchQuery])

  // 폴더 Search 필터링
  const filteredFolders = useMemo(() => {
    if (!searchQuery.trim()) return folders
    const query = searchQuery.toLowerCase()
    return folders.filter(f =>
      f.name?.toLowerCase().includes(query) ||
      f.folder_path?.toLowerCase().includes(query)
    )
  }, [folders, searchQuery])

  // Add file
  const handleAddFiles = useCallback((selectedPaths: string[]) => {
    const newFiles: ProjectFile[] = selectedPaths.map(filePath => {
      const filename = filePath.split(/[\\/]/).pop()
      return {
        filename,
        file_path: filePath
      }
    })

    // 중복 제거
    const existingPaths = new Set(files.map(f => f.file_path))
    const uniqueNewFiles = newFiles.filter(f => !existingPaths.has(f.file_path))

    if (uniqueNewFiles.length > 0) {
      onChange({
        ...config,
        files: [...files, ...uniqueNewFiles]
      })
    }

    setShowBrowser(false)
  }, [files, config, onChange])

  // 파일 제거
  const handleRemoveFile = useCallback((index: number) => {
    const newFiles = files.filter((_, i) => i !== index)
    onChange({ ...config, files: newFiles })
  }, [files, config, onChange])

  // Add folder
  const handleAddFolder = useCallback((selectedPaths: string[]) => {
    if (selectedPaths.length === 0) return

    const folderPath = selectedPaths[0]
    const folderName = folderPath.split(/[\\/]/).pop()

    // 중복 체크
    const existingPaths = new Set(folders.map(f => f.folder_path))
    if (existingPaths.has(folderPath)) {
      setShowBrowser(false)
      return
    }

    const newFolder: ProjectFolder = {
      name: folderName,
      folder_path: folderPath,
      recursive: true,
      file_extensions: ['.py', '.js', '.jsx', '.ts', '.tsx', '.md', '.txt', '.json'],
      exclude_patterns: ['node_modules', '__pycache__', '.git', 'dist', 'build', '.venv'],
      max_files: 50,
      max_file_size: '1MB',
      max_file_content_length: 0
    }

    onChange({
      ...config,
      folders: [...folders, newFolder]
    })

    setShowBrowser(false)
    // 새로 Add된 폴더를 Edit 모드로
    setEditingFolder(folders.length)
  }, [folders, config, onChange])

  // 폴더 제거
  const handleRemoveFolder = useCallback((index: number) => {
    const newFolders = folders.filter((_, i) => i !== index)
    onChange({ ...config, folders: newFolders })
    if (editingFolder === index) setEditingFolder(null)
  }, [folders, config, onChange, editingFolder])

  // 폴더 Settings 업데이트
  const handleUpdateFolder = useCallback((index: number, updates: Partial<ProjectFolder>) => {
    const newFolders = folders.map((folder, i) =>
      i === index ? { ...folder, ...updates } : folder
    )
    onChange({ ...config, folders: newFolders })
  }, [folders, config, onChange])

  // 브라우저 열기
  const openBrowser = (mode: BrowserMode) => {
    setBrowserMode(mode)
    setShowBrowser(true)
  }

  if (!isOpen) return null

  return (
    <div className="modal-overlay-heavy z-50">
      <div className="modal-surface-solid w-[900px] max-w-[95vw] h-[700px] max-h-[90vh] rounded-xl flex flex-col overflow-hidden">
        {/* 헤더 */}
        <div className="label-surface surface-divider-bottom flex items-center justify-between px-5 py-4">
          <div className="flex items-center gap-3">
            <div className="p-2 bg-orange-500/20 rounded-lg">
              <FolderKanban size={20} className="text-orange-400" />
            </div>
            <div>
              <h2 className="text-base font-semibold text-ide-text">Project management</h2>
              <p className="text-2xs text-ide-muted mt-0.5">
                File{files.length}· Folder{folders.length}</p>
            </div>
          </div>
          <button
            onClick={onClose}
            className="p-2 rounded-lg text-ide-muted hover:text-ide-text transition-colors"
          >
            <X size={20} />
          </button>
        </div>

        {/* 탭 + Search */}
        <div className="label-surface surface-divider-bottom flex items-center justify-between px-5 py-3">
          <div className="flex gap-1">
            <button
              onClick={() => setActiveTab('files')}
              className={clsx(
                'px-4 py-2 text-sm rounded-lg transition-all',
                activeTab === 'files'
                  ? 'bg-orange-500/20 text-orange-300 font-medium'
                  : 'text-ide-muted hover:text-ide-text'
              )}
            >
              <FileText size={14} className="inline mr-2" />
              File ({files.length})
            </button>
            <button
              onClick={() => setActiveTab('folders')}
              className={clsx(
                'px-4 py-2 text-sm rounded-lg transition-all',
                activeTab === 'folders'
                  ? 'bg-orange-500/20 text-orange-300 font-medium'
                  : 'text-ide-muted hover:text-ide-text'
              )}
            >
              <Folder size={14} className="inline mr-2" />
              Folder ({folders.length})
            </button>
          </div>

          <div className="flex items-center gap-2">
            <div className="relative">
              <Search size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-ide-muted" />
              <input
                type="text"
                value={searchQuery}
                onChange={(e: ChangeEvent<HTMLInputElement>) => setSearchQuery(e.target.value)}
                placeholder="Search..."
                className="pl-9 pr-3 py-1.5 text-sm bg-ide-bg border border-ide-border rounded-lg text-ide-text placeholder-ide-muted focus:outline-none focus:border-orange-500/50 w-48"
              />
            </div>
            <button
              onClick={() => openBrowser(activeTab === 'files' ? 'file' : 'folder')}
              className="flex items-center gap-2 px-3 py-1.5 bg-orange-500/20 hover:bg-orange-500/30 text-orange-300 text-sm rounded-lg transition-colors"
            >
              <Plus size={14} />
              {activeTab === 'files' ? 'Add file' : 'Add folder'}
            </button>
          </div>
        </div>

        {/* 콘텐츠 */}
        <div className="flex-1 overflow-hidden">
          {activeTab === 'files' ? (
            <FilesPanel
              files={filteredFiles}
              allFiles={files}
              onRemove={handleRemoveFile}
            />
          ) : (
            <FoldersPanel
              folders={filteredFolders}
              allFolders={folders}
              expandedFolders={expandedFolders}
              setExpandedFolders={setExpandedFolders}
              editingFolder={editingFolder}
              setEditingFolder={setEditingFolder}
              onRemove={handleRemoveFolder}
              onUpdate={handleUpdateFolder}
            />
          )}
        </div>

        {/* 푸터 */}
        <div className="flex items-center justify-end gap-3 px-5 py-4 border-t border-ide-border">
          <button
            onClick={onClose}
            className="px-4 py-2 text-sm text-ide-muted hover:text-ide-text transition-colors"
          >
            Close
          </button>
        </div>
      </div>

      {/* 파일/폴더 브라우저 오버레이 */}
      {showBrowser && (
        <BrowserOverlay
          mode={browserMode}
          onClose={() => setShowBrowser(false)}
          onSelect={browserMode === 'file' ? handleAddFiles : handleAddFolder}
        />
      )}
    </div>
  )
}

/**
 * 파일 목록 패널
 */
function FilesPanel({ files, allFiles, onRemove }: FilesPanelProps) {
  if (files.length === 0) {
    return (
      <div className="flex flex-col items-center justify-center h-full text-ide-muted">
        <FileText size={48} className="mb-4 opacity-30" />
        <p className="text-sm">No registered files</p>
        <p className="text-2xs mt-1">Click the "Add file" button above</p>
      </div>
    )
  }

  return (
    <div className="h-full overflow-y-auto p-4">
      <div className="space-y-2">
        {files.map((file, displayIndex) => {
          // allFiles에서 실제 인덱스 찾기
          const actualIndex = allFiles.findIndex(f => f.file_path === file.file_path)

          return (
            <div
              key={file.file_path || displayIndex}
              className="group overlay-anchor overlay-anchor--interactive overlay-anchor--pad-end-xs flex items-center gap-3 p-3 hover:bg-ide-panel border border-ide-border/50 rounded-lg transition-colors"
            >
              <FileText size={16} className="text-orange-400 flex-shrink-0" />
              <div className="flex-1 min-w-0">
                <div className="text-sm text-ide-text font-medium truncate">
                  {file.filename || file.file_path?.split(/[\\/]/).pop()}
                </div>
                <div className="text-2xs text-ide-muted truncate mt-0.5">
                  {file.file_path || file.url || '(No path)'}
                </div>
              </div>
              <button
                onClick={() => onRemove(actualIndex)}
                className="overlay-rail overlay-rail--end overlay-reveal p-1.5 text-ide-muted hover:text-ide-error transition-all"
                title="Remove file"
              >
                <Trash2 size={14} />
              </button>
            </div>
          )
        })}
      </div>
    </div>
  )
}

/**
 * 폴더 목록 패널
 */
function FoldersPanel({
  folders,
  allFolders,
  expandedFolders,
  setExpandedFolders,
  editingFolder,
  setEditingFolder,
  onRemove,
  onUpdate
}: FoldersPanelProps) {
  const toggleExpand = (index: number) => {
    const newExpanded = new Set(expandedFolders)
    if (newExpanded.has(index)) {
      newExpanded.delete(index)
    } else {
      newExpanded.add(index)
    }
    setExpandedFolders(newExpanded)
  }

  if (folders.length === 0) {
    return (
      <div className="flex flex-col items-center justify-center h-full text-ide-muted">
        <Folder size={48} className="mb-4 opacity-30" />
        <p className="text-sm">No registered folders</p>
        <p className="text-2xs mt-1">Click the "Add folder" button above</p>
      </div>
    )
  }

  return (
    <div className="h-full overflow-y-auto p-4">
      <div className="space-y-3">
        {folders.map((folder, displayIndex) => {
          const actualIndex = allFolders.findIndex(f => f.folder_path === folder.folder_path)
          const isExpanded = expandedFolders.has(actualIndex)
          const isEditing = editingFolder === actualIndex

          return (
            <div
              key={folder.folder_path || displayIndex}
              className="border border-ide-border/50 rounded-lg overflow-hidden"
            >
              {/* 폴더 헤더 */}
              <div
                className="group overlay-anchor overlay-anchor--interactive overlay-anchor--pad-end-md flex items-center gap-3 p-3 hover:bg-ide-panel cursor-pointer transition-colors"
                onClick={() => toggleExpand(actualIndex)}
              >
                <button className="text-ide-muted">
                  {isExpanded ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
                </button>
                <Folder size={16} className="text-orange-400 flex-shrink-0" />
                <div className="flex-1 min-w-0">
                  <div className="text-sm text-ide-text font-medium truncate">
                    {folder.name || folder.folder_path?.split(/[\\/]/).pop()}
                  </div>
                  <div className="text-2xs text-ide-muted truncate mt-0.5">
                    {folder.folder_path}
                  </div>
                </div>
                <div className="flex items-center gap-2 pr-20">
                  {folder.recursive && (
                    <span className="px-2 py-0.5 bg-blue-500/20 text-blue-300 text-2xs rounded">
                      <RefreshCw size={10} className="inline mr-1" />
                      Recursive
                    </span>
                  )}
                  <span className="px-2 py-0.5 bg-ide-border text-ide-muted text-2xs rounded">
                    Max {folder.max_files || 50}
                  </span>
                </div>
                <div className="overlay-rail overlay-rail--end overlay-reveal items-center gap-1">
                  <button
                    onClick={(e: MouseEvent) => {
                      e.stopPropagation()
                      setEditingFolder(isEditing ? null : actualIndex)
                      if (!isExpanded) toggleExpand(actualIndex)
                    }}
                    className={clsx(
                      'p-1.5 rounded transition-colors',
                      isEditing ? 'bg-orange-500/20 text-orange-300' : 'text-ide-muted hover:text-ide-text'
                    )}
                    title="Edit settings"
                  >
                    <Settings size={14} />
                  </button>
                  <button
                    onClick={(e: MouseEvent) => {
                      e.stopPropagation()
                      onRemove(actualIndex)
                    }}
                    className="p-1.5 text-ide-muted hover:text-ide-error transition-colors"
                    title="Remove folder"
                  >
                    <Trash2 size={14} />
                  </button>
                </div>
              </div>

              {/* 폴더 상세 Settings (확장 시) */}
              {isExpanded && (
                <div className="border-t border-ide-border/50 p-4">
                  <FolderSettings
                    folder={folder}
                    isEditing={isEditing}
                    onUpdate={(updates) => onUpdate(actualIndex, updates)}
                  />
                </div>
              )}
            </div>
          )
        })}
      </div>
    </div>
  )
}

/**
 * 폴더 상세 Settings
 */
function FolderSettings({ folder, isEditing, onUpdate }: FolderSettingsProps) {
  return (
    <div className="space-y-4">
      {/* 기본 Info */}
      <div className="grid grid-cols-2 gap-4">
        <div>
          <label className="block text-2xs text-ide-muted mb-1">Folder name</label>
          <input
            type="text"
            value={folder.name || ''}
            onChange={(e: ChangeEvent<HTMLInputElement>) => onUpdate({ name: e.target.value })}
            disabled={!isEditing}
            className={clsx(
              'w-full px-3 py-2 text-sm bg-ide-bg border border-ide-border rounded-lg text-ide-text',
              isEditing ? 'focus:outline-none focus:border-orange-500/50' : 'opacity-60'
            )}
          />
        </div>
        <div>
          <label className="block text-2xs text-ide-muted mb-1">Max file count</label>
          <input
            type="number"
            value={folder.max_files || 50}
            onChange={(e: ChangeEvent<HTMLInputElement>) => onUpdate({ max_files: parseInt(e.target.value) || 50 })}
            disabled={!isEditing}
            min={1}
            max={500}
            className={clsx(
              'w-full px-3 py-2 text-sm bg-ide-bg border border-ide-border rounded-lg text-ide-text',
              isEditing ? 'focus:outline-none focus:border-orange-500/50' : 'opacity-60'
            )}
          />
        </div>
      </div>

      {/* 옵션 토글 */}
      <div className="flex items-center gap-6">
        <label className="flex items-center gap-2 cursor-pointer">
          <input
            type="checkbox"
            checked={folder.recursive ?? true}
            onChange={(e: ChangeEvent<HTMLInputElement>) => onUpdate({ recursive: e.target.checked })}
            disabled={!isEditing}
            className="w-4 h-4 rounded border-ide-border bg-ide-bg text-orange-500 focus:ring-orange-500/30"
          />
          <span className="text-sm text-ide-text">Recursive scan</span>
        </label>
        <div className="text-2xs text-ide-muted">
          Max file size: {folder.max_file_size || '1MB'}
        </div>
      </div>

      {/* 파일 확장자 */}
      <div>
        <label className="block text-2xs text-ide-muted mb-1">File extensions (comma-separated)</label>
        <input
          type="text"
          value={(folder.file_extensions || []).join(', ')}
          onChange={(e: ChangeEvent<HTMLInputElement>) => {
            const extensions = e.target.value.split(',').map(s => s.trim()).filter(Boolean)
            onUpdate({ file_extensions: extensions })
          }}
          disabled={!isEditing}
          placeholder=".py, .js, .tsx, .md"
          className={clsx(
            'w-full px-3 py-2 text-sm bg-ide-bg border border-ide-border rounded-lg text-ide-text',
            isEditing ? 'focus:outline-none focus:border-orange-500/50' : 'opacity-60'
          )}
        />
      </div>

      {/* 제외 패턴 */}
      <div>
        <label className="block text-2xs text-ide-muted mb-1">Exclude patterns (comma-separated)</label>
        <input
          type="text"
          value={(folder.exclude_patterns || []).join(', ')}
          onChange={(e: ChangeEvent<HTMLInputElement>) => {
            const patterns = e.target.value.split(',').map(s => s.trim()).filter(Boolean)
            onUpdate({ exclude_patterns: patterns })
          }}
          disabled={!isEditing}
          placeholder="node_modules, __pycache__, .git"
          className={clsx(
            'w-full px-3 py-2 text-sm bg-ide-bg border border-ide-border rounded-lg text-ide-text',
            isEditing ? 'focus:outline-none focus:border-orange-500/50' : 'opacity-60'
          )}
        />
      </div>
    </div>
  )
}

/**
 * 파일/폴더 브라우저 오버레이
 */
function BrowserOverlay({ mode, onClose, onSelect }: BrowserOverlayProps) {
  const [selection, setSelection] = useState<string[]>([])

  const handleConfirm = () => {
    if (selection.length > 0) {
      onSelect(selection)
    }
    onClose()
  }

  return (
    <div className="fixed inset-0 z-tooltip flex items-center justify-center p-4">
      <div className="modal-backdrop-heavy" />
      <div className="modal-surface-solid relative w-[700px] max-w-[90vw] h-[500px] max-h-[80vh] rounded-xl flex flex-col overflow-hidden">
        <div className="surface-divider-bottom flex items-center justify-between px-4 py-3">
          <h3 className="text-sm font-medium text-ide-text">
            {mode === 'file' ? 'Select file' : 'Select folder'}
          </h3>
          <button onClick={onClose} className="p-1 text-ide-muted hover:text-ide-text">
            <X size={16} />
          </button>
        </div>

        <div className="flex-1 overflow-hidden">
          <FolderTreeBrowser
            mode={mode === 'file' ? 'file' : 'folder'}
            multiple={mode === 'file'}
            value={mode === 'file' ? selection : (selection[0] ?? '')}
            onChange={(value) => {
              const normalized = Array.isArray(value) ? value : value ? [value] : []
              setSelection(mode === 'file' ? normalized : normalized.slice(0, 1))
            }}
            apiMode="workspace"
          />
        </div>

        <div className="label-surface surface-divider-top flex items-center justify-between px-4 py-3">
          <span className="text-xs text-ide-muted">
            {selection.length > 0 ? `${selection.length} selected` : 'No items selected'}
          </span>
          <div className="flex gap-2">
            <button
              onClick={onClose}
              className="px-3 py-1.5 text-sm text-ide-muted hover:text-ide-text transition-colors"
            >
              Cancel
            </button>
            <button
              onClick={handleConfirm}
              disabled={selection.length === 0}
              className="px-4 py-1.5 text-sm bg-orange-500 hover:bg-orange-600 disabled:bg-ide-border disabled:text-ide-muted text-white rounded-lg transition-colors"
            >
              Confirm selection
            </button>
          </div>
        </div>
      </div>
    </div>
  )
}
