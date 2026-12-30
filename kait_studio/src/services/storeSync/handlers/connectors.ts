import { SyncAction, SyncTarget, type SyncEvent } from '../../eventBus'
import type { MainStore, StoreApiType } from '../types'
import { log } from '../utils'

export function createConnectorsSyncHandler(
  store: StoreApiType<MainStore>
): (event: SyncEvent) => Promise<void> {
  return async (event: SyncEvent): Promise<void> => {
    log(SyncTarget.CONNECTORS, event.action, event)

    const state = store.getState()
    const loadConnectors = state.loadConnectors || state.fetchConnectors
    const updateConnectorState = state.updateConnectorState
    const updateConnectorStatus = state.updateConnectorStatus
    const loadMCPServers = state.loadMCPServers
    const invalidateToolCache = state.invalidateToolCache
    const loadAllTools = state.loadAllTools || state.fetchTools
    const loadEnvVars = state.loadEnvVars

    if (event.eventType === 'connector_connected' || event.eventType === 'connector_disconnected') {
      if (event.resource_id && updateConnectorState) {
        updateConnectorState(event.resource_id, {
          is_connected: event.eventType === 'connector_connected',
        })
      } else if (updateConnectorStatus && event.resource_id) {
        updateConnectorStatus(event.resource_id, event.eventType === 'connector_connected')
      }
    }

    const shouldRefresh =
      event.eventType === 'connector_connected' ||
      event.eventType === 'connector_disconnected' ||
      event.eventType === 'connector_updated' ||
      event.action === SyncAction.CREATED ||
      event.action === SyncAction.UPDATED ||
      event.action === SyncAction.DELETED ||
      event.action === SyncAction.REFRESH

    if (!shouldRefresh) return

    if (loadConnectors) {
      await loadConnectors()
    }

    const refreshTasks: Array<Promise<unknown>> = []
    if (loadMCPServers) {
      refreshTasks.push(loadMCPServers())
    }
    if (invalidateToolCache) {
      invalidateToolCache()
    }
    if (loadAllTools) {
      refreshTasks.push(loadAllTools(true))
    }
    if (loadEnvVars) {
      refreshTasks.push(loadEnvVars(true))
    }
    if (refreshTasks.length > 0) {
      await Promise.allSettled(refreshTasks)
    }
  }
}
