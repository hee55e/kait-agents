import { canonicalizeAssetPath, resolveMediaUrlForRender } from './mediaUrl'

export const PROFILE_IMAGE_GUARD = Object.freeze({
  // 렌더 성능 보호: UI에서는 과도하게 큰 data URI를 차단하고 참조형 URL 사용을 유도한다.
  MAX_DATA_URL_CHARS: 256 * 1024,
  MAX_EXTERNAL_URL_CHARS: 4096,
})

const DATA_IMAGE_PATTERN = /^data:image\/[a-z0-9.+-]+;base64,[A-Za-z0-9+/=\s]+$/i
const OMITTED_IMAGE_MARKER_PATTERN = /^\[(?:data-url|base64|inline-data)\s+omitted/i
const ABSOLUTE_SCHEME_PATTERN = /^[a-z][a-z0-9+.-]*:/i
const RELATIVE_ASSET_PATH_PATTERN = /^[A-Za-z0-9][A-Za-z0-9/_-]*\.[A-Za-z0-9]+$/i

function canonicalizeProfileImagePath(value: string): string {
  const canonicalized = canonicalizeAssetPath(value)
  if (canonicalized !== value) return canonicalized
  if (RELATIVE_ASSET_PATH_PATTERN.test(value)) {
    return `/api/v1/assets/images/${value.replace(/^\/+/, '')}`
  }
  return canonicalized
}

export function sanitizeProfileImageUrl(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const normalized = value.trim()
  if (!normalized) return null

  if (normalized.startsWith('data:')) {
    if (normalized.length > PROFILE_IMAGE_GUARD.MAX_DATA_URL_CHARS) return null
    if (!DATA_IMAGE_PATTERN.test(normalized)) return null
    return normalized
  }

  const canonicalized = canonicalizeProfileImagePath(normalized)
  if (canonicalized.length > PROFILE_IMAGE_GUARD.MAX_EXTERNAL_URL_CHARS) return null
  if (!canonicalized.startsWith('/') && !ABSOLUTE_SCHEME_PATTERN.test(canonicalized)) return null
  return canonicalized
}


export function sanitizeProfileImageUrls(value: unknown, maxItems = 5): string[] {
  if (!Array.isArray(value)) return []
  const seen = new Set<string>()
  const urls: string[] = []
  for (const candidate of value) {
    const url = sanitizeProfileImageUrl(candidate)
    if (!url || seen.has(url)) continue
    seen.add(url)
    urls.push(url)
    if (urls.length >= maxItems) break
  }
  return urls
}

type ProfileImagePayload<T extends object> = T & {
  profile_image_url?: unknown
  profile_image_urls?: unknown
}

export function sanitizeProfileImageField<T extends object>(payload: T): T {
  if (!payload || typeof payload !== 'object') return payload
  const hasScalar = 'profile_image_url' in payload
  const hasGallery = 'profile_image_urls' in payload
  if (!hasScalar && !hasGallery) return payload
  const { profile_image_urls: gallery, ...rest } = payload as ProfileImagePayload<T>
  // Keep omission distinct from an explicitly empty canonical list.
  return {
    ...rest,
    ...(hasScalar ? { profile_image_url: sanitizeProfileImageUrl(rest.profile_image_url) } : {}),
    ...(Array.isArray(gallery) ? { profile_image_urls: sanitizeProfileImageUrls(gallery) } : {}),
  } as T
}

export function sanitizeAIProfileImageRequest<T extends object>(payload: T): T {
  if (!payload || typeof payload !== 'object') return payload
  const hasScalar = 'profile_image_url' in payload
  const hasGallery = 'profile_image_urls' in payload
  if (!hasScalar && !hasGallery) return payload

  const withProfile = payload as ProfileImagePayload<T>
  return {
    ...withProfile,
    ...(hasScalar ? { profile_image_url: sanitizeProfileImageUrl(withProfile.profile_image_url) } : {}),
    ...(hasGallery ? { profile_image_urls: sanitizeProfileImageUrls(withProfile.profile_image_urls) } : {}),
  }
}

export function reconcileAIProfileImageResponse<T extends object>(payload: T): T {
  if (!payload || typeof payload !== 'object') return payload
  const hasScalar = 'profile_image_url' in payload
  const hasGallery = 'profile_image_urls' in payload
  if (!hasScalar && !hasGallery) return payload

  const withProfile = payload as ProfileImagePayload<T>
  const profileImageUrl = hasScalar ? sanitizeProfileImageUrl(withProfile.profile_image_url) : null
  return {
    ...withProfile,
    ...(hasScalar ? { profile_image_url: profileImageUrl } : {}),
    profile_image_urls: hasGallery
      ? sanitizeProfileImageUrls(withProfile.profile_image_urls)
      : profileImageUrl
        ? [profileImageUrl]
        : [],
  }
}

export function toRenderableProfileImageUrl(value: unknown): string | null {
  const sanitized = sanitizeProfileImageUrl(value)
  if (!sanitized) return null
  return resolveMediaUrlForRender(sanitized)
}

/**
 * Normalize various profile image payload shapes into a renderable URL.
 * - Accepts normal URL/data URL/blob URL
 * - Ignores omitted placeholders like "[base64 omitted]"
 * - Recovers raw base64 payloads (png/jpeg/gif/webp)
 */
export function normalizeProfileImageCandidate(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const raw = value.trim()
  if (!raw) return null
  if (raw.length > PROFILE_IMAGE_GUARD.MAX_DATA_URL_CHARS * 2) return null
  if (OMITTED_IMAGE_MARKER_PATTERN.test(raw)) return null

  const direct = toRenderableProfileImageUrl(raw)
  if (direct) return direct

  const lower = raw.toLowerCase()
  if (lower.startsWith('data:image/') || lower.startsWith('blob:')) {
    return toRenderableProfileImageUrl(raw)
  }

  const compact = raw.replace(/\s+/g, '')
  if (!compact.includes(':') && compact.length > 120) {
    if (compact.startsWith('iVBOR')) return toRenderableProfileImageUrl(`data:image/png;base64,${compact}`)
    if (compact.startsWith('/9j/')) return toRenderableProfileImageUrl(`data:image/jpeg;base64,${compact}`)
    if (compact.startsWith('R0lGOD')) return toRenderableProfileImageUrl(`data:image/gif;base64,${compact}`)
    if (compact.startsWith('UklGR')) return toRenderableProfileImageUrl(`data:image/webp;base64,${compact}`)
  }

  return null
}
