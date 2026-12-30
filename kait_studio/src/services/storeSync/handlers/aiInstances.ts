import { SyncAction, SyncTarget, type SyncEvent } from '../../eventBus'
import type { AIInstanceItem, MainStore, StoreApiType } from '../types'
import { log } from '../utils'

function asRecord(value: unknown): Record<string, unknown> | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  return value as Record<string, unknown>
}

function toId(value: unknown): string | null {
  if (typeof value === 'string') {
    const trimmed = value.trim()
    return trimmed.length > 0 ? trimmed : null
  }
  if (typeof value === 'number' && Number.isFinite(value)) {
    return String(value)
  }
  return null
}

function resolveAIInstanceId(event: SyncEvent): string | null {
  const data = asRecord(event.data)
  const profile = asRecord(data?.profile)
  return (
    toId(event.resource_id) ||
    toId(data?.ai_instance_id) ||
    toId(profile?.ai_instance_id) ||
    toId(data?.id) ||
    null
  )
}

function resolvePatchData(event: SyncEvent): AIInstanceItem | null {
  const data = asRecord(event.data)
  if (!data) return null
  const profile = asRecord(data.profile)
  const source = profile || data

  const patch: AIInstanceItem = {}
  const patchRecord = patch as Record<string, unknown>
  const keys = [
    'ai_instance_id',
    'name',
    'description',
    'profile_image_url',

    'profile_image_urls',
    'category',
    'updated_at',
    'created_at',
    'cognitive_pipeline',
    'tags',
  ] as const

  keys.forEach((key) => {
    if (key in source) {
      patchRecord[key] = source[key]
    }
  })

  if (Object.keys(patch).length > 0) {
    return patch
  }

  return data as AIInstanceItem
}

export function createAIInstancesSyncHandler(
  store: StoreApiType<MainStore>
): (event: SyncEvent) => Promise<void> {
  return async (event: SyncEvent): Promise<void> => {
    log(SyncTarget.AI_INSTANCES, event.action, event)

    const { addAIInstance, updateAIInstance, removeAIInstance, refreshAIInstances } =
      store.getState()
    const aiInstanceId = resolveAIInstanceId(event)
    const patchData = resolvePatchData(event)

    switch (event.action) {
      case SyncAction.CREATED:
        if (addAIInstance && aiInstanceId && patchData) {
          addAIInstance({
            ai_instance_id: aiInstanceId,
            ...patchData,
            isNew: true,
          })
        } else {
          refreshAIInstances?.()
        }
        break

      case SyncAction.UPDATED:
        if (updateAIInstance && aiInstanceId && patchData) {
          updateAIInstance(aiInstanceId, {
            ...patchData,
            ai_instance_id: aiInstanceId,
          })
        } else {
          refreshAIInstances?.()
        }
        break

      case SyncAction.DELETED:
        if (removeAIInstance && aiInstanceId) {
          removeAIInstance(aiInstanceId)
        } else {
          refreshAIInstances?.()
        }
        break

      case SyncAction.REFRESH:
      case SyncAction.INVALIDATE:
        refreshAIInstances?.()
        break

      default:
        break
    }
  }
}
