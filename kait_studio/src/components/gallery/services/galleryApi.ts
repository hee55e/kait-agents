import { dataUrlToBlob } from '../../../utils/dataUrl'

type ImageEditOperation = 'inpaint' | 'remove_obj' | 'remove_bg'

export interface ImageEditRequest {
  operation: ImageEditOperation
  provider: string
  image: string
  mask?: string | null
  prompt?: string
}

export interface ImageEditResponse {
  image?: string
}

function getAuthToken(): string | null {
  try {
    return localStorage.getItem('kait_token')
  } catch {
    return null
  }
}

function buildAuthHeaders(token: string | null): HeadersInit {
  if (!token) return {}
  return { Authorization: `Bearer ${token}` }
}

async function readErrorDetail(response: Response): Promise<string | null> {
  try {
    const payload = await response.clone().json() as Record<string, unknown>
    const detail = payload?.detail
    if (typeof detail === 'string' && detail.trim().length > 0) {
      return detail.trim()
    }
  } catch {
    // Ignore parse errors
  }

  try {
    const text = await response.text()
    if (text.trim().length > 0) {
      return text.trim()
    }
  } catch {
    // Ignore read errors
  }

  return null
}

export async function requestImageEdit(payload: ImageEditRequest): Promise<ImageEditResponse> {
  const token = getAuthToken()
  const response = await fetch('/api/image-editing/edit', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      ...buildAuthHeaders(token),
    },
    body: JSON.stringify(payload),
  })

  if (!response.ok) {
    const detail = await readErrorDetail(response)
    throw new Error(detail || `HTTP ${response.status}`)
  }

  return response.json() as Promise<ImageEditResponse>
}

export async function fetchGalleryAssetBlob(url: string): Promise<Blob> {
  const response = await fetch(url)
  if (!response.ok) {
    throw new Error(`Failed to fetch: ${response.status}`)
  }
  return response.blob()
}

export { dataUrlToBlob }
