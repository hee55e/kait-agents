/**
 * Pure model + geometry for canvas media objects.
 *
 * A media object is a `'media'` CanvasWindowNode whose `data` carries these fields. This module
 * is framework-free and side-effect-free so the sizing math and durable-ref derivation stay
 * unit-testable. Persistence rule: `mediaRef` is a DURABLE, origin-independent reference (never
 * base64 bytes) — the canvas snapshot is a single localStorage JSON capped at ~1.5MB.
 */
import { canonicalizeAssetPath } from '../../../utils/mediaUrl'

export type CanvasMediaKind = 'image' | 'video'
export type CanvasMediaSource = 'ai' | 'paste' | 'drop' | 'import'
export type CanvasMediaStatus = 'pending' | 'ready' | 'error'

/** Media-specific fields added to `CanvasWindowNode['data']`. Persisted subset marked below. */
export interface CanvasMediaData {
  mediaKind?: CanvasMediaKind // persisted
  mediaRef?: string // persisted — durable URL/URI reference
  mediaMime?: string // persisted
  naturalWidth?: number // persisted — intrinsic px
  naturalHeight?: number // persisted
  mediaSource?: CanvasMediaSource // persisted — provenance
  mediaStatus?: CanvasMediaStatus // transient (NOT persisted)
  objectUrl?: string // transient — blob: preview before upload resolves (NOT persisted)
}

export interface MediaSpawnDescriptor {
  kind: CanvasMediaKind
  mime: string
  source: CanvasMediaSource
  status: CanvasMediaStatus
  mediaRef?: string
  objectUrl?: string
  naturalWidth?: number
  naturalHeight?: number
}

// Media spawns at its own resolution; this only clamps pathologically large sources.
export const MEDIA_NODE_DEFAULT_MAX_EDGE = 2048
export const MEDIA_NODE_MIN_WIDTH = 80
export const MEDIA_NODE_MIN_HEIGHT = 80
export const MEDIA_NODE_FALLBACK_WIDTH = 320
export const MEDIA_NODE_FALLBACK_HEIGHT = 320

export interface MediaNodeSize {
  width: number
  height: number
}

/**
 * Node size for a media object: its native intrinsic dimensions, clamped only when a single
 * edge exceeds `maxEdge` (pathologically large sources). Never upscales; falls back to a square
 * when intrinsic dimensions are unknown.
 */
export function computeMediaNodeSize(
  naturalWidth?: number,
  naturalHeight?: number,
  maxEdge: number = MEDIA_NODE_DEFAULT_MAX_EDGE
): MediaNodeSize {
  const w = Number.isFinite(naturalWidth) && (naturalWidth as number) > 0 ? (naturalWidth as number) : 0
  const h = Number.isFinite(naturalHeight) && (naturalHeight as number) > 0 ? (naturalHeight as number) : 0
  if (!w || !h) {
    return { width: MEDIA_NODE_FALLBACK_WIDTH, height: MEDIA_NODE_FALLBACK_HEIGHT }
  }
  const scale = Math.min(1, maxEdge / Math.max(w, h))
  return {
    width: Math.max(MEDIA_NODE_MIN_WIDTH, Math.round(w * scale)),
    height: Math.max(MEDIA_NODE_MIN_HEIGHT, Math.round(h * scale)),
  }
}

export interface DurableRefInput {
  kind: CanvasMediaKind
  id?: string | null
  url?: string | null
}

/**
 * Derive a durable, origin-independent media reference for persistence.
 *
 * Prefers the upload's returned URL (canonicalized to a relative path, so it survives origin
 * changes and dev/prod moves); otherwise builds the canonical `assets://runtime/{kind}/{id}`
 * URI. Both forms resolve to a loadable URL via `resolveMediaUrlForRender` at render time.
 */
export function deriveDurableMediaRef(input: DurableRefInput): string | null {
  const url = typeof input.url === 'string' ? input.url.trim() : ''
  if (url) {
    const canonical = canonicalizeAssetPath(url)
    return canonical || url
  }
  const id = typeof input.id === 'string' ? input.id.trim() : ''
  if (!id) return null
  return `assets://runtime/${input.kind}/${id}`
}
