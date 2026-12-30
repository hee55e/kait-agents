import { createCachedResource } from '../../../resources/createCachedResource'
import {
  dashboardApi,
  type DashboardAIInstance,
  type DashboardProcessorUnit,
} from '../services/dashboardApi'

export interface DashboardAIInventoryResource {
  aiInstances: DashboardAIInstance[]
  processors: DashboardProcessorUnit[]
}

const dashboardAIInventoryResource = createCachedResource<DashboardAIInventoryResource>({
  ttlMs: 30_000,
  load: async () => {
    const [aiInstances, processors] = await Promise.all([
      dashboardApi.listAiInstances(0, 300),
      dashboardApi.listProcessors(0, 300),
    ])

    return {
      aiInstances: Array.isArray(aiInstances) ? aiInstances : [],
      processors: Array.isArray(processors) ? processors : [],
    }
  },
})

const dashboardAIInstancesResource = createCachedResource<DashboardAIInstance[]>({
  ttlMs: 30_000,
  load: async () => {
    const aiInstances = await dashboardApi.listAiInstances(0, 300)
    return Array.isArray(aiInstances) ? aiInstances : []
  },
})

export function loadDashboardAIInventoryCached(options?: { force?: boolean; ttlMs?: number }): Promise<DashboardAIInventoryResource> {
  return dashboardAIInventoryResource.load(options)
}

export function loadDashboardAIInstancesCached(options?: { force?: boolean; ttlMs?: number }): Promise<DashboardAIInstance[]> {
  return dashboardAIInstancesResource.load(options)
}

export function prefetchDashboardAIInventoryCached(options?: { force?: boolean; ttlMs?: number }): void {
  dashboardAIInventoryResource.prefetch(options)
}

export function invalidateDashboardAIInventoryCache(): void {
  dashboardAIInventoryResource.invalidate()
  dashboardAIInstancesResource.invalidate()
}
