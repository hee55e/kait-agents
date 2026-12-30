import { SyncAction, SyncTarget, type SyncEvent } from '../../eventBus'
import type { NeuralStore, StoreApiType } from '../types'
import { log } from '../utils'

export function createCorpusSyncHandler(
  neuralStore: StoreApiType<NeuralStore>
): (event: SyncEvent) => Promise<void> {
  return async (event: SyncEvent): Promise<void> => {
    log(SyncTarget.CORPUS, event.action, event)

    const state = neuralStore.getState()
    const { fetchNeuralImprints, fetchCorpusGraph, fetchCorpusEdges } = state
    const eventData = event.data as { processor_id?: string } | undefined
    const processorId = eventData?.processor_id

    if (!processorId) return

    switch (event.action) {
      case SyncAction.CREATED:
      case SyncAction.UPDATED:
      case SyncAction.DELETED:
        await Promise.all([
          fetchNeuralImprints?.(processorId),
          fetchCorpusGraph?.(processorId),
          fetchCorpusEdges?.(processorId),
        ])
        break

      case SyncAction.REFRESH:
        await Promise.all([
          fetchNeuralImprints?.(processorId),
          fetchCorpusGraph?.(processorId),
        ])
        break

      default:
        break
    }
  }
}
