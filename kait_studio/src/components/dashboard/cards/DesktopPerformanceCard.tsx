import { useEffect, useMemo, useRef, useState } from 'react'
import {
  BarChart3,
  Camera,
  FolderOpen,
  Gauge,
  Loader2,
  Play,
  RefreshCw,
  ShieldCheck,
  Square,
  WandSparkles,
} from 'lucide-react'
import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { useTranslation, type TranslationKey } from '../../../locales'
import { hasKaitDesktopBridge, isElectronRuntime } from '../../../utils/platform'
import {
  buildDesktopProcessBreakdown,
  buildDesktopTrendPoints,
  buildDesktopWindowRows,
  buildHeapSnapshotTargets,
  captureDesktopHeapSnapshot,
  detectDesktopPerformanceAlerts,
  emitDesktopPerformanceAlert,
  fetchDesktopProfilerStatus,
  openDesktopProfilerDir,
  optimizeDesktopRuntime,
  runDesktopOptimizationPill,
  snapshotDesktopProfiler,
  startDesktopProfiler,
  stopDesktopProfiler,
  subscribeDesktopProfilerStatus,
  type DesktopPerformanceAlert,
  type DesktopProfilerStatusLike,
} from '../services/desktopPerformance'

const ACTIVE_POLL_INTERVAL_MS = 5_000
const IDLE_POLL_INTERVAL_MS = 15_000
const MAX_ALERT_LOG_ITEMS = 10

type SnapshotCheckpoint = {
  slot: 'baseline' | 'mid' | 'final'
  path: string
  target: string
  capturedAt: number
}

// Errors carry a translation key (ours) or raw text (from the desktop bridge) so the
// polling effect never has to depend on `t`, and our own copy re-renders on locale change.
type CardError =
  | { type: 'i18n'; key: TranslationKey }
  | { type: 'raw'; text: string }

function formatMegabytes(value: number): string {
  if (!Number.isFinite(value) || value <= 0) return '0 MB'
  return `${value.toFixed(value >= 100 ? 0 : 1)} MB`
}

function formatDateTime(value: number | null | undefined): string {
  if (typeof value !== 'number' || !Number.isFinite(value)) return '-'
  return new Date(value).toLocaleString()
}

function readPathFromResult(result: Record<string, unknown> | null): string | null {
  const pathValue = result?.path
  return typeof pathValue === 'string' && pathValue.trim() ? pathValue.trim() : null
}

function readTargetFromResult(result: Record<string, unknown> | null, fallback: string): string {
  const targetValue = result?.target
  return typeof targetValue === 'string' && targetValue.trim() ? targetValue.trim() : fallback
}

function readNotesFromOptimizeResult(result: Record<string, unknown> | null): string[] {
  const notes = result?.notes
  return Array.isArray(notes) ? notes.filter((note): note is string => typeof note === 'string') : []
}

export default function DesktopPerformanceCard() {
  const { t } = useTranslation()
  const electronRuntime = isElectronRuntime()
  const hasBridge = hasKaitDesktopBridge()
  const [status, setStatus] = useState<DesktopProfilerStatusLike | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<CardError | null>(null)
  const [actionKey, setActionKey] = useState<string | null>(null)
  const [alertsLog, setAlertsLog] = useState<DesktopPerformanceAlert[]>([])
  const [selectedHeapTarget, setSelectedHeapTarget] = useState('main')
  const [snapshotCheckpoints, setSnapshotCheckpoints] = useState<SnapshotCheckpoint[]>([])
  const previousStatusRef = useRef<DesktopProfilerStatusLike | null>(null)

  useEffect(() => {
    if (!electronRuntime || !hasBridge) return

    let disposed = false
    let timerId: number | null = null

    const applyStatus = (nextStatus: DesktopProfilerStatusLike | null) => {
      if (disposed || !nextStatus) return
      const previousStatus = previousStatusRef.current
      previousStatusRef.current = nextStatus
      setStatus(nextStatus)

      const detectedAlerts = detectDesktopPerformanceAlerts(previousStatus, nextStatus)
      if (detectedAlerts.length > 0) {
        setAlertsLog((prev) => {
          const merged = [...detectedAlerts, ...prev.filter((item) => !detectedAlerts.some((next) => next.id === item.id))]
          return merged.slice(0, MAX_ALERT_LOG_ITEMS)
        })
        for (const alert of detectedAlerts) {
          emitDesktopPerformanceAlert(alert)
        }
      }

      if (timerId) {
        window.clearInterval(timerId)
        timerId = null
      }
      const nextInterval = nextStatus.active ? ACTIVE_POLL_INTERVAL_MS : IDLE_POLL_INTERVAL_MS
      timerId = window.setInterval(() => {
        void refresh(true)
      }, nextInterval)
    }

    const refresh = async (silent = false) => {
      try {
        if (!silent) setLoading(true)
        const nextStatus = await fetchDesktopProfilerStatus()
        if (!nextStatus) {
          if (!disposed) {
            setError({ type: 'i18n', key: 'dashboard.desktopPerformance.errors.bridgeUnavailable' })
          }
          return
        }
        if (!disposed) {
          setError(null)
          applyStatus(nextStatus)
        }
      } catch (err) {
        if (!disposed) {
          setError(
            err instanceof Error
              ? { type: 'raw', text: err.message }
              : { type: 'i18n', key: 'dashboard.desktopPerformance.errors.statusFailed' }
          )
        }
      } finally {
        if (!disposed && !silent) {
          setLoading(false)
        }
      }
    }

    void refresh()
    const unsubscribe = subscribeDesktopProfilerStatus((nextStatus) => {
      applyStatus(nextStatus)
    })

    return () => {
      disposed = true
      if (timerId) {
        window.clearInterval(timerId)
      }
      unsubscribe?.()
    }
  }, [electronRuntime, hasBridge])

  const trendPoints = useMemo(() => buildDesktopTrendPoints(status), [status])
  const processBreakdown = useMemo(() => buildDesktopProcessBreakdown(status), [status])
  const windowRows = useMemo(() => buildDesktopWindowRows(status), [status])
  const heapTargets = useMemo(() => buildHeapSnapshotTargets(status), [status])

  useEffect(() => {
    if (!heapTargets.some((target) => target.value === selectedHeapTarget)) {
      setSelectedHeapTarget(heapTargets[0]?.value || 'main')
    }
  }, [heapTargets, selectedHeapTarget])

  const latestSummary = status?.latestSummary as Record<string, unknown> | null
  const latestSample = status?.latestSample as Record<string, unknown> | null
  const mainHeapMb = latestSummary ? Number(latestSummary.mainUsedHeapSize || 0) / 1024 : 0
  const totalWorkingSetMb = latestSummary ? Number(latestSummary.totalWorkingSetSize || 0) / 1024 : 0
  const processCount = latestSummary ? Number(latestSummary.totalProcessCount || 0) : 0

  const hasProfilerData =
    mainHeapMb > 0 ||
    totalWorkingSetMb > 0 ||
    processCount > 0 ||
    trendPoints.length > 0 ||
    processBreakdown.length > 0 ||
    windowRows.length > 0 ||
    Boolean(status?.lastHeapSnapshotPath)
  const showIdleState = !status?.active && !hasProfilerData

  const notAvailableLabel = t('dashboard.common.na')
  const capabilityYes = t('dashboard.desktopPerformance.notes.yes')
  const capabilityNo = t('dashboard.desktopPerformance.notes.no')
  const errorText = error ? (error.type === 'i18n' ? t(error.key) : error.text) : null

  const runAction = async (key: string, task: () => Promise<Record<string, unknown> | null>) => {
    try {
      setActionKey(key)
      setError(null)
      const result = await task()
      const refreshed = await fetchDesktopProfilerStatus()
      if (refreshed) {
        previousStatusRef.current = refreshed
        setStatus(refreshed)
      }
      return result
    } catch (err) {
      setError(
        err instanceof Error
          ? { type: 'raw', text: err.message }
          : { type: 'i18n', key: 'dashboard.desktopPerformance.errors.actionFailed' }
      )
      return null
    } finally {
      setActionKey(null)
    }
  }

  const handleStartStop = async () => {
    if (status?.active) {
      await runAction('stop-profiler', stopDesktopProfiler)
      return
    }
    await runAction('start-profiler', startDesktopProfiler)
  }

  const handleSnapshot = async () => {
    await runAction('snapshot-profiler', snapshotDesktopProfiler)
  }

  const handleOpenDir = async () => {
    await runAction('open-profiler-dir', openDesktopProfilerDir)
  }

  const handleOptimize = async () => {
    const result = await runAction('optimize-runtime', runDesktopOptimizationPill)
    if (!result) return
    const notes = readNotesFromOptimizeResult((result.optimizeResult as Record<string, unknown> | null) ?? null)
    if (notes.length > 0) {
      const optimizationAlert = {
        id: `optimization:${Date.now()}`,
        severity: 'warning' as const,
        title: t('dashboard.desktopPerformance.alerts.optimizationApplied'),
        message: notes.join(' '),
        createdAt: Date.now(),
      }
      setAlertsLog((prev) => [optimizationAlert, ...prev].slice(0, MAX_ALERT_LOG_ITEMS))
    }
  }

  const captureCheckpoint = async (slot: SnapshotCheckpoint['slot']) => {
    const result = await runAction(`heap-${slot}`, () => captureDesktopHeapSnapshot(selectedHeapTarget))
    const path = readPathFromResult(result)
    if (!path) return
    setSnapshotCheckpoints((prev) => {
      const next = prev.filter((item) => item.slot !== slot)
      next.push({
        slot,
        path,
        target: readTargetFromResult(result, selectedHeapTarget),
        capturedAt: Date.now(),
      })
      return next.sort((a, b) => a.capturedAt - b.capturedAt)
    })
  }

  if (!electronRuntime) {
    return (
      <section className="dashboard-feature-card dashboard-feature-card--dense">
        <header className="mb-3 flex items-center gap-2">
          <BarChart3 size={16} className="text-ide-accent" />
          <h2 className="text-sm font-semibold text-ide-text">{t('dashboard.desktopPerformance.title')}</h2>
        </header>
        <p className="text-sm text-ide-muted">
          {t('dashboard.desktopPerformance.electronOnly')}
        </p>
      </section>
    )
  }

  return (
    <section className="dashboard-feature-card dashboard-feature-card--dense">
      <header className="mb-3 flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <BarChart3 size={16} className="text-ide-accent" />
            <h2 className="text-sm font-semibold text-ide-text">{t('dashboard.desktopPerformance.title')}</h2>
            {status?.active ? (
              <span className="rounded-full border border-status-success/30 bg-status-success/10 px-2 py-0.5 text-[10px] font-semibold uppercase tracking-[0.08em] text-status-success">
                {t('dashboard.desktopPerformance.status.active')}
              </span>
            ) : (
              <span className="rounded-full border border-ide-border px-2 py-0.5 text-[10px] font-semibold uppercase tracking-[0.08em] text-ide-muted">
                {t('dashboard.desktopPerformance.status.idle')}
              </span>
            )}
          </div>
          <p className="mt-1 text-xs text-ide-muted">
            {t('dashboard.desktopPerformance.description')}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            className="btn-primary"
            onClick={() => void handleStartStop()}
            disabled={actionKey !== null || !hasBridge}
          >
            {actionKey === 'start-profiler' || actionKey === 'stop-profiler' ? (
              <Loader2 size={14} className="animate-spin" />
            ) : status?.active ? (
              <Square size={14} />
            ) : (
              <Play size={14} />
            )}
            <span>
              {status?.active
                ? t('dashboard.desktopPerformance.actions.stop')
                : t('dashboard.desktopPerformance.actions.start')}
            </span>
          </button>
          {!showIdleState && (
            <>
              <button
                type="button"
                className="btn-secondary"
                onClick={() => void handleSnapshot()}
                disabled={actionKey !== null || !hasBridge}
              >
                {actionKey === 'snapshot-profiler' ? <Loader2 size={14} className="animate-spin" /> : <Camera size={14} />}
                <span>{t('dashboard.desktopPerformance.actions.snapshot')}</span>
              </button>
              <button
                type="button"
                className="btn-secondary"
                onClick={() => void handleOptimize()}
                disabled={actionKey !== null || !hasBridge}
              >
                {actionKey === 'optimize-runtime' ? <Loader2 size={14} className="animate-spin" /> : <WandSparkles size={14} />}
                <span>{t('dashboard.desktopPerformance.actions.optimizationPill')}</span>
              </button>
              <button
                type="button"
                className="btn-icon"
                onClick={() => void handleOpenDir()}
                disabled={actionKey !== null || !hasBridge}
                title={t('dashboard.desktopPerformance.actions.openDirTitle')}
              >
                {actionKey === 'open-profiler-dir' ? <Loader2 size={14} className="animate-spin" /> : <FolderOpen size={14} />}
              </button>
            </>
          )}
          <button
            type="button"
            className="btn-icon"
            onClick={() => void runAction('refresh-profiler', async () => (await fetchDesktopProfilerStatus()) as any)}
            disabled={actionKey !== null || !hasBridge}
            title={t('dashboard.desktopPerformance.actions.refreshTitle')}
          >
            {actionKey === 'refresh-profiler' || loading ? <Loader2 size={14} className="animate-spin" /> : <RefreshCw size={14} />}
          </button>
        </div>
      </header>

      {showIdleState ? (
        <div className="flex min-h-[190px] flex-col items-center justify-center rounded-xl border border-dashed border-ide-border px-6 py-8 text-center">
          <div className="flex h-10 w-10 items-center justify-center rounded-full bg-ide-bg-secondary text-ide-accent">
            <Gauge size={18} />
          </div>
          <h3 className="mt-3 text-sm font-semibold text-ide-text">
            {t('dashboard.desktopPerformance.idle.title')}
          </h3>
          <p className="mt-1 max-w-xl text-xs leading-5 text-ide-muted">
            {t('dashboard.desktopPerformance.idle.description')}
          </p>
        </div>
      ) : (
        <>
      <div className="grid gap-2 md:grid-cols-4">
        <article className="dashboard-kpi-tile">
          <p className="dashboard-kpi-label">{t('dashboard.desktopPerformance.kpi.mainHeap')}</p>
          <p className="dashboard-kpi-value">{formatMegabytes(mainHeapMb)}</p>
        </article>
        <article className="dashboard-kpi-tile">
          <p className="dashboard-kpi-label">{t('dashboard.desktopPerformance.kpi.totalWorkingSet')}</p>
          <p className="dashboard-kpi-value">{formatMegabytes(totalWorkingSetMb)}</p>
        </article>
        <article className="dashboard-kpi-tile">
          <p className="dashboard-kpi-label">{t('dashboard.desktopPerformance.kpi.processes')}</p>
          <p className="dashboard-kpi-value">{processCount.toLocaleString()}</p>
        </article>
        <article className="dashboard-kpi-tile">
          <p className="dashboard-kpi-label">{t('dashboard.desktopPerformance.kpi.lastHeapSnapshot')}</p>
          <p className="dashboard-kpi-value text-sm">
            {status?.lastHeapSnapshotPath
              ? t('dashboard.desktopPerformance.kpi.captured')
              : t('dashboard.desktopPerformance.kpi.none')}
          </p>
        </article>
      </div>

      <div className="mt-3 grid gap-3 xl:grid-cols-[1.45fr_1fr]">
        <article className="dashboard-list-panel min-h-[280px]">
          <div className="mb-2 flex items-center justify-between gap-2">
            <div>
              <p className="dashboard-eyebrow">{t('dashboard.desktopPerformance.trend.title')}</p>
              <p className="text-xs text-ide-muted">{t('dashboard.desktopPerformance.trend.description')}</p>
            </div>
          </div>
          {trendPoints.length === 0 ? (
            <div className="flex h-[240px] items-center justify-center text-sm text-ide-muted">
              {t('dashboard.desktopPerformance.trend.empty')}
            </div>
          ) : (
            <div className="h-[260px]">
              <ResponsiveContainer width="100%" height="100%">
                <LineChart data={trendPoints} margin={{ top: 8, right: 12, left: 0, bottom: 0 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke="var(--border-default)" />
                  <XAxis dataKey="label" stroke="var(--text-muted)" fontSize={11} />
                  <YAxis stroke="var(--text-muted)" fontSize={11} />
                  <Tooltip />
                  <Legend />
                  <Line type="monotone" dataKey="mainHeapMb" name={t('dashboard.desktopPerformance.trend.series.mainHeap')} stroke="var(--color-electric-cyan)" strokeWidth={2} dot={false} />
                  <Line type="monotone" dataKey="totalWorkingSetMb" name={t('dashboard.desktopPerformance.trend.series.totalWorkingSet')} stroke="var(--color-matrix-green)" strokeWidth={2} dot={false} />
                  <Line type="monotone" dataKey="rendererWorkingSetMb" name={t('dashboard.desktopPerformance.trend.series.rendererWorkingSet')} stroke="var(--color-royal-gold)" strokeWidth={2} dot={false} />
                </LineChart>
              </ResponsiveContainer>
            </div>
          )}
        </article>

        <article className="dashboard-list-panel min-h-[280px]">
          <p className="dashboard-eyebrow">{t('dashboard.desktopPerformance.breakdown.title')}</p>
          <p className="mb-2 text-xs text-ide-muted">{t('dashboard.desktopPerformance.breakdown.description')}</p>
          {processBreakdown.length === 0 ? (
            <div className="flex h-[240px] items-center justify-center text-sm text-ide-muted">
              {t('dashboard.desktopPerformance.breakdown.empty')}
            </div>
          ) : (
            <div className="h-[260px]">
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={processBreakdown} margin={{ top: 8, right: 12, left: 0, bottom: 0 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke="var(--border-default)" />
                  <XAxis dataKey="label" stroke="var(--text-muted)" fontSize={11} />
                  <YAxis stroke="var(--text-muted)" fontSize={11} />
                  <Tooltip />
                  <Legend />
                  <Bar dataKey="workingSetMb" name={t('dashboard.desktopPerformance.breakdown.series.workingSet')} fill="var(--color-matrix-green)" radius={[6, 6, 0, 0]} />
                  <Bar dataKey="privateMb" name={t('dashboard.desktopPerformance.breakdown.series.private')} fill="var(--color-electric-cyan)" radius={[6, 6, 0, 0]} />
                </BarChart>
              </ResponsiveContainer>
            </div>
          )}
        </article>
      </div>

      <div className="mt-3 grid gap-3 xl:grid-cols-[1.2fr_0.8fr]">
        <article className="dashboard-list-panel">
          <div className="mb-2 flex items-center justify-between gap-2">
            <div>
              <p className="dashboard-eyebrow">{t('dashboard.desktopPerformance.windows.title')}</p>
              <p className="text-xs text-ide-muted">{t('dashboard.desktopPerformance.windows.description')}</p>
            </div>
            <span className="text-[11px] text-ide-muted">
              {t('dashboard.desktopPerformance.windows.count', { count: windowRows.length })}
            </span>
          </div>
          <div className="overflow-x-auto">
            <table className="min-w-full text-left text-xs text-ide-text">
              <thead className="text-ide-muted">
                <tr>
                  <th className="pb-2 pr-3 font-medium">{t('dashboard.desktopPerformance.windows.columns.window')}</th>
                  <th className="pb-2 pr-3 font-medium">{t('dashboard.desktopPerformance.windows.columns.role')}</th>
                  <th className="pb-2 pr-3 font-medium">{t('dashboard.desktopPerformance.windows.columns.rendererPid')}</th>
                  <th className="pb-2 pr-3 font-medium">{t('dashboard.desktopPerformance.windows.columns.visible')}</th>
                  <th className="pb-2 font-medium">{t('dashboard.desktopPerformance.windows.columns.backgroundThrottle')}</th>
                </tr>
              </thead>
              <tbody>
                {windowRows.map((row) => (
                  <tr key={`${row.windowId ?? 'unknown'}:${row.processId ?? 'n/a'}`} className="border-t border-ide-border/70">
                    <td className="py-2 pr-3">#{row.windowId ?? notAvailableLabel}</td>
                    <td className="py-2 pr-3">{row.role}</td>
                    <td className="py-2 pr-3">{row.processId ?? notAvailableLabel}</td>
                    <td className="py-2 pr-3">
                      {row.visible === null
                        ? notAvailableLabel
                        : row.visible
                          ? t('dashboard.desktopPerformance.windows.visibleYes')
                          : t('dashboard.desktopPerformance.windows.visibleNo')}
                    </td>
                    <td className="py-2">
                      {row.backgroundThrottling === null
                        ? notAvailableLabel
                        : row.backgroundThrottling
                          ? t('dashboard.desktopPerformance.windows.throttleOn')
                          : t('dashboard.desktopPerformance.windows.throttleOff')}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </article>

        <article className="dashboard-list-panel">
          <div className="mb-2 flex items-center gap-2">
            <ShieldCheck size={16} className="text-ide-accent" />
            <div>
              <p className="dashboard-eyebrow">{t('dashboard.desktopPerformance.checkpoints.title')}</p>
              <p className="text-xs text-ide-muted">{t('dashboard.desktopPerformance.checkpoints.description')}</p>
            </div>
          </div>

          <div className="mb-3 flex flex-col gap-2">
            <label className="text-[11px] text-ide-muted" htmlFor="desktop-performance-heap-target">
              {t('dashboard.desktopPerformance.checkpoints.targetLabel')}
            </label>
            <select
              id="desktop-performance-heap-target"
              className="rounded-lg border border-ide-border bg-ide-bg px-3 py-2 text-sm text-ide-text"
              value={selectedHeapTarget}
              onChange={(event) => setSelectedHeapTarget(event.target.value)}
            >
              {heapTargets.map((target) => (
                <option key={target.value} value={target.value}>{target.label}</option>
              ))}
            </select>
          </div>

          <div className="grid gap-2 sm:grid-cols-3">
            {(['baseline', 'mid', 'final'] as const).map((slot) => (
              <button
                key={slot}
                type="button"
                className="btn-secondary justify-center"
                onClick={() => void captureCheckpoint(slot)}
                disabled={actionKey !== null || !hasBridge}
              >
                {actionKey === `heap-${slot}` ? <Loader2 size={14} className="animate-spin" /> : <Camera size={14} />}
                <span>{t(`dashboard.desktopPerformance.checkpoints.slots.${slot}`)}</span>
              </button>
            ))}
          </div>

          <div className="mt-3 space-y-2">
            {snapshotCheckpoints.length === 0 ? (
              <div className="rounded-lg border border-dashed border-ide-border px-3 py-3 text-sm text-ide-muted">
                {t('dashboard.desktopPerformance.checkpoints.empty')}
              </div>
            ) : (
              snapshotCheckpoints.map((checkpoint) => (
                <div key={checkpoint.slot} className="rounded-lg border border-ide-border px-3 py-2">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-xs font-semibold uppercase tracking-[0.08em] text-ide-text">
                      {t(`dashboard.desktopPerformance.checkpoints.slots.${checkpoint.slot}`)}
                    </span>
                    <span className="text-[11px] text-ide-muted">{formatDateTime(checkpoint.capturedAt)}</span>
                  </div>
                  <p className="mt-1 text-[11px] text-ide-muted">{checkpoint.target}</p>
                  <p className="mt-1 break-all font-mono text-[11px] text-ide-text">{checkpoint.path}</p>
                </div>
              ))
            )}
          </div>
        </article>
      </div>

      <div className="mt-3 grid gap-3 xl:grid-cols-[0.95fr_1.05fr]">
        <article className="dashboard-list-panel">
          <div className="mb-2 flex items-center gap-2">
            <Gauge size={16} className="text-ide-accent" />
            <div>
              <p className="dashboard-eyebrow">{t('dashboard.desktopPerformance.alerts.title')}</p>
              <p className="text-xs text-ide-muted">{t('dashboard.desktopPerformance.alerts.description')}</p>
            </div>
          </div>
          <div className="space-y-2">
            {alertsLog.length === 0 ? (
              <div className="rounded-lg border border-dashed border-ide-border px-3 py-3 text-sm text-ide-muted">
                {t('dashboard.desktopPerformance.alerts.empty')}
              </div>
            ) : (
              alertsLog.map((alert) => (
                <div
                  key={alert.id}
                  className={[
                    'rounded-lg border px-3 py-2',
                    alert.severity === 'critical'
                      ? 'border-status-error/30 bg-status-error/10'
                      : 'border-status-warning/30 bg-status-warning/10',
                  ].join(' ')}
                >
                  <div className="flex items-center justify-between gap-2">
                    <p className="text-sm font-semibold text-ide-text">{alert.title}</p>
                    <span className="text-[11px] text-ide-muted">{new Date(alert.createdAt).toLocaleTimeString()}</span>
                  </div>
                  <p className="mt-1 text-xs text-ide-text">{alert.message}</p>
                </div>
              ))
            )}
          </div>
        </article>

        <article className="dashboard-list-panel">
          <div className="mb-2 flex items-center gap-2">
            <WandSparkles size={16} className="text-ide-accent" />
            <div>
              <p className="dashboard-eyebrow">{t('dashboard.desktopPerformance.notes.title')}</p>
              <p className="text-xs text-ide-muted">{t('dashboard.desktopPerformance.notes.description')}</p>
            </div>
          </div>
          <div className="space-y-2 text-sm text-ide-text">
            <div className="rounded-lg border border-ide-border px-3 py-2">
              {t('dashboard.desktopPerformance.notes.autoStart')}{' '}
              <code className="font-mono text-xs">KAIT_DESKTOP_AUTO_START_PROFILER=true</code>
            </div>
            <div className="rounded-lg border border-ide-border px-3 py-2">
              {t('dashboard.desktopPerformance.notes.latestSample', {
                value: latestSample
                  ? formatDateTime(Number(latestSample.timestamp || 0))
                  : t('dashboard.desktopPerformance.notes.notCaptured'),
              })}
            </div>
            <div className="rounded-lg border border-ide-border px-3 py-2">
              {t('dashboard.desktopPerformance.notes.capabilities', {
                mainHeap: status?.capabilities?.mainHeapSnapshot ? capabilityYes : capabilityNo,
                rendererHeap: status?.capabilities?.rendererHeapSnapshot ? capabilityYes : capabilityNo,
                optimize: status?.capabilities?.optimizeRuntime ? capabilityYes : capabilityNo,
              })}
            </div>
          </div>
        </article>
      </div>

        </>
      )}
      {errorText ? <p className="mt-3 text-xs text-status-error">{errorText}</p> : null}
    </section>
  )
}
