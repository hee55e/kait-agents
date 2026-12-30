import apiClient from '../api/client'
import type { GroupedFilters } from '../api/aiCore.contract'
import { createCachedResource } from './createCachedResource'

const groupedFilterResource = createCachedResource<GroupedFilters>({
  name: 'grouped-filters',
  ttlMs: 30_000,
  load: async () => {
    const data = await apiClient.listGroupedFilters()
    return (data && typeof data === 'object' ? data : {}) as GroupedFilters
  },
})

export function loadGroupedFiltersCached(options?: { force?: boolean; ttlMs?: number }): Promise<GroupedFilters> {
  return groupedFilterResource.load(options)
}

export function prefetchGroupedFiltersCached(options?: { force?: boolean; ttlMs?: number }): void {
  groupedFilterResource.prefetch(options)
}