import apiClient from '../../../api/client'


export interface ReadPreviewPdfBlobParams {
  filePath?: string | null
  noCache?: boolean
}

export interface ReadPreviewBinaryBlobParams {
  filePath?: string | null
  mediaSrc?: string | null
  noCache?: boolean
}

function canFetchInBrowser(url: string): boolean {
  return /^(blob:|data:|https?:)/i.test(url)
}

async function fetchBlobFromBrowserUrl(url: string): Promise<Blob> {
  const response = await fetch(url)
  if (!response.ok) {
    throw new Error(`Failed to fetch preview bytes: ${response.status}`)
  }
  return response.blob()
}

export async function readPreviewBinaryBlob({
  filePath,
  mediaSrc,
  noCache = true,
}: ReadPreviewBinaryBlobParams): Promise<Blob> {
  const trimmedMediaSrc = typeof mediaSrc === 'string' ? mediaSrc.trim() : ''
  const trimmedFilePath = typeof filePath === 'string' ? filePath.trim() : ''

  if (trimmedMediaSrc && /^(blob:|data:)/i.test(trimmedMediaSrc)) {
    return fetchBlobFromBrowserUrl(trimmedMediaSrc)
  }

  if (trimmedFilePath) {
    return apiClient.readFileRawBlob(trimmedFilePath, { noCache })
  }

  if (trimmedMediaSrc && canFetchInBrowser(trimmedMediaSrc)) {
    return fetchBlobFromBrowserUrl(trimmedMediaSrc)
  }

  throw new Error('No readable binary preview source')
}


export async function readPreviewPdfBlob({
  filePath,
  noCache = true,
}: ReadPreviewPdfBlobParams): Promise<Blob> {
  const trimmedFilePath = typeof filePath === 'string' ? filePath.trim() : ''
  if (!trimmedFilePath) {
    throw new Error('Office document PDF preview requires a local file path')
  }
  return apiClient.readFilePreviewPdfBlob(trimmedFilePath, { noCache })
}
