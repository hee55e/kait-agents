import type { ProcessorSkillProfileConfig, ProcessorTypeInfo } from '../../api/client'
import {
  applyProviderConfigOptionValue,
  readProviderConfigOptionValue,
  type ProviderConfigOptionStorage,
} from '../common/providerConfigOptionStorage'

export type JsonSchemaType = 'string' | 'number' | 'integer' | 'boolean' | 'object' | 'array' | 'null'

export interface ProcessorConfigSchema {
  type?: JsonSchemaType | JsonSchemaType[]
  title?: string
  description?: string
  enum?: Array<string | number | boolean>
  default?: unknown
  minimum?: number
  maximum?: number
  minLength?: number
  maxLength?: number
  required?: string[]
  properties?: Record<string, ProcessorConfigSchema>
  oneOf?: ProcessorConfigSchema[]
  items?: ProcessorConfigSchema
  additionalProperties?: boolean | ProcessorConfigSchema
  'x-ui'?: {
    widget?: string
    language?: string
  }
  [key: string]: unknown
}

type ProcessorTypeLike = Pick<ProcessorTypeInfo, 'type' | 'type_name'> & {
  deprecated_by?: string
  config_schema?: unknown
}

type ProcessorSaveCandidate<TConfig extends Record<string, unknown> = Record<string, unknown>> = {
  processor_type: string
  config: TConfig
}

export type OAuthAccountRoutingStrategy = 'fixed' | 'fill_first' | 'round_robin' | 'sticky_failover'

export interface OAuthAccountRoutingProfile {
  id: string
  enabled?: boolean
  reauth_required?: boolean
  priority?: number
}

export interface OAuthAccountRoutingPolicy {
  strategy: Exclude<OAuthAccountRoutingStrategy, 'fixed'>
  profiles: Array<{ profile_id: string; enabled: boolean; priority: number }>
  session_affinity: true
  anchor_profile_id?: string
}

export type OAuthAccountRoutingConfig<TConfig extends Record<string, unknown>> = TConfig & {
  oauth_profile_id?: string
  oauth_account_policy?: OAuthAccountRoutingPolicy
}

const SCHEMA_ROOT_KEYS = new Set([
  'type',
  'title',
  'description',
  'properties',
  'required',
  'oneOf',
  'enum',
  'items',
  'default',
  'minimum',
  'maximum',
  'minLength',
  'maxLength',
  'additionalProperties',
  'x-ui',
])

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

export function getProcessorTypeValue(typeInfo: Pick<ProcessorTypeInfo, 'type_name' | 'type'>): string {
  // Studio UI should prefer canonical processor identity (`type`) when available.
  // Some backend catalogs still expose taxonomy/display-oriented `type_name` values
  // that do not match persisted processor.processor_type (for example llm vs corpus).
  return typeInfo.type || typeInfo.type_name || ''
}

export function normalizeConfigSchema(raw: unknown): ProcessorConfigSchema | null {
  if (!isRecord(raw)) return null

  const hasSchemaRoot = Object.keys(raw).some((key) => SCHEMA_ROOT_KEYS.has(key))
  if (hasSchemaRoot) {
    return raw as ProcessorConfigSchema
  }

  const deprecatedProperties = Object.entries(raw).filter(([, value]) => isRecord(value))
  if (deprecatedProperties.length === 0) return null

  return {
    type: 'object',
    properties: Object.fromEntries(deprecatedProperties) as Record<string, ProcessorConfigSchema>,
  }
}

interface SchemaModeOption {
  index: number
  label: string
  required: string[]
  properties: Record<string, ProcessorConfigSchema>
}

interface SchemaView {
  properties: Record<string, ProcessorConfigSchema>
  propertyOrder: string[]
  required: string[]
  modes: SchemaModeOption[]
  activeModeIndex: number | null
}

function hasConfigValue(value: unknown): boolean {
  if (value === null || value === undefined) return false
  if (typeof value === 'string') return value.trim().length > 0
  if (Array.isArray(value)) return value.length > 0
  if (isRecord(value)) return Object.keys(value).length > 0
  return true
}

function toSchemaModes(schema: ProcessorConfigSchema | null): SchemaModeOption[] {
  if (!schema || !Array.isArray(schema.oneOf)) return []

  return schema.oneOf.map((entry, index) => {
    const required = Array.isArray(entry.required)
      ? entry.required.filter((item): item is string => typeof item === 'string')
      : []
    const properties = isRecord(entry.properties)
      ? entry.properties as Record<string, ProcessorConfigSchema>
      : {}
    const labelFromTitle = typeof entry.title === 'string' && entry.title.trim().length > 0
      ? entry.title.trim()
      : ''
    const label = labelFromTitle || (required.length > 0 ? required.join(' + ') : `Mode ${index + 1}`)

    return { index, label, required, properties }
  })
}

function inferSchemaModeIndex(modes: SchemaModeOption[], config: Record<string, unknown>): number | null {
  if (modes.length === 0) return null
  const index = modes.findIndex((mode) => mode.required.every((key) => hasConfigValue(config[key])))
  return index >= 0 ? index : 0
}

export function buildSchemaView(
  schema: ProcessorConfigSchema | null,
  config: Record<string, unknown>,
  preferredMode: number | null,
): SchemaView {
  if (!schema) {
    return { properties: {}, propertyOrder: [], required: [], modes: [], activeModeIndex: null }
  }

  const rootProperties = isRecord(schema.properties)
    ? schema.properties as Record<string, ProcessorConfigSchema>
    : {}
  const rootRequired = Array.isArray(schema.required)
    ? schema.required.filter((item): item is string => typeof item === 'string')
    : []
  const modes = toSchemaModes(schema)
  const inferredMode = inferSchemaModeIndex(modes, config)
  const activeModeIndex = modes.length > 0
    ? (preferredMode !== null && preferredMode >= 0 && preferredMode < modes.length ? preferredMode : inferredMode)
    : null
  const activeMode = activeModeIndex !== null ? modes[activeModeIndex] : null

  const mergedProperties: Record<string, ProcessorConfigSchema> = {
    ...rootProperties,
    ...(activeMode?.properties || {}),
  }
  const required = Array.from(new Set([...rootRequired, ...(activeMode?.required || [])]))

  const propertyOrder = Array.from(
    new Set([
      ...Object.keys(activeMode?.properties || {}),
      ...required,
      ...Object.keys(mergedProperties),
    ]),
  ).filter((key) => key in mergedProperties)

  return {
    properties: mergedProperties,
    propertyOrder,
    required,
    modes,
    activeModeIndex,
  }
}

export function applySchemaDefaults<TConfig extends Record<string, unknown>>(
  config: TConfig,
  schema: ProcessorConfigSchema | null,
): TConfig {
  if (!schema) return { ...config }

  const properties: Record<string, ProcessorConfigSchema> = {}
  if (isRecord(schema.properties)) {
    Object.assign(properties, schema.properties as Record<string, ProcessorConfigSchema>)
  }
  if (Array.isArray(schema.oneOf)) {
    for (const mode of schema.oneOf) {
      if (isRecord(mode.properties)) {
        Object.assign(properties, mode.properties as Record<string, ProcessorConfigSchema>)
      }
    }
  }

  const nextConfig: Record<string, unknown> = { ...config }
  for (const [key, fieldSchema] of Object.entries(properties)) {
    if (nextConfig[key] === undefined && fieldSchema.default !== undefined) {
      nextConfig[key] = fieldSchema.default
    }
  }
  return nextConfig as TConfig
}

export function readProcessorConfigOptionValue(
  config: Record<string, unknown>,
  option: ProviderConfigOptionStorage,
): unknown {
  return readProviderConfigOptionValue(config, option)
}

export function applyProcessorConfigOptionValue<TConfig extends Record<string, unknown>>(
  config: TConfig,
  option: ProviderConfigOptionStorage,
  value: unknown,
): TConfig {
  return applyProviderConfigOptionValue(config, option, value)
}


function buildOAuthAccountRoutingProfiles(
  profiles: OAuthAccountRoutingProfile[],
): OAuthAccountRoutingPolicy['profiles'] {
  return profiles.map((profile, index) => ({
    profile_id: profile.id,
    enabled: profile.enabled !== false && !profile.reauth_required,
    priority: typeof profile.priority === 'number' ? profile.priority : 100 - index,
  }))
}

export function patchOAuthAccountRoutingStrategy<TConfig extends Record<string, unknown>>(
  config: TConfig,
  strategy: OAuthAccountRoutingStrategy,
  profiles: OAuthAccountRoutingProfile[],
): OAuthAccountRoutingConfig<TConfig> {
  if (strategy === 'fixed') {
    const { oauth_account_policy: _removedPolicy, ...rest } = config
    return rest as OAuthAccountRoutingConfig<TConfig>
  }

  const policyProfiles = buildOAuthAccountRoutingProfiles(profiles)
  const policy: OAuthAccountRoutingPolicy = {
    strategy,
    profiles: policyProfiles,
    session_affinity: true,
  }
  if (strategy === 'sticky_failover') {
    const selectedProfileId = String(config.oauth_profile_id || '').trim()
    const anchorProfileId = policyProfiles.some((profile) => profile.profile_id === selectedProfileId)
      ? selectedProfileId
      : policyProfiles.find((profile) => profile.enabled)?.profile_id || policyProfiles[0]?.profile_id
    if (anchorProfileId) {
      policy.anchor_profile_id = anchorProfileId
    }
  }

  return {
    ...config,
    oauth_account_policy: policy,
  } as OAuthAccountRoutingConfig<TConfig>
}

export function patchOAuthSelectedProfile<TConfig extends Record<string, unknown>>(
  config: TConfig,
  profileId: string | undefined,
  availableProfiles?: OAuthAccountRoutingProfile[],
): OAuthAccountRoutingConfig<TConfig> {
  const normalizedProfileId = String(profileId || '').trim() || undefined
  const rawPolicy = isRecord(config.oauth_account_policy) ? config.oauth_account_policy : null
  const strategy = rawPolicy?.strategy as OAuthAccountRoutingStrategy | undefined
  const isSticky = strategy === 'sticky_failover'
  if (isSticky && !normalizedProfileId) {
    const { oauth_account_policy: _removedPolicy, ...rest } = config
    return {
      ...rest,
      oauth_profile_id: undefined,
    } as OAuthAccountRoutingConfig<TConfig>
  }

  let policyProfiles: OAuthAccountRoutingPolicy['profiles'] | undefined
  if (rawPolicy && Array.isArray(availableProfiles)) {
    policyProfiles = buildOAuthAccountRoutingProfiles(availableProfiles)
  } else if (rawPolicy && Array.isArray(rawPolicy.profiles)) {
    policyProfiles = rawPolicy.profiles
      .filter((profile): profile is Record<string, unknown> => isRecord(profile) && Boolean(profile.profile_id))
      .map((profile, index) => ({
        profile_id: String(profile.profile_id),
        enabled: profile.enabled !== false,
        priority: typeof profile.priority === 'number' ? profile.priority : 100 - index,
      }))
  }

  if (isSticky && normalizedProfileId && !policyProfiles?.some((profile) => profile.profile_id === normalizedProfileId)) {
    policyProfiles = [
      ...(policyProfiles || []),
      { profile_id: normalizedProfileId, enabled: true, priority: 100 - (policyProfiles?.length || 0) },
    ]
  }

  return {
    ...config,
    oauth_profile_id: normalizedProfileId,
    ...(rawPolicy
      ? {
          oauth_account_policy: {
            ...rawPolicy,
            ...(policyProfiles ? { profiles: policyProfiles } : {}),
            ...(isSticky ? { anchor_profile_id: normalizedProfileId } : {}),
          } as OAuthAccountRoutingPolicy,
        }
      : {}),
  } as OAuthAccountRoutingConfig<TConfig>
}


export function canonicalizeProcessorForSave<TProcessor extends ProcessorSaveCandidate>(
  processor: TProcessor,
  processorTypes: ProcessorTypeLike[],
): TProcessor {
  const selectedType = processorTypes.find((typeInfo) => getProcessorTypeValue(typeInfo) === processor.processor_type)
  const canonicalType = selectedType?.deprecated_by || processor.processor_type
  const canonicalTypeInfo = processorTypes.find((typeInfo) => getProcessorTypeValue(typeInfo) === canonicalType) || null
  const canonicalSchema = normalizeConfigSchema(canonicalTypeInfo?.config_schema)

  return {
    ...processor,
    processor_type: canonicalType,
    config: applySchemaDefaults(processor.config, canonicalSchema),
  }
}


const DEFAULT_PROCESSOR_SKILLS_CONFIG: ProcessorSkillProfileConfig = {
  enabled: false,
  allowed_skills: [],
}

export function normalizeProcessorSkillName(skillName: string): string {
  return String(skillName || '').trim().replace(/^\/+/, '')
}

function readProcessorSkillList(value: unknown): string[] {
  if (!Array.isArray(value)) return []
  const seen = new Set<string>()
  const result: string[] = []
  for (const item of value) {
    if (typeof item !== 'string') continue
    const name = normalizeProcessorSkillName(item)
    if (!name || seen.has(name)) continue
    seen.add(name)
    result.push(name)
  }
  return result
}

export function getProcessorSkillProfile(config: Record<string, unknown> | null | undefined): ProcessorSkillProfileConfig {
  const raw = isRecord(config?.skills) ? config.skills as Record<string, unknown> : {}
  return {
    ...DEFAULT_PROCESSOR_SKILLS_CONFIG,
    ...raw,
    enabled: raw.enabled === true,
    allowed_skills: readProcessorSkillList(raw.allowed_skills),
  }
}

export function getProcessorAllowedSkills(config: Record<string, unknown> | null | undefined): string[] {
  return getProcessorSkillProfile(config).allowed_skills || []
}

export function isProcessorSkillActive(
  config: Record<string, unknown> | null | undefined,
  skillName: string,
): boolean {
  const normalized = normalizeProcessorSkillName(skillName)
  if (!normalized) return false
  const profile = getProcessorSkillProfile(config)
  return profile.enabled === true && (profile.allowed_skills || []).includes(normalized)
}

export function patchProcessorSkillBindingConfig<TConfig extends Record<string, unknown>>(
  config: TConfig,
  skillName: string,
  enabled: boolean,
  serverProfile?: ProcessorSkillProfileConfig | null,
): TConfig {
  if (serverProfile && isRecord(serverProfile)) {
    return {
      ...config,
      skills: {
        ...serverProfile,
        allowed_skills: readProcessorSkillList(serverProfile.allowed_skills),
      },
    } as TConfig
  }

  const normalized = normalizeProcessorSkillName(skillName)
  if (!normalized) return { ...config }

  const currentProfile = getProcessorSkillProfile(config)
  const allowed = readProcessorSkillList(currentProfile.allowed_skills)
  const nextAllowed = enabled
    ? allowed.includes(normalized)
      ? allowed
      : [...allowed, normalized]
    : allowed.filter((name) => name !== normalized)

  return {
    ...config,
    skills: {
      ...currentProfile,
      // Runtime treats enabled=true + allowed_skills=[] as an explicit
      // all-skills surface. Removing the final per-skill binding must collapse
      // the processor Skill profile to disabled instead of leaving an empty
      // allowlist that can be interpreted as globally enabled.
      enabled: enabled ? true : nextAllowed.length > 0 && currentProfile.enabled === true,
      allowed_skills: nextAllowed,
    },
  } as TConfig
}


export function patchProcessorSkillBindingsBulkConfig<TConfig extends Record<string, unknown>>(
  config: TConfig,
  skillNames: string[],
  mode: 'enable' | 'disable' | 'replace',
  serverProfile?: ProcessorSkillProfileConfig | null,
): TConfig {
  if (serverProfile && isRecord(serverProfile)) {
    return {
      ...config,
      skills: {
        ...serverProfile,
        allowed_skills: readProcessorSkillList(serverProfile.allowed_skills),
      },
    } as TConfig
  }

  const names = readProcessorSkillList(skillNames)
  const profile = getProcessorSkillProfile(config)
  const current = readProcessorSkillList(profile.allowed_skills)
  let allowed: string[]
  if (mode === 'replace') {
    allowed = names
  } else if (mode === 'enable') {
    allowed = [...current]
    for (const name of names) {
      if (!allowed.includes(name)) allowed.push(name)
    }
  } else {
    const disabled = new Set(names)
    allowed = current.filter((name) => !disabled.has(name))
  }

  return {
    ...config,
    skills: {
      ...profile,
      enabled: allowed.length > 0,
      allowed_skills: allowed,
    },
  } as TConfig
}
