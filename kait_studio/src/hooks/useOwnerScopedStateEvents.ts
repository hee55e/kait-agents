import { useCallback, useEffect, useRef, useState } from 'react'
import { useStateEventsRouter } from '../services/stateEventsRouter'

const normalizeText = (value: unknown): string => (typeof value === 'string' ? value.trim() : '')

interface OwnerScopedStateEvent {
  event: string
  data: Record<string, unknown> | null
}

interface UseOwnerScopedStateEventsOptions {
  ownerId?: string | null
  enabled?: boolean
  onEvent?: (event: OwnerScopedStateEvent) => void
  trackConnected?: boolean
}

interface UseOwnerScopedStateEventsResult {
  connected: boolean
}

export function useOwnerScopedStateEvents({
  ownerId,
  enabled = true,
  onEvent,
  trackConnected = true,
}: UseOwnerScopedStateEventsOptions): UseOwnerScopedStateEventsResult {
  const normalizedOwnerId = normalizeText(ownerId)
  const [connected, setConnected] = useState(false)
  const onEventRef = useRef<typeof onEvent>(onEvent)
  const stateEventsRouter = useStateEventsRouter()
  const setTrackedConnected = useCallback((nextConnected: boolean) => {
    if (!trackConnected) return
    setConnected((prevConnected) => (
      prevConnected === nextConnected ? prevConnected : nextConnected
    ))
  }, [trackConnected])

  useEffect(() => {
    onEventRef.current = onEvent
  }, [onEvent])

  useEffect(() => {
    if (!enabled || !normalizedOwnerId) {
      setTrackedConnected(false)
      return
    }

    if (!stateEventsRouter) {
      setTrackedConnected(false)
      console.error('[useOwnerScopedStateEvents] StateEventsRouterProvider is required (fallback disabled).')
      return
    }

    const unsubscribe = stateEventsRouter.subscribeOwnerScope(normalizedOwnerId, {
      onEvent: (event) => {
        if (event.event === 'connected') {
          setTrackedConnected(true)
        }
        onEventRef.current?.(event)
      },
      onConnectionChange: (nextConnected) => {
        setTrackedConnected(nextConnected)
      },
    })
    return () => {
      unsubscribe()
      setTrackedConnected(false)
    }
  }, [enabled, normalizedOwnerId, setTrackedConnected, stateEventsRouter])

  return { connected: trackConnected ? connected : false }
}
