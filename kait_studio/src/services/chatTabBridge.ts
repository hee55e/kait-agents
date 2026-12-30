const CHAT_FULL_MODE = 'chat-full'
const CHAT_CHANNEL_NAME = 'kait-chat-tabs-v1'

const PARAM_MODE = 'mode'
const PARAM_TAB_ID = 'chat_tab_id'
const PARAM_OPENER_ID = 'chat_opener_id'
const PARAM_AI_ID = 'ai'
const PARAM_SESSION_ID = 'session'

declare global {
  interface Window {
    __kaitChatWindowId?: string
  }
}

type ChatTabMessageType =
  | 'chat_full_ready'
  | 'chat_full_sync_context'
  | 'chat_full_context_changed'
  | 'chat_full_closing'

interface ChatTabMessage {
  type: ChatTabMessageType
  sourceWindowId: string
  timestamp: string
  tabId?: string
  openerWindowId?: string
  aiInstanceId?: string | null
  sessionId?: string | null
}

interface ChatTabContext {
  mode: string | null
  tabId: string | null
  openerWindowId: string | null
  aiInstanceId: string | null
  sessionId: string | null
}

let sharedChannel: BroadcastChannel | null = null
const subscribers = new Set<(message: ChatTabMessage) => void>()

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

const ensureChannel = (): BroadcastChannel | null => {
  if (typeof window === 'undefined') return null
  if (typeof BroadcastChannel === 'undefined') return null

  if (!sharedChannel) {
    sharedChannel = new BroadcastChannel(CHAT_CHANNEL_NAME)
    sharedChannel.onmessage = (event: MessageEvent<ChatTabMessage>) => {
      const data = event.data
      if (!data || typeof data !== 'object' || typeof data.type !== 'string') return
      subscribers.forEach((listener) => {
        try {
          listener(data)
        } catch (error) {
          console.warn('[chatTabBridge] subscriber error:', error)
        }
      })
    }
  }

  return sharedChannel
}

const getChatWindowId = (): string => {
  if (typeof window === 'undefined') return 'server'
  if (!window.__kaitChatWindowId) {
    window.__kaitChatWindowId = generateId()
  }
  return window.__kaitChatWindowId
}

export const isChatFullMode = (): boolean => {
  if (typeof window === 'undefined') return false
  const mode = new URLSearchParams(window.location.search).get(PARAM_MODE)
  return mode === CHAT_FULL_MODE
}

export const getChatTabContextFromUrl = (): ChatTabContext => {
  if (typeof window === 'undefined') {
    return {
      mode: null,
      tabId: null,
      openerWindowId: null,
      aiInstanceId: null,
      sessionId: null,
    }
  }

  const params = new URLSearchParams(window.location.search)
  return {
    mode: params.get(PARAM_MODE),
    tabId: params.get(PARAM_TAB_ID),
    openerWindowId: params.get(PARAM_OPENER_ID),
    aiInstanceId: params.get(PARAM_AI_ID),
    sessionId: params.get(PARAM_SESSION_ID),
  }
}

export const buildMainStudioUrl = (): string => {
  if (typeof window === 'undefined') return ''
  const url = new URL(window.location.href)
  url.searchParams.delete(PARAM_MODE)
  url.searchParams.delete(PARAM_TAB_ID)
  url.searchParams.delete(PARAM_OPENER_ID)
  url.searchParams.delete(PARAM_AI_ID)
  url.searchParams.delete(PARAM_SESSION_ID)
  return url.toString()
}

export const subscribeChatTabMessages = (
  listener: (message: ChatTabMessage) => void
): (() => void) => {
  const channel = ensureChannel()
  if (!channel) {
    return () => {}
  }

  subscribers.add(listener)
  return () => {
    subscribers.delete(listener)
  }
}

export const postChatTabMessage = (
  message: Omit<ChatTabMessage, 'sourceWindowId' | 'timestamp'>
): boolean => {
  const channel = ensureChannel()
  if (!channel) return false
  channel.postMessage({
    ...message,
    sourceWindowId: getChatWindowId(),
    timestamp: new Date().toISOString(),
  })
  return true
}
