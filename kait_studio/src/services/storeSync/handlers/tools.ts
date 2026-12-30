import { SyncAction, SyncTarget, type SyncEvent } from '../../eventBus'
import type { MainStore, StoreApiType, ToolItem } from '../types'
import { log } from '../utils'

function isTemplateEvent(eventType: string): boolean {
  return eventType.startsWith('tool_template_')
}

export function createToolsSyncHandler(
  store: StoreApiType<MainStore>
): (event: SyncEvent) => Promise<void> {
  return async (event: SyncEvent): Promise<void> => {
    log(SyncTarget.TOOLS, event.action, event)

    const {
      fetchTools,
      loadAllTools,
      loadToolTemplates,
      invalidateToolCache,
      addTool,
      removeTool,
      updateTool,
    } = store.getState()

    const refreshToolLists = async (force = true): Promise<void> => {
      if (invalidateToolCache) invalidateToolCache()
      if (loadAllTools) {
        await loadAllTools(force)
      } else if (fetchTools) {
        await fetchTools()
      }
      if (loadToolTemplates) {
        await loadToolTemplates(force)
      }
    }

    switch (event.action) {
      case SyncAction.CREATED:
        if (isTemplateEvent(event.eventType)) {
          await refreshToolLists(true)
          break
        }
        if (addTool && event.data) {
          addTool({ ...(event.data as ToolItem), isNew: true })
        } else {
          await refreshToolLists(true)
        }
        break

      case SyncAction.UPDATED:
        if (isTemplateEvent(event.eventType)) {
          await refreshToolLists(true)
          break
        }
        if (updateTool && event.resource_id && event.data) {
          updateTool(event.resource_id, event.data)
        } else {
          await refreshToolLists(true)
        }
        break

      case SyncAction.DELETED:
        if (isTemplateEvent(event.eventType)) {
          await refreshToolLists(true)
          break
        }
        if (removeTool && event.resource_id) {
          removeTool(event.resource_id)
        } else {
          await refreshToolLists(true)
        }
        break

      case SyncAction.REFRESH:
        await refreshToolLists(true)
        break

      default:
        break
    }
  }
}
