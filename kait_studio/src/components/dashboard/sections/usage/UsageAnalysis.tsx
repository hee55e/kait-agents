import { useMemo, useState } from 'react'
import {
  Activity,
  BarChart3,
  DatabaseZap,
  Gauge,
  MessageSquareMore,
  ScanSearch,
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
import { useTranslation } from '../../../../locales'
import SessionCostExplorerCard from '../../cards/SessionCostExplorerCard'
import WindowModelCostCard from '../../cards/WindowModelCostCard'
import type {
  DashboardCacheHealthStatus,
  DashboardUsageMetrics,
} from '../../services/dashboardApi'
import {
  formatBucketLabel,
  formatCompactNumber,
  formatPercent,
  formatUtcDayLabel,
} from '../../services/dashboardFormat'
import UsageTabList, { type UsageTabItem } from './UsageTabList'
import ProviderModelProfile from './ProviderModelProfile'
import type { UsageCurrencyState } from './usageCurrency'
import type { UsageAnalysisTab } from './UsageOverview'

const CLIENT_BUCKET_ORDER = ['desktop', 'cli', 'extension', 'cloud', 'automation', 'unknown'] as const
const CLIENT_BUCKET_COLORS: Record<(typeof CLIENT_BUCKET_ORDER)[number], string> = {
  desktop: 'var(--accent-primary)',
  cli: 'var(--color-electric-cyan)',
  extension: 'var(--color-royal-gold)',
  cloud: 'var(--color-purple)',
  automation: 'var(--accent-success)',
  unknown: 'var(--text-muted)',
}

const TOKEN_SERIES = [
  { key: 'input_tokens', color: 'var(--accent-primary)' },
  { key: 'output_tokens', color: 'var(--color-electric-cyan)' },
  { key: 'cached_tokens', color: 'var(--accent-success)' },
  { key: 'reasoning_tokens', color: 'var(--color-royal-gold)' },
] as const

const CACHE_STATUS_BADGE_CLASS: Record<DashboardCacheHealthStatus, string> = {
  not_evaluated: 'dashboard-usage-section__status-badge dashboard-usage-section__status-badge--pending',
  healthy: 'dashboard-usage-section__status-badge dashboard-usage-section__status-badge--healthy',
  low: 'dashboard-usage-section__status-badge dashboard-usage-section__status-badge--low',
  none: 'dashboard-usage-section__status-badge dashboard-usage-section__status-badge--none',
  unknown: 'dashboard-usage-section__status-badge dashboard-usage-section__status-badge--unknown',
  partial_telemetry: 'dashboard-usage-section__status-badge dashboard-usage-section__status-badge--partial_telemetry',
  missing_telemetry: 'dashboard-usage-section__status-badge dashboard-usage-section__status-badge--missing_telemetry',
}

const CACHE_HERO_CLASS: Record<DashboardCacheHealthStatus | 'pending', string> = {
  not_evaluated: 'dashboard-cache-hero dashboard-cache-hero--pending mt-3',
  healthy: 'dashboard-cache-hero dashboard-cache-hero--healthy mt-3',
  low: 'dashboard-cache-hero dashboard-cache-hero--low mt-3',
  none: 'dashboard-cache-hero dashboard-cache-hero--none mt-3',
  unknown: 'dashboard-cache-hero dashboard-cache-hero--unknown mt-3',
  partial_telemetry: 'dashboard-cache-hero dashboard-cache-hero--partial mt-3',
  missing_telemetry: 'dashboard-cache-hero dashboard-cache-hero--missing mt-3',
  pending: 'dashboard-cache-hero dashboard-cache-hero--pending mt-3',
}

const CHART_TOOLTIP_STYLE = {
  background: 'var(--panel-bg-elevated)',
  border: '1px solid color-mix(in srgb, var(--border-default) 40%, transparent)',
  borderRadius: 12,
} as const

const CHART_CURSOR_FILL = { fill: 'color-mix(in srgb, var(--accent-primary) 10%, transparent)' } as const

interface UsageAnalysisProps {
  usage: DashboardUsageMetrics
  usageDetailsLoaded: boolean
  currency: UsageCurrencyState
  activeTab: UsageAnalysisTab
  onTabChange: (tab: UsageAnalysisTab) => void
}

function DetailsPending() {
  const { t } = useTranslation()
  return <p className="dashboard-usage-empty-state">{t('dashboard.usage.state.detailsPending')}</p>
}

function ModelsPanel({ usage, usageDetailsLoaded, currency }: Pick<UsageAnalysisProps, 'usage' | 'usageDetailsLoaded' | 'currency'>) {
  const { t } = useTranslation()
  const [tokenWindow, setTokenWindow] = useState<'hourly' | 'daily'>('daily')
  const cacheHealth = usageDetailsLoaded ? usage.cache_health_30d : undefined

  const modelCost = usageDetailsLoaded ? usage.model_cost_30d : undefined
  const cacheStatus: DashboardCacheHealthStatus = cacheHealth?.status ?? 'unknown'

  // 30d totals stay on the server aggregate (the window-coherence contract); the
  // API exposes no 24h aggregate, so the hourly window totals the same series the
  // chart renders — tiles and chart can never describe different windows.
  const tokenWindowTotals = useMemo(() => {
    if (tokenWindow === 'daily') return usage.token_type_breakdown.totals_30d
    if (!usageDetailsLoaded) return undefined
    return usage.token_type_breakdown.hourly_24h.reduce(
      (acc, point) => ({
        input_tokens: acc.input_tokens + point.input_tokens,
        output_tokens: acc.output_tokens + point.output_tokens,
        cached_tokens: acc.cached_tokens + point.cached_tokens,
        reasoning_tokens: acc.reasoning_tokens + point.reasoning_tokens,
      }),
      { input_tokens: 0, output_tokens: 0, cached_tokens: 0, reasoning_tokens: 0 }
    )
  }, [tokenWindow, usage, usageDetailsLoaded])

  const tokenWindowLabel = t(
    tokenWindow === 'hourly'
      ? 'dashboard.usage.tokenBreakdown.hourly24h'
      : 'dashboard.usage.tokenBreakdown.daily30d'
  )

  const tokenChartData = useMemo(() => {
    if (!usageDetailsLoaded) return []
    const series = tokenWindow === 'hourly'
      ? usage.token_type_breakdown.hourly_24h
      : usage.token_type_breakdown.daily_30d
    return series.map((point) => ({
      label: formatBucketLabel(point.bucket_start, tokenWindow),
      input_tokens: point.input_tokens,
      output_tokens: point.output_tokens,
      cached_tokens: point.cached_tokens,
      reasoning_tokens: point.reasoning_tokens,
    }))
  }, [tokenWindow, usage, usageDetailsLoaded])

  const cacheBars = useMemo(() => {
    const input = cacheHealth?.input_tokens ?? 0
    const cached = cacheHealth?.cached_tokens ?? 0
    const max = Math.max(input, cached, 1)
    const pct = (value: number) => (value <= 0 ? 0 : Math.max(4, Math.round((value / max) * 100)))
    return { inputPct: pct(input), cachedPct: pct(cached) }
  }, [cacheHealth])

  const formatTokenTotal = (value: number | undefined) =>
    typeof value !== 'number' ? '—' : formatCompactNumber(value)

  return (
    <div className="dashboard-bento-grid">
      {modelCost ? <ProviderModelProfile modelCost={modelCost} currency={currency} /> : null}
      <section className="dashboard-feature-card dashboard-col-7">
        <div className="dashboard-usage-section__subheader">
          <div>
            <p className="dashboard-eyebrow">{t('dashboard.usage.tokenBreakdown.title')}</p>
            <p className="dashboard-support-copy">{t('dashboard.usage.tokenBreakdown.description')}</p>
          </div>
          <div className="dashboard-usage-section__toggle-group">
            <button
              type="button"
              className={tokenWindow === 'hourly' ? 'dashboard-usage-section__toggle dashboard-usage-section__toggle--active' : 'dashboard-usage-section__toggle'}
              onClick={() => setTokenWindow('hourly')}
            >
              {t('dashboard.usage.tokenBreakdown.hourly24h')}
            </button>
            <button
              type="button"
              className={tokenWindow === 'daily' ? 'dashboard-usage-section__toggle dashboard-usage-section__toggle--active' : 'dashboard-usage-section__toggle'}
              onClick={() => setTokenWindow('daily')}
            >
              {t('dashboard.usage.tokenBreakdown.daily30d')}
            </button>
          </div>
        </div>
        <div className="dashboard-usage-section__summary-grid mt-3">
          <article className="dashboard-kpi-tile">
            <p className="dashboard-kpi-label">{t('dashboard.usage.tokenBreakdown.totals.input', { window: tokenWindowLabel })}</p>
            <p className="dashboard-kpi-value">{formatTokenTotal(tokenWindowTotals?.input_tokens)}</p>
          </article>
          <article className="dashboard-kpi-tile">
            <p className="dashboard-kpi-label">{t('dashboard.usage.tokenBreakdown.totals.output', { window: tokenWindowLabel })}</p>
            <p className="dashboard-kpi-value">{formatTokenTotal(tokenWindowTotals?.output_tokens)}</p>
          </article>
          <article className="dashboard-kpi-tile">
            <p className="dashboard-kpi-label">{t('dashboard.usage.tokenBreakdown.totals.cached', { window: tokenWindowLabel })}</p>
            <p className="dashboard-kpi-value">{formatTokenTotal(tokenWindowTotals?.cached_tokens)}</p>
          </article>
          <article className="dashboard-kpi-tile">
            <p className="dashboard-kpi-label">{t('dashboard.usage.tokenBreakdown.totals.reasoning', { window: tokenWindowLabel })}</p>
            <p className="dashboard-kpi-value">{formatTokenTotal(tokenWindowTotals?.reasoning_tokens)}</p>
          </article>
        </div>
        {!usageDetailsLoaded ? (
          <DetailsPending />
        ) : (
          <div className="dashboard-usage-section__chart-shell mt-3">
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={tokenChartData} margin={{ top: 8, right: 12, left: 0, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="var(--border-default)" />
                <XAxis dataKey="label" tick={{ fill: 'var(--text-muted)', fontSize: 11 }} />
                <YAxis
                  tick={{ fill: 'var(--text-muted)', fontSize: 11 }}
                  tickFormatter={(value: number) => formatCompactNumber(value)}
                />
                <Tooltip
                  contentStyle={CHART_TOOLTIP_STYLE}
                  formatter={(value: number | string | undefined) =>
                    typeof value === 'number' ? value.toLocaleString() : value ?? ''
                  }
                />
                <Legend />
                {TOKEN_SERIES.map((series) => (
                  <Line
                    key={series.key}
                    type="monotone"
                    dataKey={series.key}
                    name={t(`dashboard.usage.tokenBreakdown.series.${series.key}` as never)}
                    stroke={series.color}
                    strokeWidth={2}
                    dot={false}
                  />
                ))}
              </LineChart>
            </ResponsiveContainer>
          </div>
        )}
        <p className="dashboard-support-copy mt-2">{t('dashboard.usage.tokenBreakdown.stackCaveat')}</p>
      </section>

      <section className="dashboard-feature-card dashboard-col-5">
        <div className="dashboard-usage-section__subheader">
          <div>
            <p className="dashboard-eyebrow">{t('dashboard.usage.cacheHealth.title')}</p>
            <p className="dashboard-support-copy">{t('dashboard.usage.cacheHealth.description')}</p>
          </div>
          {cacheHealth ? (
            <span className={CACHE_STATUS_BADGE_CLASS[cacheStatus]}>
              {t(`dashboard.usage.cacheHealth.status.${cacheStatus}` as never)}
            </span>
          ) : (
            <span className="dashboard-usage-section__status-badge dashboard-usage-section__status-badge--pending">
              {t('dashboard.usage.state.detailsPendingBadge')}
            </span>
          )}
        </div>
        <div className={CACHE_HERO_CLASS[cacheHealth ? cacheStatus : 'pending']}>
          <p className="dashboard-cache-hero__value">
            {cacheHealth ? formatPercent(cacheHealth.cached_ratio) : '—'}
          </p>
          <p className="dashboard-kpi-label">{t('dashboard.usage.cacheHealth.ratioLabel')}</p>
        </div>
        <div className="dashboard-compare-bars mt-3">
          <div className="dashboard-compare-bars__row">
            <span className="dashboard-kpi-label">{t('dashboard.usage.cacheHealth.cards.inputTokens')}</span>
            <div className="dashboard-progress">
              <div className="dashboard-progress__fill" style={{ width: `${cacheBars.inputPct}%` }} />
            </div>
            <span className="dashboard-compare-bars__value">{formatTokenTotal(cacheHealth?.input_tokens)}</span>
          </div>
          <div className="dashboard-compare-bars__row">
            <span className="dashboard-kpi-label">{t('dashboard.usage.cacheHealth.cards.cachedTokens')}</span>
            <div className="dashboard-progress">
              <div
                className="dashboard-progress__fill dashboard-progress__fill--success"
                style={{ width: `${cacheBars.cachedPct}%` }}
              />
            </div>
            <span className="dashboard-compare-bars__value">{formatTokenTotal(cacheHealth?.cached_tokens)}</span>
          </div>
        </div>
        <div className="dashboard-usage-section__summary-grid dashboard-usage-section__summary-grid--pair mt-3">
          <article className="dashboard-kpi-tile">
            <div className="dashboard-kpi-head">
              <DatabaseZap size={13} className="dashboard-kpi-icon" aria-hidden />
              <span className="dashboard-kpi-label">{t('dashboard.usage.cacheHealth.cards.cachedTurns')}</span>
            </div>
            <p className="dashboard-kpi-value">{cacheHealth ? cacheHealth.cached_turns.toLocaleString() : '—'}</p>
            <p className="dashboard-support-copy mt-2">{t('dashboard.usage.cacheHealth.cards.cachedTurnsHint')}</p>
          </article>
          <article className="dashboard-kpi-tile">
            <div className="dashboard-kpi-head">
              <Activity size={13} className="dashboard-kpi-icon" aria-hidden />
              <span className="dashboard-kpi-label">{t('dashboard.usage.cacheHealth.observedLabel')}</span>
            </div>
            <p className="dashboard-kpi-value dashboard-kpi-value--sm">
              {!cacheHealth
                ? '—'
                : cacheHealth.cache_observed
                  ? t('dashboard.usage.cacheHealth.cacheObserved')
                  : t('dashboard.usage.cacheHealth.cacheNotObserved')}
            </p>
          </article>
        </div>
        <p className="dashboard-support-copy mt-3">{t('dashboard.usage.cacheHealth.providerCaveat')}</p>
      </section>

      <WindowModelCostCard currency={currency} compactSummary />
    </div>
  )
}

function ClientsPanel({ usage, usageDetailsLoaded }: Pick<UsageAnalysisProps, 'usage' | 'usageDetailsLoaded'>) {
  const { t } = useTranslation()
  const [activityMode, setActivityMode] = useState<'threads' | 'turns'>('turns')
  const dataQuality = usageDetailsLoaded ? usage.data_quality : undefined
  const activityChartData = useMemo(() => {
    const series = activityMode === 'threads'
      ? usage.activity_by_client_30d.daily_threads
      : usage.activity_by_client_30d.daily_turns
    return series.map((point) => {
      const row: Record<string, string | number> = { label: formatUtcDayLabel(point.date) }
      for (const bucket of point.buckets) row[bucket.client] = bucket.value
      return row
    })
  }, [activityMode, usage.activity_by_client_30d])

  return (
    <section className="dashboard-feature-card dashboard-col-12">
      <div className="dashboard-usage-section__subheader">
        <div>
          <p className="dashboard-eyebrow">{t('dashboard.usage.activityByClient.title')}</p>
          <p className="dashboard-support-copy">{t('dashboard.usage.activityByClient.description')}</p>
        </div>
        <div className="dashboard-usage-section__toggle-group">
          <button
            type="button"
            className={activityMode === 'threads' ? 'dashboard-usage-section__toggle dashboard-usage-section__toggle--active' : 'dashboard-usage-section__toggle'}
            onClick={() => setActivityMode('threads')}
          >
            {t('dashboard.usage.activityByClient.threads')}
          </button>
          <button
            type="button"
            className={activityMode === 'turns' ? 'dashboard-usage-section__toggle dashboard-usage-section__toggle--active' : 'dashboard-usage-section__toggle'}
            onClick={() => setActivityMode('turns')}
          >
            {t('dashboard.usage.activityByClient.turns')}
          </button>
        </div>
      </div>
      <div className="dashboard-usage-section__chart-shell mt-3">
        <ResponsiveContainer width="100%" height="100%">
          <BarChart data={activityChartData} margin={{ top: 8, right: 12, left: 0, bottom: 0 }}>
            <CartesianGrid strokeDasharray="3 3" stroke="var(--border-default)" />
            <XAxis dataKey="label" tick={{ fill: 'var(--text-muted)', fontSize: 11 }} />
            <YAxis tick={{ fill: 'var(--text-muted)', fontSize: 11 }} allowDecimals={false} />
            <Tooltip contentStyle={CHART_TOOLTIP_STYLE} cursor={CHART_CURSOR_FILL} />
            <Legend />
            {CLIENT_BUCKET_ORDER.map((bucket) => (
              <Bar
                key={bucket}
                dataKey={bucket}
                stackId="usage-client"
                name={t(`dashboard.usage.clients.${bucket}` as never)}
                fill={CLIENT_BUCKET_COLORS[bucket]}
                radius={bucket === 'unknown' ? [4, 4, 0, 0] : 0}
              />
            ))}
          </BarChart>
        </ResponsiveContainer>
      </div>
      <div className="dashboard-usage-section__client-grid mt-3">
        {usage.activity_by_client_30d.totals.map((entry) => (
          <article key={entry.client} className="dashboard-usage-section__client-row">
            <p className="dashboard-kpi-label">{t(`dashboard.usage.clients.${entry.client}` as never)}</p>
            <p className="text-sm font-semibold text-ide-text">
              {t('dashboard.usage.activityByClient.aggregateLabel', {
                threads: entry.threads_total.toLocaleString(),
                turns: entry.turns_total.toLocaleString(),
              })}
            </p>
            {entry.client === 'unknown' && (dataQuality?.threads_without_turn_30d ?? 0) > 0 && (
              <p className="dashboard-support-copy mt-1">
                {t('dashboard.usage.dataQuality.cards.threadsWithoutTurn', {
                  count: (dataQuality?.threads_without_turn_30d ?? 0).toLocaleString(),
                })}
              </p>
            )}
          </article>
        ))}
      </div>
    </section>
  )
}

function QualityPanel({ usage, usageDetailsLoaded }: Pick<UsageAnalysisProps, 'usage' | 'usageDetailsLoaded'>) {
  const { t } = useTranslation()
  const dataQuality = usageDetailsLoaded ? usage.data_quality : undefined

  return (
    <section className="dashboard-feature-card dashboard-col-12">
      <div className="dashboard-usage-section__subheader">
        <div>
          <p className="dashboard-eyebrow">{t('dashboard.usage.dataQuality.title')}</p>
          <p className="dashboard-support-copy">{t('dashboard.usage.dataQuality.description')}</p>
        </div>
      </div>
      <div className="dashboard-usage-section__summary-grid mt-3">
        <article className="dashboard-kpi-tile">
          <div className="dashboard-kpi-head">
            <Gauge size={13} className="dashboard-kpi-icon" aria-hidden />
            <span className="dashboard-kpi-label">{t('dashboard.usage.dataQuality.cards.ledgerReconciliation')}</span>
          </div>
          <p className="dashboard-kpi-value">
            {typeof dataQuality?.ledger_reconciliation_ratio_30d === 'number'
              ? formatPercent(dataQuality.ledger_reconciliation_ratio_30d)
              : '—'}
          </p>
          <p className="dashboard-support-copy mt-2">
            {(dataQuality?.witnessed_usage_rows_30d ?? 0) > 0
              ? t('dashboard.usage.dataQuality.cards.ledgerReconciliationDetail', {
                  tokens: formatCompactNumber(dataQuality?.witnessed_input_tokens_30d ?? 0),
                  rows: (dataQuality?.witnessed_usage_rows_30d ?? 0).toLocaleString(),
                })
              : t('dashboard.usage.dataQuality.cards.ledgerReconciliationNoSample')}
          </p>
        </article>
        <article className="dashboard-kpi-tile">
          <div className="dashboard-kpi-head">
            <DatabaseZap size={13} className="dashboard-kpi-icon" aria-hidden />
            <span className="dashboard-kpi-label">{t('dashboard.usage.dataQuality.cards.unreconciledTokens')}</span>
          </div>
          <p className="dashboard-kpi-value">
            {!dataQuality || dataQuality.witnessed_usage_rows_30d <= 0
              ? '—'
              : formatCompactNumber(
                  dataQuality.unreconciled_input_tokens_30d + dataQuality.unreconciled_output_tokens_30d
                )}
          </p>
          <p className="dashboard-support-copy mt-2">
            {!dataQuality || dataQuality.witnessed_usage_rows_30d <= 0
              ? t('dashboard.usage.dataQuality.cards.unreconciledTokensNoSample')
              : dataQuality.unreconciled_input_tokens_30d > 0 || dataQuality.unreconciled_output_tokens_30d > 0
                ? t('dashboard.usage.dataQuality.cards.unreconciledTokensSplit', {
                    input: formatCompactNumber(dataQuality.unreconciled_input_tokens_30d),
                    output: formatCompactNumber(dataQuality.unreconciled_output_tokens_30d),
                    sessions: dataQuality.unreconciled_sessions_30d.toLocaleString(),
                  })
                : t('dashboard.usage.dataQuality.cards.unreconciledTokensClean')}
          </p>
        </article>
        <article className="dashboard-kpi-tile">
          <div className="dashboard-kpi-head">
            <MessageSquareMore size={13} className="dashboard-kpi-icon" aria-hidden />
            <span className="dashboard-kpi-label">{t('dashboard.usage.dataQuality.cards.runtimeAuthoredRows')}</span>
          </div>
          <p className="dashboard-kpi-value">{dataQuality ? dataQuality.runtime_authored_rows_30d.toLocaleString() : '—'}</p>
          <p className="dashboard-support-copy mt-2">{t('dashboard.usage.dataQuality.cards.runtimeAuthoredRowsDetail')}</p>
        </article>
        <article className="dashboard-kpi-tile">
          <div className="dashboard-kpi-head">
            <Activity size={13} className="dashboard-kpi-icon" aria-hidden />
            <span className="dashboard-kpi-label">{t('dashboard.usage.dataQuality.cards.unknownClientRatio')}</span>
          </div>
          <p className="dashboard-kpi-value">{dataQuality ? formatPercent(dataQuality.unknown_client_ratio_30d) : '—'}</p>
          <p className="dashboard-support-copy mt-2">{t('dashboard.usage.dataQuality.cards.unknownClientRatioDetail')}</p>
        </article>
      </div>
      <p className="dashboard-support-copy mt-3">{t('dashboard.usage.dataQuality.ledgerCaveat')}</p>
      <p className="dashboard-support-copy mt-2">
        {dataQuality
          ? t('dashboard.usage.dataQuality.rawRowCounts', {
              ledgerRows: dataQuality.ledger_rows_30d.toLocaleString(),
              assistantRows: dataQuality.assistant_rows_30d.toLocaleString(),
            })
          : t('dashboard.usage.state.detailsPending')}
      </p>
    </section>
  )
}

export default function UsageAnalysis({
  usage,
  usageDetailsLoaded,
  currency,
  activeTab,
  onTabChange,
}: UsageAnalysisProps) {
  const { t } = useTranslation()
  const tabs: readonly UsageTabItem[] = [
    { id: 'models', label: t('dashboard.usage.analysis.tabs.models'), icon: <BarChart3 size={13} aria-hidden /> },
    { id: 'clients', label: t('dashboard.usage.analysis.tabs.clients'), icon: <Activity size={13} aria-hidden /> },
    { id: 'quality', label: t('dashboard.usage.analysis.tabs.quality'), icon: <Gauge size={13} aria-hidden /> },
    { id: 'sessions', label: t('dashboard.usage.analysis.tabs.sessions'), icon: <ScanSearch size={13} aria-hidden /> },
  ]

  return (
    <div className="dashboard-usage-analysis">
      <section className="dashboard-feature-card dashboard-usage-analysis__header">
        <div>
          <p className="dashboard-eyebrow">{t('dashboard.usage.analysis.eyebrow')}</p>
          <h3 className="text-base font-semibold text-ide-text">{t('dashboard.usage.analysis.headline')}</h3>
          <p className="dashboard-support-copy">{t('dashboard.usage.analysis.description')}</p>
        </div>
        <UsageTabList
          tabs={tabs}
          activeTab={activeTab}
          label={t('dashboard.usage.analysis.tabLabel')}
          idPrefix="usage-analysis"
          onChange={(tabId) => onTabChange(tabId as UsageAnalysisTab)}
          compact
        />
      </section>

      <div
        id="usage-analysis-panel-models"
        role="tabpanel"
        aria-labelledby="usage-analysis-tab-models"
        className="dashboard-usage-analysis__panel"
        hidden={activeTab !== 'models'}
      >
        <ModelsPanel usage={usage} usageDetailsLoaded={usageDetailsLoaded} currency={currency} />
      </div>

      <div
        id="usage-analysis-panel-clients"
        role="tabpanel"
        aria-labelledby="usage-analysis-tab-clients"
        className="dashboard-usage-analysis__panel"
        hidden={activeTab !== 'clients'}
      >
        <ClientsPanel usage={usage} usageDetailsLoaded={usageDetailsLoaded} />
      </div>

      <div
        id="usage-analysis-panel-quality"
        role="tabpanel"
        aria-labelledby="usage-analysis-tab-quality"
        className="dashboard-usage-analysis__panel"
        hidden={activeTab !== 'quality'}
      >
        <QualityPanel usage={usage} usageDetailsLoaded={usageDetailsLoaded} />
      </div>

      <div
        id="usage-analysis-panel-sessions"
        role="tabpanel"
        aria-labelledby="usage-analysis-tab-sessions"
        className="dashboard-usage-analysis__panel"
        hidden={activeTab !== 'sessions'}
      >
        {activeTab === 'sessions' && <SessionCostExplorerCard currency={currency} />}
      </div>
    </div>
  )
}
