import type { BrowserTool } from '../../../stores/toolBrowserStore'

export type ToolCapabilityTier = 'action' | 'core' | 'sub'

export interface ConnectorLike {
  id: string
  name?: string
  display_name?: string
  description?: string
  icon_url?: string
  is_connected?: boolean
  is_ready?: boolean
  status?: string
  connector_type?: string
  type?: string
  metadata?: Record<string, unknown>
}

export interface ToolCapabilityItem {
  id: string
  tier: ToolCapabilityTier
  tool: BrowserTool
  toolName: string
  label: string
  description: string
  risk: 'low' | 'medium' | 'high' | 'critical' | null
}

export interface ToolConnectorProfile {
  id: string
  displayName: string
  subtitle: string
  description: string
  iconUrl: string | null
  glyph: string | null
  sourceKinds: Array<BrowserTool['source']>
  sourceLabel: string
  categoryLabel: string
  tools: BrowserTool[]
  selectedToolNames: string[]
  capabilityGroups: Record<ToolCapabilityTier, ToolCapabilityItem[]>
  connector?: ConnectorLike
}

const SOURCE_ORDER: Array<BrowserTool['source']> = ['utcp', 'custom', 'mcp']
const ACTION_TERMS = [
  'analyze',
  'apply',
  'browse',
  'build',
  'call',
  'convert',
  'create',
  'edit',
  'execute',
  'export',
  'fetch',
  'file search',
  'generate',
  'import',
  'launch',
  'navigate',
  'open',
  'parallel',
  'patch',
  'query',
  'read',
  'render',
  'run',
  'scrape',
  'search',
  'send',
  'stream',
  'trigger',
  'upload',
  'write',
]
const CORE_TERMS = [
  'capability',
  'check',
  'discover',
  'find',
  'get',
  'info',
  'inspect',
  'list',
  'lookup',
  'metadata',
  'profile',
  'resolve',
  'schema',
  'stat',
  'status',
  'summary',
]
const SUB_TERMS = [
  'admin',
  'clear',
  'credential',
  'debug',
  'delete',
  'disconnect',
  'env',
  'internal',
  'kill',
  'raw',
  'remove',
  'revoke',
  'secret',
  'terminate',
  'token',
]

function normalizeToken(value: unknown): string {
  if (typeof value !== 'string') return ''
  return value.trim().replace(/\\/g, '/').replace(/^\/+|\/+$/g, '')
}

function textValue(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function isRenderableImageUrl(value: unknown): value is string {
  if (typeof value !== 'string') return false
  const normalized = value.trim()
  return Boolean(normalized) && (
    /^https?:\/\//.test(normalized) ||
    normalized.startsWith('/') ||
    normalized.startsWith('data:image/')
  )
}

function getGlyph(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const normalized = value.trim()
  if (!normalized || isRenderableImageUrl(normalized)) return null
  return normalized
}

function humanizeToken(value: string): string {
  const normalized = normalizeToken(value)
  if (!normalized) return value

  const leaf = normalized.split(/[/:]/).filter(Boolean).pop() || normalized
  return leaf
    .replace(/[_-]+/g, ' ')
    .replace(/\b\w/g, (char) => char.toUpperCase())
}

function firstCategorySegments(tool: BrowserTool): string[] {
  const path = normalizeToken(tool.categoryPath || tool.category_path || tool.category || '')
  return path ? path.split('/').filter(Boolean) : []
}

function providerHost(tool: BrowserTool): string | null {
  const providerUrl = textValue(tool.tool_provider?.url)
  if (!providerUrl) return null
  try {
    return new URL(providerUrl).hostname.replace(/^www\./, '')
  } catch {
    return null
  }
}

function providerFavicon(tool: BrowserTool): string | null {
  const host = providerHost(tool)
  return host ? `https://www.google.com/s2/favicons?domain=${host}&sz=64` : null
}

function connectorIdFromTool(tool: BrowserTool): string {
  const metadata = tool.metadata || {}
  const explicit = normalizeToken(
    tool.connectorId ||
    metadata.connector_id ||
    metadata.server ||
    (tool as any).connector_id ||
    '',
  )
  if (explicit) return `${tool.source}:${explicit}`

  const segments = firstCategorySegments(tool)
  if (segments.length >= 2 && tool.source !== 'custom') {
    return `${tool.source}:${segments.slice(0, 2).join('/')}`
  }
  if (segments.length >= 1) {
    return `${tool.source}:${segments[0]}`
  }

  const host = providerHost(tool)
  if (host) return `${tool.source}:provider:${host}`

  return `${tool.source}:other`
}

function resolveConnectorMatch(
  tool: BrowserTool,
  connectorsById: Map<string, ConnectorLike>,
): ConnectorLike | undefined {
  const metadata = tool.metadata || {}
  const ids = [
    tool.connectorId,
    metadata.connector_id,
    metadata.server,
    (tool as any).connector_id,
  ]
    .map((value) => normalizeToken(value))
    .filter(Boolean)

  for (const id of ids) {
    const direct = connectorsById.get(id)
    if (direct) return direct
  }

  return undefined
}

function connectorDisplayNameFromTool(tool: BrowserTool, connector?: ConnectorLike): string {
  const metadata = tool.metadata || {}
  const explicit =
    textValue(tool.connectorDisplayName) ||
    textValue(metadata.connector_display_name) ||
    textValue(connector?.display_name) ||
    textValue(connector?.name)
  if (explicit) return explicit

  const segments = firstCategorySegments(tool)
  if (segments.length >= 2 && tool.source !== 'custom') return humanizeToken(segments[1])
  if (segments.length >= 1) return humanizeToken(segments[0])

  const host = providerHost(tool)
  if (host) return humanizeToken(host.split('.')[0])
  return tool.source === 'mcp' ? 'MCP Connector' : 'Tool Source'
}

function connectorCategoryLabel(tool: BrowserTool, connector?: ConnectorLike): string {
  const metadata = tool.metadata || {}
  const connectorType = textValue(connector?.connector_type || connector?.type)
  if (connectorType) return humanizeToken(connectorType)

  const segments = firstCategorySegments(tool)
  if (tool.source === 'mcp') return 'MCP'
  if (tool.source === 'custom') return 'My Tools'
  if (segments.length >= 1) return humanizeToken(segments[0])
  return humanizeToken(textValue(metadata.source) || tool.source)
}

function resolveIconUrl(tool: BrowserTool, connector?: ConnectorLike): string | null {
  const metadata = tool.metadata || {}
  const candidates = [
    connector?.icon_url,
    tool.connectorIconUrl,
    metadata.connector_icon_url,
    tool.icon_url,
    providerFavicon(tool),
  ]

  for (const candidate of candidates) {
    if (isRenderableImageUrl(candidate)) return candidate.trim()
  }
  return null
}

function resolveGlyph(tool: BrowserTool, connector?: ConnectorLike): string | null {
  const metadata = tool.metadata || {}
  return getGlyph(connector?.icon_url) || getGlyph(tool.icon_url) || getGlyph(metadata.connector_icon_url)
}

function sourceLabel(sourceKinds: Array<BrowserTool['source']>): string {
  if (sourceKinds.length === 1) {
    if (sourceKinds[0] === 'mcp') return 'MCP'
    if (sourceKinds[0] === 'custom') return 'My Tools'
    return 'System'
  }
  return sourceKinds.map((source) => source === 'utcp' ? 'System' : source.toUpperCase()).join(' + ')
}

function searchText(tool: BrowserTool): string {
  return [
    tool.name,
    tool.displayName,
    tool.display_name,
    tool.description,
    tool.category,
    tool.categoryPath,
    tool.category_path,
  ]
    .filter(Boolean)
    .join(' ')
    .toLowerCase()
}

function includesAny(text: string, terms: string[]): boolean {
  return terms.some((term) => text.includes(term))
}

function classifyTool(tool: BrowserTool): ToolCapabilityTier {
  const metadata = tool.metadata || {}
  const role = textValue(metadata.capability_role || metadata.capability_tier || metadata.binding_tier).toLowerCase()
  if (role === 'action' || role === 'core' || role === 'sub') return role

  const text = searchText(tool)
  if (includesAny(text, SUB_TERMS)) return 'sub'
  if (includesAny(text, CORE_TERMS)) return 'core'
  if (includesAny(text, ACTION_TERMS)) return 'action'
  return 'action'
}

function riskForTool(tool: BrowserTool): ToolCapabilityItem['risk'] {
  const metadata = tool.metadata || {}
  const explicit = textValue(metadata.risk || metadata.capability_risk).toLowerCase()
  if (explicit === 'low' || explicit === 'medium' || explicit === 'high' || explicit === 'critical') return explicit

  const text = searchText(tool)
  if (includesAny(text, ['delete', 'remove', 'kill', 'terminate', 'disconnect', 'revoke'])) return 'critical'
  if (includesAny(text, ['execute', 'run', 'write', 'patch', 'admin', 'credential', 'token'])) return 'high'
  if (includesAny(text, ['create', 'upload', 'import', 'send'])) return 'medium'
  return null
}

function capabilityLabel(tool: BrowserTool): string {
  const display = textValue(tool.displayName || tool.display_name)
  if (display) return display
  return humanizeToken(tool.name)
}

function capabilityDescription(tool: BrowserTool): string {
  const description = textValue(tool.description)
  if (description) return description
  return 'No description provided.'
}

function sortTools(a: BrowserTool, b: BrowserTool): number {
  return capabilityLabel(a).localeCompare(capabilityLabel(b))
}

function uniqSourceKinds(tools: BrowserTool[]): Array<BrowserTool['source']> {
  const seen = new Set<BrowserTool['source']>()
  for (const source of SOURCE_ORDER) {
    if (tools.some((tool) => tool.source === source)) seen.add(source)
  }
  return Array.from(seen)
}

interface CapabilitySurfaceAction {
  id?: string
  tool?: string
  label?: string
  description?: string
  risk?: string
}

interface CapabilitySurfaceDetailGroup {
  id?: string
  label?: string
  tools?: unknown
}

interface CapabilitySurfaceContract {
  summary?: string
  actions?: CapabilitySurfaceAction[]
  detail_groups?: CapabilitySurfaceDetailGroup[]
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function capabilitySurfaceFromConnector(connector?: ConnectorLike): CapabilitySurfaceContract | null {
  const surface = connector?.metadata?.capability_surface
  if (!isRecord(surface)) return null

  const actions = Array.isArray(surface.actions)
    ? surface.actions.filter(isRecord).map((action): CapabilitySurfaceAction => ({
      id: textValue(action.id),
      tool: textValue(action.tool),
      label: textValue(action.label),
      description: textValue(action.description),
      risk: textValue(action.risk),
    }))
    : []
  const detailGroups = Array.isArray(surface.detail_groups)
    ? surface.detail_groups.filter(isRecord).map((group): CapabilitySurfaceDetailGroup => ({
      id: textValue(group.id),
      label: textValue(group.label),
      tools: group.tools,
    }))
    : []

  if (actions.length === 0 && detailGroups.length === 0) return null

  return {
    summary: textValue(surface.summary),
    actions,
    detail_groups: detailGroups,
  }
}

function normalizedToolAliases(tool: BrowserTool): string[] {
  const aliases = [
    tool.name,
    tool.displayName,
    tool.display_name,
    (tool as any).toolName,
    (tool as any).canonicalName,
    (tool as any).utcpName,
  ]
    .map((value) => normalizeToken(value))
    .filter(Boolean)

  const leafAliases = aliases
    .map((value) => value.split('/').filter(Boolean).pop() || value)
    .filter(Boolean)

  return Array.from(new Set([...aliases, ...leafAliases]))
}

function buildToolAliasMap(tools: BrowserTool[], connector?: ConnectorLike): Map<string, BrowserTool> {
  const map = new Map<string, BrowserTool>()
  const ambiguous = new Set<string>()
  for (const tool of tools) {
    const aliases = normalizedToolAliases(tool)
    // Upstream names are aliases only inside the explicitly matched connector.
    // Never strip a registered prefix or use provenance to infer global ownership.
    const metadata = tool.metadata || {}
    const provenance = isRecord(metadata.connector_provenance) ? metadata.connector_provenance : {}
    if (connector && resolveConnectorMatch(tool, new Map([[connector.id, connector]])) === connector) {
      aliases.push(textValue(metadata.original_tool_name), textValue(provenance.original_tool_name))
    }
    for (const alias of aliases.map(normalizeToken).filter(Boolean)) {
      const previous = map.get(alias)
      if (previous && previous.name !== tool.name) ambiguous.add(alias)
      else map.set(alias, tool)
    }
  }
  for (const alias of ambiguous) map.delete(alias)
  return map
}

function normalizedRisk(value: unknown): ToolCapabilityItem['risk'] {
  const risk = textValue(value).toLowerCase()
  if (risk === 'low' || risk === 'medium' || risk === 'high' || risk === 'critical') return risk
  return null
}

function surfaceDetailTier(group: CapabilitySurfaceDetailGroup): ToolCapabilityTier {
  const id = textValue(group.id).toLowerCase()
  const label = textValue(group.label).toLowerCase()
  const text = `${id} ${label}`

  if (
    text.includes('sub') ||
    text.includes('advanced') ||
    text.includes('danger') ||
    text.includes('risky') ||
    text.includes('recovery') ||
    text.includes('bulk') ||
    text.includes('debug')
  ) {
    return 'sub'
  }

  return 'core'
}

function makeCapabilityItem(
  tool: BrowserTool,
  tier: ToolCapabilityTier,
  overrides?: { id?: string; label?: string; description?: string; risk?: string },
): ToolCapabilityItem {
  return {
    id: overrides?.id || tool.name,
    tier,
    tool,
    toolName: tool.name,
    label: overrides?.label || capabilityLabel(tool),
    description: overrides?.description || capabilityDescription(tool),
    risk: normalizedRisk(overrides?.risk) || riskForTool(tool),
  }
}

function buildSurfaceCapabilityGroups(
  tools: BrowserTool[],
  connector?: ConnectorLike,
): Record<ToolCapabilityTier, ToolCapabilityItem[]> | null {
  const surface = capabilitySurfaceFromConnector(connector)
  if (!surface) return null

  const aliasMap = buildToolAliasMap(tools, connector)
  const consumed = new Set<string>()
  const groups: Record<ToolCapabilityTier, ToolCapabilityItem[]> = {
    action: [],
    core: [],
    sub: [],
  }

  for (const action of surface.actions || []) {
    const toolRef = normalizeToken(action.tool || action.id)
    const tool = aliasMap.get(toolRef)
    if (!tool) continue
    consumed.add(tool.name)
    groups.action.push(makeCapabilityItem(tool, 'action', {
      id: action.id || tool.name,
      label: action.label,
      description: action.description,
      risk: action.risk,
    }))
  }

  for (const detailGroup of surface.detail_groups || []) {
    const tier = surfaceDetailTier(detailGroup)
    const toolRefs = Array.isArray(detailGroup.tools) ? detailGroup.tools : []
    for (const rawToolRef of toolRefs) {
      const toolRef = normalizeToken(rawToolRef)
      const tool = aliasMap.get(toolRef)
      if (!tool || consumed.has(tool.name)) continue
      consumed.add(tool.name)
      groups[tier].push(makeCapabilityItem(tool, tier))
    }
  }

  for (const tool of tools) {
    if (consumed.has(tool.name)) continue
    groups.sub.push(makeCapabilityItem(tool, 'sub'))
  }

  return groups
}

function connectorSurfaceSummary(connector?: ConnectorLike): string {
  const surface = capabilitySurfaceFromConnector(connector)
  return textValue(surface?.summary)
}

function connectorDeclaredToolNames(connector: ConnectorLike): string[] {
  const metadata = connector.metadata || {}
  const names: string[] = []
  const rawTools = metadata.utcp_tools

  if (Array.isArray(rawTools)) {
    for (const rawTool of rawTools) {
      const name = normalizeToken(rawTool)
      if (name) names.push(name)
    }
  }

  const surface = capabilitySurfaceFromConnector(connector)
  for (const action of surface?.actions || []) {
    const name = normalizeToken(action.tool || action.id)
    if (name) names.push(name)
  }

  for (const detailGroup of surface?.detail_groups || []) {
    const rawGroupTools = Array.isArray(detailGroup.tools) ? detailGroup.tools : []
    for (const rawTool of rawGroupTools) {
      const name = normalizeToken(rawTool)
      if (name) names.push(name)
    }
  }

  return Array.from(new Set(names))
}

function toolNameLookupKeys(tool: BrowserTool): string[] {
  return normalizedToolAliases(tool).map((alias) => alias.toLowerCase())
}

function connectorDeclaredToolLookupKeys(toolName: string): string[] {
  const normalized = normalizeToken(toolName)
  if (!normalized) return []
  const leaf = normalized.split('/').filter(Boolean).pop() || normalized
  return Array.from(new Set([normalized, leaf].map((value) => value.toLowerCase())))
}

function buildConnectorToolOwnerIndex(connectors: ConnectorLike[]): Map<string, ConnectorLike> {
  const index = new Map<string, ConnectorLike>()

  for (const connector of connectors || []) {
    for (const toolName of connectorDeclaredToolNames(connector)) {
      for (const key of connectorDeclaredToolLookupKeys(toolName)) {
        if (!index.has(key)) index.set(key, connector)
      }
    }
  }

  return index
}

function resolveConnectorFromDeclaredTools(
  tool: BrowserTool,
  connectorToolOwnerIndex: Map<string, ConnectorLike>,
): ConnectorLike | undefined {
  for (const key of toolNameLookupKeys(tool)) {
    const connector = connectorToolOwnerIndex.get(key)
    if (connector) return connector
  }
  return undefined
}

export function buildToolConnectorProfiles(
  tools: BrowserTool[],
  connectors: ConnectorLike[] = [],
  selectedToolNames: string[] = [],
): ToolConnectorProfile[] {
  const connectorsById = new Map(connectors.map((connector) => [normalizeToken(connector.id), connector]))
  const connectorToolOwnerIndex = buildConnectorToolOwnerIndex(connectors)
  const selectedSet = new Set(selectedToolNames.filter(Boolean))
  const grouped = new Map<string, { tools: BrowserTool[]; connector?: ConnectorLike }>()

  for (const tool of tools || []) {
    const connector = resolveConnectorMatch(tool, connectorsById) ||
      resolveConnectorFromDeclaredTools(tool, connectorToolOwnerIndex)
    const id = connector ? `${tool.source}:${connector.id}` : connectorIdFromTool(tool)
    const existing = grouped.get(id)
    if (existing) {
      existing.tools.push(tool)
      if (!existing.connector && connector) existing.connector = connector
    } else {
      grouped.set(id, { tools: [tool], connector })
    }
  }

  const profiles: ToolConnectorProfile[] = []
  for (const [id, entry] of grouped.entries()) {
    const sortedTools = [...entry.tools].sort(sortTools)
    const firstTool = sortedTools[0]
    if (!firstTool) continue

    const capabilityGroups = buildSurfaceCapabilityGroups(sortedTools, entry.connector) || (() => {
      const fallbackGroups: Record<ToolCapabilityTier, ToolCapabilityItem[]> = {
        action: [],
        core: [],
        sub: [],
      }

      for (const tool of sortedTools) {
        const tier = classifyTool(tool)
        fallbackGroups[tier].push(makeCapabilityItem(tool, tier))
      }

      return fallbackGroups
    })()

    const sourceKinds = uniqSourceKinds(sortedTools)
    const selected = sortedTools
      .map((tool) => tool.name)
      .filter((name) => selectedSet.has(name))
    const displayName = connectorDisplayNameFromTool(firstTool, entry.connector)
    const categoryLabel = connectorCategoryLabel(firstTool, entry.connector)
    const description = connectorSurfaceSummary(entry.connector) ||
      textValue(entry.connector?.description) ||
      `${sortedTools.length} bindable ${sortedTools.length === 1 ? 'tool' : 'tools'} from ${categoryLabel}.`

    profiles.push({
      id,
      displayName,
      subtitle: `${categoryLabel} · ${sourceLabel(sourceKinds)}`,
      description,
      iconUrl: resolveIconUrl(firstTool, entry.connector),
      glyph: resolveGlyph(firstTool, entry.connector),
      sourceKinds,
      sourceLabel: sourceLabel(sourceKinds),
      categoryLabel,
      tools: sortedTools,
      selectedToolNames: selected,
      capabilityGroups,
      connector: entry.connector,
    })
  }

  return profiles.sort((a, b) => {
    const selectedDiff = b.selectedToolNames.length - a.selectedToolNames.length
    if (selectedDiff !== 0) return selectedDiff
    const sourceDiff = SOURCE_ORDER.indexOf(a.sourceKinds[0]) - SOURCE_ORDER.indexOf(b.sourceKinds[0])
    if (sourceDiff !== 0) return sourceDiff
    return a.displayName.localeCompare(b.displayName)
  })
}

export function profileMatchesQuery(profile: ToolConnectorProfile, query: string): boolean {
  const normalizedQuery = query.trim().toLowerCase()
  if (!normalizedQuery) return true

  const profileText = [
    profile.displayName,
    profile.subtitle,
    profile.description,
    profile.sourceLabel,
    profile.categoryLabel,
    profile.tools.map((tool) => searchText(tool)).join(' '),
  ].join(' ').toLowerCase()

  return profileText.includes(normalizedQuery)
}

export function getProfileToolNames(profile: ToolConnectorProfile): string[] {
  return profile.tools.map((tool) => tool.name)
}

/** Human label for a bound tool name, falling back to a humanized token for stale names. */
export function getProfileToolLabel(profile: ToolConnectorProfile, toolName: string): string {
  const tool = profile.tools.find((entry) => entry.name === toolName)
  return tool ? capabilityLabel(tool) : humanizeToken(toolName)
}

export function getCapabilityGroupToolNames(
  profile: ToolConnectorProfile,
  tier: ToolCapabilityTier,
): string[] {
  return profile.capabilityGroups[tier].map((item) => item.toolName)
}
