import { useCallback, useEffect, useMemo, useState } from 'react'

import apiClient from '../../../api/client'
import type { SessionActivitySnapshot } from '../sessionActivity'
import type { QueueWorkbenchItem, QueueWorkbenchSnapshot } from './queueWorkbenchTypes'

const normalizeText = (value: unknown): string => (typeof value === 'string' ? value.trim() : '')
const normalizeNumber = (value: unknown): number | null => (typeof value === 'number' && Number.isFinite(value) ? value : null)

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value && typeof value === 'object' && !Array.isArray(value))
}

function unwrapToolPayload(value: unknown): Record<string, unknown> {
  if (!isRecord(value)) return {}
  const output = value.output
  if (isRecord(output)) {
    if (isRecord(output.result)) return output.result
    if (isRecord(output.data)) return output.data
    return output
  }
  if (isRecord(value.result)) return value.result
  if (isRecord(value.data)) return value.data
  return value
}

function normalizeQueueItem(value: unknown): QueueWorkbenchItem | null {
  if (!isRecord(value)) return null
  const queueItemId = normalizeText(value.queue_item_id)
  if (!queueItemId) return null
  return {
    queueItemId,
    status: normalizeText(value.status) || 'queued',
    position: normalizeNumber(value.position),
    instruction: normalizeText(value.instruction),
    workerSessionId: normalizeText(value.worker_session_id) || null,
    workerAiId: normalizeText(value.worker_ai_id) || null,
    rootTicketId: normalizeText(value.root_ticket_id) || null,
    afterTicketId: normalizeText(value.after_ticket_id) || null,
    launchedTicketId: normalizeText(value.launched_ticket_id) || null,
    createdAt: normalizeText(value.created_at) || null,
    updatedAt: normalizeText(value.updated_at) || null,
    launchedAt: normalizeText(value.launched_at) || null,
    completedAt: normalizeText(value.completed_at) || null,
  }
}

function chooseInitialTicket(workers: QueueWorkbenchSnapshot['workers'], current: string | null): string | null {
  if (current && workers.some((worker) => worker.ticketId === current)) return current
  const running = workers.find((worker) => worker.ticketId && worker.status === 'running')
  if (running?.ticketId) return running.ticketId
  return workers.find((worker) => Boolean(worker.ticketId))?.ticketId || null
}

export interface UseQueueWorkbenchInput {
  sessionId?: string | null
  sessionKey: string
  sessionName?: string | null
  currentAIId?: string | null
  currentAIName?: string | null
  enabled?: boolean
  activity: SessionActivitySnapshot
}

export function useQueueWorkbench({
  sessionId = null,
  sessionKey,
  sessionName = null,
  currentAIId = null,
  currentAIName = null,
  enabled = true,
  activity,
}: UseQueueWorkbenchInput): QueueWorkbenchSnapshot {
  const [selectedTicketId, setSelectedTicketId] = useState<string | null>(null)
  const [items, setItems] = useState<QueueWorkbenchItem[]>([])
  const [loading, setLoading] = useState(false)
  const [refreshing, setRefreshing] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [lastUpdatedAt, setLastUpdatedAt] = useState<number | null>(null)

  const workers = activity.workers
  const effectiveTicketId = useMemo(() => chooseInitialTicket(workers, selectedTicketId), [selectedTicketId, workers])
  const selectedWorker = useMemo(
    () => workers.find((worker) => worker.ticketId === effectiveTicketId) || null,
    [effectiveTicketId, workers]
  )

  const refresh = useCallback(async () => {
    const ticketId = effectiveTicketId
    if (!enabled) return
    if (!ticketId) {
      setItems([])
      setError(null)
      return
    }
    setRefreshing(true)
    setLoading(true)
    try {
      const response = await apiClient.executeUtcpTool('ai_network', {
        action: 'list_queue',
        ticket_id: ticketId,
        limit: 20,
      })
      const payload = unwrapToolPayload(response)
      if (response.success === false || payload.success === false) {
        setError(normalizeText(payload.error) || normalizeText(response.error) || 'Queue refresh failed')
        return
      }
      const nextItems = Array.isArray(payload.items) ? payload.items.map(normalizeQueueItem).filter(Boolean) as QueueWorkbenchItem[] : []
      setItems(nextItems)
      setError(null)
      setLastUpdatedAt(Date.now())
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Queue refresh failed')
    } finally {
      setLoading(false)
      setRefreshing(false)
    }
  }, [effectiveTicketId, enabled])

  useEffect(() => {
    setSelectedTicketId((current) => chooseInitialTicket(workers, current))
  }, [workers])

  useEffect(() => {
    void refresh()
  }, [refresh])

  const selectTicket = useCallback((ticketId: string | null) => {
    setSelectedTicketId(normalizeText(ticketId) || null)
  }, [])

  const submitQueueInstruction = useCallback(async (instruction: string): Promise<boolean> => {
    const ticketId = effectiveTicketId
    const text = normalizeText(instruction)
    if (!enabled) return false
    if (!ticketId || !text) return false
    setSubmitting(true)
    setError(null)
    try {
      const response = await apiClient.executeUtcpTool('ai_network', {
        action: 'continue_ticket',
        route: 'queue',
        ticket_id: ticketId,
        instruction: text,
        result_policy: 'notify',
      })
      const payload = unwrapToolPayload(response)
      if (response.success === false || payload.success === false) {
        setError(normalizeText(payload.error) || normalizeText(response.error) || 'Queue submission failed')
        return false
      }
      await refresh()
      return true
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Queue submission failed')
      return false
    } finally {
      setSubmitting(false)
    }
  }, [effectiveTicketId, enabled, refresh])

  return {
    sessionId: activity.sessionId,
    sessionKey: activity.sessionKey,
    sessionName: activity.sessionName || null,
    workers,
    selectedTicketId: effectiveTicketId,
    selectedWorker,
    items,
    loading,
    refreshing,
    submitting,
    error,
    lastUpdatedAt,
    canSubmit: Boolean(effectiveTicketId),
    selectTicket,
    refresh,
    submitQueueInstruction,
  }
}
