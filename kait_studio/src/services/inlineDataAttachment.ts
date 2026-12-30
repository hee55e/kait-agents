import { blobToDataUrl, parseDataUrl } from '../utils/dataUrl'

interface InlineDataAttachmentPayload {
  type: 'inline_data'
  mime_type: string
  content_base64: string
  filename: string
}

async function blobToInlineDataAttachment(
  blob: Blob,
  filename: string
): Promise<InlineDataAttachmentPayload> {
  const dataUrl = await blobToDataUrl(blob)
  const parsed = parseDataUrl(dataUrl)

  return {
    type: 'inline_data',
    mime_type: blob.type || parsed.mimeType,
    content_base64: parsed.base64Data,
    filename,
  }
}

export async function fetchUrlToInlineDataAttachment(
  url: string,
  filename: string
): Promise<InlineDataAttachmentPayload> {
  const response = await fetch(url)
  if (!response.ok) {
    throw new Error(`Failed to fetch context resource: ${response.status}`)
  }
  const blob = await response.blob()
  return blobToInlineDataAttachment(blob, filename)
}

export function dataUrlToInlineDataAttachment(
  dataUrl: string,
  filename: string
): InlineDataAttachmentPayload {
  const parsed = parseDataUrl(dataUrl)
  return {
    type: 'inline_data',
    mime_type: parsed.mimeType,
    content_base64: parsed.base64Data,
    filename,
  }
}
