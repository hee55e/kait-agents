import type { Locale } from '../../../../locales'
import type { DashboardCostFxRate } from '../../services/dashboardApi'
import { formatUsdCost } from '../../services/dashboardFormat'

export type UsageCurrencyLoadState = 'loading' | 'ready' | 'error'

export interface UsageCurrencyState {
  fx: DashboardCostFxRate | null
  loadState: UsageCurrencyLoadState
}

export type UsageFxPresentationStatus =
  | 'available'
  | 'loading'
  | 'missing'
  | 'stale'
  | 'invalid'
  | 'error'

export interface UsageCostDisplay {
  usd: string
  krw: string | null
  primary: 'USD' | 'KRW'
}


export function getUtcMonthStart(date: Date = new Date()): string {
  return `${date.toISOString().slice(0, 7)}-01`
}

function normalizedCurrency(value: string): string {
  return value.trim().toUpperCase()
}

export function canConvertUsdToKrw(fx: DashboardCostFxRate | null): fx is DashboardCostFxRate & { rate: number } {
  return Boolean(
    fx &&
      fx.status === 'available' &&
      normalizedCurrency(fx.base_currency) === 'USD' &&
      normalizedCurrency(fx.quote_currency) === 'KRW' &&
      typeof fx.rate === 'number' &&
      Number.isFinite(fx.rate) &&
      fx.rate > 0
  )
}

export function resolveUsageFxPresentationStatus(
  currency: UsageCurrencyState
): UsageFxPresentationStatus {
  if (currency.loadState === 'loading') return 'loading'
  if (currency.loadState === 'error') return 'error'
  if (!currency.fx || currency.fx.status === 'missing') return 'missing'
  if (currency.fx.status === 'stale') return 'stale'
  return canConvertUsdToKrw(currency.fx) ? 'available' : 'invalid'
}

export function formatKrwCost(value: number, locale: Locale): string | null {
  if (!Number.isFinite(value)) return null

  const magnitude = Math.abs(value)
  const maximumFractionDigits = magnitude === 0 || magnitude >= 1 ? 0 : magnitude >= 0.01 ? 2 : 6

  return new Intl.NumberFormat(locale === 'ko' ? 'ko-KR' : 'en-US', {
    style: 'currency',
    currency: 'KRW',
    currencyDisplay: 'narrowSymbol',
    minimumFractionDigits: 0,
    maximumFractionDigits,
  }).format(value)
}

export function buildUsageCostDisplay(
  valueUsd: number | null | undefined,
  locale: Locale,
  currency: UsageCurrencyState,
  serverUsdDisplay?: string | null
): UsageCostDisplay | null {
  const usd = serverUsdDisplay ?? formatUsdCost(valueUsd)
  if (!usd || typeof valueUsd !== 'number' || !Number.isFinite(valueUsd)) return null

  if (currency.loadState !== 'ready' || !canConvertUsdToKrw(currency.fx)) {
    return { usd, krw: null, primary: 'USD' }
  }

  const krw = formatKrwCost(valueUsd * currency.fx.rate, locale)
  if (!krw) return { usd, krw: null, primary: 'USD' }

  return {
    usd,
    krw,
    primary: locale === 'ko' ? 'KRW' : 'USD',
  }
}
