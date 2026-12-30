/**
 * useViewport - Viewport Session Management Hook
 *
 * @deprecated Direct-source compatibility only; not part of the hooks barrel.
 * No current Studio consumer uses this independent session/SSE lifecycle.
 * New Studio code must use the existing viewport store and slot owners instead.
 * Preserve this module until external source consumers can be ruled out.
 */
import { useState, useEffect, useCallback, useRef } from 'react'
import apiClient, { type SSEEvent, type ViewportSession, type ViewportSlotType } from '../api/client'

// ============================================================
// Types & Interfaces
// ============================================================

/** Viewport session status */
export type ViewportStatus = 'pending' | 'running' | 'paused' | 'stopped' | 'error'

/** SSE Event types */
export type ViewportEventType =
  | 'state_update'
  | 'status_change'
  | 'output'
  | 'terminal_output'
  | 'browser_update'
  | 'code_update'
  | 'preview_update'
  | 'error'
  | 'session_closed'

/** SSE Event from backend (matches SSEEvent from client.ts) */
export interface ViewportSSEEvent {
  event: ViewportEventType | string // 'event' field from SSEEvent
  data?: Record<string, unknown> | unknown
}

/** Viewport configuration */
export interface ViewportConfig {
  [key: string]: unknown
}

/** Create viewport response (wraps ViewportSession with success flag) */
export interface CreateViewportResponse {
  success: boolean
  session_id?: string
  status?: ViewportStatus
  config?: ViewportConfig
  error?: string
}

/** Action response from API */
export interface ActionResponse {
  success: boolean
  result?: unknown
  error?: string
}

/** Viewport session info from API (snake_case) - matches ViewportSession */
export interface ViewportSessionInfo {
  session_id: string
  slot_type: ViewportSlotType
  status: string // API returns string, not ViewportStatus enum
  stream_url?: string
  created_at?: string
  config?: ViewportConfig
}

/** Viewport state (slot-specific data) */
export interface ViewportState {
  lastEvent?: ViewportSSEEvent
  [key: string]: unknown
}

/** Hook options */
export interface UseViewportOptions {
  slotType?: ViewportSlotType
  config?: ViewportConfig
  autoConnect?: boolean
  initialSessionId?: string | null
}

/** Hook return type */
export interface UseViewportReturn {
  // State
  sessionId: string | null
  slotType: ViewportSlotType | undefined
  status: ViewportStatus
  state: ViewportState
  loading: boolean
  error: string | null
  isConnected: boolean

  // Actions
  createSession: (
    type?: ViewportSlotType,
    sessionConfig?: ViewportConfig
  ) => Promise<CreateViewportResponse | null>
  executeAction: (action: string, params?: Record<string, unknown>) => Promise<ActionResponse | null>
  closeSession: () => Promise<void>
  subscribeStream: () => Promise<void>

  // Helpers
  clearError: () => void
}

/** List hook return type */
export interface UseViewportListReturn {
  sessions: ViewportSessionInfo[]
  loading: boolean
  error: string | null
  refresh: (slotType?: ViewportSlotType | null) => Promise<void>
  count: number
}

// ============================================================
// Helper: Convert API status string to ViewportStatus
// ============================================================
function toViewportStatus(status: string | undefined): ViewportStatus {
  if (!status) return 'pending'
  if (['pending', 'running', 'paused', 'stopped', 'error'].includes(status)) {
    return status as ViewportStatus
  }
  // Map alternative status values
  if (status === 'active') return 'running'
  if (status === 'closed') return 'stopped'
  return 'pending'
}

// ============================================================
// Hook Implementation
// ============================================================

export function useViewport({
  slotType,
  config = {},
  autoConnect = true,
  initialSessionId = null,
}: UseViewportOptions = {}): UseViewportReturn {
  const [sessionId, setSessionId] = useState<string | null>(null)
  const [status, setStatus] = useState<ViewportStatus>('pending')
  const [state, setState] = useState<ViewportState>({})
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const abortControllerRef = useRef<AbortController | null>(null)
  const streamActiveRef = useRef(false)
  const initialRestoreAttemptedRef = useRef(false)
  const pendingStateRef = useRef<ViewportState | null>(null)
  const pendingRafRef = useRef<number | null>(null)

  const flushPendingState = useCallback(() => {
    if (pendingRafRef.current !== null) {
      cancelAnimationFrame(pendingRafRef.current)
      pendingRafRef.current = null
    }

    if (!pendingStateRef.current) return

    const nextState = pendingStateRef.current
    pendingStateRef.current = null
    setState((prev) => ({ ...prev, ...nextState }))
  }, [])

  const scheduleStateFlush = useCallback(() => {
    if (pendingRafRef.current !== null) return
    pendingRafRef.current = requestAnimationFrame(flushPendingState)
  }, [flushPendingState])

  const queueStateUpdate = useCallback((patch: ViewportState) => {
    pendingStateRef.current = { ...(pendingStateRef.current || {}), ...patch }
    scheduleStateFlush()
  }, [scheduleStateFlush])

  useEffect(() => {
    return () => {
      if (pendingRafRef.current !== null) {
        cancelAnimationFrame(pendingRafRef.current)
        pendingRafRef.current = null
      }
      pendingStateRef.current = null
    }
  }, [])

  // Create a new viewport session
  const createSession = useCallback(
    async (
      type: ViewportSlotType | undefined = slotType,
      sessionConfig: ViewportConfig = config
    ): Promise<CreateViewportResponse | null> => {
      if (!type) {
        setError('Slot type is required')
        return null
      }

      setLoading(true)
      setError(null)

      console.log('[useViewport] Creating session:', { type, sessionConfig })

      try {
        // apiClient.createViewport returns ViewportSession directly (throws on error)
        const result: ViewportSession = await apiClient.createViewport(type, sessionConfig)

        console.log('[useViewport] Session created:', result)

        setSessionId(result.session_id || null)
        setStatus(toViewportStatus(result.status))
        setState(result.config || {})

        return {
          success: true,
          session_id: result.session_id,
          status: toViewportStatus(result.status),
          config: result.config,
        }
      } catch (err) {
        const errorMessage = (err as Error).message
        console.error('[useViewport] Session creation failed:', err)
        setError(errorMessage)
        return {
          success: false,
          error: errorMessage,
        }
      } finally {
        setLoading(false)
      }
    },
    [slotType, config]
  )

  const restoreSession = useCallback(
    async (targetSessionId: string): Promise<boolean> => {
      try {
        const session = await apiClient.getSessionInfo(targetSessionId)
        setSessionId(session.session_id || targetSessionId)
        setStatus(toViewportStatus(session.status))
        setState((session.state || session.config || {}) as ViewportState)
        setError(null)
        return true
      } catch (err) {
        console.warn('[useViewport] Failed to restore session:', targetSessionId, err)
        return false
      }
    },
    []
  )

  const executeAction = useCallback(
    async (action: string, params: Record<string, unknown> = {}): Promise<ActionResponse | null> => {
      if (!sessionId) {
        setError('No active session')
        return null
      }

      try {
        const result = await apiClient.viewportAction(sessionId, action, params)
        return result as ActionResponse
      } catch (err) {
        setError((err as Error).message)
        return null
      }
    },
    [sessionId]
  )

  const closeSession = useCallback(async (): Promise<void> => {
    if (!sessionId) return

    if (abortControllerRef.current) {
      abortControllerRef.current.abort()
      abortControllerRef.current = null
    }
    streamActiveRef.current = false

    try {
      await apiClient.closeViewport(sessionId)
    } catch (err) {
      console.warn('[useViewport] Close error:', err)
    }

    setSessionId(null)
    setStatus('stopped')
    setState({})
  }, [sessionId])

  const subscribeStream = useCallback(async (): Promise<void> => {
    if (!sessionId || streamActiveRef.current) return

    console.log('[useViewport] Subscribing to stream:', sessionId)

    if (abortControllerRef.current) {
      abortControllerRef.current.abort()
    }

    abortControllerRef.current = new AbortController()
    streamActiveRef.current = true

    try {
      await apiClient.subscribeViewportStream(
        sessionId,
        (sseEvent: SSEEvent) => {
          const eventType = sseEvent.event
          const eventData = sseEvent.data as Record<string, unknown> | undefined

          console.log('[useViewport] SSE event:', eventType, eventData ? Object.keys(eventData) : null)

          switch (eventType) {
            case 'state_update':
              if (eventData) {
                queueStateUpdate(eventData)
              }
              break

            case 'status_change':
              setStatus(toViewportStatus(eventData?.status as string))
              break

            case 'viewport_state_update': {
              // Unwrap the state from viewport wrapper
              // Backend wraps: { session_id, slot_type, state: {...}, timestamp }
              const innerState = eventData?.state as Record<string, unknown> | undefined
              if (innerState) {
                queueStateUpdate({
                  lastEvent: { event: eventType, data: eventData },
                  ...innerState,
                })
              }
              break
            }

            case 'output':
            case 'terminal_output':
            case 'browser_state':
            case 'browser_update':
            case 'code_update':
            case 'preview_update':
              queueStateUpdate({
                lastEvent: { event: eventType, data: eventData },
                ...(eventData || {}),
              })
              break

            case 'error':
            case 'viewport_error':
              setError((eventData?.message as string) || 'Unknown error')
              setStatus('error')
              break

            case 'session_closed':
              setStatus('stopped')
              streamActiveRef.current = false
              break

            default:
              queueStateUpdate({
                lastEvent: { event: eventType, data: eventData },
              })
          }
        },
        abortControllerRef.current.signal
      )
    } catch (err) {
      const error = err as Error
      if (error.name !== 'AbortError') {
        console.error('[useViewport] Stream error:', error)
        setError(error.message)
      }
    } finally {
      streamActiveRef.current = false
    }
  }, [queueStateUpdate, sessionId])

  useEffect(() => {
    initialRestoreAttemptedRef.current = false
  }, [initialSessionId])

  useEffect(() => {
    if (!autoConnect || !slotType || sessionId) {
      return
    }

    if (initialSessionId && !initialRestoreAttemptedRef.current) {
      initialRestoreAttemptedRef.current = true
      restoreSession(initialSessionId).then((ok) => {
        if (!ok) {
          createSession()
        }
      })
      return
    }

    createSession()

    return () => {
      if (abortControllerRef.current) {
        abortControllerRef.current.abort()
      }
    }
  }, [autoConnect, slotType, sessionId, initialSessionId, createSession, restoreSession])

  useEffect(() => {
    if (sessionId && status === 'running') {
      subscribeStream()
    }
  }, [sessionId, status, subscribeStream])

  return {
    sessionId,
    slotType,
    status,
    state,
    loading,
    error,
    isConnected: status === 'running',
    createSession,
    executeAction,
    closeSession,
    subscribeStream,
    clearError: () => setError(null),
  }
}

export function useViewportList(): UseViewportListReturn {
  const [sessions, setSessions] = useState<ViewportSessionInfo[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const refresh = useCallback(async (slotType: ViewportSlotType | null = null): Promise<void> => {
    setLoading(true)
    setError(null)

    try {
      const result = await apiClient.listViewports(slotType)
      setSessions((result.sessions || []) as ViewportSessionInfo[])
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    refresh()
  }, [refresh])

  return {
    sessions,
    loading,
    error,
    refresh,
    count: sessions.length,
  }
}

export default useViewport
