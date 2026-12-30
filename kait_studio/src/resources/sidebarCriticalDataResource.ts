import { prefetchAIInstancesCached } from './aiCatalogResource'
import { prefetchGroupedFiltersCached } from './groupedFilterResource'
import { prefetchProcessorsCached } from './processorDiscoveryResource'
import { prefetchToolDiscoveryCached } from './toolDiscoveryResource'

export function prefetchSidebarCriticalData(): void {
  prefetchAIInstancesCached()
  prefetchProcessorsCached()
  prefetchToolDiscoveryCached()
  prefetchGroupedFiltersCached()
}
