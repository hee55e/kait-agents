import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  type ReactNode,
} from 'react'
import { readRuntimeBackendBaseUrl } from '../utils/runtimeOrigin'
import { eventBus, ROUTED_SSE_EVENT_TYPES } from './eventBus'

const EVENT_TYPES = ['connected', 'heartbeat', 'state_update', ...ROUTED_SSE_EVENT_TYPES]
const RECONNECT_DELAY_MS = 3000
const MAX_RECONNECT_DELAY_MS = 30000

const VIEWPORT_LIFECYCLE_EVENT_TYPES = new Set([
  'viewport_session_created',
  'viewport_session_closed',
])

const normalizeText = (value: unknown): string => (typeof value === 'string' ? value.trim() : '')

const getReconnectDelayMs = (attempt: number): number => {
  const normalizedAttempt = Math.max(1, Math.trunc(attempt))
  const delay = RECONNECT_DELAY_MS * (2 ** Math.max(0, normalizedAttempt - 1))
  return Math.min(MAX_RECONNECT_DELAY_MS, delay)
}

const parseJsonRecord = (value: unknown): Record<string, unknown> | null => {
  if (typeof value !== 'string') {
    if (value && typeof value === 'object' && !Array.isArray(value)) {
      return value as Record<string, unknown>
    }
    return null
  }
  try {
    const parsed = JSON.parse(value)
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed)
      ? parsed as Record<string, unknown>
      : null
  } catch {
    return null
  }
}

const buildStateEventsUrl = (ownerId?: string): string => {
  const baseUrl = normalizeText(readRuntimeBackendBaseUrl()).replace(/\/+$/, '')
  const token = (() => {
    try {
      return normalizeText(localStorage.getItem('kait_token'))
    } catch {
      return ''
    }
  })()
  const params = new URLSearchParams()
  if (token) {
    params.set('token', token)
  }
  if (ownerId) {
    params.set('owner_id', ownerId)
  }
  const query = params.toString()
  return query ? `${baseUrl}/api/state-events?${query}` : `${baseUrl}/api/state-events`
}

interface OwnerScopedStateEvent {
  event: string
  data: Record<string, unknown> | null
}

interface OwnerScopedSubscriber {
  onEvent: (event: OwnerScopedStateEvent) => void
  onConnectionChange?: (connected: boolean) => void
}

interface OwnerScopeConnectionState {
  ownerId: string
  subscribers: Set<OwnerScopedSubscriber>
  eventSource: EventSource | null
  reconnectTimer: ReturnType<typeof setTimeout> | null
  reconnectAttempts: number
}

interface StateEventsRouterContextValue {
  subscribeOwnerScope: (ownerId: string, subscriber: OwnerScopedSubscriber) => () => void
}

const StateEventsRouterContext = createContext<StateEventsRouterContextValue | null>(null)

interface StateEventsRouterProviderProps {
  enabled: boolean
  children: ReactNode
}

export function StateEventsRouterProvider({
  enabled,
  children,
}: StateEventsRouterProviderProps) {
  const scopedConnectionsRef = useRef<Map<string, OwnerScopeConnectionState>>(new Map())

  const closeOwnerScopeConnection = useCallback((ownerId: string) => {
    const key = normalizeText(ownerId)
    if (!key) return
    const state = scopedConnectionsRef.current.get(key)
    if (!state) return

    if (state.reconnectTimer) {
      clearTimeout(state.reconnectTimer)
      state.reconnectTimer = null
    }
    if (state.eventSource) {
      state.eventSource.close()
      state.eventSource = null
    }
  }, [])

  const emitOwnerScopeConnectionChange = useCallback((ownerId: string, connected: boolean) => {
    const state = scopedConnectionsRef.current.get(ownerId)
    if (!state) return
    state.subscribers.forEach((subscriber) => {
      try {
        subscriber.onConnectionChange?.(connected)
      } catch (error) {
        console.warn('[StateEventsRouter] Owner scope connection callback failed:', error)
      }
    })
  }, [])

  const emitOwnerScopeEvent = useCallback((ownerId: string, eventType: string, rawData: unknown) => {
    const state = scopedConnectionsRef.current.get(ownerId)
    if (!state) return
    const data = parseJsonRecord(rawData)
    const payload: OwnerScopedStateEvent = {
      event: eventType,
      data,
    }
    if (data && VIEWPORT_LIFECYCLE_EVENT_TYPES.has(eventType)) {
      eventBus.processSSEEvent({ event: eventType, data })
    }
    state.subscribers.forEach((subscriber) => {
      try {
        subscriber.onEvent(payload)
      } catch (error) {
        console.warn('[StateEventsRouter] Owner scope subscriber failed:', error)
      }
    })
  }, [])

  const connectOwnerScope = useCallback((ownerId: string) => {
    const key = normalizeText(ownerId)
    if (!key || !enabled) return

    const state = scopedConnectionsRef.current.get(key)
    if (!state || state.subscribers.size === 0) return

    if (state.eventSource) {
      state.eventSource.close()
      state.eventSource = null
    }
    if (state.reconnectTimer) {
      clearTimeout(state.reconnectTimer)
      state.reconnectTimer = null
    }

    const eventSource = new EventSource(buildStateEventsUrl(key))
    state.eventSource = eventSource

    eventSource.onopen = () => {
      const current = scopedConnectionsRef.current.get(key)
      if (!current) return
      current.reconnectAttempts = 0
      emitOwnerScopeConnectionChange(key, true)
    }

    EVENT_TYPES.forEach((eventType) => {
      eventSource.addEventListener(eventType, (event: Event) => {
        const messageEvent = event as MessageEvent
        emitOwnerScopeEvent(key, eventType, messageEvent.data)
      })
    })

    eventSource.onmessage = (event: MessageEvent) => {
      emitOwnerScopeEvent(key, 'message', event.data)
    }

    eventSource.onerror = () => {
      const current = scopedConnectionsRef.current.get(key)
      if (!current) return

      emitOwnerScopeConnectionChange(key, false)

      if (current.eventSource) {
        current.eventSource.close()
        current.eventSource = null
      }
      if (current.subscribers.size === 0) return

      current.reconnectAttempts += 1
      current.reconnectTimer = setTimeout(() => {
        current.reconnectTimer = null
        connectOwnerScope(key)
      }, getReconnectDelayMs(current.reconnectAttempts))
    }
  }, [emitOwnerScopeConnectionChange, emitOwnerScopeEvent, enabled])

  const closeAllOwnerScopeConnections = useCallback(() => {
    scopedConnectionsRef.current.forEach((state) => {
      if (state.reconnectTimer) {
        clearTimeout(state.reconnectTimer)
        state.reconnectTimer = null
      }
      if (state.eventSource) {
        state.eventSource.close()
        state.eventSource = null
      }
      state.subscribers.forEach((subscriber) => {
        try {
          subscriber.onConnectionChange?.(false)
        } catch {
          // no-op
        }
      })
    })
  }, [])

  const subscribeOwnerScope = useCallback((ownerId: string, subscriber: OwnerScopedSubscriber): (() => void) => {
    const key = normalizeText(ownerId)
    if (!key) {
      subscriber.onConnectionChange?.(false)
      return () => {}
    }

    let state = scopedConnectionsRef.current.get(key)
    if (!state) {
      state = {
        ownerId: key,
        subscribers: new Set<OwnerScopedSubscriber>(),
        eventSource: null,
        reconnectTimer: null,
        reconnectAttempts: 0,
      }
      scopedConnectionsRef.current.set(key, state)
    }

    state.subscribers.add(subscriber)
    subscriber.onConnectionChange?.(Boolean(state.eventSource))

    if (enabled && !state.eventSource) {
      connectOwnerScope(key)
    }

    return () => {
      const current = scopedConnectionsRef.current.get(key)
      if (!current) return
      current.subscribers.delete(subscriber)
      subscriber.onConnectionChange?.(false)
      if (current.subscribers.size > 0) return
      closeOwnerScopeConnection(key)
      scopedConnectionsRef.current.delete(key)
    }
  }, [closeOwnerScopeConnection, connectOwnerScope, enabled])

  useEffect(() => {
    if (enabled) {
      scopedConnectionsRef.current.forEach((state) => {
        if (state.subscribers.size > 0 && !state.eventSource) {
          connectOwnerScope(state.ownerId)
        }
      })
      return
    }
    closeAllOwnerScopeConnections()
  }, [closeAllOwnerScopeConnections, connectOwnerScope, enabled])

  useEffect(() => {
    if (!enabled) {
      eventBus.setConnected(false, { silent: true })
      return
    }

    let eventSource: EventSource | null = null
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null
    let reconnectAttempts = 0

    const connectGlobal = () => {
      if (eventSource) {
        eventSource.close()
      }

      eventSource = new EventSource(buildStateEventsUrl())

      eventSource.onopen = () => {
        reconnectAttempts = 0
        eventBus.setConnected(true)
      }

      eventSource.onmessage = (event: MessageEvent) => {
        const data = parseJsonRecord(event.data)
        if (!data) return
        eventBus.processSSEEvent({ event: event.type || 'message', data })
      }

      EVENT_TYPES.forEach((eventType) => {
        eventSource?.addEventListener(eventType, (event: Event) => {
          const messageEvent = event as MessageEvent
          const data = parseJsonRecord(messageEvent.data)
          if (!data) return
          eventBus.processSSEEvent({ event: eventType, data })
        })
      })

      eventSource.onerror = () => {
        eventBus.setConnected(false)
        eventSource?.close()
        reconnectAttempts += 1
        reconnectTimer = setTimeout(connectGlobal, getReconnectDelayMs(reconnectAttempts))
      }
    }

    connectGlobal()

    return () => {
      if (eventSource) {
        eventSource.close()
      }
      if (reconnectTimer) {
        clearTimeout(reconnectTimer)
      }
      eventBus.setConnected(false, { silent: true })
    }
  }, [enabled])

  useEffect(() => () => {
    closeAllOwnerScopeConnections()
  }, [closeAllOwnerScopeConnections])

  const value = useMemo<StateEventsRouterContextValue>(() => ({
    subscribeOwnerScope,
  }), [subscribeOwnerScope])

  return (
    <StateEventsRouterContext.Provider value={value}>
      {children}
    </StateEventsRouterContext.Provider>
  )
}

export function useStateEventsRouter(): StateEventsRouterContextValue | null {
  return useContext(StateEventsRouterContext)
}
