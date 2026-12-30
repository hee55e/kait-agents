import { Loader2, RefreshCw, ShieldCheck } from 'lucide-react'
import { useDashboardMetrics } from '../context/DashboardMetricsContext'
import { useTranslation } from '../../../locales'

export default function SecurityOverviewCard() {
  const { t } = useTranslation()
  const { metrics, loading, error, refresh } = useDashboardMetrics()

  return (
    <section className="dashboard-feature-card dashboard-feature-card--dense">
      <header className="mb-3 flex items-center justify-between">
        <div className="flex items-center gap-2">
          <ShieldCheck size={16} className="text-ide-accent" />
          <h2 className="text-sm font-semibold text-ide-text">{t('dashboard.securityOverview.title')}</h2>
        </div>
        <button
          type="button"
          className="btn-icon"
          title={t('dashboard.securityOverview.refreshTitle')}
          onClick={refresh}
          disabled={loading}
        >
          {loading ? <Loader2 size={14} className="animate-spin" /> : <RefreshCw size={14} />}
        </button>
      </header>

      <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-5">
        <article className="dashboard-kpi-tile">
          <p className="dashboard-kpi-label">{t('dashboard.securityOverview.cards.apiKeys')}</p>
          <p className="dashboard-kpi-value">{metrics?.resources.api_keys_total ?? 0}</p>
        </article>
        <article className="dashboard-kpi-tile">
          <p className="dashboard-kpi-label">{t('dashboard.securityOverview.cards.activeKeys')}</p>
          <p className="dashboard-kpi-value">{metrics?.resources.api_keys_active ?? 0}</p>
        </article>
        <article className="dashboard-kpi-tile">
          <p className="dashboard-kpi-label">{t('dashboard.securityOverview.cards.keyUsage')}</p>
          <p className="dashboard-kpi-value">{metrics?.resources.api_key_total_usage ?? 0}</p>
        </article>
        <article className="dashboard-kpi-tile">
          <p className="dashboard-kpi-label">{t('dashboard.securityOverview.cards.secretEnv')}</p>
          <p className="dashboard-kpi-value">{metrics?.resources.env_secrets_total ?? 0}</p>
        </article>
        <article className="dashboard-kpi-tile">
          <p className="dashboard-kpi-label">{t('dashboard.securityOverview.cards.plainEnv')}</p>
          <p className="dashboard-kpi-value">{metrics?.resources.env_plain_total ?? 0}</p>
        </article>
      </div>

      {error && <p className="mt-3 text-xs text-status-error">{error}</p>}
    </section>
  )
}
