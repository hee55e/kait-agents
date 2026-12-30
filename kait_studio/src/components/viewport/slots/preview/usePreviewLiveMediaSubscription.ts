import { useCallback, useEffect, useMemo, useState } from 'react'

import { SyncTarget, useSyncSubscription } from '../../../../hooks/useSyncFocus'
import {
  buildRealtimeGalleryItemFromEvent,
  hasHiddenInternalGalleryTag,
  isFinalRealtimeGalleryAssetEvent,
  isRealtimeGalleryAssetEvent,
  isSameRealtimeGalleryItem,
  normalizeGalleryId,
  resolveRealtimeGalleryEventOwnerId,
} from '../../../../utils/galleryRealtime'
import { useViewportLocalBinding } from '../../ViewportLocalProvider'
import {
  findPreviewLiveItem,
  normalizePreviewLiveLayout,
  normalizePreviewSubscriptionMode,
  removePreviewLiveItem,
  resolveEffectivePreviewLiveLayout,
  resolveNextActivePreviewLiveItemId,
  resolvePreviewLiveMaxItems,
  upsertPreviewLiveItems,
} from './live'
import type {
  PreviewLiveItem,
  PreviewLiveLayout,
  PreviewResolvedLiveLayout,
  PreviewState,
  PreviewSubscriptionMode,
} from './types'

interface PreviewLiveStateValue {
  items: PreviewLiveItem[]
  activeItemId: string | null
}

interface UsePreviewLiveMediaSubscriptionOptions {
  instanceId: string
  state: PreviewState
  updateViewportState: (instanceId: string, state: Record<string, unknown>) => void
}

interface UsePreviewLiveMediaSubscriptionResult {
  activeItem: PreviewLiveItem | null
  activeItemId: string | null
  boundAiId?: string
  boundAiName?: string
  canResumeLive: boolean
  effectiveLayout: PreviewResolvedLiveLayout
  layoutPreference: PreviewLiveLayout
  liveEnabled: boolean
  liveItems: PreviewLiveItem[]
  pauseLive: () => void
  resumeLive: () => void
  selectLiveItem: (itemId: string) => void
  setLiveLayout: (layout: PreviewLiveLayout) => void
}

const EMPTY_LIVE_STATE: PreviewLiveStateValue = {
  items: [],
  activeItemId: null,
}

function normalizeText(value: unknown): string | undefined {
  if (typeof value !== 'string') return undefined
  const trimmed = value.trim()
  return trimmed.length > 0 ? trimmed : undefined
}

export function usePreviewLiveMediaSubscription({
  instanceId,
  state,
  updateViewportState,
}: UsePreviewLiveMediaSubscriptionOptions): UsePreviewLiveMediaSubscriptionResult {
  const localBinding = useViewportLocalBinding()
  const [liveState, setLiveState] = useState<PreviewLiveStateValue>(EMPTY_LIVE_STATE)

  const boundAiId = normalizeText(state.bound_ai_id) || localBinding.aiId
  const boundAiName = normalizeText(state.bound_ai_name) || localBinding.aiName
  const subscriptionMode = normalizePreviewSubscriptionMode(state.subscription_mode)
  const layoutPreference = normalizePreviewLiveLayout(state.live_layout)
  const maxItems = resolvePreviewLiveMaxItems(state.live_max_items)
  const liveEnabled = subscriptionMode === 'bound_ai' && Boolean(boundAiId)
  const canResumeLive = Boolean(boundAiId)

  useEffect(() => {
    setLiveState(EMPTY_LIVE_STATE)
  }, [boundAiId])

  useEffect(() => {
    if (liveEnabled) return
    setLiveState(EMPTY_LIVE_STATE)
  }, [liveEnabled])

  const setLiveLayout = useCallback((layout: PreviewLiveLayout) => {
    updateViewportState(instanceId, { live_layout: layout })
  }, [instanceId, updateViewportState])

  const pauseLive = useCallback(() => {
    setLiveState(EMPTY_LIVE_STATE)
    updateViewportState(instanceId, { subscription_mode: 'off' satisfies PreviewSubscriptionMode })
  }, [instanceId, updateViewportState])

  const resumeLive = useCallback(() => {
    setLiveState(EMPTY_LIVE_STATE)
    updateViewportState(instanceId, { subscription_mode: 'bound_ai' satisfies PreviewSubscriptionMode })
  }, [instanceId, updateViewportState])

  const selectLiveItem = useCallback((itemId: string) => {
    const normalizedId = normalizeGalleryId(itemId)
    if (!normalizedId) return
    setLiveState((prev) => ({
      ...prev,
      activeItemId: normalizedId,
    }))
  }, [])

  useSyncSubscription(SyncTarget.GALLERY, (event) => {
    const eventType = typeof event?.eventType === 'string' ? event.eventType : ''
    const action = typeof event?.action === 'string' ? event.action : ''

    setLiveState((prev) => {
      if (eventType === 'asset_deleted' || action === 'deleted') {
        const removedId = normalizeGalleryId(
          event.resource_id || (event.data as Record<string, unknown> | undefined)?.asset_id,
        )
        const nextItems = removePreviewLiveItem(prev.items, removedId)
        return {
          items: nextItems,
          activeItemId: resolveNextActivePreviewLiveItemId(nextItems, prev.activeItemId),
        }
      }

      if (!liveEnabled || !isRealtimeGalleryAssetEvent(eventType)) return prev

      const nextItem = buildRealtimeGalleryItemFromEvent(event)
      if (!nextItem || hasHiddenInternalGalleryTag(nextItem.tags)) return prev

      const eventOwnerId = resolveRealtimeGalleryEventOwnerId(event)
      const matchesExisting = prev.items.some((item) => isSameRealtimeGalleryItem(item, nextItem))
      if (boundAiId) {
        if (eventOwnerId && eventOwnerId !== boundAiId && !matchesExisting) return prev
        if (!eventOwnerId && !matchesExisting) return prev
      }

      const nextItems = upsertPreviewLiveItems(prev.items, nextItem, {
        isFinal: isFinalRealtimeGalleryAssetEvent(eventType),
        maxItems,
      })

      return {
        items: nextItems,
        activeItemId: resolveNextActivePreviewLiveItemId(nextItems, prev.activeItemId),
      }
    })
  }, [boundAiId, liveEnabled, maxItems])

  const activeItem = useMemo(
    () => findPreviewLiveItem(liveState.items, liveState.activeItemId),
    [liveState.activeItemId, liveState.items],
  )
  const effectiveLayout = useMemo(
    () => resolveEffectivePreviewLiveLayout(layoutPreference, liveState.items),
    [layoutPreference, liveState.items],
  )

  return {
    activeItem,
    activeItemId: normalizeGalleryId(activeItem?.id) || null,
    boundAiId,
    boundAiName,
    canResumeLive,
    effectiveLayout,
    layoutPreference,
    liveEnabled,
    liveItems: liveState.items,
    pauseLive,
    resumeLive,
    selectLiveItem,
    setLiveLayout,
  }
}
