import type { UseTranslationReturn } from '../../../locales'
import type {
  ProfileActivityDay,
  ProfileDashboardMetrics,
  ProfileInsightItem,
  ProfileMetricsProjection,
  ProfileMetricDailyPoint,
  ProfileSummaryItem,
  ProfileTopAIMetric,
} from './profileMetricsTypes'

function compactNumber(value: number): string {
  if (!Number.isFinite(value)) return '0'
  return new Intl.NumberFormat(undefined, {
    notation: Math.abs(value) >= 10_000 ? 'compact' : 'standard',
    maximumFractionDigits: Math.abs(value) >= 10_000 ? 1 : 0,
  }).format(value)
}

function formatDuration(ms: number | null | undefined, t: UseTranslationReturn['t']): string {
  if (!ms || !Number.isFinite(ms) || ms <= 0) return t('userSettings.profile.metrics.notEnoughData')
  if (ms < 1000) return t('userSettings.profile.metrics.durationMs', { value: Math.round(ms) })
  if (ms < 60_000) return t('userSettings.profile.metrics.durationSeconds', { value: Math.round(ms / 1000) })
  return t('userSettings.profile.metrics.durationMinutes', { value: Math.round(ms / 60_000) })
}

function formatSignedDays(days: number | null | undefined, t: UseTranslationReturn['t']): string {
  if (typeof days !== 'number' || !Number.isFinite(days) || days < 0) {
    return t('userSettings.profile.metrics.notEnoughData')
  }
  if (days === 0) return t('userSettings.profile.metrics.today')
  return t('userSettings.profile.metrics.days', { value: Math.floor(days) })
}

function getIsoDate(value: string): string {
  const normalized = value.trim()
  if (!normalized) return ''
  return normalized.includes('T') ? normalized.slice(0, 10) : normalized
}

/**
 * Pick the longest real daily series the payload actually carries.
 *
 * `activity.daily_messages_14d` is only 14 points, so the heatmap could never show
 * more than two weeks. `usage.activity_by_client_30d.daily_turns` is a real 30-day
 * series that stays populated even when token details are off (the token buckets
 * come back all-zero unless the Usage tab requests details). Prefer the 30-day
 * series and fall back to the 14-day one only when it is absent.
 */
function buildActivitySeries(metrics: ProfileDashboardMetrics): { points: ProfileMetricDailyPoint[]; unit: 'turns' | 'messages' } {
  const dailyTurns = metrics.usage?.activity_by_client_30d?.daily_turns
  if (dailyTurns?.length) {
    return {
      unit: 'turns',
      points: dailyTurns.map((point) => ({
        date: point.date,
        value: (point.buckets || []).reduce((sum, bucket) => sum + (bucket.value || 0), 0),
      })),
    }
  }
  return { unit: 'messages', points: metrics.activity.daily_messages_14d || [] }
}

function buildActivityDays(
  points: ProfileMetricDailyPoint[],
  unit: 'turns' | 'messages',
  t: UseTranslationReturn['t']
): ProfileActivityDay[] {
  // Sum by date so a series split into client buckets collapses to one value per
  // day, and render the dates the series actually names.
  const byDate = new Map<string, number>()
  for (const point of points) {
    const dateKey = getIsoDate(point.date)
    if (!dateKey) continue
    byDate.set(dateKey, (byDate.get(dateKey) || 0) + Math.max(0, point.value || 0))
  }
  const dates = Array.from(byDate.keys()).sort()
  const maxValue = Math.max(0, ...dates.map((dateKey) => byDate.get(dateKey) || 0))
  const labelKey = unit === 'turns'
    ? 'userSettings.profile.activity.dayLabelTurns'
    : 'userSettings.profile.activity.dayLabel'

  return dates.map((dateKey) => {
    const value = byDate.get(dateKey) || 0
    const ratio = maxValue > 0 ? value / maxValue : 0
    const level = value <= 0 ? 0 : ratio > 0.75 ? 4 : ratio > 0.5 ? 3 : ratio > 0.25 ? 2 : 1
    return {
      key: dateKey,
      date: dateKey,
      label: t(labelKey, { date: dateKey, count: value }),
      value,
      level: level as ProfileActivityDay['level'],
    }
  })
}

function sortTopAis(metrics: ProfileDashboardMetrics): ProfileTopAIMetric[] {
  const source = metrics.activity.top_ais?.length
    ? metrics.activity.top_ais
    : metrics.activity.top_ai
      ? [metrics.activity.top_ai]
      : []

  return [...source]
    .filter((item) => item && item.name)
    .sort((a, b) => (b.message_count - a.message_count) || (b.session_count - a.session_count))
    .slice(0, 4)
}

function buildSummaryItems(metrics: ProfileDashboardMetrics, t: UseTranslationReturn['t']): ProfileSummaryItem[] {
  const usageTotals = metrics.usage?.totals
  // Input + output only, read from the server window total.
  // Adding cached_tokens double-counts: providers meter caching differently and
  // Anthropic reports cache reads as an ADDITIVE bucket alongside input, which is
  // exactly the stacking the usage chart carries a caveat against. Adding
  // reasoning_tokens double-counts again, since reasoning is billed within output.
  // The old sum of all four reported ~20.7B tokens against 11.65B actually metered.
  const windowTotals = metrics.usage?.token_type_breakdown.totals_30d
  const totalTokens = windowTotals ? windowTotals.input_tokens + windowTotals.output_tokens : 0

  return [
    {
      key: 'turns30d',
      label: t('userSettings.profile.summary.turns30d'),
      value: compactNumber(usageTotals?.turns_30d ?? metrics.activity.messages_30d),
      sublabel: t('userSettings.profile.summary.last30d'),
    },
    {
      key: 'sessions30d',
      label: t('userSettings.profile.summary.sessions30d'),
      value: compactNumber(usageTotals?.threads_30d ?? metrics.activity.sessions_30d),
      sublabel: t('userSettings.profile.summary.last30d'),
    },
    {
      key: 'activeDays',
      label: t('userSettings.profile.summary.activeDays'),
      value: compactNumber(metrics.activity.active_days_30d),
      sublabel: t('userSettings.profile.summary.last30d'),
    },
    {
      key: 'tokens30d',
      label: t('userSettings.profile.summary.tokens30d'),
      value: compactNumber(totalTokens),
      sublabel: t('userSettings.profile.summary.usageLedger'),
    },
    {
      key: 'journey',
      label: t('userSettings.profile.summary.journey'),
      value: formatSignedDays(metrics.journey.days_since_signup, t),
      sublabel: t('userSettings.profile.summary.sinceSignup'),
    },
  ]
}

function buildInsights(metrics: ProfileDashboardMetrics, t: UseTranslationReturn['t']): ProfileInsightItem[] {
  const avgTurns = metrics.usage?.totals.avg_turns_per_day_30d ?? 0

  // No "frequent AI" row here. `ProfileAIPatterns` already lists the same AIs with the
  // same message/session counts beside this column, so the row printed the top AI
  // twice on one screen. Insights stay on what the AI list does not carry.
  return [
    {
      key: 'pace',
      label: t('userSettings.profile.insights.workPace'),
      value: avgTurns > 0
        ? t('userSettings.profile.insights.turnsPerDay', { value: Math.round(avgTurns * 10) / 10 })
        : t('userSettings.profile.metrics.notEnoughData'),
      sublabel: t('userSettings.profile.insights.workPaceHint'),
    },
    {
      key: 'responseTime',
      label: t('userSettings.profile.insights.responseRhythm'),
      value: formatDuration(metrics.activity.avg_processing_time_ms_30d, t),
      // A mean is unreadable without its sample size — state how many rows produced it.
      sublabel: (metrics.activity.processing_time_sample_rows_30d ?? 0) > 0
        ? t('userSettings.profile.insights.responseRhythmSample', {
            rows: (metrics.activity.processing_time_sample_rows_30d ?? 0).toLocaleString(),
          })
        : t('userSettings.profile.insights.responseRhythmHint'),
    },
  ]
}

export function buildProfileMetricsProjection(
  metrics: ProfileDashboardMetrics | null,
  t: UseTranslationReturn['t']
): ProfileMetricsProjection | null {
  if (!metrics) return null
  const topAis = sortTopAis(metrics)
  const activity = buildActivitySeries(metrics)
  return {
    summaryItems: buildSummaryItems(metrics, t),
    activityDays: buildActivityDays(activity.points, activity.unit, t),
    insights: buildInsights(metrics, t),
    topAis,
  }
}
