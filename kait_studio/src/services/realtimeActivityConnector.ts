import {
  eventBus,
  SyncAction,
  SyncTarget,
  type GlobalSyncEvent,
  type RealtimeAlert,
  type SyncTargetType,
} from './eventBus'
import { translate, useLocaleStore, type TranslationKey } from '../locales'
import {
  REALTIME_ACTIVITY_ACTION_LABEL_KEYS,
  REALTIME_ACTIVITY_ALERT_REASON_LABEL_KEYS,
  REALTIME_ACTIVITY_COMPLETION_DEDUPE_WINDOW_MS,
  REALTIME_ACTIVITY_EVENT_NAMES,
  REALTIME_ACTIVITY_GENERAL_DEDUPE_WINDOW_MS,
  REALTIME_ACTIVITY_NOTIFICATION_TYPES,
  REALTIME_ACTIVITY_TARGET_LABEL_KEYS,
  type RealtimeActivityConnectorOptions,
  type RealtimeActivityEventDetail as RealtimeActivityEventDetailModel,
} from './realtimeActivity.contracts'
import {
  asRealtimeRecord,
  buildCompletionActivityDedupeKey,
  buildNotificationDedupeKey,
  isCompletionEventLike,
  normalizeRealtimeText,
} from './realtimeActivity.identity'

type RealtimeBus = Pick<typeof eventBus, 'subscribeAll' | 'subscribeAlerts'>

export const REALTIME_ACTIVITY_DEDUPE_MAX_ENTRIES = 1000
const REALTIME_ACTIVITY_DEDUPE_LEDGER_TTL_MS = Math.max(
  REALTIME_ACTIVITY_COMPLETION_DEDUPE_WINDOW_MS,
  REALTIME_ACTIVITY_GENERAL_DEDUPE_WINDOW_MS
)
const TARGET_LABELS: Record<SyncTargetType, TranslationKey> = REALTIME_ACTIVITY_TARGET_LABEL_KEYS
const ACTION_LABELS: Record<string, TranslationKey> = REALTIME_ACTIVITY_ACTION_LABEL_KEYS
const ALERT_REASON_LABELS: Record<string, TranslationKey> = REALTIME_ACTIVITY_ALERT_REASON_LABEL_KEYS
const RESOURCE_NAME_KEYS = [
  'name',
  'ai_name',
  'tool_name',
  'processor_name',
  'connector_name',
  'session_name',
  'path',
  'file_path',
  'trigger_id',
  'execution_id',
  'ticket_id',
  'session_id',
]

function t(key: TranslationKey, params?: Record<string, string | number>): string {
  return translate(key, useLocaleStore.getState().locale, params)
}

function isCrudAction(action: string): boolean {
  return action === SyncAction.CREATED || action === SyncAction.UPDATED || action === SyncAction.DELETED
}

function isCompletionEvent(event: GlobalSyncEvent): boolean {
  return isCompletionEventLike(event.eventType, event.data)
}

function resolveActionLabel(action: string, isCompletion: boolean): string {
  if (isCompletion) return t('realtimeActivity.actions.completed')
  return t(ACTION_LABELS[action] || 'realtimeActivity.actions.updated')
}

function resolveTargetLabel(target: SyncTargetType): string {
  const key = TARGET_LABELS[target]
  return key ? t(key) : t('realtimeActivity.unknown')
}

function resolveAlertReasonLabel(reason: string): string {
  const normalized = normalizeRealtimeText(reason).toLowerCase()
  return t(ALERT_REASON_LABELS[normalized] || 'realtimeActivity.alertReasons.general')
}

function resolveResourceLabel(data: Record<string, unknown>, resourceId?: string): string {
  for (const key of RESOURCE_NAME_KEYS) {
    const value = normalizeRealtimeText(data[key])
    if (value) return value
  }
  return normalizeRealtimeText(resourceId) || t('realtimeActivity.unknownResource')
}

function toActivityDetail(event: GlobalSyncEvent): RealtimeActivityEventDetailModel {
  const data = asRealtimeRecord(event.data)
  const completion = isCompletionEvent(event)
  const targetLabel = resolveTargetLabel(event.target)
  const action = normalizeRealtimeText(event.action).toLowerCase() || SyncAction.UPDATED
  const actionLabel = resolveActionLabel(action, completion)
  const resourceLabel = resolveResourceLabel(data, event.resource_id)

  return {
    id: `activity_${Date.now()}_${Math.random().toString(36).slice(2, 10)}`,
    source: 'event',
    notificationType: completion
      ? REALTIME_ACTIVITY_NOTIFICATION_TYPES.COMPLETION
      : REALTIME_ACTIVITY_NOTIFICATION_TYPES.ACTIVITY,
    kind: completion ? 'completion' : 'resource_update',
    target: event.target,
    eventType: normalizeRealtimeText(event.eventType) || 'unknown',
    action,
    title: t('realtimeActivity.templates.title', { target: targetLabel, action: actionLabel }),
    message: t('realtimeActivity.templates.message', { resource: resourceLabel }),
    timestamp: normalizeRealtimeText(event.timestamp) || new Date().toISOString(),
    resourceId: normalizeRealtimeText(event.resource_id) || undefined,
    transport: event.transport,
    data,
  }
}

function toAlertDetail(alert: RealtimeAlert): RealtimeActivityEventDetailModel {
  const targetLabel = resolveTargetLabel(alert.target)
  const data = asRealtimeRecord(alert.data)
  const resourceLabel = resolveResourceLabel(data, alert.resourceId)
  const reasonLabel = resolveAlertReasonLabel(alert.reason)

  return {
    id: alert.id,
    source: 'alert',
    notificationType: REALTIME_ACTIVITY_NOTIFICATION_TYPES.ATTENTION,
    kind: isCompletionEventLike(alert.eventType, data) ? 'completion' : 'resource_update',
    target: alert.target,
    eventType: alert.eventType,
    action: alert.action,
    title: t('realtimeActivity.templates.alertTitle', { target: targetLabel }),
    message: t('realtimeActivity.templates.alertMessage', { resource: resourceLabel, reason: reasonLabel }),
    timestamp: alert.timestamp,
    resourceId: alert.resourceId,
    reason: alert.reason,
    reasonLabel,
    transport: alert.transport,
    data,
  }
}

function dispatchWindowEvent(eventName: string, detail: unknown): void {
  if (typeof window === 'undefined') return
  window.dispatchEvent(new CustomEvent(eventName, { detail }))
}

function dispatchRealtimeActivityEvents(detail: RealtimeActivityEventDetailModel): void {
  dispatchWindowEvent(REALTIME_ACTIVITY_EVENT_NAMES.NOTIFICATION, detail)

  if (detail.source === 'event') {
    dispatchWindowEvent(REALTIME_ACTIVITY_EVENT_NAMES.ACTIVITY, detail)
    if (detail.kind === 'completion') {
      dispatchWindowEvent(REALTIME_ACTIVITY_EVENT_NAMES.COMPLETION, detail)
    }
    return
  }

  dispatchWindowEvent(REALTIME_ACTIVITY_EVENT_NAMES.ALERT, detail)
}

function shouldNotifyInBackground(): boolean {
  if (typeof document === 'undefined') return false
  if (document.visibilityState !== 'visible') return true
  if (typeof document.hasFocus === 'function' && !document.hasFocus()) return true
  return false
}

function canUseNotification(): boolean {
  return (
    typeof window !== 'undefined' &&
    'Notification' in window &&
    typeof Notification !== 'undefined'
  )
}

export function buildCompletionDedupeKey(detail: RealtimeActivityEventDetailModel): string {
  return buildCompletionActivityDedupeKey({
    target: detail.target,
    eventType: detail.eventType,
    resourceId: detail.resourceId,
    data: asRealtimeRecord(detail.data),
  })
}

function shouldNotifyNative(detail: RealtimeActivityEventDetailModel): boolean {
  if (detail.kind !== 'completion' && detail.action === SyncAction.REFRESH) {
    return false
  }
  const data = asRealtimeRecord(detail.data)
  if (detail.target === SyncTarget.SESSIONS) {
    if (detail.kind === 'completion') return data.notify !== false
    return data.notify === true
  }
  return true
}

interface RealtimeActivityDedupeState {
  recentCompletionByKey: Map<string, number>
  recentNotificationByKey: Map<string, number>
  clearOnStop: boolean
}

function createRealtimeActivityDedupeState(clearOnStop = true): RealtimeActivityDedupeState {
  return {
    recentCompletionByKey: new Map<string, number>(),
    recentNotificationByKey: new Map<string, number>(),
    clearOnStop,
  }
}


function shouldSuppressRecentDedupeKey(
  recentByKey: Map<string, number>,
  dedupeKey: string,
  dedupeWindowMs: number,
  now: number
): boolean {
  for (const [key, timestamp] of recentByKey.entries()) {
    if (now - timestamp >= REALTIME_ACTIVITY_DEDUPE_LEDGER_TTL_MS) {
      recentByKey.delete(key)
    }
  }

  const previous = recentByKey.get(dedupeKey)
  if (previous !== undefined && now - previous < dedupeWindowMs) return true

  // Refresh insertion order so the size bound evicts the least-recently observed key.
  recentByKey.delete(dedupeKey)
  recentByKey.set(dedupeKey, now)
  while (recentByKey.size > REALTIME_ACTIVITY_DEDUPE_MAX_ENTRIES) {
    const oldestKey = recentByKey.keys().next().value
    if (typeof oldestKey !== 'string') break
    recentByKey.delete(oldestKey)
  }
  return false
}

export function createRealtimeActivityConnector(
  bus: RealtimeBus = eventBus,
  options: RealtimeActivityConnectorOptions = {},
  dedupeState: RealtimeActivityDedupeState = createRealtimeActivityDedupeState()
): { start: () => () => void; stop: () => void; isStarted: () => boolean } {
  const {
    enabled = true,
    includeResourceUpdates = true,
    includeCompletions = true,
    includeAlerts = true,
    targetAllowlist = [],
    actionAllowlist = [],
    enableNativeNotification = true,
    requestPermissionOnStart = true,
    nativeNotificationBackgroundOnly = true,
  } = options

  let started = false
  let unsubscribers: Array<() => void> = []
  const { recentCompletionByKey, recentNotificationByKey } = dedupeState
  const normalizedTargetAllowlist = new Set<SyncTargetType>(
    targetAllowlist
      .map((target) => normalizeRealtimeText(target) as SyncTargetType)
      .filter((target) => Boolean(target))
  )
  const normalizedActionAllowlist = new Set<string>(
    actionAllowlist
      .map((action) => normalizeRealtimeText(action).toLowerCase())
      .filter((action) => Boolean(action))
  )
  const hasTargetFilter = normalizedTargetAllowlist.size > 0
  const hasActionFilter = normalizedActionAllowlist.size > 0

  const isTargetAllowed = (target: SyncTargetType): boolean => {
    if (!hasTargetFilter) return true
    return normalizedTargetAllowlist.has(target)
  }

  const isActionAllowed = (action: string): boolean => {
    if (!hasActionFilter) return true
    return normalizedActionAllowlist.has(normalizeRealtimeText(action).toLowerCase())
  }

  const shouldDispatchCanonical = (detail: RealtimeActivityEventDetailModel): boolean => {
    if (detail.kind !== 'completion') return true

    const dedupeKey = buildCompletionDedupeKey(detail)
    const suppressed = shouldSuppressRecentDedupeKey(
      recentCompletionByKey,
      dedupeKey,
      REALTIME_ACTIVITY_COMPLETION_DEDUPE_WINDOW_MS,
      Date.now()
    )
    return !suppressed
  }

  const maybeNotifyNative = (detail: RealtimeActivityEventDetailModel): void => {
    if (!enableNativeNotification) return
    if (nativeNotificationBackgroundOnly && !shouldNotifyInBackground()) return
    if (!canUseNotification()) return
    if (Notification.permission !== 'granted') return
    if (!shouldNotifyNative(detail)) return

    const dedupeKey = buildNotificationDedupeKey(detail)
    const dedupeWindowMs =
      detail.kind === 'completion'
        ? REALTIME_ACTIVITY_COMPLETION_DEDUPE_WINDOW_MS
        : REALTIME_ACTIVITY_GENERAL_DEDUPE_WINDOW_MS
    if (
      shouldSuppressRecentDedupeKey(
        recentNotificationByKey,
        dedupeKey,
        dedupeWindowMs,
        Date.now()
      )
    ) {
      return
    }

    try {
      new Notification(`[KAIT] ${detail.title}`, {
        body: detail.message,
        tag: dedupeKey,
      })
    } catch {
      // no-op
    }
  }

  const dispatchAndMaybeNotify = (detail: RealtimeActivityEventDetailModel): void => {
    if (!shouldDispatchCanonical(detail)) return
    dispatchRealtimeActivityEvents(detail)
    maybeNotifyNative(detail)
  }

  const stop = (): void => {
    if (!started) return
    unsubscribers.forEach((unsubscribe) => {
      try {
        unsubscribe()
      } catch {
        // no-op
      }
    })
    unsubscribers = []
    if (dedupeState.clearOnStop) {
      recentCompletionByKey.clear()
      recentNotificationByKey.clear()
    }
    started = false
  }

  const start = (): (() => void) => {
    if (started) return stop
    started = true

    if (
      requestPermissionOnStart &&
      canUseNotification() &&
      Notification.permission === 'default'
    ) {
      try {
        void Notification.requestPermission()
      } catch {
        // no-op
      }
    }

    unsubscribers.push(
      bus.subscribeAll((event) => {
        if (!enabled) return
        if (!isTargetAllowed(event.target)) return

        const action = normalizeRealtimeText(event.action).toLowerCase()
        if (!isActionAllowed(action)) return

        const completion = isCompletionEvent(event)
        if (completion && !includeCompletions) return
        if (!completion) {
          if (!includeResourceUpdates) return
          if (!hasActionFilter && !isCrudAction(action)) return
        }

        const detail = toActivityDetail(event)
        dispatchAndMaybeNotify(detail)
      }),
      bus.subscribeAlerts((alert) => {
        if (!enabled || !includeAlerts) return
        if (!isTargetAllowed(alert.target)) return
        if (!isActionAllowed(alert.action)) return

        const detail = toAlertDetail(alert)
        dispatchAndMaybeNotify(detail)
      })
    )

    return stop
  }

  return {
    start,
    stop,
    isStarted: () => started,
  }
}

type RealtimeActivityConnector = ReturnType<typeof createRealtimeActivityConnector>
interface RealtimeActivityConnectorRegistry {
  connector: RealtimeActivityConnector | null
  lifecycleOwner: symbol | null
  recentCompletionByKey: Map<string, number>
  recentNotificationByKey: Map<string, number>
}

const REALTIME_ACTIVITY_CONNECTOR_REGISTRY_KEY = Symbol.for(
  'kait.realtimeActivityConnector.registry'
)

function getRealtimeActivityConnectorRegistry(): RealtimeActivityConnectorRegistry {
  const scope = globalThis as typeof globalThis & Record<PropertyKey, unknown>
  const existing = scope[REALTIME_ACTIVITY_CONNECTOR_REGISTRY_KEY]
  if (existing && typeof existing === 'object' && 'connector' in existing) {
    const registry = existing as Partial<RealtimeActivityConnectorRegistry>
    if (!(registry.recentCompletionByKey instanceof Map)) {
      registry.recentCompletionByKey = new Map<string, number>()
    }
    if (!(registry.recentNotificationByKey instanceof Map)) {
      registry.recentNotificationByKey = new Map<string, number>()
    }

    if (typeof registry.lifecycleOwner !== 'symbol') {
      registry.lifecycleOwner = null
    }
    return registry as RealtimeActivityConnectorRegistry
  }

  const registry: RealtimeActivityConnectorRegistry = {
    connector: null,
    lifecycleOwner: null,
    recentCompletionByKey: new Map<string, number>(),
    recentNotificationByKey: new Map<string, number>(),
  }
  scope[REALTIME_ACTIVITY_CONNECTOR_REGISTRY_KEY] = registry
  return registry
}

export function startRealtimeActivityConnector(
  options: RealtimeActivityConnectorOptions = {}
): () => void {
  const registry = getRealtimeActivityConnectorRegistry()
  registry.connector?.stop()

  const lifecycleOwner = Symbol('realtimeActivityConnector.lifecycleOwner')
  const connector = createRealtimeActivityConnector(eventBus, options, {
    recentCompletionByKey: registry.recentCompletionByKey,
    recentNotificationByKey: registry.recentNotificationByKey,
    clearOnStop: false,
  })
  registry.connector = connector
  registry.lifecycleOwner = lifecycleOwner
  connector.start()

  return () => {
    if (registry.lifecycleOwner !== lifecycleOwner) return
    registry.connector?.stop()
    registry.connector = null
    registry.lifecycleOwner = null
  }
}

export function reconfigureRealtimeActivityConnector(
  options: RealtimeActivityConnectorOptions = {}
): void {
  const registry = getRealtimeActivityConnectorRegistry()
  if (!registry.connector || !registry.lifecycleOwner) return

  registry.connector.stop()
  const connector = createRealtimeActivityConnector(eventBus, options, {
    recentCompletionByKey: registry.recentCompletionByKey,
    recentNotificationByKey: registry.recentNotificationByKey,
    clearOnStop: false,
  })
  registry.connector = connector
  connector.start()
}

/** Hard reset for connector shutdown/account-boundary teardown. Reconfiguration must not call this. */
export function stopRealtimeActivityConnector(): void {
  const registry = getRealtimeActivityConnectorRegistry()
  registry.connector?.stop()
  registry.connector = null
  registry.lifecycleOwner = null
  registry.recentCompletionByKey.clear()
  registry.recentNotificationByKey.clear()
}

export type { RealtimeActivityEventDetail } from './realtimeActivity.contracts'
