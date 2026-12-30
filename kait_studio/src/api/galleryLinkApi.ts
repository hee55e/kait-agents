import type { AxiosInstance } from 'axios'

import { inferGalleryUploadMediaType, type UploadGalleryAudioResult, type UploadGalleryMediaResult, type UploadGalleryVideoResult } from './client.helpers'
import type {
  DownloadImageResult,
  GalleryItem,
  GalleryItemsParams,
  GalleryItemsResponse,
  GalleryScopeParams,
  GallerySourcesResponse,
  GalleryStats,
  LinkPreviewData,
  LinkPreviewStats,
  UploadIdentityImageResult,
  UploadImageResult,
} from './uiRuntime.contract'

interface GalleryLinkApiDeps {
  client: AxiosInstance
  ensureResponseOk: (response: Response, context: string) => Promise<void>
  fetchWithAuth: (pathOrUrl: string, init?: RequestInit) => Promise<Response>
}

function buildGalleryScopeParams({
  aiInstanceId = null,
  includeLegacyUnscoped = false,
  includeProfileAssets = false,
}: GalleryScopeParams = {}): Record<string, unknown> {
  const params: Record<string, unknown> = {}
  if (aiInstanceId) params.ai_instance_id = aiInstanceId
  if (includeLegacyUnscoped) params.include_legacy_unscoped = true
  if (includeProfileAssets) params.include_profile_assets = true
  return params
}

export function createGalleryLinkApi({ client, ensureResponseOk, fetchWithAuth }: GalleryLinkApiDeps) {
  const uploadGalleryImage = async (
    file: File,
    title = '',
    description = '',
    tags = '',
    scope: GalleryScopeParams = {}
  ): Promise<UploadImageResult> => {
    const formData = new FormData()
    formData.append('file', file)
    if (title) formData.append('title', title)
    if (description) formData.append('description', description)
    if (tags) formData.append('tags', tags)

    const response = await client.post<UploadImageResult>('/image-search/upload', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      params: buildGalleryScopeParams(scope),
    })
    return response.data
  }

  const uploadGalleryVideo = async (
    file: File,
    title = '',
    description = '',
    tags = '',
    scope: GalleryScopeParams = {}
  ): Promise<UploadGalleryVideoResult> => {
    const formData = new FormData()
    formData.append('file', file)
    if (title) formData.append('title', title)
    if (description) formData.append('description', description)
    if (tags) formData.append('tags', tags)

    const response = await client.post<UploadGalleryVideoResult>('/video-search/upload', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      params: buildGalleryScopeParams(scope),
    })
    return response.data
  }

  const uploadGalleryAudio = async (
    file: File,
    title = '',
    description = '',
    tags = '',
    scope: GalleryScopeParams = {}
  ): Promise<UploadGalleryAudioResult> => {
    const formData = new FormData()
    formData.append('file', file)
    if (title) formData.append('title', title)
    if (description) formData.append('description', description)
    if (tags) formData.append('tags', tags)

    const response = await client.post<UploadGalleryAudioResult>('/audio-search/upload', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      params: buildGalleryScopeParams(scope),
    })
    return response.data
  }

  const uploadGalleryMedia = async (
    file: File,
    title = '',
    description = '',
    tags = '',
    scope: GalleryScopeParams = {}
  ): Promise<UploadGalleryMediaResult> => {
    const mediaType = inferGalleryUploadMediaType(file)
    if (mediaType === 'video') return uploadGalleryVideo(file, title, description, tags, scope)
    if (mediaType === 'audio') return uploadGalleryAudio(file, title, description, tags, scope)
    if (mediaType === 'image') return uploadGalleryImage(file, title, description, tags, scope)
    throw new Error(`Unsupported gallery upload file type: ${file.type || file.name || 'unknown'}`)
  }

  return {
    async getGalleryItems({
      mediaType = 'all',
      source = null,
      search = null,
      aiInstanceId = null,
      includeLegacyUnscoped = false,
      includeProfileAssets = false,
      limit = 100,
      offset = 0,
    }: GalleryItemsParams = {}): Promise<GalleryItemsResponse> {
      const params: Record<string, unknown> = { media_type: mediaType, limit, offset }
      if (source) params.source = source
      if (search) params.search = search
      if (aiInstanceId) params.ai_instance_id = aiInstanceId
      if (includeLegacyUnscoped) params.include_legacy_unscoped = true
      if (includeProfileAssets) params.include_profile_assets = true
      const response = await client.get<GalleryItemsResponse>('/gallery/items', { params })
      return response.data
    },

    async getGalleryStats(params: GalleryScopeParams = {}): Promise<GalleryStats> {
      const response = await client.get<GalleryStats>('/gallery/stats', {
        params: buildGalleryScopeParams(params),
      })
      return response.data
    },

    async getGallerySources(params: GalleryScopeParams = {}): Promise<GallerySourcesResponse> {
      const response = await client.get<GallerySourcesResponse>('/gallery/sources', {
        params: buildGalleryScopeParams(params),
      })
      return response.data
    },

    async deleteGalleryItem(itemId: string, mediaType = 'image'): Promise<{ success: boolean; message: string }> {
      const response = await client.delete<{ success: boolean; message: string }>(`/gallery/items/${itemId}`, {
        params: { media_type: mediaType },
      })
      return response.data
    },

    async getGalleryAssets(): Promise<{ success: boolean; assets: GalleryItem[]; count: number }> {
      const response = await client.get<{ success: boolean; assets: GalleryItem[]; count: number }>('/image-search/assets')
      return response.data
    },

    async deleteGalleryAsset(imageId: string): Promise<{ success: boolean; message: string }> {
      const response = await client.delete<{ success: boolean; message: string }>(`/image-search/assets/${imageId}`)
      return response.data
    },

    uploadGalleryImage,
    uploadGalleryVideo,
    uploadGalleryAudio,
    uploadGalleryMedia,

    async uploadIdentityImage(file: File): Promise<UploadIdentityImageResult> {
      const formData = new FormData()
      formData.append('file', file)
      const response = await client.post<UploadIdentityImageResult>('/upload/identity-image', formData, {
        headers: { 'Content-Type': 'multipart/form-data' },
      })
      return response.data
    },

    async downloadGalleryImage(
      imageUrl: string,
      title: string,
      description = '',
      source = 'manual'
    ): Promise<DownloadImageResult> {
      const response = await client.post<DownloadImageResult>('/image-search/download', {
        image_url: imageUrl,
        title,
        description,
        source,
      })
      return response.data
    },

    async getLinkPreview(url: string, { noCache = false } = {}): Promise<LinkPreviewData> {
      const params = new URLSearchParams({ url })
      if (noCache) params.append('no_cache', 'true')
      const response = await fetchWithAuth(`/api/link-preview?${params}`)
      await ensureResponseOk(response, 'Link preview failed')
      return response.json()
    },

    async getLinkPreviewStats(): Promise<LinkPreviewStats> {
      const response = await fetchWithAuth('/api/link-preview/stats')
      await ensureResponseOk(response, 'Failed to get stats')
      return response.json()
    },

    async clearLinkPreviewCache(): Promise<{ message: string }> {
      const response = await fetchWithAuth('/api/link-preview/clear-cache', { method: 'POST' })
      await ensureResponseOk(response, 'Failed to clear cache')
      return response.json()
    },
  }
}

export type GalleryLinkApi = ReturnType<typeof createGalleryLinkApi>
