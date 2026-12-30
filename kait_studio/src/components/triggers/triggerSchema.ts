import type { Trigger, TriggerConfig, TriggerType } from '../../api/client'
import { DEFAULT_LOCALE, resolveLocale, translate, useLocaleStore, type Locale } from '../../locales'

export type CanonicalTriggerType = 'api' | 'schedule' | 'event_bus' | 'webhook'
export type ScheduleKind = 'cron' | 'interval'
export type RuntimeWakeFallback = 'new_execution' | 'fail_closed'
export type TriggerSessionBindingMode = 'new' | 'explicit' | 'named'
export type TriggerSessionReusePolicy = 'skip_if_active' | 'allow_parallel'

export interface TriggerFormState {
  trigger_id: string
  type: CanonicalTriggerType
  enabled: boolean
  max_invocations: string
  remaining_invocations: string
  start_node_id: string
  config_preset_id: string
  session_id: string
  world_session_id: string
  session_binding_mode: TriggerSessionBindingMode
  named_session_name: string
  named_session_display_name: string
  named_session_reuse_policy: TriggerSessionReusePolicy
  named_session_create_if_missing: boolean
  runtime_wake_enabled: boolean
  runtime_wake_target_execution_id: string
  runtime_wake_fallback: RuntimeWakeFallback
  schedule_kind: ScheduleKind
  cron: string
  interval_seconds: string
  timezone: string
  topic: string
  secret: string
  signature_header: string
  signature_algorithm: string
  input_payload_text: string
}

export interface TriggerInvocationLimitState {
  limited: boolean
  maxInvocations: number | null
  remainingInvocations: number | null
  exhausted: boolean
}

export interface TriggerValidationMessages {
  triggerIdRequired: string
  cronRequired: string
  intervalSecondsInvalid: string
  maxInvocationsInvalid: string
  eventBusTopicRequired: string
  inputPayloadObjectRequired: string
  inputPayloadJsonInvalid: string
  runtimeWakeTargetRequired: string
  namedSessionNameRequired: string
}

export interface DraftTriggerDefinitionOptions {
  triggerId: string
  type?: CanonicalTriggerType
  enabled?: boolean
  startNodeId?: string | null
  currentSessionId?: string | null
}

const DEFAULT_SIGNATURE_HEADER = 'X-Webhook-Signature'
const DEFAULT_SIGNATURE_ALGORITHM = 'sha256'
const TRIGGER_TRUE_VALUES = new Set(['1', 'true', 'on', 'yes', 'enabled'])
const TRIGGER_FALSE_VALUES = new Set(['0', 'false', 'off', 'no', 'disabled'])

const getActiveLocale = (): Locale => {
  try {
    return resolveLocale(useLocaleStore.getState().locale, DEFAULT_LOCALE)
  } catch {
    return DEFAULT_LOCALE
  }
}

export const getDefaultTriggerValidationMessages = (
  locale: Locale = getActiveLocale()
): TriggerValidationMessages => ({
  triggerIdRequired: translate('triggerPanel.validation.triggerIdRequired', locale),
  cronRequired: translate('triggerPanel.validation.cronRequired', locale),
  intervalSecondsInvalid: translate('triggerPanel.validation.intervalSecondsInvalid', locale),
  maxInvocationsInvalid: translate('triggerPanel.validation.maxInvocationsInvalid', locale),
  eventBusTopicRequired: translate('triggerPanel.validation.eventBusTopicRequired', locale),
  inputPayloadObjectRequired: translate('triggerPanel.validation.inputPayloadObjectRequired', locale),
  inputPayloadJsonInvalid: translate('triggerPanel.validation.inputPayloadJsonInvalid', locale),
  runtimeWakeTargetRequired: translate('triggerPanel.validation.runtimeWakeTargetRequired', locale),
  namedSessionNameRequired: translate('triggerPanel.validation.namedSessionNameRequired' as any, locale),
})

const normalizePositiveInteger = (value: unknown): number | null => {
  if (typeof value === 'number' && Number.isFinite(value) && value > 0) return Math.trunc(value)
  if (typeof value !== 'string') return null
  const raw = value.trim()
  if (!raw) return null
  const parsed = Number(raw)
  if (!Number.isFinite(parsed) || parsed <= 0) return null
  return Math.trunc(parsed)
}

const normalizeNonNegativeInteger = (value: unknown): number | null => {
  if (typeof value === 'number' && Number.isFinite(value) && value >= 0) return Math.trunc(value)
  if (typeof value !== 'string') return null
  const raw = value.trim()
  if (!raw) return null
  const parsed = Number(raw)
  if (!Number.isFinite(parsed) || parsed < 0) return null
  return Math.trunc(parsed)
}

export const resolveTriggerInvocationLimitState = (
  trigger: Pick<Trigger, 'max_invocations' | 'remaining_invocations'>,
  status?: Pick<Trigger, 'max_invocations' | 'remaining_invocations' | 'is_exhausted'> | null
): TriggerInvocationLimitState => {
  const maxInvocations = normalizePositiveInteger(status?.max_invocations ?? trigger.max_invocations)
  if (!maxInvocations) {
    return {
      limited: false,
      maxInvocations: null,
      remainingInvocations: null,
      exhausted: false,
    }
  }

  const normalizedRemaining = normalizeNonNegativeInteger(
    status?.remaining_invocations ?? trigger.remaining_invocations
  )
  const remainingInvocations = normalizedRemaining == null
    ? maxInvocations
    : Math.max(0, Math.min(normalizedRemaining, maxInvocations))
  const exhausted = Boolean(status?.is_exhausted) || remainingInvocations <= 0

  return {
    limited: true,
    maxInvocations,
    remainingInvocations,
    exhausted,
  }
}

const normalizeTriggerType = (type: unknown): CanonicalTriggerType => {
  const raw = String(type || '').trim().toLowerCase()
  if (raw === 'event') return 'event_bus'
  if (raw === 'api' || raw === 'schedule' || raw === 'event_bus' || raw === 'webhook') return raw
  return 'api'
}

const normalizeScheduleKind = (config: TriggerConfig): ScheduleKind => {
  const raw = String(config.schedule_kind || '').trim().toLowerCase()
  if (raw === 'interval') return 'interval'
  if (raw === 'cron') return 'cron'
  return normalizePositiveInteger(config.interval_seconds) ? 'interval' : 'cron'
}

const parsePayloadFromText = (text: string): Record<string, unknown> => {
  if (!text.trim()) return {}
  try {
    const parsed = JSON.parse(text)
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed)
      ? (parsed as Record<string, unknown>)
      : {}
  } catch {
    return {}
  }
}

const ensureConfig = (config: unknown): TriggerConfig =>
  config && typeof config === 'object' && !Array.isArray(config) ? (config as TriggerConfig) : {}

const normalizeTriggerEnabled = (value: unknown): boolean => {
  if (typeof value === 'boolean') return value
  if (typeof value === 'number' && Number.isFinite(value)) return value !== 0
  if (typeof value === 'string') {
    const raw = value.trim().toLowerCase()
    if (!raw) return true
    if (TRIGGER_TRUE_VALUES.has(raw)) return true
    if (TRIGGER_FALSE_VALUES.has(raw)) return false
  }
  return true
}

export const normalizeTrigger = (trigger: Trigger): Trigger => {
  const type = normalizeTriggerType(trigger.type)
  const config = ensureConfig(trigger.config)
  const normalizedConfig: TriggerConfig = { ...config }
  const invocationState = resolveTriggerInvocationLimitState(trigger)

  if (typeof normalizedConfig.start_node_id === 'string') {
    const trimmed = normalizedConfig.start_node_id.trim()
    if (trimmed) normalizedConfig.start_node_id = trimmed
    else delete normalizedConfig.start_node_id
  }

  if (typeof normalizedConfig.config_preset_id === 'string') {
    const trimmed = normalizedConfig.config_preset_id.trim()
    if (trimmed) normalizedConfig.config_preset_id = trimmed
    else delete normalizedConfig.config_preset_id
  }

  if (!normalizedConfig.input_payload || typeof normalizedConfig.input_payload !== 'object') {
    normalizedConfig.input_payload = {}
  }

  if (type === 'schedule') {
    normalizedConfig.schedule_kind = normalizeScheduleKind(normalizedConfig)
    if (normalizedConfig.schedule_kind === 'interval') {
      const intervalSeconds = normalizePositiveInteger(normalizedConfig.interval_seconds)
      if (intervalSeconds) normalizedConfig.interval_seconds = intervalSeconds
      else delete normalizedConfig.interval_seconds
      delete normalizedConfig.cron
    } else {
      const cron = typeof normalizedConfig.cron === 'string' ? normalizedConfig.cron.trim() : ''
      if (cron) normalizedConfig.cron = cron
      else delete normalizedConfig.cron
      delete normalizedConfig.interval_seconds
    }

    if (typeof normalizedConfig.timezone === 'string') {
      const timezone = normalizedConfig.timezone.trim()
      if (timezone) normalizedConfig.timezone = timezone
      else delete normalizedConfig.timezone
    }
  }

  if (type === 'event_bus') {
    if (typeof normalizedConfig.topic === 'string') {
      const topic = normalizedConfig.topic.trim()
      if (topic) normalizedConfig.topic = topic
      else delete normalizedConfig.topic
    }
  }

  if (type === 'webhook') {
    if (typeof normalizedConfig.secret === 'string') {
      const secret = normalizedConfig.secret.trim()
      if (!secret) delete normalizedConfig.secret
      else normalizedConfig.secret = secret
    }

    const signatureHeader =
      typeof normalizedConfig.signature_header === 'string' && normalizedConfig.signature_header.trim()
        ? normalizedConfig.signature_header.trim()
        : DEFAULT_SIGNATURE_HEADER
    const signatureAlgorithm =
      typeof normalizedConfig.signature_algorithm === 'string' && normalizedConfig.signature_algorithm.trim()
        ? normalizedConfig.signature_algorithm.trim().toLowerCase()
        : DEFAULT_SIGNATURE_ALGORITHM

    normalizedConfig.signature_header = signatureHeader
    normalizedConfig.signature_algorithm = signatureAlgorithm
  }

  return {
    ...trigger,
    type,
    enabled: normalizeTriggerEnabled(trigger.enabled),
    ...(invocationState.limited
      ? {
          max_invocations: invocationState.maxInvocations,
          remaining_invocations: invocationState.remainingInvocations,
          is_exhausted: invocationState.exhausted,
        }
      : {
          max_invocations: null,
          remaining_invocations: null,
          is_exhausted: false,
        }),
    config: normalizedConfig,
  }
}


const normalizeSessionReusePolicy = (value: unknown): TriggerSessionReusePolicy => {
  const raw = String(value || '').trim().toLowerCase().replace(/-/g, '_')
  return raw === 'allow_parallel' || raw === 'parallel' ? 'allow_parallel' : 'skip_if_active'
}

const normalizeSessionBindingMode = (value: unknown): TriggerSessionBindingMode => {
  const raw = String(value || '').trim().toLowerCase().replace(/-/g, '_')
  if (raw === 'explicit' || raw === 'session' || raw === 'existing_session') return 'explicit'
  if (raw === 'named' || raw === 'named_session' || raw === 'continuation' || raw === 'dedicated') return 'named'
  return 'new'
}

const resolveSessionBindingConfig = (config: TriggerConfig): Record<string, unknown> => {
  const binding = config.session_binding
  return binding && typeof binding === 'object' && !Array.isArray(binding)
    ? (binding as Record<string, unknown>)
    : {}
}

const resolveRuntimeWakeFallback = (value: unknown): RuntimeWakeFallback => {
  const raw = String(value || '').trim().toLowerCase()
  return raw === 'fail_closed' ? 'fail_closed' : 'new_execution'
}

const resolveRuntimeWakeConfig = (config: TriggerConfig): Record<string, unknown> => {
  const runtimeWake = config.runtime_wake
  return runtimeWake && typeof runtimeWake === 'object' && !Array.isArray(runtimeWake)
    ? (runtimeWake as Record<string, unknown>)
    : {}
}

export const buildTriggerFormState = (trigger: Trigger): TriggerFormState => {
  const normalized = normalizeTrigger(trigger)
  const config = ensureConfig(normalized.config)
  const payload = config.input_payload && typeof config.input_payload === 'object' ? config.input_payload : {}
  const sessionBinding = resolveSessionBindingConfig(config)
  const rawSessionBindingMode = normalizeSessionBindingMode(sessionBinding.mode)
  const explicitSessionId =
    typeof config.session_id === 'string'
      ? config.session_id
      : typeof payload.session_id === 'string'
        ? payload.session_id
        : ''
  const sessionBindingMode: TriggerSessionBindingMode =
    rawSessionBindingMode === 'named' ? 'named' : explicitSessionId ? 'explicit' : rawSessionBindingMode
  const runtimeWake = resolveRuntimeWakeConfig(config)
  const runtimeWakeMode = String(runtimeWake.mode || '').trim().toLowerCase()
  const runtimeWakeTargetExecutionId =
    typeof runtimeWake.target_execution_id === 'string'
      ? runtimeWake.target_execution_id
      : typeof runtimeWake.execution_id === 'string'
        ? runtimeWake.execution_id
        : ''

  const invocationState = resolveTriggerInvocationLimitState(normalized)

  return {
    trigger_id: normalized.trigger_id || '',
    type: normalizeTriggerType(normalized.type),
    enabled: normalized.enabled !== false,
    max_invocations: invocationState.maxInvocations == null ? '' : String(invocationState.maxInvocations),
    remaining_invocations: invocationState.remainingInvocations == null ? '' : String(invocationState.remainingInvocations),
    start_node_id: typeof config.start_node_id === 'string' ? config.start_node_id : '',
    config_preset_id: typeof config.config_preset_id === 'string' ? config.config_preset_id : '',
    session_id: explicitSessionId,
    world_session_id:
      typeof config.world_session_id === 'string'
        ? config.world_session_id
        : typeof payload.world_session_id === 'string'
          ? payload.world_session_id
          : '',
    session_binding_mode: sessionBindingMode,
    named_session_name: typeof sessionBinding.name === 'string' ? sessionBinding.name : '',
    named_session_display_name:
      typeof sessionBinding.display_name === 'string' ? sessionBinding.display_name : '',
    named_session_reuse_policy: normalizeSessionReusePolicy(sessionBinding.reuse_policy),
    named_session_create_if_missing: sessionBinding.create_if_missing === false ? false : true,
    runtime_wake_enabled: runtimeWakeMode === 'existing_execution',
    runtime_wake_target_execution_id: runtimeWakeTargetExecutionId,
    runtime_wake_fallback: resolveRuntimeWakeFallback(runtimeWake.fallback),
    schedule_kind: normalizeScheduleKind(config),
    cron: typeof config.cron === 'string' ? config.cron : '',
    interval_seconds:
      config.interval_seconds === undefined || config.interval_seconds === null
        ? ''
        : String(config.interval_seconds),
    timezone: typeof config.timezone === 'string' ? config.timezone : '',
    topic: typeof config.topic === 'string' ? config.topic : '',
    secret: typeof config.secret === 'string' ? config.secret : '',
    signature_header:
      typeof config.signature_header === 'string' && config.signature_header
        ? config.signature_header
        : DEFAULT_SIGNATURE_HEADER,
    signature_algorithm:
      typeof config.signature_algorithm === 'string' && config.signature_algorithm
        ? config.signature_algorithm
        : DEFAULT_SIGNATURE_ALGORITHM,
    input_payload_text: JSON.stringify(payload, null, 2),
  }
}

export const validateTriggerForm = (
  form: TriggerFormState,
  messages: TriggerValidationMessages = getDefaultTriggerValidationMessages()
): string[] => {
  const errors: string[] = []
  const triggerId = form.trigger_id.trim()
  if (!triggerId) {
    errors.push(messages.triggerIdRequired)
  }

  if (form.type === 'schedule') {
    if (form.schedule_kind === 'cron') {
      if (!form.cron.trim()) {
        errors.push(messages.cronRequired)
      }
    } else {
      const intervalSeconds = normalizePositiveInteger(form.interval_seconds)
      if (!intervalSeconds) {
        errors.push(messages.intervalSecondsInvalid)
      }
    }
  }

  if (form.max_invocations.trim().length > 0 && !normalizePositiveInteger(form.max_invocations)) {
    errors.push(messages.maxInvocationsInvalid)
  }

  if (form.type === 'event_bus' && !form.topic.trim()) {
    errors.push(messages.eventBusTopicRequired)
  }

  if (form.session_binding_mode === 'named' && !form.named_session_name.trim()) {
    errors.push(messages.namedSessionNameRequired)
  }

  if (form.runtime_wake_enabled && !form.runtime_wake_target_execution_id.trim()) {
    errors.push(messages.runtimeWakeTargetRequired)
  }

  try {
    const parsed = JSON.parse(form.input_payload_text || '{}')
    if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) {
      errors.push(messages.inputPayloadObjectRequired)
    }
  } catch {
    errors.push(messages.inputPayloadJsonInvalid)
  }

  return errors
}

export const buildDraftTriggerDefinition = ({
  triggerId,
  type = 'api',
  enabled = true,
  startNodeId,
  currentSessionId,
}: DraftTriggerDefinitionOptions): Trigger => {
  const inputPayload: Record<string, unknown> = {}
  const config: TriggerConfig = {
    input_payload: inputPayload,
  }

  const normalizedStartNodeId = typeof startNodeId === 'string' ? startNodeId.trim() : ''
  if (normalizedStartNodeId) {
    config.start_node_id = normalizedStartNodeId
  }

  const normalizedCurrentSessionId = typeof currentSessionId === 'string' ? currentSessionId.trim() : ''
  if (normalizedCurrentSessionId) {
    config.session_id = normalizedCurrentSessionId
    inputPayload.session_id = normalizedCurrentSessionId
  }

  return normalizeTrigger({
    trigger_id: triggerId.trim(),
    type: type as TriggerType,
    enabled,
    config,
  })
}

export const toTriggerDefinition = (form: TriggerFormState): Trigger => {
  const payload = parsePayloadFromText(form.input_payload_text)
  const config: TriggerConfig = {
    input_payload: payload,
  }

  const startNodeId = form.start_node_id.trim()
  if (startNodeId) config.start_node_id = startNodeId

  // Per-execution processor config preset: never applied to a runtime wake of
  // an already running execution, so a wake trigger does not store one.
  const configPresetId = form.runtime_wake_enabled
    ? ''
    : (form.config_preset_id ?? '').trim()
  if (configPresetId) config.config_preset_id = configPresetId

  const sessionId = form.session_id.trim()
  if (form.session_binding_mode === 'named') {
    const name = form.named_session_name.trim()
    if (name) {
      const displayName = form.named_session_display_name.trim()
      config.session_binding = {
        mode: 'named',
        name,
        ...(displayName ? { display_name: displayName } : {}),
        reuse_policy: form.named_session_reuse_policy,
        create_if_missing: form.named_session_create_if_missing,
      }
    }
    delete payload.session_id
  } else if (form.session_binding_mode === 'explicit' && sessionId) {
    config.session_id = sessionId
    config.session_binding = {
      mode: 'explicit',
      session_id: sessionId,
      reuse_policy: form.named_session_reuse_policy,
    }
    if (typeof payload.session_id !== 'string') {
      payload.session_id = sessionId
    }
  } else {
    config.session_binding = {
      mode: 'new',
      reuse_policy: form.named_session_reuse_policy,
    }
    delete payload.session_id
  }

  const worldSessionId = form.world_session_id.trim()
  if (worldSessionId) {
    config.world_session_id = worldSessionId
    if (typeof payload.world_session_id !== 'string') {
      payload.world_session_id = worldSessionId
    }
  }

  const runtimeWakeTargetExecutionId = form.runtime_wake_target_execution_id.trim()
  if (form.runtime_wake_enabled && runtimeWakeTargetExecutionId) {
    config.runtime_wake = {
      mode: 'existing_execution',
      target_execution_id: runtimeWakeTargetExecutionId,
      fallback: form.runtime_wake_fallback,
    }
  }

  if (form.type === 'schedule') {
    config.schedule_kind = form.schedule_kind
    if (form.schedule_kind === 'cron') {
      const cron = form.cron.trim()
      if (cron) config.cron = cron
    } else {
      const intervalSeconds = normalizePositiveInteger(form.interval_seconds)
      if (intervalSeconds) config.interval_seconds = intervalSeconds
    }

    const timezone = form.timezone.trim()
    if (timezone) config.timezone = timezone
  }

  if (form.type === 'event_bus') {
    const topic = form.topic.trim()
    if (topic) config.topic = topic
  }

  if (form.type === 'webhook') {
    const secret = form.secret.trim()
    if (secret) config.secret = secret
    config.signature_header = form.signature_header.trim() || DEFAULT_SIGNATURE_HEADER
    config.signature_algorithm = form.signature_algorithm.trim().toLowerCase() || DEFAULT_SIGNATURE_ALGORITHM
  }

  const maxInvocations = normalizePositiveInteger(form.max_invocations)
  const remainingInvocations = normalizeNonNegativeInteger(form.remaining_invocations)
  const nextRemainingInvocations = maxInvocations
    ? (
        form.enabled && remainingInvocations !== null && remainingInvocations <= 0
          ? maxInvocations
          : remainingInvocations == null ? maxInvocations : remainingInvocations
      )
    : null

  return normalizeTrigger({
    trigger_id: form.trigger_id.trim(),
    type: form.type as TriggerType,
    enabled: form.enabled,
    ...(maxInvocations
      ? {
          max_invocations: maxInvocations,
          remaining_invocations: nextRemainingInvocations,
        }
      : {
          max_invocations: null,
          remaining_invocations: null,
        }),
    config,
  })
}
