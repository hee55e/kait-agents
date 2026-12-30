import type { MiniViewportProjection, MiniViewportMirrorState } from './miniViewportProjection'
import type { ViewportCreateOptions } from '../stores/viewportStore'
import { isElectron } from '../utils/platform'

const MINI_MODE = 'mini'
const MINI_CHAT_CHANNEL_NAME = 'kait-mini-chat-v1'

const PARAM_MODE = 'mode'
const PARAM_MINI_CHAT_ID = 'mini_chat_id'
const PARAM_MINI_CHAT_OPENER_ID = 'mini_chat_opener_id'

declare global {
  interface Window {
    __kaitMiniChatWindowId?: string
  }
}

type MiniChatWindowMessageType =
  | 'mini_chat_open_requested'
  | 'mini_chat_opened'
  | 'mini_chat_closing'
  | 'mini_chat_presence_sync_requested'
  | 'mini_chat_presence_reported'
  | 'mini_chat_viewport_projection_sync_requested'
  | 'mini_chat_viewport_projection_updated'
  | 'mini_chat_viewport_activate_requested'
  | 'mini_chat_viewport_close_requested'
  | 'mini_chat_viewport_create_requested'

export interface MiniChatWindowMessage {
  type: MiniChatWindowMessageType
  sourceWindowId: string
  timestamp: string
  windowId?: string
  openerWindowId?: string
  targetWindowId?: string
  requestId?: string
  instanceId?: string
  viewportType?: string
  viewportCreateOptions?: ViewportCreateOptions
  projection?: MiniViewportProjection | null
  viewportState?: MiniViewportMirrorState | null
}

interface MiniChatWindowContext {
  mode: string | null
  windowId: string | null
  openerWindowId: string | null
}

export interface OpenMiniChatWindowResult {
  opened: boolean
  windowId: string
  url: string
  transport: 'electron' | 'web'
  error?: string
}

let sharedChannel: BroadcastChannel | null = null
const subscribers = new Set<(message: MiniChatWindowMessage) => void>()
const trackedMiniChatWindows = new Map<
  string,
  {
    popup: Window
    openerWindowId: string
  }
>()
let closeWatcherTimerId: number | null = null
const MINI_POPUP_WIDTH = 360
const MINI_POPUP_HEIGHT = 640
const MINI_POPUP_MARGIN = 16
const MINI_POPUP_CASCADE_STEP = 28
const MINI_POPUP_CASCADE_MAX = 8

const generateId = (): string => {
  try {
    if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
      return crypto.randomUUID()
    }
  } catch {
    // Ignore and fallback
  }

  const hex = (len: number): string =>
    Array.from({ length: len }, () => Math.floor(Math.random() * 16).toString(16)).join('')
  return `${hex(8)}-${hex(4)}-4${hex(3)}-${((Math.random() * 4) | 8).toString(16)}${hex(3)}-${hex(12)}`
}

const notifySubscribers = (payload: MiniChatWindowMessage): void => {
  subscribers.forEach((listener) => {
    try {
      listener(payload)
    } catch (error) {
      console.warn('[miniChatWindowBridge] subscriber error:', error)
    }
  })
}

const maybeReportMiniChatPresence = (payload: MiniChatWindowMessage): void => {
  if (payload.type !== 'mini_chat_presence_sync_requested') return

  const context = getMiniChatContextFromUrl()
  if (context.mode !== MINI_MODE || !context.windowId) return
  if (!payload.openerWindowId || payload.openerWindowId !== context.openerWindowId) return

  postMiniChatWindowMessage({
    type: 'mini_chat_presence_reported',
    windowId: context.windowId,
    openerWindowId: context.openerWindowId || undefined,
    requestId: payload.requestId,
    targetWindowId: payload.sourceWindowId,
  })
}

const ensureChannel = (): BroadcastChannel | null => {
  if (typeof window === 'undefined') return null
  if (typeof BroadcastChannel === 'undefined') return null

  if (!sharedChannel) {
    sharedChannel = new BroadcastChannel(MINI_CHAT_CHANNEL_NAME)
    sharedChannel.onmessage = (event: MessageEvent<MiniChatWindowMessage>) => {
      const payload = event.data
      if (!payload || typeof payload !== 'object' || typeof payload.type !== 'string') return
      maybeReportMiniChatPresence(payload)
      notifySubscribers(payload)
    }
  }

  return sharedChannel
}

const stopCloseWatcherIfIdle = (): void => {
  if (typeof window === 'undefined') return
  if (trackedMiniChatWindows.size > 0) return
  if (closeWatcherTimerId !== null) {
    window.clearInterval(closeWatcherTimerId)
    closeWatcherTimerId = null
  }
}

const ensureCloseWatcher = (): void => {
  if (typeof window === 'undefined') return
  if (closeWatcherTimerId !== null) return

  closeWatcherTimerId = window.setInterval(() => {
    trackedMiniChatWindows.forEach((entry, windowId) => {
      if (!entry.popup.closed) return
      trackedMiniChatWindows.delete(windowId)
      postMiniChatWindowMessage({
        type: 'mini_chat_closing',
        windowId,
        openerWindowId: entry.openerWindowId,
      })
    })

    stopCloseWatcherIfIdle()
  }, 800)
}

const trackMiniChatWindowLifecycle = (
  windowId: string,
  openerWindowId: string,
  popup: Window
): void => {
  trackedMiniChatWindows.set(windowId, {
    popup,
    openerWindowId,
  })
  ensureCloseWatcher()
}

const clamp = (value: number, min: number, max: number): number => {
  if (Number.isNaN(value)) return min
  if (min > max) return min
  return Math.min(Math.max(value, min), max)
}

const buildMiniPopupFeatures = (): string => {
  if (typeof window === 'undefined') return ''

  const cascadeIndex = trackedMiniChatWindows.size % MINI_POPUP_CASCADE_MAX

  const openerLeft = Number.isFinite(window.screenX) ? window.screenX : 0
  const openerTop = Number.isFinite(window.screenY) ? window.screenY : 0
  const openerWidth = Number.isFinite(window.outerWidth) && window.outerWidth > 0
    ? window.outerWidth
    : MINI_POPUP_WIDTH + MINI_POPUP_MARGIN * 2
  const openerHeight = Number.isFinite(window.outerHeight) && window.outerHeight > 0
    ? window.outerHeight
    : MINI_POPUP_HEIGHT + MINI_POPUP_MARGIN * 2

  const rawLeft = openerLeft + openerWidth - MINI_POPUP_WIDTH - MINI_POPUP_MARGIN
  const rawTop =
    openerTop + openerHeight - MINI_POPUP_HEIGHT - MINI_POPUP_MARGIN - (cascadeIndex * MINI_POPUP_CASCADE_STEP)

  const screenSnapshot = window.screen as unknown as {
    availLeft?: number
    availTop?: number
    availWidth?: number
    availHeight?: number
  }

  const screenLeft = Number.isFinite(screenSnapshot.availLeft)
    ? Number(screenSnapshot.availLeft)
    : openerLeft
  const screenTop = Number.isFinite(screenSnapshot.availTop)
    ? Number(screenSnapshot.availTop)
    : openerTop
  const screenWidth = Number.isFinite(screenSnapshot.availWidth) && Number(screenSnapshot.availWidth) > 0
    ? Number(screenSnapshot.availWidth)
    : openerWidth
  const screenHeight = Number.isFinite(screenSnapshot.availHeight) && Number(screenSnapshot.availHeight) > 0
    ? Number(screenSnapshot.availHeight)
    : openerHeight

  const minLeft = screenLeft + MINI_POPUP_MARGIN
  const maxLeft = screenLeft + screenWidth - MINI_POPUP_WIDTH - MINI_POPUP_MARGIN
  const minTop = screenTop + MINI_POPUP_MARGIN
  const maxTop = screenTop + screenHeight - MINI_POPUP_HEIGHT - MINI_POPUP_MARGIN

  const left = Math.round(clamp(rawLeft, minLeft, maxLeft))
  const top = Math.round(clamp(rawTop, minTop, maxTop))

  return [
    'popup=yes',
    'resizable=yes',
    `width=${MINI_POPUP_WIDTH}`,
    `height=${MINI_POPUP_HEIGHT}`,
    `left=${left}`,
    `top=${top}`,
  ].join(',')
}

export const getMiniChatWindowId = (): string => {
  if (typeof window === 'undefined') return 'server'
  if (!window.__kaitMiniChatWindowId) {
    window.__kaitMiniChatWindowId = generateId()
  }
  return window.__kaitMiniChatWindowId
}

export const getMiniChatContextFromUrl = (): MiniChatWindowContext => {
  if (typeof window === 'undefined') {
    return {
      mode: null,
      windowId: null,
      openerWindowId: null,
    }
  }

  const params = new URLSearchParams(window.location.search)
  return {
    mode: params.get(PARAM_MODE),
    windowId: params.get(PARAM_MINI_CHAT_ID),
    openerWindowId: params.get(PARAM_MINI_CHAT_OPENER_ID),
  }
}

const buildMiniChatUrl = (options: {
  windowId: string
  openerWindowId: string
}): string => {
  if (typeof window === 'undefined') return ''
  const url = new URL(window.location.href)
  url.searchParams.set(PARAM_MODE, MINI_MODE)
  url.searchParams.set(PARAM_MINI_CHAT_ID, options.windowId)
  url.searchParams.set(PARAM_MINI_CHAT_OPENER_ID, options.openerWindowId)
  return url.toString()
}

export const subscribeMiniChatWindowMessages = (
  listener: (message: MiniChatWindowMessage) => void
): (() => void) => {
  if (typeof window === 'undefined') return () => {}

  ensureChannel()
  subscribers.add(listener)
  return () => {
    subscribers.delete(listener)
  }
}

const postMiniChatWindowMessage = (
  message: Omit<MiniChatWindowMessage, 'sourceWindowId' | 'timestamp'>
): boolean => {
  const payload: MiniChatWindowMessage = {
    ...message,
    sourceWindowId: getMiniChatWindowId(),
    timestamp: new Date().toISOString(),
  }

  notifySubscribers(payload)

  const channel = ensureChannel()
  if (!channel) return false
  channel.postMessage(payload)
  return true
}

export const openMiniChatWindow = async (): Promise<OpenMiniChatWindowResult> => {
  if (typeof window === 'undefined') {
    return {
      opened: false,
      windowId: 'server',
      url: '',
      transport: 'web',
      error: 'Window unavailable',
    }
  }

  const windowId = generateId()
  const openerWindowId = getMiniChatWindowId()
  const url = buildMiniChatUrl({
    windowId,
    openerWindowId,
  })

  try {
    const popup = window.open(url, '_blank', buildMiniPopupFeatures())
    if (!popup) {
      return {
        opened: false,
        windowId,
        url,
        transport: isElectron() ? 'electron' : 'web',
        error: 'Popup blocked',
      }
    }

    trackMiniChatWindowLifecycle(windowId, openerWindowId, popup)
    postMiniChatWindowMessage({
      type: 'mini_chat_open_requested',
      windowId,
      openerWindowId,
    })

    return {
      opened: true,
      windowId,
      url,
      transport: isElectron() ? 'electron' : 'web',
    }
  } catch (error) {
    return {
      opened: false,
      windowId,
      url,
      transport: isElectron() ? 'electron' : 'web',
      error: error instanceof Error ? error.message : String(error),
    }
  }
}

export const closeMiniChatWindow = (windowId: string): boolean => {
  const tracked = trackedMiniChatWindows.get(windowId)
  const popup = tracked?.popup

  if (popup && !popup.closed) {
    try {
      popup.close()
    } catch {
      // Ignore close errors
    }
  }

  trackedMiniChatWindows.delete(windowId)
  stopCloseWatcherIfIdle()

  const context = getMiniChatContextFromUrl()
  postMiniChatWindowMessage({
    type: 'mini_chat_closing',
    windowId,
    openerWindowId: tracked?.openerWindowId || context.openerWindowId || getMiniChatWindowId(),
  })
  return Boolean(popup)
}

const collectTrackedMiniChatWindowIds = (): string[] => {
  const openWindowIds: string[] = []

  trackedMiniChatWindows.forEach((entry, windowId) => {
    if (entry.popup.closed) {
      trackedMiniChatWindows.delete(windowId)
      return
    }
    openWindowIds.push(windowId)
  })

  stopCloseWatcherIfIdle()
  return openWindowIds
}

export const getTrackedMiniChatWindowIds = (): string[] => collectTrackedMiniChatWindowIds()

export const closeAllMiniChatWindows = (): number => {
  const targetIds = Array.from(trackedMiniChatWindows.keys())
  targetIds.forEach((windowId) => {
    closeMiniChatWindow(windowId)
  })
  return targetIds.length
}

export const requestMiniChatWindowPresenceSync = async (options?: {
  timeoutMs?: number
}): Promise<string[]> => {
  if (typeof window === 'undefined') return []

  const timeoutMs = Math.max(0, options?.timeoutMs ?? 220)
  const openerWindowId = getMiniChatWindowId()
  const knownWindowIds = new Set(collectTrackedMiniChatWindowIds())
  const requestId = generateId()
  const channel = ensureChannel()

  if (!channel) {
    return Array.from(knownWindowIds)
  }

  return await new Promise<string[]>((resolve) => {
    const unsubscribe = subscribeMiniChatWindowMessages((message) => {
      if (message.type !== 'mini_chat_presence_reported') return
      if (message.openerWindowId !== openerWindowId) return
      if (message.requestId !== requestId) return
      const windowId = typeof message.windowId === 'string' ? message.windowId.trim() : ''
      if (!windowId) return
      knownWindowIds.add(windowId)
    })

    postMiniChatWindowMessage({
      type: 'mini_chat_presence_sync_requested',
      openerWindowId,
      requestId,
    })

    window.setTimeout(() => {
      unsubscribe()
      resolve(Array.from(knownWindowIds))
    }, timeoutMs)
  })
}

const requestMiniChatViewportProjectionSyncFromCurrentWindow = (): boolean => {
  const context = getMiniChatContextFromUrl()
  if (context.mode !== MINI_MODE || !context.windowId) return false

  return postMiniChatWindowMessage({
    type: 'mini_chat_viewport_projection_sync_requested',
    windowId: context.windowId,
    openerWindowId: context.openerWindowId || undefined,
    targetWindowId: context.windowId,
  })
}

export const announceMiniChatReadyFromCurrentWindow = (): string | null => {
  const context = getMiniChatContextFromUrl()
  if (context.mode !== MINI_MODE || !context.windowId) return null

  postMiniChatWindowMessage({
    type: 'mini_chat_opened',
    windowId: context.windowId,
    openerWindowId: context.openerWindowId || undefined,
  })
  requestMiniChatViewportProjectionSyncFromCurrentWindow()
  return context.windowId
}

export const publishMiniChatViewportProjection = (options: {
  targetWindowId: string
  openerWindowId?: string | null
  projection: MiniViewportProjection | null
  viewportState?: MiniViewportMirrorState | null
}): boolean => {
  const targetWindowId = options.targetWindowId.trim()
  if (!targetWindowId) return false

  return postMiniChatWindowMessage({
    type: 'mini_chat_viewport_projection_updated',
    windowId: targetWindowId,
    targetWindowId,
    openerWindowId: options.openerWindowId || undefined,
    projection: options.projection,
    viewportState: options.viewportState ?? null,
  })
}

export const requestMiniChatViewportActivation = (instanceId: string): boolean => {
  const context = getMiniChatContextFromUrl()
  if (context.mode !== MINI_MODE || !context.windowId) return false
  const normalizedInstanceId = instanceId.trim()
  if (!normalizedInstanceId) return false

  return postMiniChatWindowMessage({
    type: 'mini_chat_viewport_activate_requested',
    windowId: context.windowId,
    openerWindowId: context.openerWindowId || undefined,
    targetWindowId: context.windowId,
    instanceId: normalizedInstanceId,
  })
}

export const requestMiniChatViewportClose = (instanceId: string): boolean => {
  const context = getMiniChatContextFromUrl()
  if (context.mode !== MINI_MODE || !context.windowId) return false
  const normalizedInstanceId = instanceId.trim()
  if (!normalizedInstanceId) return false

  return postMiniChatWindowMessage({
    type: 'mini_chat_viewport_close_requested',
    windowId: context.windowId,
    openerWindowId: context.openerWindowId || undefined,
    targetWindowId: context.windowId,
    instanceId: normalizedInstanceId,
  })
}

export const requestMiniChatViewportCreate = (viewportType: string, options?: ViewportCreateOptions): boolean => {
  const context = getMiniChatContextFromUrl()
  if (context.mode !== MINI_MODE || !context.windowId) return false
  const normalizedViewportType = viewportType.trim()
  if (!normalizedViewportType) return false

  return postMiniChatWindowMessage({
    type: 'mini_chat_viewport_create_requested',
    windowId: context.windowId,
    openerWindowId: context.openerWindowId || undefined,
    targetWindowId: context.windowId,
    viewportType: normalizedViewportType,
    viewportCreateOptions: options,
  })
}

export const announceMiniChatClosingFromCurrentWindow = (windowId?: string | null): void => {
  const context = getMiniChatContextFromUrl()
  const targetWindowId = windowId || context.windowId
  if (!targetWindowId) return

  postMiniChatWindowMessage({
    type: 'mini_chat_closing',
    windowId: targetWindowId,
    openerWindowId: context.openerWindowId || undefined,
  })
}
