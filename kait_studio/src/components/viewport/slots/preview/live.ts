import {
  isSameRealtimeGalleryItem,
  normalizeGalleryId,
} from '../../../../utils/galleryRealtime'
import type {
  PreviewLiveItem,
  PreviewLiveLayout,
  PreviewResolvedLiveLayout,
  PreviewState,
  PreviewSubscriptionMode,
} from './types'

const DEFAULT_LIVE_ITEM_LIMIT = 12

export function normalizePreviewSubscriptionMode(value: unknown): PreviewSubscriptionMode {
  return value === 'off' ? 'off' : 'bound_ai'
}

export function normalizePreviewLiveLayout(value: unknown): PreviewLiveLayout {
  if (value === 'single' || value === 'grid') return value
  return 'auto'
}

export function resolvePreviewLiveMaxItems(value: unknown): number {
  if (typeof value !== 'number' || !Number.isFinite(value)) {
    return DEFAULT_LIVE_ITEM_LIMIT
  }
  return Math.max(1, Math.min(Math.floor(value), 24))
}

export function resolveEffectivePreviewLiveLayout(
  layout: PreviewLiveLayout,
  items: PreviewLiveItem[],
): PreviewResolvedLiveLayout {
  if (layout === 'single') return 'single'
  if (layout === 'grid') return 'grid'
  return items.length > 1 ? 'grid' : 'single'
}

export function findPreviewLiveItem(
  items: PreviewLiveItem[],
  itemId: string | null | undefined,
): PreviewLiveItem | null {
  const normalizedId = normalizeGalleryId(itemId)
  if (!normalizedId) return items[0] || null
  return items.find((item) => normalizeGalleryId(item.id) === normalizedId) || items[0] || null
}

export function resolveNextActivePreviewLiveItemId(
  items: PreviewLiveItem[],
  activeItemId: string | null | undefined,
): string | null {
  const activeItem = findPreviewLiveItem(items, activeItemId)
  return normalizeGalleryId(activeItem?.id) || null
}

export function upsertPreviewLiveItems(
  items: PreviewLiveItem[],
  incoming: PreviewLiveItem,
  options?: {
    isFinal?: boolean
    maxItems?: number
  },
): PreviewLiveItem[] {
  const isFinal = options?.isFinal === true
  const maxItems = options?.maxItems ?? DEFAULT_LIVE_ITEM_LIMIT
  const existingIndex = items.findIndex((item) => isSameRealtimeGalleryItem(item, incoming))
  const existing = existingIndex >= 0 ? items[existingIndex] : null
  const mergedItem = existing
    ? {
      ...existing,
      ...incoming,
      id: (isFinal && incoming.id) ? incoming.id : (existing.id || incoming.id),
      isNew: existing.isNew || incoming.isNew,
    }
    : incoming

  const nextItems = existingIndex >= 0
    ? [mergedItem, ...items.filter((_, index) => index !== existingIndex)]
    : [mergedItem, ...items]

  return nextItems.slice(0, maxItems)
}

export function removePreviewLiveItem(
  items: PreviewLiveItem[],
  itemId: string | null | undefined,
): PreviewLiveItem[] {
  const normalizedId = normalizeGalleryId(itemId)
  if (!normalizedId) return items
  return items.filter((item) => normalizeGalleryId(item.id) !== normalizedId)
}

export function toPreviewStateFromLiveItem(item: PreviewLiveItem): Partial<PreviewState> {
  return {
    url: item.url,
    file_path: item.file_path,
    filePath: item.file_path,
    media_type: item.media_type,
    width: item.width,
    height: item.height,
    file_size: item.file_size,
    metadata: {
      ...(item.metadata || {}),
      source: item.source,
      prompt: item.prompt,
      model: item.model,
      tags: item.tags,
      group_id: item.group_id,
      node_id: item.node_id,
      ai_instance_id: item.ai_instance_id,
      owner_profile_id: item.owner_profile_id,
    },
  }
}
