import {
  useEffect,
  useState,
  useDeferredValue,
  memo,
  useMemo,
  useCallback,
  useRef,
  useSyncExternalStore,
  type ChangeEvent,
  type DragEvent as ReactDragEvent,
  type ElementType,
  type MouseEvent as ReactMouseEvent,
  type ReactNode,
} from 'react'
import { createPortal } from 'react-dom'
import { shallow } from 'zustand/shallow'
import { Check, FolderCog, Pencil, Plus, X } from 'lucide-react'
import CategoryFilesystemSettings from './CategoryFilesystemSettings'
import apiClient from '../../api/client'
import { invalidateAICatalogResourceCaches, loadAIInstancesCached } from '../../resources/aiCatalogResource'
import { GroupChatEntry } from '../chat/group/GroupChatEntry'
import { loadGroupedFiltersCached } from '../../resources/groupedFilterResource'
import { loadProcessorsCached } from '../../resources/processorDiscoveryResource'
import { loadToolDiscoveryCached } from '../../resources/toolDiscoveryResource'
import {
  finishStartupResourceTiming,
  markStartupReadinessGate,
  startStartupResourceTiming,
} from '../../utils/startupTiming'
import useStore from '../../stores/useStore'
import { useTranslation } from '../../locales'
import { resolveSemanticIconComponent, type IconOverrideMap, type IconSemanticId } from '../../icons/semanticIcons'
import type { TextureMode } from '../../theme/themeContract'
import {
  INTELLIGENCE_CATEGORY,
  formatIntelligenceCategoryLabel,
  normalizeIntelligenceCategoryPath,
  resolveIntelligenceCategoryPathOrUncategorized,
} from '../../api/intelligenceTaxonomy.contract'
import { buildAICategoryTree, type AICategoryTreeNode } from './aiCategoryTree'
import { resolveAICategoryExpanded, toggleAICategoryExpansion } from './aiCategoryExpansion'
import Section from './Section'
import SidebarItem from './SidebarItem'
import type { SidebarAIProfileHoverCardProps } from './SidebarAIProfileHoverCard'
import useSelectionMode from './useSelectionMode'
import AIExplorerContainer from './ai-explorer/AIExplorerContainer'
import AICategoryIcon from './ai-explorer/AICategoryIcon'

import SidebarFavoritesBoard, { DEFAULT_SIDEBAR_FAVORITES_BOARD_MODE, SIDEBAR_FAVORITES_BOARD_MODE_STORAGE_KEY, SidebarFavoritesModeMenu, type SidebarFavoriteBoardItem, type SidebarFavoritesBoardMode } from './SidebarFavoritesBoard'
import AIExplorerContextMenu, { type AIExplorerContextMenuState } from './AIExplorerContextMenu'
import { ConfirmModal, useConfirm } from '../ui'
import { getDefaultLogicNodeConfig } from '../graph/logicNodeTemplates'
import VirtualizedList from '../common/VirtualizedList'
import {
  STUDIO_FEATURE_IDS,
  isStudioFeatureEnabled,
  getStudioFeatureDisabledReason,
  getLogicNodeDisabledReason,
} from '../../features/feature-gates'
import { selectAIOptimistically } from '../../utils/selectAIOptimistically'
import {
  hydrateFavoriteAIInstanceIdsFromRuntime,
  readFavoriteAIInstanceIds,
  toggleFavoriteAIInstanceId,
} from '../../utils/aiInstanceFavorites'
import { scheduleAfterNextPaint } from '../../utils/postPaintIdle'
import { startWorkspaceInteractionFastPath } from '../../utils/workspaceInteractionFastPath'

const AI_CATEGORY_EXPANDED_STORAGE_KEY = 'kait_sidebar_ai_category_expanded'
const SIDEBAR_SECTIONS_EXPANDED_STORAGE_KEY = 'kait_sidebar_sections_expanded'
const AI_EXPLORER_DRAG_MIME = 'application/x-kait-ai-explorer'
const AI_EXPLORER_CATEGORY_ROW_HEIGHT = 24
const AI_EXPLORER_RENAME_ROW_HEIGHT = 34

interface SidebarLoadingStore {
  getSnapshot: () => boolean
  set: (nextLoading: boolean) => void
  subscribe: (listener: () => void) => () => void
}

function createSidebarLoadingStore(): SidebarLoadingStore {
  const listeners = new Set<() => void>()
  let snapshot = false

  return {
    getSnapshot: () => snapshot,
    set: (nextLoading: boolean) => {
      if (snapshot === nextLoading) return
      snapshot = nextLoading
      listeners.forEach((listener) => listener())
    },
    subscribe: (listener: () => void) => {
      listeners.add(listener)
      return () => {
        listeners.delete(listener)
      }
    },
  }
}

function useSidebarLoading(store: SidebarLoadingStore): boolean {
  return useSyncExternalStore(
    store.subscribe,
    store.getSnapshot,
    store.getSnapshot,
  )
}

interface SidebarRefreshButtonProps {
  icon: ElementType<{ size?: number; className?: string }>
  loadingStore: SidebarLoadingStore
  loadingTitle: string
  onRefresh: () => void
}

function SidebarRefreshButton({ icon: Icon, loadingStore, loadingTitle, onRefresh }: SidebarRefreshButtonProps) {
  const loading = useSidebarLoading(loadingStore)
  return (
    <button
      onClick={onRefresh}
      disabled={loading}
      className="btn-icon-sm"
      title={loadingTitle}
    >
      <Icon size={13} className={loading ? 'loading-spinner' : ''} />
    </button>
  )
}

interface SidebarSectionState {
  favorites: boolean
  aiInstances: boolean
  processors: boolean
  userTools: boolean
  logicNodes: boolean
  tools: boolean
  filters: boolean
}

interface SidebarProps {
  isActive?: boolean
  forceVisible?: boolean
  onAIActivate?: (ai: { ai_instance_id: string; name: string }) => void
}

const DEFAULT_SIDEBAR_EXPANDED_SECTIONS: SidebarSectionState = {
  favorites: true,
  aiInstances: true,
  processors: true,
  userTools: true,
  logicNodes: true,  // Logic Nodes 섹션 (기본 펼침)
  tools: false,
  filters: false,
}

// =============================================================================
// Types
// =============================================================================

interface LogicNode {
  nodeType: string
  name: string
  iconSemanticId: IconSemanticId
  color: string
  description: string
  isPrimary?: boolean
}

interface AIInstance {
  ai_instance_id: string
  name: string
  description?: string
  category?: string | null
  intelligence_category?: string | null
  profile?: {
    category?: string | null
  } | null
  profile_image_url?: string
  cognitive_pipeline?: unknown
  [key: string]: unknown
}



interface UserTool {
  tool_id: string
  name: string
  display_name?: string
  description?: string
  category?: string
  subcategory?: string
  tags?: string[]
  definition?: {
    tool_provider?: {
      provider_type?: string
    }
    metadata?: {
      connector_id?: string
      connector_display_name?: string
    }
    icon_url?: string
  }
}

interface SystemTool {
  name: string
  display_name?: string
  description?: string
  category?: string
}

interface FilterItem {
  filter_id?: string
  name: string
  display_name?: string
  category?: string
}

interface FilterGroups {
  [category: string]: FilterItem[]
}

type MyToolGroupKey = 'custom' | 'mcp'

type AIExplorerDragPayload =
  | {
    kind: 'ai'
    aiInstanceId: string
    sourceCategory: string
  }
  | {
    kind: 'category'
    categoryPath: string
  }

function isMcpUserTool(tool: UserTool): boolean {
  const category = (tool.category || '').toLowerCase()
  const provider = (tool.definition?.tool_provider?.provider_type || '').toLowerCase()
  return (
    category === 'mcp'
    || category.startsWith('mcp/')
    || category.startsWith('mcp_')
    || provider === 'mcp'
  )
}

function resolveAIInstanceCategoryPath(ai: unknown): string {
  return resolveIntelligenceCategoryPathOrUncategorized(ai)
}

function resolveUserToolSubtitle(tool: UserTool): string {
  if (isMcpUserTool(tool)) {
    const connectorLabel = (
      tool.definition?.metadata?.connector_display_name
      || tool.definition?.metadata?.connector_id
      || tool.subcategory
      || 'MCP'
    )
    return `MCP · ${connectorLabel}`
  }
  if (tool.subcategory) {
    return `${tool.category || 'custom'}/${tool.subcategory}`
  }
  return tool.category || 'custom'
}

function parseAIExplorerDragPayload(raw: string): AIExplorerDragPayload | null {
  if (!raw) return null

  try {
    const parsed = JSON.parse(raw) as Record<string, unknown>
    if (parsed?.kind === 'ai') {
      const aiInstanceId = String(parsed.aiInstanceId || '').trim()
      if (!aiInstanceId) return null
      const sourceCategory = normalizeIntelligenceCategoryPath(parsed.sourceCategory)
      return { kind: 'ai', aiInstanceId, sourceCategory }
    }

    if (parsed?.kind === 'category') {
      const categoryPath = normalizeIntelligenceCategoryPath(parsed.categoryPath)
      if (categoryPath === INTELLIGENCE_CATEGORY.UNCATEGORIZED) return null
      return { kind: 'category', categoryPath }
    }
  } catch {
    return null
  }

  return null
}

function decodeAIExplorerDragPayload(dataTransfer: DataTransfer | null): AIExplorerDragPayload | null {
  if (!dataTransfer) return null

  const rawPayload = dataTransfer.getData(AI_EXPLORER_DRAG_MIME)
  const customPayload = parseAIExplorerDragPayload(rawPayload)
  if (customPayload) return customPayload

  const legacyJson = dataTransfer.getData('application/json')
  if (!legacyJson) return null

  try {
    const parsed = JSON.parse(legacyJson) as Record<string, unknown>
    if (parsed?.type !== 'canvas-ai-instance') return null
    const aiInstanceId = String(parsed.aiInstanceId || '').trim()
    if (!aiInstanceId) return null
    return {
      kind: 'ai',
      aiInstanceId,
      sourceCategory: INTELLIGENCE_CATEGORY.UNCATEGORIZED,
    }
  } catch {
    return null
  }
}

function areStringSetsEqual(left: ReadonlySet<string>, right: ReadonlySet<string>): boolean {
  if (left === right) return true
  if (left.size !== right.size) return false
  for (const value of left) {
    if (!right.has(value)) return false
  }
  return true
}

function deriveCategoryDropTargetPath(sourceCategoryPath: string, targetCategoryPath: string): string {
  const source = normalizeIntelligenceCategoryPath(sourceCategoryPath)
  const target = normalizeIntelligenceCategoryPath(targetCategoryPath)
  if (source === INTELLIGENCE_CATEGORY.UNCATEGORIZED) return target
  if (target === INTELLIGENCE_CATEGORY.UNCATEGORIZED) return target

  const sourceLeaf = source.split('.').filter(Boolean).pop() || source
  return normalizeIntelligenceCategoryPath(`${target}.${sourceLeaf}`)
}

function canReparentCategoryPath(sourceCategoryPath: string, targetCategoryPath: string): boolean {
  const source = normalizeIntelligenceCategoryPath(sourceCategoryPath)
  const target = normalizeIntelligenceCategoryPath(targetCategoryPath)
  if (source === INTELLIGENCE_CATEGORY.UNCATEGORIZED) return false
  if (target === INTELLIGENCE_CATEGORY.UNCATEGORIZED) return false
  if (source === target) return false
  if (target.startsWith(`${source}.`)) return false

  const nextCategoryPath = deriveCategoryDropTargetPath(source, target)
  return nextCategoryPath !== source
}

// =============================================================================
// Virtualized List
// =============================================================================

// =============================================================================
// Constants
// =============================================================================

function useEvent<T extends (...args: any[]) => any>(handler: T): T {
  const handlerRef = useRef(handler)
  useEffect(() => {
    handlerRef.current = handler
  }, [handler])
  const stableHandler = useCallback((...args: Parameters<T>) => handlerRef.current(...args), [])
  return stableHandler as T
}

interface AICategoryRenameEditorProps {
  categoryPath: string
  depth: number
  saveTitle: string
  cancelTitle: string
  onSubmit: (categoryPath: string, nextValue: string) => void | Promise<void>
  onCancel: () => void
}

function AICategoryRenameEditor({
  categoryPath,
  depth,
  saveTitle,
  cancelTitle,
  onSubmit,
  onCancel,
}: AICategoryRenameEditorProps) {
  const [draftValue, setDraftValue] = useState(categoryPath)

  const submit = () => {
    void onSubmit(categoryPath, draftValue)
  }

  return (
    <div
      className="flex items-center gap-1 px-2"
      style={{ paddingLeft: `${20 + depth * 12}px` }}
    >
      <input
        type="text"
        value={draftValue}
        onChange={(event) => setDraftValue(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === 'Enter') {
            event.preventDefault()
            submit()
          }
          if (event.key === 'Escape') {
            event.preventDefault()
            onCancel()
          }
        }}
        className="min-w-0 flex-1 rounded border border-ide-border bg-ide-panel px-2 py-1 text-2xs text-ide-text"
        autoFocus
      />
      <button
        type="button"
        onClick={submit}
        className="btn-icon !p-1 text-ide-muted hover:text-ide-accent"
        title={saveTitle}
      >
        <Check size={12} />
      </button>
      <button
        type="button"
        onClick={onCancel}
        className="btn-icon !p-1 text-ide-muted hover:text-ide-error"
        title={cancelTitle}
      >
        <X size={12} />
      </button>
    </div>
  )
}

// Logic Nodes 정의 (Glue Logic) - 모듈 레벨 상수로 불필요한 재Create 방지
const LOGIC_NODES: LogicNode[] = [
  { nodeType: 'output_node', name: 'Output', iconSemanticId: 'sidebar.logic.output', color: 'icon-royal-gold', description: 'Explicit output endpoint' },
  { nodeType: 'script_node', name: 'Script', iconSemanticId: 'sidebar.logic.script', color: 'icon-matrix-green', description: 'Run Python code' },
  { nodeType: 'hitl_node', name: 'Human Approval', iconSemanticId: 'sidebar.logic.hitl', color: 'icon-alert-amber', description: 'User approval/input' },
  { nodeType: 'merge_node', name: 'Merge', iconSemanticId: 'sidebar.logic.merge', color: 'icon-electric-cyan', description: 'Merge parallel branches' },
  { nodeType: 'api_node', name: 'API Call', iconSemanticId: 'sidebar.logic.api', color: 'icon-network-blue', description: 'HTTP Request' },
  { nodeType: 'subgraph_node', name: 'Sub-Graph', iconSemanticId: 'sidebar.logic.subgraph', color: 'icon-royal-gold', description: 'Nested pipeline' },
]

const LOGIC_NODES_WITH_DRAG = LOGIC_NODES.map((node) => ({
  ...node,
  dragData: JSON.stringify({
    item: {
      nodeType: node.nodeType,
      name: node.name,
      config: getDefaultLogicNodeConfig(node.nodeType),
    },
    type: 'logicNode',
  }),
}))

const PROCESSOR_TYPE_ICON_COLORS: Record<string, string> = {
  llm: 'icon-processor-llm',
  tool: 'icon-processor-tool',
  api: 'icon-processor-api',
}

const SIDEBAR_SORT_COLLATOR = new Intl.Collator(undefined, {
  numeric: true,
  sensitivity: 'base',
})

// =============================================================================
// Sidebar Component
// =============================================================================

/**
 * AI Explorer Sidebar
 *
 * - AI Instances
 * - Processors
 * - Tools (UTCP)
 * - Filters
 */
function SidebarBody({ onAIActivate }: Pick<SidebarProps, 'onAIActivate'>) {
  const { t } = useTranslation()
  const {
    auth,
    aiInstances,
    processors,
    // tools,
    filters,
    texture,
    iconOverrides,
    setAiInstances,
    setProcessors,
    setTools,
    setFilters,
    currentAI,
    setCurrentAI,
    removeAIInstance,
    loadGraph,
    openProcessorEditor,
    openAIInstanceEditor,
    openToolBuilder,
    openAICreatorModal,
    refreshTriggers,
  } = useStore((state) => ({
    auth: state.auth,
    aiInstances: state.aiInstances,
    processors: state.processors,
    // tools: (state as any).tools,
    filters: state.filters,
    texture: (state as any).texture as TextureMode,
    iconOverrides: (state as any).iconOverrides as IconOverrideMap,
    setAiInstances: state.setAiInstances,
    setProcessors: state.setProcessors,
    setTools: state.setTools,
    setFilters: state.setFilters,
    currentAI: state.currentAI,
    setCurrentAI: state.setCurrentAI,
    removeAIInstance: state.removeAIInstance,
    loadGraph: state.loadGraph,
    openProcessorEditor: state.openProcessorEditor,
    openAIInstanceEditor: state.openAIInstanceEditor,
    openToolBuilder: state.openToolBuilder,
    openAICreatorModal: state.openAICreatorModal,
    refreshTriggers: state.refreshTriggers,
  }), shallow)

  const resolveSidebarIcon = useCallback(
    (semanticId: IconSemanticId) => resolveSemanticIconComponent(semanticId, texture, iconOverrides),
    [iconOverrides, texture]
  )

  const icons = useMemo(() => ({
    AIItemIcon: resolveSidebarIcon('sidebar.item.ai'),
    ProcessorItemIcon: resolveSidebarIcon('sidebar.item.processor'),
    CustomToolItemIcon: resolveSidebarIcon('sidebar.item.user_tool_custom'),
    McpToolItemIcon: resolveSidebarIcon('sidebar.item.user_tool_mcp'),
    SystemToolItemIcon: resolveSidebarIcon('sidebar.item.system_tool'),
    FilterItemIcon: resolveSidebarIcon('sidebar.item.filter'),
    TreeExpandIcon: resolveSidebarIcon('sidebar.tree.expand'),
    TreeCollapseIcon: resolveSidebarIcon('sidebar.tree.collapse'),
    TreeCategoryIcon: resolveSidebarIcon('sidebar.tree.category'),
    HeaderImportIcon: resolveSidebarIcon('sidebar.header.import'),
    HeaderCreatorIcon: resolveSidebarIcon('sidebar.header.creator'),
    HeaderRefreshIcon: resolveSidebarIcon('sidebar.header.refresh'),
    HeaderSearchIcon: resolveSidebarIcon('sidebar.header.search'),
    SortNameAscIcon: resolveSidebarIcon('sidebar.sort.name_asc'),
    SortNameDescIcon: resolveSidebarIcon('sidebar.sort.name_desc'),
    SortDateAscIcon: resolveSidebarIcon('sidebar.sort.date_asc'),
    SortDateDescIcon: resolveSidebarIcon('sidebar.sort.date_desc'),
    SectionFavoritesIcon: resolveSidebarIcon('sidebar.section.favorites'),
    SectionAIInstancesIcon: resolveSidebarIcon('sidebar.section.ai_instances'),
    SectionProcessorsIcon: resolveSidebarIcon('sidebar.section.processors'),
    SectionMyToolsIcon: resolveSidebarIcon('sidebar.section.my_tools'),
    SectionSystemToolsIcon: resolveSidebarIcon('sidebar.section.system_tools'),
    SectionLogicNodesIcon: resolveSidebarIcon('sidebar.section.logic_nodes'),
    SectionFiltersIcon: resolveSidebarIcon('sidebar.section.filters'),
    GroupCustomIcon: resolveSidebarIcon('sidebar.group.custom'),
    GroupMcpIcon: resolveSidebarIcon('sidebar.group.mcp'),
    ExportCloseIcon: resolveSidebarIcon('sidebar.export.close'),
    ExportDownloadIcon: resolveSidebarIcon('sidebar.export.download'),
    ExportRecommendedIcon: resolveSidebarIcon('sidebar.export.recommended'),
  }), [resolveSidebarIcon])

  // User tools state (separate from system tools)
  const [userTools, setUserTools] = useState<UserTool[]>([])
  const [systemTools, setSystemTools] = useState<SystemTool[]>([])
  const [expandedToolCategories, setExpandedToolCategories] = useState<Record<string, boolean>>({})
  const [expandedAICategories, setExpandedAICategories] = useState<Record<string, boolean>>(() => {
    try {
      const saved = localStorage.getItem(AI_CATEGORY_EXPANDED_STORAGE_KEY)
      if (!saved) return {}
      const parsed = JSON.parse(saved) as unknown
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return {}
      return Object.entries(parsed as Record<string, unknown>).reduce<Record<string, boolean>>((acc, [key, value]) => {
        if (typeof value === 'boolean') {
          acc[key] = value
        }
        return acc
      }, {})
    } catch {
      return {}
    }
  })
  const [expandedMyToolGroups, setExpandedMyToolGroups] = useState<Record<MyToolGroupKey, boolean>>({
    custom: true,
    mcp: true,
  })
  const [renamingAICategoryPath, setRenamingAICategoryPath] = useState<string | null>(null)
  const [draggingAIInstanceId, setDraggingAIInstanceId] = useState<string | null>(null)
  const [draggingAICategoryPath, setDraggingAICategoryPath] = useState<string | null>(null)
  const [aiDropTargetCategoryPath, setAiDropTargetCategoryPath] = useState<string | null>(null)
  const [categoryDropTargetPath, setCategoryDropTargetPath] = useState<string | null>(null)
  const [aiContextMenu, setAIContextMenu] = useState<AIExplorerContextMenuState | null>(null)
  const [duplicatingAIInstanceId, setDuplicatingAIInstanceId] = useState<string | null>(null)
  // const [loadingUserTools, setLoadingUserTools] = useState(false)

  const [expandedSections, setExpandedSections] = useState<SidebarSectionState>(() => {
    try {
      const saved = localStorage.getItem(SIDEBAR_SECTIONS_EXPANDED_STORAGE_KEY)
      if (!saved) return { ...DEFAULT_SIDEBAR_EXPANDED_SECTIONS }

      const parsed = JSON.parse(saved) as unknown
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
        return { ...DEFAULT_SIDEBAR_EXPANDED_SECTIONS }
      }

      const source = parsed as Record<string, unknown>
      return {
        favorites: typeof source.favorites === 'boolean' ? source.favorites : DEFAULT_SIDEBAR_EXPANDED_SECTIONS.favorites,
        aiInstances: typeof source.aiInstances === 'boolean' ? source.aiInstances : DEFAULT_SIDEBAR_EXPANDED_SECTIONS.aiInstances,
        processors: typeof source.processors === 'boolean' ? source.processors : DEFAULT_SIDEBAR_EXPANDED_SECTIONS.processors,
        userTools: typeof source.userTools === 'boolean' ? source.userTools : DEFAULT_SIDEBAR_EXPANDED_SECTIONS.userTools,
        logicNodes: typeof source.logicNodes === 'boolean' ? source.logicNodes : DEFAULT_SIDEBAR_EXPANDED_SECTIONS.logicNodes,
        tools: typeof source.tools === 'boolean' ? source.tools : DEFAULT_SIDEBAR_EXPANDED_SECTIONS.tools,
        filters: typeof source.filters === 'boolean' ? source.filters : DEFAULT_SIDEBAR_EXPANDED_SECTIONS.filters,
      }
    } catch {
      return { ...DEFAULT_SIDEBAR_EXPANDED_SECTIONS }
    }
  })

  const [searchQuery, setSearchQuery] = useState('')
  const deferredSearchQuery = useDeferredValue(searchQuery)

  const [favoritesEditing, setFavoritesEditing] = useState(false)

  // 즐겨찾기 보드 표시 모드 (deck 기본값, 사용자가 고른 모드는 유지)
  const [favoritesBoardMode, setFavoritesBoardMode] = useState<SidebarFavoritesBoardMode>(() => {
    try {
      const saved = localStorage.getItem(SIDEBAR_FAVORITES_BOARD_MODE_STORAGE_KEY)
      if (saved === 'deck' || saved === 'hero' || saved === 'compact' || saved === 'legacy') return saved
    } catch {
      // localStorage 접근 불가 시 기본값 유지
    }
    return DEFAULT_SIDEBAR_FAVORITES_BOARD_MODE
  })

  const handleChangeFavoritesBoardMode = useCallback((mode: SidebarFavoritesBoardMode) => {
    startWorkspaceInteractionFastPath()
    setFavoritesBoardMode(mode)
    try {
      localStorage.setItem(SIDEBAR_FAVORITES_BOARD_MODE_STORAGE_KEY, mode)
    } catch {
      // 저장 실패는 표시만 유지
    }
  }, [])

  // 정렬 상태
  const [sortBy, setSortBy] = useState<'name' | 'date'>('name')
  const [sortOrder, setSortOrder] = useState<'asc' | 'desc'>('asc')
  const [showSortMenu, setShowSortMenu] = useState(false)
  const sortMenuRef = useRef<HTMLDivElement>(null)
  const scrollContainerRef = useRef<HTMLDivElement>(null)

  // 즐겨찾기 상태
  const [favorites, setFavorites] = useState<Set<string>>(() => {
    try {
      const saved = localStorage.getItem('kait_sidebar_favorites')
      return new Set(saved ? JSON.parse(saved) : [])
    } catch {
      return new Set()
    }
  })

  const aiByIdRef = useRef<Map<string, AIInstance>>(new Map())
  const processorByIdRef = useRef<Map<string, { processor_id: string; name: string }>>(new Map())
  const userToolByIdRef = useRef<Map<string, UserTool>>(new Map())
  const pendingGraphLoadCancelRef = useRef<(() => void) | null>(null)

  useEffect(() => {
    return () => {
      pendingGraphLoadCancelRef.current?.()
      pendingGraphLoadCancelRef.current = null
    }
  }, [])

  const scheduleGraphLoadAfterPaint = useCallback((
    cognitivePipeline: Parameters<typeof loadGraph>[0]
  ): void => {
    pendingGraphLoadCancelRef.current?.()
    pendingGraphLoadCancelRef.current = scheduleAfterNextPaint(() => {
      pendingGraphLoadCancelRef.current = null
      loadGraph(cognitivePipeline)
    })
  }, [loadGraph])

  const toggleFavorite = useCallback((id: string) => {
    setFavorites(prev => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      localStorage.setItem('kait_sidebar_favorites', JSON.stringify([...next]))
      return next
    })
  }, [])

  const toggleFavoriteAI = useCallback(async (id: string) => {
    await toggleFavoriteAIInstanceId(id)
  }, [])

  useEffect(() => {
    if (aiInstances.length === 0) return
    void hydrateFavoriteAIInstanceIdsFromRuntime(aiInstances)
  }, [aiInstances])

  const favoriteAIIdsSourceKey = useMemo(() => {
    const profileData = auth?.user?.profile_data as Record<string, unknown> | null | undefined
    const profileFavorites = profileData?.favorite_ai_instance_ids
    return JSON.stringify({
      aiFavorites: aiInstances
        .filter((ai) => ai.is_favorite === true)
        .map((ai) => ai.ai_instance_id)
        .sort(),
      profileFavorites: Array.isArray(profileFavorites)
        ? profileFavorites.filter((value): value is string => typeof value === 'string').sort()
        : [],
      currentAIId: currentAI?.ai_instance_id ?? null,
      currentAIIsFavorite: currentAI?.is_favorite === true,
    })
  }, [aiInstances, auth?.user?.profile_data, currentAI?.ai_instance_id, currentAI?.is_favorite])
  const favoriteAIIdsRef = useRef<Set<string>>(new Set())
  const favoriteAIIds = useMemo(() => {
    void favoriteAIIdsSourceKey
    const nextFavoriteAIIds = readFavoriteAIInstanceIds({ allowLegacyFallback: true })
    if (areStringSetsEqual(favoriteAIIdsRef.current, nextFavoriteAIIds)) {
      return favoriteAIIdsRef.current
    }
    favoriteAIIdsRef.current = nextFavoriteAIIds
    return nextFavoriteAIIds
  }, [favoriteAIIdsSourceKey])

  // 메뉴 외부 클릭 Close
  useEffect(() => {
    const handleClickOutside = (event: globalThis.MouseEvent) => {
      if (sortMenuRef.current && !sortMenuRef.current.contains(event.target as Node)) {
        setShowSortMenu(false)
      }
    }
    if (showSortMenu) {
      document.addEventListener('mousedown', handleClickOutside)
    }
    return () => {
      document.removeEventListener('mousedown', handleClickOutside)
    }
  }, [showSortMenu])

  // 공통 정렬 함수
  const sortData = useCallback(<T extends { name?: string }>(data: T[]): T[] => {
    return [...data].sort((a, b) => {
      let comparison = 0
      if (sortBy === 'name') {
        comparison = SIDEBAR_SORT_COLLATOR.compare(a.name || '', b.name || '')
      } else {
        // created_at이 없으면 0으로 처리 (맨 뒤로)
        const dateA = new Date((a as any).created_at || 0).getTime()
        const dateB = new Date((b as any).created_at || 0).getTime()
        comparison = dateA - dateB
      }
      return sortOrder === 'asc' ? comparison : -comparison
    })
  }, [sortBy, sortOrder])

  const {
    selectionMode,
    selectedItems,
    toggleSelectionMode,
    toggleItemSelection,
    toggleSelectAll,
    clearSelection,
  } = useSelectionMode()

  // Delete Confirm 모달
  const [confirmDelete, confirmModalProps] = useConfirm()
  const [filesystemCategory, setFilesystemCategory] = useState<string | null>(null)

  // AI Import 파일 Input ref
  const importFileInputRef = useRef<HTMLInputElement>(null)
  const aiImportEnabled = isStudioFeatureEnabled(STUDIO_FEATURE_IDS.sidebarAiImport)
  const aiImportDisabledReason = getStudioFeatureDisabledReason(STUDIO_FEATURE_IDS.sidebarAiImport)
  const aiCreatorEnabled = isStudioFeatureEnabled(STUDIO_FEATURE_IDS.sidebarAiCreatorExperimental)
  const aiCreatorDisabledReason = getStudioFeatureDisabledReason(STUDIO_FEATURE_IDS.sidebarAiCreatorExperimental)

  // Export 옵션 상태
  const [exportOptions, setExportOptions] = useState<{
    aiInstanceId: string
    aiName: string
    includeProfileImage: boolean
  } | null>(null)

  // AI Export 핸들러 (옵션 모달 표시)
  const handleExportAI = useCallback((aiInstanceId: string, aiName: string): void => {
    setExportOptions({
      aiInstanceId,
      aiName,
      includeProfileImage: true, // 기본값: 포함 (백업용)
    })
  }, [])

  // 실제 Export 실행
  const executeExport = useCallback(async (): Promise<void> => {
    if (!exportOptions) return

    try {
      const exportData = await apiClient.exportAIInstance(
        exportOptions.aiInstanceId,
        false, // include_system_tools
        exportOptions.includeProfileImage
      )

      // JSON 파일로 다운로드
      const blob = new Blob([JSON.stringify(exportData, null, 2)], { type: 'application/json' })
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = `${exportOptions.aiName.replace(/[^a-zA-Z0-9가-힣]/g, '_')}_export.json`
      document.body.appendChild(a)
      a.click()
      document.body.removeChild(a)
      URL.revokeObjectURL(url)

      console.log('[Sidebar] AI exported:', exportOptions.aiName, 'includeProfileImage:', exportOptions.includeProfileImage)
      setExportOptions(null)
    } catch (error: unknown) {
      console.error('Failed to export AI:', error)
      const err = error as { response?: { data?: { detail?: string } }; message?: string }
      alert(t('sidebarPanel.alerts.exportAiFailed', { message: err.response?.data?.detail || err.message || '-' }))
    }
  }, [exportOptions, t])

  // 데이터 로드
  const loadAiInstances = useCallback(async (): Promise<void> => {
    startStartupResourceTiming('sidebar.ai_instances')
    let failed = false
    const aiData = await loadAIInstancesCached().catch(() => {
      failed = true
      return []
    })
    setAiInstances(Array.isArray(aiData) ? (aiData as any) : [])
    finishStartupResourceTiming('sidebar.ai_instances', failed ? 'error' : 'success', {
      itemCount: Array.isArray(aiData) ? aiData.length : 0,
    })
  }, [setAiInstances])

  const loadProcessors = useCallback(async (): Promise<void> => {
    startStartupResourceTiming('sidebar.processors')
    let failed = false
    const processorData = await loadProcessorsCached().catch(() => {
      failed = true
      return []
    })
    setProcessors(Array.isArray(processorData) ? (processorData as any) : [])
    finishStartupResourceTiming('sidebar.processors', failed ? 'error' : 'success', {
      itemCount: Array.isArray(processorData) ? processorData.length : 0,
    })
  }, [setProcessors])

  const loadToolsAndFilters = useCallback(async (): Promise<void> => {
    startStartupResourceTiming('sidebar.tools_and_filters')
    let failed = false
    const [{ utcpTools, userTools }, filterData] = await Promise.all([
      loadToolDiscoveryCached().catch(() => {
        failed = true
        return { utcpTools: [], userTools: [], categoryTree: [] }
      }),
      loadGroupedFiltersCached().catch(() => {
        failed = true
        return {}
      }),
    ])

    const staticTools = (utcpTools as { tools?: SystemTool[] }).tools || utcpTools || []
    const userToolsFormatted = (userTools as UserTool[]).map((t) => {
      const def = t.definition || {}
      const isMcp = t.category === 'mcp' || def.tool_provider?.provider_type === 'mcp'
      const connectorId = def.metadata?.connector_id || def.metadata?.connector_display_name || 'server'

      return {
        ...def,
        name: t.name,
        display_name: t.display_name || t.name,
        description: t.description,
        category: isMcp ? 'mcp' : (t.category || 'custom'),
        subcategory: isMcp ? `mcp/${connectorId}` : t.subcategory,
        isMcpTool: isMcp,
        icon_url: isMcp ? '🔌' : (def.icon_url || '🔧'),
        tags: [...(t.tags || []), ...(isMcp ? ['mcp'] : [])],
      }
    })

    const toolMap = new Map<string, { name: string; [key: string]: unknown }>()
    ;(staticTools as SystemTool[]).forEach((t) => {
      toolMap.set(t.name, t as { name: string; [key: string]: unknown })
    })
    userToolsFormatted.forEach((t) => {
      toolMap.set(t.name, t)
    })

    setTools(Array.from(toolMap.values()))
    setSystemTools(staticTools as SystemTool[])

    const flatFilters = Object.entries((filterData || {}) as FilterGroups).flatMap(([category, items]) =>
      items.map((f) => ({
        filter_id: f.filter_id || f.name,
        name: f.name,
        display_name: f.display_name,
        category,
      }))
    )
    setFilters(flatFilters)
    setUserTools((userTools as UserTool[]) || [])
    finishStartupResourceTiming('sidebar.tools_and_filters', failed ? 'error' : 'success', {
      systemToolCount: Array.isArray(staticTools) ? staticTools.length : 0,
      userToolCount: Array.isArray(userTools) ? userTools.length : 0,
      filterCount: flatFilters.length,
    })
  }, [setFilters, setSystemTools, setTools, setUserTools])

  const criticalDataInFlightRef = useRef<Promise<void> | null>(null)

  const loadAllSidebarData = useCallback((): Promise<void> => {
    const existingLoad = criticalDataInFlightRef.current
    if (existingLoad) return existingLoad

    const load = (async (): Promise<void> => {
      startStartupResourceTiming('sidebar.critical_data')
      try {
        await Promise.all([
          loadAiInstances(),
          loadProcessors(),
          loadToolsAndFilters(),
        ])
        finishStartupResourceTiming('sidebar.critical_data')
        markStartupReadinessGate('sidebar_critical_data')
      } catch (error) {
        finishStartupResourceTiming('sidebar.critical_data', 'error', {
          error: error instanceof Error ? error.message : String(error),
        })
        throw error
      }
    })()

    criticalDataInFlightRef.current = load
    const clearInFlight = (): void => {
      if (criticalDataInFlightRef.current === load) {
        criticalDataInFlightRef.current = null
      }
    }
    void load.then(clearInFlight, clearInFlight)
    return load
  }, [loadAiInstances, loadProcessors, loadToolsAndFilters])

  const sidebarLoadingStore = useMemo(() => createSidebarLoadingStore(), [])

  const runWithSidebarLoading = useCallback(async (task: () => Promise<void>): Promise<void> => {
    sidebarLoadingStore.set(true)
    try {
      await task()
    } finally {
      sidebarLoadingStore.set(false)
    }
  }, [sidebarLoadingStore])

  const fetchData = useCallback(() => runWithSidebarLoading(loadAllSidebarData), [runWithSidebarLoading, loadAllSidebarData])

  const refreshAIList = useCallback(async (): Promise<void> => {
    try {
      invalidateAICatalogResourceCaches()
      const aiData = await loadAIInstancesCached({ force: true }).catch(() => [])
      setAiInstances(Array.isArray(aiData) ? (aiData as any) : [])
    } catch (error) {
      console.error('Failed to refresh AI list:', error)
    }
  }, [setAiInstances])

  // AI Import 핸들러
  const handleImportAI = useCallback(async (event: ChangeEvent<HTMLInputElement>): Promise<void> => {
    if (!isStudioFeatureEnabled(STUDIO_FEATURE_IDS.sidebarAiImport)) {
      alert(getStudioFeatureDisabledReason(STUDIO_FEATURE_IDS.sidebarAiImport) || t('sidebarPanel.actions.featureDisabled'))
      event.target.value = ''
      return
    }

    const file = event.target.files?.[0]
    if (!file) return

    try {
      const text = await file.text()
      const exportData = JSON.parse(text)

      // 먼저 검증
      const validation = await apiClient.validateAIImport(exportData)
      if (!validation.is_valid) {
        const warnings = [
          ...validation.missing_processor_types.map((processorType: string) => t('sidebarPanel.import.missingProcessorType', { type: processorType })),
          ...validation.missing_filter_types.map((filterType: string) => t('sidebarPanel.import.missingFilterType', { type: filterType })),
          ...validation.missing_tools.map((toolName: string) => t('sidebarPanel.import.missingTool', { name: toolName })),
          ...validation.warnings,
        ]
        if (warnings.length > 0) {
          const proceed = confirm(
            `${t('sidebarPanel.import.warningTitle')}\n${warnings.join('\n')}\n\n${t('sidebarPanel.import.warningContinue')}`
          )
          if (!proceed) {
            event.target.value = ''
            return
          }
        }
      }

      // Import 실행
      const result = await apiClient.importAIInstance({
        export_data: exportData,
        import_processors: true,
        import_filters: true,
        import_user_tools: true,
        skip_existing: true,
      })

      if (result.success) {
        const summary = [
          t('sidebarPanel.import.successTitle'),
          result.processors_created > 0 ? t('sidebarPanel.import.successProcessors', { count: result.processors_created }) : null,
          result.filters_created > 0 ? t('sidebarPanel.import.successFilters', { count: result.filters_created }) : null,
          result.tools_created > 0 ? t('sidebarPanel.import.successTools', { count: result.tools_created }) : null,
        ].filter(Boolean).join('\n')

        alert(summary)
        fetchData() // 목록 Refresh
      } else {
        throw new Error(result.errors?.join('\n') || t('sidebarPanel.alerts.importFailedFallback'))
      }
    } catch (error: unknown) {
      console.error('Failed to import AI:', error)
      const err = error as { response?: { data?: { detail?: string } }; message?: string }
      alert(t('sidebarPanel.alerts.importAiFailed', { message: err.response?.data?.detail || err.message || '-' }))
    } finally {
      event.target.value = '' // 파일 Input Reset
    }
  }, [fetchData, t])

  // SidebarBody is mounted only while the sidebar is visible, so initial data work
  // no longer runs through the large component when an unrelated panel closes it.
  useEffect(() => {
    fetchData()
  }, [fetchData])

  // Refresh 트리거 감지 (다른 컴포넌트에서 데이터 변경 시 자동 갱신)
  const refreshStateRef = useRef({
    all: 0,
    tools: 0,
    processors: 0,
    aiInstances: 0,
  })
  const hasRefreshStateRef = useRef(false)
  const refreshTriggerAll = refreshTriggers.all
  const refreshTriggerTools = refreshTriggers.tools
  const refreshTriggerProcessors = refreshTriggers.processors
  const refreshTriggerAiInstances = refreshTriggers.aiInstances

  useEffect(() => {
    const nextRefreshState = {
      all: refreshTriggerAll,
      tools: refreshTriggerTools,
      processors: refreshTriggerProcessors,
      aiInstances: refreshTriggerAiInstances,
    }

    if (!hasRefreshStateRef.current) {
      refreshStateRef.current = nextRefreshState
      hasRefreshStateRef.current = true
      return
    }

    const previous = refreshStateRef.current
    const hasAll = refreshTriggerAll > previous.all
    const needsTools = refreshTriggerTools > previous.tools
    const needsProcessors = refreshTriggerProcessors > previous.processors
    const needsAiInstances = refreshTriggerAiInstances > previous.aiInstances

    refreshStateRef.current = nextRefreshState

    if (!hasAll && !needsTools && !needsProcessors && !needsAiInstances) {
      return
    }

    void runWithSidebarLoading(async () => {
      if (hasAll) {
        await loadAllSidebarData()
        return
      }

      const jobs: Array<() => Promise<void>> = []
      if (needsTools) jobs.push(loadToolsAndFilters)
      if (needsProcessors) jobs.push(loadProcessors)
      if (needsAiInstances) jobs.push(loadAiInstances)

      if (jobs.length > 0) {
        await Promise.all(jobs.map((job) => job()))
      }
    }).catch((error) => {
      console.error('[Sidebar] Refresh triggered fetch failed:', error)
    })
  }, [
    fetchData,
    refreshTriggerAiInstances,
    refreshTriggerAll,
    refreshTriggerProcessors,
    refreshTriggerTools,
    refreshStateRef,
    loadAllSidebarData,
    loadAiInstances,
    loadProcessors,
    loadToolsAndFilters,
    runWithSidebarLoading,
  ])

  // 섹션 토글
  const toggleSection = useCallback((section: keyof SidebarSectionState): void => {
    startWorkspaceInteractionFastPath()
    setExpandedSections((prev) => ({
      ...prev,
      [section]: !prev[section],
    }))
  }, [setExpandedSections])

  // 도구 카테고리 토글
  const toggleToolCategory = useCallback((category: string): void => {
    setExpandedToolCategories((prev) => ({
      ...prev,
      [category]: !prev[category],
    }))
  }, [setExpandedToolCategories])

  const toggleMyToolGroup = useCallback((group: MyToolGroupKey): void => {
    setExpandedMyToolGroups((prev) => ({
      ...prev,
      [group]: !prev[group],
    }))
  }, [setExpandedMyToolGroups])

  const applySelectedAI = useCallback((selectedAI: AIInstance): void => {
    setCurrentAI(selectedAI as any)
    scheduleGraphLoadAfterPaint((selectedAI.cognitive_pipeline ?? null) as Parameters<typeof loadGraph>[0])
  }, [scheduleGraphLoadAfterPaint, setCurrentAI])

  // AI Select
  const handleSelectAI = useCallback(async (ai: AIInstance): Promise<void> => {
    await selectAIOptimistically({
      currentAIId: currentAI?.ai_instance_id ?? null,
      targetAI: ai,
      applyAI: applySelectedAI,
      hydrateAI: async (aiInstanceId): Promise<AIInstance> => (await apiClient.getAIInstance(aiInstanceId)) as AIInstance,
      readCurrentAIId: () => (useStore.getState().currentAI as AIInstance | null)?.ai_instance_id ?? null,
      onHydrateError: (error) => {
        console.error('Failed to load AI details:', error)
      },
    })
  }, [applySelectedAI, currentAI?.ai_instance_id])

  // Delete AI Instance
  const handleDeleteAI = useCallback(async (aiInstanceId: string, aiName: string): Promise<void> => {
    const confirmed = await confirmDelete({
      title: t('sidebarPanel.confirm.deleteAiTitle'),
      message: t('sidebarPanel.confirm.deleteAiMessage', { name: aiName }),
      variant: 'danger',
      confirmText: t('common.delete'),
      cancelText: t('common.cancel'),
    })
    if (!confirmed) return

    try {
      await apiClient.deleteAIInstance(aiInstanceId)
      removeAIInstance(aiInstanceId)

      if (currentAI?.ai_instance_id === aiInstanceId) {
        loadGraph(null)
      }

      void refreshAIList()
    } catch (error: unknown) {
      console.error('Failed to delete AI instance:', error)
      const err = error as { response?: { data?: { detail?: string } }; message?: string }
      alert(t('sidebarPanel.alerts.deleteAiFailed', { message: err.response?.data?.detail || err.message || '-' }))
    }
  }, [confirmDelete, currentAI, removeAIInstance, loadGraph, refreshAIList, t])

  // Delete Processor
  const handleDeleteProcessor = useCallback(async (processorId: string, processorName: string): Promise<void> => {
    const confirmed = await confirmDelete({
      title: t('sidebarPanel.confirm.deleteProcessorTitle'),
      message: t('sidebarPanel.confirm.deleteProcessorMessage', { name: processorName }),
      variant: 'danger',
      confirmText: t('common.delete'),
      cancelText: t('common.cancel'),
    })
    if (!confirmed) return

    try {
      await apiClient.deleteProcessor(processorId)
      fetchData()
    } catch (error: unknown) {
      console.error('Failed to delete processor:', error)
      const err = error as { response?: { data?: { detail?: string } }; message?: string }
      alert(t('sidebarPanel.alerts.deleteProcessorFailed', { message: err.response?.data?.detail || err.message || '-' }))
    }
  }, [confirmDelete, fetchData, t])

  // AI Instances 일괄 Delete
  const handleBulkDeleteAI = useCallback(async (): Promise<void> => {
    const count = selectedItems.aiInstances.size
    if (count === 0) return

    const confirmed = await confirmDelete({
      title: t('sidebarPanel.confirm.bulkDeleteAiTitle'),
      message: t('sidebarPanel.confirm.bulkDeleteAiMessage', { count }),
      variant: 'danger',
      confirmText: t('sidebarPanel.confirm.deleteAll'),
      cancelText: t('common.cancel'),
    })
    if (!confirmed) return

    try {
      const deletedIds = Array.from(selectedItems.aiInstances)
      await Promise.all(
        deletedIds.map((id) => apiClient.deleteAIInstance(id))
      )

      deletedIds.forEach((id) => removeAIInstance(id))

      if (currentAI?.ai_instance_id && deletedIds.includes(currentAI.ai_instance_id)) {
        loadGraph(null)
      }

      clearSelection('aiInstances')
      void refreshAIList()
    } catch (error: unknown) {
      console.error('Failed to delete AI instances:', error)
      const err = error as { response?: { data?: { detail?: string } }; message?: string }
      alert(t('sidebarPanel.alerts.bulkDeleteAiFailed', { message: err.response?.data?.detail || err.message || '-' }))
    }
  }, [confirmDelete, selectedItems.aiInstances, currentAI, removeAIInstance, loadGraph, clearSelection, refreshAIList, t])

  // Processors 일괄 Delete
  const handleBulkDeleteProcessors = useCallback(async (): Promise<void> => {
    const count = selectedItems.processors.size
    if (count === 0) return

    const confirmed = await confirmDelete({
      title: t('sidebarPanel.confirm.bulkDeleteProcessorsTitle'),
      message: t('sidebarPanel.confirm.bulkDeleteProcessorsMessage', { count }),
      variant: 'danger',
      confirmText: t('sidebarPanel.confirm.deleteAll'),
      cancelText: t('common.cancel'),
    })
    if (!confirmed) return

    try {
      await Promise.all(
        Array.from(selectedItems.processors).map((id) => apiClient.deleteProcessor(id))
      )

      clearSelection('processors')
      fetchData()
    } catch (error: unknown) {
      console.error('Failed to delete processors:', error)
      const err = error as { response?: { data?: { detail?: string } }; message?: string }
      alert(t('sidebarPanel.alerts.bulkDeleteProcessorsFailed', { message: err.response?.data?.detail || err.message || '-' }))
    }
  }, [confirmDelete, selectedItems.processors, clearSelection, fetchData, t])

  // User Delete Tool
  const handleDeleteUserTool = useCallback(async (toolId: string, toolName: string): Promise<void> => {
    const confirmed = await confirmDelete({
      title: t('sidebarPanel.confirm.deleteToolTitle'),
      message: t('sidebarPanel.confirm.deleteToolMessage', { name: toolName }),
      variant: 'danger',
      confirmText: t('common.delete'),
      cancelText: t('common.cancel'),
    })
    if (!confirmed) return

    try {
      await apiClient.deleteUserTool(toolId)
      fetchData()
    } catch (error: unknown) {
      console.error('Failed to delete user tool:', error)
      const err = error as { response?: { data?: { detail?: string } }; message?: string }
      alert(t('sidebarPanel.alerts.deleteToolFailed', { message: err.response?.data?.detail || err.message || '-' }))
    }
  }, [confirmDelete, fetchData, t])

  const buildDragData = useCallback((type: string, item: unknown): string => JSON.stringify({ item, type }), [])

  // 필터링된 목록 (memoized & sorted)
  const searchLower = deferredSearchQuery.toLowerCase()

  const filteredAIs = useMemo(() => {
    const filtered = (aiInstances as AIInstance[]).filter((ai) => ai.name?.toLowerCase().includes(searchLower))
    return sortData(filtered)
  }, [aiInstances, searchLower, sortData])

  const aiCategoryTree = useMemo(() => buildAICategoryTree(filteredAIs), [filteredAIs])

  useEffect(() => {
    try {
      localStorage.setItem(AI_CATEGORY_EXPANDED_STORAGE_KEY, JSON.stringify(expandedAICategories))
    } catch {
      // ignore storage write errors
    }
  }, [expandedAICategories])

  useEffect(() => {
    try {
      localStorage.setItem(SIDEBAR_SECTIONS_EXPANDED_STORAGE_KEY, JSON.stringify(expandedSections))
    } catch {
      // ignore storage write errors
    }
  }, [expandedSections])

  const filteredProcessors = useMemo(() => {
    const filtered = (processors as any[]).filter((p) => p.name?.toLowerCase().includes(searchLower))
    return sortData(filtered)
  }, [processors, searchLower, sortData])

  const filteredUserTools = useMemo(() => {
    const filtered = userTools.filter((t) =>
      t.name?.toLowerCase().includes(searchLower) ||
      t.display_name?.toLowerCase().includes(searchLower)
    )
    return sortData(filtered)
  }, [userTools, searchLower, sortData])

  const filteredCustomUserTools = useMemo(
    () => filteredUserTools.filter((tool) => !isMcpUserTool(tool)),
    [filteredUserTools],
  )

  const filteredMcpUserTools = useMemo(
    () => filteredUserTools.filter((tool) => isMcpUserTool(tool)),
    [filteredUserTools],
  )

  const processorDragDataById = useMemo(() => {
    const map = new Map<string, string>()
    filteredProcessors.forEach((proc: any) => {
      if (!proc?.processor_id) return
      map.set(
        proc.processor_id,
        buildDragData('processor', {
          processor_id: proc.processor_id,
          processor_type: proc.processor_type,
          name: proc.name,
        })
      )
    })
    return map
  }, [filteredProcessors, buildDragData])

  const userToolDragDataById = useMemo(() => {
    const map = new Map<string, string>()
    filteredUserTools.forEach((tool) => {
      if (!tool?.tool_id) return
      map.set(
        tool.tool_id,
        buildDragData('tool', {
          name: tool.name,
          display_name: tool.display_name || tool.name,
        })
      )
    })
    return map
  }, [filteredUserTools, buildDragData])

  const aiDragDataById = useMemo(() => {
    const map = new Map<string, string>()
    filteredAIs.forEach((ai) => {
      if (!ai?.ai_instance_id) return
      map.set(
        ai.ai_instance_id,
        JSON.stringify({
          type: 'canvas-ai-instance',
          aiInstanceId: ai.ai_instance_id,
          aiName: ai.name,
        })
      )
    })
    return map
  }, [filteredAIs])

  const aiProfileTooltipById = useMemo(() => {
    const map = new Map<string, SidebarAIProfileHoverCardProps>()
    const selectedLabel = t('aiExplorer.grid.actions.currentAi')
    const favoriteLabel = t('aiExplorer.grid.actions.favoriteAdd')
    const inactiveLabel = t('aiExplorer.grid.state.inactive')
    const fallbackDescription = t('aiExplorer.card.noDescription')
    const currentAIId = currentAI?.ai_instance_id

    filteredAIs.forEach((ai) => {
      if (!ai?.ai_instance_id) return
      map.set(ai.ai_instance_id, {
        aiInstanceId: ai.ai_instance_id,
        name: ai.name,
        description: ai.description,
        profileImage: ai.profile_image_url,
        categoryLabel: formatIntelligenceCategoryLabel(resolveAIInstanceCategoryPath(ai)),
        selected: currentAIId === ai.ai_instance_id,
        favorite: ai.is_favorite === true,
        inactive: ai.is_active === false,
        selectedLabel,
        favoriteLabel,
        inactiveLabel,
        fallbackDescription,
      })
    })

    return map
  }, [currentAI?.ai_instance_id, filteredAIs, t])

  useEffect(() => {
    const map = new Map<string, AIInstance>()
    filteredAIs.forEach((ai) => map.set(ai.ai_instance_id, ai))
    aiByIdRef.current = map
  }, [filteredAIs])

  useEffect(() => {
    const map = new Map<string, { processor_id: string; name: string }>()
    filteredProcessors.forEach((processor: any) => {
      if (processor?.processor_id) {
        map.set(processor.processor_id, { processor_id: processor.processor_id, name: processor.name })
      }
    })
    processorByIdRef.current = map
  }, [filteredProcessors])

  useEffect(() => {
    const map = new Map<string, UserTool>()
    filteredUserTools.forEach((tool) => map.set(tool.tool_id, tool))
    userToolByIdRef.current = map
  }, [filteredUserTools])

  // 시스템 도구 필터링 및 카테고리별 그룹화 (memoized)
  const groupedSystemTools = useMemo(() => {
    // 시스템 도구도 정렬 Apply (카테고리 내부에서)
    const filtered = systemTools.filter((t) =>
      t.name?.toLowerCase().includes(searchLower) ||
      t.display_name?.toLowerCase().includes(searchLower)
    )

    const sortedFiltered = sortData(filtered) // 전체 정렬 후 그룹화

    return sortedFiltered.reduce((acc, tool) => {
      const category = tool.category || 'unknown'
      if (!acc[category]) acc[category] = []
      acc[category].push(tool)
      return acc
    }, {} as Record<string, SystemTool[]>)
  }, [systemTools, searchLower, sortData])

  const systemToolDragDataByName = useMemo(() => {
    const map = new Map<string, string>()
    Object.values(groupedSystemTools).forEach((tools) => {
      tools.forEach((tool) => {
        if (!tool?.name) return
        map.set(
          tool.name,
          buildDragData('tool', {
            name: tool.name,
            display_name: tool.display_name || tool.name,
          })
        )
      })
    })
    return map
  }, [groupedSystemTools, buildDragData])

  const groupedFilters = useMemo(() => (
    (Array.isArray(filters) ? filters : []).reduce((acc: Record<string, FilterItem[]>, f: any) => {
      const cat = f.category || 'General'
      if (!acc[cat]) acc[cat] = []
      acc[cat].push(f)
      return acc
    }, {})
  ), [filters])

  const filterDragDataByKey = useMemo(() => {
    const map = new Map<string, string>()
    Object.values(groupedFilters).forEach((filterList) => {
      filterList.forEach((filter) => {
        const key = filter.filter_id || filter.name || ''
        if (!key) return
        map.set(
          key,
          buildDragData('filter', {
            filter_id: filter.filter_id || filter.name,
            name: filter.name || filter.display_name,
            category: filter.category,
          })
        )
      })
    })
    return map
  }, [groupedFilters, buildDragData])

  // 즐겨찾기 목록 (Search 필터 Apply됨)
  const filteredFavorites = useMemo(() => {
    const allItems = [
      ...filteredAIs.map(i => ({ ...i, type: 'ai' })),
      ...filteredProcessors.map(i => ({ ...i, type: 'processor' })),
      ...filteredUserTools.map(i => ({ ...i, type: 'tool' })),
    ]
    return allItems.filter(item => {
      if ((item as any).type === 'ai') {
        const aiId = typeof (item as any).ai_instance_id === 'string' ? (item as any).ai_instance_id.trim() : ''
        return Boolean(aiId) && favoriteAIIds.has(aiId)
      }
      const id = (item as any).processor_id || (item as any).tool_id
      return favorites.has(id)
    })
  }, [favoriteAIIds, favorites, filteredAIs, filteredProcessors, filteredUserTools])

  const handleToggleFavoritesSection = useCallback(() => toggleSection('favorites'), [toggleSection])

  const handleToggleFavoritesEditing = useCallback(() => {
    startWorkspaceInteractionFastPath()
    setFavoritesEditing((editing) => !editing)
  }, [])
  const handleToggleAISection = useCallback(() => toggleSection('aiInstances'), [toggleSection])
  const handleToggleProcessorSection = useCallback(() => toggleSection('processors'), [toggleSection])
  const handleToggleUserToolsSection = useCallback(() => toggleSection('userTools'), [toggleSection])
  const handleToggleLogicNodesSection = useCallback(() => toggleSection('logicNodes'), [toggleSection])
  const handleToggleSystemToolsSection = useCallback(() => toggleSection('tools'), [toggleSection])
  const handleToggleFiltersSection = useCallback(() => toggleSection('filters'), [toggleSection])

  const handleSearchQueryChange = useCallback((event: ChangeEvent<HTMLInputElement>): void => {
    startWorkspaceInteractionFastPath()
    setSearchQuery(event.target.value)
  }, [])

  const handleAddAIInstance = useCallback(() => openAIInstanceEditor(null), [openAIInstanceEditor])
  const handleAddAIInstanceInCategory = useEvent((categoryPath: string) => {
    openAIInstanceEditor(null, { initialCategory: categoryPath })
  })
  const handleAddProcessor = useCallback(() => openProcessorEditor(null), [openProcessorEditor])
  const handleAddTool = useCallback(() => openToolBuilder(null), [openToolBuilder])
  const handleOpenAICreator = useCallback(() => {
    if (!isStudioFeatureEnabled(STUDIO_FEATURE_IDS.sidebarAiCreatorExperimental)) return
    openAICreatorModal()
  }, [openAICreatorModal])

  const handleToggleAISelectionMode = useCallback(() => toggleSelectionMode('aiInstances'), [toggleSelectionMode])
  const handleToggleProcessorSelectionMode = useCallback(() => toggleSelectionMode('processors'), [toggleSelectionMode])

  const getAIInstanceId = useCallback((ai: AIInstance) => ai.ai_instance_id, [])
  const getProcessorId = useCallback((processor: { processor_id: string }) => processor.processor_id, [])

  const handleSelectAllAIInstances = useCallback(
    () => toggleSelectAll('aiInstances', filteredAIs, getAIInstanceId),
    [toggleSelectAll, filteredAIs, getAIInstanceId]
  )

  const handleSelectAllProcessors = useCallback(
    () => toggleSelectAll('processors', filteredProcessors, getProcessorId),
    [toggleSelectAll, filteredProcessors, getProcessorId]
  )

  const handleActivateAIById = useEvent((id: string) => {
    const ai = aiByIdRef.current.get(id)
    if (!ai) return

    if (onAIActivate) {
      onAIActivate({
        ai_instance_id: ai.ai_instance_id,
        name: ai.name,
      })
      return
    }

    void handleSelectAI(ai)
  })

  const handleExportAIById = useEvent((id: string) => {
    const ai = aiByIdRef.current.get(id)
    if (ai) {
      handleExportAI(id, ai.name)
    }
  })

  const handleDeleteAIById = useEvent((id: string) => {
    const ai = aiByIdRef.current.get(id)
    if (ai) {
      void handleDeleteAI(id, ai.name)
    }
  })

  const closeAIContextMenu = useCallback(() => {
    setAIContextMenu(null)
  }, [])

  const handleAIContextMenuById = useEvent((event: ReactMouseEvent<HTMLElement>, id: string) => {
    if (selectionMode.aiInstances) return
    const ai = aiByIdRef.current.get(id)
    if (!ai) return

    event.preventDefault()
    event.stopPropagation()
    setAIContextMenu({
      x: event.clientX,
      y: event.clientY,
      aiInstanceId: id,
      aiName: ai.name,
    })
  })

  const handleDuplicateAIById = useEvent(async (id: string) => {
    const ai = aiByIdRef.current.get(id)
    if (!ai || duplicatingAIInstanceId) return

    setDuplicatingAIInstanceId(id)
    try {
      const exportData = await apiClient.exportAIInstance(id, false, true)
      const result = await apiClient.importAIInstance({
        export_data: exportData,
        new_name: t('aiExplorer.contextMenu.copyName', { name: ai.name }),
        import_processors: true,
        import_filters: true,
        import_user_tools: true,
        skip_existing: true,
      })

      if (!result.success || !result.ai_instance_id) {
        throw new Error(result.errors?.join('\n') || t('aiExplorer.contextMenu.duplicateFailedFallback'))
      }

      await refreshAIList()
      openAIInstanceEditor(result.ai_instance_id)
    } catch (error: unknown) {
      console.error('Failed to duplicate AI instance:', error)
      const err = error as { response?: { data?: { detail?: string } }; message?: string }
      alert(t('aiExplorer.contextMenu.duplicateFailed', {
        message: err.response?.data?.detail || err.message || '-',
      }))
    } finally {
      setDuplicatingAIInstanceId(null)
    }
  })

  const handleEditAIById = useEvent((id: string) => {
    openAIInstanceEditor(id)
  })

  const handleToggleAISelectionById = useEvent((id: string) => {
    toggleItemSelection('aiInstances', id)
  })

  const applyRenameAICategory = useEvent(async (categoryPath: string, nextCategoryInput: string) => {
    let nextCategory: string
    try {
      nextCategory = normalizeIntelligenceCategoryPath(nextCategoryInput)
    } catch {
      alert(t('sidebarPanel.alerts.renameAiCategoryInvalid'))
      return
    }

    if (nextCategory === categoryPath) return

    const targets = aiInstances.filter((ai) => {
      const currentCategory = resolveAIInstanceCategoryPath(ai)
      return currentCategory === categoryPath || currentCategory.startsWith(`${categoryPath}.`)
    })

    if (targets.length === 0) return

    try {
      // Category identity and independent filesystem roots move atomically.
      // Never fall back to per-AI updates: that strands overrides at the old path.
      const result = await apiClient.moveCategoryFilesystemSubtree(categoryPath, nextCategory)
      if (!result.success) throw new Error('Category move was not accepted')
      await refreshAIList()
    } catch (error: unknown) {
      console.error('Failed to rename AI category:', error)
      const err = error as { response?: { data?: { detail?: string } }; message?: string }
      alert(
        t('sidebarPanel.alerts.renameAiCategoryFailed', {
          message: err.response?.data?.detail || err.message || '-',
        })
      )
    }
  })

  const clearAIExplorerDragState = useEvent(() => {
    setDraggingAIInstanceId(null)
    setDraggingAICategoryPath(null)
    setAiDropTargetCategoryPath(null)
    setCategoryDropTargetPath(null)
  })

  const resolveDragPayloadFromEvent = useEvent((event: ReactDragEvent<HTMLElement>): AIExplorerDragPayload | null => {
    const payload = decodeAIExplorerDragPayload(event.dataTransfer)
    if (!payload) return null

    if (payload.kind === 'ai') {
      const current = aiByIdRef.current.get(payload.aiInstanceId)
      if (!current) return null
      return {
        kind: 'ai',
        aiInstanceId: payload.aiInstanceId,
        sourceCategory: resolveAIInstanceCategoryPath(current),
      }
    }

    return payload
  })

  const resolveActiveDragPayload = useEvent((event: ReactDragEvent<HTMLElement>): AIExplorerDragPayload | null => {
    if (draggingAIInstanceId) {
      const current = aiByIdRef.current.get(draggingAIInstanceId)
      if (!current) return null
      return {
        kind: 'ai',
        aiInstanceId: draggingAIInstanceId,
        sourceCategory: resolveAIInstanceCategoryPath(current),
      }
    }

    if (draggingAICategoryPath) {
      return {
        kind: 'category',
        categoryPath: draggingAICategoryPath,
      }
    }

    return resolveDragPayloadFromEvent(event)
  })

  const canMoveAIToCategory = useEvent((aiInstanceId: string, targetCategoryPath: string): boolean => {
    const target = normalizeIntelligenceCategoryPath(targetCategoryPath)
    const current = aiByIdRef.current.get(aiInstanceId)
    if (!current) return false
    return resolveAIInstanceCategoryPath(current) !== target
  })

  const moveAIToCategoryByDrag = useEvent(async (aiInstanceId: string, targetCategoryPath: string) => {
    let targetCategory: string
    try {
      targetCategory = normalizeIntelligenceCategoryPath(targetCategoryPath)
    } catch {
      alert(t('sidebarPanel.alerts.renameAiCategoryInvalid'))
      return
    }

    if (!canMoveAIToCategory(aiInstanceId, targetCategory)) return

    try {
      await apiClient.updateAIInstance(aiInstanceId, { category: targetCategory })
      await refreshAIList()
    } catch (error: unknown) {
      console.error('Failed to move AI category by drag:', error)
      const err = error as { response?: { data?: { detail?: string } }; message?: string }
      alert(
        t('sidebarPanel.alerts.renameAiCategoryFailed', {
          message: err.response?.data?.detail || err.message || '-',
        })
      )
    }
  })

  const moveCategoryByDrag = useEvent(async (sourceCategoryPath: string, targetCategoryPath: string) => {
    let sourceCategory: string
    let targetCategory: string
    try {
      sourceCategory = normalizeIntelligenceCategoryPath(sourceCategoryPath)
      targetCategory = normalizeIntelligenceCategoryPath(targetCategoryPath)
    } catch {
      alert(t('sidebarPanel.alerts.renameAiCategoryInvalid'))
      return
    }

    if (!canReparentCategoryPath(sourceCategory, targetCategory)) return

    const nextCategoryPath = deriveCategoryDropTargetPath(sourceCategory, targetCategory)
    await applyRenameAICategory(sourceCategory, nextCategoryPath)
  })

  const handleAIItemDragStart = useEvent((event: ReactDragEvent<HTMLDivElement>, aiInstanceId: string) => {
    const ai = aiByIdRef.current.get(aiInstanceId)
    if (!ai) {
      event.preventDefault()
      return
    }

    const payload: AIExplorerDragPayload = {
      kind: 'ai',
      aiInstanceId,
      sourceCategory: resolveAIInstanceCategoryPath(ai),
    }

    event.dataTransfer.setData(AI_EXPLORER_DRAG_MIME, JSON.stringify(payload))
    event.dataTransfer.effectAllowed = 'move'
    setDraggingAIInstanceId(aiInstanceId)
    setDraggingAICategoryPath(null)
    setAiDropTargetCategoryPath(null)
    setCategoryDropTargetPath(null)
  })

  const handleAICategoryDragStart = useEvent((event: ReactDragEvent<HTMLButtonElement>, categoryPath: string) => {
    let normalizedCategoryPath: string
    try {
      normalizedCategoryPath = normalizeIntelligenceCategoryPath(categoryPath)
    } catch {
      event.preventDefault()
      return
    }

    if (normalizedCategoryPath === INTELLIGENCE_CATEGORY.UNCATEGORIZED) {
      event.preventDefault()
      return
    }

    const payload: AIExplorerDragPayload = {
      kind: 'category',
      categoryPath: normalizedCategoryPath,
    }

    event.dataTransfer.setData(AI_EXPLORER_DRAG_MIME, JSON.stringify(payload))
    event.dataTransfer.effectAllowed = 'move'
    setDraggingAICategoryPath(normalizedCategoryPath)
    setDraggingAIInstanceId(null)
    setAiDropTargetCategoryPath(null)
    setCategoryDropTargetPath(null)
  })

  const handleAICategoryDragOver = useEvent((event: ReactDragEvent<HTMLElement>, targetCategoryPath: string) => {
    const payload = resolveActiveDragPayload(event)
    if (!payload) {
      setAiDropTargetCategoryPath((prev) => (prev === null ? prev : null))
      setCategoryDropTargetPath((prev) => (prev === null ? prev : null))
      return
    }

    if (payload.kind === 'ai') {
      if (!canMoveAIToCategory(payload.aiInstanceId, targetCategoryPath)) {
        setAiDropTargetCategoryPath((prev) => (prev === targetCategoryPath ? null : prev))
        setCategoryDropTargetPath((prev) => (prev === null ? prev : null))
        return
      }
      event.preventDefault()
      event.dataTransfer.dropEffect = 'move'
      setAiDropTargetCategoryPath((prev) => (prev === targetCategoryPath ? prev : targetCategoryPath))
      setCategoryDropTargetPath((prev) => (prev === null ? prev : null))
      return
    }

    if (!canReparentCategoryPath(payload.categoryPath, targetCategoryPath)) {
      setCategoryDropTargetPath((prev) => (prev === targetCategoryPath ? null : prev))
      setAiDropTargetCategoryPath((prev) => (prev === null ? prev : null))
      return
    }
    event.preventDefault()
    event.dataTransfer.dropEffect = 'move'
    setCategoryDropTargetPath((prev) => (prev === targetCategoryPath ? prev : targetCategoryPath))
    setAiDropTargetCategoryPath((prev) => (prev === null ? prev : null))
  })

  const handleAICategoryDragLeave = useEvent((event: ReactDragEvent<HTMLElement>, categoryPath: string) => {
    const relatedTarget = event.relatedTarget as Node | null
    if (relatedTarget && event.currentTarget.contains(relatedTarget)) return
    setAiDropTargetCategoryPath((prev) => (prev === categoryPath ? null : prev))
    setCategoryDropTargetPath((prev) => (prev === categoryPath ? null : prev))
  })

  const handleAICategoryDrop = useEvent((event: ReactDragEvent<HTMLElement>, targetCategoryPath: string) => {
    const payload = resolveActiveDragPayload(event)
    if (!payload) return

    event.preventDefault()
    event.stopPropagation()
    clearAIExplorerDragState()

    if (payload.kind === 'ai') {
      if (canMoveAIToCategory(payload.aiInstanceId, targetCategoryPath)) {
        void moveAIToCategoryByDrag(payload.aiInstanceId, targetCategoryPath)
      }
      return
    }

    if (canReparentCategoryPath(payload.categoryPath, targetCategoryPath)) {
      void moveCategoryByDrag(payload.categoryPath, targetCategoryPath)
    }
  })

  const handleUncategorizedDragOver = useEvent((event: ReactDragEvent<HTMLDivElement>) => {
    handleAICategoryDragOver(event, INTELLIGENCE_CATEGORY.UNCATEGORIZED)
  })

  const handleUncategorizedDragLeave = useEvent((event: ReactDragEvent<HTMLDivElement>) => {
    handleAICategoryDragLeave(event, INTELLIGENCE_CATEGORY.UNCATEGORIZED)
  })

  const handleUncategorizedDrop = useEvent((event: ReactDragEvent<HTMLDivElement>) => {
    handleAICategoryDrop(event, INTELLIGENCE_CATEGORY.UNCATEGORIZED)
  })

  const startRenameAICategory = useEvent((categoryPath: string) => {
    setRenamingAICategoryPath((prev) => (prev === categoryPath ? null : categoryPath))
  })

  const cancelRenameAICategory = useEvent(() => {
    setRenamingAICategoryPath(null)
  })

  const submitRenameAICategory = useEvent(async (categoryPath: string, nextValue: string) => {
    const value = nextValue.trim()
    if (!value) {
      alert(t('sidebarPanel.alerts.renameAiCategoryInvalid'))
      return
    }
    await applyRenameAICategory(categoryPath, value)
    setRenamingAICategoryPath(null)
  })

  const toggleAICategory = useCallback((node: Pick<AICategoryTreeNode<AIInstance>, 'path' | 'depth'>) => {
    startWorkspaceInteractionFastPath()
    setExpandedAICategories((prev) => toggleAICategoryExpansion(prev, node))
  }, [])

  const handleEditProcessorById = useEvent((id: string) => {
    openProcessorEditor(id)
  })

  const handleDeleteProcessorById = useEvent((id: string) => {
    const processor = processorByIdRef.current.get(id)
    if (processor) {
      void handleDeleteProcessor(id, processor.name)
    }
  })

  const handleToggleProcessorSelectionById = useEvent((id: string) => {
    toggleItemSelection('processors', id)
  })

  const handleEditUserToolById = useEvent((id: string) => {
    openToolBuilder(id)
  })

  const handleDeleteUserToolById = useEvent((id: string) => {
    const tool = userToolByIdRef.current.get(id)
    if (tool) {
      void handleDeleteUserTool(id, tool.display_name || tool.name)
    }
  })

  const aiExplorerIcons = useMemo(
    () => ({ treeCategory: icons.TreeCategoryIcon }),
    [icons.TreeCategoryIcon]
  )

  const renderAIItem = useCallback((ai: AIInstance) => {
    const aiInstanceId = ai.ai_instance_id
    const isDragging = draggingAIInstanceId === aiInstanceId
    const isCurrentAI = currentAI?.ai_instance_id === aiInstanceId
    const isFavoriteAI = ai.is_favorite === true

    return (
      <SidebarItem
        key={aiInstanceId}
        itemId={aiInstanceId}
        label={ai.name}
        icon={icons.AIItemIcon}
        profileImage={ai.profile_image_url}
        variant="profile-card"
        selected={isCurrentAI}
        inactive={ai.is_active === false}
        tooltipVariant="profile-card"
        profileTooltip={aiProfileTooltipById.get(aiInstanceId)}
        onClickId={handleActivateAIById}
        iconColor="icon-category-ai"
        draggable={!selectionMode.aiInstances}
        dragData={aiDragDataById.get(aiInstanceId)}
        onDragStartId={handleAIItemDragStart}
        onDragEnd={clearAIExplorerDragState}
        onEditId={handleEditAIById}
        onExportId={handleExportAIById}
        onDeleteId={handleDeleteAIById}
        onContextMenuId={handleAIContextMenuById}
        selectionMode={selectionMode.aiInstances}
        isSelected={selectedItems.aiInstances.has(aiInstanceId)}
        onToggleSelectId={handleToggleAISelectionById}
        isFavorite={isFavoriteAI}
        onToggleFavoriteId={toggleFavoriteAI}
        className={`ai-instance-tree-item${isDragging ? ' opacity-55' : ''}`}
      />
    )
  }, [
    clearAIExplorerDragState,
    currentAI?.ai_instance_id,
    draggingAIInstanceId,
    handleDeleteAIById,
    handleEditAIById,
    handleExportAIById,
    handleAIContextMenuById,
    handleActivateAIById,
    handleAIItemDragStart,
    handleToggleAISelectionById,
    icons.AIItemIcon,
    aiDragDataById,
    aiProfileTooltipById,
    selectedItems.aiInstances,
    selectionMode.aiInstances,
    toggleFavoriteAI,
  ])

  const isAICategoryExpanded = useCallback((node: AICategoryTreeNode<AIInstance>) => (
    resolveAICategoryExpanded(expandedAICategories, node)
  ), [expandedAICategories])

  const getAICategoryRowHeight = useCallback((node: AICategoryTreeNode<AIInstance>) => (
    (renamingAICategoryPath === node.path ? AI_EXPLORER_RENAME_ROW_HEIGHT : 0) + AI_EXPLORER_CATEGORY_ROW_HEIGHT
  ), [renamingAICategoryPath])

  const renderAICategoryRow = useCallback((node: AICategoryTreeNode<AIInstance>): ReactNode => {
    const hasChildren = node.children.length > 0
    const isExpanded = isAICategoryExpanded(node)
    const isRenaming = renamingAICategoryPath === node.path
    const isAIDropTarget = aiDropTargetCategoryPath === node.path
    const isCategoryDropTarget = categoryDropTargetPath === node.path
    const isDraggingCategory = draggingAICategoryPath === node.path
    const isCategoryDraggable = !selectionMode.aiInstances && !isRenaming

    return (
      <div className="space-y-0.5">
        <div
          className="group/ai-category overlay-anchor overlay-anchor--interactive overlay-anchor--pad-end-sm w-full flex items-center"
          onDragOver={(event) => handleAICategoryDragOver(event, node.path)}
          onDragLeave={(event) => handleAICategoryDragLeave(event, node.path)}
          onDrop={(event) => handleAICategoryDrop(event, node.path)}
        >
          <button
            onClick={() => toggleAICategory(node)}
            draggable={isCategoryDraggable}
            onDragStart={(event) => handleAICategoryDragStart(event, node.path)}
            onDragEnd={clearAIExplorerDragState}
            className={`group/ai-category flex-1 flex items-center gap-1.5 py-1 px-2 pr-16 rounded-md text-2xs transition-colors ${
              isAIDropTarget
                ? 'text-ide-text bg-[var(--surface-selected)] ring-1 ring-[color-mix(in_oklch,var(--edge-selected)_72%,transparent)]'
                : isCategoryDropTarget
                  ? 'text-ide-text bg-[var(--status-warning-surface)] ring-1 ring-[var(--status-warning-border)]'
                  : 'text-ide-muted hover:text-ide-text hover:bg-[var(--surface-control-hover)]'
            } ${isCategoryDraggable ? 'cursor-grab active:cursor-grabbing' : ''} ${isDraggingCategory ? 'opacity-45' : ''}`}
            style={{ paddingLeft: `${8 + node.depth * 12}px` }}
            title={node.path}
          >
            {hasChildren || node.items.length > 0 ? (
              isExpanded ? <icons.TreeExpandIcon size={12} /> : <icons.TreeCollapseIcon size={12} />
            ) : (
              <span className="inline-block w-3" />
            )}
            <AICategoryIcon depth={node.depth} />
            <span className={`truncate flex-1 text-left ${node.depth === 0 ? 'font-medium text-ide-text/85' : ''}`}>{node.label}</span>
            <span className="tabular-nums">{node.count}</span>
          </button>
          <div className="overlay-rail overlay-rail--end overlay-reveal">
            <button
              type="button"
              onClick={(event) => {
                event.stopPropagation()
                handleAddAIInstanceInCategory(node.path)
              }}
              className="btn-icon !p-1 text-ide-muted hover:text-ide-text"
              title={t('sidebarPanel.aiCategory.addAiToCategory', { category: node.path })}
            >
              <Plus size={12} />
            </button>
            <button
              type="button"
              onClick={(event) => {
                event.stopPropagation()
                startRenameAICategory(node.path)
              }}
              className="btn-icon !p-1 text-ide-muted hover:text-ide-text"
              title={t('sidebarPanel.aiCategory.renameCategory', { category: node.path })}
            >
              <Pencil size={12} />
            </button>

            <button
              type="button"
              onClick={(event) => { event.stopPropagation(); setFilesystemCategory(node.path) }}
              className="btn-icon !p-1 text-ide-muted hover:text-ide-text"
              title={t('categoryFilesystem.open', { category: node.path })}
              aria-label={t('categoryFilesystem.open', { category: node.path })}
            >
              <FolderCog size={12} />
            </button>
          </div>
        </div>

        {isRenaming && (
          <AICategoryRenameEditor
            key={node.path}
            categoryPath={node.path}
            depth={node.depth}
            saveTitle={t('common.save')}
            cancelTitle={t('common.cancel')}
            onSubmit={submitRenameAICategory}
            onCancel={cancelRenameAICategory}
          />
        )}
      </div>
    )
  }, [
    aiDropTargetCategoryPath,
    categoryDropTargetPath,
    clearAIExplorerDragState,
    draggingAICategoryPath,
    isAICategoryExpanded,
    handleAddAIInstanceInCategory,
    handleAICategoryDragLeave,
    handleAICategoryDragOver,
    handleAICategoryDragStart,
    handleAICategoryDrop,
    renamingAICategoryPath,
    cancelRenameAICategory,
    icons,
    startRenameAICategory,
    selectionMode.aiInstances,
    submitRenameAICategory,
    t,
    toggleAICategory,
  ])

  const renderProcessorItem = useCallback((processor: unknown) => {
    const proc = processor as any
    const iconColor = PROCESSOR_TYPE_ICON_COLORS[proc.processor_type] || 'icon-category-processor'

    return (
    <SidebarItem
      key={proc.processor_id}
      itemId={proc.processor_id}
      label={proc.name}
      subtitle={proc.processor_type}
      icon={icons.ProcessorItemIcon}
      draggable={!selectionMode.processors}
      dragData={proc.processor_id ? processorDragDataById.get(proc.processor_id) : undefined}
      iconColor={iconColor}
        onEditId={handleEditProcessorById}
        onDeleteId={handleDeleteProcessorById}
        selectionMode={selectionMode.processors}
        isSelected={selectedItems.processors.has(proc.processor_id)}
        onToggleSelectId={handleToggleProcessorSelectionById}
        isFavorite={favorites.has(proc.processor_id)}
        onToggleFavoriteId={toggleFavorite}
      />
    )
  }, [
    favorites,
    handleDeleteProcessorById,
    handleEditProcessorById,
    handleToggleProcessorSelectionById,
    icons.ProcessorItemIcon,
    processorDragDataById,
    selectedItems.processors,
    selectionMode.processors,
    toggleFavorite,
  ])

  const renderCustomUserToolItem = useCallback((tool: UserTool) => (
    <SidebarItem
      key={tool.tool_id}
      itemId={tool.tool_id}
      label={tool.display_name || tool.name}
      subtitle={resolveUserToolSubtitle(tool)}
      icon={icons.CustomToolItemIcon}
      draggable
      dragData={tool.tool_id ? userToolDragDataById.get(tool.tool_id) : undefined}
      iconColor="icon-category-tool-custom"
      onEditId={handleEditUserToolById}
      onDeleteId={handleDeleteUserToolById}
      isFavorite={favorites.has(tool.tool_id)}
      onToggleFavoriteId={toggleFavorite}
    />
  ), [
    favorites,
    handleDeleteUserToolById,
    handleEditUserToolById,
    icons.CustomToolItemIcon,
    toggleFavorite,
    userToolDragDataById,
  ])

  const renderMcpUserToolItem = useCallback((tool: UserTool) => (
    <SidebarItem
      key={tool.tool_id}
      itemId={tool.tool_id}
      label={tool.display_name || tool.name}
      subtitle={resolveUserToolSubtitle(tool)}
      icon={icons.McpToolItemIcon}
      draggable
      dragData={tool.tool_id ? userToolDragDataById.get(tool.tool_id) : undefined}
      iconColor="text-violet-400"
      onEditId={handleEditUserToolById}
      onDeleteId={handleDeleteUserToolById}
      isFavorite={favorites.has(tool.tool_id)}
      onToggleFavoriteId={toggleFavorite}
    />
  ), [
    favorites,
    handleDeleteUserToolById,
    handleEditUserToolById,
    icons.McpToolItemIcon,
    toggleFavorite,
    userToolDragDataById,
  ])


  const favoriteBoardItems = useMemo<SidebarFavoriteBoardItem[]>(() => (
    filteredFavorites.flatMap<SidebarFavoriteBoardItem>((item: any): SidebarFavoriteBoardItem[] => {
      const kind = item.type as SidebarFavoriteBoardItem['kind']
      const id = item.ai_instance_id || item.processor_id || item.tool_id
      if (!id || (kind !== 'ai' && kind !== 'processor' && kind !== 'tool')) return []

      const label = item.display_name || item.name || id
      if (kind === 'ai') {
        return [{
          id,
          kind,
          label,
          subtitle: item.description || item.purpose || item.category || item.intelligence_category,
          icon: icons.AIItemIcon,
          iconColor: 'icon-category-ai',
          profileImage: item.profile_image_url,

          visualIdentity: item.visual_identity,
          inactive: item.is_active === false,
          current: currentAI?.ai_instance_id === id,
          onOpen: () => handleActivateAIById(id),
          onRemove: () => { void toggleFavoriteAI(id) },
          onContextMenu: (event: ReactMouseEvent<HTMLElement>) => handleAIContextMenuById(event, id),
        }]
      }

      if (kind === 'processor') {
        return [{
          id,
          kind,
          label,
          subtitle: item.description || item.processor_type,
          icon: icons.ProcessorItemIcon,
          iconColor: 'icon-category-processor',
          onOpen: () => handleEditProcessorById(id),
          onRemove: () => toggleFavorite(id),
        }]
      }

      return [{
        id,
        kind,
        label,
        subtitle: item.description || resolveUserToolSubtitle(item as UserTool),
        icon: icons.CustomToolItemIcon,
        iconColor: 'icon-category-tool-custom',
        onOpen: () => handleEditUserToolById(id),
        onRemove: () => toggleFavorite(id),
      }]
    })
  ), [
    currentAI?.ai_instance_id,
    filteredFavorites,
    handleActivateAIById,
    handleAIContextMenuById,
    handleEditProcessorById,
    handleEditUserToolById,
    icons.AIItemIcon,
    icons.CustomToolItemIcon,
    icons.ProcessorItemIcon,
    toggleFavorite,
    toggleFavoriteAI,
  ])

  return (
    <div
      className="ai-explorer-sidebar panel-surface panel-surface-left flex flex-col h-full overflow-hidden"
    >
      {/* 공통 AI Explorer 도구열: dock/canvas 어디서든 같은 밀도와 위계를 사용한다. */}
      <div className="panel-chrome sidebar-panel-chrome">
        <h2 className="sr-only">{t('sidebarPanel.title')}</h2>
        <div className="ai-explorer-toolbar">
          <div className="ai-explorer-toolbar-search">
            <icons.HeaderSearchIcon size={12} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-ide-muted" />
            <input
              type="text"
              placeholder={t('common.search')}
              value={searchQuery}
              onChange={handleSearchQueryChange}
              className="input-sm sidebar-search-input pl-8 w-full"
            />
          </div>

          <div className="ai-explorer-toolbar-actions">
            <button
              type="button"
              onClick={() => {
                if (!aiImportEnabled) return
                importFileInputRef.current?.click()
              }}
              aria-disabled={!aiImportEnabled}
              className={`btn-icon-sm ${aiImportEnabled ? 'text-ide-muted hover:text-ide-text' : 'text-ide-muted/40 cursor-not-allowed'}`}
              title={aiImportEnabled ? t('sidebarPanel.actions.importAi') : (aiImportDisabledReason || t('sidebarPanel.actions.featureDisabled'))}
            >
              <icons.HeaderImportIcon size={13} />
            </button>
            <button
              type="button"
              onClick={handleOpenAICreator}
              aria-disabled={!aiCreatorEnabled}
              className={`btn-icon-sm ${aiCreatorEnabled ? 'text-ide-muted hover:text-ide-text' : 'text-ide-muted/40 cursor-not-allowed'}`}
              title={aiCreatorEnabled ? t('sidebarPanel.actions.createAiExperimental') : (aiCreatorDisabledReason || t('sidebarPanel.actions.featureDisabled'))}
            >
              <icons.HeaderCreatorIcon size={13} />
            </button>
            <SidebarRefreshButton
              icon={icons.HeaderRefreshIcon}
              loadingStore={sidebarLoadingStore}
              loadingTitle={t('common.refresh')}
              onRefresh={fetchData}
            />
            <div className="ai-explorer-toolbar-sort" ref={sortMenuRef}>
              <button
                type="button"
                onClick={() => setShowSortMenu(!showSortMenu)}
                className={`btn-icon ${showSortMenu ? 'bg-ide-hover text-ide-text' : 'text-ide-muted'}`}
                title={t('sidebarPanel.sort.options')}
              >
                {sortBy === 'name' ? (
                  sortOrder === 'asc' ? <icons.SortNameAscIcon size={14} /> : <icons.SortNameDescIcon size={14} />
                ) : (
                  sortOrder === 'desc' ? <icons.SortDateDescIcon size={14} /> : <icons.SortDateAscIcon size={14} />
                )}
              </button>

              {showSortMenu && (
                <div className="absolute right-0 top-full mt-1 w-40 bg-ide-bg border border-ide-border rounded-md z-50 py-1 flex flex-col animate-fade-in">
                  <div className="px-3 py-1.5 text-xs font-semibold text-ide-muted uppercase tracking-wider">{t('sidebarPanel.sort.sortBy')}</div>
                  <button
                    onClick={() => { setSortBy('name'); setShowSortMenu(false) }}
                    className={`px-3 py-2 text-xs text-left hover:bg-ide-hover flex items-center justify-between ${sortBy === 'name' ? 'text-ide-accent' : 'text-ide-text'}`}
                  >
                    <span>{t('sidebarPanel.sort.name')}</span>
                    <icons.SortNameAscIcon size={14} className="opacity-70" />
                  </button>
                  <button
                    onClick={() => { setSortBy('date'); setShowSortMenu(false) }}
                    className={`px-3 py-2 text-xs text-left hover:bg-ide-hover flex items-center justify-between ${sortBy === 'date' ? 'text-ide-accent' : 'text-ide-text'}`}
                  >
                    <span>{t('sidebarPanel.sort.dateCreated')}</span>
                    <icons.SortDateDescIcon size={14} className="opacity-70" />
                  </button>

                  <div className="my-1 border-t border-ide-border/50" />

                  <div className="px-3 py-1.5 text-xs font-semibold text-ide-muted uppercase tracking-wider">{t('sidebarPanel.sort.order')}</div>
                  <button
                    onClick={() => { setSortOrder('asc'); setShowSortMenu(false) }}
                    className={`px-3 py-2 text-xs text-left hover:bg-ide-hover flex items-center justify-between ${sortOrder === 'asc' ? 'text-ide-accent' : 'text-ide-text'}`}
                  >
                    <span>{t('sidebarPanel.sort.ascending')}</span>
                    {sortBy === 'name' ? <icons.SortNameAscIcon size={14} className="opacity-70" /> : <icons.SortDateAscIcon size={14} className="opacity-70" />}
                  </button>
                  <button
                    onClick={() => { setSortOrder('desc'); setShowSortMenu(false) }}
                    className={`px-3 py-2 text-xs text-left hover:bg-ide-hover flex items-center justify-between ${sortOrder === 'desc' ? 'text-ide-accent' : 'text-ide-text'}`}
                  >
                    <span>{t('sidebarPanel.sort.descending')}</span>
                    {sortBy === 'name' ? <icons.SortNameDescIcon size={14} className="opacity-70" /> : <icons.SortDateDescIcon size={14} className="opacity-70" />}
                  </button>
                </div>
              )}
            </div>
          </div>
        </div>
      </div>

      {/* 섹션 목록 */}
      <div ref={scrollContainerRef} className="flex-1 overflow-y-auto scrollbar-thin">
        {typeof auth?.user?.user_id === 'string' && auth.user.user_id && (
          <div className="px-2 py-1.5">
            <GroupChatEntry key={auth.user.user_id} userId={auth.user.user_id} />
          </div>
        )}
        {/* Favorites Section */}
        {filteredFavorites.length > 0 && (
          <Section
            title={t('sidebarPanel.sections.favorites')}
            icon={icons.SectionFavoritesIcon}
            expanded={expandedSections.favorites}
            onToggle={handleToggleFavoritesSection}
            count={filteredFavorites.length}
            iconColor="sidebar-favorite-section-icon"

            compactHeaderSpacing

            headerActions={(
              <div className="sidebar-favorites-header-actions">
                <SidebarFavoritesModeMenu
                  mode={favoritesBoardMode}
                  onChange={handleChangeFavoritesBoardMode}
                />
                <button
                  type="button"
                  className="sidebar-favorites-edit-button"
                  onClick={handleToggleFavoritesEditing}
                  aria-pressed={favoritesEditing}
                >
                  {favoritesEditing ? t('common.done') : t('common.edit')}
                </button>
              </div>
            )}
          >
            <SidebarFavoritesBoard
              items={favoriteBoardItems}
              editing={favoritesEditing}
              mode={favoritesBoardMode}
            />
          </Section>
        )}

        {/* AI Instances */}
        <Section
          title={t('sidebarPanel.sections.aiInstances')}
          icon={icons.SectionAIInstancesIcon}
          expanded={expandedSections.aiInstances}
          onToggle={handleToggleAISection}
          count={(aiInstances as AIInstance[]).length}
          onAdd={handleAddAIInstance}
          iconColor="icon-category-ai"
          selectionMode={selectionMode.aiInstances}
          onToggleSelectionMode={handleToggleAISelectionMode}
          selectedCount={selectedItems.aiInstances.size}
          onSelectAll={handleSelectAllAIInstances}
          onBulkDelete={handleBulkDeleteAI}
        >
          <AIExplorerContainer
            aiCategoryTree={aiCategoryTree}
            filteredAIs={filteredAIs}
            selectionMode={selectionMode.aiInstances}
            selectedIds={selectedItems.aiInstances}
            favorites={favoriteAIIds}
            currentAIId={currentAI?.ai_instance_id}
            noAIText={t('aiExplorer.empty.noInstances')}
            uncategorizedLabel={formatIntelligenceCategoryLabel(INTELLIGENCE_CATEGORY.UNCATEGORIZED)}
            scrollContainerRef={scrollContainerRef}
            layoutRevision={`${expandedSections.favorites ? 1 : 0}:${filteredFavorites.length}`}
            uncategorizedDropActive={aiDropTargetCategoryPath === INTELLIGENCE_CATEGORY.UNCATEGORIZED}
            onUncategorizedDragOver={handleUncategorizedDragOver}
            onUncategorizedDragLeave={handleUncategorizedDragLeave}
            onUncategorizedDrop={handleUncategorizedDrop}
            renderAIItem={renderAIItem}
            renderAICategoryRow={renderAICategoryRow}
            isAICategoryExpanded={isAICategoryExpanded}
            getAICategoryRowHeight={getAICategoryRowHeight}
            onDeleteAIById={handleDeleteAIById}
            onContextMenuAIById={handleAIContextMenuById}
            onEditAIById={handleEditAIById}
            onExportAIById={handleExportAIById}
            onSelectAIById={handleActivateAIById}
            onToggleSelectionById={handleToggleAISelectionById}
            onToggleFavoriteId={toggleFavoriteAI}
            icons={aiExplorerIcons}
          />
          {aiInstances.length === 0 && (
            <div className="px-4 py-2 text-center">
              <button
                type="button"
                onClick={handleAddAIInstance}
                className="text-xs text-category-ai hover:underline"
              >
                {t('aiExplorer.empty.createFirst')}
              </button>
            </div>
          )}
        </Section>

        {/* Processors */}
        <Section
          title={t('sidebarPanel.sections.processors')}
          icon={icons.SectionProcessorsIcon}
          expanded={expandedSections.processors}
          onToggle={handleToggleProcessorSection}
          count={(processors as any[]).length}
          onAdd={handleAddProcessor}
          iconColor="icon-category-processor"
          selectionMode={selectionMode.processors}
          onToggleSelectionMode={handleToggleProcessorSelectionMode}
          selectedCount={selectedItems.processors.size}
          onSelectAll={handleSelectAllProcessors}
          onBulkDelete={handleBulkDeleteProcessors}
        >
          <VirtualizedList
            items={filteredProcessors}
            itemHeight={44}
            scrollContainerRef={scrollContainerRef}
            renderItem={renderProcessorItem}
          />
        </Section>

        {/* User Tools (Custom UTCP) */}
        <Section
          title={t('sidebarPanel.sections.myTools')}
          icon={icons.SectionMyToolsIcon}
          expanded={expandedSections.userTools}
          onToggle={handleToggleUserToolsSection}
          count={userTools.length}
          onAdd={handleAddTool}
          iconColor="icon-category-tool-custom"
        >
          <div className="space-y-1.5 px-1">
            <div>
              <button
                onClick={() => toggleMyToolGroup('custom')}
                className="w-full flex items-center gap-1.5 py-1.5 px-2.5 text-2xs text-ide-muted uppercase tracking-wider font-medium hover:bg-ide-hover rounded-md transition-colors"
              >
                {expandedMyToolGroups.custom ? (
                  <icons.TreeExpandIcon size={12} className="text-ide-muted" />
                ) : (
                  <icons.TreeCollapseIcon size={12} className="text-ide-muted" />
                )}
                <icons.GroupCustomIcon size={12} className="icon-category-tool-custom" />
                <span className="flex-1 text-left">{t('sidebarPanel.myTools.customGroup')}</span>
                <span className="">{filteredCustomUserTools.length}</span>
              </button>
              {expandedMyToolGroups.custom && (
                <div className="space-y-0.5">
                  <VirtualizedList
                    items={filteredCustomUserTools}
                    itemHeight={44}
                    overscan={4}
                    threshold={24}
                    scrollContainerRef={scrollContainerRef}
                    renderItem={renderCustomUserToolItem}
                  />
                  {filteredCustomUserTools.length === 0 && (
                    <div className="px-4 py-1.5 text-2xs">{t('sidebarPanel.myTools.customEmpty')}</div>
                  )}
                </div>
              )}
            </div>

            <div>
              <button
                onClick={() => toggleMyToolGroup('mcp')}
                className="w-full flex items-center gap-1.5 py-1.5 px-2.5 text-2xs text-ide-muted uppercase tracking-wider font-medium hover:bg-ide-hover rounded-md transition-colors"
              >
                {expandedMyToolGroups.mcp ? (
                  <icons.TreeExpandIcon size={12} className="text-ide-muted" />
                ) : (
                  <icons.TreeCollapseIcon size={12} className="text-ide-muted" />
                )}
                <icons.GroupMcpIcon size={12} className="text-violet-400" />
                <span className="flex-1 text-left">{t('sidebarPanel.myTools.mcpGroup')}</span>
                <span className="">{filteredMcpUserTools.length}</span>
              </button>
              {expandedMyToolGroups.mcp && (
                <div className="space-y-0.5">
                  <VirtualizedList
                    items={filteredMcpUserTools}
                    itemHeight={44}
                    overscan={4}
                    threshold={24}
                    scrollContainerRef={scrollContainerRef}
                    renderItem={renderMcpUserToolItem}
                  />
                  {filteredMcpUserTools.length === 0 && (
                    <div className="px-4 py-1.5 text-2xs">{t('sidebarPanel.myTools.mcpEmpty')}</div>
                  )}
                </div>
              )}
            </div>
          </div>
          {userTools.length === 0 && (
            <div className="px-4 py-3 text-xs text-ide-muted text-center">
              {t('sidebarPanel.myTools.empty')}
              <button
                onClick={handleAddTool}
                className="block mx-auto mt-2 link-category-tool-custom"
              >
                {t('sidebarPanel.myTools.createFirst')}
              </button>
            </div>
          )}
        </Section>

        {/* System Tools */}
        <Section
          title={t('sidebarPanel.sections.systemTools')}
          icon={icons.SectionSystemToolsIcon}
          expanded={expandedSections.tools}
          onToggle={handleToggleSystemToolsSection}
          count={systemTools.length}
          iconColor="icon-category-tool-system"
        >
          {Object.entries(groupedSystemTools)
            .sort(([a], [b]) => a.localeCompare(b))
            .map(([category, categoryTools]) => (
              <div key={category}>
                {/* 카테고리 헤더 (클릭으로 접기/펼치기) */}
                <button
                  onClick={() => toggleToolCategory(category)}
                  className="w-full flex items-center gap-1.5 py-1.5 px-3 text-2xs text-ide-muted uppercase tracking-wider font-medium hover:bg-ide-hover transition-colors"
                >
                  {expandedToolCategories[category] ? (
                    <icons.TreeExpandIcon size={12} className="text-ide-muted" />
                  ) : (
                    <icons.TreeCollapseIcon size={12} className="text-ide-muted" />
                  )}
                  <span className="flex-1 text-left">{category.replace(/_/g, ' ')}</span>
                  <span className="">{categoryTools.length}</span>
                </button>
                {/* 카테고리 도구 목록 (펼쳐진 경우에만) */}
                {expandedToolCategories[category] && (
                  <div className="ml-2">
                    {categoryTools.map((tool) => (
                      <SidebarItem
                        key={tool.name}
                        label={tool.display_name || tool.name}
                        icon={icons.SystemToolItemIcon}
                        draggable
                        dragData={tool.name ? systemToolDragDataByName.get(tool.name) : undefined}
                        iconColor="icon-category-tool-system"
                      />
                    ))}
                  </div>
                )}
              </div>
            ))}
        </Section>

        {/* Logic Nodes (Glue Logic) - Phase 5: Smart Unit 강조 */}
        <Section
          title={t('sidebarPanel.sections.logicNodes')}
          icon={icons.SectionLogicNodesIcon}
          expanded={expandedSections.logicNodes}
          onToggle={handleToggleLogicNodesSection}
          count={LOGIC_NODES.length}
          iconColor="icon-category-logic"
        >
          {LOGIC_NODES_WITH_DRAG.map((logicNode) => {
            const NodeIcon = resolveSidebarIcon(logicNode.iconSemanticId)
            const disabledReason = getLogicNodeDisabledReason(logicNode.nodeType)
            const isEnabled = !disabledReason
            return (
              <SidebarItem
                key={logicNode.nodeType}
                label={logicNode.name}
                subtitle={logicNode.description}
                icon={NodeIcon}
                draggable={isEnabled}
                dragData={isEnabled ? logicNode.dragData : undefined}
                iconColor={logicNode.color}
                isPrimary={logicNode.isPrimary}
                disabled={!isEnabled}
                disabledReason={disabledReason || undefined}
              />
            )
          })}
        </Section>

        {/* Filters */}
        <Section
          title={t('sidebarPanel.sections.contextFilters')}
          icon={icons.SectionFiltersIcon}
          expanded={expandedSections.filters}
          onToggle={handleToggleFiltersSection}
          iconColor="icon-category-filter"
        >
          {/* Filters - dynamically grouped */}
          {Object.entries(groupedFilters)
            .sort(([a], [b]) => a.localeCompare(b))
            .map(([category, filterList]) => (
            <div key={category} className="ml-2">
              <div className="text-2xs text-ide-muted uppercase tracking-wider py-1.5 px-3 font-medium">
                {category}
              </div>
              {(filterList as FilterItem[]).map((filter) => (
                <SidebarItem
                  key={filter.filter_id || filter.name}
                  label={filter.name || filter.display_name || ''}
                  icon={icons.FilterItemIcon}
                  iconColor="icon-category-filter"
                  draggable
                  dragData={filterDragDataByKey.get(filter.filter_id || filter.name || '')}
                />
              ))}
            </div>
          ))}
        </Section>
      </div>

      {aiContextMenu && (
        <AIExplorerContextMenu
          contextMenu={aiContextMenu}
          busy={duplicatingAIInstanceId === aiContextMenu.aiInstanceId}
          onClose={closeAIContextMenu}
          onDuplicate={handleDuplicateAIById}
          onEdit={handleEditAIById}
          onExport={handleExportAIById}
          onDelete={handleDeleteAIById}
        />
      )}

      {/* AI Import 파일 Input (숨김) */}
      <input
        ref={importFileInputRef}
        type="file"
        accept=".json,application/json"
        onChange={handleImportAI}
        className="hidden"
      />

      {/* Delete Confirm 모달 */}
      <ConfirmModal {...confirmModalProps} />

      {filesystemCategory && <CategoryFilesystemSettings key={filesystemCategory} category={filesystemCategory} onClose={() => setFilesystemCategory(null)} />}

      {/* Export 옵션 모달 */}

      {exportOptions && createPortal(
        <div className="fixed inset-0 z-modal flex items-center justify-center p-4 animate-fade-in">
          {/* 배경 오버레이 */}
          <div
            className="absolute inset-0 bg-black/60 backdrop-blur-sm"
            onClick={() => setExportOptions(null)}
          />

          {/* 모달 */}
          <div className="relative w-full max-w-sm overflow-hidden bg-ide-bg border border-ide-border/50 rounded-2xl animate-scale-in">
            {/* 상단 그라데이션 악센트 */}
            <div className="absolute inset-x-0 top-0 h-32 bg-gradient-to-b to-transparent pointer-events-none" />

            {/* Close 버튼 */}
            <button
              onClick={() => setExportOptions(null)}
              className="absolute top-4 right-4 p-1.5 rounded-lg z-10 text-ide-muted hover:text-ide-text hover:bg-ide-hover transition-colors"
            >
              <icons.ExportCloseIcon size={18} />
            </button>

            <div className="relative p-6">
              {/* 헤더 */}
              <div className="flex items-center gap-4 mb-6">
                <div className="w-12 h-12 rounded-2xl flex items-center justify-center ring-1 shadow-[0_0_20px_color-mix(in_oklab,var(--accent-primary)_15%,transparent)]">
                  <icons.ExportDownloadIcon size={24} className="text-ide-accent" />
                </div>
                <div>
                  <h3 className="text-lg font-semibold text-ide-text tracking-tight">{t('sidebarPanel.exportModal.title')}</h3>
                  <p className="text-sm text-ide-muted">{exportOptions.aiName}</p>
                </div>
              </div>

              {/* 본문 */}
              <div className="space-y-4 mb-8">
                <label className="flex items-start gap-3 p-3.5 rounded-xl border border-ide-border/50 hover:bg-ide-surface hover:border-ide-border transition-all cursor-pointer group select-none">
                  <div className="relative mt-0.5">
                    <input
                      type="checkbox"
                      checked={exportOptions.includeProfileImage}
                      onChange={(e) => setExportOptions({
                        ...exportOptions,
                        includeProfileImage: e.target.checked
                      })}
                      className="peer sr-only"
                    />
                    <div className="w-4 h-4 rounded border-2 border-ide-border bg-ide-bg transition-colors peer-checked:border-ide-accent peer-checked:bg-ide-accent peer-focus:ring-2 peer-focus:ring-ide-accent/30 group-hover:border-ide-muted">
                      <svg className="w-full h-full text-white scale-0 transition-transform peer-checked:scale-100" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
                        <path d="M3.5 8.5L6.5 11.5L12.5 5.5" />
                      </svg>
                    </div>
                  </div>
                  <div className="flex-1">
                    <div className="text-sm font-medium text-ide-text group-hover:text-ide-accent transition-colors">{t('sidebarPanel.exportModal.includeProfileImage')}</div>
                    <div className="text-xs text-ide-muted mt-1 leading-relaxed">
                      {t('sidebarPanel.exportModal.includeProfileImageDescription')}<br />
                      <span className="opacity-70 group-hover:opacity-100 transition-opacity">{t('sidebarPanel.exportModal.includeProfileImageHint')}</span>
                    </div>
                  </div>
                </label>

                <div className="text-xs rounded-xl p-3 border">
                  <div className="font-medium mb-1.5 flex items-center gap-1.5">
                    <icons.ExportRecommendedIcon size={12} className="text-ide-accent" />
                    <span>{t('sidebarPanel.exportModal.recommendedTitle')}</span>
                  </div>
                  <ul className="ml-5 list-disc space-y-1 opacity-80">
                    <li>{t('sidebarPanel.exportModal.recommendedBackup')} <strong className="font-medium">{t('sidebarPanel.exportModal.recommendedIncludeImages')}</strong></li>
                    <li>{t('sidebarPanel.exportModal.recommendedLlm')} <strong className="font-medium">{t('sidebarPanel.exportModal.recommendedExcludeImages')}</strong></li>
                  </ul>
                </div>
              </div>

              {/* 푸터 */}
              <div className="flex gap-3">
                <button
                  onClick={() => setExportOptions(null)}
                  className="flex-1 py-2.5 rounded-xl font-medium text-sm bg-ide-panel border border-ide-border/50 text-ide-text hover:bg-ide-hover transition-all duration-150"
                >
                  {t('common.cancel')}
                </button>
                <button
                  onClick={executeExport}
                  className="flex-1 py-2.5 rounded-xl font-medium text-sm bg-ide-accent hover:brightness-110 text-white transition-all duration-150 active:scale-[0.98]"
                >
                  {t('sidebarPanel.exportModal.export')}
                </button>
              </div>
            </div>
          </div>
        </div>,
        document.body
      )}
    </div>
  )
}

const MemoizedSidebarBody = memo(SidebarBody)

function Sidebar({ onAIActivate }: SidebarProps) {
  // SideBarViewContainer owns visibility and keeps visited views mounted under
  // its hidden wrapper. Keep the stateful body alive across close/view switches;
  // memoization prevents visibility-only parent updates from rerendering it.
  return <MemoizedSidebarBody onAIActivate={onAIActivate} />
}

export default memo(Sidebar)
