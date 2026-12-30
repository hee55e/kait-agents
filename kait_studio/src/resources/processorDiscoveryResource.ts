import apiClient from '../api/client'
import { createCachedResource } from './createCachedResource'

interface ProcessorDiscoveryEntry {
  processor_id?: string
  name?: string
  processor_type?: string
  [key: string]: unknown
}

const processorDiscoveryResource = createCachedResource<ProcessorDiscoveryEntry[]>({
  name: 'processor-discovery',
  ttlMs: 30_000,
  load: async () => {
    const rows: ProcessorDiscoveryEntry[] = []
    const pageSize = 100
    for (let skip = 0; ; skip += pageSize) {
      const page = await apiClient.listProcessors(skip, pageSize)
      rows.push(...page as ProcessorDiscoveryEntry[])
      if (page.length < pageSize) return rows
    }
  },
})

export function loadProcessorsCached(options?: { force?: boolean; ttlMs?: number }): Promise<ProcessorDiscoveryEntry[]> {
  return processorDiscoveryResource.load(options)
}

export function prefetchProcessorsCached(options?: { force?: boolean; ttlMs?: number }): void {
  processorDiscoveryResource.prefetch(options)
}

export function invalidateProcessorsCache(): void {
  processorDiscoveryResource.invalidate()
}
