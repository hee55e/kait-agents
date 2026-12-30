import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react'
import {
  dashboardApi,
  type DashboardMetrics,
  type DashboardUsageMetrics,
} from '../services/dashboardApi'
import type { DashboardSectionId } from '../config/dashboardSections'

interface DashboardMetricsContextValue {
  metrics: DashboardMetrics | null
  loading: boolean
  error: string | null
  /**
   * True only when the payload currently held was produced by a request that asked
   * for token-ledger details (or inherited them from one). In summary mode the
   * backend skips the whole ledger block and serializes structural zeros, which are
   * indistinguishable from measured zeros once formatted — consumers of
   * `token_type_breakdown`, `cache_health_30d` or `data_quality` MUST check this
   * before rendering those fields as measurements.
   */
  usageDetailsLoaded: boolean
  refresh: () => Promise<void>
}

const DashboardMetricsContext = createContext<DashboardMetricsContextValue | null>(null)

type DashboardMetricsFetchMode = 'none' | 'summary' | 'detailed'

function toErrorMessage(value: unknown): string {
  if (value instanceof Error && value.message) return value.message
  if (typeof value === 'string') return value
  return 'Failed to load dashboard metrics.'
}

function resolveFetchMode(activeSection: DashboardSectionId): DashboardMetricsFetchMode {
  if (activeSection === 'account') return 'none'
  if (activeSection === 'usage') return 'detailed'
  return 'summary'
}

function mergeSummaryUsage(
  previousUsage: DashboardUsageMetrics,
  nextUsage: DashboardUsageMetrics
): DashboardUsageMetrics {
  return {
    ...nextUsage,
    token_type_breakdown: previousUsage.token_type_breakdown,
    cache_health_30d: previousUsage.cache_health_30d,
    data_quality: previousUsage.data_quality,
  }
}

function mergeDashboardMetricsForMode(
  previous: DashboardMetrics | null,
  next: DashboardMetrics,
  fetchMode: DashboardMetricsFetchMode
): DashboardMetrics {
  if (fetchMode !== 'summary' || !previous?.usage) {
    return next
  }

  return {
    ...next,
    usage: mergeSummaryUsage(previous.usage, next.usage),
  }
}

interface DashboardMetricsProviderProps {
  children: ReactNode
  activeSection: DashboardSectionId
}

export function DashboardMetricsProvider({ children, activeSection }: DashboardMetricsProviderProps) {
  const [metrics, setMetrics] = useState<DashboardMetrics | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [usageDetailsLoaded, setUsageDetailsLoaded] = useState(false)
  const requestIdRef = useRef(0)

  const fetchMode = useMemo<DashboardMetricsFetchMode>(
    () => resolveFetchMode(activeSection),
    [activeSection]
  )

  const refresh = useCallback(async () => {
    if (fetchMode === 'none') {
      setLoading(false)
      setError(null)
      return
    }

    const requestId = requestIdRef.current + 1
    requestIdRef.current = requestId

    try {
      setLoading(true)
      setError(null)
      const nextMetrics = await dashboardApi.getDashboardMetrics({
        includeUsage: true,
        includeUsageDetails: fetchMode === 'detailed',
      })
      if (requestIdRef.current !== requestId) return
      setMetrics((previous) => mergeDashboardMetricsForMode(previous, nextMetrics, fetchMode))
      // A summary response carries the previous detailed blocks forward when one
      // exists, so the flag follows the same rule the merge does instead of being
      // reset by every non-usage section visit.
      setUsageDetailsLoaded((previous) => (fetchMode === 'detailed' ? true : previous))
    } catch (err: unknown) {
      if (requestIdRef.current !== requestId) return
      setError(toErrorMessage(err))
    } finally {
      if (requestIdRef.current === requestId) {
        setLoading(false)
      }
    }
  }, [fetchMode])

  useEffect(() => {
    if (fetchMode === 'none') return
    void refresh()
  }, [fetchMode, refresh])

  const value = useMemo<DashboardMetricsContextValue>(
    () => ({
      metrics,
      loading,
      error,
      usageDetailsLoaded,
      refresh,
    }),
    [metrics, loading, error, usageDetailsLoaded, refresh]
  )

  return <DashboardMetricsContext.Provider value={value}>{children}</DashboardMetricsContext.Provider>
}

export function useDashboardMetrics(): DashboardMetricsContextValue {
  const context = useContext(DashboardMetricsContext)
  if (!context) {
    throw new Error('useDashboardMetrics must be used within DashboardMetricsProvider')
  }
  return context
}
