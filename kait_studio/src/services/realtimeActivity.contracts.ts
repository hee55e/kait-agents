import type { TranslationKey } from '../locales'
import {
  SyncAction,
  SyncTarget,
  type RealtimeTransport,
  type SyncActionType,
  type SyncTargetType,
} from './eventBus.contracts'

export const REALTIME_ACTIVITY_EVENT_NAMES = Object.freeze({
  // Canonical channel: all consumers should subscribe here.
  NOTIFICATION: 'kait:realtime-notification',
  // Deprecated compatibility channels: publisher-only. Do not add new consumers.
  ACTIVITY: 'kait:realtime-activity',
  COMPLETION: 'kait:realtime-completion',
  ALERT: 'kait:realtime-alert',
})

export const REALTIME_ACTIVITY_NOTIFICATION_TYPES = Object.freeze({
  ACTIVITY: 'activity',
  COMPLETION: 'completion',
  ATTENTION: 'attention',
})

type RealtimeActivityNotificationType =
  (typeof REALTIME_ACTIVITY_NOTIFICATION_TYPES)[keyof typeof REALTIME_ACTIVITY_NOTIFICATION_TYPES]

export const REALTIME_ACTIVITY_GENERAL_DEDUPE_WINDOW_MS = 1500
export const REALTIME_ACTIVITY_COMPLETION_DEDUPE_WINDOW_MS = 15_000

export const REALTIME_ACTIVITY_TARGET_LABEL_KEYS: Record<SyncTargetType, TranslationKey> = {
  [SyncTarget.GRAPH]: 'realtimeActivity.targets.graph',

  [SyncTarget.BOARD]: 'realtimeActivity.targets.board',
  [SyncTarget.GALLERY]: 'realtimeActivity.targets.gallery',
  [SyncTarget.FILE_TREE]: 'realtimeActivity.targets.file_tree',
  [SyncTarget.TOOLS]: 'realtimeActivity.targets.tools',
  [SyncTarget.PROCESSORS]: 'realtimeActivity.targets.processors',
  [SyncTarget.AI_INSTANCES]: 'realtimeActivity.targets.ai_instances',
  [SyncTarget.SESSIONS]: 'realtimeActivity.targets.sessions',
  [SyncTarget.HITL]: 'realtimeActivity.targets.hitl',
  [SyncTarget.CORPUS]: 'realtimeActivity.targets.corpus',
  [SyncTarget.CONNECTORS]: 'realtimeActivity.targets.connectors',
  [SyncTarget.VIEWPORT]: 'realtimeActivity.targets.viewport',
  [SyncTarget.TERMINAL]: 'realtimeActivity.targets.terminal',
}

export const REALTIME_ACTIVITY_ACTION_LABEL_KEYS: Record<SyncActionType, TranslationKey> = {
  [SyncAction.CREATED]: 'realtimeActivity.actions.created',
  [SyncAction.UPDATED]: 'realtimeActivity.actions.updated',
  [SyncAction.DELETED]: 'realtimeActivity.actions.deleted',
  [SyncAction.REFRESH]: 'realtimeActivity.actions.refresh',
  [SyncAction.INVALIDATE]: 'realtimeActivity.actions.invalidate',
  [SyncAction.MERGE]: 'realtimeActivity.actions.merge',
  [SyncAction.REORDER]: 'realtimeActivity.actions.reorder',
}

export const REALTIME_ACTIVITY_ALERT_REASON_LABEL_KEYS: Record<string, TranslationKey> = {
  unfocused_target: 'realtimeActivity.alertReasons.unfocused_target',
  inactive_resource: 'realtimeActivity.alertReasons.inactive_resource',
}

export interface RealtimeActivityEventDetail {
  id: string
  source: 'event' | 'alert'
  notificationType: RealtimeActivityNotificationType
  kind: 'resource_update' | 'completion'
  target: SyncTargetType
  eventType: string
  action: string
  title: string
  message: string
  timestamp: string
  resourceId?: string
  reason?: string
  reasonLabel?: string
  transport?: RealtimeTransport
  data?: Record<string, unknown>
}

export interface RealtimeActivityConnectorOptions {
  enabled?: boolean
  includeResourceUpdates?: boolean
  includeCompletions?: boolean
  includeAlerts?: boolean
  targetAllowlist?: SyncTargetType[]
  actionAllowlist?: string[]
  enableNativeNotification?: boolean
  requestPermissionOnStart?: boolean
  nativeNotificationBackgroundOnly?: boolean
}
