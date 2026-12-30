import { SyncAction, SyncTarget, type SyncEvent } from '../../eventBus'
import { isViewportType } from '../../../stores/viewportStore'
import {
  getBackendViewportLifecycleIngress,
  projectBackendViewportSlotToStudioType,
} from '../../../types/viewportSlotConvergence'
import type { MainStore, StoreApiType } from '../types'
import { log } from '../utils'

type ViewportEventData = {
  session_id?: string
  slot_type?: string
  config?: unknown
  owner_id?: string
  owner_profile_id?: string
  bound_ai_id?: string
  spatial_mode?: string
  authority_profile?: string
  authority_owner_kind?: string
  semantic_owner_id?: string
  operator_ai_id?: string
  handoff_policy?: string
  interrupt_policy?: string
}

const BROWSER_SESSION_KEY = 'session_id'

type ViewportNormalizedConfig = Record<string, unknown>

type ViewportStoreInstance = NonNullable<MainStore['viewportInstances']>[number]

function asNonEmptyString(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const trimmed = value.trim()
  return trimmed.length > 0 ? trimmed : null
}

function toViewportConfigViewportId(config: unknown): string | null {
  if (!config || typeof config !== 'object' || Array.isArray(config)) return null
  const record = config as Record<string, unknown>
  return asNonEmptyString(record.viewport_id) || asNonEmptyString(record.terminal_id)
}

function findMatchingViewportInstance(
  viewportInstances: ViewportStoreInstance[] | undefined,
  normalizedSlotType: string | null,
  sessionId: string | null,
  configViewportId: string | null
): ViewportStoreInstance | undefined {
  if (!viewportInstances?.length) return undefined
  const candidateKeys = [sessionId, configViewportId].filter((value): value is string => Boolean(value))
  if (candidateKeys.length === 0) return undefined

  return viewportInstances.find((instance) => {
    if (!instance) return false
    if (normalizedSlotType && instance.type && instance.type !== normalizedSlotType) return false

    const state = instance.state && typeof instance.state === 'object' ? instance.state : {}
    const instanceKeys = [
      asNonEmptyString(instance.id),
      asNonEmptyString(instance.sessionId),
      asNonEmptyString((state as Record<string, unknown>).viewport_id),
      asNonEmptyString((state as Record<string, unknown>).session_id),
      asNonEmptyString((state as Record<string, unknown>).terminal_id),
    ].filter((value): value is string => Boolean(value))

    return candidateKeys.some((key) => instanceKeys.includes(key))
  })
}

function copyTopLevelViewportAuthority(
  normalizedConfig: ViewportNormalizedConfig,
  eventData: ViewportEventData
): void {
  const authorityKeys = [
    'bound_ai_id',
    'spatial_mode',
    'authority_profile',
    'authority_owner_kind',
    'semantic_owner_id',
    'operator_ai_id',
    'handoff_policy',
    'interrupt_policy',
  ] as const

  const ownerProfileId = asNonEmptyString(eventData.owner_profile_id) || asNonEmptyString(eventData.owner_id)
  if (ownerProfileId && !asNonEmptyString(normalizedConfig.owner_profile_id)) {
    normalizedConfig.owner_profile_id = ownerProfileId
  }

  for (const key of authorityKeys) {
    const value = asNonEmptyString(eventData[key])
    if (value && !asNonEmptyString(normalizedConfig[key])) {
      normalizedConfig[key] = value
    }
  }
}

function normalizeViewportConfig(
  config: unknown,
  slotType: string | undefined,
  sessionId: string | null,
  eventData: ViewportEventData
): ViewportNormalizedConfig {
  const normalizedConfig: ViewportNormalizedConfig =
    config && typeof config === 'object' && !Array.isArray(config)
      ? { ...(config as Record<string, unknown>) }
      : {}

  copyTopLevelViewportAuthority(normalizedConfig, eventData)

  if (slotType) {
    normalizedConfig.session_slot_type = slotType
  }
  if (sessionId) {
    normalizedConfig.session_id = sessionId
  }
  return normalizedConfig
}

function findBindableVisibleBrowserViewport(
  viewportInstances: ViewportStoreInstance[] | undefined,
  activeViewportId: string | null | undefined
): ViewportStoreInstance | undefined {
  if (!viewportInstances?.length) return undefined

  const candidates = viewportInstances.filter((instance) => {
    if (!instance || instance.type !== 'browser') return false
    if (asNonEmptyString(instance.sessionId)) return false
    const state = instance.state && typeof instance.state === 'object' ? instance.state : {}
    const stateSessionId = asNonEmptyString((state as Record<string, unknown>)[BROWSER_SESSION_KEY])
    return !stateSessionId
  })

  if (!candidates.length) return undefined

  const normalizedActiveViewportId = asNonEmptyString(activeViewportId)
  if (normalizedActiveViewportId) {
    const activeCandidate = candidates.find((instance) => instance.id === normalizedActiveViewportId)
    if (activeCandidate) return activeCandidate
  }

  return candidates.length === 1 ? candidates[0] : undefined
}

export function createViewportSyncHandler(
  store: StoreApiType<MainStore>
): (event: SyncEvent) => void {
  return (event: SyncEvent): void => {
    log(SyncTarget.VIEWPORT, event.action, event)

    const {
      createViewportInstance,
      updateViewportInstance,
      updateViewportSession,
      activateViewport,
      openViewportPanel,
      closeViewport,
      wasViewportRecentlyClosed,
      viewportInstances,
      activeViewportId,
    } = store.getState()

    if (event.action === SyncAction.CREATED && event.data) {
      const viewportEventData = event.data as ViewportEventData
      const { session_id, slot_type, config } = viewportEventData
      const normalizedSlotType = projectBackendViewportSlotToStudioType(slot_type)
      const lifecycleIngress = getBackendViewportLifecycleIngress(slot_type)
      const normalizedSessionId = asNonEmptyString(session_id)
      const normalizedConfig = normalizeViewportConfig(config, slot_type, normalizedSessionId, viewportEventData)
      const configViewportId = toViewportConfigViewportId(normalizedConfig)

      if (normalizedSessionId && normalizedSlotType) {
        const exists = findMatchingViewportInstance(
          viewportInstances,
          normalizedSlotType,
          normalizedSessionId,
          configViewportId
        )
        if (exists) {
          if (updateViewportSession && exists.sessionId !== normalizedSessionId) {
            updateViewportSession(exists.id, normalizedSessionId)
          }
          updateViewportInstance?.(exists.id, normalizedConfig)
          const shouldRevealViewport = lifecycleIngress === 'auto_mount'
          if (shouldRevealViewport) {
            activateViewport?.(exists.id)
            openViewportPanel?.()
          }
          return
        }

        if (wasViewportRecentlyClosed?.([normalizedSessionId, configViewportId])) {
          return
        }

        if (slot_type === 'chromium_browser' && lifecycleIngress === 'auto_mount') {
          const bindableBrowser = findBindableVisibleBrowserViewport(viewportInstances, activeViewportId)
          if (bindableBrowser) {
            if (updateViewportSession && bindableBrowser.sessionId !== normalizedSessionId) {
              updateViewportSession(bindableBrowser.id, normalizedSessionId)
            }
            updateViewportInstance?.(bindableBrowser.id, normalizedConfig)
            activateViewport?.(bindableBrowser.id)
            openViewportPanel?.()
            return
          }
        }

        if (lifecycleIngress !== 'auto_mount') {
          return
        }

        if (createViewportInstance && updateViewportSession && isViewportType(normalizedSlotType)) {
          const instanceId = createViewportInstance(
            normalizedSlotType,
            normalizedConfig,
            null,
            { activate: true }
          )
          if (instanceId) {
            updateViewportInstance?.(instanceId, normalizedConfig)
            updateViewportSession(instanceId, normalizedSessionId)
            activateViewport?.(instanceId)
            openViewportPanel?.()
          }
        }
      }
      return
    }

    if (event.action === SyncAction.DELETED && event.resource_id) {
      const sessionId = event.resource_id
      const instance = viewportInstances?.find((item) => item.sessionId === sessionId)
      if (instance && closeViewport) {
        closeViewport(instance.id)
      }
      return
    }

    if (event.action === SyncAction.UPDATED && updateViewportInstance && event.resource_id) {
      const sessionId = event.resource_id
      const instance = viewportInstances?.find((item) => item.sessionId === sessionId)

      if (instance) {
        updateViewportInstance(instance.id, event.data)
      } else {
        updateViewportInstance(event.resource_id, event.data)
      }
    }
  }
}
