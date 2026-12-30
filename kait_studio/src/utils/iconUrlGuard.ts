import { canonicalizeAssetPath, resolveMediaUrlForRender } from './mediaUrl'

const DATA_IMAGE_PATTERN = /^data:image\/[a-z0-9.+-]+;base64,[A-Za-z0-9+/=\s]+$/i

export const ICON_URL_GUARD = Object.freeze({
  MAX_DATA_URL_CHARS: 128 * 1024,
  MAX_EXTERNAL_URL_CHARS: 4096,
})

export function sanitizeIconUrl(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const normalized = value.trim()
  if (!normalized) return null

  if (normalized.startsWith('data:')) {
    // Inline data URI icon은 렌더 병목을 유발할 수 있어 참조형 URL만 허용한다.
    return null
  }

  const canonicalized = canonicalizeAssetPath(normalized)
  if (canonicalized.length > ICON_URL_GUARD.MAX_EXTERNAL_URL_CHARS) return null
  return canonicalized
}

export function sanitizeIconField<T extends object>(payload: T): T {
  if (!payload || typeof payload !== 'object') return payload
  if (!('icon_url' in payload)) return payload
  const withIcon = payload as T & { icon_url?: unknown }
  return {
    ...withIcon,
    icon_url: sanitizeIconUrl(withIcon.icon_url),
  }
}

export function toRenderableIconUrl(value: unknown): string | null {
  const sanitized = sanitizeIconUrl(value)
  if (!sanitized) return null
  return resolveMediaUrlForRender(sanitized)
}
