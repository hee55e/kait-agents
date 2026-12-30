import { SyncTarget, type SyncEvent } from '../../eventBus'
import type { MainStore, StoreApiType } from '../types'
import { log } from '../utils'

export function createGraphSyncHandler(
  store: StoreApiType<MainStore>
): (event: SyncEvent) => void {
  return (event: SyncEvent): void => {
    log(SyncTarget.GRAPH, event.action, event)

    const { handleGraphSSEEvent, handleGraphExecutionEvent } = store.getState()
    const eventType = event.eventType

    if (eventType === 'graph_node_update' || eventType === 'graph_edge_traversal') {
      handleGraphExecutionEvent(eventType, event.data)
      return
    }

    if (
      eventType === 'graph_node_added' ||
      eventType === 'graph_node_updated' ||
      eventType === 'graph_node_removed' ||
      eventType === 'graph_edge_added' ||
      eventType === 'graph_edge_removed' ||
      eventType === 'graph_updated'
    ) {
      handleGraphSSEEvent(eventType, event.data)
    }
  }
}
