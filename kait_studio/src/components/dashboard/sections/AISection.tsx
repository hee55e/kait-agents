import { useCallback } from 'react'
import AIAccessTokensCard from '../cards/AIAccessTokensCard'
import AIMetricsCard from '../cards/AIMetricsCard'
import AIInventoryCard from '../cards/AIInventoryCard'
import ProcessorDistributionCard from '../cards/ProcessorDistributionCard'
import { useDashboardMetrics } from '../context/DashboardMetricsContext'
import { useAIInventory } from '../hooks/useAIInventory'

export default function AISection() {
  const {
    aiInstances,
    processors,
    loading,
    error,
    refresh,
  } = useAIInventory()
  const {
    metrics,
    loading: metricsLoading,
    error: metricsError,
    refresh: refreshMetrics,
  } = useDashboardMetrics()

  const refreshAll = useCallback(async () => {
    await Promise.allSettled([refresh(), refreshMetrics()])
  }, [refresh, refreshMetrics])

  return (
    <div className="dashboard-bento-grid">
      <div className="dashboard-col-12">
        <AIMetricsCard
          aiInstances={aiInstances}
          processors={processors}
          metrics={metrics}
          loading={loading}
          metricsLoading={metricsLoading}
          error={error}
          metricsError={metricsError}
          onRefresh={refreshAll}
        />
      </div>
      <div className="dashboard-col-9">
        <AIInventoryCard
          aiInstances={aiInstances}
          loading={loading}
          onRefresh={refreshAll}
        />
      </div>
      <div className="dashboard-col-3">
        <ProcessorDistributionCard processors={processors} />
      </div>
      <div className="dashboard-col-12">
        <AIAccessTokensCard
          aiInstances={aiInstances}
          loadingAI={loading}
          onRefreshInventory={refreshAll}
        />
      </div>
    </div>
  )
}
