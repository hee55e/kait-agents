import apiClient from '../api/client'
import { dataUrlToBlob } from './dataUrl'
import { canonicalizeAssetPath } from './mediaUrl'

const DATA_IMAGE_PATTERN = /^data:image\/[a-z0-9.+-]+;base64,[A-Za-z0-9+/=\s]+$/i
const RAW_BASE64_PATTERN = /^[A-Za-z0-9+/=\s]+$/

export const IMAGE_UPLOAD_POLICY = Object.freeze({
  MAX_FILE_BYTES: 10 * 1024 * 1024,
  ALLOWED_TYPES: new Set([
    'image/png',
    'image/jpeg',
    'image/svg+xml',
    'image/gif',
    'image/webp',
  ]),
})

export function isAssetImageUrl(value: string): boolean {
  const normalized = canonicalizeAssetPath(value.trim())
  return (
    /^\/api\/v1\/image-search\/assets\/[a-z0-9-]+$/i.test(normalized) ||
    /^\/api\/v1\/assets\/images\/[A-Za-z0-9/_-]+\.[a-z0-9]+$/i.test(normalized) ||
    /^\/assets\/images\/[A-Za-z0-9/_-]+\.[a-z0-9]+$/i.test(normalized)
  )
}

export function validateImageFile(file: File): string | null {
  if (!IMAGE_UPLOAD_POLICY.ALLOWED_TYPES.has(file.type)) {
    return 'Only PNG, JPG, SVG, GIF, and WEBP are supported.'
  }
  if (file.size > IMAGE_UPLOAD_POLICY.MAX_FILE_BYTES) {
    return 'Image size must be 10MB or less.'
  }
  return null
}

function extensionFromMimeType(mimeType: string): string {
  switch (mimeType.toLowerCase()) {
    case 'image/png':
      return 'png'
    case 'image/jpeg':
      return 'jpg'
    case 'image/svg+xml':
      return 'svg'
    case 'image/gif':
      return 'gif'
    case 'image/webp':
      return 'webp'
    default:
      return 'png'
  }
}

export async function uploadImageFileToAssetUrl(file: File): Promise<string> {
  const validationError = validateImageFile(file)
  if (validationError) {
    throw new Error(validationError)
  }

  const uploaded = await apiClient.uploadIdentityImage(file)
  if (typeof uploaded.url === 'string' && uploaded.url.trim()) {
    return uploaded.url.trim()
  }
  throw new Error('Failed to resolve uploaded image asset URL.')
}

export function normalizeRawBase64ToDataUrl(value: string, mimeType = 'image/png'): string | null {
  const normalized = String(value || '').trim()
  if (!normalized) return null
  if (DATA_IMAGE_PATTERN.test(normalized)) return normalized
  if (!RAW_BASE64_PATTERN.test(normalized)) return null
  return `data:${mimeType};base64,${normalized.replace(/\s+/g, '')}`
}

export async function uploadDataImageToAssetUrl(
  dataUrl: string
): Promise<string> {
  const normalized = String(dataUrl || '').trim()
  if (!DATA_IMAGE_PATTERN.test(normalized)) {
    throw new Error('Invalid data:image URL format.')
  }

  const blob = dataUrlToBlob(normalized)
  const extension = extensionFromMimeType(blob.type || 'image/png')
  const file = new File([blob], `image_${Date.now()}.${extension}`, {
    type: blob.type || 'image/png',
  })
  return uploadImageFileToAssetUrl(file)
}
