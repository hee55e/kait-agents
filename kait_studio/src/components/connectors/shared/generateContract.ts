// Generate wire-response normalization. No UI state, requests, or activation policy.
import { isRedactedEnvPlaceholder } from './envVariables'

export type GenerateActionScope = 'processor' | 'user_default'

export type GenerateCapabilityStatus =
  | 'available'
  | 'configured_but_blocked'
  | 'supported_but_unconfigured'
  | 'unsupported'

export type GenerateToolPayload = Record<string, unknown>

export type GenerateSlot = 'IMAGE' | 'VIDEO' | 'AUDIO' | 'TTS' | 'STT'

export type GenerateEngineEnvKeyRefs = Record<string, Record<string, string>>

export type GenerateEngineOptions = Record<string, Record<string, unknown>>

export interface GenerateEngineOptionChoice {
  value: string
  label: string
  metadata?: Record<string, unknown>
}

export interface GenerateEngineOptionDescriptor {
  optionName: string
  operation?: string
  required: boolean
  missing: boolean
  catalogAction: string
}

export interface GenerateSelectedOptionField {
  type?: string
  title?: string
  description?: string
  enum?: unknown[]
  suggested_values?: GenerateEngineOptionChoice[]
  default?: unknown
  minimum?: number
  maximum?: number
  min?: number
  max?: number
  minItems?: number
  maxItems?: number
  format?: string
  required?: boolean
  metadata?: Record<string, unknown>
}

export interface GenerateSelectedOptions {
  source?: string
  dependency_manual_name?: string
  fields: Record<string, GenerateSelectedOptionField>
}

export interface GenerateEffectiveConfiguration {
  [key: string]: unknown
  engine_id?: string | null
  route_id?: string | null
  target_ref?: string | null
  provider?: string | null
  model?: unknown
  model_source?: string | null
  operation?: string | null
  auth_mode?: string | null
  oauth_profile_id?: string | null
  oauth_responses_model?: string | null
  options: Record<string, unknown>
  option_sources: Record<string, string>
}

export interface GenerateEngineDescriptor {
  engine_id: string
  slot: GenerateSlot
  display_name: string
  supported_transforms?: string[]
}

interface GenerateRouteDescriptor {
  route_id: string
  engine_id: string
  target_ref: string
  transform: string
  output_modality?: string
  output_segment_type?: string
}

export interface GenerateCredentialEnvKey {
  default_env_key: string
  env_key_ref: string
  overridden?: boolean
  present?: boolean
}

interface GenerateCredentialRequirement {
  mode?: string
  source?: string
  satisfied?: boolean
  env_keys: GenerateCredentialEnvKey[]
  missing_env_keys?: string[]
}

interface GenerateCredentialReadiness {
  auth_mode?: string | null
  oauth_profile_id?: string | null
  oauth_profile_status?: string | null
  oauth_runtime_validation_required?: boolean
  required?: boolean
  satisfied?: boolean
  status?: string | null
  requirements: GenerateCredentialRequirement[]
  missing_env_keys?: string[]
  engine_env_key_refs?: Record<string, string>
}

interface GenerateConfigureAction {
  type: string
  connector_id?: string
  slot?: GenerateSlot
  engine_id?: string
  transform?: string
  missing_env_keys?: string[]
  option_name?: string
  operation?: string
  catalog_action?: string
}

export interface GenerateBindingSet {
  binding_set_id?: string
  name: string
  display_name?: string | null
  description?: string | null
  slot_selections: Record<GenerateSlot, string | null>
  engine_env_key_refs: GenerateEngineEnvKeyRefs
  engine_options: GenerateEngineOptions
  storage_contract?: string | null
  is_default: boolean
  is_active: boolean
}

export interface GenerateCapabilityRow {
  transform: string
  slot: GenerateSlot
  status: GenerateCapabilityStatus
  reason_code?: string | null
  reason?: string | null
  selected_engine: GenerateEngineDescriptor | null
  resolved_route?: GenerateRouteDescriptor | null
  credential_readiness?: GenerateCredentialReadiness | null
  selected_options?: GenerateSelectedOptions | null
  effective_configuration?: GenerateEffectiveConfiguration | null
  option_readiness?: {
    required_options?: string[]
    resolved_options?: Record<string, unknown>
    missing_options?: string[]
    source?: string
    operation?: string
  } | null
  operation_readiness?: {
    requested_operation?: string | null
    resolved_operation?: string | null
    available_operations?: string[]
    required?: boolean
    satisfied?: boolean
  } | null
  configure_action?: GenerateConfigureAction | null
  candidate_engines: GenerateEngineDescriptor[]
  output_modality?: string
  output_segment_type?: string
}

export interface GenerateSlotRow {
  slot: GenerateSlot
  selected_engine_id: string | undefined
  selected_engine: GenerateEngineDescriptor | null
  candidate_engines: GenerateEngineDescriptor[]
}

export interface GenerateTaskSummary {
  task_id: string
  status: string
  status_reason?: string | null
  transform?: string | null
  route_id?: string | null
  selected_engine_id?: string | null
  result_seen_at?: string | null
  completed_at?: string | null
  created_at?: string | null
}

// STT is appended so existing slot order, saved payloads, and fingerprints stay stable.
export const SLOT_ORDER: GenerateSlot[] = ['IMAGE', 'VIDEO', 'AUDIO', 'TTS', 'STT']

// Binding sets saved before the STT slot existed have no STT key. They normalize to
// null here and stay absent from the upsert payload, so older stored settings are kept.
export const EMPTY_SLOT_SELECTIONS: Record<GenerateSlot, string | null> = {
  IMAGE: null,
  VIDEO: null,
  AUDIO: null,
  TTS: null,
  STT: null,
}

const CAPABILITY_STATUS_ORDER: Record<GenerateCapabilityStatus, number> = {
  available: 0,
  configured_but_blocked: 1,
  supported_but_unconfigured: 2,
  unsupported: 3,
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

export function toNonEmptyString(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const normalized = value.trim()
  return normalized || null
}

export function toBoolean(value: unknown, fallback = false): boolean {
  return typeof value === 'boolean' ? value : fallback
}

function normalizeEngineDescriptor(value: unknown): GenerateEngineDescriptor | null {
  if (!isRecord(value)) return null
  const engineId = toNonEmptyString(value.engine_id)
  const slot = toNonEmptyString(value.slot) as GenerateSlot | null
  const displayName = toNonEmptyString(value.display_name)
  if (!engineId || !slot || !displayName || !SLOT_ORDER.includes(slot)) return null
  const supportedTransforms = Array.isArray(value.supported_transforms)
    ? value.supported_transforms.filter((item): item is string => typeof item === 'string')
    : undefined
  return {
    engine_id: engineId,
    slot,
    display_name: displayName,
    supported_transforms: supportedTransforms,
  }
}

function normalizeRouteDescriptor(value: unknown): GenerateRouteDescriptor | null {
  if (!isRecord(value)) return null
  const routeId = toNonEmptyString(value.route_id)
  const engineId = toNonEmptyString(value.engine_id)
  const targetRef = toNonEmptyString(value.target_ref)
  const transform = toNonEmptyString(value.transform)
  if (!routeId || !engineId || !targetRef || !transform) return null
  return {
    route_id: routeId,
    engine_id: engineId,
    target_ref: targetRef,
    transform,
    output_modality: toNonEmptyString(value.output_modality) || undefined,
    output_segment_type: toNonEmptyString(value.output_segment_type) || undefined,
  }
}

export function normalizeSlotSelections(value: unknown): Record<GenerateSlot, string | null> {
  const selections: Record<GenerateSlot, string | null> = { ...EMPTY_SLOT_SELECTIONS }
  if (!isRecord(value)) return selections
  SLOT_ORDER.forEach((slot) => {
    selections[slot] = toNonEmptyString(value[slot])
  })
  return selections
}

function normalizeStringArray(value: unknown): string[] {
  return Array.isArray(value)
    ? value.map((item) => toNonEmptyString(item)).filter((item): item is string => Boolean(item))
    : []
}

export function normalizeEnvKeyReference(value: unknown): string | null {
  const normalized = toNonEmptyString(value)
  if (!normalized || isRedactedEnvPlaceholder(normalized)) return null
  return normalized
}

function normalizeFlatEnvKeyRefs(value: unknown): Record<string, string> {
  if (!isRecord(value)) return {}
  const normalized: Record<string, string> = {}
  Object.entries(value).forEach(([defaultKey, envKeyRef]) => {
    const normalizedDefaultKey = toNonEmptyString(defaultKey)
    const normalizedRef = normalizeEnvKeyReference(envKeyRef)
    if (normalizedDefaultKey && normalizedRef) normalized[normalizedDefaultKey] = normalizedRef
  })
  return normalized
}

export function normalizeEngineEnvKeyRefs(value: unknown): GenerateEngineEnvKeyRefs {
  if (!isRecord(value)) return {}
  const normalized: GenerateEngineEnvKeyRefs = {}
  Object.entries(value).forEach(([engineId, refs]) => {
    const normalizedEngineId = toNonEmptyString(engineId)
    const normalizedRefs = normalizeFlatEnvKeyRefs(refs)
    if (normalizedEngineId && Object.keys(normalizedRefs).length > 0) {
      normalized[normalizedEngineId] = normalizedRefs
    }
  })
  return normalized
}

export function normalizeEngineOptions(value: unknown): GenerateEngineOptions {
  if (!isRecord(value)) return {}
  const normalized: GenerateEngineOptions = {}
  Object.entries(value).forEach(([engineId, options]) => {
    const normalizedEngineId = toNonEmptyString(engineId)
    if (!normalizedEngineId || !isRecord(options)) return
    const normalizedOptions = Object.fromEntries(
      Object.entries(options).filter(([key, optionValue]) => Boolean(toNonEmptyString(key)) && optionValue !== null && optionValue !== ''),
    )
    if (Object.keys(normalizedOptions).length > 0) normalized[normalizedEngineId] = normalizedOptions
  })
  return normalized
}

function normalizeCredentialEnvKey(value: unknown): GenerateCredentialEnvKey | null {
  if (!isRecord(value)) return null
  const defaultEnvKey = toNonEmptyString(value.default_env_key)
  const rawEnvKeyRef = toNonEmptyString(value.env_key_ref)
  const redactedEnvKeyRef = isRedactedEnvPlaceholder(rawEnvKeyRef)
  const envKeyRef = redactedEnvKeyRef ? defaultEnvKey : rawEnvKeyRef || defaultEnvKey
  if (!defaultEnvKey || !envKeyRef) return null
  return {
    default_env_key: defaultEnvKey,
    env_key_ref: envKeyRef,
    overridden: redactedEnvKeyRef ? false : toBoolean(value.overridden),
    present: redactedEnvKeyRef ? false : toBoolean(value.present),
  }
}

function normalizeCredentialRequirement(value: unknown): GenerateCredentialRequirement | null {
  if (!isRecord(value)) return null
  const envKeys = Array.isArray(value.env_keys)
    ? value.env_keys.map((item) => normalizeCredentialEnvKey(item)).filter((item): item is GenerateCredentialEnvKey => Boolean(item))
    : []
  if (envKeys.length === 0 && !String(value.source || '').includes('oauth')) return null
  return {
    mode: toNonEmptyString(value.mode) || undefined,
    source: toNonEmptyString(value.source) || undefined,
    satisfied: toBoolean(value.satisfied),
    env_keys: envKeys,
    missing_env_keys: normalizeStringArray(value.missing_env_keys),
  }
}

function normalizeCredentialReadiness(value: unknown): GenerateCredentialReadiness | null {
  if (!isRecord(value)) return null
  const requirements = Array.isArray(value.requirements)
    ? value.requirements.map((item) => normalizeCredentialRequirement(item)).filter((item): item is GenerateCredentialRequirement => Boolean(item))
    : []
  return {
    required: toBoolean(value.required),
    satisfied: toBoolean(value.satisfied),
    status: toNonEmptyString(value.status),
    auth_mode: toNonEmptyString(value.auth_mode),
    oauth_profile_id: toNonEmptyString(value.oauth_profile_id),
    oauth_profile_status: toNonEmptyString(value.oauth_profile_status),
    oauth_runtime_validation_required: toBoolean(value.oauth_runtime_validation_required),
    requirements,
    missing_env_keys: normalizeStringArray(value.missing_env_keys),
    engine_env_key_refs: normalizeFlatEnvKeyRefs(value.engine_env_key_refs),
  }
}

function normalizeConfigureAction(value: unknown): GenerateConfigureAction | null {
  if (!isRecord(value)) return null
  const type = toNonEmptyString(value.type)
  const rawSlot = toNonEmptyString(value.slot) as GenerateSlot | null
  if (!type) return null
  return {
    type,
    connector_id: toNonEmptyString(value.connector_id) || undefined,
    slot: rawSlot && SLOT_ORDER.includes(rawSlot) ? rawSlot : undefined,
    engine_id: toNonEmptyString(value.engine_id) || undefined,
    transform: toNonEmptyString(value.transform) || undefined,
    missing_env_keys: normalizeStringArray(value.missing_env_keys),
    option_name: toNonEmptyString(value.option_name) || undefined,
    operation: toNonEmptyString(value.operation) || undefined,
    catalog_action: toNonEmptyString(value.catalog_action) || undefined,
  }
}

function normalizeSelectedOptionField(value: unknown): GenerateSelectedOptionField | null {
  if (!isRecord(value)) return null
  const field: GenerateSelectedOptionField = {}
  const type = toNonEmptyString(value.type)
  const title = toNonEmptyString(value.title)
  const description = toNonEmptyString(value.description)
  const format = toNonEmptyString(value.format)
  if (type) field.type = type
  if (title) field.title = title
  if (description) field.description = description
  if (format) field.format = format
  if (Array.isArray(value.enum)) field.enum = [...value.enum]
  if (Array.isArray(value.suggested_values)) {
    const choices = new Map<string, GenerateEngineOptionChoice>()
    value.suggested_values.forEach((choice) => {
      if (!isRecord(choice)) return
      const id = toNonEmptyString(choice.value)
      if (id && !choices.has(id)) choices.set(id, { value: id, label: toNonEmptyString(choice.label) || id })
    })
    if (choices.size) field.suggested_values = [...choices.values()]
  }
  if (Object.prototype.hasOwnProperty.call(value, 'default')) field.default = value.default
  for (const key of ['minimum', 'maximum', 'min', 'max', 'minItems', 'maxItems'] as const) {
    if (typeof value[key] === 'number' && Number.isFinite(value[key])) field[key] = value[key]
  }
  if (typeof value.required === 'boolean') field.required = value.required
  const knownKeys = new Set(['type', 'title', 'description', 'format', 'enum', 'suggested_values', 'default', 'minimum', 'maximum', 'min', 'max', 'minItems', 'maxItems', 'required'])
  const metadata = Object.fromEntries(Object.entries(value).filter(([key]) => !knownKeys.has(key)))
  if (Object.keys(metadata).length > 0) field.metadata = metadata
  return field
}

function normalizeSelectedOptions(value: unknown): GenerateSelectedOptions | null {
  if (!isRecord(value)) return null
  const rawFields = isRecord(value.fields) ? value.fields : {}
  const fields = Object.fromEntries(
    Object.entries(rawFields).flatMap(([key, fieldValue]) => {
      const normalizedKey = toNonEmptyString(key)
      const field = normalizeSelectedOptionField(fieldValue)
      return normalizedKey && field ? [[normalizedKey, field]] : []
    }),
  )
  if (Object.keys(fields).length === 0) return null
  return {
    source: toNonEmptyString(value.source) || undefined,
    dependency_manual_name: toNonEmptyString(value.dependency_manual_name) || undefined,
    fields,
  }
}

function normalizeEffectiveConfiguration(value: unknown): GenerateEffectiveConfiguration | null {
  if (!isRecord(value)) return null
  const options = isRecord(value.options) ? { ...value.options } : {}
  const optionSources = isRecord(value.option_sources)
    ? Object.fromEntries(Object.entries(value.option_sources).flatMap(([key, source]) => {
        const normalizedKey = toNonEmptyString(key)
        const normalizedSource = toNonEmptyString(source)
        return normalizedKey && normalizedSource ? [[normalizedKey, normalizedSource]] : []
      }))
    : {}
  return {
    engine_id: toNonEmptyString(value.engine_id),
    route_id: toNonEmptyString(value.route_id),
    target_ref: toNonEmptyString(value.target_ref),
    provider: toNonEmptyString(value.provider),
    model: Object.prototype.hasOwnProperty.call(value, 'model') ? value.model : null,
    model_source: toNonEmptyString(value.model_source),
    operation: toNonEmptyString(value.operation),
    auth_mode: toNonEmptyString(value.auth_mode),
    oauth_profile_id: toNonEmptyString(value.oauth_profile_id),
    oauth_responses_model: toNonEmptyString(value.oauth_responses_model),
    options,
    option_sources: optionSources,
  }
}

export function normalizeBindingSet(value: unknown): GenerateBindingSet | null {
  if (!isRecord(value)) return null
  const name = toNonEmptyString(value.name)
  if (!name) return null
  return {
    binding_set_id: toNonEmptyString(value.binding_set_id) || undefined,
    name,
    display_name: toNonEmptyString(value.display_name),
    description: toNonEmptyString(value.description),
    slot_selections: normalizeSlotSelections(value.slot_selections),
    engine_env_key_refs: normalizeEngineEnvKeyRefs(value.engine_env_key_refs),
    engine_options: normalizeEngineOptions(value.engine_options),
    storage_contract: toNonEmptyString(value.storage_contract),
    is_default: toBoolean(value.is_default),
    is_active: typeof value.is_active === 'boolean' ? value.is_active : true,
  }
}

export function normalizeBindingSets(value: unknown): GenerateBindingSet[] {
  if (!Array.isArray(value)) return []
  return value
    .map((item) => normalizeBindingSet(item))
    .filter((item): item is GenerateBindingSet => Boolean(item))
    .sort((a, b) => {
      if (a.is_default !== b.is_default) return a.is_default ? -1 : 1
      return a.name.localeCompare(b.name)
    })
}

function normalizeCapabilityStatus(value: unknown): GenerateCapabilityStatus {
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

function normalizeCapabilityRow(value: unknown): GenerateCapabilityRow | null {
  if (!isRecord(value)) return null
  const transform = toNonEmptyString(value.transform)
  const slot = toNonEmptyString(value.slot) as GenerateSlot | null
  if (!transform || !slot || !SLOT_ORDER.includes(slot)) return null
  return {
    transform,
    slot,
    status: normalizeCapabilityStatus(value.status),
    reason_code: toNonEmptyString(value.reason_code),
    reason: toNonEmptyString(value.reason),
    selected_engine: normalizeEngineDescriptor(value.selected_engine),
    resolved_route: normalizeRouteDescriptor(value.resolved_route),
    credential_readiness: normalizeCredentialReadiness(value.auth_readiness) ?? normalizeCredentialReadiness(value.credential_readiness),
    selected_options: normalizeSelectedOptions(value.selected_options),
    effective_configuration: normalizeEffectiveConfiguration(value.effective_configuration),
    option_readiness: isRecord(value.option_readiness) ? {
      required_options: normalizeStringArray(value.option_readiness.required_options),
      resolved_options: isRecord(value.option_readiness.resolved_options) ? value.option_readiness.resolved_options : {},
      missing_options: normalizeStringArray(value.option_readiness.missing_options),
      source: toNonEmptyString(value.option_readiness.source) || undefined,
      operation: toNonEmptyString(value.option_readiness.operation) || undefined,
    } : null,
    operation_readiness: isRecord(value.operation_readiness) ? {
      requested_operation: toNonEmptyString(value.operation_readiness.requested_operation),
      resolved_operation: toNonEmptyString(value.operation_readiness.resolved_operation),
      available_operations: normalizeStringArray(value.operation_readiness.available_operations),
      required: toBoolean(value.operation_readiness.required),
      satisfied: toBoolean(value.operation_readiness.satisfied),
    } : null,
    configure_action: normalizeConfigureAction(value.configure_action),
    candidate_engines: Array.isArray(value.candidate_engines)
      ? value.candidate_engines.map((item) => normalizeEngineDescriptor(item)).filter((item): item is GenerateEngineDescriptor => Boolean(item))
      : [],
    output_modality: toNonEmptyString(value.output_modality) || undefined,
    output_segment_type: toNonEmptyString(value.output_segment_type) || undefined,
  }
}

export function normalizeCapabilityRows(value: unknown): GenerateCapabilityRow[] {
  if (!Array.isArray(value)) return []
  return value
    .map((item) => normalizeCapabilityRow(item))
    .filter((item): item is GenerateCapabilityRow => Boolean(item))
    .sort((a, b) => {
      const statusDiff = CAPABILITY_STATUS_ORDER[a.status] - CAPABILITY_STATUS_ORDER[b.status]
      if (statusDiff !== 0) return statusDiff
      return a.transform.localeCompare(b.transform)
    })
}

// Older runtimes can store OAuth options while dropping them before execution.
// Report that mismatch instead of reusing an unrelated API-key-ready badge.
export function reconcileOpenAIAuthCapabilityRows(
  rows: GenerateCapabilityRow[], engineOptions: GenerateEngineOptions,
): GenerateCapabilityRow[] {
  const saved = engineOptions.openai_gpt_image_2
  if (!saved || !['oauth', 'device_code'].includes(String(saved.auth_mode))) return rows
  return rows.map((row) => {
    if (row.selected_engine?.engine_id !== 'openai_gpt_image_2' || row.status !== 'available') return row
    const effective = row.effective_configuration
    const matches = effective && ['auth_mode', 'oauth_profile_id', 'oauth_responses_model']
      .every((key) => saved[key] != null && effective[key] === saved[key])
      && (saved.model == null || effective.model === saved.model)
    const apiKeyReadiness = row.credential_readiness?.auth_mode === 'api_key'
      || row.credential_readiness?.requirements.some((requirement) =>
        requirement.source === 'openai_api_key' || requirement.env_keys.some((key) => key.default_env_key === 'OPENAI_API_KEY'))
    if (matches && !apiKeyReadiness) return row
    return {
      ...row,
      status: 'configured_but_blocked',
      reason_code: 'generate_auth_configuration_drift',
      reason: 'The running backend has not confirmed the saved OAuth route. Restart the updated backend and workers, then refresh. API-key readiness is not OAuth readiness.',
      configure_action: { type: 'open_generate_auth', slot: row.slot, engine_id: 'openai_gpt_image_2' },
    }
  })
}
export function normalizeSlotRows(value: unknown): GenerateSlotRow[] {
  if (!Array.isArray(value)) return []
  return value
    .map((item) => {
      if (!isRecord(item)) return null
      const slot = toNonEmptyString(item.slot) as GenerateSlot | null
      if (!slot || !SLOT_ORDER.includes(slot)) return null
      return {
        slot,
        selected_engine_id: toNonEmptyString(item.selected_engine_id) || undefined,
        selected_engine: normalizeEngineDescriptor(item.selected_engine),
        candidate_engines: Array.isArray(item.candidate_engines)
          ? item.candidate_engines.map((engine) => normalizeEngineDescriptor(engine)).filter((engine): engine is GenerateEngineDescriptor => Boolean(engine))
          : [],
      }
    })
    .filter((item): item is GenerateSlotRow => Boolean(item))
}

function normalizeGenerateTaskStatus(value: unknown): string {
  return toNonEmptyString(value)?.toLowerCase() || 'unknown'
}

function normalizeGenerateTaskSummary(value: unknown): GenerateTaskSummary | null {
  if (!isRecord(value)) return null
  const taskId = toNonEmptyString(value.task_id)
  if (!taskId) return null
  return {
    task_id: taskId,
    status: normalizeGenerateTaskStatus(value.status),
    status_reason: toNonEmptyString(value.status_reason),
    transform: toNonEmptyString(value.transform),
    route_id: toNonEmptyString(value.route_id),
    selected_engine_id: toNonEmptyString(value.selected_engine_id),
    result_seen_at: toNonEmptyString(value.result_seen_at),
    completed_at: toNonEmptyString(value.completed_at),
    created_at: toNonEmptyString(value.created_at),
  }
}

export function normalizeGenerateTaskList(value: unknown): GenerateTaskSummary[] {
  if (!Array.isArray(value)) return []
  return value
    .map((item) => normalizeGenerateTaskSummary(item))
    .filter((item): item is GenerateTaskSummary => Boolean(item))
}

export function isTerminalUnseenTask(task: GenerateTaskSummary): boolean {
  return ['completed', 'failed', 'timeout', 'cancelled', 'expired'].includes(task.status) && !task.result_seen_at
}
