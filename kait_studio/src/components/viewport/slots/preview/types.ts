import type { ViewportInstance } from '../../../../types/viewport'
import type { RealtimeGalleryItem } from '../../../../utils/galleryRealtime'

export type MediaType = 'image' | 'video' | 'audio' | 'pdf' | 'document' | 'markdown' | 'text' | 'unknown'
export type PreviewSubscriptionMode = 'off' | 'bound_ai'
export type PreviewLiveLayout = 'auto' | 'single' | 'grid'
export type PreviewResolvedLiveLayout = 'single' | 'grid'
export type PreviewDisplayMode = 'fit' | 'fill' | 'pixel'
export type PreviewCropPreset = 'none' | 'square' | 'portrait' | 'landscape'
export type PreviewLiveItem = RealtimeGalleryItem

export interface PreviewState {
  file_path?: string
  filePath?: string
  url?: string
  media_type?: string
  mediaType?: string
  base64?: string
  data_url?: string
  mime_type?: string
  mimeType?: string
  width?: number
  height?: number
  dimensions?: Record<string, unknown>
  duration?: number
  file_size?: number
  fileSize?: number
  metadata?: Record<string, unknown>
  markdown_content?: string
  text_content?: string
  subscription_mode?: PreviewSubscriptionMode
  live_layout?: PreviewLiveLayout
  live_max_items?: number
  bound_ai_id?: string | null
  bound_ai_name?: string | null
  lastEvent?: unknown
}

export interface PreviewRendererProps {
  instance: ViewportInstance
}

export interface TrimmedPreviewText {
  preview: string
  truncated: boolean
}
