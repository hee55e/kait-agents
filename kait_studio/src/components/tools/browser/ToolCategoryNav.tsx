import { useEffect, useMemo, useState } from 'react'
import {
  Box,
  Check,
  ChevronDown,
  ChevronRight,
  Cpu,
  Folder,
  Plug,
  Search,
  Server,
  Sparkles,
  User,
  Wrench,
  Zap,
  Globe,
  Database,
  Terminal,
  Film,
  Image,
  Monitor,
  Layers,
  Settings,
  Grid,
  MessageSquare,
  Code,
  type LucideIcon,
} from 'lucide-react'
import clsx from 'clsx'
import { shallow } from 'zustand/shallow'
import useStore from '../../../stores/useStore'
import type { BrowserTool, ToolCategory } from '../../../stores/toolBrowserStore'

interface CategoryStyle {
  icon: LucideIcon
  color: string
}

const CATEGORY_STYLES: Record<string, CategoryStyle> = {
  all: { icon: Grid, color: 'text-ide-text' },
  native_tools: { icon: Zap, color: 'text-amber-400' },
  mcp: { icon: Plug, color: 'text-violet-400' },
  custom: { icon: User, color: 'text-emerald-400' },
  filesystem: { icon: Folder, color: 'text-blue-400' },
  code: { icon: Code, color: 'text-cyan-400' },
  code_execution: { icon: Terminal, color: 'text-slate-400' },
  web: { icon: Globe, color: 'text-orange-400' },
  web_search: { icon: Globe, color: 'text-orange-400' },
  search: { icon: Search, color: 'text-lime-400' },
  ai: { icon: Sparkles, color: 'text-pink-400' },
  ai_builder: { icon: Sparkles, color: 'text-purple-400' },
  agent: { icon: Cpu, color: 'text-fuchsia-400' },
  communication: { icon: MessageSquare, color: 'text-sky-400' },
  file_search: { icon: Search, color: 'text-lime-400' },
  media: { icon: Image, color: 'text-rose-400' },
  ffmpeg: { icon: Film, color: 'text-red-400' },
  rag: { icon: Database, color: 'text-amber-400' },
  core: { icon: Layers, color: 'text-indigo-400' },
  system: { icon: Settings, color: 'text-gray-400' },
  viewport: { icon: Monitor, color: 'text-blue-500' },
  utility: { icon: Wrench, color: 'text-gray-400' },
}

interface StoreState {
  toolCategories: ToolCategory[]
  allTools: BrowserTool[]
  selectedToolCategory: string
  selectedToolSource: 'all' | 'utcp' | 'custom' | 'mcp'
  toolBrowserMode: 'browse' | 'select'
  pendingToolSelection: string[]
  setToolCategory: (category: string) => void
  selectMultipleTools: (toolNames: string[]) => void
  deselectMultipleTools: (toolNames: string[]) => void
}

interface ToolCategoryNavProps {
  layout?: 'sidebar' | 'sheet'
  onCategorySelected?: () => void
}

interface CategoryItemProps {
  id: string
  label: string
  totalCount: number
  activeCount: number
  isSelected: boolean
  onClick: () => void
  hasChildren?: boolean
  isExpanded?: boolean
  depth?: number
  icon?: LucideIcon
  iconUrl?: string
  showBulkSelect?: boolean
  isCategoryFullySelected?: boolean
  onBulkToggle?: () => void
  onToggleExpand?: () => void
}

const CUSTOM_CATEGORY_RECENT_KEY = 'kait_custom_tool_category_recent_order'

function normalizeCategoryToken(value: unknown): string {
  if (typeof value !== 'string') return ''
  return value.trim().replace(/\\/g, '/').replace(/^\/+|\/+$/g, '')
}

function parseCategoryTimestamp(value: unknown): number {
  if (!value) return 0
  const parsed = Date.parse(String(value))
  return Number.isFinite(parsed) ? parsed : 0
}

function normalizeCustomRelativePath(value: unknown): string {
  const categoryPath = normalizeCategoryToken(value) || 'other'
  if (categoryPath === 'custom') return ''
  if (categoryPath.startsWith('custom/')) {
    return categoryPath.slice('custom/'.length)
  }
  return categoryPath
}

function buildCustomCategoryIds(value: unknown): string[] {
  const relativePath = normalizeCustomRelativePath(value)
  if (!relativePath) return ['custom']
  const parts = relativePath.split('/').filter(Boolean)
  const ids = ['custom']
  for (let i = 1; i <= parts.length; i += 1) {
    ids.push(`custom/${parts.slice(0, i).join('/')}`)
  }
  return ids
}

function isDescendantCategory(selected: string, categoryId: string): boolean {
  const sel = normalizeCategoryToken(selected)
  const cat = normalizeCategoryToken(categoryId)
  if (!sel || !cat) return false
  if (sel === cat) return true
  return sel.startsWith(`${cat}/`)
}

function styleKeyFromCategoryId(id: string): string {
  const normalized = normalizeCategoryToken(id)
  if (!normalized) return 'all'
  if (normalized.includes(':')) return normalized.split(':')[0]
  return normalized.split('/')[0]
}

function buildCategoryPathIds(value: unknown): string[] {
  const categoryPath = normalizeCategoryToken(value) || 'other'
  const parts = categoryPath.split('/').filter(Boolean)
  const ids: string[] = []
  for (let i = 1; i <= parts.length; i += 1) {
    ids.push(parts.slice(0, i).join('/'))
  }
  return ids
}

function getToolCategoryIds(tool: BrowserTool): string[] {
  if (tool.source === 'mcp') {
    if (tool.connectorId) {
      return ['mcp', `mcp:${tool.connectorId}`]
    }
    return ['mcp']
  }

  if (tool.source === 'custom') {
    return buildCustomCategoryIds(tool.categoryPath || tool.category)
  }

  return buildCategoryPathIds(tool.categoryPath || tool.category)
}

function pushToolNameByCategory(map: Map<string, string[]>, categoryId: string, toolName: string) {
  const existing = map.get(categoryId)
  if (existing) {
    existing.push(toolName)
    return
  }
  map.set(categoryId, [toolName])
}

function incrementCategoryCount(counts: Record<string, number>, categoryId: string) {
  counts[categoryId] = (counts[categoryId] || 0) + 1
}

function ToolCategoryNav({
  layout = 'sidebar',
  onCategorySelected,
}: ToolCategoryNavProps) {
  'use no memo'

  const {
    toolCategories,
    allTools,
    selectedToolCategory,
    selectedToolSource,
    toolBrowserMode,
    pendingToolSelection,
    setToolCategory,
    selectMultipleTools,
    deselectMultipleTools,
  } = useStore(
    (state) => ({
      toolCategories: (state as any).toolCategories,
      allTools: (state as any).allTools,
      selectedToolCategory: (state as any).selectedToolCategory,
      selectedToolSource: (state as any).selectedToolSource,
      toolBrowserMode: (state as any).toolBrowserMode,
      pendingToolSelection: (state as any).pendingToolSelection,
      setToolCategory: (state as any).setToolCategory,
      selectMultipleTools: (state as any).selectMultipleTools,
      deselectMultipleTools: (state as any).deselectMultipleTools,
    }),
    shallow,
  ) as StoreState

  const [expandedState, setExpandedState] = useState<Record<string, boolean>>({})
  const isSelectMode = toolBrowserMode === 'select'
  const isSheetLayout = layout === 'sheet'

  const pendingSelectionSet = useMemo(
    () => new Set((pendingToolSelection || []).filter(Boolean)),
    [pendingToolSelection],
  )

  const categoryCounts = useMemo((): Record<string, number> => {
    const counts: Record<string, number> = { all: allTools?.length || 0 }
    for (const category of toolCategories || []) {
      counts[category.id] = category.count || 0
    }
    return counts
  }, [toolCategories, allTools?.length])

  const {
    activeCategoryCounts,
    categoryToolMap,
    selectedScopedCategoryCounts,
  } = useMemo(() => {
    const activeCounts: Record<string, number> = { all: pendingSelectionSet.size }
    const scopedSelectedCounts: Record<string, number> = {}
    const scopedToolNamesByCategory = new Map<string, string[]>()
    if (!allTools || allTools.length === 0) {
      return {
        activeCategoryCounts: activeCounts,
        categoryToolMap: scopedToolNamesByCategory,
        selectedScopedCategoryCounts: scopedSelectedCounts,
      }
    }

    const matchesSelectedSource = selectedToolSource === 'all'
      ? () => true
      : (tool: BrowserTool) => tool.source === selectedToolSource

    for (const tool of allTools) {
      const categoryIds = getToolCategoryIds(tool)
      const isPendingSelected = pendingSelectionSet.has(tool.name)

      if (isPendingSelected) {
        for (const categoryId of categoryIds) {
          incrementCategoryCount(activeCounts, categoryId)
        }
      }

      if (!isSelectMode || !matchesSelectedSource(tool)) {
        continue
      }

      pushToolNameByCategory(scopedToolNamesByCategory, 'all', tool.name)
      for (const categoryId of categoryIds) {
        pushToolNameByCategory(scopedToolNamesByCategory, categoryId, tool.name)
        if (isPendingSelected) {
          incrementCategoryCount(scopedSelectedCounts, categoryId)
        }
      }

      if (isPendingSelected) {
        incrementCategoryCount(scopedSelectedCounts, 'all')
      }
    }

    return {
      activeCategoryCounts: activeCounts,
      categoryToolMap: scopedToolNamesByCategory,
      selectedScopedCategoryCounts: scopedSelectedCounts,
    }
  }, [allTools, isSelectMode, pendingSelectionSet, selectedToolSource])

  const customCategoryUpdatedAt = useMemo((): Record<string, number> => {
    const updatedAt: Record<string, number> = {}
    for (const tool of allTools || []) {
      if (tool.source !== 'custom') continue
      const timestamp = parseCategoryTimestamp((tool as any).updated_at || (tool as any).created_at)
      const customCategoryIds = buildCustomCategoryIds(tool.categoryPath || tool.category)
      for (const customCategoryId of customCategoryIds) {
        updatedAt[customCategoryId] = Math.max(updatedAt[customCategoryId] || 0, timestamp)
      }
    }
    return updatedAt
  }, [allTools])

  const customRecentCategoryIndex = useMemo(() => {
    const order = new Map<string, number>()
    if (typeof window === 'undefined') return order
    try {
      const raw = window.localStorage.getItem(CUSTOM_CATEGORY_RECENT_KEY)
      const parsed = raw ? JSON.parse(raw) : []
      if (!Array.isArray(parsed)) return order
      parsed.forEach((item, index) => {
        const normalized = normalizeCategoryToken(item)
        if (!normalized || order.has(normalized)) return
        order.set(normalized, index)
      })
    } catch (error) {
      console.warn('[ToolCategoryNav] Failed to read custom category recommendation order:', error)
    }
    return order
  }, [allTools])

  const childrenByParent = useMemo(() => {
    const map = new Map<string, ToolCategory[]>()

    for (const category of toolCategories || []) {
      const parentKey = category.parentId || '__root__'
      const current = map.get(parentKey) || []
      current.push(category)
      map.set(parentKey, current)
    }

    for (const [, categories] of map) {
      categories.sort((a, b) => {
        const parentId = a.parentId || b.parentId
        const isCustomBranch = parentId === 'custom' || (!!parentId && parentId.startsWith('custom/'))
        if (isCustomBranch) {
          const recommendedRankA = customRecentCategoryIndex.get(a.id) ?? Number.MAX_SAFE_INTEGER
          const recommendedRankB = customRecentCategoryIndex.get(b.id) ?? Number.MAX_SAFE_INTEGER
          if (recommendedRankA !== recommendedRankB) return recommendedRankA - recommendedRankB

          const usageDiff = (categoryCounts[b.id] || 0) - (categoryCounts[a.id] || 0)
          if (usageDiff !== 0) return usageDiff

          const updatedDiff = (customCategoryUpdatedAt[b.id] || 0) - (customCategoryUpdatedAt[a.id] || 0)
          if (updatedDiff !== 0) return updatedDiff
        }

        const priorityDiff = (a.priority ?? 100) - (b.priority ?? 100)
        if (priorityDiff !== 0) return priorityDiff
        return (a.label || a.id).localeCompare(b.label || b.id)
      })
    }
    return map
  }, [toolCategories, categoryCounts, customCategoryUpdatedAt, customRecentCategoryIndex])

  const rootCategories = childrenByParent.get('__root__') || []
  const systemRootCategories = rootCategories.filter((category) => (
    category.id !== 'mcp'
    && category.id !== 'custom'
    && !category.id.startsWith('mcp:')
    && !category.id.startsWith('custom/')
  ))
  const customRootCategory = rootCategories.find((category) => category.id === 'custom') || null
  const mcpRootCategory = rootCategories.find((category) => category.id === 'mcp') || null

  const isExpanded = (categoryId: string): boolean => {
    if (expandedState[categoryId] !== undefined) {
      return expandedState[categoryId]
    }
    if (categoryId === 'mcp' && selectedToolCategory.startsWith('mcp:')) {
      return true
    }
    return isDescendantCategory(selectedToolCategory, categoryId)
  }

  const toggleExpanded = (categoryId: string) => {
    setExpandedState((prev) => ({
      ...prev,
      [categoryId]: !isExpanded(categoryId),
    }))
  }

  const renderCategoryNode = (category: ToolCategory, depth = 0) => {
    const children = childrenByParent.get(category.id) || []
    const hasChildren = children.length > 0
    const expanded = hasChildren ? isExpanded(category.id) : false
    const isSelected = selectedToolCategory === category.id
    const totalCount = categoryCounts[category.id] || 0
    const activeCount = activeCategoryCounts[category.id] || 0
    const styleKey = styleKeyFromCategoryId(category.id)
    const fallbackIcon = category.id.startsWith('mcp:') ? Server : CATEGORY_STYLES[styleKey]?.icon
    const scopedToolNames = categoryToolMap.get(category.id) || []
    const selectedCountInScope = selectedScopedCategoryCounts[category.id] || 0
    const hasScopedTools = scopedToolNames.length > 0
    const isCategoryFullySelected = hasScopedTools && selectedCountInScope === scopedToolNames.length

    return (
      <div key={category.id}>
        <CategoryItem
          id={category.id}
          label={category.label}
          totalCount={totalCount}
          activeCount={activeCount}
          isSelected={isSelected}
          onClick={() => {
            setToolCategory(category.id)
            onCategorySelected?.()
          }}
          hasChildren={hasChildren}
          isExpanded={expanded}
          depth={depth}
          icon={fallbackIcon}
          iconUrl={category.iconUrl}
          showBulkSelect={isSelectMode && hasScopedTools}
          isCategoryFullySelected={isCategoryFullySelected}
          onBulkToggle={() => {
            if (!hasScopedTools) return
            if (isCategoryFullySelected) {
              deselectMultipleTools(scopedToolNames)
              return
            }
            selectMultipleTools(scopedToolNames)
          }}
          onToggleExpand={hasChildren ? () => toggleExpanded(category.id) : undefined}
        />

        {hasChildren && expanded && (
          <div className="space-y-0.5 animate-in slide-in-from-left-2 duration-200">
            {children.map((child) => renderCategoryNode(child, depth + 1))}
          </div>
        )}
      </div>
    )
  }

  return (
    <div
      className={clsx(
        'tool-browser-category-nav flex min-h-0 flex-col bg-ide-bg backdrop-blur-sm',
        isSheetLayout
          ? 'w-full overflow-hidden rounded-[22px] border border-ide-border/70'
          : 'w-60 shrink-0 border-r border-ide-border'
      )}
    >
      <div className={clsx(isSheetLayout ? 'border-b border-ide-border/70 p-3' : 'p-3 mb-2')}>
        <h3 className={clsx(
          'font-bold uppercase tracking-wider text-ide-muted',
          isSheetLayout ? 'mb-2 text-[10px]' : 'px-2 mb-2 text-xs'
        )}>
          Filters
        </h3>

        <CategoryItem
          id="all"
          label="All Tools"
          totalCount={categoryCounts.all}
          activeCount={activeCategoryCounts.all || 0}
          isSelected={selectedToolCategory === 'all'}
          onClick={() => {
            setToolCategory('all')
            onCategorySelected?.()
          }}
          icon={Grid}
        />
      </div>

      <div className={clsx(
        'flex-1 overflow-y-auto custom-scrollbar',
        isSheetLayout ? 'space-y-3 px-3 py-3' : 'px-3 pb-3'
      )}>
        <div>
          <h3 className={clsx(
            'font-bold uppercase tracking-wider text-ide-muted',
            isSheetLayout ? 'mb-1.5 text-[10px]' : 'px-2 mb-2 mt-1 text-xs'
          )}>
            System Categories
          </h3>
          <div className="space-y-0.5">
            {systemRootCategories.map((category) => renderCategoryNode(category))}
          </div>
        </div>

        <div>
          <h3 className={clsx(
            'font-bold uppercase tracking-wider text-ide-muted',
            isSheetLayout ? 'mb-1.5 text-[10px]' : 'px-2 mb-2 text-xs'
          )}>
            My Tool Categories
          </h3>
          <p className={clsx(
            '',
            isSheetLayout ? 'mb-1.5 text-[10px]' : 'px-2 mb-2 text-[10px]'
          )}>
            Recommended first by recent creation and usage.
          </p>
          {customRootCategory ? (
            <div className="space-y-0.5">
              {renderCategoryNode(customRootCategory)}
            </div>
          ) : (
            <p className={clsx(
              '',
              isSheetLayout ? 'text-[10px]' : 'px-2 text-[11px]'
            )}>
              No user tools.
            </p>
          )}
        </div>

        <div>
          <h3 className={clsx(
            'font-bold uppercase tracking-wider text-ide-muted',
            isSheetLayout ? 'mb-1.5 text-[10px]' : 'px-2 mb-2 text-xs'
          )}>
            MCP Categories
          </h3>
          {mcpRootCategory ? (
            <div className="space-y-0.5">
              {renderCategoryNode(mcpRootCategory)}
            </div>
          ) : (
            <p className={clsx(
              '',
              isSheetLayout ? 'text-[10px]' : 'px-2 text-[11px]'
            )}>
              No connected MCP servers.
            </p>
          )}
        </div>
      </div>
    </div>
  )
}

function CategoryItem({
  id,
  label,
  totalCount,
  activeCount,
  isSelected,
  onClick,
  hasChildren,
  isExpanded,
  depth = 0,
  icon: CustomIcon,
  iconUrl,
  showBulkSelect = false,
  isCategoryFullySelected = false,
  onBulkToggle,
  onToggleExpand,
}: CategoryItemProps) {
  const key = styleKeyFromCategoryId(id)
  const style = CATEGORY_STYLES[key] || { icon: Box, color: 'text-ide-muted' }
  const Icon = CustomIcon || style.icon
  const [imageError, setImageError] = useState(false)
  useEffect(() => {
    setImageError(false)
  }, [iconUrl])

  const isImageUrl = Boolean(iconUrl && (iconUrl.startsWith('http') || iconUrl.startsWith('/')))
  const showImage = Boolean(isImageUrl && !imageError)

  return (
    <div
      className={clsx(
        'tool-browser-category-row group w-full flex items-center gap-2 rounded-xl text-xs transition-all duration-200',
        isSelected
          ? 'is-active text-ide-accent font-semibold'
          : 'text-ide-muted hover:bg-ide-panel hover:text-ide-text',
      )}
      style={{ paddingLeft: `${12 + depth * 14}px`, paddingRight: '10px' }}
    >
      <button
        type="button"
        onClick={onClick}
        className="min-w-0 flex flex-1 items-center gap-2 py-2 text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ide-accent/30"
      >
        <div className={clsx(
          'flex items-center justify-center w-5 h-5 rounded transition-transform duration-200 group-hover:scale-110',
          isSelected ? style.color : 'text-ide-muted group-hover:text-ide-text'
        )}>
          {showImage ? (
            <img
              src={iconUrl}
              alt={label}
              className="w-4 h-4 rounded-sm object-cover"
              loading="lazy"
              decoding="async"
              onError={() => setImageError(true)}
            />
          ) : (
            <Icon size={16} strokeWidth={isSelected ? 2.5 : 2} />
          )}
        </div>

        <span className="flex-1 truncate tracking-tight">{label}</span>
      </button>

      {showBulkSelect && (
        <button
          type="button"
          onClick={onBulkToggle}
          className={clsx(
            'shrink-0 p-0.5 rounded transition-all',
            isCategoryFullySelected
              ? 'text-ide-control-checked-fg bg-ide-control-checked-bg ring-1 ring-ide-control-checked-border'
              : 'text-ide-muted hover:text-ide-control-checked-soft-fg hover:bg-ide-control-checked-soft-bg'
          )}
          title={isCategoryFullySelected ? 'kategori Tool Disable all' : 'kategori Tool Enable all'}
        >
          <Check size={12} strokeWidth={isCategoryFullySelected ? 2.6 : 2.2} />
        </button>
      )}

      {totalCount > 0 && (
        <span className={clsx(
          'text-[10px] px-1.5 py-0.5 rounded-full border transition-colors tabular-nums shrink-0',
          activeCount > 0
            ? (
              isSelected
                ? 'bg-ide-control-checked-bg text-ide-control-checked-fg border-ide-control-checked-border'
                : 'bg-ide-control-checked-soft-bg text-ide-control-checked-soft-fg border-ide-control-checked-soft-border'
            )
            : (
              isSelected
                ? 'bg-ide-control-checked-soft-bg text-ide-control-checked-soft-fg border-ide-control-checked-soft-border'
                : 'bg-ide-panel text-ide-muted border-transparent'
            )
        )}>
          {activeCount > 0 ? `${activeCount}/${totalCount}` : totalCount}
        </span>
      )}

      {hasChildren && (
        <button
          type="button"
          onClick={onToggleExpand}
          className="shrink-0 p-0.5 rounded transition-colors"
          aria-label={isExpanded ? `Collapse ${label}` : `Expand ${label}`}
        >
          {isExpanded ? <ChevronDown size={12} className="opacity-60" /> : <ChevronRight size={12} className="opacity-60" />}
        </button>
      )}
    </div>
  )
}

export default ToolCategoryNav
