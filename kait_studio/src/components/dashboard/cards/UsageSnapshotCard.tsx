import { useMemo } from 'react'
import { Activity, Bot, Layers3, Loader2, MessagesSquare, RefreshCw } from 'lucide-react'
import { useDashboardMetrics } from '../context/DashboardMetricsContext'
import { useTranslation, type TranslationKey } from '../../../locales'
import type { LucideIcon } from 'lucide-react'

interface SnapshotTile {
  key: string
  icon: LucideIcon
  labelKey: TranslationKey
  value: number
}

export default function UsageSnapshotCard() {
  const { t } = useTranslation()
  const { metrics, loading, error, refresh } = useDashboardMetrics()

  const tiles = useMemo<SnapshotTile[]>(
    () => [
      {
        key: 'aiInstances',
        icon: Bot,
        labelKey: 'dashboard.usageSnapshot.cards.aiInstances',
        value: metrics?.resources.ai_instances_total ?? 0,
      },
      {
        key: 'processors',
        icon: Layers3,
        labelKey: 'dashboard.usageSnapshot.cards.processors',
        value: metrics?.resources.processors_total ?? 0,
      },
      {
        key: 'turns30d',
        icon: MessagesSquare,
        labelKey: 'dashboard.usageSnapshot.cards.turns30d',
        value: metrics?.usage.totals.turns_30d ?? 0,
      },
      {
        key: 'threads30d',
        icon: Activity,
        labelKey: 'dashboard.usageSnapshot.cards.threads30d',
        value: metrics?.usage.totals.threads_30d ?? 0,
      },
    ],
    [metrics]
  )

  return (
    <section className="dashboard-feature-card dashboard-col-7">
      <header className="dashboard-usage-card__header">
        <h2 className="text-sm font-semibold text-ide-text">{t('dashboard.usageSnapshot.title')}</h2>
        <button
          type="button"
          className="btn-icon"
          title={t('dashboard.usageSnapshot.refreshTitle')}
          onClick={refresh}
          disabled={loading}
        >
          {loading ? <Loader2 size={13} className="animate-spin" /> : <RefreshCw size={13} />}
        </button>
      </header>

      <div className="dashboard-usage-card__grid">
        {tiles.map((item) => {
          const Icon = item.icon
          return (
            <article key={item.key} className="dashboard-kpi-tile">
              <div className="dashboard-kpi-head">
                <Icon size={13} className="dashboard-kpi-icon" />
                <span className="dashboard-kpi-label">{t(item.labelKey)}</span>
              </div>
              <p className="dashboard-kpi-value">
                {loading && item.value === 0 ? '···' : item.value.toLocaleString()}
              </p>
            </article>
          )
        })}
      </div>

      {error && (
        <p className="mt-2 text-xs text-status-warning">{error}</p>
      )}
    </section>
  )
}
