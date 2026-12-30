interface GalleryUploadUrlSource {
  url?: unknown
  image_id?: unknown
  video_id?: unknown
  audio_id?: unknown
}

function normalizeString(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const trimmed = value.trim()
  return trimmed.length > 0 ? trimmed : null
}

export function resolveGalleryUploadAssetUrl(result: GalleryUploadUrlSource | null | undefined): string | null {
  if (!result) return null

  const directUrl = normalizeString(result.url)
  if (directUrl) return directUrl

  const imageId = normalizeString(result.image_id)
  if (imageId) return `/api/v1/image-search/assets/${imageId}`

  const videoId = normalizeString(result.video_id)
  if (videoId) return `/api/v1/video-search/assets/${videoId}`

  const audioId = normalizeString(result.audio_id)
  if (audioId) return `/api/v1/audio-search/assets/${audioId}`

  return null
}
