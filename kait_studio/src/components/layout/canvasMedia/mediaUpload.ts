/**
 * Upload a dropped/pasted/imported file to the gallery and return a durable reference for the
 * canvas media node. Bytes live in the gallery; the canvas persists only the returned `mediaRef`.
 *
 * Phase 1 accepts image + video (the gallery supports both). Scoping matches the gallery's own
 * upload call (`uploadGalleryMedia(file, name, '', '')` — unscoped), which is the established
 * app behavior; per-session/user scoping is a later decision.
 */
import apiClient from '../../../api/client'
import { inferGalleryUploadMediaType } from '../../../api/client.helpers'
import { deriveDurableMediaRef, type CanvasMediaKind } from './mediaDescriptor'

export interface UploadedCanvasMedia {
  mediaRef: string
  mediaId: string
  kind: CanvasMediaKind
}

/** Returns null when the file is not an image/video, or when no durable ref could be derived. */
export async function uploadCanvasMediaFile(file: File): Promise<UploadedCanvasMedia | null> {
  const inferred = inferGalleryUploadMediaType(file)
  if (inferred !== 'image' && inferred !== 'video') return null
  const kind: CanvasMediaKind = inferred

  const result = (await apiClient.uploadGalleryMedia(file, file.name, '', '')) as {
    success?: boolean
    image_id?: string
    video_id?: string
    url?: string
  }

  const id = kind === 'image' ? result.image_id : result.video_id
  const mediaRef = deriveDurableMediaRef({ kind, id: id ?? null, url: result.url ?? null })
  if (!mediaRef) return null

  return { mediaRef, mediaId: id ?? '', kind }
}

/** True for files this Phase-1 canvas can ingest as media objects. */
export function isSupportedCanvasMediaFile(file: File): boolean {
  const inferred = inferGalleryUploadMediaType(file)
  return inferred === 'image' || inferred === 'video'
}
