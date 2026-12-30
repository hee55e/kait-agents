import { useMemo } from 'react'
import { Activity, Loader2, RefreshCw } from 'lucide-react'
import { useDashboardMetrics } from '../context/DashboardMetricsContext'
import { buildCalendarHeatmap, type CalendarCell } from './activityTimeline/calendarHeatmap'
import { useTranslation, type TranslationKey } from '../../../locales'

const WEEKDAY_LABEL_KEYS: readonly TranslationKey[] = [
  'dashboard.activityTimeline.weekdays.mon',
  'dashboard.activityTimeline.weekdays.tue',
  'dashboard.activityTimeline.weekdays.wed',
  'dashboard.activityTimeline.weekdays.thu',
  'dashboard.activityTimeline.weekdays.fri',
  'dashboard.activityTimeline.weekdays.sat',
  'dashboard.activityTimeline.weekdays.sun',
]
const LEVEL_CLASS: readonly string[] = [
  'dashboard-heatmap-cell--0',
  'dashboard-heatmap-cell--1',
  'dashboard-heatmap-cell--2',
  'dashboard-heatmap-cell--3',
  'dashboard-heatmap-cell--4',
] as const

function formatPercent(value: number): string {
  return `${Math.round(value * 100)}%`
}

function formatDisplayDay(isoDate: string): string {
  const parts = isoDate.split('-')
  if (parts.length !== 3) return isoDate
  return `${parts[1]}/${parts[2]}`
}

type Translator = (key: TranslationKey, params?: Record<string, string | number>) => string

function renderHeatmapCell(cell: CalendarCell | null, key: string, t: Translator) {
  if (!cell) {
    return <div key={key} className="dashboard-heatmap-cell dashboard-heatmap-cell--empty" aria-hidden />
  }

  return (
    <div
      key={key}
      className={`dashboard-heatmap-cell ${LEVEL_CLASS[cell.level]}`}
      title={t('dashboard.activityTimeline.messagesOnDate', { date: cell.date, count: cell.value })}
      aria-label={t('dashboard.activityTimeline.messagesOnDateAria', { date: cell.date, count: cell.value })}
    >
      <span>{cell.dayOfMonth}</span>
    </div>
  )
}

export default function ActivityTimelineCard() {
  const { t } = useTranslation()
  const { metrics, loading, error, refresh } = useDashboardMetrics()

  const points = metrics?.activity.daily_messages_14d ?? []
  const heatmap = useMemo(() => buildCalendarHeatmap(points), [points])

  const topAi = metrics?.activity.top_ai
  const daysTogether = metrics?.journey.days_since_signup ?? 0

  return (
    <section className="dashboard-feature-card dashboard-col-7">
      <header className="dashboard-timeline__header">
        <div className="flex items-center gap-2">
          <Activity size={14} className="text-ide-accent" />
          <h2 className="text-sm font-semibold text-ide-text">{t('dashboard.activityTimeline.title')}</h2>
        </div>
        <button
          type="button"
          className="btn-icon"
          title={t('dashboard.activityTimeline.refreshTitle')}
          onClick={refresh}
          disabled={loading}
        >
          {loading ? <Loader2 size={13} className="animate-spin" /> : <RefreshCw size={13} />}
        </button>
      </header>

      <div className="dashboard-timeline__body">
        <div className="dashboard-timeline__heatmap">
          <div className="dashboard-heatmap-weekdays">
            {WEEKDAY_LABEL_KEYS.map((labelKey) => (
              <span key={labelKey}>{t(labelKey)}</span>
            ))}
          </div>

          <div className="dashboard-heatmap-grid mt-1.5">
            {heatmap.weeks.length > 0 ? (
              heatmap.weeks.flatMap((week, weekIndex) =>
                week.map((cell, dayIndex) => renderHeatmapCell(cell, `week-${weekIndex}-day-${dayIndex}`, t))
              )
            ) : (
              <p className="col-span-7 text-xs text-ide-muted">{t('dashboard.activityTimeline.emptySeries')}</p>
            )}
          </div>

          <div className="mt-2 flex items-center justify-between text-[10px]">
            <div className="flex items-center gap-1.5 text-ide-muted">
              <span>{t('dashboard.activityTimeline.legend.less')}</span>
              <div className="dashboard-heatmap-legend">
                {[0, 1, 2, 3, 4].map((level) => (
                  <span key={level} className={`dashboard-heatmap-cell dashboard-heatmap-cell--legend ${LEVEL_CLASS[level]}`} />
                ))}
              </div>
              <span>{t('dashboard.activityTimeline.legend.more')}</span>
            </div>
            <span className="text-ide-muted">
              {t('dashboard.activityTimeline.legend.summary', {
                total: heatmap.totalValue.toLocaleString(),
                activeDays: heatmap.activeDays,
              })}
            </span>
          </div>
          {/* The bucket keys are UTC dates from the server; without saying so, a
              KST viewer reads 9 hours of each day on the previous cell. */}
          <p className="dashboard-support-copy mt-2">{t('dashboard.activityTimeline.utcNote')}</p>
        </div>

        <div className="dashboard-timeline__stats">
          <div className="dashboard-timeline__stat">
            <span className="dashboard-timeline__stat-label">{t('dashboard.activityTimeline.cards.daysTogether')}</span>
            <span className="dashboard-timeline__stat-value">{daysTogether}</span>
          </div>
          <div className="dashboard-timeline__stat">
            <span className="dashboard-timeline__stat-label">
              {t('dashboard.activityTimeline.cards.currentStreak')}
            </span>
            {/* The series is a 14-day window, so a streak that reaches its edge is a
                lower bound — printing a bare "14" asserted a break that was never
                measured. */}
            <span className="dashboard-timeline__stat-value">
              {heatmap.currentStreakAtWindowEdge
                ? t('dashboard.activityTimeline.cards.currentStreakAtLeast', { count: heatmap.currentStreak })
                : heatmap.currentStreak}
            </span>
          </div>
          <div className="dashboard-timeline__stat">
            <span className="dashboard-timeline__stat-label">{t('dashboard.activityTimeline.cards.topDay')}</span>
            <span className="dashboard-timeline__stat-value">
              {heatmap.bestDay ? formatDisplayDay(heatmap.bestDay.date) : '—'}
            </span>
          </div>
          <div className="dashboard-timeline__stat">
            <span className="dashboard-timeline__stat-label">{t('dashboard.activityTimeline.cards.topAi30d')}</span>
            <span className="dashboard-timeline__stat-value text-sm">{topAi?.name || '—'}</span>
            {topAi && (
              <span className="text-[10px] text-ide-muted">
                {t('dashboard.activityTimeline.topAiMeta', {
                  messageCount: topAi.message_count,
                  shareRatio: formatPercent(topAi.share_ratio),
                })}
              </span>
            )}
          </div>
        </div>
      </div>

      {error && <p className="mt-2 text-xs text-status-error">{error}</p>}
    </section>
  )
}
