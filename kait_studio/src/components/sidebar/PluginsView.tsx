/**
 * PluginsView - Plugin Management Panel
 *
 * Displays and manages KAIT plugins (Handlers, Directs, Filters).
 * Allows loading plugins from external paths.
 */
import { memo, useState, useEffect, useCallback } from 'react'
import {
  Puzzle,
  FolderPlus,
  FolderOpen,
  RefreshCw,
  Package,
  Wrench,
  Filter,
  Zap,
  ChevronRight,
  ChevronDown,
  Check,
  AlertCircle,
  Loader2,
  X,
} from 'lucide-react'
import apiClient from '../../api/client'
import FolderTreeBrowser from '../context_filters/widgets/FolderTreeBrowser'

// =============================================================================
// Types
// =============================================================================

interface PluginInfo {
  type_name: string
  display_name?: string
  description?: string
  version?: string
  is_plugin: boolean
  source_path?: string
  category?: string
}

interface PluginCategory {
  id: string
  label: string
  icon: typeof Puzzle
  plugins: PluginInfo[]
  isExpanded: boolean
}

type LoadingState = 'idle' | 'loading' | 'success' | 'error'

type PluginCategoryDefinition = Omit<PluginCategory, 'plugins' | 'isExpanded'>

const PLUGIN_CATEGORY_DEFINITIONS: PluginCategoryDefinition[] = [
  { id: 'handlers', label: 'Handlers', icon: Zap },
  { id: 'directs', label: 'Direct Providers', icon: Package },
  { id: 'filters', label: 'Context Filters', icon: Filter },
]

const createInitialPluginCategories = (): PluginCategory[] => (
  PLUGIN_CATEGORY_DEFINITIONS.map((category) => ({
    ...category,
    plugins: [],
    isExpanded: true,
  }))
)

const pluginListKey = (plugin: PluginInfo, fallbackCategoryId: string) => (
  `${plugin.category || fallbackCategoryId}:${plugin.type_name}`
)

const arePluginInfoEqual = (previous: PluginInfo, next: PluginInfo): boolean => (
  previous.type_name === next.type_name
  && previous.display_name === next.display_name
  && previous.description === next.description
  && previous.version === next.version
  && previous.is_plugin === next.is_plugin
  && previous.source_path === next.source_path
  && previous.category === next.category
)

const reconcilePluginList = (
  previousPlugins: PluginInfo[],
  nextPlugins: PluginInfo[],
  categoryId: string,
): PluginInfo[] => {
  if (nextPlugins.length === 0) {
    return previousPlugins.length === 0 ? previousPlugins : nextPlugins
  }
  if (previousPlugins.length === 0) return nextPlugins

  const previousByKey = new Map(
    previousPlugins.map((plugin) => [pluginListKey(plugin, categoryId), plugin]),
  )
  let sameList = previousPlugins.length === nextPlugins.length

  const reconciledPlugins = nextPlugins.map((nextPlugin, index) => {
    const previousPlugin = previousByKey.get(pluginListKey(nextPlugin, categoryId))
    const reconciledPlugin = previousPlugin && arePluginInfoEqual(previousPlugin, nextPlugin)
      ? previousPlugin
      : nextPlugin

    if (sameList && previousPlugins[index] !== reconciledPlugin) {
      sameList = false
    }

    return reconciledPlugin
  })

  return sameList ? previousPlugins : reconciledPlugins
}

// =============================================================================
// PluginsView Component
// =============================================================================

function PluginsView() {
  // State
  const [categories, setCategories] = useState<PluginCategory[]>(createInitialPluginCategories)
  const [loadingState, setLoadingState] = useState<LoadingState>('idle')
  const [error, setError] = useState<string | null>(null)
  const [pluginPath, setPluginPath] = useState('')
  const [isAddingPath, setIsAddingPath] = useState(false)
  const [isRefreshingRuntime, setIsRefreshingRuntime] = useState(false)
  const [pluginPaths, setPluginPaths] = useState<string[]>([])
  const [pathPickerOpen, setPathPickerOpen] = useState(false)
  const [pathPickerSelection, setPathPickerSelection] = useState<string[]>([])

  // Fetch plugins from backend
  const fetchPlugins = useCallback(async () => {
    setLoadingState('loading')
    setError(null)

    try {
      const [data, pathResponse] = await Promise.all([
        apiClient.listPlugins(),
        apiClient.listPluginPaths()
      ])

      setCategories(prev => {
        let changed = false
        const nextCategories = prev.map(cat => {
          const plugins = reconcilePluginList(
            cat.plugins,
            data[cat.id as keyof typeof data] || [],
            cat.id,
          )

          if (plugins === cat.plugins) return cat
          changed = true
          return { ...cat, plugins }
        })

        return changed ? nextCategories : prev
      })
      setPluginPaths(pathResponse.paths || [])
      setLoadingState('success')
    } catch (err) {
      console.error('Failed to fetch plugins:', err)
      setError('Failed to load plugins')
      setLoadingState('error')
    }
  }, [])

  // Load plugins on mount
  useEffect(() => {
    fetchPlugins()
  }, [fetchPlugins])

  // Toggle category expansion
  const toggleCategory = (categoryId: string) => {
    setCategories(prev => prev.map(cat =>
      cat.id === categoryId ? { ...cat, isExpanded: !cat.isExpanded } : cat
    ))
  }

  // Add plugin path
  const handleAddPluginPath = async () => {
    if (!pluginPath.trim()) return

    setIsAddingPath(true)
    try {
      await apiClient.addPluginPath(pluginPath.trim())
      await apiClient.refreshPlugins()
      setPluginPath('')
      await fetchPlugins()
    } catch (err) {
      console.error('Failed to add plugin path:', err)
      setError('Failed to add plugin path')
    } finally {
      setIsAddingPath(false)
    }
  }

  const handleConfirmPathPicker = () => {
    const selected = pathPickerSelection[0] || ''
    if (selected) {
      setPluginPath(selected)
    }
    setPathPickerOpen(false)
  }

  const handleRefreshRuntime = async () => {
    setIsRefreshingRuntime(true)
    setError(null)
    try {
      await apiClient.refreshPlugins()
      await fetchPlugins()
    } catch (err) {
      console.error('Failed to refresh plugin runtime:', err)
      setError('Failed to refresh plugin runtime')
    } finally {
      setIsRefreshingRuntime(false)
    }
  }

  return (
    <div
      className="panel-surface panel-surface-left flex flex-col h-full overflow-hidden"
    >
      {/* Header */}
      <div className="panel-chrome space-y-3 px-4 py-3">
        <div className="flex items-center justify-between">
          <h2 className="flex items-baseline gap-1.5 text-sm font-semibold text-ide-text">
            Plugins
            <span className="text-[11px] font-normal tabular-nums">
              {categories.reduce((sum, cat) => sum + cat.plugins.length, 0)}
            </span>
          </h2>
          <button
            onClick={handleRefreshRuntime}
            disabled={loadingState === 'loading' || isRefreshingRuntime}
            className="p-1.5 rounded hover:bg-ide-hover transition-colors text-ide-muted hover:text-ide-text disabled:opacity-50"
            title="Refresh plugin runtime"
          >
            <RefreshCw
              size={14}
              className={loadingState === 'loading' || isRefreshingRuntime ? 'animate-spin' : ''}
            />
          </button>
        </div>
        <div className="text-[11px] truncate" title={pluginPaths.join('\n')}>
          Runtime roots: {pluginPaths.length}
        </div>

        {/* Add Plugin Path */}
        <div className="flex gap-2">
          <input
            type="text"
            placeholder="Plugin path..."
            value={pluginPath}
            onChange={(e) => setPluginPath(e.target.value)}
            onKeyDown={(e) => e.key === 'Enter' && handleAddPluginPath()}
            className="input-sm flex-1"
          />
          <button
            onClick={() => {
              setPathPickerSelection(pluginPath ? [pluginPath] : [])
              setPathPickerOpen(true)
            }}
            className="btn btn-sm px-2"
            title="Browse plugin folder"
          >
            <FolderOpen size={14} />
          </button>
          <button
            onClick={handleAddPluginPath}
            disabled={!pluginPath.trim() || isAddingPath}
            className="btn btn-sm btn-primary px-2"
            title="Add plugin path"
          >
            {isAddingPath ? (
              <Loader2 size={14} className="animate-spin" />
            ) : (
              <FolderPlus size={14} />
            )}
          </button>
        </div>
      </div>

      {/* Error Display */}
      {error && (
        <div className="mx-4 mb-2 p-2 bg-red-500/10 border border-red-500/20 rounded text-xs text-red-400 flex items-center gap-2">
          <AlertCircle size={12} />
          {error}
        </div>
      )}

      {/* Plugin Categories */}
      <div className="flex-1 overflow-y-auto scrollbar-thin">
        {loadingState === 'loading' && categories.every(c => c.plugins.length === 0) ? (
          <div className="flex flex-col items-center justify-center h-full text-ide-muted">
            <Loader2 size={24} className="animate-spin mb-2" />
            <span className="text-sm">Loading plugins...</span>
          </div>
        ) : (
          <div className="py-2">
            {categories.map((category) => (
              <div key={category.id} className="mb-1">
                {/* Category Header */}
                <button
                  onClick={() => toggleCategory(category.id)}
                  className="w-full flex items-center gap-2 px-4 py-1.5 text-xs font-medium text-ide-muted hover:text-ide-text hover:bg-ide-hover transition-colors"
                >
                  {category.isExpanded ? (
                    <ChevronDown size={12} />
                  ) : (
                    <ChevronRight size={12} />
                  )}
                  <category.icon size={14} />
                  <span className="flex-1 text-left">{category.label}</span>
                  <span className="">
                    {category.plugins.length}
                  </span>
                </button>

                {/* Plugin List */}
                {category.isExpanded && (
                  <div className="ml-4">
                    {category.plugins.length === 0 ? (
                      <div className="px-4 py-2 text-xs italic">
                        No plugins loaded
                      </div>
                    ) : (
                      category.plugins.map((plugin) => (
                        <PluginItem key={pluginListKey(plugin, category.id)} plugin={plugin} />
                      ))
                    )}
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </div>

      {pathPickerOpen && (
        <div className="fixed inset-0 z-tooltip flex items-center justify-center bg-black/60">
          <div className="w-[720px] max-w-[90vw] h-[540px] max-h-[85vh] bg-ide-bg border border-ide-border rounded-xl flex flex-col overflow-hidden">
            <div className="flex items-center justify-between px-4 py-3 surface-chrome-header">
              <h3 className="text-sm font-medium text-ide-text">Select plugin path</h3>
              <button
                onClick={() => setPathPickerOpen(false)}
                className="p-1 text-ide-muted hover:text-ide-text hover:bg-ide-hover rounded"
                title="Close"
              >
                <X size={14} />
              </button>
            </div>

            <div className="flex-1 overflow-hidden">
              <FolderTreeBrowser
                mode="folder"
                multiple={false}
                value={pathPickerSelection[0] ?? ''}
                onChange={(value) => {
                  const normalized = Array.isArray(value) ? value : value ? [value] : []
                  setPathPickerSelection(normalized.slice(0, 1))
                }}
              />
            </div>

            <div className="flex items-center justify-between px-4 py-3">
              <span className="text-xs text-ide-muted truncate pr-2">
                {pathPickerSelection[0] || 'No folder selected'}
              </span>
              <div className="flex items-center gap-2">
                <button
                  onClick={() => setPathPickerOpen(false)}
                  className="px-3 py-1.5 text-xs text-ide-muted hover:text-ide-text hover:bg-ide-hover rounded transition-colors"
                >
                  Cancel
                </button>
                <button
                  onClick={handleConfirmPathPicker}
                  disabled={pathPickerSelection.length === 0}
                  className="px-3 py-1.5 text-xs bg-ide-accent text-white rounded disabled:bg-ide-border disabled:text-ide-muted transition-colors"
                >
                  Use selected path
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}

// =============================================================================
// PluginItem Component
// =============================================================================

interface PluginItemProps {
  plugin: PluginInfo
}

const arePluginsViewPropsEqual = () => true

const PluginItem = memo(function PluginItem({ plugin }: PluginItemProps) {
  const [isExpanded, setIsExpanded] = useState(false)

  return (
    <div className="border-l border-ide-border/50">
      <button
        onClick={() => setIsExpanded(!isExpanded)}
        className="w-full flex items-center gap-2 px-3 py-1.5 text-xs hover:bg-ide-hover transition-colors group"
      >
        <Wrench size={12} className="text-ide-muted group-hover:text-ide-accent" />
        <span className="flex-1 text-left text-ide-text truncate">
          {plugin.display_name || plugin.type_name}
        </span>
        {plugin.is_plugin && (
          <span className="px-1.5 py-0.5 text-[10px] text-ide-accent rounded">
            ext
          </span>
        )}
        <Check size={12} className="text-green-500" />
      </button>

      {isExpanded && (
        <div className="px-3 py-2 text-xs space-y-1">
          <div className="text-ide-muted">
            <span className="">Type: </span>
            {plugin.type_name}
          </div>
          {plugin.description && (
            <div className="text-ide-muted">
              <span className="">Desc: </span>
              {plugin.description}
            </div>
          )}
          {plugin.version && (
            <div className="text-ide-muted">
              <span className="">Ver: </span>
              {plugin.version}
            </div>
          )}
          {plugin.source_path && (
            <div className="text-ide-muted truncate" title={plugin.source_path}>
              <span className="">Path: </span>
              {plugin.source_path}
            </div>
          )}
        </div>
      )}
    </div>
  )
})

export default memo(PluginsView, arePluginsViewPropsEqual)
