import clsx from 'clsx'
import {
  ChevronDown,
  ChevronRight,
  Folder,
  FolderOpen,
  Maximize2,
  Plug,
  Search,
  Server,
  User,
  Wrench,
  X,
  Zap,
  type LucideIcon,
} from 'lucide-react'
import { useEffect, useMemo, useState, type ChangeEvent, type SyntheticEvent } from 'react'
import type { UTCPToolCategoryTreeNode } from '../../../api/client'
import useStore from '../../../stores/useStore'
import { getThemedToolIconStyle, isThemedToolIconUrl, ThemedToolIcon } from '../../common/ThemedToolIcon'

/** Category config type */
interface CategoryConfig {
  label: string
  icon: LucideIcon
  color: string
  bgColor: string
  borderColor: string
  priority: number
  description: string
  exclusive: boolean
}

/** Tool type */
interface Tool {
  name: string
  display_name?: string
  description?: string
  category?: string
  subcategory?: string
  category_path?: string
  categoryPath?: string
  source?: 'utcp' | 'custom' | 'mcp'
  isMcpTool?: boolean
  isNativeTool?: boolean
  connectorId?: string
  connectorDisplayName?: string
  connectorIconUrl?: string
  tags?: string[]
  icon_url?: string
  metadata?: {
    connector_id?: string
    connector_display_name?: string
    connector_icon_url?: string
    server?: string
    [key: string]: unknown
  }
  tool_provider?: {
    provider_type?: string
    config?: {
      mcpServers?: Record<string, unknown>
      [key: string]: unknown
    }
    [key: string]: unknown
  }
}

/** Subcategory type */
interface Subcategory {
  name: string
  displayName?: string
  iconUrl?: string
  tools: Tool[]
}

/** Category group type */
interface CategoryGroup {
  name: string
  description: string
  exclusive: boolean
  priority: number
  subcategories: Record<string, Subcategory>
  tools: Tool[]
  config: CategoryConfig
  isMcpCategory?: boolean
  isUnknownCategory?: boolean
}

/** Tool category metadata from backend */
interface ToolCategoryMeta {
  display_name?: string
  icon?: string
  description?: string
  exclusive?: boolean
  priority?: number
}

/** Store state slice */
interface StoreState {
  openToolBrowser: (mode: 'browse' | 'select', callback?: (tools: string[]) => void) => void
  initToolSelection: (tools: string[]) => void
  mcpServers?: Array<{ id: string; name?: string; icon_url?: string; [key: string]: unknown }>
  toolCategoryTree?: UTCPToolCategoryTreeNode[]
}

/** Category stats */
interface CategoryStats {
  mcp: number
  custom: number
  native: number
  system: number
}

interface CategoryTreeMeta {
  label: string
  priority: number
}

/**
 * ToolSelector - 도구 다중 Select기 컴포넌트
 *
 * 3가지 주요 카테고리:
 * 1. System Tools (UTCP) - 시스템 제공 도구
 * 2. My Tools - 사용자 커스텀 도구
 * 3. MCP Tools - MCP 서버 연결 도구 (서버별 그룹화)
 *
 * Native Tools - LLM 프로바이더 네이티브 도구 (computer_use 등)
 */

const SYSTEM_CATEGORY_PRIORITY_BASE = 10
const UNKNOWN_CATEGORY_PRIORITY = 9_999

// Source group settings. UTCP category labels/order come from backend category_path/category tree.
const CATEGORY_CONFIG: Record<string, CategoryConfig> = {
  native_tools: {
    label: 'Native Tools',
    icon: Zap,
    color: 'text-yellow-400',
    bgColor: 'bg-yellow-500/10',
    borderColor: 'border-yellow-500/30',
    priority: 0,
    description: 'Native capabilities provided by LLM vendors',
    exclusive: true,
  },
  mcp: {
    label: 'MCP Tools',
    icon: Plug,
    color: 'text-violet-400',
    bgColor: 'bg-violet-500/10',
    borderColor: 'border-violet-500/30',
    priority: 1,
    description: 'Tools connected through MCP servers',
    exclusive: false,
  },
  custom: {
    label: 'My Tools',
    icon: User,
    color: 'text-emerald-400',
    bgColor: 'bg-emerald-500/10',
    borderColor: 'border-emerald-500/30',
    priority: 2,
    description: 'Custom tools created by you',
    exclusive: false,
  },
  other: {
    label: 'Other',
    icon: Folder,
    color: 'text-gray-400',
    bgColor: 'bg-ide-panel/40',
    borderColor: 'border-ide-border/50',
    priority: UNKNOWN_CATEGORY_PRIORITY,
    description: '',
    exclusive: false,
  },
}

function humanizePathSegment(value: string): string {
  const leaf = value.split('/').filter(Boolean).pop() || value
  return leaf
    .replace(/[_-]+/g, ' ')
    .replace(/\b\w/g, (char) => char.toUpperCase())
}

function normalizeCategoryToken(value: unknown): string {
  if (typeof value !== 'string') return ''
  return value.trim().replace(/\\/g, '/').replace(/\/+/g, '/').replace(/^\/|\/$/g, '').toLowerCase()
}

function categoryPathSegments(value: unknown): string[] {
  const normalized = normalizeCategoryToken(value)
  return normalized ? normalized.split('/').filter(Boolean) : []
}

function buildCategoryPath(category: unknown, subcategory: unknown): string {
  let categoryParts = categoryPathSegments(category)
  const subcategoryParts = categoryPathSegments(subcategory)

  if (categoryParts.length === 0) {
    categoryParts = ['other']
  }
  if (subcategoryParts.length === 0) {
    return categoryParts.join('/')
  }

  let overlap = 0
  for (let size = Math.min(categoryParts.length, subcategoryParts.length); size > 0; size -= 1) {
    if (categoryParts.slice(-size).join('/') === subcategoryParts.slice(0, size).join('/')) {
      overlap = size
      break
    }
  }

  return [...categoryParts, ...subcategoryParts.slice(overlap)].join('/')
}

function resolveToolCategoryPath(tool: Tool): string {
  return normalizeCategoryToken(tool.category_path || tool.categoryPath)
    || buildCategoryPath(tool.category, tool.subcategory)
}

function flattenCategoryTree(tree: UTCPToolCategoryTreeNode[]): Map<string, CategoryTreeMeta> {
  const map = new Map<string, CategoryTreeMeta>()
  let priority = 0

  const walk = (nodes: UTCPToolCategoryTreeNode[]) => {
    for (const node of nodes || []) {
      const path = normalizeCategoryToken(node.path || node.id)
      if (!path) continue
      map.set(path, {
        label: node.label || humanizePathSegment(node.name || path),
        priority,
      })
      priority += 1
      walk(node.children || [])
    }
  }

  walk(tree)
  return map
}

function sortToolsByLabel(tools: Tool[]): Tool[] {
  return tools.sort((a, b) => {
    const labelA = (a.display_name || a.name || '').toLowerCase()
    const labelB = (b.display_name || b.name || '').toLowerCase()
    return labelA.localeCompare(labelB)
  })
}

function normalizeMcpServerKey(value: unknown): string {
  if (typeof value !== 'string') return ''
  return value.trim().toLowerCase()
}

function prettyMcpServerName(serverId: string): string {
  const raw = String(serverId || '').trim()
  if (!raw) return 'MCP Server'

  const withoutHash = raw.replace(/([_-])[a-f0-9]{6,}$/i, '')
  const stripped = withoutHash
    .replace(/^mcp[_-]?user[_-]?/i, '')
    .replace(/^user[_-]?mcp[_-]?/i, '')
    .replace(/^mcp[_-]?/i, '')
    .replace(/^user[_-]?/i, '')
    .replace(/^connector[_-]?/i, '')
  const normalized = stripped.replace(/[_-]+/g, ' ').trim()
  if (!normalized) return raw

  return normalized
    .split(/\s+/)
    .filter(Boolean)
    .map((word) => {
      if (word.length <= 3) return word.toUpperCase()
      return word.charAt(0).toUpperCase() + word.slice(1).toLowerCase()
    })
    .join(' ')
}

function sanitizeMcpDisplayName(candidate: string | undefined, serverId: string): string {
  const raw = typeof candidate === 'string' ? candidate.trim() : ''
  if (!raw) return prettyMcpServerName(serverId)
  if (raw.toLowerCase().startsWith('data:image/')) return prettyMcpServerName(serverId)
  return raw
}

/** Component props */
interface ToolSelectorProps {
  value?: string[]
  onChange: (value: string[]) => void
  availableTools?: Tool[]
  categoryTree?: UTCPToolCategoryTreeNode[]
  tool_categories?: Record<string, ToolCategoryMeta>
  variant?: 'default' | 'embedded'
  defaultOpen?: boolean
  listMaxHeightClassName?: string
}

function ToolSelector({
  value = [],
  onChange,
  availableTools = [],
  categoryTree = [],
  tool_categories = {},
  variant = 'default',
  defaultOpen = false,
  listMaxHeightClassName,
}: ToolSelectorProps) {
  const [isOpen, setIsOpen] = useState(defaultOpen)
  const [searchQuery, setSearchQuery] = useState('')
  const [expandedCategories, setExpandedCategories] = useState<Record<string, boolean>>({})
  const isEmbedded = variant === 'embedded'

  // Tool Browser 열기 함수 (Select 모드)
  const openConnectorsModal = useStore((s) => (s as any).openConnectorsModal)
  const initToolSelection = useStore((s) => (s as any).initToolSelection)
  const mcpServers = useStore((s) => ((s as any).mcpServers || [])) as StoreState['mcpServers']
  const storeCategoryTree = useStore((s) => ((s as any).toolCategoryTree || [])) as StoreState['toolCategoryTree']

  const mcpServerIndex = useMemo(() => {
    const map = new Map<string, { id: string; name?: string; icon_url?: string }>()
    for (const server of mcpServers || []) {
      if (!server?.id) continue
      map.set(normalizeMcpServerKey(server.id), {
        id: String(server.id),
        name: typeof server.name === 'string' ? server.name : undefined,
        icon_url: typeof server.icon_url === 'string' ? server.icon_url : undefined,
      })
    }
    return map
  }, [mcpServers])

  // ===== 도구 리스트 준비 =====
  // availableTools에는 UTCP 도구 + MCP 도구 + Native 도구가 Included
  const toolList = useMemo(() => {
    if (!Array.isArray(availableTools)) return []
    return [...new Map(availableTools.map((t) => [t.name, t])).values()]
  }, [availableTools])

  const effectiveCategoryTree = categoryTree.length > 0 ? categoryTree : (storeCategoryTree || [])
  const categoryTreeMeta = useMemo(() => flattenCategoryTree(effectiveCategoryTree), [effectiveCategoryTree])

  const toolNameAliasMap = useMemo(() => {
    const toolNames = new Set(toolList.map(t => t.name))
    const aliasMap = new Map<string, string>()

    for (const tool of toolList) {
      if (!tool?.name) continue
      const metadata = tool.metadata || {}
      const providerConfig = tool.tool_provider?.config || {}
      const aliases = [
        metadata.original_tool_name,
        metadata.original_name,
        providerConfig.target_tool_name,
        providerConfig.tool_name,
      ]
      for (const alias of aliases) {
        if (typeof alias === 'string' && alias.trim() && !toolNames.has(alias.trim())) {
          aliasMap.set(alias.trim(), tool.name)
        }
      }
    }

    return aliasMap
  }, [toolList])

  // 🔄 Select된 도구 필터링: 존재하지 않는 도구는 무시하되 MCP original/target name은 canonical UTCP name으로 수렴
  const selectedTools = useMemo(() => {
    const rawValue = Array.isArray(value) ? value : []
    const toolNames = new Set(toolList.map(t => t.name))
    const seen = new Set<string>()
    const resolved: string[] = []
    for (const toolName of rawValue) {
      const canonicalToolName = toolNameAliasMap.get(toolName) || toolName
      if (!toolNames.has(canonicalToolName) || seen.has(canonicalToolName)) continue
      seen.add(canonicalToolName)
      resolved.push(canonicalToolName)
    }
    return resolved
  }, [value, toolList, toolNameAliasMap])

  // ===== Source + UTCP category_path 도구 그룹화 =====
  const groupedTools = useMemo(() => {
    const groups: Record<string, CategoryGroup> = {}

    // MCP 서버별 그룹화를 위한 임시 Save소
    const mcpServerGroups: Record<string, Subcategory> = {}

    const createSourceGroup = (key: 'native_tools' | 'mcp' | 'custom'): CategoryGroup => {
      const config = CATEGORY_CONFIG[key]
      const meta = tool_categories[key] || {}
      return {
        name: meta.display_name || config.label,
        description: meta.description || config.description,
        exclusive: meta.exclusive ?? config.exclusive,
        priority: config.priority,
        subcategories: {},
        tools: [],
        config,
      }
    }

    const resolveSystemGroup = (categoryPath: string): CategoryGroup => {
      const root = categoryPath.split('/').filter(Boolean)[0] || 'other'
      const groupKey = root || 'other'
      const treeMeta = categoryTreeMeta.get(groupKey)
      const catMeta = tool_categories[groupKey] || {}
      const config = CATEGORY_CONFIG['other']

      if (!groups[groupKey]) {
        const treePriority = treeMeta?.priority ?? UNKNOWN_CATEGORY_PRIORITY
        groups[groupKey] = {
          name: catMeta.display_name || treeMeta?.label || humanizePathSegment(groupKey),
          description: catMeta.description || '',
          exclusive: catMeta.exclusive || false,
          priority: SYSTEM_CATEGORY_PRIORITY_BASE + (catMeta.priority ?? treePriority),
          subcategories: {},
          tools: [],
          config,
          isUnknownCategory: !treeMeta && groupKey !== 'other',
        }
      }

      return groups[groupKey]
    }

    toolList.forEach((tool) => {
      const category = normalizeCategoryToken(tool.category) || 'other'
      const subcategory = normalizeCategoryToken(tool.subcategory) || null
      const isMcp = tool.source === 'mcp' || tool.isMcpTool || category === 'mcp'
      const isNative = tool.isNativeTool || category === 'native_tools'
      const isCustom = tool.source === 'custom' || category === 'custom'

      // Native Tools 처리
      if (isNative) {
        if (!groups['native_tools']) {
          groups['native_tools'] = createSourceGroup('native_tools')
        }
        groups['native_tools'].tools.push(tool)
        return
      }

      // MCP Tools 처리 (서버별 그룹화)
      if (isMcp) {
        const metadata = tool.metadata || {}
        let serverId = tool.connectorId
          || (typeof metadata.connector_id === 'string' ? metadata.connector_id : null)
          || (typeof metadata.server === 'string' ? metadata.server : null)
          || subcategory?.replace('mcp/', '')
          || null

        // Fallback: 도구 이름에서 서버 이름 추출 (mcp_{server}_{tool} 패턴)
        if (!serverId && tool.name) {
          const match = tool.name.match(/^(?:mcp_)?([^_]+)_/)
          if (match) {
            serverId = match[1]
          }
        }

        serverId = serverId || 'unknown-server'
        const indexedServer = mcpServerIndex.get(normalizeMcpServerKey(serverId))
        const resolvedServerId = indexedServer?.id || serverId
        const resolvedDisplayName = sanitizeMcpDisplayName(
          indexedServer?.name ||
          tool.connectorDisplayName ||
          (typeof metadata.connector_display_name === 'string' ? metadata.connector_display_name : undefined),
          resolvedServerId
        )
        const resolvedIconUrl =
          tool.connectorIconUrl ||
          (typeof metadata.connector_icon_url === 'string' ? metadata.connector_icon_url : undefined) ||
          indexedServer?.icon_url ||
          (typeof tool.icon_url === 'string' && (tool.icon_url.startsWith('http') || tool.icon_url.startsWith('/'))
            ? tool.icon_url
            : undefined)

        if (!mcpServerGroups[resolvedServerId]) {
          mcpServerGroups[resolvedServerId] = {
            name: resolvedServerId,
            displayName: resolvedDisplayName || resolvedServerId,
            iconUrl: resolvedIconUrl,
            tools: [],
          }
        } else {
          if (!mcpServerGroups[resolvedServerId].displayName && resolvedDisplayName) {
            mcpServerGroups[resolvedServerId].displayName = resolvedDisplayName
          }
          if (!mcpServerGroups[resolvedServerId].iconUrl && resolvedIconUrl) {
            mcpServerGroups[resolvedServerId].iconUrl = resolvedIconUrl
          }
        }
        mcpServerGroups[resolvedServerId].tools.push({
          ...tool,
          connectorId: resolvedServerId,
          connectorDisplayName: resolvedDisplayName,
          connectorIconUrl: resolvedIconUrl,
          icon_url: tool.icon_url || resolvedIconUrl,
        })
        return
      }

      // My Tools (Custom) 처리
      if (isCustom) {
        if (!groups['custom']) {
          groups['custom'] = createSourceGroup('custom')
        }
        groups['custom'].tools.push(tool)
        return
      }

      // System Tools (UTCP) 처리
      const categoryPath = resolveToolCategoryPath(tool)
      const categoryGroup = resolveSystemGroup(categoryPath)
      const root = categoryPath.split('/').filter(Boolean)[0] || 'other'
      const subcategoryPath = categoryPath.split('/').filter(Boolean).slice(1).join('/')

      if (subcategoryPath) {
        const fullSubcategoryPath = `${root}/${subcategoryPath}`
        if (!categoryGroup.subcategories[fullSubcategoryPath]) {
          const subcategoryMeta = categoryTreeMeta.get(fullSubcategoryPath)
          categoryGroup.subcategories[fullSubcategoryPath] = {
            name: subcategoryMeta?.label || humanizePathSegment(subcategoryPath),
            tools: [],
          }
        }
        categoryGroup.subcategories[fullSubcategoryPath].tools.push(tool)
      } else {
        categoryGroup.tools.push(tool)
      }
    })

    // MCP 서버들을 하나의 MCP 카테고리로 통합
    if (Object.keys(mcpServerGroups).length > 0) {
      groups['mcp'] = {
        ...createSourceGroup('mcp'),
        subcategories: mcpServerGroups,
        isMcpCategory: true,
      }
    }

    Object.values(groups).forEach((group) => {
      group.tools = sortToolsByLabel(group.tools)
      group.subcategories = Object.fromEntries(
        Object.entries(group.subcategories)
          .map(([key, subcategory]) => [key, { ...subcategory, tools: sortToolsByLabel(subcategory.tools) }] as const)
          .sort(([keyA, subA], [keyB, subB]) => {
            const priorityA = categoryTreeMeta.get(keyA)?.priority ?? UNKNOWN_CATEGORY_PRIORITY
            const priorityB = categoryTreeMeta.get(keyB)?.priority ?? UNKNOWN_CATEGORY_PRIORITY
            if (priorityA !== priorityB) return priorityA - priorityB
            return (subA.displayName || subA.name).localeCompare(subB.displayName || subB.name)
          })
      )
    })

    return groups
  }, [toolList, tool_categories, mcpServerIndex, categoryTreeMeta])

  // ===== Search 필터링 =====
  const filteredGroups = useMemo(() => {
    if (!searchQuery.trim()) return groupedTools

    const query = searchQuery.toLowerCase()
    const filtered: Record<string, CategoryGroup> = {}

    Object.entries(groupedTools).forEach(([catKey, category]) => {
      const matchingTools = category.tools.filter(
        (t) =>
          t.name.toLowerCase().includes(query) ||
          (t.display_name || '').toLowerCase().includes(query) ||
          (t.description || '').toLowerCase().includes(query) ||
          (t.tags || []).some((tag) => tag.toLowerCase().includes(query))
      )

      const matchingSubcats: Record<string, Subcategory> = {}
      Object.entries(category.subcategories).forEach(([subKey, subcat]) => {
        const subTools = subcat.tools.filter(
          (t) =>
            t.name.toLowerCase().includes(query) ||
            (t.display_name || '').toLowerCase().includes(query) ||
            (t.description || '').toLowerCase().includes(query) ||
            (t.tags || []).some((tag) => tag.toLowerCase().includes(query))
        )
        if (subTools.length > 0) {
          matchingSubcats[subKey] = { ...subcat, tools: subTools }
        }
      })

      if (matchingTools.length > 0 || Object.keys(matchingSubcats).length > 0) {
        filtered[catKey] = {
          ...category,
          tools: matchingTools,
          subcategories: matchingSubcats,
        }
      }
    })

    return filtered
  }, [groupedTools, searchQuery])

  // ===== 카테고리 통계 =====
  const countCategoryTools = (category: CategoryGroup): number => {
    let count = category.tools.length
    Object.values(category.subcategories).forEach((sub) => {
      count += sub.tools.length
    })
    return count
  }

  const countCategorySelected = (category: CategoryGroup): number => {
    let count = category.tools.filter((t) => selectedTools.includes(t.name)).length
    Object.values(category.subcategories).forEach((sub) => {
      count += sub.tools.filter((t) => selectedTools.includes(t.name)).length
    })
    return count
  }

  // ===== 이벤트 핸들러 =====
  const handleToggleTool = (toolName: string, category?: CategoryGroup) => {
    if (category?.exclusive) {
      if (selectedTools.includes(toolName)) {
        onChange(selectedTools.filter((t) => t !== toolName))
      } else {
        onChange([toolName])
      }
    } else {
      if (selectedTools.includes(toolName)) {
        onChange(selectedTools.filter((t) => t !== toolName))
      } else {
        const exclusiveTools = toolList.filter(t => {
          const category = normalizeCategoryToken(t.category)
          const groupKey = t.isNativeTool || category === 'native_tools'
            ? 'native_tools'
            : t.isMcpTool || t.source === 'mcp' || category === 'mcp'
              ? 'mcp'
              : t.source === 'custom' || category === 'custom'
                ? 'custom'
                : (resolveToolCategoryPath(t).split('/').filter(Boolean)[0] || 'other')
          const cat = groupedTools[groupKey]
          return cat?.exclusive && selectedTools.includes(t.name)
        })

        if (exclusiveTools.length > 0) {
          const filtered = selectedTools.filter(t =>
            !exclusiveTools.some(et => et.name === t)
          )
          onChange([...filtered, toolName])
        } else {
          onChange([...selectedTools, toolName])
        }
      }
    }
  }

  const handleSelectAll = () => {
    onChange(toolList.map((t) => t.name))
  }

  const handleClearAll = () => {
    onChange([])
  }

  const handleSelectCategory = (category: CategoryGroup) => {
    const categoryToolNames = [
      ...category.tools.map((t) => t.name),
      ...Object.values(category.subcategories).flatMap((sub) =>
        sub.tools.map((t) => t.name)
      ),
    ]
    const allSelected = categoryToolNames.every((name) =>
      selectedTools.includes(name)
    )

    if (allSelected) {
      onChange(selectedTools.filter((t) => !categoryToolNames.includes(t)))
    } else {
      if (category.exclusive) {
        onChange(categoryToolNames)
      } else {
        onChange([...new Set([...selectedTools, ...categoryToolNames])])
      }
    }
  }

  const handleSelectSubcategory = (subcat: Subcategory) => {
    const toolNames = subcat.tools.map(t => t.name)
    const allSelected = toolNames.every(name => selectedTools.includes(name))

    if (allSelected) {
      onChange(selectedTools.filter(t => !toolNames.includes(t)))
    } else {
      onChange([...new Set([...selectedTools, ...toolNames])])
    }
  }

  const toggleCategory = (catKey: string) => {
    setExpandedCategories((prev) => ({
      ...prev,
      [catKey]: !prev[catKey],
    }))
  }

  // ===== 카테고리 정렬 (우선순위 기반) =====
  const sortedCategories = useMemo(() => {
    return Object.entries(filteredGroups).sort(([keyA, catA], [keyB, catB]) => {
      const priorityA = catA.priority || 999
      const priorityB = catB.priority || 999
      if (priorityA !== priorityB) {
        return priorityA - priorityB
      }
      return keyA.localeCompare(keyB)
    })
  }, [filteredGroups])

  // 카테고리 타입별 통계
  const categoryStats = useMemo((): CategoryStats => {
    let mcp = 0, custom = 0, native = 0, system = 0
    selectedTools.forEach(toolName => {
      const tool = toolList.find(t => t.name === toolName)
      if (!tool) return
      const category = normalizeCategoryToken(tool.category)
      if (tool.source === 'mcp' || tool.isMcpTool || category === 'mcp') mcp++
      else if (tool.source === 'custom' || category === 'custom') custom++
      else if (tool.isNativeTool || category === 'native_tools') native++
      else system++
    })
    return { mcp, custom, native, system }
  }, [selectedTools, toolList])

  const rootClassName = clsx(
    'rounded-xl border overflow-hidden',
    isEmbedded
      ? 'border-ide-border/60 bg-ide-panel isolate contain-paint'
      : 'border-ide-border/50 bg-gradient-to-b to-ide-bg'
  )
  const headerToggleClassName = clsx(
    'flex-1 flex items-center gap-3 -ml-2 -my-1 pl-2 py-1 rounded-lg transition-all text-left',
    isEmbedded ? '' : ''
  )
  const badgeClassName = clsx(
    'w-8 h-8 rounded-lg flex items-center justify-center',
    selectedTools.length > 0
      ? (isEmbedded ? '' : 'bg-gradient-to-br')
      : ''
  )
  const expandButtonClassName = clsx(
    'w-6 h-6 rounded-md flex items-center justify-center transition-colors',
    isOpen
      ? ''
      : (isEmbedded ? 'bg-ide-control-bg' : '')
  )
  const bodyClassName = clsx(
    'border-t',
    isEmbedded ? 'bg-ide-panel border-ide-border/40' : ''
  )
  const inputClassName = clsx(
    'w-full pl-9 pr-9 py-2 text-xs border rounded-lg focus:outline-none focus:border-ide-accent focus:ring-1 focus:ring-ide-accent/30 text-ide-text transition-all',
    isEmbedded ? 'bg-ide-control-bg border-ide-border/60' : 'border-ide-border/50'
  )
  const actionButtonClassName = clsx(
    'flex-1 flex items-center justify-center gap-1.5 text-xs px-3 py-1.5 border rounded-lg text-ide-text transition-colors',
    isEmbedded ? 'bg-ide-control-bg border-ide-border/60' : 'border-ide-border/50'
  )
  const listClassName = clsx(
    'overflow-y-auto p-2',
    isEmbedded ? 'contain-paint isolate' : undefined,
    listMaxHeightClassName || (isEmbedded ? 'max-h-[220px]' : 'max-h-96')
  )

  return (
    <div className={rootClassName}>
      {/* Header - 개선된 디자인 */}
      <div className="flex items-center justify-between px-4 py-3">
        {/* 클릭 가능 영역 (토글) */}
        <button
          type="button"
          onClick={() => setIsOpen(!isOpen)}
          className={headerToggleClassName}
        >
          {/* 아이콘 */}
          <div className={badgeClassName}>
            <Wrench size={16} className={selectedTools.length > 0 ? 'text-ide-accent' : 'text-ide-muted'} />
          </div>

          {/* Info */}
          <div>
            <div className="text-sm font-medium text-ide-text">
              {selectedTools.length === 0
                ? 'No tools selected'
                : `${selectedTools.length} tools selected`}
            </div>
            {/* 카테고리별 미니 통계 */}
            {selectedTools.length > 0 && (
              <div className="flex items-center gap-2 mt-0.5">
                {categoryStats.native > 0 && (
                  <span className="text-2xs text-yellow-400">⚡ {categoryStats.native}</span>
                )}
                {categoryStats.mcp > 0 && (
                  <span className="text-2xs text-violet-400">🔌 {categoryStats.mcp}</span>
                )}
                {categoryStats.custom > 0 && (
                  <span className="text-2xs text-emerald-400">👤 {categoryStats.custom}</span>
                )}
                {categoryStats.system > 0 && (
                  <span className="text-2xs text-blue-400">📦 {categoryStats.system}</span>
                )}
              </div>
            )}
          </div>
        </button>

        {/* 우측 액션 버튼들 */}
        <div className="flex items-center gap-1.5">
          {/* 크게 보기 버튼 */}
          <button
            type="button"
            onClick={() => {
              initToolSelection(selectedTools)
              openConnectorsModal({
                mode: 'processor_tool_binding',
                callback: (newSelectedTools: string[]) => {
                  onChange(newSelectedTools)
                },
              })
            }}
            className="w-6 h-6 rounded-md flex items-center justify-center transition-colors group"
            title="Open connector tool browser"
          >
            <Maximize2 size={12} className="text-ide-muted group-hover:text-ide-accent transition-colors" />
          </button>

          {/* 확장 토글 버튼 */}
          <button
            type="button"
            onClick={() => setIsOpen(!isOpen)}
            className={expandButtonClassName}
            title={isOpen ? 'Collapse' : 'Expand'}
          >
            {isOpen ? (
              <ChevronDown size={14} className="text-ide-accent" />
            ) : (
              <ChevronRight size={14} className="text-ide-muted" />
            )}
          </button>
        </div>
      </div>

      {isOpen && (
        <div className={bodyClassName}>
          {/* Search & Actions */}
          <div className="p-3 border-b space-y-3">
            {/* Search */}
            <div className="relative">
              <Search
                size={14}
                className="absolute left-3 top-1/2 -translate-y-1/2 text-ide-muted"
              />
              <input
                type="text"
                value={searchQuery}
                onChange={(e: ChangeEvent<HTMLInputElement>) => setSearchQuery(e.target.value)}
                placeholder="Search by tool name, description, or tags..."
                className={inputClassName}
              />
              {searchQuery && (
                <button
                  onClick={() => setSearchQuery('')}
                  className="absolute right-3 top-1/2 -translate-y-1/2 text-ide-muted hover:text-ide-text transition-colors"
                >
                  <X size={14} />
                </button>
              )}
            </div>

            {/* Actions */}
            <div className="flex gap-2">
              <button
                onClick={handleSelectAll}
                className={actionButtonClassName}
              >
                <svg className="w-3 h-3" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
                  <path strokeLinecap="round" strokeLinejoin="round" d="M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z" />
                </svg>
                Select All
              </button>
              <button
                onClick={handleClearAll}
                className={actionButtonClassName}
              >
                <X size={12} />
                Clear All
              </button>
            </div>
          </div>

          {/* Tool Categories */}
          <div className={listClassName}>
            {sortedCategories.length === 0 ? (
              <div className="flex flex-col items-center justify-center py-8 text-ide-muted">
                <Search size={24} className="mb-2 opacity-50" />
                <span className="text-sm">
                  {searchQuery ? 'No search results' : 'No available tools'}
                </span>
                {searchQuery && (
                  <button
                    onClick={() => setSearchQuery('')}
                    className="mt-2 text-xs text-ide-accent hover:underline"
                  >
                    Reset search
                  </button>
                )}
              </div>
            ) : (
              sortedCategories.map(([catKey, category]) => (
                <CategoryGroupComponent
                  key={catKey}
                  catKey={catKey}
                  category={category}
                  expanded={expandedCategories[catKey] ?? searchQuery.length > 0}
                  onToggle={() => toggleCategory(catKey)}
                  selectedTools={selectedTools}
                  onToggleTool={handleToggleTool}
                  onSelectCategory={() => handleSelectCategory(category)}
                  onSelectSubcategory={handleSelectSubcategory}
                  totalCount={countCategoryTools(category)}
                  selectedCount={countCategorySelected(category)}
                />
              ))
            )}
          </div>
        </div>
      )}
    </div>
  )
}

/** CategoryGroup props */
interface CategoryGroupProps {
  catKey: string
  category: CategoryGroup
  expanded: boolean
  onToggle: () => void
  selectedTools: string[]
  onToggleTool: (toolName: string, category?: CategoryGroup) => void
  onSelectCategory: () => void
  onSelectSubcategory: (subcat: Subcategory) => void
  totalCount: number
  selectedCount: number
}

/**
 * CategoryGroup - 카테고리별 도구 그룹 (개선된 디자인)
 */
function CategoryGroupComponent({
  catKey,
  category,
  expanded,
  onToggle,
  selectedTools,
  onToggleTool,
  onSelectCategory,
  onSelectSubcategory,
  totalCount,
  selectedCount,
}: CategoryGroupProps) {
  const allSelected = selectedCount === totalCount && totalCount > 0
  const someSelected = selectedCount > 0 && selectedCount < totalCount

  const config = category.config || CATEGORY_CONFIG[catKey] || CATEGORY_CONFIG['other']
  const IconComponent = config.icon || Folder

  return (
    <div className={clsx(
      'rounded-lg overflow-hidden mb-2 border',
      config.borderColor || 'border-ide-border/50',
      expanded && (config.bgColor || '')
    )}>
      {/* Category Header */}
      <div className={clsx(
        'flex items-center transition-colors',
        expanded ? config.bgColor : ''
      )}>
        <button
          onClick={onToggle}
          className="flex-1 flex items-center gap-2.5 px-3 py-2.5 text-left"
        >
          {/* 아이콘 배지 */}
          <div className={clsx(
            'w-7 h-7 rounded-md flex items-center justify-center',
            config.bgColor || ''
          )}>
            {expanded ? (
              <FolderOpen size={14} className={config.color || 'text-ide-accent'} />
            ) : (
              <IconComponent size={14} className={config.color || 'text-ide-muted'} />
            )}
          </div>

          {/* 카테고리 Info */}
          <div className="flex-1 min-w-0">
            <div className="flex items-center gap-2">
              <span className={clsx('text-xs font-semibold', config.color || 'text-ide-text')}>
                {category.name}
              </span>
              {category.exclusive && (
                <span className="px-1.5 py-0.5 text-2xs bg-yellow-500/20 text-yellow-400 rounded-full">
                  Exclusive
                </span>
              )}
              {category.isMcpCategory && (
                <span className="px-1.5 py-0.5 text-2xs bg-violet-500/20 text-violet-400 rounded-full">
                  {Object.keys(category.subcategories).length} servers
                </span>
              )}
            </div>
            {category.description && (
              <div className="text-2xs text-ide-muted truncate mt-0.5">{category.description}</div>
            )}
          </div>

          {/* 카운터 */}
          <div className={clsx(
            'px-2 py-1 rounded-full text-2xs font-medium',
            selectedCount > 0
              ? `${config.bgColor} ${config.color}`
              : 'text-ide-muted'
          )}>
            {selectedCount}/{totalCount}
          </div>
        </button>

        {/* Select All 버튼 */}
        <button
          onClick={onSelectCategory}
          className={clsx(
            'px-2.5 py-1 mr-2 rounded-md text-2xs font-medium transition-all',
            allSelected
              ? `${config.bgColor} ${config.color} ring-1 ring-current`
              : someSelected
                ? `${config.bgColor} ${config.color} opacity-70`
                : 'bg-ide-panel text-ide-muted hover:bg-ide-border'
          )}
        >
          {allSelected ? 'Clear' : 'All'}
        </button>
      </div>

      {/* Tools List */}
      {expanded && (
        <div className="px-2 pb-2">
          {/* Direct tools in category */}
          {category.tools.length > 0 && (
            <div className="mt-1 space-y-0.5">
              {category.tools.map((tool) => (
                <ToolItem
                  key={tool.name}
                  tool={tool}
                  selected={selectedTools.includes(tool.name)}
                  onToggle={() => onToggleTool(tool.name, category)}
                  config={config}
                />
              ))}
            </div>
          )}

          {/* Subcategories / MCP Servers */}
          {Object.entries(category.subcategories).map(([subKey, subcat]) => (
            <SubcategoryGroupComponent
              key={subKey}
              subcat={subcat}
              selectedTools={selectedTools}
              onToggleTool={(toolName) => onToggleTool(toolName, category)}
              onSelectSubcategory={onSelectSubcategory}
              isMcpServer={category.isMcpCategory}
              parentConfig={config}
            />
          ))}
        </div>
      )}
    </div>
  )
}

/** SubcategoryGroup props */
interface SubcategoryGroupProps {
  subcat: Subcategory
  selectedTools: string[]
  onToggleTool: (toolName: string) => void
  onSelectSubcategory: (subcat: Subcategory) => void
  isMcpServer?: boolean
  parentConfig: CategoryConfig
}

/**
 * SubcategoryGroup - 서브카테고리 그룹 (MCP 서버 디렉토리 지원)
 */
function SubcategoryGroupComponent({ subcat, selectedTools, onToggleTool, onSelectSubcategory, isMcpServer = false, parentConfig }: SubcategoryGroupProps) {
  const [expanded, setExpanded] = useState(false)
  const [iconError, setIconError] = useState(false)
  useEffect(() => {
    setIconError(false)
  }, [subcat.iconUrl])

  const selectedCount = subcat.tools.filter((t) =>
    selectedTools.includes(t.name)
  ).length
  const allSelected = selectedCount === subcat.tools.length && subcat.tools.length > 0

  return (
    <div className={clsx(
      'mt-1 rounded-md overflow-hidden',
      isMcpServer ? 'border border-violet-500/20' : 'ml-2'
    )}>
      <div
        onClick={() => setExpanded(!expanded)}
        className={clsx(
          'flex items-center gap-2 px-2.5 py-2 w-full text-left transition-colors cursor-pointer',
          isMcpServer
            ? expanded
              ? 'bg-violet-500/10'
              : 'hover:bg-violet-500/5'
            : 'rounded'
        )}
      >
        {/* 아이콘 */}
        {isMcpServer ? (
          subcat.iconUrl && !iconError ? (
            <img
              src={subcat.iconUrl}
              alt={subcat.displayName || subcat.name}
              className="w-4 h-4 rounded object-cover"
              onError={() => setIconError(true)}
            />
          ) : (
            <Server size={14} className={expanded ? 'text-violet-400' : 'text-violet-400/60'} />
          )
        ) : expanded ? (
          <ChevronDown size={12} className="text-ide-muted" />
        ) : (
          <ChevronRight size={12} className="text-ide-muted" />
        )}

        {/* 서버/서브카테고리 이름 */}
        <div className="flex-1 min-w-0">
          <span className={clsx(
            'text-xs font-medium flex-1',
            isMcpServer ? 'text-violet-300' : 'text-ide-muted'
          )}>
            {subcat.displayName || subcat.name}
          </span>
        </div>

        {/* 카운터 */}
        <span className={clsx(
          'px-1.5 py-0.5 rounded text-2xs',
          selectedCount > 0
            ? isMcpServer
              ? 'bg-violet-500/20 text-violet-400'
              : `${parentConfig?.bgColor} ${parentConfig?.color}`
            : 'text-ide-muted'
        )}>
          {selectedCount}/{subcat.tools.length}
        </span>

        {/* MCP 서버 Select All/Clear 버튼 */}
        {isMcpServer && onSelectSubcategory && (
          <button
            onClick={(e) => {
              e.stopPropagation()
              onSelectSubcategory(subcat)
            }}
            className={clsx(
              'px-1.5 py-0.5 rounded text-2xs transition-colors',
              allSelected
                ? 'bg-violet-500/30 text-violet-300'
                : 'text-ide-muted hover:bg-ide-panel'
            )}
          >
            {allSelected ? 'Clear' : 'All'}
          </button>
        )}
      </div>

      {expanded && (
        <div className={clsx(
          'py-1 space-y-0.5',
          isMcpServer ? 'px-2' : 'pl-4 pr-2'
        )}>
          {subcat.tools.map((tool) => (
            <ToolItem
              key={tool.name}
              tool={tool}
              selected={selectedTools.includes(tool.name)}
              onToggle={() => onToggleTool(tool.name)}
              config={parentConfig}
              isMcpTool={isMcpServer}
            />
          ))}
        </div>
      )}
    </div>
  )
}

/** ToolIcon props */
interface ToolIconProps {
  iconUrl?: string
  isMcpTool?: boolean
}

/**
 * Tool Icon - URL 또는 이모지 처리 (개선된 버전)
 */
function ToolIcon({ iconUrl, isMcpTool = false }: ToolIconProps) {
  const rawIcon = typeof iconUrl === 'string' ? iconUrl.trim() : ''
  const isUrl = Boolean(
    rawIcon &&
    (
      rawIcon.startsWith('http') ||
      rawIcon.startsWith('/') ||
      rawIcon.startsWith('data:image/')
    )
  )

  if (isUrl) {
    const isThemedIcon = isThemedToolIconUrl(rawIcon)
    return (
      <div className={clsx(
        'w-6 h-6 rounded flex items-center justify-center flex-shrink-0',
        isMcpTool ? 'bg-violet-500/10 text-violet-300' : 'text-ide-text'
      )}>
        {isThemedIcon ? (
          <ThemedToolIcon iconUrl={rawIcon} className="w-4 h-4" style={getThemedToolIconStyle(rawIcon)} />
        ) : (
          <img
            src={rawIcon}
            alt="tool icon"
            className="w-4 h-4 object-contain"
            onError={(e: SyntheticEvent<HTMLImageElement>) => {
              e.currentTarget.style.display = 'none'
            }}
          />
        )}
      </div>
    )
  }

  const isEmoji = Boolean(rawIcon && /\p{Emoji}/u.test(rawIcon) && rawIcon.length <= 4)
  const displayIcon = isEmoji ? rawIcon : '🔧'

  return (
    <div className={clsx(
      'w-6 h-6 rounded flex items-center justify-center flex-shrink-0',
      isMcpTool ? 'bg-violet-500/10' : ''
    )}>
      <span className="text-sm">
        {isMcpTool
          ? (displayIcon && displayIcon !== '🔧' ? displayIcon : '🔌')
          : displayIcon}
      </span>
    </div>
  )
}

/** ToolItem props */
interface ToolItemProps {
  tool: Tool
  selected: boolean
  onToggle: () => void
  config: CategoryConfig
  isMcpTool?: boolean
}

/**
 * ToolItem - 개별 도구 아이템 (개선된 디자인)
 */
function ToolItem({ tool, selected, onToggle, config, isMcpTool = false }: ToolItemProps) {
  return (
    <div
      onClick={onToggle}
      className={clsx(
        'flex items-center gap-2.5 px-2.5 py-2 rounded-md cursor-pointer group overflow-hidden transition-all',
        selected
          ? isMcpTool
            ? 'bg-violet-500/15 ring-1 ring-violet-500/30'
            : config
              ? `${config.bgColor} ring-1 ${config.borderColor}`
              : 'ring-1 ring-ide-accent/30'
          : ''
      )}
    >
      {/* Custom Checkbox */}
      <div
        className={clsx(
          'w-4 h-4 rounded flex items-center justify-center flex-shrink-0 transition-colors',
          selected
            ? isMcpTool
              ? 'bg-violet-500 text-white'
              : config
                ? `bg-gradient-to-br ${config.color.replace('text-', 'from-')} to-ide-bg`
                : 'bg-ide-accent text-white'
            : 'border border-ide-border bg-ide-bg'
        )}
      >
        {selected && (
          <svg className="w-3 h-3" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={3}>
            <path strokeLinecap="round" strokeLinejoin="round" d="M5 13l4 4L19 7" />
          </svg>
        )}
      </div>

      {/* Tool Icon */}
      <ToolIcon iconUrl={tool.icon_url} isMcpTool={isMcpTool} />

      {/* Tool Info */}
      <div className="flex-1 min-w-0">
        <div className={clsx(
          'text-xs font-medium truncate',
          selected
            ? isMcpTool
              ? 'text-violet-300'
              : config?.color || 'text-ide-text'
            : 'text-ide-text'
        )}>
          {tool.display_name || tool.name}
        </div>
        {tool.description && (
          <div className="text-2xs text-ide-muted truncate mt-0.5 opacity-80">
            {tool.description}
          </div>
        )}
      </div>

      {/* MCP 뱃지 */}
      {isMcpTool && (
        <span className="px-1 py-0.5 text-2xs bg-violet-500/20 text-violet-400 rounded">
          MCP
        </span>
      )}
    </div>
  )
}

export default ToolSelector
