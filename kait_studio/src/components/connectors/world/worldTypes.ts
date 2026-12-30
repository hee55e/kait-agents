export type WorldActionScope = 'processor' | 'user_default'

export type WorldCapabilityStatus =
  | 'available'
  | 'configured_but_blocked'
  | 'supported_but_unconfigured'
  | 'unsupported'

export type WorldToolPayload = Record<string, unknown>

export type WorldRoute =
  | 'QUERY->WEB_RESULTS'
  | 'URL->DOCUMENT'
  | 'DOCUMENT->MATCH_SPANS'
  | 'QUERY->IMAGE_RESULTS'
  | 'TIME_QUERY->TIME_SNAPSHOT'
  | 'EXPRESSION->CALCULATION_RESULT'
  | 'URL->SITE_CRAWL'
  | 'URL->SITE_MAP'
  | 'QUERY->RESEARCH_REPORT'

export interface WorldEngineDescriptor {
  engine_id: string
  slot?: string
  display_name: string
  supported_paths?: string[]
}

export interface WorldRouteDescriptor {
  route_id?: string
  route?: string
  path?: string
  operation?: string
  target_ref?: string
  target_type?: string
  output_normalizer?: string
}

export interface WorldBindingSet {
  binding_set_id?: string
  name: string
  display_name?: string | null
  description?: string | null
  route_selections: Partial<Record<WorldRoute, string | null>>
  storage_contract?: string | null
  is_default: boolean
  is_active: boolean
}

export interface WorldCapabilityRow {
  path: WorldRoute
  route: WorldRoute
  operation: string
  status: WorldCapabilityStatus
  reason_code?: string | null
  reason?: string | null
  selected_engine: WorldEngineDescriptor | null
  resolved_route?: WorldRouteDescriptor | null
  candidate_engines: WorldEngineDescriptor[]
}

export interface WorldCapabilitiesSnapshot {
  bindingSet: WorldBindingSet | null
  rows: WorldCapabilityRow[]
}

export interface WorldConnectorPanelProps {
  embedded?: boolean
  platform?: boolean
  connector?: {
    id?: string
    metadata?: Record<string, unknown> | null
  } | null
  onProcessorActivate?: (bindingSetName: string) => Promise<void> | void
  processorActivationLabel?: string
}

export interface WorldEditorState {
  mode: 'new' | 'existing'
  name: string
  displayName: string
  description: string
  routeSelections: Partial<Record<WorldRoute, string | null>>
  isDefault: boolean
  isActive: boolean
}

export type WorldEditorFieldChange = <K extends keyof WorldEditorState>(
  key: K,
  value: WorldEditorState[K],
) => void
