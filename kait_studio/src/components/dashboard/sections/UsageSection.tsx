import { useCallback, useEffect, useRef, useState } from 'react'
import { Activity, ChartNoAxesCombined, LayoutDashboard, RefreshCw } from 'lucide-react'
import { useDashboardMetrics } from '../context/DashboardMetricsContext'
import { useTranslation } from '../../../locales'
import { dashboardApi } from '../services/dashboardApi'
import UsageAnalysis from './usage/UsageAnalysis'
import { UsageFxDisclosure } from './usage/UsageCurrencyDisplay'
import { getUtcMonthStart, type UsageCurrencyState } from './usage/usageCurrency'
import UsageOverview, { type UsageAnalysisTab } from './usage/UsageOverview'
import UsageTabList, { type UsageTabItem } from './usage/UsageTabList'
import CacheMonitor from './usage/CacheMonitor'

type UsageView = 'overview' | 'analysis' | 'cache'

export default function UsageSection() {
  const { t } = useTranslation()
  const { metrics, loading, error, usageDetailsLoaded, refresh } = useDashboardMetrics()
  const [activeView, setActiveView] = useState<UsageView>('overview')
  const [analysisTab, setAnalysisTab] = useState<UsageAnalysisTab>('models')
  const [currency, setCurrency] = useState<UsageCurrencyState>({ fx: null, loadState: 'loading' })
  const fxRequestIdRef = useRef(0)
  const usage = metrics?.usage ?? null

  const loadFx = useCallback(async () => {
    const requestId = fxRequestIdRef.current + 1
    fxRequestIdRef.current = requestId
    setCurrency({ fx: null, loadState: 'loading' })

    try {
      const response = await dashboardApi.getMonthlyCostControl(getUtcMonthStart())
      if (fxRequestIdRef.current !== requestId) return
      setCurrency({ fx: response.fx, loadState: 'ready' })
    } catch {
      if (fxRequestIdRef.current !== requestId) return
      setCurrency({ fx: null, loadState: 'error' })
    }
  }, [])

  useEffect(() => {
    void loadFx()
    return () => {
      fxRequestIdRef.current += 1
    }
  }, [loadFx])

  const refreshUsage = useCallback(async () => {
    await Promise.allSettled([refresh(), loadFx()])
  }, [loadFx, refresh])

  const viewTabs: readonly UsageTabItem[] = [
    {
      id: 'overview',
      label: t('dashboard.usage.navigation.overview'),
      icon: <LayoutDashboard size={14} aria-hidden />,
    },
    {
      id: 'analysis',
      label: t('dashboard.usage.navigation.analysis'),
      icon: <ChartNoAxesCombined size={14} aria-hidden />,
    },
    { id: 'cache', label: t('dashboard.usage.navigation.cache'), icon: <Activity size={14} aria-hidden /> },
  ]

  const openAnalysis = (tab: UsageAnalysisTab) => {
    setAnalysisTab(tab)
    setActiveView('analysis')
  }

  const missingUsage = !usage && (
    <section className="dashboard-feature-card dashboard-col-12">
      <p className="dashboard-eyebrow">{t('dashboard.usage.title')}</p>
      {error ? (
        <>
          <h2 className="text-base font-semibold text-ide-text">{t('dashboard.usage.state.errorTitle')}</h2>
          <p className="dashboard-support-copy mt-2 text-status-warning">{error}</p>
          <button
            type="button"
            className="btn-secondary mt-3"
            onClick={() => void refreshUsage()}
            disabled={loading || currency.loadState === 'loading'}
          >
            {t('dashboard.usage.state.errorRetry')}
          </button>
        </>
      ) : (
        <>
          <h2 className="text-base font-semibold text-ide-text">{t('dashboard.usage.state.loadingTitle')}</h2>
          <p className="dashboard-support-copy mt-2">{t('dashboard.usage.state.loadingDetail')}</p>
          <RefreshCw size={14} className="mt-3 animate-spin text-ide-text-muted" />
        </>
      )}
    </section>
  )

  return (
    <div className="dashboard-usage-section">
      <section className="dashboard-feature-card dashboard-usage-section__toolbar">
        {activeView !== 'cache' && <div className="dashboard-usage-section__header">
          <div>
            <p className="dashboard-eyebrow">{t('dashboard.usage.title')}</p>
            <h2 className="text-base font-semibold text-ide-text">{t('dashboard.usage.headline')}</h2>
            <p className="dashboard-support-copy">{t('dashboard.usage.description')}</p>
          </div>
          <div className="dashboard-usage-section__header-actions">
            <span className="dashboard-legend-item">
              <span className="dashboard-legend-dot dashboard-legend-dot--live" />
              {t('dashboard.usage.legend.live')}
            </span>
            <button
              type="button"
              className="btn-icon"
              title={t('dashboard.usage.refreshTitle')}
              aria-label={t('dashboard.usage.refreshTitle')}
              onClick={() => void refreshUsage()}
              disabled={loading || currency.loadState === 'loading'}
            >
              <RefreshCw
                size={14}
                className={loading || currency.loadState === 'loading' ? 'animate-spin' : ''}
              />
            </button>
          </div>
        </div>}
        {usage && activeView !== 'cache' && <UsageFxDisclosure currency={currency} />}
        <UsageTabList
          tabs={viewTabs}
          activeTab={activeView}
          label={t('dashboard.usage.navigation.label')}
          idPrefix="usage-view"
          onChange={(tabId) => setActiveView(tabId as UsageView)}
        />
      </section>

      <div
        id="usage-view-panel-overview"
        role="tabpanel"
        aria-labelledby="usage-view-tab-overview"
        className="dashboard-usage-section__view"
        hidden={activeView !== 'overview'}
      >
        {usage ? <UsageOverview
          usage={usage}
          usageDetailsLoaded={usageDetailsLoaded}
          currency={currency}
          onOpenAnalysis={openAnalysis}
        /> : activeView === 'overview' && missingUsage}
      </div>

      <div
        id="usage-view-panel-analysis"
        role="tabpanel"
        aria-labelledby="usage-view-tab-analysis"
        className="dashboard-usage-section__view"
        hidden={activeView !== 'analysis'}
      >
        {usage ? <UsageAnalysis
          usage={usage}
          usageDetailsLoaded={usageDetailsLoaded}
          currency={currency}
          activeTab={analysisTab}
          onTabChange={setAnalysisTab}
        /> : activeView === 'analysis' && missingUsage}
      </div>

      <div id="usage-view-panel-cache" role="tabpanel" aria-labelledby="usage-view-tab-cache"
        className="dashboard-usage-section__view" hidden={activeView !== 'cache'}>
        {activeView === 'cache' && <CacheMonitor />}
      </div>
      {usage && activeView !== 'cache' && error && <p className="dashboard-support-copy text-status-warning">{error}</p>}
    </div>
  )
}
