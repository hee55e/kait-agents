import apiClient from '../api/client'
import type { TaxonomyTreeResponseDTO } from '../api/client.taxonomy.dto'
import { createCachedResource } from './createCachedResource'

interface AIInstanceCatalogEntry {
  ai_instance_id?: string
  name?: string | null
  profile_image_url?: string | null

  profile_image_urls?: string[] | null
  category?: string | null
  is_favorite?: boolean
  [key: string]: unknown
}

interface AIInstanceCatalogResource {
  instances: AIInstanceCatalogEntry[]
  taxonomy: TaxonomyTreeResponseDTO | null
}

/**
 * The backend endpoint defaults to `limit=100` and slices `all_instances[skip:skip+limit]`
 * with no ORDER BY. A user with more than 100 AIs therefore lost the tail silently
 * (one owner had 109 and 9 were invisible in every AI list).
 *
 * We re-fetch from skip=0 with a doubled limit instead of paging: because the
 * query has no ORDER BY, walking skip offsets could duplicate or skip rows, while
 * a single larger request is a stable read. Growth costs one extra round trip only
 * on the request where the roster outgrew the window.
 */
const AI_INSTANCES_PAGE_SIZE = 100
const AI_INSTANCES_MAX_FETCH = 5_000

async function loadAllAIInstances(): Promise<AIInstanceCatalogEntry[]> {
  let limit = AI_INSTANCES_PAGE_SIZE

  for (;;) {
    const data = await apiClient.listAIInstances(0, limit)
    const instances = Array.isArray(data) ? (data as AIInstanceCatalogEntry[]) : []

    // A short page means the roster fits inside this window: this is the whole set.
    if (instances.length < limit || limit >= AI_INSTANCES_MAX_FETCH) return instances

    limit = Math.min(limit * 2, AI_INSTANCES_MAX_FETCH)
  }
}

const aiInstancesResource = createCachedResource<AIInstanceCatalogEntry[]>({
  name: 'ai-instances',
  ttlMs: 30_000,
  load: loadAllAIInstances,
})

const aiCatalogResource = createCachedResource<AIInstanceCatalogResource>({
  name: 'ai-instance-catalog',
  ttlMs: 30_000,
  load: async () => {
    const [instances, taxonomy] = await Promise.all([
      aiInstancesResource.load(),
      apiClient.getAIInstanceCategoryTree().catch(() => null),
    ])

    return {
      instances,
      taxonomy: taxonomy && typeof taxonomy === 'object' ? taxonomy : null,
    }
  },
})

export function loadAIInstancesCached(options?: { force?: boolean; ttlMs?: number }): Promise<AIInstanceCatalogEntry[]> {
  return aiInstancesResource.load(options)
}

export function loadAIInstanceCatalogCached(options?: { force?: boolean; ttlMs?: number }): Promise<AIInstanceCatalogResource> {
  return aiCatalogResource.load(options)
}

export function prefetchAIInstancesCached(options?: { force?: boolean; ttlMs?: number }): void {
  aiInstancesResource.prefetch(options)
}

export function prefetchAIInstanceCatalogCached(options?: { force?: boolean; ttlMs?: number }): void {
  aiCatalogResource.prefetch(options)
}

export function invalidateAICatalogResourceCaches(): void {
  aiInstancesResource.invalidate()
  aiCatalogResource.invalidate()
}
