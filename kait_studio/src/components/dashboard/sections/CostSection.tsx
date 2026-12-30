import { useEffect, useMemo, useRef, useState } from 'react'
import {
  Calculator,
  CalendarDays,
  Database,
  FileText,
  Gauge,
  History,
  ReceiptText,
  RefreshCw,
  ServerCog,
  Tags,
  Wallet,
} from 'lucide-react'
import { useTranslation } from '../../../locales'
import type { TranslationKey } from '../../../locales'
import {
  dashboardApi,
  type DashboardCostBreakdownItem,
  type DashboardCostBudgetStatus,
  type DashboardCostControlSummary,
  type DashboardPricingAccuracyStatus,
} from '../services/dashboardApi'
import { formatCompactNumber, formatPercent, formatUsdCost } from '../services/dashboardFormat'
import CostEvidenceImportPanel from './CostEvidenceImportPanel'

type StatusTone = 'success' | 'warning' | 'muted' | 'danger' | 'info'
type DetailTab = 'billing' | 'operating' | 'breakdown' | 'imports' | 'audit'

interface CostSectionProps {
  user?: Record<string, unknown> | null
}

const STATUS_BADGE_CLASS: Record<StatusTone, string> = {
  success: 'kait-status-badge kait-status-badge--success',
  warning: 'kait-status-badge kait-status-badge--warning',
  muted: 'kait-status-badge kait-status-badge--muted',
  danger: 'kait-status-badge dashboard-cost-status--danger',
  info: 'kait-status-badge kait-status-badge--info',
}

const ACTUAL_STATUS: Record<DashboardCostControlSummary['actual_billing']['status'], [TranslationKey, StatusTone]> = {
  complete: ['dashboard.cost.status.actualComplete', 'success'],
  partial: ['dashboard.cost.status.partialBilling', 'warning'],
  not_connected: ['dashboard.cost.status.notConnected', 'muted'],
  fx_missing: ['dashboard.cost.status.fxMissing', 'warning'],
}

const SUBSTITUTE_STATUS: Record<DashboardCostControlSummary['substitute_cost']['status'], [TranslationKey, StatusTone]> = {
  measured: ['dashboard.cost.status.measured', 'success'],
  partial: ['dashboard.cost.status.partlyUnpriced', 'warning'],
  unpriced: ['dashboard.cost.status.unpriced', 'warning'],
  fx_missing: ['dashboard.cost.status.fxMissing', 'warning'],
  no_usage: ['dashboard.cost.status.noUsage', 'muted'],
}

const OPERATING_STATUS: Record<DashboardCostControlSummary['operating_costs']['status'], [TranslationKey, StatusTone]> = {
  measured: ['dashboard.cost.status.measured', 'success'],
  not_connected: ['dashboard.cost.status.notConnected', 'muted'],
  fx_missing: ['dashboard.cost.status.fxMissing', 'warning'],
}

const FX_STATUS: Record<DashboardCostControlSummary['fx']['status'], [TranslationKey, StatusTone]> = {
  available: ['dashboard.cost.status.available', 'success'],
  missing: ['dashboard.cost.status.fxMissing', 'warning'],
  stale: ['dashboard.cost.status.fxStale', 'warning'],
}

const BUDGET_STATUS: Record<DashboardCostBudgetStatus['status'], [TranslationKey, StatusTone]> = {
  normal: ['dashboard.cost.status.normal', 'success'],
  warning: ['dashboard.cost.status.budgetWarning', 'warning'],
  exceeded: ['dashboard.cost.status.exceeded', 'danger'],
  unmeasured: ['dashboard.cost.status.unmeasured', 'warning'],
  disabled: ['dashboard.cost.status.disabled', 'muted'],
}

const BREAKDOWN_STATUS: Record<DashboardCostBreakdownItem['status'], [TranslationKey, StatusTone]> = {
  measured: ['dashboard.cost.status.measured', 'success'],
  partial: ['dashboard.cost.status.partlyUnpriced', 'warning'],
  unpriced: ['dashboard.cost.status.unpriced', 'warning'],
  fx_missing: ['dashboard.cost.status.fxMissing', 'warning'],
}

const ALLOCATION_STATUS: Record<DashboardCostBreakdownItem['allocation_status'], [TranslationKey, StatusTone]> = {
  measured: ['dashboard.cost.allocation.status.measured', 'success'],
  partial: ['dashboard.cost.allocation.status.partial', 'warning'],
  unpriced: ['dashboard.cost.allocation.status.unpriced', 'warning'],
  fx_missing: ['dashboard.cost.allocation.status.fxMissing', 'warning'],
  unallocated: ['dashboard.cost.allocation.status.unallocated', 'muted'],
}

const MANAGED_ALLOCATION_STATUS: Record<DashboardCostControlSummary['managed_cost']['allocation_status'], [TranslationKey, StatusTone]> = {
  complete: ['dashboard.cost.allocation.status.complete', 'success'],
  partial: ['dashboard.cost.allocation.status.partial', 'warning'],
  unavailable: ['dashboard.cost.allocation.status.unavailable', 'muted'],
}

const PROVIDER_COST_BASIS: Record<DashboardCostBreakdownItem['provider_cost_basis'], TranslationKey> = {
  actual_invoice_share: 'dashboard.cost.allocation.providerBasis.actualInvoiceShare',
  substitute_usage: 'dashboard.cost.allocation.providerBasis.substituteUsage',
  mixed: 'dashboard.cost.allocation.providerBasis.mixed',
  none: 'dashboard.cost.allocation.providerBasis.none',
}

const PRICING_ACCURACY_STATUS: Record<DashboardPricingAccuracyStatus, [TranslationKey, StatusTone]> = {
  exact: ['dashboard.cost.accuracy.exact', 'success'],
  conditional_estimate: ['dashboard.cost.accuracy.conditionalEstimate', 'warning'],
  unverified_override: ['dashboard.cost.accuracy.unverifiedOverride', 'warning'],
  unpriced: ['dashboard.cost.accuracy.unpriced', 'muted'],
  partial: ['dashboard.cost.accuracy.partial', 'warning'],
  no_usage: ['dashboard.cost.accuracy.noUsage', 'muted'],
  missing_usage: ['dashboard.cost.accuracy.missingUsage', 'muted'],
}

const PRICING_ACCURACY_REASON_LABELS: Record<string, TranslationKey> = {
  aggregate_lost_request_pricing_conditions: 'dashboard.cost.accuracy.reasons.aggregateLostRequestPricingConditions',
  long_context_cache_write_order_unverified: 'dashboard.cost.accuracy.reasons.longContextCacheWriteOrderUnverified',
  service_tier_not_preserved: 'dashboard.cost.accuracy.reasons.serviceTierNotPreserved',
  anthropic_pricing_conditions_not_preserved: 'dashboard.cost.accuracy.reasons.anthropicPricingConditionsNotPreserved',
  cache_write_rate_unavailable: 'dashboard.cost.accuracy.reasons.cacheWriteRateUnavailable',
  model_or_provider_family_rate_used: 'dashboard.cost.accuracy.reasons.modelOrProviderFamilyRateUsed',
  verified_rate_card_provenance_missing: 'dashboard.cost.accuracy.reasons.verifiedRateCardProvenanceMissing',
  environment_override_has_no_verified_provenance: 'dashboard.cost.accuracy.reasons.environmentOverrideHasNoVerifiedProvenance',
  rate_card_unavailable: 'dashboard.cost.accuracy.reasons.rateCardUnavailable',
}

const DATA_STATUS_LABELS: Record<string, TranslationKey> = {
  fx_not_connected: 'dashboard.cost.dataStatus.fxNotConnected',
  fx_stale_not_used: 'dashboard.cost.dataStatus.fxStaleNotUsed',
  unpriced_usage_excluded: 'dashboard.cost.dataStatus.unpricedUsageExcluded',
  provider_billing_not_connected: 'dashboard.cost.dataStatus.providerBillingNotConnected',
  provider_billing_partial_not_added: 'dashboard.cost.dataStatus.providerBillingPartialNotAdded',
  provider_billing_fx_missing: 'dashboard.cost.dataStatus.providerBillingFxMissing',
  operating_costs_not_connected: 'dashboard.cost.dataStatus.operatingCostsNotConnected',
  operating_costs_fx_missing: 'dashboard.cost.dataStatus.operatingCostsFxMissing',
  session_attribution_incomplete: 'dashboard.cost.dataStatus.sessionAttributionIncomplete',
  budgets_monitor_only_not_runtime_enforced: 'dashboard.cost.dataStatus.budgetsMonitorOnly',
  substitute_cost_conditional_estimate: 'dashboard.cost.dataStatus.substituteCostConditionalEstimate',
  substitute_cost_unverified_override: 'dashboard.cost.dataStatus.substituteCostUnverifiedOverride',
}

const DETAIL_TABS: readonly { id: DetailTab; labelKey: TranslationKey; icon: typeof ReceiptText }[] = [
  { id: 'billing', labelKey: 'dashboard.cost.details.billing', icon: ReceiptText },
  { id: 'operating', labelKey: 'dashboard.cost.details.operating', icon: ServerCog },
  { id: 'breakdown', labelKey: 'dashboard.cost.details.breakdown', icon: Database },
  { id: 'imports', labelKey: 'dashboard.cost.details.imports', icon: FileText },
  { id: 'audit', labelKey: 'dashboard.cost.details.audit', icon: History },
]


const IMPORT_KIND_LABELS: Record<DashboardCostControlSummary['evidence_imports'][number]['import_kind'], TranslationKey> = {
  provider_billing: 'dashboard.cost.import.kind.providerBilling',
  operating_cost: 'dashboard.cost.import.kind.operatingCost',
}

function getCurrentUtcMonth(): string {
  return new Date().toISOString().slice(0, 7)
}

function formatKrw(value: number | null, locale: string): string | null {
  if (typeof value !== 'number' || !Number.isFinite(value)) return null
  return new Intl.NumberFormat(locale === 'ko' ? 'ko-KR' : 'en-US', {
    style: 'currency',
    currency: 'KRW',
    maximumFractionDigits: 2,
  }).format(value)
}

function formatOriginalCurrency(value: number, currency: string, locale: string): string {
  if (!Number.isFinite(value)) return String(value)
  try {
    return new Intl.NumberFormat(locale === 'ko' ? 'ko-KR' : 'en-US', {
      style: 'currency',
      currency,
      maximumFractionDigits: 6,
    }).format(value)
  } catch {
    return `${value.toLocaleString()} ${currency}`
  }
}

function formatUtcDateTime(value: string | null | undefined, locale: string): string {
  if (!value) return '—'
  const parsed = new Date(value)
  if (Number.isNaN(parsed.getTime())) return value
  return `${new Intl.DateTimeFormat(locale === 'ko' ? 'ko-KR' : 'en-US', {
    dateStyle: 'medium',
    timeStyle: 'short',
    timeZone: 'UTC',
  }).format(parsed)} UTC`
}

function formatMonthLabel(label: string, locale: string): string {
  const matched = /^(\d{4})-(\d{2})$/.exec(label)
  if (!matched) return label
  const parsed = new Date(`${label}-01T00:00:00Z`)
  return new Intl.DateTimeFormat(locale === 'ko' ? 'ko-KR' : 'en-US', { year: 'numeric', month: 'long', timeZone: 'UTC' }).format(parsed)
}

function StatusBadge({ label, tone }: { label: string; tone: StatusTone }) {
  return <span className={STATUS_BADGE_CLASS[tone]}>{label}</span>
}

function statusValue(
  entry: [TranslationKey, StatusTone],
  t: (key: TranslationKey, params?: Record<string, string | number>) => string
): { label: string; tone: StatusTone } {
  return { label: t(entry[0]), tone: entry[1] }
}


function accuracyReasonLabel(
  reason: string,
  t: (key: TranslationKey, params?: Record<string, string | number>) => string
): string {
  const key = PRICING_ACCURACY_REASON_LABELS[reason]
  return key ? t(key) : reason
}

function nullableCostLabel(
  value: number | null,
  locale: string,
  fallback: string
): string {
  return formatKrw(value, locale) ?? fallback
}

export default function CostSection({ user = null }: CostSectionProps) {
  const { t, locale } = useTranslation()
  const isAdmin = user?.is_admin === true
  const [month, setMonth] = useState(getCurrentUtcMonth)
  const [summary, setSummary] = useState<DashboardCostControlSummary | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [reloadKey, setReloadKey] = useState(0)
  const [detailTab, setDetailTab] = useState<DetailTab>('billing')
  const requestSequenceRef = useRef(0)

  useEffect(() => {
    const sequence = ++requestSequenceRef.current
    let active = true
    setLoading(true)
    setError(null)

    dashboardApi
      .getMonthlyCostControl(`${month}-01`)
      .then((response) => {
        if (!active || sequence !== requestSequenceRef.current) return
        setSummary(response)
      })
      .catch((caught: unknown) => {
        if (!active || sequence !== requestSequenceRef.current) return
        setSummary(null)
        setError(caught instanceof Error ? caught.message : t('dashboard.cost.state.unknownError'))
      })
      .finally(() => {
        if (!active || sequence !== requestSequenceRef.current) return
        setLoading(false)
      })

    return () => {
      active = false
    }
  }, [month, reloadKey, t])

  const breakdownRows = useMemo(
    () =>
      summary
        ? Object.entries(summary.breakdowns).flatMap(([group, items]) =>
            items.map((item) => ({ group, item }))
          )
        : [],
    [summary]
  )

  if (!summary) {
    return (
      <div className="dashboard-bento-grid dashboard-cost-section">
        <section className="dashboard-feature-card dashboard-col-12" aria-live="polite">
          <p className="dashboard-eyebrow">{t('dashboard.cost.title')}</p>
          {error ? (
            <>
              <h2 className="text-base font-semibold text-ide-text">{t('dashboard.cost.state.errorTitle')}</h2>
              <p className="dashboard-support-copy mt-2 text-status-warning">{error}</p>
              <button
                type="button"
                className="btn-secondary mt-3"
                onClick={() => setReloadKey((value) => value + 1)}
                disabled={loading}
              >
                {t('dashboard.cost.actions.retry')}
              </button>
            </>
          ) : (
            <>
              <h2 className="text-base font-semibold text-ide-text">{t('dashboard.cost.state.loadingTitle')}</h2>
              <p className="dashboard-support-copy mt-2">{t('dashboard.cost.state.loadingDetail')}</p>
              <RefreshCw size={14} className="mt-3 animate-spin text-ide-text-muted" aria-hidden="true" />
            </>
          )}
        </section>
      </div>
    )
  }

  const actualStatus = statusValue(ACTUAL_STATUS[summary.actual_billing.status], t)
  const substituteStatus = statusValue(SUBSTITUTE_STATUS[summary.substitute_cost.status], t)
  const operatingStatus = statusValue(OPERATING_STATUS[summary.operating_costs.status], t)
  const fxStatus = statusValue(FX_STATUS[summary.fx.status], t)

  const substituteAccuracy = statusValue(
    PRICING_ACCURACY_STATUS[summary.substitute_cost.pricing_accuracy_status],
    t
  )
  const managedStatus = summary.managed_cost.complete
    ? { label: t('dashboard.cost.status.completeAggregation'), tone: 'success' as const }
    : { label: t('dashboard.cost.status.incompleteAggregation'), tone: 'warning' as const }
  const managedAllocationStatus = statusValue(
    MANAGED_ALLOCATION_STATUS[summary.managed_cost.allocation_status],
    t
  )
  const managedValue = nullableCostLabel(
    summary.managed_cost.total_krw,
    locale,
    t('dashboard.cost.value.notConfirmed')
  )
  const actualValue = nullableCostLabel(summary.actual_billing.total_krw, locale, actualStatus.label)
  const substituteKrw = formatKrw(summary.substitute_cost.total_krw, locale)
  const substituteUsd = formatUsdCost(summary.substitute_cost.total_usd)
  const substituteValue = substituteKrw ?? substituteUsd ?? substituteStatus.label
  const operatingValue = nullableCostLabel(summary.operating_costs.total_krw, locale, operatingStatus.label)

  return (
    <div className="dashboard-bento-grid dashboard-cost-section">
      <section className="dashboard-feature-card dashboard-col-12">
        <div className="dashboard-cost-toolbar">
          <div>
            <p className="dashboard-eyebrow">{t('dashboard.cost.title')}</p>
            <h2 className="text-base font-semibold text-ide-text">{t('dashboard.cost.headline')}</h2>
            <p className="dashboard-support-copy">{t('dashboard.cost.description')}</p>
          </div>
          <div className="dashboard-cost-toolbar__actions">
            <label className="dashboard-cost-month-field">
              <span>{t('dashboard.cost.period.monthSelect')}</span>
              <span className="dashboard-cost-month-input-wrap">
                <CalendarDays size={13} aria-hidden="true" />
                <input
                  type="month"
                  value={month}
                  onChange={(event) => {
                    setSummary(null)
                    setMonth(event.target.value || getCurrentUtcMonth())
                  }}
                  aria-label={t('dashboard.cost.period.monthSelect')}
                />
              </span>
            </label>
            <button
              type="button"
              className="btn-secondary dashboard-cost-refresh"
              onClick={() => setReloadKey((value) => value + 1)}
              disabled={loading}
            >
              <RefreshCw size={13} className={loading ? 'animate-spin' : ''} aria-hidden="true" />
              {t('dashboard.cost.actions.refresh')}
            </button>
          </div>
        </div>
        <div className="dashboard-cost-period-row" aria-live="polite">
          <strong>{formatMonthLabel(summary.period.label, locale)} · {summary.period.timezone}</strong>
          <span>{summary.period.start_date} – {summary.period.end_date}</span>
          <span>{loading ? t('dashboard.cost.state.refreshing') : t('dashboard.cost.state.updated')}</span>
        </div>
      </section>

      {isAdmin && (
        <CostEvidenceImportPanel
          periodLabel={summary.period.label}
          periodStart={summary.period.start_date}
          periodEnd={summary.period.end_date}
          onImported={() => {
            setDetailTab('imports')
            setReloadKey((value) => value + 1)
          }}
        />
      )}

      <section className="dashboard-feature-card dashboard-col-12 dashboard-cost-hero">
        <div className="dashboard-usage-section__subheader">
          <div>
            <p className="dashboard-eyebrow">
              <Wallet size={12} className="dashboard-kpi-icon" aria-hidden="true" /> {t('dashboard.cost.managed.title')}
            </p>
            <h3 className="dashboard-cost-hero__label">
              {summary.managed_cost.complete
                ? t('dashboard.cost.managed.totalCost')
                : t('dashboard.cost.managed.confirmedAmount')}
            </h3>
          </div>
          <span className="dashboard-data-table__badges">
            <StatusBadge label={managedStatus.label} tone={managedStatus.tone} />
            <StatusBadge label={managedAllocationStatus.label} tone={managedAllocationStatus.tone} />
          </span>
        </div>
        <p className="dashboard-cost-hero__value">{managedValue}</p>
        <div className="dashboard-cost-hero__meta">
          <span>{t('dashboard.cost.managed.actualShare')}: {summary.managed_cost.actual_provider_share === null ? t('dashboard.cost.value.unmeasured') : formatPercent(summary.managed_cost.actual_provider_share)}</span>
          <span>{t('dashboard.cost.managed.basis')}: {summary.managed_cost.basis}</span>
        </div>
        {(summary.managed_cost.notes.length > 0 || summary.managed_cost.allocation_reasons.length > 0) && (
          <ul className="dashboard-cost-notes">
            {summary.managed_cost.notes.map((note, index) => <li key={`note-${index}-${note}`}>{note}</li>)}
            {summary.managed_cost.allocation_reasons.map((reason, index) => (
              <li key={`allocation-${index}-${reason}`}>{reason}</li>
            ))}
          </ul>
        )}
      </section>

      <section className="dashboard-feature-card dashboard-col-12">
        <h3 className="text-sm font-semibold text-ide-text">{t('dashboard.cost.composition.title')}</h3>
        <div className="dashboard-cost-overview-grid mt-3">
          <article className="dashboard-cost-overview-tile">
            <div className="dashboard-cost-overview-tile__header">
              <span><ReceiptText size={13} aria-hidden="true" /> {t('dashboard.cost.composition.actual')}</span>
              <StatusBadge label={actualStatus.label} tone={actualStatus.tone} />
            </div>
            <p className="dashboard-cost-overview-tile__value">{actualValue}</p>
            <p className="dashboard-support-copy">
              {t('dashboard.cost.composition.reconciled', {
                reconciled: summary.actual_billing.providers_reconciled,
                total: summary.actual_billing.providers_with_usage,
              })}
            </p>
          </article>

          <article className="dashboard-cost-overview-tile">
            <div className="dashboard-cost-overview-tile__header">
              <span><Calculator size={13} aria-hidden="true" /> {t('dashboard.cost.composition.substitute')}</span>
              <span className="dashboard-data-table__badges">
                <StatusBadge label={substituteStatus.label} tone={substituteStatus.tone} />
                <StatusBadge label={substituteAccuracy.label} tone={substituteAccuracy.tone} />
              </span>
            </div>
            <p className="dashboard-cost-overview-tile__value">{substituteValue}</p>
            {!substituteKrw && substituteUsd && (
              <p className="dashboard-support-copy text-status-warning">{t('dashboard.cost.value.krwUnavailable')}</p>
            )}
            <p className="dashboard-support-copy">
              {t('dashboard.cost.composition.modelCounts', {
                priced: summary.substitute_cost.priced_models,
                estimated: summary.substitute_cost.estimated_models,
                unpriced: summary.substitute_cost.unpriced_models,
              })}
            </p>
            <p className="dashboard-support-copy">
              {t('dashboard.cost.composition.tokenCounts', {
                priced: formatCompactNumber(summary.substitute_cost.priced_tokens),
                unpriced: formatCompactNumber(summary.substitute_cost.unpriced_tokens),
              })}
            </p>

            {summary.substitute_cost.accuracy_reasons.length > 0 ? (
              <ul className="dashboard-cost-notes">
                {summary.substitute_cost.accuracy_reasons.map((reason) => (
                  <li key={reason} title={reason}>{accuracyReasonLabel(reason, t)}</li>
                ))}
              </ul>
            ) : null}
          </article>

          <article className="dashboard-cost-overview-tile">
            <div className="dashboard-cost-overview-tile__header">
              <span><ServerCog size={13} aria-hidden="true" /> {t('dashboard.cost.composition.operating')}</span>
              <StatusBadge label={operatingStatus.label} tone={operatingStatus.tone} />
            </div>
            <p className="dashboard-cost-overview-tile__value">{operatingValue}</p>
            <p className="dashboard-support-copy">
              {t('dashboard.cost.composition.sourceRows', { count: summary.operating_costs.entries.length })}
            </p>
            <p className="dashboard-support-copy">
              {t('dashboard.cost.composition.directAllocated')}: {nullableCostLabel(summary.operating_costs.direct_allocated_krw, locale, t('dashboard.cost.value.unmeasured'))}
            </p>
            <p className="dashboard-support-copy">
              {t('dashboard.cost.composition.sharedUnallocated')}: {nullableCostLabel(summary.operating_costs.shared_unallocated_krw, locale, t('dashboard.cost.value.unmeasured'))}
            </p>
          </article>
        </div>
      </section>

      <section className="dashboard-feature-card dashboard-col-12">
        <div className="dashboard-usage-section__subheader">
          <div>
            <p className="dashboard-eyebrow"><FileText size={11} className="dashboard-kpi-icon" aria-hidden="true" /> {t('dashboard.cost.trust.title')}</p>
            <h3 className="text-sm font-semibold text-ide-text">{t('dashboard.cost.trust.headline')}</h3>
          </div>
          <StatusBadge label={fxStatus.label} tone={fxStatus.tone} />
        </div>
        <div className="dashboard-cost-trust-grid mt-3">
          <div className="dashboard-cost-trust-item">
            <strong>{t('dashboard.cost.trust.fx')}</strong>
            <span>{summary.fx.base_currency}/{summary.fx.quote_currency} · {summary.fx.rate ?? t('dashboard.cost.value.unavailable')}</span>
            <span>{t('dashboard.cost.trust.effectiveDate')}: {summary.fx.effective_date ?? t('dashboard.cost.value.unavailable')}</span>
            <span>{t('dashboard.cost.trust.source')}: {summary.fx.source_name ?? t('dashboard.cost.value.notConnected')}</span>
            <span>{t('dashboard.cost.trust.verification')}: {summary.fx.verification_status ?? t('dashboard.cost.value.unverified')}</span>
            {summary.fx.source_ref && <span className="dashboard-cost-long-text">{summary.fx.source_ref}</span>}
          </div>
          <div className="dashboard-cost-trust-item">
            <strong>{t('dashboard.cost.trust.rateCard')}</strong>
            <span>{t('dashboard.cost.trust.version')}: {summary.rate_card.version}</span>
            <span>{t('dashboard.cost.trust.source')}: {summary.rate_card.source}</span>
            <span>{t('dashboard.cost.trust.verifiedAt')}: {summary.rate_card.verified_at}</span>
            <span>{t('dashboard.cost.trust.provenanceStatus')}: {t(`dashboard.cost.trust.provenance.${summary.rate_card.provenance_status}`)}</span>
            <span>{t('dashboard.cost.trust.officialSources', { count: summary.rate_card.sources.length })}</span>
            <span>{t('dashboard.cost.trust.generatedAt')}: {formatUtcDateTime(summary.generated_at, locale)}</span>
            {summary.rate_card.sources.length > 0 ? (
              <ul className="dashboard-cost-notes mt-2">
                {summary.rate_card.sources.map((source) => (
                  <li key={`${source.provider}-${source.snapshot_file}`}>
                    <a href={source.source_ref} target="_blank" rel="noreferrer" className="text-status-info">
                      {source.source_name}
                    </a>
                    {' · '}{source.provider}{' · '}{source.verified_at}
                    {source.pricing_conditions.length > 0
                      ? ` · ${source.pricing_conditions.join(' · ')}`
                      : ''}
                  </li>
                ))}
              </ul>
            ) : null}
          </div>
        </div>
        <div className="dashboard-cost-data-status mt-3">
          <strong>{t('dashboard.cost.trust.dataStatus')}</strong>
          {summary.data_status.length === 0 ? (
            <p className="dashboard-support-copy">{t('dashboard.cost.dataStatus.none')}</p>
          ) : (
            <ul>
              {summary.data_status.map((status) => (
                <li key={status}>
                  <StatusBadge label={DATA_STATUS_LABELS[status] ? t(DATA_STATUS_LABELS[status]) : status} tone="warning" />
                  <code>{status}</code>
                </li>
              ))}
            </ul>
          )}
        </div>
      </section>

      <section className="dashboard-feature-card dashboard-col-6">
        <div className="dashboard-usage-section__subheader">
          <div>
            <p className="dashboard-eyebrow"><Gauge size={11} className="dashboard-kpi-icon" aria-hidden="true" /> {t('dashboard.cost.budgets.title')}</p>
            <h3 className="text-sm font-semibold text-ide-text">{t('dashboard.cost.budgets.headline')}</h3>
          </div>
          <StatusBadge label={t('dashboard.cost.budgets.monitorOnly')} tone="info" />
        </div>
        {summary.budgets.length === 0 ? (
          <p className="dashboard-support-copy mt-3">{t('dashboard.cost.budgets.empty')}</p>
        ) : (
          <div className="dashboard-cost-budget-list mt-3">
            {summary.budgets.map((budget) => {
              const budgetStatus = statusValue(BUDGET_STATUS[budget.status], t)
              const usageRatio = budget.usage_ratio
              const serverPercent = usageRatio === null ? null : usageRatio * 100
              const visualPercent = serverPercent === null ? null : Math.max(0, Math.min(serverPercent, 100))
              return (
                <article key={budget.budget_policy_id} className="dashboard-cost-budget-row">
                  <div className="dashboard-cost-budget-header">
                    <div>
                      <strong>{budget.scope_label || budget.scope_key}</strong>
                      <span>{budget.scope_type} · {budget.scope_key}</span>
                    </div>
                    <StatusBadge label={budgetStatus.label} tone={budgetStatus.tone} />
                  </div>
                  <p className="dashboard-cost-budget-value">
                    {nullableCostLabel(budget.usage_krw, locale, t('dashboard.cost.value.unmeasured'))}
                    <span> / {formatKrw(budget.limit_krw, locale)}</span>
                  </p>
                  {serverPercent === null || visualPercent === null ? (
                    <p className="dashboard-support-copy">{t('dashboard.cost.status.unmeasured')}</p>
                  ) : (
                    <>
                      <div
                        className="dashboard-progress"
                        role="progressbar"
                        aria-label={t('dashboard.cost.budgets.progressLabel', { scope: budget.scope_label || budget.scope_key })}
                        aria-valuemin={0}
                        aria-valuemax={100}
                        aria-valuenow={Number(serverPercent.toFixed(2))}
                      >
                        <div
                          className={budget.status === 'exceeded'
                            ? 'dashboard-progress__fill dashboard-progress__fill--danger'
                            : budget.status === 'warning'
                              ? 'dashboard-progress__fill dashboard-progress__fill--warn'
                              : 'dashboard-progress__fill dashboard-progress__fill--success'}
                          style={{ width: `${visualPercent}%` }}
                        />
                      </div>
                      <span className="dashboard-support-copy">{formatPercent(serverPercent / 100)}</span>
                    </>
                  )}
                  {!budget.runtime_enforced && (
                    <p className="dashboard-support-copy text-status-warning">{t('dashboard.cost.budgets.noRuntimeEnforcement')}</p>
                  )}
                </article>
              )
            })}
          </div>
        )}
      </section>

      <section className="dashboard-feature-card dashboard-col-6">
        <div className="dashboard-usage-section__subheader">
          <div>
            <p className="dashboard-eyebrow"><Tags size={11} className="dashboard-kpi-icon" aria-hidden="true" /> {t('dashboard.cost.attribution.title')}</p>
            <h3 className="text-sm font-semibold text-ide-text">{t('dashboard.cost.attribution.headline')}</h3>
          </div>
        </div>
        <div className="dashboard-cost-attribution-grid mt-3">
          <div><span>{t('dashboard.cost.attribution.usageSessions')}</span><strong>{summary.attribution.sessions_with_usage.toLocaleString()}</strong></div>
          <div><span>{t('dashboard.cost.attribution.attributedSessions')}</span><strong>{summary.attribution.sessions_with_attribution.toLocaleString()}</strong></div>
          <div><span>{t('dashboard.cost.attribution.project')}</span><strong>{summary.attribution.project_attributed_sessions.toLocaleString()}</strong></div>
          <div><span>{t('dashboard.cost.attribution.student')}</span><strong>{summary.attribution.student_attributed_sessions.toLocaleString()}</strong></div>
          <div><span>{t('dashboard.cost.attribution.task')}</span><strong>{summary.attribution.task_attributed_sessions.toLocaleString()}</strong></div>
        </div>
      </section>

      <section className="dashboard-feature-card dashboard-col-12">
        <div className="dashboard-usage-section__subheader">
          <div>
            <p className="dashboard-eyebrow"><Database size={11} className="dashboard-kpi-icon" aria-hidden="true" /> {t('dashboard.cost.details.title')}</p>
            <h3 className="text-sm font-semibold text-ide-text">{t('dashboard.cost.details.headline')}</h3>
          </div>
        </div>
        <div className="dashboard-cost-tabs mt-3" role="tablist" aria-label={t('dashboard.cost.details.title')}>
          {DETAIL_TABS.map((tab) => {
            const Icon = tab.icon
            return (
              <button
                key={tab.id}
                type="button"
                role="tab"
                aria-selected={detailTab === tab.id}
                className={detailTab === tab.id ? 'dashboard-cost-tab dashboard-cost-tab--active' : 'dashboard-cost-tab'}
                onClick={() => setDetailTab(tab.id)}
              >
                <Icon size={12} aria-hidden="true" />
                {t(tab.labelKey)}
              </button>
            )
          })}
        </div>

        {detailTab === 'billing' && (
          summary.actual_billing.statements.length === 0 ? (
            <p className="dashboard-support-copy mt-3">{t('dashboard.cost.details.emptyBilling')}</p>
          ) : (
            <div className="dashboard-table-wrap dashboard-cost-table-wrap mt-3" tabIndex={0} aria-label={t('dashboard.cost.details.billingTableLabel')}>
              <table className="dashboard-data-table">
                <caption>{t('dashboard.cost.details.billingTableLabel')}</caption>
                <thead><tr>
                  <th>{t('dashboard.cost.table.provider')}</th><th>{t('dashboard.cost.table.period')}</th><th>{t('dashboard.cost.table.originalAmount')}</th><th>{t('dashboard.cost.table.krwAmount')}</th><th>{t('dashboard.cost.table.coverage')}</th><th>{t('dashboard.cost.table.source')}</th>
                </tr></thead>
                <tbody>{summary.actual_billing.statements.map((statement) => {
                  const coverage = statement.coverage_status === 'complete'
                    ? { label: t('dashboard.cost.status.actualComplete'), tone: 'success' as const }
                    : { label: t('dashboard.cost.status.partialBilling'), tone: 'warning' as const }
                  return <tr key={statement.statement_id}>
                    <td>{statement.provider}</td>
                    <td>{statement.period_start} – {statement.period_end}</td>
                    <td>{formatOriginalCurrency(statement.amount, statement.currency, locale)}</td>
                    <td className="dashboard-data-table__cost">{formatKrw(statement.amount_krw, locale) ?? t('dashboard.cost.value.fxUnavailable')}</td>
                    <td><StatusBadge label={coverage.label} tone={coverage.tone} /></td>
                    <td className="dashboard-cost-cell-wrap">{statement.source_kind}<br />{statement.source_ref}</td>
                  </tr>
                })}</tbody>
              </table>
            </div>
          )
        )}

        {detailTab === 'operating' && (
          <>
            <div className="dashboard-cost-allocation-summary mt-3">
              <article>
                <span>{t('dashboard.cost.allocation.direct')}</span>
                <strong>{nullableCostLabel(summary.operating_costs.direct_allocated_krw, locale, t('dashboard.cost.value.unmeasured'))}</strong>
              </article>
              <article>
                <span>{t('dashboard.cost.allocation.shared')}</span>
                <strong>{nullableCostLabel(summary.operating_costs.shared_unallocated_krw, locale, t('dashboard.cost.value.unmeasured'))}</strong>
              </article>
            </div>
            {summary.operating_costs.entries.length === 0 ? (
              <p className="dashboard-support-copy mt-3">{t('dashboard.cost.details.emptyOperating')}</p>
            ) : (
              <div className="dashboard-table-wrap dashboard-cost-table-wrap mt-3" tabIndex={0} aria-label={t('dashboard.cost.details.operatingTableLabel')}>
                <table className="dashboard-data-table">
                  <caption>{t('dashboard.cost.details.operatingTableLabel')}</caption>
                  <thead><tr>
                    <th>{t('dashboard.cost.table.item')}</th><th>{t('dashboard.cost.table.category')}</th><th>{t('dashboard.cost.table.period')}</th><th>{t('dashboard.cost.table.originalAmount')}</th><th>{t('dashboard.cost.table.krwAmount')}</th><th>{t('dashboard.cost.table.allocation')}</th><th>{t('dashboard.cost.table.source')}</th>
                  </tr></thead>
                  <tbody>{summary.operating_costs.entries.map((entry) => <tr key={entry.operating_cost_id}>
                    <td className="dashboard-cost-cell-wrap">{entry.entry_key}{entry.note ? <><br />{entry.note}</> : null}</td>
                    <td>{entry.category}</td>
                    <td>{entry.period_start} – {entry.period_end}</td>
                    <td>{formatOriginalCurrency(entry.amount, entry.currency, locale)}</td>
                    <td className="dashboard-data-table__cost">{formatKrw(entry.amount_krw, locale) ?? t('dashboard.cost.value.fxUnavailable')}</td>
                    <td className="dashboard-cost-cell-wrap">
                      {entry.allocation_scope_type
                        ? <>{entry.allocation_scope_label || entry.allocation_scope_key}<br />{entry.allocation_scope_type} · {entry.allocation_scope_key}</>
                        : t('dashboard.cost.allocation.shared')}
                    </td>
                    <td className="dashboard-cost-cell-wrap">
                      {entry.source_kind}<br />{entry.source_ref}
                      {entry.import_batch_id ? <><br />{t('dashboard.cost.table.importBatch')}: {entry.import_batch_id}</> : null}
                    </td>
                  </tr>)}</tbody>
                </table>
              </div>
            )}
          </>
        )}

        {detailTab === 'breakdown' && (
          breakdownRows.length === 0 ? (
            <p className="dashboard-support-copy mt-3">{t('dashboard.cost.details.emptyBreakdown')}</p>
          ) : (
            <div className="dashboard-table-wrap dashboard-cost-table-wrap mt-3" tabIndex={0} aria-label={t('dashboard.cost.details.breakdownTableLabel')}>
              <table className="dashboard-data-table">
                <caption>{t('dashboard.cost.details.breakdownTableLabel')}</caption>
                <thead><tr>
                  <th>{t('dashboard.cost.table.axis')}</th><th>{t('dashboard.cost.table.scope')}</th><th>{t('dashboard.cost.table.sessions')}</th><th>{t('dashboard.cost.table.substituteCost')}</th><th>{t('dashboard.cost.table.providerCost')}</th><th>{t('dashboard.cost.table.operatingCost')}</th><th>{t('dashboard.cost.table.managedCost')}</th><th>{t('dashboard.cost.table.status')}</th>
                </tr></thead>
                <tbody>{breakdownRows.map(({ group, item }) => {
                  const itemStatus = statusValue(BREAKDOWN_STATUS[item.status], t)
                  const itemAccuracy = statusValue(PRICING_ACCURACY_STATUS[item.pricing_accuracy_status], t)
                  const itemAllocation = statusValue(ALLOCATION_STATUS[item.allocation_status], t)
                  const itemCost = formatKrw(item.substitute_cost_krw, locale) ?? formatUsdCost(item.substitute_cost_usd) ?? t('dashboard.cost.value.unpriced')
                  return <tr key={`${group}-${item.scope_type}-${item.scope_key}`}>
                    <td>{group}</td>
                    <td className="dashboard-cost-cell-wrap">{item.scope_label}<br />{item.scope_key}</td>
                    <td>{item.session_count.toLocaleString()}</td>
                    <td className="dashboard-data-table__cost">
                      {itemCost}<br />
                      <span className="dashboard-support-copy">{t('dashboard.cost.table.tokenValues', { priced: formatCompactNumber(item.priced_tokens), unpriced: formatCompactNumber(item.unpriced_tokens) })}</span>
                    </td>
                    <td className="dashboard-data-table__cost">
                      {nullableCostLabel(item.provider_cost_krw, locale, t('dashboard.cost.value.unallocated'))}<br />
                      <span className="dashboard-support-copy">{t(PROVIDER_COST_BASIS[item.provider_cost_basis])}</span>
                    </td>
                    <td className="dashboard-data-table__cost">{nullableCostLabel(item.operating_cost_krw, locale, t('dashboard.cost.value.unallocated'))}</td>
                    <td className="dashboard-data-table__cost">{nullableCostLabel(item.managed_cost_krw, locale, t('dashboard.cost.value.unallocated'))}</td>
                    <td>
                      <span className="dashboard-data-table__badges">
                        <StatusBadge label={itemStatus.label} tone={itemStatus.tone} />
                        <StatusBadge label={itemAccuracy.label} tone={itemAccuracy.tone} />
                        <StatusBadge label={itemAllocation.label} tone={itemAllocation.tone} />
                      </span>
                      {(item.accuracy_reasons.length > 0 || item.allocation_reasons.length > 0) ? (
                        <ul className="dashboard-cost-notes mt-2">
                          {item.accuracy_reasons.map((reason) => (
                            <li key={`accuracy-${reason}`} title={reason}>{accuracyReasonLabel(reason, t)}</li>
                          ))}
                          {item.allocation_reasons.map((reason) => (
                            <li key={`allocation-${reason}`}>{reason}</li>
                          ))}
                        </ul>
                      ) : null}
                    </td>
                  </tr>
                })}</tbody>
              </table>
            </div>
          )
        )}

        {detailTab === 'imports' && (
          summary.evidence_imports.length === 0 ? (
            <p className="dashboard-support-copy mt-3">{t('dashboard.cost.details.emptyImports')}</p>
          ) : (
            <div className="dashboard-table-wrap dashboard-cost-table-wrap mt-3" tabIndex={0} aria-label={t('dashboard.cost.details.importsTableLabel')}>
              <table className="dashboard-data-table">
                <caption>{t('dashboard.cost.details.importsTableLabel')}</caption>
                <thead><tr>
                  <th>{t('dashboard.cost.table.kind')}</th><th>{t('dashboard.cost.table.importKey')}</th><th>{t('dashboard.cost.table.period')}</th><th>{t('dashboard.cost.table.source')}</th><th>{t('dashboard.cost.table.evidence')}</th><th>{t('dashboard.cost.table.result')}</th><th>{t('dashboard.cost.table.time')}</th>
                </tr></thead>
                <tbody>{summary.evidence_imports.map((item) => <tr key={item.import_batch_id}>
                  <td>{t(IMPORT_KIND_LABELS[item.import_kind])}</td>
                  <td className="dashboard-cost-cell-wrap">{item.import_key}<br />{item.import_batch_id}</td>
                  <td>{item.period_start} – {item.period_end}</td>
                  <td className="dashboard-cost-cell-wrap">{item.source_name}<br />{item.source_ref}</td>
                  <td className="dashboard-cost-cell-wrap">
                    {item.source_file_name || t('dashboard.cost.value.noFileName')}<br />
                    {t('dashboard.cost.table.sourceSha')}: {item.source_sha256}<br />
                    {t('dashboard.cost.table.payloadSha')}: {item.payload_sha256}
                  </td>
                  <td>{t('dashboard.cost.table.importCounts', { rows: item.row_count, created: item.created_count, updated: item.updated_count, reused: item.reused_count })}</td>
                  <td>{formatUtcDateTime(item.created_at, locale)}</td>
                </tr>)}</tbody>
              </table>
            </div>
          )
        )}

        {detailTab === 'audit' && (
          summary.audit_events.length === 0 ? (
            <p className="dashboard-support-copy mt-3">{t('dashboard.cost.details.emptyAudit')}</p>
          ) : (
            <div className="dashboard-table-wrap dashboard-cost-table-wrap mt-3" tabIndex={0} aria-label={t('dashboard.cost.details.auditTableLabel')}>
              <table className="dashboard-data-table">
                <caption>{t('dashboard.cost.details.auditTableLabel')}</caption>
                <thead><tr>
                  <th>{t('dashboard.cost.table.time')}</th><th>{t('dashboard.cost.table.action')}</th><th>{t('dashboard.cost.table.entity')}</th><th>{t('dashboard.cost.table.reason')}</th>
                </tr></thead>
                <tbody>{summary.audit_events.map((event) => <tr key={event.audit_event_id}>
                  <td>{formatUtcDateTime(event.created_at, locale)}</td>
                  <td>{event.action}</td>
                  <td className="dashboard-cost-cell-wrap">{event.entity_type}<br />{event.entity_id}</td>
                  <td className="dashboard-cost-cell-wrap">{event.reason}</td>
                </tr>)}</tbody>
              </table>
            </div>
          )
        )}
      </section>
    </div>
  )
}
