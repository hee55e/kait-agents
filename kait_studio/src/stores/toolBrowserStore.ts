/**
 * Tool Browser Store - 도구 브라우저 데이터 및 필터 상태 관리
 *
 * 역할:
 * - 통합 도구 목록 관리 (UTCP + User + MCP)
 * - 필터/Search 상태
 * - Select 모드 상태
 *
 * UI 열림/닫힘 상태는 uiStore에서 관리
 */
import type { StateCreator } from 'zustand'
import type { MCPStore } from './mcpStore'
import {
  apiClient,
  type ToolSlotConfigMap,
  type UTCPToolCategoryTreeNode,
  type UserToolTemplate,
} from '../api/client'
import { loadToolDiscoveryCached } from '../resources/toolDiscoveryResource'
import { safeErrorType } from '../utils/safeErrorType'

// ============================================
// Types
// ============================================

export interface ToolProvider {
  provider_type?: string
  config?: {
    mcpServers?: Record<string, unknown>
    [key: string]: unknown
  }
  [key: string]: unknown
}

export interface ToolMetadata {
  connector_id?: string
  connector_display_name?: string
  connector_icon_url?: string
  server?: string
  source?: string
  [key: string]: unknown
}

export interface SchemaProperty {
  type?: string
  description?: string
  default?: unknown
  enum?: string[]
  [key: string]: unknown
}

export interface SchemaObject {
  properties?: Record<string, SchemaProperty>
  required?: string[]
  [key: string]: unknown
}

export interface BrowserTool {
  name: string
  display_name?: string
  description?: string
  category?: string
  subcategory?: string
  category_path?: string
  categoryPath?: string
  source: 'utcp' | 'custom' | 'mcp'
  connectorId: string | null
  connectorDisplayName?: string
  connectorIconUrl?: string
  displayName: string
  tool_provider?: ToolProvider
  metadata?: ToolMetadata
  slot_config?: ToolSlotConfigMap

  // Explicit schema fields for type safety
  inputs?: SchemaObject
  outputs?: SchemaObject
  definition?: {
    inputs?: SchemaObject
    parameters?: SchemaObject
    input_schema?: SchemaObject
    [key: string]: unknown
  }
  tags?: string[]
  tool_id?: string
  icon_url?: string

  [key: string]: unknown
}

export interface ToolCategory {
  id: string
  label: string
  count: number
  priority: number
  parentId?: string
  depth?: number
  iconUrl?: string
}

export type ToolSource = 'all' | 'utcp' | 'custom' | 'mcp'

export type ToolViewMode = 'grid' | 'list'

export interface ToolBrowserState {
  allTools: BrowserTool[]
  toolCategoryTree: UTCPToolCategoryTreeNode[]
  toolCategories: ToolCategory[]
  toolTemplates: UserToolTemplate[]
  toolsLoading: boolean
  toolsError: string | null
  toolsLastLoaded: number | null
  toolTemplatesLoading: boolean
  toolTemplatesError: string | null
  toolTemplatesLastLoaded: number | null
  toolSearchQuery: string
  selectedToolCategory: string
  selectedToolSource: ToolSource
  toolViewMode: ToolViewMode
  focusedToolName: string | null
  pendingToolSelection: string[]
  selectedToolTemplateId: string | null
}

export interface ToolBrowserActions {
  loadAllTools: (force?: boolean) => Promise<BrowserTool[]>
  loadToolTemplates: (force?: boolean) => Promise<UserToolTemplate[]>
  getFilteredTools: () => BrowserTool[]
  getToolByName: (toolName: string) => BrowserTool | null
  setToolSearchQuery: (q: string) => void
  setToolCategory: (cat: string) => void
  setToolSource: (src: ToolSource) => void
  setToolViewMode: (mode: ToolViewMode) => void
  setFocusedTool: (name: string | null) => void
  setSelectedToolTemplate: (templateId: string | null) => void
  createToolTemplate: (payload: {
    name: string
    category?: string
    description?: string
    toolNames: string[]
  }) => Promise<UserToolTemplate>
  updateToolTemplate: (templateId: string, payload: {
    name?: string
    category?: string
    description?: string
    toolNames?: string[]
  }) => Promise<UserToolTemplate>
  deleteToolTemplate: (templateId: string) => Promise<void>
  applyToolTemplate: (templateId: string) => Promise<{ resolved: string[]; missing: string[] }>
  resetToolFilters: () => void
  initToolSelection: (initialTools?: string[]) => void
  toggleToolSelection: (toolName: string) => void
  selectMultipleTools: (toolNames: string[]) => void
  deselectMultipleTools: (toolNames: string[]) => void
  replaceToolSelection: (toolNames: string[]) => void
  clearToolSelection: () => void
  invalidateToolCache: () => void
}

export type ToolBrowserStore = ToolBrowserState & ToolBrowserActions

// Extended store type for accessing mcpServers from MCP store
type ExtendedStore = ToolBrowserStore & Partial<Pick<MCPStore, 'mcpServers'>>

// ============================================
// Constants
// ============================================

// Source-only labels. UTCP category labels/order must come from backend category tree.
const SOURCE_CATEGORY_LABELS: Record<string, string> = {
  mcp: 'MCP Tools',
  custom: 'My Tools',
}

const SYNTHETIC_CATEGORY_PRIORITY_BASE = 10_000

// ============================================
// Helper Functions
// ============================================

/**
 * MCP 도구에서 connector ID 추출
 */
function extractConnectorId(tool: Record<string, unknown>): string | null {
  const toolProvider = tool.tool_provider as ToolProvider | undefined
  const mcpServers = toolProvider?.config?.mcpServers
  if (mcpServers && typeof mcpServers === 'object') {
    const serverNames = Object.keys(mcpServers)
    if (serverNames.length > 0) return serverNames[0]
  }

  const name = tool.name as string | undefined
  if (name) {
    const match = name.match(/^(?:mcp_)?([^_]+)_/)
    if (match) return match[1]
  }

  return null
}

/**
 * 도구 이름을 표시용 이름으로 변환
 */
function formatDisplayName(name: string): string {
  return name
    .replace(/^mcp_[^_]+_/, '')
    .replace(/_/g, ' ')
    .replace(/\b\w/g, c => c.toUpperCase())
}

/**
 * 카테고리 ID를 레이블로 변환
 */
function formatCategoryLabel(id: string): string {
  const normalized = normalizeCategoryToken(id)
  const leaf = normalized.split('/').pop() || normalized || id
  return SOURCE_CATEGORY_LABELS[normalized] || leaf.replace(/_/g, ' ').replace(/-/g, ' ').replace(/\b\w/g, c => c.toUpperCase())
}

function formatMcpServerLabel(serverId: string): string {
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

function isLikelyMachineMcpLabel(label: string, connectorId: string): boolean {
  const raw = String(label || '').trim()
  if (!raw) return true
  if (raw.toLowerCase().startsWith('data:image/')) return true

  const rawLower = raw.toLowerCase()
  const idLower = String(connectorId || '').trim().toLowerCase()
  if (rawLower === idLower) return true

  const rawCollapsed = rawLower.replace(/[\s_-]+/g, '')
  const idCollapsed = idLower.replace(/[\s_-]+/g, '')
  if (rawCollapsed && rawCollapsed === idCollapsed) return true

  if (!raw.includes(' ')) {
    if (/^(mcp|user|connector)[_-]/i.test(raw)) return true
    if (/_+[a-f0-9]{6,}$/i.test(raw)) return true
  }

  return false
}

function resolveMcpDisplayLabel(candidate: string | undefined, connectorId: string): string {
  const fallback = formatMcpServerLabel(connectorId)
  const raw = typeof candidate === 'string' ? candidate.trim() : ''
  if (!raw) return fallback
  if (raw.toLowerCase().startsWith('data:image/')) return fallback

  if (isLikelyMachineMcpLabel(raw, connectorId)) {
    const parsed = formatMcpServerLabel(raw)
    if (parsed && parsed !== raw) return parsed
    return fallback
  }

  return raw
}

function normalizeCategoryToken(value: unknown): string {
  if (typeof value !== 'string') return ''
  return value.trim().replace(/\\/g, '/').replace(/^\/+|\/+$/g, '')
}

function normalizeMcpServerKey(value: unknown): string {
  if (typeof value !== 'string') return ''
  return value.trim().toLowerCase()
}

function readOptionalString(record: Record<string, unknown>, key: string): string | undefined {
  const value = record[key]
  return typeof value === 'string' && value.trim() ? value.trim() : undefined
}

function categoryPathSegments(value: unknown): string[] {
  const normalized = normalizeCategoryToken(value)
  return normalized ? normalized.split('/').filter(Boolean) : []
}

function mergeCategorySegments(category: unknown, subcategory: unknown, fallback = 'other'): string[] {
  let categoryParts = categoryPathSegments(category)
  const subcategoryParts = categoryPathSegments(subcategory)

  if (categoryParts.length === 0) categoryParts = [fallback]
  if (subcategoryParts.length === 0) return categoryParts

  let overlap = 0
  const maxOverlap = Math.min(categoryParts.length, subcategoryParts.length)
  for (let size = maxOverlap; size > 0; size -= 1) {
    const categoryTail = categoryParts.slice(categoryParts.length - size)
    const subcategoryHead = subcategoryParts.slice(0, size)
    if (categoryTail.join('/') === subcategoryHead.join('/')) {
      overlap = size
      break
    }
  }

  return [...categoryParts, ...subcategoryParts.slice(overlap)]
}

function buildCategoryPath(category: unknown, subcategory: unknown, fallback = 'other'): string {
  return mergeCategorySegments(category, subcategory, fallback).join('/')
}

function parentPath(path: string): string | null {
  const clean = normalizeCategoryToken(path)
  if (!clean || !clean.includes('/')) return null
  return clean.slice(0, clean.lastIndexOf('/')) || null
}

type MCPServerMeta = {
  id: string
  name?: string
  icon_url?: string
}

function buildMcpServerIndex(mcpServers: MCPStore['mcpServers']): Map<string, MCPServerMeta> {
  const index = new Map<string, MCPServerMeta>()
  for (const server of mcpServers || []) {
    const id = normalizeCategoryToken(server.id)
    if (!id) continue
    const key = normalizeMcpServerKey(id)
    index.set(key, {
      id,
      name: typeof server.name === 'string' ? server.name.trim() : undefined,
      icon_url: typeof server.icon_url === 'string' ? server.icon_url.trim() : undefined,
    })
  }
  return index
}

function resolveMcpConnectorMeta(
  rawTool: Record<string, unknown>,
  mcpServerIndex: Map<string, MCPServerMeta>,
): { connectorId: string | null; connectorDisplayName?: string; connectorIconUrl?: string } {
  const metadata = rawTool.metadata as ToolMetadata | undefined
  const directConnectorId = normalizeCategoryToken(readOptionalString(rawTool, 'connectorId'))
  const metadataConnectorId = normalizeCategoryToken(metadata?.connector_id)
  const metadataServer = normalizeCategoryToken(metadata?.server)
  const fallbackConnectorId = extractConnectorId(rawTool)
  const connectorId = directConnectorId || metadataConnectorId || metadataServer || fallbackConnectorId
  if (!connectorId) {
    return { connectorId: null }
  }

  const indexed = mcpServerIndex.get(normalizeMcpServerKey(connectorId))
  const canonicalConnectorId = indexed?.id || connectorId
  const connectorDisplayNameRaw =
    readOptionalString(rawTool, 'connectorDisplayName')
    || (typeof metadata?.connector_display_name === 'string' ? metadata.connector_display_name.trim() : undefined)
    || (typeof indexed?.name === 'string' ? indexed.name.trim() : undefined)
  const connectorDisplayName = resolveMcpDisplayLabel(connectorDisplayNameRaw, canonicalConnectorId)

  const connectorIconUrl =
    readOptionalString(rawTool, 'connectorIconUrl')
    || (typeof metadata?.connector_icon_url === 'string' ? metadata.connector_icon_url.trim() : undefined)
    || (typeof indexed?.icon_url === 'string' ? indexed.icon_url.trim() : undefined)
    || undefined

  return {
    connectorId: canonicalConnectorId,
    connectorDisplayName,
    connectorIconUrl,
  }
}

/**
 * 도구 데이터 정규화
 */
function normalizeTools(
  utcpTools: Array<Record<string, unknown>>,
  userTools: Array<Record<string, unknown>>,
  mcpServers: MCPStore['mcpServers']
): BrowserTool[] {
  const normalized: BrowserTool[] = []
  const seenNames = new Set<string>()
  const mcpServerIndex = buildMcpServerIndex(mcpServers)

  // UTCP 도구
  for (const tool of utcpTools) {
    const name = tool.name as string
    if (seenNames.has(name)) continue
    seenNames.add(name)

    const toolProvider = tool.tool_provider as ToolProvider | undefined
    const metadata = tool.metadata as ToolMetadata | undefined

    const isMcp = tool.category === 'mcp' ||
      toolProvider?.provider_type === 'mcp' ||
      metadata?.source === 'mcp' ||
      metadata?.source === 'connector'
    const mcpMeta = isMcp ? resolveMcpConnectorMeta(tool, mcpServerIndex) : { connectorId: null }

    const category = isMcp ? 'mcp' : (normalizeCategoryToken(tool.category) || 'other')
    const subcategory = normalizeCategoryToken(tool.subcategory) || undefined
    const categoryPath = isMcp
      ? 'mcp'
      : (normalizeCategoryToken(tool.category_path) || buildCategoryPath(category, subcategory))

    normalized.push({
      ...tool,
      name,
      category,
      subcategory,
      categoryPath,
      source: isMcp ? 'mcp' : 'utcp',
      connectorId: mcpMeta.connectorId || null,
      connectorDisplayName: mcpMeta.connectorDisplayName,
      connectorIconUrl: mcpMeta.connectorIconUrl,
      icon_url: (typeof tool.icon_url === 'string' && tool.icon_url.trim()) || mcpMeta.connectorIconUrl,
      displayName: (tool.display_name as string) || formatDisplayName(name),
    } as BrowserTool)
  }

  // User 도구
  for (const tool of userTools) {
    const name = tool.name as string
    if (seenNames.has(name)) continue
    seenNames.add(name)

    const definition = (tool.definition && typeof tool.definition === 'object')
      ? (tool.definition as Record<string, unknown>)
      : {}
    const toolProvider = (tool.tool_provider as ToolProvider | undefined)
      || (definition.tool_provider as ToolProvider | undefined)
    const metadata = (tool.metadata as ToolMetadata | undefined)
      || (definition.metadata as ToolMetadata | undefined)
    const rawCategory = normalizeCategoryToken(tool.category) || normalizeCategoryToken(definition.category)
    const rawSubcategory = normalizeCategoryToken(tool.subcategory) || normalizeCategoryToken(definition.subcategory)
    const looksLikeMcpCategory = rawCategory.startsWith('mcp_') || rawCategory.startsWith('mcp/')
    const isMcp = rawCategory === 'mcp' ||
      toolProvider?.provider_type === 'mcp' ||
      metadata?.source === 'mcp' ||
      metadata?.source === 'connector' ||
      looksLikeMcpCategory
    const mcpMeta = isMcp
      ? resolveMcpConnectorMeta(
        {
          ...definition,
          ...tool,
          tool_provider: toolProvider,
          metadata,
        },
        mcpServerIndex,
      )
      : { connectorId: null }

    const category = isMcp ? 'mcp' : (rawCategory || 'custom')
    const subcategory = rawSubcategory || undefined
    const explicitCategoryPath = normalizeCategoryToken(tool.category_path) || normalizeCategoryToken(definition.category_path)
    const categoryPath = isMcp
      ? 'mcp'
      : (explicitCategoryPath || buildCategoryPath(category, subcategory, 'custom'))
    const explicitIcon = (
      (typeof tool.icon_url === 'string' && tool.icon_url.trim())
      || (typeof (definition.icon_url as string | undefined) === 'string' && String(definition.icon_url).trim())
    ) as string | undefined
    const displayName = (
      (typeof tool.display_name === 'string' && tool.display_name.trim())
      || (typeof definition.display_name === 'string' && definition.display_name.trim())
      || formatDisplayName(name)
    ) as string

    normalized.push({
      ...definition,
      ...tool,
      name,
      source: isMcp ? 'mcp' : 'custom',
      category,
      subcategory,
      categoryPath,
      connectorId: mcpMeta.connectorId || null,
      connectorDisplayName: mcpMeta.connectorDisplayName,
      connectorIconUrl: mcpMeta.connectorIconUrl,
      tool_provider: toolProvider,
      metadata,
      icon_url: explicitIcon || mcpMeta.connectorIconUrl,
      displayName,
    } as BrowserTool)
  }

  return normalized
}

/**
 * 카테고리 트리를 평탄화하여 ToolCategory 목록 Create
 */
function flattenCategoryTree(tree: UTCPToolCategoryTreeNode[]): ToolCategory[] {
  const categories: ToolCategory[] = []

  const walk = (nodes: UTCPToolCategoryTreeNode[]) => {
    for (const node of nodes || []) {
      const path = normalizeCategoryToken(node.path || node.id)
      if (!path) continue
      const parentId = normalizeCategoryToken(node.parent_path) || parentPath(path) || undefined
      const priority = categories.length
      const iconCandidate = typeof node.icon_url === 'string' ? node.icon_url.trim() : ''
      const iconUrl = iconCandidate && (iconCandidate.startsWith('http') || iconCandidate.startsWith('/'))
        ? iconCandidate
        : undefined
      categories.push({
        id: path,
        label: node.label || formatCategoryLabel(node.name || path),
        count: typeof node.total_count === 'number' ? node.total_count : 0,
        priority,
        parentId,
        depth: node.depth || 0,
        iconUrl,
      })
      walk(node.children || [])
    }
  }

  walk(tree)
  return categories
}

function countToolsByCategoryPath(tools: BrowserTool[]): Record<string, number> {
  const counts: Record<string, number> = { all: tools.length }

  for (const tool of tools) {
    if (tool.source === 'mcp' && tool.connectorId) {
      counts.mcp = (counts.mcp || 0) + 1
      const mcpKey = `mcp:${tool.connectorId}`
      counts[mcpKey] = (counts[mcpKey] || 0) + 1
      continue
    }

    if (tool.source === 'custom') {
      counts.custom = (counts.custom || 0) + 1
      const rawPath = normalizeCategoryToken(tool.categoryPath || tool.category) || 'other'
      let customPath = rawPath
      if (customPath === 'custom') customPath = ''
      if (customPath.startsWith('custom/')) {
        customPath = customPath.slice('custom/'.length)
      }
      if (customPath) {
        const parts = customPath.split('/').filter(Boolean)
        for (let i = 1; i <= parts.length; i += 1) {
          const key = `custom/${parts.slice(0, i).join('/')}`
          counts[key] = (counts[key] || 0) + 1
        }
      }
      continue
    }

    const rawPath = normalizeCategoryToken(tool.categoryPath || tool.category) || 'other'
    const parts = rawPath.split('/').filter(Boolean)
    for (let i = 1; i <= parts.length; i += 1) {
      const key = parts.slice(0, i).join('/')
      counts[key] = (counts[key] || 0) + 1
    }
  }

  return counts
}

function mergeCategories(
  tree: UTCPToolCategoryTreeNode[],
  tools: BrowserTool[],
): ToolCategory[] {
  const counts = countToolsByCategoryPath(tools)
  const base = flattenCategoryTree(tree)
  const map = new Map<string, ToolCategory>()
  const mcpServerMeta = new Map<string, { label?: string; iconUrl?: string }>()

  for (const tool of tools) {
    if (tool.source !== 'mcp' || !tool.connectorId) continue
    const existing = mcpServerMeta.get(tool.connectorId) || {}
    const iconCandidate = existing.iconUrl || tool.connectorIconUrl || tool.icon_url
    const normalizedIcon = (
      typeof iconCandidate === 'string' &&
      (iconCandidate.startsWith('http') || iconCandidate.startsWith('/'))
    ) ? iconCandidate : undefined
    mcpServerMeta.set(tool.connectorId, {
      label: existing.label || resolveMcpDisplayLabel(tool.connectorDisplayName, tool.connectorId),
      iconUrl: normalizedIcon,
    })
  }

  // 1) Tree 기반 카테고리 반영 (count는 실제 로드된 tools 기준으로 보정)
  for (const category of base) {
    map.set(category.id, {
      ...category,
      count: counts[category.id] ?? category.count ?? 0,
    })
  }

  // 2) 트리에 없지만 실제 데이터에 존재하는 루트/Path Add (custom, mcp, 동적 카테고리 대응)
  for (const [id, count] of Object.entries(counts)) {
    if (id === 'all') continue
    if (!map.has(id)) {
      map.set(id, {
        id,
        label: formatCategoryLabel(id),
        count,
        priority: SYNTHETIC_CATEGORY_PRIORITY_BASE + map.size,
        parentId: parentPath(id) || undefined,
        depth: id.split('/').length - 1,
      })
    }
  }

  // 3) MCP 서버 하위 카테고리 동적 Add
  const mcpServerIds = new Set(
    tools
      .filter((tool) => tool.source === 'mcp' && !!tool.connectorId)
      .map((tool) => tool.connectorId as string)
  )
  if (mcpServerIds.size > 0 && !map.has('mcp')) {
    map.set('mcp', {
      id: 'mcp',
      label: formatCategoryLabel('mcp'),
      count: counts.mcp || 0,
      priority: SYNTHETIC_CATEGORY_PRIORITY_BASE + map.size,
      depth: 0,
    })
  }
  for (const serverId of mcpServerIds) {
    const id = `mcp:${serverId}`
    const serverMeta = mcpServerMeta.get(serverId)
    map.set(id, {
      id,
      label: serverMeta?.label || resolveMcpDisplayLabel(undefined, serverId),
      count: counts[id] || 0,
      priority: SYNTHETIC_CATEGORY_PRIORITY_BASE + map.size,
      parentId: 'mcp',
      depth: 1,
      iconUrl: serverMeta?.iconUrl,
    })
  }

  // 4) 정렬
  return Array.from(map.values()).sort((a, b) => {
    if (a.depth !== b.depth) return (a.depth || 0) - (b.depth || 0)
    if (a.priority !== b.priority) return a.priority - b.priority
    return a.label.localeCompare(b.label)
  })
}

function dedupeToolNames(toolNames: string[]): string[] {
  const normalized: string[] = []
  const seen = new Set<string>()

  for (const rawName of toolNames || []) {
    const name = String(rawName || '').trim()
    if (!name || seen.has(name)) continue
    seen.add(name)
    normalized.push(name)
  }

  return normalized
}

// ============================================
// Slice Creator
// ============================================

export const createToolBrowserSlice: StateCreator<ExtendedStore, [], [], ToolBrowserStore> = (set, get) => {
  let latestToolsLoadRequestId = 0

  return ({
  // === 데이터 ===
  allTools: [],
  toolCategoryTree: [],
  toolCategories: [],
  toolTemplates: [],

  // === 로딩 상태 ===
  toolsLoading: false,
  toolsError: null,
  toolsLastLoaded: null,
  toolTemplatesLoading: false,
  toolTemplatesError: null,
  toolTemplatesLastLoaded: null,

  // === 필터/Search 상태 ===
  toolSearchQuery: '',
  selectedToolCategory: 'all',
  selectedToolSource: 'all',
  toolViewMode: 'grid',

  // === 상세 패널 상태 ===
  focusedToolName: null,

  // === Select 모드 상태 ===
  pendingToolSelection: [],
  selectedToolTemplateId: null,

  // === 액션 ===

  /**
   * 모든 도구 로드 (UTCP + User + MCP)
   */
  loadAllTools: async (force = false) => {
    const lastLoaded = get().toolsLastLoaded
    const cachedTools = get().allTools || []
    const hasLegacyMcpCategory = cachedTools.some((tool) => {
      const category = normalizeCategoryToken(tool.category)
      return tool.source !== 'mcp' && (category.startsWith('mcp_') || category.startsWith('mcp/'))
    })
    if (!force && !hasLegacyMcpCategory && lastLoaded && Date.now() - lastLoaded < 5 * 60 * 1000) {
      // 캐시 사용 시에도 최신 라벨 정규화 로직을 반영하기 위해 카테고리를 재계산
      const currentTools = cachedTools
      const categories = mergeCategories(get().toolCategoryTree || [], currentTools)
      set({ toolCategories: categories })
      return currentTools
    }

    const requestId = ++latestToolsLoadRequestId
    set({ toolsLoading: true, toolsError: null })
    try {
      const { utcpTools, userTools, categoryTree } = await loadToolDiscoveryCached({ force })

      const mcpServers = get().mcpServers || []

      const normalized = normalizeTools(utcpTools, userTools, mcpServers)
      const categories = mergeCategories(categoryTree, normalized)

      if (requestId === latestToolsLoadRequestId) {
        set({
          allTools: normalized,
          toolCategoryTree: categoryTree,
          toolCategories: categories,
          toolsLoading: false,
          toolsLastLoaded: Date.now(),
        })
      }

      return normalized
    } catch (error) {
      console.error(`[ToolBrowser] Failed to load tools (error_type=${safeErrorType(error)})`)
      const errorMessage = error instanceof Error ? error.message : 'Unknown error'
      if (requestId === latestToolsLoadRequestId) {
        set({ toolsError: errorMessage, toolsLoading: false })
      }
      throw error
    }
  },

  /**
   * 사용자 도구 템플릿 로드
   */
  loadToolTemplates: async (force = false) => {
    const lastLoaded = get().toolTemplatesLastLoaded
    if (!force && lastLoaded && Date.now() - lastLoaded < 5 * 60 * 1000) {
      return get().toolTemplates || []
    }

    set({ toolTemplatesLoading: true, toolTemplatesError: null })
    try {
      const templates = await apiClient.listUserToolTemplates(null, true)
      set({
        toolTemplates: templates,
        toolTemplatesLoading: false,
        toolTemplatesLastLoaded: Date.now(),
      })
      return templates
    } catch (error) {
      console.error(`[ToolBrowser] Failed to load tool templates (error_type=${safeErrorType(error)})`)
      const errorMessage = error instanceof Error ? error.message : 'Unknown error'
      set({ toolTemplatesError: errorMessage, toolTemplatesLoading: false })
      throw error
    }
  },

  /**
   * 필터링된 도구 목록 반환 (계산된 값)
   */
  getFilteredTools: () => {
    const { allTools, toolSearchQuery, selectedToolCategory, selectedToolSource } = get()

    return allTools.filter(tool => {
      // Search 필터
      if (toolSearchQuery) {
        const q = toolSearchQuery.toLowerCase()
        const nameMatch = tool.name.toLowerCase().includes(q)
        const displayMatch = (tool.display_name || '').toLowerCase().includes(q)
        const descMatch = (tool.description || '').toLowerCase().includes(q)
        if (!nameMatch && !displayMatch && !descMatch) return false
      }

      // 카테고리 필터
      if (selectedToolCategory !== 'all') {
        const selectedPath = normalizeCategoryToken(selectedToolCategory)
        if (selectedPath.startsWith('mcp:')) {
          const serverId = selectedPath.slice(4)
          if (tool.source !== 'mcp' || tool.connectorId !== serverId) {
            return false
          }
        } else if (selectedPath === 'mcp') {
          if (tool.source !== 'mcp') return false
        } else if (selectedPath === 'custom') {
          if (tool.source !== 'custom') return false
        } else if (selectedPath.startsWith('custom/')) {
          if (tool.source !== 'custom') return false
          const categoryPath = normalizeCategoryToken(tool.categoryPath || tool.category) || 'other'
          let relativePath = categoryPath
          if (relativePath === 'custom') relativePath = ''
          if (relativePath.startsWith('custom/')) {
            relativePath = relativePath.slice('custom/'.length)
          }
          const customPath = selectedPath.slice('custom/'.length)
          const isSame = relativePath === customPath
          const isDescendant = customPath ? relativePath.startsWith(`${customPath}/`) : false
          if (!isSame && !isDescendant) return false
        } else {
          const categoryPath = normalizeCategoryToken(tool.categoryPath || tool.category) || 'other'
          const isSame = categoryPath === selectedPath
          const isDescendant = selectedPath ? categoryPath.startsWith(`${selectedPath}/`) : false
          if (!isSame && !isDescendant) return false
        }
      }

      // 소스 필터
      if (selectedToolSource !== 'all' && tool.source !== selectedToolSource) {
        return false
      }

      return true
    })
  },

  /**
   * 특정 도구 찾기
   */
  getToolByName: (toolName) => {
    return get().allTools.find(t => t.name === toolName) || null
  },

  // 필터/Search Settings
  setToolSearchQuery: (q) => set({ toolSearchQuery: q }),
  setToolCategory: (cat) => set({ selectedToolCategory: cat }),
  setToolSource: (src) => set({ selectedToolSource: src }),
  setToolViewMode: (mode) => set({ toolViewMode: mode }),
  setFocusedTool: (name) => set({ focusedToolName: name }),
  setSelectedToolTemplate: (templateId) => set({ selectedToolTemplateId: templateId }),

  /**
   * 현재 선택 도구로 템플릿 생성
   */
  createToolTemplate: async ({ name, category, description, toolNames }) => {
    const normalizedToolNames = dedupeToolNames(toolNames)
    const created = await apiClient.createUserToolTemplate({
      name: name.trim(),
      category: (category || 'general').trim(),
      description: description?.trim() || undefined,
      tool_names: normalizedToolNames,
    })

    set((state) => ({
      toolTemplates: [created, ...(state.toolTemplates || [])],
      toolTemplatesLastLoaded: Date.now(),
      selectedToolTemplateId: created.template_id,
    }))

    return created
  },

  /**
   * 템플릿 수정
   */
  updateToolTemplate: async (templateId, payload) => {
    const updated = await apiClient.updateUserToolTemplate(templateId, {
      name: payload.name?.trim(),
      category: payload.category?.trim(),
      description: payload.description?.trim(),
      tool_names: payload.toolNames ? dedupeToolNames(payload.toolNames) : undefined,
    })

    set((state) => ({
      toolTemplates: (state.toolTemplates || []).map((item) => (
        item.template_id === templateId ? updated : item
      )),
    }))
    return updated
  },

  /**
   * 템플릿 삭제
   */
  deleteToolTemplate: async (templateId) => {
    await apiClient.deleteUserToolTemplate(templateId)
    set((state) => ({
      toolTemplates: (state.toolTemplates || []).filter((item) => item.template_id !== templateId),
      selectedToolTemplateId: state.selectedToolTemplateId === templateId ? null : state.selectedToolTemplateId,
    }))
  },

  /**
   * 템플릿 적용 (resolve 결과로 selection 교체)
   */
  applyToolTemplate: async (templateId) => {
    const result = await apiClient.resolveUserToolTemplate(templateId)
    const resolved = dedupeToolNames(result.resolved_tool_names || [])
    const missing = dedupeToolNames(result.missing_tool_names || [])

    set({
      selectedToolTemplateId: templateId,
      pendingToolSelection: resolved,
    })

    return { resolved, missing }
  },

  // 필터 Reset
  resetToolFilters: () => set({
    toolSearchQuery: '',
    selectedToolCategory: 'all',
    selectedToolSource: 'all',
  }),

  // === Select 모드 액션 ===

  /**
   * Select 모드 Reset
   */
  initToolSelection: (initialTools = []) => {
    set({ pendingToolSelection: dedupeToolNames(initialTools), selectedToolTemplateId: null })
  },

  /**
   * 도구 Select 토글
   */
  toggleToolSelection: (toolName) => {
    const current = get().pendingToolSelection
    if (current.includes(toolName)) {
      set({ pendingToolSelection: current.filter(t => t !== toolName), selectedToolTemplateId: null })
    } else {
      set({ pendingToolSelection: [...current, toolName], selectedToolTemplateId: null })
    }
  },

  /**
   * 여러 도구 일괄 Select
   */
  selectMultipleTools: (toolNames) => {
    const current = get().pendingToolSelection
    const newTools = toolNames.filter(t => !current.includes(t))
    set({ pendingToolSelection: [...current, ...newTools], selectedToolTemplateId: null })
  },

  /**
   * 여러 도구 일괄 Clear
   */
  deselectMultipleTools: (toolNames) => {
    const current = get().pendingToolSelection
    set({ pendingToolSelection: current.filter(t => !toolNames.includes(t)), selectedToolTemplateId: null })
  },

  /**
   * Replace selection draft from another owner surface.
   */
  replaceToolSelection: (toolNames) => {
    set({ pendingToolSelection: dedupeToolNames(toolNames), selectedToolTemplateId: null })
  },

  /**
   * Select Reset
   */
  clearToolSelection: () => set({ pendingToolSelection: [], selectedToolTemplateId: null }),

  /**
   * 캐시 무효화 (도구 Create/Edit/Delete 후 호출)
   */
  invalidateToolCache: () => set({ toolsLastLoaded: null }),
  })
}
