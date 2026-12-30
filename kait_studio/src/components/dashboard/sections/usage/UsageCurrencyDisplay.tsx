import { useTranslation } from '../../../../locales'
import type { DashboardCostFxRate } from '../../services/dashboardApi'
import {
  buildUsageCostDisplay,
  canConvertUsdToKrw,
  formatKrwCost,
  resolveUsageFxPresentationStatus,
  type UsageCurrencyState,
} from './usageCurrency'

interface UsageCostValueProps {
  valueUsd: number | null | undefined
  currency: UsageCurrencyState
  fallback: string
  serverUsdDisplay?: string | null
}

const FX_BADGE_CLASS = {
  available: 'kait-status-badge kait-status-badge--success',
  loading: 'kait-status-badge kait-status-badge--info',
  missing: 'kait-status-badge kait-status-badge--warning',
  stale: 'kait-status-badge kait-status-badge--warning',
  invalid: 'kait-status-badge kait-status-badge--warning',
  error: 'kait-status-badge kait-status-badge--warning',
} as const

export function UsageCostValue({
  valueUsd,
  currency,
  fallback,
  serverUsdDisplay,
}: UsageCostValueProps) {
  const { t, locale } = useTranslation()
  const display = buildUsageCostDisplay(valueUsd, locale, currency, serverUsdDisplay)

  if (!display) return <>{fallback}</>

  const primary = display.primary === 'KRW' && display.krw
    ? t('dashboard.usage.currency.convertedEstimate', { value: display.krw })
    : display.usd
  const secondary = display.primary === 'KRW'
    ? t('dashboard.usage.currency.originalUsd', { value: display.usd })
    : display.krw
      ? t('dashboard.usage.currency.convertedEstimate', { value: display.krw })
      : null

  return (
    <span className="inline-flex flex-col align-middle leading-tight">
      <span>{primary}</span>
      {secondary ? (
        <span className="dashboard-support-copy mt-0.5 text-[10px] font-normal normal-case tracking-normal">
          {secondary}
        </span>
      ) : null}
    </span>
  )
}

interface UsageFxDisclosureProps {
  currency: UsageCurrencyState
}

function fallbackFxValue(value: string | null, fallback: string): string {
  return typeof value === 'string' && value.trim() ? value.trim() : fallback
}

function availableDetail(
  fx: DashboardCostFxRate,
  locale: 'ko' | 'en',
  t: ReturnType<typeof useTranslation>['t']
): string {
  const unknown = t('dashboard.usage.currency.unknown')
  const rate = canConvertUsdToKrw(fx) ? formatKrwCost(fx.rate, locale) : null
  return t('dashboard.usage.currency.detail.available', {
    rate: rate ?? unknown,
    date: fallbackFxValue(fx.effective_date, unknown),
    source: fallbackFxValue(fx.source_name, unknown),
    verification: fallbackFxValue(fx.verification_status, unknown),
  })
}

export function UsageFxDisclosure({ currency }: UsageFxDisclosureProps) {
  const { t, locale } = useTranslation()
  const status = resolveUsageFxPresentationStatus(currency)
  const fx = currency.fx
  const unknown = t('dashboard.usage.currency.unknown')

  let detail: string
  if (status === 'available' && fx) {
    detail = availableDetail(fx, locale, t)
  } else if (status === 'stale' && fx) {
    detail = t('dashboard.usage.currency.detail.stale', {
      date: fallbackFxValue(fx.effective_date, unknown),
      source: fallbackFxValue(fx.source_name, unknown),
    })
  } else {
    detail = t(`dashboard.usage.currency.detail.${status}`)
  }

  return (
    <div className="dashboard-caveat-row" aria-live="polite">
      <span className={FX_BADGE_CLASS[status]}>
        {t(`dashboard.usage.currency.status.${status}`)}
      </span>
      <span className="dashboard-support-copy">{detail}</span>
    </div>
  )
}
