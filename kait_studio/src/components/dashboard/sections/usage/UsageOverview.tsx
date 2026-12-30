import { useMemo } from 'react'
import {
  Activity,
  ArrowRight,
  Coins,
  Gauge,
  MessageSquareMore,
  Zap,
} from 'lucide-react'
import {
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { useTranslation } from '../../../../locales'
import type { DashboardUsageMetrics } from '../../services/dashboardApi'
import { pricingAccuracyLabel } from '../../cards/WindowModelCostCard'
import { UsageCostValue } from './UsageCurrencyDisplay'
import type { UsageCurrencyState } from './usageCurrency'
import {
  formatCompactNumber,
  formatDecimal,
  formatPercent,
  formatUtcDayLabel,
} from '../../services/dashboardFormat'

export type UsageAnalysisTab = 'models' | 'clients' | 'quality' | 'sessions'

interface UsageOverviewProps {
  usage: DashboardUsageMetrics
  usageDetailsLoaded: boolean
  currency: UsageCurrencyState
  onOpenAnalysis: (tab: UsageAnalysisTab) => void
}

interface OverviewEvidence {
  id: string
  title: string
  detail: string
  tab: UsageAnalysisTab
}

const CHART_TOOLTIP_STYLE = {
  background: 'var(--panel-bg-elevated)',
  border: '1px solid color-mix(in srgb, var(--border-default) 40%, transparent)',
  borderRadius: 12,
} as const

export default function UsageOverview({
  usage,
  usageDetailsLoaded,
  currency,
  onOpenAnalysis,
}: UsageOverviewProps) {
  const { t } = useTranslation()
  const cacheHealth = usageDetailsLoaded ? usage.cache_health_30d : undefined
  const dataQuality = usageDetailsLoaded ? usage.data_quality : undefined
  const modelCost = usageDetailsLoaded ? usage.model_cost_30d : undefined

  const dailyTurns = useMemo(
    () => usage.activity_by_client_30d.daily_turns.map((point) => ({
      label: formatUtcDayLabel(point.date),
      turns: point.buckets.reduce((sum, bucket) => sum + bucket.value, 0),
    })),
    [usage.activity_by_client_30d.daily_turns]
  )

  const topModels = useMemo(() => {
    if (!modelCost) return []
    return [...modelCost.items]
      .sort((a, b) => {
        const costDelta = (b.cost_usd ?? -1) - (a.cost_usd ?? -1)
        return costDelta !== 0 ? costDelta : b.input_tokens - a.input_tokens
      })
      .slice(0, 4)
  }, [modelCost])

  const topClients = useMemo(
    () => [...usage.activity_by_client_30d.totals]
      .sort((a, b) => b.turns_total - a.turns_total)
      .slice(0, 4),
    [usage.activity_by_client_30d.totals]
  )

  const evidence = useMemo<OverviewEvidence[]>(() => {
    const pendingDetail = t('dashboard.usage.overview.evidence.pendingDetail')
    return [
      {
        id: 'pricing-accuracy',
        title: t('dashboard.usage.overview.evidence.pricingAccuracyTitle'),
        detail: modelCost
          ? t('dashboard.usage.overview.evidence.pricingAccuracyDetail', {
              status: pricingAccuracyLabel(modelCost.accuracy_status, t),
              priced: modelCost.priced_models,
            })
          : pendingDetail,
        tab: 'models',
      },
      {
        id: 'unpriced-models',
        title: t('dashboard.usage.overview.evidence.unpricedTitle'),
        detail: modelCost
          ? t('dashboard.usage.overview.evidence.unpricedDetail', {
              count: modelCost.unpriced_models,
              tokens: formatCompactNumber(modelCost.unpriced_tokens),
            })
          : pendingDetail,
        tab: 'models',
      },
      {
        id: 'unreconciled-tokens',
        title: t('dashboard.usage.overview.evidence.unreconciledTitle'),
        detail: dataQuality
          ? t('dashboard.usage.overview.evidence.unreconciledDetail', {
              input: formatCompactNumber(dataQuality.unreconciled_input_tokens_30d),
              output: formatCompactNumber(dataQuality.unreconciled_output_tokens_30d),
              sessions: dataQuality.unreconciled_sessions_30d,
            })
          : pendingDetail,
        tab: 'quality',
      },
      {
        id: 'cache-status',
        title: t('dashboard.usage.overview.evidence.cacheStatusTitle'),
        detail: cacheHealth
          ? t('dashboard.usage.overview.evidence.cacheStatusDetail', {
              status: t(`dashboard.usage.cacheHealth.status.${cacheHealth.status}` as never),
            })
          : pendingDetail,
        tab: 'models',
      },
      {
        id: 'unknown-client',
        title: t('dashboard.usage.overview.evidence.unknownClientTitle'),
        detail: dataQuality
          ? t('dashboard.usage.overview.evidence.unknownClientDetail', {
              value: formatPercent(dataQuality.unknown_client_ratio_30d),
            })
          : pendingDetail,
        tab: 'clients',
      },
    ]
  }, [t, cacheHealth, dataQuality, modelCost])

  const turns = usage.totals.turns_30d
  const inputTokens = usage.token_type_breakdown.totals_30d.input_tokens
  const reconciliationRatio = dataQuality?.ledger_reconciliation_ratio_30d

  return (
    <div className="dashboard-bento-grid dashboard-usage-overview">
      <section className="dashboard-feature-card dashboard-col-12 dashboard-usage-overview__intro">
        <div>
          <p className="dashboard-eyebrow">{t('dashboard.usage.overview.eyebrow')}</p>
          <h3 className="text-base font-semibold text-ide-text">{t('dashboard.usage.overview.headline')}</h3>
          <p className="dashboard-support-copy">{t('dashboard.usage.overview.description')}</p>
        </div>
      </section>

      <section className="dashboard-col-12 dashboard-usage-overview__kpis" aria-label={t('dashboard.usage.overview.kpiLabel')}>
        <article className="dashboard-kpi-tile dashboard-usage-kpi">
          <div className="dashboard-kpi-head">
            <Coins size={14} className="dashboard-kpi-icon" aria-hidden />
            <span className="dashboard-kpi-label">{t('dashboard.usage.overview.kpi.cost')}</span>
          </div>
          <p className="dashboard-kpi-value">
            {modelCost && modelCost.priced_models > 0 ? (
              <UsageCostValue
                valueUsd={modelCost.total_cost_usd}
                serverUsdDisplay={modelCost.display_total_cost_usd}
                currency={currency}
                fallback="—"
              />
            ) : '—'}
          </p>
          <p className="dashboard-support-copy mt-2">
            {modelCost
              ? t('dashboard.usage.overview.kpi.costDetail', {
                  priced: modelCost.priced_models,
                  unpriced: modelCost.unpriced_models,
                })
              : t('dashboard.usage.state.detailsPending')}
          </p>
        </article>

        <article className="dashboard-kpi-tile dashboard-usage-kpi">
          <div className="dashboard-kpi-head">
            <MessageSquareMore size={14} className="dashboard-kpi-icon" aria-hidden />
            <span className="dashboard-kpi-label">{t('dashboard.usage.overview.kpi.turns')}</span>
          </div>
          <p className="dashboard-kpi-value">{turns.toLocaleString()}</p>
          <p className="dashboard-support-copy mt-2">
            {t('dashboard.usage.overview.kpi.turnsDetail', {
              value: formatDecimal(usage.totals.avg_turns_per_day_30d),
            })}
          </p>
        </article>

        <article className="dashboard-kpi-tile dashboard-usage-kpi">
          <div className="dashboard-kpi-head">
            <Activity size={14} className="dashboard-kpi-icon" aria-hidden />
            <span className="dashboard-kpi-label">{t('dashboard.usage.overview.kpi.inputTokens')}</span>
          </div>
          <p className="dashboard-kpi-value">{formatCompactNumber(inputTokens)}</p>
          <p className="dashboard-support-copy mt-2">{t('dashboard.usage.overview.kpi.inputTokensDetail')}</p>
        </article>

        <article className="dashboard-kpi-tile dashboard-usage-kpi">
          <div className="dashboard-kpi-head">
            <Zap size={14} className="dashboard-kpi-icon" aria-hidden />
            <span className="dashboard-kpi-label">{t('dashboard.usage.overview.kpi.cache')}</span>
          </div>
          <p className="dashboard-kpi-value">{cacheHealth ? formatPercent(cacheHealth.cached_ratio) : '—'}</p>
          <p className="dashboard-support-copy mt-2">{t('dashboard.usage.overview.kpi.cacheDetail')}</p>
        </article>

        <article className="dashboard-kpi-tile dashboard-usage-kpi">
          <div className="dashboard-kpi-head">
            <Gauge size={14} className="dashboard-kpi-icon" aria-hidden />
            <span className="dashboard-kpi-label">{t('dashboard.usage.overview.kpi.ledgerRecording')}</span>
          </div>
          <p className="dashboard-kpi-value">
            {typeof reconciliationRatio === 'number' ? formatPercent(reconciliationRatio) : '—'}
          </p>
          <p className="dashboard-support-copy mt-2">
            {typeof reconciliationRatio === 'number'
              ? t('dashboard.usage.overview.kpi.ledgerRecordingDetail')
              : t('dashboard.usage.overview.kpi.ledgerRecordingUnavailable')}
          </p>
        </article>
      </section>

      <section className="dashboard-feature-card dashboard-col-7">
        <div className="dashboard-usage-section__subheader">
          <div>
            <p className="dashboard-eyebrow">{t('dashboard.usage.overview.trend.title')}</p>
            <p className="dashboard-support-copy">{t('dashboard.usage.overview.trend.description')}</p>
          </div>
        </div>
        {dailyTurns.length > 0 ? (
          <div className="dashboard-usage-section__chart-shell dashboard-usage-overview__chart mt-3">
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={dailyTurns} margin={{ top: 8, right: 12, left: 0, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="var(--border-default)" />
                <XAxis dataKey="label" tick={{ fill: 'var(--text-muted)', fontSize: 11 }} />
                <YAxis
                  allowDecimals={false}
                  tick={{ fill: 'var(--text-muted)', fontSize: 11 }}
                  tickFormatter={(value: number) => formatCompactNumber(value)}
                />
                <Tooltip
                  contentStyle={CHART_TOOLTIP_STYLE}
                  formatter={(value: number | string | undefined) =>
                    typeof value === 'number' ? value.toLocaleString() : value ?? ''
                  }
                />
                <Line
                  type="monotone"
                  dataKey="turns"
                  name={t('dashboard.usage.overview.trend.series')}
                  stroke="var(--accent-primary)"
                  strokeWidth={2.5}
                  dot={false}
                />
              </LineChart>
            </ResponsiveContainer>
          </div>
        ) : (
          <p className="dashboard-usage-empty-state mt-3">{t('dashboard.usage.overview.trend.empty')}</p>
        )}
      </section>

      <section className="dashboard-feature-card dashboard-col-5">
        <div className="dashboard-usage-section__subheader">
          <div>
            <p className="dashboard-eyebrow">{t('dashboard.usage.overview.composition.title')}</p>
            <p className="dashboard-support-copy">{t('dashboard.usage.overview.composition.description')}</p>
          </div>
        </div>
        <div className="dashboard-usage-composition mt-3">
          <div>
            <p className="dashboard-kpi-label">{t('dashboard.usage.overview.composition.models')}</p>
            <div className="dashboard-usage-ranked-list mt-2">
              {topModels.length > 0 ? topModels.map((model) => (
                <button
                  key={`${model.provider ?? 'unknown'}:${model.model}`}
                  type="button"
                  className="dashboard-usage-ranked-row"
                  onClick={() => onOpenAnalysis('models')}
                >
                  <span>
                    <strong>{model.model}</strong>
                    <small>{model.provider ?? t('dashboard.usage.clients.unknown')}</small>
                  </span>
                  <span>
                    <UsageCostValue
                      valueUsd={model.cost_usd}
                      serverUsdDisplay={model.display_cost_usd}
                      currency={currency}
                      fallback="—"
                    />
                  </span>
                </button>
              )) : (
                <p className="dashboard-support-copy">{t('dashboard.usage.state.detailsPending')}</p>
              )}
            </div>
          </div>
          <div>
            <p className="dashboard-kpi-label">{t('dashboard.usage.overview.composition.clients')}</p>
            <div className="dashboard-usage-ranked-list mt-2">
              {topClients.length > 0 ? topClients.map((client) => (
                <button
                  key={client.client}
                  type="button"
                  className="dashboard-usage-ranked-row"
                  onClick={() => onOpenAnalysis('clients')}
                >
                  <span><strong>{t(`dashboard.usage.clients.${client.client}` as never)}</strong></span>
                  <span>{t('dashboard.usage.overview.composition.turnValue', { value: client.turns_total.toLocaleString() })}</span>
                </button>
              )) : (
                <p className="dashboard-support-copy">{t('dashboard.usage.overview.composition.empty')}</p>
              )}
            </div>
          </div>
        </div>
      </section>

      <section className="dashboard-feature-card dashboard-col-12 dashboard-usage-actions">
        <div className="dashboard-usage-section__subheader">
          <div>
            <p className="dashboard-eyebrow">{t('dashboard.usage.overview.evidence.title')}</p>
            <h3 className="text-sm font-semibold text-ide-text">{t('dashboard.usage.overview.evidence.headline')}</h3>
            <p className="dashboard-support-copy">{t('dashboard.usage.overview.evidence.description')}</p>
          </div>
        </div>
        <div className="dashboard-usage-action-list mt-3">
          {evidence.map((item) => (
            <button
              key={item.id}
              type="button"
              className="dashboard-usage-action"
              onClick={() => onOpenAnalysis(item.tab)}
            >
              <span>
                <strong>{item.title}</strong>
                <small>{item.detail}</small>
              </span>
              <span className="dashboard-usage-action__link">
                {t('dashboard.usage.overview.evidence.inspect')}
                <ArrowRight size={13} aria-hidden />
              </span>
            </button>
          ))}
        </div>
      </section>

      <p className="dashboard-col-12 dashboard-support-copy dashboard-usage-basis">
        {t('dashboard.usage.hero.basis')}
      </p>
    </div>
  )
}
