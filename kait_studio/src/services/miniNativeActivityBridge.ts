import {
  REALTIME_ACTIVITY_NOTIFICATION_TYPES,
} from './realtimeActivity.contracts'
import { SyncAction, SyncTarget } from './eventBus.contracts'
import {
  getOrderedChatSubscriptions,
  isSessionAttentionStatus,
  resolveSessionSubscription,
  buildSessionSubscriptionIndex,
} from '../components/chat/utils/sessionSubscriptions'

const MAX_SERIALIZED_ENVELOPE_BYTES = 8192
const MAX_ID_LENGTH = 256
const MAX_EVENT_TYPE_LENGTH = 128
const MAX_ACTION_LENGTH = 64
const MAX_TITLE_LENGTH = 160
const MAX_MESSAGE_LENGTH = 512
const MAX_REASON_LENGTH = 128

const MAX_DOWNLOAD_URL_LENGTH = 2048
const MAX_DOWNLOAD_FILE_NAME_LENGTH = 180
const MAX_DOWNLOAD_MIME_TYPE_LENGTH = 128
const ALLOWED_DOWNLOAD_MEDIA_TYPES = new Set(['image', 'video', 'audio', 'file'])

const NATIVE_DOWNLOAD_RESULT_EVENT = 'kait:native-download-result'
const NATIVE_DOWNLOAD_RESULT_TIMEOUT_MS = 300_000
const NATIVE_NOTIFICATION_SETTINGS_EVENT = 'kait:native-notification-settings'

export interface MiniNativeNotificationSettings {
  enabled: boolean
  permissionGranted: boolean
  systemEnabled: boolean
  active: boolean
  canRequestPermission: boolean
}

type MiniNativeDownloadResult = 'saved' | 'rejected' | 'timeout' | 'unavailable'

type MiniNativeDownloadResultDetail = {
  requestId?: unknown
  status?: unknown
} 

type MiniNativeNotificationSettingsDetail = Partial<MiniNativeNotificationSettings>

export interface MiniNativeActivityBridgeHost {
  postMessage(payloadJson: string): void
}

declare global {
  interface Window {
    kaitMiniNative?: MiniNativeActivityBridgeHost
  }
}

interface MiniNativeBridgeStoreState {
  sessionId?: string | null
  activeSessionKey?: string | null
  chatSubscriptions?: Record<string, unknown>
  chatSubscriptionOrder?: string[]
}

interface MiniNativeActivityBridgeOptions {
  getStoreState: () => MiniNativeBridgeStoreState
  subscribeStore: (listener: (state: MiniNativeBridgeStoreState) => void) => () => void
}

const ALLOWED_TARGETS = new Set<string>(Object.values(SyncTarget))
const ALLOWED_NOTIFICATION_TYPES = new Set<string>(Object.values(REALTIME_ACTIVITY_NOTIFICATION_TYPES))
const ALLOWED_SOURCES = new Set(['event', 'alert'])
const ALLOWED_KINDS = new Set(['resource_update', 'completion'])

const ALLOWED_ACTIONS = new Set<string>(Object.values(SyncAction))

function normalizeText(value: unknown, maxLength: number): string {
  if (typeof value !== 'string') return ''
  const normalized = value.trim()
  return normalized.length <= maxLength ? normalized : normalized.slice(0, maxLength)
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value && typeof value === 'object' && !Array.isArray(value))
}

function sendEnvelope(envelope: Record<string, unknown>): boolean {
  const host = window.kaitMiniNative
  if (!host || typeof host.postMessage !== 'function') return false
  try {
    const serialized = JSON.stringify(envelope)
    if (new TextEncoder().encode(serialized).byteLength > MAX_SERIALIZED_ENVELOPE_BYTES) return false
    host.postMessage(serialized)
    return true
  } catch {
    return false
  }
}

export function isMiniNativeActivityBridgeAvailable(): boolean {
  return typeof window !== 'undefined' && typeof window.kaitMiniNative?.postMessage === 'function'
}

export function projectMiniNativeRealtimeNotification(
  value: unknown,
): Record<string, unknown> | null {
  if (!isRecord(value)) return null

  const source = normalizeText(value.source, 16)
  const notificationType = normalizeText(value.notificationType, 32)
  const kind = normalizeText(value.kind, 32)
  const target = normalizeText(value.target, 64)
  const id = normalizeText(value.id, MAX_ID_LENGTH)
  const eventType = normalizeText(value.eventType, MAX_EVENT_TYPE_LENGTH)
  const action = normalizeText(value.action, MAX_ACTION_LENGTH)
  const title = normalizeText(value.title, MAX_TITLE_LENGTH)
  const message = normalizeText(value.message, MAX_MESSAGE_LENGTH)
  const timestamp = normalizeText(value.timestamp, 64)

  if (
    !id || !eventType || !action || !title || !timestamp ||
    !ALLOWED_SOURCES.has(source) ||
    !ALLOWED_NOTIFICATION_TYPES.has(notificationType) ||
    !ALLOWED_KINDS.has(kind) ||
    !ALLOWED_TARGETS.has(target) ||
    !ALLOWED_ACTIONS.has(action) ||
    Number.isNaN(Date.parse(timestamp))
  ) {
    return null
  }

  const resourceId = normalizeText(value.resourceId, MAX_ID_LENGTH)
  const reason = normalizeText(value.reason, MAX_REASON_LENGTH)
  const data = isRecord(value.data) ? value.data : {}
  const sessionId = normalizeText(
    value.sessionId ?? data.session_id ?? data.sessionId ?? (target === SyncTarget.SESSIONS ? resourceId : ''),
    MAX_ID_LENGTH,
  )

  return {
    id,
    source,
    notificationType,
    kind,
    target,
    eventType,
    action,
    title,
    message,
    timestamp,
    ...(resourceId ? { resourceId } : {}),
    ...(sessionId ? { sessionId } : {}),
    ...(reason ? { reason } : {}),
  }
}

export function forwardMiniNativeRealtimeNotification(value: unknown): boolean {
  const detail = projectMiniNativeRealtimeNotification(value)
  if (!detail) return false
  return sendEnvelope({ schemaVersion: 1, type: 'realtime_notification', payload: detail })
}

function parseMiniNativeNotificationSettings(
  value: MiniNativeNotificationSettingsDetail,
): MiniNativeNotificationSettings | null {
  if (
    typeof value.enabled !== 'boolean' ||
    typeof value.permissionGranted !== 'boolean' ||
    typeof value.systemEnabled !== 'boolean' ||
    typeof value.active !== 'boolean' ||
    typeof value.canRequestPermission !== 'boolean'
  ) return null
  return {
    enabled: value.enabled,
    permissionGranted: value.permissionGranted,
    systemEnabled: value.systemEnabled,
    active: value.active,
    canRequestPermission: value.canRequestPermission,
  }
}

export function subscribeMiniNativeNotificationSettings(
  listener: (settings: MiniNativeNotificationSettings) => void,
): () => void {
  if (typeof window === 'undefined') return () => {}
  const handleSettings = (event: Event) => {
    const settings = parseMiniNativeNotificationSettings(
      (event as CustomEvent<MiniNativeNotificationSettingsDetail>).detail || {},
    )
    if (settings) listener(settings)
  }
  window.addEventListener(NATIVE_NOTIFICATION_SETTINGS_EVENT, handleSettings as EventListener)
  return () => window.removeEventListener(NATIVE_NOTIFICATION_SETTINGS_EVENT, handleSettings as EventListener)
}

export function requestMiniNativeNotificationSettings(): boolean {
  if (typeof window === 'undefined') return false
  return sendEnvelope({
    schemaVersion: 1,
    type: 'request_notification_settings',
    payload: {},
  })
}

export function requestMiniNativeWidgetPin(): boolean {
  if (typeof window === 'undefined') return false
  return sendEnvelope({
    schemaVersion: 1,
    type: 'request_widget_pin',
    payload: {},
  })
}

export function openMiniNativeNotificationSettings(): boolean {
  if (typeof window === 'undefined') return false
  return sendEnvelope({
    schemaVersion: 1,
    type: 'open_notification_settings',
    payload: {},
  })
}

export function setMiniNativeNotificationsEnabled(enabled: boolean): boolean {
  if (typeof window === 'undefined') return false
  return sendEnvelope({
    schemaVersion: 1,
    type: 'set_notification_enabled',
    payload: { enabled },
  })
}

export function requestMiniNativeNotificationPermission(): boolean {
  return setMiniNativeNotificationsEnabled(true)
}


export function requestMiniNativeDownload({
  url,
  filename,
  mimeType,
  mediaType,
}: {
  url: string
  filename: string
  mimeType?: string | null
  mediaType?: string | null
}): Promise<MiniNativeDownloadResult> {
  if (typeof window === 'undefined' || !isMiniNativeActivityBridgeAvailable()) {
    return Promise.resolve('unavailable')
  }

  try {
    const resolvedUrl = new URL(url, window.location.href)
    if (resolvedUrl.origin !== window.location.origin || !/^https?:$/.test(resolvedUrl.protocol)) {
      return Promise.resolve('unavailable')
    }

    const normalizedFilename = normalizeText(filename, MAX_DOWNLOAD_FILE_NAME_LENGTH)
    const normalizedMimeType = normalizeText(mimeType, MAX_DOWNLOAD_MIME_TYPE_LENGTH)
    const declaredMediaType = normalizeText(mediaType, 16)
    const inferredMediaType = normalizedMimeType.startsWith('image/')
      ? 'image'
      : normalizedMimeType.startsWith('video/')
        ? 'video'
        : normalizedMimeType.startsWith('audio/')
          ? 'audio'
          : 'file'
    const normalizedMediaType = normalizedMimeType
      ? inferredMediaType
      : (ALLOWED_DOWNLOAD_MEDIA_TYPES.has(declaredMediaType) ? declaredMediaType : 'file')
    if (!normalizedFilename || resolvedUrl.toString().length > MAX_DOWNLOAD_URL_LENGTH) {
      return Promise.resolve('unavailable')
    }

    const requestId = typeof crypto?.randomUUID === 'function'
      ? crypto.randomUUID()
      : `download-${Date.now()}-${Math.random().toString(36).slice(2)}`

    return new Promise((resolve) => {
      let settled = false
      const settle = (result: MiniNativeDownloadResult) => {
        if (settled) return
        settled = true
        window.removeEventListener(NATIVE_DOWNLOAD_RESULT_EVENT, handleResult as EventListener)
        window.clearTimeout(timeoutId)
        resolve(result)
      }
      const handleResult = (event: Event) => {
        const detail = (event as CustomEvent<MiniNativeDownloadResultDetail>).detail
        if (detail?.requestId !== requestId) return
        if (detail.status !== 'saved' && detail.status !== 'rejected') return
        settle(detail.status)
      }
      const timeoutId = window.setTimeout(() => settle('timeout'), NATIVE_DOWNLOAD_RESULT_TIMEOUT_MS)
      window.addEventListener(NATIVE_DOWNLOAD_RESULT_EVENT, handleResult as EventListener)

      const posted = sendEnvelope({
        schemaVersion: 1,
        type: 'request_download',
        payload: {
          requestId,
          url: resolvedUrl.toString(),
          filename: normalizedFilename,
          ...(normalizedMimeType ? { mimeType: normalizedMimeType } : {}),
          mediaType: normalizedMediaType,
        },
      })
      if (!posted) settle('unavailable')
    })
  } catch {
    return Promise.resolve('unavailable')
  }
}


export function markMiniNativeSurfaceReady(): boolean {
  if (typeof window === 'undefined') return false
  return sendEnvelope({
    schemaVersion: 1,
    type: 'surface_ready',
    payload: {},
  })
}

export function buildMiniNativeWidgetPayload(state: MiniNativeBridgeStoreState): Record<string, unknown> {
  const chatSubscriptions = state.chatSubscriptions || {}
  const order = Array.isArray(state.chatSubscriptionOrder) ? state.chatSubscriptionOrder : []
  const ordered = getOrderedChatSubscriptions(order, chatSubscriptions)
  const index = buildSessionSubscriptionIndex(ordered)
  const active = resolveSessionSubscription(
    index,
    state.sessionId || null,
    state.activeSessionKey || null,
  )
  const attentionCount = Math.min(
    99,
    ordered.filter((subscription) => isSessionAttentionStatus(subscription.status)).length,
  )
  const activeCount = Math.min(
    99,
    ordered.filter((subscription) => subscription.status === 'pending' || subscription.status === 'streaming').length,
  )

  return {
    generatedAt: new Date().toISOString(),
    activeSession: active
      ? {
          sessionKey: active.sessionKey,
          sessionId: active.sessionId,
          sessionName: active.sessionName,
          aiInstanceId: active.aiInstanceId,
          aiName: active.aiName,
          status: active.status,
          source: active.sourceKind,
          ...(active.executionId ? { executionId: active.executionId } : {}),
          requiresAttention: isSessionAttentionStatus(active.status),
          updatedAt: active.lastUpdatedAt,
        }
      : null,
    attentionCount,
    activeCount,
  }
}

function toWidgetSignature(payload: Record<string, unknown>): string {
  const { generatedAt: _generatedAt, ...stablePayload } = payload
  return JSON.stringify(stablePayload)
}

export function startMiniNativeActivityBridge(
  options: MiniNativeActivityBridgeOptions,
): () => void {
  if (!isMiniNativeActivityBridgeAvailable()) return () => {}

  let stopped = false
  let lastWidgetSignature = ''

  const publishWidget = (state: MiniNativeBridgeStoreState): void => {
    if (stopped) return
    const payload = buildMiniNativeWidgetPayload(state)
    const signature = toWidgetSignature(payload)
    if (signature === lastWidgetSignature) return
    if (sendEnvelope({ schemaVersion: 1, type: 'widget_state', payload })) {
      lastWidgetSignature = signature
    }
  }

  const unsubscribeStore = options.subscribeStore((state) => publishWidget(state))
  publishWidget(options.getStoreState())

  return () => {
    if (stopped) return
    stopped = true
    unsubscribeStore()
  }
}
