import apiClient, { type UserEnvVariable } from '../api/client'
import { SyncAction, SyncTarget, type SyncActionType, type SyncTargetType } from './eventBus'
import type { RealtimeActivityConnectorOptions } from './realtimeActivity.contracts'

const REALTIME_ACTIVITY_ENV_KEY = 'REALTIME_ACTIVITY_CONFIG'

export const ALL_REALTIME_TARGETS: readonly SyncTargetType[] = Object.freeze(
  Object.values(SyncTarget) as SyncTargetType[]
)

export const ALL_REALTIME_ACTIONS: readonly SyncActionType[] = Object.freeze(
  Object.values(SyncAction) as SyncActionType[]
)

const DEFAULT_ALLOWED_ACTIONS: readonly SyncActionType[] = Object.freeze([
  SyncAction.CREATED,
  SyncAction.UPDATED,
  SyncAction.DELETED,
])

export interface RealtimeActivityConfig {
  enabled: boolean
  include_completion_events: boolean
  include_resource_updates: boolean
  include_alert_events: boolean
  enable_native_notification: boolean
  request_permission_on_start: boolean
  native_notification_background_only: boolean
  allowed_targets: SyncTargetType[]
  allowed_actions: SyncActionType[]
}

const DEFAULT_CONFIG: RealtimeActivityConfig = {
  enabled: true,
  include_completion_events: true,
  include_resource_updates: false,
  include_alert_events: false,
  enable_native_notification: true,
  request_permission_on_start: true,
  native_notification_background_only: true,
  allowed_targets: [...ALL_REALTIME_TARGETS],
  allowed_actions: [...DEFAULT_ALLOWED_ACTIONS],
}

function parseBoolean(value: unknown, fallback: boolean): boolean {
  return typeof value === 'boolean' ? value : fallback
}

function normalizeTargetList(value: unknown): SyncTargetType[] {
  if (!Array.isArray(value)) return [...ALL_REALTIME_TARGETS]
  const allowed = new Set<SyncTargetType>(ALL_REALTIME_TARGETS)
  const deduped: SyncTargetType[] = []
  for (const item of value) {
    if (typeof item !== 'string') continue
    if (!allowed.has(item as SyncTargetType)) continue
    if (deduped.includes(item as SyncTargetType)) continue
    deduped.push(item as SyncTargetType)
  }
  return deduped.length > 0 ? deduped : [...ALL_REALTIME_TARGETS]
}

function normalizeActionList(value: unknown): SyncActionType[] {
  if (!Array.isArray(value)) return [...DEFAULT_ALLOWED_ACTIONS]
  const allowed = new Set<SyncActionType>(ALL_REALTIME_ACTIONS)
  const deduped: SyncActionType[] = []
  for (const item of value) {
    if (typeof item !== 'string') continue
    if (!allowed.has(item as SyncActionType)) continue
    if (deduped.includes(item as SyncActionType)) continue
    deduped.push(item as SyncActionType)
  }
  return deduped.length > 0 ? deduped : [...DEFAULT_ALLOWED_ACTIONS]
}

function asRecord(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return {}
  return value as Record<string, unknown>
}

function normalizeConfig(raw: unknown): RealtimeActivityConfig {
  const record = asRecord(raw)
  return {
    enabled: parseBoolean(record.enabled, DEFAULT_CONFIG.enabled),
    include_completion_events: parseBoolean(
      record.include_completion_events,
      DEFAULT_CONFIG.include_completion_events
    ),
    include_resource_updates: parseBoolean(
      record.include_resource_updates,
      DEFAULT_CONFIG.include_resource_updates
    ),
    include_alert_events: parseBoolean(record.include_alert_events, DEFAULT_CONFIG.include_alert_events),
    enable_native_notification: parseBoolean(
      record.enable_native_notification,
      DEFAULT_CONFIG.enable_native_notification
    ),
    request_permission_on_start: parseBoolean(
      record.request_permission_on_start,
      DEFAULT_CONFIG.request_permission_on_start
    ),
    native_notification_background_only: parseBoolean(
      record.native_notification_background_only,
      DEFAULT_CONFIG.native_notification_background_only
    ),
    allowed_targets: normalizeTargetList(record.allowed_targets),
    allowed_actions: normalizeActionList(record.allowed_actions),
  }
}

function getEnvRawValue(variable: UserEnvVariable | undefined): string | null {
  if (!variable) return null
  const valueCandidate = (variable as UserEnvVariable & { value?: string | null }).value
  if (typeof valueCandidate === 'string' && valueCandidate.trim()) {
    return valueCandidate
  }
  if (typeof variable.value_masked === 'string' && variable.value_masked.trim()) {
    return variable.value_masked
  }
  return null
}

export function getDefaultRealtimeActivityConfig(): RealtimeActivityConfig {
  return {
    ...DEFAULT_CONFIG,
    allowed_targets: [...DEFAULT_CONFIG.allowed_targets],
    allowed_actions: [...DEFAULT_CONFIG.allowed_actions],
  }
}

export async function loadRealtimeActivityConfig(): Promise<RealtimeActivityConfig> {
  try {
    const variables = await apiClient.listUserEnv()
    const variable = variables.find((entry) => entry.key === REALTIME_ACTIVITY_ENV_KEY)
    const raw = getEnvRawValue(variable)
    if (!raw) {
      return getDefaultRealtimeActivityConfig()
    }
    const parsed = JSON.parse(raw)
    return normalizeConfig(parsed)
  } catch {
    return getDefaultRealtimeActivityConfig()
  }
}

export async function saveRealtimeActivityConfig(config: RealtimeActivityConfig): Promise<void> {
  const normalized = normalizeConfig(config)
  const payload = {
    value: JSON.stringify(normalized),
    category: 'connectors',
    is_secret: false,
  }

  const variables = await apiClient.listUserEnv()
  const existing = variables.some((entry) => entry.key === REALTIME_ACTIVITY_ENV_KEY)
  if (existing) {
    await apiClient.updateUserEnv(REALTIME_ACTIVITY_ENV_KEY, payload)
    return
  }
  await apiClient.createUserEnv({
    key: REALTIME_ACTIVITY_ENV_KEY,
    ...payload,
  })
}

export function toRealtimeActivityConnectorOptions(
  config: RealtimeActivityConfig
): RealtimeActivityConnectorOptions {
  const normalized = normalizeConfig(config)
  return {
    enabled: normalized.enabled,
    includeCompletions: normalized.include_completion_events,
    includeResourceUpdates: normalized.include_resource_updates,
    includeAlerts: normalized.include_alert_events,
    targetAllowlist: normalized.allowed_targets,
    actionAllowlist: normalized.allowed_actions,
    enableNativeNotification: normalized.enable_native_notification,
    requestPermissionOnStart: normalized.request_permission_on_start,
    nativeNotificationBackgroundOnly: normalized.native_notification_background_only,
  }
}
