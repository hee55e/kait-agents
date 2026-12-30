import type { GalleryItem } from '../api/uiRuntime.contract'

const HIDDEN_INTERNAL_TAGS = new Set([
  '__profile_image__',
  '__ai_profile_image__',
  '__connector_icon__',
  'profile',
])

function normalizeText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null
}

export interface RealtimeGalleryItem extends GalleryItem {
  file_size?: number
  width?: number
  height?: number
  prompt?: string
  model?: string
  tags?: string[]
  isNew?: boolean
  group_id?: string
  node_id?: string
  ai_instance_id?: string
  owner_profile_id?: string
  owner_user_id?: string | null
  owner_ai_instance_id?: string | null
  created_by_ai_instance_id?: string | null
  session_id?: string | null
  project_id?: string | null
  source_execution_id?: string | null
  asset_role?: string | null
  visibility?: string | null
  scope_kind?: string | null
}

export interface RealtimeGalleryEvent {
  action?: string
  eventType?: string
  resource_id?: string
  data?: unknown
}

export function normalizeGalleryId(value: unknown): string | null {
  if (value === null || value === undefined) return null
  if (typeof value === 'string') {
    const trimmed = value.trim()
    return trimmed.length > 0 ? trimmed : null
  }
  return String(value)
}

export function normalizeGalleryUrl(value?: string | null): string | null {
  if (!value) return null
  const [base] = value.split('?')
  return base || value
}

export function extractAssetIdFromUrl(url: unknown): string | null {
  const normalized = normalizeText(url)
  if (!normalized) return null
  const match = normalized.match(/\/api\/v1\/(?:image|video|audio)-search\/assets\/([^/?#]+)/i)
  return match ? match[1] : null
}

export function hasHiddenInternalGalleryTag(tags: unknown): boolean {
  if (!Array.isArray(tags)) return false
  return tags.some((tag) => HIDDEN_INTERNAL_TAGS.has(normalizeText(tag).toLowerCase()))
}

export function isRealtimeGalleryAssetEvent(eventType: unknown): boolean {
  const normalized = normalizeText(eventType)
  return (
    normalized === 'image_generation' ||
    normalized === 'image_saved' ||
    normalized === 'media_generated' ||
    normalized === 'asset_created' ||
    normalized === 'asset_updated' ||
    normalized === 'video_generation'
  )
}

export function isFinalRealtimeGalleryAssetEvent(eventType: unknown): boolean {
  const normalized = normalizeText(eventType)
  return (
    normalized === 'asset_created' ||
    normalized === 'image_saved' ||
    normalized === 'media_generated' ||
    normalized === 'asset_updated'
  )
}

export function resolveRealtimeGalleryEventOwnerId(event: RealtimeGalleryEvent): string | null {
  const payload = asRecord(event.data) || {}
  const image = asRecord(payload.image) || asRecord(payload.asset) || {}
  const metadata = asRecord(payload.metadata) || asRecord(image.metadata) || {}

  const candidates = [
    payload.ai_instance_id,
    payload.owner_profile_id,
    payload.owner_id,
    payload.bound_ai_id,
    image.ai_instance_id,
    image.owner_profile_id,
    image.owner_id,
    image.creator_ai_instance_id,
    metadata.ai_instance_id,
    metadata.owner_profile_id,
    metadata.owner_id,
  ]

  for (const candidate of candidates) {
    const normalized = normalizeGalleryId(candidate)
    if (normalized) return normalized
  }
  return null
}

function firstGalleryScopeValue(...values: unknown[]): string | null {
  for (const value of values) {
    const normalized = normalizeGalleryId(value)
    if (normalized) return normalized
  }
  return null
}

export function buildRealtimeGalleryItemFromEvent(event: RealtimeGalleryEvent): RealtimeGalleryItem | null {
  const payload = asRecord(event.data) || {}
  const image = asRecord(payload.image) || asRecord(payload.asset) || {}
  const metadata = asRecord(payload.metadata) || asRecord(image.metadata) || {}
  const primaryUrl = (
    normalizeText(image.url) ||
    normalizeText(payload.url) ||
    normalizeText(payload.asset_url) ||
    normalizeText(image.thumbnail_url) ||
    normalizeText(payload.thumbnail_url)
  )
  if (!primaryUrl) return null

  const rawId = (
    image.image_id ||
    image.id ||
    image.asset_id ||
    payload.asset_id ||
    payload.image_id ||
    payload.id ||
    payload.resource_id ||
    event.resource_id
  )
  const id = normalizeGalleryId(rawId) || normalizeGalleryId(extractAssetIdFromUrl(primaryUrl))
  if (!id) return null

  const mediaType = (
    normalizeText(payload.media_type) ||
    normalizeText(image.media_type) ||
    (primaryUrl.includes('/video-search/') ? 'video' : primaryUrl.includes('/audio-search/') ? 'audio' : 'image')
  )
  const filePath = normalizeText(image.filepath) || normalizeText(image.file_path) || normalizeText(payload.file_path) || normalizeText(payload.filepath)
  const ownerId = resolveRealtimeGalleryEventOwnerId(event)
  const ownerUserId = firstGalleryScopeValue(payload.owner_user_id, image.owner_user_id, metadata.owner_user_id)
  const ownerAIInstanceId = firstGalleryScopeValue(
    payload.owner_ai_instance_id,
    image.owner_ai_instance_id,
    metadata.owner_ai_instance_id,
    payload.ai_instance_id,
    image.ai_instance_id,
  )
  const createdByAIInstanceId = firstGalleryScopeValue(
    payload.created_by_ai_instance_id,
    image.created_by_ai_instance_id,
    metadata.created_by_ai_instance_id,
    image.creator_ai_instance_id,
  )

  return {
    id,
    media_type: mediaType,
    title: normalizeText(payload.title) || normalizeText(image.filename) || (mediaType === 'video' ? 'Generated video' : 'Generated image'),
    description: normalizeText(payload.description),
    source: normalizeText(payload.source) || normalizeText(image.source) || 'unknown',
    url: primaryUrl,
    thumbnail_url: normalizeText(image.thumbnail_url) || normalizeText(payload.thumbnail_url) || primaryUrl,
    file_path: filePath || undefined,
    created_at: normalizeText(payload.created_at) || new Date().toISOString(),
    file_size: typeof image.file_size === 'number' ? image.file_size : (typeof payload.file_size === 'number' ? payload.file_size : undefined),
    width: typeof image.width === 'number' ? image.width : (typeof payload.width === 'number' ? payload.width : undefined),
    height: typeof image.height === 'number' ? image.height : (typeof payload.height === 'number' ? payload.height : undefined),
    prompt: normalizeText(payload.prompt) || normalizeText(image.prompt) || normalizeText(payload.description) || undefined,
    model: normalizeText(payload.model) || undefined,
    tags: Array.isArray(payload.tags)
      ? payload.tags.filter((tag): tag is string => typeof tag === 'string')
      : (Array.isArray(image.tags) ? image.tags.filter((tag): tag is string => typeof tag === 'string') : []),
    isNew: true,
    group_id: normalizeText(payload.group_id) || undefined,
    node_id: normalizeText(payload.node_id) || undefined,
    ai_instance_id: normalizeGalleryId(payload.ai_instance_id) || normalizeGalleryId(image.ai_instance_id) || ownerAIInstanceId || createdByAIInstanceId || ownerId || undefined,
    owner_profile_id: ownerId || undefined,
    owner_user_id: ownerUserId,
    owner_ai_instance_id: ownerAIInstanceId,
    created_by_ai_instance_id: createdByAIInstanceId,
    session_id: firstGalleryScopeValue(payload.session_id, image.session_id, metadata.session_id),
    project_id: firstGalleryScopeValue(payload.project_id, image.project_id, metadata.project_id),
    source_execution_id: firstGalleryScopeValue(payload.source_execution_id, image.source_execution_id, metadata.source_execution_id),
    asset_role: firstGalleryScopeValue(payload.asset_role, image.asset_role, metadata.asset_role),
    visibility: firstGalleryScopeValue(payload.visibility, image.visibility, metadata.visibility),
    scope_kind: firstGalleryScopeValue(payload.scope_kind, image.scope_kind, metadata.scope_kind),
  }
}

export function isSameRealtimeGalleryItem(
  item: Pick<RealtimeGalleryItem, 'id' | 'url' | 'thumbnail_url' | 'file_path'> | null | undefined,
  candidate: Pick<RealtimeGalleryItem, 'id' | 'url' | 'thumbnail_url' | 'file_path'> | null | undefined,
): boolean {
  if (!item || !candidate) return false

  const itemId = normalizeGalleryId(item.id)
  const candidateId = normalizeGalleryId(candidate.id)
  if (itemId && candidateId && itemId === candidateId) return true

  const itemUrl = normalizeGalleryUrl(item.url) || normalizeGalleryUrl(item.thumbnail_url)
  const candidateUrl = normalizeGalleryUrl(candidate.url) || normalizeGalleryUrl(candidate.thumbnail_url)
  if (itemUrl && candidateUrl && itemUrl === candidateUrl) return true

  if (item.file_path && candidate.file_path && item.file_path === candidate.file_path) return true

  const itemAssetId = extractAssetIdFromUrl(item.url || item.thumbnail_url)
  const candidateAssetId = extractAssetIdFromUrl(candidate.url || candidate.thumbnail_url)
  return Boolean(itemAssetId && candidateAssetId && itemAssetId === candidateAssetId)
}
