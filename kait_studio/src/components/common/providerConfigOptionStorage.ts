export type ProviderConfigCondition = {
  field: string
  value?: unknown
  values?: unknown[]
}

export type ProviderConfigNestedOption = {
  key: string
  default?: unknown
}

export type ProviderConfigOptionStorage = {
  key: string
  type?: string
  storage_scope?: 'root' | string
  nested_options?: ProviderConfigNestedOption[]
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function isOpenAiConfig(config: Record<string, unknown>) {
  return ['openai', 'openai-codex', 'openai-codex-oauth'].includes(String(config.provider || ''))
}

/** Both inspector and node picker must see the legacy switch the provider would read. */
export function processorReasoning(config: Record<string, unknown>): Record<string, unknown> | undefined {
  const block = isRecord(config.reasoning) ? config.reasoning : undefined
  if (!isOpenAiConfig(config)) return block
  const nested = isRecord(config.config) ? config.config : {}
  const next = { ...(block ?? (isRecord(nested.reasoning) ? nested.reasoning : {})) }
  if (next.effort === undefined && typeof config.reasoning_effort === 'string') next.effort = config.reasoning_effort
  if (next.show_reasoning === undefined && typeof config.show_reasoning === 'boolean') next.show_reasoning = config.show_reasoning
  for (const scope of [config, nested, block, config.responses, nested.reasoning, nested.responses]) {
    if (!isRecord(scope)) continue
    const legacy = scope.persistent ?? scope.persistent_reasoning
    if (typeof legacy === 'boolean' || isRecord(legacy)) {
      next.persistent = legacy
      break
    }
  }
  return next
}

function withoutSwitches<T extends Record<string, unknown>>(source: T) {
  const next = { ...source }
  delete next.persistent
  delete next.persistent_reasoning
  return next
}

/** Only a deliberate processor edit retires old aliases. Never mutate a cached config. */
export function withProcessorReasoning<T extends Record<string, unknown>>(config: T, value: Record<string, unknown>): T {
  if (!isOpenAiConfig(config)) return { ...config, reasoning: value }
  const next = withoutSwitches(config)
  syncOpenAiReasoningAliases(next, value)
  return { ...next, reasoning: value }
}

// Only write to the fresh root copy; nested blocks may still be shared with the editor.
function syncOpenAiReasoningAliases(next: Record<string, unknown>, value: Record<string, unknown>) {
  if (isRecord(next.responses)) next.responses = withoutSwitches(next.responses)
  if (isRecord(next.config)) {
    const nested = withoutSwitches(next.config)
    for (const key of ['reasoning', 'responses']) {
      if (isRecord(nested[key])) nested[key] = withoutSwitches(nested[key])
    }
    next.config = nested
  }
  if ('reasoning_effort' in next) next.reasoning_effort = value.effort
  if ('show_reasoning' in next && typeof value.show_reasoning === 'boolean') next.show_reasoning = value.show_reasoning
}

export function readProviderConfigOptionValue(
  config: Record<string, unknown>,
  option: ProviderConfigOptionStorage,
): unknown {
  if (option.key === 'reasoning' && isOpenAiConfig(config)) return processorReasoning(config)
  if (option.type !== 'nested_config' || option.storage_scope !== 'root') {
    return config[option.key]
  }

  const nestedCandidate = config[option.key]
  const legacyNested: Record<string, unknown> = isRecord(nestedCandidate) ? nestedCandidate : {}
  const projected: Record<string, unknown> = {}
  for (const nestedOption of option.nested_options || []) {
    if (Object.prototype.hasOwnProperty.call(config, nestedOption.key)) {
      projected[nestedOption.key] = config[nestedOption.key]
    } else if (Object.prototype.hasOwnProperty.call(legacyNested, nestedOption.key)) {
      projected[nestedOption.key] = legacyNested[nestedOption.key]
    }
  }
  return projected
}

/** Migrate the old independent switch on display/edit, without rewriting saved processors on read. */
export function reasoningSelection(value: Record<string, unknown>, supportsPersistent: boolean): Record<string, unknown> {
  if (!supportsPersistent && value.effort !== 'persistent') return { ...value }
  const { persistent, persistent_reasoning: alias, ...next } = value
  const legacy = persistent ?? alias
  if (supportsPersistent && (legacy === true || (isRecord(legacy) && legacy.enabled !== false))) {
    next.effort = 'persistent'
    if (isRecord(legacy) && legacy.persistent_deadline_continuations !== undefined) {
      next.persistent_deadline_continuations ??= legacy.persistent_deadline_continuations
    }
  } else if (!supportsPersistent && next.effort === 'persistent') {
    delete next.effort
  }
  return next
}

export function updateReasoningSelection(
  value: Record<string, unknown>, key: string, choice: unknown, supportsPersistent: boolean,
): Record<string, unknown> {
  const next = reasoningSelection(value, supportsPersistent)
  next[key] = choice
  if (key === 'effort' || key === 'show_reasoning') {
    const enabled = key === 'effort' ? choice !== 'none' : choice === true
    next.show_reasoning = enabled
    if ('enabled' in next) next.enabled = enabled
    if (next.effort === 'persistent' && (next.mode === 'ultra' || next.mode === 'pro')) delete next.mode
  }
  return next
}

export function resolveProviderNestedConfigEffectiveValue(
  value: Record<string, unknown> | undefined,
  nestedOptions: ProviderConfigNestedOption[] | undefined,
): Record<string, unknown> {
  const effectiveValue: Record<string, unknown> = { ...(value || {}) }
  for (const nestedOption of nestedOptions || []) {
    if (effectiveValue[nestedOption.key] === undefined && nestedOption.default !== undefined) {
      effectiveValue[nestedOption.key] = nestedOption.default
    }
  }
  return effectiveValue
}

export function matchesProviderConfigCondition(
  config: Record<string, unknown>,
  condition: ProviderConfigCondition | undefined,
): boolean {
  if (!condition) return true
  const currentValue = config[condition.field]
  if (Array.isArray(condition.values)) return condition.values.includes(currentValue)
  return currentValue === condition.value
}

export function hasConfiguredProviderOptionValue(value: unknown): boolean {
  if (typeof value === 'boolean') return value
  if (typeof value === 'number') return Number.isFinite(value) && value > 0
  if (typeof value === 'string') return value.trim().length > 0
  return value !== undefined && value !== null
}

export function applyProviderConfigOptionValue<TConfig extends Record<string, unknown>>(
  config: TConfig,
  option: ProviderConfigOptionStorage,
  value: unknown,
): TConfig {
  if (option.key === 'reasoning' && isOpenAiConfig(config) && isRecord(value)) {
    return withProcessorReasoning(config, value)
  }
  if (option.type !== 'nested_config' || option.storage_scope !== 'root' || !isRecord(value)) {
    return { ...config, [option.key]: value } as TConfig
  }

  const nextConfig: Record<string, unknown> = { ...config }
  delete nextConfig[option.key]
  for (const nestedOption of option.nested_options || []) {
    if (!Object.prototype.hasOwnProperty.call(value, nestedOption.key)) continue
    const nestedValue = value[nestedOption.key]
    if (nestedValue === undefined) {
      delete nextConfig[nestedOption.key]
    } else {
      nextConfig[nestedOption.key] = nestedValue
    }
  }
  return nextConfig as TConfig
}


const PROVIDER_SCOPED_CONNECTION_KEYS = [
  'model',
  'model_override',
  'auth_mode',
  'oauth_profile_id',
  'oauth_account_policy',
  'api_key',
  'api_key_env',
  'base_url',
  'upstream_provider',
  'upstream_model',
  'service_tier',
  'codex_fast_mode',
] as const

const SHARED_LLM_CONFIG_KEYS = [
  'provider',
  'system_prompt',
  'user_prompt',
  'tools',
  'allowed_tools',
  'tool_choice',
  'enable_tool_recursion',
  'max_iterations',
  'temperature',
  'top_p',
  'top_k',
  'max_tokens',
  'max_input_tokens',
  'max_output_tokens',
  'output_token_limit',
  'input_token_limit',
  'context_window',
  'share_context',
  'control_mode',
  'error_handling',
  'retry_count',
  'multimodal',
  'media_resolution',
  'schema_version',
  'skill_filter',
  'generate',
  'workspace_filter',
  'ai_profile_filter',
  'filesystem_filter',
  'corpus_filter',
  'skill_context_filter',
  'tool_exposure_policy',
] as const

function collectProviderOwnedConfigKeys(
  options: readonly ProviderConfigOptionStorage[] | undefined,
  into: Set<string>,
): void {
  for (const option of options || []) {
    if (option.key) into.add(option.key)
    if (option.type === 'nested_config' && option.storage_scope === 'root') {
      for (const nestedOption of option.nested_options || []) {
        if (nestedOption.key) into.add(nestedOption.key)
      }
    }
  }
}

/**
 * Build the next LLM config when the selected provider changes.
 *
 * Credentials, endpoint overrides, auth/account selection, and model routing
 * belong to the provider that produced them. Carrying those fields across a
 * provider switch can send a valid key to the previous provider's custom
 * gateway (or vice versa). Shared prompts, tools, and token limits stay.
 * Sampling fields are not assumed portable: only keys owned by the next
 * provider schema, or the small shared runtime set, survive the switch.
 */
export function replaceLlmProviderConfig<TConfig extends Record<string, unknown>>(
  config: TConfig,
  nextProvider: string,
  options?: {
    previousOwnedKeys?: readonly string[]
    nextConfigOptions?: readonly ProviderConfigOptionStorage[]
  },
): TConfig {
  const nextConfig: Record<string, unknown> = { ...config }
  for (const key of PROVIDER_SCOPED_CONNECTION_KEYS) {
    delete nextConfig[key]
  }

  const nextOwnedKeys = new Set<string>(SHARED_LLM_CONFIG_KEYS)
  collectProviderOwnedConfigKeys(options?.nextConfigOptions, nextOwnedKeys)
  const hasNextSchema = (options?.nextConfigOptions?.length || 0) > 0
  if (hasNextSchema) {
    for (const key of Object.keys(nextConfig)) {
      if (!nextOwnedKeys.has(key)) delete nextConfig[key]
    }
  } else {
    for (const key of options?.previousOwnedKeys || []) {
      if (!nextOwnedKeys.has(key)) delete nextConfig[key]
    }
  }

  nextConfig.provider = nextProvider
  nextConfig.model = ''
  return nextConfig as TConfig
}
