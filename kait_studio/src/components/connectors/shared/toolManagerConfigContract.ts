export const TOOL_MANAGER_CONFIG_ENV_KEY = 'TOOL_MANAGER_CONFIG'

const VALID_POLICY_VALUES = ['allow', 'ask', 'deny'] as const
const VALID_ACTIONS = ['list', 'categories', 'tree', 'info', 'bind', 'unbind', 'delete', 'check_env', 'env_keys', 'processor_tools'] as const
const VALID_SCOPES = ['all', 'system', 'user'] as const
const VALID_RUNTIME_AUTH_PROBE_MODES = ['auto', 'enabled', 'disabled'] as const
const VALID_READINESS_FILTER_MODES = ['off', 'annotate', 'hide_unusable', 'require_usable'] as const

export type ToolManagerPolicyValue = (typeof VALID_POLICY_VALUES)[number]
export type ToolManagerActionKey = (typeof VALID_ACTIONS)[number]
export type ToolManagerScope = (typeof VALID_SCOPES)[number]
export type ToolManagerRuntimeAuthProbeMode = (typeof VALID_RUNTIME_AUTH_PROBE_MODES)[number]
export type ToolManagerReadinessFilterMode = (typeof VALID_READINESS_FILTER_MODES)[number]

export interface ToolManagerDiscoveryConfigContract {
  enabled: boolean
  allowed_scopes: ToolManagerScope[]
  default_scope: ToolManagerScope
  allowed_category_prefixes: string[]
  max_list_limit: number
  max_categories_limit: number
  allow_include_definition: boolean
  allow_include_implementation: boolean
}

export interface ToolManagerBindingConfigContract {
  enabled: boolean
  allow_bind: boolean
  allow_unbind: boolean
  max_batch_targets: number
  allowed_tool_category_prefixes: string[]
  allowed_processor_ids: string[]
}

export interface ToolManagerEnvConfigContract {
  enabled: boolean
  check_env_enabled: boolean
  env_keys_enabled: boolean
  reveal_env_key_names: boolean
  allowed_env_categories: string[]
  default_runtime_auth_probe: ToolManagerRuntimeAuthProbeMode
  force_runtime_auth_probe: ToolManagerRuntimeAuthProbeMode | null
  readiness_filter: ToolManagerReadinessFilterMode
  readiness_filter_actions: ToolManagerActionKey[]
}

export interface ToolManagerDeletionConfigContract {
  enabled: boolean
  allow_delete: boolean
}

export interface ToolManagerConfigContract {
  enabled: boolean
  dangerous_actions: Record<string, ToolManagerPolicyValue>
  discovery: ToolManagerDiscoveryConfigContract
  binding: ToolManagerBindingConfigContract
  env: ToolManagerEnvConfigContract
  delete: ToolManagerDeletionConfigContract
}

export const TOOL_MANAGER_ACTION_KEYS = [...VALID_ACTIONS]
export const TOOL_MANAGER_POLICY_VALUES = [...VALID_POLICY_VALUES]
export const TOOL_MANAGER_SCOPES = [...VALID_SCOPES]
export const TOOL_MANAGER_RUNTIME_AUTH_PROBE_MODES = [...VALID_RUNTIME_AUTH_PROBE_MODES]
export const TOOL_MANAGER_READINESS_FILTER_MODES = [...VALID_READINESS_FILTER_MODES]

export const DEFAULT_TOOL_MANAGER_DANGEROUS_ACTIONS: Record<ToolManagerActionKey, ToolManagerPolicyValue> = {
  list: 'allow',
  categories: 'allow',
  tree: 'allow',
  info: 'allow',
  bind: 'allow',
  unbind: 'allow',
  delete: 'allow',
  check_env: 'allow',
  env_keys: 'allow',
  processor_tools: 'allow',
}

export const DEFAULT_TOOL_MANAGER_CONFIG: ToolManagerConfigContract = {
  enabled: true,
  dangerous_actions: { ...DEFAULT_TOOL_MANAGER_DANGEROUS_ACTIONS },
  discovery: {
    enabled: true,
    allowed_scopes: [...VALID_SCOPES],
    default_scope: 'all',
    allowed_category_prefixes: [],
    max_list_limit: 200,
    max_categories_limit: 200,
    allow_include_definition: true,
    allow_include_implementation: true,
  },
  binding: {
    enabled: true,
    allow_bind: true,
    allow_unbind: true,
    max_batch_targets: 50,
    allowed_tool_category_prefixes: [],
    allowed_processor_ids: [],
  },
  env: {
    enabled: true,
    check_env_enabled: true,
    env_keys_enabled: true,
    reveal_env_key_names: true,
    allowed_env_categories: [],
    default_runtime_auth_probe: 'auto',
    force_runtime_auth_probe: null,
    readiness_filter: 'off',
    readiness_filter_actions: ['list', 'tree'],
  },
  delete: {
    enabled: true,
    allow_delete: true,
  },
}

const POLICY_SET = new Set<ToolManagerPolicyValue>(VALID_POLICY_VALUES)
const ACTION_SET = new Set<ToolManagerActionKey>(VALID_ACTIONS)
const SCOPE_SET = new Set<ToolManagerScope>(VALID_SCOPES)
const RUNTIME_PROBE_SET = new Set<ToolManagerRuntimeAuthProbeMode>(VALID_RUNTIME_AUTH_PROBE_MODES)
const READINESS_FILTER_SET = new Set<ToolManagerReadinessFilterMode>(VALID_READINESS_FILTER_MODES)

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function coerceBool(value: unknown, defaultValue = false): boolean {
  if (typeof value === 'boolean') return value
  if (typeof value === 'number') return value !== 0
  if (typeof value === 'string') {
    const normalized = value.trim().toLowerCase()
    if (['1', 'true', 'yes', 'on'].includes(normalized)) return true
    if (['0', 'false', 'no', 'off'].includes(normalized)) return false
  }
  return defaultValue
}

function coerceInt(value: unknown, defaultValue: number, min: number, max: number): number {
  const parsed = typeof value === 'number' ? value : Number.parseInt(String(value ?? ''), 10)
  if (!Number.isFinite(parsed)) return defaultValue
  return Math.max(min, Math.min(Math.trunc(parsed), max))
}

function normalizeStringList(value: unknown): string[] {
  const raw = typeof value === 'string' ? value.split(/\r?\n|,/) : Array.isArray(value) ? value : []
  const normalized: string[] = []
  const seen = new Set<string>()
  for (const item of raw) {
    if (typeof item !== 'string') continue
    const text = item.trim()
    if (!text || seen.has(text)) continue
    seen.add(text)
    normalized.push(text)
  }
  return normalized
}

function normalizeEnumValue<T extends string>(value: unknown, set: Set<T>, defaultValue: T): T {
  const normalized = String(value || '').trim().toLowerCase() as T
  return set.has(normalized) ? normalized : defaultValue
}

function normalizeOptionalEnumValue<T extends string>(value: unknown, set: Set<T>, defaultValue: T): T | null {
  if (value === null || value === undefined || value === '') return null
  return normalizeEnumValue(value, set, defaultValue)
}

function normalizeEnumList<T extends string>(value: unknown, set: Set<T>, defaultValue: readonly T[]): T[] {
  const raw = value === undefined || value === null
    ? [...defaultValue]
    : typeof value === 'string'
      ? [value]
      : Array.isArray(value)
        ? value
        : []
  const normalized: T[] = []
  for (const item of raw) {
    const text = String(item || '').trim().toLowerCase() as T
    if (!set.has(text) || normalized.includes(text)) continue
    normalized.push(text)
  }
  return normalized
}

function parseJsonObject(value: string): Record<string, unknown> | null {
  const trimmed = value.trim()
  if (!trimmed) return null
  try {
    const parsed = JSON.parse(trimmed) as unknown
    return isRecord(parsed) ? parsed : null
  } catch {
    return null
  }
}

function sourceRecord(value: unknown): Record<string, unknown> | null {
  if (typeof value === 'string') return parseJsonObject(value)
  return isRecord(value) ? value : null
}

function normalizePolicy(value: unknown): ToolManagerPolicyValue {
  const normalized = String(value || '').trim().toLowerCase()
  return POLICY_SET.has(normalized as ToolManagerPolicyValue)
    ? normalized as ToolManagerPolicyValue
    : 'ask'
}

function normalizeDangerousActions(value: unknown): Record<string, ToolManagerPolicyValue> {
  const source = isRecord(value) ? value : {}
  const normalized: Record<string, ToolManagerPolicyValue> = { ...DEFAULT_TOOL_MANAGER_DANGEROUS_ACTIONS }
  for (const [key, policy] of Object.entries(source)) {
    const action = key.trim()
    if (!action) continue
    normalized[action] = normalizePolicy(policy)
  }
  return normalized
}

function normalizeDiscoveryConfig(value: unknown): ToolManagerDiscoveryConfigContract {
  const source = sourceRecord(value) || {}
  const defaults = DEFAULT_TOOL_MANAGER_CONFIG.discovery
  const allowedScopes = normalizeEnumList(source.allowed_scopes, SCOPE_SET, defaults.allowed_scopes)
  let defaultScope = normalizeEnumValue(source.default_scope, SCOPE_SET, defaults.default_scope)
  if (allowedScopes.length > 0 && !allowedScopes.includes(defaultScope)) defaultScope = allowedScopes[0]
  return {
    enabled: coerceBool(source.enabled, defaults.enabled),
    allowed_scopes: allowedScopes,
    default_scope: defaultScope,
    allowed_category_prefixes: normalizeStringList(source.allowed_category_prefixes),
    max_list_limit: coerceInt(source.max_list_limit ?? source.max_results, defaults.max_list_limit, 1, 200),
    max_categories_limit: coerceInt(source.max_categories_limit, defaults.max_categories_limit, 1, 200),
    allow_include_definition: coerceBool(source.allow_include_definition, defaults.allow_include_definition),
    allow_include_implementation: coerceBool(source.allow_include_implementation, defaults.allow_include_implementation),
  }
}

function normalizeBindingConfig(value: unknown): ToolManagerBindingConfigContract {
  const source = sourceRecord(value) || {}
  const defaults = DEFAULT_TOOL_MANAGER_CONFIG.binding
  return {
    enabled: coerceBool(source.enabled, defaults.enabled),
    allow_bind: coerceBool(source.allow_bind, defaults.allow_bind),
    allow_unbind: coerceBool(source.allow_unbind, defaults.allow_unbind),
    max_batch_targets: coerceInt(source.max_batch_targets, defaults.max_batch_targets, 1, 50),
    allowed_tool_category_prefixes: normalizeStringList(source.allowed_tool_category_prefixes),
    allowed_processor_ids: normalizeStringList(source.allowed_processor_ids),
  }
}

function normalizeEnvConfig(value: unknown): ToolManagerEnvConfigContract {
  const source = sourceRecord(value) || {}
  const defaults = DEFAULT_TOOL_MANAGER_CONFIG.env
  return {
    enabled: coerceBool(source.enabled, defaults.enabled),
    check_env_enabled: coerceBool(source.check_env_enabled, defaults.check_env_enabled),
    env_keys_enabled: coerceBool(source.env_keys_enabled, defaults.env_keys_enabled),
    reveal_env_key_names: coerceBool(source.reveal_env_key_names, defaults.reveal_env_key_names),
    allowed_env_categories: normalizeStringList(source.allowed_env_categories),
    default_runtime_auth_probe: normalizeEnumValue(source.default_runtime_auth_probe, RUNTIME_PROBE_SET, defaults.default_runtime_auth_probe),
    force_runtime_auth_probe: normalizeOptionalEnumValue(source.force_runtime_auth_probe, RUNTIME_PROBE_SET, defaults.default_runtime_auth_probe),
    readiness_filter: normalizeEnumValue(source.readiness_filter, READINESS_FILTER_SET, defaults.readiness_filter),
    readiness_filter_actions: normalizeEnumList(source.readiness_filter_actions, ACTION_SET, defaults.readiness_filter_actions),
  }
}

function normalizeDeleteConfig(value: unknown): ToolManagerDeletionConfigContract {
  const source = sourceRecord(value) || {}
  const defaults = DEFAULT_TOOL_MANAGER_CONFIG.delete
  return {
    enabled: coerceBool(source.enabled, defaults.enabled),
    allow_delete: coerceBool(source.allow_delete, defaults.allow_delete),
  }
}

export function normalizeToolManagerConfig(value: unknown): ToolManagerConfigContract {
  const source = sourceRecord(value)
  if (!source) {
    return {
      ...DEFAULT_TOOL_MANAGER_CONFIG,
      dangerous_actions: { ...DEFAULT_TOOL_MANAGER_DANGEROUS_ACTIONS },
      discovery: { ...DEFAULT_TOOL_MANAGER_CONFIG.discovery, allowed_scopes: [...DEFAULT_TOOL_MANAGER_CONFIG.discovery.allowed_scopes], allowed_category_prefixes: [] },
      binding: { ...DEFAULT_TOOL_MANAGER_CONFIG.binding, allowed_tool_category_prefixes: [], allowed_processor_ids: [] },
      env: { ...DEFAULT_TOOL_MANAGER_CONFIG.env, allowed_env_categories: [], readiness_filter_actions: [...DEFAULT_TOOL_MANAGER_CONFIG.env.readiness_filter_actions] },
      delete: { ...DEFAULT_TOOL_MANAGER_CONFIG.delete },
    }
  }
  return {
    enabled: coerceBool(source.enabled, DEFAULT_TOOL_MANAGER_CONFIG.enabled),
    dangerous_actions: normalizeDangerousActions(source.dangerous_actions),
    discovery: normalizeDiscoveryConfig(source.discovery),
    binding: normalizeBindingConfig(source.binding),
    env: normalizeEnvConfig(source.env),
    delete: normalizeDeleteConfig(source.delete),
  }
}

export function parseToolManagerConfigValue(value: string | null | undefined): ToolManagerConfigContract {
  if (typeof value !== 'string' || !value.trim()) return normalizeToolManagerConfig(null)
  return normalizeToolManagerConfig(value)
}

export function serializeToolManagerConfig(config: ToolManagerConfigContract): string {
  return JSON.stringify(normalizeToolManagerConfig(config))
}

export function stringifyConfigList(values: string[]): string {
  return values.join('\n')
}

export function parseConfigList(value: string): string[] {
  return normalizeStringList(value)
}
