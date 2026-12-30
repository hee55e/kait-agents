import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Loader2, Play, RefreshCw, Square, TerminalSquare } from 'lucide-react'
import {
  dashboardApi,
  type DashboardBackendLogCoverage,
  type DashboardBackendLogEntry,
  openDashboardBackendLogStream,
} from '../services/dashboardApi'
import { useTranslation } from '../../../locales'

type LogLevelFilter = 'all' | 'DEBUG' | 'INFO' | 'WARNING' | 'ERROR' | 'CRITICAL'
type TimeRangeFilter = '15m' | '1h' | '6h' | '24h' | 'all'
type StreamStatus = 'idle' | 'connecting' | 'connected' | 'reconnecting' | 'error'
type ResponseStatusFilter = 'all' | 'in_progress' | 'completed' | 'failed' | 'incomplete' | 'queued' | 'cancelled' | 'canceled'

interface LogFilterState {
  level: LogLevelFilter
  service: string
  executionId: string
  openaiResponseId: string
  responseStatus: ResponseStatusFilter
  timeRange: TimeRangeFilter
}

interface ParsedSSEEvent {
  event: string
  data: string
}

const LOG_PAGE_LIMIT = 120
const STREAM_BATCH_LIMIT = 120
const RING_BUFFER_LIMIT = 1000
const MAX_RECONNECT_DELAY_MS = 30000

const LOG_ROW_HEIGHT = 52
const LOG_OVERSCAN = 8

const DEFAULT_FILTERS: LogFilterState = {
  level: 'all',
  service: '',
  executionId: '',
  openaiResponseId: '',
  responseStatus: 'all',
  timeRange: '15m',
}

const TIME_RANGE_MINUTES: Record<TimeRangeFilter, number | null> = {
  '15m': 15,
  '1h': 60,
  '6h': 360,
  '24h': 24 * 60,
  all: null,
}

function resolveSinceISO(timeRange: TimeRangeFilter): string | undefined {
  const minutes = TIME_RANGE_MINUTES[timeRange]
  if (minutes === null) return undefined
  return new Date(Date.now() - minutes * 60 * 1000).toISOString()
}

function normalizeOptionalText(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const trimmed = value.trim()
  return trimmed || null
}

function parseSSEBuffer(input: string): { events: ParsedSSEEvent[]; rest: string } {
  const events: ParsedSSEEvent[] = []
  let cursor = 0

  while (true) {
    const separator = input.indexOf('\n\n', cursor)
    if (separator === -1) break

    const rawEvent = input.slice(cursor, separator)
    cursor = separator + 2
    if (!rawEvent.trim()) continue

    let eventName = 'message'
    const dataLines: string[] = []

    for (const line of rawEvent.split('\n')) {
      if (!line || line.startsWith(':')) continue
      if (line.startsWith('event:')) {
        eventName = line.slice(6).trim() || 'message'
        continue
      }
      if (line.startsWith('data:')) {
        dataLines.push(line.slice(5).trimStart())
      }
    }

    events.push({ event: eventName, data: dataLines.join('\n') })
  }

  return {
    events,
    rest: input.slice(cursor),
  }
}

/**
 * Ordering/dedup key for a log row.
 *
 * `entry_id` is only unique inside the store that served the row: the API
 * process-local buffer numbers from a per-process counter while the shared Redis
 * sink numbers from a global INCR. Two different records can carry the same
 * `entry_id`, so keying on it collapses distinct rows once results from both
 * stores land in the same buffer. `cursor` is comparable across both. Falls back
 * to `entry_id` for responses that predate the field.
 */
function resolveEntryKey(entry: DashboardBackendLogEntry): number {
  const cursor = Number(entry.cursor)
  if (Number.isFinite(cursor) && cursor > 0) return Math.trunc(cursor)
  const entryId = Number(entry.entry_id)
  return Number.isFinite(entryId) ? Math.trunc(entryId) : 0
}

function normalizeEntries(entries: DashboardBackendLogEntry[]): DashboardBackendLogEntry[] {
  const byKey = new Map<number, DashboardBackendLogEntry>()
  for (const entry of entries) {
    const key = resolveEntryKey(entry)
    if (!key) continue
    byKey.set(key, entry)
  }
  return [...byKey.values()].sort((left, right) => resolveEntryKey(right) - resolveEntryKey(left))
}

function formatLogTime(value: string): string {
  const parsed = new Date(value)
  if (Number.isNaN(parsed.getTime())) return value
  return parsed.toLocaleTimeString()
}

function levelClassName(level: string): string {
  switch (level) {
    case 'CRITICAL':
    case 'ERROR':
      return 'text-status-error'
    case 'WARNING':
      return 'text-status-warning'
    case 'INFO':
      return 'text-status-success'
    default:
      return 'text-ide-muted'
  }
}

function parseLogEntry(raw: unknown): DashboardBackendLogEntry | null {
  if (!raw || typeof raw !== 'object') return null
  const value = raw as Record<string, unknown>

  const entryId = Number(value.entry_id)
  const createdAt = String(value.created_at || '').trim()
  const createdAtMs = Number(value.created_at_ms)
  const level = String(value.level || '').trim().toUpperCase()
  const logger = String(value.logger || '').trim()
  const service = String(value.service || '').trim()
  const message = String(value.message || '').trim()

  if (!Number.isFinite(entryId) || entryId <= 0) return null
  if (!createdAt) return null
  if (!Number.isFinite(createdAtMs) || createdAtMs < 0) return null
  if (!level || !logger || !service || !message) return null

  const cursor = Number(value.cursor)
  const processId = Number(value.process_id)

  return {
    entry_id: Math.trunc(entryId),
    cursor: Number.isFinite(cursor) && cursor > 0 ? Math.trunc(cursor) : null,
    process_id: Number.isFinite(processId) && processId > 0 ? Math.trunc(processId) : null,
    created_at: createdAt,
    created_at_ms: Math.trunc(createdAtMs),
    level,
    logger,
    service,
    message,
    request_id: normalizeOptionalText(value.request_id),
    response_id: normalizeOptionalText(value.response_id),
    execution_id: normalizeOptionalText(value.execution_id),
    openai_response_id: normalizeOptionalText(value.openai_response_id),
    response_status: normalizeOptionalText(value.response_status)?.toLowerCase() ?? null,
  }
}

function buildListQuery(filters: LogFilterState, beforeId?: number): Record<string, string | number> {
  const query: Record<string, string | number> = {
    limit: LOG_PAGE_LIMIT,
  }

  if (filters.level !== 'all') {
    query.level = filters.level
  }

  const normalizedService = filters.service.trim()
  if (normalizedService) {
    query.service = normalizedService
  }

  const normalizedExecutionId = filters.executionId.trim()
  if (normalizedExecutionId) {
    query.execution_id = normalizedExecutionId
  }

  const normalizedOpenAIResponseId = filters.openaiResponseId.trim()
  if (normalizedOpenAIResponseId) {
    query.openai_response_id = normalizedOpenAIResponseId
  }

  if (filters.responseStatus !== 'all') {
    query.response_status = filters.responseStatus
  }

  const since = resolveSinceISO(filters.timeRange)
  if (since) {
    query.since = since
  }

  if (typeof beforeId === 'number' && Number.isFinite(beforeId)) {
    query.before_id = Math.trunc(beforeId)
  }

  return query
}

function buildCorrelationParts(entry: DashboardBackendLogEntry): string[] {
  const parts: string[] = []
  if (entry.response_status) parts.push(`status ${entry.response_status}`)
  if (entry.execution_id) parts.push(`exec ${entry.execution_id}`)
  if (entry.openai_response_id) parts.push(`resp ${entry.openai_response_id}`)
  else if (entry.response_id) parts.push(`resp ${entry.response_id}`)
  if (entry.request_id) parts.push(`req ${entry.request_id}`)
  return parts
}

function buildEntryTitle(entry: DashboardBackendLogEntry): string {
  const details = buildCorrelationParts(entry)
  return details.length > 0 ? `${entry.message}\n${details.join(' · ')}` : entry.message
}

function buildStreamQuery(filters: LogFilterState, afterId: number): URLSearchParams {
  const params = new URLSearchParams()

  if (filters.level !== 'all') {
    params.set('level', filters.level)
  }

  const normalizedService = filters.service.trim()
  if (normalizedService) {
    params.set('service', normalizedService)
  }

  const normalizedExecutionId = filters.executionId.trim()
  if (normalizedExecutionId) {
    params.set('execution_id', normalizedExecutionId)
  }

  const normalizedOpenAIResponseId = filters.openaiResponseId.trim()
  if (normalizedOpenAIResponseId) {
    params.set('openai_response_id', normalizedOpenAIResponseId)
  }

  if (filters.responseStatus !== 'all') {
    params.set('response_status', filters.responseStatus)
  }

  const since = resolveSinceISO(filters.timeRange)
  if (since) {
    params.set('since', since)
  }

  if (afterId > 0) {
    params.set('after_id', String(Math.trunc(afterId)))
  }

  params.set('batch', String(STREAM_BATCH_LIMIT))
  return params
}

export default function BackendLogsCard() {
  const { t } = useTranslation()

  const [draftFilters, setDraftFilters] = useState<LogFilterState>(DEFAULT_FILTERS)
  const [filters, setFilters] = useState<LogFilterState>(DEFAULT_FILTERS)

  const [entries, setEntries] = useState<DashboardBackendLogEntry[]>([])
  const [loading, setLoading] = useState(false)
  const [loadingMore, setLoadingMore] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [hasMore, setHasMore] = useState(false)
  const [nextBeforeId, setNextBeforeId] = useState<number | null>(null)
  const [coverage, setCoverage] = useState<DashboardBackendLogCoverage | null>(null)

  const [streamingEnabled, setStreamingEnabled] = useState(false)
  const [streamStatus, setStreamStatus] = useState<StreamStatus>('idle')
  const [streamError, setStreamError] = useState<string | null>(null)
  const [reconnectAttempt, setReconnectAttempt] = useState(0)
  const [lastEventAt, setLastEventAt] = useState<string | null>(null)

  const streamCursorRef = useRef(0)
  const viewportRef = useRef<HTMLDivElement | null>(null)
  const [scrollTop, setScrollTop] = useState(0)
  const [viewportHeight, setViewportHeight] = useState(360)

  const applyFilters = useCallback(() => {
    setFilters({
      level: draftFilters.level,
      service: draftFilters.service.trim(),
      executionId: draftFilters.executionId.trim(),
      openaiResponseId: draftFilters.openaiResponseId.trim(),
      responseStatus: draftFilters.responseStatus,
      timeRange: draftFilters.timeRange,
    })
  }, [draftFilters])

  const appendLiveEntries = useCallback((incoming: DashboardBackendLogEntry[]) => {
    const normalizedIncoming = normalizeEntries(incoming)
    if (normalizedIncoming.length === 0) return

    const newestKey = normalizedIncoming[0] ? resolveEntryKey(normalizedIncoming[0]) : 0
    if (newestKey > streamCursorRef.current) {
      streamCursorRef.current = newestKey
    }

    setEntries((previous) => {
      const seenKeys = new Set<number>(previous.map(resolveEntryKey))
      const fresh = normalizedIncoming.filter((entry) => !seenKeys.has(resolveEntryKey(entry)))
      if (fresh.length === 0) return previous

      // Live rows can arrive slightly out of cursor order when several backend
      // processes interleave, so re-sort the merge instead of prepending blindly.
      return normalizeEntries([...fresh, ...previous]).slice(0, RING_BUFFER_LIMIT)
    })
  }, [])

  const loadInitial = useCallback(async () => {
    try {
      setLoading(true)
      setError(null)
      const response = await dashboardApi.listBackendLogs(buildListQuery(filters))
      const normalized = normalizeEntries(response.entries || []).slice(0, RING_BUFFER_LIMIT)

      setEntries(normalized)
      setHasMore(Boolean(response.has_more) && normalized.length < RING_BUFFER_LIMIT)
      setNextBeforeId(response.next_before_id ?? null)
      setCoverage(response.coverage ?? null)
      streamCursorRef.current = normalized[0] ? resolveEntryKey(normalized[0]) : 0

      if (viewportRef.current) {
        viewportRef.current.scrollTop = 0
      }
      setScrollTop(0)
    } catch (err: unknown) {
      if (err instanceof Error && err.message) {
        setError(err.message)
      } else {
        setError(t('dashboard.backendLogs.errors.loadFailed'))
      }
    } finally {
      setLoading(false)
    }
  }, [filters, t])

  const loadMore = useCallback(async () => {
    if (!nextBeforeId || entries.length >= RING_BUFFER_LIMIT) return

    try {
      setLoadingMore(true)
      setError(null)
      const response = await dashboardApi.listBackendLogs(buildListQuery(filters, nextBeforeId))
      const normalized = normalizeEntries(response.entries || [])

      setEntries((previous) => {
        const seenKeys = new Set<number>(previous.map(resolveEntryKey))
        const older = normalized.filter((entry) => !seenKeys.has(resolveEntryKey(entry)))
        const merged = [...previous, ...older]
        return merged.slice(0, RING_BUFFER_LIMIT)
      })
      setHasMore(Boolean(response.has_more))
      setNextBeforeId(response.next_before_id ?? null)
      setCoverage(response.coverage ?? null)
    } catch (err: unknown) {
      if (err instanceof Error && err.message) {
        setError(err.message)
      } else {
        setError(t('dashboard.backendLogs.errors.loadFailed'))
      }
    } finally {
      setLoadingMore(false)
    }
  }, [entries.length, filters, nextBeforeId, t])

  useEffect(() => {
    void loadInitial()
  }, [loadInitial])

  useEffect(() => {
    if (!streamingEnabled) {
      setStreamStatus('idle')
      setReconnectAttempt(0)
      return
    }

    let cancelled = false
    let reconnectTimer: number | null = null
    let controller: AbortController | null = null
    let attempt = 0

    const scheduleReconnect = () => {
      if (cancelled) return
      attempt += 1
      setStreamStatus('reconnecting')
      setReconnectAttempt(attempt)

      const cappedExponent = Math.min(attempt - 1, 6)
      const delay = Math.min(MAX_RECONNECT_DELAY_MS, 1000 * (2 ** cappedExponent))
      reconnectTimer = window.setTimeout(() => {
        void connect()
      }, delay)
    }

    const connect = async () => {
      if (cancelled) return

      setStreamStatus(attempt === 0 ? 'connecting' : 'reconnecting')
      setStreamError(null)

      controller = new AbortController()
      try {
        const params = buildStreamQuery(filters, streamCursorRef.current)
        const response = await openDashboardBackendLogStream(params, controller.signal)

        setStreamStatus('connected')
        setReconnectAttempt(0)
        attempt = 0

        const body = response.body
        if (!body) {
          throw new Error('Backend log stream body is unavailable')
        }
        const reader = body.getReader()
        const decoder = new TextDecoder()
        let buffer = ''

        while (!cancelled) {
          const { done, value } = await reader.read()
          if (done) break
          if (!value) continue

          buffer += decoder.decode(value, { stream: true }).replace(/\r/g, '')
          const parsed = parseSSEBuffer(buffer)
          buffer = parsed.rest

          if (parsed.events.length === 0) continue

          const incomingLogs: DashboardBackendLogEntry[] = []
          for (const event of parsed.events) {
            if (!event.data) continue
            if (event.event === 'log') {
              try {
                const parsedEntry = parseLogEntry(JSON.parse(event.data))
                if (parsedEntry) {
                  incomingLogs.push(parsedEntry)
                }
              } catch {
                // ignore malformed event payload
              }
              continue
            }

            if (event.event === 'connected' || event.event === 'heartbeat') {
              try {
                const payload = JSON.parse(event.data) as {
                  cursor?: unknown
                  coverage?: DashboardBackendLogCoverage | null
                }
                const nextCursor = Number(payload.cursor)
                if (Number.isFinite(nextCursor) && nextCursor > streamCursorRef.current) {
                  streamCursorRef.current = Math.trunc(nextCursor)
                }
                // The live tail can cover a different set of processes than the
                // page load did (the shared sink may have dropped in between), so
                // the disclosed coverage follows the stream while it is connected.
                if (payload.coverage && typeof payload.coverage === 'object') {
                  setCoverage(payload.coverage)
                }
              } catch {
                // ignore malformed heartbeat payload
              }
              setLastEventAt(new Date().toLocaleTimeString())
            }
          }

          if (incomingLogs.length > 0) {
            appendLiveEntries(incomingLogs)
            setLastEventAt(new Date().toLocaleTimeString())
          }
        }
      } catch (err: unknown) {
        if (cancelled || controller.signal.aborted) return

        if (err instanceof Error && err.message) {
          setStreamError(err.message)
        } else {
          setStreamError(t('dashboard.backendLogs.errors.streamFailed'))
        }
        setStreamStatus('error')
      } finally {
        controller = null
        if (!cancelled) {
          scheduleReconnect()
        }
      }
    }

    void connect()

    return () => {
      cancelled = true
      if (controller) {
        controller.abort()
      }
      if (reconnectTimer !== null) {
        window.clearTimeout(reconnectTimer)
      }
    }
  }, [appendLiveEntries, filters, streamingEnabled, t])

  useEffect(() => {
    const viewport = viewportRef.current
    if (!viewport) return

    const updateHeight = () => {
      const nextHeight = viewport.clientHeight
      if (nextHeight > 0) {
        setViewportHeight(nextHeight)
      }
    }

    updateHeight()

    if (typeof ResizeObserver === 'undefined') {
      window.addEventListener('resize', updateHeight)
      return () => {
        window.removeEventListener('resize', updateHeight)
      }
    }

    const observer = new ResizeObserver(updateHeight)
    observer.observe(viewport)
    return () => {
      observer.disconnect()
    }
  }, [])

  const streamStatusLabel = useMemo(() => {
    if (streamStatus === 'connecting') return t('dashboard.backendLogs.status.connecting')
    if (streamStatus === 'connected') return t('dashboard.backendLogs.status.connected')
    if (streamStatus === 'reconnecting') {
      return t('dashboard.backendLogs.status.reconnecting', { attempt: reconnectAttempt })
    }
    if (streamStatus === 'error') return t('dashboard.backendLogs.status.error')
    return t('dashboard.backendLogs.status.idle')
  }, [reconnectAttempt, streamStatus, t])

  const coverageSummary = useMemo(() => {
    if (!coverage) return null

    const processCount = coverage.process_ids_in_result?.length ?? 0
    if (coverage.covers_all_processes) {
      return {
        tone: 'text-ide-muted',
        label:
          processCount > 0
            ? t('dashboard.backendLogs.coverage.allProcessesWithCount', { count: processCount })
            : t('dashboard.backendLogs.coverage.allProcesses'),
      }
    }

    return {
      tone: 'text-status-warning',
      label: t('dashboard.backendLogs.coverage.currentProcessOnly', {
        pid: coverage.current_process_id ?? 0,
      }),
    }
  }, [coverage, t])

  const virtualized = useMemo(() => {
    const safeViewportHeight = Math.max(1, viewportHeight)
    const visibleCount = Math.ceil(safeViewportHeight / LOG_ROW_HEIGHT) + LOG_OVERSCAN * 2
    const startIndex = Math.max(0, Math.floor(scrollTop / LOG_ROW_HEIGHT) - LOG_OVERSCAN)
    const endIndex = Math.min(entries.length, startIndex + visibleCount)

    return {
      startIndex,
      endIndex,
      topPadding: startIndex * LOG_ROW_HEIGHT,
      bottomPadding: Math.max(0, (entries.length - endIndex) * LOG_ROW_HEIGHT),
      items: entries.slice(startIndex, endIndex),
    }
  }, [entries, scrollTop, viewportHeight])

  return (
    <section className="dashboard-feature-card dashboard-feature-card--dense">
      <header className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <TerminalSquare size={16} className="text-ide-accent" />
          <h2 className="text-sm font-semibold text-ide-text">{t('dashboard.backendLogs.title')}</h2>
        </div>

        <div className="flex items-center gap-1">
          <button
            type="button"
            className="btn-icon"
            title={t('dashboard.backendLogs.refreshTitle')}
            onClick={() => void loadInitial()}
            disabled={loading || loadingMore}
          >
            {loading ? <Loader2 size={14} className="animate-spin" /> : <RefreshCw size={14} />}
          </button>

          <button
            type="button"
            className={streamingEnabled ? 'btn-danger' : 'btn-primary'}
            onClick={() => setStreamingEnabled((previous) => !previous)}
          >
            {streamingEnabled ? <Square size={14} /> : <Play size={14} />}
            <span>
              {streamingEnabled
                ? t('dashboard.backendLogs.actions.stop')
                : t('dashboard.backendLogs.actions.start')}
            </span>
          </button>
        </div>
      </header>

      <div className="dashboard-list-panel mb-3">
        <p className="dashboard-support-copy">{t('dashboard.backendLogs.description')}</p>
      </div>

      <div className="grid gap-2 lg:grid-cols-[140px_160px_minmax(0,1fr)_minmax(0,1fr)_160px_auto]">
        <select
          value={draftFilters.level}
          onChange={(event) => setDraftFilters((previous) => ({ ...previous, level: event.target.value as LogLevelFilter }))}
          className="rounded-lg border border-ide-border bg-ide-bg px-3 py-2 text-sm text-ide-text"
        >
          <option value="all">{t('dashboard.backendLogs.levels.all')}</option>
          <option value="DEBUG">{t('dashboard.backendLogs.levels.DEBUG')}</option>
          <option value="INFO">{t('dashboard.backendLogs.levels.INFO')}</option>
          <option value="WARNING">{t('dashboard.backendLogs.levels.WARNING')}</option>
          <option value="ERROR">{t('dashboard.backendLogs.levels.ERROR')}</option>
          <option value="CRITICAL">{t('dashboard.backendLogs.levels.CRITICAL')}</option>
        </select>

        <select
          value={draftFilters.timeRange}
          onChange={(event) => setDraftFilters((previous) => ({ ...previous, timeRange: event.target.value as TimeRangeFilter }))}
          className="rounded-lg border border-ide-border bg-ide-bg px-3 py-2 text-sm text-ide-text"
        >
          <option value="15m">{t('dashboard.backendLogs.timeRanges.15m')}</option>
          <option value="1h">{t('dashboard.backendLogs.timeRanges.1h')}</option>
          <option value="6h">{t('dashboard.backendLogs.timeRanges.6h')}</option>
          <option value="24h">{t('dashboard.backendLogs.timeRanges.24h')}</option>
          <option value="all">{t('dashboard.backendLogs.timeRanges.all')}</option>
        </select>

        <input
          type="text"
          value={draftFilters.service}
          onChange={(event) => setDraftFilters((previous) => ({ ...previous, service: event.target.value }))}
          placeholder={t('dashboard.backendLogs.filters.servicePlaceholder')}
          className="rounded-lg border border-ide-border bg-ide-bg px-3 py-2 text-sm text-ide-text"
        />

        <input
          type="text"
          value={draftFilters.executionId}
          onChange={(event) => setDraftFilters((previous) => ({ ...previous, executionId: event.target.value }))}
          placeholder={t('dashboard.backendLogs.filters.executionIdPlaceholder')}
          className="rounded-lg border border-ide-border bg-ide-bg px-3 py-2 text-sm text-ide-text"
        />

        <input
          type="text"
          value={draftFilters.openaiResponseId}
          onChange={(event) => setDraftFilters((previous) => ({ ...previous, openaiResponseId: event.target.value }))}
          placeholder={t('dashboard.backendLogs.filters.openaiResponseIdPlaceholder')}
          className="rounded-lg border border-ide-border bg-ide-bg px-3 py-2 text-sm text-ide-text"
        />

        <select
          value={draftFilters.responseStatus}
          onChange={(event) => setDraftFilters((previous) => ({ ...previous, responseStatus: event.target.value as ResponseStatusFilter }))}
          className="rounded-lg border border-ide-border bg-ide-bg px-3 py-2 text-sm text-ide-text"
        >
          <option value="all">{t('dashboard.backendLogs.filters.responseStatusAll')}</option>
          <option value="in_progress">{t('dashboard.backendLogs.filters.responseStatus.in_progress')}</option>
          <option value="completed">{t('dashboard.backendLogs.filters.responseStatus.completed')}</option>
          <option value="failed">{t('dashboard.backendLogs.filters.responseStatus.failed')}</option>
          <option value="incomplete">{t('dashboard.backendLogs.filters.responseStatus.incomplete')}</option>
          <option value="queued">{t('dashboard.backendLogs.filters.responseStatus.queued')}</option>
          <option value="cancelled">{t('dashboard.backendLogs.filters.responseStatus.cancelled')}</option>
          <option value="canceled">{t('dashboard.backendLogs.filters.responseStatus.canceled')}</option>
        </select>

        <button type="button" className="btn-secondary" onClick={applyFilters}>
          <span>{t('dashboard.backendLogs.filters.apply')}</span>
        </button>
      </div>

      <div className="mt-3 flex flex-wrap items-center gap-3 text-[11px] text-ide-muted">
        <span>{streamStatusLabel}</span>
        {lastEventAt && <span>{t('dashboard.backendLogs.status.lastEvent', { time: lastEventAt })}</span>}
        {coverageSummary && (
          <span className={coverageSummary.tone} title={coverage?.coverage_notice || undefined}>
            {coverageSummary.label}
          </span>
        )}
      </div>

      {error && <p className="mt-2 text-xs text-status-error">{error}</p>}
      {streamError && <p className="mt-2 text-xs text-status-error">{streamError}</p>}

      <div className="mt-3 overflow-hidden rounded-lg border border-ide-border">
        <div className="grid grid-cols-[130px_90px_220px_minmax(0,1fr)] gap-2 border-b border-ide-border px-3 py-2 text-[11px] font-semibold uppercase tracking-wide text-ide-muted">
          <span>{t('dashboard.backendLogs.table.time')}</span>
          <span>{t('dashboard.backendLogs.table.level')}</span>
          <span>{t('dashboard.backendLogs.table.service')}</span>
          <span>{t('dashboard.backendLogs.table.message')}</span>
        </div>

        <div
          ref={viewportRef}
          className="h-[340px] overflow-auto font-mono text-[11px]"
          onScroll={(event) => setScrollTop(event.currentTarget.scrollTop)}
        >
          <div style={{ height: virtualized.topPadding }} />

          {virtualized.items.map((entry) => {
            const correlationParts = buildCorrelationParts(entry)
            return (
              <div
                key={resolveEntryKey(entry)}
                className="grid grid-cols-[130px_90px_220px_minmax(0,1fr)] gap-2 border-b border-ide-border/40 px-3 py-1"
                style={{ minHeight: LOG_ROW_HEIGHT }}
                title={buildEntryTitle(entry)}
              >
                <span className="truncate leading-5 text-ide-muted">{formatLogTime(entry.created_at)}</span>
                <span className={`truncate leading-5 font-semibold ${levelClassName(entry.level)}`}>{entry.level}</span>
                <div className="min-w-0 py-1">
                  <div className="truncate leading-5 text-ide-text">{entry.service}</div>
                  <div className="truncate leading-4 text-[10px] text-ide-muted">{entry.logger}</div>
                </div>
                <div className="min-w-0 py-1">
                  <div className="truncate leading-5 text-ide-text">{entry.message}</div>
                  {correlationParts.length > 0 && (
                    <div className="truncate leading-4 text-[10px] text-ide-muted">
                      {correlationParts.join(' · ')}
                    </div>
                  )}
                </div>
              </div>
            )
          })}

          {entries.length === 0 && !loading && (
            <p className="px-3 py-6 text-xs text-ide-muted">{t('dashboard.backendLogs.empty')}</p>
          )}

          <div style={{ height: virtualized.bottomPadding }} />
        </div>
      </div>

      <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
        <button
          type="button"
          className="btn-secondary"
          onClick={() => void loadMore()}
          disabled={!hasMore || loadingMore || entries.length >= RING_BUFFER_LIMIT}
        >
          {loadingMore ? <Loader2 size={14} className="animate-spin" /> : <RefreshCw size={14} />}
          <span>{t('dashboard.backendLogs.actions.loadMore')}</span>
        </button>
        <p className="text-[11px] text-ide-muted">
          {t('dashboard.backendLogs.limitHint', { count: RING_BUFFER_LIMIT })}
        </p>
      </div>
    </section>
  )
}
