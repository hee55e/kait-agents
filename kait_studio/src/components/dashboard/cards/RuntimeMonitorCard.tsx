import { useEffect, useState } from 'react'
import { Activity, Loader2, RefreshCw, Square, StopCircle } from 'lucide-react'
import {
  dashboardApi,
  type DashboardRuntimeMonitorAIGroup,
  type DashboardRuntimeMonitorBudget,
  type DashboardRuntimeMonitorExecution,
  type DashboardRuntimeMonitorResponse,
  type DashboardRuntimeMonitorSession,
} from '../services/dashboardApi'
import { useTranslation } from '../../../locales'

const POLL_INTERVAL_MS = 4000

function isAdminUser(user: Record<string, unknown> | null): boolean {
  return user?.is_admin === true
}

function formatDateTime(value?: string | null): string {
  if (!value) return '-'
  const parsed = new Date(value)
  if (Number.isNaN(parsed.getTime())) return '-'
  return parsed.toLocaleString()
}

function formatCount(value?: number | null): string {
  return typeof value === 'number' ? value.toLocaleString() : '0'
}

function formatStep(execution: DashboardRuntimeMonitorExecution): string {
  const step = typeof execution.current_step === 'number' ? execution.current_step : null
  const total = typeof execution.total_steps === 'number' ? execution.total_steps : null
  if (step === null && total === null) return '-'
  if (step !== null && total !== null && total > 0) return `${step}/${total}`
  if (step !== null) return String(step)
  return `?/${total}`
}

function formatBudget(budget: DashboardRuntimeMonitorBudget): string {
  const promptBudget = typeof budget.prompt_budget === 'number' ? budget.prompt_budget : null
  const usedTokens = typeof budget.used_tokens === 'number' ? budget.used_tokens : null
  if (promptBudget === null || usedTokens === null) return '-'
  const ratio = typeof budget.usage_percent === 'number' ? ` (${budget.usage_percent.toFixed(1)}%)` : ''
  return `${usedTokens.toLocaleString()} / ${promptBudget.toLocaleString()}${ratio}`
}

function statusClassName(status: string): string {
  switch (status.trim().toLowerCase()) {
    case 'running':
    case 'streaming':
      return 'border-status-success/30 bg-status-success/10 text-status-success'
    case 'pending':
    case 'queued':
      return 'border-status-warning/30 bg-status-warning/10 text-status-warning'
    default:
      return 'border-ide-border bg-ide-bg-secondary text-ide-muted'
  }
}

interface RuntimeMonitorCardProps {
  user: Record<string, unknown> | null
}

function RuntimeMonitorExecutionRow({
  execution,
  actionKey,
  onCancel,
  t,
}: {
  execution: DashboardRuntimeMonitorExecution
  actionKey: string | null
  onCancel: (execution: DashboardRuntimeMonitorExecution) => Promise<void>
  t: ReturnType<typeof useTranslation>['t']
}) {
  return (
    <div className="dashboard-list-panel flex flex-col gap-2.5 xl:flex-row xl:items-center xl:justify-between">
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-2">
          <code className="text-[11px] text-ide-muted">{execution.execution_id}</code>
          <span className={`rounded-full border px-2 py-0.5 text-[11px] ${statusClassName(execution.status)}`}>
            {execution.status}
          </span>
        </div>
        <div className="mt-2 grid gap-2 text-[11px] text-ide-muted md:grid-cols-4">
          <span>{t('dashboard.runtimeMonitor.executionMeta.step', { step: formatStep(execution) })}</span>
          <span>
            {t('dashboard.runtimeMonitor.executionMeta.lastEvent', {
              event: execution.last_event_type || '-',
            })}
          </span>
          <span>
            {t('dashboard.runtimeMonitor.executionMeta.budget', {
              budget: formatBudget(execution.budget),
            })}
          </span>
          <span>
            {t('dashboard.runtimeMonitor.executionMeta.updatedAt', {
              time: formatDateTime(execution.updated_at),
            })}
          </span>
        </div>
      </div>

      <button
        type="button"
        className="btn-icon shrink-0"
        title={t('dashboard.runtimeMonitor.actions.stopExecution')}
        onClick={() => void onCancel(execution)}
        disabled={actionKey !== null}
      >
        {actionKey === `execution:${execution.execution_id}` ? (
          <Loader2 size={14} className="animate-spin" />
        ) : (
          <Square size={14} />
        )}
      </button>
    </div>
  )
}

function RuntimeMonitorSessionCard({
  session,
  actionKey,
  onCancelSession,
  onCancelExecution,
  t,
}: {
  session: DashboardRuntimeMonitorSession
  actionKey: string | null
  onCancelSession: (session: DashboardRuntimeMonitorSession) => Promise<void>
  onCancelExecution: (execution: DashboardRuntimeMonitorExecution) => Promise<void>
  t: ReturnType<typeof useTranslation>['t']
}) {
  return (
    <section className="dashboard-list-panel rounded-xl">
      <div className="flex flex-col gap-3 lg:flex-row lg:items-start lg:justify-between">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <h4 className="truncate text-sm font-semibold text-ide-text">
              {session.session_name || session.session_id || session.monitor_key}
            </h4>
            {session.statuses.map((status) => (
              <span
                key={`${session.monitor_key}-${status}`}
                className={`rounded-full border px-2 py-0.5 text-[11px] font-medium ${statusClassName(status)}`}
              >
                {status}
              </span>
            ))}
          </div>
          <p className="mt-1 text-xs text-ide-muted">
            {t('dashboard.runtimeMonitor.sessionMeta', {
              user: session.user_label,
            })}
          </p>
          {session.session_id && <code className="mt-1 block text-[11px] text-ide-muted">{session.session_id}</code>}
          {session.request_preview && <p className="mt-2 line-clamp-2 text-xs text-ide-text">{session.request_preview}</p>}
        </div>

        <div className="flex shrink-0 items-center gap-2">
          {session.can_cancel_session && session.session_id && (
            <button
              type="button"
              className="btn-icon"
              title={t('dashboard.runtimeMonitor.actions.stopSession')}
              onClick={() => void onCancelSession(session)}
              disabled={actionKey !== null}
            >
              {actionKey === `session:${session.session_id}` ? (
                <Loader2 size={14} className="animate-spin" />
              ) : (
                <Square size={14} />
              )}
            </button>
          )}
        </div>
      </div>

      <div className="mt-3 grid gap-2 md:grid-cols-4">
        <div className="rounded-lg border border-ide-border px-3 py-2">
          <div className="text-[11px] text-ide-muted">{t('dashboard.runtimeMonitor.labels.executionCount')}</div>
          <div className="mt-1 text-sm font-semibold text-ide-text">{formatCount(session.active_execution_count)}</div>
        </div>
        <div className="rounded-lg border border-ide-border px-3 py-2">
          <div className="text-[11px] text-ide-muted">{t('dashboard.runtimeMonitor.labels.budget')}</div>
          <div className="mt-1 text-sm font-semibold text-ide-text">{formatBudget(session.budget)}</div>
        </div>
        <div className="rounded-lg border border-ide-border px-3 py-2">
          <div className="text-[11px] text-ide-muted">{t('dashboard.runtimeMonitor.labels.tokens')}</div>
          <div className="mt-1 text-sm font-semibold text-ide-text">{formatCount(session.token_totals.total_tokens)}</div>
        </div>
        <div className="rounded-lg border border-ide-border px-3 py-2">
          <div className="text-[11px] text-ide-muted">{t('dashboard.runtimeMonitor.labels.updatedAt')}</div>
          <div className="mt-1 text-sm font-semibold text-ide-text">{formatDateTime(session.updated_at)}</div>
        </div>
      </div>

      <div className="mt-3 space-y-2">
        {session.executions.map((execution) => (
          <RuntimeMonitorExecutionRow
            key={execution.execution_id}
            execution={execution}
            actionKey={actionKey}
            onCancel={onCancelExecution}
            t={t}
          />
        ))}
      </div>
    </section>
  )
}

function RuntimeMonitorAIGroupCard({
  aiGroup,
  actionKey,
  onCancelSession,
  onCancelExecution,
  t,
}: {
  aiGroup: DashboardRuntimeMonitorAIGroup
  actionKey: string | null
  onCancelSession: (session: DashboardRuntimeMonitorSession) => Promise<void>
  onCancelExecution: (execution: DashboardRuntimeMonitorExecution) => Promise<void>
  t: ReturnType<typeof useTranslation>['t']
}) {
  return (
    <article className="dashboard-list-panel rounded-2xl px-3.5 py-3">
      <div className="flex flex-col gap-3">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="truncate text-sm font-semibold text-ide-text">{aiGroup.ai_name}</h3>
            {aiGroup.statuses.map((status) => (
              <span
                key={`${aiGroup.monitor_key}-${status}`}
                className={`rounded-full border px-2 py-0.5 text-[11px] font-medium ${statusClassName(status)}`}
              >
                {status}
              </span>
            ))}
          </div>
          <p className="mt-1 text-xs text-ide-muted">
            {t('dashboard.runtimeMonitor.aiMeta', {
              sessions: aiGroup.active_session_count,
              executions: aiGroup.active_execution_count,
            })}
          </p>
        </div>

        <div className="grid gap-2 md:grid-cols-5">
          <div className="rounded-lg border border-ide-border bg-ide-bg px-3 py-2">
            <div className="text-[11px] text-ide-muted">{t('dashboard.runtimeMonitor.labels.sessionCount')}</div>
            <div className="mt-1 text-sm font-semibold text-ide-text">{formatCount(aiGroup.active_session_count)}</div>
          </div>
          <div className="rounded-lg border border-ide-border bg-ide-bg px-3 py-2">
            <div className="text-[11px] text-ide-muted">{t('dashboard.runtimeMonitor.labels.executionCount')}</div>
            <div className="mt-1 text-sm font-semibold text-ide-text">{formatCount(aiGroup.active_execution_count)}</div>
          </div>
          <div className="rounded-lg border border-ide-border bg-ide-bg px-3 py-2">
            <div className="text-[11px] text-ide-muted">{t('dashboard.runtimeMonitor.labels.budget')}</div>
            <div className="mt-1 text-sm font-semibold text-ide-text">{formatBudget(aiGroup.budget)}</div>
          </div>
          <div className="rounded-lg border border-ide-border bg-ide-bg px-3 py-2">
            <div className="text-[11px] text-ide-muted">{t('dashboard.runtimeMonitor.labels.tokens')}</div>
            <div className="mt-1 text-sm font-semibold text-ide-text">{formatCount(aiGroup.token_totals.total_tokens)}</div>
          </div>
          <div className="rounded-lg border border-ide-border bg-ide-bg px-3 py-2">
            <div className="text-[11px] text-ide-muted">{t('dashboard.runtimeMonitor.labels.updatedAt')}</div>
            <div className="mt-1 text-sm font-semibold text-ide-text">{formatDateTime(aiGroup.updated_at)}</div>
          </div>
        </div>
      </div>

      <div className="mt-4 space-y-3">
        {aiGroup.sessions.map((session) => (
          <RuntimeMonitorSessionCard
            key={session.monitor_key}
            session={session}
            actionKey={actionKey}
            onCancelSession={onCancelSession}
            onCancelExecution={onCancelExecution}
            t={t}
          />
        ))}
      </div>
    </article>
  )
}

export default function RuntimeMonitorCard({ user }: RuntimeMonitorCardProps) {
  const { t } = useTranslation()
  const [payload, setPayload] = useState<DashboardRuntimeMonitorResponse | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [actionKey, setActionKey] = useState<string | null>(null)

  const isAdmin = isAdminUser(user)

  useEffect(() => {
    if (!isAdmin) {
      setPayload(null)
      setError(null)
      setLoading(false)
      return
    }

    let disposed = false

    const load = async (silent = false) => {
      try {
        if (!silent) setLoading(true)
        const next = await dashboardApi.getRuntimeMonitor()
        if (disposed) return
        setPayload(next)
        setError(null)
      } catch (err) {
        if (disposed) return
        setError(err instanceof Error ? err.message : t('dashboard.runtimeMonitor.errors.loadFailed'))
      } finally {
        if (!disposed && !silent) {
          setLoading(false)
        }
      }
    }

    void load()
    const timerId = window.setInterval(() => {
      void load(true)
    }, POLL_INTERVAL_MS)

    return () => {
      disposed = true
      window.clearInterval(timerId)
    }
  }, [isAdmin, t])

  if (!isAdmin) return null

  const summary = payload?.summary
  // Live token/budget/last-event fields only exist for executions this process observed.
  const liveObserved = (summary?.runtime_observed_executions ?? 0) > 0
  const aiGroups = payload?.ai_groups || []
  const hasActiveExecutions = (summary?.active_execution_count ?? 0) > 0

  const refresh = async () => {
    try {
      setLoading(true)
      const next = await dashboardApi.getRuntimeMonitor()
      setPayload(next)
      setError(null)
    } catch (err) {
      setError(err instanceof Error ? err.message : t('dashboard.runtimeMonitor.errors.loadFailed'))
    } finally {
      setLoading(false)
    }
  }

  const runAction = async (key: string, fn: () => Promise<unknown>) => {
    try {
      setActionKey(key)
      await fn()
      const next = await dashboardApi.getRuntimeMonitor()
      setPayload(next)
      setError(null)
    } catch (err) {
      setError(err instanceof Error ? err.message : t('dashboard.runtimeMonitor.errors.cancelFailed'))
    } finally {
      setActionKey(null)
    }
  }

  const cancelAll = async () => {
    if (!hasActiveExecutions) return
    const confirmed = window.confirm(t('dashboard.runtimeMonitor.confirm.stopAll'))
    if (!confirmed) return
    await runAction('all', () => dashboardApi.cancelRuntimeMonitorAll())
  }

  const cancelSession = async (session: DashboardRuntimeMonitorSession) => {
    const sessionId = session.session_id
    if (!sessionId) return
    const confirmed = window.confirm(
      t('dashboard.runtimeMonitor.confirm.stopSession', {
        session: session.session_name || sessionId,
      })
    )
    if (!confirmed) return
    await runAction(`session:${sessionId}`, () => dashboardApi.cancelRuntimeMonitorSession(sessionId))
  }

  const cancelExecution = async (execution: DashboardRuntimeMonitorExecution) => {
    const confirmed = window.confirm(
      t('dashboard.runtimeMonitor.confirm.stopExecution', {
        execution: execution.execution_id,
      })
    )
    if (!confirmed) return
    await runAction(`execution:${execution.execution_id}`, () =>
      dashboardApi.cancelRuntimeMonitorExecution(execution.execution_id)
    )
  }

  return (
    <section className="dashboard-feature-card dashboard-feature-card--dense">
      <header className="mb-3 flex items-center justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <Activity size={16} className="text-ide-accent" />
            <h2 className="text-sm font-semibold text-ide-text">{t('dashboard.runtimeMonitor.title')}</h2>
          </div>
          <p className="mt-1 dashboard-support-copy">{t('dashboard.runtimeMonitor.description')}</p>
        </div>

        <div className="flex shrink-0 items-center gap-2">
          <button
            type="button"
            className="btn-icon"
            title={t('dashboard.runtimeMonitor.refreshTitle')}
            onClick={refresh}
            disabled={loading || actionKey !== null}
          >
            {loading ? <Loader2 size={14} className="animate-spin" /> : <RefreshCw size={14} />}
          </button>
          <button
            type="button"
            className="btn-icon"
            title={t('dashboard.runtimeMonitor.actions.stopAll')}
            onClick={() => void cancelAll()}
            disabled={!hasActiveExecutions || actionKey !== null}
          >
            {actionKey === 'all' ? <Loader2 size={14} className="animate-spin" /> : <StopCircle size={14} />}
          </button>
        </div>
      </header>

      <div className="grid gap-2 md:grid-cols-5">
        <article className="dashboard-kpi-tile">
          <p className="dashboard-kpi-label">{t('dashboard.runtimeMonitor.stats.activeAIs')}</p>
          <p className="dashboard-kpi-value">{formatCount(summary?.active_ai_count)}</p>
        </article>
        <article className="dashboard-kpi-tile">
          <p className="dashboard-kpi-label">{t('dashboard.runtimeMonitor.stats.activeSessions')}</p>
          <p className="dashboard-kpi-value">{formatCount(summary?.active_session_count)}</p>
        </article>
        <article className="dashboard-kpi-tile">
          <p className="dashboard-kpi-label">{t('dashboard.runtimeMonitor.stats.activeExecutions')}</p>
          <p className="dashboard-kpi-value">{formatCount(summary?.active_execution_count)}</p>
        </article>
        {/* Live counters come from a process-local observation dict. With the arq
            backend the execution runs in the graph-worker process, so this API process
            has no record and these fields are ABSENT — rendering formatCount(0) printed
            a hard "0 tokens" over a turn that was actively burning tokens. */}
        <article className="dashboard-kpi-tile">
          <p className="dashboard-kpi-label">{t('dashboard.runtimeMonitor.stats.liveBudget')}</p>
          <p className="dashboard-kpi-value text-base">
            {liveObserved ? formatBudget(summary?.budget || {}) : '—'}
          </p>
        </article>
        <article className="dashboard-kpi-tile">
          <p className="dashboard-kpi-label">{t('dashboard.runtimeMonitor.stats.liveTokens')}</p>
          <p className="dashboard-kpi-value">
            {liveObserved ? formatCount(summary?.token_totals.total_tokens) : '—'}
          </p>
        </article>
      </div>

      {!liveObserved && (summary?.active_execution_count ?? 0) > 0 && (
        <p className="dashboard-support-copy mt-2">{t('dashboard.runtimeMonitor.liveUnavailable')}</p>
      )}

      <div className="mt-3 flex items-center justify-between gap-3">
        <p className="text-[11px] text-ide-muted">
          {t('dashboard.runtimeMonitor.generatedAt', {
            time: formatDateTime(payload?.generated_at),
          })}
        </p>
        <p className="text-[11px] text-ide-muted">
          {t('dashboard.runtimeMonitor.statusLine', {
            running: summary?.running_count ?? 0,
            pending: summary?.pending_count ?? 0,
          })}
        </p>
      </div>

      {error && <p className="mt-3 text-xs text-status-error">{error}</p>}

      {loading && payload === null ? (
        <div className="mt-4 flex items-center gap-2 rounded-xl border border-ide-border px-4 py-5 text-sm text-ide-muted">
          <Loader2 size={14} className="animate-spin" />
          <span>{t('dashboard.runtimeMonitor.loading')}</span>
        </div>
      ) : aiGroups.length === 0 ? (
        <div className="mt-4 rounded-xl border border-dashed border-ide-border px-4 py-5 text-sm text-ide-muted">
          {t('dashboard.runtimeMonitor.empty')}
        </div>
      ) : (
        <div className="mt-3 space-y-3">
          {aiGroups.map((aiGroup) => (
            <RuntimeMonitorAIGroupCard
              key={aiGroup.monitor_key}
              aiGroup={aiGroup}
              actionKey={actionKey}
              onCancelSession={cancelSession}
              onCancelExecution={cancelExecution}
              t={t}
            />
          ))}
        </div>
      )}
    </section>
  )
}
