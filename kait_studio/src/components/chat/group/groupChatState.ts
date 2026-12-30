import { useEffect, useState } from 'react'
import { groupChatApi, type GroupMessage, type GroupTurn, type GroupTurnInput } from '../../../api/groupChatApi'

export interface PendingGroupMessage {
  input: GroupTurnInput
  turnId?: string | null  // undefined: submitting; null: request was not acknowledged
}
export type PendingGroupMessages = Map<string, PendingGroupMessage>

export const activeTurn = (turn: GroupTurn | null) => turn?.status === 'queued' || turn?.status === 'running'

export function newGroupMessageId() {
  if (typeof crypto.randomUUID === 'function') return crypto.randomUUID()
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  bytes[6] = (bytes[6] & 0x0f) | 0x40
  bytes[8] = (bytes[8] & 0x3f) | 0x80
  const hex = Array.from(bytes, value => value.toString(16).padStart(2, '0')).join('')
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`
}

export function useGroupRead<T>(load: (signal: AbortSignal) => Promise<T>) {
  const [value, setValue] = useState<T | null>(null)
  const [error, setError] = useState(false)
  const [revision, setRevision] = useState(0)
  const [loading, setLoading] = useState(true)
  useEffect(() => {
    const controller = new AbortController()
    void load(controller.signal).then(data => {
      if (controller.signal.aborted) return
      setValue(data)
      setError(false)
    }, () => {
      if (!controller.signal.aborted) setError(true)
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false)
    })
    return () => controller.abort()
  }, [load, revision])
  return { value, error, loading, reload: () => { setLoading(true); setRevision(n => n + 1) } }
}

export const GROUP_POLL_MS = 3000

export function useGroupTimeline(roomId: string, paused: boolean, enabled: boolean) {
  const [history, setHistory] = useState<GroupMessage[] | null>(null)
  const [turn, setTurn] = useState<GroupTurn | null>(null)
  const [historyError, setHistoryError] = useState(false)
  const [statusError, setStatusError] = useState(false)
  const [revision, setRevision] = useState(0)
  useEffect(() => {
    if (paused || !enabled) return
    let request: AbortController | undefined
    let timer: number | undefined
    function cancel() {
      request?.abort()
      window.clearTimeout(timer)
    }
    async function read() {
      cancel()
      if (document.visibilityState === 'hidden') return
      const controller = new AbortController()
      request = controller
      const { signal } = controller
      try {
        const result = await groupChatApi.current(roomId, signal)
        if (!signal.aborted) { setTurn(result); setStatusError(false) }
      } catch {
        if (!signal.aborted) setStatusError(true)
      }
      if (signal.aborted) return
      // Read history after the state sample so a terminal transition refreshes its final replies.
      try {
        const result = await groupChatApi.history(roomId, signal)
        if (!signal.aborted) { setHistory(result); setHistoryError(false) }
      } catch {
        if (!signal.aborted) setHistoryError(true)
      }
      if (!signal.aborted) timer = window.setTimeout(read, GROUP_POLL_MS)
    }
    const visibility = () => { void read() }
    document.addEventListener('visibilitychange', visibility)
    void read()
    return () => {
      document.removeEventListener('visibilitychange', visibility)
      cancel()
    }
  }, [roomId, paused, enabled, revision])
  return { history, turn, setTurn, historyError, statusError, refresh: () => setRevision(n => n + 1) }
}
