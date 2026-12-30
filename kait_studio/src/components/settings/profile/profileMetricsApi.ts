import apiClient from '../../../api/client'
import type { ProfileDashboardMetrics } from './profileMetricsTypes'

const PROFILE_METRICS_TIMEOUT_MS = 4_000

export async function fetchProfileDashboardMetrics(): Promise<ProfileDashboardMetrics> {
  const response = await apiClient.get<ProfileDashboardMetrics>('/dashboard/metrics', {
    params: {
      include_usage: true,
      include_usage_details: false,
    },
    timeout: PROFILE_METRICS_TIMEOUT_MS,
  })
  return response.data
}
