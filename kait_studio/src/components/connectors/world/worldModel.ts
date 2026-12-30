import type { TranslationKey } from '../../../locales'
import { CAPABILITY_STATUS_ORDER, EMPTY_ROUTE_SELECTIONS, ROUTE_LABEL_KEYS, ROUTE_ORDER } from './worldConstants'
import type {
  WorldBindingSet,
  WorldCapabilityRow,
  WorldCapabilityStatus,
  WorldEditorState,
  WorldEngineDescriptor,
  WorldRoute,
  WorldRouteDescriptor,
} from './worldTypes'

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

export function toNonEmptyString(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const normalized = value.trim()
  return normalized || null
}

function toBoolean(value: unknown, fallback = false): boolean {
  return typeof value === 'boolean' ? value : fallback
}


const WORLD_ROUTE_TOKEN_LABELS: Record<string, string> = {
  QUERY: 'Query',
  URL: 'URL',
  WEB_RESULTS: 'Web Results',
  DOCUMENT: 'Document',
  MATCH_SPANS: 'Match Spans',
  IMAGE_RESULTS: 'Image Results',
  TIME_QUERY: 'Time Query',
  TIME_SNAPSHOT: 'Time Snapshot',
  EXPRESSION: 'Expression',
  CALCULATION_RESULT: 'Calculation',
  SITE_CRAWL: 'Site Crawl',
  SITE_MAP: 'Site Map',
  RESEARCH_REPORT: 'Research Report',
}

export function formatWorldRouteLabel(route: WorldRoute): string {
  return route
    .split('->')
    .map((token) => WORLD_ROUTE_TOKEN_LABELS[token] || token.split('_').map((part) => `${part[0] || ''}${part.slice(1).toLowerCase()}`).join(' '))
    .join(' → ')
}

export function resolveWorldRouteLabel(
  route: WorldRoute,
  translate: (key: TranslationKey) => string,
): string {
  const key = ROUTE_LABEL_KEYS[route]
  const label = translate(key)
  return label === key ? formatWorldRouteLabel(route) : label
}

function normalizeRoute(value: unknown): WorldRoute | null {
  const normalized = toNonEmptyString(value)?.toUpperCase()
  return normalized && ROUTE_ORDER.includes(normalized as WorldRoute) ? normalized as WorldRoute : null
}

function normalizeEngineDescriptor(value: unknown): WorldEngineDescriptor | null {
  if (!isRecord(value)) return null
  const engineId = toNonEmptyString(value.engine_id)
  const displayName = toNonEmptyString(value.display_name)
  if (!engineId || !displayName) return null
  const supportedPaths = Array.isArray(value.supported_paths)
    ? value.supported_paths.filter((item): item is string => typeof item === 'string')
    : undefined

  return {
    engine_id: engineId,
    slot: toNonEmptyString(value.slot) || undefined,
    display_name: displayName,
    supported_paths: supportedPaths,
  }
}

function normalizeRouteDescriptor(value: unknown): WorldRouteDescriptor | null {
  if (!isRecord(value)) return null
  const targetRef = toNonEmptyString(value.target_ref)
  const routeId = toNonEmptyString(value.route_id)
  const route = toNonEmptyString(value.route)
  if (!targetRef && !routeId && !route) return null

  return {
    route_id: routeId || undefined,
    route: route || undefined,
    path: toNonEmptyString(value.path) || undefined,
    operation: toNonEmptyString(value.operation) || undefined,
    target_ref: targetRef || undefined,
    target_type: toNonEmptyString(value.target_type) || undefined,
    output_normalizer: toNonEmptyString(value.output_normalizer) || undefined,
  }
}

export function normalizeRouteSelections(value: unknown): Partial<Record<WorldRoute, string | null>> {
  const selections: Partial<Record<WorldRoute, string | null>> = { ...EMPTY_ROUTE_SELECTIONS }
  if (!isRecord(value)) return selections

  ROUTE_ORDER.forEach((route) => {
    selections[route] = toNonEmptyString(value[route])
  })

  return selections
}

export function normalizeBindingSet(value: unknown): WorldBindingSet | null {
  if (!isRecord(value)) return null
  const name = toNonEmptyString(value.name)
  if (!name) return null

  return {
    binding_set_id: toNonEmptyString(value.binding_set_id) || undefined,
    name,
    display_name: toNonEmptyString(value.display_name),
    description: toNonEmptyString(value.description),
    route_selections: normalizeRouteSelections(value.route_selections || value.bindings),
    storage_contract: toNonEmptyString(value.storage_contract),
    is_default: toBoolean(value.is_default),
    is_active: typeof value.is_active === 'boolean' ? value.is_active : true,
  }
}

export function normalizeBindingSets(value: unknown): WorldBindingSet[] {
  if (!Array.isArray(value)) return []

  return value
    .map((item) => normalizeBindingSet(item))
    .filter((item): item is WorldBindingSet => Boolean(item))
    .sort((a, b) => {
      if (a.is_default !== b.is_default) return a.is_default ? -1 : 1
      return a.name.localeCompare(b.name)
    })
}

function normalizeCapabilityStatus(value: unknown): WorldCapabilityStatus {
  const normalized = toNonEmptyString(value)
  if (
    normalized === 'available'
    || normalized === 'configured_but_blocked'
    || normalized === 'supported_but_unconfigured'
    || normalized === 'unsupported'
  ) {
    return normalized
  }

  return 'unsupported'
}

function normalizeCapabilityRow(value: unknown): WorldCapabilityRow | null {
  if (!isRecord(value)) return null
  const path = normalizeRoute(value.path || value.route)
  const route = normalizeRoute(value.route || value.path)
  if (!path || !route) return null

  return {
    path,
    route,
    operation: toNonEmptyString(value.operation) || 'run',
    status: normalizeCapabilityStatus(value.status),
    reason_code: toNonEmptyString(value.reason_code),
    reason: toNonEmptyString(value.reason),
    selected_engine: normalizeEngineDescriptor(value.selected_engine),
    resolved_route: normalizeRouteDescriptor(value.resolved_route),
    candidate_engines: Array.isArray(value.candidate_engines)
      ? value.candidate_engines
        .map((item) => normalizeEngineDescriptor(item))
        .filter((item): item is WorldEngineDescriptor => Boolean(item))
      : [],
  }
}

export function normalizeCapabilityRows(value: unknown): WorldCapabilityRow[] {
  if (!Array.isArray(value)) return []

  return value
    .map((item) => normalizeCapabilityRow(item))
    .filter((item): item is WorldCapabilityRow => Boolean(item))
    .sort((a, b) => {
      const routeDiff = ROUTE_ORDER.indexOf(a.path) - ROUTE_ORDER.indexOf(b.path)
      if (routeDiff !== 0) return routeDiff
      return CAPABILITY_STATUS_ORDER[a.status] - CAPABILITY_STATUS_ORDER[b.status]
    })
}

export function buildEditorState(bindingSet: WorldBindingSet, mode: 'new' | 'existing'): WorldEditorState {
  return {
    mode,
    name: mode === 'existing' ? bindingSet.name : '',
    displayName: bindingSet.display_name || '',
    description: bindingSet.description || '',
    routeSelections: normalizeRouteSelections(bindingSet.route_selections),
    isDefault: bindingSet.is_default,
    isActive: bindingSet.is_active,
  }
}

export function buildEmptyEditorState(template?: WorldBindingSet | null): WorldEditorState {
  return template
    ? buildEditorState({ ...template, is_default: false }, 'new')
    : {
      mode: 'new',
      name: '',
      displayName: '',
      description: '',
      routeSelections: { ...EMPTY_ROUTE_SELECTIONS },
      isDefault: false,
      isActive: true,
    }
}

export function formatEngineLabel(
  value: WorldEngineDescriptor | null | undefined,
  fallback: string,
): string {
  return value?.display_name || fallback
}

export function findEngineById(
  candidates: WorldEngineDescriptor[],
  engineId: string | null | undefined,
): WorldEngineDescriptor | null {
  if (!engineId) return null
  return candidates.find((candidate) => candidate.engine_id === engineId) || null
}

export function formatBindingSetLabel(bindingSet: WorldBindingSet): string {
  return bindingSet.display_name || bindingSet.name
}

export function buildRouteSelectionPayload(
  routeSelections: Partial<Record<WorldRoute, string | null>>,
): Partial<Record<WorldRoute, string>> {
  return Object.fromEntries(
    Object.entries(routeSelections)
      .filter(([, value]) => Boolean(value))
      .map(([route, value]) => [route, value as string]),
  ) as Partial<Record<WorldRoute, string>>
}

export function countSelectedRoutes(
  routeSelections: Partial<Record<WorldRoute, string | null>>,
): number {
  return ROUTE_ORDER.filter((route) => Boolean(routeSelections[route])).length
}

export function countUniqueCandidateEngines(rows: WorldCapabilityRow[]): number {
  const candidateIds = new Set<string>()
  rows.forEach((row) => {
    row.candidate_engines.forEach((engine) => candidateIds.add(engine.engine_id))
  })
  return candidateIds.size
}
