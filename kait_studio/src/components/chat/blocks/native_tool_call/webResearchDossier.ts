export interface WebResearchBlockLike {
  toolName?: string
  provider?: string
  nativeToolProvider?: string
  providerNativeToolName?: string
  attributionProvider?: string
  usageObservability?: string
  completed?: boolean
  status?: string
  statusMessage?: string
  data?: unknown
  result?: unknown
  [key: string]: unknown
}

export interface WebResearchSource {
  url: string
  title: string
  domain: string
  path: string
  excerpt?: string
  age?: string
  source?: string
  type?: string
}

export interface WebResearchAction {
  label: string
  status?: string
  query?: string
  queries: string[]
  url?: string
}

export interface WebResearchDossier {
  toolName: string
  toolLabel: string
  providerLabel: string | null
  phaseLabel: string
  complete: boolean
  partial: boolean
  failed: boolean
  queries: string[]
  sources: WebResearchSource[]
  actions: WebResearchAction[]
  evidenceSnippets: string[]
  relatedData: Array<{ label: string; value: string }>
}

const WEB_RESEARCH_TOOL_NAMES = new Set([
  'web_search',
  'google_search',
  'web_fetch',
  'x_search',
  'collections_search',
])

const PROVIDER_LABELS: Record<string, string> = {
  anthropic: 'Claude',
  claude: 'Claude',
  gemini: 'Gemini',
  google: 'Google',
  grok: 'Grok',
  openai: 'OpenAI',
  x: 'X',
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function pickString(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const trimmed = value.trim()
  return trimmed || null
}

function titleCaseToken(value: string): string {
  return value
    .split(/[_\s-]+/)
    .filter(Boolean)
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(' ')
}

export function formatWebResearchProviderLabel(value: unknown): string | null {
  const normalized = pickString(value)
  if (!normalized) return null
  return PROVIDER_LABELS[normalized.toLowerCase()] || titleCaseToken(normalized)
}

export function isNativeWebResearchToolName(value: unknown): boolean {
  const normalized = pickString(value)?.toLowerCase()
  return Boolean(normalized && WEB_RESEARCH_TOOL_NAMES.has(normalized))
}

function normalizeStringList(value: unknown): string[] {
  if (!Array.isArray(value)) return []
  return value
    .filter((item): item is string => typeof item === 'string')
    .map((item) => item.trim())
    .filter(Boolean)
}

function uniqueStrings(values: string[]): string[] {
  const seen = new Set<string>()
  const output: string[] = []
  values.forEach((value) => {
    const key = value.toLowerCase()
    if (seen.has(key)) return
    seen.add(key)
    output.push(value)
  })
  return output
}

function safeJsonParse(value: string): unknown {
  const trimmed = value.trim()
  if (!trimmed.startsWith('{') && !trimmed.startsWith('[')) return value
  try {
    return JSON.parse(trimmed) as unknown
  } catch {
    return value
  }
}

function unwrapPayload(value: unknown): unknown {
  if (typeof value === 'string') return safeJsonParse(value)
  return value
}

function normalizeUrlKey(url: string): string {
  try {
    const parsed = new URL(url)
    parsed.hash = ''
    const serialized = parsed.toString()
    return serialized.endsWith('/') ? serialized.slice(0, -1) : serialized
  } catch {
    return url.trim().replace(/#.*$/, '').replace(/\/$/, '')
  }
}

function parseUrlParts(url: string): { domain: string; path: string } {
  try {
    const parsed = new URL(url)
    return {
      domain: parsed.hostname.replace(/^www\./, ''),
      path: parsed.pathname && parsed.pathname !== '/' ? parsed.pathname : '/',
    }
  } catch {
    const withoutProtocol = url.replace(/^[a-z]+:\/\//i, '')
    const [domain = url, ...rest] = withoutProtocol.split('/')
    return {
      domain: domain.replace(/^www\./, '') || url,
      path: rest.length > 0 ? `/${rest.join('/')}` : '/',
    }
  }
}

function sourceFromRecord(record: Record<string, unknown>): WebResearchSource | null {
  const nestedWeb = isRecord(record.web)
    ? record.web
    : isRecord(record.maps)
      ? record.maps
      : isRecord(record.retrievedContext)
        ? record.retrievedContext
        : null
  if (nestedWeb) {
    return sourceFromRecord(nestedWeb)
  }

  const url =
    pickString(record.url) ||
    pickString(record.uri) ||
    pickString(record.href) ||
    pickString(record.link) ||
    pickString(record.page_url) ||
    pickString(record.pageUrl)
  if (!url) return null

  const { domain, path } = parseUrlParts(url)
  const title =
    pickString(record.title) ||
    pickString(record.name) ||
    pickString(record.source) ||
    domain ||
    url

  return {
    url,
    title,
    domain,
    path,
    excerpt:
      pickString(record.excerpt) ||
      pickString(record.snippet) ||
      pickString(record.text) ||
      pickString(record.summary) ||
      undefined,
    age: pickString(record.page_age) || pickString(record.pageAge) || undefined,
    source: pickString(record.source) || undefined,
    type: pickString(record.type) || undefined,
  }
}

function collectSources(value: unknown, depth = 0): WebResearchSource[] {
  if (depth > 6 || value === null || value === undefined) return []
  const payload = unwrapPayload(value)
  if (Array.isArray(payload)) {
    return payload.flatMap((item) => collectSources(item, depth + 1))
  }
  if (!isRecord(payload)) return []

  const direct = sourceFromRecord(payload)
  const nestedKeys = [
    'sources',
    'results',
    'web_search_results',
    'webSearchResults',
    'grounding_chunks',
    'groundingChunks',
    'citations',
    'items',
    'action',
    'actions',
    'data',
    'result',
    'output',
    'research_events',
    'researchEvents',
  ]

  const nested = nestedKeys.flatMap((key) => collectSources(payload[key], depth + 1))
  return direct ? [...nested, direct] : nested
}

function collectQueries(value: unknown, depth = 0): string[] {
  if (depth > 6 || value === null || value === undefined) return []
  const payload = unwrapPayload(value)
  if (typeof payload === 'string') return []
  if (Array.isArray(payload)) return payload.flatMap((item) => collectQueries(item, depth + 1))
  if (!isRecord(payload)) return []

  const direct = [
    pickString(payload.query),
    ...normalizeStringList(payload.queries),
    ...normalizeStringList(payload.web_search_queries),
    ...normalizeStringList(payload.webSearchQueries),
    ...normalizeStringList(payload.search_queries),
    ...normalizeStringList(payload.searchQueries),
  ].filter((item): item is string => Boolean(item))
  const runningStatusQuery = direct.length === 0 && pickString(payload.status)?.toLowerCase() === 'running'
    ? pickString(payload.query)
    : null

  const nested = ['action', 'actions', 'data', 'result', 'output', 'research_events', 'researchEvents'].flatMap((key) =>
    collectQueries(payload[key], depth + 1)
  )
  return [...direct, ...(runningStatusQuery ? [runningStatusQuery] : []), ...nested]
}

function collectEvidenceSnippets(value: unknown, depth = 0): string[] {
  if (depth > 6 || value === null || value === undefined) return []
  const payload = unwrapPayload(value)
  if (Array.isArray(payload)) return payload.flatMap((item) => collectEvidenceSnippets(item, depth + 1))
  if (!isRecord(payload)) return []

  const segment = isRecord(payload.segment) ? pickString(payload.segment.text) : null
  const direct = [
    segment,
    pickString(payload.excerpt),
    pickString(payload.snippet),
    pickString(payload.summary),
  ].filter((item): item is string => Boolean(item && item.length > 16))

  const nested = [
    'grounding_supports',
    'groundingSupports',
    'supports',
    'sources',
    'results',
    'data',
    'result',
    'output',
    'research_events',
    'researchEvents',
  ].flatMap((key) => collectEvidenceSnippets(payload[key], depth + 1))

  return [...direct, ...nested]
}

function formatActionLabel(value: unknown): string | null {
  const raw = pickString(value)
  return raw ? titleCaseToken(raw) : null
}

function collectActions(value: unknown, depth = 0): WebResearchAction[] {
  if (depth > 6 || value === null || value === undefined) return []
  const payload = unwrapPayload(value)
  if (Array.isArray(payload)) return payload.flatMap((item) => collectActions(item, depth + 1))
  if (!isRecord(payload)) return []

  const directAction = isRecord(payload.action) ? payload.action : payload
  const actionLabel = formatActionLabel(directAction.type)
  const status = pickString(directAction.status)
  const query = pickString(directAction.query)
  const queries = uniqueStrings([
    ...(query ? [query] : []),
    ...normalizeStringList(directAction.queries),
  ])
  const url =
    pickString(directAction.url) ||
    pickString(directAction.page_url) ||
    pickString(directAction.href)

  const hasActionIdentity = Boolean(actionLabel || url || (status && !query && queries.length === 0))
  const direct = hasActionIdentity
    ? [{
        label: actionLabel || status || 'Research step',
        status: status || undefined,
        query: query || undefined,
        queries,
        url: url || undefined,
      }]
    : []

  const nested = ['actions', 'data', 'result', 'output', 'research_events', 'researchEvents'].flatMap((key) =>
    collectActions(payload[key], depth + 1)
  )
  return [...direct, ...nested]
}

function dedupeSources(sources: WebResearchSource[]): WebResearchSource[] {
  const seen = new Set<string>()
  const output: WebResearchSource[] = []
  sources.forEach((source) => {
    const key = normalizeUrlKey(source.url)
    if (!key || seen.has(key)) return
    seen.add(key)
    output.push(source)
  })
  return output
}

function dedupeActions(actions: WebResearchAction[]): WebResearchAction[] {
  const seen = new Set<string>()
  const output: WebResearchAction[] = []
  actions.forEach((action) => {
    const key = [action.label, action.status, action.query, action.url, action.queries.join('|')]
      .filter(Boolean)
      .join(':')
      .toLowerCase()
    if (!key || seen.has(key)) return
    seen.add(key)
    output.push(action)
  })
  return output
}

function resolveToolLabel(toolName: string, providerLabel: string | null): string {
  if (toolName === 'google_search' && providerLabel === 'Gemini') return 'Grounded web research'
  if (toolName === 'web_fetch') return 'Web fetch research'
  return 'Web research'
}

function resolvePhaseLabel(block: WebResearchBlockLike, sourceCount: number, queryCount: number): string {
  const status = pickString(block.status)?.toLowerCase()
  const dataStatus = isRecord(block.data) ? pickString(block.data.status)?.toLowerCase() : null
  const resultStatus = isRecord(block.result) ? pickString(block.result.status)?.toLowerCase() : null
  const statusToken = resultStatus || dataStatus || status || ''

  if (statusToken === 'failed' || statusToken === 'error') return 'Research failed'
  if (statusToken === 'incomplete') return 'Partially researched'
  if (block.completed) return sourceCount > 0 ? 'Sources ready' : 'Research complete'
  if (sourceCount > 0) return 'Reading sources'
  if (queryCount > 0) return 'Searching related queries'
  return pickString(block.statusMessage) || 'Starting web research'
}

function collectRelatedData(block: WebResearchBlockLike): Array<{ label: string; value: string }> {
  const data = isRecord(block.data) ? block.data : {}
  const result = isRecord(block.result) ? block.result : {}
  const pairs: Array<{ label: string; value: string }> = []
  const maybeAdd = (label: string, value: unknown): void => {
    const stringValue = pickString(value) || (typeof value === 'number' ? String(value) : null)
    if (stringValue) pairs.push({ label, value: stringValue })
  }

  maybeAdd('Native item', data.item_id || result.item_id)
  maybeAdd('Provider tool', block.providerNativeToolName)
  maybeAdd('Status', result.status || data.status || block.status)
  maybeAdd('Visible usage', block.usageObservability)
  maybeAdd('Source count', result.source_count || data.source_count)
  return pairs
}

export function normalizeWebResearchDossier(block: WebResearchBlockLike): WebResearchDossier {
  const toolName = pickString(block.toolName)?.toLowerCase() || 'web_search'
  const providerLabel = formatWebResearchProviderLabel(block.provider)
  const payloads = [block.data, block.result]
  const queries = uniqueStrings(payloads.flatMap((payload) => collectQueries(payload))).slice(0, 12)
  const sources = dedupeSources(payloads.flatMap((payload) => collectSources(payload))).slice(0, 24)
  const evidenceSnippets = uniqueStrings(payloads.flatMap((payload) => collectEvidenceSnippets(payload)))
    .map((snippet) => snippet.length > 180 ? `${snippet.slice(0, 177)}...` : snippet)
    .slice(0, 4)
  const actions = dedupeActions(payloads.flatMap((payload) => collectActions(payload))).slice(0, 8)
  const phaseLabel = resolvePhaseLabel(block, sources.length, queries.length)
  const status = pickString(block.status)?.toLowerCase()
  const failed = phaseLabel === 'Research failed' || status === 'error'
  const partial = phaseLabel === 'Partially researched'

  return {
    toolName,
    toolLabel: resolveToolLabel(toolName, providerLabel),
    providerLabel,
    phaseLabel,
    complete: Boolean(block.completed),
    partial,
    failed,
    queries,
    sources,
    actions,
    evidenceSnippets,
    relatedData: collectRelatedData(block),
  }
}
