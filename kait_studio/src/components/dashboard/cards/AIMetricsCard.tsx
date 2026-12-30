import { Bot, Loader2, RefreshCw } from 'lucide-react'
import type { DashboardAIInstance, DashboardMetrics, DashboardProcessorUnit } from '../services/dashboardApi'
import { useTranslation } from '../../../locales'

interface AIMetricsCardProps {
  aiInstances: DashboardAIInstance[]
  processors: DashboardProcessorUnit[]
  metrics: DashboardMetrics | null
  loading: boolean
  metricsLoading: boolean
  error: string | null
  metricsError: string | null
  onRefresh: () => void
}

export default function AIMetricsCard({
  aiInstances,
  processors,
  metrics,
  loading,
  metricsLoading,
  error,
  metricsError,
  onRefresh,
}: AIMetricsCardProps) {
  const { t } = useTranslation()
  const llmProcessors = processors.filter((item) => item.processor_type === 'llm').length
  const toolProcessors = processors.filter((item) => item.processor_type === 'utcp' || item.processor_type === 'tool').length
  const customProcessors = processors.filter((item) => item.processor_type === 'custom').length
  // processor_type is a free string column with more values than the three predicates
  // above cover (corpus, chain, realtime), so the named tiles did not add up to the
  // total: 204 processors vs 144 LLM + 0 tool/custom, with 60 corpus in no bucket.
  const otherProcessors = Math.max(
    0,
    processors.length - llmProcessors - toolProcessors - customProcessors
  )

  // `messages_30d` counts persisted transcript rows — on the owner account 553,319
  // rows of which 308,974 are tool rows and 236,326 are assistant fragments, against
  // 4,328 real conversation turns. The turn axis is what "conversation volume" means,
  // and it is measured in summary mode too; the row count stays available but is
  // labelled for what it is.
  const recentTurns = metrics?.usage.totals.turns_30d ?? 0
  const recentSessions = metrics?.activity.sessions_30d ?? 0
  const topAiName = metrics?.activity.top_ai?.name || t('dashboard.common.na')
  const topAiShare = metrics?.activity.top_ai ? `${Math.round(metrics.activity.top_ai.share_ratio * 100)}%` : '-'

  return (
    <section className="dashboard-feature-card">
      <header className="mb-4 flex items-center justify-between">
        <div className="flex items-center gap-2">
          <Bot size={16} className="text-ide-accent" />
          <h2 className="text-sm font-semibold text-ide-text">{t('dashboard.aiMetrics.title')}</h2>
        </div>
        <button
          type="button"
          className="btn-icon"
          title={t('dashboard.aiMetrics.refreshTitle')}
          onClick={onRefresh}
          disabled={loading || metricsLoading}
        >
          {loading || metricsLoading ? <Loader2 size={14} className="animate-spin" /> : <RefreshCw size={14} />}
        </button>
      </header>

      <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-7">
        <article className="dashboard-kpi-tile">
          <p className="dashboard-kpi-label">{t('dashboard.aiMetrics.cards.aiInstances')}</p>
          <p className="dashboard-kpi-value">{aiInstances.length}</p>
        </article>
        <article className="dashboard-kpi-tile">
          <p className="dashboard-kpi-label">{t('dashboard.aiMetrics.cards.processors')}</p>
          <p className="dashboard-kpi-value">{processors.length}</p>
        </article>
        <article className="dashboard-kpi-tile">
          <p className="dashboard-kpi-label">{t('dashboard.aiMetrics.cards.llmProcessors')}</p>
          <p className="dashboard-kpi-value">{llmProcessors}</p>
        </article>
        <article className="dashboard-kpi-tile">
          <p className="dashboard-kpi-label">{t('dashboard.aiMetrics.cards.toolCustom')}</p>
          <p className="dashboard-kpi-value">{toolProcessors + customProcessors}</p>
        </article>
        <article className="dashboard-kpi-tile">
          <p className="dashboard-kpi-label">{t('dashboard.aiMetrics.cards.otherProcessors')}</p>
          <p className="dashboard-kpi-value">{otherProcessors}</p>
        </article>
        <article className="dashboard-kpi-tile">
          <p className="dashboard-kpi-label">{t('dashboard.aiMetrics.cards.turns30d')}</p>
          <p className="dashboard-kpi-value">{recentTurns.toLocaleString()}</p>
        </article>
        <article className="dashboard-kpi-tile">
          <p className="dashboard-kpi-label">{t('dashboard.aiMetrics.cards.sessions30d')}</p>
          <p className="dashboard-kpi-value">{recentSessions.toLocaleString()}</p>
        </article>
      </div>

      <article className="mt-3 rounded-lg border border-ide-border px-3 py-2">
        <p className="text-xs text-ide-muted">{t('dashboard.aiMetrics.topAi30d')}</p>
        <p className="text-sm font-semibold text-ide-text">{topAiName}</p>
        {/* share_ratio's denominator is the transcript-row count, not turns — say so
            rather than letting "31%" read as a share of conversations. */}
        <p className="text-[11px] text-ide-muted">
          {t('dashboard.aiMetrics.trafficShare', {
            share: topAiShare,
            rows: (metrics?.activity.top_ai?.message_count ?? 0).toLocaleString(),
          })}
        </p>
      </article>

      {metricsError && <p className="mt-3 text-xs text-status-error">{metricsError}</p>}
      {error && <p className="mt-1 text-xs text-status-error">{error}</p>}
    </section>
  )
}
