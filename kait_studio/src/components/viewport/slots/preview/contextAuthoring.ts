import type {
  BindingFocusElement,
  ViewportContextEnvelope,
} from '../../../../api/client'
import { buildViewportContextEnvelope as buildSharedViewportContextEnvelope } from '../../viewportContext'
import type { MediaType } from './types'
import {
  asString,
  extractBase64PayloadFromDataUrl,
  getFileNameFromPath,
  resolvePreviewAttachmentMime,
  resolveTransportablePreviewUrl,
} from './utils'

export interface PreviewAttachmentRow {
  attachment_id: string
  source_kind: 'preview_media'
  label: string
  enabled: boolean
  live: boolean
  removable: boolean
  attachment: Record<string, unknown> | null
}

interface BuildPreviewAttachmentRowsParams {
  base64: string | null
  dataUrl: string | null
  fileName: string
  mediaSrc: string | null
  mediaType: MediaType
  mimeType: string | null
  sourceUrl: string | null
}

interface BuildPreviewViewportContextEnvelopeParams {
  instanceId: string
  fileName: string
  filePath: string | null
  sourceUrl: string | null
  mediaSrc: string | null
  dataUrl: string | null
  base64: string | null
  mimeType: string | null
  mediaType: MediaType
  width?: number
  height?: number
  fileSize?: number
  liveEnabled: boolean
  liveItemCount: number
}

function buildPreviewViewportId(instanceId: string): string {
  return `preview:${instanceId}`
}

function buildPreviewTransportAttachment(
  params: BuildPreviewAttachmentRowsParams,
): Record<string, unknown> | null {
  const resolvedMime = resolvePreviewAttachmentMime({
    mimeType: params.mimeType,
    mediaType: params.mediaType,
    fileName: params.fileName,
  })

  if (params.mediaType === 'image' || params.mediaType === 'audio' || params.mediaType === 'video') {
    const dataUrlPayload = extractBase64PayloadFromDataUrl(params.dataUrl)
    if (dataUrlPayload.base64) {
      return {
        type: 'inline_data',
        mime_type: dataUrlPayload.mimeType || resolvedMime || `${params.mediaType}/*`,
        content_base64: dataUrlPayload.base64,
        filename: params.fileName,
      }
    }

    if (params.base64) {
      return {
        type: 'inline_data',
        mime_type: resolvedMime || `${params.mediaType}/*`,
        content_base64: params.base64,
        filename: params.fileName,
      }
    }

    const url = resolveTransportablePreviewUrl(params.mediaSrc)
      || resolveTransportablePreviewUrl(params.sourceUrl)
    if (!url) return null

    return {
      type: params.mediaType,
      mime_type: resolvedMime || `${params.mediaType}/*`,
      filename: params.fileName,
      url,
    }
  }

  if (params.mediaType === 'pdf' || params.mediaType === 'document') {
    const url = resolveTransportablePreviewUrl(params.mediaSrc)
      || resolveTransportablePreviewUrl(params.sourceUrl)
    if (!url) return null

    return {
      type: 'file',
      mime_type: resolvedMime || (params.mediaType === 'pdf' ? 'application/pdf' : 'application/octet-stream'),
      filename: params.fileName,
      file_url: url,
    }
  }

  return null
}

export function buildPreviewAttachmentRows(
  params: BuildPreviewAttachmentRowsParams,
): PreviewAttachmentRow[] {
  const attachment = buildPreviewTransportAttachment(params)
  if (!attachment) return []

  return [{
    attachment_id: 'preview-media',
    source_kind: 'preview_media',
    label: `${params.fileName} attached`,
    enabled: true,
    live: true,
    removable: false,
    attachment,
  }]
}

export function buildPreviewViewportContextEnvelope(
  params: BuildPreviewViewportContextEnvelopeParams,
): {
  viewportContext: ViewportContextEnvelope
  enabledAttachments: Array<Record<string, unknown>>
  attachmentRows: PreviewAttachmentRow[]
} {
  const fileName = asString(params.fileName)
    || getFileNameFromPath(params.filePath)
    || getFileNameFromPath(params.sourceUrl)
    || 'Preview'
  const viewportId = buildPreviewViewportId(params.instanceId)
  const resolvedMime = resolvePreviewAttachmentMime({
    mimeType: params.mimeType,
    mediaType: params.mediaType,
    fileName,
  })
  const attachmentRows = buildPreviewAttachmentRows({
    base64: params.base64,
    dataUrl: params.dataUrl,
    fileName,
    mediaSrc: params.mediaSrc,
    mediaType: params.mediaType,
    mimeType: params.mimeType,
    sourceUrl: params.sourceUrl,
  })

  const focusElement: BindingFocusElement = {
    element_id: 'preview-canvas',
    element_type: 'preview-canvas',
    current_value: fileName,
    placeholder: params.sourceUrl || params.filePath || fileName,
    attributes: {
      media_type: params.mediaType,
      mime_type: resolvedMime,
      width: params.width ?? null,
      height: params.height ?? null,
      file_size: params.fileSize ?? null,
      live_enabled: params.liveEnabled,
      live_item_count: params.liveItemCount,
    },
  }

  const { viewportContext, enabledAttachments } = buildSharedViewportContextEnvelope({
    profile: 'ask',
    viewport: {
      session_id: viewportId,
      slot_type: 'preview',
      viewport_id: viewportId,
    },
    focusElement,
    state: {
      file_name: fileName,
      file_path: params.filePath || '',
      source_url: params.sourceUrl || '',
      media_url: params.mediaSrc || '',
      media_type: params.mediaType,
      mime_type: resolvedMime || '',
      width: params.width ?? null,
      height: params.height ?? null,
      file_size: params.fileSize ?? null,
      live_enabled: params.liveEnabled,
      live_item_count: params.liveItemCount,
    },
    attachmentRows: attachmentRows as Array<PreviewAttachmentRow & { attachment: Record<string, unknown> | null }>,
  })

  return {
    viewportContext,
    enabledAttachments,
    attachmentRows,
  }
}
