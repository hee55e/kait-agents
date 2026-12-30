import type { UTCPToolCategoryTreeNode } from '../api/client'
import { apiClient } from '../api/client'
import { createCachedResource } from './createCachedResource'

interface ToolDiscoveryResource {
  utcpTools: Array<Record<string, unknown>>
  userTools: Array<Record<string, unknown>>
  categoryTree: UTCPToolCategoryTreeNode[]
}

const toolDiscoveryResource = createCachedResource<ToolDiscoveryResource>({
  name: 'tool-discovery',
  ttlMs: 30_000,
  load: async () => {
    const [utcpTools, userToolsRes, categoryTreeRes] = await Promise.all([
      apiClient.listTools(),
      apiClient.listUserTools().catch(() => []),
      apiClient.listToolCategoryTree().catch(() => [] as UTCPToolCategoryTreeNode[]),
    ])

    return {
      utcpTools: Array.isArray(utcpTools) ? (utcpTools as Array<Record<string, unknown>>) : [],
      userTools: Array.isArray(userToolsRes) ? (userToolsRes as Array<Record<string, unknown>>) : [],
      categoryTree: Array.isArray(categoryTreeRes) ? categoryTreeRes : [],
    }
  },
})

export function loadToolDiscoveryCached(options?: { force?: boolean; ttlMs?: number }): Promise<ToolDiscoveryResource> {
  return toolDiscoveryResource.load(options)
}

export function prefetchToolDiscoveryCached(options?: { force?: boolean; ttlMs?: number }): void {
  toolDiscoveryResource.prefetch(options)
}

export function invalidateToolDiscoveryCache(): void {
  toolDiscoveryResource.invalidate()
}
