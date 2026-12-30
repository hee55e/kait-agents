// Shared dashboard number/date formatters.
// Extracted from UsageSection so the usage/cost cards agree on formatting.

export function formatCompactNumber(value: number): string {
  if (!Number.isFinite(value)) return '0'
  return new Intl.NumberFormat(undefined, {
    notation: 'compact',
    maximumFractionDigits: 1,
  }).format(value)
}

export function formatWholeNumber(value: number): string {
  if (!Number.isFinite(value)) return '0'
  return Math.trunc(value).toLocaleString()
}

export function formatDecimal(value: number): string {
  if (!Number.isFinite(value)) return '0'
  return value.toFixed(value >= 10 ? 1 : 2)
}

export function formatPercent(value: number): string {
  if (!Number.isFinite(value)) return '0%'
  return `${(value * 100).toFixed(1)}%`
}

export function formatDateTime(value?: string | null): string {
  if (!value) return '-'
  const parsed = new Date(value)
  if (Number.isNaN(parsed.getTime())) return value
  return parsed.toLocaleString()
}

export function formatTime(value?: string | null): string {
  if (!value) return '-'
  const parsed = new Date(value)
  if (Number.isNaN(parsed.getTime())) return value
  return parsed.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
}

// Bucket keys are UTC boundaries produced by the server (the panels say so), so the
// labels are formatted in UTC too. Rendering them in the viewer's zone shifted every
// label — a viewer at UTC-5 saw each UTC day labelled with the previous calendar day,
// and each hourly bucket labelled with a different hour than the one it aggregates.
export function formatBucketLabel(bucketStart: string, mode: 'hourly' | 'daily'): string {
  const parsed = new Date(bucketStart)
  if (Number.isNaN(parsed.getTime())) return bucketStart
  if (mode === 'hourly') {
    return parsed.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', timeZone: 'UTC' })
  }
  return parsed.toLocaleDateString([], { month: 'short', day: 'numeric', timeZone: 'UTC' })
}

/** Format a `YYYY-MM-DD` UTC bucket date without letting the local zone shift it. */
export function formatUtcDayLabel(isoDate: string): string {
  const parsed = new Date(`${isoDate}T00:00:00Z`)
  if (Number.isNaN(parsed.getTime())) return isoDate
  return parsed.toLocaleDateString([], { month: 'short', day: 'numeric', timeZone: 'UTC' })
}

// USD cost formatting for token-ledger billing payloads.
// `null` means "not priced" and must never collapse to $0 — callers render a
// placeholder plus an explanatory badge instead (rate card may not cover the model).
export function formatUsdCost(value: number | null | undefined): string | null {
  if (typeof value !== 'number' || !Number.isFinite(value)) return null
  if (value === 0) return '$0'
  if (value < 0.0001) return `$${value.toFixed(6)}`
  if (value < 1) return `$${value.toFixed(4)}`
  return `$${value.toFixed(2)}`
}
