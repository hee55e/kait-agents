export type SpiralMediaType = 'image' | 'video' | 'audio'

export interface SpiralGalleryItem {
  id: string
  title: string
  mediaType: SpiralMediaType
  thumbnailUrl: string | null
  thumbnailSrcSet?: string
  /** 비디오 카드 인라인 재생용 원본 URL (video 외에는 null) */
  mediaUrl: string | null
  isNew: boolean
}

export function normalizeSpiralMediaType(value: unknown): SpiralMediaType {
  return value === 'video' || value === 'audio' ? value : 'image'
}
