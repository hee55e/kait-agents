import type { MultimodalItem } from '../model/types'

function isRecord(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object'
}

export function isMultimodalArray(data: unknown): data is MultimodalItem[] {
  if (!Array.isArray(data)) return false

  return data.some((item) => {
    if (!isRecord(item)) return false
    const type = typeof item.type === 'string' ? item.type : ''
    return type === 'text' || type === 'image_url'
  })
}

export function resolveMultimodalImageUrl(
  imageUrl: MultimodalItem['image_url']
): string | undefined {
  if (typeof imageUrl === 'string') return imageUrl
  if (imageUrl && typeof imageUrl === 'object' && typeof imageUrl.url === 'string') {
    return imageUrl.url
  }
  return undefined
}
