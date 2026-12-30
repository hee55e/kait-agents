/**
 * Store Sync Handlers facade.
 *
 * External contract:
 * - initStoreSyncHandlers(mainStore, neuralStore?)
 * - cleanupStoreSyncHandlers()
 * - forceRefresh(target)
 * - forceRefreshAll()
 *
 * Internal responsibilities are delegated to `services/storeSync/*`.
 */

import { eventBus, SyncTarget, type SyncTargetType } from './eventBus'
import { createAIInstancesSyncHandler } from './storeSync/handlers/aiInstances'
import { createConnectorsSyncHandler } from './storeSync/handlers/connectors'
import { createCorpusSyncHandler } from './storeSync/handlers/corpus'
import { createGallerySyncHandler } from './storeSync/handlers/gallery'
import { createGraphSyncHandler } from './storeSync/handlers/graph'
import { createProcessorsSyncHandler } from './storeSync/handlers/processors'
import { createSessionsSyncHandler } from './storeSync/handlers/sessions'
import { createTerminalSyncHandler } from './storeSync/handlers/terminal'
import { createToolsSyncHandler } from './storeSync/handlers/tools'
import { createViewportSyncHandler } from './storeSync/handlers/viewport'
import type { MainStore, NeuralStore, StoreApiType } from './storeSync/types'
import { STORE_SYNC_DEBUG } from './storeSync/utils'

const unsubscribers: Array<() => void> = []

export function initStoreSyncHandlers(
  mainStore: StoreApiType<MainStore>,
  neuralStore: StoreApiType<NeuralStore> | null = null
): () => void {
  cleanupStoreSyncHandlers()

  unsubscribers.push(
    eventBus.subscribe(SyncTarget.GRAPH, createGraphSyncHandler(mainStore)),
    eventBus.subscribe(SyncTarget.GALLERY, createGallerySyncHandler(mainStore)),
    eventBus.subscribe(SyncTarget.TOOLS, createToolsSyncHandler(mainStore)),
    eventBus.subscribe(SyncTarget.PROCESSORS, createProcessorsSyncHandler(mainStore)),
    eventBus.subscribe(SyncTarget.AI_INSTANCES, createAIInstancesSyncHandler(mainStore)),
    eventBus.subscribe(SyncTarget.SESSIONS, createSessionsSyncHandler(mainStore)),
    eventBus.subscribe(SyncTarget.VIEWPORT, createViewportSyncHandler(mainStore)),
    eventBus.subscribe(SyncTarget.TERMINAL, createTerminalSyncHandler(mainStore)),
    eventBus.subscribe(SyncTarget.CONNECTORS, createConnectorsSyncHandler(mainStore))
  )

  if (neuralStore) {
    unsubscribers.push(
      eventBus.subscribe(SyncTarget.CORPUS, createCorpusSyncHandler(neuralStore))
    )
  }

  if (STORE_SYNC_DEBUG) {
    console.log('[StoreSync] Initialized with', unsubscribers.length, 'handlers')
  }

  return cleanupStoreSyncHandlers
}

export function cleanupStoreSyncHandlers(): void {
  unsubscribers.forEach((unsubscribe) => {
    try {
      unsubscribe()
    } catch (err) {
      console.error('[StoreSync] Cleanup error:', err)
    }
  })
  unsubscribers.length = 0

  if (STORE_SYNC_DEBUG) {
    console.log('[StoreSync] Cleaned up all handlers')
  }
}

export function forceRefresh(target: SyncTargetType): void {
  eventBus.forceRefresh(target)
}

export function forceRefreshAll(): void {
  eventBus.forceRefreshAll()
}
