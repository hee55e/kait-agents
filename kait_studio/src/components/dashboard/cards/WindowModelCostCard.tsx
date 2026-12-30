import { useMemo, useState } from 'react'
import { Coins } from 'lucide-react'
import { useDashboardMetrics } from '../context/DashboardMetricsContext'
import { useTranslation } from '../../../locales'
import { formatCompactNumber, formatWholeNumber } from '../services/dashboardFormat'
import { UsageCostValue } from '../sections/usage/UsageCurrencyDisplay'
import type { UsageCurrencyState } from '../sections/usage/usageCurrency'
import type {
  DashboardPricingAccuracyStatus,
  DashboardUsageModelCostItem,
} from '../services/dashboardApi'

// Literal class maps — Tailwind's content scan purges template-literal class
// names, which previously tree-shook every status style in this dashboard.
const BADGE_INFO = 'kait-status-badge kait-status-badge--info'
const BADGE_ESTIMATED = 'kait-status-badge kait-status-badge--warning'
const BADGE_MUTED = 'kait-status-badge kait-status-badge--muted'
const BADGE_SUCCESS = 'kait-status-badge kait-status-badge--success'

const MODEL_PAGE_SIZE = 8

const STATUS_BADGE_CLASS: Record<DashboardUsageModelCostItem['status'], string> = {
  final: BADGE_INFO,
  estimated_family_rate: BADGE_ESTIMATED,
  unpriced_model: BADGE_MUTED,
  missing_usage: BADGE_MUTED,
}


const ACCURACY_BADGE_CLASS: Record<DashboardPricingAccuracyStatus, string> = {
  exact: BADGE_SUCCESS,
  conditional_estimate: BADGE_ESTIMATED,
  unverified_override: BADGE_ESTIMATED,
  unpriced: BADGE_MUTED,
  partial: BADGE_ESTIMATED,
  no_usage: BADGE_MUTED,
  missing_usage: BADGE_MUTED,
}

const ACCURACY_LABEL_KEY: Record<DashboardPricingAccuracyStatus, Parameters<ReturnType<typeof useTranslation>['t']>[0]> = {
  exact: 'dashboard.usage.modelCost.accuracy.exact',
  conditional_estimate: 'dashboard.usage.modelCost.accuracy.conditionalEstimate',
  unverified_override: 'dashboard.usage.modelCost.accuracy.unverifiedOverride',
  unpriced: 'dashboard.usage.modelCost.accuracy.unpriced',
  partial: 'dashboard.usage.modelCost.accuracy.partial',
  no_usage: 'dashboard.usage.modelCost.accuracy.noUsage',
  missing_usage: 'dashboard.usage.modelCost.accuracy.missingUsage',
}

const ACCURACY_REASON_LABEL_KEY: Record<string, Parameters<ReturnType<typeof useTranslation>['t']>[0]> = {
  aggregate_lost_request_pricing_conditions: 'dashboard.usage.modelCost.reasons.aggregateLostRequestPricingConditions',
  long_context_cache_write_order_unverified: 'dashboard.usage.modelCost.reasons.longContextCacheWriteOrderUnverified',
  long_context_partition_unresolved: 'dashboard.usage.modelCost.reasons.longContextPartitionUnresolved',
  service_tier_not_preserved: 'dashboard.usage.modelCost.reasons.serviceTierNotPreserved',
  anthropic_pricing_conditions_not_preserved: 'dashboard.usage.modelCost.reasons.anthropicPricingConditionsNotPreserved',
  cache_write_rate_unavailable: 'dashboard.usage.modelCost.reasons.cacheWriteRateUnavailable',
  model_or_provider_family_rate_used: 'dashboard.usage.modelCost.reasons.modelOrProviderFamilyRateUsed',
  verified_rate_card_provenance_missing: 'dashboard.usage.modelCost.reasons.verifiedRateCardProvenanceMissing',
  environment_override_has_no_verified_provenance: 'dashboard.usage.modelCost.reasons.environmentOverrideHasNoVerifiedProvenance',
  rate_card_unavailable: 'dashboard.usage.modelCost.reasons.rateCardUnavailable',
}

type Translate = ReturnType<typeof useTranslation>['t']

export function pricingAccuracyLabel(status: DashboardPricingAccuracyStatus, t: Translate): string {
  return t(ACCURACY_LABEL_KEY[status])
}

function asStringArray(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((entry): entry is string => typeof entry === 'string') : []
}

function asCount(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : null
}

function accuracyReasonLabel(
  reason: string,
  t: Translate,
  pricingConditions?: Record<string, unknown>
): string {
  // The unresolved-partition disclosure carries its row count in
  // pricing_conditions; showing "unresolved" without the count would hide the
  // magnitude of the degradation.
  if (reason === 'long_context_partition_unresolved') {
    const rows = asCount(pricingConditions?.long_context_unresolved_rows)
    if (rows !== null && rows > 0) {
      return t('dashboard.usage.modelCost.reasons.longContextPartitionUnresolvedWithRows', {
        rows: formatWholeNumber(rows),
      })
    }
  }
  const key = ACCURACY_REASON_LABEL_KEY[reason]
  return key ? t(key) : reason
}

/**
 * Per-model cost for the usage window, read off the token-ledger axis.
 *
 * Two display rules this card exists to hold:
 *
 * 1. An unpriced model shows "—", never a currency zero. `cost_usd === null`
 *    means "no verified rate for this model"; rendering it as $0.00 tells the
 *    reader the model was free, which is the one thing it is not.
 * 2. The headline covers PRICED models only and says so. Unpriced tokens are
 *    reported beside it rather than silently dropped or silently counted.
 */
interface WindowModelCostCardProps {
  currency: UsageCurrencyState
  compactSummary?: boolean
}

export default function WindowModelCostCard({ currency, compactSummary = false }: WindowModelCostCardProps) {
  const { metrics, usageDetailsLoaded, loading } = useDashboardMetrics()
  const { t } = useTranslation()

  const [page, setPage] = useState(0)

  // Never read an unloaded payload's defaults as measurements — a zero from a
  // details call that has not returned is indistinguishable from a measured zero.
  const modelCost = usageDetailsLoaded ? metrics?.usage?.model_cost_30d : undefined

  const rows = useMemo(() => {
    if (!modelCost) return []
    return [...modelCost.items].sort((a, b) => {
      const costDelta = (b.cost_usd ?? -1) - (a.cost_usd ?? -1)
      if (costDelta !== 0) return costDelta
      return b.input_tokens - a.input_tokens
    })
  }, [modelCost])


  const pageCount = Math.max(1, Math.ceil(rows.length / MODEL_PAGE_SIZE))
  const effectivePage = Math.min(page, pageCount - 1)
  const visibleRows = useMemo(
    () => rows.slice(effectivePage * MODEL_PAGE_SIZE, (effectivePage + 1) * MODEL_PAGE_SIZE),
    [effectivePage, rows]
  )

  return (
    <section className="dashboard-feature-card dashboard-col-12" aria-busy={loading || undefined}>
      <div className="dashboard-usage-section__subheader">
        <span className="dashboard-kpi-icon">
          <Coins size={16} aria-hidden />
        </span>
        <div>
          <p className="dashboard-eyebrow">{t('dashboard.usage.modelCost.eyebrow')}</p>
          <p className="dashboard-support-copy">{t('dashboard.usage.modelCost.description')}</p>
        </div>
        {modelCost ? (
          <span className="dashboard-data-table__badges">
            <span className={ACCURACY_BADGE_CLASS[modelCost.accuracy_status]}>
              {pricingAccuracyLabel(modelCost.accuracy_status, t)}
            </span>
            <span className={BADGE_INFO}>
              {t('dashboard.usage.modelCost.rateCard', { version: modelCost.rate_card_version })}
            </span>
          </span>
        ) : null}
      </div>

      {!modelCost ? (
        <p className="dashboard-support-copy mt-3">
          {loading
            ? t('dashboard.usage.modelCost.loading')
            : t('dashboard.usage.modelCost.unavailable')}
        </p>
      ) : (
        <>
          {!compactSummary ? (
            <div className="dashboard-usage-section__summary-grid mt-3">
              <div className="dashboard-kpi-tile">
                <div className="dashboard-kpi-head">
                  <span className="dashboard-kpi-label">{t('dashboard.usage.modelCost.totalLabel')}</span>
                </div>
                <span className="dashboard-kpi-value">
                  <UsageCostValue
                    valueUsd={modelCost.total_cost_usd}
                    serverUsdDisplay={modelCost.display_total_cost_usd}
                    currency={currency}
                    fallback={t('dashboard.usage.modelCost.noRate')}
                  />
                </span>
              </div>
              <div className="dashboard-kpi-tile">
                <div className="dashboard-kpi-head">
                  <span className="dashboard-kpi-label">{t('dashboard.usage.modelCost.pricedLabel')}</span>
                </div>
                <span className="dashboard-kpi-value">
                  {t('dashboard.usage.modelCost.pricedValue', {
                    priced: formatWholeNumber(modelCost.priced_models),
                    estimated: formatWholeNumber(modelCost.estimated_models),
                  })}
                </span>
              </div>
              <div className="dashboard-kpi-tile">
                <div className="dashboard-kpi-head">
                  <span className="dashboard-kpi-label">{t('dashboard.usage.modelCost.unpricedLabel')}</span>
                </div>
                <span className="dashboard-kpi-value">
                  {modelCost.unpriced_models > 0
                    ? t('dashboard.usage.modelCost.unpricedValue', {
                        models: formatWholeNumber(modelCost.unpriced_models),
                        tokens: formatCompactNumber(modelCost.unpriced_tokens),
                      })
                    : t('dashboard.usage.modelCost.unpricedNone')}
                </span>
              </div>
            </div>
          ) : null}

          <div className={compactSummary ? 'dashboard-table-wrap mt-2' : 'dashboard-table-wrap mt-3'}>
            <table className="dashboard-data-table" aria-label={t('dashboard.usage.modelCost.tableLabel')}>
              <thead>
                <tr>
                  <th scope="col">{t('dashboard.usage.modelCost.columnModel')}</th>
                  <th scope="col">{t('dashboard.usage.modelCost.columnCalls')}</th>
                  <th scope="col">{t('dashboard.usage.modelCost.columnInput')}</th>
                  <th scope="col">{t('dashboard.usage.modelCost.columnCached')}</th>
                  <th scope="col">{t('dashboard.usage.modelCost.columnCacheWrite')}</th>
                  <th scope="col">{t('dashboard.usage.modelCost.columnOutput')}</th>
                  <th scope="col">{t('dashboard.usage.modelCost.columnAccuracy')}</th>
                  <th scope="col">{t('dashboard.usage.modelCost.columnCost')}</th>
                </tr>
              </thead>
              <tbody>
                {visibleRows.map((item) => (
                  <tr key={`${item.provider ?? 'unknown'}:${item.model}`}>
                    <td className="dashboard-data-table__model">
                      <span className="text-ide-text">{item.model}</span>
                      {item.provider ? (
                        <span className="dashboard-support-copy ml-1">{item.provider}</span>
                      ) : null}
                      {item.status !== 'final' ? (
                        <span className="dashboard-data-table__badges">
                          <span className={STATUS_BADGE_CLASS[item.status]}>
                            {t(`dashboard.usage.modelCost.status.${item.status}`)}
                          </span>
                        </span>
                      ) : null}
                      {item.rate_card_provenance ? (
                        <span className="dashboard-support-copy dashboard-cost-cell-wrap">
                          <a
                            href={item.rate_card_provenance.source_ref}
                            target="_blank"
                            rel="noreferrer"
                            className="text-status-info"
                          >
                            {item.rate_card_provenance.source_name}
                          </a>
                          <br />
                          {t('dashboard.usage.modelCost.sourceVerifiedAt', {
                            date: item.rate_card_provenance.verified_at,
                          })}
                          {(() => {
                            // Conditions the window actually evaluated per request
                            // are shown apart from the ones summation lost — one
                            // undifferentiated list would understate what the
                            // partition preserved and overstate the rest.
                            const preserved = asStringArray(item.pricing_conditions?.preserved_conditions)
                            const unpreserved = asStringArray(item.pricing_conditions?.unpreserved_conditions)
                            const legacy = item.rate_card_provenance.pricing_conditions
                            if (preserved.length === 0 && unpreserved.length === 0) {
                              return legacy.length > 0 ? (
                                <>
                                  <br />
                                  {t('dashboard.usage.modelCost.sourceConditions', {
                                    conditions: legacy.join(' · '),
                                  })}
                                </>
                              ) : null
                            }
                            const requestCount = asCount(
                              item.pricing_conditions?.long_context_request_count
                            )
                            return (
                              <>
                                {preserved.length > 0 ? (
                                  <>
                                    <br />
                                    {t('dashboard.usage.modelCost.sourceConditionsPreserved', {
                                      conditions: preserved.join(' · '),
                                      count: formatWholeNumber(requestCount ?? 0),
                                    })}
                                  </>
                                ) : null}
                                {unpreserved.length > 0 ? (
                                  <>
                                    <br />
                                    {t('dashboard.usage.modelCost.sourceConditionsUnpreserved', {
                                      conditions: unpreserved.join(' · '),
                                    })}
                                  </>
                                ) : null}
                              </>
                            )
                          })()}
                        </span>
                      ) : null}
                    </td>
                    <td>{formatWholeNumber(item.ledger_rows)}</td>
                    <td>{formatCompactNumber(item.input_tokens)}</td>
                    <td>{formatCompactNumber(item.cached_tokens)}</td>
                    <td>{formatCompactNumber(item.cache_creation_tokens)}</td>
                    <td>{formatCompactNumber(item.output_tokens)}</td>
                    <td>
                      <span className={ACCURACY_BADGE_CLASS[item.accuracy_status]}>
                        {pricingAccuracyLabel(item.accuracy_status, t)}
                      </span>
                      {item.accuracy_reasons.length > 0 ? (
                        <ul className="dashboard-cost-notes mt-2">
                          {item.accuracy_reasons.map((reason) => (
                            <li key={reason} title={reason}>
                              {accuracyReasonLabel(reason, t, item.pricing_conditions)}
                            </li>
                          ))}
                        </ul>
                      ) : null}
                    </td>
                    <td className="dashboard-data-table__cost">
                      <UsageCostValue
                        valueUsd={item.cost_usd}
                        serverUsdDisplay={item.display_cost_usd}
                        currency={currency}
                        fallback={t('dashboard.usage.modelCost.noRate')}
                      />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {rows.length > MODEL_PAGE_SIZE ? (
            <nav className="dashboard-table-pagination mt-2" aria-label={t('dashboard.usage.modelCost.pagination.label')}>
              <span>
                {t('dashboard.usage.modelCost.pagination.summary', {
                  current: effectivePage + 1,
                  total: pageCount,
                  rows: rows.length,
                })}
              </span>
              <div>
                <button
                  type="button"
                  className="btn-secondary"
                  onClick={() => setPage(Math.max(0, effectivePage - 1))}
                  disabled={effectivePage === 0}
                >
                  {t('dashboard.usage.modelCost.pagination.previous')}
                </button>
                <button
                  type="button"
                  className="btn-secondary"
                  onClick={() => setPage(Math.min(pageCount - 1, effectivePage + 1))}
                  disabled={effectivePage >= pageCount - 1}
                >
                  {t('dashboard.usage.modelCost.pagination.next')}
                </button>
              </div>
            </nav>
          ) : null}

          {modelCost.accuracy_reasons.length > 0 ? (
            <ul className="dashboard-cost-notes mt-3">
              {modelCost.accuracy_reasons.map((reason) => (
                <li key={reason} title={reason}>{accuracyReasonLabel(reason, t)}</li>
              ))}
            </ul>
          ) : null}
          {modelCost.notes.map((note) => (
            <p key={note} className="dashboard-support-copy mt-3">
              {note}
            </p>
          ))}
        </>
      )}
    </section>
  )
}
