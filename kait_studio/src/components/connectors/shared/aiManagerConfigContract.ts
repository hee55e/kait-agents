export const AI_MANAGER_CONFIG_ENV_KEY = 'AI_MANAGER_CONFIG'

const VALID_POLICY_VALUES = ['allow', 'ask', 'deny'] as const
const VALID_ACTIONS = [
  'catalog',
  'plan',
  'apply',
  'inspect',
  'test',
  'handshake',
  'provision',
  'verify',
  'ai_profile_read',
  'ai_profile_update',
  'agent_create',
  'ai_create',
] as const
const VALID_PROFILE_FIELDS = ['name', 'description', 'purpose', 'category', 'profile_image_url'] as const
const VALID_TARGET_SCOPES = ['self', 'user_owned'] as const

export type AIManagerPolicyValue = (typeof VALID_POLICY_VALUES)[number]
export type AIManagerActionKey = (typeof VALID_ACTIONS)[number]
export type AIManagerProfileField = (typeof VALID_PROFILE_FIELDS)[number]
export type AIManagerTargetScope = (typeof VALID_TARGET_SCOPES)[number]

export interface AIManagerProfileConfigContract {
  enabled: boolean
  target_scope: AIManagerTargetScope
  allowed_fields: AIManagerProfileField[]
  field_policies: Record<string, AIManagerPolicyValue>
}

export interface AIManagerCreationConfigContract {
  enabled: boolean
  agent_create_enabled: boolean
  ai_create_enabled: boolean
  allowed_category_prefixes: string[]
  allowed_presets: string[]
  allow_system_prompt_override: boolean
  allow_runtime_tools: boolean
  allow_provider_model_override: boolean
  allow_reasoning_override: boolean
  allow_active_processor_template: boolean
}

export interface AIManagerConfigContract {
  enabled: boolean
  dangerous_actions: Record<string, AIManagerPolicyValue>
  profile: AIManagerProfileConfigContract
  creation: AIManagerCreationConfigContract
}

export const AI_MANAGER_ACTION_KEYS = [...VALID_ACTIONS]
export const AI_MANAGER_POLICY_VALUES = [...VALID_POLICY_VALUES]
export const AI_MANAGER_PROFILE_FIELDS = [...VALID_PROFILE_FIELDS]
export const AI_MANAGER_TARGET_SCOPES = [...VALID_TARGET_SCOPES]

export const DEFAULT_AI_MANAGER_DANGEROUS_ACTIONS: Record<AIManagerActionKey, AIManagerPolicyValue> = {
  catalog: 'allow',
  plan: 'allow',
  apply: 'ask',
  inspect: 'allow',
  test: 'ask',
  handshake: 'allow',
  provision: 'ask',
  verify: 'ask',
  ai_profile_read: 'allow',
  ai_profile_update: 'allow',
  agent_create: 'allow',
  ai_create: 'allow',
}

export const DEFAULT_AI_MANAGER_FIELD_POLICIES: Record<AIManagerProfileField, AIManagerPolicyValue> = {
  name: 'allow',
  description: 'allow',
  purpose: 'allow',
  category: 'allow',
  profile_image_url: 'allow',
}

export const DEFAULT_AI_MANAGER_CONFIG: AIManagerConfigContract = {
  enabled: true,
  dangerous_actions: { ...DEFAULT_AI_MANAGER_DANGEROUS_ACTIONS },
  profile: {
    enabled: true,
    target_scope: 'self',
    allowed_fields: [...VALID_PROFILE_FIELDS],
    field_policies: { ...DEFAULT_AI_MANAGER_FIELD_POLICIES },
  },
  creation: {
    enabled: true,
    agent_create_enabled: true,
    ai_create_enabled: true,
    allowed_category_prefixes: [],
    allowed_presets: [],
    allow_system_prompt_override: true,
    allow_runtime_tools: true,
    allow_provider_model_override: true,
    allow_reasoning_override: true,
    allow_active_processor_template: true,
  },
}

const POLICY_SET = new Set<AIManagerPolicyValue>(VALID_POLICY_VALUES)
const ACTION_SET = new Set<AIManagerActionKey>(VALID_ACTIONS)
const FIELD_SET = new Set<AIManagerProfileField>(VALID_PROFILE_FIELDS)
const TARGET_SCOPE_SET = new Set<AIManagerTargetScope>(VALID_TARGET_SCOPES)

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

function normalizePolicy(value: unknown): AIManagerPolicyValue {
  const normalized = String(value || '').trim().toLowerCase()
  return POLICY_SET.has(normalized as AIManagerPolicyValue)
    ? normalized as AIManagerPolicyValue
    : 'ask'
}

function normalizeDangerousActions(value: unknown): Record<string, AIManagerPolicyValue> {
  const source = isRecord(value) ? value : {}
  const normalized: Record<string, AIManagerPolicyValue> = { ...DEFAULT_AI_MANAGER_DANGEROUS_ACTIONS }
  for (const [key, policy] of Object.entries(source)) {
    const action = key.trim()
    if (!ACTION_SET.has(action as AIManagerActionKey)) continue
    normalized[action] = normalizePolicy(policy)
  }
  return normalized
}

function normalizeFieldPolicies(value: unknown): Record<string, AIManagerPolicyValue> {
  const source = isRecord(value) ? value : {}
  const normalized: Record<string, AIManagerPolicyValue> = { ...DEFAULT_AI_MANAGER_FIELD_POLICIES }
  for (const [key, policy] of Object.entries(source)) {
    const field = key.trim()
    if (!FIELD_SET.has(field as AIManagerProfileField)) continue
    normalized[field] = normalizePolicy(policy)
  }
  return normalized
}

function normalizeProfileConfig(value: unknown): AIManagerProfileConfigContract {
  const source = sourceRecord(value) || {}
  const defaults = DEFAULT_AI_MANAGER_CONFIG.profile
  return {
    enabled: coerceBool(source.enabled, defaults.enabled),
    target_scope: normalizeEnumValue(source.target_scope, TARGET_SCOPE_SET, defaults.target_scope),
    allowed_fields: normalizeEnumList(source.allowed_fields, FIELD_SET, defaults.allowed_fields),
    field_policies: normalizeFieldPolicies(source.field_policies),
  }
}

function normalizeCreationConfig(value: unknown): AIManagerCreationConfigContract {
  const source = sourceRecord(value) || {}
  const defaults = DEFAULT_AI_MANAGER_CONFIG.creation
  return {
    enabled: coerceBool(source.enabled, defaults.enabled),
    agent_create_enabled: coerceBool(source.agent_create_enabled, defaults.agent_create_enabled),
    ai_create_enabled: coerceBool(source.ai_create_enabled, defaults.ai_create_enabled),
    allowed_category_prefixes: normalizeStringList(source.allowed_category_prefixes),
    allowed_presets: normalizeStringList(source.allowed_presets),
    allow_system_prompt_override: coerceBool(source.allow_system_prompt_override, defaults.allow_system_prompt_override),
    allow_runtime_tools: coerceBool(source.allow_runtime_tools, defaults.allow_runtime_tools),
    allow_provider_model_override: coerceBool(source.allow_provider_model_override, defaults.allow_provider_model_override),
    allow_reasoning_override: coerceBool(source.allow_reasoning_override, defaults.allow_reasoning_override),
    allow_active_processor_template: coerceBool(source.allow_active_processor_template, defaults.allow_active_processor_template),
  }
}

export function normalizeAIManagerConfig(value: unknown): AIManagerConfigContract {
  const source = sourceRecord(value)
  if (!source) {
    return {
      ...DEFAULT_AI_MANAGER_CONFIG,
      dangerous_actions: { ...DEFAULT_AI_MANAGER_DANGEROUS_ACTIONS },
      profile: {
        ...DEFAULT_AI_MANAGER_CONFIG.profile,
        allowed_fields: [...DEFAULT_AI_MANAGER_CONFIG.profile.allowed_fields],
        field_policies: { ...DEFAULT_AI_MANAGER_FIELD_POLICIES },
      },
      creation: {
        ...DEFAULT_AI_MANAGER_CONFIG.creation,
        allowed_category_prefixes: [],
        allowed_presets: [],
      },
    }
  }
  return {
    enabled: coerceBool(source.enabled, DEFAULT_AI_MANAGER_CONFIG.enabled),
    dangerous_actions: normalizeDangerousActions(source.dangerous_actions),
    profile: normalizeProfileConfig(source.profile),
    creation: normalizeCreationConfig(source.creation),
  }
}

export function parseAIManagerConfigValue(value: string | null | undefined): AIManagerConfigContract {
  if (typeof value !== 'string' || !value.trim()) return normalizeAIManagerConfig(null)
  return normalizeAIManagerConfig(value)
}

export function serializeAIManagerConfig(config: AIManagerConfigContract): string {
  return JSON.stringify(normalizeAIManagerConfig(config))
}

export function stringifyConfigList(values: string[]): string {
  return values.join('\n')
}

export function parseConfigList(value: string): string[] {
  return normalizeStringList(value)
}
