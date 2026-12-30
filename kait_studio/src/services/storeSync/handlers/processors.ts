import apiClient from '../../../api/client'
import { invalidateProcessorsCache } from '../../../resources/processorDiscoveryResource'
import { SyncAction, SyncTarget, type SyncEvent } from '../../eventBus'
import type { MainStore, ProcessorItem, StoreApiType } from '../types'
import { log } from '../utils'

function hasFullProcessorHydrationFields(data: ProcessorItem | undefined): boolean {
  if (!data || typeof data !== 'object') return false
  const record = data as Record<string, unknown>
  return 'config' in record && 'allowed_tools' in record && 'perception_pipeline' in record
}

interface ProcessorSyncDependencies {
  getProcessor?: (processorId: string) => Promise<ProcessorItem>
  invalidateProcessorCache?: () => void
}

export function createProcessorsSyncHandler(
  store: StoreApiType<MainStore>,
  dependencies: ProcessorSyncDependencies = {}
): (event: SyncEvent) => Promise<void> {
  const getProcessor = dependencies.getProcessor
    ?? ((processorId: string) => apiClient.getProcessor(processorId) as Promise<ProcessorItem>)
  const invalidateProcessorCache = dependencies.invalidateProcessorCache ?? invalidateProcessorsCache
  const hydrationRevisionByProcessor = new Map<string, number>()

  const supersedeHydration = (processorId: string): number => {
    const nextRevision = (hydrationRevisionByProcessor.get(processorId) ?? 0) + 1
    hydrationRevisionByProcessor.set(processorId, nextRevision)
    return nextRevision
  }

  const hydrateProcessor = async (
    processorId: string,
    revision: number,
    updateProcessor: ((processorId: string, data: unknown) => void) | undefined,
    refreshProcessors: (() => void) | undefined
  ): Promise<void> => {
    if (!updateProcessor) {
      refreshProcessors?.()
      return
    }

    try {
      const hydrated = await getProcessor(processorId)
      if (hydrationRevisionByProcessor.get(processorId) !== revision) return
      updateProcessor(processorId, {
        ...hydrated,
        processor_id: processorId,
      })
    } catch {
      if (hydrationRevisionByProcessor.get(processorId) === revision) {
        refreshProcessors?.()
      }
    }
  }

  return async (event: SyncEvent): Promise<void> => {
    log(SyncTarget.PROCESSORS, event.action, event)

    const { addProcessor, updateProcessor, removeProcessor, refreshProcessors } =
      store.getState()
    const processorId = event.resource_id

    switch (event.action) {
      case SyncAction.CREATED: {
        invalidateProcessorCache()
        const revision = processorId ? supersedeHydration(processorId) : null
        if (addProcessor && event.data) {
          addProcessor({
            processor_id: processorId,
            ...(event.data as ProcessorItem),
            isNew: true,
          })
          if (!hasFullProcessorHydrationFields(event.data as ProcessorItem | undefined)) {
            if (processorId && revision !== null) {
              await hydrateProcessor(processorId, revision, updateProcessor, refreshProcessors)
            } else {
              refreshProcessors?.()
            }
          }
        } else {
          refreshProcessors?.()
        }
        break
      }

      case SyncAction.UPDATED: {
        invalidateProcessorCache()
        const revision = processorId ? supersedeHydration(processorId) : null
        if (updateProcessor && processorId && event.data) {
          updateProcessor(processorId, event.data)
          if (!hasFullProcessorHydrationFields(event.data as ProcessorItem | undefined) && revision !== null) {
            await hydrateProcessor(processorId, revision, updateProcessor, refreshProcessors)
          }
        } else {
          refreshProcessors?.()
        }
        break
      }

      case SyncAction.DELETED:
        invalidateProcessorCache()
        if (processorId) supersedeHydration(processorId)
        if (removeProcessor && processorId) {
          removeProcessor(processorId)
        } else {
          refreshProcessors?.()
        }
        break

      case SyncAction.REFRESH:
      case SyncAction.INVALIDATE:
        invalidateProcessorCache()
        refreshProcessors?.()
        break

      default:
        break
    }
  }
}
